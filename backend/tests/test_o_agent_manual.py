"""End-to-end tests for Manual v2.1 O-Agent pure-conversational workflows:
- Single Final PO LIST for Feishu Kanban + 7-role RBAC & price stripping
- 7-class daily SLA warnings & role isolation
- Smart Factory Return Sheet (.xlsx / .csv) auto-detection & SKU-based chat writeback
- Forward dual-stage D7 + Retail Link Revision Log & dual-track BV inspection + payment slip
- Reverse flows: Mini D7 rejection -> re-plan -> lock, 5-step PO cancellation + allocation release, and OTIF 5-step delay/shortage loop
"""

import csv
import sys
from io import BytesIO, StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import openpyxl

from backend.tests.test_agent import (
    CORE,
    ROLES,
    assert_reply_shape,
    baseline,  # noqa: F401 - pytest fixture
    blob,
    chat,
    client,  # noqa: F401 - pytest fixture
    core_batch,
    ok,
    upload,
    xlsx,
)


def _find_batch_by(c, *, status=None, factory=None, category=None, role="ops_tang"):
    batches = ok(c.get(CORE + "batches", headers={"X-Role": role}))
    for b in batches:
        if status and b["status"] != status:
            continue
        if factory and b["factory"] != factory:
            continue
        if category and b["category"] != category:
            continue
        return b
    return None


def test_final_po_list_permissions_export_and_feishu_sync(client):
    # 1. Ops, Approver, and Exec Boss can generate Final PO LIST via natural chat
    for r in ("ops_tang", "approver_mini", "exec_boss"):
        rep = chat(client, r, "输出最终版 PO LIST 对接飞书")
        assert_reply_shape(rep, r)
        assert rep["cards"][0]["card_type"] == "receipt"
        assert "最终版 PO LIST" in rep["cards"][0]["title"]
        dl_urls = [a["payload"].get("download_url", "") for a in rep["cards"][0]["actions"]]
        assert any("/api/core/export/po_list" in u and "fmt=xlsx" in u for u in dl_urls)
        assert any("/api/core/export/po_list" in u and "fmt=csv" in u for u in dl_urls)

    # 2. Core JSON structure, Manual §1 7 PO statuses, and strict zero-price guarantee
    po_data = ok(client.get(CORE + "feishu/po-list", headers={"X-Role": "ops_tang"}))
    assert po_data["total_lines"] > 0
    assert len(po_data["columns"]) == 29
    assert len(po_data["feishu_bitable_records"]) == po_data["total_lines"]
    valid_statuses = {
        "📥 已接收",
        "🧮 算柜中",
        "🔄 调整中",
        "🏭 已下要货单",
        "🔍 待验货",
        "📦 已出运",
        "❌ 已取消",
    }
    for row in po_data["rows"]:
        assert row["po_status"] in valid_statuses
        assert row["close_date"] >= row["ship_date_final"]
    dumped = blob(po_data).lower()
    for forbidden in ("fob", "store_cost", "net_fob", "unit_price", "开票价"):
        assert forbidden not in dumped

    # 3. Category isolation for Doc roles
    gan_data = ok(client.get(CORE + "feishu/po-list", headers={"X-Role": "doc_gan"}))
    assert gan_data["total_lines"] > 0
    assert all(r["category_cn"] == "自行车" for r in gan_data["rows"])

    he_data = ok(client.get(CORE + "feishu/po-list", headers={"X-Role": "doc_he"}))
    assert he_data["total_lines"] > 0
    assert all(r["category_cn"] != "自行车" for r in he_data["rows"])

    # 4. Factory roles strictly blocked (403 on core API, error card in chat)
    for fac_role in ("factory_yc", "factory_df"):
        assert client.get(CORE + "feishu/po-list", headers={"X-Role": fac_role}).status_code == 403
        assert client.get(CORE + "export/po_list?fmt=xlsx", headers={"X-Role": fac_role}).status_code == 403
        assert client.post(CORE + "feishu/sync-po-list", headers={"X-Role": fac_role}, json={}).status_code == 403
        fac_rep = chat(client, fac_role, "输出最终版 PO LIST 对接飞书")
        assert_reply_shape(fac_rep, fac_role)
        assert fac_rep["cards"][0]["card_type"] == "error"

    # 5. Export .xlsx (2 sheets) and .csv (UTF-8 BOM)
    rx = client.get(CORE + "export/po_list?fmt=xlsx", headers={"X-Role": "ops_tang"})
    assert rx.status_code == 200
    wb = openpyxl.load_workbook(BytesIO(rx.content), read_only=True)
    assert wb.sheetnames == ["最终版PO_LIST(飞书看板)", "飞书看板对接说明"]
    wb.close()

    rc = client.get(CORE + "export/po_list?fmt=csv", headers={"X-Role": "ops_tang"})
    assert rc.status_code == 200
    assert rc.content.startswith(b"\xef\xbb\xbf")
    parsed_csv = list(csv.reader(StringIO(rc.content.decode("utf-8-sig"))))
    assert len(parsed_csv) == po_data["total_lines"] + 1

    # 6. Feishu Kanban sync via chat + exec_boss write-protection
    sync_rep = chat(client, "ops_tang", "同步最终版 PO LIST 到飞书看板")
    assert_reply_shape(sync_rep, "ops_tang")
    assert sync_rep["feishu_event"] and sync_rep["feishu_event"]["action"] == "po_list_sync"
    assert client.post(CORE + "feishu/sync-po-list", headers={"X-Role": "exec_boss"}, json={}).status_code == 403


