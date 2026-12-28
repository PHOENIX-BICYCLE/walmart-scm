from fastapi import HTTPException

from .models import Batch, Bill, Event, Inspection
from .rbac import FACT, OPS, emit, get, require, visible


def inspect_batch(db, role, batch_id, result, report=""):
    require(role, OPS)
    b = get(db, role, batch_id)
    if result not in ("PASS", "FAIL", "RECHECK"):
        raise HTTPException(422, "验货结果无效")
    row = Inspection(batch_id=b.id, data=dict(result=result, report=report))
    db.add(row)
    b.inspection = result
    b.stage = 5 if result == "PASS" else 4
    db.flush()
    bill = Bill(
        batch_id=b.id,
        data=dict(inspection_id=row.id, status="DRAFT", recipient=b.factory),
    )
    db.add(bill)
    event = emit(db, b, role, "inspection", result=result, inspection_id=row.id)
    db.commit()
    return dict(
        inspection_id=row.id,
        production_status=b.inspection,
        bill_id=bill.id,
        billing="DRAFT",
        feishu_event=event,
    )


def events(db, role):
    require(role)
    ids = {b.id for b in db.query(Batch) if visible(role, b)}
    return [
        dict(id=x.id, created_at=x.created_at, **x.data)
        for x in db.query(Event).order_by(Event.id.desc())
        if x.batch_id in ids
        and (
            role not in FACT
            or x.data["action"]
            in (
                "lock",
                "feedback",
                "relock",
                "inspection",
                "bv_factory_ready",
                "shortage_alert",
            )
        )
    ][:100]
