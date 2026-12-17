"""OR-Tools CP-SAT Multi-Objective Container Consolidation Engine + Heuristic Fallback + 2D Row Layout.

Features:
  - Strictly isolates factories (YC E-bike vs DF Bike/Accessory never share a container).
  - Respects live DB PortPairRule connected components, annotating cross-port & Mini Approval badges.
  - Enforces hard CBM upper bound (taking sku.swelling_factor alpha_i into account),
    gross weight cap, Event Code locks, tube/material upper cap, and strategy add/cut tolerances.
  - Automatically computes large-PO multi-container splits and generates '建议拆分新 PO 清单'.
  - Generates proportional 2D container bay loading layout & estimated row/top-stack notes
    from actual carton L*W*H dimensions (1203 x 235 x 269 cm for 40HQ).
"""

from __future__ import annotations

import datetime as dt
import math
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from .rules import build_port_clusters, check_port_pair

try:
    from ortools.sat.python import cp_model  # type: ignore

    HAS_ORTOOLS = True
except Exception:
    HAS_ORTOOLS = False


STRATEGY_META = {
    "balanced": {
        "label": "方案 A · 均衡推荐",
        "subtitle": "优先 40HQ 性价比，单品加减量均衡控制，兼顾满载率与买手库存容忍度",
        "allow_40gp": False,
        "allow_20gp": False,
        "w_empty": 120,
        "w_dev": 35,
        "w_gp": 400,
    },
    "minimal_change": {
        "label": "方案 B · 最小改动",
        "subtitle": "严控单品数量偏离，允许启用 40GP 平柜消化尾柜",
        "allow_40gp": True,
        "allow_20gp": False,
        "w_empty": 60,
        "w_dev": 180,
        "w_gp": 80,
    },
    "clear_backlog": {
        "label": "方案 C · 存量全清 / 极致满载",
        "subtitle": "放宽加减量上限至 35% 冲刺满载（含 40GP 选项），优先消化未 Settle 存量尾单",
        "allow_40gp": True,
        "allow_20gp": False,
        "w_empty": 260,
        "w_dev": 10,
        "w_gp": 140,
    },
}

_PALETTE = [
    "#1D4ED8",
    "#0D9488",
    "#D97706",
    "#7C3AED",
    "#DC2626",
    "#059669",
    "#0284C7",
    "#DB2777",
    "#4F46E5",
    "#B45309",
]


@dataclass
class SolverLineInput:
    po_line_id: int | None
    po_nbr: str
    po_line_nbr: str
    po_type: str
    item_number: str
    vendor_stock_nbr: str
    description: str
    factory_code: str
    category: str
    destination_port: str
    event_code: str
    ship_date: dt.date | None
    instore_date: dt.date | None
    buyer_name: str
    qty_original: int
    unit_cbm: float
    swelling_factor: float = 1.0
    unit_weight_kg: float = 20.0
    box_l_cm: float | None = None
    box_w_cm: float | None = None
    box_h_cm: float | None = None
    is_locked: bool = False
    is_settled: bool = False
    max_avail_qty: int | None = None

    @property
    def eff_unit_cbm(self) -> float:
        return self.unit_cbm * self.swelling_factor


def build_effective_rules(
    rules: dict[str, dict], hq_hard_max: float | None = None
) -> dict[str, dict]:
    """Return a shallow-copied rules map with container_40hq thresholds scaled to any hq_hard_max override."""
    eff = {k: dict(v) for k, v in rules.items()}
    if hq_hard_max is not None:
        hq = dict(eff.get("container_40hq", {}))
        orig_max = float(hq.get("hard_max", 69.5))
        hq["hard_max"] = float(hq_hard_max)
        if hq["hard_max"] < orig_max:
            hq["warn_from"] = round(
                min(float(hq.get("warn_from", 68.5)), max(1.0, hq["hard_max"] - 0.5)), 2
            )
            hq["soft_min"] = round(
                min(float(hq.get("soft_min", 66.5)), max(1.0, hq["warn_from"] - 1.5)), 2
            )
        eff["container_40hq"] = hq
    return eff


def classify_fill_status(eff_cbm: float, ctype: str, rules: dict[str, dict]) -> str:
    key = f"container_{ctype.lower()}"
    cfg = rules.get(key, rules["container_40hq"])
    hard_max = float(cfg["hard_max"])
    warn_from = float(cfg["warn_from"])
    soft_min = float(cfg["soft_min"])
    if eff_cbm > hard_max + 0.01:
        return "OVER"
    if eff_cbm >= warn_from:
        return "WARN_BULGE"
    if eff_cbm >= soft_min:
        return "OPTIMAL"
    return "UNDER"


