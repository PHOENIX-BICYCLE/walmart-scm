"""End-to-end API workflow tests against an isolated temporary SQLite database."""

from __future__ import annotations

import io
from datetime import date

import openpyxl
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.config as cfg
import app.database as db_mod
import app.main as main_mod


def _build_client(tmp_path):
    db_file = tmp_path / "test_scm.db"
    up_dir = tmp_path / "uploads"
    up_dir.mkdir(parents=True, exist_ok=True)
    cfg.settings.upload_dir = str(up_dir)

    test_engine = create_engine(f"sqlite:///{db_file}", future=True, connect_args={"check_same_thread": False})

    @event.listens_for(test_engine, "connect")
    def _fk(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    test_session_local = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    main_mod.engine = test_engine
    main_mod.SessionLocal = test_session_local

    def _override_db():
        db = test_session_local()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[db_mod.get_db] = _override_db
    return TestClient(main_mod.app)


def _make_line_level(ship_date_str: str, include_missing: bool = False) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Supplier Input"
    ws.append(["Instruction header"])
    ws.append([
        "Dept Nbr", "PO Nbr", "PO Line Number", "PO Create Date (MM/DD/YYYY)", "PO Type",
        "Item Number", "Product Description", "PO Item Qty", "Event Code", "Destination Port",
        "PO Ship Date (Original) (MM/DD/YYYY)", "PO Ship Date (Revised) (MM/DD/YYYY)",
    ])
    ws.append(["07", "9900010001", "1", "12/02/2026", 40, "677619099", "20IN CC FOLDING E-BIKE", 86, "POSREPWK16", "STATESBORO-STORAGE", "03/15/2027", ship_date_str])
    ws.append(["07", "9900010002", "1", "12/02/2026", 40, "664710020", "27.5M CC E-COMMUTER", 50, "POSREPWK16", "EASTVALE-STORAGE", "03/15/2027", "03/15/2027"])
    if include_missing:
        ws.append(["07", "9900010003", "1", "", 40, "677619100", "27.5M CC E-STEP THRU", 30, "POSREPWK16", "", "03/15/2027", "03/15/2027"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_full_mvp_lifecycle(tmp_path):
    with _build_client(tmp_path) as client:
        assert client.get("/api/health").status_code == 200
        assert len(client.get("/api/v1/mdm/ports").json()) == 16
        assert len(client.get("/api/v1/mdm/port-pair-rules").json()) == 9

        # Load non-sensitive demo SKUs & orders
        demo = client.post("/api/v1/orders/load-demo")
        assert demo.status_code == 200
        assert demo.json()["skus_added"] >= 9

        # Upload Line Level v1 -> catches CN item mismatch and missing fields
        r1 = client.post(
            "/api/v1/orders/upload",
            data={"market": "US", "source_type": "LINE_LEVEL"},
            files={"file": ("ll_v1.xlsx", _make_line_level("03/15/2027", include_missing=True), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert r1.status_code == 200
        body1 = r1.json()["snapshot"]
        assert body1["new_rows"] == 3
        assert body1["exception_rows"] >= 2
        assert "美国CPV查询" in body1["cpv_broadcast_text"]

        # Upload Line Level v2 with jumped ship date -> catches SHIP_DATE_JUMP diff & exception
        r2 = client.post(
            "/api/v1/orders/upload",
            data={"market": "US", "source_type": "LINE_LEVEL"},
            files={"file": ("ll_v2.xlsx", _make_line_level("04/05/2027", include_missing=False), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert r2.status_code == 200
        snap2_id = r2.json()["snapshot"]["id"]
        diffs = client.get(f"/api/v1/orders/snapshots/{snap2_id}/diffs").json()
        assert any(d["diff_type"] == "SHIP_DATE_JUMP" and not d["is_expected_pending_revision"] for d in diffs)

        # Toggle SOP rule and confirm port_pair_rule synchronizes
        patch_rule = client.patch("/api/v1/mdm/system-rules/df_allow_same_port_40_43", json={"value_json": True})
        assert patch_rule.status_code == 200
        pairs = client.get("/api/v1/mdm/port-pair-rules").json()
        same_pairs = [p for p in pairs if p["rule_type"] == "SAME_PORT_40_43"]
        assert all(p["allow_pedal"] is True for p in same_pairs)
        # Restore conservative default
        client.patch("/api/v1/mdm/system-rules/df_allow_same_port_40_43", json={"value_json": False})

        # Solve YC containers -> produces 3 strategy plans
        solve = client.post("/api/v1/containers/solve", json={"title": "YC 12.2 E2E", "market": "US", "factory_code": "YC"})
        assert solve.status_code == 200
        batch = solve.json()
        assert len(batch["plans"]) == 3
        plan = batch["plans"][0]
        assert plan["total_containers"] >= 4
        first_item = plan["units"][0]["items"][0]

        # Manual inline qty edit triggers instant recalculation
        adj = client.patch(f"/api/v1/containers/alloc-items/{first_item['id']}", json={"sh_suggested_qty": first_item["sh_suggested_qty"] + 2})
        assert adj.status_code == 200

        # Export color-coded FCL Excel and re-import as factory return
        exp_fcl = client.get(f"/api/v1/containers/plans/{plan['id']}/export-xlsx")
        assert exp_fcl.status_code == 200
        imp_ret = client.post(
            f"/api/v1/containers/plans/{plan['id']}/import-return",
            files={"file": ("yc_return.xlsx", exp_fcl.content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert imp_ret.status_code == 200
        assert imp_ret.json()["matched_rows"] >= 1

        # Confirm plan & create D7 revision batch
        conf = client.post(f"/api/v1/containers/plans/{plan['id']}/confirm")
        assert conf.status_code == 200 and conf.json()["status"] == "FINALIZED"

        rev_resp = client.post("/api/v1/revisions/from-plan", json={"plan_id": plan["id"]})
        assert rev_resp.status_code == 200
        rev = rev_resp.json()
        assert rev["form_type"] == "D7"
        assert len(rev["items"]) >= 1

        # Guard: cannot submit Retail Link Revision Log before buyer approves email
        bad_trans = client.post(f"/api/v1/revisions/{rev['id']}/transition", json={"action": "SUBMIT_REVLOG"})
        assert bad_trans.status_code == 400

        # Complete dual-state approval workflow
        for act in ("SEND_EMAIL", "BUYER_APPROVE", "SUBMIT_REVLOG", "REVLOG_APPROVE"):
            tr = client.post(f"/api/v1/revisions/{rev['id']}/transition", json={"action": act, "note": f"ok {date.today()}"})
            assert tr.status_code == 200
        assert tr.json()["revlog_stage_status"] == "REVLOG_APPROVED"

        # Export D7 Excel and verify 3 official sheets + DataValidation + 41 comment options
        d7_xlsx = client.get(f"/api/v1/revisions/{rev['id']}/export-xlsx")
        assert d7_xlsx.status_code == 200
        wb = openpyxl.load_workbook(io.BytesIO(d7_xlsx.content))
        assert wb.sheetnames == ["Scenarios", "RequestForm", "DropdownList"]
        assert len(wb["RequestForm"].data_validations.dataValidation) == 3
        assert wb["DropdownList"].max_row == 42

        # Dashboard & audit logs reflect entire run
        dash = client.get("/api/v1/dashboard/summary").json()
        assert dash["kpis"]["open_po_lines"] >= 15
        assert dash["sop_defaults"]["df_allow_same_port_40_43"] is False
        assert dash["sop_defaults"]["maap_flow_offset_days"] == 3
        assert len(client.get("/api/v1/revisions/audit-logs").json()) >= 5
