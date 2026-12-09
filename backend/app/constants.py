"""Business constants derived from Walmart DI D7/D9 templates and SOP v2.2."""

SUPPLIER_NAME_DEFAULT = "SHANGHAI PHOENIX IMP.& EXP.CO, LTD"

REVISED_FIELDS = [
    "Supplier Ship Date",
    "In Store Date",
    "PO Cancel",
    "Total Cartons Per Line",
]

REVISION_REASONS = [
    "Buyer Requested",
    "Supplier - Labor Shortage",
    "Supplier - Other",
    "Supplier - Production Capacity",
    "Supplier - Quality Issue",
    "Supplier - Raw Material Shortage",
]

# Verbatim official Walmart D7/D9 DropdownList text (preserve exact template spelling for Excel validation)
RVSN_COMMENT_TEXTS = [
    "1.Move up - RM requested - Action for Instock Recovery",
    "2.Move up - PM requested - Action for Instock Recovery",
    "3.Move up - PM requested - CNY Impact",
    "4.Move up - Supplier requested - Container Utilization",
    "5.Move up - Supplier requested - Support Sales Need",
    "6.Move up - Supplier requested - Tranist time update",
    "7.Move up - Supplier requested - Improve after shipment delay",
    "8.Move up - Supplier requested - Improve ship date for regular rebuy order",
    "9.Move up - Supplier requested - CNY Impact",
    "10.Push back - RM requested - Inventory Overstock Concern",
    "11.Push back - Supplier requested - Container Utilization",
    "12.Push back - Supplier requested - Item Over Stock",
    "13.Push back - Supplier requested - Tranist time update",
    "14.Push back - Supplier requested - Product Quality Issue",
    "15.Push back - Supplier requested - Packaging Quality Issue",
    "16.Push back - Supplier requested - Raw Material Shortage",
    "17.Push back - Supplier requested - Labor shortage",
    "18.Push back - Supplier requested - New Product development delay",
    "19.Push back - Supplier requested - CNY Impact",
    "20.Push back - Supplier requested - Capacity issue",
    "21.Ship date change - Supplier requested - due to loading port change",
    "22.Cancel - PM requested - Delete item exit action",
    "23.Cancel - PM requested - Inventory Overstock Concern",
    "24.Cancel - PM requested - Item Dropped from Mod",
    "25.Cancel - PM requested - PO issued Wrong",
    "26.Cancel - Supplier requested - Dotcom PO - Can\u2019t fulfill MOQ",
    "27.Cancel - Supplier requested - Dotcom PO - Share Inventory",
    "28.Cancel - Supplier requested - Remove from multi-item PO, replace by new PO",
    "29.Cancel - Supplier requested - Replace by new Muti-item PO",
    "30.Cancel - Supplier requested - Container Utilization",
    "31.Cancel - Supplier requested - Inventory Overstock Concern",
    "32.Cancel - Supplier requested - Move to DOM support",
    "33.Cancel - PM requested - Item rolling change",
    "34.Supplier requested - Combine POs for Container Utilization",
    "35.Supplier requested - Fulfill MOQ",
    "36.Supplier requested - Fulfill Slip sheet",
    "37.Supplier requested - Fulfill FCL",
    "38.PM requested - Invnetory overstock concern",
    "39.PM requested - Flow Plan total buy change",
    "40.PM requested - PO issued Wrong",
    "41. Cancel - Supplier requested - Item info updated after PO creation",
]

DEFAULT_EBIKE_KEYWORDS = [
    "E-BIKE",
    "EBIKE",
    "E-MTB",
    "E-GRAVEL",
    "E-COMMUTER",
    "E-STEP",
    "E-FULL",
    "E-FAT",
    "E-CARGO",
    "E-MOTOR",
    "ELECTRIC",
]

DEFAULT_ACCESSORY_KEYWORDS = [
    "DROPPER POST",
    "ACCESSORY",
    "ACCESSORIES",
    "HELMET",
    "PUMP",
    "LOCK",
    "RACK",
    "BASKET",
    "CHAIN",
    "FENDER",
]

DEFAULT_LOCKED_EVENT_CODES = [
    "BIKMOD",
    "OLLNCH",
    "DISPLY",
    "CYBR",
    "OLCYBR",
]

FACTORY_ALIASES = {
    "悦驰": "YC",
    "岳池": "YC",
    "YC": "YC",
    "丹凤": "DF",
    "DF": "DF",
}

