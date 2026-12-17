"""DB-driven port normalization, pairing rules, snapshot diff, and 9-rule exception engine."""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from typing import Any

from sqlalchemy.orm import Session

from ..config import DEFAULT_RULE_CONFIG
from ..models import (
    PoLine,
    PortPairRule,
    RevisionBatch,
    RevisionItem,
    RuleConfig,
    SkuItemMapping,
    SkuMaster,
)

_EXPLICIT_ALIASES = {
    "MIDWEST": "MIDWEST-FLOW",
    "SAVANNAH": "SAVANNAH-FLOW",
    "STATESBORO": "STATESBORO-STORAGE",
    "VIDC": "VIDC WEST",
    "EIDC": "EIDC EAST",
}


def normalize_port(raw: str) -> str:
    if not raw:
        return ""
    text = str(raw).strip().upper()
    text = text.replace("–", "-").replace("—", "-")
    text = re.sub(r"\s*-\s*", "-", text)
    text = re.sub(r"\s+", " ", text)
    is_flow = "FLOW" in text
    is_storage = "STORAGE" in text

    for kw, canon in _EXPLICIT_ALIASES.items():
        if kw in text:
            if kw == "MIDWEST" and is_storage:
                continue
            return canon

    cleaned = re.sub(r"\b(STORAGE|FLOW-?WC|FLOW)\b", "", text)
    cleaned = cleaned.replace("RIDGEVILLE SC", "RIDGEVILLE").replace(
        "RIDGEVILLE-SC", "RIDGEVILLE"
    )
    cleaned = re.sub(r"-+", "-", cleaned).strip("- ")
    if is_flow:
        return f"{cleaned}-FLOW"
    if is_storage:
        return f"{cleaned}-STORAGE"
    return cleaned


def load_rules_map(db: Session) -> dict[str, dict]:
    merged = {k: dict(v) for k, v in DEFAULT_RULE_CONFIG.items()}
    for rc in db.query(RuleConfig).all():
        if isinstance(rc.value_json, dict):
            base = dict(merged.get(rc.key, {}))
            base.update(rc.value_json)
            merged[rc.key] = base
    return merged


def check_port_pair(
    pair_rules: list[PortPairRule], port_a: str, port_b: str, product_type: str
) -> tuple[bool, bool, str]:
    """Return (allowed, need_mini_approval, note) based on live PortPairRule rows."""
    if not port_a or not port_b or port_a == port_b:
        return True, False, "同港口直装"
    pt = "EBIKE" if product_type == "EBIKE" else "BIKE"
    target = {port_a, port_b}
    # prefer specific product_type over ALL
    best: PortPairRule | None = None
    for r in pair_rules:
        if {r.port_a, r.port_b} == target:
            if r.product_type == pt:
                best = r
                break
            if r.product_type == "ALL" and best is None:
                best = r
    if best is None:
        return False, False, "未在港口配对白名单中：禁止跨港拼柜"
    return bool(best.allowed), bool(best.need_mini_approval), best.note


def build_port_clusters(
    ports: list[str],
    pair_rules: list[PortPairRule],
    product_type: str,
    allow_mini_pairs: bool = True,
) -> list[set[str]]:
    """Connected components of ports that are permitted to share containers under live DB rules."""
    unique = sorted({p for p in ports if p})
    parent = {p: p for p in unique}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(len(unique)):
        for j in range(i + 1, len(unique)):
            allowed, need_mini, _ = check_port_pair(
                pair_rules, unique[i], unique[j], product_type
            )
            if allowed and (allow_mini_pairs or not need_mini):
                union(unique[i], unique[j])

    groups: dict[str, set[str]] = defaultdict(set)
    for p in unique:
        groups[find(p)].add(p)
    return list(groups.values())


def is_locked_event(event_code: str, prefixes: list[str]) -> bool:
    ev = (event_code or "").strip().upper()
    if not ev:
        return False
    return any(ev.startswith(p.strip().upper()) for p in prefixes if p.strip())


