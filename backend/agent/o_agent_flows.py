"""O-Agent conversational handlers for Manual v2.1 forward/reverse workflows,
7-class SLA radar, smart factory return sheet upload, and Final PO LIST for Feishu Kanban.
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from io import BytesIO, StringIO

import openpyxl
from fastapi import HTTPException

from backend.core import batch_lock
from backend.core import po_list as pl
from backend.core.engines.excel_utils import clean_id

from . import cards as C
from .cards import BOSS, DOC, FACT, MINI, OPS, A, M


def csv_bytes_to_xlsx_bytes(content: bytes) -> bytes | None:
    """Allow users to drop .csv files anywhere an .xlsx workbook is expected."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = content.decode("gbk")
        except UnicodeDecodeError:
            return None
    rows = list(csv.reader(StringIO(text)))
    if not rows:
        return None
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append([int(c) if str(c).strip().isdigit() and len(str(c).strip()) <= 6 else c for c in r])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def parse_factory_return_rows(content: bytes, filename: str = "") -> list[dict]:
    """Detect and extract (po, sku, qty) rows from a factory return sheet (.xlsx or .csv)."""
    raw = content
    if filename.lower().endswith(".csv"):
        conv = csv_bytes_to_xlsx_bytes(content)
        if conv:
            raw = conv
    try:
        wb = openpyxl.load_workbook(BytesIO(raw), data_only=True, read_only=True)
    except Exception:  # noqa: BLE001
        return []
    try:
        ws = wb.active
        if hasattr(ws, "reset_dimensions"):
            ws.reset_dimensions()
        norm = lambda v: re.sub(r"[\W_]", "", str(v or "").lower())
        po_aliases = {"po", "po号", "pono", "ponbr", "ponumber", "订单号", "订单编号", "采购单号", "采购订单"}
        sku_aliases = {"sku", "item", "item号", "itemnbr", "itemnumber", "车型", "车型item", "item编码", "产品编码"}
        qty_aliases = {
            "factoryqty",
            "实装",
            "实装数",
            "实装数量",
            "工厂实装",
            "工厂算柜",
            "装柜数量",
            "实际装柜",
            "实装台数",
            "回填数量",
            "返表数量",
            "工厂回填",
        }
        col_map: dict[str, int] = {}
        hdr_row = -1
        for r_idx, row in enumerate(ws.iter_rows(max_row=10, values_only=True)):
            cand: dict[str, int] = {}
            for c_idx, cell in enumerate(row):
                nc = norm(cell)
                if not nc:
                    continue
                if nc in po_aliases and "po" not in cand:
                    cand["po"] = c_idx
                elif nc in sku_aliases and "sku" not in cand:
                    cand["sku"] = c_idx
                elif nc in qty_aliases and "qty" not in cand:
                    cand["qty"] = c_idx
            if {"po", "sku", "qty"} <= set(cand):
                col_map = cand
                hdr_row = r_idx
                break
        if hdr_row >= 0:
            items: list[dict] = []
            for row in ws.iter_rows(min_row=hdr_row + 2, values_only=True):
                if not row or not any(row):
                    continue
                po_v = clean_id(row[col_map["po"]], 10) if col_map["po"] < len(row) else ""
                sku_v = clean_id(row[col_map["sku"]]) if col_map["sku"] < len(row) else ""
                q_raw = row[col_map["qty"]] if col_map["qty"] < len(row) else None
                if q_raw is None or str(q_raw).strip() == "":
                    continue
                try:
                    q_int = int(float(str(q_raw).strip()))
                except ValueError:
                    continue
                if po_v and sku_v and q_int >= 0:
                    items.append({"po": po_v, "sku": sku_v, "qty": q_int})
            if items:
                return items
    finally:
        wb.close()

    # Fallback: authentic Phoenix DF/YC multi-container / merged-FCL return workbooks (e.g. SGPO0130813954DF返表12.2.xlsx)
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from backend.core.engines.return_sheet import parse_factory_return

    try:
        with TemporaryDirectory() as tmp_dir:
            safe_name = Path(filename or "return.xlsx").name
            if not safe_name.lower().endswith(".xlsx"):
                safe_name += ".xlsx"
            tmp_path = Path(tmp_dir) / safe_name
            tmp_path.write_bytes(raw)
            parsed_rows = parse_factory_return(tmp_path)
    except Exception:  # noqa: BLE001
        return []
    if not parsed_rows:
        return []
    agg: dict[tuple[str, str], int] = {}
    order_keys: list[tuple[str, str]] = []
    for r in parsed_rows:
        po_v = clean_id(r.get("po_nbr"), 10)
        sku_v = clean_id(r.get("item_number"))
        q_int = int(r.get("factory_qty") or 0)
        if po_v and sku_v and q_int >= 0:
            key = (po_v, sku_v)
            if key not in agg:
                agg[key] = 0
                order_keys.append(key)
            agg[key] += q_int
    return [{"po": k[0], "sku": k[1], "qty": agg[k]} for k in order_keys]


def infer_batches_from_po_sku_rows(turn, rows: list[dict]) -> list[int]:
    """Match uploaded (po, sku) pairs to batches visible to the current role, prioritizing exact PO+SKU and role-appropriate status."""
    vis = turn.visible_batches()
    pair_set = {(str(r.get("po", "")), str(r.get("sku", ""))) for r in rows if r.get("po") and r.get("sku")}
    po_set = {str(r.get("po", "")) for r in rows if r.get("po")}
    sku_set = {str(r.get("sku", "")) for r in rows if r.get("sku")}
    scored: list[tuple[tuple[int, int, int, int], int]] = []
    for b in vis:
        detail = turn.safe(
            "batch_lock.batches",
            "匹配批次明细",
            lambda db, bid=b["batch_id"]: batch_lock.batches(db, turn.role, bid),
            default=None,
        )
        if not detail:
            continue
        lines = detail.get("lines") or []
        pair_hits = sum(1 for x in lines if (str(x["po"]), str(x["sku"])) in pair_set)
        po_hits = sum(1 for x in lines if str(x["po"]) in po_set)
        sku_hits = sum(1 for x in lines if str(x["sku"]) in sku_set)
        if po_set and po_hits == 0:
            continue
        if pair_hits == 0 and po_hits == 0 and sku_hits == 0:
            continue
        st = detail.get("status")
        if turn.role in FACT:
            state_pref = 1 if st in ("LOCKED", "CHANGE_REQUESTED", "RELOCKED") else 0
        else:
            state_pref = 1 if st in ("DRAFT", "PLANNING", "UNLOCKED") else 0
        scored.append(((pair_hits, po_hits, state_pref, sku_hits), int(b["batch_id"])))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [bid for _score, bid in scored]


