"""Zero-config Chinese NLU for the conversational supply-chain assistant.

Pure standard-library rule engine: intent classification + entity extraction.
No network, no API key. Designed around the phrasings sales/ops/factory staff
actually use ("算一下 260 悦驰的柜子", "就按第一个方案锁单", "把 260 申请解锁，
依据 RevLog:20261211-01", "导出 D7").
"""

from __future__ import annotations

import re

FULLWIDTH = str.maketrans("０１２３４５６７８９：＃－／，", "0123456789:#-/-")

FACTORY_CN = {"YC": "悦驰", "DF": "丹凤"}
FACTORY_ALIASES = {"悦驰": "YC", "yc": "YC", "丹凤": "DF", "df": "DF"}

INTENTS = (
    "briefing",
    "sla_warnings",
    "po_list",
    "risk",
    "revisions_mail",
    "revlog_stage",
    "exceptions",
    "resolve_exc",
    "reset_test_data",
    "solve",
    "lock",
    "reject",
    "submit",
    "plan",
    "request",
    "unlock",
    "relock",
    "edit",
    "feedback",
    "inspect",
    "bv_flow",
    "cancel_po",
    "otif_delay",
    "reverse",
    "allocate",
    "virtual",
    "rcep",
    "forecast",
    "tower",
    "events",
    "d7",
    "export",
    "batch",
    "help",
    "unknown",
)

# Intents that operate on "the batch we were just talking about" when the user
# does not name one explicitly (context carry-over).
CONTEXT_BATCH_INTENTS = {
    "lock",
    "reject",
    "submit",
    "plan",
    "request",
    "unlock",
    "relock",
    "edit",
    "feedback",
    "inspect",
    "bv_flow",
    "revlog_stage",
    "cancel_po",
    "otif_delay",
    "solve",
    "allocate",
    "virtual",
    "d7",
    "batch",
}

STRATEGY_WORDS = (
    ("均衡", "balanced"),
    ("均衡推荐", "balanced"),
    ("最小改动", "minimal_change"),
    ("最小变更", "minimal_change"),
    ("不变更", "minimal_change"),
    ("零改动", "minimal_change"),
    ("原单数量", "minimal_change"),
    ("存量全清", "clear_backlog"),
    ("清存量", "clear_backlog"),
    ("全清", "clear_backlog"),
)

UNIT_AFTER_NUMBER = (
    r"(?:天|日|周|个月|月|年|小时|分钟|个|件|箱|柜|台|套|元|万元|万|块|%|％|折|倍|公斤|kg|cm|米|m³|cbm|条|次|档|笔|位|家|辆|款)"
)

_CN_ORD = {"一": 1, "二": 2, "两": 2, "三": 3}


def _norm(text: str) -> str:
    return (text or "").translate(FULLWIDTH).strip()


def _mask(text: str) -> str:
    """Blank out spans that must never be read as a batch id (same length)."""
    t = text
    patterns = [
        r"\d{5,}",  # PO numbers, SKUs, dates
        r"\d+\.\d+",  # decimals such as 12.8
        r"(?:第|方案|选项|档位|档|批次?号?选择)\s*[0-9一二两三]+\s*(?:个|套|档|号)?",
        r"[0-9一二两三]+\s*" + UNIT_AFTER_NUMBER,
        r"[A-Za-z]+\d+",
        r"(?:行|line|line_id)\s*#?\d{3,5}",  # line ids, never batch ids
        r"\d{3,5}\s*(?:=|:|：|改成|改为|调成|调整为|调为|设为|数量为|实装(?:数量)?)\s*\d{1,5}",  # line_id -> qty
        r"(?:改成|改为|调成|调整为|调为|设为|实装(?:数量)?|数量为?)\s*(?:为|是|到)?\s*[:：]?\s*\d{1,5}",
        r"(?:库存|可用|现有)\s*[:：]?\s*\d{1,5}",
    ]
    for p in patterns:
        t = re.sub(p, lambda m: "¤" * len(m.group(0)), t)
    return t


