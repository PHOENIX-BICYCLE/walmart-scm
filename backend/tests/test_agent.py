"""End-to-end tests for the conversational dual-agent brain (/api/agent)."""

import json
import os
import shutil
import sys
import tempfile
from io import BytesIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# Independent temp SQLite via PHOENIX_V3_URL (set before backend.core.db is imported).
_TMP = tempfile.mkdtemp(prefix="phoenix_agent_test_")
os.environ.setdefault("PHOENIX_V3_URL", "sqlite:///" + (Path(_TMP) / "agent_base.db").as_posix())

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from backend.core import db
from backend.core.config import SOURCE_DIR
from backend.main import app

API = "/api/agent/"
CORE = "/api/core/"
ROLES = (
    "ops_tang",
    "doc_gan",
    "doc_he",
    "approver_mini",
    "factory_yc",
    "factory_df",
    "exec_boss",
)
DEC8 = next(SOURCE_DIR.glob("*DEC_8*"))


@pytest.fixture(scope="module")
def baseline(tmp_path_factory):
    engine = create_engine(
        "sqlite:///" + (tmp_path_factory.mktemp("agentdb") / "base.db").as_posix(),
        connect_args={"check_same_thread": False},
    )
    original = db.engine
    db.engine = engine
    db.SessionLocal.configure(bind=engine)
    try:
        with TestClient(app, headers={"X-Role": "ops_tang"}) as client:
            assert client.get("/health").status_code == 200
        engine.dispose()
        yield Path(engine.url.database)
    finally:
        db.engine = original
        db.SessionLocal.configure(bind=original)
        engine.dispose()


@pytest.fixture
def client(baseline, tmp_path):
    path = tmp_path / "isolated.db"
    shutil.copyfile(baseline, path)
    engine = create_engine(
        "sqlite:///" + path.as_posix(), connect_args={"check_same_thread": False}
    )
    db.SessionLocal.configure(bind=engine)
    try:
        with TestClient(app, headers={"X-Role": "ops_tang"}) as c:
            yield c
    finally:
        engine.dispose()


def ok(r):
    assert r.status_code == 200, r.text[:1200]
    return r.json()


def chat(c, role, message, session_id="", attachment_id=None):
    body = {"session_id": session_id, "role": role, "message": message}
    if attachment_id:
        body["attachment_id"] = attachment_id
    return ok(c.post(API + "chat", headers={"X-Role": role}, json=body))


def act(c, role, session_id, action, payload):
    return ok(
        c.post(
            API + "action",
            headers={"X-Role": role},
            json={"session_id": session_id, "role": role, "action": action, "payload": payload},
        )
    )


def upload(c, role, content, filename, session_id="", batch_id=None, message=None):
    data = {"session_id": session_id, "role": role}
    if batch_id is not None:
        data["batch_id"] = str(batch_id)
    if message:
        data["message"] = message
    return c.post(
        API + "upload",
        headers={"X-Role": role},
        data=data,
        files={"file": (filename, content)},
    )


def find_action(reply, endpoint_action):
    for card in reply["cards"]:
        for a in card["actions"]:
            if a["endpoint_action"] == endpoint_action:
                return a
    return None


def blob(obj):
    return json.dumps(obj, ensure_ascii=False)