def handle_factory_return_upload(turn, rows: list[dict], filename: str, batch_id: int | None) -> bool:
    """Process an uploaded Factory Return Sheet by auto-mapping (po, sku) -> line_id."""
    from .intents import extract_batches

    role = turn.role
    if not rows:
        return False
    target_bid = batch_id
    if target_bid is None and getattr(turn, "message", ""):
        vis_ids = {int(b["batch_id"]) for b in turn.visible_batches()}
        note_bids, _ = extract_batches(turn.message, vis_ids)
        if note_bids:
            target_bid = note_bids[0]
    if target_bid is None:
        cands = infer_batches_from_po_sku_rows(turn, rows)
        if cands:
            target_bid = cands[0]
    if target_bid is None:
        return False

    detail = turn.tool(
        "batch_lock.batches",
        "读取目标批次行",
        lambda db: batch_lock.batches(db, role, target_bid),
    )
    q_map: dict[str, int] = {}
    matched_preview: list[dict] = []
    for ln in detail.get("lines") or []:
        hit = next(
            (r for r in rows if str(r["po"]) == str(ln["po"]) and str(r["sku"]) == str(ln["sku"])),
            None,
        )
        if hit is None and len({str(r["po"]) for r in rows if r.get("po")}) <= 1:
            hit = next((r for r in rows if str(r["sku"]) == str(ln["sku"])), None)
        if hit is not None:
            q_map[str(ln["line_id"])] = int(hit["qty"])
            matched_preview.append(
                {
                    "po": ln["po"],
                    "sku": ln["sku"],
                    "plan_qty": ln["qty"],
                    "return_qty": int(hit["qty"]),
                    "delta": int(hit["qty"]) - int(ln["qty"]),
                }
            )
    if not q_map:
        return False

    st = detail.get("status")
    if role in FACT and st in ("LOCKED", "CHANGE_REQUESTED", "RELOCKED"):
        act_type = "feedback"
        res = turn.tool(
            "batch_lock.transition",
            "工厂算柜返表自动回填",
            lambda db: batch_lock.transition(db, role, target_bid, "feedback", quantities=q_map),
        )
    elif role in (OPS, MINI, *FACT) and st in ("DRAFT", "PLANNING", "UNLOCKED"):
        if role in FACT and st == "UNLOCKED":
            raise HTTPException(409, f"批次 #{target_bid} 当前处于解锁改单中，请由业务运营确认重锁后再回填")
        act_type = "edit"
        res = turn.tool(
            "batch_lock.transition",
            "按工厂返表更新算柜数量",
            lambda db: batch_lock.transition(db, role, target_bid, "edit", quantities=q_map),
        )
    else:
        raise HTTPException(
            409,
            f"批次 #{target_bid} 当前为「{C.status_cn(st)}」：已锁单批次请由对应工厂角色回填实装，或先申请解锁后再修改计划数",
        )

    has_delta = any(r["delta"] != 0 for r in matched_preview)
    tbl = C.table(
        [("po", "PO号"), ("sku", "Item NBR"), ("plan_qty", "原批次数量"), ("return_qty", "返表数量"), ("delta", "差异")],
        matched_preview,
    )
    summary_txt = (
        f"已自动识别「{filename}」为工厂算柜返表，并匹配回写批次 #{target_bid} 共 {len(q_map)} 行车型数量"
        + ("（存在数量差异，业务运营需核对并制作 D7/D9 表报批）。" if has_delta else "（与计划数量完全一致）。")
    )
    turn.cards.append(
        C.card(
            "receipt",
            f"工厂返表已自动回写 · 批次 #{target_bid}",
            summary_txt,
            badges=["返表自动识别", f"批次 {target_bid}", "工厂实装回填" if act_type == "feedback" else "规划数已更新"],
            metrics=[
                M("批次", target_bid),
                M("匹配行数", len(q_map), "行", "success"),
                M("返表总台数", sum(q_map.values()), "台"),
                M("当前状态", C.status_cn(res["status"])),
            ],
            table_data=tbl,
            actions=[],
        )
    )
    turn.feishu_event = res.get("feishu_event")
    turn.drawer = C.detail_drawer(f"批次 #{target_bid} 返表回写明细", tbl)
    turn.ctx["batch_id"] = target_bid
    turn.assistant = summary_txt
    turn.tag = C.TAG_A2
    if role in FACT:
        turn.suggested = [f"{target_bid} 货好申请验货", f"看看 {target_bid} 批次走到哪个节点了", f"导出 {target_bid} 返表"]
    else:
        turn.suggested = [f"生成 {target_bid} 的 D7 修订表", f"把 {target_bid} 提交锁单审批", "输出最终版 PO LIST 对接飞书"]
    return True


def handle_po_list(turn, ent: dict, text: str) -> None:
    """Build, preview, export, and optionally sync the Final PO LIST for Feishu Kanban."""
    role = turn.role
    bid = ent.get("batch_id") if ent.get("_batch_explicit") else None
    market = "CA" if "加拿大" in text or "加区" in text else ("US" if "美国" in text or "美区" in text else None)
    fac = ent.get("factory")
    d_scope = ent.get("date_scope")
    wants_sync = any(w in text for w in ("同步", "推送", "推到飞书", "发到飞书")) and role in (OPS, MINI, *DOC)

    data = turn.tool(
        "po_list.build_final_po_list",
        "汇总最终版 PO LIST",
        lambda db: pl.build_final_po_list(db, role, batch_id=bid, market=market, factory=fac, date_scope=d_scope),
    )
    sync_res = None
    if wants_sync:
        sync_res = turn.tool(
            "po_list.sync_po_list_feishu",
            "同步最终版 PO LIST 至飞书看板",
            lambda db: pl.sync_po_list_feishu(db, role, batch_id=bid, market=market),
        )
        turn.feishu_event = sync_res.get("feishu_event")

    qs_parts = []
    if bid:
        qs_parts.append(f"batch_id={bid}")
    if data.get("scope_param"):
        qs_parts.append(f"date_scope={data['scope_param']}")
    qs_xlsx = ("?" + "&".join([*qs_parts, "fmt=xlsx"])) if qs_parts else "?fmt=xlsx"
    qs_csv = ("?" + "&".join([*qs_parts, "fmt=csv"])) if qs_parts else "?fmt=csv"
    scope_tag = f"_{data['scope_param']}" if data.get("scope_param") else ""

    dl_xlsx = A(
        f"dl-polist-xlsx-{bid or 'all'}{scope_tag}",
        "下载最终版 PO LIST (.xlsx)",
        "primary",
        "export",
        {
            "kind": "po_list",
            "batch_id": bid,
            "fmt": "xlsx",
            "download_url": f"/api/core/export/po_list{qs_xlsx}",
            "filename": f"FINAL_PO_LIST_{bid or 'ALL'}{scope_tag}.xlsx",
        },
        role=role,
    )
    dl_csv = A(
        f"dl-polist-csv-{bid or 'all'}{scope_tag}",
        "下载飞书多维表格导入版 (.csv)",
        "secondary",
        "export",
        {
            "kind": "po_list",
            "batch_id": bid,
            "fmt": "csv",
            "download_url": f"/api/core/export/po_list{qs_csv}",
            "filename": f"FINAL_PO_LIST_{bid or 'ALL'}{scope_tag}.csv",
        },
        role=role,
    )

    preview_cols = [
        ("po_status", "PO状态"),
        ("market", "站点"),
        ("factory_cn", "工厂"),
        ("batch_id", "批次"),
        ("po_nbr", "PO号"),
        ("item_number", "Item NBR"),
        ("destination_port", "目的港"),
        ("qty_original", "原PO量"),
        ("qty_final", "最终确认量"),
        ("ship_date_final", "Ship Date"),
        ("close_date", "Close Date"),
        ("d7_revlog_status", "D7/RevLog"),
        ("erp_order_no", "要货单核销"),
        ("bv_payment_status", "验货付款"),
        ("next_owner_action", "当前下一步"),
    ]
    tbl = C.table(preview_cols, data["rows"][:25])
    sc = data["status_counts"]
    status_str = " · ".join(f"{k} {v}行" for k, v in sc.items()) or "暂无记录"
    sync_note = f"（{sync_res['mode_note']}）" if sync_res else ""
    summary_txt = (
        f"已为你汇总生成**最终版 PO LIST**（共 {data['total_lines']} 行 / {data['total_pos']} 个 PO / 最终确认 {data['total_qty_final']} 台）{sync_note}。"
        f"状态分布：{status_str}。本表已整合收单校验、算柜返表、D7/RevLog 双阶状态、预测要货单核销、BV 验货与水单、产地证状态并剔除全部敏感价格，可直接导入或通过 API 对接飞书看板。"
    )
    turn.cards.append(
        C.card(
            "receipt",
            "最终版 PO LIST（飞书看板标准对接表）",
            summary_txt,
            badges=[
                "飞书看板唯一标准表",
                f"{data['total_pos']} 个 PO",
                f"{data['total_lines']} 行",
                "已同步飞书载荷" if sync_res else "已脱敏无单价",
            ],
            metrics=[
                M("覆盖 PO", data["total_pos"], "个", "success"),
                M("订单总行数", data["total_lines"], "行"),
                M("原 PO 总量", data["total_qty_orig"], "台"),
                M("最终确认总量", data["total_qty_final"], "台", "success"),
                M("覆盖批次", data["total_batches"], "批"),
            ],
            table_data=tbl,
            actions=[dl_xlsx, dl_csv],
        )
    )
    turn.drawer = C.detail_drawer("最终版 PO LIST 预览", tbl)
    turn.assistant = summary_txt
    turn.tag = C.TAG_A2
    if role in (OPS, MINI, *DOC) and not wants_sync:
        turn.suggested = ["同步最终版 PO LIST 到飞书看板", "看看今日 7 类超期预警", "查一下印尼产地证核销和缺口"]
    else:
        turn.suggested = ["看看今日 7 类超期预警", "今天有什么急事待拍板", "查看全链路控制塔"]