def test_seven_class_sla_warnings_and_role_isolation(client):
    for r in ROLES:
        rep = chat(client, r, "看看今日 7 类超期预警")
        assert_reply_shape(rep, r)
        assert rep["cards"][0]["card_type"] == "table"

    yc_rows = ok(client.get(CORE + "sla-warnings", headers={"X-Role": "factory_yc"}))
    for w in yc_rows:
        assert w["type"] not in ("COO_WEEKLY", "MAIL_TIMEOUT", "D7_APPROVAL_TIMEOUT", "REVLOG_PENDING")
        assert "丹凤" not in blob(w)

    df_rows = ok(client.get(CORE + "sla-warnings", headers={"X-Role": "factory_df"}))
    for w in df_rows:
        assert w["type"] not in ("COO_WEEKLY", "MAIL_TIMEOUT", "D7_APPROVAL_TIMEOUT", "REVLOG_PENDING")
        assert "悦驰" not in blob(w)


def test_smart_factory_return_upload_and_sku_chat_feedback(client):
    # 1. Approver locks batch 260 via plain chat, then YC factory drops return sheet (.xlsx) WITHOUT batch_id or line_id
    if core_batch(client, 260)["status"] == "MINI_REVIEW":
        chat(client, "approver_mini", "把 260 锁单")
    b260 = core_batch(client, 260, "factory_yc")
    assert b260["status"] == "LOCKED"
    first_ln = b260["lines"][0]
    new_qty = max(1, int(first_ln["qty"]) - 4)

    sheet_bytes = xlsx(
        [
            ["PO号", "Item NBR", "实装数量"],
            [first_ln["po"], first_ln["sku"], new_qty],
        ],
        title="YC算柜返表",
    )
    r_up = upload(client, "factory_yc", sheet_bytes, "悦驰算柜返表_260.xlsx")
    rep_up = ok(r_up)
    assert_reply_shape(rep_up, "factory_yc")
    assert "工厂返表已自动回写" in rep_up["cards"][0]["title"]

    po_260 = ok(client.get(CORE + "feishu/po-list?batch_id=260", headers={"X-Role": "ops_tang"}))
    po_row = next(
        r for r in po_260["rows"] if str(r["po_nbr"]) == str(first_ln["po"]) and str(r["item_number"]) == str(first_ln["sku"])
    )
    assert po_row["factory_actual_qty"] == new_qty
    assert po_row["qty_final"] == new_qty

    # 2. Conversational SKU-based feedback ("回填 260 <9-digit SKU> 实装 <qty>") and "全部按原数回填"
    sku_rep = chat(client, "factory_yc", f"回填 260 {first_ln['sku']} 实装 {first_ln['qty']}")
    assert_reply_shape(sku_rep, "factory_yc")
    po_260_restored = ok(client.get(CORE + "feishu/po-list?batch_id=260", headers={"X-Role": "ops_tang"}))
    po_row_restored = next(
        r
        for r in po_260_restored["rows"]
        if str(r["po_nbr"]) == str(first_ln["po"]) and str(r["item_number"]) == str(first_ln["sku"])
    )
    assert po_row_restored["factory_actual_qty"] == first_ln["qty"]

    all_rep = chat(client, "factory_yc", "260 全部按原数回填实装")
    assert_reply_shape(all_rep, "factory_yc")

    # 3. Ops drops a .csv Factory Return Sheet on a DRAFT/PLANNING batch to update planned quantities
    draft_b = _find_batch_by(client, status="DRAFT", role="ops_tang") or _find_batch_by(
        client, status="PLANNING", role="ops_tang"
    )
    assert draft_b is not None
    draft_detail = core_batch(client, draft_b["batch_id"], "ops_tang")
    d_ln = draft_detail["lines"][0]
    csv_buf = StringIO()
    writer = csv.writer(csv_buf)
    writer.writerow(["PO", "SKU", "工厂算柜"])
    writer.writerow([d_ln["po"], d_ln["sku"], int(d_ln["qty"]) + 2])
    r_csv = upload(
        client,
        "ops_tang",
        csv_buf.getvalue().encode("utf-8-sig"),
        "DF算柜返表.csv",
        message=f"按返表更新批次 {draft_b['batch_id']}",
    )
    rep_csv = ok(r_csv)
    assert_reply_shape(rep_csv, "ops_tang")
    assert "工厂返表已自动回写" in rep_csv["cards"][0]["title"]
    draft_after = core_batch(client, draft_b["batch_id"], "ops_tang")
    d_ln_after = next(x for x in draft_after["lines"] if x["line_id"] == d_ln["line_id"])
    assert d_ln_after["qty"] == int(d_ln["qty"]) + 2


