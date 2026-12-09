"""Sanitized AI Gateway: strips commercial pricing/credentials before optional LLM calls, with deterministic fallbacks."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.config import settings

SENSITIVE_KEY_TOKENS = (
    "fob",
    "net_fob",
    "store_cost",
    "cost",
    "price",
    "invoice",
    "开票价",
    "报关价",
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "api_key",
    "phone",
    "mobile",
)

_SECRET_TEXT_PATTERNS = [
    (re.compile(r"(?i)(password|passwd|pwd|token|secret)\s*[:=：]\s*\S+"), r"\1: [REDACTED]"),
    (re.compile(r"(?i)(net\s*fob|fob|store\s*cost|unit\s*cost|invoice\s*price|开票价|报关价|采购价)\s*[:=：]?\s*[\$￥¥]?\s*\d[\d,]*(?:\.\d+)?"), r"\1: [PRICE_REDACTED]"),
    (re.compile(r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d{9}(?!\d)"), "[PHONE_REDACTED]"),
    (re.compile(r"\b[A-Za-z]{2,16}@20\d{6}\b"), "[CREDENTIAL_REDACTED]"),
]


def sanitize_text(text: str) -> str:
    cleaned = text
    for pattern, repl in _SECRET_TEXT_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def sanitize_payload(data: Any) -> Any:
    """Recursively strip forbidden pricing, cost, credential, and phone fields."""
    if isinstance(data, dict):
        result: dict[str, Any] = {}
        for k, v in data.items():
            low = str(k).lower()
            if any(tok in low for tok in SENSITIVE_KEY_TOKENS):
                result[k] = "[REDACTED]"
            else:
                result[k] = sanitize_payload(v)
        return result
    if isinstance(data, list):
        return [sanitize_payload(item) for item in data]
    if isinstance(data, str):
        return sanitize_text(data)
    return data


def parse_nl_container_instruction(instruction: str, known_ports: list[dict[str, str]]) -> dict[str, Any]:
    """Translate natural-language adjustment prompt into structured solver parameter overrides.

    Uses sanitized deterministic parsing so operations stay reliable and auditable without requiring an external LLM key.
    """
    safe_text = sanitize_text(instruction)
    up = safe_text.upper()
    overrides: dict[str, Any] = {}
    notes: list[str] = []

    if "纯CBM" in safe_text or "BOOKING" in up or "68方" in safe_text:
        overrides["capacity_mode"] = "BOOKING_CBM"
        notes.append("切换容量模式为 BOOKING_CBM（纯订舱立方）")
    elif "满柜系数" in safe_text or "标准装柜" in safe_text or "RATIO" in up:
        overrides["capacity_mode"] = "STD_LOAD_RATIO"
        notes.append("切换容量模式为 STD_LOAD_RATIO（标准化满柜系数）")

    if "不按排" in safe_text or "取消按排" in safe_text:
        overrides["prefer_row_multiples"] = False
        notes.append("关闭按排整数倍偏好")
    elif "按排" in safe_text:
        overrides["prefer_row_multiples"] = True
        notes.append("开启 1.5D 按排整数倍偏好")

    if "清存量" in safe_text or "含已SETTLE" in up or "已排定" in safe_text:
        overrides["include_settled"] = True
        notes.append("允许纳入已 Settle 订单（如改动将提示出具彩贴联络函）")

    # Lock event codes mentioned alongside 保/锁/不动
    locked: list[str] = []
    for code in ("BIKMOD", "OLLNCH", "DISPLY", "CYBR", "OLCYBR", "POSREP", "OLREP"):
        if code in up and any(w in safe_text for w in ("保", "锁", "不动", "固定", "LOCK")):
            locked.append(code)
    if locked:
        overrides["extra_locked_event_codes"] = locked
        notes.append(f"锁定事件码：{', '.join(locked)}")

    # Ship window override (e.g. "船期跨度21天")
    m_win = re.search(r"船期(?:跨度|窗口)?[^\d]{0,4}(\d{1,2})\s*天", safe_text)
    if m_win:
        days = max(1, min(60, int(m_win.group(1))))
        overrides["ship_window_days"] = days
        notes.append(f"同柜船期窗口调整为 ±{days} 天")

    # Global or per-port max deviation %
    port_devs: dict[str, float] = {}
    for p in known_ports:
        group = p["port_group"].upper()
        pname = p["port_name"].upper().split("-")[0].split()[0]
        token = pname if pname in up else (group if group in up else "")
        if token:
            m_port = re.search(rf"{re.escape(token)}[^%\d]{{0,20}}(\d{{1,2}})\s*%", up)
            if m_port:
                port_devs[p["port_code"]] = round(int(m_port.group(1)) / 100.0, 2)
    if port_devs:
        overrides["port_max_dev_overrides"] = port_devs
        notes.append(f"港口加量上限：{port_devs}")
    else:
        m_pct = re.search(r"(?:加量|偏差|变动|调整)[^%\d]{0,8}(\d{1,2})\s*%", safe_text)
        if m_pct:
            pct = round(int(m_pct.group(1)) / 100.0, 2)
            overrides["max_dev_pct"] = pct
            notes.append(f"全局数量偏差上限调整为 ±{int(pct * 100)}%")

    # Optional SKU availability cap: e.g. "677619099 最多 120"
    sku_caps: dict[str, int] = {}
    for m_sku in re.finditer(r"(\d{8,10})\s*(?:最多|上限|限|库存|<=|≤)\s*(\d{1,4})", safe_text):
        sku_caps[m_sku.group(1)] = int(m_sku.group(2))
    if sku_caps:
        overrides["sku_max_avail_overrides"] = sku_caps
        notes.append(f"SKU 可用物料上限：{sku_caps}")

    return {
        "sanitized_instruction": safe_text,
        "overrides": overrides,
        "explanation": "；".join(notes) if notes else "未识别到明确数值约束，保持当前求解参数（示例：「保BIKMOD不动，Statesboro总加量控制在15%以内，船期窗口21天」）。",
        "mode": "deterministic_parser",
    }


def polish_email_with_optional_llm(subject: str, body: str) -> tuple[str, str, str]:
    """Sanitize and optionally send email draft to configured OpenAI-compatible enterprise endpoint."""
    safe_subject = sanitize_text(subject)
    safe_body = sanitize_text(body)
    if not settings.ai_gateway_base_url or not settings.ai_gateway_api_key or not settings.ai_gateway_model:
        return safe_subject, safe_body, "template_fallback"

    payload = sanitize_payload({
        "model": settings.ai_gateway_model,
        "temperature": 0.2,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You polish concise, polite B2B supply-chain emails from Shanghai Phoenix to Walmart buyers. "
                    "Never alter any PO number, Item number, quantity, container count, or date. Return JSON {subject, body}."
                ),
            },
            {"role": "user", "content": json.dumps({"subject": safe_subject, "body": safe_body}, ensure_ascii=False)},
        ],
    })
    try:
        url = settings.ai_gateway_base_url.rstrip("/") + "/chat/completions"
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {settings.ai_gateway_api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=15.0,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        return sanitize_text(parsed.get("subject", safe_subject)), sanitize_text(parsed.get("body", safe_body)), "llm_gateway"
    except Exception:
        return safe_subject, safe_body, "template_fallback"
