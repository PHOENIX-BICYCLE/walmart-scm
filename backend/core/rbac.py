import re

from fastapi import HTTPException

from .config import SENSITIVE_KEYS
from .db import SessionLocal
from .engines.pipeline import log_audit
from .models import Batch, Event

OPS = "ops_tang"
MINI = "approver_mini"
BOSS = "exec_boss"
DOC = ("doc_gan", "doc_he")
FACT = ("factory_yc", "factory_df")
ROLES = (OPS, *DOC, MINI, *FACT, BOSS)


def require(role, *allowed):
    if role not in (allowed or ROLES):
        raise HTTPException(403, "当前角色无权限")


def visible(role, b):
    require(role)
    if role in FACT:
        return b.factory == role[-2:].upper()
    if role in DOC:
        return b.key.split(":")[1] in (
            ["BIKE"] if role == "doc_gan" else ["EBIKE", "ACCESSORY", "SHIMANO"]
        )
    return True


def get(db, role, batch_id):
    b = db.get(Batch, batch_id)
    if not b or not visible(role, b):
        raise HTTPException(404, "批次不可见")
    return b


def emit(db, b, role, action, **kw):
    data = dict(action=action, role=role, batch_id=b.id, status=b.status, **kw)
    db.add(Event(batch_id=b.id, data=data))
    log_audit(db, "core", action, str(b.id), str(kw), role)
    return data


def sanitize(payload):
    def sensitive(k):
        key = re.sub(r"[\W_]", "", str(k).lower())
        return any(x.replace("_", "") in key for x in SENSITIVE_KEYS) or re.search(
            "price|fob|cost|margin|capital|fund|money|profit|amount|^ort|ortdata|rawort|sourceort|^ortsheet|^unitvalue|cash|finance|revenue|currency|payment|利润|财务|开票|货款|报关价|出厂价|进价|售价|含税|sales|forecast|bias|avg26|raw|secret|token|password|rmb|usd|invoice|duty|价格|单价|金额|报价|成本|毛利|资金|货值|原表|机密|均销|预测|税率|账号|密码",
            key,
        )

    if isinstance(payload, dict):
        return {k: sanitize(v) for k, v in payload.items() if not sensitive(k)}
    if isinstance(payload, (list, tuple)):
        return [sanitize(x) for x in payload]
    return payload


def sanitize_for_llm(payload):
    result = sanitize(payload)
    with SessionLocal.begin() as db:
        log_audit(
            db,
            "gateway",
            "sanitize",
            detail=f"changed={payload != result}",
            actor_role="gateway",
        )
    return result