def handle_sla_warnings(turn, ent: dict) -> None:
    """Manual Chapter 11: Daily 7-class SLA warning check ('等谁、等什么、下一步说什么')."""
    role = turn.role
    rows = turn.tool(
        "po_list.manual_sla_warnings",
        "扫描手册 7 类超期与交期预警",
        lambda db: pl.manual_sla_warnings(db, role),
    )
    by_level = Counter(r["level"].split()[0] for r in rows)
    tbl = C.table(
        [
            ("level", "预警级别"),
            ("batch_id", "批次"),
            ("po", "代表PO"),
            ("waiting_on", "当前在等谁"),
            ("trigger", "预警原因与红线说明"),
            ("action_prompt", "你可以直接对我说"),
        ],
        rows[:25],
    )
    summary_txt = (
        f"按《沃尔玛供应链订单管理手册》第 11 章过完今日全部预警项：当前角色可见 **{len(rows)} 项**待跟进预警"
        f"（🔴紧急 {by_level.get('🔴', 0)} 项 · 🟠下单交期 {by_level.get('🟠', 0)} 项 · 🟡提醒 {by_level.get('🟡', 0)} 项 · ⚪周更 {by_level.get('⚪', 0)} 项）。"
        "建议优先把超期与临近 Close Date（Ship Date + 7 天）的事项按表内提示直接对我说一句话处理掉。"
        if rows
        else "今日全部 7 类预警项均无超期（无邮件超时、算柜超时、下单交期风险或临期验货单）。"
    )
    turn.cards.append(
        C.card(
            "table",
            "今日 7 类关键节点与超期预警清单（手册第 11 章）",
            summary_txt,
            badges=["每日必过", f"共 {len(rows)} 项", C.ROLE_LABEL[role]],
            metrics=[
                M("预警总数", len(rows), "项", "warning" if rows else "success"),
                M("紧急红灯", by_level.get("🔴", 0), "项", "danger" if by_level.get("🔴") else "success"),
                M("下单预警", by_level.get("🟠", 0), "项", "warning" if by_level.get("🟠") else "normal"),
                M("验货/D7提醒", by_level.get("🟡", 0), "项"),
                M("产地证周更", by_level.get("⚪", 0), "项"),
            ],
            table_data=tbl,
            actions=[],
        )
    )
    turn.drawer = C.detail_drawer("7 类预警明细", tbl)
    turn.assistant = summary_txt
    turn.tag = C.TAG_A2
    prompts = [r["action_prompt"] for r in rows[:3] if r.get("action_prompt")]
    if role in C.ALLOW_PO_LIST and "输出最终版 PO LIST 对接飞书" not in prompts:
        prompts.append("输出最终版 PO LIST 对接飞书")
    turn.suggested = list(dict.fromkeys(prompts))[:4] or C.suggested_for(role)[:4]


def handle_reject(turn, ent: dict, text: str, no_batch_fn) -> None:
    """Reverse flow: Mini/Sandy disagrees with D7 → revert MINI_REVIEW to PLANNING."""
    bid = ent.get("batch_id") or (ent.get("missing_batches") or [None])[0]
    if not bid:
        no_batch_fn(turn, "驳回退回重调")
        return
    res = turn.tool(
        "po_list.reject_d7_review",
        "驳回 D7 方案并退回重调",
        lambda db: pl.reject_d7_review(db, turn.role, bid, reason=text),
    )
    summary_txt = (
        f"已按反向流程将批次 #{bid} 从「待锁单审批」退回至「**规划中**」（原因记录：{res['reason']}）。"
        "当前生产未锁单：业务运营可直接对我说「按最小改动算一下柜子」或直接按车型修改数量（如「把某 Item 改成 N 台」），重新生成 D7 后再次提交审批。"
    )
    turn.cards.append(
        C.card(
            "receipt",
            f"方案已退回重调 · 批次 #{bid}",
            summary_txt,
            badges=["反向流程", "D7驳回重调", "状态：规划中"],
            metrics=[
                M("批次", bid),
                M("当前状态", "规划中", tone="warning"),
                M("当前总件数", res["qty"], "台"),
                M("操作角色", C.ROLE_LABEL[turn.role]),
            ],
            actions=[],
        )
    )
    turn.feishu_event = res.get("feishu_event")
    turn.ctx["batch_id"] = bid
    turn.assistant = summary_txt
    turn.tag = C.TAG_A2
    turn.suggested = [f"帮我算一下 {bid} 的柜子", f"生成 {bid} 的 D7 修订表", f"把 {bid} 提交锁单审批"]


def handle_revlog_stage(turn, ent: dict, text: str, no_batch_fn) -> None:
    """Dual-stage D7 email approval vs Retail Link Revision Log system submission & approval."""
    bid = ent.get("batch_id") or (ent.get("missing_batches") or [None])[0]
    if not bid:
        no_batch_fn(turn, "登记 Revision Log 进度")
        return
    low = text.lower()
    step = "approve" if any(w in low for w in ("终审", "通过", "approve", "ansumwi", "raksha")) else "submit"
    ref = ent.get("evidence") or f"RevLog:{bid}"
    res = turn.tool(
        "po_list.record_revlog_stage",
        "登记系统 Revision Log 双阶状态",
        lambda db: pl.record_revlog_stage(db, turn.role, bid, step=step, ref=ref),
    )
    stage_label = "Retail Link 系统终审已通过" if step == "approve" else "已在 Retail Link 正式提交 Revision Log（待系统终审）"
    summary_txt = (
        f"已更新批次 #{bid} 的双阶段改单状态为：**{stage_label}**（单号：{res['ref']}）。"
        + (
            "D7 邮件与系统 Revision Log 双阶段已全部闭环，现可放心核销预测单并下发工厂要货单！"
            if step == "approve"
            else "注意手册提示：锁单审批人邮件同意 D7 后不能漏掉跟进系统终审，若超过 1 天未批请及时催办。"
        )
    )
    turn.cards.append(
        C.card(
            "receipt",
            f"Revision Log 双阶跟踪已更新 · 批次 #{bid}",
            summary_txt,
            badges=["D7+RevLog双阶防漏", f"批次 {bid}", "终审闭环" if step == "approve" else "已提待终审"],
            metrics=[
                M("批次", bid),
                M("登记编号", res["ref"]),
                M("当前阶段", "系统终审通过" if step == "approve" else "已提待终审", tone="success" if step == "approve" else "warning"),
            ],
            actions=[],
        )
    )
    turn.feishu_event = res.get("feishu_event")
    turn.ctx["batch_id"] = bid
    turn.assistant = summary_txt
    turn.tag = C.TAG_A2
    turn.suggested = (
        [f"帮 {bid} 核销要货单", "输出最终版 PO LIST 对接飞书"]
        if step == "approve"
        else [f"{bid} 的 Revision Log 终审通过", f"帮 {bid} 核销要货单", "输出最终版 PO LIST 对接飞书"]
    )


