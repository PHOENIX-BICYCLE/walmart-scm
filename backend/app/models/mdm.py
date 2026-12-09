from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class SkuMaster(Base):
    __tablename__ = "sku_master"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vendor_stock_nbr: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    ea_material_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    frame_model_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    product_desc: Mapped[str] = mapped_column(String(255))
    brand: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # PEDAL / EBIKE / ACCESSORY / TRAILER
    category: Mapped[str] = mapped_column(String(32), index=True, default="PEDAL")
    # DF (丹凤) / YC (悦驰)
    factory_code: Mapped[str] = mapped_column(String(16), index=True, default="DF")
    default_loading_port: Mapped[str] = mapped_column(String(32), default="SHANGHAI")
    # STORE / DOTCOM / OMNI
    channel_attr: Mapped[str] = mapped_column(String(32), default="OMNI")
    season: Mapped[str] = mapped_column(String(32), default="SS26")
    is_new_item: Mapped[bool] = mapped_column(Boolean, default=False)
    lead_time_days: Mapped[int] = mapped_column(Integer, default=60)
    vnpk_qty: Mapped[int] = mapped_column(Integer, default=1)

    # Dimensions & weights (for Phase 1 CBM checks and Phase 2 packingsolver 3D extension)
    box_l_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    box_w_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    box_h_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    gross_weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Booking vs actual CBM & calibrated 1.5D row-slice loading metadata
    cbm_booking: Mapped[float] = mapped_column(Float, default=0.25)
    cbm_actual: Mapped[float | None] = mapped_column(Float, nullable=True)
    std_load_40hq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    std_load_40gp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    units_per_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    allow_top_fill: Mapped[bool] = mapped_column(Boolean, default=False)
    is_accessory_filler: Mapped[bool] = mapped_column(Boolean, default=False)
    swelling_factor: Mapped[float] = mapped_column(Float, default=1.0)
    max_avail_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)

    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    item_mappings: Mapped[list["SkuItemMapping"]] = relationship(
        back_populates="sku", cascade="all, delete-orphan"
    )


class SkuItemMapping(Base):
    """Maps Walmart Item Numbers (including legacy CN vs active ID/KH) to a unified SKU."""

    __tablename__ = "sku_item_mapping"
    __table_args__ = (UniqueConstraint("market", "item_number", name="uq_market_item_nbr"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("sku_master.id", ondelete="CASCADE"), index=True)
    market: Mapped[str] = mapped_column(String(8), default="US")
    item_number: Mapped[str] = mapped_column(String(64), index=True)
    upc: Mapped[str | None] = mapped_column(String(64), nullable=True)
    origin_country: Mapped[str] = mapped_column(String(8), default="ID")
    is_active_valid: Mapped[bool] = mapped_column(Boolean, default=True)
    replaced_by_item_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True)

    sku: Mapped["SkuMaster"] = relationship(back_populates="item_mappings")


class PortWarehouse(Base):
    __tablename__ = "port_warehouse"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    market: Mapped[str] = mapped_column(String(8), default="US", index=True)
    whse_nbr: Mapped[str] = mapped_column(String(32), index=True)
    port_code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    port_name: Mapped[str] = mapped_column(String(128))
    port_group: Mapped[str] = mapped_column(String(64), index=True)
    po_type: Mapped[int] = mapped_column(Integer, default=40)
    # STORAGE / FLOW
    channel_mode: Mapped[str] = mapped_column(String(16), default="STORAGE")
    default_transit_days: Mapped[int] = mapped_column(Integer, default=48)
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list)


class PortPairRule(Base):
    __tablename__ = "port_pair_rule"
    __table_args__ = (UniqueConstraint("market", "port_code_a", "port_code_b", name="uq_port_pair"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    market: Mapped[str] = mapped_column(String(8), default="US", index=True)
    port_code_a: Mapped[str] = mapped_column(String(64), index=True)
    port_code_b: Mapped[str] = mapped_column(String(64), index=True)
    # SAME_PORT_40_43 / FLOW_CROSS_PORT / SPECIAL_CROSS_TYPE
    rule_type: Mapped[str] = mapped_column(String(32), default="SAME_PORT_40_43")
    allow_ebike: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_pedal: Mapped[bool] = mapped_column(Boolean, default=False)
    need_mini_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)


class SystemRule(Base):
    __tablename__ = "system_rule"

    rule_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    category: Mapped[str] = mapped_column(String(32), index=True)
    label: Mapped[str] = mapped_column(String(255))
    value_json: Mapped[Any] = mapped_column(JSON)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
