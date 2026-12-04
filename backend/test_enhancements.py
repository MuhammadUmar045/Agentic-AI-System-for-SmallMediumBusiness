import io
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pdfplumber
import pytest

from app.database import SQLiteAdapter
from app.main import app


def _make_fake_openai_response(text: str, prompt_tokens: int = 40, completion_tokens: int = 30):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens, total_tokens=prompt_tokens + completion_tokens),
    )


@pytest.mark.asyncio
async def test_all_six_enhancement_test_cases(tmp_path):
    db_file = str(tmp_path / "e2e_enhancements.sqlite3")
    sqlite_db = SQLiteAdapter(db_path=db_file)
    await sqlite_db.connect()
    app.state.db = sqlite_db

    email = f"owner_{uuid.uuid4().hex[:8]}@example.com"

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            reg = await client.post("/api/v1/auth/register", json={
                "business": "Taha Demo Mart",
                "owner": "Umar",
                "email": email,
                "password": "Password123!",
            })
            assert reg.status_code == 201, reg.text
            token = reg.json()["access_token"]
            biz_id = reg.json()["user"]["business_id"]
            headers = {"Authorization": f"Bearer {token}"}

            # ================= TEST CASE 1: Product Creation (Manual + Inventory Agent) =================
            manual = await client.post("/api/inventory/items", headers=headers, json={
                "name": "Leather Loafers",
                "sku": "LL-001",
                "category": "Footwear",
                "stock": 25,
                "price": 4500,
                "threshold": 15,
                "supplierName": "Karachi Tannery",
                "supplierEmail": "orders@karachitannery.pk",
            })
            assert manual.status_code == 201, manual.text
            dup = await client.post("/api/inventory/items", headers=headers, json={
                "name": "Leather Loafers",
                "stock": 5,
                "price": 100,
                "threshold": 5,
            })
            assert dup.status_code == 409

            agent_reply = (
                "Added 100 units of Basmati Rice (5kg) at Rs. 250 per unit with reorder level 20.\n"
                '<!-- ACTIONS: [{"type": "ADD_INVENTORY_ITEM", "name": "Basmati Rice 5kg", "category": "Grains", "stock": 100, "price": 250, "threshold": 20}] -->'
            )
            fake_client = SimpleNamespace(
                embeddings=SimpleNamespace(create=AsyncMock(side_effect=RuntimeError("skip"))),
                chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=_make_fake_openai_response(agent_reply)))),
            )
            with patch("app.main._get_openai_client", return_value=fake_client), patch("app.main.settings.openai_api_key", "sk-test"):
                from app.config import get_settings
                get_settings().openai_api_key = "sk-test"
                agent_res = await client.post("/api/v1/agent/chat", headers=headers, json={
                    "agent_role": "inventory",
                    "message": "Add 100 units of Basmati Rice, 5kg, at Rs. 250 per unit, with a reorder level of 20.",
                })
            assert agent_res.status_code == 200, agent_res.text

            items = (await client.get("/api/inventory/items", headers=headers)).json()
            assert len(items) == 2
            rice = next(i for i in items if "Basmati" in i["name"])
            assert rice["stock"] == 100
            assert rice["price"] == 250.0
            assert rice["threshold"] == 20

            # ================= TEST CASE 2: Supplier Reordering & Communication =================
            loafer_id = manual.json()["id"]
            patch_res = await client.patch(f"/api/inventory/items/{loafer_id}", headers=headers, json={"stock": 4})
            assert patch_res.status_code == 200

            reorder_reply = (
                "Leather Loafers are below threshold (4/15). Creating a purchase order and supplier draft.\n"
                f'<!-- ACTIONS: [{{"type": "SEND_SUPPLIER_REORDER", "id": "{loafer_id}", "name": "Leather Loafers", "quantity": 30, "supplierName": "Karachi Tannery", "supplierEmail": "orders@karachitannery.pk", "channel": "email"}}] -->'
            )
            fake_client.chat.completions.create = AsyncMock(return_value=_make_fake_openai_response(reorder_reply))
            with patch("app.main._get_openai_client", return_value=fake_client):
                reord_res = await client.post("/api/v1/agent/chat", headers=headers, json={
                    "agent_role": "inventory",
                    "message": "Reorder Leather Loafers from supplier",
                })
            assert reord_res.status_code == 200

            pos = (await client.get("/api/inventory/purchase-orders", headers=headers)).json()
            comms = (await client.get("/api/communications", headers=headers)).json()
            assert len(pos) == 1
            assert len(comms) == 1
            assert comms[0]["status"] == "pending_approval"
            comm_id = comms[0]["id"]

            # Approve -> attempt send without SMTP -> must fail truthfully (status='failed', not 'sent')
            app_res = await client.post(f"/api/communications/{comm_id}/approve", headers=headers)
            assert app_res.status_code == 200
            assert app_res.json()["status"] == "draft"

            get_settings().smtp_host = ""
            get_settings().smtp_user = ""
            get_settings().smtp_password = ""
            fail_send = await client.post(f"/api/communications/{comm_id}/send", headers=headers)
            assert fail_send.status_code == 502
            comms_after_fail = (await client.get("/api/communications", headers=headers)).json()
            assert comms_after_fail[0]["status"] == "failed"

            # Mock successful SMTP send -> status becomes 'sent'
            with patch("app.services.mailer._send_smtp_sync", return_value=None):
                get_settings().smtp_host = "smtp.example.com"
                get_settings().smtp_user = "noreply@example.com"
                get_settings().smtp_password = "secret"
                ok_send = await client.post(f"/api/communications/{comm_id}/send", headers=headers)
                assert ok_send.status_code == 200
                assert ok_send.json()["status"] == "sent"

            # ================= TEST CASE 3: Expense Synchronization (Rs. 12,000) =================
            exp_res = await client.post("/api/finance/ledger", headers=headers, json={
                "entry_type": "expense",
                "category": "Operations",
                "amount": 12000,
                "description": "Office Equipment",
                "contact_name": "Office Mart",
                "transaction_date": datetime.now(UTC).date().isoformat(),
            })
            assert exp_res.status_code == 201

            captured_messages = []
            async def _capture_chat(**kwargs):
                captured_messages.append(kwargs["messages"][0]["content"])
                return _make_fake_openai_response("Your total expenses are Rs. 12,000 (Office Equipment).")

            fake_client.chat.completions.create = AsyncMock(side_effect=_capture_chat)
            with patch("app.main._get_openai_client", return_value=fake_client):
                plan_res = await client.post("/api/v1/agent/chat", headers=headers, json={
                    "agent_role": "planner",
                    "message": "What are my total expenses?",
                })
            assert plan_res.status_code == 200
            assert '"total_expenses": 12000.0' in captured_messages[0]
            assert "Office Equipment" in captured_messages[0]

            # ================= TEST CASE 4: 10-Section Report & PDF Export =================
            wk_rep = await client.post("/api/reports/generate", headers=headers, json={"period": "This Week"})
            mo_rep = await client.post("/api/reports/generate", headers=headers, json={"period": "This Month"})
            assert wk_rep.status_code == 200 and mo_rep.status_code == 200
            assert mo_rep.json()["financial_performance"]["total_expenses"] == 12000.0
            assert mo_rep.json()["financial_performance"]["total_revenue"] == 0.0
            assert mo_rep.json()["inventory_performance"]["total_products"] == 2

            pdf_res = await client.post("/api/reports/export-pdf", headers=headers, json={"period": "This Month"})
            assert pdf_res.status_code == 200
            assert pdf_res.content[:4] == b"%PDF"
            with pdfplumber.open(io.BytesIO(pdf_res.content)) as pdf:
                assert len(pdf.pages) >= 2
                full_text = "\n".join(p.extract_text() or "" for p in pdf.pages)
                assert "1. Executive Summary" in full_text
                assert "2. Financial Performance" in full_text
                assert "12,000.00" in full_text
                assert "Page 1" in full_text

            # ================= TEST CASE 5: AI Meter Quota = 5 Enforcement =================
            await sqlite_db.update_subscription(biz_id, {"ai_query_allowance": 5, "ai_queries_used": 3})
            # 4th and 5th queries succeed
            with patch("app.main._get_openai_client", return_value=fake_client):
                r4 = await client.post("/api/v1/agent/chat", headers=headers, json={"agent_role": "planner", "message": "Check status"})
                r5 = await client.post("/api/v1/agent/chat", headers=headers, json={"agent_role": "planner", "message": "Check status again"})
                assert r4.status_code == 200 and r5.status_code == 200

                # 6th query MUST be blocked BEFORE OpenAI is called
                fake_client.chat.completions.create.reset_mock()
                r6 = await client.post("/api/v1/agent/chat", headers=headers, json={"agent_role": "planner", "message": "Over limit"})
                assert r6.status_code == 429
                assert "monthly AI query limit" in r6.json()["detail"]
                fake_client.chat.completions.create.assert_not_called()

            # Non-AI endpoints continue working
            non_ai = await client.get("/api/inventory/items", headers=headers)
            assert non_ai.status_code == 200
            bill = await client.get("/api/account/billing/details", headers=headers)
            assert bill.status_code == 200
            assert bill.json()["ai_queries_used"] == 5
            assert bill.json()["ai_query_allowance"] == 5
            assert bill.json()["ai_queries_remaining"] == 0

            # Billing cycle reset preserves usage logs and resets counter
            past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
            await sqlite_db.update_subscription(biz_id, {"current_period_end": past})
            bill_reset = await client.get("/api/account/billing/details", headers=headers)
            assert bill_reset.status_code == 200
            assert bill_reset.json()["ai_queries_used"] == 0
            assert len(bill_reset.json()["recent_logs"]) >= 5

        # ================= TEST CASE 6: Data Integrity After Restart =================
        sqlite_db2 = SQLiteAdapter(db_path=db_file)
        await sqlite_db2.connect()
        app.state.db = sqlite_db2
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client2:
            login = await client2.post("/api/v1/auth/login", json={"email": email, "password": "Password123!"})
            assert login.status_code == 200
            h2 = {"Authorization": f"Bearer {login.json()['access_token']}"}
            items2 = (await client2.get("/api/inventory/items", headers=h2)).json()
            ledger2 = (await client2.get("/api/finance/ledger", headers=h2)).json()
            comms2 = (await client2.get("/api/communications", headers=h2)).json()
            assert len(items2) == 2
            assert len(ledger2) == 1 and ledger2[0]["amount"] == 12000.0
            assert len(comms2) == 1 and comms2[0]["status"] == "sent"
    finally:
        await sqlite_db.close()