def handle_bv_flow(turn, ent: dict, text: str, no_batch_fn) -> None:
    """Manual Chapter 7: Dual-track BV inspection booking & ERP payment / slip / invoice tracking."""
    bid = ent.get("batch_id") or (ent.get("missing_batches") or [None])[0]
    if not bid:
        no_batch_fn(turn, "验货预约与付款水单流转")
        return
    low = text.lower().replace(" ", "")
    if any(w in low for w in ("发票已回", "收到bv发票", "发票已收", "发票闭环", "bv发票已收")):
        step = "invoice_closed"
    elif any(w in low for w in ("发水单给bv", "水单发bv", "水单已发bv", "催票", "催发票", "催bv")) or (
        turn.role in (OPS, MINI) and "水单已发" in low
    ):
        step = "send_bv_invoice"
    elif any(
        w in low
        for w in ("水单已付", "水单已回", "水单回传", "回传水单", "转水单", "转交水单", "已转水单", "水单已出", "付款完成", "付款水单")
    ) or (turn.role in DOC and "水单" in low):
        step = "upload_slip"
    elif any(
        w in low
        for w in ("提erp", "erp付款", "提交验货付款", "账单转单证", "申请验货付款", "寄送bv付款", "申请bv付款", "bv付款申请", "bv付款")
    ):
        step = "submit_payment"
    elif "预约" in low and ("bv" in low or "验货" in low):
        step = "book_bv"
    else:
        step = "factory_ready"

    res = turn.tool(
        "po_list.advance_inspection_payment",
        "推进验货预约与付款水单流转",
        lambda db: pl.advance_inspection_payment(db, turn.role, bid, step=step, note=text),
    )
    next_hint_map = {
        "factory_ready": f"下一步由**业务运营**在 Retail Link 提交 BV 预约（说「预约 {bid} BV验货」）。",
        "book_bv": f"BV 账单生成后，请**单证**提 ERP 付款并转水单（单证可说「登记 {bid} 验货水单已付」）。",
        "submit_payment": f"付款完成后，请**单证**转交水单（说「登记 {bid} 验货水单已付」）。",
        "upload_slip": f"下一步由**业务运营**将水单邮件发给 BV 并催开正式发票（说「{bid} 水单已发BV并催票」）。",
        "send_bv_invoice": f"验货完成后请**业务运营**登记结果（说「登记 {bid} 批次验货通过」），收到发票后说「{bid} BV发票已回」。",
        "invoice_closed": f"批次 #{bid} 的 BV 验货付款与发票已闭环！",
    }
    summary_txt = (
        f"批次 #{bid} 已登记：**{res['step_cn']}**（当前付款轨状态：{res['bill_status_cn']}）。"
        f"红线提醒：订单 Ship Date 为 {res['ship_date']}，**Close Date 为 {res['close_date']}**（须提前 4 个工作日完成验货，否则产生额外费用或 PO 过期无法验货）。"
        + next_hint_map.get(step, "")
    )
    turn.cards.append(
        C.card(
            "receipt",
            f"验货与付款双轨进度已更新 · 批次 #{bid}",
            summary_txt,
            badges=["验货与付款分轨跟踪", f"批次 {bid}", res["bill_status_cn"]],
            metrics=[
                M("批次", bid),
                M("本次节点", res["step_cn"]),
                M("付款/水单状态", res["bill_status_cn"], tone="success" if step == "invoice_closed" else "warning"),
                M("验货Close Date", res["close_date"], tone="warning"),
                M("货好最晚红线", res["cargo_ready_deadline"]),
            ],
            actions=[],
        )
    )
    turn.feishu_event = res.get("feishu_event")
    turn.ctx["batch_id"] = bid
    turn.assistant = summary_txt
    turn.tag = C.TAG_A2
    if turn.role in FACT:
        turn.suggested = [f"看看 {bid} 批次走到哪个节点了", f"回填 {bid} 实装数量"]
    elif turn.role in DOC:
        turn.suggested = [f"查一下印尼产地证核销和缺口", "输出最终版 PO LIST 对接飞书"]
    else:
        follow = {
            "factory_ready": f"预约 {bid} BV验货",
            "book_bv": f"登记 {bid} 验货水单已付",
            "upload_slip": f"{bid} 水单已发BV并催票",
            "send_bv_invoice": f"登记 {bid} 批次验货通过",
        }.get(step, "输出最终版 PO LIST 对接飞书")
        turn.suggested = [follow, "输出最终版 PO LIST 对接飞书"]


def handle_cancel_po(turn, ent: dict, text: str, no_batch_fn) -> None:
    """Reverse flow (Manual §12.2): 5-step PO cancellation."""
    bid = ent.get("batch_id") or (ent.get("missing_batches") or [None])[0]
    po = ent.get("po")
    if not bid and not po:
        no_batch_fn(turn, "取消 PO 订单")
        return
    res = turn.tool(
        "po_list.cancel_order_flow",
        "执行 PO 取消五步联动检查",
        lambda db: pl.cancel_order_flow(db, turn.role, batch_id=bid, po=po, reason=text),
    )
    target_bid = res["batch_id"]
    pos_txt = "、".join(res["cancelled_pos"])
    confirm_cmd = f"确认取消 PO {po}" if po else f"确认取消批次 {target_bid}"
    if res["staged_only"]:
        summary_txt = (
            f"批次 #{target_bid}（PO {pos_txt}）当前处于**已锁单**状态：为防止误停产，O-Agent 已先登记「取消待确认预警」并提醒先通知工厂暂停排产准备；"
            f"核认取消邮件无误后，请**业务运营**直接说「{confirm_cmd}」完成正式取消与预测单冲回。"
        )
        badge_state = "已锁单·待确认取消"
    else:
        repack_txt = "同批次内仍有其他未取消 PO，批次已自动切回「规划中」以便**重新算柜拼柜**；" if res["needs_repack"] else "整批状态已更新为「❌ 已取消」；"
        summary_txt = (
            f"已完成 PO {pos_txt}（批次 #{target_bid}）的取消五步联动处置：{repack_txt}"
            f"自动冲回释放预测单/要货单核销额度 {res['released_allocations']} 台，最终版 PO LIST 状态已同步更新，请同步确认工厂已暂停该单生产。"
        )
        badge_state = "部分取消·需重算柜" if res["needs_repack"] else "❌ 已取消闭环"

    checklist_rows = [
        {"step": "1. 核认取消邮件通知", "result": res["reason"]},
        {"step": "2. 工厂要货单暂停通知", "result": "待业务运营最终确认" if res["staged_only"] else "已标记暂停下厂"},
        {"step": "3. 拼柜方案影响评估", "result": "同柜含其他PO，需重新算柜" if res["needs_repack"] else "整批取消，无需重拼"},
        {"step": "4. 预测单核销冲回", "result": f"已自动释放 {res['released_allocations']} 台核销额度"},
        {"step": "5. 最终版 PO LIST 状态", "result": "待确认取消" if res["staged_only"] else "已更新为 ❌ 已取消"},
    ]
    tbl = C.table([("step", "手册取消五步检查项"), ("result", "联动处置结果")], checklist_rows)
    turn.cards.append(
        C.card(
            "receipt",
            f"PO 取消联动处置 · 批次 #{target_bid}",
            summary_txt,
            badges=["反向流程 · PO取消", f"批次 {target_bid}", badge_state],
            metrics=[
                M("涉及批次", target_bid),
                M("取消 PO 数", len(res["cancelled_pos"]), "个"),
                M("释放核销额度", res["released_allocations"], "台"),
                M("是否需重算柜", "需重算柜" if res["needs_repack"] else "否", tone="warning" if res["needs_repack"] else "normal"),
            ],
            table_data=tbl,
            actions=[],
        )
    )
    turn.feishu_event = res.get("feishu_event")
    turn.ctx["batch_id"] = target_bid
    turn.assistant = summary_txt
    turn.tag = C.TAG_A2
    if res["staged_only"]:
        turn.suggested = [confirm_cmd, "看看所有批次"]
    elif res["needs_repack"]:
        turn.suggested = [f"帮我算一下 {target_bid} 的柜子", f"把 {target_bid} 锁单", "输出最终版 PO LIST 对接飞书"]
    else:
        turn.suggested = ["输出最终版 PO LIST 对接飞书", "看看今日 7 类超期预警"]