# SOP v2.2 Section 2.3 authoritative 7 US port groups (14 warehouses) + CA warehouse reference
DEFAULT_PORTS = [
    # US Storage (PO Type 40)
    {"market": "US", "whse_nbr": "6060", "port_code": "EASTVALE_40", "port_name": "EASTVALE-STORAGE", "port_group": "EASTVALE", "po_type": 40, "channel_mode": "STORAGE", "default_transit_days": 38, "aliases": ["Eastvale-Storage", "EASTVALE STORAGE", "6060"]},
    {"market": "US", "whse_nbr": "6061", "port_code": "STATESBORO_40", "port_name": "STATESBORO-STORAGE", "port_group": "SAVANNAH", "po_type": 40, "channel_mode": "STORAGE", "default_transit_days": 59, "aliases": ["Statesboro-Storage", "STATESBORO STORAGE", "6061"]},
    {"market": "US", "whse_nbr": "6088", "port_code": "SUFFOLK_40", "port_name": "SUFFOLK-STORAGE", "port_group": "SUFFOLK", "po_type": 40, "channel_mode": "STORAGE", "default_transit_days": 57, "aliases": ["Suffolk-Storage", "SUFFOLK STORAGE", "6088"]},
    {"market": "US", "whse_nbr": "7042", "port_code": "HOUSTON_40", "port_name": "HOUSTON STORAGE", "port_group": "HOUSTON", "po_type": 40, "channel_mode": "STORAGE", "default_transit_days": 50, "aliases": ["Houston-Storage", "HOUSTON-STORAGE", "7042"]},
    {"market": "US", "whse_nbr": "7067", "port_code": "MOBILE_40", "port_name": "MOBILE STORAGE", "port_group": "MOBILE", "po_type": 40, "channel_mode": "STORAGE", "default_transit_days": 52, "aliases": ["Mobile-Storage", "MOBILE-STORAGE", "7067"]},
    {"market": "US", "whse_nbr": "7078", "port_code": "ELWOOD_40", "port_name": "ELWOOD STORAGE", "port_group": "MIDWEST", "po_type": 40, "channel_mode": "STORAGE", "default_transit_days": 39, "aliases": ["Elwood-Storage", "ELWOOD-STORAGE", "7078"]},
    {"market": "US", "whse_nbr": "8980", "port_code": "RIDGEVILLE_40", "port_name": "RIDGEVILLE SC STORAGE", "port_group": "RIDGEVILLE", "po_type": 40, "channel_mode": "STORAGE", "default_transit_days": 57, "aliases": ["Ridgeville-Storage", "RIDGEVILLE-STORAGE", "8980"]},
    # US Flow (PO Type 43)
    {"market": "US", "whse_nbr": "7058", "port_code": "EASTVALE_43", "port_name": "EASTVALE-FLOW", "port_group": "EASTVALE", "po_type": 43, "channel_mode": "FLOW", "default_transit_days": 41, "aliases": ["Eastvale-Flow", "EASTVALE FLOW", "7058"]},
    {"market": "US", "whse_nbr": "7065", "port_code": "SAVANNAH_43", "port_name": "SAVANNAH-FLOW", "port_group": "SAVANNAH", "po_type": 43, "channel_mode": "FLOW", "default_transit_days": 62, "aliases": ["Savannah-Flow", "SAVANNAH FLOW", "7065"]},
    {"market": "US", "whse_nbr": "7063", "port_code": "SUFFOLK_43", "port_name": "SUFFOLK-FLOW", "port_group": "SUFFOLK", "po_type": 43, "channel_mode": "FLOW", "default_transit_days": 60, "aliases": ["Suffolk-Flow", "SUFFOLK FLOW", "7063"]},
    {"market": "US", "whse_nbr": "7059", "port_code": "HOUSTON_43", "port_name": "HOUSTON FLOW", "port_group": "HOUSTON", "po_type": 43, "channel_mode": "FLOW", "default_transit_days": 53, "aliases": ["Houston-Flow", "HOUSTON-FLOW", "7059"]},
    {"market": "US", "whse_nbr": "9662", "port_code": "MOBILE_43", "port_name": "MOBILE FLOW", "port_group": "MOBILE", "po_type": 43, "channel_mode": "FLOW", "default_transit_days": 55, "aliases": ["Mobile-Flow", "MOBILE-FLOW", "9662"]},
    {"market": "US", "whse_nbr": "2972", "port_code": "MIDWEST_43", "port_name": "MIDWEST FLOW-WC", "port_group": "MIDWEST", "po_type": 43, "channel_mode": "FLOW", "default_transit_days": 42, "aliases": ["MIDWEST FLOW- WC", "Midwest Flow", "MIDWEST FLOW", "2972"]},
    {"market": "US", "whse_nbr": "2304", "port_code": "RIDGEVILLE_43", "port_name": "RIDGEVILLE SC FLOW", "port_group": "RIDGEVILLE", "po_type": 43, "channel_mode": "FLOW", "default_transit_days": 60, "aliases": ["Ridgeville SC-Flow", "RIDGEVILLE-FLOW", "2304"]},
    # CA warehouses from historical Flow Plan & D9 templates
    {"market": "CA", "whse_nbr": "6071", "port_code": "CA_6071", "port_name": "CA DC 6071", "port_group": "CA_EAST", "po_type": 23, "channel_mode": "STORAGE", "default_transit_days": 45, "aliases": ["6071", "VIDC EAST", "CORNWALL"]},
    {"market": "CA", "whse_nbr": "6090", "port_code": "CA_VIDC_WEST", "port_name": "VIDC WEST", "port_group": "CA_WEST", "po_type": 23, "channel_mode": "STORAGE", "default_transit_days": 30, "aliases": ["VIDC WEST", "CALGARY", "VANCOUVER"]},
]