def extract_batches(text: str, all_ids: set[int]) -> tuple[list[int], list[int]]:
    """Return (accepted ids in order of appearance, explicit ids not found in DB)."""
    masked = _mask(text)
    found: list[tuple[int, bool]] = []  # (number, explicit)

    def add(n_str: str, explicit: bool):
        try:
            n = int(n_str)
        except ValueError:
            return
        if not 1 <= n <= 9999:
            return
        for i, (old, was_explicit) in enumerate(found):
            if old == n:
                if explicit and not was_explicit:
                    found[i] = (old, True)
                return
        found.append((n, explicit))

    explicit_patterns = [
        r"(?:批次|batch)\s*[#:：]?\s*(\d{1,4})",
        r"#\s*(\d{1,4})(?!\d)",
        r"(?<![\dA-Za-z.])(\d{1,4})\s*号?\s*(?:批次|批(?!发|量|次))",
        r"(?:锁单|锁定|解锁|批准|驳回|不同意|退回|取消|确认|顺延|预约|诊断|登记|回填|核销|算一下|算下|帮我算|算柜|排柜|重算|导出|生成|查看|看看|提交|验货|控制塔|节点|柜子|核销单|补录|虚拟|要货单)\s*(?:一下|批次)?\s*[#:]?\s*(\d{1,4})(?![\d.])",
        r"(?:审批|送审|审核)\s*(?:mini|锁单)?\s*[#:]?\s*(\d{1,4})(?![\d.])",
        r"(?:把|将|给|帮)\s*[#]?\s*(\d{1,4})(?![\d.])",
    ]
    for p in explicit_patterns:
        for m in re.finditer(p, masked):
            for g in m.groups():
                if g:
                    add(g, True)

    soft_patterns = [
        r"(?i)(?<![\dA-Za-z.])(\d{1,4})\s*(?:的)?\s*(?:悦驰|丹凤|柜子|柜|排柜|装箱|方案|验货|货好|水单|缺料|延期|回填|实装|控制塔|节点|修订表|核销|锁|解锁|提交|审批|送审|退回|驳回|取消|预约|提|寄送|申请|转|转交|发|确认|完成|系统|报关|出运|装船|印尼|产地证|revision|revlog|bv|erp|d7|d9|船期|替代|全部|按原数|按计划|按原单)",
        r"(?<![\dA-Za-z.])(\d{1,4})\s*[/、,和与]\s*(\d{1,4})(?![\d.])",
        r"(?<![\dA-Za-z.])(\d{1,4})\s*(?:现在|目前|接下来|已经|当前|怎么样|状态|进度|已提|水单|已查|已付|已发|已收|已回|全部)",
        r"(?:^|[\s，,、：:])(\d{1,4})\s*$",
    ]
    for p in soft_patterns:
        for m in re.finditer(p, masked):
            for g in m.groups():
                if g:
                    add(g, False)

    accepted: list[int] = []
    missing: list[int] = []
    for n, explicit in found:
        if n in all_ids:
            accepted.append(n)
        elif explicit:
            missing.append(n)
    return accepted, missing


def extract_po(text: str) -> str | None:
    m = re.search(r"(?:PO|po|采购单|订单号?)\s*[#:：No.]*\s*(0\d{7,11})\b", text)
    if m:
        return m.group(1)
    m = re.search(r"(?<![\dA-Za-z\-])(0\d{9})(?!\d)", text)
    return m.group(1) if m else None


def extract_skus(text: str) -> list[str]:
    out = []
    for m in re.finditer(r"(?<!\d)([1-9]\d{8})(?!\d)", text):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


def extract_factory(text: str) -> str | None:
    low = text.lower()
    if "悦驰" in text or re.search(r"\byc\b", low):
        return "YC"
    if "丹凤" in text or re.search(r"\bdf\b", low):
        return "DF"
    return None


def extract_category(text: str) -> str | None:
    up = text.upper()
    if "锂电" in text or "电助力" in text or "EBIKE" in up:
        return "EBIKE"
    if "自行车" in text or "单车" in text or re.search(r"(?<!E)\bBIKE\b", up):
        return "BIKE"
    if "配件" in text or "禧玛诺" in text or "SHIMANO" in up or "ACCESSORY" in up:
        return "ACCESSORY"
    return None


_PORT_WORDS = (
    ("休斯顿", "HOUSTON"),
    ("休斯敦", "HOUSTON"),
    ("斯泰茨伯勒", "STATESBORO"),
    ("埃尔伍德", "ELWOOD"),
    ("艾尔伍德", "ELWOOD"),
    ("萨凡纳", "SAVANNAH"),
    ("纽约", "NEW YORK"),
    ("洛杉矶", "LOS ANGELES"),
    ("长滩", "LONG BEACH"),
    ("西雅图", "SEATTLE"),
)


