"""Optional external OpenAI-compatible LLM enhancement.

Strict rules (ARCHITECTURE_CONTRACT):
- only a sanitized, structured whitelist digest + intent enum is ever sent
  (always through ``rbac.sanitize_for_llm``);
- never send files, raw chat text or Agent 1 confidential features;
- the LLM only routes intent and polishes one Chinese sentence — every number,
  order number and state transition still comes from backend.core;
- any timeout / error silently degrades to the local brain and is flagged in
  ``tool_traces``.
"""

from __future__ import annotations

import json
import re

import httpx

from backend.core.rbac import sanitize_for_llm

from .intents import INTENTS

_ALLOWED_INTENTS = [i for i in INTENTS if i not in ("unknown", "help")]


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict) and isinstance(p.get("text"), str):
                parts.append(p["text"])
            elif isinstance(p, str):
                parts.append(p)
        return "\n".join(parts)
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False)
    return ""


def extract_json(text: str) -> dict | None:
    if not text:
        return None
    text = text.strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:  # noqa: BLE001, S110
        pass
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        return None


def call_llm(cfg: dict, system: str, payload: dict, timeout: float = 6.0) -> tuple[dict | None, str | None]:
    """Return (parsed_json, error_message). Never raises."""
    base = (cfg.get("base_url") or "").strip().rstrip("/")
    model = (cfg.get("model") or "").strip()
    if not base or not model:
        return None, "外部 LLM 未配置 base_url 或 model"
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        "temperature": 0,
        "max_tokens": 400,
        "stream": False,
    }
    try:
        host = (httpx.URL(url).host or "").lower()
        local = host in ("127.0.0.1", "localhost", "::1")
        # Local endpoints (Ollama / vLLM / test servers) must bypass system HTTP proxies.
        with httpx.Client(
            timeout=httpx.Timeout(timeout, connect=min(1.5, timeout)),
            trust_env=not local,
        ) as client:
            resp = client.post(url, json=body, headers=headers)
        if resp.status_code != 200:
            return None, f"外部 LLM 返回 HTTP {resp.status_code}"
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        parsed = extract_json(_content_text(content))
        if parsed is None:
            return None, "外部 LLM 返回内容无法解析"
        return parsed, None
    except Exception as e:  # noqa: BLE001  # timeout, connection refused, bad json ...
        return None, f"外部 LLM 调用失败：{type(e).__name__}"


def _safe_entities(ent: dict) -> dict:
    keys = (
        "batch_id",
        "po",
        "sku",
        "factory",
        "category",
        "delay_days",
        "port_fee",
        "option_index",
        "strategy",
        "result",
        "evidence",
    )
    out = {}
    for k in keys:
        v = ent.get(k)
        if v is None:
            continue
        out[k] = v
    return out


def classify(cfg: dict, role: str, local_intent: str, ent: dict) -> tuple[dict | None, str | None, dict]:
    """Ask the LLM to route intent from a sanitized structured digest.

    Returns (result_dict, error, sanitized_payload).
    """
    payload = sanitize_for_llm(
        {
            "task": "intent_route",
            "role": role,
            "candidate_intents": _ALLOWED_INTENTS,
            "local_guess": local_intent,
            "entities": _safe_entities(ent),
            "hints": [
                "briefing=今日晨报待拍板",
                "revisions_mail=邮箱Revision Log",
                "exceptions=订单异常",
                "solve=算柜/拆柜重算",
                "lock/submit/plan/request/unlock/relock/edit/feedback=批次状态机",
                "inspect=验货",
                "reverse=报关反查",
                "allocate=要货单核销",
                "virtual=虚拟要货单",
                "rcep=印尼产地证",
                "forecast=75天备料预测",
                "tower=控制塔",
                "events=飞书动态",
                "d7=D7修订表",
                "export=导出",
            ],
        }
    )
    system = (
        "你是凤凰国际北美沃尔玛供应链助手的意图路由器。只做意图归类，不计算数字、不生成单号。"
        "输入仅为脱敏后的结构化摘要。只返回 JSON：{\"intent\":\"<candidate_intents 之一>\","
        "\"summary\":\"一句中文路由理由\"}。"
    )
    parsed, err = call_llm(cfg, system, payload)
    return parsed, err, payload


def polish(cfg: dict, role: str, intent: str, summary_text: str, card_titles: list[str]) -> tuple[str | None, str | None, dict]:
    """Ask the LLM to polish one Chinese sentence. New digits are rejected."""
    payload = sanitize_for_llm(
        {
            "task": "polish_summary",
            "role": role,
            "intent": intent,
            "card_titles": card_titles[:4],
            "draft": summary_text[:400],
        }
    )
    system = (
        "你是供应链助手文案润色器。把给定 draft 润色为一句简洁、专业的中文回复，"
        "不得新增或修改任何数字、单号、日期、金额，不得超过 120 字。"
        "只返回 JSON：{\"summary\":\"...\"}。"
    )
    parsed, err = call_llm(cfg, system, payload)
    if err or not parsed:
        return None, err or "外部 LLM 无结果", payload
    text = parsed.get("summary")
    if not isinstance(text, str) or not text.strip():
        return None, "外部 LLM 未返回 summary", payload
    text = text.strip().replace("\n", " ")[:200]
    allowed_nums = set(re.findall(r"\d+(?:\.\d+)?", summary_text))
    new_nums = set(re.findall(r"\d+(?:\.\d+)?", text)) - allowed_nums
    if new_nums:
        return None, "外部 LLM 润色引入了未授权数字，已拒绝", payload
    return text, None, payload