# Conservative default cross-port / cross-type pairing matrix
DEFAULT_PORT_PAIR_RULES = [
    # Same-port Storage (40) + Flow (43): enabled for EBIKE (YC), disabled for PEDAL (DF) under conservative default
    ("US", "EASTVALE_40", "EASTVALE_43", "SAME_PORT_40_43", True, False, False, "同港 Eastvale Storage + Flow（默认仅锂电可拼，自行车保守禁止，后台可切）"),
    ("US", "STATESBORO_40", "SAVANNAH_43", "SAME_PORT_40_43", True, False, False, "同港 Statesboro Storage + Savannah Flow"),
    ("US", "SUFFOLK_40", "SUFFOLK_43", "SAME_PORT_40_43", True, False, False, "同港 Suffolk Storage + Flow"),
    ("US", "HOUSTON_40", "HOUSTON_43", "SAME_PORT_40_43", True, False, False, "同港 Houston Storage + Flow"),
    ("US", "MOBILE_40", "MOBILE_43", "SAME_PORT_40_43", True, False, False, "同港 Mobile Storage + Flow"),
    ("US", "RIDGEVILLE_40", "RIDGEVILLE_43", "SAME_PORT_40_43", True, False, False, "同港 Ridgeville Storage + Flow"),
    # Special rule 4: Midwest Flow (2972) x Elwood Storage (7078)
    ("US", "ELWOOD_40", "MIDWEST_43", "SPECIAL_CROSS_TYPE", True, False, True, "特殊配对：Midwest Flow × Elwood Storage，自行车禁拼，锂电需 Mini 书面 Approval 凭证"),
    # Online Flow (43) cross-port whitelist
    ("US", "EASTVALE_43", "MIDWEST_43", "FLOW_CROSS_PORT", True, True, False, "线上 Flow 跨港白名单：Eastvale Flow ↔ Midwest Flow"),
    ("US", "HOUSTON_43", "RIDGEVILLE_43", "FLOW_CROSS_PORT", True, True, False, "线上 Flow 跨港白名单：Houston Flow ↔ Ridgeville Flow"),
]