def extract_port(text: str, known_ports: list[str] | None = None) -> str | None:
    up = text.upper()
    for cn, token in _PORT_WORDS:
        if cn in text:
            return token
    for port in known_ports or []:
        token = str(port).split("-")[0].upper()
        if token and token in up:
            return token
    return None


def extract_delay(text: str) -> int | None:
    for p in (
        r"(?:延期|延迟|延误|顺延|推后|晚|延后|推迟)\s*(\d{1,3})\s*天",
        r"(\d{1,3})\s*天\s*(?:延期|延迟|延误|顺延|推后|延后|推迟)",
        r"拆柜重算\s*(\d{1,3})\s*天",
        r"(\d{1,3})\s*天\s*(?:后)?\s*(?:拆柜|重算|重排|顺延|发运|开船)",
    ):
        m = re.search(p, text)
        if m:
            n = int(m.group(1))
            if 0 < n <= 365:
                return n
    return None


def extract_port_fee(text: str) -> float | None:
    m = re.search(r"(?:港口费|换港费|额外费用|port_fee)\s*[:：]?\s*(\d+(?:\.\d+)?)", text)
    return float(m.group(1)) if m else None


def extract_inventory(text: str) -> dict[str, int]:
    inv: dict[str, int] = {}
    for m in re.finditer(
        r"([1-9]\d{8})[^\d]{0,10}?(?:库存|可用|现有|可发)\s*[:：]?\s*(\d{1,5})", text
    ):
        inv[m.group(1)] = int(m.group(2))
    for m in re.finditer(
        r"(?:库存|可用|现有)\s*[:：]?\s*([1-9]\d{8})\s*[:：]?\s*(\d{1,5})\s*件?", text
    ):
        inv.setdefault(m.group(1), int(m.group(2)))
    return inv


def extract_option_selection(text: str) -> tuple[int | None, str | None, bool]:
    """Return (zero-based ordinal index, strategy name, wants_recommended)."""
    idx: int | None = None
    strategy: str | None = None
    recommended = bool(re.search(r"(按|用|选|采用|就按)?\s*推荐(方案|的|那一?套|方案)?", text))
    m = re.search(r"(?:第|方案|选项|选|按|就按|采用|要)\s*([一二两三1-3])\s*(?:个|套|档|号)?", text)
    if m:
        raw = m.group(1)
        num = int(raw) if raw.isdigit() else _CN_ORD.get(raw)
        if num and 1 <= num <= 3:
            idx = num - 1
    if idx is None:
        m = re.search(r"(?:方案|选项)\s*([1-3])(?!\d)", text)
        if m:
            idx = int(m.group(1)) - 1
    for word, strat in STRATEGY_WORDS:
        if word in text:
            strategy = strat
            break
    return idx, strategy, recommended and idx is None and strategy is None


def extract_evidence(text: str) -> str | None:
    m = re.search(r"(?i)(revlog|d7)\s*[:：#\-]?\s*([A-Za-z0-9][A-Za-z0-9_\-]*)", text)
    if not m:
        return None
    prefix = "RevLog" if m.group(1).lower() == "revlog" else "D7"
    return f"{prefix}:{m.group(2)}"


def extract_inspection_result(text: str) -> str | None:
    up = text.upper()
    if "复检" in text or "重检" in text or "RECHECK" in up or "再次验货" in text:
        return "RECHECK"
    if (
        "不通过" in text
        or "未通过" in text
        or "没通过" in text
        or "不合格" in text
        or "FAIL" in up
        or "失败" in text
    ):
        return "FAIL"
    if "通过" in text or "合格" in text or "PASS" in up or "验货ok" in text.lower():
        return "PASS"
    return None


