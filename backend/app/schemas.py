"""Pydantic v2 API request/response schemas."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OrmBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- MDM ---
class ItemMappingIn(BaseModel):
    market: str = "US"
    item_number: str
    upc: str | None = None
    origin_country: str = "ID"
    is_active_valid: bool = True
    replaced_by_item_number: str | None = None
    remark: str | None = None


class ItemMappingOut(OrmBase, ItemMappingIn):
    id: int
    sku_id: int


class SkuIn(BaseModel):
    vendor_stock_nbr: str
    ea_material_code: str | None = None
    frame_model_key: str | None = None
    product_desc: str
    brand: str | None = None
    category: str = "PEDAL"
    factory_code: str = "DF"
    default_loading_port: str = "SHANGHAI"
    channel_attr: str = "OMNI"
    season: str = "SS26"
    is_new_item: bool = False
    lead_time_days: int = 60
    vnpk_qty: int = 1
    box_l_cm: float | None = None
    box_w_cm: float | None = None
    box_h_cm: float | None = None
    gross_weight_kg: float | None = None
    net_weight_kg: float | None = None
    cbm_booking: float = Field(gt=0, default=0.25)
    cbm_actual: float | None = None
    std_load_40hq: int | None = Field(default=None, gt=0)
    std_load_40gp: int | None = Field(default=None, gt=0)
    units_per_row: int | None = Field(default=None, gt=0)
    allow_top_fill: bool = False
    is_accessory_filler: bool = False
    swelling_factor: float = Field(default=1.0, gt=0.5, lt=1.5)
    max_avail_qty: int | None = Field(default=None, ge=0)
    notes: str | None = None


class SkuOut(OrmBase, SkuIn):
    id: int
    item_mappings: list[ItemMappingOut] = []


class PortIn(BaseModel):
    market: str = "US"
    whse_nbr: str
    port_code: str
    port_name: str
    port_group: str
    po_type: int = 40
    channel_mode: str = "STORAGE"
    default_transit_days: int = 48
    aliases: list[str] = []


class PortOut(OrmBase, PortIn):
    id: int


class PortPairRuleIn(BaseModel):
    market: str = "US"
    port_code_a: str
    port_code_b: str
    rule_type: str = "FLOW_CROSS_PORT"
    allow_ebike: bool = True
    allow_pedal: bool = False
    need_mini_approval: bool = False
    notes: str | None = None


class PortPairRulePatch(BaseModel):
    allow_ebike: bool | None = None
    allow_pedal: bool | None = None
    need_mini_approval: bool | None = None
    notes: str | None = None


class PortPairRuleOut(OrmBase, PortPairRuleIn):
    id: int


class SystemRuleOut(OrmBase):
    rule_key: str
    category: str
    label: str
    value_json: Any
    description: str | None = None
    updated_at: datetime | None = None


class SystemRulePatch(BaseModel):
    value_json: Any


# --- Orders ---
class PoLinePatch(BaseModel):
    is_settled: bool | None = None
    is_locked: bool | None = None
    status: str | None = None
    factory_code: str | None = None
    loading_port: str | None = None
    port_code: str | None = None
    qty_latest: int | None = Field(default=None, ge=0)
    ship_date_latest: date | None = None
    cargo_ready_date: date | None = None
    notes: str | None = None


class PoExceptionResolve(BaseModel):
    status: str = Field(pattern="^(OPEN|ACKNOWLEDGED|RESOLVED)$")
    resolution_note: str = ""
    unblock_dispatch: bool = False


class PoExceptionOut(OrmBase):
    id: int
    po_line_id: int | None = None
    snapshot_id: int | None = None
    po_nbr: str
    item_number: str
    exception_type: str
    severity: str
    status: str
    allow_fcl_planning: bool
    block_factory_dispatch: bool
    suggested_action: str
    payload_json: dict[str, Any] = {}
    resolution_note: str | None = None
    created_at: datetime | None = None
    resolved_at: datetime | None = None


class PoLineOut(OrmBase):
    id: int
    market: str
    dept_nbr: str | None = None
    po_nbr: str
    po_line_nbr: str
    is_intention_order: bool
    po_type: int
    event_code: str | None = None
    season: str | None = None
    buyer_name: str | None = None
    po_create_date: date | None = None
    item_number: str
    upc: str | None = None
    vendor_stock_nbr: str | None = None
    product_desc: str
    sku_id: int | None = None
    category: str
    factory_code: str
    loading_port: str
    origin_country: str
    whse_nbr: str | None = None
    destination_raw: str
    port_code: str | None = None
    vnpk_qty: int
    qty_original: int
    qty_latest: int
    qty_suggested: int | None = None
    qty_approved: int | None = None
    ship_date_original: date | None = None
    ship_date_latest: date | None = None
    ship_date_revised: date | None = None
    instore_date_original: date | None = None
    instore_date_revised: date | None = None
    cargo_ready_date: date | None = None
    status: str
    is_settled: bool
    is_locked: bool
    dispatch_blocked: bool
    notes: str | None = None
    open_exception_count: int = 0


class PoDiffOut(OrmBase):
    id: int
    snapshot_id: int
    po_line_id: int | None = None
    po_nbr: str
    po_line_nbr: str
    diff_type: str
    field_name: str | None = None
    old_value: str | None = None
    new_value: str | None = None
    is_expected_pending_revision: bool
    detail: str | None = None


class SnapshotOut(OrmBase):
    id: int
    market: str
    source_type: str
    filename: str
    schema_variant: str | None = None
    total_rows: int
    new_rows: int
    changed_rows: int
    exception_rows: int
    summary_json: dict[str, Any] = {}
    cpv_broadcast_text: str | None = None
    created_at: datetime | None = None


# --- Containers ---
class SolveContainerRequest(BaseModel):
    title: str = "智能算柜批次"
    market: str = "US"
    factory_code: str = "ALL"  # YC | DF | ALL
    po_line_ids: list[int] = []
    auto_include_unsettled: bool = True
    capacity_mode: str | None = None  # STD_LOAD_RATIO | BOOKING_CBM
    prefer_row_multiples: bool = True
    peel_full_containers: bool = True
    max_dev_pct: float = Field(default=0.35, ge=0.0, le=1.0)
    ship_window_days: int | None = Field(default=None, ge=1, le=90)
    ship_date_from: date | None = None
    ship_date_to: date | None = None
    include_settled: bool = False
    sku_max_avail_overrides: dict[str, int] = {}
    port_max_dev_overrides: dict[str, float] = {}
    extra_locked_event_codes: list[str] = []


class NlInstructionRequest(BaseModel):
    instruction: str


class AdjustAllocItemRequest(BaseModel):
    sh_suggested_qty: int | None = Field(default=None, ge=0)
    factory_confirmed_qty: int | None = Field(default=None, ge=0)
    target_unit_id: int | None = None
    packing_note: str | None = None


class UpdateUnitRequest(BaseModel):
    container_type: str | None = Field(default=None, pattern="^(40HQ|40GP)$")
    planned_ship_date: date | None = None


class AllocItemOut(OrmBase):
    id: int
    unit_id: int
    po_line_id: int | None = None
    po_nbr: str
    po_type: int
    event_code: str | None = None
    item_number: str
    product_desc: str
    destination: str
    port_code: str
    orig_qty: int
    sh_suggested_qty: int
    factory_confirmed_qty: int | None = None
    cbm_per_unit: float
    std_load_40hq: int | None = None
    units_per_row: int | None = None
    is_accessory_filler: bool
    is_locked: bool
    is_settled: bool
    needs_po_split: bool
    planned_ship_date: date | None = None
    planned_instore_date: date | None = None
    formula_note: str | None = None
    packing_note: str


class ContainerUnitOut(OrmBase):
    id: int
    plan_id: int
    seq_no: int
    container_label: str
    container_type: str
    color_hex: str
    factory_code: str
    loading_port: str
    origin_country: str
    port_codes_json: list[str] = []
    destination_summary: str
    planned_ship_date: date | None = None
    flow_instore_date: date | None = None
    is_pure_sku: bool
    total_qty: int
    total_cbm: float
    fill_ratio: float
    fill_status: str
    requires_mini_approval: bool
    touches_settled_po: bool
    needs_po_split: bool
    violations_json: list[str] = []
    packing_summary: str
    items: list[AllocItemOut] = []


class ContainerPlanOut(OrmBase):
    id: int
    batch_id: int
    strategy_code: str
    strategy_label: str
    version_no: int
    capacity_mode: str
    total_containers: int
    count_40hq: int
    count_40gp: int
    avg_fill_ratio: float
    avg_cbm: float
    total_qty_delta_pct: float
    unassigned_count: int
    approval_required_count: int
    settled_touched_count: int
    warnings_json: list[str] = []
    unassigned_json: list[dict[str, Any]] = []
    is_selected: bool
    units: list[ContainerUnitOut] = []


class ContainerBatchSummary(OrmBase):
    id: int
    batch_code: str
    title: str
    market: str
    factory_code: str
    capacity_mode: str
    selected_plan_id: int | None = None
    status: str
    params_json: dict[str, Any] = {}
    created_at: datetime | None = None


class ContainerBatchDetail(ContainerBatchSummary):
    plans: list[ContainerPlanOut] = []


# --- Revisions ---
class CreateRevisionFromPlanRequest(BaseModel):
    plan_id: int
    title: str | None = None
    email_reviewer: str = "Mini / Sandy"
    revlog_reviewer: str = "Ansumwi / Raksha"


class CreateRevisionFromExceptionsRequest(BaseModel):
    exception_ids: list[int]
    market: str = "US"
    title: str = "CN/ID 产地 Item 错配取消重下申请"


class RevisionItemPatch(BaseModel):
    revised_field: str | None = None
    new_value: str | None = None
    revision_reason: str | None = None
    rvsn_comment_text: str | None = None
    supplier_remark: str | None = None
    pm_comment: str | None = None
    rm_comment: str | None = None
    rm_feedback_date: date | None = None


class RevisionStageTransition(BaseModel):
    action: str = Field(
        pattern="^(SEND_EMAIL|BUYER_APPROVE|BUYER_REJECT|SUBMIT_REVLOG|REVLOG_APPROVE|REOPEN)$"
    )
    note: str = ""


class RevisionItemOut(OrmBase):
    id: int
    batch_id: int
    po_line_id: int | None = None
    supplier_name: str
    buyer_name: str
    po_nbr: str
    po_type: int
    event_code: str
    po_qty_carton: int
    po_ship_date: date | None = None
    instore_date: date | None = None
    item_number: str
    item_description: str
    loading_port: str
    destination: str
    revised_field: str
    new_value: str
    qty_delta: int | None = None
    revision_reason: str
    rvsn_comment_text: str
    request_submit_date: date
    supplier_remark: str
    pm_comment: str
    rm_comment: str
    rm_feedback_date: date | None = None


class RevisionBatchOut(OrmBase):
    id: int
    batch_code: str
    title: str
    market: str
    form_type: str
    container_batch_id: int | None = None
    email_stage_status: str
    email_reviewer: str
    email_sent_at: datetime | None = None
    email_approved_at: datetime | None = None
    revlog_stage_status: str
    revlog_reviewer: str
    revlog_submitted_at: datetime | None = None
    revlog_approved_at: datetime | None = None
    email_draft_subject: str | None = None
    email_draft_body: str | None = None
    notes: str | None = None
    created_at: datetime | None = None
    items: list[RevisionItemOut] = []


class AuditLogOut(OrmBase):
    id: int
    entity_type: str
    entity_id: str
    action: str
    actor: str
    detail_json: dict[str, Any] = {}
    created_at: datetime | None = None
