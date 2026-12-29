"""Dual-agent brain: intent dispatch, decision cards, button actions, uploads.

All business numbers and state transitions come from ``backend.core``; this
module only orchestrates tools, formats 1–3-option decision cards and keeps
conversation context. Every tool call opens its own core Session.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from io import BytesIO

import openpyxl
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from backend.core import (
    batch_lock,
    d7_export,
    forecast_risk,
    ingestion,
    inspection,
    solver,
    writeoff,
)
from backend.core import db as core_db
from backend.core.models import Batch, Event, Plan
from backend.core.rbac import get as rbac_get

from . import cards as C
from . import intents as NL
from . import llm_client, store
from . import o_agent_flows as OA
from .cards import BOSS, DOC, FACT, MINI, OPS, A, M

FROZEN = ("LOCKED", "CHANGE_REQUESTED", "RELOCKED")
STRATEGIES = ("balanced", "minimal_change", "clear_backlog")
STRATEGY_ID = {"conservative": 0, "neutral": 1, "aggressive": 2}

ACTION_LABELS = {
    "plan": "纳入规划",
    "submit": "提交锁单审批",
    "lock": "审批并锁单",
    "reject": "驳回退回重调",
    "request": "申请解锁变更",
    "unlock": "授权解锁",
    "relock": "重新锁定",
    "edit": "调整数量",
    "feedback": "工厂实装回填",
    "solve": "算柜",
    "allocate": "要货单核销",
    "inspect": "验货登记",
    "decide": "风险拍板",
    "mail": "抓取 Revision Log 邮箱",
    "export": "导出文件",
    "virtual": "补录虚拟要货单",
}

STATE_GUIDE = {
    "DRAFT": "草稿批次可直接算柜或直接说「把批次锁单」（无变更无需拆步提交）；也可说「纳入规划」进入规划中。",
    "PLANNING": "批次处于规划中，核对算柜数量后可直接说「锁单」（或若有变更待外部确认可先说「提交锁单审批」）。",
    "MINI_REVIEW": "批次已在待锁单审批阶段，确认无误后可直接说「同意锁单」或「驳回退回重调」。",
    "LOCKED": "批次已锁单（生产锁版）：任何数量修改都会被拦截并登记差异。如需变更，请先发起解锁变更单（附 RevLog 或 D7 编号），再执行授权解锁。",
    "CHANGE_REQUESTED": "变更申请已登记，授权解锁（unlock）后即可修改数量。",
    "UNLOCKED": "批次已解锁，可调整数量（edit）后再执行「重新锁定」（relock）。",
    "RELOCKED": "批次已重新锁定；如需再次变更请重新发起解锁变更单。",
    "CANCELLED": "批次已取消闭环；如需核对请查看最终版 PO LIST。",
}


# ---------------------------------------------------------------------------
# Small value helpers
# ---------------------------------------------------------------------------
def _int_or_none(v) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str):
        s = v.strip().lstrip("#")
        if s.lstrip("-").isdigit():
            return int(s)
    return None


def _req_int(payload: dict, key: str) -> int:
    v = _int_or_none(payload.get(key))
    if v is None:
        raise HTTPException(422, f"缺少或无效的 {key}")
    return v


def _clean_quantities(raw) -> dict[str, int]:
    if not isinstance(raw, dict):
        raise HTTPException(422, "quantities 需为 {行号: 整数}")
    out: dict[str, int] = {}
    for k, v in raw.items():
        if isinstance(v, bool):
            raise HTTPException(422, "数量必须为非负整数")
        iv = _int_or_none(v) if isinstance(v, str) else (v if isinstance(v, int) else None)
        if iv is None or iv < 0:
            raise HTTPException(422, "数量必须为非负整数")
        out[str(k).strip()] = iv
    if not out:
        raise HTTPException(422, "请提供行号与数量")
    return out


def _norm_result(v) -> str:
    if not isinstance(v, str):
        raise HTTPException(422, "验货结果无效")
    s = v.strip().upper()
    if s in ("PASS", "FAIL", "RECHECK"):
        return s
    if v in ("通过", "合格"):
        return "PASS"
    if v in ("不通过", "不合格", "失败"):
        return "FAIL"
    if v in ("复检", "重检"):
        return "RECHECK"
    raise HTTPException(422, "验货结果无效，仅支持 PASS / FAIL / RECHECK")


def _choice_index(option_id, options: list[dict]) -> int | None:
    if option_id is None:
        return None
    if isinstance(option_id, bool):
        return None
    if isinstance(option_id, int):
        return option_id if 0 <= option_id < len(options) else None
    s = str(option_id).strip()
    if s.isdigit():
        n = int(s)
        return n if 0 <= n < len(options) else None
    for i, o in enumerate(options):
        if o.get("label") == s:
            return i
    return None


def _export_payload(kind: str, batch_id: int | None, fmt: str = "xlsx") -> dict:
    if kind == "d7":
        fmt = "xlsx"
    if kind == "d7":
        url = f"/api/core/export/d7?batch_id={batch_id}"
        filename = f"D7-{batch_id}.xlsx"
    elif kind == "return":
        url = f"/api/core/export/return?batch_id={batch_id}&fmt={fmt}"
        filename = f"return-{batch_id}.{'csv' if fmt == 'csv' else 'xlsx'}"
    elif kind == "po_list":
        url = "/api/core/export/po_list?" + (
            f"batch_id={batch_id}&fmt={fmt}" if batch_id else f"fmt={fmt}"
        )
        filename = f"FINAL_PO_LIST_{batch_id or 'ALL'}.{'csv' if fmt == 'csv' else 'xlsx'}"
    elif kind == "exceptions":
        url = "/api/core/export/exceptions?" + (
            f"batch_id={batch_id}&fmt={fmt}" if batch_id else f"fmt={fmt}"
        )
        filename = f"EXCEPTION_TRIAGE_LIST_{batch_id or 'LATEST'}.{'csv' if fmt == 'csv' else 'xlsx'}"
    elif kind == "sample_orders":
        url = f"/api/core/export/sample_orders?fmt={fmt}"
        filename = f"1_正常无变更试跑订单_LineLevel_双品类无异常.{'csv' if fmt == 'csv' else 'xlsx'}"
    elif kind == "change_orders":
        url = f"/api/core/export/change_orders?fmt={fmt}"
        filename = f"2_各类订单变更试跑订单_LineLevel_全场景.{'csv' if fmt == 'csv' else 'xlsx'}"
    elif kind == "silent_diff_orders":
        url = f"/api/core/export/silent_diff_orders?fmt={fmt}"
        filename = f"3_客户静默改单比对测试_LineLevel.{'csv' if fmt == 'csv' else 'xlsx'}"
    else:
        url = "/api/core/export/customs?" + (
            f"batch_id={batch_id}&fmt={fmt}" if batch_id else f"fmt={fmt}"
        )
        filename = f"customs-{batch_id or 'all'}.{'csv' if fmt == 'csv' else 'xlsx'}"
    return {"kind": kind, "batch_id": batch_id, "fmt": fmt, "download_url": url, "filename": filename}


def _event_item(e) -> dict:
    if isinstance(e, dict):
        return e
    return {"id": e.id, "created_at": e.created_at, **(e.data or {})}


# ---------------------------------------------------------------------------
# Turn: one reply being assembled + per-turn tool traces
# ---------------------------------------------------------------------------
class Turn:
    def __init__(self, role: str, ctx: dict | None, session_id: str = ""):
        self.role = role
        self.ctx = dict(ctx or {})
        self.session_id = session_id
        self.traces: list[dict] = []
        self.cards: list[dict] = []
        self.drawer: dict | None = None
        self.feishu_event: dict | None = None
        self.assistant = ""
        self.tag = C.TAG_A2
        self.suggested: list[str] = []
        self.attachment_id: str | None = None
        self.ent: dict = {}
        self._visible: list[dict] | None = None
        self._all_ids: set[int] | None = None

    # -- core tool invocation with tracing ---------------------------------
    def tool(self, tool: str, label: str, fn):
        t0 = time.perf_counter()
        try:
            with core_db.SessionLocal() as db:
                result = fn(db)
        except HTTPException as e:
            ms = max(1, int((time.perf_counter() - t0) * 1000))
            self.traces.append(
                {
                    "tool": tool,
                    "label": label,
                    "status": "blocked" if e.status_code in (403, 423) else "error",
                    "elapsed_ms": ms,
                }
            )
            raise
        except Exception as e:  # pragma: no cover - defensive
            ms = max(1, int((time.perf_counter() - t0) * 1000))
            self.traces.append({"tool": tool, "label": label, "status": "error", "elapsed_ms": ms})
            raise HTTPException(500, f"{label}执行异常（{type(e).__name__}）") from e
        ms = max(1, int((time.perf_counter() - t0) * 1000))
        self.traces.append({"tool": tool, "label": label, "status": "ok", "elapsed_ms": ms})
        return result

    def safe(self, tool: str, label: str, fn, default=None):
        try:
            return self.tool(tool, label, fn)
        except HTTPException:
            return default

    # -- cached lookups ----------------------------------------------------
    def visible_batches(self) -> list[dict]:
        if self._visible is None:
            self._visible = self.tool("batch_lock.batches", "可见批次", lambda db: batch_lock.batches(db, self.role))
        return self._visible

    def all_batch_ids(self) -> set[int]:
        if self._all_ids is None:
            with core_db.SessionLocal() as db:
                self._all_ids = {int(x[0]) for x in db.query(Batch.id).all()}
        return self._all_ids

    def batch_summary(self, batch_id: int) -> dict | None:
        for b in self.visible_batches():
            if b["batch_id"] == batch_id:
                return b
        return None

    def fresh_batch(self, batch_id: int) -> dict | None:
        return self.safe(
            "batch_lock.batches",
            "批次状态",
            lambda db: batch_lock.batches(db, self.role, batch_id),
            default=None,
        )

    def latest_event(self, batch_id: int, actions: tuple[str, ...] | None = None) -> dict | None:
        def q(db):
            rows = (
                db.query(Event)
                .filter(Event.batch_id == batch_id)
                .order_by(Event.id.desc())
                .limit(40)
                .all()
            )
            for e in rows:
                if not actions or (e.data or {}).get("action") in actions:
                    return _event_item(e)
            return None

        return self.safe("inspection.latest_event", "最近飞书事件", q, default=None)

    # -- reply -------------------------------------------------------------
    def reply(self) -> dict:
        r: dict = {
            "session_id": self.session_id,
            "assistant_message": self.assistant,
            "agent_tag": self.tag if self.tag in C.TAGS else C.TAG_A2,
            "tool_traces": self.traces,
            "cards": self.cards,
            "suggested_prompts": self.suggested[:6],
            "feishu_event": self.feishu_event,
        }
        if self.drawer is not None:
            r["drawer_hint"] = self.drawer
        if self.attachment_id:
            r["attachment_id"] = self.attachment_id
        return jsonable_encoder(r)


def _finalize(turn: Turn, *, action_reply: bool = False) -> None:
    if not turn.cards:
        turn.cards.append(
            C.error_card(
                "没有生成结果",
                "未能生成有效结果，请换一种说法或检查输入后重试。",
                badges=["空结果"],
            )
        )
        turn.traces.append({"tool": "agent.brain", "label": "结果装配", "status": "error"})
    if not turn.assistant:
        turn.assistant = turn.cards[0]["summary"]
    if turn.tag not in C.TAGS:
        turn.tag = C.TAG_A2
    if not turn.suggested:
        turn.suggested = C.suggested_for(turn.role)[:4]
    if action_reply and turn.drawer is None:
        c = turn.cards[0]
        tbl = c.get("table") or C.table(
            [("result", "结果"), ("detail", "说明")],
            [{"result": c["title"], "detail": c["summary"]}],
        )
        turn.drawer = C.detail_drawer(c["title"], tbl)


# ---------------------------------------------------------------------------
# Tables / small builders
# ---------------------------------------------------------------------------
LINE_COLS = [
    ("line_id", "行号"),
    ("po", "PO"),
    ("sku", "SKU"),
    ("qty", "计划数量"),
    ("unit_cbm", "单件 CBM"),
    ("blocked", "阻断"),
]
DIFF_COLS = [
    ("po", "PO"),
    ("sku", "SKU"),
    ("line", "行"),
    ("field", "字段"),
    ("old", "旧值"),
    ("new", "客户新值"),
    ("confirmed", "Revision 确认值"),
    ("confidence", "置信度"),
    ("blocked", "锁版拦截"),
]


def _lines_table(b: dict | None) -> dict:
    rows = []
    for x in (b or {}).get("lines", []) or []:
        rows.append(
            {
                "line_id": x.get("line_id"),
                "po": x.get("po"),
                "sku": x.get("sku"),
                "qty": x.get("qty"),
                "unit_cbm": x.get("unit_cbm"),
                "blocked": bool(x.get("blocked")),
            }
        )
    return C.table(LINE_COLS, rows)


def _diff_table(diff: list[dict], limit: int | None = None) -> dict:
    items = diff[:limit] if limit else diff
    rows = []
    for d in items:
        rows.append(
            {
                "po": d.get("po"),
                "sku": d.get("sku"),
                "line": d.get("line"),
                "field": C.FIELD_CN.get(d.get("field"), d.get("field")),
                "old": d.get("old"),
                "new": d.get("new"),
                "confirmed": d.get("confirmed"),
                "confidence": d.get("confidence"),
                "blocked": bool(d.get("blocked")),
            }
        )
    return C.table(DIFF_COLS, rows)


def act_solve(turn: Turn, batch_id: int, mode: str = "new_order", *, delay_days: int = 0, port_fee: float = 0, label: str = "算柜方案", style: str = "secondary", extra: dict | None = None) -> dict:
    payload = {"batch_id": batch_id, "mode": mode, "delay_days": delay_days, "port_fee": port_fee}
    if extra:
        payload.update(extra)
    return A(
        f"solve-{batch_id}-{mode}",
        label,
        style,
        "solve",
        payload,
        allowed=C.ALLOW_SOLVE,
        role=turn.role,
        canonical=OPS,
    )


def act_export(turn: Turn, kind: str, batch_id: int | None = None, fmt: str = "xlsx", label: str | None = None) -> dict:
    spec = _export_payload(kind, batch_id, fmt)
    labels = {"d7": "导出 D7", "customs": "导出报关清单", "return": "导出返表"}
    allowed = C.ALLOW_D7 if kind in ("return", "d7") else C.ALLOW_WRITEOFF_READ
    return A(
        f"export-{kind}-{batch_id or 'all'}",
        label or labels[kind],
        "secondary",
        "export",
        spec,
        allowed=allowed,
        role=turn.role,
        canonical=OPS,
    )


def next_actions(turn: Turn, b: dict | None) -> list[dict]:
    if not b:
        return []
    role = turn.role
    bid, st, ver = b["batch_id"], b["status"], b["version"]
    acts: list[dict] = []
    if st == "DRAFT":
        acts.append(A(f"plan-{bid}", "纳入规划", "primary", "plan", {"batch_id": bid, "version": ver}, allowed=C.ALLOW_PLAN, role=role, canonical=OPS))
        acts.append(A(f"lock-{bid}", "直接锁单", "secondary", "lock", {"batch_id": bid, "version": ver}, allowed=C.ALLOW_LOCK, role=role, canonical=OPS))
    elif st == "PLANNING":
        acts.append(A(f"lock-{bid}", "审批并锁单", "primary", "lock", {"batch_id": bid, "version": ver}, allowed=C.ALLOW_LOCK, role=role, canonical=OPS))
        acts.append(A(f"submit-{bid}", "提交锁单审批", "secondary", "submit", {"batch_id": bid, "version": ver}, allowed=C.ALLOW_PLAN, role=role, canonical=OPS))
    elif st == "MINI_REVIEW":
        acts.append(A(f"lock-{bid}", "审批并锁单", "primary", "lock", {"batch_id": bid, "version": ver}, allowed=C.ALLOW_LOCK, role=role, canonical=OPS))
    elif st in ("LOCKED", "RELOCKED"):
        acts.append(A(f"request-{bid}", "申请解锁变更", "primary", "request", {"batch_id": bid, "evidence": ""}, allowed=C.ALLOW_REQUEST, role=role, canonical=OPS))
    elif st == "CHANGE_REQUESTED":
        acts.append(A(f"unlock-{bid}", "授权解锁", "primary", "unlock", {"batch_id": bid, "version": ver}, allowed=C.ALLOW_LOCK, role=role, canonical=OPS))
    elif st == "UNLOCKED":
        acts.append(A(f"relock-{bid}", "重新锁定", "primary", "relock", {"batch_id": bid, "version": ver}, allowed=C.ALLOW_LOCK, role=role, canonical=OPS))
        if role in C.ALLOW_PLAN and b.get("lines"):
            acts.append(A(f"edit-{bid}", "调整数量", "secondary", "edit", {"batch_id": bid, "version": ver, "quantities": {str(x["line_id"]): x["qty"] for x in b["lines"]}}))
    if role in C.ALLOW_SOLVE:
        acts.append(act_solve(turn, bid, "new_order", label="算柜方案"))
    return acts


def _next_prompts(role: str, batch_id: int | None, stage: str = "") -> list[str]:
    b = batch_id or 260
    if role in (OPS, MINI):
        return [f"把 {b} 锁单", f"帮 {b} 核销要货单", f"导出 {b} 返表", f"查看 {b} 控制塔"]
    if role in C.ALLOW_SOLVE:
        return [f"导出 {b} 返表", "新品延期 5 天拆柜重算", f"查看 {b} 控制塔"]
    if role in FACT:
        return [f"查看 {b} 批次明细", f"回填 {b} 实装按计划一致", f"{b} 货好申请验货", "看看飞书协同动态"]
    return [f"查看 {b} 控制塔", f"导出 {b} 返表", "看看飞书最近推送记录"]


def _no_batch_guidance(turn: Turn, what: str) -> None:
    batches = turn.safe("batch_lock.batches", "可见批次", lambda db: batch_lock.batches(db, turn.role), default=[]) or []
    cand = [b for b in batches if b["status"] in ("MINI_REVIEW", "PLANNING", "UNLOCKED", "LOCKED", "DRAFT")]
    cand.sort(key=lambda b: (0 if b["status"] == "MINI_REVIEW" else 1 if b["status"] != "DRAFT" else 2, -b["batch_id"]))
    top = cand[:5]
    rows = [
        {
            "batch_id": b["batch_id"],
            "factory": C.factory_cn(b["factory"]),
            "category": C.CATEGORY_CN.get(b["category"], b["category"]),
            "port": b["port"],
            "ship_date": b["ship_date"],
            "status": C.status_cn(b["status"]),
            "version": f"v{b['version']}",
            "qty": b["qty"],
        }
        for b in top
    ]
    actions = []
    if turn.role in C.ALLOW_SOLVE:
        for b in top[:3]:
            if b["status"] in ("MINI_REVIEW", "PLANNING", "DRAFT"):
                actions.append(A(f"solve-{b['batch_id']}", f"为批次 {b['batch_id']} 算柜", "secondary", "solve", {"batch_id": b["batch_id"], "mode": "new_order"}, role=turn.role))
    summary = (
        f"{what}需要一个批次号。请直接说批次，例如「帮我算一下 260 悦驰的柜子」或「锁单 260」；下面是你当前可见的候选批次。"
        if top
        else f"{what}需要一个批次号；当前角色下没有可处理的可见批次。"
    )
    turn.cards.append(
        C.error_card(
            "请告诉我是哪个批次",
            summary,
            badges=["缺少批次", C.ROLE_LABEL[turn.role]],
            table_data=C.table(
                [("batch_id", "批次"), ("factory", "工厂"), ("category", "品类"), ("port", "港口"), ("ship_date", "船期"), ("status", "状态"), ("version", "版本"), ("qty", "件数")],
                rows,
            ),
            actions=actions,
        )
    )
    turn.assistant = summary
    turn.suggested = C.suggested_for(turn.role)[:4]


# ---------------------------------------------------------------------------
# Error explanation → friendly cards (never raw tracebacks)
# ---------------------------------------------------------------------------
def _permission_hint(action: str | None, intent: str | None) -> str:
    if action in ("lock", "unlock", "relock") or intent in ("lock", "unlock", "relock"):
        return "锁单、授权解锁与重新锁定仅业务运营与锁单审批人可执行。"
    if action == "reject" or intent in ("reject", "cancel_po"):
        return "D7 方案驳回退回与 PO 取消仅锁单审批人与业务运营可执行。"
    if intent == "po_list":
        return "最终版客户 PO LIST 仅对内部业务运营、单证（限所属品类）、锁单审批人与管理层开放；工厂端请使用脱敏算柜返表。"
    if intent == "bv_flow":
        return "验货与付款各节点按岗位严格分工：工厂报货好、业务运营预约 BV 与发水单催票、单证提 ERP 付款与转水单。"
    if intent == "revlog_stage":
        return "Retail Link Revision Log 提交与终审登记仅对业务运营、单证与锁单审批人开放。"
    if action == "inspect" or intent == "inspect":
        return "验货登记与一录联三表仅业务运营可执行。"
    if intent == "forecast":
        return "Agent 1 机密预测仅对业务运营（脱敏数量结论）、锁单审批人与管理层开放；工厂端与单证端无权查看预测、资金与单价。"
    if intent == "exceptions":
        return "订单异常扫描仅业务运营、锁单审批人与管理层可查看。"
    if intent == "revisions_mail" or action == "mail":
        return "Revision Log 邮箱抓取与导入仅业务运营与锁单审批人可执行。"
    if action in ("allocate", "export", "virtual") or intent in ("reverse", "allocate", "rcep", "export"):
        return "单证、核销、报关反查与导出对工厂端不可见；单证角色也只能查看所属品类（自行车单证 BIKE／锂电与禧玛诺单证 EBIKE·配件）。"
    if intent == "solve":
        return "算柜仅业务运营、单证与锁单审批人可执行；工厂端请直接上传本厂算柜返表或对话回填实装数量。"
    return "当前角色只能查看和操作自己权限范围内的批次与事件。"


def _explain_error(turn: Turn, exc: HTTPException, *, payload: dict | None = None, action: str | None = None, intent: str | None = None) -> None:
    role = turn.role
    payload = payload or {}
    status = getattr(exc, "status_code", 500)
    if intent == "forecast":
        turn.tag = C.TAG_A1
    detail = getattr(exc, "detail", None)
    msg = detail if isinstance(detail, str) else "操作未完成"
    batch_id = None
    for v in (payload.get("batch_id"), turn.ent.get("batch_id"), turn.ctx.get("batch_id")):
        iv = _int_or_none(v)
        if iv is not None:
            batch_id = iv
            break

    if status == 423:
        _locked_disposal(turn, batch_id, msg)
        return

    if status == 403:
        hint = _permission_hint(action, intent)
        card = C.error_card(
            "权限边界拦截 · 403",
            f"{msg}。{hint} 当前角色：{C.ROLE_LABEL[role]}，本次未返回任何受限数据。",
            badges=["403 权限拦截", C.ROLE_LABEL[role]],
            metrics=[M("批次", batch_id or "—"), M("当前角色", C.ROLE_LABEL[role])],
            actions=[],
        )
    elif status == 404:
        card = C.error_card(
            "批次不存在或不可见",
            f"{msg}。{f'批次 {batch_id} 可能不存在，或' if batch_id else ''}不在当前角色「{C.ROLE_LABEL[role]}」的可见范围（工厂仅见本厂批次，单证仅见所属品类）。",
            badges=["404 不可见"],
            metrics=[M("批次", batch_id or "—")],
            actions=[],
        )
    elif status == 409:
        if "风险" in msg:
            card = C.error_card(
                "风险已拍板或选项无效",
                f"{msg}。请刷新晨报或重新询问「今天有什么急事待拍板」查看最新待拍板事项。",
                badges=["409 冲突"],
                metrics=[M("批次", batch_id or "—")],
                actions=[],
            )
        elif "库存" in msg or "缺体积" in msg or "超容" in msg or "未排" in msg:
            card = C.error_card(
                "算柜未完成",
                f"{msg}。请检查批次行的体积与库存数据后重试；缺体积行须先修复才能进柜。",
                badges=["409 业务校验", f"批次 {batch_id or '—'}"],
                metrics=[M("批次", batch_id or "—")],
                actions=[act_solve(turn, batch_id, "new_order", label="重新算柜")] if batch_id and turn.role in C.ALLOW_SOLVE else [],
            )
        elif "版本" in msg or "方案已失效" in msg:
            cur = turn.fresh_batch(batch_id) if batch_id else None
            ver = f"v{cur['version']}（{C.status_cn(cur['status'])}）" if cur else "最新版本"
            actions = []
            if cur and turn.role in C.ALLOW_SOLVE:
                actions.append(act_solve(turn, batch_id, "new_order", label="重新算柜后再审批", style="primary"))
            card = C.error_card(
                "版本冲突 · 排柜方案或卡片已过期",
                f"{msg}。批次 {batch_id or '—'} 当前为 {ver}，你看到的排柜方案基于旧版本；请重新算柜，再提交审批或锁单。",
                badges=["409 版本冲突", f"批次 {batch_id or '—'}"],
                metrics=[M("批次", batch_id or "—"), M("当前状态", C.status_cn(cur["status"]) if cur else "—"), M("当前版本", f"v{cur['version']}" if cur else "—")],
                actions=actions,
            )
        else:
            cur = turn.fresh_batch(batch_id) if batch_id else None
            st = cur["status"] if cur else None
            act_label = ACTION_LABELS.get(action or intent or "", "")
            guide = STATE_GUIDE.get(st or "", "请刷新批次状态后再操作。")
            card = C.error_card(
                f"状态冲突 · 批次 {batch_id or '—'} 当前为「{C.status_cn(st)}」" if cur else "状态冲突 · 操作未生效",
                f"{msg}：{('「' + act_label + '」') if act_label else ''}在当前状态不允许。{guide}",
                badges=["409 状态冲突", C.status_cn(st) if cur else "状态冲突"],
                metrics=[M("批次", batch_id or "—"), M("当前状态", C.status_cn(st) if cur else "—", tone="warning"), M("当前版本", f"v{cur['version']}" if cur else "—")],
                actions=next_actions(turn, cur) if cur else [],
                table_data=_lines_table(cur) if cur else None,
            )
    elif status == 422:
        card = C.error_card(
            "输入不符合要求 · 422",
            f"{msg}。请检查输入后再试，例如批次号、行号、数量或依据编号格式。",
            badges=["422 入参"],
            metrics=[M("批次", batch_id or "—")],
            actions=[],
        )
    else:
        card = C.error_card(
            "操作未完成",
            f"{msg or '后端工具执行异常'}。本次未修改任何业务数据，请稍后重试。",
            badges=["工具异常"],
            metrics=[M("批次", batch_id or "—")],
            actions=[],
        )
    turn.cards.append(card)
    turn.assistant = card["summary"]
    if status != 403 or intent in ("forecast",):
        turn.suggested = C.suggested_for(role)[:4]


def _locked_disposal(turn: Turn, batch_id: int | None, msg: str = "生产锁版，已登记差异") -> None:
    cur = turn.fresh_batch(batch_id) if batch_id else None
    st = C.status_cn(cur["status"]) if cur else "已锁单"
    bid = batch_id or (cur["batch_id"] if cur else "—")
    actions = []
    if isinstance(bid, int):
        actions.append(
            A(
                f"request-{bid}",
                "发起解锁变更单",
                "primary",
                "request",
                {"batch_id": bid, "evidence": ""},
                allowed=C.ALLOW_REQUEST,
                role=turn.role,
                canonical=OPS,
            )
        )
    if isinstance(bid, int) and turn.role in C.ALLOW_WRITEOFF_READ:
        actions.append(act_export(turn, "d7", bid, label="导出 D7 供变更依据"))
    card = C.error_card(
        "锁版保护：已保留客户事实，生产锁版未变更",
        f"{msg}。批次 {bid} 当前为「{st}」，受生产锁版保护：本次修改未生效，生产数量保持锁定值，差异已登记到待审队列（Review），系统不会重试覆盖。"
        "如需按新事实变更，请由业务运营/单证发起解锁变更单（附 RevLog 或 D7 编号），由锁单审批人授权解锁后再修改并重新锁单。",
        badges=["423 锁版拦截", "已保留客户事实", "生产未变更"],
        metrics=[
            M("批次", bid),
            M("当前状态", st, tone="warning"),
            M("版本", f"v{cur['version']}" if cur else "—"),
            M("差异登记", "已登记待审"),
        ],
        table_data=_lines_table(cur) if cur else None,
        actions=actions,
    )
    turn.cards.append(card)
    turn.assistant = card["summary"]
    if isinstance(bid, int):
        turn.ctx["batch_id"] = bid
        turn.feishu_event = turn.latest_event(bid, ("blocked",))
    turn.suggested = (
        [f"把 {bid} 申请解锁，依据 RevLog:20261211-01", f"查看 {bid} 控制塔", "看看飞书最近推送记录"]
        if isinstance(bid, int)
        else C.suggested_for(turn.role)[:4]
    )


# ---------------------------------------------------------------------------
# Briefing / risk
# ---------------------------------------------------------------------------
def _risk_card(turn: Turn, r: dict, idx: int = 0) -> dict:
    role = turn.role
    bid = r["batch_id"]
    opts = r["options"]
    has_fee = any("port_fee" in o for o in opts)
    option_cards = []
    desc_parts = []
    for j, o in enumerate(opts):
        tone = "success" if o["delay_days"] == 0 else ("danger" if o["delay_days"] >= 7 else "warning")
        ms = [M("延迟", o["delay_days"], "天", tone)]
        desc = f"顺延 {o['delay_days']} 天"
        if "port_fee" in o:
            ms.append(M("额外费用", o["port_fee"], "元", "warning" if o["port_fee"] else "normal"))
            desc += f"，额外费用 ¥{o['port_fee']:,}"
        desc_parts.append(f"{o['label']}（{desc}）")
        option_cards.append(C.option(str(j), o["label"], desc, ms, recommended=(j == 0)))
    fastest = min(o["delay_days"] for o in opts)
    metrics = [
        M("涉及批次", bid),
        M("PO", r["po"]),
        M("可选方案", len(opts)),
        M("最快保期延迟", fastest, "天", "success" if fastest == 0 else "warning"),
    ]
    if has_fee:
        metrics.append(M("换港保期费用", max(o.get("port_fee", 0) for o in opts), "元", "warning"))
    metrics.append(M("待拍板序号", f"#{idx + 1}"))
    actions = [
        A(
            f"decide-{r['risk_id']}",
            "拍板所选方案",
            "primary",
            "decide",
            {"risk_id": r["risk_id"], "batch_id": bid, "choice": 0, "option_id": "0"},
            allowed=C.ALLOW_DECIDE,
            role=role,
            canonical=MINI,
        ),
    ]
    if role in C.ALLOW_SOLVE:
        actions.append(
            A(
                f"risk-solve-{bid}",
                "按所选方案试算柜",
                "secondary",
                "solve",
                {"batch_id": bid, "risk_id": r["risk_id"], "mode": "refit", "option_id": "0"},
                role=role,
            )
        )
    return C.card(
        "risk",
        f"待拍板 #{idx + 1} · {r['title']}（批次 {bid}）",
        f"PO {r['po']} 涉及批次 {bid}，预置风险「{r['title']}」。可选方案：{'；'.join(desc_parts)}。"
        "拍板仅记录选择，生产锁态与数量不变；延误与费用为情景输入，非实时报价。",
        badges=["待拍板", f"批次 {bid}", f"PO {r['po']}", "演示情景"],
        metrics=metrics,
        options=option_cards,
        actions=actions,
    )


def run_briefing(turn: Turn) -> None:
    role = turn.role
    turn.tag = C.TAG_BOTH
    turn.suggested = C.suggested_for(role)
    batches = turn.safe("batch_lock.batches", "可见批次", lambda db: batch_lock.batches(db, role), default=[]) or []
    risks: list[dict] = []
    if role not in FACT:
        risks = turn.safe("forecast_risk.risks", "待拍板风险", lambda db: forecast_risk.risks(db, role), default=[]) or []
    stats = None
    if role in (OPS, MINI, BOSS):
        stats = turn.safe("ingestion.stats", "数据健康分", lambda db: ingestion.stats(db), default=None)
    events = turn.safe("inspection.events", "协同动态", lambda db: inspection.events(db, role), default=[]) or []

    review = [b for b in batches if b["status"] == "MINI_REVIEW"]
    frozen = [b for b in batches if b["status"] in FROZEN]
    risks = risks[:3]

    metrics: list[dict] = []
    badges: list[str] = ["今日晨报", f"角色：{C.ROLE_LABEL[role]}", f"待拍板 {len(risks)} 件"]
    if stats:
        score = stats["health"]["score"]
        metrics.append(M("数据健康分", score, "分", "success" if score >= 80 else "warning" if score >= 60 else "danger"))
        metrics.append(M("缺体积 SKU", stats["health"]["missing_cbm"], "个", "warning" if stats["health"]["missing_cbm"] else "success"))
        metrics.append(M("隔离 SKU", len(stats["health"]["quarantined"]), "个", "warning" if stats["health"]["quarantined"] else "success"))
        badges.append(f"健康分 {score}")
    metrics.extend(
        [
            M("待拍板事项", len(risks), "件", "warning" if risks else "success"),
            M("待锁单审批", len(review), "个"),
            M("锁版中批次", len(frozen), "个"),
            M("可见批次", len(batches), "个"),
        ]
    )

    risk_summary = "；".join(f"#{i + 1} 批次{r['batch_id']} {r['title']}" for i, r in enumerate(risks))
    if role in FACT:
        summary = (
            f"{C.ROLE_LABEL[role]}今日可见 {len(batches)} 个本厂批次，其中 {len(frozen)} 个已冻结（可回填实装）、{len(review)} 个待审批；最近协同事件 {len(events)} 条。"
            "工厂端仅展示本厂批次、返表回填、节点与相关事件，不展示预测、单证、客户原表与资金。"
        )
    elif role in DOC:
        summary = (
            f"{C.ROLE_LABEL[role]}今日可见 {len(batches)} 个所属品类批次，其中 {len(frozen)} 个锁版中、{len(review)} 个待锁单审批；"
            f"待拍板风险 {len(risks)} 件" + (f"：{risk_summary}" if risk_summary else "") + "。"
            "可优先处理算柜、要货单核销、报关反查与产地证缺口。"
        )
    else:
        health_txt = (
            f"数据健康分 {stats['health']['score']} 分（缺体积 {stats['health']['missing_cbm']} 个 SKU、隔离 {len(stats['health']['quarantined'])} 个 SKU）；"
            if stats
            else ""
        )
        summary = (
            f"{health_txt}待拍板事项 {len(risks)} 件" + (f"：{risk_summary}" if risk_summary else "") + f"；待锁单审批批次 {len(review)} 个，锁版中 {len(frozen)} 个。"
        )
        if role == OPS:
            if not batches:
                summary += "当前测试订单已清空（基础主数据、港口规则、预测单底账与产地证台账已就绪）：请直接拖入沃尔玛 Line Level 订单表开始收单，或点击下方下载标准无异常试跑样表。"
            else:
                summary += "建议先做 Revision Log 双源比对与订单异常扫描，再为待审批批次算柜并提交锁单审批。"
        elif role == MINI:
            summary += "请优先拍板下方风险，并对待锁单审批批次执行审批并锁单。"
        else:
            summary += "管理层只读全局与机密摘要，可记录风险拍板，不直接修改生产明细。"

    briefing_actions = (
        [
            OA.sample_orders_download_action(role),
            OA.change_orders_download_action(role),
            OA.silent_diff_download_action(role),
        ]
        if (not batches and role in (OPS, MINI))
        else []
    )
    briefing_card = C.card(
        "briefing",
        "今日晨报 · 待拍板事项",
        summary,
        badges=badges,
        metrics=metrics,
        options=[],
        table_data=C.table(
            [("item", "待拍板事项"), ("batch_id", "批次"), ("po", "PO"), ("options", "可选方案"), ("note", "说明")],
            [
                {
                    "item": f"#{i + 1} {r['title']}",
                    "batch_id": r["batch_id"],
                    "po": r["po"],
                    "options": " / ".join(o["label"] for o in r["options"]),
                    "note": "仅记录拍板，不改生产锁态",
                }
                for i, r in enumerate(risks)
            ],
        ),
        actions=briefing_actions,
    )
    turn.cards.append(briefing_card)
    for i, r in enumerate(risks):
        turn.cards.append(_risk_card(turn, r, i))
    turn.assistant = summary
    if risks:
        turn.ctx["last_risk_id"] = risks[0]["risk_id"]


def _h_risk(turn: Turn, ent: dict, text: str) -> None:
    role = turn.role
    turn.tag = C.TAG_BOTH
    risks = turn.tool("forecast_risk.risks", "待拍板风险", lambda db: forecast_risk.risks(db, role))
    if not risks:
        turn.cards.append(
            C.card(
                "receipt",
                "当前没有待拍板风险",
                "没有未处理的甩柜、延期或冲突类风险事项。可以查看全链路控制塔或飞书动态了解批次进度。",
                badges=["待拍板 0 件"],
                actions=[A("tower-all", "查看全链路控制塔", "secondary", "tower", {}, role=role) if False else A("risk-mail", "拉取邮箱最新 Revision Log", "secondary", "mail", {}, allowed=C.ALLOW_MAIL, role=role, canonical=OPS)],
            )
        )
        turn.assistant = "当前没有待拍板的风险事项。"
        turn.suggested = C.suggested_for(role)[:4]
        return
    low = text.lower()
    mkeys = [k for k in ("甩柜", "延期", "新品", "revlog", "冲突", "舱位", "拆柜") if k in low]
    po = ent.get("po")
    bid = ent.get("batch_id")
    matched = [
        r
        for r in risks
        if (po and r["po"] == po) or (bid and r["batch_id"] == bid) or any(k in r["title"].lower() for k in mkeys)
    ]
    if not matched:
        matched = risks
    matched = matched[:3]

    decision_words = ("拍板", "就按", "就选", "采用", "决定", "选第", "按第", "就定", "选")
    choice = None
    if len(matched) == 1:
        r = matched[0]
        for j, o in enumerate(r["options"]):
            if o["label"] in text:
                choice = j
                break
        if choice is None and ent.get("option_index") is not None and ent["option_index"] < len(r["options"]) and any(w in text for w in decision_words) and ("拍板" in text or "决定" in text):
            choice = ent["option_index"]
    if choice is not None and any(w in text for w in decision_words):
        _do_decide(turn, {"risk_id": matched[0]["risk_id"], "option_id": str(choice)})
        return

    for i, r in enumerate(matched):
        turn.cards.append(_risk_card(turn, r, i))
    turn.ctx["batch_id"] = matched[0]["batch_id"]
    turn.ctx["last_risk_id"] = matched[0]["risk_id"]
    names = "；".join(f"{r['title']}（批次 {r['batch_id']}）" for r in matched)
    first = matched[0]
    turn.assistant = (
        f"找到 {len(matched)} 件待拍板风险：{names}。请在卡片中选择方案后由锁单审批人/管理层点击「拍板所选方案」"
        f"（也可以直接说「就按{first['options'][-1]['label']}拍板」）。拍板仅记录选择，不改变生产锁态；"
        "也可点击「按所选方案试算柜」立即做拆柜重算。"
    )
    turn.suggested = [
        f"就按{first['options'][-1]['label']}拍板",
        f"帮我算一下 {first['batch_id']} 的柜子",
        "看看飞书最近推送记录",
    ]


def _do_decide(turn: Turn, payload: dict) -> None:
    role = turn.role
    risk_id = _req_int(payload, "risk_id")
    risks = turn.tool("forecast_risk.risks", "读取待拍板风险", lambda db: forecast_risk.risks(db, role))
    r = next((x for x in risks if x["risk_id"] == risk_id), None)
    if r is None:
        raise HTTPException(409, "风险已处理或选项无效")
    choice = _choice_index(payload.get("option_id"), r["options"])
    if choice is None:
        c = _int_or_none(payload.get("choice"))
        if c is not None and 0 <= c < len(r["options"]):
            choice = c
    if choice is None:
        raise HTTPException(422, "风险选项无效，请重新选择")
    res = turn.tool("forecast_risk.decide", "风险拍板", lambda db: forecast_risk.decide(db, role, risk_id, choice))
    _decide_reply(turn, r, res, choice)


def _decide_reply(turn: Turn, r: dict, res: dict, choice: int) -> None:
    role = turn.role
    decision = res["decision"]
    bid = r["batch_id"]
    has_fee = "port_fee" in decision
    delay = decision.get("delay_days", 0)
    fee_txt = f"、额外费用 ¥{decision['port_fee']:,}" if has_fee and decision.get("port_fee") else ""
    summary = (
        f"已记录风险「{r['title']}」的拍板选择：{decision['label']}（延迟 {delay} 天{fee_txt}）。"
        "本次仅记录拍板，生产锁态与生产数量不变，也未自动改动订单；后续可按该情景拆柜重算并由锁单审批人审批锁单。"
    )
    rows = []
    for j, o in enumerate(r["options"]):
        row = {"option": o["label"], "delay_days": o["delay_days"], "chosen": j == choice}
        if has_fee:
            row["port_fee"] = o.get("port_fee")
        rows.append(row)
    cols = [("option", "方案"), ("delay_days", "延期天数")]
    if has_fee:
        cols.append(("port_fee", "额外费用(元)"))
    cols.append(("chosen", "是否选中"))
    actions = []
    if role in C.ALLOW_SOLVE:
        actions.append(
            A(
                f"decide-solve-{bid}",
                "按该方案拆柜重算",
                "primary",
                "solve",
                {"batch_id": bid, "risk_id": r["risk_id"], "mode": "refit", "option_id": str(choice)},
                role=role,
            )
        )
    else:
        actions.append(
            A(
                f"decide-solve-{bid}",
                "按该方案拆柜重算",
                "primary",
                "solve",
                {"batch_id": bid, "risk_id": r["risk_id"], "mode": "refit", "option_id": str(choice)},
                allowed=C.ALLOW_SOLVE,
                role=role,
                canonical=OPS,
            )
        )
    card = C.card(
        "receipt",
        f"风险拍板已记录 · 批次 {bid}",
        summary,
        badges=["风险拍板", r["title"], f"选择：{decision['label']}", "仅记录不改生产"],
        metrics=[
            M("风险", r["title"]),
            M("批次", bid),
            M("拍板方案", decision["label"], tone="success"),
            M("延迟天数", delay, "天", "warning" if delay else "success"),
        ]
        + ([M("额外费用", decision.get("port_fee", 0), "元", "warning" if decision.get("port_fee") else "normal")] if has_fee else [])
        + [M("记录角色", C.ROLE_LABEL[role])],
        table_data=C.table(cols, rows),
        actions=actions,
    )
    turn.cards.append(card)
    turn.feishu_event = res.get("feishu_event")
    turn.drawer = C.detail_drawer(card["title"], card.get("table"))
    turn.ctx["batch_id"] = bid
    turn.ctx["last_risk_id"] = r["risk_id"]
    turn.assistant = summary
    turn.tag = C.TAG_BOTH
    turn.suggested = [f"帮我算一下 {bid} 的柜子", f"查看 {bid} 控制塔", "看看飞书最近推送记录"]


# ---------------------------------------------------------------------------
# Inbox: Revision Log mail, exceptions, uploads
# ---------------------------------------------------------------------------
def _h_mail(turn: Turn, payload: dict | None = None) -> None:
    role = turn.role
    rows_in = None
    if payload and isinstance(payload.get("rows"), list):
        rows_in = payload["rows"]
    res = turn.tool("ingestion.revisions", "Revision Log 邮箱抓取", lambda db: ingestion.revisions(db, role, rows_in))
    _revisions_reply(turn, res, simulated=rows_in is None)


def _revisions_reply(turn: Turn, res: dict, simulated: bool = True) -> None:
    rows = res.get("rows", [])
    counts = res.get("counts", {})
    table_rows = []
    for d in rows:
        table_rows.append(
            {
                "po": d.get("po"),
                "sku": d.get("sku"),
                "field": C.FIELD_CN.get(d.get("field"), d.get("field")),
                "value": d.get("value"),
                "confidence": d.get("confidence", "A"),
                "historical_values": ", ".join(d.get("historical_values") or []) or "—",
                "source": "邮箱模拟收件" if d.get("simulated") else "Revision Log 导入",
            }
        )
    tbl = C.table(
        [("po", "PO"), ("sku", "SKU"), ("field", "修订字段"), ("value", "新值"), ("confidence", "置信度"), ("historical_values", "历史值参考"), ("source", "来源")],
        table_rows,
    )
    desc = "；".join(
        f"PO {d.get('po')} / SKU {d.get('sku')} {C.FIELD_CN.get(d.get('field'), d.get('field'))} → {d.get('value')}（置信度 {d.get('confidence', 'A')}）"
        for d in rows[:3]
    ) or "无修订行"
    simulated = simulated or any(d.get("simulated") for d in rows)
    summary = (
        f"已从业务邮箱抓取到 {len(rows)} 条 Revision Log 修订（置信度 A：Revision Log 明确且 PO/SKU 匹配）：{desc}。"
        "修订已写入留痕并参与双源比对；已锁版批次只登记待审差异，不会改动生产数量。"
    )
    card = C.card(
        "diff",
        "Revision Log 邮箱抓取 · 双源比对" if simulated else "Revision Log 修订导入 · 双源比对",
        summary,
        badges=["置信度 A", "模拟邮件收件" if simulated else "上传导入", "双源比对", f"{len(rows)} 条修订"],
        metrics=[
            M("修订条数", len(rows), "条"),
            M("A 级确认", counts.get("A", len(rows)), "条", "success"),
            M("涉及 PO", len({d.get("po") for d in rows}), "个"),
            M("来源", "模拟邮箱" if simulated else "上传"),
        ],
        table_data=tbl,
        actions=[
            A("mail-refresh", "重新抓取邮箱", "secondary", "mail", {}, allowed=C.ALLOW_MAIL, role=turn.role, canonical=OPS),
        ],
    )
    turn.cards.append(card)
    turn.drawer = C.detail_drawer("Revision Log 明细", tbl)
    turn.assistant = summary
    turn.tag = C.TAG_A2
    if rows:
        d = rows[0]
        turn.ctx["last_revision"] = {"po": d.get("po"), "sku": d.get("sku"), "field": d.get("field"), "value": d.get("value")}
    turn.suggested = ["看看最近订单有什么异常和静默跳船期", "今天有什么急事待拍板", "查看全链路控制塔"]


def _h_exceptions(turn: Turn, ent: dict) -> None:
    role = turn.role
    raw_txt = str(ent.get("_text") or "")
    if ent.get("clear_date_scope"):
        turn.ctx.pop("active_date_scope", None)
    elif ent.get("date_scope") or ent.get("po") or ent.get("sku"):
        OA.handle_scoped_exceptions(turn, ent, raw_txt)
        return
    elif turn.ctx.get("active_date_scope") and not any(
        w in raw_txt for w in ("全部", "全局", "所有", "全表", "最近订单")
    ):
        OA.handle_scoped_exceptions(turn, {**ent, "date_scope": turn.ctx["active_date_scope"]}, raw_txt)
        return

    snap_id = _int_or_none(turn.ctx.get("last_snapshot_id"))
    rows = turn.tool("ingestion.exceptions", "订单异常扫描", lambda db: ingestion.exceptions(db, role, snap_id))
    date_meta = turn.safe(
        "po_list.analyze_snapshot_date_scope",
        "下单日分布统计",
        lambda db: OA.pl.analyze_snapshot_date_scope(db, role, snapshot_id=snap_id),
        default=None,
    )
    ld = (date_meta or {}).get("latest_date_summary")
    sev = Counter(r["severity"] for r in rows)
    rule = Counter(r["rule"] for r in rows)
    sev_rank = {"BLOCK": 0, "WARN": 1, "INFO": 2}
    rule_rank = {
        "ORIGIN_MISMATCH": 0,
        "DIM_ANOMALY": 1,
        "SHIP_DATE_JUMP": 2,
        "QTY_SILENT_CHANGE": 3,
        "MASTER_MISSING": 4,
        "NEW_ITEM_REORDER": 5,
        "CHANNEL_MISMATCH": 6,
        "LOADING_UNREGISTERED": 7,
    }
    ordered = sorted(rows, key=lambda r: (sev_rank.get(r["severity"], 9), rule_rank.get(r["rule"], 9), r["po"], r["sku"]))
    top = ordered[:20]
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
            for r in top
        ],
    )
    dim_sku = next((r["sku"] for r in ordered if r["rule"] in ("DIM_ANOMALY", "MASTER_MISSING")), "688933902")
    latest_tip = (
        f"\n💡 **按最新下单日过滤提示**：沃尔玛原表为历史累计全表；本表最新 PO Create 日期为 **{ld['po_create_date']}**（{ld['po_count']} 个 PO / {ld['line_count']} 行 / 异常 **{ld['open_exceptions']}** 条），若只想校验最新单，请直接说「只分析 {ld['po_create_date']} 的 PO 异常」。"
        if ld
        else ""
    )
    summary = (
        f"当前客户全表快照共扫描出 {len(rows)} 条待处理异常：BLOCK {sev.get('BLOCK', 0)} 条、WARN {sev.get('WARN', 0)} 条、INFO {sev.get('INFO', 0)} 条；"
        f"其中静默跳船期（SHIP_DATE_JUMP）{rule.get('SHIP_DATE_JUMP', 0)} 条、数量静默变化（QTY_SILENT_CHANGE）{rule.get('QTY_SILENT_CHANGE', 0)} 条。\n"
        "按《手册》规定，**异常单不会卡住其他正常批次**！你可以直接按下方快捷话术分 3 类一键处理：① 生成买手报错邮件并并行放行算柜；② 一句话修正录错的箱规体积；③ 拉取 Revision Log 比对跳船期。"
        + latest_tip
    )
    eff_snap = (date_meta or {}).get("snapshot_id") or snap_id
    card = C.card(
        "table",
        "订单异常与静默跳船期扫描",
        summary,
        badges=["双源异常扫描", "异常不卡正常批次", f"{len(rows)} 条待处理", f"BLOCK {sev.get('BLOCK', 0)}"],
        metrics=[
            M("异常总数", len(rows), "条"),
            M("BLOCK 阻断", sev.get("BLOCK", 0), "条", "danger" if sev.get("BLOCK") else "normal"),
            M("WARN 警告", sev.get("WARN", 0), "条", "warning" if sev.get("WARN") else "normal"),
            M("INFO 提示", sev.get("INFO", 0), "条"),
            M("静默跳船期", rule.get("SHIP_DATE_JUMP", 0), "条", "warning" if rule.get("SHIP_DATE_JUMP") else "normal"),
            M("数量静默变化", rule.get("QTY_SILENT_CHANGE", 0), "条", "warning" if rule.get("QTY_SILENT_CHANGE") else "normal"),
        ],
        table_data=tbl,
        actions=[
            OA.exception_download_action(role, eff_snap),
            A("mail-exc", "拉取邮箱最新 Revision Log", "secondary", "mail", {}, allowed=C.ALLOW_MAIL, role=role, canonical=OPS),
        ],
    )
    turn.cards.append(card)
    turn.drawer = C.detail_drawer("异常明细（前 20 条）", tbl)
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.suggested = (
        [f"只分析 {ld['po_create_date']} 的 PO 异常"] if ld else []
    ) + [
        "生成买手异常报错邮件并并行放行算柜",
        f"修正 {dim_sku} 箱规 160x27x87",
        "拉一下邮箱最新的 Revision Log",
        "看看所有批次",
    ]


def _detect_kind(content: bytes, filename: str, batch_id=None) -> str:
    raw = content
    if filename.lower().endswith(".csv"):
        conv = OA.csv_bytes_to_xlsx_bytes(content)
        if conv:
            raw = conv
    if OA.parse_factory_return_rows(raw, filename):
        return "factory_return"
    try:
        wb = openpyxl.load_workbook(BytesIO(raw), data_only=True, read_only=True)
        try:
            names = [s.title.lower() for s in wb.worksheets]
            ws = next((s for s in wb.worksheets if "revision log" in s.title.lower()), wb.active)
            if hasattr(ws, "reset_dimensions"):
                ws.reset_dimensions()
            norm = lambda v: re.sub(r"[\W_]", "", str(v).lower())
            aliases = {
                "po": ["po", "ponbr", "ponumber", "采购单号"],
                "sku": ["sku", "itemnumber", "itemnbr", "item"],
                "field": ["field", "revisedfield", "修订字段"],
                "value": ["value", "newvalue", "revisedvalue", "新值"],
            }
            header_found = False
            first_row = None
            for i, row in enumerate(ws.iter_rows(max_row=10, values_only=True)):
                if i == 0:
                    first_row = row
                cols = {k for c in row for k, a in aliases.items() if norm(c) in a}
                if len(cols) == 4:
                    header_found = True
                    break
        finally:
            wb.close()
    except Exception:  # noqa: BLE001
        return "unknown"
    if header_found or any("revision log" in n for n in names):
        return "revision_log"
    if batch_id is not None:
        return "po_list"
    if first_row:
        hdr = [str(x).strip().lower() for x in first_row if x is not None]
        if len(hdr) == 3 and set(hdr) == {"po", "sku", "qty"}:
            return "po_list"
    return "line_level"


def _ingest_423_reply(turn: Turn, detail: dict, att: dict | None = None, note_text: str = "") -> None:
    role = turn.role
    locked = [int(x) for x in (detail.get("locked") or [])]
    diff = detail.get("diff") or []
    counts = detail.get("counts") or {}
    blocked = [d for d in diff if d.get("blocked")]
    locked_primary = locked[0] if locked else None
    locked_lines: dict[tuple, dict] = {}
    if locked:
        def fetch(db):
            out = {}
            for bid in locked:
                b = db.get(Batch, bid)
                if b is not None:
                    for x in b.lines:
                        out[(bid, x["po"], x["sku"])] = x
            return out

        locked_lines = turn.safe("batch_lock.locked_lines", "锁版生产数", fetch, default={}) or {}

    diff_tbl = _diff_table(blocked if blocked else diff, limit=40)
    summary = (
        f"新 Line Level 快照 #{detail.get('snapshot_id')}（{detail.get('lines')} 行 / {detail.get('pos')} 个 PO）已入库为客户事实，"
        f"但与已锁版批次 {', '.join(str(x) for x in locked)} 的生产承诺存在 {len(blocked)} 条冲突差异，已被 423 锁版保护拦截："
        "生产数量保持锁定值不变，差异已登记到待审队列（Review），系统不会重试覆盖。"
        "如需按客户新事实变更，请先发起解锁变更单（附 RevLog 或 D7 编号），由锁单审批人授权解锁后再修改并重新锁单。"
    )
    actions = []
    if locked_primary is not None:
        actions.append(
            A(
                f"request-unlock-{locked_primary}",
                "发起解锁变更单",
                "primary",
                "request",
                {"batch_id": locked_primary, "evidence": ""},
                allowed=C.ALLOW_REQUEST,
                role=role,
                canonical=OPS,
            )
        )
    card = C.error_card(
        "锁版保护：已保留客户事实，生产锁版未变更",
        summary,
        badges=["423 锁版拦截", "已保留客户事实", "生产锁版未变更", "禁止重试覆盖"],
        metrics=[
            M("新快照", f"#{detail.get('snapshot_id')}"),
            M("快照行数", detail.get("lines"), "行"),
            M("PO 数", detail.get("pos"), "个"),
            M("A 级确认", counts.get("A", 0), "条", "success"),
            M("B 级待同步", counts.get("B", 0), "条", "warning"),
            M("C 级冲突", counts.get("C", 0), "条", "danger"),
            M("被拦截差异", len(blocked), "条", "danger"),
            M("锁版批次", ", ".join(str(x) for x in locked) or "—", tone="warning"),
        ],
        table_data=diff_tbl,
        actions=actions,
    )
    turn.cards.append(card)

    # Customer new facts vs locked production quantities (side by side).
    if blocked:
        rows = []
        for d in blocked[:40]:
            ln = locked_lines.get((d.get("_batch_id"), d.get("po"), d.get("sku"))) if d.get("_batch_id") else None
            if ln is None:
                for (bid, po, sku), x in locked_lines.items():
                    if po == d.get("po") and sku == d.get("sku"):
                        ln = x
                        break
            rows.append(
                {
                    "po": d.get("po"),
                    "sku": d.get("sku"),
                    "field": C.FIELD_CN.get(d.get("field"), d.get("field")),
                    "customer_new": d.get("new"),
                    "locked_qty": (ln or {}).get("qty"),
                    "locked_batch": next((bid for (bid, po, sku) in locked_lines if po == d.get("po") and sku == d.get("sku")), locked_primary),
                    "before": d.get("old"),
                }
            )
        turn.cards.append(
            C.card(
                "table",
                "客户新事实 vs 工厂承诺（生产锁版未变更）",
                f"以下 {len(blocked)} 条差异中，客户新事实已记录到新快照，但工厂承诺/生产锁版数量保持不变，待锁单审批人授权解锁后再人工确认变更。",
                badges=["对照表", "客户事实已保留", "生产数未变更"],
                table_data=C.table(
                    [("po", "PO"), ("sku", "SKU"), ("field", "字段"), ("customer_new", "客户新值"), ("locked_qty", "锁版生产数"), ("before", "原客户值"), ("locked_batch", "锁版批次")],
                    rows,
                ),
                actions=[],
            )
        )
    snap_423 = _int_or_none(detail.get("snapshot_id"))
    upload_d_scope = NL.extract_date_scope(note_text)
    if upload_d_scope:
        turn.ctx["active_date_scope"] = upload_d_scope
        d_info = turn.safe(
            "po_list.analyze_snapshot_date_scope",
            "按指定下单日期专项校验",
            lambda db: OA.pl.analyze_snapshot_date_scope(db, turn.role, snapshot_id=snap_423, date_scope=upload_d_scope),
            default=None,
        )
        if d_info:
            sc_card, sc_sum, _sc_tbl, sc_sugg = OA.build_scoped_exception_card(turn.role, snap_423, d_info)
            turn.cards.append(sc_card)
            summary = sc_sum + "\n\n（背景存档说明：" + summary + "）"
    else:
        exc = detail.get("exceptions") or []
        if exc:
            turn.cards.append(
                C.card(
                    "table",
                    f"新快照异常扫描（{len(exc)} 条，展示前 10 条）",
                    "新 Line Level 快照自身携带的异常提示；已被 Revision Log 确认或仅是 B 级滞后的静默告警不再重复提示。",
                    badges=["新快照异常"],
                    table_data=C.table(
                        [("po", "PO"), ("sku", "SKU"), ("rule", "规则"), ("severity", "级别"), ("message", "说明"), ("suggestion", "建议")],
                        [{"po": e["po"], "sku": e["sku"], "rule": e["rule"], "severity": e["severity"], "message": e["message"], "suggestion": e["suggestion"]} for e in exc[:10]],
                    ),
                    actions=[],
                )
            )

    turn.drawer = C.detail_drawer("锁版拦截差异明细", diff_tbl)
    turn.assistant = summary
    turn.tag = C.TAG_A2
    if locked_primary is not None:
        turn.ctx["batch_id"] = locked_primary
        turn.ctx["last_conflict"] = {"locked": locked, "snapshot_id": detail.get("snapshot_id")}
        turn.feishu_event = turn.latest_event(locked_primary, ("blocked",))
        turn.suggested = [
            f"把 {locked_primary} 申请解锁，依据 RevLog:20261211-01",
            f"查看 {locked_primary} 控制塔",
            "看看飞书最近推送记录",
        ]


def _line_level_reply(turn: Turn, res: dict, att: dict | None = None, note_text: str = "") -> None:
    diff = res.get("diff") or []
    counts = res.get("counts") or {}
    order = {"A": 0, "B": 1, "C": 2}
    ordered = sorted(diff, key=lambda d: (order.get(d.get("confidence"), 9), d.get("po") or "", d.get("sku") or ""))
    tbl = _diff_table(ordered, limit=30)
    snap_new = _int_or_none(res.get("snapshot_id"))
    upload_d_scope = NL.extract_date_scope(note_text)
    d_info = turn.safe(
        "po_list.analyze_snapshot_date_scope",
        "下单日分层与专项异常校验",
        lambda db: OA.pl.analyze_snapshot_date_scope(
            db, turn.role, snapshot_id=snap_new, date_scope=upload_d_scope
        ),
        default=None,
    )
    ld = (d_info or {}).get("latest_date_summary")

    base_summary = (
        f"新 Line Level 快照 #{res.get('snapshot_id')} 已入库（全表累计 {res.get('lines')} 行 / {res.get('pos')} 个 PO），与基线快照完成双源比对："
        f"共 {len(diff)} 条差异，其中 A 级（Revision Log 已确认）{counts.get('A', 0)} 条、B 级（Line Level 领先待同步）{counts.get('B', 0)} 条、"
        f"C 级（两源冲突/未报备，需人工仲裁）{counts.get('C', 0)} 条；无锁版冲突，已锁版批次的生产数量未受影响。"
    )
    if ld and not upload_d_scope:
        base_summary += (
            f"\n📌 **最新下单日自动识别（PO Create = {ld['po_create_date']}）**：新单 **{ld['po_count']} 个 PO / {ld['line_count']} 行 / {ld['qty']} 台**，"
            f"待处理异常 **{ld['open_exceptions']} 条**"
            + ("（新单全部校验通过 ✅）！" if ld["open_exceptions"] == 0 else "。")
            + f"若无需看历史旧单，直接说「只分析 {ld['po_create_date']} 的 PO 异常」即可只聚焦该日新单。"
        )

    metrics = [
        M("快照行数", res.get("lines"), "行"),
        M("PO 数", res.get("pos"), "个"),
        M("A 级确认", counts.get("A", 0), "条", "success"),
        M("B 级待同步", counts.get("B", 0), "条", "warning"),
        M("C 级冲突", counts.get("C", 0), "条", "danger" if counts.get("C") else "normal"),
        M("锁版冲突", 0, "条", "success"),
    ]
    badges = ["Line Level 上传", "双源比对", f"快照 #{res.get('snapshot_id')}", f"C 级 {counts.get('C', 0)}"]
    if ld:
        badges.append(f"最新日 {ld['po_create_date']} 异常 {ld['open_exceptions']} 条")

    card = C.card(
        "diff",
        f"Line Level 新快照 #{res.get('snapshot_id')} · 双源比对完成",
        base_summary,
        badges=badges,
        metrics=metrics,
        table_data=tbl,
        actions=[A("mail-ll", "拉取邮箱最新 Revision Log", "secondary", "mail", {}, allowed=C.ALLOW_MAIL, role=turn.role, canonical=OPS)],
    )
    turn.cards.append(card)
    turn.ctx["last_snapshot_id"] = res.get("snapshot_id")

    if upload_d_scope and d_info:
        turn.ctx["active_date_scope"] = upload_d_scope
        sc_card, sc_sum, sc_tbl, sc_sugg = OA.build_scoped_exception_card(turn.role, snap_new, d_info)
        turn.cards.append(sc_card)
        turn.drawer = C.detail_drawer(f"{d_info['scope_label']} 明细", sc_tbl)
        turn.assistant = sc_sum + f"\n\n（注：为保证跨周对比完整性，全表 {res.get('lines')} 行底账已同步归档至快照 #{res.get('snapshot_id')}，上方校验仅展示你指定的 {d_info['scope_label']}。）"
        turn.tag = C.TAG_A2
        turn.suggested = sc_sugg
        return

    turn.ctx.pop("active_date_scope", None)
    exc = res.get("exceptions") or []
    if exc:
        exc_sub = (
            f"注意：沃尔玛 Line Level 为全历史累计导出表（全表共 {len(exc)} 条历史累计提示"
            + (
                f"，其中**最新下单日 {ld['po_create_date']} 的 {ld['po_count']} 个新 PO 为 {ld['open_exceptions']} 条异常**"
                if ld
                else ""
            )
            + "）。若只需核对某天新下的 PO，直接说「只分析 12月23日 的 PO 异常」即可过滤掉全部历史旧单！"
        )
        turn.cards.append(
            C.card(
                "table",
                f"全表历史累计异常扫描（共 {len(exc)} 条，展示前 10 条）",
                exc_sub,
                badges=["全表累计扫描", "可按PO Create日期过滤", "异常不卡正常批次"],
                table_data=C.table(
                    [("po", "PO"), ("sku", "SKU"), ("rule", "规则"), ("severity", "级别"), ("message", "说明"), ("suggestion", "建议")],
                    [{"po": e["po"], "sku": e["sku"], "rule": e["rule"], "severity": e["severity"], "message": e["message"], "suggestion": e["suggestion"]} for e in exc[:10]],
                ),
                actions=[OA.exception_download_action(turn.role, snap_new)],
            )
        )
    turn.drawer = C.detail_drawer("Line Level 差异明细", tbl)
    turn.assistant = base_summary
    turn.tag = C.TAG_A2
    turn.suggested = (
        [f"只分析 {ld['po_create_date']} 的 PO 异常"] if ld else []
    ) + [
        "怎么处理这些异常",
        "生成买手异常报错邮件并并行放行算柜",
        "看看所有批次",
    ]


def run_attachment(turn: Turn, att: dict, text: str) -> None:
    role = turn.role
    turn.message = text or ""
    content: bytes = att.get("content") or b""
    filename = att.get("filename") or "upload.xlsx"
    attachment_id = att["attachment_id"]
    turn.attachment_id = attachment_id
    all_ids = turn.all_batch_ids()
    explicit, missing = NL.extract_batches(text or "", all_ids)
    hint = att.get("batch_id_hint")
    batch_id = _int_or_none(hint) or (explicit[0] if explicit else None) or (missing[0] if missing else None)
    if batch_id is None:
        batch_id = (att.get("summary") or {}).get("batch_id") or turn.ctx.get("batch_id")
    if not content:
        raise HTTPException(422, "上传文件为空")
    if filename.lower().endswith(".csv"):
        conv = OA.csv_bytes_to_xlsx_bytes(content)
        if conv:
            content = conv

    ret_rows = OA.parse_factory_return_rows(content, filename)
    if ret_rows and hint is None:
        try:
            if OA.handle_factory_return_upload(turn, ret_rows, filename, batch_id):
                store.set_attachment_summary(attachment_id, role, kind="factory_return", status="processed", summary={"rows": len(ret_rows), "batch_id": turn.ctx.get("batch_id")})
                return
        except HTTPException as e:
            _explain_error(turn, e, intent="feedback" if role in FACT else "edit")
            return

    kind = att.get("kind") if att.get("kind") not in (None, "", "unknown", "stored") else None
    if hint is not None:
        kind = "po_list"
    if kind is None:
        kind = _detect_kind(content, filename, batch_id if ("po" in (text or "").lower() or "po list" in (text or "").lower() or hint is not None) else None)
        store.set_attachment_summary(attachment_id, role, kind=kind)

    if kind == "factory_return" and ret_rows:
        try:
            if OA.handle_factory_return_upload(turn, ret_rows, filename, batch_id):
                store.set_attachment_summary(attachment_id, role, kind="factory_return", status="processed", summary={"rows": len(ret_rows), "batch_id": turn.ctx.get("batch_id")})
                return
        except HTTPException as e:
            _explain_error(turn, e, intent="feedback" if role in FACT else "edit")
            return

    if kind == "po_list":
        if batch_id is None:
            turn.ctx["pending_po_list_att"] = attachment_id
            summary = (
                f"已识别「{filename}」为 PO List（列：po / sku / qty），请确认要核销的目标批次号："
                "直接对我说一句「帮 260 核销刚才这张表」（或「帮我 260 核销要货单」）即可完成核销。"
            )
            turn.cards.append(
                C.error_card(
                    "PO List 需要指定批次",
                    summary,
                    badges=["PO List", "缺少批次", "对话回复批次号即可"],
                    metrics=[M("文件", filename), M("大小", att.get("size", len(content)), "字节")],
                    actions=[],
                )
            )
            turn.assistant = summary
            turn.tag = C.TAG_A2
            turn.suggested = ["帮 260 核销刚才这张表", "帮我 260 核销要货单", "查一下印尼产地证核销和缺口"]
            return
        try:
            res = turn.tool("writeoff.upload_list", "PO List 拆柜重核销", lambda db: writeoff.upload_list(db, role, batch_id, content))
        except HTTPException as e:
            _explain_error(turn, e, intent="allocate")
            return
        turn.ctx.pop("pending_po_list_att", None)
        store.set_attachment_summary(attachment_id, role, kind="po_list", status="processed", summary={"batch_id": batch_id, "run": res.get("run"), "physical": res.get("physical"), "gap": res.get("gap")})
        _writeoff_reply(turn, batch_id, res, source=f"PO List 上传（{filename}）")
        return

    # Revision Log / Line Level → ingestion.ingest handles both.
    try:
        res = turn.tool("ingestion.ingest", "上传解析与双源比对", lambda db: ingestion.ingest(db, role, content, filename))
    except HTTPException as e:
        if e.status_code == 423 and isinstance(e.detail, dict):
            detail = e.detail
            store.set_attachment_summary(attachment_id, role, kind=detail.get("kind", "line_level"), status="blocked_423", summary={"snapshot_id": detail.get("snapshot_id"), "locked": detail.get("locked"), "counts": detail.get("counts")})
            _ingest_423_reply(turn, detail, att, note_text=text or "")
            return
        # Fall back: maybe it is a PO List uploaded without a batch hint.
        if e.status_code == 422 and batch_id is not None and _detect_kind(content, filename, None) == "po_list":
                try:
                    res2 = turn.tool("writeoff.upload_list", "PO List 拆柜重核销", lambda db: writeoff.upload_list(db, role, batch_id, content))
                    store.set_attachment_summary(attachment_id, role, kind="po_list", status="processed", summary={"batch_id": batch_id, "run": res2.get("run")})
                    _writeoff_reply(turn, batch_id, res2, source=f"PO List 上传（{filename}）")
                    return
                except HTTPException as e2:
                    _explain_error(turn, e2, intent="allocate")
                    return
        _explain_error(turn, e, intent="revisions_mail" if "Revision" in str(e.detail) else None)
        return
    if res.get("kind") == "revision_log":
        store.set_attachment_summary(attachment_id, role, kind="revision_log", status="processed", summary={"counts": res.get("counts"), "rows": len(res.get("rows", []))})
        _revisions_reply(turn, res, simulated=False)
        return
    store.set_attachment_summary(attachment_id, role, kind="line_level", status="processed", summary={"snapshot_id": res.get("snapshot_id"), "counts": res.get("counts")})
    _line_level_reply(turn, res, att, note_text=text or "")


# ---------------------------------------------------------------------------
# Solve / packing
# ---------------------------------------------------------------------------
def _pick_recommended(options: list[dict]) -> int:
    pareto = [i for i, o in enumerate(options) if o.get("pareto")]
    pool = pareto or list(range(len(options)))
    pool.sort(
        key=lambda i: (
            options[i]["unit_count"],
            round(options[i]["avg_qty_dev_pct"], 1),
            -options[i]["avg_fill_rate"],
            0 if options[i].get("strategy") == "balanced" else 1,
        )
    )
    return pool[0] if pool else 0


def _run_solve(turn: Turn, batch_id: int, *, mode: str = "new_order", inventory=None, delay_days: int = 0, port_fee: float = 0.0) -> None:
    role = turn.role
    res = turn.tool(
        "solver.solve",
        "分品类智能算柜",
        lambda db: solver.solve(db, role, batch_id, mode=mode, inventory=inventory, delay_days=delay_days, port_fee=port_fee),
    )
    _packing_reply(turn, res, {"delay_days": delay_days, "port_fee": port_fee})


def _packing_reply(turn: Turn, res: dict, params: dict) -> None:
    role = turn.role
    bid = res["batch_id"]
    options = res["options"]
    b = turn.batch_summary(bid) or {}
    ver = res["version"]
    rec_idx = _pick_recommended(options)
    rec = options[rec_idx]
    st = b.get("status")
    show_capital = any("capital_wan_days" in o for o in options)

    option_cards = []
    table_rows = []
    for i, o in enumerate(options):
        full_label = f"方案 {chr(65 + i)} · {o.get('label', o['strategy'])}"
        ms = [
            M("柜数", o["unit_count"], "柜"),
            C.pct_metric("满载率", o["avg_fill_rate"], "success" if o["avg_fill_rate"] >= 0.95 else "normal"),
            M("数量偏差", round(o["avg_qty_dev_pct"], 2), "%", "success" if o["avg_qty_dev_pct"] <= 2 else "warning"),
            M("计划件数", o["total_qty_plan"], "件"),
            M("原数量", o["total_qty_orig"], "件"),
        ]
        parts = [
            f"{o['unit_count']} 柜",
            f"满载率 {C.pct(o['avg_fill_rate'])}%",
            f"偏差 {round(o['avg_qty_dev_pct'], 2)}%",
            f"计划 {o['total_qty_plan']} 件",
        ]
        if o.get("delay_days"):
            ms.append(M("延期", o["delay_days"], "天", "warning"))
            parts.append(f"延期 {o['delay_days']} 天至 {o['delayed_ship_date']}")
        if o.get("port_fee"):
            ms.append(M("额外港口费", o["port_fee"], "元", "warning"))
            parts.append(f"额外港口费 ¥{o['port_fee']:,}")
        if "capital_wan_days" in o:
            ms.append(M("资金占用", o.get("capital_wan_days") or 0, "万元·天", "warning" if o.get("capital_wan_days") else "normal"))
            parts.append(f"资金延占用 {o.get('capital_wan_days')} 万元·天")
        if o.get("pareto"):
            parts.append("帕累托")
        option_cards.append(C.option(o["strategy"], full_label, " · ".join(parts), ms, recommended=(i == rec_idx)))
        row = {
            "option": full_label,
            "strategy": o["strategy"],
            "units": o["unit_count"],
            "fill": C.pct(o["avg_fill_rate"]),
            "dev": round(o["avg_qty_dev_pct"], 2),
            "qty_plan": o["total_qty_plan"],
            "qty_orig": o["total_qty_orig"],
            "delay": o.get("delay_days", 0),
            "ship": o.get("delayed_ship_date"),
            "port_fee": o.get("port_fee", 0),
            "pareto": bool(o.get("pareto")),
            "recommended": i == rec_idx,
        }
        if show_capital:
            row["capital"] = o.get("capital_wan_days")
        table_rows.append(row)
    cols = [
        ("option", "方案"),
        ("units", "柜数"),
        ("fill", "满载率%"),
        ("dev", "数量偏差%"),
        ("qty_plan", "计划件数"),
        ("qty_orig", "原数量"),
        ("delay", "延期天数"),
        ("ship", "顺延后船期"),
        ("port_fee", "港口费(元)"),
    ]
    if show_capital:
        cols.append(("capital", "资金占用(万元·天)"))
    cols += [("pareto", "帕累托"), ("recommended", "推荐")]

    rec_txt = (
        f"共 {len(options)} 套候选方案，推荐「{rec.get('label')}」：{rec['unit_count']} 柜、满载率 {C.pct(rec['avg_fill_rate'])}%、"
        f"数量偏差 {round(rec['avg_qty_dev_pct'], 2)}%、计划 {rec['total_qty_plan']} 件"
    )
    if rec.get("delay_days"):
        rec_txt += f"、延期 {rec['delay_days']} 天至 {rec['delayed_ship_date']}"
    if rec.get("port_fee"):
        rec_txt += f"、额外港口费 ¥{rec['port_fee']:,}"
    if show_capital and rec.get("capital_wan_days"):
        rec_txt += f"、资金延占用 {rec['capital_wan_days']} 万元·天"
    summary = (
        f"批次 {bid}（{C.factory_cn(b.get('factory'))} · {C.CATEGORY_CN.get(b.get('category'), b.get('category') or '')}）"
        f"{'拆柜重算' if res.get('mode') == 'refit' else '新单算柜'}完成：{rec_txt}。{res.get('approach', '')}。"
        "2D 装箱为体积示意、延误与港口费为情景输入，待工厂确认。"
    )
    metrics = [
        M("推荐方案", rec.get("label")),
        M("柜数", rec["unit_count"], "柜", "success"),
        C.pct_metric("满载率", rec["avg_fill_rate"]),
        M("数量偏差", round(rec["avg_qty_dev_pct"], 2), "%"),
        M("计划件数", rec["total_qty_plan"], "件"),
        M("原数量", rec["total_qty_orig"], "件"),
        M("版本", f"v{ver}"),
    ]
    if rec.get("delay_days"):
        metrics.append(M("延期天数", rec["delay_days"], "天", "warning"))
    if rec.get("port_fee"):
        metrics.append(M("额外港口费", rec["port_fee"], "元", "warning"))
    if show_capital:
        metrics.append(M("资金延占用", rec.get("capital_wan_days") or 0, "万元·天"))

    def lock_payload(strategy: str) -> dict:
        o = next((x for x in options if x["strategy"] == strategy), rec)
        return {
            "batch_id": bid,
            "plan_id": o["plan_id"],
            "version": ver,
            "option_id": o["strategy"],
            "mode": res.get("mode"),
            "delay_days": params.get("delay_days", 0),
            "port_fee": params.get("port_fee", 0),
        }

    actions: list[dict] = []
    rec_strategy = rec["strategy"]
    if st == "DRAFT":
        actions.append(A(f"lock-{bid}", "审批并锁单", "primary", "lock", lock_payload(rec_strategy), allowed=C.ALLOW_LOCK, role=role, canonical=OPS))
        actions.append(A(f"submit-{bid}", "提交锁单审批", "secondary", "submit", {"batch_id": bid, "version": ver, "plan_id": rec["plan_id"], "option_id": rec_strategy}, allowed=C.ALLOW_PLAN, role=role, canonical=OPS))
        actions.append(A(f"plan-{bid}", "纳入规划", "secondary", "plan", {"batch_id": bid, "version": ver, "option_id": rec_strategy}, allowed=C.ALLOW_PLAN, role=role, canonical=OPS))
    elif st == "PLANNING":
        actions.append(A(f"lock-{bid}", "审批并锁单", "primary", "lock", lock_payload(rec_strategy), allowed=C.ALLOW_LOCK, role=role, canonical=OPS))
        actions.append(A(f"submit-{bid}", "提交锁单审批", "secondary", "submit", {"batch_id": bid, "version": ver, "plan_id": rec["plan_id"], "option_id": rec_strategy}, allowed=C.ALLOW_PLAN, role=role, canonical=OPS))
    elif st == "MINI_REVIEW":
        actions.append(A(f"lock-{bid}", "审批并锁单", "primary", "lock", lock_payload(rec_strategy), allowed=C.ALLOW_LOCK, role=role, canonical=OPS))
        actions.append(A(f"submit-{bid}", "提交锁单审批", "secondary", "submit", {"batch_id": bid, "version": ver, "plan_id": rec["plan_id"], "option_id": rec_strategy}, allowed=C.ALLOW_PLAN, role=role, canonical=OPS))
    elif st in ("LOCKED", "RELOCKED"):
        actions.append(A(f"request-{bid}", "申请解锁变更", "primary", "request", {"batch_id": bid, "evidence": ""}, allowed=C.ALLOW_REQUEST, role=role, canonical=OPS))
    elif st == "CHANGE_REQUESTED":
        actions.append(A(f"unlock-{bid}", "授权解锁", "primary", "unlock", {"batch_id": bid, "version": ver}, allowed=C.ALLOW_LOCK, role=role, canonical=OPS))
    elif st == "UNLOCKED":
        actions.append(A(f"relock-{bid}", "重新锁定", "primary", "relock", lock_payload(rec_strategy), allowed=C.ALLOW_LOCK, role=role, canonical=OPS))
    actions.append(act_export(turn, "return", bid, label="导出返表"))
    if role in C.ALLOW_SOLVE:
        actions.append(act_solve(turn, bid, "refit", delay_days=5, label="延期 5 天拆柜重算"))

    card = C.card(
        "packing",
        f"批次 {bid} · {C.factory_cn(b.get('factory'))}算柜方案（{'拆柜重算' if res.get('mode') == 'refit' else '新单算柜'}）",
        summary,
        badges=[
            "拆柜重算" if res.get("mode") == "refit" else "新单算柜",
            f"工厂 {C.factory_cn(b.get('factory'))}",
            f"候选 {len(options)} 套",
            f"推荐 {rec.get('label')}",
            f"引擎 {rec.get('engine_used', '')}",
        ],
        metrics=metrics,
        options=option_cards,
        table_data=C.table(cols, table_rows),
        actions=actions,
    )
    turn.cards.append(card)
    turn.drawer = C.drawer("packing", {"batch_id": bid, "options": options, "selected_index": rec_idx})
    turn.assistant = (
        f"已为批次 {bid}（{C.factory_cn(b.get('factory'))} · {C.CATEGORY_CN.get(b.get('category'), b.get('category') or '')}）生成 {len(options)} 套排柜方案："
        + "；".join(
            f"方案{chr(65 + i)} {o.get('label')} {o['unit_count']} 柜/满载 {C.pct(o['avg_fill_rate'])}%/偏差 {round(o['avg_qty_dev_pct'], 2)}%/计划 {o['total_qty_plan']} 件"
            for i, o in enumerate(options)
        )
        + f"。推荐「{rec.get('label')}」（{rec['unit_count']} 柜，计划 {rec['total_qty_plan']} 件）。"
        "核对无误后可直接说「按最小改动锁单」或「就按第一个方案锁单」，也可导出返表发工厂确认。"
    )
    turn.tag = C.TAG_A2
    turn.ctx["batch_id"] = bid
    turn.ctx["last_packing"] = {
        "batch_id": bid,
        "version": ver,
        "mode": res.get("mode"),
        "strategies": [o["strategy"] for o in options],
        "plan_ids": {o["strategy"]: o["plan_id"] for o in options},
        "labels": {o["strategy"]: o.get("label") for o in options},
        "recommended": rec_strategy,
        "delay_days": params.get("delay_days", 0),
        "port_fee": params.get("port_fee", 0),
    }
    if role in (OPS, MINI):
        turn.suggested = [f"按最小改动锁单 {bid}", "就按第一个方案锁单", f"导出 {bid} 返表", f"查看 {bid} 控制塔"]
    elif role in C.ALLOW_SOLVE:
        turn.suggested = [f"导出 {bid} 返表", "新品延期 5 天拆柜重算", f"查看 {bid} 控制塔"]
    else:
        turn.suggested = [f"查看 {bid} 控制塔", f"导出 {bid} 返表"]


def _h_solve(turn: Turn, ent: dict, text: str) -> None:
    batch_id = ent.get("batch_id")
    if not batch_id and ent.get("missing_batches"):
        batch_id = ent["missing_batches"][0]
    if not batch_id:
        _no_batch_guidance(turn, "算柜")
        return
    turn.ctx["batch_id"] = batch_id
    low = text.lower()
    inv = ent.get("inventory") or None
    delay = ent.get("delay_days") or 0
    port_fee = ent.get("port_fee") or 0.0
    refit = any(w in low for w in ("拆柜", "重算", "refit", "重排", "重拼"))
    delay_words = ("延期", "延迟", "延误", "顺延", "推后", "延后", "推迟", "新品")
    if inv or (delay and any(w in text for w in delay_words)):
        refit = True
    if refit and not inv and not delay:
        turn.cards.append(
            C.error_card(
                "拆柜重算需要延期天数或可用库存",
                f"批次 {batch_id} 的拆柜重算需要情景参数：延期天数（如「新品延期 5 天拆柜重算」）或可用库存（如「677619099 库存 30 件拆柜重算」）。"
                "也可以先按新单算柜查看当前方案。",
                badges=["缺少重算参数", f"批次 {batch_id}"],
                metrics=[M("批次", batch_id)],
                actions=[act_solve(turn, batch_id, "new_order", label="按新单算柜", style="primary")],
            )
        )
        turn.assistant = "拆柜重算需要延期天数或可用库存。请补充参数，例如「新品延期 5 天拆柜重算」或「677619099 库存 30 件拆柜重算」。"
        turn.suggested = [f"帮我算一下 {batch_id} 的柜子", "新品延期 5 天拆柜重算"]
        return
    if not refit:
        inv, delay, port_fee = None, 0, 0.0
    _run_solve(turn, batch_id, mode="refit" if refit else "new_order", inventory=inv, delay_days=int(delay), port_fee=float(port_fee))


def _do_solve_action(turn: Turn, payload: dict) -> None:
    batch_id = _req_int(payload, "batch_id")
    mode = payload.get("mode") if payload.get("mode") in ("new_order", "refit") else "new_order"
    inv = payload.get("inventory")
    inventory = None
    if isinstance(inv, dict) and inv:
        inventory = {}
        for k, v in inv.items():
            iv = _int_or_none(v)
            if iv is None or iv < 0:
                raise HTTPException(422, "库存数量需为非负整数")
            inventory[str(k)] = iv
    delay_days = _int_or_none(payload.get("delay_days")) or 0
    if not 0 <= delay_days <= 365:
        raise HTTPException(422, "延期天数需在 0–365 之间")
    pf = payload.get("port_fee", 0)
    port_fee = float(pf) if isinstance(pf, (int, float)) and not isinstance(pf, bool) and 0 <= pf <= 1_000_000 else 0.0
    risk_id = _int_or_none(payload.get("risk_id"))
    option_id = payload.get("option_id")
    if risk_id is not None and option_id is not None:
        risks = turn.tool("forecast_risk.risks", "读取风险方案", lambda db: forecast_risk.risks(db, turn.role))
        r = next((x for x in risks if x["risk_id"] == risk_id), None)
        if r is None:
            raise HTTPException(409, "风险已处理或选项无效")
        idx = _choice_index(option_id, r["options"])
        if idx is None:
            raise HTTPException(422, "风险选项无效")
        o = r["options"][idx]
        batch_id = r["batch_id"]
        delay_days = int(o.get("delay_days") or 0)
        port_fee = float(o.get("port_fee") or 0)
        inventory = None
        mode = "refit" if delay_days > 0 else "new_order"
        if mode == "refit" and delay_days == 0:
            mode = "new_order"
    if mode == "new_order":
        inventory, delay_days, port_fee = None, 0, 0.0
    if mode == "refit" and not inventory and not delay_days:
        raise HTTPException(422, "重算需提供库存或延期天数")
    _run_solve(turn, batch_id, mode=mode, inventory=inventory, delay_days=delay_days, port_fee=port_fee)


# ---------------------------------------------------------------------------
# Batch state machine
# ---------------------------------------------------------------------------
def _do_lock(turn: Turn, payload: dict, action: str = "lock") -> None:
    role = turn.role
    batch_id = _req_int(payload, "batch_id")
    version = _int_or_none(payload.get("version"))
    option_id = payload.get("option_id")
    plan_id = _int_or_none(payload.get("plan_id"))

    def resolve(db):
        b = rbac_get(db, role, batch_id)
        if version is not None and b.version != version:
            raise HTTPException(409, "版本已变更")
        chosen = None
        if option_id is not None:
            opt = str(option_id)
            if opt not in STRATEGIES:
                raise HTTPException(422, "未知排柜策略")
            cur_sig = [[int(x["line_id"]), int(x["qty"])] for x in b.lines]
            recent = db.query(Plan).filter_by(batch_id=batch_id).order_by(Plan.id.desc()).limit(60).all()
            seen_mut = False
            for p in recent:
                d = p.data or {}
                if d.get("action") in ("edit", "lock", "relock", "unlock", "cancel_po"):
                    seen_mut = True
                sol = d.get("solution")
                if (
                    sol
                    and sol.get("strategy") == opt
                    and (d.get("version") == b.version or (d.get("lines_sig") == cur_sig and not seen_mut))
                ):
                    chosen = p.id
                    break
            if chosen is None:
                raise HTTPException(409, "排柜方案已失效，请重新算柜")
        elif plan_id is not None:
            p = db.get(Plan, plan_id)
            if not p or p.batch_id != batch_id or not (p.data or {}).get("solution"):
                raise HTTPException(409, "排柜方案已失效")
            chosen = plan_id
        return chosen

    plan_resolved = turn.tool("solver.plan_resolve", "校验排柜方案与版本", resolve)
    label = "审批并锁单" if action == "lock" else "重新锁定"
    res = turn.tool(
        "batch_lock.transition",
        label,
        lambda db: batch_lock.transition(db, role, batch_id, action, version=version, plan_id=plan_resolved),
    )
    _transition_receipt(turn, res, action, plan_id=plan_resolved, strategy=str(option_id) if option_id is not None else None)


def _do_submit(turn: Turn, payload: dict) -> None:
    role = turn.role
    batch_id = _req_int(payload, "batch_id")
    version = _int_or_none(payload.get("version"))
    cur = turn.tool("batch_lock.batches", "批次状态", lambda db: batch_lock.batches(db, role, batch_id))
    if cur["status"] == "MINI_REVIEW":
        _submit_noop_receipt(turn, cur)
        return
    if cur["status"] == "DRAFT":
        turn.tool("batch_lock.transition", "纳入规划", lambda db: batch_lock.transition(db, role, batch_id, "plan", version=version))
        res = turn.tool("batch_lock.transition", "提交锁单审批", lambda db: batch_lock.transition(db, role, batch_id, "submit"))
        _transition_receipt(turn, res, "submit")
        return
    res = turn.tool("batch_lock.transition", "提交锁单审批", lambda db: batch_lock.transition(db, role, batch_id, "submit", version=version))
    _transition_receipt(turn, res, "submit")


def _submit_noop_receipt(turn: Turn, cur: dict) -> None:
    bid = cur["batch_id"]
    summary = (
        f"批次 {bid} 已处于待锁单审批阶段（v{cur['version']}，共 {cur['qty']} 件），无需重复提交。"
        "锁单审批人可直接点击「审批并锁单」；如需改方案请先重新算柜，再按新方案锁单。"
    )
    card = C.card(
        "receipt",
        f"批次 {bid} 已在待锁单审批阶段",
        summary,
        badges=["待锁单审批", "无需重复提交", f"v{cur['version']}"],
        metrics=[M("批次", bid), M("状态", C.status_cn(cur["status"]), tone="warning"), M("版本", f"v{cur['version']}"), M("总件数", cur["qty"], "件")],
        table_data=_lines_table(cur),
        actions=next_actions(turn, cur),
    )
    turn.cards.append(card)
    turn.drawer = C.detail_drawer(card["title"], card.get("table"))
    turn.ctx["batch_id"] = bid
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.suggested = _next_prompts(turn.role, bid)


def _do_transition(turn: Turn, payload: dict, action: str) -> None:
    role = turn.role
    batch_id = _req_int(payload, "batch_id")
    version = _int_or_none(payload.get("version"))
    kwargs: dict = {}
    if action == "request":
        ev = payload.get("evidence")
        kwargs["evidence"] = str(ev).strip() if isinstance(ev, str) else ""
    elif action in ("edit", "feedback"):
        kwargs["quantities"] = _clean_quantities(payload.get("quantities"))
    res = turn.tool(
        "batch_lock.transition",
        ACTION_LABELS.get(action, action),
        lambda db: batch_lock.transition(db, role, batch_id, action, version=version, **kwargs),
    )
    _transition_receipt(turn, res, action, **kwargs)


_TRANSITION_TEXT = {
    "plan": ("纳入规划", "已将批次 {bid} 纳入规划（PLANNING，v{ver}，{qty} 件）。下一步可算柜或直接锁单。", "PLANNING"),
    "submit": ("提交锁单审批", "批次 {bid} 已进入待锁单审批（v{ver}，{qty} 件）。确认无误后可直接说「锁单 {bid}」。", "MINI_REVIEW"),
    "lock": ("审批并锁单", "批次 {bid} 已确认锁单（LOCKED，v{ver}，{qty} 件）。生产数量已锁定：后续客户变更只登记差异，不会覆盖生产数。", "LOCKED"),
    "relock": ("重新锁定", "批次 {bid} 已重新锁定（RELOCKED，v{ver}，{qty} 件）。生产数量以本次锁定为准。", "RELOCKED"),
    "request": ("变更申请", "批次 {bid} 已登记变更解锁申请（CHANGE_REQUESTED，v{ver}，依据 {evidence}）。核验无误后可授权解锁；申请期间生产数量仍保持锁定。", "CHANGE_REQUESTED"),
    "unlock": ("授权解锁", "批次 {bid} 已授权解锁（UNLOCKED，v{ver}）。现在可调整数量（edit），改完请重新锁单（relock）。", "UNLOCKED"),
    "edit": ("数量调整", "批次 {bid} 生产数量已调整（{qty} 件，v{ver}），已写入变更留痕。", ""),
    "feedback": ("工厂实装回填", "工厂实装数量已回填登记（v{ver}）。回填仅用于实装对照，不改变生产锁版数量。", ""),
}


def _transition_receipt(turn: Turn, res: dict, action: str, *, evidence: str = "", quantities: dict | None = None, plan_id: int | None = None, strategy: str | None = None) -> None:
    bid = res["batch_id"]
    ver = res["version"]
    full = turn.fresh_batch(bid) or res
    title_txt, msg_tpl, _ = _TRANSITION_TEXT[action]
    evidence = evidence or res.get("evidence") or ""
    msg = msg_tpl.format(bid=bid, ver=ver, qty=res.get("qty"), evidence=evidence)
    if plan_id is not None and action in ("lock", "relock"):
        msg += f" 采用排柜方案 #{plan_id}" + (f"（策略 {strategy}）" if strategy else "") + " 的数量。"
    if action == "edit" and quantities:
        msg += " 调整行：" + "，".join(f"行 {k}→{v}" for k, v in list(quantities.items())[:6]) + "。"
    if action == "feedback" and quantities:
        msg += " 回填行：" + "，".join(f"行 {k}={v}" for k, v in list(quantities.items())[:6]) + "。"
    card = C.card(
        "receipt",
        f"{title_txt} · 批次 {bid}",
        msg,
        badges=[C.status_cn(res.get("status")), f"v{ver}", title_txt],
        metrics=[
            M("批次", bid),
            M("状态", C.status_cn(res.get("status")), tone="success" if res.get("status") in ("LOCKED", "RELOCKED") else "warning"),
            M("版本", f"v{ver}"),
            M("总件数", res.get("qty"), "件"),
            M("工厂", C.factory_cn(res.get("factory"))),
        ]
        + ([M("依据", evidence)] if evidence else [])
        + ([M("排柜方案", f"#{plan_id}")] if plan_id is not None else []),
        table_data=_lines_table(full),
        actions=next_actions(turn, full),
    )
    turn.cards.append(card)
    turn.feishu_event = res.get("feishu_event")
    turn.drawer = C.detail_drawer(card["title"], card.get("table"))
    turn.ctx["batch_id"] = bid
    if action in ("lock", "relock", "unlock", "edit", "request", "plan", "submit"):
        turn.ctx.pop("last_packing", None)
    turn.assistant = msg
    turn.tag = C.TAG_A2
    turn.suggested = _next_prompts(turn.role, bid)


def _request_needs_evidence(turn: Turn, batch_id: int) -> None:
    summary = (
        f"申请解锁变更需要提供依据编号（D7 编号或 RevLog 编号），例如：「把 {batch_id} 申请解锁，依据 RevLog:20261211-01」。"
        "依据会写入变更单留痕，由锁单审批人授权解锁后再生效。"
    )
    card = C.error_card(
        "申请解锁需要变更依据",
        summary,
        badges=["缺少变更依据", f"批次 {batch_id}"],
        metrics=[M("批次", batch_id), M("所需依据", "D7-编号 或 RevLog:编号")],
        actions=[],
    )
    turn.cards.append(card)
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.ctx["batch_id"] = batch_id
    turn.suggested = [f"把 {batch_id} 申请解锁，依据 RevLog:20261211-01", f"查看 {batch_id} 控制塔"]


def _edit_guidance(turn: Turn, batch_id: int) -> None:
    b = turn.fresh_batch(batch_id)
    if not b:
        raise HTTPException(404, "批次不可见")
    q = {str(x["line_id"]): x["qty"] for x in b.get("lines", [])}
    summary = (
        f"请指明要调整的行号和新数量，例如「把 {batch_id} 行 {next(iter(q), '1055')} 改成 84」。"
        "也可以点击下方按钮按当前数量保存（仅草稿、规划中或已解锁可改；锁版批次会被 423 拦截并登记差异）。"
    )
    card = C.card(
        "batch",
        f"调整批次 {batch_id} 数量 · 当前{C.status_cn(b['status'])}",
        summary,
        badges=[C.status_cn(b["status"]), f"v{b['version']}", "数量调整"],
        metrics=[M("批次", batch_id), M("状态", C.status_cn(b["status"]), tone="warning"), M("版本", f"v{b['version']}"), M("总件数", b["qty"], "件")],
        table_data=_lines_table(b),
        actions=[
            A(
                f"edit-{batch_id}",
                "按当前数量保存调整",
                "primary",
                "edit",
                {"batch_id": batch_id, "version": b["version"], "quantities": q},
                allowed=C.ALLOW_PLAN,
                role=turn.role,
                canonical=OPS,
            )
        ],
    )
    turn.cards.append(card)
    turn.drawer = C.detail_drawer(card["title"], card.get("table"))
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.ctx["batch_id"] = batch_id
    turn.suggested = [f"锁单 {batch_id}", f"查看 {batch_id} 控制塔"]


def _feedback_guidance(turn: Turn, batch_id: int) -> None:
    b = turn.fresh_batch(batch_id)
    if not b:
        raise HTTPException(404, "批次不可见")
    st = b["status"]
    if st not in FROZEN:
        summary = (
            f"批次 {batch_id} 当前为「{C.status_cn(st)}」，尚未冻结。工厂实装回填仅针对已锁版批次（LOCKED / CHANGE_REQUESTED / RELOCKED），"
            "用于登记实装对照数量，不会改动生产数。"
        )
        card = C.error_card(
            "仅已冻结批次可回填实装",
            summary,
            badges=["不可回填", C.status_cn(st), f"批次 {batch_id}"],
            metrics=[M("批次", batch_id), M("当前状态", C.status_cn(st), tone="warning"), M("版本", f"v{b['version']}")],
            actions=[],
        )
        turn.cards.append(card)
        turn.assistant = summary
        turn.ctx["batch_id"] = batch_id
        turn.suggested = [f"查看 {batch_id} 控制塔", f"查看 {batch_id} 批次明细"]
        return
    q = {str(x["line_id"]): x["qty"] for x in b.get("lines", [])}
    summary = (
        f"请填写各行实装数量，例如「回填 {batch_id} 实装：行 {next(iter(q), '1055')} 实装 84」。"
        "默认按钮按当前计划数量确认回填（仅登记实装对照，不改变生产锁版数量）。"
    )
    card = C.card(
        "batch",
        f"工厂实装回填 · 批次 {batch_id}",
        summary,
        badges=[C.status_cn(st), f"v{b['version']}", "工厂实装回填"],
        metrics=[M("批次", batch_id), M("状态", C.status_cn(st)), M("版本", f"v{b['version']}"), M("总件数", b["qty"], "件")],
        table_data=_lines_table(b),
        actions=[
            A(
                f"feedback-{batch_id}",
                "按计划数量确认回填",
                "primary",
                "feedback",
                {"batch_id": batch_id, "quantities": q},
                allowed=FACT,
                role=turn.role,
                canonical="factory_yc",
            )
        ],
    )
    turn.cards.append(card)
    turn.drawer = C.detail_drawer(card["title"], card.get("table"))
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.ctx["batch_id"] = batch_id
    turn.suggested = [f"回填 {batch_id} 实装数量", f"导出 {batch_id} 返表", "看看飞书协同动态"]


# ---------------------------------------------------------------------------
# Inspection (一录联三表)
# ---------------------------------------------------------------------------
def _h_inspect(turn: Turn, ent: dict) -> None:
    batch_id = ent.get("batch_id") or (ent.get("missing_batches") or [None])[0]
    if not batch_id:
        _no_batch_guidance(turn, "验货登记")
        return
    turn.ctx["batch_id"] = batch_id
    result = ent.get("result")
    if not result:
        summary = f"登记批次 {batch_id} 的验货需要明确结果：通过（PASS）、不通过（FAIL）或复检（RECHECK）。可点击下方按钮直接登记。"
        card = C.error_card(
            "请说明验货结果",
            summary,
            badges=[f"批次 {batch_id}", "缺少验货结果"],
            metrics=[M("批次", batch_id)],
            actions=[
                A(f"inspect-pass-{batch_id}", "登记验货通过", "primary", "inspect", {"batch_id": batch_id, "result": "PASS"}, requires_role=OPS),
                A(f"inspect-recheck-{batch_id}", "登记验货复检", "secondary", "inspect", {"batch_id": batch_id, "result": "RECHECK"}, requires_role=OPS),
                A(f"inspect-fail-{batch_id}", "登记验货不通过", "danger", "inspect", {"batch_id": batch_id, "result": "FAIL"}, requires_role=OPS),
            ],
        )
        turn.cards.append(card)
        turn.assistant = summary
        turn.tag = C.TAG_A2
        turn.suggested = [f"登记 {batch_id} 批次验货通过", f"登记 {batch_id} 批次验货复检"]
        return
    _do_inspect(turn, {"batch_id": batch_id, "result": result})


def _do_inspect(turn: Turn, payload: dict) -> None:
    role = turn.role
    batch_id = _req_int(payload, "batch_id")
    result = _norm_result(payload.get("result"))
    report = payload.get("report") if isinstance(payload.get("report"), str) else ""
    res = turn.tool(
        "inspection.inspect_batch",
        "验货登记 · 一录联三表",
        lambda db: inspection.inspect_batch(db, role, batch_id, result, report[:500]),
    )
    events = turn.safe("inspection.events", "飞书通知事件", lambda db: inspection.events(db, role), default=[]) or []
    ev = next((e for e in events if e.get("action") == "inspection" and e.get("batch_id") == batch_id and e.get("inspection_id") == res["inspection_id"]), None)
    if ev is None:
        ev = turn.latest_event(batch_id, ("inspection",))
    b = turn.batch_summary(batch_id) or {}
    rows = [
        {"link": "验货台账", "doc": f"inspection #{res['inspection_id']}", "value": f"{result}（{C.RESULT_CN.get(result, result)}）", "status": "已写入"},
        {"link": "生产状态投影", "doc": f"batch {batch_id}", "value": f"验货状态 → {res['production_status']}", "status": "已同步"},
        {"link": "账单草稿", "doc": f"bill #{res['bill_id']}", "value": f"{res['billing']} · 收款方 {b.get('factory') or '—'}", "status": "草稿"},
        {"link": "飞书通知", "doc": f"event #{ev.get('id') if ev else '—'}", "value": f"action=inspection · result={result}", "status": "已生成"},
    ]
    tbl = C.table([("link", "联动表"), ("doc", "单据/对象"), ("value", "结果"), ("status", "状态")], rows)
    summary = (
        f"批次 {batch_id} 验货已登记为「{result}」（{C.RESULT_CN.get(result, result)}），一次录入联动三表："
        f"验货台账 #{res['inspection_id']}、生产状态投影（验货状态 → {res['production_status']}）、账单草稿 #{res['bill_id']}（{res['billing']}，收款方 {b.get('factory') or '—'}），"
        "并生成飞书通知事件。验货不会改动生产锁版数量。"
    )
    actions = [
        A(f"inspect-recheck-{batch_id}", "登记复检", "secondary", "inspect", {"batch_id": batch_id, "result": "RECHECK"}, requires_role=OPS),
        act_export(turn, "return", batch_id, label="导出返表"),
    ]
    card = C.card(
        "inspection",
        f"批次 {batch_id} 验货登记 · {C.RESULT_CN.get(result, result)}（一录联三表）",
        summary,
        badges=["一录联三表", f"验货 {result}", f"账单 {res['billing']}", "飞书通知已生成"],
        metrics=[
            M("验货单号", f"#{res['inspection_id']}"),
            M("生产状态", res["production_status"], tone="success" if result == "PASS" else "warning"),
            M("账单草稿", f"#{res['bill_id']}"),
            M("账单状态", res["billing"]),
            M("批次", batch_id),
        ],
        table_data=tbl,
        actions=actions,
    )
    turn.cards.append(card)
    turn.feishu_event = ev or res.get("feishu_event")
    turn.drawer = C.drawer("feishu", {"events": events[:20]})
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.ctx["batch_id"] = batch_id
    turn.suggested = [f"查看 {batch_id} 控制塔", "看看飞书最近推送记录", f"导出 {batch_id} 返表"]


# ---------------------------------------------------------------------------
# Write-off: reverse / allocate / virtual / RCEP
# ---------------------------------------------------------------------------
def _run_reverse(turn: Turn, payload: dict) -> None:
    role = turn.role
    po = payload.get("po") if isinstance(payload.get("po"), str) else None
    sku = payload.get("sku") if isinstance(payload.get("sku"), str) else None
    batch_id = _int_or_none(payload.get("batch_id"))
    rows = turn.tool("writeoff.reverse", "报关要货单反查", lambda db: writeoff.reverse(db, role, po, sku, batch_id, False))
    filters = []
    if po:
        filters.append(f"PO {po}")
    if sku:
        filters.append(f"SKU {sku}")
    if batch_id:
        filters.append(f"批次 {batch_id}")
    fdesc = " · ".join(filters) if filters else "全部有效核销"
    table_rows = [
        {
            "batch_id": r.get("batch_id"),
            "po": r.get("po"),
            "sku": r.get("sku"),
            "qty": r.get("qty"),
            "order_no": r.get("order_no") if r.get("order_no") is not None else "—（缺口）",
            "is_virtual": bool(r.get("is_virtual")),
            "source": r.get("source"),
            "ship_date": r.get("ship_date"),
            "run": r.get("run"),
            "superseded_by": r.get("superseded_by") or "—",
        }
        for r in rows
    ]
    tbl = C.table(
        [("batch_id", "批次"), ("po", "PO"), ("sku", "SKU"), ("qty", "数量"), ("order_no", "要货单号"), ("is_virtual", "虚拟单"), ("source", "来源"), ("ship_date", "船期"), ("run", "核销轮次"), ("superseded_by", "替代轮次")],
        table_rows,
    )
    matched_qty = sum(r["qty"] for r in rows if r.get("order_no"))
    gap_qty = sum(r["qty"] for r in rows if not r.get("order_no"))
    if rows:
        orders = sorted({r["order_no"] for r in rows if r.get("order_no")})
        summary = (
            f"「{fdesc}」找到 {len(rows)} 条有效核销记录、合计 {sum(r['qty'] for r in rows)} 件；已匹配要货单 {matched_qty} 件"
            + (f"、无单号缺口 {gap_qty} 件" if gap_qty else "")
            + f"。对应要货单号：{', '.join(orders) if orders else '无（均为缺口）'}。有效记录仅展示未被替代的核销；历史冲红留痕可传 history=true 查看。"
        )
    else:
        summary = (
            f"「{fdesc}」未找到匹配的有效核销记录：可能尚未核销、已被新一轮重核替代（冲红留痕需 history），或不在当前角色可见范围。"
            "可先对该批次执行「核销要货单」或上传 PO List 拆柜重核销。"
        )
    actions = [A("export-customs", "导出报关清单", "secondary", "export", _export_payload("customs", batch_id, "xlsx"), allowed=C.ALLOW_WRITEOFF_READ, role=role, canonical=OPS)]
    card = C.card(
        "writeoff",
        f"报关要货单反查 · {fdesc}",
        summary,
        badges=["报关反查", f"{len(rows)} 条", "仅有效核销"] + (["含缺口"] if gap_qty else []),
        metrics=[
            M("匹配条数", len(rows), "条"),
            M("已匹配件数", matched_qty, "件", "success" if matched_qty else "normal"),
            M("缺口件数", gap_qty, "件", "warning" if gap_qty else "normal"),
            M("涉及批次", len({r["batch_id"] for r in rows}), "个"),
        ],
        table_data=tbl,
        actions=actions,
    )
    turn.cards.append(card)
    turn.drawer = C.detail_drawer(card["title"], tbl)
    turn.assistant = summary
    turn.tag = C.TAG_A2
    if batch_id:
        turn.ctx["batch_id"] = batch_id
    turn.suggested = ["帮我 260 核销要货单", "查一下印尼产地证核销和缺口", "上传 PO List 拆柜重核销"]


def _writeoff_reply(turn: Turn, batch_id: int, res: dict, source: str = "批次整批核销") -> None:
    role = turn.role
    rows = res.get("rows") or []
    delta = res.get("delta") or []
    superseded = res.get("superseded", 0)
    gap = res.get("gap", 0)
    physical = res.get("physical", 0)
    unshipped = res.get("unshipped", 0)
    run = res.get("run") or ""
    matched = physical - gap
    hist = turn.safe("writeoff.reverse", "冲红留痕", lambda db: writeoff.reverse(db, role, None, None, batch_id, True), default=[]) or []
    sup_rows = [r for r in hist if r.get("superseded_by")]
    ev = turn.latest_event(batch_id, ("writeoff",))
    tbl = C.table(
        [("po", "PO"), ("sku", "SKU"), ("qty", "核销数量"), ("order_no", "要货单号"), ("is_virtual", "虚拟单"), ("source", "来源"), ("ship_date", "船期")],
        [
            {
                "po": r.get("po"),
                "sku": r.get("sku"),
                "qty": r.get("qty"),
                "order_no": r.get("order_no") if r.get("order_no") is not None else "—（缺口）",
                "is_virtual": bool(r.get("is_virtual")),
                "source": r.get("source"),
                "ship_date": r.get("ship_date"),
            }
            for r in rows
        ],
    )
    summary = (
        f"批次 {batch_id} 要货单核销完成（{source}，run {run[:8]}）：本次核销 {len(rows)} 行，物理出运 {physical} 件；"
        f"匹配要货单 {matched} 件、缺口 {gap} 件；"
        + (f"已整批替代上一轮 {superseded} 行并写入 superseded_by 冲红留痕；" if superseded else "首次核销无冲红替代；")
        + f"未出运剩余 {unshipped} 件。核销以 PO List 作为本批实物出运、SKU 合计不超过生产数；报关前仍需人工复核。"
    )
    actions = [
        dict(A("export-customs", "导出报关清单", "primary", "export", _export_payload("customs", batch_id, "xlsx"), role=role)),
        dict(A(f"allocate-{batch_id}", "按当前批次重核（整批替代）", "secondary", "allocate", {"batch_id": batch_id}, allowed=C.ALLOW_ALLOC, role=role, canonical=OPS)),
    ]
    card = C.card(
        "writeoff",
        f"批次 {batch_id} 要货单核销结果",
        summary,
        badges=["要货单核销", f"run {run[:8]}", f"缺口 {gap}" + (" 件" if gap else ""), f"冲红替代 {superseded} 行" if superseded else "首次核销"],
        metrics=[
            M("物理出运", physical, "件"),
            M("已匹配件数", matched, "件", "success"),
            M("缺口件数", gap, "件", "warning" if gap else "success"),
            M("冲红替代行数", superseded, "行", "warning" if superseded else "normal"),
            M("未出运剩余", unshipped, "件"),
            M("核销行数", len(rows), "行"),
        ],
        table_data=tbl,
        actions=actions,
    )
    turn.cards.append(card)
    gap_rows = [r for r in rows if not r.get("order_no")]
    if gap_rows:
        turn.cards.append(
            C.card(
                "table",
                "缺口明细（未匹配到要货单）",
                f"以下 {len(gap_rows)} 行、共 {gap} 件尚无对应要货单。可按 SKU 补录虚拟要货单（仅核数量）后重新核销；或缺口的要货单到达后再核销。",
                badges=["缺口明细", f"缺口 {gap} 件"],
                table_data=C.table(
                    [("po", "PO"), ("sku", "SKU"), ("qty", "缺口数量"), ("ship_date", "船期")],
                    [{"po": r.get("po"), "sku": r.get("sku"), "qty": r.get("qty"), "ship_date": r.get("ship_date")} for r in gap_rows],
                ),
                actions=[],
            )
        )
    if sup_rows:
        turn.cards.append(
            C.card(
                "table",
                "冲红留痕 · 被替代的历史核销（superseded_by）",
                f"上一轮 {len(sup_rows)} 行核销已标记 superseded_by={run[:8]}…，保留可追溯，不再计入有效核销与报关清单。",
                badges=["冲红留痕", "superseded_by"],
                table_data=C.table(
                    [("po", "PO"), ("sku", "SKU"), ("qty", "数量"), ("order_no", "要货单号"), ("run", "原轮次"), ("superseded_by", "替代轮次")],
                    [
                        {
                            "po": r.get("po"),
                            "sku": r.get("sku"),
                            "qty": r.get("qty"),
                            "order_no": r.get("order_no") if r.get("order_no") is not None else "—（缺口）",
                            "run": (r.get("run") or "")[:8],
                            "superseded_by": (r.get("superseded_by") or "")[:8],
                        }
                        for r in sup_rows[:30]
                    ],
                ),
                actions=[],
            )
        )
    if delta:
        turn.cards.append(
            C.card(
                "table",
                "重核差异（delta）",
                f"与上一轮有效核销相比共 {len(delta)} 项增减，正数为新增、负数为冲回。",
                badges=["重核差异"],
                table_data=C.table(
                    [("po", "PO"), ("sku", "SKU"), ("order_no", "要货单号"), ("delta", "增减")],
                    [{"po": d.get("po"), "sku": d.get("sku"), "order_no": d.get("order_no") or "—（缺口）", "delta": d.get("delta")} for d in delta[:30]],
                ),
                actions=[],
            )
        )
    turn.feishu_event = ev
    turn.drawer = C.detail_drawer(card["title"], tbl)
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.ctx["batch_id"] = batch_id
    sku0 = rows[0]["sku"] if rows else "SKU"
    po0 = rows[0]["po"] if rows else "PO"
    turn.suggested = [
        f"补录虚拟要货单 {batch_id} {sku0} {rows[0]['qty'] if rows else 10} 件 单号 V-{po0}",
        "查一下印尼产地证核销和缺口",
        f"导出 {batch_id} 报关清单",
    ]


def _do_allocate(turn: Turn, payload: dict) -> None:
    role = turn.role
    batch_id = _req_int(payload, "batch_id")
    po_list = payload.get("po_list")
    if po_list is not None and not isinstance(po_list, list):
        raise HTTPException(422, "po_list 需为 [{po, sku, qty}]")
    res = turn.tool("writeoff.allocate", "要货单核销", lambda db: writeoff.allocate(db, role, batch_id, po_list))
    _writeoff_reply(turn, batch_id, res)


def _h_allocate(turn: Turn, ent: dict, text: str) -> None:
    batch_id = ent.get("batch_id")
    if not batch_id:
        _no_batch_guidance(turn, "要货单核销")
        return
    turn.ctx["batch_id"] = batch_id
    pending_att_id = turn.ctx.get("pending_po_list_att")
    if pending_att_id and any(w in text for w in ("刚才", "这张表", "刚传", "该表")):
        att = store.get_attachment(turn.role, str(pending_att_id))
        if att and att.get("content"):
            att["batch_id_hint"] = batch_id
            run_attachment(turn, att, text)
            return
    low = text.lower()
    if any(w in low for w in ("上传", "拖拽", "附件", "po list", "excel", "xlsx", "文件", "清单")) and ("上传" in text or "拖拽" in text or "附件" in text or "po list" in low):
        b = turn.fresh_batch(batch_id)
        summary = (
            f"请直接拖拽上传 PO List（Excel 首行列为 po、sku、qty）并在上传时指定批次 {batch_id}，系统会自动拆柜重核销并冲红替代上一轮；"
            "也可以先按当前批次行整批核销。"
        )
        turn.cards.append(
            C.card(
                "receipt",
                f"上传 PO List 拆柜重核销 · 批次 {batch_id}",
                summary,
                badges=["PO List 上传", "拆柜重核销", f"批次 {batch_id}"],
                metrics=[M("批次", batch_id), M("PO List 表头", "po / sku / qty")],
                actions=[
                    A(f"allocate-{batch_id}", "先按当前批次整批核销", "secondary", "allocate", {"batch_id": batch_id}, allowed=C.ALLOW_ALLOC, role=turn.role, canonical=OPS)
                ],
                table_data=_lines_table(b),
            )
        )
        turn.assistant = summary
        turn.tag = C.TAG_A2
        turn.suggested = ["查一下印尼产地证核销和缺口", f"导出 {batch_id} 报关清单", f"帮我 {batch_id} 核销要货单"]
        return
    _do_allocate(turn, {"batch_id": batch_id})


def _h_virtual(turn: Turn, ent: dict, text: str) -> None:
    batch_id = ent.get("batch_id")
    if not batch_id:
        _no_batch_guidance(turn, "补录虚拟要货单")
        return
    turn.ctx["batch_id"] = batch_id
    m = re.search(r"(?:单号|订单号|要货单号|order_no|虚拟单号)\s*[:：]?\s*([A-Za-z0-9][A-Za-z0-9\-_]*)", text)
    order_no = m.group(1) if m else None
    if not order_no:
        m = re.search(r"(?<![A-Za-z0-9])([Vv]-[A-Za-z0-9\-]+)", text)
        order_no = m.group(1) if m else None
    m = re.search(r"(?:数量|qty)\s*[:：]?\s*(\d+)", text) or re.search(r"(?<![\d.])(\d{1,5})\s*(?:件|台|个|套)", text)
    qty = int(m.group(1)) if m else None
    sku = ent.get("sku")
    b = turn.fresh_batch(batch_id) or {"lines": []}
    lines = b.get("lines", [])
    if sku is None:
        skus = list(dict.fromkeys(x["sku"] for x in lines))
        if len(skus) == 1:
            sku = skus[0]
    if sku is not None and qty is None:
        for x in lines:
            if x["sku"] == sku:
                qty = x["qty"]
                break
    if not sku or qty is None or not order_no:
        summary = (
            f"补录虚拟要货单需要：批次、SKU、数量、要货单号。例如：「补录虚拟要货单 {batch_id} {lines[0]['sku'] if lines else '677619099'} {lines[0]['qty'] if lines else 10} 件 单号 V-0130813953」。"
            "虚拟历史单仅核数量，会按批次优先匹配。"
        )
        turn.cards.append(
            C.error_card(
                "补录虚拟要货单缺少参数",
                summary,
                badges=["虚拟要货单", "缺少参数", f"批次 {batch_id}"],
                table_data=_lines_table(b),
                actions=[],
            )
        )
        turn.assistant = summary
        turn.tag = C.TAG_A2
        turn.suggested = [f"查一下 {batch_id} 批次明细", "查一下印尼产地证核销和缺口"]
        return
    _do_virtual(turn, {"batch_id": batch_id, "sku": str(sku), "qty": int(qty), "order_no": str(order_no)})


def _do_virtual(turn: Turn, payload: dict) -> None:
    role = turn.role
    batch_id = _req_int(payload, "batch_id")
    sku = payload.get("sku")
    if not isinstance(sku, str) or not sku.strip():
        raise HTTPException(422, "缺少 SKU")
    qty = _req_int(payload, "qty")
    order_no = payload.get("order_no")
    if not isinstance(order_no, str) or not order_no.strip():
        raise HTTPException(422, "缺少要货单号 order_no")
    res = turn.tool(
        "writeoff.add_virtual",
        "补录虚拟要货单",
        lambda db: writeoff.add_virtual(db, role, batch_id, sku.strip(), qty, order_no.strip()),
    )
    ev = turn.latest_event(batch_id, ("virtual",))
    summary = (
        f"已为批次 {batch_id} 补录虚拟要货单 {res['order_no']}：SKU {res['sku']} × {res['qty']} 件（is_virtual=true）。"
        "虚拟历史单仅核数量，不占实物；重新核销后按批次优先匹配生效。"
    )
    card = C.card(
        "receipt",
        f"虚拟要货单已补录 · 批次 {batch_id}",
        summary,
        badges=["虚拟要货单", f"批次 {batch_id}", "仅核数量", res["order_no"]],
        metrics=[M("批次", batch_id), M("SKU", res["sku"]), M("数量", res["qty"], "件"), M("要货单号", res["order_no"]), M("是否虚拟", "是")],
        actions=[A(f"allocate-{batch_id}", "核销要货单", "primary", "allocate", {"batch_id": batch_id}, allowed=C.ALLOW_ALLOC, role=role, canonical=OPS)],
    )
    turn.cards.append(card)
    turn.feishu_event = ev
    turn.drawer = C.detail_drawer(card["title"], C.table(
        [("sku", "SKU"), ("qty", "数量"), ("order_no", "要货单号"), ("is_virtual", "虚拟单")],
        [{"sku": res["sku"], "qty": res["qty"], "order_no": res["order_no"], "is_virtual": True}],
    ))
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.ctx["batch_id"] = batch_id
    turn.suggested = [f"帮我 {batch_id} 核销要货单", "查一下印尼产地证核销和缺口", f"导出 {batch_id} 报关清单"]


def _h_rcep(turn: Turn, ent: dict) -> None:
    role = turn.role
    rows = turn.tool("writeoff.rcep", "印尼 RCEP 产地证核销", lambda db: writeoff.rcep(db, role))
    total = sum(r["qty"] for r in rows)
    matched = sum(sum(m["qty"] for m in r["matches"]) for r in rows)
    gap = sum(r["gap"] for r in rows)
    covered = sum(1 for r in rows if r["gap"] == 0)
    tbl = C.table(
        [("batch_id", "批次"), ("po", "PO"), ("sku", "SKU"), ("qty", "实物数量"), ("ship_date", "船期"), ("matches", "匹配产地证"), ("gap", "缺口")],
        [
            {
                "batch_id": r["batch_id"],
                "po": r["po"],
                "sku": r["sku"],
                "qty": r["qty"],
                "ship_date": r["ship_date"],
                "matches": "；".join(f"{m['certificate']}×{m['qty']}" for m in r["matches"]) or "—",
                "gap": r["gap"],
            }
            for r in rows
        ],
    )
    if rows:
        summary = (
            f"有效整车（BIKE/EBIKE）实物核销 {len(rows)} 行、合计 {total} 件；已匹配印尼 RCEP 产地证 {matched} 件、缺口 {gap} 件，"
            f"{covered}/{len(rows)} 行完全覆盖。产地证按船期重放、共享非强绑证池，仅匹配已有证号且进口日期不晚于船期的数量；报关前仍需人工复核。"
        )
    else:
        summary = "当前没有可核销的有效整车（BIKE/EBIKE）实物核销记录。请先完成要货单核销（如「帮我 260 核销要货单」），再查看产地证匹配与缺口。"
    card = C.card(
        "writeoff",
        "印尼 RCEP 产地证核销与缺口",
        summary,
        badges=["RCEP 产地证", f"{len(rows)} 行", f"缺口 {gap} 件", "非强绑证池"],
        metrics=[
            M("整车行数", len(rows), "行"),
            M("实物件数", total, "件"),
            M("已匹配证数", matched, "件", "success" if matched else "normal"),
            M("缺口件数", gap, "件", "warning" if gap else "success"),
            M("完全覆盖行", covered, "行"),
        ],
        table_data=tbl,
        actions=[A("export-customs-rcep", "导出报关清单", "secondary", "export", _export_payload("customs", None, "xlsx"), allowed=C.ALLOW_WRITEOFF_READ, role=role, canonical=OPS)],
    )
    turn.cards.append(card)
    turn.drawer = C.detail_drawer(card["title"], tbl)
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.suggested = ["导出 260 报关清单", "查一下 0130813953 对应的报关要货单号", "帮我 260 核销要货单"]


# ---------------------------------------------------------------------------
# Forecast (Agent 1 — confidential)
# ---------------------------------------------------------------------------
def _run_forecast(turn: Turn, sku: str | None = None) -> None:
    role = turn.role
    res = turn.tool("forecast_risk.forecast", "75 天备料预测", lambda db: forecast_risk.forecast(db, role, sku))
    options = res["options"]
    masked = bool(res.get("masked"))
    ids = ("conservative", "neutral", "aggressive")
    option_cards = []
    for i, o in enumerate(options):
        ms = [M("备料件数", o["qty"], "件")]
        parts = [f"{o['qty']:,} 件"]
        if "capital_wan" in o:
            ms.append(M("资金占用", o["capital_wan"], "万元", "warning"))
            parts.append(f"资金占用 ¥{o['capital_wan']:,.2f} 万")
        if "unpriced" in o:
            ms.append(M("未定价 SKU", o["unpriced"], "个", "warning" if o["unpriced"] else "normal"))
        option_cards.append(C.option(ids[i], o["label"], " · ".join(parts), ms, recommended=(i == 1)))
    neutral = options[1] if len(options) > 1 else options[0]
    qty_txt = " / ".join(f"{o['label']} {o['qty']:,} 件" for o in options)
    if masked:
        summary = (
            f"75 天毛备料情景（{res['basis']}）。三档合计：{qty_txt}。"
            "当前角色仅可见脱敏后的数量结论；单价、资金占用与明细特征仅锁单审批人 / 管理层可见。期初未封账，不直接下采购单。"
        )
        badges = ["75 天备料", "期初未封账", "三档方案", "脱敏结论（业务运营）"]
    else:
        cap_txt = " / ".join(f"{o['label']} ¥{o.get('capital_wan', 0):,.2f} 万" for o in options)
        summary = (
            f"75 天毛备料情景（{res['basis']}）。三档合计：{qty_txt}；资金占用估算：{cap_txt}（按可用人民币开票价，整车低于 100 元视为异常待核，"
            f"中性档未定价 {neutral.get('unpriced', 0)} 个 SKU）。期初未封账，不直接下采购单；请选择档位并签批，超额度需管理层审批。"
        )
        badges = ["75 天备料", "期初未封账", "三档方案", "机密域 · Agent 1", "中性推荐"]
    metrics = [
        M(f"{o['label']}档", o["qty"], "件") for o in options
    ]
    if not masked:
        metrics.append(M("中性档资金占用", neutral.get("capital_wan", 0), "万元", "warning"))
        metrics.append(M("未定价 SKU", neutral.get("unpriced", 0), "个", "warning" if neutral.get("unpriced") else "normal"))
        metrics.append(M("活跃 SKU", len(neutral.get("items", [])), "个"))
    cols = [("sku", "SKU"), ("qty", f"{neutral['label']}档备料件数")]
    if not masked:
        cols += [("ort_avg26", "ORT 26 周均值"), ("weekly_sales", "26 周实销均值"), ("invoice_price_rmb", "开票价 RMB")]
    rows = []
    for it in neutral.get("items", []):
        row = {"sku": it["sku"], "qty": it["qty"]}
        if not masked:
            row["ort_avg26"] = it.get("ort_avg26")
            row["weekly_sales"] = it.get("weekly_sales")
            row["invoice_price_rmb"] = it.get("invoice_price_rmb")
        rows.append(row)
    tbl = C.table(cols, rows)
    card = C.card(
        "forecast",
        "75 天备料预测 · 脱敏数量结论" if masked else "75 天备料预测 · 三档方案与资金占用",
        summary,
        badges=badges,
        metrics=metrics,
        options=option_cards,
        table_data=tbl,
        actions=[],
    )
    turn.cards.append(card)
    turn.drawer = C.detail_drawer(f"75 天备料预测明细（{neutral['label']}档）", tbl)
    turn.assistant = summary
    turn.tag = C.TAG_A1
    turn.suggested = ["今天有什么急事待拍板", "查看全链路控制塔", "看看最近订单有什么异常"]


# ---------------------------------------------------------------------------
# Tower / events / batch / export
# ---------------------------------------------------------------------------
def _run_tower(turn: Turn, ids: list[int] | None = None) -> None:
    role = turn.role
    single = ids[0] if ids and len(ids) == 1 else None
    rows = turn.tool("forecast_risk.tower", "全链路控制塔", lambda db: forecast_risk.tower(db, role, single))
    if ids:
        wanted = set(ids)
        rows = [r for r in rows if r["batch_id"] in wanted]
    if ids and not rows:
        missing = [x for x in ids if x not in turn.all_batch_ids()]
        if missing:
            raise HTTPException(404, f"批次 {'、'.join(map(str, missing))} 不存在")
        raise HTTPException(404, "批次不在当前角色可见范围")
    risks = []
    if role not in FACT:
        risks = turn.safe("forecast_risk.risks", "待拍板风险", lambda db: forecast_risk.risks(db, role), default=[]) or []

    def active_node(r):
        for n in r["nodes"]:
            if n["status"] == "active":
                return n["name"]
        return "全部完成" if all(n["status"] == "done" for n in r["nodes"]) else r["nodes"][0]["name"]

    def timeline(r):
        return " → ".join(("✓" if n["status"] == "done" else "●" if n["status"] == "active" else "○") + n["name"] for n in r["nodes"])

    table_rows = [
        {
            "batch_id": r["batch_id"],
            "factory": C.factory_cn(r["factory"]),
            "market": C.MARKET_CN.get(r["market"], r["market"]),
            "category": C.CATEGORY_CN.get(r["category"], r["category"]),
            "port": r["port"],
            "ship_date": r["ship_date"],
            "delivery_date": r["delivery_date"],
            "status": C.status_cn(r["status"]),
            "node": active_node(r),
            "done": sum(1 for n in r["nodes"] if n["status"] == "done"),
            "total": len(r["nodes"]),
            "timeline": timeline(r),
        }
        for r in rows
    ]
    tbl = C.table(
        [("batch_id", "批次"), ("factory", "工厂"), ("market", "市场"), ("category", "品类"), ("port", "港口"), ("ship_date", "船期"), ("delivery_date", "到店日"), ("status", "状态"), ("node", "当前节点"), ("done", "已完成"), ("total", "总节点"), ("timeline", "节点时间线")],
        table_rows,
    )
    actions = []
    if single is not None:
        r = rows[0]
        done = sum(1 for n in r["nodes"] if n["status"] == "done")
        cur = active_node(r)
        summary = (
            f"批次 {single} 当前处于「{cur}」节点（已完成 {done}/{len(r['nodes'])} 个节点）；状态「{C.status_cn(r['status'])}」，"
            f"船期 {r['ship_date']}，到店日 {r['delivery_date']}，共 {r['qty']} 件。节点为演示预置的投影时间线（projection=true），非实时物流。"
        )
        title = f"全链路控制塔 · 批次 {single}"
        badges = ["控制塔", "9 节点投影", C.status_cn(r["status"]), f"当前节点：{cur}"]
        metrics = [
            M("当前节点", cur, tone="warning"),
            M("已完成节点", done, "个"),
            M("状态", C.status_cn(r["status"])),
            M("船期", r["ship_date"]),
            M("到店日", r["delivery_date"]),
            M("总件数", r["qty"], "件"),
        ]
        b = turn.fresh_batch(single)
        actions = next_actions(turn, b) if b else []
        turn.ctx["batch_id"] = single
        turn.suggested = [f"帮我算一下 {single} 的柜子", f"导出 {single} 返表", "看看飞书最近推送记录", "今天有什么急事待拍板"]
    else:
        review = sum(1 for r in rows if r["status"] == "MINI_REVIEW")
        frozen = sum(1 for r in rows if r["status"] in FROZEN)
        summary = (
            f"共 {len(rows)} 个可见批次（按船期排序）：待锁单审批 {review} 个、锁版中（LOCKED/变更/重锁）{frozen} 个"
            + (f"、待拍板风险 {len(risks)} 件" if role not in FACT else "")
            + "。节点为演示预置的投影时间线（projection=true），非实时物流。"
        )
        title = "全链路控制塔 · 全部可见批次" if not ids else f"全链路控制塔 · 批次 {'/'.join(map(str, ids))}"
        badges = ["控制塔", "9 节点投影", f"{len(rows)} 个批次", "演示投影"]
        metrics = [
            M("批次数", len(rows), "个"),
            M("待锁单审批", review, "个"),
            M("锁版中批次", frozen, "个"),
            M("待拍板风险", len(risks), "件"),
        ]
        turn.suggested = ["今天有什么急事待拍板", "看看飞书最近推送记录", "看看最近订单有什么异常和静默跳船期"]
    card = C.card("table", title, summary, badges=badges, metrics=metrics, table_data=tbl, actions=actions)
    turn.cards.append(card)
    turn.drawer = C.drawer("tower", {"rows": rows, "risks": risks})
    turn.assistant = summary
    turn.tag = C.TAG_A2


def _h_tower(turn: Turn, ent: dict) -> None:
    ids = ent.get("batch_ids") or ([ent["batch_id"]] if ent.get("batch_id") else [])
    ids = ids or ent.get("missing_batches") or None
    _run_tower(turn, ids)


def _h_events(turn: Turn, ent: dict) -> None:
    role = turn.role
    events = turn.tool("inspection.events", "飞书协同动态", lambda db: inspection.events(db, role))
    rows = []
    for e in events[:30]:
        created = e.get("created_at")
        created_txt = created.strftime("%Y-%m-%d %H:%M") if hasattr(created, "strftime") else str(created or "")
        extra = []
        for k in ("title", "evidence", "result", "order_no", "choice", "risk_id", "inspection_id", "plan_id", "run"):
            if e.get(k) not in (None, ""):
                extra.append(f"{k}={str(e.get(k))[:16]}")
        rows.append(
            {
                "id": e.get("id"),
                "created_at": created_txt,
                "action": C.EVENT_ACTION_CN.get(e.get("action"), e.get("action")),
                "batch_id": e.get("batch_id"),
                "status": C.status_cn(e.get("status")),
                "role": C.ROLE_LABEL.get(e.get("role"), e.get("role")),
                "detail": " · ".join(extra) or "—",
            }
        )
    tbl = C.table(
        [("id", "编号"), ("created_at", "时间(UTC)"), ("action", "动作"), ("batch_id", "批次"), ("status", "批次状态"), ("role", "发起角色"), ("detail", "详情")],
        rows,
    )
    latest = rows[0] if rows else None
    summary = (
        f"最近 {len(events)} 条本地飞书协同事件投影（最新在上，展示前 {len(rows)} 条）。"
        + (f"最新一条：{latest['action']} · 批次 {latest['batch_id']} · {latest['status']}（{latest['role']}）。" if latest else "暂无事件记录。")
        + ("工厂端仅显示本厂批次的锁单、回填、重锁与验货事件。" if role in FACT else "")
    )
    card = C.card(
        "table",
        "飞书协同动态 · 最近推送记录",
        summary,
        badges=["飞书协同", f"{len(events)} 条", "本地事件投影"] + (["本厂隔离"] if role in FACT else []),
        metrics=[
            M("事件总数", len(events), "条"),
            M("最近动作", latest["action"] if latest else "—"),
            M("最近批次", latest["batch_id"] if latest else "—"),
            M("涉及批次", len({e.get("batch_id") for e in events}), "个"),
        ],
        table_data=tbl,
        actions=[],
    )
    turn.cards.append(card)
    turn.drawer = C.drawer("feishu", {"events": events})
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.suggested = ["今天有什么急事待拍板", "查看全链路控制塔", "看看最近订单有什么异常和静默跳船期"]


def _batch_card(turn: Turn, b: dict) -> dict:
    bid = b["batch_id"]
    ins = C.INSPECTION_CN.get(b.get("inspection"), b.get("inspection"))
    summary = (
        f"批次 {bid}（{C.MARKET_CN.get(b.get('market'), b.get('market'))} · {C.CATEGORY_CN.get(b.get('category'), b.get('category'))} · {b.get('port')}）"
        f"当前状态「{C.status_cn(b['status'])}」v{b['version']}，工厂 {C.factory_cn(b.get('factory'))}，船期 {b['ship_date']}，到店日 {b['delivery_date']}，"
        f"共 {len(b.get('lines', []))} 行 / {b['qty']} 件，验货状态 {ins}。"
    )
    tone = "success" if b["status"] in ("LOCKED", "RELOCKED") else "warning" if b["status"] in ("MINI_REVIEW", "CHANGE_REQUESTED", "UNLOCKED") else "normal"
    card = C.card(
        "batch",
        f"批次 {bid} · {C.factory_cn(b.get('factory'))} {C.CATEGORY_CN.get(b.get('category'), b.get('category'))}（{b.get('port')}）",
        summary,
        badges=[C.status_cn(b["status"]), f"工厂 {C.factory_cn(b.get('factory'))}", f"品类 {C.CATEGORY_CN.get(b.get('category'), b.get('category'))}", f"v{b['version']}", f"验货 {ins}"],
        metrics=[
            M("状态", C.status_cn(b["status"]), tone=tone),
            M("版本", f"v{b['version']}"),
            M("总件数", b["qty"], "件"),
            M("行数", len(b.get("lines", [])), "行"),
            M("验货", ins),
            M("船期", b["ship_date"]),
            M("到店日", b["delivery_date"]),
        ],
        table_data=_lines_table(b),
        actions=next_actions(turn, b) + [act_export(turn, "return", bid, label="导出返表")],
    )
    return card


def _h_batch(turn: Turn, ent: dict) -> None:
    role = turn.role
    bid = ent.get("batch_id") or (ent.get("missing_batches") or [None])[0]
    if bid:
        b = turn.tool("batch_lock.batches", "批次明细", lambda db: batch_lock.batches(db, role, bid))
        card = _batch_card(turn, b)
        turn.cards.append(card)
        turn.drawer = C.detail_drawer(card["title"], card.get("table"))
        turn.ctx["batch_id"] = bid
        turn.assistant = card["summary"]
        turn.tag = C.TAG_A2
        turn.suggested = _next_prompts(role, bid)
        return
    batches = turn.safe("batch_lock.batches", "可见批次", lambda db: batch_lock.batches(db, role), default=[]) or []
    f, c, p = ent.get("factory"), ent.get("category"), ent.get("port")
    if f:
        batches = [b for b in batches if b["factory"] == f]
    if c:
        batches = [b for b in batches if b["category"] == c]
    if p:
        batches = [b for b in batches if p in str(b.get("port", "")).upper()]
    statuses = Counter(b["status"] for b in batches)
    ordered = sorted(batches, key=lambda b: (0 if b["status"] != "DRAFT" else 1, -b["batch_id"]))
    top = ordered[:30]
    tbl = C.table(
        [("batch_id", "批次"), ("factory", "工厂"), ("market", "市场"), ("category", "品类"), ("port", "港口"), ("ship_date", "船期"), ("delivery_date", "到店日"), ("status", "状态"), ("version", "版本"), ("qty", "件数")],
        [
            {
                "batch_id": b["batch_id"],
                "factory": C.factory_cn(b["factory"]),
                "market": C.MARKET_CN.get(b["market"], b["market"]),
                "category": C.CATEGORY_CN.get(b["category"], b["category"]),
                "port": b["port"],
                "ship_date": b["ship_date"],
                "delivery_date": b["delivery_date"],
                "status": C.status_cn(b["status"]),
                "version": f"v{b['version']}",
                "qty": b["qty"],
            }
            for b in top
        ],
    )
    parts = "、".join(f"{C.status_cn(k)} {v} 个" for k, v in statuses.most_common())
    scope = C.ROLE_LABEL[role] + (" 本厂" if role in FACT else "")
    summary = f"{scope}可见批次共 {len(batches)} 个（{parts or '无'}）；下方按非草稿优先展示前 {len(top)} 个。点击卡片或直接说批次号可查看明细与下一步操作。"
    card = C.card(
        "table",
        "批次列表 · " + scope,
        summary,
        badges=["批次总览", f"{len(batches)} 个", f"展示 {len(top)} 个"],
        metrics=[
            M("可见批次", len(batches), "个"),
            M("待锁单审批", statuses.get("MINI_REVIEW", 0), "个", "warning" if statuses.get("MINI_REVIEW") else "normal"),
            M("锁版中", sum(statuses.get(k, 0) for k in FROZEN), "个"),
            M("草稿", statuses.get("DRAFT", 0), "个"),
        ],
        table_data=tbl,
        actions=[],
    )
    turn.cards.append(card)
    turn.drawer = C.detail_drawer(card["title"], tbl)
    turn.assistant = summary
    turn.tag = C.TAG_A2
    turn.suggested = C.suggested_for(role)[:4]


def _do_export(turn: Turn, payload: dict) -> None:
    role = turn.role
    kind = payload.get("kind") or payload.get("export_kind") or "return"
    if kind not in ("d7", "customs", "return", "po_list", "exceptions", "sample_orders", "change_orders", "silent_diff_orders"):
        raise HTTPException(422, "未知导出类型")
    fmt = payload.get("fmt") or "xlsx"
    if fmt not in ("xlsx", "csv"):
        raise HTTPException(422, "导出格式仅支持 xlsx / csv")
    if kind == "d7":
        fmt = "xlsx"
    batch_id = _int_or_none(payload.get("batch_id"))
    if kind in ("d7", "return") and not batch_id:
        raise HTTPException(422, "导出返表或 D7 需指定批次")
    content = turn.tool(
        "d7_export.report",
        "生成导出文件并校验权限",
        lambda db: d7_export.report(db, role, kind, batch_id, fmt),
    )
    spec = _export_payload(kind, batch_id, fmt)
    size_kb = round(len(content) / 1024, 1)
    if kind == "d7":
        title = f"D7 修订表已生成 · 批次 {batch_id}"
        summary = (
            f"已按当前生产数量生成批次 {batch_id} 的 Walmart D7 官方母版草稿（{size_kb} KB，仅 US 订单），母版样式、整表数据验证与 41 项批注下拉均已校验保留。"
            "D7 不会自动外发，请下载后人工复核再回传客户。"
        )
        badges = ["D7 修订表", "US 限定", "官方母版校验通过", "草稿不外发"]
        btn = "下载 D7 修订表"
    elif kind == "return":
        title = f"工厂返表已生成 · 批次 {batch_id}"
        summary = f"批次 {batch_id} 工厂返表（{fmt.upper()}，{size_kb} KB）已生成，含 PO / SKU / 计划数量 / 体积 / 工厂实装回填对照。点击下方按钮以带 X-Role 的同源请求下载。"
        badges = ["工厂返表", fmt.upper(), f"批次 {batch_id}", "带角色头下载"]
        btn = "下载工厂返表"
    elif kind == "po_list":
        scope = f"批次 {batch_id}" if batch_id else "全部可见批次"
        title = f"最终版 PO LIST 已生成 · {scope}"
        summary = (
            f"最终版 PO LIST（{fmt.upper()}，{size_kb} KB，范围：{scope}）已汇总收单校验、算柜返表、D7/RevLog 双阶状态、"
            "预测要货单核销、BV 验货水单与产地证状态并剔除全部敏感单价，可直接对接飞书看板。"
        )
        badges = ["最终版 PO LIST", fmt.upper(), "飞书看板标准表", "无单价脱敏"]
        btn = "下载最终版 PO LIST"
    elif kind == "exceptions":
        title = "订单异常分流与买手报错单已生成"
        summary = f"异常分流与买手报错单（{fmt.upper()}，{size_kb} KB）已按最新快照生成，含异常分类、手册处置建议与可直接复制发给沃尔玛买手的英文报错说明。"
        badges = ["异常报错单", fmt.upper(), "含买手英文话术"]
        btn = "下载异常分流与买手报错单"
    elif kind == "sample_orders":
        title = "① 正常无变更试跑订单样表（Line Level）已生成"
        summary = f"已从真实车型主数据提取双品类零异常试跑订单（1 单丹凤自行车 PO 0112832593 共 317 台=1×40HQ + 1 单悦驰锂电 PO 0110672516 共 243 台=1×40HQ，{size_kb} KB），下载后直接拖回对话框即可开始全角色正常流程。"
        badges = ["试跑样表①", "双品类零异常", "原单整柜不改数"]
        btn = "下载①《正常无变更试跑订单 Line Level (.xlsx)》"
    elif kind == "change_orders":
        title = "② 各类订单变更试跑订单样表（Line Level）已生成"
        summary = f"已生成覆盖全部订单变更与反向异常场景的试跑订单表（{size_kb} KB）：在保留正常批次 #1、#2 不变的同时，新增 #3（算柜调数+D7驳回+RevLog双阶+423解锁重锁）、#4（工厂缺料+单证查船期+OTIF五步+确认延期改船期）、#5（买手下错旧CN号报错并行算柜）、#6（双PO拼柜取消其一冲回核销并重算柜）。"
        badges = ["试跑样表②", "覆盖全变更场景", "不破坏#1/#2正常单"]
        btn = "下载②《各类订单变更试跑订单 Line Level (.xlsx)》"
    elif kind == "silent_diff_orders":
        title = "③ 客户静默改单 423 比对测试表（Line Level）已生成"
        summary = f"已生成模拟沃尔玛未发通知静默修改已锁单批次 #2 数量与船期的测试表（{size_kb} KB），拖入后可直观验证 423 生产锁版拦截与 C 级静默变更提醒。"
        badges = ["试跑样表③", "423锁版防偷改", "双源比对测试"]
        btn = "下载③《客户静默改单423比对测试表 (.xlsx)》"
    else:
        scope = f"批次 {batch_id}" if batch_id else "全部可见批次"
        title = f"报关清单已生成 · {scope}"
        summary = f"报关清单（{fmt.upper()}，{size_kb} KB）已按有效要货单核销记录生成，范围：{scope}；报关前仍需人工复核。"
        badges = ["报关清单", fmt.upper(), scope, "仅有效核销"]
        btn = "下载报关清单"
    dl = A(f"download-{kind}-{batch_id or 'all'}", btn, "primary", "export", spec, role=role)
    detail_tbl = C.table(
        [("item", "项目"), ("value", "值")],
        [
            {"item": "download_url", "value": spec["download_url"]},
            {"item": "filename", "value": spec["filename"]},
            {"item": "format", "value": fmt},
            {"item": "kind", "value": kind},
        ],
    )
    export_kind_labels = {
        "d7": "D7 修订表",
        "return": "工厂返表",
        "customs": "报关清单",
        "po_list": "最终版 PO LIST",
        "exceptions": "异常分流与买手报错单",
        "sample_orders": "正常流程试跑样表①",
        "change_orders": "各类订单变更试跑样表②",
        "silent_diff_orders": "静默改单423测试样表③",
    }
    card = C.card(
        "receipt",
        title,
        summary,
        badges=badges,
        metrics=[M("文件大小", size_kb, "KB"), M("格式", fmt.upper()), M("批次", batch_id or "全部"), M("导出类型", export_kind_labels[kind])],
        table_data=detail_tbl,
        actions=[dl],
    )
    turn.cards.append(card)
    turn.drawer = C.detail_drawer(title, detail_tbl)
    turn.assistant = summary
    turn.tag = C.TAG_A2
    non_batch_kinds = ("exceptions", "sample_orders", "change_orders", "silent_diff_orders")
    if batch_id and kind not in non_batch_kinds:
        turn.ctx["batch_id"] = batch_id
    turn.suggested = _next_prompts(role, batch_id) if (batch_id and kind not in non_batch_kinds) else C.suggested_for(role)[:4]


def _h_export(turn: Turn, ent: dict, forced_kind: str | None) -> None:
    text = ent.get("_text") or ""
    kind = forced_kind or NL.extract_export_kind(text)
    if kind == "po_list":
        OA.handle_po_list(turn, ent, text)
        return
    if kind in ("sample_orders", "change_orders", "silent_diff_orders"):
        _do_export(turn, {"kind": kind, "batch_id": None, "fmt": "xlsx"})
        return
    if kind == "exceptions":
        _do_export(turn, {"kind": "exceptions", "batch_id": _int_or_none(turn.ctx.get("last_snapshot_id")), "fmt": "xlsx"})
        return
    batch_id = _int_or_none(ent.get("batch_id")) or (
        _int_or_none((ent.get("missing_batches") or [None])[0])
    )
    if not batch_id and kind in ("return", "d7"):
        batch_id = _int_or_none(turn.ctx.get("batch_id"))
    if kind in ("return", "d7") and not batch_id:
        _no_batch_guidance(turn, "导出")
        return
    _do_export(turn, {"kind": kind, "batch_id": batch_id, "fmt": "xlsx"})


# ---------------------------------------------------------------------------
# Chat dispatch
# ---------------------------------------------------------------------------
def _h_state(turn: Turn, ent: dict, intent: str, text: str) -> None:
    batch_id = ent.get("batch_id") or (ent.get("missing_batches") or [None])[0]
    if not batch_id:
        _no_batch_guidance(turn, ACTION_LABELS.get(intent, intent))
        return
    turn.ctx["batch_id"] = batch_id
    if intent == "submit":
        _do_submit(turn, {"batch_id": batch_id})
        return
    if intent in ("lock", "relock"):
        payload: dict = {"batch_id": batch_id}
        strategy = ent.get("strategy")
        idx = ent.get("option_index")
        if strategy:
            payload["option_id"] = strategy
        elif idx is not None:
            payload["option_id"] = STRATEGIES[min(idx, 2)]
        elif ent.get("wants_recommended"):
            lp = turn.ctx.get("last_packing") or {}
            payload["option_id"] = lp.get("recommended") if lp.get("batch_id") == batch_id and lp.get("recommended") else "balanced"
        _do_lock(turn, payload, intent)
        return
    if intent == "plan":
        _do_transition(turn, {"batch_id": batch_id}, "plan")
        return
    if intent == "unlock":
        _do_transition(turn, {"batch_id": batch_id}, "unlock")
        return
    if intent == "request":
        ev = ent.get("evidence")
        if not ev:
            _request_needs_evidence(turn, batch_id)
            return
        _do_transition(turn, {"batch_id": batch_id, "evidence": ev}, "request")
        return
    if intent == "edit":
        q = _resolve_quantities(turn, batch_id, ent, text, intent="edit")
        if not q:
            _edit_guidance(turn, batch_id)
            return
        _do_transition(turn, {"batch_id": batch_id, "quantities": q}, "edit")
        return
    if intent == "feedback":
        q = _resolve_quantities(turn, batch_id, ent, text, intent="feedback")
        if not q:
            _feedback_guidance(turn, batch_id)
            return
        _do_transition(turn, {"batch_id": batch_id, "quantities": q}, "feedback")
        return


def _filter_quantities(turn: Turn, batch_id: int, q: dict) -> dict[str, int]:
    """Keep only line ids that really belong to this batch (never trust raw numbers)."""
    if not q:
        return {}
    b = turn.safe("batch_lock.batches", "校验行号", lambda db: batch_lock.batches(db, turn.role, batch_id), default=None)
    if not b:
        return {}
    ids = {str(x["line_id"]) for x in b.get("lines", [])}
    return {str(k): v for k, v in q.items() if str(k) in ids}


def _resolve_quantities(turn: Turn, batch_id: int, ent: dict, text: str, *, intent: str) -> dict[str, int]:
    """Resolve line_id->qty from explicit line_ids, 9-digit Item NBR (SKU), or '全部按原数回填'."""
    q = _filter_quantities(turn, batch_id, ent.get("quantities") or {})
    if q:
        return q
    sku_q = ent.get("sku_quantities") or {}
    wants_all_plan = intent == "feedback" and any(
        w in text for w in ("全部按", "按原数", "按计划", "完全一致", "原数量", "无差异", "按原单", "原单一致", "不变", "无变动")
    )
    if not sku_q and not wants_all_plan:
        return {}
    b = turn.safe("batch_lock.batches", "按车型匹配批次行", lambda db: batch_lock.batches(db, turn.role, batch_id), default=None)
    if not b:
        return {}
    lines = b.get("lines") or []
    if sku_q:
        po_filter = str(ent.get("po") or "")
        mapped: dict[str, int] = {}
        for sku, qty in sku_q.items():
            cands = [ln for ln in lines if str(ln.get("sku")) == str(sku)]
            if po_filter:
                po_cands = [ln for ln in cands if str(ln.get("po")) == po_filter]
                if po_cands:
                    cands = po_cands
            for ln in cands:
                mapped[str(ln["line_id"])] = int(qty)
        if mapped:
            return mapped
    if wants_all_plan:
        return {str(ln["line_id"]): int(ln["qty"]) for ln in lines}
    return {}


def _h_unknown(turn: Turn, ent: dict, text: str) -> None:
    role = turn.role
    turn.tag = C.TAG_BOTH
    prompts = C.suggested_for(role)
    summary = (
        "我是凤凰国际沃尔玛订单智能体（O-Agent）：不用找菜单和复杂按钮，你只需要按当前角色**直接发送表单（Excel / CSV）或直接用大白话吩咐我**。"
        "我覆盖收单异常校验、算柜/返表自动识别、D7 与系统 Revision Log 双阶跟进、预测要货单核销、BV 验货与水单双轨流转、"
        "反向流程（D7驳回重调 / PO取消联动 / OTIF保交期五步法）以及最终版 PO LIST 对接飞书看板。"
    )
    turn.cards.append(
        C.card(
            "receipt",
            "我可以帮你做什么",
            summary,
            badges=["O-Agent 对话指引", C.ROLE_LABEL[role]],
            metrics=[M("当前角色", C.ROLE_LABEL[role]), M("可直接对我说", len(prompts), "条")],
            actions=[],
        )
    )
    turn.assistant = (
        "我暂时没听懂这句话。你可以直接拖入表单，或直接说业务动作，例如「看看今日 7 类超期预警」「算一下 260 悦驰的柜子」「输出最终版 PO LIST 对接飞书」。"
    )
    turn.suggested = prompts


def _llm_route(turn: Turn, cfg: dict, ent: dict, local_intent: str) -> str:
    t0 = time.perf_counter()
    parsed, err, _payload = llm_client.classify(cfg, turn.role, local_intent, ent)
    ms = max(1, int((time.perf_counter() - t0) * 1000))
    if err or not parsed:
        turn.traces.append({"tool": "llm.external", "label": "外部 LLM 意图路由（失败，已优雅降级本地模式）", "status": "error", "elapsed_ms": ms})
        return local_intent
    cand = parsed.get("intent")
    if not isinstance(cand, str) or cand not in NL.INTENTS or cand in ("unknown",):
        turn.traces.append({"tool": "llm.external", "label": "外部 LLM 意图路由（返回无效，降级本地模式）", "status": "error", "elapsed_ms": ms})
        return local_intent
    if local_intent == "unknown":
        patch = parsed.get("entities") if isinstance(parsed.get("entities"), dict) else {}
        bid = _int_or_none(patch.get("batch_id"))
        if bid is not None and bid in turn.all_batch_ids():
            ent["batch_id"] = bid
            ent["batch_ids"] = [bid]
        turn.traces.append({"tool": "llm.external", "label": f"外部 LLM 意图路由 → {cand}（本地无法识别，采纳）", "status": "ok", "elapsed_ms": ms})
        return cand
    turn.traces.append({"tool": "llm.external", "label": "外部 LLM 意图路由（本地意图优先，LLM 确认）", "status": "ok", "elapsed_ms": ms})
    return local_intent


def _llm_polish(turn: Turn, cfg: dict, intent: str) -> None:
    if not turn.assistant or intent == "forecast":
        return
    if any(c.get("card_type") == "error" for c in turn.cards):
        return
    t0 = time.perf_counter()
    titles = [c.get("title", "") for c in turn.cards]
    text, _err, _payload = llm_client.polish(cfg, turn.role, intent, turn.assistant, titles)
    ms = max(1, int((time.perf_counter() - t0) * 1000))
    if text:
        turn.assistant = text
        turn.traces.append({"tool": "llm.external", "label": "外部 LLM 总结润色", "status": "ok", "elapsed_ms": ms})
    else:
        turn.traces.append({"tool": "llm.external", "label": "外部 LLM 润色（失败，已降级本地文案）", "status": "error", "elapsed_ms": ms})


def _dispatch_chat(turn: Turn, intent: str, ent: dict, text: str) -> None:
    if intent == "briefing":
        run_briefing(turn)
    elif intent == "reset_test_data":
        OA.handle_reset_test_data(turn)
    elif intent == "sla_warnings":
        OA.handle_sla_warnings(turn, ent)
    elif intent == "po_list":
        OA.handle_po_list(turn, ent, text)
    elif intent == "reject":
        OA.handle_reject(turn, ent, text, _no_batch_guidance)
    elif intent == "revlog_stage":
        OA.handle_revlog_stage(turn, ent, text, _no_batch_guidance)
    elif intent == "bv_flow":
        OA.handle_bv_flow(turn, ent, text, _no_batch_guidance)
    elif intent == "cancel_po":
        OA.handle_cancel_po(turn, ent, text, _no_batch_guidance)
    elif intent == "otif_delay":
        OA.handle_otif_delay(turn, ent, text, _no_batch_guidance)
    elif intent == "resolve_exc":
        OA.handle_resolve_exceptions(turn, ent, text)
    elif intent == "risk":
        _h_risk(turn, ent, text)
    elif intent == "revisions_mail":
        _h_mail(turn)
    elif intent == "exceptions":
        _h_exceptions(turn, ent)
    elif intent == "solve":
        _h_solve(turn, ent, text)
    elif intent in ("lock", "submit", "plan", "request", "unlock", "relock", "edit", "feedback"):
        _h_state(turn, ent, intent, text)
    elif intent == "inspect":
        _h_inspect(turn, ent)
    elif intent == "reverse":
        _run_reverse(turn, {"po": ent.get("po"), "sku": ent.get("sku"), "batch_id": ent.get("batch_id")})
    elif intent == "allocate":
        _h_allocate(turn, ent, text)
    elif intent == "virtual":
        _h_virtual(turn, ent, text)
    elif intent == "rcep":
        _h_rcep(turn, ent)
    elif intent == "forecast":
        _run_forecast(turn)
    elif intent == "tower":
        _h_tower(turn, ent)
    elif intent == "events":
        _h_events(turn, ent)
    elif intent in ("d7", "export"):
        _h_export(turn, ent, "d7" if intent == "d7" else None)
    elif intent == "batch":
        _h_batch(turn, ent)
    else:
        _h_unknown(turn, ent, text)


def run_chat(role: str, ctx: dict | None, message: str, *, attachment: dict | None = None, session_id: str = "", llm_cfg: dict | None = None) -> Turn:
    t = Turn(role, ctx, session_id)
    text = (message or "").strip()
    try:
        if attachment is not None:
            run_attachment(t, attachment, text)
            return t
        if not text:
            t.cards.append(
                C.error_card(
                    "请输入你想处理的事项",
                    "可以试试问「今天有什么急事待拍板」「帮我算一下 260 悦驰的柜子」「输出最终版 PO LIST 对接飞书」，或直接拖拽上传 Line Level / Revision Log / 工厂算柜返表 / PO List。",
                    badges=["空消息"],
                    actions=[],
                )
            )
            t.assistant = "请输入你想处理的事项。"
            t.tag = C.TAG_BOTH
            t.suggested = C.suggested_for(role)[:4]
            return t
        batches = t.safe("batch_lock.batches", "可见批次", lambda db: batch_lock.batches(db, role), default=[]) or []
        ent = NL.parse(text, t.all_batch_ids(), batches, t.ctx)
        ent["_text"] = text
        t.ent = ent
        intent = ent["intent"]
        if llm_cfg and llm_cfg.get("mode") == "external":
            intent = _llm_route(t, llm_cfg, ent, intent)
            ent["intent"] = intent
        try:
            _dispatch_chat(t, intent, ent, text)
        except HTTPException as e:
            _explain_error(t, e, intent=intent)
        if llm_cfg and llm_cfg.get("mode") == "external" and t.cards:
            _llm_polish(t, llm_cfg, intent)
    except HTTPException as e:
        _explain_error(t, e)
    except Exception as e:  # noqa: BLE001  # pragma: no cover - defensive
        t.cards.append(
            C.error_card(
                "处理未完成",
                f"处理你的消息时发生异常（{type(e).__name__}），未修改任何业务数据，请换一种说法重试。",
                badges=["内部异常"],
            )
        )
        t.assistant = "处理未完成，请换一种说法再试。"
        t.traces.append({"tool": "agent.brain", "label": "对话处理", "status": "error"})
    _finalize(t)
    return t


# ---------------------------------------------------------------------------
# Action dispatcher (POST /action)
# ---------------------------------------------------------------------------
def run_action(role: str, ctx: dict | None, session_id: str, action: str, payload: dict | None) -> Turn:
    t = Turn(role, ctx, session_id)
    payload = payload if isinstance(payload, dict) else {}
    handler = ACTION_HANDLERS.get(action) if isinstance(action, str) else None
    if handler is None:
        t.tag = C.TAG_A2
        t.cards.append(
            C.error_card(
                "不支持的操作",
                f"动作「{str(action)[:40]}」不在白名单内，未执行任何变更。可用动作：{', '.join(ACTION_HANDLERS)}。",
                badges=["白名单拦截"],
                actions=[],
            )
        )
        t.assistant = f"操作「{str(action)[:40]}」不在白名单内，未执行任何变更。"
        t.suggested = C.suggested_for(role)[:3]
        _finalize(t, action_reply=True)
        return t
    try:
        handler(t, payload)
    except HTTPException as e:
        _explain_error(t, e, payload=payload, action=action)
    except Exception as e:  # noqa: BLE001  # pragma: no cover - defensive
        t.cards.append(
            C.error_card(
                "操作未完成",
                f"处理动作「{action}」时发生异常（{type(e).__name__}），未修改任何业务数据，请重试。",
                badges=["内部异常"],
            )
        )
        t.assistant = "操作未完成，请稍后重试。"
        t.traces.append({"tool": f"action.{action}", "label": "动作执行", "status": "error"})
    _finalize(t, action_reply=True)
    return t


def _act_virtual(turn: Turn, payload: dict) -> None:
    _do_virtual(turn, payload)


ACTION_HANDLERS = {
    "plan": lambda t, p: _do_transition(t, p, "plan"),
    "submit": _do_submit,
    "reject": lambda t, p: OA.handle_reject(t, {"batch_id": _int_or_none(p.get("batch_id"))}, str(p.get("reason") or ""), _no_batch_guidance),
    "lock": lambda t, p: _do_lock(t, p, "lock"),
    "request": lambda t, p: _do_transition(t, p, "request"),
    "unlock": lambda t, p: _do_transition(t, p, "unlock"),
    "relock": lambda t, p: _do_lock(t, p, "relock"),
    "edit": lambda t, p: _do_transition(t, p, "edit"),
    "feedback": lambda t, p: _do_transition(t, p, "feedback"),
    "solve": _do_solve_action,
    "allocate": _do_allocate,
    "inspect": _do_inspect,
    "decide": _do_decide,
    "mail": lambda t, p: _h_mail(t, p),
    "export": _do_export,
    "virtual": _act_virtual,
}


# ---------------------------------------------------------------------------
# Session-backed entry points (used by router.py)
# ---------------------------------------------------------------------------
def _session_title(text: str, fallback: str = "新会话") -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    return (t[:30] + "…") if len(t) > 30 else (t or fallback)


def chat(role: str, session_id: str, message: str, attachment_id: str | None = None) -> dict:
    if session_id:
        sess = store.require_session(role, session_id)
    else:
        sess = store.create_session(role)
    session_id = sess["session_id"]
    ctx = dict(sess.get("context") or {})
    text = (message or "").strip()
    att = None
    if attachment_id:
        att = store.get_attachment(role, attachment_id)
        if att is None:
            raise HTTPException(404, "附件不存在或不属于当前角色")
    user_content = text
    if att is not None:
        user_content = (text + f"（附件：{att['filename']}）") if text else f"【附件】{att['filename']}"
    store.append_message(session_id, role, "user", user_content)
    llm_cfg = store.get_internal_config()
    t = run_chat(role, ctx, text, attachment=att, session_id=session_id, llm_cfg=llm_cfg)
    reply = t.reply()
    store.append_message(session_id, role, "assistant", reply["assistant_message"], reply=reply)
    title = _session_title(text or (f"附件 {att['filename']}" if att else "")) if sess["title"] in ("新会话", "", None) else None
    store.update_session(session_id, role, context=_persist_ctx(t.ctx), title=title)
    return reply


def upload(role: str, session_id: str, content: bytes, filename: str, batch_id: int | None = None, note: str = "") -> dict:
    if not content:
        raise HTTPException(422, "上传文件为空")
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(422, "文件过大，上限 20MB")
    if session_id:
        sess = store.require_session(role, session_id)
    else:
        sess = store.create_session(role)
    session_id = sess["session_id"]
    ctx = dict(sess.get("context") or {})
    text = (note or "").strip()
    store.append_message(session_id, role, "user", f"【上传附件】{filename}" + (f"：{text}" if text else ""))
    kind = "po_list" if batch_id is not None else _detect_kind(content, filename, None)
    meta = store.save_attachment(session_id=session_id, role=role, filename=filename, kind=kind, content=content)
    att = store.get_attachment(role, meta["attachment_id"])
    if batch_id is not None:
        att["batch_id_hint"] = batch_id
    llm_cfg = store.get_internal_config()
    t = run_chat(role, ctx, text, attachment=att, session_id=session_id, llm_cfg=llm_cfg)
    reply = t.reply()
    reply["attachment_id"] = meta["attachment_id"]
    store.append_message(session_id, role, "assistant", reply["assistant_message"], reply=reply)
    title = _session_title(f"上传 {filename}") if sess["title"] in ("新会话", "", None) else None
    store.update_session(session_id, role, context=_persist_ctx(t.ctx), title=title)
    return reply


def action(role: str, session_id: str, action_name: str, payload: dict | None) -> dict:
    if session_id:
        sess = store.require_session(role, session_id)
    else:
        sess = store.create_session(role)
    session_id = sess["session_id"]
    ctx = dict(sess.get("context") or {})
    payload = payload if isinstance(payload, dict) else {}
    label = ACTION_LABELS.get(action_name, str(action_name))
    bid = payload.get("batch_id")
    note = f"【动作】{label}" + (f" · 批次 {bid}" if bid is not None else "")
    store.append_message(session_id, role, "user", note)
    t = run_action(role, ctx, session_id, action_name, payload)
    reply = t.reply()
    store.append_message(session_id, role, "assistant", reply["assistant_message"], reply=reply)
    title = _session_title(note) if sess["title"] in ("新会话", "", None) else None
    store.update_session(session_id, role, context=_persist_ctx(t.ctx), title=title)
    return reply


def briefing(role: str) -> dict:
    t = Turn(role, {}, "")
    try:
        run_briefing(t)
    except HTTPException as e:
        _explain_error(t, e)
    except Exception as e:  # noqa: BLE001  # pragma: no cover - defensive
        t.cards.append(C.error_card("晨报加载失败", f"生成晨报时发生异常（{type(e).__name__}），请稍后重试。", badges=["内部异常"], actions=[]))
        t.assistant = "晨报加载失败，请稍后重试。"
    _finalize(t)
    r = t.reply()
    r["session_id"] = ""
    r["suggested_prompts"] = C.suggested_for(role)[:6]
    return r


_PERSIST_KEYS = (
    "batch_id",
    "last_packing",
    "last_revision",
    "last_conflict",
    "last_risk_id",
    "last_snapshot_id",
    "pending_po_list_att",
    "active_date_scope",
)


def _persist_ctx(ctx: dict) -> dict:
    out = {}
    for k in _PERSIST_KEYS:
        if k in ctx and ctx[k] is not None:
            out[k] = ctx[k]
    return out