def extract_quantities(text: str, line_ids: set[str] | None = None) -> dict[str, int]:
    """Parse '1055=84' / '行 1055 改成 84' / '1055 实装 84'. When line_ids is given, restrict to them."""
    out: dict[str, int] = {}
    patterns = [
        r"(?<![\d.])(\d{3,5})(?!\d)\s*(?:=|:|：|改成|改为|调成|调整为|调为|设为|数量为|实装(?:数量)?(?:为)?)\s*(\d{1,5})(?!\d)",
        r"(?:行|line|line_id)\s*#?(\d{3,5})(?!\d)\s*(?:数量|实装(?:数量)?)?\s*[:：=]?\s*(\d{1,5})(?!\d)",
        r"(?<![\d.])(\d{3,5})(?!\d)\s*[:：=]\s*(\d{1,5})(?!\d)",
    ]
    for p in patterns:
        for m in re.finditer(p, text):
            lid, qty = m.group(1), m.group(2)
            if (line_ids is None or lid in line_ids) and int(qty) >= 0:
                out[lid] = int(qty)
    return out


def extract_sku_quantities(text: str) -> dict[str, int]:
    """Allow users to specify quantities by 9-digit Walmart Item/SKU (no need to know internal line_id)."""
    out: dict[str, int] = {}
    patterns = [
        r"(?<!\d)([1-9]\d{8})(?!\d)[^\d]{0,10}?(?:=|改成|改为|调成|调整为|调为|设为|数量为|实装(?:数量)?(?:为)?)\s*[:：]?\s*(\d{1,5})(?!\d)",
        r"(?<!\d)([1-9]\d{8})(?!\d)\s*[:：=]\s*(\d{1,5})(?!\d)",
    ]
    for p in patterns:
        for m in re.finditer(p, text):
            out[m.group(1)] = int(m.group(2))
    return out


def extract_lwh_and_cbm(text: str) -> tuple[tuple[float, float, float] | None, float | None]:
    """Extract L*W*H (cm) such as '160x27x87' / '160*27*87' / '160×27×87' or unit_cbm '0.38'."""
    m = re.search(
        r"(?<!\d)(\d{1,3}(?:\.\d+)?)\s*[*xX×]\s*(\d{1,3}(?:\.\d+)?)\s*[*xX×]\s*(\d{1,3}(?:\.\d+)?)(?:\s*(?:cm|厘米))?",
        text,
    )
    if m:
        return (float(m.group(1)), float(m.group(2)), float(m.group(3))), None
    mc = re.search(r"(?:体积|cbm|CBM)\s*(?:改成|改为|设为|为|=|:|：)?\s*(0\.\d{2,4}|[12]\.\d{1,4})", text)
    if mc:
        return None, float(mc.group(1))
    return None, None


def extract_export_kind(text: str) -> str:
    low = text.lower()
    if "po list" in low or "polist" in low or "po_list" in low or "最终版" in text:
        return "po_list"
    if "静默" in text and ("样表" in text or "测试" in text or "比对表" in text or "试跑" in text):
        return "silent_diff_orders"
    if ("变更" in text or "异常场景" in text) and ("试跑" in text or "样表" in text or "测试" in text):
        return "change_orders"
    if "试跑" in text or "样表" in text or "测试样单" in text:
        return "sample_orders"
    if "异常" in text or "报错单" in text:
        return "exceptions"
    if "d7" in low or "修订表" in text:
        return "d7"
    if "报关" in text or "清关" in text or "customs" in low:
        return "customs"
    return "return"


def _has(text: str, *words: str) -> bool:
    return any(w in text for w in words)


def _looks_like_batch_query(text: str) -> bool:
    return bool(
        re.search(
            r"(?:批次|batch)\s*[#:：]?\s*\d|本厂|我的批次|批次列表|所有批次|全部批次|批次明细|批次信息|看看.*批次|查看.*批次|待处理批次|哪些批次|批次状态|状态",
            text,
        )
    )


