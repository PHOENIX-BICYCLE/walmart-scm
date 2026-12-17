"""Ingestion pipeline, audit helper, empirical transit calibration, 7-category SLA alerts & BV merger."""

from __future__ import annotations

import datetime as dt
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from ..engines.line_level import parse_line_level_excel
from ..engines.master_parser import classify_category
from ..engines.rules import (
    build_cpv_broadcast,
    compute_snapshot_diff,
    is_locked_event,
    load_pending_revision_keys,
    load_rules_map,
    normalize_port,
    scan_exceptions,
)
from ..models import (
    AuditLog,
    OrderSnapshot,
    PoException,
    PoLine,
    PortWarehouse,
    PoSnapshotDiff,
    RcepCooEntry,
    RevisionBatch,
    SkuItemMapping,
    SkuMaster,
    SlaAlertState,
)


def log_audit(
    db: Session,
    module: str,
    action: str,
    target: str = "",
    detail: str = "",
    actor_role: str = "ops",
) -> None:
    db.add(
        AuditLog(
            actor_role=actor_role,
            module=module,
            action=action,
            target=target,
            detail=detail,
        )
    )


def _build_sku_lookups(db: Session):
    skus = db.query(SkuMaster).all()
    by_id = {s.id: s for s in skus}
    by_vs = {s.vendor_stock_nbr.upper(): s for s in skus if s.vendor_stock_nbr}
    mappings = db.query(SkuItemMapping).all()
    map_by_item = {m.item_number: m for m in mappings if m.item_number}
    sku_by_item = {
        m.item_number: by_id[m.sku_id] for m in mappings if m.sku_id in by_id
    }
    return by_id, by_vs, map_by_item, sku_by_item


def rescan_snapshot_exceptions(
    db: Session, snapshot: OrderSnapshot
) -> list[PoException]:
    """Re-run exception engine for a snapshot (e.g. after a user fixes a SKU's dimensions or channel)."""
    by_id, by_vs, map_by_item, sku_by_item = _build_sku_lookups(db)
    rules = load_rules_map(db)
    locked_prefixes = rules["locked_event_codes"]["prefixes"]

    lines = db.query(PoLine).filter(PoLine.snapshot_id == snapshot.id).all()
    cbm_total = 0.0
    for ln in lines:
        sku = sku_by_item.get(ln.item_number) or by_vs.get(
            (ln.vendor_stock_nbr or "").upper()
        )
        ln.sku_id = sku.id if sku else None
        if sku and sku.cbm_booking:
            ln.unit_cbm = sku.cbm_booking
            ln.line_cbm = round((ln.qty_original or 0) * sku.cbm_booking, 4)
            ln.can_consolidate = True
            cbm_total += ln.line_cbm
        else:
            ln.unit_cbm = None
            ln.line_cbm = None
            ln.can_consolidate = False
        ln.is_locked = is_locked_event(ln.event_code, locked_prefixes)

    snapshot.cbm_total = round(cbm_total, 2)

    # Preserve existing diff rows
    existing_diffs = (
        db.query(PoSnapshotDiff).filter(PoSnapshotDiff.snapshot_id == snapshot.id).all()
    )
    diff_dicts = [
        {
            "diff_type": d.diff_type,
            "is_known_pending": d.is_known_pending,
            "po_nbr": d.po_nbr,
            "po_line_nbr": d.po_line_nbr,
            "item_number": d.item_number,
            "description": d.description,
            "destination_port": d.destination_port,
            "old_value": d.old_value,
            "new_value": d.new_value,
            "delta_num": d.delta_num,
        }
        for d in existing_diffs
    ]

    db.query(PoException).filter(PoException.snapshot_id == snapshot.id).delete()
    exc_dicts = scan_exceptions(lines, by_id, map_by_item, diff_dicts)
    created = []
    for ed in exc_dicts:
        obj = PoException(snapshot_id=snapshot.id, **ed)
        db.add(obj)
        created.append(obj)

    snapshot.cpv_broadcast = build_cpv_broadcast(
        snapshot.code,
        snapshot.market,
        snapshot.schema_version,
        lines,
        exc_dicts,
        snapshot.diff_summary_json or {},
        snapshot.source_kind,
    )
    db.flush()
    return created


