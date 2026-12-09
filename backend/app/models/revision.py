from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class RevisionBatch(Base):
    """Dual-state D7 (US) / D9 (CA) revision request batch."""

    __tablename__ = "revision_batch"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(255))
    market: Mapped[str] = mapped_column(String(8), default="US")
    form_type: Mapped[str] = mapped_column(String(8), default="D7")  # D7 / D9
    container_batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("container_batch.id", ondelete="SET NULL"), nullable=True
    )
    # Dual-state machine:
    # Stage 1 (Buyer Email): DRAFT -> EMAIL_SENT -> BUYER_APPROVED (or REJECTED)
    # Stage 2 (Retail Link Revision Log): REVLOG_SUBMITTED -> REVLOG_APPROVED
    email_stage_status: Mapped[str] = mapped_column(String(24), default="DRAFT", index=True)
    email_reviewer: Mapped[str] = mapped_column(String(64), default="Mini / Sandy")
    email_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    email_approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    revlog_stage_status: Mapped[str] = mapped_column(String(24), default="NOT_STARTED", index=True)
    revlog_reviewer: Mapped[str] = mapped_column(String(64), default="Ansumwi / Raksha")
    revlog_submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revlog_approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    email_draft_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email_draft_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    items: Mapped[list["RevisionItem"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan", order_by="RevisionItem.id"
    )


class RevisionItem(Base):
    __tablename__ = "revision_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("revision_batch.id", ondelete="CASCADE"), index=True)
    po_line_id: Mapped[int | None] = mapped_column(ForeignKey("po_line.id", ondelete="SET NULL"), nullable=True)
    supplier_name: Mapped[str] = mapped_column(String(128))
    buyer_name: Mapped[str] = mapped_column(String(128), default="")
    po_nbr: Mapped[str] = mapped_column(String(64), index=True)
    po_type: Mapped[int] = mapped_column(Integer, default=40)
    event_code: Mapped[str] = mapped_column(String(64), default="")
    po_qty_carton: Mapped[int] = mapped_column(Integer, default=0)
    po_ship_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    instore_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    item_number: Mapped[str] = mapped_column(String(64))
    item_description: Mapped[str] = mapped_column(String(255))
    loading_port: Mapped[str] = mapped_column(String(32), default="NINGBO")
    destination: Mapped[str] = mapped_column(String(128), default="")
    revised_field: Mapped[str] = mapped_column(String(64))
    new_value: Mapped[str] = mapped_column(String(128))
    qty_delta: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revision_reason: Mapped[str] = mapped_column(String(128), default="Supplier - Other")
    rvsn_comment_text: Mapped[str] = mapped_column(String(255))
    request_submit_date: Mapped[date] = mapped_column(Date, default=date.today)
    supplier_remark: Mapped[str] = mapped_column(String(255), default="")
    pm_comment: Mapped[str] = mapped_column(String(255), default="")
    rm_comment: Mapped[str] = mapped_column(String(255), default="")
    rm_feedback_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    batch: Mapped["RevisionBatch"] = relationship(back_populates="items")


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(32), index=True)
    entity_id: Mapped[str] = mapped_column(String(64), index=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    actor: Mapped[str] = mapped_column(String(64), default="ops_user")
    detail_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