def handle_otif_delay(turn, ent: dict, text: str, no_batch_fn) -> None:
    """Reverse flow (Manual §12.4 & §12.5): OTIF-first 5-step delay check, shortage report, vessel check, or confirmed Ship Date delay."""
    bid = ent.get("batch_id") or (ent.get("missing_batches") or [None])[0]
    if not bid and ent.get("po"):
        for b in turn.visible_batches():
            d = turn.safe("batch_lock.batches", "按PO查批次", lambda db, i=b["batch_id"]: batch_lock.batches(db, turn.role, i), default=None)
            if d and any(str(x["po"]) == ent["po"] for x in d.get("lines") or []):
                bid = int(b["batch_id"])
                break
    if not bid:
        no_batch_fn(turn, "交期风险与 OTIF 保期诊断")
        return

    low = text.lower()
    if turn.role in FACT or any(w in low for w in ("缺料", "物料延期")):
        mode = "shortage"
    elif turn.role in DOC and any(w in low for w in ("船期", "替代", "保期")):
        mode = "vessel_check"
    elif turn.role in (OPS, MINI) and (
        ent.get("new_ship_date")
        or any(w in low for w in ("确认延期", "改船期", "船期顺延", "顺延船期", "船期改到", "船期改为", "走d7延期"))
        or ("确认" in low and "延期" in low)
    ):
        mode = "confirm_delay"
    else:
        mode = "diagnose"

    delay_days = ent.get("delay_days") or 7
    inv = ent.get("inventory") or None
    res = turn.tool(
        "po_list.otif_delay_workflow",
        "执行手册 OTIF 保交期五步协同",
        lambda db: pl.otif_delay_workflow(
            db,
            turn.role,
            bid,
            mode=mode,
            delay_days=delay_days,
            new_ship_date=ent.get("new_ship_date"),
            inventory=inv,
            note=text,
        ),
    )
    tbl = C.table(
        [("step", "OTIF 保交期五步法（手册 §12.4）"), ("owner", "责任角色"), ("status", "当前状态"), ("detail", "执行要点")],
        res["otif_steps"],
    )
    if mode == "shortage":
        summary_txt = (
            f"已记录批次 #{bid} 的**物料缺料/交期预警**并推送协同提醒（验货 Close Date：{res['close_date']}）。"
            "按手册「一切为了 OTIF 达标，延期是最后选择」原则，已同步通知业务运营与单证先查替代保期船期或按现有库存分批拆柜出运。"
        )
    elif mode == "vessel_check":
        summary_txt = f"已登记单证对批次 #{bid} 的**替代保期船期核查结论**，业务运营可据此决定保期发运、分批拆柜或走最后一步 D7 延期。"
    elif mode == "confirm_delay":
        summary_txt = (
            f"已按手册 §12.4 第 5 步登记批次 #{bid} **确认延期改船期**：Ship Date 由 `{res['old_ship_date']}` 更新为 **`{res['new_ship_date']}`**，"
            f"验货 Close Date 同步顺延至 **`{res['close_date']}`**！\n"
            f"下一步请依次执行：① 说「生成 {bid} 的 D7 修订表」（已自动填入 `Supplier Ship Date = {res['new_ship_date']}`）发沃尔玛确认 → ② 在系统提 Revision Log 后说「登记 {bid} 已提 Revision Log」 → ③ 终审后说「{bid} 的 Revision Log 终审通过」。"
        )
    else:
        summary_txt = (
            f"批次 #{bid} 交期诊断（**核心原则：一切为了 OTIF 达标，D7 延期是最后选择**，Close Date 红线：{res['close_date']}）："
            f"请按下方五步依次确认①工厂货好是否早于船期7天 → ②单证查是否有 on-time 其他船期 → ③能否协调赶货或分批拆柜 → 实在赶不上再说「确认 {bid} 延期 {delay_days} 天改船期」出 D7 并在系统提 Revision Log 等终审。"
        )

    turn.cards.append(
        C.card(
            "receipt" if mode == "confirm_delay" else "table",
            (f"船期延期已确认 · 批次 #{bid}（待D7+RevLog闭环）" if mode == "confirm_delay" else f"OTIF 保交期五步处置 · 批次 #{bid}"),
            summary_txt,
            badges=["D7船期变更" if mode == "confirm_delay" else "一切为了OTIF", f"批次 {bid}", f"Close Date {res['close_date']}"],
            metrics=[
                M("批次", bid),
                M("原Ship Date", res["old_ship_date"]),
                M("执行Ship Date", res["new_ship_date"], tone="warning" if mode == "confirm_delay" else "normal"),
                M("Close Date(+7天)", res["close_date"], tone="warning"),
                M("单证查船期", "已核查" if res["vessel_checked"] else "待核查", tone="success" if res["vessel_checked"] else "warning"),
            ],
            table_data=tbl,
            actions=[],
        )
    )
    turn.feishu_event = res.get("feishu_event")
    turn.drawer = C.detail_drawer(f"批次 #{bid} OTIF 五步处置", tbl)
    turn.ctx["batch_id"] = bid
    turn.assistant = summary_txt
    turn.tag = C.TAG_A2
    if turn.role in FACT:
        turn.suggested = [f"看看 {bid} 批次走到哪个节点了", f"回填 {bid} 实装按计划一致"]
    elif turn.role in DOC:
        turn.suggested = [f"{bid} 已查有替代保期船期可按时出运", "输出最终版 PO LIST 对接飞书"]
    elif mode == "confirm_delay":
        turn.suggested = [f"生成 {bid} 的 D7 修订表", f"登记 {bid} 已提 Revision Log", "输出最终版 PO LIST 对接飞书"]
    else:
        turn.suggested = [f"把 {bid} 延期 {delay_days} 天拆柜重算", f"确认 {bid} 延期 {delay_days} 天改船期", f"生成 {bid} 的 D7 修订表"]


def exception_download_action(
    role: str, snap_id: int | None = None, date_scope_param: str | None = None
) -> dict:
    parts = ["fmt=xlsx"]
    if snap_id:
        parts.insert(0, f"batch_id={snap_id}")
    if date_scope_param:
        parts.append(f"date_scope={date_scope_param}")
    qs = "?" + "&".join(parts)
    lbl = (
        f"下载 {date_scope_param} 专项校验表 (.xlsx)"
        if date_scope_param
        else "下载异常分流与买手报错单 (.xlsx)"
    )
    suffix = f"_{date_scope_param}" if date_scope_param else ""
    return A(
        f"dl-exceptions-{snap_id or 'latest'}{suffix}",
        lbl,
        "primary",
        "export",
        {
            "kind": "exceptions",
            "batch_id": snap_id,
            "fmt": "xlsx",
            "download_url": f"/api/core/export/exceptions{qs}",
            "filename": f"EXCEPTION_TRIAGE_LIST_{snap_id or 'LATEST'}{suffix}.xlsx",
        },
        role=role,
    )