def ingest_line_level_file(
    db: Session,
    file_path: Path,
    code: str,
    label: str = "",
    filename_hint: str = "",
    source_kind: str = "REAL",
    is_baseline: bool = False,
    baseline_code: str = "",
    actor_role: str = "ops",
) -> OrderSnapshot:
    parsed = parse_line_level_excel(
        file_path, filename_hint=filename_hint or file_path.name
    )
    return ingest_parsed_rows(
        db=db,
        parsed=parsed,
        code=code,
        label=label or code,
        filename=filename_hint or file_path.name,
        source_kind=source_kind,
        is_baseline=is_baseline,
        baseline_code=baseline_code,
        actor_role=actor_role,
    )


def ingest_parsed_rows(
    db: Session,
    parsed: dict[str, Any],
    code: str,
    label: str,
    filename: str,
    source_kind: str = "REAL",
    is_baseline: bool = False,
    baseline_code: str = "",
    actor_role: str = "ops",
    settled_pos: set[str] | None = None,
) -> OrderSnapshot:
    by_id, by_vs, map_by_item, sku_by_item = _build_sku_lookups(db)
    rules = load_rules_map(db)
    locked_prefixes = rules["locked_event_codes"]["prefixes"]
    mkt = parsed["market"]

    snap = OrderSnapshot(
        code=code,
        label=label,
        filename=filename,
        market=mkt,
        schema_version=parsed["schema_version"],
        source_kind=source_kind,
        is_baseline=is_baseline,
        baseline_code=baseline_code,
        column_mapping_json=parsed.get("column_mapping", []),
    )
    db.add(snap)
    db.flush()

    seen_lkeys: dict[str, int] = defaultdict(int)
    line_objs: list[PoLine] = []
    cbm_total = 0.0
    qty_total = 0
    pos_set: set[str] = set()
    transit_samples: dict[str, list[int]] = defaultdict(list)

    for r in parsed["rows"]:
        po = r["po_nbr"]
        ln_no = r["po_line_nbr"]
        item = r["item_number"]
        base_lk = f"{mkt}|{po}|{ln_no}|{item}"
        seen_lkeys[base_lk] += 1
        lk = base_lk if seen_lkeys[base_lk] == 1 else f"{base_lk}#{seen_lkeys[base_lk]}"

        sku = sku_by_item.get(item) or by_vs.get(
            (r.get("vendor_stock_nbr") or "").upper()
        )
        if sku:
            cat, fac = sku.category, sku.factory_code
        else:
            cat, fac = classify_category(
                "", r.get("description", ""), r.get("vendor_stock_nbr", "")
            )
        dest = normalize_port(r.get("destination_raw", ""))
        qty = r.get("qty_original")
        qty_int = int(qty) if qty is not None else 0
        unit_cbm = sku.cbm_booking if (sku and sku.cbm_booking) else None
        line_cbm = round(qty_int * unit_cbm, 4) if unit_cbm is not None else None
        if line_cbm:
            cbm_total += line_cbm
        qty_total += qty_int
        if po:
            pos_set.add(po)

        sd = r.get("ship_date_latest")
        isd = r.get("instore_date_latest")
        if dest and sd and isd and 5 <= (isd - sd).days <= 120:
            transit_samples[dest].append((isd - sd).days)

        obj = PoLine(
            snapshot_id=snap.id,
            line_key=lk,
            market=mkt,
            dept_nbr=r.get("dept_nbr", ""),
            po_nbr=po,
            po_line_nbr=ln_no,
            po_type=r.get("po_type", ""),
            po_create_date=r.get("po_create_date"),
            item_number=item,
            vendor_stock_nbr=r.get("vendor_stock_nbr", ""),
            color=r.get("color", ""),
            description=r.get("description", ""),
            buyer_name=r.get("buyer_name", ""),
            supplier_name=r.get("supplier_name", "SHANGHAI PHOENIX IMP.& EXP.CO, LTD"),
            factory_raw=r.get("factory_raw", ""),
            factory_code=fac,
            category=cat,
            season=r.get("season", ""),
            event_code=r.get("event_code", ""),
            destination_raw=r.get("destination_raw", ""),
            destination_port=dest,
            origin_country=r.get("origin_country", ""),
            loading_port="NINGBO" if mkt == "CA" else "SHANGHAI",
            qty_original=qty_int,
            lead_time=r.get("lead_time"),
            ship_date_original=r.get("ship_date_original"),
            ship_date_latest=sd,
            cargo_ready_date=r.get("cargo_ready_date"),
            instore_date_original=r.get("instore_date_original"),
            instore_date_latest=isd,
            maap_original=r.get("maap_original"),
            maap_revised=r.get("maap_revised"),
            atd_date=r.get("atd_date"),
            revision_reason=r.get("revision_reason", ""),
            revision_comment=r.get("revision_comment", ""),
            milestone_risk=r.get("milestone_risk", ""),
            booking_risk=r.get("booking_risk", ""),
            final_inspection_result=r.get("final_inspection_result", ""),
            final_inspection_risk=r.get("final_inspection_risk", ""),
            shipment_readiness_risk=r.get("shipment_readiness_risk", ""),
            sku_id=sku.id if sku else None,
            unit_cbm=unit_cbm,
            line_cbm=line_cbm,
            is_locked=is_locked_event(r.get("event_code", ""), locked_prefixes),
            is_settled=bool(settled_pos and po in settled_pos)
            or bool(r.get("atd_date")),
            can_consolidate=unit_cbm is not None and qty_int > 0,
            status="SHIPPED" if r.get("atd_date") else "RECEIVED",
        )
        # Keep raw flag for empty qty check
        if qty is None:
            obj.qty_original = 0
        line_objs.append(obj)

    db.add_all(line_objs)
    db.flush()

    snap.line_count = len(line_objs)
    snap.po_count = len(pos_set)
    snap.qty_total = qty_total
    snap.cbm_total = round(cbm_total, 2)

    # Update empirical median transit days on primary baseline
    if is_baseline:
        for port_name, days_list in transit_samples.items():
            pw = (
                db.query(PortWarehouse)
                .filter(PortWarehouse.canonical_name == port_name)
                .first()
            )
            if pw and days_list:
                pw.empirical_median_transit_days = int(
                    round(statistics.median(days_list))
                )

    # Cross-snapshot diff against baseline
    diffs: list[dict[str, Any]] = []
    diff_summary: dict[str, Any] = {
        "added": 0,
        "removed": 0,
        "ship_date_jump": 0,
        "ship_date_known_pending": 0,
        "qty_change": 0,
        "orig_vs_latest_ship_diff_in_file": parsed.get("orig_vs_latest_ship_diff", 0),
        "rev_reason_filled_in_file": parsed.get("rev_reason_filled_count", 0),
    }
    if baseline_code:
        base_snap = (
            db.query(OrderSnapshot).filter(OrderSnapshot.code == baseline_code).first()
        )
        if base_snap:
            base_lines = (
                db.query(PoLine).filter(PoLine.snapshot_id == base_snap.id).all()
            )
            pending_keys = load_pending_revision_keys(db)
            diffs, counts = compute_snapshot_diff(line_objs, base_lines, pending_keys)
            diff_summary.update(counts)
            for d in diffs:
                db.add(
                    PoSnapshotDiff(
                        snapshot_id=snap.id, baseline_code=baseline_code, **d
                    )
                )

    snap.diff_summary_json = diff_summary

    exc_dicts = scan_exceptions(line_objs, by_id, map_by_item, diffs)
    for ed in exc_dicts:
        db.add(PoException(snapshot_id=snap.id, **ed))

    snap.cpv_broadcast = build_cpv_broadcast(
        snap.code,
        mkt,
        snap.schema_version,
        line_objs,
        exc_dicts,
        diff_summary,
        source_kind,
    )
    log_audit(
        db,
        module="orders",
        action="ingest_snapshot",
        target=snap.code,
        detail=f"{filename} | {mkt} {snap.schema_version} | {snap.line_count} 行 / {snap.po_count} PO / 异常 {len(exc_dicts)} 条",
        actor_role=actor_role,
    )
    db.flush()
    return snap


