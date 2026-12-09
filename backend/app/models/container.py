from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class ContainerBatch(Base):
    __tablename__ = "container_batch"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(255))
    market: Mapped[str] = mapped_column(String(8), default="US")
    factory_code: Mapped[str] = mapped_column(String(16), default="YC")
    capacity_mode: Mapped[str] = mapped_column(String(24), default="STD_LOAD_RATIO")
    params_json: Mapped[dict] = mapped_column(JSON, default=dict)
    selected_plan_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # DRAFT / SOLVED / SENT_TO_FACTORY / FACTORY_CONFIRMED / FINALIZED
    status: Mapped[str] = mapped_column(String(24), default="DRAFT", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    plans: Mapped[list["ContainerPlan"]] = relationship(back_populates="batch", cascade="all, delete-orphan")


class ContainerPlan(Base):
    __tablename__ = "container_plan"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("container_batch.id", ondelete="CASCADE"), index=True)
    # BALANCED / MIN_CHANGE / CLEAR_BACKLOG / MANUAL
    strategy_code: Mapped[str] = mapped_column(String(32))
    strategy_label: Mapped[str] = mapped_column(String(64))
    version_no: Mapped[int] = mapped_column(Integer, default=1)
    capacity_mode: Mapped[str] = mapped_column(String(24), default="STD_LOAD_RATIO")
    total_containers: Mapped[int] = mapped_column(Integer, default=0)
    count_40hq: Mapped[int] = mapped_column(Integer, default=0)
    count_40gp: Mapped[int] = mapped_column(Integer, default=0)
    avg_fill_ratio: Mapped[float] = mapped_column(Float, default=0.0)
    avg_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    total_qty_delta_pct: Mapped[float] = mapped_column(Float, default=0.0)
    unassigned_count: Mapped[int] = mapped_column(Integer, default=0)
    approval_required_count: Mapped[int] = mapped_column(Integer, default=0)
    settled_touched_count: Mapped[int] = mapped_column(Integer, default=0)
    warnings_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    unassigned_json: Mapped[list[dict]] = mapped_column(JSON, default=list)
    is_selected: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    batch: Mapped["ContainerBatch"] = relationship(back_populates="plans")
    units: Mapped[list["ContainerUnit"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan", order_by="ContainerUnit.seq_no"
    )


class ContainerUnit(Base):
    __tablename__ = "container_unit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("container_plan.id", ondelete="CASCADE"), index=True)
    seq_no: Mapped[int] = mapped_column(Integer, default=1)
    container_label: Mapped[str] = mapped_column(String(64))
    container_type: Mapped[str] = mapped_column(String(16), default="40HQ")
    color_hex: Mapped[str] = mapped_column(String(16), default="DBEAFE")
    factory_code: Mapped[str] = mapped_column(String(16), default="YC")
    loading_port: Mapped[str] = mapped_column(String(32), default="NINGBO")
    origin_country: Mapped[str] = mapped_column(String(8), default="ID")
    port_codes_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    destination_summary: Mapped[str] = mapped_column(String(255), default="")
    planned_ship_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    flow_instore_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_pure_sku: Mapped[bool] = mapped_column(Boolean, default=False)

    total_qty: Mapped[int] = mapped_column(Integer, default=0)
    total_cbm: Mapped[float] = mapped_column(Float, default=0.0)
    fill_ratio: Mapped[float] = mapped_column(Float, default=0.0)
    # OPTIMAL / UNDERFILLED / OVERFILLED
    fill_status: Mapped[str] = mapped_column(String(24), default="OPTIMAL")
    requires_mini_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    touches_settled_po: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_po_split: Mapped[bool] = mapped_column(Boolean, default=False)
    violations_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    packing_summary: Mapped[str] = mapped_column(Text, default="")

    plan: Mapped["ContainerPlan"] = relationship(back_populates="units")
    items: Mapped[list["ContainerAllocItem"]] = relationship(
        back_populates="unit", cascade="all, delete-orphan", order_by="ContainerAllocItem.id"
    )


class ContainerAllocItem(Base):
    __tablename__ = "container_alloc_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("container_unit.id", ondelete="CASCADE"), index=True)
    po_line_id: Mapped[int | None] = mapped_column(ForeignKey("po_line.id", ondelete="SET NULL"), nullable=True, index=True)
    po_nbr: Mapped[str] = mapped_column(String(64))
    po_type: Mapped[int] = mapped_column(Integer, default=40)
    event_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    item_number: Mapped[str] = mapped_column(String(64))
    product_desc: Mapped[str] = mapped_column(String(255))
    destination: Mapped[str] = mapped_column(String(128))
    port_code: Mapped[str] = mapped_column(String(64))
    orig_qty: Mapped[int] = mapped_column(Integer, default=0)
    sh_suggested_qty: Mapped[int] = mapped_column(Integer, default=0)
    factory_confirmed_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cbm_per_unit: Mapped[float] = mapped_column(Float, default=0.0)
    std_load_40hq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    units_per_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_accessory_filler: Mapped[bool] = mapped_column(Boolean, default=False)
    is_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    is_settled: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_po_split: Mapped[bool] = mapped_column(Boolean, default=False)
    planned_ship_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    planned_instore_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    formula_note: Mapped[str | None] = mapped_column(String(128), nullable=True)
    packing_note: Mapped[str] = mapped_column(String(255), default="")

    unit: Mapped["ContainerUnit"] = relationship(back_populates="items")
