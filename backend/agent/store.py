"""Agent persistence helpers: role identity, sessions, messages, LLM config, attachments."""

from __future__ import annotations

import datetime as dt
import hashlib
from uuid import uuid4

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from backend.core import db as core_db
from backend.core.db import Base

from .models import (
    AGENT_TABLES,
    AgentAttachment,
    AgentLlmConfig,
    AgentMessage,
    AgentSession,
)

ROLES = (
    "ops_tang",
    "doc_gan",
    "doc_he",
    "approver_mini",
    "factory_yc",
    "factory_df",
    "exec_boss",
)

_ensured: dict[int, object] = {}


def ensure_tables() -> None:
    """Create agent tables on whichever engine core.db currently points at."""
    engines = []
    bind = getattr(core_db.SessionLocal, "kw", {}).get("bind")
    for eng in (core_db.engine, bind):
        if eng is not None and not isinstance(eng, str):
            engines.append(eng)
    for eng in engines:
        key = id(eng)
        if _ensured.get(key) is eng:
            continue
        Base.metadata.create_all(bind=eng, tables=AGENT_TABLES)
        _ensured[key] = eng


def resolve_role(x_role: str | None, body_role: str | None) -> str:
    """X-Role header wins; header/body mismatch is rejected with 403."""
    h = (x_role or "").strip()
    b = (body_role or "").strip()
    if h and b and h != b:
        raise HTTPException(403, "X-Role 与请求中的 role 不一致，已拒绝请求")
    role = h or b
    if role not in ROLES:
        raise HTTPException(403, "缺少有效角色（X-Role 或 role）")
    return role


def iso(value: dt.datetime | None) -> str:
    if value is None:
        return ""
    return value.isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Sessions & messages
# ---------------------------------------------------------------------------
def session_dict(s: AgentSession) -> dict:
    return {
        "session_id": s.session_id,
        "title": s.title,
        "role": s.role,
        "updated_at": iso(s.updated_at),
    }


def create_session(role: str, title: str = "新会话") -> dict:
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    row = AgentSession(
        session_id="s_" + uuid4().hex[:16],
        role=role,
        title=(title or "新会话")[:60],
        context={},
        created_at=now,
        updated_at=now,
    )
    with core_db.SessionLocal() as db:
        db.add(row)
        db.commit()
        return session_dict(row)


def get_session(role: str, session_id: str) -> dict | None:
    """Return the session (and its context) only when it belongs to ``role``."""
    if not session_id:
        return None
    with core_db.SessionLocal() as db:
        s = (
            db.query(AgentSession)
            .filter_by(session_id=session_id, role=role)
            .first()
        )
        if not s:
            return None
        return {**session_dict(s), "context": dict(s.context or {})}


def require_session(role: str, session_id: str) -> dict:
    s = get_session(role, session_id)
    if not s:
        raise HTTPException(404, "会话不存在或不属于当前角色")
    return s


def list_sessions(role: str) -> list[dict]:
    with core_db.SessionLocal() as db:
        rows = (
            db.query(AgentSession)
            .filter_by(role=role)
            .order_by(AgentSession.updated_at.desc(), AgentSession.id.desc())
            .all()
        )
        return [session_dict(s) for s in rows]


def session_detail(role: str, session_id: str) -> dict:
    with core_db.SessionLocal() as db:
        s = (
            db.query(AgentSession)
            .filter_by(session_id=session_id, role=role)
            .first()
        )
        if not s:
            raise HTTPException(404, "会话不存在或不属于当前角色")
        msgs = (
            db.query(AgentMessage)
            .filter_by(session_id=session_id, actor_role=role)
            .order_by(AgentMessage.id)
            .all()
        )
        out = []
        for m in msgs:
            item = {"role": m.role, "content": m.content, "created_at": iso(m.created_at)}
            if m.role == "assistant" and m.reply is not None:
                item["reply"] = m.reply
            out.append(item)
        return {"session": session_dict(s), "messages": out}


def append_message(session_id: str, actor_role: str, role: str, content: str, reply=None) -> None:
    with core_db.SessionLocal() as db:
        db.add(
            AgentMessage(
                session_id=session_id,
                role=role,
                actor_role=actor_role,
                content=content or "",
                reply=jsonable_encoder(reply) if reply is not None else None,
            )
        )
        s = (
            db.query(AgentSession)
            .filter_by(session_id=session_id, role=actor_role)
            .first()
        )
        if s is not None:
            s.updated_at = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        db.commit()


