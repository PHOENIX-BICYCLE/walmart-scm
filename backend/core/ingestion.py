import re
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import openpyxl
from fastapi import HTTPException

from .batch_lock import FROZEN, group
from .engines.excel_utils import clean_id, to_date
from .engines.line_level import parse_line_level_excel
from .engines.pipeline import ingest_parsed_rows, log_audit
from .engines.return_sheet import count_distinct_fcl
from .models import (
    Batch,
    DemandOrderLine,
    FactoryReturnLine,
    ForecastSkuRow,
    OrderSnapshot,
    PoException,
    PoLine,
    RcepCooEntry,
    Review,
    Revision,
    SkuMaster,
)
from .rbac import BOSS, MINI, OPS, require


def stats(db):
    returns = db.query(FactoryReturnLine).all()
    dirty = [s.primary_item_number for s in db.query(SkuMaster) if s.dim_anomaly_note]
    missing = db.query(SkuMaster).filter(SkuMaster.cbm_booking == None).count()
    return dict(
        snapshots=[
            dict(
                id=s.id,
                code=s.code,
                lines=s.line_count,
                pos=s.po_count,
                schema=s.schema_version,
                market=s.market,
            )
            for s in db.query(OrderSnapshot).order_by(OrderSnapshot.id)
        ],
        return_pos=len({x.po_nbr for x in returns}),
        containers=count_distinct_fcl(returns),
        demand_lines=db.query(DemandOrderLine).count(),
        orders=db.query(DemandOrderLine.order_no).distinct().count(),
        certificates=db.query(RcepCooEntry).count(),
        active_skus=db.query(ForecastSkuRow).count(),
        batches=db.query(Batch).count(),
        health=dict(
            opening_closed=False,
            missing_cbm=missing,
            quarantined=dirty,
            score=max(0, 80 - 2 * missing - len(dirty)),
        ),
    )


def exceptions(db, role, snapshot_id=2):
    require(role, OPS, MINI, BOSS)
    if snapshot_id is None:
        latest = db.query(OrderSnapshot).order_by(OrderSnapshot.id.desc()).first()
        snapshot_id = latest.id if latest else 2
    return [
        dict(
            id=x.id,
            po=x.po_nbr,
            sku=x.item_number,
            rule=x.rule_code,
            severity=x.severity,
            message=x.message,
            suggestion=x.suggestion,
            disposition=x.disposition,
        )
        for x in db.query(PoException).filter_by(snapshot_id=snapshot_id, disposition="OPEN")
    ]


def revisions(db, role, rows=None):
    require(role, OPS, MINI)
    sim = rows is None
    if sim:
        rows = [dict(po="0130813953", sku="677619099", field="qty", value=84)]
    out = []
    for r in rows:
        field = r.get("field")
        if (
            field not in ("qty", "ship_date", "delivery_date")
            or not r.get("po")
            or not r.get("sku")
        ):
            raise HTTPException(422, "修订列不完整")
        try:
            v = (
                int(str(r["value"]))
                if field == "qty"
                else to_date(r["value"]).isoformat()
            )
            if field == "qty" and v < 0:
                raise ValueError()
        except (ValueError, AttributeError, KeyError):
            raise HTTPException(422, "修订值无效")
        data = dict(
            po=clean_id(r["po"], 10),
            sku=clean_id(r["sku"]),
            field=field,
            value=v,
            confidence="A",
            simulated=sim,
        )
        # Only a replay of a known earlier customer value is a B-grade lag.
        history = (
            db.query(PoLine).filter_by(po_nbr=data["po"], item_number=data["sku"]).all()
        )
        attr = {
            "qty": "qty_original",
            "ship_date": "ship_date_latest",
            "delivery_date": "instore_date_latest",
        }[field]
        data["historical_values"] = sorted(
            {
                str(getattr(line, attr))
                for line in history
                if getattr(line, attr) is not None
            }
        )
        db.add(Revision(data=data))
        for b in db.query(Batch).filter(Batch.status.in_(FROZEN)):
            if any(x["po"] == data["po"] and x["sku"] == data["sku"] for x in b.lines):
                db.add(Review(batch_id=b.id, data=data))
        out.append(data)
    log_audit(
        db,
        "revlog",
        "mail_demo" if sim else "upload",
        detail=str(len(out)),
        actor_role=role,
    )
    db.commit()
    return dict(kind="revision_log", rows=out, counts={"A": len(out)})