def classify_intent(text: str, ent: dict) -> str:
    low = text.lower()

    def has(*ws):
        return _has(low, *ws)

    # ---- 0. Admin clean reset (clear transactional test data, keep master data) --
    if has("清空测试数据", "清除测试数据", "重置测试数据", "清理测试数据", "清空订单数据", "清空订单测试数据") or (
        has("清空", "清除", "重置") and has("测试数据", "测试订单", "演示数据")
    ):
        return "reset_test_data"

    # ---- 0b. Final PO LIST & Feishu Kanban integration ------------------
    if not has("核销", "重核", "拆柜") and (
        has("po list", "polist", "po_list", "最终版po", "最终po", "对接飞书", "飞书看板", "同步飞书", "推到飞书")
        or (has("最终版", "总表") and has("po", "订单", "飞书"))
    ):
        return "po_list"

    # ---- 1. batch state machine & reverse/forward write actions ---------
    if has("取消po", "取消 po", "po取消", "po 取消", "取消订单", "订单取消", "取消批次", "通知取消", "批准取消", "确认取消"):
        return "cancel_po"
    if has("不同意", "驳回", "退回重调", "退回规划", "打回重算", "拒绝锁单", "不批"):
        return "reject"
    if has("重新锁", "重新锁定", "relock", "再锁单", "再次锁单", "重新加锁"):
        return "relock"
    if has("申请解锁", "申请变更", "开变更单", "发起解锁", "申请开锁", "发起变更", "变更申请", "申请重新打开"):
        return "request"
    if has("批准解锁", "授权解锁", "同意解锁", "批准开锁", "解锁", "unlock"):
        return "unlock"
    if has("提交") and has("审批", "审核", "mini", "复审", "送审", "锁单"):
        return "submit"
    if (ent.get("_batch_explicit") or not has("查看", "看看", "有哪些", "待审批", "待锁单", "列表")) and has(
        "锁单", "锁定", "审批并锁", "审批通过", "批准锁单", "同意锁", "lock"
    ):
        return "lock"
    if ent.get("_batch_explicit") and has("审批", "批一下") and not has("提交", "拍板", "审阅"):
        return "lock"
    if has("纳入规划", "转入规划", "开始规划", "进入规划", "送去规划", "转为规划", "进入排柜"):
        return "plan"
    if has("回填", "实装", "工厂实报"):
        return "feedback"
    if (
        (has("箱规", "长宽高", "cbm", "体积") and (ent.get("lwh_cm") or ent.get("unit_cbm") or has("修正", "修改", "改成", "改为")))
        or has(
            "异常怎么办",
            "提示异常怎么办",
            "提示了异常",
            "怎么处理异常",
            "怎么处理这些异常",
            "处理这些异常",
            "处理异常",
            "解决异常",
            "买手异常报错",
            "异常报错邮件",
            "生成报错邮件",
            "买手报错",
            "放行异常",
            "并行放行",
            "并行算柜",
            "解除阻断",
            "放行阻断",
        )
        or (has("放行") and has("po", "异常", "算柜", "阻断", "错配"))
    ):
        return "resolve_exc"
    if has("修改数量", "改数量", "调整数量", "编辑数量", "数量调整") or (
        has("改成", "改为", "调整为", "调成") and (ent.get("quantities") or ent.get("sku_quantities"))
    ):
        return "edit"

    # ---- 1b. Manual §7 BV booking / payment slip / invoice dual-track ---
    if (
        has(
            "水单",
            "催票",
            "催发票",
            "催bv",
            "bv发票",
            "bv付款",
            "bv 付款",
            "验货发票",
            "验货账单",
            "验货付款",
            "提erp",
            "erp付款",
            "erp 付款",
            "付款申请",
            "预约bv",
            "预约 bv",
            "预约验货",
            "验货预约",
            "货好",
            "货已备好",
            "申请验货",
            "发验货表",
        )
        or (has("预约") and has("bv", "验货"))
        or (has("付款") and has("bv", "erp", "验货"))
    ):
        return "bv_flow"
    if has("验货", "质检", "验厂", "inspect"):
        return "inspect"

    # ---- 2. inbox / revision log dual-stage / exceptions / SLA ----------
    if has("邮箱", "邮件", "收件") and has("revision", "revlog", "修订", "拉", "抓", "收", "同步", "最新", "mail"):
        return "revisions_mail"
    if has("revision log", "revlog", "修订日志", "修订记录") and has("拉", "抓", "收", "邮箱", "最新", "同步", "导入"):
        return "revisions_mail"
    if has("拉取", "拉一下", "抓取") and has("邮箱", "邮件", "修订", "revision", "revlog"):
        return "revisions_mail"
    if has(
        "已提revlog",
        "已提 revlog",
        "已提revision log",
        "已提 revision log",
        "提交revision log",
        "提交 revision log",
        "ansumwi",
        "raksha",
        "终审通过",
    ) or (has("revision log", "revlog") and has("已提", "终审", "系统提交", "登记")):
        return "revlog_stage"
    if has("超期预警", "7类预警", "7 类预警", "七类预警", "今日预警", "有哪些预警", "下单预警", "算柜超时", "邮件超时", "close date", "关单日", "等谁回复", "卡在哪"):
        return "sla_warnings"
    if has("异常", "静默", "跳船", "跳期", "例外", "exception", "双源比对", "订单扫描") and not has("导出", "下载"):
        return "exceptions"

    # ---- 3. certificates / virtual / reverse / allocate ------------------
    if has("产地证", "rcep", "原产地", "东盟证"):
        return "rcep"
    if has("虚拟"):
        return "virtual"
    if (has("d7") or has("修订表")) and not has("依据", "不同意", "驳回", "延期"):
        return "d7"
    if has("导出", "下载", "导出表", "download"):
        return "export"
    if has("反查", "核销记录", "要货单号", "对应的要货", "对应的报关", "对应要货", "reverse") or (
        has("报关") and not has("导出", "下载", "清单")
    ) or (has("查") and has("要货单")):
        return "reverse"
    if has("核销", "allocate", "冲红"):
        return "allocate"

    # ---- 4. prediction (Agent 1) ---------------------------------------
    if has("备料", "预测", "资金占用", "三档", "forecast", "75天", "75 天", "要货决策", "备料方案"):
        return "forecast"

    # ---- 5. packing solver (check before OTIF delay so "延期5天拆柜重算" -> solve)
    if has("算柜", "排柜", "算一下", "算下", "帮我算", "试算", "重算", "拆柜", "返表", "柜子", "装箱", "solve") or re.search(r"算.{0,6}柜", low):
        return "solve"

    # ---- 5b. Manual §12.4/12.5 OTIF delay & shortage & vessel check -----
    if not has("甩柜", "拍板") and (
        has(
            "缺料",
            "物料延期",
            "赶不上",
            "来不及",
            "替代船期",
            "其他船期",
            "保期船期",
            "查船期",
            "otif",
            "延期风险",
            "交期风险",
            "要延期",
            "想延期",
            "走d7延期",
            "改船期",
            "确认延期",
            "顺延船期",
            "船期顺延",
            "船期改到",
            "船期改为",
            "船期延后",
        )
        or (has("船期") and (ent.get("delay_days") or ent.get("new_ship_date")))
    ):
        return "otif_delay"

    # ---- 6. control tower / feishu events -------------------------------
    if has("节点", "控制塔", "走到哪", "到哪了", "到哪个", "进度", "链路", "tower", "怎么样", "到哪", "确认出运", "出运完成", "已出运", "装船完成", "已装船"):
        return "tower"
    if has("飞书", "推送", "协同动态", "事件记录", "events", "通知记录"):
        return "events"

    # ---- 7. briefing / risk ---------------------------------------------
    if has("晨报", "简报", "早报", "今天", "今日", "待办", "急事", "总览", "概览", "全局", "态势", "管理层", "待审批", "待锁单", "早上好", "待拍板事项", "有什么待拍板", "briefing"):
        return "briefing"
    if has("甩柜", "风险", "拍板", "决策", "怎么办", "怎么处理", "如何处置", "risk"):
        return "risk"

    # ---- 8. batch overview & date-scoped PO inspection --------------------
    if ent.get("date_scope") and not has("导出", "下载", "船期", "顺延", "延期") and has(
        "po", "订单", "新单", "分析", "校验", "检查", "扫描", "只看", "仅看", "看看", "查看"
    ):
        return "exceptions"
    if _looks_like_batch_query(text):
        return "batch"

    if has("帮助", "你能做什么", "怎么用", "功能介绍", "hello", "你好", "hi") or low in ("help", "?", "？"):
        return "help"
    return "unknown"


