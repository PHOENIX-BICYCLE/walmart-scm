import re
from collections import defaultdict

from fastapi import HTTPException

from .models import Batch, Plan, PoException, PoLine, Review
from .rbac import DOC, FACT, MINI, OPS, emit, get, require, visible

FROZEN = {"LOCKED", "CHANGE_REQUESTED", "RELOCKED"}


def summary(b):
    market, category, port, ship, delivery = b.key.split(":")
    return dict(
        batch_id=b.id,
        key=b.key,
        factory=b.factory,
        market=market,
        category=category,
        port=port,
        ship_date=ship,
        delivery_date=delivery,
        status=b.status,
        version=b.version,
        inspection=b.inspection,
        qty=sum(x["qty"] for x in b.lines),
    )


def batches(db, role, batch_id=None):
    require(role)
    if batch_id is not None:
        b = get(db, role, batch_id)
        return {**summary(b), "lines": b.lines}
    return [summary(b) for b in db.query(Batch).order_by(Batch.id) if visible(role, b)]


def group(db, snapshot, initial=False):
    groups = defaultdict(list)
    blocked = {
        x.po_line_id
        for x in db.query(PoException).filter_by(
            snapshot_id=snapshot.id, severity="BLOCK"
        )
    }
    for x in db.query(PoLine).filter_by(snapshot_id=snapshot.id).order_by(PoLine.id):
        if x.atd_date or not x.ship_date_latest or x.factory_code not in ("DF", "YC"):
            continue
        key = f"{x.market}:{x.category}:{x.destination_port}:{x.ship_date_latest}:{x.instore_date_latest or ''}"
        groups[key].append(
            dict(
                line_id=x.id,
                po=x.po_nbr,
                sku=x.item_number,
                qty=x.qty_original,
                unit_cbm=x.unit_cbm,
                blocked=x.id in blocked or not x.unit_cbm or x.qty_original <= 0,
            )
        )
    known = {(x["po"], x["sku"]) for b in db.query(Batch) for x in b.lines}
    for key, lines in groups.items():
        existing = db.query(Batch).filter_by(key=key).first()
        if existing:
            new_lines = [x for x in lines if (x["po"], x["sku"]) not in known]
            if new_lines and existing.status == "DRAFT":
                existing.lines = list(existing.lines) + new_lines
                for nl in new_lines:
                    known.add((nl["po"], nl["sku"]))
            continue
        if any((x["po"], x["sku"]) in known for x in lines):
            continue
        b = Batch(
            key=key,
            factory=db.get(PoLine, lines[0]["line_id"]).factory_code,
            lines=lines,
        )
        if (
            initial
            and any(x["po"] in ("0130813953", "0130813954") for x in lines)
            and not any(x["blocked"] for x in lines)
        ):
            b.status = "MINI_REVIEW"
        db.add(b)
    db.flush()


def transition(
    db, role, batch_id, action, evidence="", quantities=None, version=None, plan_id=None
):
    b = get(db, role, batch_id)
    if version is not None and b.version != version:
        raise HTTPException(409, "版本已变更")
    if action in ("edit", "plan", "submit", "lock") and b.status in FROZEN:
        db.add(Review(batch_id=b.id, data=dict(action=action, quantities=quantities)))
        emit(db, b, role, "blocked")
        db.commit()
        raise HTTPException(423, "生产锁版，已登记差异")
    rules = {
        "plan": (["DRAFT"], "PLANNING", [OPS, MINI]),
        "submit": (["PLANNING"], "MINI_REVIEW", [OPS, MINI]),
        "lock": (["DRAFT", "PLANNING", "MINI_REVIEW"], "LOCKED", [OPS, MINI]),
        "request": (["LOCKED", "RELOCKED"], "CHANGE_REQUESTED", [OPS, *DOC]),
        "unlock": (["CHANGE_REQUESTED"], "UNLOCKED", [OPS, MINI]),
        "relock": (["UNLOCKED"], "RELOCKED", [OPS, MINI]),
        "edit": (["DRAFT", "PLANNING", "UNLOCKED"], b.status, [OPS, MINI, *FACT]),
        "feedback": (list(FROZEN), b.status, FACT),
    }
    if action not in rules:
        raise HTTPException(422, "未知操作")
    states, target, roles = rules[action]
    require(role, *roles)
    if b.status not in states:
        raise HTTPException(409, "状态不允许")
    if action == "request" and not re.match(r"(?i)^(revlog|d7)[:# -]+\S+", evidence):
        raise HTTPException(422, "请提供 RevLog 或 D7 编号")
    if action in ("lock", "relock") and any(x["blocked"] for x in b.lines):
        raise HTTPException(409, "存在阻断异常")
    if action == "feedback":
        if (
            not quantities
            or set(quantities) - {str(x["line_id"]) for x in b.lines}
            or any(type(q) != int or q < 0 for q in quantities.values())
        ):
            raise HTTPException(422, "请回填行号和实装数量")
        db.add(
            Plan(
                batch_id=b.id,
                data=dict(action=action, version=b.version, quantities=quantities),
            )
        )
    if action not in ("edit", "feedback") and quantities:
        raise HTTPException(422, "请使用 edit")
    before = b.lines
    if action == "edit":
        if (
            not quantities
            or set(quantities) - {str(x["line_id"]) for x in b.lines}
            or any(type(q) != int or q <= 0 for q in quantities.values())
        ):
            raise HTTPException(422, "行号或数量错误")
        b.lines = [
            {**x, "qty": quantities.get(str(x["line_id"]), x["qty"])} for x in before
        ]
    packing = None
    if plan_id is not None:
        plan = db.get(Plan, plan_id)
        cur_sig = [[int(x["line_id"]), int(x["qty"])] for x in before]
        intervening_mut = (
            plan is not None
            and any(
                (p.data or {}).get("action") in ("edit", "lock", "relock", "unlock", "cancel_po")
                for p in db.query(Plan).filter(Plan.batch_id == b.id, Plan.id > plan.id)
            )
        )
        version_ok = plan is not None and (
            plan.data.get("version") == b.version
            or (plan.data.get("lines_sig") == cur_sig and not intervening_mut)
        )
        if (
            action not in ("lock", "relock")
            or not plan
            or "solution" not in plan.data
            or plan.batch_id != b.id
            or not version_ok
        ):
            raise HTTPException(409, "排柜方案已失效")
        packing = plan.data["solution"]
        counts = defaultdict(int)
        for u in packing["units"]:
            for i in u["items"]:
                counts[i["po_line_id"]] += i["qty_suggested"]
        if any(not counts[x["line_id"]] for x in before):
            raise HTTPException(409, "存在未排订单，请先确认延期")
        b.lines = [{**x, "qty": counts[x["line_id"]]} for x in before]
    b.status = target
    if action != "feedback":
        db.add(
            Plan(
                batch_id=b.id,
                data=dict(
                    action=action,
                    before=before,
                    after=b.lines,
                    evidence=evidence,
                    plan_id=plan_id,
                ),
            )
        )
    event = emit(
        db,
        b,
        role,
        action,
        evidence=evidence if action == "request" else "",
        plan_id=plan_id,
        actual=quantities if action == "feedback" else None,
    )
    db.commit()
    return {**summary(b), "feishu_event": event}
