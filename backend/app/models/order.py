from datetime import date, datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class UploadSnapshot(Base):
    __tablename__ = "upload_snapshot"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    market: Mapped[str] = mapped_column(String(8), default="US", index=True)
    # LINE_LEVEL / NEW_ORDER / WM_QUOTE / FACTORY_RETURN
    source_type: Mapped[str] = mapped_column(String(32), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    schema_variant: Mapped[str | None] = mapped_column(String(64), nullable=True)
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    new_rows: Mapped[int] = mapped_column(Integer, default=0)
    changed_rows: Mapped[int] = mapped_column(Integer, default=0)
    exception_rows: Mapped[int] = mapped_column(Integer, default=0)
    summary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    cpv_broadcast_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    diffs: Mapped[list["PoSnapshotDiff"]] = relationship(back_populates="snapshot", cascade="all, delete-orphan")


class PoLine(Base):
    __tablename__ = "po_line"
    __table_args__ = (UniqueConstraint("market", "po_nbr", "po_line_nbr", name="uq_po_line_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    market: Mapped[str] = mapped_column(String(8), default="US", index=True)
    dept_nbr: Mapped[str | None] = mapped_column(String(16), nullable=True)
    po_nbr: Mapped[str] = mapped_column(String(64), index=True)
    po_line_nbr: Mapped[str] = mapped_column(String(32), default="1")
    is_intention_order: Mapped[bool] = mapped_column(Boolean, default=False)
    po_type: Mapped[int] = mapped_column(Integer, default=40, index=True)
    event_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    season: Mapped[str | None] = mapped_column(String(32), nullable=True)
    buyer_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    po_create_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    item_number: Mapped[str] = mapped_column(String(64), index=True)
    upc: Mapped[str | None] = mapped_column(String(64), nullable=True)
    vendor_stock_nbr: Mapped[str | None] = mapped_column(String(64), nullable=True)
    product_desc: Mapped[str] = mapped_column(String(255), default="")
    sku_id: Mapped[int | None] = mapped_column(ForeignKey("sku_master.id", ondelete="SET NULL"), nullable=True)
    category: Mapped[str] = mapped_column(String(32), default="PEDAL", index=True)
    factory_code: Mapped[str] = mapped_column(String(16), default="DF", index=True)
    loading_port: Mapped[str] = mapped_column(String(32), default="SHANGHAI", index=True)
    origin_country: Mapped[str] = mapped_column(String(8), default="ID", index=True)

    whse_nbr: Mapped[str | None] = mapped_column(String(32), nullable=True)
    destination_raw: Mapped[str] = mapped_column(String(128), default="")
    port_code: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    vnpk_qty: Mapped[int] = mapped_column(Integer, default=1)

    # Three-tier qty & date tracking (Original LL / Latest LL / Suggested / Approved)
    qty_original: Mapped[int] = mapped_column(Integer, default=0)
    qty_latest: Mapped[int] = mapped_column(Integer, default=0)
    qty_suggested: Mapped[int | None] = mapped_column(Integer, nullable=True)
    qty_approved: Mapped[int | None] = mapped_column(Integer, nullable=True)

    ship_date_original: Mapped[date | None] = mapped_column(Date, nullable=True)
    ship_date_latest: Mapped[date | None] = mapped_column(Date, nullable=True)
    ship_date_revised: Mapped[date | None] = mapped_column(Date, nullable=True)
    instore_date_original: Mapped[date | None] = mapped_column(Date, nullable=True)
    instore_date_revised: Mapped[date | None] = mapped_column(Date, nullable=True)
    cargo_ready_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # RECEIVED / EXCEPTION / PLANNING / D7_PENDING / REVLOG_PENDING / ORDERED / SHIPPED / CANCELLED
    status: Mapped[str] = mapped_column(String(32), default="RECEIVED", index=True)
    is_settled: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    dispatch_blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    last_snapshot_id: Mapped[int | None] = mapped_column(
        ForeignKey("upload_snapshot.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    exceptions: Mapped[list["PoException"]] = relationship(back_populates="po_line", cascade="all, delete-orphan")


class PoSnapshotDiff(Base):
    __tablename__ = "po_snapshot_diff"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("upload_snapshot.id", ondelete="CASCADE"), index=True)
    po_line_id: Mapped[int | None] = mapped_column(ForeignKey("po_line.id", ondelete="SET NULL"), nullable=True)
    po_nbr: Mapped[str] = mapped_column(String(64), index=True)
    po_line_nbr: Mapped[str] = mapped_column(String(32), default="1")
    # NEW_LINE / SHIP_DATE_JUMP / QTY_CHANGED / DESTINATION_CHANGED / MISSING_FIELD
    diff_type: Mapped[str] = mapped_column(String(32), index=True)
    field_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    old_value: Mapped[str | None] = mapped_column(String(255), nullable=True)
    new_value: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_expected_pending_revision: Mapped[bool] = mapped_column(Boolean, default=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    snapshot: Mapped["UploadSnapshot"] = relationship(back_populates="diffs")


class PoException(Base):
    __tablename__ = "po_exception"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    po_line_id: Mapped[int | None] = mapped_column(ForeignKey("po_line.id", ondelete="CASCADE"), nullable=True, index=True)
    snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("upload_snapshot.id", ondelete="SET NULL"), nullable=True)
    po_nbr: Mapped[str] = mapped_column(String(64), index=True)
    item_number: Mapped[str] = mapped_column(String(64), default="")
    # MISSING_REQUIRED_FIELD / SHIP_DATE_JUMP / ORIGIN_ITEM_MISMATCH / CHANNEL_MISMATCH / NEW_ITEM_PREMATURE_REORDER
    exception_type: Mapped[str] = mapped_column(String(48), index=True)
    # CRITICAL / HIGH / MEDIUM
    severity: Mapped[str] = mapped_column(String(16), default="HIGH")
    # OPEN / ACKNOWLEDGED / RESOLVED
    status: Mapped[str] = mapped_column(String(16), default="OPEN", index=True)
    allow_fcl_planning: Mapped[bool] = mapped_column(Boolean, default=True)
    block_factory_dispatch: Mapped[bool] = mapped_column(Boolean, default=False)
    suggested_action: Mapped[str] = mapped_column(Text, default="")
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    po_line: Mapped[Optional["PoLine"]] = relationship(back_populates="exceptions")