# Conservative default system rules (all runtime-editable in Web admin)
DEFAULT_SYSTEM_RULES = [
    {
        "rule_key": "df_allow_same_port_40_43",
        "category": "SOP_CONFLICT",
        "label": "自行车 (DF) 允许同港 Storage(40) + Flow(43) 合拼",
        "value_json": False,
        "description": "SOP v2.2 原则二与第 7.3 节存在冲突；当前为保守默认（禁止）。开启后自动联动同港配对校验。",
    },
    {
        "rule_key": "yc_midwest_elwood_require_approval",
        "category": "SOP_CONFLICT",
        "label": "锂电 (YC) Midwest Flow × Elwood Storage 强制标注需 Mini Approval",
        "value_json": True,
        "description": "SOP v2.2 原则四；当前为保守默认（允许锂电拼柜但必须弹出 Mini 书面审批凭证标签）。",
    },
    {
        "rule_key": "maap_flow_offset_days",
        "category": "SOP_CONFLICT",
        "label": "同柜 Flow(43) 相对 Storage(40) 的 MAAP 日期偏移（天）",
        "value_json": 3,
        "description": "当前为保守默认 +3 天（MAAP 原则）；若沃尔玛最终确认同柜统一 Ship Date，改为 0 即可。",
    },
    {
        "rule_key": "default_capacity_mode",
        "category": "CONTAINER",
        "label": "默认算柜容量计算模式",
        "value_json": "STD_LOAD_RATIO",
        "description": "STD_LOAD_RATIO（满柜系数 ∑q/C，2026-12-02 YC 10 柜实测误差 <2.5%）或 BOOKING_CBM（纯订舱立方）。",
    },
    {
        "rule_key": "ratio_40hq_bounds",
        "category": "CONTAINER",
        "label": "40HQ 满柜系数目标区间 [下限, 上限]",
        "value_json": {"min": 0.96, "max": 1.025},
        "description": "基于各 SKU 标准 40HQ 满柜量归一化后的占比区间（YC 实测 0.996–1.024）。",
    },
    {
        "rule_key": "ratio_40gp_bounds",
        "category": "CONTAINER",
        "label": "40GP 满柜系数目标区间 [下限, 上限]",
        "value_json": {"min": 0.95, "max": 1.02},
        "description": "基于各 SKU 标准 40GP 满柜量归一化后的占比区间（仅最小改动或尾柜消化启用）。",
    },
    {
        "rule_key": "cbm_40hq_bounds",
        "category": "CONTAINER",
        "label": "40HQ 订舱 CBM 区间 [下限, 上限]",
        "value_json": {"min": 66.5, "max": 68.0},
        "description": "纯订舱体积模式使用（SOP v2.2 参考 67–68 CBM）。",
    },
    {
        "rule_key": "cbm_40gp_bounds",
        "category": "CONTAINER",
        "label": "40GP 订舱 CBM 区间 [下限, 上限]",
        "value_json": {"min": 56.5, "max": 58.5},
        "description": "纯订舱体积模式使用（SOP v2.2 参考 58 CBM）。",
    },
    {
        "rule_key": "ship_window_days",
        "category": "CONTAINER",
        "label": "同柜原始 Ship Date 最大跨度（天）",
        "value_json": 14,
        "description": "超过该跨度的订单行不自动混装在同一货柜内。",
    },
    {
        "rule_key": "locked_event_codes",
        "category": "EXCEPTION",
        "label": "高优先级锁定 Event Code 清单（不可调量/船期）",
        "value_json": DEFAULT_LOCKED_EVENT_CODES,
        "description": "命中前缀的订单行自动标记 is_locked=True，算柜求解时保持原始数量不变。",
    },
    {
        "rule_key": "ebike_keywords",
        "category": "CLASSIFICATION",
        "label": "锂电车 Product Description 识别关键词",
        "value_json": DEFAULT_EBIKE_KEYWORDS,
        "description": "未命中主数据时，用于按 CPV SOP 自动区分锂电车 (YC) 与自行车 (DF)。",
    },
    {
        "rule_key": "sla_thresholds",
        "category": "SLA",
        "label": "SLA 预警阈值配置（天）",
        "value_json": {
            "email_reply_workdays": 1,
            "factory_calc_days": 2,
            "d7_approval_days": 2,
            "revlog_submit_days": 1,
            "order_lead_regular_days": 60,
            "order_lead_new_season_days": 90,
            "cargo_ready_before_ship_days": 7,
            "inspection_close_after_ship_days": 7,
        },
        "description": "对应业务手册 7 类超时红黄绿预警规则。",
    },
    {
        "rule_key": "cpv_schedule",
        "category": "SYNC",
        "label": "美/加站 CPV Line Level 下载提醒频次",
        "value_json": {"US": "MON,WED,FRI", "CA": "MONTHLY_15"},
        "description": "可按运营实际切换加拿大站频次（每月 15 日或周一/三/五）。",
    },
]

CONTAINER_PALETTE = [
    "DBEAFE",  # soft blue
    "D1FAE5",  # soft emerald
    "FEF3C7",  # soft amber
    "E0E7FF",  # soft indigo
    "FCE7F3",  # soft rose
    "CCFBF1",  # soft teal
    "FFEDD5",  # soft orange
    "E2E8F0",  # soft slate
]
