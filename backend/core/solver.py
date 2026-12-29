from collections import defaultdict
from copy import deepcopy
from datetime import date, timedelta

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from .batch_lock import summary
from .engines.rules import load_rules_map
from .engines.solver import SolverLineInput, solve_strategy
from .models import FactoryReturnLine, Plan, PoLine, PortPairRule, SkuMaster
from .rbac import DOC, MINI, OPS, get, require


def solve(
    db,
    role,
    batch_id,
    mode="new_order",
    inventory=None,
    delay_days=0,
    port_fee=0,
    soft=66.5,
    warn=68.5,
    hard=69.5,
):
    require(role, OPS, MINI, *DOC)
    b = get(db, role, batch_id)
    stock = dict(inventory or {})
    if (
        mode not in ("new_order", "refit")
        or not 1 < soft <= warn <= hard <= 80
        or not 0 <= delay_days <= 365
        or any(type(v) != int or v < 0 for v in stock.values())
    ):
        raise HTTPException(422, "请检查模式、库存或柜容")
    if mode == "refit" and not stock and not delay_days:
        raise HTTPException(422, "重算需提供库存或延期天数")
    rules = deepcopy(load_rules_map(db))
    rules["container_40hq"].update(soft_min=soft, warn_from=warn, hard_max=hard)
    lines = []
    returns = {
        (r.po_nbr, r.item_number): r.factory_qty for r in db.query(FactoryReturnLine)
    }
    comparison = []
    held = 0
    unpriced = 0
    for item in b.lines:
        x = db.get(PoLine, item["line_id"])
        sku = db.get(SkuMaster, x.sku_id) if x.sku_id else None
        if not x.unit_cbm or not sku:
            raise HTTPException(409, "缺体积行须先修复")
        n = item["qty"]
        limit = None
        if mode == "refit":
            available = stock.get(item["sku"], n)
            limit = n = min(n, available)
            stock[item["sku"]] = available - n
        held += (item["qty"] - n if inventory else n) * (sku.invoice_price_rmb or 0)
        if not sku.invoice_price_rmb:
            unpriced += 1
        factory_qty = returns.get((item["po"], item["sku"]))
        comparison.append(
            dict(
                po=item["po"],
                sku=item["sku"],
                factory_qty=factory_qty,
                available=n,
                deferred=item["qty"] - n,
                unit_cbm=x.unit_cbm,
            )
        )
        if not n:
            continue
        lines.append(
            SolverLineInput(
                x.id,
                x.po_nbr,
                x.po_line_nbr,
                x.po_type,
                x.item_number,
                x.vendor_stock_nbr,
                x.description,
                x.factory_code,
                x.category,
                x.destination_port,
                x.event_code,
                x.ship_date_latest + timedelta(days=delay_days if not inventory else 0),
                x.instore_date_latest,
                x.buyer_name,
                n,
                x.unit_cbm,
                sku.swelling_factor or 1,
                sku.gross_weight_kg or 18,
                sku.box_l_cm,
                sku.box_w_cm,
                sku.box_h_cm,
                x.is_locked,
                x.is_settled,
                limit,
            )
        )
    if not lines:
        raise HTTPException(409, "库存不足，全部待延期")
    options = []
    for strategy, label in [
        ("balanced", "均衡推荐"),
        ("minimal_change", "最小改动"),
        ("clear_backlog", "存量全清"),
    ]:
        ov = dict(allow_40gp=False, force_heuristic=len(lines) > 80)
        if mode == "refit" or strategy == "minimal_change":
            ov["max_add_ratio"] = 0
        if strategy in ("minimal_change", "clear_backlog"):
            ov["max_cut_ratio"] = 0
        if strategy == "clear_backlog" and mode == "refit":
            ov["max_add_ratio"] = 0
        if strategy == "minimal_change" and hard >= 58.5:
            ov["allow_40gp"] = True
        res = jsonable_encoder(
            solve_strategy(lines, strategy, rules, db.query(PortPairRule).all(), ov)
        )
        totals = defaultdict(int)
        for u in res["units"]:
            if u["effective_cbm"] > u["capacity_cbm"]:
                raise HTTPException(409, "超容")
            for i in u["items"]:
                totals[i["po_line_id"]] += i["qty_suggested"]
        res.update(
            label=label,
            delay_days=delay_days,
            port_fee=port_fee,
            delayed_ship_date=str(
                date.fromisoformat(summary(b)["ship_date"]) + timedelta(days=delay_days)
            ),
            factory_comparison=[
                {
                    **x,
                    "planned": totals[y["line_id"]],
                    "vs_factory": totals[y["line_id"]] - x["factory_qty"]
                    if x["factory_qty"] != None
                    else None,
                }
                for x, y in zip(comparison, b.lines)
            ],
        )
        if role == MINI:
            res.update(
                capital_wan_days=round(held * delay_days / 10000, 2), unpriced=unpriced
            )
        lines_sig = [[int(x["line_id"]), int(x["qty"])] for x in b.lines]
        plan = Plan(
            batch_id=b.id,
            data=dict(version=b.version, lines_sig=lines_sig, solution=deepcopy(res)),
        )
        db.add(plan)
        db.flush()
        res["plan_id"] = plan.id
        options.append(res)

    # Flag dominance for the UI without hiding tied business strategies.
    def objectives(o):
        return (
            o["unit_count"],
            o["avg_qty_dev_pct"],
            -o["avg_fill_rate"],
            -o["total_qty_plan"],
        )

    for o in options:
        a = objectives(o)
        o["pareto"] = not any(
            a != objectives(p) and all(x <= y for x, y in zip(objectives(p), a))
            for p in options
        )
    db.commit()
    return dict(
        batch_id=batch_id,
        version=b.version,
        mode=mode,
        approach="DF 工厂返表对照与反事实"
        if b.factory == "DF"
        else "YC 单体订舱体积 × 膨胀系数 × 数量，待悦驰确认",
        options=options,
    )
