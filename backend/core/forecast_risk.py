import math

from fastapi import HTTPException

from .batch_lock import summary
from .models import Batch, ForecastSkuRow, Risk, Signal, SkuMaster
from .rbac import BOSS, FACT, MINI, OPS, emit, get, require, visible


def forecast(db, role, sku=None, sales26=None):
    require(role, OPS, MINI, BOSS)
    confidential = role in (MINI, BOSS)
    if sales26 is not None and (
        not confidential or not sku or len(sales26) != 26 or min(sales26) < 0
    ):
        raise HTTPException(422, "需指定 SKU 与 26 周实销")
    prices = {x.primary_item_number: x.invoice_price_rmb for x in db.query(SkuMaster)}
    signals = {x.data["sku"]: x.data for x in db.query(Signal)}
    options = []
    for label, factor in [("保底", 0.85), ("中性", 1), ("激进", 1.15)]:
        items = []
        money = 0
        for x in db.query(ForecastSkuRow):
            if sku and x.item_number != sku:
                continue
            data = signals.get(x.item_number, {})
            mean = sum(sales26) / 26 if sales26 else x.l13w_avg or 0
            ort = data.get("avg26") or mean
            weeks = data.get("weeks", [])
            demand = (
                sum(weeks[:10]) + weeks[10] * 5 / 7
                if len(weeks) == 11 and all(isinstance(v, (int, float)) for v in weeks)
                else ort * 75 / 7
            )
            qty = max(
                0, math.ceil((0.5 * demand + 0.25 * (mean + ort) * 75 / 7) * factor)
            )
            price = prices.get(x.item_number)
            if x.category in ("EBIKE", "BIKE") and (price or 0) < 100:
                price = None
            row = dict(sku=x.item_number, qty=qty)
            if confidential:
                row.update(ort_avg26=ort, weekly_sales=mean, invoice_price_rmb=price)
                money += qty * (price or 0)
            items.append(row)
        if not items:
            raise HTTPException(404, "无活跃 SKU")
        option = dict(label=label, qty=sum(x["qty"] for x in items), items=items)
        if confidential:
            option.update(
                capital_wan=round(money / 10000, 2),
                unpriced=sum(not i["invoice_price_rmb"] for i in items),
            )
        options.append(option)
    return dict(
        days=75,
        basis="毛备料情景，未扣期初库存。"
        + ("26 周实销" if sales26 else "缺26周实销，使用WK41历史13周均销代理"),
        options=options,
        masked=not confidential,
    )


NODES = [
    "国内备料",
    "国内出港",
    "海运在途",
    "印尼清点排产",
    "回运报关",
    "国内组装验货",
    "装柜订舱",
    "远洋在途",
    "美加到港",
]


def tower(db, role, batch_id=None):
    require(role)
    rows = []
    for b in db.query(Batch):
        if (not batch_id or batch_id == b.id) and visible(role, b):
            rows.append(
                {
                    **summary(b),
                    "nodes": [
                        dict(
                            name=name,
                            status="done"
                            if i < b.stage
                            else "active"
                            if i == b.stage
                            else "pending",
                        )
                        for i, name in enumerate(NODES)
                    ],
                    "projection": True,
                }
            )
    return sorted(rows, key=lambda r: r["ship_date"])


def risks(db, role):
    require(role)
    if role in FACT:
        return []
    result = []
    for r in db.query(Risk):
        b = db.get(Batch, r.batch_id)
        if not visible(role, b) or r.data.get("decision"):
            continue
        days = r.data["days"]
        options = [
            dict(
                label=label,
                delay_days=d,
                **(dict(port_fee=f) if role in (MINI, BOSS) else {}),
            )
            for label, d, f in [
                ("顺延原船期", days, 0),
                ("分批加急", days // 2, r.data["fee"] // 2),
                ("换港保期", 0, r.data["fee"]),
            ]
        ]
        if not r.data["fee"]:
            options = [
                dict(label="核对修订记录", delay_days=0),
                dict(label="等待快照同步", delay_days=days),
            ]
        result.append(
            dict(
                risk_id=r.id,
                batch_id=b.id,
                title=r.data["title"],
                po=r.data["po"],
                demo=True,
                options=options,
            )
        )
    return result


def decide(db, role, risk_id, choice):
    require(role, MINI, BOSS)
    r = db.get(Risk, risk_id)
    item = next((x for x in risks(db, role) if x["risk_id"] == risk_id), None)
    if not item or not 0 <= choice < len(item["options"]):
        raise HTTPException(409, "风险已处理或选项无效")
    decision = item["options"][choice]
    changed = (
        db.query(Risk)
        .filter(Risk.id == r.id, Risk.data == r.data)
        .update({"data": {**r.data, "decision": decision}}, synchronize_session=False)
    )
    if not changed:
        raise HTTPException(409, "已处理")
    event = emit(
        db, get(db, role, r.batch_id), role, "decision", choice=choice, risk_id=r.id
    )
    db.commit()
    return dict(decision=decision, feishu_event=event)