def update_session(session_id: str, role: str, *, context: dict | None = None, title: str | None = None) -> None:
    with core_db.SessionLocal() as db:
        s = db.query(AgentSession).filter_by(session_id=session_id, role=role).first()
        if s is None:
            return
        if context is not None:
            merged = dict(s.context or {})
            merged.update(context)
            s.context = jsonable_encoder(merged)
        if title:
            s.title = title[:60]
        s.updated_at = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        db.commit()


# ---------------------------------------------------------------------------
# LLM config (api_key is write-only, never returned)
# ---------------------------------------------------------------------------
def _config_row(db) -> AgentLlmConfig | None:
    return db.get(AgentLlmConfig, 1)


def public_config(row: AgentLlmConfig | None) -> dict:
    if row is None:
        return {"mode": "local", "base_url": "", "model": "", "has_api_key": False}
    return {
        "mode": row.mode or "local",
        "base_url": row.base_url or "",
        "model": row.model or "",
        "has_api_key": bool(row.api_key),
    }


def get_public_config() -> dict:
    with core_db.SessionLocal() as db:
        return public_config(_config_row(db))


def get_internal_config() -> dict:
    with core_db.SessionLocal() as db:
        row = _config_row(db)
        if row is None:
            return {"mode": "local", "base_url": "", "model": "", "api_key": ""}
        return {
            "mode": row.mode or "local",
            "base_url": row.base_url or "",
            "model": row.model or "",
            "api_key": row.api_key or "",
        }


def save_llm_config(role: str, data: dict) -> dict:
    if role not in ("ops_tang", "approver_mini", "exec_boss"):
        raise HTTPException(403, "仅业务运营、锁单审批人与管理层可修改模型设置")
    mode = data.get("mode")
    if mode not in ("local", "external"):
        raise HTTPException(422, "mode 只能为 local 或 external")
    base_url = data.get("base_url")
    model = data.get("model")
    if not isinstance(base_url, str) or not isinstance(model, str):
        raise HTTPException(422, "base_url 与 model 必须为字符串")
    base_url = base_url.strip()
    model = model.strip()
    if base_url and not base_url.startswith(("http://", "https://")):
        raise HTTPException(422, "base_url 需以 http:// 或 https:// 开头")
    with core_db.SessionLocal() as db:
        row = _config_row(db)
        if row is None:
            row = AgentLlmConfig(id=1, mode="local", base_url="", model="", api_key="")
            db.add(row)
            db.flush()
        nxt_url = base_url
        if mode == "external" and (not nxt_url or not model):
            raise HTTPException(422, "外部模式需填写 base_url 与 model")
        row.mode = mode
        row.base_url = nxt_url
        row.model = model
        # api_key: omitted -> keep, empty string -> clear, value -> replace
        if "api_key" in data and data["api_key"] is not None:
            key = str(data["api_key"]).strip()
            row.api_key = key
        row.updated_at = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        db.commit()
        return public_config(row)


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------
def save_attachment(
    *, session_id: str, role: str, filename: str, kind: str, content: bytes, summary: dict | None = None, status: str = "stored"
) -> dict:
    attachment_id = "att_" + uuid4().hex[:14]
    with core_db.SessionLocal() as db:
        row = AgentAttachment(
            attachment_id=attachment_id,
            session_id=session_id or "",
            actor_role=role,
            filename=(filename or "upload.xlsx")[:240],
            kind=kind,
            size=len(content or b""),
            sha256=hashlib.sha256(content or b"").hexdigest(),
            content=content,
            status=status,
            summary=jsonable_encoder(summary or {}),
        )
        db.add(row)
        db.commit()
    return {"attachment_id": attachment_id, "filename": filename, "kind": kind, "size": len(content or b"")}


def set_attachment_summary(attachment_id: str, role: str, kind: str | None = None, status: str | None = None, summary: dict | None = None) -> None:
    with core_db.SessionLocal() as db:
        row = (
            db.query(AgentAttachment)
            .filter_by(attachment_id=attachment_id, actor_role=role)
            .first()
        )
        if row is None:
            return
        if kind:
            row.kind = kind
        if status:
            row.status = status
        if summary is not None:
            row.summary = jsonable_encoder(summary)
        db.commit()


def get_attachment(role: str, attachment_id: str) -> dict | None:
    if not attachment_id:
        return None
    with core_db.SessionLocal() as db:
        row = (
            db.query(AgentAttachment)
            .filter_by(attachment_id=attachment_id, actor_role=role)
            .first()
        )
        if row is None:
            return None
        return {
            "attachment_id": row.attachment_id,
            "session_id": row.session_id,
            "role": row.actor_role,
            "filename": row.filename,
            "kind": row.kind,
            "size": row.size,
            "content": row.content or b"",
            "summary": dict(row.summary or {}),
        }