def build_scoped_exception_card(role: str, snap_id: int | None, analysis: dict) -> tuple[dict, str, dict, list[str]]:
    """Render a date/PO-scoped validation & exception card (never polluting with older backlog rows)."""
    scope_lbl = analysis["scope_label"]
    scope_param = analysis.get("scope_param")
    excs = analysis["exceptions"]
    global_cnt = analysis["global_open_exceptions"]
    filtered_out = max(0, global_cnt - len(excs))
    dl_act = exception_download_action(role, analysis["snapshot_id"], scope_param)

    if analysis["matched_line_count"] == 0:
        avail = "、".join(analysis.get("available_dates") or []) or "暂无日期数据"
        summary_txt = (
            f"在当前最新快照（共 {analysis['total_snapshot_lines']} 行 / {analysis['total_snapshot_pos']} 个 PO）中，未找到满足「**{scope_lbl}**」的订单行。\n"
            f"本表中最新的 PO Create 下单日期依次为：**{avail}**。你可以直接说「只分析 {(analysis.get('available_dates') or ['最新日期'])[0]} 的 PO 异常」。"
        )
        recent_tbl = C.table(
            [
                ("po_create_date", "PO Create 下单日"),
                ("po_count", "PO数"),
                ("line_count", "订单行数"),
                ("qty", "总台数"),
                ("open_exceptions", "待处理异常数"),
                ("block_exceptions", "阻断数"),
            ],
            analysis.get("recent_dates") or [],
        )
        card = C.card(
            "table",
            f"未找到该日期订单 · {scope_lbl}",
            summary_txt,
            badges=["按日期精准筛选", "0 行命中"],
            metrics=[
                M("匹配 PO", 0, "个"),
                M("匹配订单行", 0, "行"),
                M("异常总数", 0, "条"),
                M("静默跳船期", 0, "条"),
                M("数量静默变化", 0, "条"),
            ],
            table_data=recent_tbl,
            actions=[],
        )
        latest_d = (analysis.get("available_dates") or ["最新日期"])[0]
        return card, summary_txt, recent_tbl, [f"只分析 {latest_d} 的 PO 异常", "查看全部异常", "输出最终版 PO LIST 对接飞书"]

    if not excs:
        pos_preview = "、".join(analysis["matched_pos"][:6])
        batches_txt = (
            "、".join(f"#{b}" for b in analysis["matched_batches"][:6])
            if analysis["matched_batches"]
            else "暂无排柜批次"
        )
        co_note_txt = ""
        if analysis.get("co_packed_notes"):
            co_parts = [
                f"批次 #{n['batch_id']}（含同船期历史老单 {', '.join(n['older_blocked_items'][:2])} 待放行）"
                for n in analysis["co_packed_notes"][:3]
            ]
            co_note_txt = (
                f"\n💡 **同柜拼箱提示**：因单张 PO 台数较少，系统已按「同目的港+同船期」将这批新 PO 自动归入 {batches_txt}；"
                f"其中 {'；'.join(co_parts)}。如需连同柜老单一起排柜，说一句「生成买手异常报错邮件并并行放行算柜」即可整柜算柜！"
            )
        summary_txt = (
            f"已严格按你指定的「**{scope_lbl}**」做专项异常校验（已自动过滤排除全表其余历史存量的 {filtered_out} 条旧异常）：\n"
            f"命中 **{analysis['matched_po_count']} 个新 PO**（{pos_preview}），共 **{analysis['matched_line_count']} 行 / 合计 {analysis['matched_qty_total']} 台**（归属批次：{batches_txt}），"
            f"车型主数据、箱规体积、产地与渠道 **0 条异常，全部校验通过 ✅**！"
            + co_note_txt
        )
        tbl = C.table(
            [
                ("po_create_date", "下单日"),
                ("po", "PO号"),
                ("sku", "SKU"),
                ("factory", "工厂"),
                ("qty", "数量"),
                ("unit_cbm", "单台CBM"),
                ("port", "目的港"),
                ("ship_date", "船期"),
                ("batch_id", "归属批次"),
                ("check_status", "校验结论"),
            ],
            analysis["po_lines_preview"],
        )
        card = C.card(
            "table",
            f"订单专项校验通过 · {scope_lbl}（0 条异常）",
            summary_txt,
            badges=["按PO Create精准校验", scope_lbl, "0 条异常 ✅", f"已过滤历史 {filtered_out} 条"],
            metrics=[
                M("本范围 PO", analysis["matched_po_count"], "个", "success"),
                M("本范围行数", analysis["matched_line_count"], "行", "success"),
                M("合计台数", analysis["matched_qty_total"], "台"),
                M("异常总数", 0, "条", "success"),
                M("静默跳船期", 0, "条"),
                M("数量静默变化", 0, "条"),
            ],
            table_data=tbl,
            actions=[dl_act],
        )
        first_bid = (analysis["matched_batches"] or [None])[0]
        sugg = [
            f"输出 {scope_param} 的最终版 PO LIST" if scope_param else "输出最终版 PO LIST 对接飞书",
            f"帮我算一下 {first_bid} 的柜子" if first_bid else "看看所有批次",
            "生成买手异常报错邮件并并行放行算柜" if analysis.get("co_packed_notes") else "查看全部异常",
        ]
        return card, summary_txt, tbl, sugg

    sev = Counter(r["severity"] for r in excs)
    rule = Counter(r["rule"] for r in excs)
    sev_rank = {"BLOCK": 0, "WARN": 1, "INFO": 2}
    ordered = sorted(excs, key=lambda r: (sev_rank.get(r["severity"], 9), r["po"], r["sku"]))
    tbl = C.table(
        [("po", "PO"), ("sku", "SKU"), ("rule", "规则"), ("severity", "级别"), ("message", "说明"), ("suggestion", "建议")],
        [
            {
                "po": r["po"],
                "sku": r["sku"],
                "rule": r["rule"],
                "severity": r["severity"],
                "message": r["message"],
                "suggestion": r["suggestion"],
            }
            for r in ordered[:25]
        ],
    )
    dim_sku = next((r["sku"] for r in ordered if r["rule"] in ("DIM_ANOMALY", "MASTER_MISSING")), "688933902")
    summary_txt = (
        f"已严格按你指定的「**{scope_lbl}**」过滤校验（全表历史累计 {global_cnt} 条异常，已自动排除其余日期 {filtered_out} 条）：\n"
        f"当前范围内命中 **{analysis['matched_po_count']} 个 PO / {analysis['matched_line_count']} 行**，共扫描出 **{len(excs)} 条**待处理异常："
        f"BLOCK {sev.get('BLOCK', 0)} 条、WARN {sev.get('WARN', 0)} 条、INFO {sev.get('INFO', 0)} 条。"
    )
    card = C.card(
        "table",
        f"订单专项异常扫描 · {scope_lbl}（{len(excs)} 条异常）",
        summary_txt,
        badges=["按PO Create精准校验", scope_lbl, f"{len(excs)} 条待处理", f"BLOCK {sev.get('BLOCK', 0)}"],
        metrics=[
            M("本范围 PO", analysis["matched_po_count"], "个"),
            M("异常总数", len(excs), "条", "warning" if excs else "success"),
            M("BLOCK 阻断", sev.get("BLOCK", 0), "条", "danger" if sev.get("BLOCK") else "normal"),
            M("WARN 警告", sev.get("WARN", 0), "条", "warning" if sev.get("WARN") else "normal"),
            M("静默跳船期", rule.get("SHIP_DATE_JUMP", 0), "条"),
            M("数量静默变化", rule.get("QTY_SILENT_CHANGE", 0), "条"),
        ],
        table_data=tbl,
        actions=[dl_act],
    )
    sugg = [
        f"生成 {scope_param} PO 的买手报错邮件并放行" if scope_param else "生成买手异常报错邮件并并行放行算柜",
        f"修正 {dim_sku} 箱规 160x27x87",
        "查看全部异常",
    ]
    return card, summary_txt, tbl, sugg


