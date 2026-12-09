"""Phase 2 extension contract for ORT + Scintilla multi-source forecasting & Nixtla ML integration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass
class ReplenishmentTier:
    sku_vendor_nbr: str
    walmart_week: str
    bias_factor_l13w: float
    inctry_avail: int
    include_rdc_inventory: bool
    conservative_qty: int
    recommended_qty: int
    aggressive_qty: int
    wos_current: float
    alert_level: str  # GREEN | YELLOW | RED


class ForecastEnginePort(Protocol):
    """Contract targeted by Phase 2 deterministic Bias/WOS engine and Nixtla statsforecast/mlforecast adapters."""

    def compute_tiers(
        self,
        walmart_week: str,
        include_rdc_inventory: bool = False,
        target_wos: float = 11.0,
    ) -> list[ReplenishmentTier]: ...
