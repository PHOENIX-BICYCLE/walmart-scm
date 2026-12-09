"""v1.1 OR-Tools CP-SAT container optimization engine.

Key upgrades verified against 2026-12-02 YC/DF real factory return sheets:
- Dual capacity mode: STD_LOAD_RATIO (default, sum(q_i / std_load_i) * swelling_factor) and BOOKING_CBM.
- Full-SKU 40HQ peeling (e.g. 206 -> 1x146 pure 40HQ + 60 mixed remainder, formula note '=146+60').
- 1.5D row-slice quantization preference (units_per_row multiples such as 21/30/33/36) with packing notes.
- Accessory tail-gap fillers placed at door end without forcing extra container rounding.
- Hard isolation by (market, factory_code, loading_port, origin_country) and DB-driven port_pair_rule.
- Clean Packing3DAdapter protocol for Phase 2 fontanf/packingsolver integration.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Protocol

from ortools.sat.python import cp_model

from app.constants import CONTAINER_PALETTE
from app.models.mdm import PortPairRule, PortWarehouse

SCALE = 10000
DEFAULT_HQ_CBM_REF = 68.0
DEFAULT_GP_CBM_REF = 58.0


@dataclass
class OrderLineInput:
    po_line_id: int | None
    po_nbr: str
    po_type: int
    event_code: str | None
    market: str
    category: str  # PEDAL / EBIKE / ACCESSORY / TRAILER
    factory_code: str  # DF / YC
    loading_port: str  # SHANGHAI / NINGBO / ...
    origin_country: str  # ID / CN / KH
    port_code: str
    destination: str
    item_number: str
    product_desc: str
    orig_qty: int
    cbm_per_unit: float
    std_load_40hq: int | None = None
    std_load_40gp: int | None = None
    units_per_row: int | None = None
    is_accessory_filler: bool = False
    swelling_factor: float = 1.0
    max_avail_qty: int | None = None
    is_locked: bool = False
    is_settled: bool = False
    ship_date: date | None = None
    instore_date: date | None = None
    formula_note: str | None = None
    needs_po_split: bool = False

    def effective_cap(self, container_type: str) -> float:
        if container_type == "40GP":
            if self.std_load_40gp and self.std_load_40gp > 0:
                return float(self.std_load_40gp) / max(self.swelling_factor, 0.5)
            return DEFAULT_GP_CBM_REF / max(self.cbm_per_unit * self.swelling_factor, 0.001)
        if self.std_load_40hq and self.std_load_40hq > 0:
            return float(self.std_load_40hq) / max(self.swelling_factor, 0.5)
        return DEFAULT_HQ_CBM_REF / max(self.cbm_per_unit * self.swelling_factor, 0.001)

    def unit_weight_scaled(self, container_type: str, capacity_mode: str) -> int:
        if self.is_accessory_filler:
            return 0
        if capacity_mode == "BOOKING_CBM":
            return max(1, int(round(self.cbm_per_unit * self.swelling_factor * SCALE)))
        return max(1, int(round((1.0 / self.effective_cap(container_type)) * SCALE)))


@dataclass
class SolverOptions:
    capacity_mode: str = "STD_LOAD_RATIO"  # STD_LOAD_RATIO | BOOKING_CBM
    ratio_40hq_min: float = 0.96
    ratio_40hq_max: float = 1.025
    ratio_40gp_min: float = 0.95
    ratio_40gp_max: float = 1.02
    cbm_40hq_min: float = 66.5
    cbm_40hq_max: float = 68.0
    cbm_40gp_min: float = 56.5
    cbm_40gp_max: float = 58.5
    ship_window_days: int = 14
    maap_flow_offset_days: int = 3
    prefer_row_multiples: bool = True
    peel_full_containers: bool = True
    max_dev_pct: float = 0.35
    include_settled: bool = False
    sku_max_avail_overrides: dict[str, int] = field(default_factory=dict)
    port_max_dev_overrides: dict[str, float] = field(default_factory=dict)
    extra_locked_event_codes: list[str] = field(default_factory=list)


@dataclass
class PlannedAlloc:
    line: OrderLineInput
    qty: int
    planned_ship_date: date | None
    planned_instore_date: date | None
    packing_note: str
    formula_note: str | None = None
    needs_po_split: bool = False


@dataclass
class PlannedUnit:
    seq_no: int
    container_label: str
    container_type: str
    color_hex: str
    factory_code: str
    loading_port: str
    origin_country: str
    port_codes: list[str]
    destination_summary: str
    planned_ship_date: date | None
    flow_instore_date: date | None
    is_pure_sku: bool
    total_qty: int
    total_cbm: float
    fill_ratio: float
    fill_status: str
    requires_mini_approval: bool
    touches_settled_po: bool
    needs_po_split: bool
    violations: list[str]
    packing_summary: str
    items: list[PlannedAlloc]


@dataclass
class SolvedPlan:
    strategy_code: str
    strategy_label: str
    capacity_mode: str
    units: list[PlannedUnit]
    unassigned: list[dict[str, Any]]
    warnings: list[str]
    total_qty_delta_pct: float


@dataclass
class Packing3DItem:
    item_number: str
    length_cm: float
    width_cm: float
    height_cm: float
    weight_kg: float
    qty: int


class Packing3DAdapter(Protocol):
    """Phase 2 extension port for fontanf/packingsolver (MIT) 3D load layout verification."""

    def verify_layout(self, container_type: str, items: list[Packing3DItem]) -> dict[str, Any]: ...


class NoopPacking3DAdapter:
    def verify_layout(self, container_type: str, items: list[Packing3DItem]) -> dict[str, Any]:
        return {
            "supported": False,
            "engine": "fontanf/packingsolver (Phase 2 stub)",
            "container_type": container_type,
            "total_items": sum(i.qty for i in items),
        }


def check_port_pair_allowed(
    market: str,
    factory_code: str,
    port_a: str,
    port_b: str,
    pair_rules: list[PortPairRule],
) -> tuple[bool, bool, str]:
    """Return (allowed, needs_mini_approval, reason)."""
    if port_a == port_b:
        return True, False, ""
    is_ebike = factory_code == "YC"
    for rule in pair_rules:
        if rule.market != market:
            continue
        if {rule.port_code_a, rule.port_code_b} == {port_a, port_b}:
            allowed = rule.allow_ebike if is_ebike else rule.allow_pedal
            if allowed:
                return True, bool(rule.need_mini_approval), rule.notes or ""
            fac_cn = "锂电(YC)" if is_ebike else "自行车(DF)"
            return False, False, f"规则禁止 {fac_cn} 混拼 {port_a} 与 {port_b}"
    return False, False, f"端口 {port_a} 与 {port_b} 不在允许拼柜白名单内"


def format_item_packing_note(item_qty: int, units_per_row: int | None, is_filler: bool, is_pure: bool = False) -> str:
    if is_filler:
        return f"配件尾缝放置（{item_qty} 件）"
    if is_pure and units_per_row and units_per_row > 0:
        rows, rem = divmod(item_qty, units_per_row)
        return f"纯品整柜：{rows}排×{units_per_row}" + (f" + 尾贴{rem}台" if rem else "台")
    if is_pure:
        return f"纯品整柜（{item_qty} 台）"
    if units_per_row and units_per_row > 0:
        rows, rem = divmod(item_qty, units_per_row)
        if rows > 0 and rem == 0:
            return f"{rows}排×{units_per_row}台"
        if rows > 0 and rem >= units_per_row - 8:
            return f"{rows + 1}排×{units_per_row}减{units_per_row - rem}台"
        if rows > 0:
            return f"{rows}排×{units_per_row} + 顶/尾贴{rem}台"
        return f"尾排{rem}台"
    return f"{item_qty} 台"


def _bounds_scaled(container_type: str, opts: SolverOptions) -> tuple[int, int, int]:
    if opts.capacity_mode == "BOOKING_CBM":
        lo, hi = (opts.cbm_40gp_min, opts.cbm_40gp_max) if container_type == "40GP" else (opts.cbm_40hq_min, opts.cbm_40hq_max)
        target = 58.0 if container_type == "40GP" else 67.5
        return int(round(lo * SCALE)), int(round(hi * SCALE)), int(round(target * SCALE))
    lo, hi = (opts.ratio_40gp_min, opts.ratio_40gp_max) if container_type == "40GP" else (opts.ratio_40hq_min, opts.ratio_40hq_max)
    return int(round(lo * SCALE)), int(round(hi * SCALE)), SCALE


def _cluster_by_ship_window(lines: list[OrderLineInput], window_days: int) -> list[list[OrderLineInput]]:
    dated = sorted([ln for ln in lines if ln.ship_date is not None], key=lambda x: x.ship_date or date.max)
    undated = [ln for ln in lines if ln.ship_date is None]
    clusters: list[list[OrderLineInput]] = []
    for ln in dated:
        if not clusters:
            clusters.append([ln])
            continue
        anchor = clusters[-1][0].ship_date
        if anchor and ln.ship_date and (ln.ship_date - anchor).days <= window_days:
            clusters[-1].append(ln)
        else:
            clusters.append([ln])
    if undated:
        if clusters:
            clusters[0].extend(undated)
        else:
            clusters.append(undated)
    return clusters


def _group_load(lines: list[OrderLineInput], container_type: str, capacity_mode: str) -> float:
    total = 0.0
    for ln in lines:
        if ln.is_accessory_filler:
            continue
        if capacity_mode == "BOOKING_CBM":
            total += ln.orig_qty * ln.cbm_per_unit * ln.swelling_factor
        else:
            total += ln.orig_qty / ln.effective_cap(container_type)
    return total


def _peel_pure_containers(
    lines: list[OrderLineInput],
    opts: SolverOptions,
    split_po_set: set[str],
) -> tuple[list[tuple[OrderLineInput, int]], list[OrderLineInput]]:
    """Extract full single-SKU 40HQ containers first (mirrors YC formula '=146+60')."""
    pure_units: list[tuple[OrderLineInput, int]] = []
    remainders: list[OrderLineInput] = []
    for ln in lines:
        if not opts.peel_full_containers or ln.is_accessory_filler:
            remainders.append(ln)
            continue
        std_cap = ln.std_load_40hq or int(math.floor(DEFAULT_HQ_CBM_REF / max(ln.cbm_per_unit * ln.swelling_factor, 0.01)))
        if std_cap <= 0 or ln.orig_qty < std_cap:
            remainders.append(ln)
            continue
        full_cnt, rem = divmod(ln.orig_qty, std_cap)
        formula = f"={full_cnt}*{std_cap}+{rem}" if (full_cnt > 1 and rem > 0) else (f"={std_cap}+{rem}" if rem > 0 else f"={full_cnt}*{std_cap}")
        is_split = (full_cnt + (1 if rem > 0 else 0)) > 1
        if is_split:
            split_po_set.add(ln.po_nbr)
        for _ in range(full_cnt):
            pure_copy = OrderLineInput(**{**ln.__dict__, "formula_note": formula, "needs_po_split": is_split})
            pure_units.append((pure_copy, std_cap))
        if rem > 0:
            rem_copy = OrderLineInput(**{**ln.__dict__, "orig_qty": rem, "formula_note": formula, "needs_po_split": is_split})
            remainders.append(rem_copy)
    return pure_units, remainders


def _line_qty_bounds(
    ln: OrderLineInput,
    opts: SolverOptions,
    max_dev_pct: float,
    allow_down_floor: float = 0.65,
) -> tuple[int, int]:
    port_dev = opts.port_max_dev_overrides.get(ln.port_code, max_dev_pct)
    if ln.is_locked:
        min_q, max_q = ln.orig_qty, ln.orig_qty
    else:
        min_q = max(1, int(math.floor(ln.orig_qty * max(allow_down_floor, 1.0 - port_dev))))
        max_q = max(ln.orig_qty + 5, int(math.ceil(ln.orig_qty * (1.0 + port_dev))))
        # Give small remainder orders enough room to hit 1 full row if helpful
        if ln.units_per_row and ln.orig_qty < ln.units_per_row and max_q < ln.units_per_row:
            max_q = max(max_q, int(math.ceil(ln.units_per_row * 1.1)))
    sku_cap = opts.sku_max_avail_overrides.get(ln.item_number, ln.max_avail_qty)
    if sku_cap is not None and not ln.is_locked:
        max_q = min(max_q, sku_cap)
        min_q = min(min_q, max_q)
    return min_q, max_q


def _solve_group_cpsat(
    lines: list[OrderLineInput],
    container_type: str,
    num_containers: int,
    opts: SolverOptions,
    max_dev_pct: float,
    row_bonus_weight: int,
    allow_down_floor: float = 0.65,
    time_limit: float = 2.0,
) -> list[dict[int, int]] | None:
    """Solve integer container packing + order rounding for a pre-validated port cluster using OR-Tools CP-SAT."""
    main_indices = [i for i, ln in enumerate(lines) if not ln.is_accessory_filler]
    if not main_indices or num_containers <= 0:
        return None

    lo_s, hi_s, target_s = _bounds_scaled(container_type, opts)
    bounds: dict[int, tuple[int, int, int]] = {}
    by_item: dict[str, list[int]] = {}
    sum_min = 0
    for i in main_indices:
        ln = lines[i]
        min_q, max_q = _line_qty_bounds(ln, opts, max_dev_pct, allow_down_floor)
        if max_q < min_q:
            return None
        w = ln.unit_weight_scaled(container_type, opts.capacity_mode)
        bounds[i] = (min_q, max_q, w)
        by_item.setdefault(ln.item_number, []).append(i)
        sum_min += min_q * w

    sum_max = 0
    for item_nbr, idxs in by_item.items():
        cap = opts.sku_max_avail_overrides.get(item_nbr, lines[idxs[0]].max_avail_qty)
        if cap is not None and len(idxs) > 1 and not any(lines[i].is_locked for i in idxs):
            sum_max += min(sum(bounds[i][1] for i in idxs), cap) * bounds[idxs[0]][2]
        else:
            sum_max += sum(bounds[i][1] * bounds[i][2] for i in idxs)

    # Fast O(n) infeasibility pruning before building the CP-SAT graph
    if sum_max < num_containers * lo_s or sum_min > num_containers * hi_s:
        return None

    model = cp_model.CpModel()
    q_vars: dict[tuple[int, int], cp_model.IntVar] = {}
    tot_vars: dict[int, cp_model.IntVar] = {}
    penalties: list[Any] = []
    # Reified modulo across 6+ simultaneous bins slows CP-SAT sharply on bulk multi-month runs
    use_row_mod = opts.prefer_row_multiples and num_containers <= 5

    for i in main_indices:
        ln = lines[i]
        min_q, max_q, _ = bounds[i]
        t_var = model.new_int_var(min_q, max_q, f"tot_{i}")
        tot_vars[i] = t_var
        row_sum = []
        for k in range(num_containers):
            v = model.new_int_var(0, max_q, f"q_{i}_{k}")
            q_vars[(i, k)] = v
            row_sum.append(v)
            if num_containers > 1:
                used = model.new_bool_var(f"u_{i}_{k}")
                model.add(v <= max_q * used)
                penalties.append(used * 250)  # Discourage unnecessarily splitting one PO line across bins

            # Soft 1.5D row-slice alignment bonus (e.g. multiples of 21, 30, 33, 36)
            if use_row_mod and ln.units_per_row and ln.units_per_row >= 6 and not ln.is_locked:
                rem = model.new_int_var(0, ln.units_per_row - 1, f"rem_{i}_{k}")
                model.add_modulo_equality(rem, v, ln.units_per_row)
                not_aligned = model.new_bool_var(f"na_{i}_{k}")
                model.add(rem >= 1).only_enforce_if(not_aligned)
                model.add(rem == 0).only_enforce_if(not_aligned.negated())
                penalties.append(not_aligned * row_bonus_weight)

        model.add(sum(row_sum) == t_var)

        # Relative deviation penalty scaled so small & large SKUs balance cleanly
        dev = model.new_int_var(0, max(max_q, ln.orig_qty), f"dev_{i}")
        model.add_abs_equality(dev, t_var - ln.orig_qty)
        weight_dev = max(8, int(round(1200 / max(ln.orig_qty, 15))))
        if ln.is_settled:
            weight_dev *= 4
        penalties.append(dev * weight_dev)

    # Per-container capacity constraints + symmetry breaking
    loads: list[cp_model.IntVar] = []
    for k in range(num_containers):
        terms = [q_vars[(i, k)] * bounds[i][2] for i in main_indices]
        load_var = model.new_int_var(lo_s, hi_s, f"load_{k}")
        model.add(sum(terms) == load_var)
        loads.append(load_var)
        gap = model.new_int_var(0, hi_s, f"gap_{k}")
        model.add_abs_equality(gap, load_var - target_s)
        penalties.append(gap)
    for k in range(num_containers - 1):
        model.add(loads[k] >= loads[k + 1])

    # Shared SKU material availability limit across multiple lines of the same item in this group
    for item_nbr, idxs in by_item.items():
        cap = opts.sku_max_avail_overrides.get(item_nbr, lines[idxs[0]].max_avail_qty)
        if cap is not None and len(idxs) > 1 and not any(lines[i].is_locked for i in idxs):
            model.add(sum(tot_vars[i] for i in idxs) <= cap)

    model.minimize(sum(penalties))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.12, time_limit)
    solver.parameters.relative_gap_limit = 0.03
    solver.parameters.num_search_workers = 4
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None

    allocs: list[dict[int, int]] = []
    for k in range(num_containers):
        bin_map = {}
        for i in main_indices:
            val = int(solver.value(q_vars[(i, k)]))
            if val > 0:
                bin_map[i] = val
        if bin_map:
            allocs.append(bin_map)
    return allocs


def _pack_group_heuristic(
    lines: list[OrderLineInput],
    container_type: str,
    num_containers: int,
    opts: SolverOptions,
    max_dev_pct: float,
) -> list[dict[int, int]]:
    """Fast balanced first-fit fallback so oversized bulk groups never collapse into one mega-container."""
    lo_s, hi_s, target_s = _bounds_scaled(container_type, opts)
    bins: list[dict[int, int]] = [{} for _ in range(num_containers)]
    bin_loads = [0] * num_containers
    weights = {i: ln.unit_weight_scaled(container_type, opts.capacity_mode) for i, ln in enumerate(lines)}
    bounds = {i: _line_qty_bounds(ln, opts, max_dev_pct) for i, ln in enumerate(lines)}
    assigned_tot = {i: ln.orig_qty for i, ln in enumerate(lines)}

    order = sorted(range(len(lines)), key=lambda i: lines[i].orig_qty * weights[i], reverse=True)
    for i in order:
        rem = lines[i].orig_qty
        w = max(1, weights[i])
        while rem > 0:
            k = min(range(num_containers), key=lambda b: bin_loads[b])
            if bin_loads[k] + rem * w <= hi_s or bin_loads[k] >= target_s:
                take = rem
            else:
                take = max(1, min(rem, int((target_s - bin_loads[k]) // w)))
            bins[k][i] = bins[k].get(i, 0) + take
            bin_loads[k] += take * w
            rem -= take

    for k in range(num_containers):
        if lo_s <= bin_loads[k] <= hi_s:
            continue
        for i in sorted(bins[k], key=lambda idx: weights[idx], reverse=True):
            if lines[i].is_locked:
                continue
            w = max(1, weights[i])
            min_q, max_q = bounds[i]
            cur_tot = assigned_tot[i]
            if bin_loads[k] < lo_s and cur_tot < max_q:
                need = int(math.ceil((target_s - bin_loads[k]) / w))
                add = min(need, max_q - cur_tot)
                bins[k][i] += add
                assigned_tot[i] += add
                bin_loads[k] += add * w
            elif bin_loads[k] > hi_s and cur_tot > min_q and bins[k][i] > 1:
                excess = int(math.ceil((bin_loads[k] - target_s) / w))
                sub = min(excess, cur_tot - min_q, bins[k][i] - 1)
                bins[k][i] -= sub
                assigned_tot[i] -= sub
                bin_loads[k] -= sub * w
            if lo_s <= bin_loads[k] <= hi_s:
                break

    return [b for b in bins if b]


def _build_unit(
    seq_no: int,
    container_type: str,
    alloc_pairs: list[tuple[OrderLineInput, int]],
    is_pure: bool,
    opts: SolverOptions,
    pair_rules: list[PortPairRule],
    ports_by_code: dict[str, PortWarehouse],
) -> PlannedUnit:
    first = alloc_pairs[0][0]
    port_codes = sorted({ln.port_code for ln, _ in alloc_pairs})
    destinations = sorted({ln.destination for ln, _ in alloc_pairs})
    requires_approval = False
    violations: list[str] = []

    factories = {ln.factory_code for ln, _ in alloc_pairs}
    pols = {ln.loading_port for ln, _ in alloc_pairs}
    origins = {ln.origin_country for ln, _ in alloc_pairs}
    if len(factories) > 1:
        violations.append(f"跨工厂混柜违规：{', '.join(sorted(factories))}")
    if len(pols) > 1:
        violations.append(f"跨起运港(POL)混柜违规：{', '.join(sorted(pols))}")
    if len(origins) > 1:
        violations.append(f"跨原产地(CoO)混柜违规：{', '.join(sorted(origins))}")

    for idx_a in range(len(port_codes)):
        for idx_b in range(idx_a + 1, len(port_codes)):
            ok, need_app, reason = check_port_pair_allowed(first.market, first.factory_code, port_codes[idx_a], port_codes[idx_b], pair_rules)
            if not ok:
                violations.append(reason)
            elif need_app:
                requires_approval = True

    ship_dates = [ln.ship_date for ln, _ in alloc_pairs if ln.ship_date is not None]
    storage_dates = [ln.ship_date for ln, _ in alloc_pairs if ln.ship_date is not None and ln.po_type == 40]
    base_ship = min(storage_dates) if storage_dates else (min(ship_dates) if ship_dates else None)
    if ship_dates and (max(ship_dates) - min(ship_dates)).days > opts.ship_window_days:
        violations.append(f"船期跨度 {(max(ship_dates) - min(ship_dates)).days} 天，超过阈值 ±{opts.ship_window_days} 天")

    has_storage = any(ln.po_type == 40 for ln, _ in alloc_pairs)
    has_flow = any(ln.po_type == 43 for ln, _ in alloc_pairs)
    flow_instore_summary: date | None = None

    total_qty = 0
    total_cbm = 0.0
    total_ratio = 0.0
    touches_settled = False
    needs_split = any(ln.needs_po_split for ln, _ in alloc_pairs)
    planned_items: list[PlannedAlloc] = []
    notes: list[str] = []

    for ln, qty in alloc_pairs:
        total_qty += qty
        total_cbm += qty * ln.cbm_per_unit * ln.swelling_factor
        if not ln.is_accessory_filler:
            total_ratio += qty / ln.effective_cap(container_type)
        if ln.is_settled and qty != ln.orig_qty:
            touches_settled = True

        p_ship = base_ship or ln.ship_date
        if ln.po_type == 43 and has_storage and has_flow and base_ship is not None:
            p_ship = base_ship + timedelta(days=opts.maap_flow_offset_days)
        port_obj = ports_by_code.get(ln.port_code)
        transit = port_obj.default_transit_days if port_obj else 48
        p_instore = (p_ship + timedelta(days=transit)) if p_ship else ln.instore_date
        if ln.po_type == 43 and p_instore:
            flow_instore_summary = p_instore

        p_note = format_item_packing_note(qty, ln.units_per_row, ln.is_accessory_filler, is_pure=is_pure)
        short_name = ln.product_desc[:20]
        notes.append(f"{short_name}: {p_note}")
        planned_items.append(PlannedAlloc(
            line=ln,
            qty=qty,
            planned_ship_date=p_ship,
            planned_instore_date=p_instore,
            packing_note=p_note,
            formula_note=ln.formula_note,
            needs_po_split=ln.needs_po_split,
        ))

    lo_s, hi_s, _ = _bounds_scaled(container_type, opts)
    metric_s = int(round((total_cbm if opts.capacity_mode == "BOOKING_CBM" else total_ratio) * SCALE))
    if metric_s < lo_s:
        fill_status = "UNDERFILLED"
    elif metric_s > hi_s:
        fill_status = "OVERFILLED"
    else:
        fill_status = "OPTIMAL"

    return PlannedUnit(
        seq_no=seq_no,
        container_label=f"{first.factory_code}-{seq_no:02d}",
        container_type=container_type,
        color_hex=CONTAINER_PALETTE[(seq_no - 1) % len(CONTAINER_PALETTE)],
        factory_code=first.factory_code,
        loading_port=first.loading_port,
        origin_country=first.origin_country,
        port_codes=port_codes,
        destination_summary=" + ".join(destinations),
        planned_ship_date=base_ship,
        flow_instore_date=flow_instore_summary,
        is_pure_sku=is_pure,
        total_qty=total_qty,
        total_cbm=round(total_cbm, 3),
        fill_ratio=round(total_ratio, 4),
        fill_status=fill_status,
        requires_mini_approval=requires_approval,
        touches_settled_po=touches_settled,
        needs_po_split=needs_split,
        violations=violations,
        packing_summary=" | ".join(notes),
        items=planned_items,
    )


def _pair_underfilled_port_buckets(
    market: str,
    factory_code: str,
    buckets: dict[str, list[OrderLineInput]],
    pair_rules: list[PortPairRule],
    opts: SolverOptions,
    allow_approval_pairs: bool,
) -> list[list[OrderLineInput]]:
    """Keep near-full ports intact; merge partial ports only along allowed port_pair_rule edges."""
    groups: list[list[OrderLineInput]] = []
    partial_codes: list[str] = []
    for pcode, lines in sorted(buckets.items()):
        load = _group_load(lines, "40HQ", opts.capacity_mode)
        ref = DEFAULT_HQ_CBM_REF if opts.capacity_mode == "BOOKING_CBM" else 1.0
        frac = (load / ref) % 1.0
        has_only_filler = all(ln.is_accessory_filler for ln in lines)
        if has_only_filler or (load / ref >= 0.85 and (frac <= 0.12 or frac >= 0.85)):
            groups.append(lines)
        else:
            partial_codes.append(pcode)

    used: set[str] = set()
    # Prefer no-approval pairs (same-port 40+43, Flow whitelist) before approval-required pairs
    ordered_rules = sorted(pair_rules, key=lambda r: (1 if r.need_mini_approval else 0, r.rule_type))
    for rule in ordered_rules:
        if rule.market != market:
            continue
        if rule.need_mini_approval and not allow_approval_pairs:
            continue
        a, b = rule.port_code_a, rule.port_code_b
        if a in partial_codes and b in partial_codes and a not in used and b not in used:
            ok, _, _ = check_port_pair_allowed(market, factory_code, a, b, pair_rules)
            if ok:
                groups.append(buckets[a] + buckets[b])
                used.update({a, b})

    for pcode in partial_codes:
        if pcode not in used:
            groups.append(buckets[pcode])
    return groups


def _solve_single_strategy(
    raw_lines: list[OrderLineInput],
    strategy_code: str,
    strategy_label: str,
    opts: SolverOptions,
    pair_rules: list[PortPairRule],
    ports_by_code: dict[str, PortWarehouse],
    allow_40gp: bool,
    max_dev_pct: float,
    row_bonus_weight: int,
    allow_approval_pairs: bool,
    include_settled: bool,
) -> SolvedPlan:
    warnings: list[str] = []
    unassigned: list[dict[str, Any]] = []
    units: list[PlannedUnit] = []
    seq = 1

    active_lines: list[OrderLineInput] = []
    for ln in raw_lines:
        if ln.orig_qty <= 0:
            continue
        if ln.is_settled and not include_settled:
            continue
        locked = ln.is_locked or (
            bool(ln.event_code) and any(ln.event_code.upper().startswith(p.upper()) for p in opts.extra_locked_event_codes)
        )
        active_lines.append(OrderLineInput(**{**ln.__dict__, "is_locked": locked}))

    # Hard isolation partition: (market, factory_code, loading_port, origin_country)
    partitions: dict[tuple[str, str, str, str], list[OrderLineInput]] = {}
    for ln in active_lines:
        key = (ln.market, ln.factory_code, ln.loading_port, ln.origin_country)
        partitions.setdefault(key, []).append(ln)

    orig_totals: dict[str, int] = {}
    planned_totals: dict[str, int] = {}
    for ln in active_lines:
        k = f"{ln.po_line_id or ln.po_nbr}:{ln.item_number}"
        orig_totals[k] = orig_totals.get(k, 0) + ln.orig_qty

    prepared_parts: list[tuple[str, str, str, set[str], list[list[OrderLineInput]]]] = []
    for (market, factory_code, loading_port, _origin_country), part_lines in sorted(partitions.items()):
        split_pos: set[str] = set()
        part_groups: list[list[OrderLineInput]] = []
        for window_cluster in _cluster_by_ship_window(part_lines, opts.ship_window_days):
            by_port: dict[str, list[OrderLineInput]] = {}
            for ln in window_cluster:
                by_port.setdefault(ln.port_code, []).append(ln)

            # Peel pure full 40HQ per port first (exact factory workflow)
            rem_by_port: dict[str, list[OrderLineInput]] = {}
            for pcode, plines in sorted(by_port.items()):
                pures, rems = _peel_pure_containers(plines, opts, split_pos)
                for pure_ln, cap_qty in pures:
                    units.append(_build_unit(seq, "40HQ", [(pure_ln, cap_qty)], True, opts, pair_rules, ports_by_code))
                    seq += 1
                if rems:
                    rem_by_port[pcode] = rems

            part_groups.extend(_pair_underfilled_port_buckets(market, factory_code, rem_by_port, pair_rules, opts, allow_approval_pairs))
        prepared_parts.append((market, factory_code, loading_port, split_pos, part_groups))

    total_groups = sum(len(pg) for _, _, _, _, pg in prepared_parts)
    deadline = time.monotonic() + (16.0 if total_groups <= 8 else 8.0)
    remaining_groups = total_groups

    for _market, factory_code, loading_port, split_pos, merged_groups in prepared_parts:
        for grp in merged_groups:
            remaining_groups = max(1, remaining_groups - 1)
            fillers = [ln for ln in grp if ln.is_accessory_filler]
            mains = [ln for ln in grp if not ln.is_accessory_filler]
            if not mains:
                # Try attaching accessory-only items to an existing container at the same port
                attached = False
                for u in units:
                    if u.factory_code == factory_code and u.loading_port == loading_port and grp[0].port_code in u.port_codes:
                        for fl in fillers:
                            u.items.append(PlannedAlloc(fl, fl.orig_qty, u.planned_ship_date, fl.instore_date, format_item_packing_note(fl.orig_qty, None, True)))
                            u.total_qty += fl.orig_qty
                            u.total_cbm = round(u.total_cbm + fl.orig_qty * fl.cbm_per_unit * fl.swelling_factor, 3)
                            u.packing_summary += f" | {fl.product_desc[:20]}: 配件尾缝放置（{fl.orig_qty} 件）"
                        attached = True
                        break
                if not attached:
                    for fl in fillers:
                        unassigned.append({"po_nbr": fl.po_nbr, "item_number": fl.item_number, "destination": fl.destination, "orig_qty": fl.orig_qty, "reason": "仅剩小配件，缺少同港整车主柜搭载"})
                continue

            hq_load = _group_load(mains, "40HQ", opts.capacity_mode)
            hq_ref = DEFAULT_HQ_CBM_REF if opts.capacity_mode == "BOOKING_CBM" else 1.0
            est_hq = max(1, int(round(hq_load / hq_ref)))
            candidates: list[tuple[str, int]] = []
            if allow_40gp:
                gp_load = _group_load(mains, "40GP", opts.capacity_mode)
                gp_ref = DEFAULT_GP_CBM_REF if opts.capacity_mode == "BOOKING_CBM" else 1.0
                if 0.65 <= gp_load / gp_ref <= 1.08:
                    candidates.append(("40GP", 1))
            for n in dict.fromkeys([est_hq, max(1, est_hq - 1), est_hq + 1]):
                candidates.append(("40HQ", n))

            solved_bins = None
            chosen_type = "40HQ"
            used_heuristic = False
            time_left = deadline - time.monotonic()
            if time_left > 0.05:
                call_limit = 2.0 if total_groups <= 6 else min(0.8, max(0.15, time_left / remaining_groups))
                for dev_try in (max_dev_pct, min(0.65, max_dev_pct + 0.18)):
                    for c_type, n_cnt in candidates:
                        if time.monotonic() >= deadline and total_groups > 6:
                            break
                        res = _solve_group_cpsat(
                            mains,
                            c_type,
                            n_cnt,
                            opts,
                            max_dev_pct=dev_try,
                            row_bonus_weight=row_bonus_weight,
                            time_limit=call_limit,
                        )
                        if res is not None:
                            solved_bins = res
                            chosen_type = c_type
                            break
                    if solved_bins is not None or (time.monotonic() >= deadline and total_groups > 6):
                        break

            if solved_bins is None and est_hq >= 2:
                solved_bins = _pack_group_heuristic(mains, "40HQ", est_hq, opts, max_dev_pct=max_dev_pct)
                chosen_type = "40HQ"
                used_heuristic = True

            if solved_bins is None:
                # Keep transparent tail/underfilled bucket visible to planner instead of silently dropping orders
                if hq_load / hq_ref < 0.5 and strategy_code != "CLEAR_BACKLOG":
                    for ln in grp:
                        unassigned.append({
                            "po_nbr": ln.po_nbr,
                            "item_number": ln.item_number,
                            "destination": ln.destination,
                            "orig_qty": ln.orig_qty,
                            "reason": f"同港尾量不足半柜（约 {hq_load / hq_ref:.2f} 个 40HQ），建议暂留待下批拼柜或切换「存量全清」",
                        })
                else:
                    pairs = [(ln, ln.orig_qty) for ln in mains] + [(fl, fl.orig_qty) for fl in fillers]
                    unit = _build_unit(seq, "40GP" if (allow_40gp and hq_load / hq_ref < 0.88) else "40HQ", pairs, False, opts, pair_rules, ports_by_code)
                    unit.violations.append("当前偏差/锁定/物料上限约束下无法自动凑满整柜，已按原数生成待人工微调柜")
                    units.append(unit)
                    seq += 1
                continue

            # Flag POs distributed across >1 distinct container bin
            po_bin_indices: dict[str, set[int]] = {}
            for b_idx, b in enumerate(solved_bins):
                for idx in b:
                    po_bin_indices.setdefault(mains[idx].po_nbr, set()).add(b_idx)
            for po_nbr, bset in po_bin_indices.items():
                if len(bset) > 1:
                    split_pos.add(po_nbr)

            created_here: list[PlannedUnit] = []
            for b_idx, b in enumerate(solved_bins):
                pairs: list[tuple[OrderLineInput, int]] = []
                for idx, qty in b.items():
                    ln = mains[idx]
                    ln_flagged = OrderLineInput(**{**ln.__dict__, "needs_po_split": ln.needs_po_split or (ln.po_nbr in split_pos)})
                    pairs.append((ln_flagged, qty))
                if b_idx == len(solved_bins) - 1 and fillers:
                    for fl in fillers:
                        pairs.append((fl, fl.orig_qty))
                u = _build_unit(seq, chosen_type, pairs, len(pairs) == 1 and not pairs[0][0].is_accessory_filler, opts, pair_rules, ports_by_code)
                if used_heuristic and u.fill_status != "OPTIMAL":
                    u.violations.append("大批量快速均衡初排（建议缩小船期范围后精算，或行内微调）")
                created_here.append(u)
                units.append(u)
                seq += 1

            if any(u.requires_mini_approval for u in created_here):
                warnings.append(f"{factory_code}/{loading_port} 含需 Mini 书面 Approval 的特殊跨港拼柜，订舱前请留存审批邮件。")

        if split_pos:
            warnings.append(f"涉及大单拆多柜的 PO（建议评估是否拆分新 PO 号）：{', '.join(sorted(split_pos))}")

    for u in units:
        for it in u.items:
            k = f"{it.line.po_line_id or it.line.po_nbr}:{it.line.item_number}"
            planned_totals[k] = planned_totals.get(k, 0) + it.qty

    total_orig = sum(orig_totals.values()) or 1
    total_abs_delta = sum(abs(planned_totals.get(k, 0) - v) for k, v in orig_totals.items() if k in planned_totals)
    delta_pct = round((total_abs_delta / total_orig) * 100, 2)

    if any(u.touches_settled_po for u in units):
        warnings.append("本方案调整了已 Settle 订单数量，请通过系统生成「工厂彩贴变更联络函」留痕。")

    return SolvedPlan(
        strategy_code=strategy_code,
        strategy_label=strategy_label,
        capacity_mode=opts.capacity_mode,
        units=units,
        unassigned=unassigned,
        warnings=list(dict.fromkeys(warnings)),
        total_qty_delta_pct=delta_pct,
    )


def generate_three_plans(
    lines: list[OrderLineInput],
    opts: SolverOptions,
    pair_rules: list[PortPairRule],
    ports_by_code: dict[str, PortWarehouse],
) -> list[SolvedPlan]:
    """Produce 3 Pareto-distinct options: BALANCED, MIN_CHANGE (allows 40GP), and CLEAR_BACKLOG."""
    return [
        _solve_single_strategy(
            lines,
            strategy_code="BALANCED",
            strategy_label="方案 A · 均衡推荐",
            opts=opts,
            pair_rules=pair_rules,
            ports_by_code=ports_by_code,
            allow_40gp=False,
            max_dev_pct=opts.max_dev_pct,
            row_bonus_weight=420,
            allow_approval_pairs=True,
            include_settled=opts.include_settled,
        ),
        _solve_single_strategy(
            lines,
            strategy_code="MIN_CHANGE",
            strategy_label="方案 B · 最小改动（含 40GP）",
            opts=opts,
            pair_rules=pair_rules,
            ports_by_code=ports_by_code,
            allow_40gp=True,
            max_dev_pct=min(0.18, opts.max_dev_pct),
            row_bonus_weight=120,
            allow_approval_pairs=False,
            include_settled=False,
        ),
        _solve_single_strategy(
            lines,
            strategy_code="CLEAR_BACKLOG",
            strategy_label="方案 C · 存量全清",
            opts=opts,
            pair_rules=pair_rules,
            ports_by_code=ports_by_code,
            allow_40gp=False,
            max_dev_pct=max(0.50, opts.max_dev_pct),
            row_bonus_weight=320,
            allow_approval_pairs=True,
            include_settled=True,
        ),
    ]