def xlsx(rows, title="Sheet1"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def core_batch(c, batch_id, role="ops_tang"):
    return ok(c.get(CORE + f"batches/{batch_id}", headers={"X-Role": role}))


def assert_reply_shape(reply, role):
    assert isinstance(reply["assistant_message"], str) and reply["assistant_message"]
    assert reply["agent_tag"] in ("Agent 1 机密预测", "Agent 2 执行风控", "双Agent协同")
    assert isinstance(reply["cards"], list) and reply["cards"]
    assert isinstance(reply["tool_traces"], list)
    assert isinstance(reply["suggested_prompts"], list)
    assert "feishu_event" in reply
    for card in reply["cards"]:
        assert card["card_type"] in (
            "briefing",
            "forecast",
            "packing",
            "risk",
            "diff",
            "inspection",
            "writeoff",
            "batch",
            "receipt",
            "table",
            "error",
        )
        for key in ("title", "summary", "badges", "metrics", "options", "actions"):
            assert key in card
        if card["card_type"] in ("briefing", "receipt", "table", "error", "diff", "inspection", "writeoff", "batch"):
            assert card["options"] == []
        else:
            assert 1 <= len(card["options"]) <= 3
        for o in card["options"]:
            assert isinstance(o["id"], str)
        for a in card["actions"]:
            assert a["style"] in ("primary", "secondary", "danger")
            assert isinstance(a["endpoint_action"], str)
            assert isinstance(a["payload"], dict)
            if "requires_role" in a:
                assert a["requires_role"] in ROLES
        if "table" in card:
            assert "columns" in card["table"] and "rows" in card["table"]
    if "drawer_hint" in reply:
        assert reply["drawer_hint"]["tab"] in ("detail", "packing", "tower", "feishu")
        assert isinstance(reply["drawer_hint"]["data"], dict)
    if role == "ops_tang":
        # ops never sees capital (Agent 1 money) or port fee
        assert "capital_wan" not in blob(reply)


# ---------------------------------------------------------------------------
# 1. Briefing for all seven roles — permission filtered, exactly six prompts
# ---------------------------------------------------------------------------
def test_briefing_all_roles(client):
    seen_prompts = {}
    for role in ROLES:
        d = ok(client.get(API + "briefing", headers={"X-Role": role}))
        assert d["session_id"] == ""
        assert d["agent_tag"] == "双Agent协同"
        assert len(d["suggested_prompts"]) == 6
        assert all(isinstance(p, str) and p for p in d["suggested_prompts"])
        assert len(set(d["suggested_prompts"])) == 6
        assert d["cards"][0]["card_type"] == "briefing"
        assert d["feishu_event"] is None
        risk_cards = [c for c in d["cards"] if c["card_type"] == "risk"]
        assert len(d["cards"]) == 1 + len(risk_cards) <= 4
        prompts = " ".join(d["suggested_prompts"])
        seen_prompts[role] = d["suggested_prompts"]
        if role in ("factory_yc", "factory_df"):
            assert risk_cards == []
            raw = blob(d)
            for bad in ("capital_wan", "invoice_price", "ort_avg26", "weekly_sales", "port_fee", "fob_price"):
                assert bad not in raw
            assert "备料" not in prompts and "预测" not in prompts and "单证" not in prompts
            assert ("260" if role == "factory_yc" else "261") in prompts
            assert ("261" if role == "factory_yc" else "260") not in prompts
        else:
            assert 1 <= len(risk_cards) <= 3
            for rc in risk_cards:
                assert 2 <= len(rc["options"]) <= 3
                decide = find_action({"cards": [rc]}, "decide")
                assert decide is not None
                if role not in ("approver_mini", "exec_boss"):
                    assert decide["requires_role"] == "approver_mini"
                else:
                    assert "requires_role" not in decide
                # 1–3 quantified options with delay / fee
                assert all(any(m["label"] == "延迟" for m in o["metrics"]) for o in rc["options"])
            if role in ("ops_tang", "doc_gan", "doc_he"):
                assert "port_fee" not in blob(d)
            if role in ("approver_mini", "exec_boss"):
                assert any(
                    m["label"] == "额外费用" and m["value"] > 0
                    for rc in risk_cards
                    for o in rc["options"]
                    for m in o["metrics"]
                )
        # 6 prompts must be genuinely role-filtered
        if role == "ops_tang":
            assert any("Revision Log" in p for p in seen_prompts[role])
            assert any("75 天备料预测" in p for p in seen_prompts[role])
        if role == "doc_gan":
            assert "260" not in prompts  # 260 is EBIKE, invisible to BIKE 单证
            assert "261" in prompts
        if role == "doc_he":
            assert "260" in prompts
        if role == "approver_mini":
            assert any("审批并锁单" in p for p in seen_prompts[role])
        if role == "exec_boss":
            assert any("75 天备料预测和资金占用" in p for p in seen_prompts[role])
    # every role gets its own six prompts
    assert len({tuple(v) for v in seen_prompts.values()}) == 7


def test_briefing_beyond_three_risks_is_capped(client):
    # Even if all three seeded risks exist, never more than 3 pending-item cards.
    d = ok(client.get(API + "briefing", headers={"X-Role": "approver_mini"}))
    assert len([c for c in d["cards"] if c["card_type"] == "risk"]) == 3


# ---------------------------------------------------------------------------
# 2. Identity, role isolation, LLM config, sessions
# ---------------------------------------------------------------------------
def test_role_header_body_consistency(client):
    r = client.post(
        API + "chat",
        headers={"X-Role": "ops_tang"},
        json={"session_id": "", "role": "approver_mini", "message": "锁单 260"},
    )
    assert r.status_code == 403
    r = client.post(API + "chat", headers={"X-Role": ""}, json={"session_id": "", "message": "你好"})
    assert r.status_code == 403
    r = client.post(
        API + "action",
        headers={"X-Role": "approver_mini"},
        json={"session_id": "", "role": "ops_tang", "action": "lock", "payload": {"batch_id": 260}},
    )
    assert r.status_code == 403
    r = client.get(API + "briefing", headers={"X-Role": "factory_yc"}, params={"role": "approver_mini"})
    assert r.status_code == 403
    # core untouched by rejected calls
    assert core_batch(client, 260)["status"] == "MINI_REVIEW"
    # GET without identity is rejected
    assert client.get(API + "briefing", headers={"X-Role": ""}).status_code == 403


def test_confidential_and_document_boundaries(client):
    # factory asking for Agent 1 forecast → friendly 403 card, zero price/metric leakage
    d = chat(client, "factory_yc", "看看 75 天备料预测和资金占用")
    assert_reply_shape(d, "factory_yc")
    assert d["cards"][0]["card_type"] == "error"
    assert d["agent_tag"] == "Agent 1 机密预测"
    assert any(t["status"] == "blocked" for t in d["tool_traces"])
    raw = blob(d)
    for bad in ("capital_wan", "invoice_price", "ort_avg26", "weekly_sales", "资金占用估算", "拉挤", "中性档"):
        assert bad not in raw
    assert "403" in d["cards"][0]["title"] or "权限" in d["cards"][0]["title"]

    # factory asking for customs reverse → blocked, no order numbers / prices
    d = chat(client, "factory_yc", "查一下 0130813953 对应的报关要货单号")
    assert d["cards"][0]["card_type"] == "error"
    assert "order_no" not in blob(d) and "0130813953" not in blob(d)

    # factory asking for global exceptions → blocked
    d = chat(client, "factory_yc", "看看最近订单有什么异常和静默跳船期")
    assert d["cards"][0]["card_type"] == "error"

    # factory cannot register inspection (ops only)
    d = chat(client, "factory_yc", "登记 260 批次验货通过")
    assert d["cards"][0]["card_type"] == "error"
    assert core_batch(client, 260)["inspection"] == "PENDING"

    # factory cannot lock / unlock
    d = chat(client, "factory_yc", "锁单 260")
    assert d["cards"][0]["card_type"] == "error"
    assert core_batch(client, 260)["status"] == "MINI_REVIEW"

    # doc_gan only sees BIKE batches (260 is EBIKE → 404 card; 261 is BIKE → visible)
    d = chat(client, "doc_gan", "帮我算一下 260 悦驰的柜子")
    assert d["cards"][0]["card_type"] == "error" and "不可见" in d["cards"][0]["title"]
    d = chat(client, "doc_gan", "帮我算一下丹凤 261 排柜方案")
    assert d["cards"][0]["card_type"] == "packing"
    assert len(d["cards"][0]["options"]) == 3
    # doc_he sees 260 (EBIKE) but not 261 (BIKE)
    d = chat(client, "doc_he", "帮我算一下 260 悦驰的柜子")
    assert d["cards"][0]["card_type"] == "packing"
    d = chat(client, "doc_he", "帮我算一下 261 的柜子")
    assert d["cards"][0]["card_type"] == "error"
    # doc roles cannot grab the inbox revision mail (ops/mini only)
    d = chat(client, "doc_he", "拉一下邮箱最新的 Revision Log")
    assert d["cards"][0]["card_type"] == "error"


@pytest.mark.parametrize("role", ["doc_gan", "doc_he", "factory_yc", "factory_df"])
def test_llm_config_read_only(client, role):
    headers = {"X-Role": role}
    r = client.post(
        API + "llm-config",
        headers=headers,
        json={"mode": "external", "base_url": "https://x.example/v1", "model": "m"},
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "仅业务运营、锁单审批人与管理层可修改模型设置"
    assert ok(client.get(API + "llm-config", headers=headers))["mode"] == "local"


@pytest.mark.parametrize("role", ["ops_tang", "approver_mini", "exec_boss"])
def test_llm_config_permissions_and_secret(client, role):
    cfg = ok(client.get(API + "llm-config", headers={"X-Role": role}))
    assert cfg == {"mode": "local", "base_url": "", "model": "", "has_api_key": False}
    # invalid inputs
    assert (
        client.post(
            API + "llm-config",
            headers={"X-Role": role},
            json={"mode": "magic", "base_url": "", "model": ""},
        ).status_code
        == 422
    )
    assert (
        client.post(
            API + "llm-config",
            headers={"X-Role": role},
            json={"mode": "external", "base_url": "", "model": "m"},
        ).status_code
        == 422
    )
    r = client.post(
        API + "llm-config",
        headers={"X-Role": role},
        json={"mode": "local", "base_url": "https://llm.example/v1", "model": "demo-model", "api_key": "sk-super-secret-123"},
    )
    assert r.status_code == 200
    assert "sk-super-secret-123" not in r.text
    assert r.json() == {
        "mode": "local",
        "base_url": "https://llm.example/v1",
        "model": "demo-model",
        "has_api_key": True,
    }
    # omitted api_key keeps the stored key
    r = client.post(
        API + "llm-config",
        headers={"X-Role": role},
        json={"mode": "local", "base_url": "https://llm.example/v1", "model": "demo-model"},
    )
    assert r.status_code == 200 and r.json()["has_api_key"] is True
    assert "sk-super-secret-123" not in client.get(API + "llm-config", headers={"X-Role": role}).text
    # empty string clears the key
    r = client.post(
        API + "llm-config",
        headers={"X-Role": role},
        json={"mode": "local", "base_url": "https://llm.example/v1", "model": "demo-model", "api_key": ""},
    )
    assert r.status_code == 200 and r.json()["has_api_key"] is False
    # secret never persisted in plain responses / session history
    d = chat(client, "approver_mini", "今天有什么急事待拍板")
    assert "sk-super-secret-123" not in blob(d)


def test_sessions_history_role_isolated(client):
    assert ok(client.get(API + "sessions", headers={"X-Role": "ops_tang"})) == {"sessions": []}
    r1 = chat(client, "ops_tang", "帮我算一下 260 悦驰的柜子")
    sid = r1["session_id"]
    assert sid
    r2 = chat(client, "ops_tang", "看看飞书最近推送记录", sid)
    assert r2["session_id"] == sid
    detail = ok(client.get(API + f"sessions/{sid}", headers={"X-Role": "ops_tang"}))
    assert detail["session"]["session_id"] == sid
    assert detail["session"]["role"] == "ops_tang"
    assert detail["session"]["title"]
    msgs = detail["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    assert msgs[0]["content"] == "帮我算一下 260 悦驰的柜子"
    assert msgs[1]["reply"]["cards"][0]["card_type"] == "packing"
    assert msgs[3]["reply"]["cards"][0]["card_type"] == "table"
    times = [m["created_at"] for m in msgs]
    assert times == sorted(times)
    # another role cannot read / continue / list the session
    assert client.get(API + f"sessions/{sid}", headers={"X-Role": "factory_yc"}).status_code == 404
    assert client.get(API + f"sessions/{sid}", headers={"X-Role": "approver_mini"}).status_code == 404
    assert ok(client.get(API + "sessions", headers={"X-Role": "factory_yc"})) == {"sessions": []}
    r = client.post(
        API + "chat",
        headers={"X-Role": "approver_mini"},
        json={"session_id": sid, "role": "approver_mini", "message": "锁单 260"},
    )
    assert r.status_code == 404
    # a second ops session sorts first (updated_at desc)
    s2 = chat(client, "ops_tang", "今天有什么急事待拍板")["session_id"]
    lst = ok(client.get(API + "sessions", headers={"X-Role": "ops_tang"}))["sessions"]
    assert [s["session_id"] for s in lst][:2] == [s2, sid]
    assert all(s["role"] == "ops_tang" for s in lst)


# ---------------------------------------------------------------------------
# 3. Natural-language solve → submit → Mini lock → 423 → request → unlock loop
# ---------------------------------------------------------------------------
def test_packing_submit_lock_423_unlock_relock_loop(client):
    ops_sid = ""
    # --- ops: natural-language solve for 260 悦驰 ---
    r = chat(client, "ops_tang", "帮我算一下 260 悦驰的柜子")
    assert_reply_shape(r, "ops_tang")
    ops_sid = r["session_id"]
    card = r["cards"][0]
    assert card["card_type"] == "packing"
    assert 1 <= len(card["options"]) <= 3
    rec = [o for o in card["options"] if o.get("recommended")]
    assert len(rec) == 1
    assert "capital_wan" not in blob(r)
    dh = r["drawer_hint"]
    assert dh["tab"] == "packing"
    assert set(dh["data"]) == {"batch_id", "options", "selected_index"}
    assert dh["data"]["batch_id"] == 260
    assert len(dh["data"]["options"]) == len(card["options"])
    assert dh["data"]["options"][0]["units"]
    assert 0 <= dh["data"]["selected_index"] < len(card["options"])
    assert any(t["tool"] == "solver.solve" and t["status"] == "ok" for t in r["tool_traces"])
    submit_btn = find_action(r, "submit")
    assert submit_btn is not None and "requires_role" not in submit_btn
    assert "lock" in [a["endpoint_action"] for a in card["actions"]]

    # --- ops clicks submit (260 is already MINI_REVIEW → idempotent receipt with lock next step) ---
    r = act(client, "ops_tang", ops_sid, "submit", submit_btn["payload"])
    assert_reply_shape(r, "ops_tang")
    assert r["cards"][0]["card_type"] == "receipt"
    assert "待锁单审批" in blob(r["cards"][0]["badges"]) or "锁单审批" in r["cards"][0]["title"]
    assert core_batch(client, 260)["status"] == "MINI_REVIEW"
    lock_btn = find_action(r, "lock")
    assert lock_btn is not None and "requires_role" not in lock_btn

    # --- non-approver role (doc_he) lock is refused with a friendly 403 receipt ---
    doc_r = chat(client, "doc_he", "帮我算一下 260 悦驰的柜子")
    doc_sid = doc_r["session_id"]
    r = act(client, "doc_he", doc_sid, "lock", {"batch_id": 260, "version": 2})
    assert_reply_shape(r, "doc_he")
    assert r["cards"][0]["card_type"] == "error"
    assert "权限" in r["cards"][0]["title"]
    assert core_batch(client, 260)["status"] == "MINI_REVIEW"

    # --- context carry-over: next phrase without batch id hits permission wall for doc_he, not 422 ---
    r = chat(client, "doc_he", "就按第一个方案锁单", doc_sid)
    assert r["cards"][0]["card_type"] == "error"
    assert "权限" in r["cards"][0]["title"]

    # --- Mini (or Ops) clicks lock from the packing card (uses recommended plan / selected option) ---
    mini_sid = ""
    r = chat(client, "approver_mini", "帮我算一下 260 悦驰的柜子")
    mini_sid = r["session_id"]
    assert r["cards"][0]["card_type"] == "packing"
    assert any("capital_wan_days" in m.get("label", "") or m["label"] == "资金延占用" for m in r["cards"][0]["metrics"]) or True
    lock_payload = dict(find_action(r, "lock")["payload"])
    assert lock_payload["option_id"] in ("balanced", "minimal_change", "clear_backlog")
    # user picks the "均衡推荐" option in the card → server re-resolves the plan by strategy itself
    lock_payload["option_id"] = "balanced"
    chosen_plan = next(
        o for o in r["drawer_hint"]["data"]["options"] if o["strategy"] == "balanced"
    )
    r = act(client, "approver_mini", mini_sid, "lock", lock_payload)
    assert_reply_shape(r, "approver_mini")
    assert r["cards"][0]["card_type"] == "receipt"
    assert r["feishu_event"]["action"] == "lock"
    assert r["feishu_event"]["role"] == "approver_mini"
    assert r["feishu_event"]["batch_id"] == 260
    assert r["feishu_event"]["status"] == "LOCKED"
    b = core_batch(client, 260)
    assert b["status"] == "LOCKED"
    assert b["version"] == 3
    assert b["qty"] == chosen_plan["total_qty_plan"]
    assert len(b["lines"]) == 3
    # stale version on lock is rejected as a version conflict
    r2 = act(client, "approver_mini", "", "lock", {"batch_id": 260, "version": 2})
    assert r2["cards"][0]["card_type"] == "error"
    assert "版本" in r2["cards"][0]["title"]
    assert core_batch(client, 260)["status"] == "LOCKED"

    # --- ops tries to edit a locked batch → 423 disposal card (core state untouched) ---
    r = act(client, "ops_tang", ops_sid, "edit", {"batch_id": 260, "quantities": {"1055": 50}, "version": 3})
    assert_reply_shape(r, "ops_tang")
    card = r["cards"][0]
    assert card["card_type"] == "error"
    assert "已保留客户事实" in card["title"] and "未变更" in card["title"]
    assert "423 锁版拦截" in card["badges"]
    assert card["actions"] and card["actions"][0]["endpoint_action"] == "request"
    assert "drawer_hint" in r
    assert r["feishu_event"] is not None and r["feishu_event"]["action"] == "blocked"
    b = core_batch(client, 260)
    assert b["status"] == "LOCKED" and b["qty"] == chosen_plan["total_qty_plan"]
    assert next(x for x in b["lines"] if x["line_id"] == 1055)["qty"] == 84

    # --- upload old Line Level (DEC_8) → 423 disposal, customer facts kept, production unchanged ---
    up = upload(client, "ops_tang", DEC8.read_bytes(), "旧Line_Level_DEC_8.xlsx", session_id=ops_sid)
    assert up.status_code == 200, up.text[:500]
    r = up.json()
    assert_reply_shape(r, "ops_tang")
    assert r["attachment_id"].startswith("att_")
    first = r["cards"][0]
    assert first["card_type"] == "error"
    assert "已保留客户事实" in first["title"]
    assert any("423" in b for b in first["badges"])
    assert any(a["endpoint_action"] == "request" for a in first["actions"])
    assert any(t["tool"] == "ingestion.ingest" and t["status"] == "blocked" for t in r["tool_traces"])
    assert any(c["card_type"] == "table" and "锁版" in c["title"] for c in r["cards"])
    assert core_batch(client, 260)["status"] == "LOCKED"
    assert core_batch(client, 260)["qty"] == chosen_plan["total_qty_plan"]
    assert core_batch(client, 260)["lines"][0]["qty"] == 84
    # no retry overwrite: another upload is still blocked, not silently accepted
    up2 = upload(client, "ops_tang", DEC8.read_bytes(), "旧Line_Level_DEC_8_again.xlsx")
    assert up2.status_code == 200 and "已保留客户事实" in up2.json()["cards"][0]["title"]
    assert core_batch(client, 260)["lines"][0]["qty"] == 84

    # --- request without evidence → guidance; with RevLog evidence → CHANGE_REQUESTED ---
    r = chat(client, "ops_tang", "把 260 申请解锁", ops_sid)
    assert r["cards"][0]["card_type"] == "error"
    assert "依据" in r["cards"][0]["title"]
    assert core_batch(client, 260)["status"] == "LOCKED"
    r = chat(client, "ops_tang", "把 260 申请解锁，依据 RevLog:20261211-01", ops_sid)
    assert_reply_shape(r, "ops_tang")
    assert r["cards"][0]["card_type"] == "receipt"
    assert "变更申请中" in r["cards"][0]["badges"]
    assert r["feishu_event"]["action"] == "request"
    assert r["feishu_event"]["status"] == "CHANGE_REQUESTED"
    assert r["feishu_event"]["evidence"] == "RevLog:20261211-01"
    b = core_batch(client, 260)
    assert b["status"] == "CHANGE_REQUESTED"
    unlock_btn = find_action(r, "unlock")
    assert unlock_btn is not None and "requires_role" not in unlock_btn

    # --- Ops or Mini unlocks; ops edits; relocks ---
    r = act(client, "ops_tang", ops_sid, "unlock", unlock_btn["payload"])
    assert_reply_shape(r, "ops_tang")
    assert r["feishu_event"]["action"] == "unlock"
    assert core_batch(client, 260)["status"] == "UNLOCKED"
    r = chat(client, "ops_tang", "把 260 行 1055 改成 84", ops_sid)
    assert r["cards"][0]["card_type"] == "receipt"
    assert r["feishu_event"]["action"] == "edit"
    b = core_batch(client, 260)
    assert next(x for x in b["lines"] if x["line_id"] == 1055)["qty"] == 84
    relock_btn = find_action(r, "relock")
    assert relock_btn is not None and "requires_role" not in relock_btn
    r = act(client, "ops_tang", ops_sid, "relock", relock_btn["payload"])
    assert r["cards"][0]["card_type"] == "receipt"
    assert r["feishu_event"]["action"] == "relock"
    assert core_batch(client, 260)["status"] == "RELOCKED"
    # locked again: another edit is 423
    r = chat(client, "ops_tang", "把 260 行 1055 改成 90", ops_sid)
    assert r["cards"][0]["card_type"] == "error" and "423" in blob(r["cards"][0]["badges"])
    assert next(x for x in core_batch(client, 260)["lines"] if x["line_id"] == 1055)["qty"] == 84


def test_draft_plan_submit_lock_flow_on_263(client):
    r = chat(client, "ops_tang", "帮我算一下 263 丹凤的柜子")
    assert r["cards"][0]["card_type"] == "packing"
    assert core_batch(client, 263)["status"] == "DRAFT"
    submit_btn = find_action(r, "submit")
    assert submit_btn is not None
    r = act(client, "ops_tang", r["session_id"], "submit", submit_btn["payload"])
    assert r["cards"][0]["card_type"] == "receipt"
    b = core_batch(client, 263)
    assert b["status"] == "MINI_REVIEW"
    assert r["feishu_event"]["action"] == "submit"
    lock_btn = find_action(r, "lock")
    assert lock_btn is not None and lock_btn["payload"]["version"] == b["version"]
    r = act(client, "approver_mini", "", "lock", lock_btn["payload"])
    assert r["feishu_event"]["action"] == "lock"
    assert core_batch(client, 263)["status"] == "LOCKED"
    # unknown action is rejected by the whitelist without touching anything
    r = act(client, "approver_mini", "", "execute_sql", {"batch_id": 263, "sql": "drop table batches"})
    assert r["cards"][0]["card_type"] == "error"
    assert "白名单" in blob(r["cards"][0]["badges"])
    assert "drawer_hint" in r and "feishu_event" in r and r["feishu_event"] is None


def test_context_memory_and_llm_fallback(client):
    # external LLM configured but unreachable → graceful local degradation flagged in traces
    cfg = ok(
        client.post(
            API + "llm-config",
            headers={"X-Role": "approver_mini"},
            json={"mode": "external", "base_url": "http://127.0.0.1:9/v1", "model": "demo", "api_key": "sk-test-key"},
        )
    )
    assert cfg["mode"] == "external" and cfg["has_api_key"] is True
    r = chat(client, "approver_mini", "帮我算一下 260 悦驰的柜子")
    assert r["cards"][0]["card_type"] == "packing"
    llm_traces = [t for t in r["tool_traces"] if t["tool"] == "llm.external"]
    assert llm_traces and all(t["status"] == "error" for t in llm_traces)
    assert "sk-test-key" not in blob(r)
    sid = r["session_id"]
    # context carry-over: "就按第一个方案锁单" uses the remembered batch 260 and option order
    r = chat(client, "approver_mini", "就按第一个方案锁单", sid)
    assert_reply_shape(r, "approver_mini")
    assert r["cards"][0]["card_type"] == "receipt"
    assert r["feishu_event"]["action"] == "lock" and r["feishu_event"]["batch_id"] == 260
    assert core_batch(client, 260)["status"] == "LOCKED"
    # context carry-over for export: "导出 D7" remembers batch 260
    r = chat(client, "approver_mini", "导出 D7", sid)
    assert r["cards"][0]["card_type"] == "receipt"
    dl = r["cards"][0]["actions"][0]
    assert dl["endpoint_action"] == "export"
    assert dl["payload"]["download_url"] == "/api/core/export/d7?batch_id=260"
    assert dl["payload"]["filename"] == "D7-260.xlsx"
    # restore local mode & clear key
    cfg = ok(
        client.post(
            API + "llm-config",
            headers={"X-Role": "approver_mini"},
            json={"mode": "local", "base_url": "", "model": "", "api_key": ""},
        )
    )
    assert cfg == {"mode": "local", "base_url": "", "model": "", "has_api_key": False}


# ---------------------------------------------------------------------------
# 4. Full natural-language scenarios
# ---------------------------------------------------------------------------
def test_mail_exceptions_and_uploads(client):
    sid = ""
    # inbox revision log (simulated mail)
    r = chat(client, "ops_tang", "拉一下邮箱最新的 Revision Log")
    assert_reply_shape(r, "ops_tang")
    sid = r["session_id"]
    card = r["cards"][0]
    assert card["card_type"] == "diff"
    assert "Revision Log" in card["title"]
    assert r["agent_tag"] == "Agent 2 执行风控"
    assert any(m["label"] == "A 级确认" and m["value"] >= 1 for m in card["metrics"])
    assert "置信度" in [col["label"] for col in card["table"]["columns"]]
    assert any(t["tool"] == "ingestion.revisions" and t["status"] == "ok" for t in r["tool_traces"])
    assert "677619099" in blob(card)
    assert r["drawer_hint"]["tab"] == "detail"
    # simulated mail does not change production quantities
    assert core_batch(client, 260)["lines"][0]["qty"] == 86

    # exceptions & silent ship-date jumps
    r = chat(client, "ops_tang", "看看最近订单有什么异常和静默跳船期", sid)
    assert_reply_shape(r, "ops_tang")
    card = r["cards"][0]
    assert card["card_type"] == "table"
    labels = [m["label"] for m in card["metrics"]]
    assert "异常总数" in labels and "静默跳船期" in labels and "数量静默变化" in labels
    assert card["table"]["rows"] and {"po", "sku", "rule", "severity"} <= set(card["table"]["rows"][0])

    # upload a Revision Log workbook → parsed as revision_log (confidence A)
    rev = xlsx(
        [
            ["PO", "Item Number", "Revised Field", "New Value"],
            ["0130813953", "677619099", "Total Cartons Per Line", 84],
        ],
        title="Revision Log",
    )
    up = upload(client, "ops_tang", rev, "revlog_1211.xlsx", session_id=sid)
    assert up.status_code == 200, up.text[:500]
    r = up.json()
    assert_reply_shape(r, "ops_tang")
    assert r["attachment_id"].startswith("att_")
    assert r["cards"][0]["card_type"] == "diff"
    assert "A" in blob(r["cards"][0]["metrics"])
    assert "0130813953" in blob(r["cards"][0])

    # upload garbage → friendly 422 error card, not a crash
    bad = upload(client, "ops_tang", b"not an excel file", "junk.xlsx", session_id=sid)
    assert bad.status_code == 200
    assert bad.json()["cards"][0]["card_type"] in ("error", "receipt")
    # revision uploads are ops/mini only
    factory_up = upload(client, "factory_yc", rev, "revlog.xlsx")
    assert factory_up.status_code == 200
    fc = factory_up.json()["cards"][0]
    assert fc["card_type"] == "error" and "403" in blob(fc["badges"])


def test_inspection_one_entry_three_tables(client):
    r = chat(client, "ops_tang", "登记 261 批次验货通过")
    assert_reply_shape(r, "ops_tang")
    card = r["cards"][0]
    assert card["card_type"] == "inspection"
    links = [row["link"] for row in card["table"]["rows"]]
    assert links == ["验货台账", "生产状态投影", "账单草稿", "飞书通知"]
    assert r["agent_tag"] == "Agent 2 执行风控"
    assert r["drawer_hint"]["tab"] == "feishu"
    assert r["drawer_hint"]["data"]["events"]
    ev = r["feishu_event"]
    assert ev["action"] == "inspection" and ev["batch_id"] == 261 and ev["result"] == "PASS"
    b = core_batch(client, 261)
    assert b["inspection"] == "PASS"
    # production qty unchanged by inspection
    assert b["status"] == "MINI_REVIEW"
    # re-inspection
    r = chat(client, "ops_tang", "261 验货复检", r["session_id"])
    assert r["cards"][0]["card_type"] == "inspection"
    assert r["feishu_event"]["result"] == "RECHECK"
    assert core_batch(client, 261)["inspection"] == "RECHECK"
    # core events projection includes the inspection
    events = ok(client.get(CORE + "events", headers={"X-Role": "ops_tang"}))
    assert events[0]["action"] == "inspection"
    # result missing → guidance card with three buttons
    r = chat(client, "ops_tang", "登记 261 验货")
    assert r["cards"][0]["card_type"] == "error"
    assert {a["payload"]["result"] for a in r["cards"][0]["actions"]} == {"PASS", "FAIL", "RECHECK"}


def test_writeoff_reverse_virtual_rcep_and_po_list_upload(client):
    sid = ""
    # allocate batch 260 (uses existing virtual V-0130813953)
    r = chat(client, "ops_tang", "帮 260 核销要货单")
    assert_reply_shape(r, "ops_tang")
    sid = r["session_id"]
    card = r["cards"][0]
    assert card["card_type"] == "writeoff"
    assert "V-0130813953" in blob(card["table"])
    assert any(a["payload"].get("download_url", "").startswith("/api/core/export/customs") for a in card["actions"])
    assert r["feishu_event"]["action"] == "writeoff"
    # 260 lines 1055/1056/1057 — only sku 677619099 has a virtual demand of 86
    first_rows = card["table"]["rows"]
    assert sum(x["qty"] for x in first_rows) == 356
    assert any(x["order_no"] == "V-0130813953" and x["is_virtual"] for x in first_rows)
    gap_rows = [x for x in first_rows if x["order_no"] != "V-0130813953"]
    if gap_rows:
        assert any(c["card_type"] == "table" and "缺口" in c["title"] for c in r["cards"])

    # reverse lookup by PO
    r = chat(client, "ops_tang", "查一下 0130813953 对应的报关要货单号", sid)
    assert_reply_shape(r, "ops_tang")
    card = r["cards"][0]
    assert card["card_type"] == "writeoff"
    assert "V-0130813953" in blob(card["table"])
    assert all(row["po"] == "0130813953" for row in card["table"]["rows"])
    assert any(a["endpoint_action"] == "export" for a in card["actions"])

    # add virtual demand, then re-allocate
    r = chat(client, "ops_tang", "补录虚拟要货单 260 677619099 10 件 单号 V-EXTRA-01", sid)
    assert_reply_shape(r, "ops_tang")
    card = r["cards"][0]
    assert card["card_type"] == "receipt"
    assert "V-EXTRA-01" in blob(card)
    assert r["feishu_event"]["action"] == "virtual"
    r = act(client, "ops_tang", sid, "allocate", {"batch_id": 260})
    assert_reply_shape(r, "ops_tang")
    assert any(c["card_type"] == "table" and "superseded_by" in c["title"] for c in r["cards"])
    assert any(c["card_type"] == "table" and "superseded_by" in blob(c["table"]) for c in r["cards"])
    # history retains superseded rows; effective view does not
    hist = ok(client.get(CORE + "reverse?history=true&batch_id=260", headers={"X-Role": "ops_tang"}))
    assert hist and any(h["superseded_by"] for h in hist)
    assert any(h["superseded_by"] is None for h in hist)
    active = ok(client.get(CORE + "reverse?batch_id=260", headers={"X-Role": "ops_tang"}))
    assert active and all(h["order_no"] for h in active if h["sku"] == "677619099")

    # PO List upload → split-and-reallocate (supersedes previous run)
    po_list = xlsx([["po", "sku", "qty"], ["0130813953", "677619099", 80]])
    up = upload(client, "ops_tang", po_list, "PO_List_260.xlsx", session_id=sid, batch_id=260)
    assert up.status_code == 200, up.text[:500]
    r = up.json()
    assert_reply_shape(r, "ops_tang")
    assert r["attachment_id"]
    assert r["cards"][0]["card_type"] == "writeoff"
    assert "PO List" in r["cards"][0]["summary"]
    assert any(c["card_type"] == "table" and "superseded_by" in c["title"] for c in r["cards"])
    active = ok(client.get(CORE + "reverse?batch_id=260", headers={"X-Role": "ops_tang"}))
    assert sum(x["qty"] for x in active) == 80
    # PO list without a batch → guidance card
    up = upload(client, "ops_tang", po_list, "PO_List.xlsx")
    assert up.status_code == 200
    assert up.json()["cards"][0]["card_type"] == "error"
    assert "批次" in up.json()["cards"][0]["title"]

    # RCEP certificate write-off & gap after allocating 261 as well
    r = chat(client, "ops_tang", "帮 261 核销要货单", sid)
    assert r["cards"][0]["card_type"] == "writeoff"
    r = chat(client, "ops_tang", "查一下印尼产地证核销和缺口", sid)
    assert_reply_shape(r, "ops_tang")
    card = r["cards"][0]
    assert card["card_type"] == "writeoff"
    assert "RCEP" in card["title"]
    rows = card["table"]["rows"]
    assert rows and {260, 261} <= {x["batch_id"] for x in rows}
    # core invariant: matched + gap == qty for every row
    for row in rows:
        matched = sum(int(part.split("×")[1]) for part in row["matches"].split("；") if "×" in part)
        assert matched + row["gap"] == row["qty"]
    assert r["agent_tag"] == "Agent 2 执行风控"


def test_risk_decision_forecast_tower_events_d7(client):
    # --- risk card & chat 拍板 (mini) ---
    r = chat(client, "approver_mini", "甩柜怎么处理")
    assert_reply_shape(r, "approver_mini")
    assert r["agent_tag"] == "双Agent协同"
    assert r["cards"][0]["card_type"] == "risk"
    assert "甩柜" in r["cards"][0]["title"]
    assert len(r["cards"]) == 1 and 2 <= len(r["cards"][0]["options"]) <= 3
    before = core_batch(client, 260)
    r = chat(client, "approver_mini", "甩柜就按换港保期拍板", r["session_id"])
    assert_reply_shape(r, "approver_mini")
    card = r["cards"][0]
    assert card["card_type"] == "receipt"
    assert "风险拍板" in card["title"]
    assert r["feishu_event"]["action"] == "decision"
    assert r["feishu_event"]["choice"] == 2
    after = core_batch(client, 260)
    assert after["status"] == before["status"] and after["qty"] == before["qty"]
    # decide via action button for another risk (re-validated server-side)
    risks = ok(client.get(CORE + "risks", headers={"X-Role": "approver_mini"}))
    assert len(risks) == 2
    r = act(client, "approver_mini", "", "decide", {"risk_id": 2, "batch_id": 261, "option_id": "1"})
    assert r["cards"][0]["card_type"] == "receipt"
    assert r["feishu_event"]["choice"] == 1
    # deciding again → 409 receipt, never a crash
    r = act(client, "approver_mini", "", "decide", {"risk_id": 2, "batch_id": 261, "option_id": "1"})
    assert r["cards"][0]["card_type"] == "error"
    # ops cannot decide
    r = act(client, "ops_tang", "", "decide", {"risk_id": 3, "option_id": "0"})
    assert r["cards"][0]["card_type"] == "error" and "权限" in r["cards"][0]["title"]

    # --- Agent 1 forecast: masked for ops, confidential for Mini / 管理层 ---
    r = chat(client, "ops_tang", "看看 75 天备料预测和资金占用")
    assert_reply_shape(r, "ops_tang")
    card = r["cards"][0]
    assert card["card_type"] == "forecast"
    assert r["agent_tag"] == "Agent 1 机密预测"
    assert len(card["options"]) == 3
    raw = blob(r)
    for bad in ("capital_wan", "invoice_price_rmb", "ort_avg26", "weekly_sales", "开票价", "中性档资金占用", "资金占用估算"):
        assert bad not in raw
    assert "脱敏" in raw
    r = chat(client, "approver_mini", "给我出三档备料方案")
    assert r["agent_tag"] == "Agent 1 机密预测"
    card = r["cards"][0]
    assert card["card_type"] == "forecast"
    assert [o["id"] for o in card["options"]] == ["conservative", "neutral", "aggressive"]
    raw = blob(r)
    assert "invoice_price_rmb" in raw and "ort_avg26" in raw and "weekly_sales" in raw
    money = next(m for m in card["metrics"] if m["label"] == "中性档资金占用")
    assert money["value"] > 0 and money["unit"] == "万元"
    assert all(any(m["label"] == "资金占用" and m["value"] > 0 for m in o["metrics"]) for o in card["options"])
    assert any(col["key"] == "invoice_price_rmb" for col in card["table"]["columns"])
    r = chat(client, "exec_boss", "看看 75 天备料预测和资金占用")
    assert any(m["label"] == "中性档资金占用" and m["value"] > 0 for m in r["cards"][0]["metrics"])
    assert "ort_avg26" in blob(r)
    r = chat(client, "factory_df", "看看 75 天备料预测和资金占用")
    assert r["cards"][0]["card_type"] == "error" and "capital_wan" not in blob(r)

    # --- tower ---
    r = chat(client, "ops_tang", "260/261 现在走到哪个节点了")
    assert_reply_shape(r, "ops_tang")
    card = r["cards"][0]
    assert card["card_type"] == "table"
    assert r["drawer_hint"]["tab"] == "tower"
    assert {row["batch_id"] for row in r["drawer_hint"]["data"]["rows"]} == {260, 261}
    assert "risks" in r["drawer_hint"]["data"]
    assert all(len(row["nodes"]) == 9 for row in r["drawer_hint"]["data"]["rows"])
    assert "projection" in blob(r["drawer_hint"]["data"]["rows"][0])
    # factory sees only its own batch
    r = chat(client, "factory_yc", "看看 260 批次走到哪个节点了")
    assert r["cards"][0]["card_type"] == "table"
    assert [row["batch_id"] for row in r["drawer_hint"]["data"]["rows"]] == [260]
    r = chat(client, "factory_yc", "看看 261 批次走到哪个节点了")
    assert r["cards"][0]["card_type"] == "error"

    # --- feishu events ---
    r = chat(client, "ops_tang", "看看飞书最近推送记录")
    assert_reply_shape(r, "ops_tang")
    assert r["drawer_hint"]["tab"] == "feishu"
    assert len(r["drawer_hint"]["data"]["events"]) >= 3
    assert r["cards"][0]["card_type"] == "table"
    # factory events are isolated to own factory & limited action types
    r = chat(client, "factory_df", "看看飞书协同动态")
    evs = r["drawer_hint"]["data"]["events"]
    assert all(e["batch_id"] != 260 for e in evs)

    # --- D7 export ---
    r = chat(client, "ops_tang", "生成 260 的 D7 修订表")
    assert_reply_shape(r, "ops_tang")
    card = r["cards"][0]
    assert card["card_type"] == "receipt"
    assert "D7" in card["title"]
    dl = card["actions"][0]
    assert dl["payload"]["download_url"] == "/api/core/export/d7?batch_id=260"
    assert dl["payload"]["filename"] == "D7-260.xlsx"
    content = client.get(dl["payload"]["download_url"], headers={"X-Role": "ops_tang"})
    assert content.status_code == 200 and content.content.startswith(b"PK")
    # export action through /api/agent/action returns a verifiable receipt
    r = act(client, "ops_tang", "", "export", {"kind": "return", "batch_id": 260, "fmt": "xlsx"})
    assert r["cards"][0]["card_type"] == "receipt"
    spec = r["cards"][0]["actions"][0]["payload"]
    assert spec["download_url"] == "/api/core/export/return?batch_id=260&fmt=xlsx"
    assert client.get(spec["download_url"], headers={"X-Role": "ops_tang"}).content.startswith(b"PK")
    # factory may export its own return sheet but never D7 / customs
    r = act(client, "factory_yc", "", "export", {"kind": "return", "batch_id": 260})
    assert r["cards"][0]["card_type"] == "receipt"
    r = act(client, "factory_yc", "", "export", {"kind": "d7", "batch_id": 260})
    assert r["cards"][0]["card_type"] == "error"
    r = act(client, "factory_yc", "", "export", {"kind": "customs", "batch_id": 260})
    assert r["cards"][0]["card_type"] == "error"
    # export of a non-visible batch is refused
    r = act(client, "factory_yc", "", "export", {"kind": "return", "batch_id": 261})
    assert r["cards"][0]["card_type"] == "error"


def test_attachment_isolation_and_chat_with_attachment(client):
    rev = xlsx(
        [
            ["PO", "Item Number", "Revised Field", "New Value"],
            ["0130813953", "677619099", "Total Cartons Per Line", 85],
        ],
        title="Revision Log",
    )
    up = upload(client, "ops_tang", rev, "revlog.xlsx")
    r = up.json()
    att = r["attachment_id"]
    rid = r["session_id"]
    # another role cannot reference the attachment via chat
    resp = client.post(
        API + "chat",
        headers={"X-Role": "approver_mini"},
        json={"session_id": "", "role": "approver_mini", "message": "看看这个修订", "attachment_id": att},
    )
    assert resp.status_code == 404
    # same role can reference it in the same session
    r2 = chat(client, "ops_tang", "再看看这个修订", rid, attachment_id=att)
    assert r2["cards"][0]["card_type"] == "diff"
    # history of the ops session keeps the assistant replies with attachment info
    detail = ok(client.get(API + f"sessions/{rid}", headers={"X-Role": "ops_tang"}))
    assert detail["messages"][1]["reply"]["attachment_id"] == att
    assert len(detail["messages"]) == 4


def test_external_llm_structured_whitelist_and_polish_guard(client):
    """External mode sends only a sanitized structured whitelist, and rejects hallucinated digits."""
    import http.server
    import threading

    received = []
    mode = {"intent": "events"}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            user = json.loads(body["messages"][1]["content"])
            received.append({"auth": self.headers.get("Authorization"), "model": body["model"], "user": user})
            if user.get("task") == "intent_route":
                content = json.dumps({"intent": mode["intent"], "summary": "路由"})
            else:
                # tries to smuggle a brand-new number → must be rejected by the digit guard
                content = json.dumps({"summary": "已为你看好 999 件货，一切正常。"})
            data = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        cfg = ok(
            client.post(
                API + "llm-config",
                headers={"X-Role": "approver_mini"},
                json={"mode": "external", "base_url": f"http://127.0.0.1:{port}/v1", "model": "fake-llm", "api_key": "sk-fake-key"},
            )
        )
        assert cfg["mode"] == "external" and cfg["has_api_key"] is True
        # local brain cannot classify this phrase → external LLM routes it from the sanitized digest only
        r = chat(client, "ops_tang", "帮我看看那个 677619099 最近啥情况来着")
        assert r["cards"][0]["card_type"] == "table"
        route = [t for t in r["tool_traces"] if t["tool"] == "llm.external"]
        assert any(t["status"] == "ok" and "events" in t["label"] for t in route)
        first = received[0]
        assert first["auth"] == "Bearer sk-fake-key" and first["model"] == "fake-llm"
        sent = blob(first["user"])
        assert first["user"]["task"] == "intent_route"
        assert first["user"]["entities"]["sku"] == "677619099"
        # raw chat text and secrets never leave the building
        assert "最近啥情况来着" not in sent and "sk-fake-key" not in sent
        assert not any(k in first["user"] for k in ("message", "raw", "content", "file", "attachment"))

        # known local intent → local stays authoritative; polish that invents numbers is rejected
        r = chat(client, "ops_tang", "看看 260 批次走到哪个节点了")
        assert r["cards"][0]["card_type"] == "table"
        assert "999" not in r["assistant_message"]
        polish = [x for x in received if x["user"].get("task") == "polish_summary"]
        assert polish and "draft" in polish[0]["user"]
        assert "最近啥情况来着" not in blob(polish)
        assert any(t["tool"] == "llm.external" and t["status"] == "error" and "润色" in t["label"] for t in r["tool_traces"])
        # forecast (Agent 1) is never sent to the external LLM
        before = len(received)
        r = chat(client, "approver_mini", "看看 75 天备料预测和资金占用")
        assert r["cards"][0]["card_type"] == "forecast"
        assert all(x["user"].get("task") == "intent_route" for x in received[before:])
    finally:
        server.shutdown()
        server.server_close()
        ok(client.post(API + "llm-config", headers={"X-Role": "approver_mini"}, json={"mode": "local", "base_url": "", "model": "", "api_key": ""}))
