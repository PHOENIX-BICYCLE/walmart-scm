"""Container optimization workbench API: solve 3 plans, NL constraint parsing, manual edit/move, export/import factory Excel."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from sqlalchemy import desc, select
from sqlalchemy.orm import Session, selectinload

from app.database import get_db
from app.engines.ai_gateway import parse_nl_container_instruction
from app.engines.container_opt import (
    DEFAULT_GP_CBM_REF,
    DEFAULT_HQ_CBM_REF,
    OrderLineInput,
    SolverOptions,
    check_port_pair_allowed,
    format_item_packing_note,
    generate_three_plans,
)
from app.engines.excel_io import export_fcl_plan_workbook, parse_factory_return_workbook
from app.engines.revision_engine import draft_liaison_letter
from app.engines.rule_engine import get_rules_map
from app.models.container import ContainerAllocItem, ContainerBatch, ContainerPlan, ContainerUnit
from app.models.mdm import PortPairRule, PortWarehouse, SkuMaster
from app.models.order import PoException, PoLine
from app.models.revision import AuditLog
from app.schemas import (
    AdjustAllocItemRequest,
    ContainerBatchDetail,
    ContainerBatchSummary,
    ContainerPlanOut,
    NlInstructionRequest,
    SolveContainerRequest,
    UpdateUnitRequest,
)

router = APIRouter()


def _load_opts_from_rules(rules: dict, req: SolveContainerRequest | None = None) -> SolverOptions:
    r_hq = rules.get("ratio_40hq_bounds") or {"min": 0.96, "max": 1.025}
    r_gp = rules.get("ratio_40gp_bounds") or {"min": 0.95, "max": 1.02}
    c_hq = rules.get("cbm_40hq_bounds") or {"min": 66.5, "max": 68.0}
    c_gp = rules.get("cbm_40gp_bounds") or {"min": 56.5, "max": 58.5}
    opts = SolverOptions(
        capacity_mode=(req.capacity_mode if req and req.capacity_mode else rules.get("default_capacity_mode", "STD_LOAD_RATIO")),
        ratio_40hq_min=float(r_hq.get("min", 0.96)),
        ratio_40hq_max=float(r_hq.get("max", 1.025)),
        ratio_40gp_min=float(r_gp.get("min", 0.95)),
        ratio_40gp_max=float(r_gp.get("max", 1.02)),
        cbm_40hq_min=float(c_hq.get("min", 66.5)),
        cbm_40hq_max=float(c_hq.get("max", 68.0)),
        cbm_40gp_min=float(c_gp.get("min", 56.5)),
        cbm_40gp_max=float(c_gp.get("max", 58.5)),
        ship_window_days=int(req.ship_window_days if req and req.ship_window_days is not None else rules.get("ship_window_days", 14)),
        maap_flow_offset_days=int(rules.get("maap_flow_offset_days", 3)),
    )
    if req:
        opts.prefer_row_multiples = req.prefer_row_multiples
        opts.peel_full_containers = req.peel_full_containers
        opts.max_dev_pct = req.max_dev_pct
        opts.include_settled = req.include_settled
        opts.sku_max_avail_overrides = req.sku_max_avail_overrides
        opts.port_max_dev_overrides = req.port_max_dev_overrides
        opts.extra_locked_event_codes = req.extra_locked_event_codes
    return opts


def _recompute_plan_metrics(db: Session, plan: ContainerPlan) -> None:
    rules = get_rules_map(db)
    opts = _load_opts_from_rules(rules)
    opts.capacity_mode = plan.capacity_mode
    pair_rules = db.scalars(select(PortPairRule)).all()
    market = plan.batch.market if plan.batch else "US"
    po_ids = [it.po_line_id for u in plan.units for it in u.items if it.po_line_id]
    po_map = {p.id: p for p in db.scalars(select(PoLine).where(PoLine.id.in_(po_ids))).all()} if po_ids else {}
    sku_ids = [p.sku_id for p in po_map.values() if p.sku_id]
    sku_map = {s.id: s for s in db.scalars(select(SkuMaster).where(SkuMaster.id.in_(sku_ids))).all()} if sku_ids else {}

    non_empty_units = [u for u in plan.units if u.items]
    total_ratio, total_cbm, count_hq, count_gp, approval_cnt, settled_cnt = 0.0, 0.0, 0, 0, 0, 0
    total_orig, total_abs_delta = 0, 0
    po_unit_counter: dict[str, set[int]] = {}
    for u in non_empty_units:
        for it in u.items:
            po_unit_counter.setdefault(it.po_nbr, set()).add(u.id)

    for u in plan.units:
        if not u.items:
            u.total_qty = 0
            u.total_cbm = 0.0
            u.fill_ratio = 0.0
            u.fill_status = "UNDERFILLED"
            u.violations_json = []
            u.packing_summary = "空柜（可删除或移入订单）"
            continue

        u_qty = 0
        u_cbm = 0.0
        u_ratio = 0.0
        violations: list[str] = []
        requires_approval = False
        touches_settled = False
        needs_split = False
        factories, pols, origins, port_codes, dests, dates, notes = set(), set(), set(), set(), set(), [], []

        for it in u.items:
            eff_qty = it.factory_confirmed_qty if it.factory_confirmed_qty is not None else it.sh_suggested_qty
            po = po_map.get(it.po_line_id) if it.po_line_id else None
            sku = sku_map.get(po.sku_id) if po and po.sku_id else None
            swell = sku.swelling_factor if sku else 1.0
            factories.add(po.factory_code if po else u.factory_code)
            pols.add(po.loading_port if po else u.loading_port)
            origins.add(po.origin_country if po else u.origin_country)
            port_codes.add(it.port_code)
            dests.add(it.destination)
            if it.planned_ship_date:
                dates.append(it.planned_ship_date)
            if it.is_locked and eff_qty != it.orig_qty:
                violations.append(f"锁单 PO {it.po_nbr}（{it.event_code}）数量被改为 {eff_qty}（原 {it.orig_qty}）")
            if it.is_settled and eff_qty != it.orig_qty:
                touches_settled = True
            it.needs_po_split = len(po_unit_counter.get(it.po_nbr, set())) > 1
            if it.needs_po_split:
                needs_split = True

            u_qty += eff_qty
            u_cbm += eff_qty * it.cbm_per_unit * swell
            if not it.is_accessory_filler:
                if u.container_type == "40GP":
                    cap = (sku.std_load_40gp if sku and sku.std_load_40gp else (DEFAULT_GP_CBM_REF / max(it.cbm_per_unit, 0.001))) / swell
                else:
                    cap = (it.std_load_40hq if it.std_load_40hq else (DEFAULT_HQ_CBM_REF / max(it.cbm_per_unit, 0.001))) / swell
                u_ratio += eff_qty / cap

            total_orig += it.orig_qty
            total_abs_delta += abs(eff_qty - it.orig_qty)
            if not it.packing_note or it.packing_note.endswith("台") or it.packing_note.startswith("配件尾缝") or it.packing_note.startswith("纯品整柜"):
                it.packing_note = format_item_packing_note(eff_qty, it.units_per_row, it.is_accessory_filler, is_pure=len(u.items) == 1)
            notes.append(f"{it.product_desc[:20]}: {it.packing_note}")

        if len(factories) > 1:
            violations.append(f"跨工厂混柜：{', '.join(sorted(factories))}")
        if len(pols) > 1:
            violations.append(f"跨起运港(POL)混柜：{', '.join(sorted(pols))}")
        if len(origins) > 1:
            violations.append(f"跨原产地(CoO)混柜：{', '.join(sorted(origins))}")

        sorted_ports = sorted(port_codes)
        ref_fac = next(iter(factories), u.factory_code)
        for i in range(len(sorted_ports)):
            for j in range(i + 1, len(sorted_ports)):
                ok, need_app, reason = check_port_pair_allowed(market, ref_fac, sorted_ports[i], sorted_ports[j], pair_rules)
                if not ok:
                    violations.append(reason)
                elif need_app:
                    requires_approval = True

        if dates and (max(dates) - min(dates)).days > opts.ship_window_days:
            violations.append(f"船期跨度 {(max(dates) - min(dates)).days} 天，超 ±{opts.ship_window_days} 天阈值")

        if opts.capacity_mode == "BOOKING_CBM":
            lo, hi = (opts.cbm_40gp_min, opts.cbm_40gp_max) if u.container_type == "40GP" else (opts.cbm_40hq_min, opts.cbm_40hq_max)
            val = u_cbm
        else:
            lo, hi = (opts.ratio_40gp_min, opts.ratio_40gp_max) if u.container_type == "40GP" else (opts.ratio_40hq_min, opts.ratio_40hq_max)
            val = u_ratio

        u.port_codes_json = sorted_ports
        u.destination_summary = " + ".join(sorted(dests))
        u.is_pure_sku = len(u.items) == 1 and not u.items[0].is_accessory_filler
        u.total_qty = u_qty
        u.total_cbm = round(u_cbm, 3)
        u.fill_ratio = round(u_ratio, 4)
        u.fill_status = "UNDERFILLED" if val < lo else ("OVERFILLED" if val > hi else "OPTIMAL")
        u.requires_mini_approval = requires_approval
        u.touches_settled_po = touches_settled
        u.needs_po_split = needs_split
        u.violations_json = list(dict.fromkeys(violations))
        u.packing_summary = " | ".join(notes)

        total_ratio += u_ratio
        total_cbm += u_cbm
        if u.container_type == "40GP":
            count_gp += 1
        else:
            count_hq += 1
        if requires_approval:
            approval_cnt += 1
        if touches_settled:
            settled_cnt += 1

    cnt = len(non_empty_units) or 1
    plan.total_containers = len(non_empty_units)
    plan.count_40hq = count_hq
    plan.count_40gp = count_gp
    plan.avg_fill_ratio = round(total_ratio / cnt, 4) if non_empty_units else 0.0
    plan.avg_cbm = round(total_cbm / cnt, 2) if non_empty_units else 0.0
    plan.total_qty_delta_pct = round((total_abs_delta / (total_orig or 1)) * 100, 2)
    plan.approval_required_count = approval_cnt
    plan.settled_touched_count = settled_cnt


def _get_batch_detail(db: Session, batch_id: int) -> ContainerBatch:
    stmt = (
        select(ContainerBatch)
        .options(selectinload(ContainerBatch.plans).selectinload(ContainerPlan.units).selectinload(ContainerUnit.items))
        .where(ContainerBatch.id == batch_id)
    )
    batch = db.scalar(stmt)
    if not batch:
        raise HTTPException(status_code=404, detail="算柜批次不存在")
    return batch


@router.post("/parse-instruction")
def parse_instruction(payload: NlInstructionRequest, db: Session = Depends(get_db)):
    ports = [{"port_code": p.port_code, "port_name": p.port_name, "port_group": p.port_group} for p in db.scalars(select(PortWarehouse)).all()]
    return parse_nl_container_instruction(payload.instruction, ports)


@router.post("/solve", response_model=ContainerBatchDetail)
def solve_containers(req: SolveContainerRequest, db: Session = Depends(get_db)):
    rules = get_rules_map(db)
    opts = _load_opts_from_rules(rules, req)
    mkt = req.market.upper()
    fac = req.factory_code.upper()

    selected_pos: dict[int, PoLine] = {}
    if req.po_line_ids:
        for p in db.scalars(select(PoLine).where(PoLine.id.in_(req.po_line_ids))).all():
            selected_pos[p.id] = p

    if req.auto_include_unsettled or not req.po_line_ids:
        stmt = select(PoLine).where(
            PoLine.market == mkt,
            PoLine.status.in_(["RECEIVED", "EXCEPTION", "PLANNING"]),
        )
        if fac in ("YC", "DF"):
            stmt = stmt.where(PoLine.factory_code == fac)
        if req.ship_date_from is not None:
            stmt = stmt.where(PoLine.ship_date_latest >= req.ship_date_from)
        if req.ship_date_to is not None:
            stmt = stmt.where(PoLine.ship_date_latest <= req.ship_date_to)
        for p in db.scalars(stmt).all():
            if not p.is_settled or req.include_settled or not req.po_line_ids:
                selected_pos.setdefault(p.id, p)

    # Exclude only lines whose OPEN exception explicitly forbids FCL planning (e.g. missing destination/qty)
    blocked_fcl_ids = set(
        db.scalars(
            select(PoException.po_line_id).where(
                PoException.status == "OPEN",
                PoException.allow_fcl_planning.is_(False),
                PoException.po_line_id.is_not(None),
            )
        ).all()
    )
    po_list = [p for pid, p in selected_pos.items() if pid not in blocked_fcl_ids and p.qty_latest > 0]
    if not po_list:
        raise HTTPException(status_code=400, detail="没有符合算柜条件的待排订单行（请放宽船期/工厂筛选，或先上传订单）。")

    skus_by_id = {s.id: s for s in db.scalars(select(SkuMaster)).all()}
    ports = db.scalars(select(PortWarehouse)).all()
    ports_by_code = {p.port_code: p for p in ports}
    pair_rules = db.scalars(select(PortPairRule)).all()

    inputs: list[OrderLineInput] = []
    for p in po_list:
        sku = skus_by_id.get(p.sku_id) if p.sku_id else None
        default_cbm = 0.29 if p.category == "EBIKE" else (0.015 if p.category == "ACCESSORY" else 0.25)
        inputs.append(OrderLineInput(
            po_line_id=p.id,
            po_nbr=p.po_nbr,
            po_type=p.po_type,
            event_code=p.event_code,
            market=p.market,
            category=p.category,
            factory_code=p.factory_code,
            loading_port=p.loading_port,
            origin_country=p.origin_country,
            port_code=p.port_code or p.destination_raw or "UNKNOWN",
            destination=p.destination_raw or p.port_code or "UNKNOWN",
            item_number=p.item_number,
            product_desc=p.product_desc,
            orig_qty=p.qty_latest,
            cbm_per_unit=sku.cbm_booking if sku else default_cbm,
            std_load_40hq=sku.std_load_40hq if sku else None,
            std_load_40gp=sku.std_load_40gp if sku else None,
            units_per_row=sku.units_per_row if sku else None,
            is_accessory_filler=(sku.is_accessory_filler if sku else p.category == "ACCESSORY"),
            swelling_factor=sku.swelling_factor if sku else 1.0,
            max_avail_qty=sku.max_avail_qty if sku else None,
            is_locked=p.is_locked,
            is_settled=p.is_settled,
            ship_date=p.ship_date_latest,
            instore_date=p.instore_date_original,
        ))

    solved_plans = generate_three_plans(inputs, opts, pair_rules, ports_by_code)

    batch_code = f"FCL-{mkt}-{fac}-{datetime.now().strftime('%m%d%H%M')}-{uuid4().hex[:3].upper()}"
    batch = ContainerBatch(
        batch_code=batch_code,
        title=req.title,
        market=mkt,
        factory_code=fac,
        capacity_mode=opts.capacity_mode,
        params_json=req.model_dump(mode="json"),
        status="SOLVED",
    )
    db.add(batch)
    db.flush()

    first_plan_id = None
    for idx, sp in enumerate(solved_plans):
        hq_c = sum(1 for u in sp.units if u.container_type == "40HQ")
        gp_c = sum(1 for u in sp.units if u.container_type == "40GP")
        n_u = len(sp.units)
        plan = ContainerPlan(
            batch_id=batch.id,
            strategy_code=sp.strategy_code,
            strategy_label=sp.strategy_label,
            version_no=1,
            capacity_mode=sp.capacity_mode,
            total_containers=n_u,
            count_40hq=hq_c,
            count_40gp=gp_c,
            avg_fill_ratio=round(sum(u.fill_ratio for u in sp.units) / n_u, 4) if n_u else 0.0,
            avg_cbm=round(sum(u.total_cbm for u in sp.units) / n_u, 2) if n_u else 0.0,
            total_qty_delta_pct=sp.total_qty_delta_pct,
            unassigned_count=len(sp.unassigned),
            approval_required_count=sum(1 for u in sp.units if u.requires_mini_approval),
            settled_touched_count=sum(1 for u in sp.units if u.touches_settled_po),
            warnings_json=sp.warnings,
            unassigned_json=sp.unassigned,
            is_selected=(idx == 0),
        )
        db.add(plan)
        db.flush()
        if idx == 0:
            first_plan_id = plan.id

        for u in sp.units:
            unit = ContainerUnit(
                plan_id=plan.id,
                seq_no=u.seq_no,
                container_label=u.container_label,
                container_type=u.container_type,
                color_hex=u.color_hex,
                factory_code=u.factory_code,
                loading_port=u.loading_port,
                origin_country=u.origin_country,
                port_codes_json=u.port_codes,
                destination_summary=u.destination_summary,
                planned_ship_date=u.planned_ship_date,
                flow_instore_date=u.flow_instore_date,
                is_pure_sku=u.is_pure_sku,
                total_qty=u.total_qty,
                total_cbm=u.total_cbm,
                fill_ratio=u.fill_ratio,
                fill_status=u.fill_status,
                requires_mini_approval=u.requires_mini_approval,
                touches_settled_po=u.touches_settled_po,
                needs_po_split=u.needs_po_split,
                violations_json=u.violations,
                packing_summary=u.packing_summary,
            )
            db.add(unit)
            db.flush()
            for it in u.items:
                db.add(ContainerAllocItem(
                    unit_id=unit.id,
                    po_line_id=it.line.po_line_id,
                    po_nbr=it.line.po_nbr,
                    po_type=it.line.po_type,
                    event_code=it.line.event_code,
                    item_number=it.line.item_number,
                    product_desc=it.line.product_desc,
                    destination=it.line.destination,
                    port_code=it.line.port_code,
                    orig_qty=it.line.orig_qty,
                    sh_suggested_qty=it.qty,
                    cbm_per_unit=it.line.cbm_per_unit,
                    std_load_40hq=it.line.std_load_40hq,
                    units_per_row=it.line.units_per_row,
                    is_accessory_filler=it.line.is_accessory_filler,
                    is_locked=it.line.is_locked,
                    is_settled=it.line.is_settled,
                    needs_po_split=it.needs_po_split,
                    planned_ship_date=it.planned_ship_date,
                    planned_instore_date=it.planned_instore_date,
                    formula_note=it.formula_note,
                    packing_note=it.packing_note,
                ))

    batch.selected_plan_id = first_plan_id
    db.add(AuditLog(
        entity_type="CONTAINER_BATCH",
        entity_id=batch_code,
        action="SOLVE",
        detail_json={"input_lines": len(inputs), "mode": opts.capacity_mode, "balanced_containers": len(solved_plans[0].units)},
    ))
    db.commit()
    return _get_batch_detail(db, batch.id)


@router.get("/batches", response_model=list[ContainerBatchSummary])
def list_batches(db: Session = Depends(get_db)):
    return db.scalars(select(ContainerBatch).order_by(desc(ContainerBatch.created_at)).limit(30)).all()


@router.get("/batches/{batch_id}", response_model=ContainerBatchDetail)
def get_batch(batch_id: int, db: Session = Depends(get_db)):
    return _get_batch_detail(db, batch_id)


@router.post("/plans/{plan_id}/select", response_model=ContainerBatchDetail)
def select_plan(plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(ContainerPlan, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="方案不存在")
    batch = _get_batch_detail(db, plan.batch_id)
    for p in batch.plans:
        p.is_selected = p.id == plan_id
    batch.selected_plan_id = plan_id
    db.commit()
    return _get_batch_detail(db, batch.id)


@router.patch("/alloc-items/{item_id}", response_model=ContainerPlanOut)
def adjust_alloc_item(item_id: int, payload: AdjustAllocItemRequest, db: Session = Depends(get_db)):
    item = db.get(ContainerAllocItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="装柜明细行不存在")
    unit = db.get(ContainerUnit, item.unit_id)
    if not unit:
        raise HTTPException(status_code=404, detail="所属货柜不存在")
    if payload.sh_suggested_qty is not None:
        item.sh_suggested_qty = payload.sh_suggested_qty
    if payload.factory_confirmed_qty is not None:
        item.factory_confirmed_qty = payload.factory_confirmed_qty
    if payload.packing_note is not None:
        item.packing_note = payload.packing_note
    if payload.target_unit_id is not None and payload.target_unit_id != item.unit_id:
        target = db.get(ContainerUnit, payload.target_unit_id)
        if not target or target.plan_id != unit.plan_id:
            raise HTTPException(status_code=400, detail="目标货柜必须属于同一方案")
        item.unit_id = target.id
    db.flush()

    plan = db.scalar(
        select(ContainerPlan)
        .options(selectinload(ContainerPlan.batch), selectinload(ContainerPlan.units).selectinload(ContainerUnit.items))
        .where(ContainerPlan.id == unit.plan_id)
    )
    _recompute_plan_metrics(db, plan)
    db.commit()
    return db.scalar(
        select(ContainerPlan).options(selectinload(ContainerPlan.units).selectinload(ContainerUnit.items)).where(ContainerPlan.id == unit.plan_id)
    )


@router.patch("/units/{unit_id}", response_model=ContainerPlanOut)
def update_unit(unit_id: int, payload: UpdateUnitRequest, db: Session = Depends(get_db)):
    unit = db.get(ContainerUnit, unit_id)
    if not unit:
        raise HTTPException(status_code=404, detail="货柜不存在")
    if payload.container_type:
        unit.container_type = payload.container_type
    if payload.planned_ship_date:
        unit.planned_ship_date = payload.planned_ship_date
    db.flush()
    plan = db.scalar(
        select(ContainerPlan)
        .options(selectinload(ContainerPlan.batch), selectinload(ContainerPlan.units).selectinload(ContainerUnit.items))
        .where(ContainerPlan.id == unit.plan_id)
    )
    _recompute_plan_metrics(db, plan)
    db.commit()
    return db.scalar(
        select(ContainerPlan).options(selectinload(ContainerPlan.units).selectinload(ContainerUnit.items)).where(ContainerPlan.id == unit.plan_id)
    )


@router.post("/plans/{plan_id}/confirm", response_model=ContainerBatchDetail)
def confirm_plan(plan_id: int, db: Session = Depends(get_db)):
    plan = db.scalar(
        select(ContainerPlan)
        .options(selectinload(ContainerPlan.batch), selectinload(ContainerPlan.units).selectinload(ContainerUnit.items))
        .where(ContainerPlan.id == plan_id)
    )
    if not plan:
        raise HTTPException(status_code=404, detail="方案不存在")
    agg_qty: dict[int, int] = {}
    ship_map: dict[int, object] = {}
    for u in plan.units:
        for it in u.items:
            if it.po_line_id:
                qty = it.factory_confirmed_qty if it.factory_confirmed_qty is not None else it.sh_suggested_qty
                agg_qty[it.po_line_id] = agg_qty.get(it.po_line_id, 0) + qty
                ship_map[it.po_line_id] = it.planned_ship_date
    for pid, qty in agg_qty.items():
        po = db.get(PoLine, pid)
        if po:
            po.qty_suggested = qty
            if ship_map.get(pid):
                po.ship_date_revised = ship_map[pid]
            if po.status in ("RECEIVED", "EXCEPTION"):
                po.status = "PLANNING"

    batch = plan.batch
    for p in db.scalars(select(ContainerPlan).where(ContainerPlan.batch_id == batch.id)).all():
        p.is_selected = p.id == plan.id
    batch.selected_plan_id = plan.id
    batch.status = "FINALIZED"
    db.add(AuditLog(entity_type="CONTAINER_BATCH", entity_id=batch.batch_code, action="CONFIRM_PLAN", detail_json={"plan_id": plan.id, "strategy": plan.strategy_code}))
    db.commit()
    return _get_batch_detail(db, batch.id)


@router.get("/plans/{plan_id}/export-xlsx")
def export_plan_xlsx(plan_id: int, db: Session = Depends(get_db)):
    plan = db.scalar(
        select(ContainerPlan)
        .options(selectinload(ContainerPlan.batch), selectinload(ContainerPlan.units).selectinload(ContainerUnit.items))
        .where(ContainerPlan.id == plan_id)
    )
    if not plan:
        raise HTTPException(status_code=404, detail="方案不存在")
    fac = plan.batch.factory_code if plan.batch else "YC"
    if plan.batch and plan.batch.status == "SOLVED":
        plan.batch.status = "SENT_TO_FACTORY"
        db.commit()
    data = export_fcl_plan_workbook(plan, fac)
    fname = f"{plan.batch.batch_code}_{plan.strategy_code}.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.post("/plans/{plan_id}/import-return")
async def import_factory_return(plan_id: int, file: UploadFile = File(...), db: Session = Depends(get_db)):
    plan = db.scalar(
        select(ContainerPlan)
        .options(selectinload(ContainerPlan.batch), selectinload(ContainerPlan.units).selectinload(ContainerUnit.items))
        .where(ContainerPlan.id == plan_id)
    )
    if not plan:
        raise HTTPException(status_code=404, detail="方案不存在")
    content = await file.read()
    try:
        rows = parse_factory_return_workbook(content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"解析工厂返表失败：{exc}") from exc

    all_items = [it for u in plan.units for it in u.items]
    by_id = {it.id: it for it in all_items}
    by_key = {(it.po_nbr, it.item_number): it for it in all_items}
    matched = 0
    for r in rows:
        target = by_id.get(r["alloc_id"]) if r["alloc_id"] else by_key.get((r["po_nbr"], r["item_number"]))
        if not target:
            continue
        target.factory_confirmed_qty = r["factory_confirmed_qty"]
        if r["packing_note"]:
            target.packing_note = r["packing_note"]
        matched += 1

    _recompute_plan_metrics(db, plan)
    if plan.batch:
        plan.batch.status = "FACTORY_CONFIRMED"
        db.add(AuditLog(entity_type="CONTAINER_BATCH", entity_id=plan.batch.batch_code, action="IMPORT_FACTORY_RETURN", detail_json={"filename": file.filename, "matched_rows": matched}))
    db.commit()

    calibration_observations = [
        {
            "container_label": u.container_label,
            "total_cbm_confirmed": u.total_cbm,
            "fill_ratio_confirmed": u.fill_ratio,
            "observed_swelling_hint": round(1.0 / u.fill_ratio, 4) if u.fill_ratio > 0 else 1.0,
        }
        for u in plan.units
        if u.items
    ]
    return {"matched_rows": matched, "total_return_rows": len(rows), "calibration_observations": calibration_observations}


@router.get("/plans/{plan_id}/liaison-letter")
def get_liaison_letter(plan_id: int, db: Session = Depends(get_db)):
    plan = db.scalar(
        select(ContainerPlan)
        .options(selectinload(ContainerPlan.batch), selectinload(ContainerPlan.units).selectinload(ContainerUnit.items))
        .where(ContainerPlan.id == plan_id)
    )
    if not plan:
        raise HTTPException(status_code=404, detail="方案不存在")
    return {"content": draft_liaison_letter(plan.batch, plan)}
