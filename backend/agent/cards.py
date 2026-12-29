"""Decision-card, action and reply builders shared by the agent brain."""

from __future__ import annotations

OPS = "ops_tang"
DOC_GAN = "doc_gan"
DOC_HE = "doc_he"
DOC = (DOC_GAN, DOC_HE)
MINI = "approver_mini"
FACT_YC = "factory_yc"
FACT_DF = "factory_df"
FACT = (FACT_YC, FACT_DF)
BOSS = "exec_boss"
ALL = (OPS, *DOC, MINI, *FACT, BOSS)

ROLES = ALL

ROLE_LABEL = {
    OPS: "业务运营",
    DOC_GAN: "自行车单证",
    DOC_HE: "锂电与禧玛诺单证",
    MINI: "锁单审批人",
    FACT_YC: "悦驰工厂",
    FACT_DF: "丹凤工厂",
    BOSS: "管理层",
}

FACTORY_CN = {"YC": "悦驰", "DF": "丹凤"}
MARKET_CN = {"US": "美国", "CA": "加拿大"}
CATEGORY_CN = {"BIKE": "自行车", "EBIKE": "锂电", "ACCESSORY": "配件", "SHIMANO": "禧玛诺"}
STATUS_CN = {
    "DRAFT": "草稿",
    "PLANNING": "规划中",
    "MINI_REVIEW": "待锁单审批",
    "LOCKED": "已锁单",
    "CHANGE_REQUESTED": "变更申请中",
    "UNLOCKED": "已解锁",
    "RELOCKED": "已重新锁定",
}
INSPECTION_CN = {"PASS": "通过", "FAIL": "不通过", "RECHECK": "复检", "PENDING": "待验货"}
RESULT_CN = {"PASS": "验货通过", "FAIL": "验货不通过", "RECHECK": "验货复检"}
EVENT_ACTION_CN = {
    "plan": "纳入规划",
    "submit": "提交锁单审批",
    "lock": "审批并锁单",
    "reject": "驳回D7退回重调",
    "request": "申请变更解锁",
    "unlock": "授权解锁",
    "relock": "重新锁定",
    "edit": "调整数量",
    "feedback": "工厂实装回填",
    "inspection": "验货登记",
    "bv_factory_ready": "工厂货好申请验货",
    "bv_book_bv": "预约BV验货",
    "bv_submit_payment": "单证提ERP验货付款",
    "bv_upload_slip": "单证已转付款水单",
    "bv_send_bv_invoice": "发水单给BV并催票",
    "bv_invoice_closed": "BV正式发票闭环",
    "revlog_submit": "已提系统Revision Log",
    "revlog_approve": "Revision Log终审通过",
    "cancel_requested": "申请取消PO(待审批)",
    "cancel_po": "PO已取消并冲回",
    "shortage_alert": "工厂上报缺料/交期预警",
    "vessel_check": "单证核查替代船期",
    "shipdate_delayed": "确认延期改船期",
    "po_list_sync": "最终版PO LIST同步飞书",
    "writeoff": "要货单核销",
    "virtual": "补录虚拟要货单",
    "decision": "风险拍板",
    "risk": "风险预置",
    "blocked": "锁版拦截",
}
FIELD_CN = {"qty": "数量", "ship_date": "船期", "delivery_date": "到店日"}

# Permission sets mirror backend.core.rbac / each core function.
ALLOW_SOLVE = (OPS, MINI, *DOC)
ALLOW_ALLOC = (OPS, MINI, *DOC)
ALLOW_WRITEOFF_READ = (OPS, MINI, BOSS, *DOC)
ALLOW_FORECAST = (OPS, MINI, BOSS)
ALLOW_MAIL = (OPS, MINI)
ALLOW_DECIDE = (MINI, BOSS)
ALLOW_D7 = (OPS, MINI, *DOC)
ALLOW_PLAN = (OPS, MINI)
ALLOW_LOCK = (OPS, MINI)
ALLOW_REQUEST = (OPS, *DOC)
ALLOW_INSPECT = (OPS,)
ALLOW_VIRTUAL = (OPS, *DOC)
ALLOW_EXCEPTIONS = (OPS, MINI, BOSS)
ALLOW_PO_LIST = (OPS, MINI, BOSS, *DOC)

TAG_A1 = "Agent 1 机密预测"
TAG_A2 = "Agent 2 执行风控"
TAG_BOTH = "双Agent协同"
TAGS = (TAG_A1, TAG_A2, TAG_BOTH)