def test_forward_dual_stage_revlog_and_dual_track_bv_payment(client):
    if core_batch(client, 260)["status"] == "MINI_REVIEW":
        chat(client, "approver_mini", "把 260 锁单")

    # 1. Dual-stage D7 -> Retail Link Revision Log tracking
    fac_deny = chat(client, "factory_yc", "登记 260 已提 Revision Log")
    assert fac_deny["cards"][0]["card_type"] == "error"

    sub_rep = chat(client, "ops_tang", "登记 260 已提 Revision Log")
    assert_reply_shape(sub_rep, "ops_tang")
    po_mid = ok(client.get(CORE + "feishu/po-list?batch_id=260", headers={"X-Role": "ops_tang"}))
    assert all("已提RevLog待系统终审" in r["d7_revlog_status"] for r in po_mid["rows"])

    app_rep = chat(client, "ops_tang", "260 的 Revision Log 终审通过")
    assert_reply_shape(app_rep, "ops_tang")
    po_done = ok(client.get(CORE + "feishu/po-list?batch_id=260", headers={"X-Role": "ops_tang"}))
    assert all("RevLog系统终审已通过" in r["d7_revlog_status"] for r in po_done["rows"])

    # 2. Dual-track BV inspection booking + ERP payment slip + invoice loop with strict role boundaries
    cross_fac = chat(client, "factory_df", "260 货好申请验货")
    assert cross_fac["cards"][0]["card_type"] == "error"

    r1 = chat(client, "factory_yc", "260 货好申请验货")
    assert_reply_shape(r1, "factory_yc")
    assert r1["feishu_event"]["action"] == "bv_factory_ready"

    doc_book_deny = chat(client, "doc_he", "预约 260 BV验货")
    assert doc_book_deny["cards"][0]["card_type"] == "error"

    r2 = chat(client, "ops_tang", "预约 260 BV验货")
    assert_reply_shape(r2, "ops_tang")
    assert r2["feishu_event"]["action"] == "bv_book_bv"

    # BIKE doc cannot touch EBIKE batch 260 payment slip
    wrong_doc = chat(client, "doc_gan", "登记 260 验货水单已付")
    assert wrong_doc["cards"][0]["card_type"] == "error"

    r3 = chat(client, "doc_he", "登记 260 验货水单已付")
    assert_reply_shape(r3, "doc_he")
    assert r3["feishu_event"]["action"] == "bv_upload_slip"

    r4 = chat(client, "ops_tang", "260 水单已发BV并催票")
    assert_reply_shape(r4, "ops_tang")
    assert r4["feishu_event"]["action"] == "bv_send_bv_invoice"

    r5 = chat(client, "ops_tang", "260 BV发票已回")
    assert_reply_shape(r5, "ops_tang")
    po_bv = ok(client.get(CORE + "feishu/po-list?batch_id=260", headers={"X-Role": "ops_tang"}))
    assert all("发票已回" in r["bv_payment_status"] for r in po_bv["rows"])


def test_reverse_flows_d7_reject_po_cancel_and_otif_delay(client):
    # --- Reverse Flow 1: Mini rejects D7 -> PLANNING -> re-submit -> LOCKED ---
    rev_batch = _find_batch_by(client, status="MINI_REVIEW", role="ops_tang")
    if rev_batch is None:
        cand = _find_batch_by(client, status="PLANNING", role="ops_tang") or _find_batch_by(
            client, status="DRAFT", role="ops_tang"
        )
        assert cand is not None
        chat(client, "ops_tang", f"把 {cand['batch_id']} 提交锁单审批")
        bid_rev = cand["batch_id"]
    else:
        bid_rev = rev_batch["batch_id"]

    rej = chat(client, "approver_mini", f"不同意 {bid_rev} 方案退回重调，装柜率偏低")
    assert_reply_shape(rej, "approver_mini")
    assert core_batch(client, bid_rev)["status"] == "PLANNING"

    po_adj = ok(client.get(CORE + f"feishu/po-list?batch_id={bid_rev}", headers={"X-Role": "ops_tang"}))
    assert all(r["po_status"] == "🔄 调整中" for r in po_adj["rows"])

    chat(client, "ops_tang", f"把 {bid_rev} 提交锁单审批")
    assert core_batch(client, bid_rev)["status"] == "MINI_REVIEW"
    chat(client, "approver_mini", f"把 {bid_rev} 锁单")
    assert core_batch(client, bid_rev)["status"] == "LOCKED"

    # --- Reverse Flow 3: OTIF 5-step delay & shortage loop (test on batch 260 before cancelling it) ---
    s_rep = chat(client, "factory_yc", "260 缺料预计延期 5 天")
    assert_reply_shape(s_rep, "factory_yc")
    assert s_rep["feishu_event"]["action"] == "shortage_alert"

    v_rep = chat(client, "doc_he", "260 已查有替代保期船期可按时出运")
    assert_reply_shape(v_rep, "doc_he")
    assert v_rep["feishu_event"]["action"] == "vessel_check"

    d_rep = chat(client, "ops_tang", "诊断 260 延期风险")
    assert_reply_shape(d_rep, "ops_tang")
    assert "已核查" in blob(d_rep["cards"][0]["table"])

    # --- Reverse Flow 2: 5-step PO Cancellation (staged on LOCKED for Ops, confirmed by Mini + writeoff release) ---
    if core_batch(client, 260)["status"] != "LOCKED":
        chat(client, "approver_mini", "把 260 锁单")
    chat(client, "ops_tang", "帮 260 核销要货单")
    staged = chat(client, "ops_tang", "客户邮件通知取消批次 260")
    assert_reply_shape(staged, "ops_tang")
    # Ops alone cannot immediately cancel a FROZEN/LOCKED batch — must stay LOCKED awaiting Mini
    assert core_batch(client, 260)["status"] == "LOCKED"
    assert staged["feishu_event"]["action"] == "cancel_requested"

    confirmed = chat(client, "approver_mini", "确认取消批次 260")
    assert_reply_shape(confirmed, "approver_mini")
    assert core_batch(client, 260)["status"] == "CANCELLED"
    po_canc = ok(client.get(CORE + "feishu/po-list?batch_id=260", headers={"X-Role": "ops_tang"}))
    assert all(r["po_status"] == "❌ 已取消" for r in po_canc["rows"])


