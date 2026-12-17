from collections import defaultdict
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text

from .batch_lock import summary
from .models import Allocation, Batch, DemandOrderLine, RcepCooEntry, Virtual
from .rbac import BOSS, DOC, MINI, OPS, emit, get, require, visible


def reverse(db, role, po=None, sku=None, batch_id=None, history=False):
    require(role, OPS, MINI, BOSS, *DOC)
    allowed = {b.id for b in db.query(Batch) if visible(role, b)}
    return [
        dict(**a.data, run=a.run, batch_id=a.batch_id, superseded_by=a.superseded_by)
        for a in db.query(Allocation).order_by(Allocation.id)
        if a.batch_id in allowed
        and (history or not a.superseded_by)
        and (not batch_id or batch_id == a.batch_id)
        and (not po or a.data["po"] == po)
        and (not sku or a.data["sku"] == sku)
    ]


def add_virtual(db, role, batch_id, sku, qty, order_no):
    require(role, *DOC, OPS)
    b = get(db, role, batch_id)
    if (
        sku not in [x["sku"] for x in b.lines]
        or type(qty) != int
        or qty <= 0
        or not order_no
    ):
        raise HTTPException(422, "虚拟单无效")
    data = dict(sku=sku, qty=qty, order_no=order_no, is_virtual=True)
    db.add(Virtual(batch_id=batch_id, data=data))
    emit(db, b, role, "virtual", order_no=order_no)
    db.commit()
    return data


def upload_list(db, role, batch_id, content):
    from io import BytesIO

    import openpyxl

    from .engines.excel_utils import clean_id

    require(role, OPS, MINI, *DOC)
    try:
        wb = openpyxl.load_workbook(BytesIO(content), data_only=True)
        rows = wb.active.values
        header = [str(x).lower().strip() for x in next(rows)]
        po, sku, qty = [header.index(k) for k in ("po", "sku", "qty")]
        items = [
            dict(po=clean_id(row[po], 10), sku=clean_id(row[sku]), qty=row[qty])
            for row in rows
            if any(row)
        ]
        wb.close()
    except Exception as e:
        raise HTTPException(422, "PO List 表头需包含 po、sku、qty") from e
    return allocate(db, role, batch_id, items)


def allocate(db, role, batch_id, po_list=None):
    require(role, OPS, MINI, *DOC)
    if db.bind.dialect.name == "sqlite" and not db.in_transaction():
        db.execute(text("BEGIN IMMEDIATE"))
    b = get(db, role, batch_id)
    entries = b.lines if po_list is None else po_list
    if not entries:
        raise HTTPException(422, "空 PO List")
    run = uuid4().hex
    used = defaultdict(int)
    old = []
    for a in db.query(Allocation).filter_by(superseded_by=None):
        if a.batch_id == b.id:
            old.append(a.data)
            a.superseded_by = run
        else:
            used[a.data["source"]] += a.data["qty"]
    pool = defaultdict(list)
    for v in db.query(Virtual).filter_by(batch_id=b.id).order_by(Virtual.id):
        pool[v.data["sku"]].append(
            ("V" + str(v.id), v.data["order_no"], v.data["qty"], True)
        )
    for d in (
        db.query(DemandOrderLine)
        .filter_by(factory_code=b.factory, is_writeoff_eligible=True)
        .order_by(DemandOrderLine.order_date, DemandOrderLine.id)
    ):
        if d.market in (
            summary(b)["market"],
            {"US": "美国", "CA": "加拿大"}[summary(b)["market"]],
        ):
            pool[d.item_number].append(
                ("D" + str(d.id), d.order_no, d.qty_remaining, False)
            )
    rows = []
    remaining = defaultdict(int)
    for x in b.lines:
        remaining[x["sku"]] += x["qty"]
    for x in entries:
        sku = x.get("sku")
        n = x.get("qty")
        po = x.get("po")
        if (
            type(n) != int
            or n <= 0
            or not isinstance(po, str)
            or not po.isdigit()
            or not isinstance(sku, str)
            or n > remaining[sku]
        ):
            raise HTTPException(422, "PO 或实物数量不合法")
        remaining[sku] -= n
        for src, no, cap, virt in pool[sku] + [("gap", None, n, False)]:
            take = n if src == "gap" else min(n, cap - used[src])
            if take <= 0:
                continue
            used[src] += take
            n -= take
            data = dict(
                po=po,
                sku=sku,
                qty=take,
                order_no=no,
                is_virtual=virt,
                source=src,
                ship_date=summary(b)["ship_date"],
            )
            rows.append(data)
            db.add(Allocation(batch_id=b.id, run=run, data=data))
            if not n:
                break

    def sums(items):
        totals = defaultdict(int)
        for x in items:
            totals[x["po"], x["sku"], x["order_no"]] += x["qty"]
        return totals

    prev, now = sums(old), sums(rows)
    delta = [
        dict(po=k[0], sku=k[1], order_no=k[2], delta=now[k] - prev[k])
        for k in sorted(prev.keys() | now.keys(), key=str)
        if now[k] != prev[k]
    ]
    emit(db, b, role, "writeoff", run=run)
    db.commit()
    return dict(
        run=run,
        rows=rows,
        delta=delta,
        superseded=len(old),
        gap=sum(x["qty"] for x in rows if not x["order_no"]),
        physical=sum(x["qty"] for x in rows),
        unshipped=sum(remaining.values()),
    )


def rcep(db, role):
    require(role, OPS, MINI, BOSS, *DOC)
    certs = [
        [str(c.rcep_cert_no), c.qty_sets, str(c.import_date)]
        for c in db.query(RcepCooEntry).order_by(
            RcepCooEntry.import_date, RcepCooEntry.id
        )
        if c.rcep_cert_no and c.qty_sets > 0
    ]
    rows = []
    for a in sorted(
        db.query(Allocation).filter_by(superseded_by=None),
        key=lambda x: (x.data["ship_date"], x.id),
    ):
        b = db.get(Batch, a.batch_id)
        if summary(b)["category"] not in ("BIKE", "EBIKE"):
            continue
        rem = a.data["qty"]
        matches = []
        for cert in certs:
            if cert[2] > a.data["ship_date"] or not cert[1]:
                continue
            q = min(rem, cert[1])
            matches.append(dict(certificate=cert[0], qty=q))
            rem -= q
            cert[1] -= q
            if rem == 0:
                break
        if visible(role, b):
            rows.append(
                dict(
                    batch_id=b.id,
                    po=a.data["po"],
                    sku=a.data["sku"],
                    qty=a.data["qty"],
                    ship_date=a.data["ship_date"],
                    matches=matches,
                    gap=rem,
                )
            )
    return rows
