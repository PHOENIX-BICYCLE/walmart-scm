import csv
import re
import zipfile
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException
from openpyxl import Workbook

from .batch_lock import summary
from .engines.revision_form import (
    build_revision_workbook,
    get_template_path,
    load_official_dropdowns,
    verify_revision_workbook,
)
from .models import Event, Plan, PoLine
from .rbac import DOC, MINI, OPS, get, require
from .writeoff import reverse


def d7(db, role, batch_id, changes=None):
    require(role, OPS, MINI, *DOC)
    b = get(db, role, batch_id)
    if summary(b)["market"] != "US":
        raise HTTPException(422, "D7 仅用于美国订单")
    dd = load_official_dropdowns()
    delayed_ship = None
    if not changes:
        for ev in db.query(Event).filter_by(batch_id=b.id).order_by(Event.id):
            if (ev.data or {}).get("new_ship_date"):
                delayed_ship = str((ev.data or {})["new_ship_date"])
    rows = []
    for line in b.lines:
        x = db.get(PoLine, line["line_id"])
        if changes and str(x.id) not in changes:
            continue
        c = (changes or {}).get(str(x.id), {})
        if not c and delayed_ship and line["qty"] == x.qty_original and str(x.ship_date_latest) != delayed_ship:
            field = "Supplier Ship Date"
            value = delayed_ship
        else:
            field = c.get("field", "Total Cartons Per Line")
            value = c.get("value", line["qty"])
        if field not in dd["fields"] or (
            "comment" in c and c["comment"] not in dd["comments"]
        ):
            raise HTTPException(422, "必须逐字匹配官方下拉")
        if field == "Total Cartons Per Line" and (type(value) != int or value <= 0):
            raise HTTPException(422, "箱数无效")
        if field in ("Supplier Ship Date", "In Store Date"):
            from .engines.excel_utils import to_date

            value = to_date(value)
            if not value:
                raise HTTPException(422, "日期无效")
        if field == "PO Cancel":
            value = "Cancel Line"
        rows.append(
            dict(
                po_nbr=x.po_nbr,
                item_number=x.item_number,
                po_type=x.po_type,
                supplier_name=x.supplier_name,
                buyer=x.buyer_name,
                event_code=x.event_code,
                qty_carton=x.qty_original,
                ship_date=x.ship_date_latest,
                instore_date=x.instore_date_latest,
                description=x.description,
                destination=x.destination_port,
                loading_port=x.loading_port,
                revised_field=field,
                new_value=value,
                rvsn_comment=c.get("comment"),
            )
        )
    if not rows or (changes and len(rows) != len(changes)):
        raise HTTPException(422, "无效行号")
    with TemporaryDirectory() as d:
        out = Path(d) / "D7.xlsx"
        build_revision_workbook(rows, out)
        final = Path(d) / "final.xlsx"
        with (
            zipfile.ZipFile(get_template_path("US")) as base,
            zipfile.ZipFile(out) as generated,
            zipfile.ZipFile(final, "w") as dest,
        ):
            for info in base.infolist():
                name = info.filename
                data = base.read(name)
                if name == "xl/styles.xml":
                    data = generated.read(name)
                if name == "xl/worksheets/sheet2.xml":
                    for tag in (b"sheetData", b"dataValidations"):
                        pattern = b"<" + tag + b"\\b.*?</" + tag + b">"
                        part = re.search(pattern, generated.read(name), re.S).group()
                        data = re.sub(pattern, lambda m: part, data, flags=re.S)
                dest.writestr(info, data)
        check = verify_revision_workbook(final)
        if (
            not check["template_preserved"]
            or not check["full_sheet_dv_preserved"]
            or check["dropdown_counts"]["comments"] != 41
            or check["written_row_count"] != len(rows)
        ):
            raise HTTPException(409, "D7校验失败")
        return final.read_bytes()


def report(db, role, kind, batch_id=None, fmt="xlsx", date_scope=None):
    if kind == "d7":
        return d7(db, role, batch_id)
    if kind == "return":
        batch = get(db, role, batch_id)
        feedback = {}
        for p in db.query(Plan).filter_by(batch_id=batch.id).order_by(Plan.id):
            if p.data.get("action") == "feedback":
                feedback.update(p.data["quantities"])
        rows = [
            dict(**x, factory_qty=feedback.get(str(x["line_id"]))) for x in batch.lines
        ]
        columns = ["po", "sku", "qty", "unit_cbm", "factory_qty", "packing_note"]
    elif kind == "customs":
        rows = reverse(db, role, batch_id=batch_id)
        columns = [
            "batch_id",
            "po",
            "sku",
            "order_no",
            "qty",
            "is_virtual",
            "ship_date",
        ]
    elif kind == "po_list":
        from .po_list import export_po_list_bytes

        return export_po_list_bytes(db, role, batch_id=batch_id, fmt=fmt, date_scope=date_scope)
    elif kind == "exceptions":
        from .po_list import export_exceptions_bytes

        return export_exceptions_bytes(db, role, snapshot_id=batch_id, fmt=fmt, date_scope=date_scope)
    elif kind == "sample_orders":
        from .po_list import export_clean_sample_line_level_bytes

        return export_clean_sample_line_level_bytes(db, role, fmt=fmt)
    elif kind == "change_orders":
        from .po_list import export_change_sample_line_level_bytes

        return export_change_sample_line_level_bytes(db, role, variant="changes", fmt=fmt)
    elif kind == "silent_diff_orders":
        from .po_list import export_change_sample_line_level_bytes

        return export_change_sample_line_level_bytes(db, role, variant="silent_diff", fmt=fmt)
    else:
        raise HTTPException(404)

    def safe(v):
        return (
            "'" + v
            if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
            else v
        )

    values = [columns] + [[safe(r.get(c)) for c in columns] for r in rows]
    if fmt == "csv":
        s = StringIO()
        csv.writer(s).writerows(values)
        return s.getvalue().encode("utf-8-sig")
    wb = Workbook()
    for row in values:
        wb.active.append(row)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