def _subtract_business_days(anchor: dt.date, bdays: int) -> dt.date:
    cur = anchor
    left = bdays
    while left > 0:
        cur -= dt.timedelta(days=1)
        if cur.weekday() < 5:
            left -= 1
    return cur


def build_sla_alerts_and_bv(
    db: Session, ref_date: dt.date | None = None
) -> dict[str, Any]:
    """Compute all 7 Feishu SLA alert categories (v1.0 Section 6.3) + BV same-day consolidation plan."""
    today = ref_date or dt.date(2026, 12, 8)
    rules = load_rules_map(db)
    sla = rules["sla_thresholds"]
    states = {s.alert_key: s for s in db.query(SlaAlertState).all()}

    alerts: list[dict[str, Any]] = []

    def push_alert(
        key: str,
        category: str,
        category_label: str,
        severity: str,
        owner: str,
        target: str,
        title: str,
        detail: str,
        due_date: str = "",
        overdue_days: int = 0,
    ):
        st = states.get(key)
        alerts.append(
            {
                "alert_key": key,
                "category": category,
                "category_label": category_label,
                "severity": severity,  # RED / ORANGE / YELLOW / INFO
                "owner": owner,
                "target": target,
                "title": title,
                "detail": detail,
                "due_date": due_date,
                "overdue_days": overdue_days,
                "status": st.status if st else "OPEN",
                "note": st.note if st else "",
            }
        )

    # Categories 1 & 3: Email reply overdue & D7 approval overdue & missed RevLog!
    rev_batches = db.query(RevisionBatch).all()
    for rb in rev_batches:
        if rb.stage1_email_status == "SENT" and rb.stage1_sent_at:
            age = (dt.datetime.combine(today, dt.time(9, 0)) - rb.stage1_sent_at).days
            if age >= int(sla["d7_approval_days"]):
                push_alert(
                    f"D7_OVERDUE:{rb.code}",
                    "D7_APPROVAL_OVERDUE",
                    "D7 审批超时",
                    "YELLOW",
                    "@业务运营 / 锁单审批人",
                    rb.code,
                    f"{rb.form_type} 批次 {rb.code} 发出已 {age} 天未获批",
                    f"主题：{rb.email_subject}（阈值 {sla['d7_approval_days']} 天）",
                    due_date=(
                        rb.stage1_sent_at.date()
                        + dt.timedelta(days=int(sla["d7_approval_days"]))
                    ).isoformat(),
                    overdue_days=max(0, age - int(sla["d7_approval_days"])),
                )
        if (
            rb.stage1_email_status == "APPROVED"
            and rb.stage2_revlog_status == "NOT_SUBMITTED"
        ):
            age = (
                dt.datetime.combine(today, dt.time(9, 0))
                - (rb.stage1_decided_at or rb.created_at)
            ).days
            push_alert(
                f"REVLOG_MISSED:{rb.code}",
                "EMAIL_REPLY_OVERDUE",
                "邮件回复 / RevLog 漏提",
                "RED",
                "@单证专员 / Ansumwi",
                rb.code,
                f"高危：锁单审批人已批 {rb.code}，但 Retail Link Revision Log 尚未提交！",
                f"阶段一已批准 {max(1, age)} 天，杜绝「邮件批了但漏提系统」事故",
                due_date=today.isoformat(),
                overdue_days=max(1, age),
            )

    # Categories 4, 5, 6 from US baseline (or latest uploaded) PO lines
    base_snap = (
        db.query(OrderSnapshot).filter(OrderSnapshot.code == "US-DEC02-2026").first()
    )
    if not base_snap:
        base_snap = (
            db.query(OrderSnapshot)
            .filter(OrderSnapshot.market == "US")
            .order_by(OrderSnapshot.id.desc())
            .first()
        )
    if not base_snap:
        base_snap = db.query(OrderSnapshot).order_by(OrderSnapshot.id.desc()).first()

    # Category 2: Factory container return overdue (simulated check vs SLA on seeded 12.2 demo)
    if base_snap and base_snap.code == "US-DEC02-2026":
        push_alert(
            "FCL_RETURN:WK49-FLOW",
            "CONTAINER_RETURN_OVERDUE",
            "算柜回表超时",
            "RED",
            "@DF丹凤计划员 / @YC悦驰计划员",
            "WK49-FLOW-BATCH",
            "DF/YC 线上 Flow 拼柜初算表发出超 2 天待回传确认",
            f"SOP SLA：算柜表发工厂超过 {sla['factory_return_days']} 个工作日未回传触发催办；12.2 批次 13 PO 已全部回表",
            due_date=(today - dt.timedelta(days=1)).isoformat(),
            overdue_days=1,
        )

    bv_groups: list[dict[str, Any]] = []
    if base_snap:
        open_lines = (
            db.query(PoLine)
            .filter(
                PoLine.snapshot_id == base_snap.id,
                PoLine.atd_date.is_(None),
                PoLine.ship_date_latest.is_not(None),
            )
            .all()
        )
        # Group by PO
        by_po: dict[str, list[PoLine]] = defaultdict(list)
        for ln in open_lines:
            by_po[ln.po_nbr].append(ln)

        lt_added = 0
        ready_added = 0
        bv_added = 0
        bv_bucket: dict[tuple[str, dt.date], list[dict[str, Any]]] = defaultdict(list)

        for po_nbr, grp in sorted(
            by_po.items(),
            key=lambda kv: min(x.ship_date_latest for x in kv[1] if x.ship_date_latest),
        ):
            sd = min(x.ship_date_latest for x in grp if x.ship_date_latest)
            days_to_ship = (sd - today).days
            fac = grp[0].factory_code
            season = grp[0].season.upper()
            tot_q = sum(x.qty_original for x in grp)
            dest = grp[0].destination_port
            is_ss26 = any(k in season for k in ("2026", "2027", "SS26", "SS27"))
            lt_req = int(
                sla["lead_time_ss26_27_days"]
                if is_ss26
                else sla["lead_time_ss24_25_days"]
            )

            # 4. Order lead-time redline
            if (
                10 <= days_to_ship <= lt_req
                and lt_added < 10
                and any(x.milestone_risk == "At Risk" for x in grp)
            ):
                lt_added += 1
                push_alert(
                    f"ORDER_LT:{po_nbr}",
                    "ORDER_LEAD_TIME",
                    "下单交期红线 (60/90天)",
                    "ORANGE",
                    "@采购跟单",
                    po_nbr,
                    f"PO {po_nbr} ({fac}) 距船期仅 {days_to_ship} 天（红线 {lt_req} 天）",
                    f"{dest} · {tot_q:,} pcs · 船期 {sd.isoformat()} · Milestone=At Risk",
                    due_date=sd.isoformat(),
                    overdue_days=max(0, lt_req - days_to_ship),
                )

            # 5. Cargo Ready redline (Ship Date - 7)
            crd_list = [x.cargo_ready_date for x in grp if x.cargo_ready_date]
            ready_deadline = sd - dt.timedelta(
                days=int(sla["cargo_ready_before_ship_days"])
            )
            if crd_list and max(crd_list) > ready_deadline and ready_added < 8:
                ready_added += 1
                late_by = (max(crd_list) - ready_deadline).days
                push_alert(
                    f"CARGO_READY:{po_nbr}",
                    "CARGO_READY_REDLINE",
                    "工厂货好红线",
                    "RED",
                    f"@{fac} 工厂厂长",
                    po_nbr,
                    f"PO {po_nbr} 预计货好日 {max(crd_list).isoformat()} 晚于 Ship-7 ({ready_deadline.isoformat()})",
                    f"延迟 {late_by} 天 · {dest} · {tot_q:,} pcs",
                    due_date=ready_deadline.isoformat(),
                    overdue_days=late_by,
                )

            # 6. BV inspection window (upcoming 45 days)
            if -7 <= days_to_ship <= 45:
                book_by = _subtract_business_days(
                    ready_deadline, int(sla["bv_book_business_days_before_ready"])
                )
                close_d = sd + dt.timedelta(days=int(sla["bv_close_after_ship_days"]))
                bv_bucket[(fac, sd)].append(
                    {
                        "po_nbr": po_nbr,
                        "destination_port": dest,
                        "qty": tot_q,
                        "lines": len(grp),
                        "final_insp_risk": grp[0].final_inspection_risk or "Open",
                    }
                )
                if (today >= book_by) and bv_added < 8:
                    bv_added += 1
                    push_alert(
                        f"BV_CLOSE:{po_nbr}",
                        "BV_INSPECTION_CLOSE",
                        "BV 验货 / Close Date 红线",
                        "YELLOW" if days_to_ship > 0 else "RED",
                        "@质检/单证",
                        po_nbr,
                        f"PO {po_nbr} ({fac}) 应于 {book_by.isoformat()} 前约 BV，Close Date {close_d.isoformat()}",
                        f"船期 {sd.isoformat()} · {dest} · {tot_q:,} pcs（可同日合并省验货费）",
                        due_date=close_d.isoformat(),
                        overdue_days=max(0, (today - book_by).days),
                    )

        # Build BV same-day consolidation plan
        for (fac, sd), pos in sorted(bv_bucket.items(), key=lambda kv: kv[0][1])[:16]:
            ready_d = sd - dt.timedelta(days=int(sla["cargo_ready_before_ship_days"]))
            book_by = _subtract_business_days(
                ready_d, int(sla["bv_book_business_days_before_ready"])
            )
            close_d = sd + dt.timedelta(days=int(sla["bv_close_after_ship_days"]))
            saved_visits = max(0, len(pos) - 1)
            bv_groups.append(
                {
                    "factory_code": fac,
                    "ship_date": sd.isoformat(),
                    "cargo_ready_target": ready_d.isoformat(),
                    "bv_book_deadline": book_by.isoformat(),
                    "close_date": close_d.isoformat(),
                    "po_count": len(pos),
                    "total_qty": sum(p["qty"] for p in pos),
                    "saved_man_days": saved_visits,
                    "est_fee_saved_usd": saved_visits * 320,
                    "pos": pos[:8],
                }
            )

    # Category 7: Weekly Friday RCEP COO reconciliation reminder (only when RCEP ledger has data)
    rcep_cnt = db.query(RcepCooEntry).count()
    if rcep_cnt > 0:
        rcep_sets = sum(r[0] for r in db.query(RcepCooEntry.qty_sets).all())
        push_alert(
            "RCEP_WEEKLY:WK49",
            "RCEP_COO_WEEKLY",
            "印尼产地证周更提醒",
            "INFO",
            "@关务单证",
            "RCEP-ID-LEDGER",
            f"本周五例行核对印尼 RCEP 车架产地证台账（{rcep_cnt} 笔 / {rcep_sets:,} 套）",
            "核查多 Item 共用车架型号的滚动核销余额，防止清关产地证断档",
            due_date="2026-12-11",
            overdue_days=0,
        )

    by_cat: dict[str, dict[str, Any]] = {}
    cat_order = [
        ("EMAIL_REPLY_OVERDUE", "邮件回复 / RevLog 漏提", "RED"),
        ("CONTAINER_RETURN_OVERDUE", "算柜回表超时", "RED"),
        ("D7_APPROVAL_OVERDUE", "D7 审批超时", "YELLOW"),
        ("ORDER_LEAD_TIME", "下单交期红线 (60/90天)", "ORANGE"),
        ("CARGO_READY_REDLINE", "工厂货好红线", "RED"),
        ("BV_INSPECTION_CLOSE", "BV 验货 / Close Date 红线", "YELLOW"),
        ("RCEP_COO_WEEKLY", "印尼产地证周更提醒", "INFO"),
    ]
    for code, lbl, sev in cat_order:
        items = [a for a in alerts if a["category"] == code]
        by_cat[code] = {
            "category": code,
            "label": lbl,
            "default_severity": sev,
            "total": len(items),
            "open": sum(1 for a in items if a["status"] == "OPEN"),
        }

    # Build authentic Feishu Interactive Card JSON payload
    open_alerts = [a for a in alerts if a["status"] == "OPEN"]
    feishu_card = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": f"【凤凰北美 SCM】每日 SLA 预警播报 · {today.isoformat()}",
                },
                "template": "red"
                if any(a["severity"] == "RED" for a in open_alerts)
                else "orange",
            },
            "elements": [
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": (
                            f"**待处理预警**：共 **{len(open_alerts)}** 条（🔴 高危 "
                            f"{sum(1 for a in open_alerts if a['severity'] == 'RED')} ｜ 🟠 红线 "
                            f"{sum(1 for a in open_alerts if a['severity'] == 'ORANGE')} ｜ 🟡 提醒 "
                            f"{sum(1 for a in open_alerts if a['severity'] == 'YELLOW')}）"
                        ),
                    },
                },
                {"tag": "hr"},
                *[
                    {
                        "tag": "div",
                        "text": {
                            "tag": "lark_md",
                            "content": f"• **[{a['category_label']}]** {a['title']}  {a['owner']}",
                        },
                    }
                    for a in open_alerts[:6]
                ],
                {
                    "tag": "note",
                    "elements": [
                        {
                            "tag": "plain_text",
                            "content": "数据来源：Phoenix SCM Control Tower v2 · 零敏感价格字段",
                        }
                    ],
                },
            ],
        },
    }

    return {
        "ref_date": today.isoformat(),
        "total_alerts": len(alerts),
        "open_alerts": len(open_alerts),
        "categories": list(by_cat.values()),
        "alerts": alerts,
        "bv_consolidation": bv_groups,
        "bv_total_saved_usd": sum(g["est_fee_saved_usd"] for g in bv_groups),
        "feishu_card": feishu_card,
    }