def handle_scoped_exceptions(turn, ent: dict, text: str) -> None:
    """Handle date/PO/SKU-scoped PO & exception analysis without scanning the entire historical backlog."""
    role = turn.role
    snap_id = turn.ctx.get("last_snapshot_id")
    d_scope = ent.get("date_scope")
    if d_scope:
        turn.ctx["active_date_scope"] = d_scope
    analysis = turn.tool(
        "po_list.analyze_snapshot_date_scope",
        "按指定下单日期专项校验订单与异常",
        lambda db: pl.analyze_snapshot_date_scope(
            db,
            role,
            snapshot_id=snap_id,
            date_scope=d_scope,
            po=ent.get("po"),
            sku=ent.get("sku"),
        ),
    )
    card, summary_txt, tbl, sugg = build_scoped_exception_card(role, snap_id, analysis)
    turn.cards.append(card)
    turn.drawer = C.detail_drawer(f"{analysis['scope_label']} 明细", tbl)
    turn.assistant = summary_txt
    turn.tag = C.TAG_A2
    turn.suggested = sugg


def handle_resolve_exceptions(turn, ent: dict, text: str) -> None:
    """Conversational 1-sentence exception triage & resolution for Operations."""
    role = turn.role
    low = text.lower()
    snap_id = turn.ctx.get("last_snapshot_id")
    if ent.get("clear_date_scope"):
        turn.ctx.pop("active_date_scope", None)
    d_scope = ent.get("date_scope") or turn.ctx.get("active_date_scope")
    if ent.get("date_scope"):
        turn.ctx["active_date_scope"] = ent["date_scope"]

    if ent.get("lwh_cm") or ent.get("unit_cbm") or any(w in low for w in ("箱规", "长宽高", "cbm", "体积")):
        mode = "fix_dim"
    elif any(w in low for w in ("报错邮件", "买手报错", "买手异常", "邮件草稿", "生成报错")):
        mode = "mail_draft"
    elif any(w in low for w in ("放行", "解除阻断", "并行算柜", "已发邮件")):
        mode = "waive" if (ent.get("po") or ent.get("batch_id") or ent.get("sku") or d_scope) else "mail_draft"
    else:
        mode = "guide"

    res = turn.tool(
        "po_list.triage_and_resolve_exceptions",
        "异常分类处置与并行放行",
        lambda db: pl.triage_and_resolve_exceptions(
            db,
            role,
            mode=mode,
            sku=ent.get("sku"),
            lwh_cm=ent.get("lwh_cm"),
            unit_cbm=ent.get("unit_cbm"),
            po=ent.get("po"),
            batch_id=ent.get("batch_id"),
            snapshot_id=snap_id,
            date_scope=d_scope,
            note=text,
        ),
    )
    dl_act = exception_download_action(role, snap_id, res.get("scope_param"))

    if mode == "fix_dim":
        dim_str = (
            f"（长宽高 {res['lwh_cm'][0]:g}×{res['lwh_cm'][1]:g}×{res['lwh_cm'][2]:g} cm）"
            if res.get("lwh_cm")
            else ""
        )
        summary_txt = (
            f"已将车型 **{res['sku']}** 的单台体积修正为 **{res['unit_cbm']} CBM**{dim_str}，"
            f"同步更新 {res['updated_po_lines']} 条订单行与主数据，自动消除 **{res['resolved_count']} 条**箱规阻断异常"
            + (f"，并解锁 **{res['unblocked_batches']} 个**待算柜批次！" if res["unblocked_batches"] else "。")
            + f"当前剩余待处理异常 {res['remaining_open']} 条。"
        )
        turn.cards.append(
            C.card(
                "receipt",
                f"箱规异常已修正闭环 · Item {res['sku']}",
                summary_txt,
                badges=["箱规修正", f"{res['unit_cbm']} CBM", f"消除 {res['resolved_count']} 条阻断"],
                metrics=[
                    M("车型 Item", res["sku"]),
                    M("修正后单台体积", res["unit_cbm"], "CBM", "success"),
                    M("消除阻断条数", res["resolved_count"], "条", "success"),
                    M("新解锁批次数", res["unblocked_batches"], "批"),
                    M("剩余待处理异常", res["remaining_open"], "条"),
                ],
                actions=[dl_act],
            )
        )
        turn.assistant = summary_txt
        turn.suggested = ["看看最近订单有什么异常和静默跳船期", "生成买手异常报错邮件并并行放行算柜", "看看所有批次"]
        return

    if mode == "mail_draft":
        tbl = C.table(
            [("po", "PO号"), ("sku", "错误Item NBR"), ("rule_cn", "异常原因"), ("qty", "数量"), ("message", "核对说明")],
            res["rows"],
        )
        summary_txt = (
            f"已按《手册》第 3 章「**报错与算柜并行，不等买手回邮件**」原则，将 **{res['handled_count']} 条**买手侧下错单异常（产地 Item 错配 / 渠道错配 / 新品返单）标记为「已出报错邮件·并行跟进」，"
            f"并自动解除关联批次阻断（新放行 {res['unblocked_batches']} 个批次可正常算柜）。下方已生成可直接复制发给沃尔玛买手的报错邮件正文："
        )
        turn.cards.append(
            C.card(
                "receipt",
                "买手报错邮件草稿已生成 · 已并行放行算柜",
                summary_txt,
                badges=["报错与算柜并行", f"已标记 {res['handled_count']} 条", "不卡正常算柜"],
                metrics=[
                    M("已生成报错项", res["handled_count"], "条", "success"),
                    M("并行解锁批次", res["unblocked_batches"], "批", "success"),
                    M("剩余待处理异常", res["remaining_open"], "条"),
                ],
                table_data=tbl if res["rows"] else None,
                actions=[dl_act],
            )
        )
        turn.assistant = summary_txt + f"\n\n```text\n{res['email_draft']}\n```"
        turn.suggested = ["修正 688933902 箱规 160x27x87", "拉一下邮箱最新的 Revision Log", "看看所有批次"]
        return

    if mode == "waive":
        summary_txt = (
            f"已对 **{res['scope']}** 共 **{res['handled_count']} 条**异常登记业务核认放行，按手册并行推进算柜"
            + (f"（新解锁 {res['unblocked_batches']} 个批次）" if res["unblocked_batches"] else "")
            + f"；当前剩余待处理异常 {res['remaining_open']} 条。"
        )
        turn.cards.append(
            C.card(
                "receipt",
                f"异常已核认并行放行 · {res['scope']}",
                summary_txt,
                badges=["并行放行", res["scope"], f"处理 {res['handled_count']} 条"],
                metrics=[
                    M("放行范围", res["scope"]),
                    M("处理条数", res["handled_count"], "条", "success"),
                    M("并行解锁批次", res["unblocked_batches"], "批"),
                    M("剩余异常", res["remaining_open"], "条"),
                ],
                actions=[dl_act],
            )
        )
        turn.assistant = summary_txt
        turn.suggested = ["看看所有批次", "帮我算一下 260 悦驰的柜子", "输出最终版 PO LIST 对接飞书"]
        return

    # mode == "guide": 3-bucket zero-learning-cost operational guide
    sample_sku = (res["dim_skus"] or ["688933902"])[0]
    guide_rows = [
        {
            "bucket": "① 买手下错单类（产地/渠道/新品返单）",
            "count": f"{res['buyer_cnt']} 条",
            "sop": "按手册§3：发邮件让买手重下新号，同时照常并行算柜（不等回信）",
            "say": "生成买手异常报错邮件并并行放行算柜",
        },
        {
            "bucket": "② 箱规/体积主数据录错类（BLOCK）",
            "count": f"{res['dim_cnt']} 条",
            "sop": f"核对正确厘米长宽高后一句话修正（如 {sample_sku} 的 270cm 实为 27cm）",
            "say": f"修正 {sample_sku} 箱规 160x27x87",
        },
        {
            "bucket": "③ 船期静默跳期 / 数量静默变化",
            "count": f"{res['rev_cnt']} 条",
            "sop": "拉取或拖入 Revision Log 做双源比对；已锁单批次受 423 自动保护",
            "say": "拉一下邮箱最新的 Revision Log",
        },
    ]
    tbl = C.table(
        [("bucket", "异常类型（共3类）"), ("count", "当前待办"), ("sop", "手册标准处理方式"), ("say", "你只需直接对我说")],
        guide_rows,
    )
    ready_sample = "、".join(f"#{b}" for b in res["sample_ready_batches"]) or "暂无"
    summary_txt = (
        f"别担心！上传 `Line Level` 扫出异常后，**完全不会卡住其他正常批次**——当前已有 **{res['ready_batch_count']} 个正常批次**（如 {ready_sample} 等）可直接往下算柜、出 D7 和锁单！"
        f"针对扫出的 {res['total_open']} 条异常，我已按手册帮你分成 3 类，你只需点下方任一句话就能逐类清掉（或直接下载下方《异常分流与买手报错单 .xlsx》）："
    )
    turn.cards.append(
        C.card(
            "table",
            "上传订单表提示异常 · 3 步无脑分流处置指南",
            summary_txt,
            badges=["异常不卡正常批次", f"{res['ready_batch_count']} 批可直接算柜", f"待处理 {res['total_open']} 条"],
            metrics=[
                M("可直接算柜批次", res["ready_batch_count"], "批", "success"),
                M("买手错单(并行报错)", res["buyer_cnt"], "条", "warning" if res["buyer_cnt"] else "normal"),
                M("箱规录错(一句话修)", res["dim_cnt"], "条", "danger" if res["dim_cnt"] else "normal"),
                M("跳船期/改数(比对RevLog)", res["rev_cnt"], "条"),
            ],
            table_data=tbl,
            actions=[dl_act],
        )
    )
    turn.assistant = summary_txt
    turn.suggested = [
        "生成买手异常报错邮件并并行放行算柜",
        f"修正 {sample_sku} 箱规 160x27x87",
        "拉一下邮箱最新的 Revision Log",
        "看看所有批次",
    ]