def extract_iso_date(text: str) -> str | None:
    m = re.search(r"(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)", text)
    return m.group(1) if m else None


def extract_date_scope(text: str) -> dict | None:
    """Extract PO Create Date filter from natural Chinese/numeric text (e.g. '12月23日', '2026-12-23', '12.16-12.23', '12月16日之后', '最新日期')."""
    if not text:
        return None
    t = _norm(text)
    low = t.lower()
    # Ignore ship-date modification commands ("船期改到 2027-04-02") unless explicitly mentioning PO/下单/create/异常/校验
    if any(w in low for w in ("船期改", "改船期", "顺延船期", "船期顺延", "船期延后")) and not any(
        w in low for w in ("异常", "校验", "create", "下单")
    ):
        return None
    if any(w in low for w in ("全部异常", "全局异常", "所有异常", "全表异常", "取消日期筛选")):
        return None

    def _valid_ymd(y_s: str | None, m_s: str, d_s: str) -> list[int | None] | None:
        yr = int(y_s) if y_s else None
        mo, dy = int(m_s), int(d_s)
        if not (1 <= mo <= 12 and 1 <= dy <= 31):
            return None
        return [yr, mo, dy]

    # 1. Explicit date range: "2026-12-16到2026-12-23", "12月16日-12月23日", "12.16~12.23"
    rng_pat = (
        r"(?<!\d)(?:(20\d{2})\s*[年\-/.])?\s*(1[0-2]|0?[1-9])\s*[月\-/.]\s*(3[01]|[12]\d|0?[1-9])\s*[日号]?"
        r"\s*(?:到|至|~|～|—)\s*"
        r"(?:(20\d{2})\s*[年\-/.])?\s*(1[0-2]|0?[1-9])\s*[月\-/.]\s*(3[01]|[12]\d|0?[1-9])\s*[日号]?(?!\d)"
    )
    m = re.search(rng_pat, t)
    if not m:
        # Also allow "12月16日-12月23日" or "12.16-12.23" with hyphen between two MD expressions
        rng_pat2 = (
            r"(?<!\d)(?:(20\d{2})\s*年)?\s*(1[0-2]|0?[1-9])\s*(?:月|\.)\s*(3[01]|[12]\d|0?[1-9])\s*[日号]?"
            r"\s*-\s*"
            r"(?:(20\d{2})\s*年)?\s*(1[0-2]|0?[1-9])\s*(?:月|\.)\s*(3[01]|[12]\d|0?[1-9])\s*[日号]?(?!\d)"
        )
        m = re.search(rng_pat2, t)
    if m:
        s_ymd = _valid_ymd(m.group(1), m.group(2), m.group(3))
        e_ymd = _valid_ymd(m.group(4) or m.group(1), m.group(5), m.group(6))
        if s_ymd and e_ymd:
            return {"mode": "range", "start": s_ymd, "end": e_ymd, "raw": m.group(0).strip()}

    # 2. Single date with Chinese 月/日, ISO YYYY-MM-DD / YYYY/MM/DD, or MM/DD / MM.DD
    single_candidates: list[tuple[int, int, list[int | None], str]] = []
    for pat, needs_ctx in (
        (r"(?<!\d)(?:(20\d{2})\s*年\s*)?(1[0-2]|0?[1-9])\s*月\s*(3[01]|[12]\d|0?[1-9])\s*[日号]?(?!\d)", False),
        (r"(?<!\d)(20\d{2})\s*[\-/.]\s*(1[0-2]|0?[1-9])\s*[\-/.]\s*(3[01]|[12]\d|0?[1-9])(?!\d)", False),
        (r"(?<![\dA-Za-z.])()(1[0-2]|0?[1-9])\s*/\s*(3[01]|[12]\d|0?[1-9])(?![\d/])", True),
        (r"(?<![\dA-Za-z.])()(1[0-2]|0?[1-9])\.(3[01]|[12]\d|0?[1-9])(?![\d.]|\s*(?:cbm|m3|m³|cm|kg|%|万|元|倍))", True),
    ):
        if needs_ctx and not any(w in low for w in ("po", "订单", "异常", "校验", "分析", "下单", "create", "只看", "仅看")):
            continue
        for sm in re.finditer(pat, t, flags=re.I):
            ymd = _valid_ymd(sm.group(1) or None, sm.group(2), sm.group(3))
            if ymd:
                single_candidates.append((sm.start(), sm.end(), ymd, sm.group(0).strip()))
        if single_candidates:
            break

    if single_candidates:
        st_i, ed_i, ymd, raw_s = single_candidates[0]
        after_txt = t[ed_i : ed_i + 8]
        before_txt = t[max(0, st_i - 6) : st_i]
        if re.match(r"^\s*(?:及)?(?:以后|之后|以来|起|往后)", after_txt) or "从" in before_txt or "自" in before_txt:
            return {"mode": "since", "start": ymd, "raw": raw_s}
        if (re.match(r"^\s*(?:及)?(?:以前|之前|为止)", after_txt) or "截至" in before_txt) and not any(
            w in low for w in ("只看", "只分析", "仅看", "仅分析", "只校验")
        ):
            return {"mode": "until", "end": ymd, "raw": raw_s}
        return {"mode": "exact", "date": ymd, "raw": raw_s}

    # 3. Month scope: "2026年12月的PO", "12月份PO异常"
    mm = re.search(r"(?<!\d)(?:(20\d{2})\s*年\s*)?(1[0-2]|0?[1-9])\s*月(?:份)?(?!\s*\d)", t)
    if mm and any(w in low for w in ("po", "订单", "异常", "校验", "分析", "下单")):
        yr = int(mm.group(1)) if mm.group(1) else None
        return {"mode": "month", "month": [yr, int(mm.group(2))], "raw": mm.group(0).strip()}

    # 4. Latest PO Create Date keywords ("最新日期的PO", "最新一批PO异常", "最后一天PO")
    if any(
        w in low
        for w in ("最新日期", "最新一天", "最后一天", "最新下单", "最新一批", "最新po", "最新的po", "新下的po", "新下po", "新增po", "当天的po")
    ):
        return {"mode": "latest", "raw": "最新下单日"}
    return None