# Suggested prompts for the home briefing — exactly six per role, permission filtered.
SUGGESTED_PROMPTS: dict[str, list[str]] = {
    OPS: [
        "看看今日 7 类超期预警",
        "拉一下邮箱最新的 Revision Log",
        "看看最近订单有什么异常和静默跳船期",
        "帮我算一下 260 悦驰的柜子",
        "输出最终版 PO LIST 对接飞书",
        "看看 75 天备料预测结论",
    ],
    DOC_GAN: [
        "帮我算一下丹凤 261 排柜方案",
        "查一下印尼产地证核销和缺口",
        "查一下 0130813954 对应的报关要货单号",
        "补录虚拟要货单 261 677770290 26 件 单号 V-0130813954",
        "登记 261 验货水单已付",
        "输出自行车最终版 PO LIST",
    ],
    DOC_HE: [
        "帮我算一下 260 悦驰的柜子",
        "帮我 260 核销要货单",
        "查一下印尼产地证核销和缺口",
        "登记 260 验货水单已付",
        "补录虚拟要货单 260 677619099 86 件 单号 V-0130813953",
        "输出锂电最终版 PO LIST",
    ],
    MINI: [
        "今天有什么急事待拍板",
        "审批并锁单 260",
        "不同意 260 方案退回重调",
        "生成 260 的 D7 修订表",
        "输出最终版 PO LIST 对接飞书",
        "看看 75 天备料预测和资金占用",
    ],
    FACT_YC: [
        "看看悦驰本厂的批次",
        "回填 260 实装数量",
        "260 货好申请验货",
        "260 缺料预计延期 5 天",
        "看看 260 批次走到哪个节点了",
        "导出 260 返表",
    ],
    FACT_DF: [
        "看看丹凤本厂的批次",
        "回填 261 实装数量",
        "261 货好申请验货",
        "261 缺料预计延期 5 天",
        "看看 261 批次走到哪个节点了",
        "导出 261 返表",
    ],
    BOSS: [
        "今天有什么急事待拍板",
        "看看今日 7 类超期预警",
        "输出最终版 PO LIST 全景汇总",
        "看看 75 天备料预测和资金占用",
        "查看全链路控制塔",
        "看看最近订单有什么异常",
    ],
}


def suggested_for(role: str) -> list[str]:
    return list(SUGGESTED_PROMPTS.get(role, SUGGESTED_PROMPTS[OPS]))


def M(label: str, value, unit: str | None = None, tone: str | None = None) -> dict:
    m: dict = {"label": label, "value": value if value is not None else "—"}
    if unit:
        m["unit"] = unit
    if tone:
        m["tone"] = tone
    return m


def A(
    action_id: str,
    label: str,
    style: str,
    endpoint_action: str,
    payload: dict,
    *,
    requires_role: str | None = None,
    role: str | None = None,
    allowed: tuple[str, ...] | None = None,
    canonical: str | None = None,
) -> dict:
    """Build a button action.

    - explicit ``requires_role`` is always emitted (single-role actions such as lock/unlock).
    - when ``allowed`` is given, ``requires_role`` is emitted only if the current role is not allowed.
    """
    if allowed is not None:
        requires_role = None if role in allowed else canonical
    a: dict = {
        "action_id": action_id,
        "label": label,
        "style": style,
        "endpoint_action": endpoint_action,
        "payload": payload,
    }
    if requires_role:
        a["requires_role"] = requires_role
    return a


def option(opt_id, label: str, summary: str, metrics: list[dict] | None = None, recommended: bool = False) -> dict:
    o: dict = {
        "id": str(opt_id),
        "label": label,
        "summary": summary,
        "metrics": metrics or [],
    }
    if recommended:
        o["recommended"] = True
    return o


def table(columns: list[tuple[str, str]], rows: list[dict]) -> dict:
    return {
        "columns": [{"key": k, "label": l} for k, l in columns],
        "rows": rows,
    }


def card(
    card_type: str,
    title: str,
    summary: str,
    *,
    badges: list[str] | None = None,
    metrics: list[dict] | None = None,
    options: list[dict] | None = None,
    table_data: dict | None = None,
    actions: list[dict] | None = None,
) -> dict:
    c: dict = {
        "card_type": card_type,
        "title": title,
        "summary": summary,
        "badges": list(badges or []),
        "metrics": list(metrics or []),
        "options": list(options or []),
        "actions": list(actions or []),
    }
    if table_data is not None:
        c["table"] = table_data
    return c


def error_card(
    title: str,
    summary: str,
    *,
    badges: list[str] | None = None,
    metrics: list[dict] | None = None,
    actions: list[dict] | None = None,
    table_data: dict | None = None,
) -> dict:
    return card(
        "error",
        title,
        summary,
        badges=badges,
        metrics=metrics,
        actions=actions,
        table_data=table_data,
    )


def drawer(tab: str, data: dict) -> dict:
    return {"tab": tab, "data": data}


def detail_drawer(title: str, table_data: dict | None = None) -> dict:
    return drawer("detail", {"title": title, "table": table_data or table([], [])})


def pct(rate: float | None, digits: int = 1) -> float:
    return round((rate or 0) * 100, digits)


def factory_cn(code: str | None) -> str:
    return FACTORY_CN.get(code or "", code or "—")


def status_cn(status: str | None) -> str:
    return STATUS_CN.get(status or "", status or "—")


def pct_metric(label: str, rate: float | None, tone: str | None = None) -> dict:
    return M(label, pct(rate), "%", tone)