def ingest(db, role, content, filename):
    require(role, OPS, MINI)
    try:
        with TemporaryDirectory() as d:
            p = Path(d) / "input.xlsx"
            p.write_bytes(content)
            wb = openpyxl.load_workbook(p, data_only=True, read_only=False)
            ws = next((s for s in wb if "revision log" in s.title.lower()), wb.active)
            aliases = {
                "po": ["po", "ponbr", "ponumber", "采购单号"],
                "sku": ["sku", "itemnumber", "itemnbr", "item"],
                "field": ["field", "revisedfield", "修订字段"],
                "value": ["value", "newvalue", "revisedvalue", "新值"],
            }
            norm = lambda v: re.sub(r"[\W_]", "", str(v).lower())
            rows = []
            for i, row in enumerate(ws.iter_rows(max_row=10, values_only=True)):
                cols = {
                    k: j
                    for j, c in enumerate(row)
                    for k, a in aliases.items()
                    if norm(c) in a
                }
                if len(cols) == 4:
                    for line in ws.iter_rows(min_row=i + 2, values_only=True):
                        if not any(line):
                            continue
                        r = {k: line[j] for k, j in cols.items()}
                        r["field"] = {
                            "totalcartonsperline": "qty",
                            "quantity": "qty",
                            "qty": "qty",
                            "shipdate": "ship_date",
                            "suppliershipdate": "ship_date",
                            "instoredate": "delivery_date",
                            "deliverydate": "delivery_date",
                        }.get(norm(r["field"]))
                        rows.append(r)
                    break
            wb.close()
            if rows:
                return revisions(db, role, rows)
            parsed = parse_line_level_excel(p, filename)
            if not parsed["rows"]:
                raise ValueError()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            422, "请上传有效的 Line Level 或 Revision Log 工作簿"
        ) from e
    market = parsed["market"]
    prev = (
        db.query(OrderSnapshot)
        .filter_by(market=market)
        .filter(OrderSnapshot.code.notin_(["US-JUL20-2026", "CA-AUG07-2026"]))
        .order_by(OrderSnapshot.id.desc())
        .first()
    )
    code = "LL-" + uuid4().hex[:12]
    snap = ingest_parsed_rows(
        db,
        parsed,
        code,
        code,
        filename,
        is_baseline=prev is None,
        baseline_code=prev.code if prev else "",
        actor_role=role,
    )
    group(db, snap)
    rev = {
        (z.data["po"], z.data["sku"], z.data["field"]): z.data
        for z in db.query(Revision).order_by(Revision.id)
    }

    def facts(s):
        return {
            (x.po_nbr, x.item_number, x.po_line_nbr): dict(
                qty=x.qty_original,
                ship_date=str(x.ship_date_latest),
                delivery_date=str(x.instore_date_latest),
            )
            for x in db.query(PoLine).filter_by(snapshot_id=s.id)
        }

    diff = []
    conflicts = set()
    if prev is not None:
        old, new = facts(prev), facts(snap)
        frozen = {}
        for b in db.query(Batch).filter(Batch.status.in_(FROZEN)):
            if not b.key.startswith(market + ":"):
                continue
            for x in b.lines:
                ln = db.get(PoLine, x["line_id"])
                if not ln:
                    continue
                frozen[x["po"], x["sku"], ln.po_line_nbr] = (
                    b,
                    dict(
                        qty=x["qty"],
                        ship_date=str(ln.ship_date_latest),
                        delivery_date=str(ln.instore_date_latest),
                    ),
                )
        for key in sorted(old.keys() | new.keys() | frozen.keys()):
            b, locked = frozen.get(key, (None, {}))
            for field in ("qty", "ship_date", "delivery_date"):
                was = old.get(key, {}).get(field)
                now = new.get(key, {}).get(field)
                revision = rev.get((*key[:2], field), {})
                truth = revision.get("value")
                blocked = b is not None and (locked[field] != now or was != now)
                if not blocked and was == now and truth is None:
                    continue
                grade = "C"
                if truth is not None:
                    if truth == now:
                        grade = "A"
                    elif now is not None and (
                        str(now) in revision.get("historical_values", []) or was == now
                    ):
                        grade = "B"
                item = dict(
                    po=key[0],
                    sku=key[1],
                    line=key[2],
                    field=field,
                    old=was,
                    new=now,
                    confirmed=truth,
                    confidence=grade,
                    blocked=blocked,
                    snapshot_id=snap.id,
                )
                diff.append(item)
                if blocked or grade == "C":
                    db.add(Review(batch_id=b.id if b else None, data=item))
                if blocked:
                    conflicts.add(b.id)
        # A confirmed or lagging observation must not also surface as a silent alert.
        silent = {(x["po"], x["sku"], x["field"]) for x in diff if x["confidence"] == "C"}
        for e in db.query(PoException).filter_by(snapshot_id=snap.id):
            field = {"SHIP_DATE_JUMP": "ship_date", "QTY_SILENT_CHANGE": "qty"}.get(
                e.rule_code
            )
            if (e.po_nbr, e.item_number, field) in rev.keys() - silent:
                db.delete(e)
    db.flush()
    result = dict(
        kind="line_level",
        snapshot_id=snap.id,
        lines=snap.line_count,
        pos=snap.po_count,
        diff=diff,
        counts=dict(Counter(x["confidence"] for x in diff)),
        locked=sorted(conflicts),
        exceptions=exceptions(db, role, snap.id),
    )
    db.commit()
    if conflicts:
        raise HTTPException(423, result)
    return result