def sample_orders_download_action(role: str) -> dict:
    return A(
        "dl-clean-sample-orders",
        "下载①《正常无变更试跑订单 Line Level (.xlsx)》",
        "primary",
        "export",
        {
            "kind": "sample_orders",
            "batch_id": None,
            "fmt": "xlsx",
            "download_url": "/api/core/export/sample_orders?fmt=xlsx",
            "filename": "1_正常无变更试跑订单_LineLevel_双品类无异常.xlsx",
        },
        role=role,
    )


def change_orders_download_action(role: str) -> dict:
    return A(
        "dl-change-sample-orders",
        "下载②《各类订单变更试跑订单 Line Level (.xlsx)》",
        "secondary",
        "export",
        {
            "kind": "change_orders",
            "batch_id": None,
            "fmt": "xlsx",
            "download_url": "/api/core/export/change_orders?fmt=xlsx",
            "filename": "2_各类订单变更试跑订单_LineLevel_全场景.xlsx",
        },
        role=role,
    )


def silent_diff_download_action(role: str) -> dict:
    return A(
        "dl-silent-diff-orders",
        "下载③《客户静默改单423比对测试表 (.xlsx)》",
        "secondary",
        "export",
        {
            "kind": "silent_diff_orders",
            "batch_id": None,
            "fmt": "xlsx",
            "download_url": "/api/core/export/silent_diff_orders?fmt=xlsx",
            "filename": "3_客户静默改单比对测试_LineLevel.xlsx",
        },
        role=role,
    )


def handle_reset_test_data(turn) -> None:
    """Clear all transactional order/batch test data while preserving all foundational master data."""
    role = turn.role
    res = turn.tool(
        "po_list.reset_transactional_test_data",
        "清空测试订单数据（完整保留基础主数据）",
        lambda db: pl.reset_transactional_test_data(
            db, role, keep_session_id=turn.session_id or None
        ),
    )
    turn.ctx.clear()
    cl = res["cleared"]
    pr = res["preserved"]
    rows = [
        {"scope": "✅ 基础数据（已完整保留）", "item": "车型箱规主数据 (SkuMaster) / Item产地映射", "count": f"{pr['skus']} 款 / {pr['item_mappings']} 条"},
        {"scope": "✅ 基础数据（已完整保留）", "item": "目的港与跨港拼柜白名单规则", "count": f"{pr['ports']} 个港口 / {pr['port_pair_rules']} 条规则"},
        {"scope": "✅ 基础数据（已完整保留并复位初始余额）", "item": "工厂预测单底账 (DemandOrderLine)", "count": f"{pr['demand_ledger_lines']} 条"},
        {"scope": "✅ 基础数据（已完整保留）", "item": "印尼 RCEP 产地证与车架在途台账", "count": f"{pr['rcep_coo_entries']} 份产地证 / {pr['tube_shipments']} 批管件"},
        {"scope": "🧹 测试数据（已全部归零）", "item": "历史测试订单快照 / 订单行 / 装柜批次 / 异常与协同事件", "count": f"已清空 {cl['snapshots']} 快照 · {cl['po_lines']} 行 · {cl['batches']} 批次"},
    ]
    tbl = C.table([("scope", "数据类别"), ("item", "具体数据表"), ("count", "处理结果")], rows)
    summary_txt = (
        f"已完成**测试数据清空**（共清除 {cl['batches']} 个测试批次、{cl['po_lines']} 条测试订单行与 {cl['exceptions']} 条异常记录），"
        f"**全部基础主数据 100% 完整保留**（{pr['skus']} 款车型主数据、{pr['ports']} 个港口规则、{pr['demand_ledger_lines']} 条预测单底账、{pr['rcep_coo_entries']} 份印尼产地证底账均已就绪）！\n"
        "下方已为你准备好 3 张标准试跑样表：①《正常无变更试跑订单》（生成 `#1`、`#2` 跑正常出运闭环）、②《各类订单变更试跑订单》（在不破坏 `#1`、`#2` 的同时新增 `#3`~`#6` 跑通全部变更流程）、③《客户静默改单比对测试表》（体验已锁单 `423` 防偷改保护）。"
    )
    turn.cards.append(
        C.card(
            "receipt",
            "测试数据已清空 · 基础主数据已完整保留",
            summary_txt,
            badges=["测试订单已归零", "基础主数据100%保留", "正常+变更双套样表就绪"],
            metrics=[
                M("当前装柜批次", 0, "批", "success"),
                M("保留车型主数据", pr["skus"], "款", "success"),
                M("保留预测单底账", pr["demand_ledger_lines"], "条", "success"),
                M("保留印尼产地证", pr["rcep_coo_entries"], "份", "success"),
            ],
            table_data=tbl,
            actions=[
                sample_orders_download_action(role),
                change_orders_download_action(role),
                silent_diff_download_action(role),
            ],
        )
    )
    turn.assistant = summary_txt
    turn.tag = C.TAG_A2
    turn.suggested = ["看看所有批次", "下载订单变更试跑样表", "查看数据健康分"]