def compute_snapshot_diff(
    current_lines: list[PoLine],
    baseline_lines: list[PoLine],
    pending_revision_keys: set[tuple[str, str]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Line-level diff separating known pending revisions from Walmart silent jumps."""
    base_map = {ln.line_key: ln for ln in baseline_lines}
    curr_map = {ln.line_key: ln for ln in current_lines}

    diffs: list[dict[str, Any]] = []
    counts = {
        "added": 0,
        "removed": 0,
        "ship_date_jump": 0,
        "ship_date_known_pending": 0,
        "qty_change": 0,
    }

    for lk, ln in curr_map.items():
        if lk not in base_map:
            counts["added"] += 1
            diffs.append(
                {
                    "diff_type": "ADDED",
                    "is_known_pending": False,
                    "po_nbr": ln.po_nbr,
                    "po_line_nbr": ln.po_line_nbr,
                    "item_number": ln.item_number,
                    "description": ln.description,
                    "destination_port": ln.destination_port,
                    "old_value": "",
                    "new_value": f"{ln.qty_original} pcs / {ln.ship_date_latest or ''}",
                    "delta_num": ln.qty_original,
                    "note": "相对基线新增 PO 行",
                }
            )
            continue
        prev = base_map[lk]
        if (
            prev.ship_date_latest
            and ln.ship_date_latest
            and prev.ship_date_latest != ln.ship_date_latest
        ):
            delta_d = (ln.ship_date_latest - prev.ship_date_latest).days
            is_known = (ln.po_nbr, ln.item_number) in pending_revision_keys
            if is_known:
                counts["ship_date_known_pending"] += 1
            else:
                counts["ship_date_jump"] += 1
            diffs.append(
                {
                    "diff_type": "SHIP_DATE_JUMP",
                    "is_known_pending": is_known,
                    "po_nbr": ln.po_nbr,
                    "po_line_nbr": ln.po_line_nbr,
                    "item_number": ln.item_number,
                    "description": ln.description,
                    "destination_port": ln.destination_port,
                    "old_value": prev.ship_date_latest.isoformat(),
                    "new_value": ln.ship_date_latest.isoformat(),
                    "delta_num": delta_d,
                    "note": (
                        f"已知待审批 D7/D9 变更 ({delta_d:+d} 天)"
                        if is_known
                        else f"沃尔玛静默跳船期 ({delta_d:+d} 天，需核查)"
                    ),
                }
            )
        if prev.qty_original != ln.qty_original:
            delta_q = ln.qty_original - prev.qty_original
            is_known = (ln.po_nbr, ln.item_number) in pending_revision_keys
            counts["qty_change"] += 1
            diffs.append(
                {
                    "diff_type": "QTY_CHANGE",
                    "is_known_pending": is_known,
                    "po_nbr": ln.po_nbr,
                    "po_line_nbr": ln.po_line_nbr,
                    "item_number": ln.item_number,
                    "description": ln.description,
                    "destination_port": ln.destination_port,
                    "old_value": str(prev.qty_original),
                    "new_value": str(ln.qty_original),
                    "delta_num": delta_q,
                    "note": f"数量静默变动 ({delta_q:+d} pcs)",
                }
            )

    for lk, prev in base_map.items():
        if lk not in curr_map:
            counts["removed"] += 1
            diffs.append(
                {
                    "diff_type": "REMOVED",
                    "is_known_pending": False,
                    "po_nbr": prev.po_nbr,
                    "po_line_nbr": prev.po_line_nbr,
                    "item_number": prev.item_number,
                    "description": prev.description,
                    "destination_port": prev.destination_port,
                    "old_value": f"{prev.qty_original} pcs / {prev.ship_date_latest or ''}",
                    "new_value": "已消失/取消",
                    "delta_num": -prev.qty_original,
                    "note": "基线存在但本次下载消失（可能已取消或已发运移出）",
                }
            )

    return diffs, counts


def load_pending_revision_keys(db: Session) -> set[tuple[str, str]]:
    rows = (
        db.query(RevisionItem.po_nbr, RevisionItem.item_number)
        .join(RevisionBatch, RevisionItem.batch_id == RevisionBatch.id)
        .filter(
            (RevisionBatch.stage1_email_status.in_(["SENT", "APPROVED"]))
            & (RevisionBatch.stage2_revlog_status.in_(["NOT_SUBMITTED", "SUBMITTED"]))
        )
        .all()
    )
    return {(r[0], r[1]) for r in rows}


def scan_exceptions(
    lines: list[PoLine],
    skus_by_id: dict[int, SkuMaster],
    mappings_by_item: dict[str, SkuItemMapping],
    diffs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Run all 9 deterministic business exception checks."""
    excs: list[dict[str, Any]] = []

    # Group new-season items to detect NEW_ITEM_REORDER (repeat PO before first batch ships)
    new_item_pos: dict[str, list[PoLine]] = defaultdict(list)
    for ln in lines:
        sku = skus_by_id.get(ln.sku_id) if ln.sku_id else None
        season_tag = ((sku.season if sku else "") or ln.season or "").upper()
        if any(k in season_tag for k in ("SS27", "2027", "NEW")) and not ln.atd_date:
            if ln.item_number:
                new_item_pos[ln.item_number].append(ln)

    reordered_items: dict[str, tuple[int, str]] = {}
    for item_nbr, grp in new_item_pos.items():
        distinct_pos = sorted({g.po_nbr for g in grp if g.po_nbr})
        distinct_dates = sorted({g.po_create_date for g in grp if g.po_create_date})
        if len(distinct_pos) >= 2 and len(distinct_dates) >= 2:
            reordered_items[item_nbr] = (
                len(distinct_pos),
                distinct_dates[0].isoformat(),
            )

    seen_reorder_key: set[tuple[str, str]] = set()
    unknown_channel_skus: dict[str, dict[str, Any]] = {}

    for ln in lines:
        sku = skus_by_id.get(ln.sku_id) if ln.sku_id else None

        # 1. EMPTY_FIELD
        missing_fields = []
        if not ln.po_nbr:
            missing_fields.append("PO Nbr")
        if not ln.item_number:
            missing_fields.append("Item Number")
        if ln.qty_original is None or ln.qty_original <= 0:
            missing_fields.append("Qty")
        if not ln.destination_port:
            missing_fields.append("Destination")
        if ln.ship_date_latest is None:
            missing_fields.append("Ship Date")
        if missing_fields:
            excs.append(
                {
                    "po_line_id": ln.id,
                    "rule_code": "EMPTY_FIELD",
                    "severity": "BLOCK",
                    "po_nbr": ln.po_nbr,
                    "po_type": ln.po_type,
                    "item_number": ln.item_number,
                    "description": ln.description,
                    "destination_port": ln.destination_port,
                    "factory_code": ln.factory_code,
                    "qty": ln.qty_original or 0,
                    "allow_container_analysis": False,
                    "message": f"关键字段缺失：{', '.join(missing_fields)}（防 Excel 筛选漏单）",
                    "suggestion": "回核沃尔玛 SupplierOne 原始页面并补齐字段后再放行",
                    "meta_json": {"missing": missing_fields},
                }
            )

        # 2. ORIGIN_MISMATCH (old CN item number that has an ID replacement — Flowchart 2!)
        mp = mappings_by_item.get(ln.item_number)
        if mp and not mp.is_active_valid and mp.replaced_by_item_number:
            excs.append(
                {
                    "po_line_id": ln.id,
                    "rule_code": "ORIGIN_MISMATCH",
                    "severity": "BLOCK",
                    "po_nbr": ln.po_nbr,
                    "po_type": ln.po_type,
                    "item_number": ln.item_number,
                    "description": ln.description,
                    "destination_port": ln.destination_port,
                    "factory_code": ln.factory_code,
                    "qty": ln.qty_original or 0,
                    "allow_container_analysis": True,  # Per Flowchart 2: block ordering, ALLOW FCL analysis!
                    "message": f"原产地 Item 错配：仍使用旧 CN 号 {ln.item_number}，应切换为印尼(ID)新号 {mp.replaced_by_item_number}",
                    "suggestion": f"阻断下发要货单，但允许纳入算柜分析；一键生成邮件请审批人取消重下 {mp.replaced_by_item_number}",
                    "meta_json": {
                        "old_cn_item": ln.item_number,
                        "new_id_item": mp.replaced_by_item_number,
                        "origin_country": ln.origin_country,
                    },
                }
            )

        # 3. MASTER_MISSING / DIM_ANOMALY / LOADING_UNREGISTERED
        if sku is None or sku.cbm_source == "MISSING":
            excs.append(
                {
                    "po_line_id": ln.id,
                    "rule_code": "MASTER_MISSING",
                    "severity": "BLOCK",
                    "po_nbr": ln.po_nbr,
                    "po_type": ln.po_type,
                    "item_number": ln.item_number,
                    "description": ln.description,
                    "destination_port": ln.destination_port,
                    "factory_code": ln.factory_code,
                    "qty": ln.qty_original or 0,
                    "allow_container_analysis": False,
                    "message": f"主数据未建档（无装柜表且 Quote 缺箱规），无法计算 CBM，禁止进柜",
                    "suggestion": "前往【主数据中心】补录 L×W×H 或订舱 CBM 后重新扫描",
                    "meta_json": {"vendor_stock_nbr": ln.vendor_stock_nbr},
                }
            )
        elif sku.cbm_source == "ANOMALY":
            excs.append(
                {
                    "po_line_id": ln.id,
                    "rule_code": "DIM_ANOMALY",
                    "severity": "BLOCK",
                    "po_nbr": ln.po_nbr,
                    "po_type": ln.po_type,
                    "item_number": ln.item_number,
                    "description": ln.description,
                    "destination_port": ln.destination_port,
                    "factory_code": ln.factory_code,
                    "qty": ln.qty_original or 0,
                    "allow_container_analysis": False,
                    "message": sku.dim_anomaly_note
                    or "箱规尺寸异常（超出合理区间），已阻断进柜",
                    "suggestion": "核对是否将毫米(mm)误填为厘米(cm)（如 270→27.0），在主数据中心一键修正",
                    "meta_json": {
                        "sku_id": sku.id,
                        "box_l": sku.box_l_cm,
                        "box_w": sku.box_w_cm,
                        "box_h": sku.box_h_cm,
                    },
                }
            )
        elif sku.cbm_source == "QUOTE_LWH":
            excs.append(
                {
                    "po_line_id": ln.id,
                    "rule_code": "LOADING_UNREGISTERED",
                    "severity": "INFO",
                    "po_nbr": ln.po_nbr,
                    "po_type": ln.po_type,
                    "item_number": ln.item_number,
                    "description": ln.description,
                    "destination_port": ln.destination_port,
                    "factory_code": ln.factory_code,
                    "qty": ln.qty_original or 0,
                    "allow_container_analysis": True,
                    "message": f"装柜表未登记，暂以 Quote 箱规回算订舱体积 {sku.cbm_booking:.4f} CBM/台",
                    "suggestion": "联系工厂确认正式装柜表及 40HQ 标准装柜量",
                    "meta_json": {
                        "fallback_cbm": sku.cbm_booking,
                        "vendor_stock_nbr": sku.vendor_stock_nbr,
                    },
                }
            )

        # 4. CHANNEL_MISMATCH & UNKNOWN_CHANNEL
        if sku is not None:
            if sku.channel_attr == "DOTCOM" and ln.po_type == "40":
                excs.append(
                    {
                        "po_line_id": ln.id,
                        "rule_code": "CHANNEL_MISMATCH",
                        "severity": "WARN",
                        "po_nbr": ln.po_nbr,
                        "po_type": ln.po_type,
                        "item_number": ln.item_number,
                        "description": ln.description,
                        "destination_port": ln.destination_port,
                        "factory_code": ln.factory_code,
                        "qty": ln.qty_original or 0,
                        "allow_container_analysis": True,
                        "message": f"渠道错配：主数据标注 {sku.channel_raw or 'Dotcom'}（线上品），却落在 PO Type 40（线下 Storage）",
                        "suggestion": "与买手/RM 确认是否已转进店或误下 40 单",
                        "meta_json": {
                            "channel": sku.channel_raw,
                            "po_type": ln.po_type,
                        },
                    }
                )
            elif sku.channel_attr == "STORE" and ln.po_type == "43":
                excs.append(
                    {
                        "po_line_id": ln.id,
                        "rule_code": "CHANNEL_MISMATCH",
                        "severity": "WARN",
                        "po_nbr": ln.po_nbr,
                        "po_type": ln.po_type,
                        "item_number": ln.item_number,
                        "description": ln.description,
                        "destination_port": ln.destination_port,
                        "factory_code": ln.factory_code,
                        "qty": ln.qty_original or 0,
                        "allow_container_analysis": True,
                        "message": f"渠道错配：主数据标注 Store（线下专供），却落在 PO Type 43（Flow 线上单）",
                        "suggestion": "确认是否为线上测试投放",
                        "meta_json": {
                            "channel": sku.channel_raw,
                            "po_type": ln.po_type,
                        },
                    }
                )
            elif sku.channel_attr == "UNKNOWN" and ln.item_number:
                rec = unknown_channel_skus.setdefault(
                    ln.item_number,
                    {
                        "po_line_id": ln.id,
                        "po_nbr": ln.po_nbr,
                        "po_type": ln.po_type,
                        "description": ln.description,
                        "destination_port": ln.destination_port,
                        "factory_code": ln.factory_code,
                        "lines": 0,
                        "qty": 0,
                    },
                )
                rec["lines"] += 1
                rec["qty"] += ln.qty_original or 0

        # 5. NEW_ITEM_REORDER (emit once per SKU+earliest repeat date batch to keep actionable)
        if ln.item_number in reordered_items:
            po_cnt, first_date = reordered_items[ln.item_number]
            if ln.po_create_date and ln.po_create_date.isoformat() > first_date:
                rk = (ln.item_number, ln.po_create_date.isoformat())
                if rk not in seen_reorder_key:
                    seen_reorder_key.add(rk)
                    excs.append(
                        {
                            "po_line_id": ln.id,
                            "rule_code": "NEW_ITEM_REORDER",
                            "severity": "WARN",
                            "po_nbr": ln.po_nbr,
                            "po_type": ln.po_type,
                            "item_number": ln.item_number,
                            "description": ln.description,
                            "destination_port": ln.destination_port,
                            "factory_code": ln.factory_code,
                            "qty": ln.qty_original or 0,
                            "allow_container_analysis": True,
                            "message": f"新品首批未出运即出现返单：首批下单 {first_date} 尚无 ATD，累计 {po_cnt} 个 PO",
                            "suggestion": "核实是否为沃尔玛系统虚假自动返单，避免提前备料过剩",
                            "meta_json": {
                                "first_create_date": first_date,
                                "distinct_po_count": po_cnt,
                            },
                        }
                    )

    # Aggregate UNKNOWN_CHANNEL per SKU (never silent pass!)
    for item_nbr, rec in unknown_channel_skus.items():
        excs.append(
            {
                "po_line_id": rec["po_line_id"],
                "rule_code": "UNKNOWN_CHANNEL",
                "severity": "INFO",
                "po_nbr": rec["po_nbr"],
                "po_type": rec["po_type"],
                "item_number": item_nbr,
                "description": rec["description"],
                "destination_port": rec["destination_port"],
                "factory_code": rec["factory_code"],
                "qty": rec["qty"],
                "allow_container_analysis": True,
                "message": f"渠道属性未维护（按 SKU 聚合，涉及 {rec['lines']} 行 / {rec['qty']:,} pcs，不静默放行）",
                "suggestion": "在主数据中心补齐 Omni / Dotcom 渠道标签",
                "meta_json": {"line_count": rec["lines"]},
            }
        )

    # 6. Diff-based exceptions (SHIP_DATE_JUMP & QTY_SILENT_CHANGE)
    for d in diffs:
        if d["diff_type"] == "SHIP_DATE_JUMP" and not d["is_known_pending"]:
            excs.append(
                {
                    "po_line_id": None,
                    "rule_code": "SHIP_DATE_JUMP",
                    "severity": "WARN",
                    "po_nbr": d["po_nbr"],
                    "po_type": "",
                    "item_number": d["item_number"],
                    "description": d["description"],
                    "destination_port": d["destination_port"],
                    "factory_code": "",
                    "qty": 0,
                    "allow_container_analysis": True,
                    "message": f"静默跳船期：{d['old_value']} → {d['new_value']} ({d['delta_num']:+d} 天，非待审批已知变更)",
                    "suggestion": "确认工厂产能是否匹配；若不合理立即发起 D7/D9 申诉",
                    "meta_json": {
                        "old_date": d["old_value"],
                        "new_date": d["new_value"],
                        "delta_days": d["delta_num"],
                    },
                }
            )
        elif d["diff_type"] == "QTY_CHANGE" and not d["is_known_pending"]:
            excs.append(
                {
                    "po_line_id": None,
                    "rule_code": "QTY_SILENT_CHANGE",
                    "severity": "WARN",
                    "po_nbr": d["po_nbr"],
                    "po_type": "",
                    "item_number": d["item_number"],
                    "description": d["description"],
                    "destination_port": d["destination_port"],
                    "factory_code": "",
                    "qty": abs(d["delta_num"]),
                    "allow_container_analysis": True,
                    "message": f"数量静默变动：{d['old_value']} → {d['new_value']} ({d['delta_num']:+d} pcs)",
                    "suggestion": "核对是否影响已排整柜满载率及要货单数量",
                    "meta_json": {
                        "old_qty": d["old_value"],
                        "new_qty": d["new_value"],
                        "delta_qty": d["delta_num"],
                    },
                }
            )

    return excs


def build_cpv_broadcast(
    snapshot_code: str,
    market: str,
    schema_version: str,
    lines: list[PoLine],
    excs: list[dict[str, Any]],
    diff_summary: dict[str, Any],
    source_kind: str = "REAL",
) -> str:
    today = dt.date.today().isoformat()
    po_cnt = len({ln.po_nbr for ln in lines if ln.po_nbr})
    qty_sum = sum(ln.qty_original or 0 for ln in lines)
    ebike_lines = [ln for ln in lines if ln.category == "EBIKE"]
    bike_lines = [ln for ln in lines if ln.category == "BIKE"]
    acc_lines = [ln for ln in lines if ln.category == "ACCESSORY"]

    block_cnt = sum(1 for e in excs if e["severity"] == "BLOCK")
    warn_cnt = sum(1 for e in excs if e["severity"] == "WARN")
    by_rule: dict[str, int] = defaultdict(int)
    for e in excs:
        by_rule[e["rule_code"]] += 1

    tag = "【回放快照演示】" if source_kind == "REPLAY" else "【CPV 日常同步】"
    parts = [
        f"{tag}沃尔玛 {'美国站 D07' if market == 'US' else '加拿大站 D09'} Line Level 收单播报 ({today})",
        f"• 快照编号：{snapshot_code}（自动识别 {schema_version} 表头）",
        f"• 全量规模：{len(lines):,} 行 / {po_cnt:,} 个 PO / {qty_sum:,} pcs",
        f"• 品类分流：锂电(YC) {len(ebike_lines):,} 行 ({sum(x.qty_original or 0 for x in ebike_lines):,} pcs) ｜ 自行车(DF) {len(bike_lines):,} 行 ({sum(x.qty_original or 0 for x in bike_lines):,} pcs) ｜ 配件 {len(acc_lines):,} 行 ({sum(x.qty_original or 0 for x in acc_lines):,} pcs)",
    ]
    if diff_summary and any(diff_summary.values()):
        parts.append(
            f"• 基线比对：新增 {diff_summary.get('added', 0)} 行 ｜ 消失/取消 {diff_summary.get('removed', 0)} 行 ｜ 静默跳船期 {diff_summary.get('ship_date_jump', 0)} 行（另已知待审批 {diff_summary.get('ship_date_known_pending', 0)} 行）｜ 数量变动 {diff_summary.get('qty_change', 0)} 行"
        )
    parts.append(
        f"• 异常拦截：🔴 阻断 {block_cnt} 条 ｜ 🟡 预警 {warn_cnt} 条（总计 {len(excs)} 条）"
    )
    rule_names = {
        "ORIGIN_MISMATCH": "产地Item错配",
        "MASTER_MISSING": "主数据缺体积",
        "DIM_ANOMALY": "箱规异常",
        "EMPTY_FIELD": "空字段",
        "CHANNEL_MISMATCH": "渠道错配",
        "NEW_ITEM_REORDER": "新品未出返单",
        "SHIP_DATE_JUMP": "静默跳船期",
        "QTY_SILENT_CHANGE": "数量静默变动",
        "LOADING_UNREGISTERED": "装柜表待补录",
        "UNKNOWN_CHANNEL": "未知渠道SKU",
    }
    top_rules = [
        f"{rule_names.get(k, k)} {v}"
        for k, v in sorted(by_rule.items(), key=lambda x: -x[1])
    ]
    if top_rules:
        parts.append("  明细：" + " / ".join(top_rules))
    parts.append("• 后续动作：请 @运营专员 优先处理阻断项，确认后进入智能算柜工作台。")
    return "\n".join(parts)


def build_origin_mismatch_email(exc: dict[str, Any]) -> dict[str, str]:
    meta = exc.get("meta_json") or {}
    old_item = meta.get("old_cn_item") or exc.get("item_number", "")
    new_item = meta.get("new_id_item") or "NEW_ID_ITEM"
    po_nbr = exc.get("po_nbr", "")
    desc = exc.get("description", "")
    qty = exc.get("qty", 0)
    dest = exc.get("destination_port", "")
    subject = f"Action Required: Incorrect COO CN Item# {old_item} on PO {po_nbr} - Please Reissue with ID Item# {new_item}"
    body = (
        f"Dear Walmart US D07 Approval Team,\n\n"
        f"During our daily CPV Line Level verification, we identified that the following PO was issued "
        f"under the legacy China-origin Item Number instead of the active Indonesia-origin (COO ID) Item Number:\n\n"
        f"  • PO Number:       {po_nbr}\n"
        f"  • Destination:     {dest}\n"
        f"  • Product:         {desc}\n"
        f"  • Order Quantity:  {qty} pcs\n"
        f"  • Current Item #:  {old_item}  (Legacy COO CN — Inactive)\n"
        f"  • Correct Item #:  {new_item}  (Active COO ID)\n\n"
        f"Per our SOP, we have temporarily held the factory production order release while keeping this quantity "
        f"inside our container consolidation analysis to avoid delay. Could you please kindly approve cancelling "
        f"line {old_item} (D7 Reason #41: Item info updated after PO creation) and re-issuing a replacement PO "
        f"under Item #{new_item}?\n\n"
        f"Thank you for your prompt support!\n\n"
        f"Best regards,\n"
        f"Shanghai Phoenix Imp. & Exp. Co., Ltd.\n"
        f"North America Supply Chain Operations"
    )
    return {"to": "Walmart US D07 审批团队", "subject": subject, "body": body}