def parse(
    message: str,
    all_batch_ids: set[int],
    visible_batches: list[dict] | None = None,
    context: dict | None = None,
    line_ids: set[str] | None = None,
) -> dict:
    """Parse a Chinese user utterance into {intent, entities, ...}."""
    text = _norm(message)
    context = context or {}
    visible_batches = visible_batches or []
    batch_ids, missing = extract_batches(text, all_batch_ids)
    lwh_cm, unit_cbm = extract_lwh_and_cbm(text)
    date_scope = extract_date_scope(text)
    clear_date_scope = any(w in text.lower() for w in ("全部异常", "全局异常", "所有异常", "全表异常", "取消日期筛选"))
    ent: dict = {
        "batch_ids": batch_ids,
        "missing_batches": missing,
        "batch_id": batch_ids[0] if batch_ids else None,
        "po": extract_po(text),
        "skus": extract_skus(text),
        "sku": (extract_skus(text) or [None])[0],
        "factory": extract_factory(text),
        "category": extract_category(text),
        "delay_days": extract_delay(text),
        "new_ship_date": extract_iso_date(text),
        "date_scope": date_scope,
        "clear_date_scope": clear_date_scope,
        "port_fee": extract_port_fee(text),
        "inventory": extract_inventory(text),
        "result": extract_inspection_result(text),
        "evidence": extract_evidence(text),
        "option_index": None,
        "strategy": None,
        "wants_recommended": False,
        "quantities": extract_quantities(text, line_ids),
        "sku_quantities": extract_sku_quantities(text),
        "lwh_cm": lwh_cm,
        "unit_cbm": unit_cbm,
        "port": extract_port(text, [str(b.get("key", "")).split(":")[2] for b in visible_batches if b.get("key")]),
    }
    ent["_batch_explicit"] = bool(batch_ids) or bool(missing)
    idx, strategy, recommended = extract_option_selection(text)
    ent["option_index"], ent["strategy"], ent["wants_recommended"] = idx, strategy, recommended
    if ent["port_fee"] is None and ent["delay_days"]:
        ent["port_fee"] = 0.0

    intent = classify_intent(text, ent)

    # Factory -> batch inference (e.g. "算一下悦驰的柜子" -> the active YC batch).
    if not ent["batch_id"] and not missing and ent["factory"]:
        candidates = [
            b
            for b in visible_batches
            if b.get("factory") == ent["factory"]
            and b.get("status") in ("MINI_REVIEW", "PLANNING", "UNLOCKED", "LOCKED", "CHANGE_REQUESTED", "RELOCKED")
        ]
        candidates.sort(key=lambda b: (0 if b.get("status") == "MINI_REVIEW" else 1, -int(b.get("batch_id", 0))))
        if candidates:
            ent["batch_id"] = candidates[0]["batch_id"]
            ent["batch_ids"] = [ent["batch_id"]]
            ent["factory_inferred"] = True

    # Context carry-over for batch-scoped intents.
    if (
        intent in CONTEXT_BATCH_INTENTS
        and not ent["batch_id"]
        and not missing
        and context.get("batch_id")
    ):
        ent["batch_id"] = context["batch_id"]
        ent["batch_ids"] = [ent["batch_id"]]
        ent["batch_from_context"] = True

    ent["intent"] = intent
    return ent
