import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from io import BytesIO

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from backend.core import db
from backend.core import models as m
from backend.core.config import SENSITIVE_KEYS, SOURCE_DIR, SOURCE_FILES
from backend.core.engines.line_level import parse_line_level_excel
from backend.core.engines.revision_form import verify_revision_workbook
from backend.core.rbac import sanitize_for_llm
from backend.main import app


@pytest.fixture(scope="module")
def baseline(tmp_path_factory):
    engine = create_engine(
        "sqlite:///" + (tmp_path_factory.mktemp("db") / "test.db").as_posix(),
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
    import shutil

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


api = "/api/core/"
mini = {"X-Role": "approver_mini"}
factory = {"X-Role": "factory_yc"}


def ok(r):
    assert r.status_code == 200, r.text[:500]
    return r.json()


def test_seed(client):
    assert ok(client.get("/health"))["db"]["snapshots"] == 5
    s = ok(client.get(api + "stats"))
    assert (s["snapshots"][0]["lines"], s["snapshots"][0]["pos"]) == (1312, 534)
    assert s["snapshots"][1]["lines"] == 1293
    assert [
        s[k]
        for k in (
            "return_pos",
            "containers",
            "demand_lines",
            "orders",
            "certificates",
            "active_skus",
        )
    ] == [13, 25, 277, 59, 641, 20]
    assert set(s["health"]["quarantined"]) == {"688933902", "689057120"}
    assert any(
        r["rule"] == "ORIGIN_MISMATCH"
        for r in ok(client.get(api + "exceptions?snapshot_id=1"))
    )
    for name in ["us_dec2", "us_jul20", "ca_aug7", "ca_oct28"]:
        p = parse_line_level_excel(SOURCE_DIR / SOURCE_FILES[name])
        assert p["market"] == name[:2].upper()
        assert ("69" if name in ("us_dec2", "ca_oct28") else "38") in p[
            "schema_version"
        ]


def test_solver(client):
    for i in (260, 261):
        for params in [
            {},
            dict(
                mode="refit",
                inventory={"677619099": 30, "677770290": 15},
                delay_days=7,
                port_fee=3000,
            ),
        ]:
            result = ok(
                client.post(api + f"batches/{i}/solve", json=params, headers=mini)
            )
            assert len(result["options"]) == 3
            for o in result["options"]:
                assert o["units"] and all(
                    u["layout"] and u["effective_cbm"] <= u["capacity_cbm"]
                    for u in o["units"]
                )
                if params:
                    assert o["capital_wan_days"] > 0
                    assert all(
                        t["planned"] <= t["available"] for t in o["factory_comparison"]
                    )


def test_lock_diff(client):
    url = api + "batches/260/transition"

    def act(action, h=None, **kw):
        return client.post(url, headers=h, json=dict(action=action, **kw))

    assert act("lock", {"X-Role": "doc_he"}).status_code == 403
    assert ok(act("lock", mini))["status"] == "LOCKED"
    assert act("edit", quantities={"1055": 9}).status_code == 423
    wb = openpyxl.Workbook()
    wb.active.append(["PO", "Item Number", "Revised Field", "New Value"])
    wb.active.append(["0130813953", "677619099", "Total Cartons Per Line", 84])
    buf = BytesIO()
    wb.save(buf)
    assert (
        ok(client.post(api + "upload", files={"file": ("rev.xlsx", buf.getvalue())}))[
            "counts"
        ]["A"]
        == 1
    )

    def upload(p):
        return client.post(api + "upload", files={"file": (p.name, p.read_bytes())})

    r = upload(next(SOURCE_DIR.glob("*DEC_8*")))
    assert r.status_code == 423 and r.json()["detail"]["counts"]["A"]
    r = upload(SOURCE_DIR / SOURCE_FILES["us_dec2"])
    data = r.json().get("detail", r.json())
    assert data["counts"]["B"] and data["counts"]["C"]
    assert ok(client.get(api + "batches/260"))["lines"][0]["qty"] == 86
    assert act("request").status_code == 422
    assert ok(act("request", evidence="D7-039"))["status"] == "CHANGE_REQUESTED"
    assert act("unlock", {"X-Role": "doc_he"}).status_code == 403
    ok(act("unlock", mini))
    ok(act("edit", quantities={"1055": 84}))
    ok(act("relock", mini))
    assert act("edit", quantities={"1055": 12}).status_code == 423
    with db.SessionLocal() as s:
        assert (
            s.query(m.AuditLog).filter_by(action="unlock").count() == 1
            and s.query(m.Review).count()
        )


def test_ledger(client):
    def run(i, data):
        return ok(client.post(api + f"batches/{i}/allocate", json=data))

    first = run(260, {})
    assert first["rows"][0]["is_virtual"]
    assert (
        ok(client.get(api + "reverse?po=0130813953&sku=677619099"))[0]["order_no"]
        == "V-0130813953"
    )
    new = run(260, dict(po_list=[dict(po="0130999999", sku="677619099", qty=12)]))
    assert new["delta"] and new["physical"] == 12
    assert (
        ok(client.get(api + "reverse?history=true&batch_id=260"))[0]["superseded_by"]
        == new["run"]
    )
    run(261, {})
    rows = ok(client.get(api + "rcep"))
    assert (
        len(rows) > 1
        and rows[0]["matches"]
        and rows == sorted(rows, key=lambda x: x["ship_date"])
    )
    assert all(sum(c["qty"] for c in r["matches"]) + r["gap"] == r["qty"] for r in rows)


def test_inspection(client):
    r = ok(client.post(api + "batches/261/inspection", json={"result": "PASS"}))
    with db.SessionLocal() as s:
        assert (
            s.get(m.Batch, 261).inspection == "PASS"
            and s.get(m.Bill, r["bill_id"]).data["inspection_id"] == r["inspection_id"]
        )
    assert ok(client.get(api + "events"))[0]["action"] == "inspection"
    assert len(ok(client.get(api + "risks"))) == 3
    assert len(ok(client.get(api + "tower?batch_id=261"))[0]["nodes"]) == 9


def test_security(client):
    assert sanitize_for_llm(
        {
            "nested": [
                {k: 88 for k in SENSITIVE_KEYS}
                | {"ORT": 90, "成本": 8, "capital_wan": 123, "sku": 5}
            ]
        }
    ) == {"nested": [{"sku": 5}]}
    assert all(
        b["factory"] == "YC" for b in ok(client.get(api + "batches", headers=factory))
    )
    assert client.get(api + "batches/261", headers=factory).status_code == 404
    assert (
        client.get(api + "forecast?role=exec_boss", headers=factory).status_code == 403
    )
    assert "capital_wan" not in ok(client.get(api + "forecast"))["options"][0]
    assert len(ok(client.get(api + "forecast", headers=mini))["options"]) == 3
    assert client.get(api + "export/customs", headers=factory).status_code == 403
    assert client.get(
        api + "export/return?batch_id=260", headers=factory
    ).content.startswith(b"PK")
    assert client.get(api + "export/customs?fmt=csv").content.startswith(
        bytes.fromhex("efbbbf")
    )


def test_d7(client, tmp_path):
    p = tmp_path / "D7.xlsx"
    p.write_bytes(client.get(api + "export/d7?batch_id=260").content)
    info = verify_revision_workbook(p)
    assert (
        info["template_preserved"]
        and info["full_sheet_dv_preserved"]
        and info["dropdown_counts"]["comments"] == 41
    )
    assert (
        client.post(
            api + "batches/260/d7", json={"1055": {"comment": "unknown"}}
        ).status_code
        == 422
    )


def test_boundary():
    from backend.core.config import DEFAULT_RULE_CONFIG
    from backend.core.engines.solver import SolverLineInput, solve_strategy

    for n, engine in [(80, "cpsat"), (81, "heuristic")]:
        lines = [
            SolverLineInput(
                i,
                "001",
                str(i),
                "40",
                str(i),
                "",
                "bike",
                "DF",
                "BIKE",
                "HOUSTON-STORAGE",
                "",
                None,
                None,
                "",
                1,
                0.2,
            )
            for i in range(n)
        ]
        result = solve_strategy(lines, "balanced", DEFAULT_RULE_CONFIG, [])
        assert result["engine_used"] == engine
        assert result["total_qty_plan"] == n


def test_approval(client):
    url = api + "batches/261/"
    plan = ok(client.post(url + "solve", headers=mini, json={}))["options"][0]
    assert (
        client.post(
            url + "transition", json={"action": "lock", "version": 99}, headers=mini
        ).status_code
        == 409
    )
    r = ok(
        client.post(
            url + "transition",
            json={"action": "lock", "plan_id": plan["plan_id"]},
            headers=mini,
        )
    )
    prior = ok(client.get(url[:-1]))["lines"]
    ok(
        client.post(
            url + "transition",
            headers={"X-Role": "factory_df"},
            json={"action": "feedback", "quantities": {"1058": 10}},
        )
    )
    assert ok(client.get(url[:-1]))["lines"] == prior
    assert r["qty"] == plan["total_qty_plan"]


def test_upload_and_forecast(client):
    ok(client.post(api + "batches/260/allocate", json={}))
    wb = openpyxl.Workbook()
    wb.active.append(["po", "sku", "qty"])
    wb.active.append(["0130813953", "677619099", 10])
    buf = BytesIO()
    wb.save(buf)
    r = ok(
        client.post(
            api + "batches/260/po-list", files={"file": ("list.xlsx", buf.getvalue())}
        )
    )
    assert r["physical"] == 10 and r["superseded"]
    assert (
        ok(client.post(api + "forecast/677619099", headers=mini, json=[20] * 26))[
            "options"
        ][1]["items"][0]["weekly_sales"]
        == 20
    )
    assert (
        ok(client.post(api + "risks/1/decide?choice=0", headers=mini))["decision"][
            "delay_days"
        ]
        == 7
    )
    assert client.post(api + "risks/1/decide?choice=0", headers=mini).status_code == 409