def test_lan_multi_user_role_key_enforcement(client, tmp_path, monkeypatch):
    import json
    from backend.core import lan_auth

    codes_file = tmp_path / "lan_codes.json"
    # Simulate an older v1 random codes file to verify automatic upgrade to 123456
    codes_file.write_text(json.dumps({"ops_tang": "OLDKEY"}), encoding="utf-8")
    monkeypatch.setenv("PHOENIX_LAN_AUTH", "1")
    monkeypatch.setenv("PHOENIX_LAN_CODES_PATH", str(codes_file))

    codes = lan_auth.ensure_role_codes(codes_file)
    assert set(codes) == set(ROLES)
    assert all(v == "123456" for v in codes.values())

    # 1. /health and /api/auth/status remain reachable; unauthenticated /api/agent & /api/core return 401
    st = ok(client.get("/api/auth/status", headers={"X-Role": "ops_tang"}))
    assert st == {"lan_auth": True, "authenticated": False, "role": None}
    assert client.get("/api/agent/briefing?role=ops_tang", headers={"X-Role": "ops_tang"}).status_code == 401
    assert client.get(CORE + "feishu/po-list", headers={"X-Role": "ops_tang"}).status_code == 401

    # 2. Wrong code is rejected with 401; default 123456 succeeds and still enforces role RBAC (403 for factory)
    assert (
        client.post("/api/auth/verify", json={"role": "ops_tang", "access_key": "000000"}).status_code
        == 401
    )
    ver = ok(client.post("/api/auth/verify", json={"role": "ops_tang", "access_key": "123456"}))
    assert ver["ok"] is True and ver["role"] == "ops_tang"

    ops_po = ok(
        client.get(
            CORE + "feishu/po-list",
            headers={"X-Role": "ops_tang", "X-Role-Key": "123456"},
        )
    )
    assert ops_po["total_lines"] > 0

    assert (
        client.get(
            CORE + "feishu/po-list",
            headers={"X-Role": "factory_yc", "X-Role-Key": "123456"},
        ).status_code
        == 403
    )

    # 3. Custom distinct per-role codes (with _version=2) remain preserved and block cross-role spoofing
    custom = {"_version": 2, **{r: f"KEY{i:03d}" for i, r in enumerate(ROLES)}}
    codes_file.write_text(json.dumps(custom), encoding="utf-8")
    assert (
        client.get(
            CORE + "feishu/po-list",
            headers={"X-Role": "ops_tang", "X-Role-Key": custom["factory_yc"]},
        ).status_code
        == 401
    )


def test_conversational_exception_triage_fix_dim_and_buyer_mail(client):
    # 1. Ops asks what to do when upload prompts exceptions -> 3-bucket guide + XLSX download action
    guide = chat(client, "ops_tang", "业务运营上传表单提示了异常后怎么办")
    assert_reply_shape(guide, "ops_tang")
    assert guide["cards"][0]["card_type"] == "table"
    assert "不会卡住其他正常批次" in guide["assistant_message"]
    dl_urls = [a.get("payload", {}).get("download_url", "") for a in guide["cards"][0]["actions"]]
    assert any("/api/core/export/exceptions" in u for u in dl_urls)

    # Verify exception triage XLSX export downloads cleanly and RBAC blocks factory
    exc_xlsx = client.get(CORE + "export/exceptions?fmt=xlsx", headers={"X-Role": "ops_tang"})
    assert exc_xlsx.status_code == 200 and exc_xlsx.content[:2] == b"PK"
    assert client.get(CORE + "export/exceptions?fmt=xlsx", headers={"X-Role": "factory_yc"}).status_code == 403

    # 2. Factory cannot modify master box dimensions
    fac_fix = chat(client, "factory_yc", "修正 688933902 箱规 160x27x87")
    assert fac_fix["cards"][0]["card_type"] == "error"

    # 3. Ops fixes 688933902 typo (160x270x87 -> 160x27x87 = 0.3758 CBM) in one sentence
    before_cnt = len(ok(client.get(CORE + "exceptions", headers={"X-Role": "ops_tang"})))
    fix_rep = chat(client, "ops_tang", "修正 688933902 箱规 160x27x87")
    assert_reply_shape(fix_rep, "ops_tang")
    assert "0.3758 CBM" in fix_rep["assistant_message"]
    after_dim_cnt = len(ok(client.get(CORE + "exceptions", headers={"X-Role": "ops_tang"})))
    assert after_dim_cnt < before_cnt

    # 4. Ops generates buyer error email & parallel packing release in one sentence
    mail_rep = chat(client, "ops_tang", "生成买手异常报错邮件并并行放行算柜")
    assert_reply_shape(mail_rep, "ops_tang")
    assert "Subject:" in mail_rep["assistant_message"]
    after_mail_cnt = len(ok(client.get(CORE + "exceptions", headers={"X-Role": "ops_tang"})))
    assert after_mail_cnt <= after_dim_cnt


