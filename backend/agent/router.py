"""FastAPI router mounted by backend.main at /api/agent (no prefix here)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel

from . import brain, store

router = APIRouter()


class ChatIn(BaseModel):
    session_id: str = ""
    role: str | None = None
    message: str = ""
    attachment_id: str | None = None


class ActionIn(BaseModel):
    session_id: str = ""
    role: str | None = None
    action: str
    payload: dict = {}


class LlmConfigIn(BaseModel):
    mode: str
    base_url: str = ""
    model: str = ""
    api_key: str | None = None


def _identity(x_role: str | None, role: str | None) -> str:
    store.ensure_tables()
    return store.resolve_role(x_role, role)


@router.post("/chat")
def chat(data: ChatIn, x_role: str | None = Header(None)):
    role = _identity(x_role, data.role)
    message = data.message if isinstance(data.message, str) else ""
    if not message.strip() and not data.attachment_id:
        raise HTTPException(422, "消息不能为空")
    return brain.chat(role, data.session_id or "", message, data.attachment_id or None)


@router.post("/action")
def action(data: ActionIn, x_role: str | None = Header(None)):
    role = _identity(x_role, data.role)
    return brain.action(role, data.session_id or "", data.action, data.payload or {})


@router.post("/upload")
async def upload(
    file: Annotated[UploadFile, File()],
    x_role: str | None = Header(None),
    session_id: str = Form(""),
    role: str | None = Form(None),
    batch_id: str | None = Form(None),
    message: str | None = Form(None),
):
    actor = _identity(x_role, role)
    bid: int | None = None
    if batch_id is not None and str(batch_id).strip() != "":
        s = str(batch_id).strip().lstrip("#")
        if not s.isdigit():
            raise HTTPException(422, "batch_id 需为整数")
        bid = int(s)
    content = await file.read()
    return brain.upload(actor, session_id or "", content, file.filename or "upload.xlsx", bid, message or "")


@router.get("/briefing")
def briefing(x_role: str | None = Header(None), role: str | None = None):
    actor = _identity(x_role, role)
    return brain.briefing(actor)


@router.get("/sessions")
def sessions(x_role: str | None = Header(None), role: str | None = None):
    actor = _identity(x_role, role)
    return {"sessions": store.list_sessions(actor)}


@router.get("/sessions/{session_id}")
def session_detail(session_id: str, x_role: str | None = Header(None), role: str | None = None):
    actor = _identity(x_role, role)
    return store.session_detail(actor, session_id)


@router.get("/llm-config")
def get_llm_config(x_role: str | None = Header(None), role: str | None = None):
    _identity(x_role, role)
    return store.get_public_config()


@router.post("/llm-config")
def post_llm_config(data: LlmConfigIn, x_role: str | None = Header(None), role: str | None = None):
    actor = _identity(x_role, role)
    payload = data.model_dump(exclude_unset=True)
    payload.setdefault("mode", data.mode)
    return store.save_llm_config(actor, payload)
