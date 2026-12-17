"""Normalized SQLAlchemy 2.0 ORM models covering all 5 v1.0 entity domains (PG16-ready)."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# 1. Master Data & Configurable Rules
# ---------------------------------------------------------------------------
class SkuMaster(Base):
    __tablename__ = "sku_master"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku_key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    vendor_stock_nbr: Mapped[str] = mapped_column(String(64), default="", index=True)
    ea_material_code: Mapped[str] = mapped_column(String(64), default="")
    primary_item_number: Mapped[str] = mapped_column(String(32), default="", index=True)
    cn_item_number: Mapped[str] = mapped_column(String(64), default="")
    id_item_number: Mapped[str] = mapped_column(String(64), default="")
    brand: Mapped[str] = mapped_column(String(64), default="")
    description: Mapped[str] = mapped_column(String(240), default="")
    updated_desc: Mapped[str] = mapped_column(String(240), default="")
    full_name: Mapped[str] = mapped_column(String(320), default="")
    sub_category: Mapped[str] = mapped_column(String(64), default="")
    category: Mapped[str] = mapped_column(
        String(24), default="BIKE"
    )  # BIKE / EBIKE / ACCESSORY
    factory_code: Mapped[str] = mapped_column(String(16), default="DF")  # DF / YC
    channel_raw: Mapped[str] = mapped_column(String(80), default="")
    channel_attr: Mapped[str] = mapped_column(
        String(24), default="UNKNOWN"
    )  # OMNI / DOTCOM / STORE / UNKNOWN
    season: Mapped[str] = mapped_column(String(32), default="")
    lead_time_days: Mapped[int] = mapped_column(Integer, default=60)
    frame_model_key: Mapped[str] = mapped_column(String(80), default="")
    market: Mapped[str] = mapped_column(String(8), default="US")

    # Dimensions & CBM (3 sets: RL / Actual / Booking)
    gross_weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    box_l_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    box_w_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    box_h_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    cbm_actual: Mapped[float | None] = mapped_column(Float, nullable=True)
    cbm_booking: Mapped[float | None] = mapped_column(Float, nullable=True)
    cbm_source: Mapped[str] = mapped_column(
        String(24), default="MISSING"
    )  # LOADING / QUOTE_LWH / MISSING / ANOMALY
    dim_anomaly_note: Mapped[str] = mapped_column(String(240), default="")
    std_load_40hq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    std_load_40gp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    std_load_20gp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_cbm_40hq: Mapped[float | None] = mapped_column(Float, nullable=True)
    swelling_factor: Mapped[float] = mapped_column(Float, default=1.0)
    tube_max_avail_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Sensitive price/cost fields (stripped by AI Gateway & RBAC for factory roles)
    fob_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_fob: Mapped[float | None] = mapped_column(Float, nullable=True)
    store_cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    duty: Mapped[float | None] = mapped_column(Float, nullable=True)
    invoice_price_rmb: Mapped[float | None] = mapped_column(Float, nullable=True)
    customs_price_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    earliest_ship_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    quote_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    in_loading_sheet: Mapped[bool] = mapped_column(Boolean, default=False)


class SkuItemMapping(Base):
    __tablename__ = "sku_item_mapping"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku_id: Mapped[int] = mapped_column(
        ForeignKey("sku_master.id", ondelete="CASCADE"), index=True
    )
    item_number: Mapped[str] = mapped_column(String(32), index=True)
    market: Mapped[str] = mapped_column(String(8), default="US")
    origin_country: Mapped[str] = mapped_column(String(8), default="ID")  # CN / ID / KH
    is_active_valid: Mapped[bool] = mapped_column(Boolean, default=True)
    replaced_by_item_number: Mapped[str] = mapped_column(String(32), default="")
    note: Mapped[str] = mapped_column(String(200), default="")


class PortWarehouse(Base):
    __tablename__ = "port_warehouse"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    canonical_name: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    whse_nbr: Mapped[str] = mapped_column(String(16), default="")
    po_type: Mapped[str] = mapped_column(String(8), default="40")
    hub: Mapped[str] = mapped_column(String(32), default="")
    kind: Mapped[str] = mapped_column(
        String(16), default="STORAGE"
    )  # STORAGE / FLOW / VDC
    market: Mapped[str] = mapped_column(String(8), default="US")
    default_transit_days: Mapped[int] = mapped_column(Integer, default=45)
    empirical_median_transit_days: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )


class PortPairRule(Base):
    __tablename__ = "port_pair_rule"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    port_a: Mapped[str] = mapped_column(String(64), index=True)
    port_b: Mapped[str] = mapped_column(String(64), index=True)
    rule_group: Mapped[str] = mapped_column(
        String(24), default="SAME_HUB"
    )  # CROSS_FLOW / SPECIAL_CROSS / SAME_HUB
    product_type: Mapped[str] = mapped_column(
        String(16), default="ALL"
    )  # ALL / EBIKE / BIKE
    allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    need_mini_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    is_conflict_point: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(String(240), default="")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


class RuleConfig(Base):
    __tablename__ = "rule_config"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(160), default="")
    value_json: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


# ---------------------------------------------------------------------------
# 2. Orders, Snapshots, Diff & Exceptions
# ---------------------------------------------------------------------------
class OrderSnapshot(Base):
    __tablename__ = "line_level_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    label: Mapped[str] = mapped_column(String(160), default="")
    filename: Mapped[str] = mapped_column(String(240), default="")
    market: Mapped[str] = mapped_column(String(8), default="US")
    schema_version: Mapped[str] = mapped_column(String(16), default="69col")
    source_kind: Mapped[str] = mapped_column(
        String(24), default="REAL"
    )  # REAL / REPLAY / UPLOAD
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False)
    baseline_code: Mapped[str] = mapped_column(String(64), default="")
    line_count: Mapped[int] = mapped_column(Integer, default=0)
    po_count: Mapped[int] = mapped_column(Integer, default=0)
    qty_total: Mapped[int] = mapped_column(Integer, default=0)
    cbm_total: Mapped[float] = mapped_column(Float, default=0.0)
    column_mapping_json: Mapped[list] = mapped_column(JSON, default=list)
    diff_summary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    cpv_broadcast: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


class PoLine(Base):
    __tablename__ = "po_line"
    __table_args__ = (
        Index("ix_po_line_snap_po", "snapshot_id", "po_nbr"),
        Index("ix_po_line_snap_item", "snapshot_id", "item_number"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("line_level_snapshots.id", ondelete="CASCADE"), index=True
    )
    line_key: Mapped[str] = mapped_column(
        String(80), index=True
    )  # market|po_nbr|po_line_nbr|item
    market: Mapped[str] = mapped_column(String(8), default="US")
    dept_nbr: Mapped[str] = mapped_column(String(16), default="")
    po_nbr: Mapped[str] = mapped_column(String(32), index=True)
    po_line_nbr: Mapped[str] = mapped_column(String(16), default="1")
    po_type: Mapped[str] = mapped_column(String(8), default="40")
    po_create_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    item_number: Mapped[str] = mapped_column(String(32), default="")
    vendor_stock_nbr: Mapped[str] = mapped_column(String(64), default="")
    color: Mapped[str] = mapped_column(String(48), default="")
    description: Mapped[str] = mapped_column(String(240), default="")
    buyer_name: Mapped[str] = mapped_column(String(120), default="")
    supplier_name: Mapped[str] = mapped_column(
        String(160), default="SHANGHAI PHOENIX IMP.& EXP.CO, LTD"
    )
    factory_raw: Mapped[str] = mapped_column(String(160), default="")
    factory_code: Mapped[str] = mapped_column(String(16), default="DF")
    category: Mapped[str] = mapped_column(String(24), default="BIKE")
    season: Mapped[str] = mapped_column(String(48), default="")
    event_code: Mapped[str] = mapped_column(String(48), default="")
    destination_raw: Mapped[str] = mapped_column(String(120), default="")
    destination_port: Mapped[str] = mapped_column(String(64), default="", index=True)
    origin_country: Mapped[str] = mapped_column(String(16), default="")
    loading_port: Mapped[str] = mapped_column(String(64), default="SHANGHAI")

    qty_original: Mapped[int] = mapped_column(Integer, default=0)
    lead_time: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ship_date_original: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    ship_date_latest: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    cargo_ready_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    instore_date_original: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    instore_date_latest: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    maap_original: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    maap_revised: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    atd_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)

    revision_reason: Mapped[str] = mapped_column(String(160), default="")
    revision_comment: Mapped[str] = mapped_column(String(240), default="")
    milestone_risk: Mapped[str] = mapped_column(String(48), default="")
    booking_risk: Mapped[str] = mapped_column(String(48), default="")
    final_inspection_risk: Mapped[str] = mapped_column(String(48), default="")
    final_inspection_result: Mapped[str] = mapped_column(String(48), default="")
    shipment_readiness_risk: Mapped[str] = mapped_column(String(48), default="")

    sku_id: Mapped[int | None] = mapped_column(
        ForeignKey("sku_master.id", ondelete="SET NULL"), nullable=True
    )
    unit_cbm: Mapped[float | None] = mapped_column(Float, nullable=True)
    line_cbm: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    is_settled: Mapped[bool] = mapped_column(Boolean, default=False)
    can_consolidate: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(24), default="RECEIVED")


class PoSnapshotDiff(Base):
    __tablename__ = "po_snapshot_diff"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("line_level_snapshots.id", ondelete="CASCADE"), index=True
    )
    baseline_code: Mapped[str] = mapped_column(String(64), default="")
    diff_type: Mapped[str] = mapped_column(
        String(24), index=True
    )  # ADDED / REMOVED / SHIP_DATE_JUMP / QTY_CHANGE
    is_known_pending: Mapped[bool] = mapped_column(Boolean, default=False)
    po_nbr: Mapped[str] = mapped_column(String(32), default="")
    po_line_nbr: Mapped[str] = mapped_column(String(16), default="")
    item_number: Mapped[str] = mapped_column(String(32), default="")
    description: Mapped[str] = mapped_column(String(200), default="")
    destination_port: Mapped[str] = mapped_column(String(64), default="")
    old_value: Mapped[str] = mapped_column(String(64), default="")
    new_value: Mapped[str] = mapped_column(String(64), default="")
    delta_num: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(String(240), default="")


class PoException(Base):
    __tablename__ = "po_exception"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("line_level_snapshots.id", ondelete="CASCADE"), index=True
    )
    po_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("po_line.id", ondelete="SET NULL"), nullable=True
    )
    rule_code: Mapped[str] = mapped_column(String(32), index=True)
    severity: Mapped[str] = mapped_column(String(16), index=True)  # BLOCK / WARN / INFO
    po_nbr: Mapped[str] = mapped_column(String(32), default="")
    po_type: Mapped[str] = mapped_column(String(8), default="")
    item_number: Mapped[str] = mapped_column(String(32), default="")
    description: Mapped[str] = mapped_column(String(200), default="")
    destination_port: Mapped[str] = mapped_column(String(64), default="")
    factory_code: Mapped[str] = mapped_column(String(16), default="")
    qty: Mapped[int] = mapped_column(Integer, default=0)
    allow_container_analysis: Mapped[bool] = mapped_column(Boolean, default=True)
    message: Mapped[str] = mapped_column(String(320), default="")
    suggestion: Mapped[str] = mapped_column(String(320), default="")
    meta_json: Mapped[dict] = mapped_column(JSON, default=dict)
    disposition: Mapped[str] = mapped_column(
        String(24), default="OPEN"
    )  # OPEN / WAIVED / SENT_TO_D7 / RESOLVED
    disposition_note: Mapped[str] = mapped_column(String(240), default="")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


# ---------------------------------------------------------------------------
# 3. Factory Returns & Container Consolidation
# ---------------------------------------------------------------------------
class FactoryReturnLine(Base):
    __tablename__ = "factory_return_line"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_tag: Mapped[str] = mapped_column(String(64), default="2026-12-02", index=True)
    factory_code: Mapped[str] = mapped_column(String(16), index=True)  # YC / DF
    filename: Mapped[str] = mapped_column(String(200), default="")
    po_nbr: Mapped[str] = mapped_column(String(32), index=True)
    po_type: Mapped[str] = mapped_column(String(8), default="40")
    item_number: Mapped[str] = mapped_column(String(32), default="")
    description: Mapped[str] = mapped_column(String(200), default="")
    order_qty: Mapped[int] = mapped_column(Integer, default=0)
    sh_suggested_qty: Mapped[int] = mapped_column(Integer, default=0)
    factory_qty: Mapped[int] = mapped_column(Integer, default=0)
    unit_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    sh_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    factory_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    fcl_group_id: Mapped[str] = mapped_column(String(48), default="")
    fcl_text: Mapped[str] = mapped_column(String(32), default="")
    fcl_count: Mapped[int] = mapped_column(Integer, default=0)
    container_type: Mapped[str] = mapped_column(String(16), default="40HQ")
    destination_port: Mapped[str] = mapped_column(String(64), default="")
    ship_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    instore_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    event_code: Mapped[str] = mapped_column(String(48), default="")
    packing_note: Mapped[str] = mapped_column(Text, default="")


class ContainerPlan(Base):
    __tablename__ = "container_plan"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_code: Mapped[str] = mapped_column(String(64), index=True)
    scope: Mapped[str] = mapped_column(String(48), default="preset_12_2_full")
    strategy: Mapped[str] = mapped_column(
        String(32), default="balanced"
    )  # balanced / minimal_change / clear_backlog
    strategy_label: Mapped[str] = mapped_column(String(64), default="")
    engine_used: Mapped[str] = mapped_column(String(32), default="cpsat")
    elapsed_ms: Mapped[int] = mapped_column(Integer, default=0)
    snapshot_code: Mapped[str] = mapped_column(String(64), default="")
    unit_count: Mapped[int] = mapped_column(Integer, default=0)
    po_count: Mapped[int] = mapped_column(Integer, default=0)
    line_count: Mapped[int] = mapped_column(Integer, default=0)
    total_qty_orig: Mapped[int] = mapped_column(Integer, default=0)
    total_qty_plan: Mapped[int] = mapped_column(Integer, default=0)
    total_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    total_capacity_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    avg_fill_rate: Mapped[float] = mapped_column(Float, default=0.0)
    avg_qty_dev_pct: Mapped[float] = mapped_column(Float, default=0.0)
    need_mini_count: Mapped[int] = mapped_column(Integer, default=0)
    split_po_alerts_json: Mapped[list] = mapped_column(JSON, default=list)
    constraints_json: Mapped[dict] = mapped_column(JSON, default=dict)
    excluded_lines_json: Mapped[list] = mapped_column(JSON, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)

    units: Mapped[list["ContainerUnit"]] = relationship(
        back_populates="plan",
        cascade="all, delete-orphan",
        order_by="ContainerUnit.seq_no",
    )


class ContainerUnit(Base):
    __tablename__ = "container_unit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("container_plan.id", ondelete="CASCADE"), index=True
    )
    seq_no: Mapped[int] = mapped_column(Integer, default=1)
    unit_code: Mapped[str] = mapped_column(String(32), default="C-01")
    factory_code: Mapped[str] = mapped_column(String(16), default="YC")
    category: Mapped[str] = mapped_column(String(24), default="EBIKE")
    container_type: Mapped[str] = mapped_column(String(16), default="40HQ")
    primary_port: Mapped[str] = mapped_column(String(64), default="")
    ports_json: Mapped[list] = mapped_column(JSON, default=list)
    is_cross_port: Mapped[bool] = mapped_column(Boolean, default=False)
    need_mini_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    pairing_note: Mapped[str] = mapped_column(String(200), default="")
    ship_date_unified: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    maap_note: Mapped[str] = mapped_column(String(160), default="")
    total_qty: Mapped[int] = mapped_column(Integer, default=0)
    raw_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    effective_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    capacity_cbm: Mapped[float] = mapped_column(Float, default=69.5)
    fill_rate: Mapped[float] = mapped_column(Float, default=0.0)
    total_weight_kg: Mapped[float] = mapped_column(Float, default=0.0)
    fill_status: Mapped[str] = mapped_column(
        String(24), default="OPTIMAL"
    )  # UNDER / OPTIMAL / WARN_BULGE / OVER
    layout_json: Mapped[dict] = mapped_column(JSON, default=dict)
    factory_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    factory_remark: Mapped[str] = mapped_column(Text, default="")

    plan: Mapped[ContainerPlan] = relationship(back_populates="units")
    items: Mapped[list["ContainerAllocItem"]] = relationship(
        back_populates="unit",
        cascade="all, delete-orphan",
        order_by="ContainerAllocItem.id",
    )


class ContainerAllocItem(Base):
    __tablename__ = "container_alloc_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    unit_id: Mapped[int] = mapped_column(
        ForeignKey("container_unit.id", ondelete="CASCADE"), index=True
    )
    po_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    po_nbr: Mapped[str] = mapped_column(String(32), default="")
    po_line_nbr: Mapped[str] = mapped_column(String(16), default="1")
    po_type: Mapped[str] = mapped_column(String(8), default="40")
    item_number: Mapped[str] = mapped_column(String(32), default="")
    vendor_stock_nbr: Mapped[str] = mapped_column(String(64), default="")
    description: Mapped[str] = mapped_column(String(200), default="")
    destination_port: Mapped[str] = mapped_column(String(64), default="")
    event_code: Mapped[str] = mapped_column(String(48), default="")
    ship_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    instore_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    buyer_name: Mapped[str] = mapped_column(String(120), default="")
    qty_original: Mapped[int] = mapped_column(Integer, default=0)
    qty_suggested: Mapped[int] = mapped_column(Integer, default=0)
    qty_factory_confirmed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unit_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    swelling_factor: Mapped[float] = mapped_column(Float, default=1.0)
    unit_weight_kg: Mapped[float] = mapped_column(Float, default=0.0)
    box_l_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    box_w_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    box_h_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    raw_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    effective_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    is_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    is_settled: Mapped[bool] = mapped_column(Boolean, default=False)
    is_split_line: Mapped[bool] = mapped_column(Boolean, default=False)
    packing_note: Mapped[str] = mapped_column(String(240), default="")

    unit: Mapped[ContainerUnit] = relationship(back_populates="items")


class ContainerPlanVersion(Base):
    __tablename__ = "container_plan_version"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("container_plan.id", ondelete="CASCADE"), index=True
    )
    version_tag: Mapped[str] = mapped_column(String(32), default="V1")
    title: Mapped[str] = mapped_column(String(120), default="")
    author_role: Mapped[str] = mapped_column(String(32), default="ops")
    summary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    snapshot_json: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


# ---------------------------------------------------------------------------
# 4. D7 / D9 Revision & Dual-Stage Approval
# ---------------------------------------------------------------------------
class RevisionBatch(Base):
    __tablename__ = "revision_batch"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    market: Mapped[str] = mapped_column(String(8), default="US")
    form_type: Mapped[str] = mapped_column(String(8), default="D7")  # D7 / D9
    source_kind: Mapped[str] = mapped_column(
        String(32), default="MANUAL"
    )  # MANUAL / CONTAINER_PLAN / ORIGIN_MISMATCH
    source_ref: Mapped[str] = mapped_column(String(64), default="")
    title: Mapped[str] = mapped_column(String(180), default="")
    xlsx_filename: Mapped[str] = mapped_column(String(200), default="")
    eml_filename: Mapped[str] = mapped_column(String(200), default="")
    email_to: Mapped[str] = mapped_column(
        String(200), default="Mini / Sandy (Walmart US D07)"
    )
    email_subject: Mapped[str] = mapped_column(String(240), default="")
    email_body: Mapped[str] = mapped_column(Text, default="")
    total_cartons: Mapped[int] = mapped_column(Integer, default=0)
    # Dual-stage approval state machine
    stage1_email_status: Mapped[str] = mapped_column(
        String(24), default="DRAFT"
    )  # DRAFT / SENT / APPROVED / REJECTED
    stage1_approver: Mapped[str] = mapped_column(String(64), default="Mini / Sandy")
    stage1_sent_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    stage1_decided_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    stage2_revlog_status: Mapped[str] = mapped_column(
        String(24), default="NOT_SUBMITTED"
    )  # NOT_SUBMITTED / SUBMITTED / APPROVED / REJECTED
    stage2_approver: Mapped[str] = mapped_column(String(64), default="Ansumwi / Raksha")
    stage2_submitted_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    stage2_decided_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    remark: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)

    items: Mapped[list["RevisionItem"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan", order_by="RevisionItem.id"
    )


class RevisionItem(Base):
    __tablename__ = "revision_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("revision_batch.id", ondelete="CASCADE"), index=True
    )
    supplier_name: Mapped[str] = mapped_column(
        String(160), default="SHANGHAI PHOENIX IMP.& EXP.CO, LTD"
    )
    buyer: Mapped[str] = mapped_column(String(120), default="")
    po_nbr: Mapped[str] = mapped_column(String(32), default="")
    po_type: Mapped[str] = mapped_column(String(8), default="40")
    event_code: Mapped[str] = mapped_column(String(48), default="")
    qty_carton: Mapped[int] = mapped_column(Integer, default=0)
    ship_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    instore_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    item_number: Mapped[str] = mapped_column(String(32), default="")
    description: Mapped[str] = mapped_column(String(200), default="")
    loading_port: Mapped[str] = mapped_column(String(64), default="SHANGHAI")
    destination: Mapped[str] = mapped_column(String(64), default="")
    revised_field: Mapped[str] = mapped_column(String(64), default="Supplier Ship Date")
    old_value: Mapped[str] = mapped_column(String(64), default="")
    new_value: Mapped[str] = mapped_column(String(64), default="")
    delta_label: Mapped[str] = mapped_column(String(64), default="")
    revision_reason: Mapped[str] = mapped_column(
        String(120), default="Supplier - Other"
    )
    rvsn_comment: Mapped[str] = mapped_column(String(240), default="")
    supplier_remark: Mapped[str] = mapped_column(String(240), default="")
    transit_offset_used: Mapped[int | None] = mapped_column(Integer, nullable=True)

    batch: Mapped[RevisionBatch] = relationship(back_populates="items")


# ---------------------------------------------------------------------------
# 5. Phase 2: Demand Write-off, RCEP COO Ledger, Tubes, ORT + Dotcom Forecast
# ---------------------------------------------------------------------------
class DemandOrderLine(Base):
    __tablename__ = "demand_order_line"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    row_key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    order_no: Mapped[str] = mapped_column(String(80), index=True)
    line_no: Mapped[str] = mapped_column(String(16), default="")
    factory_name: Mapped[str] = mapped_column(String(32), default="")
    factory_code: Mapped[str] = mapped_column(String(16), default="DF")
    market: Mapped[str] = mapped_column(String(16), default="美国")
    category: Mapped[str] = mapped_column(String(24), default="pedal")
    order_kind: Mapped[str] = mapped_column(String(32), default="正式单", index=True)
    order_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    status_raw: Mapped[str] = mapped_column(String(32), default="")
    item_number: Mapped[str] = mapped_column(String(32), default="", index=True)
    description: Mapped[str] = mapped_column(String(240), default="")
    qty_ordered: Mapped[int] = mapped_column(Integer, default=0)
    qty_written_off_init: Mapped[int] = mapped_column(Integer, default=0)
    qty_written_off_sim: Mapped[int] = mapped_column(Integer, default=0)
    qty_remaining: Mapped[int] = mapped_column(Integer, default=0)
    is_writeoff_eligible: Mapped[bool] = mapped_column(Boolean, default=True)
    factory_due_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    invoice_price_rmb: Mapped[float | None] = mapped_column(Float, nullable=True)
    remark: Mapped[str] = mapped_column(String(240), default="")


class DemandWriteoff(Base):
    __tablename__ = "demand_writeoff"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    demand_line_id: Mapped[int] = mapped_column(
        ForeignKey("demand_order_line.id", ondelete="CASCADE"), index=True
    )
    demand_row_key: Mapped[str] = mapped_column(String(80), default="")
    po_nbr: Mapped[str] = mapped_column(String(32), default="")
    item_number: Mapped[str] = mapped_column(String(32), default="")
    allocated_qty: Mapped[int] = mapped_column(Integer, default=0)
    method: Mapped[str] = mapped_column(String(16), default="FIFO")
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


class RcepCooEntry(Base):
    __tablename__ = "rcep_coo_entry"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    frame_desc: Mapped[str] = mapped_column(String(200), default="")
    model_no: Mapped[str] = mapped_column(String(80), index=True)
    item_desc: Mapped[str] = mapped_column(String(160), default="")
    qty_sets: Mapped[int] = mapped_column(Integer, default=0)
    rcep_cert_no: Mapped[str] = mapped_column(String(80), default="")
    invoice_no: Mapped[str] = mapped_column(String(80), default="")


class TubeShipment(Base):
    __tablename__ = "tube_shipment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="")
    container_info: Mapped[str] = mapped_column(String(48), default="")
    etd: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    eta: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    qty: Mapped[int] = mapped_column(Integer, default=0)
    remaining_qty: Mapped[int] = mapped_column(Integer, default=0)
    model_desc: Mapped[str] = mapped_column(String(200), default="")
    invoice_no: Mapped[str] = mapped_column(String(80), default="")
    tube_unit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    complaint_note: Mapped[str] = mapped_column(String(200), default="")


class ForecastSkuRow(Base):
    __tablename__ = "forecast_sku_row"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    week_code: Mapped[str] = mapped_column(String(16), default="202641")
    item_number: Mapped[str] = mapped_column(String(32), index=True)
    description: Mapped[str] = mapped_column(String(200), default="")
    supplier_desc: Mapped[str] = mapped_column(String(200), default="")
    category: Mapped[str] = mapped_column(String(24), default="BIKE")
    traited_stores: Mapped[int] = mapped_column(Integer, default=0)
    in_stock_pct: Mapped[float] = mapped_column(Float, default=0.0)
    lw_sales: Mapped[float] = mapped_column(Float, default=0.0)
    l13w_avg: Mapped[float] = mapped_column(Float, default=0.0)
    upsw: Mapped[float] = mapped_column(Float, default=0.0)
    store_inv: Mapped[int] = mapped_column(Integer, default=0)
    wh_inv: Mapped[int] = mapped_column(Integer, default=0)
    wos: Mapped[float] = mapped_column(Float, default=0.0)
    callout: Mapped[str] = mapped_column(String(120), default="")
    ort_dc_count: Mapped[int] = mapped_column(Integer, default=0)
    dotcom_l4w_units: Mapped[int] = mapped_column(Integer, default=0)
    dotcom_on_hand: Mapped[int] = mapped_column(Integer, default=0)
    bias_factor: Mapped[float] = mapped_column(Float, default=1.0)
    open_po_qty: Mapped[int] = mapped_column(Integer, default=0)
    open_forecast_demand_qty: Mapped[int] = mapped_column(Integer, default=0)


class DotcomWeeklyPoint(Base):
    __tablename__ = "dotcom_weekly_point"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    week_code: Mapped[str] = mapped_column(String(16), index=True)
    subcategory: Mapped[str] = mapped_column(String(64), default="")
    item_number: Mapped[str] = mapped_column(String(32), index=True)
    description: Mapped[str] = mapped_column(String(200), default="")
    sales_ty_usd: Mapped[float] = mapped_column(Float, default=0.0)
    sales_ly_usd: Mapped[float] = mapped_column(Float, default=0.0)
    units_ty: Mapped[int] = mapped_column(Integer, default=0)
    units_ly: Mapped[int] = mapped_column(Integer, default=0)
    ats_ty: Mapped[int] = mapped_column(Integer, default=0)
    on_hand_ty: Mapped[int] = mapped_column(Integer, default=0)


class OrtSummary(Base):
    __tablename__ = "ort_summary"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    week_code: Mapped[str] = mapped_column(String(16), default="202640")
    filename: Mapped[str] = mapped_column(String(200), default="")
    sheet_count: Mapped[int] = mapped_column(Integer, default=0)
    max_columns: Mapped[int] = mapped_column(Integer, default=0)
    dc_item_rows: Mapped[int] = mapped_column(Integer, default=0)
    unique_items: Mapped[int] = mapped_column(Integer, default=0)
    sheets_meta_json: Mapped[list] = mapped_column(JSON, default=list)


# ---------------------------------------------------------------------------
# 6. SLA Alerts, AI Gateway Logs & Audit Trail
# ---------------------------------------------------------------------------
class SlaAlertState(Base):
    __tablename__ = "sla_alert_state"

    alert_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    status: Mapped[str] = mapped_column(
        String(24), default="OPEN"
    )  # OPEN / ACKED / RESOLVED
    note: Mapped[str] = mapped_column(String(240), default="")
    updated_by: Mapped[str] = mapped_column(String(64), default="ops")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


class AiGatewayLog(Base):
    __tablename__ = "ai_gateway_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    action: Mapped[str] = mapped_column(String(48), default="nl_parse")
    engine: Mapped[str] = mapped_column(String(48), default="local-rule-nlu")
    actor_role: Mapped[str] = mapped_column(String(32), default="ops")
    removed_fields_json: Mapped[list] = mapped_column(JSON, default=list)
    removed_count: Mapped[int] = mapped_column(Integer, default=0)
    raw_preview_json: Mapped[dict] = mapped_column(JSON, default=dict)
    sanitized_payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    output_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_role: Mapped[str] = mapped_column(String(32), default="ops")
    module: Mapped[str] = mapped_column(String(32), index=True)
    action: Mapped[str] = mapped_column(String(48))
    target: Mapped[str] = mapped_column(String(120), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


class Batch(Base):
    __tablename__ = "order_batches"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(250), unique=True)
    factory: Mapped[str]
    status: Mapped[str] = mapped_column(default="DRAFT")
    version: Mapped[int] = mapped_column(default=1)
    lines: Mapped[list] = mapped_column(JSON)
    inspection: Mapped[str] = mapped_column(default="PENDING")
    stage: Mapped[int] = mapped_column(default=0)
    __mapper_args__ = {"version_id_col": version}


class Record:
    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("order_batches.id"), index=True
    )
    data: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[dt.datetime] = mapped_column(default=_utcnow)


class Revision(Record, Base):
    __tablename__ = "revision_logs"


class Review(Record, Base):
    __tablename__ = "pending_reviews"


class Event(Record, Base):
    __tablename__ = "feishu_events"


class Inspection(Record, Base):
    __tablename__ = "inspections"


class Bill(Record, Base):
    __tablename__ = "billing_drafts"


class Risk(Record, Base):
    __tablename__ = "risk_events"


class Allocation(Record, Base):
    __tablename__ = "allocations"
    run: Mapped[str]
    superseded_by: Mapped[str | None]


class Virtual(Record, Base):
    __tablename__ = "virtual_demands"


class Signal(Record, Base):
    __tablename__ = "forecast_signals"


class Plan(Record, Base):
    __tablename__ = "packing_versions"