def test_clean_reset_and_7_role_unchanged_happy_path_end_to_end(client):
    # Step 0: Factory cannot reset test data; Ops clears test data while preserving all master data
    assert chat(client, "factory_yc", "清空测试数据保留基础数据")["cards"][0]["card_type"] == "error"
    rst = chat(client, "ops_tang", "清空测试数据保留基础数据")
    assert_reply_shape(rst, "ops_tang")
    assert ok(client.get(CORE + "batches", headers={"X-Role": "ops_tang"})) == []
    st = ok(client.get(CORE + "stats", headers={"X-Role": "ops_tang"}))
    assert st["snapshots"] == [] and st["batches"] == 0
    assert st["demand_lines"] > 0 and st["certificates"] > 0 and st["active_skus"] > 0

    # Briefing on clean slate offers 1-click sample download without crashing
    br = ok(client.get("/api/agent/briefing?role=ops_tang", headers={"X-Role": "ops_tang"}))
    assert any("/api/core/export/sample_orders" in a.get("payload", {}).get("download_url", "") for a in br["cards"][0]["actions"])

    # Step 1 (业务运营): Download clean sample Line Level & upload into empty order DB -> 0 exceptions, Batches #1 (DF BIKE) & #2 (YC EBIKE)
    sample_resp = client.get(CORE + "export/sample_orders?fmt=xlsx", headers={"X-Role": "ops_tang"})
    assert sample_resp.status_code == 200 and sample_resp.content[:2] == b"PK"
    up_rep = ok(
        upload(
            client,
            "ops_tang",
            sample_resp.content,
            "正常无变更试跑订单_LineLevel_双品类无异常.xlsx",
        )
    )
    assert_reply_shape(up_rep, "ops_tang")
    batches = ok(client.get(CORE + "batches", headers={"X-Role": "ops_tang"}))
    assert [b["batch_id"] for b in batches] == [1, 2]
    assert batches[0]["factory"] == "DF" and batches[0]["category"] == "BIKE" and batches[0]["qty"] == 317
    assert batches[1]["factory"] == "YC" and batches[1]["category"] == "EBIKE" and batches[1]["qty"] == 243
    assert ok(client.get(CORE + "exceptions", headers={"X-Role": "ops_tang"})) == []

    # Ops plans/calculates & directly locks #1 (DF BIKE) & #2 (YC EBIKE) without switching roles!
    assert_reply_shape(chat(client, "ops_tang", "导出 1 返表"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮我算一下 2 的柜子"), "ops_tang")

    # Step 2 (业务运营直接锁单，无需切换锁单审批人，且无需多余的提交审批步骤):
    assert chat(client, "doc_he", "把 2 锁单")["cards"][0]["card_type"] == "error"
    assert_reply_shape(chat(client, "ops_tang", "把 1 锁单"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "按最小改动锁单 2"), "ops_tang")
    assert core_batch(client, 1)["status"] == "LOCKED" and core_batch(client, 1)["qty"] == 317
    assert core_batch(client, 2)["status"] == "LOCKED" and core_batch(client, 2)["qty"] == 243

    # Step 3 (业务运营): Write off forecast demand orders & issue formal demand orders
    assert_reply_shape(chat(client, "ops_tang", "帮 1 核销要货单"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮 2 核销要货单"), "ops_tang")

    # Step 4 (丹凤工厂) & Step 5 (悦驰工厂): Confirm exact plan packing & cargo ready for inspection (with strict cross-factory isolation)
    assert chat(client, "factory_df", "2 货好申请验货")["cards"][0]["card_type"] == "error"
    assert_reply_shape(chat(client, "factory_df", "回填 1 实装按计划一致"), "factory_df")
    assert_reply_shape(chat(client, "factory_df", "1 货好申请验货"), "factory_df")

    assert chat(client, "factory_yc", "1 货好申请验货")["cards"][0]["card_type"] == "error"
    assert_reply_shape(chat(client, "factory_yc", "回填 2 实装按计划一致"), "factory_yc")
    assert_reply_shape(chat(client, "factory_yc", "2 货好申请验货"), "factory_yc")

    # Step 6 (业务运营): Submit BV inspection booking in Retail Link
    assert_reply_shape(chat(client, "ops_tang", "预约 1 BV验货"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "预约 2 BV验货"), "ops_tang")

    # Step 7 (自行车单证) & Step 8 (锂电与禧玛诺单证): Pay BV fee, transfer bank slip, verify RCEP COO & export customs list
    assert chat(client, "doc_gan", "登记 2 验货水单已付")["cards"][0]["card_type"] == "error"
    assert_reply_shape(chat(client, "doc_gan", "登记 1 验货水单已付"), "doc_gan")
    assert_reply_shape(chat(client, "doc_gan", "查一下印尼产地证核销和缺口"), "doc_gan")
    assert_reply_shape(chat(client, "doc_gan", "导出 1 报关清单"), "doc_gan")

    assert chat(client, "doc_he", "登记 1 验货水单已付")["cards"][0]["card_type"] == "error"
    assert_reply_shape(chat(client, "doc_he", "登记 2 验货水单已付"), "doc_he")
    assert_reply_shape(chat(client, "doc_he", "查一下印尼产地证核销和缺口"), "doc_he")
    assert_reply_shape(chat(client, "doc_he", "导出 2 报关清单"), "doc_he")

    # Step 9 (业务运营): Send bank slip to BV, record inspection PASS, and close BV invoice
    for bid in (1, 2):
        assert_reply_shape(chat(client, "ops_tang", f"{bid} 水单已发BV并催票"), "ops_tang")
        assert_reply_shape(chat(client, "ops_tang", f"登记 {bid} 批次验货通过"), "ops_tang")
        assert_reply_shape(chat(client, "ops_tang", f"{bid} BV发票已回"), "ops_tang")

    # Step 10 (管理层 + 业务运营): Inspect control tower & generate single authoritative Final PO LIST for Feishu Kanban
    assert_reply_shape(chat(client, "exec_boss", "查看全链路控制塔"), "exec_boss")
    assert_reply_shape(chat(client, "exec_boss", "输出最终版 PO LIST 对接飞书"), "exec_boss")
    assert_reply_shape(chat(client, "ops_tang", "同步最终版 PO LIST 到飞书看板"), "ops_tang")

    final_po = ok(client.get(CORE + "feishu/po-list", headers={"X-Role": "ops_tang"}))
    assert final_po["total_lines"] == 6 and final_po["total_pos"] == 2
    assert final_po["total_qty_orig"] == 560 and final_po["total_qty_final"] == 560
    assert all(r["po_status"] == "📦 已出运" for r in final_po["rows"])
    assert all(r["d7_revlog_status"] == "原单一致·无需D7/D9" for r in final_po["rows"])
    assert all("发票已回" in r["bv_payment_status"] for r in final_po["rows"])
    assert all("已匹配" in r["coo_rcep_status"] for r in final_po["rows"])


def test_all_6_order_change_flows_alongside_normal_flow(client):
    # First run the complete normal unchanged-order flow (#1 DF BIKE & #2 YC EBIKE -> 📦 已出运)
    test_clean_reset_and_7_role_unchanged_happy_path_end_to_end(client)

    # Upload workbook ②: cumulative Line Level adding change-scenario batches #3, #4, #5, #6 without touching #1 & #2
    chg_xlsx = client.get(CORE + "export/change_orders?fmt=xlsx", headers={"X-Role": "ops_tang"})
    assert chg_xlsx.status_code == 200 and chg_xlsx.content[:2] == b"PK"
    up_chg = ok(
        upload(
            client,
            "ops_tang",
            chg_xlsx.content,
            "2_各类订单变更试跑订单_LineLevel_全场景.xlsx",
        )
    )
    assert_reply_shape(up_chg, "ops_tang")
    all_b = ok(client.get(CORE + "batches", headers={"X-Role": "ops_tang"}))
    assert [b["batch_id"] for b in all_b] == [1, 2, 3, 4, 5, 6]
    # #1 and #2 remain untouched
    assert core_batch(client, 1)["status"] == "LOCKED" and core_batch(client, 1)["inspection"] == "PASS"
    assert core_batch(client, 2)["status"] == "LOCKED" and core_batch(client, 2)["inspection"] == "PASS"

    # --- Change Flow 1: Container qty adjustment -> D7 export -> D7 rejection (reverse) -> re-adjust -> Lock -> Dual-stage RevLog (#3) ---
    assert_reply_shape(chat(client, "ops_tang", "帮我算一下 3 的柜子"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "把 3 的 677619099 改成 95"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "生成 3 的 D7 修订表"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "把 3 提交锁单审批"), "ops_tang")
    assert core_batch(client, 3)["status"] == "MINI_REVIEW"

    # Reverse branch: Walmart buyer disagrees with +9 qty D7 -> revert to PLANNING -> re-adjust to +5 (91 pcs = 361 total)
    assert_reply_shape(chat(client, "ops_tang", "不同意 3 方案退回重调，加量过多"), "ops_tang")
    assert core_batch(client, 3)["status"] == "PLANNING"
    assert_reply_shape(chat(client, "ops_tang", "把 3 的 677619099 改成 91"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "生成 3 的 D7 修订表"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "把 3 锁单"), "ops_tang")
    assert core_batch(client, 3)["status"] == "LOCKED" and core_batch(client, 3)["qty"] == 361
    assert_reply_shape(chat(client, "ops_tang", "登记 3 已提 Revision Log"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "3 的 Revision Log 终审通过"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮 3 核销要货单"), "ops_tang")

    # --- Change Flow 2: Post-lock modification -> 423 guard -> evidence unlock -> edit -> relock (#3) ---
    blk_edit = chat(client, "ops_tang", "把 3 的 677619099 改成 88")
    assert blk_edit["cards"][0]["card_type"] == "error" and "423" in blob(blk_edit["cards"][0]["badges"])
    assert core_batch(client, 3)["qty"] == 361

    assert_reply_shape(chat(client, "ops_tang", "把 3 申请解锁，依据 RevLog:20261228-88"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "授权解锁 3"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "把 3 的 677619099 改成 88"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "重新锁单 3"), "ops_tang")
    assert core_batch(client, 3)["status"] == "RELOCKED" and core_batch(client, 3)["qty"] == 358
    assert_reply_shape(chat(client, "ops_tang", "3 的 Revision Log 终审通过"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮 3 核销要货单"), "ops_tang")

    # --- Change Flow 3: Factory shortage -> Doc vessel check -> OTIF 5-step -> refit -> confirmed Ship Date delay D7 + RevLog (#4) ---
    assert_reply_shape(chat(client, "ops_tang", "把 4 锁单"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮 4 核销要货单"), "ops_tang")
    assert_reply_shape(chat(client, "factory_df", "4 缺料预计延期 7 天"), "factory_df")
    assert_reply_shape(chat(client, "doc_gan", "4 已查无同周替代船期需评估分批或顺延"), "doc_gan")
    assert_reply_shape(chat(client, "ops_tang", "诊断 4 延期风险"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "688696680 库存 90 件拆柜重算 4"), "ops_tang")
    delay_rep = chat(client, "ops_tang", "确认 4 延期 7 天改船期")
    assert_reply_shape(delay_rep, "ops_tang")
    assert "2027-04-02" in delay_rep["assistant_message"]

    # Verify official D7 workbook for #4 automatically fills Supplier Ship Date = 2027-04-02
    d7_4 = client.get(CORE + "export/d7?batch_id=4", headers={"X-Role": "ops_tang"})
    assert d7_4.status_code == 200
    wb_d7 = openpyxl.load_workbook(BytesIO(d7_4.content), data_only=True)
    d7_text = " ".join(str(v) for s in wb_d7.worksheets for r in s.iter_rows(values_only=True) for v in r if v is not None)
    assert "Supplier Ship Date" in d7_text
    assert_reply_shape(chat(client, "ops_tang", "登记 4 已提 Revision Log"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "4 的 Revision Log 终审通过"), "ops_tang")

    # --- Change Flow 4: Buyer legacy CN Item error -> Buyer error email draft + parallel container packing unblock (#5) ---
    assert any(ln["blocked"] for ln in core_batch(client, 5)["lines"])
    mail_5 = chat(client, "ops_tang", "生成买手异常报错邮件并并行放行算柜")
    assert_reply_shape(mail_5, "ops_tang")
    assert "0120845009" in mail_5["assistant_message"]
    assert not any(ln["blocked"] for ln in core_batch(client, 5)["lines"])
    assert_reply_shape(chat(client, "ops_tang", "把 5 纳入规划"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮我算一下 5 的柜子"), "ops_tang")

    # --- Change Flow 5: Partial PO cancellation inside consolidated 2-PO batch -> writeoff reversal + auto re-pack remaining PO (#6) ---
    assert_reply_shape(chat(client, "ops_tang", "把 6 锁单"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮 6 核销要货单"), "ops_tang")
    stg_c = chat(client, "ops_tang", "客户邮件通知取消 PO 0118817012")
    assert_reply_shape(stg_c, "ops_tang")
    assert core_batch(client, 6)["status"] == "LOCKED"
    assert "确认取消 PO 0118817012" in stg_c["assistant_message"]

    cfm_c = chat(client, "ops_tang", "确认取消 PO 0118817012")
    assert_reply_shape(cfm_c, "ops_tang")
    assert core_batch(client, 6)["status"] == "PLANNING" and core_batch(client, 6)["qty"] == 420
    assert_reply_shape(chat(client, "ops_tang", "帮我算一下 6 的柜子"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "把 6 锁单"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮 6 核销要货单"), "ops_tang")

    # --- Change Flow 6: Walmart silent qty & ship-date change on locked Batch #2 -> 423 lock protection + dual-source diff ---
    silent_xlsx = client.get(CORE + "export/silent_diff_orders?fmt=xlsx", headers={"X-Role": "ops_tang"})
    assert silent_xlsx.status_code == 200
    up_sil = ok(upload(client, "ops_tang", silent_xlsx.content, "3_客户静默改单比对测试_LineLevel.xlsx"))
    assert up_sil["cards"][0]["card_type"] == "error"
    assert any("423" in b for b in up_sil["cards"][0]["badges"])
    assert core_batch(client, 2)["qty"] == 243  # Locked production untouched!

    # --- Final Convergence: One single authoritative Final PO LIST reflects normal + all 6 change outcomes ---
    po_all = ok(client.get(CORE + "feishu/po-list", headers={"X-Role": "ops_tang"}))
    by_po = {}
    for r in po_all["rows"]:
        by_po.setdefault(r["po_nbr"], []).append(r)

    assert all(r["po_status"] == "📦 已出运" for r in by_po["0112832593"] + by_po["0110672516"])
    assert sum(r["qty_final"] for r in by_po["0130813953"]) == 358
    assert all("RevLog系统终审已通过" in r["d7_revlog_status"] for r in by_po["0130813953"])
    assert all(r["ship_date_final"] == "2027-04-02" and r["close_date"] == "2027-04-09" for r in by_po["0118817052"])
    assert all(r["po_status"] == "🧮 算柜中" for r in by_po["0120845009"])
    assert all(r["po_status"] == "❌ 已取消" and r["erp_order_no"] == "已冲回" for r in by_po["0118817012"])
    assert all(r["po_status"] == "🏭 已下要货单" for r in by_po["0118816957"])


def test_real_phoenix_workbooks_7_roles_end_to_end(client):
    """Run all 7 roles end-to-end on Phoenix's actual production Excel files in backend/data/source."""
    from backend.core.config import SOURCE_DIR

    dec2 = SOURCE_DIR / "美国Line_Level_GM_DEC_2_2026_1796179082663.xlsx"
    dec8 = SOURCE_DIR / "up_20261209125143_9bdfea_美国Line_Level_GM_DEC_8_2026_1796690634198.xlsx"
    ret_df = SOURCE_DIR / "SGPO0130813954DF返表12.2.xlsx"
    ret_yc = SOURCE_DIR / "SGPO0130813953YC返表12.2.xlsx"

    assert_reply_shape(chat(client, "ops_tang", "清空测试数据保留基础数据"), "ops_tang")
    up_dec2 = ok(upload(client, "ops_tang", dec2.read_bytes(), dec2.name))
    assert "1312" in up_dec2["assistant_message"]

    assert_reply_shape(chat(client, "ops_tang", "帮我算一下 261 的柜子"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮我算一下 260 的柜子"), "ops_tang")

    # Factories drop authentic multi-container merged-cell DF & YC return workbooks pre-lock
    r_df_pre = ok(
        client.post(
            "/api/agent/upload",
            headers={"X-Role": "factory_df"},
            data={"message": "批次 261"},
            files={"file": (ret_df.name, ret_df.read_bytes())},
        )
    )
    assert "工厂返表已自动回写" in r_df_pre["cards"][0]["title"]
    assert core_batch(client, 261)["qty"] == 512

    r_yc_pre = ok(
        client.post(
            "/api/agent/upload",
            headers={"X-Role": "factory_yc"},
            data={"message": "批次 260"},
            files={"file": (ret_yc.name, ret_yc.read_bytes())},
        )
    )
    assert "工厂返表已自动回写" in r_yc_pre["cards"][0]["title"]
    assert core_batch(client, 260)["qty"] == 356

    # Ops locks #261 directly; Ops submits #260 and Lock Approver locks #260
    assert_reply_shape(chat(client, "ops_tang", "把 261 锁单"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "提交 260 给锁单审批"), "ops_tang")
    assert_reply_shape(chat(client, "approver_mini", "查看今天待审批锁单"), "approver_mini")
    assert_reply_shape(chat(client, "approver_mini", "批准锁单 260"), "approver_mini")

    assert_reply_shape(chat(client, "ops_tang", "导出 261 D7"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "261 系统 Revision Log 已提交并终审通过"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "260 系统 Revision Log 已提交并终审通过"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮 261 核销要货单"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "帮 260 核销要货单"), "ops_tang")

    # 6 days later: Dec 8 real Walmart update arrives -> 423 lock protection keeps #261=512 & #260=356 intact
    up_dec8 = ok(upload(client, "ops_tang", dec8.read_bytes(), dec8.name))
    assert any("423" in b for b in up_dec8["cards"][0]["badges"])
    assert core_batch(client, 261)["qty"] == 512 and core_batch(client, 260)["qty"] == 356

    # Post-lock actuals, cargo ready, BV booking & inspection PASS, Doc ERP payment + bank slip + RCEP COO + customs
    assert_reply_shape(chat(client, "factory_df", "回填 261 实装按计划一致"), "factory_df")
    assert_reply_shape(chat(client, "factory_yc", "回填 260 实装按计划一致"), "factory_yc")
    assert_reply_shape(chat(client, "factory_df", "261 货好申请验货"), "factory_df")
    assert_reply_shape(chat(client, "factory_yc", "260 货好申请验货"), "factory_yc")
    assert "批次 #261" in chat(client, "ops_tang", "261 预约 BV 验货")["assistant_message"]
    assert "批次 #260" in chat(client, "ops_tang", "260 预约 BV 验货")["assistant_message"]
    assert_reply_shape(chat(client, "ops_tang", "261 验货通过"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "260 验货通过"), "ops_tang")

    assert "单证已在ERP提交" in chat(client, "doc_gan", "261 寄送 BV 付款申请")["assistant_message"]
    assert "单证已完成付款" in chat(client, "doc_gan", "261 水单已回传")["assistant_message"]
    assert "512" in chat(client, "doc_gan", "查看 261 印尼产地证与车架管料")["assistant_message"]
    assert_reply_shape(chat(client, "doc_gan", "导出 261 报关清单"), "doc_gan")
    assert_reply_shape(chat(client, "doc_gan", "261 确认出运完成"), "doc_gan")

    assert "单证已在ERP提交" in chat(client, "doc_he", "260 寄送 BV 付款申请")["assistant_message"]
    assert "单证已完成付款" in chat(client, "doc_he", "260 水单已回传")["assistant_message"]
    assert_reply_shape(chat(client, "doc_he", "导出 260 报关清单"), "doc_he")
    assert_reply_shape(chat(client, "doc_he", "260 确认出运完成"), "doc_he")
    assert_reply_shape(chat(client, "ops_tang", "261 水单发 BV 并催票"), "ops_tang")
    assert_reply_shape(chat(client, "ops_tang", "260 水单发 BV 并催票"), "ops_tang")

    assert_reply_shape(chat(client, "exec_boss", "查看管理层全局态势"), "exec_boss")
    assert_reply_shape(chat(client, "ops_tang", "同步最终版 PO LIST 到飞书看板"), "ops_tang")

    pol_261 = ok(client.get(CORE + "feishu/po-list?batch_id=261", headers={"X-Role": "ops_tang"}))
    pol_260 = ok(client.get(CORE + "feishu/po-list?batch_id=260", headers={"X-Role": "ops_tang"}))
    assert all(r["po_status"] == "📦 已出运" for r in pol_261["rows"] + pol_260["rows"])
    assert any("26SC0034Y" in r["erp_order_no"] for r in pol_261["rows"])
    assert any("26SC0033Y" in r["erp_order_no"] for r in pol_260["rows"])


def test_po_create_date_scoped_exception_and_upload_filtering(client):
    """Verify PO Create Date filtering on cumulative Walmart Line Level uploads and chat exception queries."""
    from backend.core.config import SOURCE_DIR

    dec2 = SOURCE_DIR / "美国Line_Level_GM_DEC_2_2026_1796179082663.xlsx"
    assert_reply_shape(chat(client, "ops_tang", "清空测试数据保留基础数据"), "ops_tang")

    # 1. Upload cumulative Line Level with an explicit PO Create Date note -> scopes exception card strictly to that date
    up_scoped = ok(
        client.post(
            "/api/agent/upload",
            headers={"X-Role": "ops_tang"},
            data={"message": "只分析最新日期的PO异常"},
            files={"file": (dec2.name, dec2.read_bytes())},
        )
    )
    assert_reply_shape(up_scoped, "ops_tang")
    assert any("专项" in c["title"] for c in up_scoped["cards"])

    # 2. Query a specific PO Create Date in natural Chinese ("只分析 11月23日 的 PO 异常") -> filters out other dates
    r_date = chat(client, "ops_tang", "只分析11月23日的PO的异常")
    assert_reply_shape(r_date, "ops_tang")
    assert "2026-11-23" in r_date["cards"][0]["title"]

    # 3. Scoped XLSX download works cleanly
    dl_scoped = client.get(CORE + "export/exceptions?fmt=xlsx&date_scope=2026-11-23", headers={"X-Role": "ops_tang"})
    assert dl_scoped.status_code == 200 and len(dl_scoped.content) > 1000

    # 4. Switching back to "查看全部异常" restores full-snapshot view
    r_all = chat(client, "ops_tang", "查看全部异常", r_date["session_id"])
    assert_reply_shape(r_all, "ops_tang")
    assert "订单异常与静默跳船期扫描" in r_all["cards"][0]["title"]



