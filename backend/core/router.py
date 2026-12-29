from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from . import batch_lock as bl
from . import d7_export as exp
from . import forecast_risk as fr
from . import ingestion as ing
from . import inspection, solver
from . import writeoff as wo
from .db import get_db
from .models import Batch, Review
from .rbac import BOSS, DOC, MINI, OPS, require, visible

router = APIRouter()


def identity(x_role: str | None = Header(None), role: str | None = None):
    actor = x_role or role
    require(actor)
    return actor


DB = Annotated[Session, Depends(get_db)]
Role = Annotated[str, Depends(identity)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Change(Input):
    action: str
    evidence: str = ""
    quantities: dict[str, int] | None = None
    version: int | None = None
    plan_id: int | None = None


class Solve(Input):
    mode: str = "new_order"
    inventory: dict[str, int] | None = None
    delay_days: int = 0
    port_fee: float = 0
    soft: float = 66.5
    warn: float = 68.5
    hard: float = 69.5


class Shipment(Input):
    po: str
    sku: str
    qty: int


class Allocation(Input):
    po_list: list[Shipment] | None = None


class Virtual(Input):
    sku: str
    qty: int
    order_no: str


class Inspection(Input):
    result: str
    report: str = ""


@router.get("/stats")
def stats(db: DB, actor: Role):
    require(actor, OPS, MINI, BOSS)
    return ing.stats(db)


@router.get("/exceptions")
def exceptions(db: DB, actor: Role, snapshot_id: int = 2):
    return ing.exceptions(db, actor, snapshot_id)


@router.get("/reviews")
def reviews(db: DB, actor: Role):
    require(actor, OPS, MINI, BOSS, *DOC)
    return [
        dict(id=x.id, batch_id=x.batch_id, data=x.data)
        for x in db.query(Review).order_by(Review.id.desc())
        if (not x.batch_id and actor not in DOC)
        or (x.batch_id and visible(actor, db.get(Batch, x.batch_id)))
    ]


@router.post("/upload")
def upload(db: DB, actor: Role, file: UploadFile):
    return ing.ingest(db, actor, file.file.read(), file.filename)


@router.post("/revisions")
def revisions(db: DB, actor: Role, rows: list[dict]):
    return ing.revisions(db, actor, rows)


@router.post("/revisions/mail")
def mail(db: DB, actor: Role):
    return ing.revisions(db, actor)


@router.get("/batches")
def batches(db: DB, actor: Role):
    return bl.batches(db, actor)


@router.get("/batches/{batch_id}")
def batch(db: DB, actor: Role, batch_id: int):
    return bl.batches(db, actor, batch_id)


@router.post("/batches/{batch_id}/transition")
def transition(db: DB, actor: Role, batch_id: int, data: Change):
    return bl.transition(db, actor, batch_id, **data.model_dump())


@router.post("/batches/{batch_id}/solve")
def solve(db: DB, actor: Role, batch_id: int, data: Solve):
    return solver.solve(db, actor, batch_id, **data.model_dump())


@router.post("/batches/{batch_id}/allocate")
def allocate(db: DB, actor: Role, batch_id: int, data: Allocation):
    return wo.allocate(db, actor, batch_id, **data.model_dump())


@router.post("/batches/{batch_id}/po-list")
def po_list(db: DB, actor: Role, batch_id: int, file: UploadFile):
    return wo.upload_list(db, actor, batch_id, file.file.read())


@router.post("/batches/{batch_id}/virtual")
def virtual(db: DB, actor: Role, batch_id: int, data: Virtual):
    return wo.add_virtual(db, actor, batch_id, **data.model_dump())


@router.post("/batches/{batch_id}/inspection")
def inspection_post(db: DB, actor: Role, batch_id: int, data: Inspection):
    return inspection.inspect_batch(db, actor, batch_id, **data.model_dump())


@router.get("/reverse")
def reverse(
    db: DB,
    actor: Role,
    po: str | None = None,
    sku: str | None = None,
    batch_id: int | None = None,
    history: bool = False,
):
    return wo.reverse(db, actor, po, sku, batch_id, history)


@router.get("/rcep")
def rcep(db: DB, actor: Role):
    return wo.rcep(db, actor)


@router.get("/forecast")
def forecast(db: DB, actor: Role, sku: str | None = None):
    return fr.forecast(db, actor, sku)


@router.post("/forecast/{sku}")
def sales_forecast(db: DB, actor: Role, sku: str, sales26: list[int]):
    return fr.forecast(db, actor, sku, sales26)


@router.get("/tower")
def tower(db: DB, actor: Role, batch_id: int | None = None):
    return fr.tower(db, actor, batch_id)


@router.get("/risks")
def risks(db: DB, actor: Role):
    return fr.risks(db, actor)


@router.post("/risks/{risk_id}/decide")
def decide(db: DB, actor: Role, risk_id: int, choice: int):
    return fr.decide(db, actor, risk_id, choice)


@router.get("/events")
def events(db: DB, actor: Role):
    return inspection.events(db, actor)


def download(content, kind, fmt="xlsx"):
    return Response(
        content,
        media_type="text/csv"
        if fmt == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{kind}.{fmt}"'},
    )


@router.get("/export/{kind}")
def export(
    db: DB,
    actor: Role,
    kind: Literal[
        "return",
        "customs",
        "d7",
        "po_list",
        "exceptions",
        "sample_orders",
        "change_orders",
        "silent_diff_orders",
    ],
    batch_id: int | None = None,
    fmt: Literal["xlsx", "csv"] = "xlsx",
    date_scope: str | None = None,
):
    if (
        kind
        not in (
            "customs",
            "po_list",
            "exceptions",
            "sample_orders",
            "change_orders",
            "silent_diff_orders",
        )
        and not batch_id
        or kind == "d7"
        and fmt != "xlsx"
    ):
        raise HTTPException(422, "请检查批次与格式")
    fname = {
        "po_list": "FINAL_PO_LIST",
        "exceptions": "EXCEPTION_TRIAGE_LIST",
        "sample_orders": "NORMAL_FLOW_LINE_LEVEL_SAMPLE",
        "change_orders": "ORDER_CHANGES_LINE_LEVEL_SAMPLE",
        "silent_diff_orders": "SILENT_DIFF_423_LINE_LEVEL_SAMPLE",
    }.get(kind, kind)
    return download(exp.report(db, actor, kind, batch_id, fmt, date_scope=date_scope), fname, fmt)


@router.post("/admin/reset-test-data")
def admin_reset_test_data(db: DB, actor: Role):
    from . import po_list as pl

    return pl.reset_transactional_test_data(db, actor)


@router.get("/feishu/po-list")
def feishu_po_list(
    db: DB,
    actor: Role,
    batch_id: int | None = None,
    market: str | None = None,
    factory: str | None = None,
    date_scope: str | None = None,
):
    from . import po_list as pl

    return pl.build_final_po_list(db, actor, batch_id=batch_id, market=market, factory=factory, date_scope=date_scope)


@router.post("/feishu/sync-po-list")
def feishu_sync_po_list(
    db: DB,
    actor: Role,
    batch_id: int | None = None,
    market: str | None = None,
):
    from . import po_list as pl

    return pl.sync_po_list_feishu(db, actor, batch_id=batch_id, market=market)


@router.get("/sla-warnings")
def sla_warnings(db: DB, actor: Role):
    from . import po_list as pl

    return pl.manual_sla_warnings(db, actor)


@router.post("/batches/{batch_id}/d7")
def d7(db: DB, actor: Role, batch_id: int, changes: dict[str, dict]):
    return download(exp.d7(db, actor, batch_id, changes), "D7")