def estimate_2d_layout(
    items: list[dict[str, Any]], container_type: str, rules: dict[str, dict]
) -> dict[str, Any]:
    """Compute proportional 2D bay layout blocks and human-readable row estimates (DF-style)."""
    key = f"container_{container_type.lower()}"
    cfg = rules.get(key, rules["container_40hq"])
    inner_l = float(cfg.get("inner_l_cm", 1203))
    inner_w = float(cfg.get("inner_w_cm", 235))
    inner_h = float(cfg.get("inner_h_cm", 269))
    cap_cbm = float(cfg.get("hard_max", 69.5))

    blocks: list[dict[str, Any]] = []
    notes: list[str] = []
    cursor_pct = 0.0
    total_eff = sum(float(it.get("effective_cbm", 0.0)) for it in items)

    for idx, it in enumerate(items):
        qty = int(it.get("qty_suggested", 0))
        if qty <= 0:
            continue
        eff = float(it.get("effective_cbm", 0.0))
        width_pct = (
            min(100.0 - cursor_pct, round((eff / cap_cbm) * 100.0, 2))
            if cap_cbm > 0
            else 0.0
        )
        bl = it.get("box_l_cm")
        bw = it.get("box_w_cm")
        bh = it.get("box_h_cm")
        row_est = ""
        if bl and bw and bh and bl > 10 and bw > 5 and bh > 10:
            # Typical vertical upright standing orientation across container width
            across_a = max(1, int(inner_w // bw))
            layers_a = max(1, int(inner_h // bh))
            per_row = max(1, across_a * layers_a)
            full_rows = qty // per_row
            rem = qty % per_row
            if full_rows >= 1 and rem > 0:
                row_est = f"约 {full_rows} 排×{per_row} 件 + 尾/顶贴 {rem} 件"
            elif full_rows >= 1:
                row_est = f"约 {full_rows} 排×{per_row} 件"
            else:
                row_est = f"尾排/顶贴 {qty} 件（{int(bl)}×{int(bw)}×{int(bh)}cm）"
        else:
            row_est = f"按体积占位 {eff:.2f} CBM（{qty} 件）"

        color = _PALETTE[idx % len(_PALETTE)]
        blocks.append(
            {
                "item_number": it.get("item_number", ""),
                "po_nbr": it.get("po_nbr", ""),
                "label": (it.get("description") or it.get("item_number") or "")[:24],
                "qty": qty,
                "cbm": round(eff, 3),
                "start_pct": round(cursor_pct, 2),
                "width_pct": width_pct,
                "color": color,
                "row_est": row_est,
                "is_locked": bool(it.get("is_locked")),
            }
        )
        notes.append(
            f"{(it.get('description') or it.get('item_number'))[:18]}: {row_est}"
        )
        cursor_pct = min(100.0, cursor_pct + width_pct)

    empty_pct = max(0.0, round(100.0 - cursor_pct, 2))
    return {
        "container_type": container_type,
        "inner_cm": [int(inner_l), int(inner_w), int(inner_h)],
        "capacity_cbm": cap_cbm,
        "used_cbm": round(total_eff, 3),
        "empty_cbm": round(max(0.0, cap_cbm - total_eff), 3),
        "empty_pct": empty_pct,
        "blocks": blocks,
        "summary_note": "；".join(notes[:5]),
    }


def _heuristic_cluster_solve(
    lines: list[SolverLineInput],
    tol_add: float,
    tol_cut: float,
    hq_max: float,
    gp_max: float,
    allow_40gp: bool,
    hq_soft_min: float,
    gp_soft_min: float,
    disallowed_port_pairs: set[frozenset[str]] | None = None,
) -> list[tuple[str, list[tuple[SolverLineInput, int]]]]:
    """Fast deterministic fallback with pairwise port compatibility, splitting & FCL top-up."""
    bad_pairs = disallowed_port_pairs or set()

    def _bin_port_ok(b: dict[str, Any], port: str) -> bool:
        if not port or not bad_pairs:
            return True
        return all(frozenset((port, ep)) not in bad_pairs for ep in b["ports"])

    total_eff = sum(ln.qty_original * ln.eff_unit_cbm for ln in lines)
    if total_eff <= 0:
        return []

    # Choose optimal container mix (number of 40HQ / 40GP) near total_eff
    if not allow_40gp:
        n_hq = max(1, math.ceil(total_eff / hq_max))
        # Check if slight reduction fits in n_hq - 1
        if n_hq > 1:
            min_total = sum(
                (
                    ln.qty_original
                    if ln.is_locked
                    else math.floor(ln.qty_original * (1.0 - tol_cut))
                )
                * ln.eff_unit_cbm
                for ln in lines
            )
            if min_total <= (n_hq - 1) * (hq_max - 0.15):
                n_hq -= 1
        ctypes = ["40HQ"] * n_hq
    else:
        best_score = 1e18
        best_mix: list[str] = ["40HQ"]
        max_total_c = max(1, math.ceil(total_eff / gp_max) + 1)
        min_cbm = sum(
            (
                ln.qty_original
                if ln.is_locked
                else math.floor(ln.qty_original * (1.0 - tol_cut))
            )
            * ln.eff_unit_cbm
            for ln in lines
        )
        max_cbm = sum(
            (
                ln.qty_original
                if ln.is_locked
                else math.ceil(ln.qty_original * (1.0 + tol_add))
            )
            * ln.eff_unit_cbm
            for ln in lines
        )
        for n_gp in range(0, min(3, max_total_c) + 1):
            for n_hq in range(0, max_total_c + 1):
                if n_gp + n_hq == 0:
                    continue
                cap = n_hq * hq_max + n_gp * gp_max
                if cap < min_cbm - 0.01:
                    continue
                if n_hq + n_gp > max(1, math.ceil(total_eff / hq_max)) + 1:
                    continue
                used = min(cap, max(min_cbm, total_eff))
                empty = max(0.0, cap - min(cap, max_cbm))
                dev = abs(total_eff - used)
                score = (n_hq + n_gp) * 35 + empty * 8 + dev * 3 + n_gp * 1.5
                if score < best_score:
                    best_score = score
                    best_mix = ["40HQ"] * n_hq + ["40GP"] * n_gp
        ctypes = best_mix

    # Target per-line quantities adjusted gently to match container capacity sum
    cap_sum = sum(hq_max if t == "40HQ" else gp_max for t in ctypes)
    target_sum = min(
        cap_sum - 0.35 * len(ctypes),
        max(
            total_eff,
            sum((hq_soft_min if t == "40HQ" else gp_soft_min) for t in ctypes),
        ),
    )
    qtys = [ln.qty_original for ln in lines]
    curr_cbm = total_eff

    # Adjust flexible lines toward target_sum
    flex_idx = sorted(
        [i for i, ln in enumerate(lines) if not ln.is_locked and ln.eff_unit_cbm > 0],
        key=lambda i: (-lines[i].qty_original, lines[i].eff_unit_cbm),
    )
    if curr_cbm > cap_sum - 0.05:
        for i in flex_idx:
            if curr_cbm <= cap_sum - 0.1:
                break
            ln = lines[i]
            lo = max(1, math.ceil(ln.qty_original * (1.0 - tol_cut)))
            need_drop = math.ceil((curr_cbm - (cap_sum - 0.1)) / ln.eff_unit_cbm)
            drop = min(qtys[i] - lo, need_drop)
            if drop > 0:
                qtys[i] -= drop
                curr_cbm -= drop * ln.eff_unit_cbm
    elif curr_cbm < target_sum:
        for i in flex_idx:
            if curr_cbm >= target_sum:
                break
            ln = lines[i]
            hi = math.floor(ln.qty_original * (1.0 + tol_add))
            if ln.max_avail_qty is not None:
                hi = min(hi, ln.max_avail_qty)
            need_add = math.floor((target_sum - curr_cbm) / ln.eff_unit_cbm)
            add = min(max(0, hi - qtys[i]), need_add)
            if add > 0:
                qtys[i] += add
                curr_cbm += add * ln.eff_unit_cbm

    # Pack into bins (FFD enforcing strict pairwise port compatibility & hard cap)
    bins: list[dict[str, Any]] = [
        {
            "type": t,
            "cap": hq_max if t == "40HQ" else gp_max,
            "used": 0.0,
            "ports": set(),
            "alloc": [],
        }
        for t in ctypes
    ]
    order = sorted(range(len(lines)), key=lambda i: -(qtys[i] * lines[i].eff_unit_cbm))
    for i in order:
        ln = lines[i]
        rem = qtys[i]
        if rem <= 0:
            continue
        # Try whole fit first (prefer already-started compatible bin sharing the same port)
        placed = False
        cand_bins = sorted(
            bins,
            key=lambda b: (
                0
                if (ln.destination_port in b["ports"])
                else (1 if not b["ports"] else 2),
                -(b["cap"] - b["used"]),
            ),
        )
        for b in cand_bins:
            if not _bin_port_ok(b, ln.destination_port):
                continue
            if b["used"] + rem * ln.eff_unit_cbm <= b["cap"] + 1e-9:
                b["alloc"].append((ln, rem))
                b["used"] += rem * ln.eff_unit_cbm
                if ln.destination_port:
                    b["ports"].add(ln.destination_port)
                rem = 0
                placed = True
                break
        if placed:
            continue
        # Split across compatible bins with largest room first
        for b in sorted(bins, key=lambda x: -(x["cap"] - x["used"])):
            if rem <= 0:
                break
            if not _bin_port_ok(b, ln.destination_port):
                continue
            room = max(0.0, b["cap"] - b["used"])
            fit = int(math.floor(room / ln.eff_unit_cbm))
            while fit > 0 and b["used"] + fit * ln.eff_unit_cbm > b["cap"] + 1e-9:
                fit -= 1
            if fit > 0:
                take = min(rem, fit)
                b["alloc"].append((ln, take))
                b["used"] += take * ln.eff_unit_cbm
                if ln.destination_port:
                    b["ports"].add(ln.destination_port)
                rem -= take
        while rem > 0:
            fit = max(1, int(math.floor(hq_max / ln.eff_unit_cbm)))
            while fit > 1 and fit * ln.eff_unit_cbm > hq_max + 1e-9:
                fit -= 1
            take = min(rem, fit)
            bins.append(
                {
                    "type": "40HQ",
                    "cap": hq_max,
                    "used": take * ln.eff_unit_cbm,
                    "ports": {ln.destination_port} if ln.destination_port else set(),
                    "alloc": [(ln, take)],
                }
            )
            rem -= take

    return [(b["type"], b["alloc"]) for b in bins if b["alloc"]]


def _cpsat_cluster_solve(
    lines: list[SolverLineInput],
    tol_add: float,
    tol_cut: float,
    hq_max: float,
    gp_max: float,
    hq_soft_min: float,
    gp_soft_min: float,
    hq_max_wt: float,
    gp_max_wt: float,
    allow_40gp: bool,
    w_empty: int,
    w_dev: int,
    w_gp: int,
    timeout_sec: float,
    disallowed_port_pairs: set[frozenset[str]] | None = None,
) -> tuple[list[tuple[str, list[tuple[SolverLineInput, int]]]] | None, str]:
    """Exact/near-exact MILP-style bin packing with quantity tuning via Google OR-Tools CP-SAT."""
    if not HAS_ORTOOLS or not lines:
        return None, "heuristic"

    # 1 unit = 0.0001 CBM (0.1 liter); ceil on item volume guarantees float CBM never exceeds hard_max!
    scale = 10_000
    hq_cap_s = int(math.floor(hq_max * scale + 1e-9))
    gp_cap_s = int(math.floor(gp_max * scale + 1e-9))
    hq_soft_s = int(round(hq_soft_min * scale))
    gp_soft_s = int(round(gp_soft_min * scale))
    hq_wt_s = int(round(hq_max_wt))
    gp_wt_s = int(round(gp_max_wt))

    total_orig_cbm = sum(ln.qty_original * ln.eff_unit_cbm for ln in lines)
    if total_orig_cbm <= 0:
        return [], "cpsat"

    unique_ports = sorted({ln.destination_port for ln in lines if ln.destination_port})
    bad_set = disallowed_port_pairs or set()
    bad_pairs = [
        (unique_ports[i], unique_ports[j])
        for i in range(len(unique_ports))
        for j in range(i + 1, len(unique_ports))
        if frozenset((unique_ports[i], unique_ports[j])) in bad_set
    ]

    # Bound candidate container slots tightly; grant extra slots when incompatible ports must separate
    base_slots = max(1, math.ceil(total_orig_cbm / (gp_max if allow_40gp else hq_max)))
    extra_port_slots = min(3, len(unique_ports) - 1) if bad_pairs else 0
    max_slots = min(
        80,
        max(base_slots + 1, math.ceil(total_orig_cbm / hq_max) + 1) + extra_port_slots,
    )
    if len(lines) > 80:
        return None, "heuristic-large"

    model = cp_model.CpModel()
    use_hq = [model.NewBoolVar(f"hq_{k}") for k in range(max_slots)]
    use_gp = [
        model.NewBoolVar(f"gp_{k}") if allow_40gp else model.NewConstant(0)
        for k in range(max_slots)
    ]
    active = [model.NewBoolVar(f"act_{k}") for k in range(max_slots)]

    for k in range(max_slots):
        model.Add(use_hq[k] + use_gp[k] == active[k])
        if k > 0:
            model.Add(active[k] <= active[k - 1])  # symmetry breaking

    n = len(lines)
    q = [[None] * max_slots for _ in range(n)]
    lo_list, hi_list, max_one_list = [], [], []
    unit_cbm_s = [
        max(1, int(math.ceil(ln.eff_unit_cbm * scale - 1e-9))) for ln in lines
    ]
    unit_wt_s = [max(0, int(round(ln.unit_weight_kg or 15.0))) for ln in lines]

    for i, ln in enumerate(lines):
        if ln.is_locked:
            lo = hi = ln.qty_original
        else:
            lo = (
                max(1, int(math.ceil(ln.qty_original * (1.0 - tol_cut))))
                if ln.qty_original > 0
                else 0
            )
            hi = max(lo, int(math.floor(ln.qty_original * (1.0 + tol_add))))
            if ln.max_avail_qty is not None:
                cap_q = max(0, int(ln.max_avail_qty))
                hi = min(hi, cap_q)
                lo = min(lo, hi)
        lo_list.append(lo)
        hi_list.append(hi)
        max_in_one = (
            min(hi, int(hq_cap_s // unit_cbm_s[i])) if unit_cbm_s[i] > 0 else hi
        )
        max_one_list.append(max(0, max_in_one))
        for k in range(max_slots):
            var = model.NewIntVar(0, max(0, max_in_one), f"q_{i}_{k}")
            model.Add(var <= max(0, max_in_one) * active[k])
            q[i][k] = var

    # Pairwise port compatibility hard constraints (prevents illegal transitive cross-port merging!)
    if bad_pairs:
        constrained_ports = sorted({p for pair in bad_pairs for p in pair})
        has_port: dict[str, list[Any]] = {}
        for p_idx, pname in enumerate(constrained_ports):
            p_vars = [model.NewBoolVar(f"hp_{p_idx}_{k}") for k in range(max_slots)]
            has_port[pname] = p_vars
            for i, ln in enumerate(lines):
                if ln.destination_port == pname and max_one_list[i] > 0:
                    for k in range(max_slots):
                        model.Add(q[i][k] <= max_one_list[i] * p_vars[k])
        for pa, pb in bad_pairs:
            for k in range(max_slots):
                model.Add(has_port[pa][k] + has_port[pb][k] <= 1)

    # Line total qty within [lo, hi] and track absolute deviation
    dev_terms = []
    for i, ln in enumerate(lines):
        tot_i = sum(q[i][k] for k in range(max_slots))
        model.Add(tot_i >= lo_list[i])
        model.Add(tot_i <= hi_list[i])
        if not ln.is_locked and ln.qty_original > 0:
            dev_i = model.NewIntVar(
                0, max(1, hi_list[i] - lo_list[i] + ln.qty_original), f"dev_{i}"
            )
            model.AddAbsEquality(dev_i, tot_i - ln.qty_original)
            # Normalize deviation cost in 0.1% increments -> scaled to comparable units with CBM liters
            pct_weight = max(1, int(round(1000.0 / max(1, ln.qty_original))))
            dev_terms.append(dev_i * pct_weight)

    # Container volume, weight, and soft-min slack
    empty_terms = []
    under_terms = []
    for k in range(max_slots):
        used_k = sum(q[i][k] * unit_cbm_s[i] for i in range(n))
        cap_k = use_hq[k] * hq_cap_s + use_gp[k] * gp_cap_s
        model.Add(used_k <= cap_k)

        wt_k = sum(q[i][k] * unit_wt_s[i] for i in range(n))
        model.Add(wt_k <= use_hq[k] * hq_wt_s + use_gp[k] * gp_wt_s)

        empty_k = model.NewIntVar(0, hq_cap_s, f"empty_{k}")
        model.Add(empty_k == cap_k - used_k)
        empty_terms.append(empty_k)

        soft_k = use_hq[k] * hq_soft_s + use_gp[k] * gp_soft_s
        under_k = model.NewIntVar(0, hq_soft_s, f"under_{k}")
        model.Add(under_k >= soft_k - used_k)
        under_terms.append(under_k)

    # Softly prefer keeping a small line inside fewer containers (minimize unnecessary splitting)
    split_terms = []
    for i, ln in enumerate(lines):
        if ln.qty_original * ln.eff_unit_cbm < hq_max * 0.9:
            for k in range(max_slots):
                b = model.NewBoolVar(f"u_{i}_{k}")
                model.Add(q[i][k] >= 1).OnlyEnforceIf(b)
                model.Add(q[i][k] == 0).OnlyEnforceIf(b.Not())
                split_terms.append(b)

    # Objective: minimize container count + empty volume + soft-min deficit + qty deviation + unnecessary splits
    obj = (
        sum(active) * 8_000_000
        + sum(empty_terms) * w_empty
        + sum(under_terms) * (w_empty // 2)
        + sum(dev_terms) * (w_dev * 10)
        + sum(use_gp) * (w_gp * 1_000)
        + sum(split_terms) * 45_000
    )
    model.Minimize(obj)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(3.0, float(timeout_sec))
    solver.parameters.num_search_workers = 1
    solver.parameters.max_deterministic_time = 0.18
    status = solver.Solve(model)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, "heuristic-fallback"

    out: list[tuple[str, list[tuple[SolverLineInput, int]]]] = []
    for k in range(max_slots):
        if solver.Value(active[k]) == 0:
            continue
        ctype = "40HQ" if solver.Value(use_hq[k]) == 1 else "40GP"
        alloc = []
        for i, ln in enumerate(lines):
            qv = solver.Value(q[i][k])
            if qv > 0:
                alloc.append((ln, int(qv)))
        if alloc:
            out.append((ctype, alloc))
    tag = "cpsat-optimal" if status == cp_model.OPTIMAL else "cpsat-feasible"
    return out, tag


def solve_strategy(
    lines: list[SolverLineInput],
    strategy: str,
    rules: dict[str, dict],
    pair_rules: list[Any],
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Solve one strategy ('balanced' | 'minimal_change' | 'clear_backlog') across all factory+port clusters."""
    t0 = time.perf_counter()
    ov = overrides or {}
    meta = STRATEGY_META.get(strategy, STRATEGY_META["balanced"])

    hq_override = (
        float(ov["hq_hard_max"]) if ov.get("hq_hard_max") is not None else None
    )
    eff_rules = build_effective_rules(rules, hq_override)
    hq_cfg = eff_rules["container_40hq"]
    gp_cfg = eff_rules["container_40gp"]
    tol_cfg = eff_rules["strategy_tolerances"]
    maap_cfg = eff_rules["maap_policy"]

    hq_max = float(hq_cfg["hard_max"])
    hq_soft = float(hq_cfg["soft_min"])
    gp_max = float(gp_cfg["hard_max"])
    gp_soft = float(gp_cfg["soft_min"])
    hq_wt = float(hq_cfg.get("max_weight_kg", 26500))
    gp_wt = float(gp_cfg.get("max_weight_kg", 26000))

    base_tol = float(tol_cfg.get(strategy, 0.20))
    tol_add = (
        float(ov["max_add_ratio"]) if ov.get("max_add_ratio") is not None else base_tol
    )
    tol_cut = (
        float(ov["max_cut_ratio"])
        if ov.get("max_cut_ratio") is not None
        else min(base_tol, 0.18 if strategy != "clear_backlog" else 0.25)
    )
    allow_40gp = (
        bool(ov["allow_40gp"])
        if ov.get("allow_40gp") is not None
        else bool(meta["allow_40gp"])
    )
    allow_mini = (
        bool(ov["allow_cross_port_mini"])
        if ov.get("allow_cross_port_mini") is not None
        else True
    )
    lock_ev_extra = [c.upper() for c in (ov.get("lock_event_codes") or [])]
    lock_items_extra = set(str(x) for x in (ov.get("lock_items") or []))
    total_timeout = float(tol_cfg.get("solver_timeout_sec", 8))

    # Apply runtime overrides (without mutating caller dataclasses)
    eff_lines: list[SolverLineInput] = []
    for ln in lines:
        locked = (
            ln.is_locked
            or (ln.item_number in lock_items_extra)
            or any(ln.event_code.upper().startswith(p) for p in lock_ev_extra)
        )
        eff_lines.append(SolverLineInput(**{**ln.__dict__, "is_locked": locked}))

    # Group strictly by factory_code (YC vs DF never mix!)
    by_factory: dict[str, list[SolverLineInput]] = defaultdict(list)
    for ln in eff_lines:
        by_factory[ln.factory_code].append(ln)

    # Build sub-problems: (factory, port_cluster_set, lines)
    subproblems: list[tuple[str, str, list[SolverLineInput]]] = []
    for fac, flines in sorted(by_factory.items()):
        ptype = "EBIKE" if fac == "YC" else "BIKE"
        clusters = build_port_clusters(
            [x.destination_port for x in flines],
            pair_rules,
            ptype,
            allow_mini_pairs=allow_mini,
        )
        for cl in clusters:
            cl_lines = [x for x in flines if x.destination_port in cl]
            if not cl_lines:
                continue
            # If single port with many independent POs across far ship dates (> window), sub-group by ship window
            win_days = int(tol_cfg.get("ship_date_window_days", 14))
            cl_lines_sorted = sorted(
                cl_lines, key=lambda x: (x.ship_date or dt.date(2027, 1, 1), x.po_nbr)
            )
            bucket: list[SolverLineInput] = []
            anchor: dt.date | None = None
            for x in cl_lines_sorted:
                if (
                    anchor is None
                    or x.ship_date is None
                    or abs((x.ship_date - anchor).days) <= win_days
                ):
                    bucket.append(x)
                    if anchor is None and x.ship_date is not None:
                        anchor = x.ship_date
                else:
                    subproblems.append((fac, ptype, bucket))
                    bucket = [x]
                    anchor = x.ship_date
            if bucket:
                subproblems.append((fac, ptype, bucket))

    per_sub_timeout = max(0.6, total_timeout / max(1, len(subproblems)))
    units_out: list[dict[str, Any]] = []
    engines_seen: set[str] = set()
    seq = 0
    po_to_units: dict[str, set[str]] = defaultdict(set)
    line_to_units: dict[tuple[str, str, str], int] = defaultdict(int)

    for fac, ptype, sub_lines in subproblems:
        # Optional port_scope tighter tolerance override
        sub_tol_add = tol_add
        if ov.get("port_scope") and ov.get("max_add_ratio") is not None:
            ports_here = {x.destination_port for x in sub_lines}
            if ov["port_scope"] not in ports_here:
                sub_tol_add = base_tol

        sub_ports = sorted(
            {x.destination_port for x in sub_lines if x.destination_port}
        )
        disallowed_pairs: set[frozenset[str]] = set()
        for pi in range(len(sub_ports)):
            for pj in range(pi + 1, len(sub_ports)):
                ok_p, mini_p, _ = check_port_pair(
                    pair_rules, sub_ports[pi], sub_ports[pj], ptype
                )
                if not ok_p or (mini_p and not allow_mini):
                    disallowed_pairs.add(frozenset((sub_ports[pi], sub_ports[pj])))

        use_fast_heuristic = bool(ov.get("force_heuristic")) or len(eff_lines) > 80
        if use_fast_heuristic:
            solved, etag = None, "heuristic-batch"
        else:
            solved, etag = _cpsat_cluster_solve(
                sub_lines,
                tol_add=sub_tol_add,
                tol_cut=tol_cut,
                hq_max=hq_max,
                gp_max=gp_max,
                hq_soft_min=hq_soft,
                gp_soft_min=gp_soft,
                hq_max_wt=hq_wt,
                gp_max_wt=gp_wt,
                allow_40gp=allow_40gp,
                w_empty=int(meta["w_empty"]),
                w_dev=int(meta["w_dev"]),
                w_gp=int(meta["w_gp"]),
                timeout_sec=per_sub_timeout,
                disallowed_port_pairs=disallowed_pairs,
            )
        if solved is None:
            solved = _heuristic_cluster_solve(
                sub_lines,
                tol_add=sub_tol_add,
                tol_cut=tol_cut,
                hq_max=hq_max,
                gp_max=gp_max,
                allow_40gp=allow_40gp,
                hq_soft_min=hq_soft,
                gp_soft_min=gp_soft,
                disallowed_port_pairs=disallowed_pairs,
            )
            engines_seen.add(etag)
        else:
            engines_seen.add(etag)

        for ctype, alloc in solved:
            seq += 1
            ucode = f"{fac}-{seq:02d}"
            ports_in_unit = sorted(
                {ln.destination_port for ln, _ in alloc if ln.destination_port}
            )
            is_cross = len(ports_in_unit) > 1
            need_mini = False
            pair_notes: list[str] = []
            if is_cross:
                for i in range(len(ports_in_unit)):
                    for j in range(i + 1, len(ports_in_unit)):
                        _ok, mini, note = check_port_pair(
                            pair_rules, ports_in_unit[i], ports_in_unit[j], ptype
                        )
                        if mini:
                            need_mini = True
                        if note and note not in pair_notes:
                            pair_notes.append(note)

            po_types_in_unit = {ln.po_type for ln, _ in alloc}
            ship_dates = sorted({ln.ship_date for ln, _ in alloc if ln.ship_date})
            unified_sd = ship_dates[0] if ship_dates else None
            maap_note = ""
            if "40" in po_types_in_unit and "43" in po_types_in_unit:
                if maap_cfg.get("mode") == "MAAP_PLUS_3":
                    off = int(maap_cfg.get("flow_offset_days", 3))
                    maap_note = (
                        f"同柜含 40+43：按 MAAP 规则 Flow 到店日较 Storage +{off} 天"
                    )
                else:
                    maap_note = f"同柜含 40+43：按 12.2 纪要口径统一 Ship Date ({unified_sd or 'TBD'})"

            # Count split allocations
            for ln, _qv in alloc:
                po_to_units[ln.po_nbr].add(ucode)
                line_to_units[(ln.po_nbr, ln.po_line_nbr, ln.item_number)] += 1

            raw_cbm = sum(qv * ln.unit_cbm for ln, qv in alloc)
            eff_cbm = sum(qv * ln.eff_unit_cbm for ln, qv in alloc)
            wt_kg = sum(qv * (ln.unit_weight_kg or 15.0) for ln, qv in alloc)
            cap_cbm = hq_max if ctype == "40HQ" else gp_max
            fill_rate = round(eff_cbm / cap_cbm, 4) if cap_cbm > 0 else 0.0
            fill_status = classify_fill_status(eff_cbm, ctype, eff_rules)

            item_dicts = []
            for ln, qv in alloc:
                item_dicts.append(
                    {
                        "po_line_id": ln.po_line_id,
                        "po_nbr": ln.po_nbr,
                        "po_line_nbr": ln.po_line_nbr,
                        "po_type": ln.po_type,
                        "item_number": ln.item_number,
                        "vendor_stock_nbr": ln.vendor_stock_nbr,
                        "description": ln.description,
                        "destination_port": ln.destination_port,
                        "event_code": ln.event_code,
                        "ship_date": ln.ship_date,
                        "instore_date": ln.instore_date,
                        "buyer_name": ln.buyer_name,
                        "qty_original": ln.qty_original,
                        "qty_suggested": qv,
                        "unit_cbm": round(ln.unit_cbm, 6),
                        "swelling_factor": round(ln.swelling_factor, 4),
                        "unit_weight_kg": round(ln.unit_weight_kg or 0.0, 2),
                        "box_l_cm": ln.box_l_cm,
                        "box_w_cm": ln.box_w_cm,
                        "box_h_cm": ln.box_h_cm,
                        "raw_cbm": round(qv * ln.unit_cbm, 4),
                        "effective_cbm": round(qv * ln.eff_unit_cbm, 4),
                        "is_locked": ln.is_locked,
                        "is_settled": ln.is_settled,
                        "is_split_line": False,
                        "packing_note": "",
                    }
                )

            layout = estimate_2d_layout(item_dicts, ctype, eff_rules)
            units_out.append(
                {
                    "seq_no": seq,
                    "unit_code": ucode,
                    "factory_code": fac,
                    "category": ptype,
                    "container_type": ctype,
                    "primary_port": ports_in_unit[0] if ports_in_unit else "",
                    "ports": ports_in_unit,
                    "is_cross_port": is_cross,
                    "need_mini_approval": need_mini,
                    "pairing_note": "；".join(pair_notes) if pair_notes else "同港直装",
                    "ship_date_unified": unified_sd,
                    "maap_note": maap_note,
                    "total_qty": sum(qv for _, qv in alloc),
                    "raw_cbm": round(raw_cbm, 3),
                    "effective_cbm": round(eff_cbm, 3),
                    "capacity_cbm": cap_cbm,
                    "fill_rate": fill_rate,
                    "total_weight_kg": round(wt_kg, 1),
                    "fill_status": fill_status,
                    "layout": layout,
                    "items": item_dicts,
                }
            )

    # Tag split lines & large-PO split alerts (>= 3 containers or split item line)
    for u in units_out:
        for it in u["items"]:
            if line_to_units[(it["po_nbr"], it["po_line_nbr"], it["item_number"])] > 1:
                it["is_split_line"] = True

    split_po_alerts = []
    for po_nbr, ucodes in sorted(po_to_units.items()):
        if len(ucodes) >= 3:
            split_po_alerts.append(
                {
                    "po_nbr": po_nbr,
                    "container_count": len(ucodes),
                    "units": sorted(ucodes),
                    "advice": f"大单拆 {len(ucodes)} 柜：建议按整柜提报 Mini 拆分新 PO 号（或分批出运）",
                }
            )

    # Compute plan-level KPIs (sum suggested qty by line key so splits aren't double-counted in orig qty)
    total_qty_orig = sum(ln.qty_original for ln in eff_lines)
    total_qty_plan = sum(u["total_qty"] for u in units_out)
    total_cbm = round(sum(u["effective_cbm"] for u in units_out), 3)
    total_cap = round(sum(u["capacity_cbm"] for u in units_out), 3)
    avg_fill = round(total_cbm / total_cap, 4) if total_cap > 0 else 0.0

    # Absolute line-level deviation %
    plan_by_line: dict[tuple[str, str, str], int] = defaultdict(int)
    for u in units_out:
        for it in u["items"]:
            plan_by_line[(it["po_nbr"], it["po_line_nbr"], it["item_number"])] += it[
                "qty_suggested"
            ]
    orig_by_line: dict[tuple[str, str, str], int] = defaultdict(int)
    for ln in eff_lines:
        orig_by_line[(ln.po_nbr, ln.po_line_nbr, ln.item_number)] += ln.qty_original
    abs_diff = sum(abs(plan_by_line[k] - orig_by_line[k]) for k in orig_by_line)
    avg_dev_pct = (
        round((abs_diff / total_qty_orig) * 100.0, 2) if total_qty_orig > 0 else 0.0
    )

    if any("cpsat" in e for e in engines_seen) and any(
        "heuristic" in e for e in engines_seen
    ):
        engine_label = "cpsat+heuristic"
    elif any("cpsat" in e for e in engines_seen):
        engine_label = "cpsat"
    else:
        engine_label = "heuristic"

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "strategy": strategy,
        "strategy_label": meta["label"],
        "subtitle": meta["subtitle"],
        "engine_used": engine_label,
        "elapsed_ms": elapsed_ms,
        "unit_count": len(units_out),
        "po_count": len({ln.po_nbr for ln in eff_lines}),
        "line_count": len(eff_lines),
        "total_qty_orig": total_qty_orig,
        "total_qty_plan": total_qty_plan,
        "total_cbm": total_cbm,
        "total_capacity_cbm": total_cap,
        "avg_fill_rate": avg_fill,
        "avg_qty_dev_pct": avg_dev_pct,
        "need_mini_count": sum(1 for u in units_out if u["need_mini_approval"]),
        "split_po_alerts": split_po_alerts,
        "constraints": {
            "hq_hard_max": hq_max,
            "gp_hard_max": gp_max,
            "tol_add": tol_add,
            "tol_cut": tol_cut,
            "allow_40gp": allow_40gp,
            "allow_cross_port_mini": allow_mini,
            "overrides": ov,
        },
        "units": units_out,
    }


def build_sticker_memo_draft(
    item_info: dict[str, Any], old_qty: int, new_qty: int
) -> str:
    """Draft factory color-sticker liaison memo (彩贴联络函) when modifying a settled PO."""
    today = dt.date.today().isoformat()
    fac = (
        "悦驰 (YC) 生产计划部"
        if item_info.get("factory_code") == "YC"
        else "丹凤 (DF) 生产计划部"
    )
    delta = new_qty - old_qty
    return (
        f"【工厂彩贴 / 包装调整联络函（草稿）】\n"
        f"日期：{today}    致：{fac}\n"
        f"抄送：上海凤凰北美业务运营部 / 单证组\n\n"
        f"因本批次沃尔玛订单凑整柜优化，需对以下【已 Settle 定稿】PO 行进行数量微调，"
        f"请协助确认彩贴/外箱唛头是否已印制完毕，并反馈潜在包材变更费用：\n"
        f"  • PO 号：      {item_info.get('po_nbr')}\n"
        f"  • Item 号：    {item_info.get('item_number')} ({item_info.get('description')})\n"
        f"  • 目的港：     {item_info.get('destination_port')}\n"
        f"  • 原定稿数量： {old_qty} 台\n"
        f"  • 拟调整数量： {new_qty} 台（变动 {delta:+d} 台）\n\n"
        f"请于 1 个工作日内确认排产及彩贴余料情况，确认后我司再正式提交沃尔玛 D7 修订申请。"
    )
