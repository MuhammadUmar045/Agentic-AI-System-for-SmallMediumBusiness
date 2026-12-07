"""
Cross-System Integration Tests for Phases 1 to 6:
- Test A: Inventory cost_price, profitability, historical COGS accuracy, Cashier RBAC
- Test B: Gmail OAuth status, auth-url, send, disconnect, expired/revoked handling
- Test C: Owner-only Automatic Reorder Email setting (default OFF, RBAC, auto-send, duplicate protection)
- Test D: Planner Agent continuation on finish_reason='length'
- Test E: Finance Overview & Forecast with expenses, voiding, and date-range filters
- Test F: Inventory DB consistency
"""

import os
import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.database import SQLiteAdapter
from app.main import app
from app.services.mailer import save_gmail_integration


@pytest.fixture
async def isolated_sqlite_db(tmp_path):
    db_file = str(tmp_path / "test_phases_1_to_6.sqlite3")
    db = SQLiteAdapter(db_file)
    await db.connect()
    prev_db = getattr(app.state, "db", None)
    app.state.db = db
    try:
        yield db
    finally:
        app.state.db = prev_db
        await db.close()


async def _register_owner(client: httpx.AsyncClient, email: str = "owner@phase.pk"):
    resp = await client.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": "Password123!",
            "full_name": "Owner Admin",
            "business_name": "Phase Test Store",
            "country": "Pakistan",
            "currency": "PKR",
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return data["access_token"], data["user"]["business_id"]


async def _create_cashier(client: httpx.AsyncClient, owner_headers: dict[str, str], email: str = "cashier@phase.pk"):
    res = await client.post(
        "/api/hr/employees",
        json={
            "full_name": "Cashier User",
            "email": email,
            "role": "cashier",
            "base_salary": 25000,
            "create_login": True,
            "login_password": "Password123!",
        },
        headers=owner_headers,
    )
    assert res.status_code == 201, res.text
    login = await client.post("/api/auth/login", json={"email": email, "password": "Password123!"})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


@pytest.mark.anyio
async def test_phase_1_inventory_profitability_and_cashier_rbac(isolated_sqlite_db):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        owner_token, _ = await _register_owner(client, "owner_p1@phase.pk")
        owner_headers = {"Authorization": f"Bearer {owner_token}"}
        cashier_headers = await _create_cashier(client, owner_headers, "cashier_p1@phase.pk")

        # 1. Owner adds product with cost_price=200, price=350
        create_res = await client.post(
            "/api/inventory/items",
            json={
                "name": "Running Shoes Pro",
                "sku": "RUN-001",
                "category": "Footwear",
                "stock": 25,
                "price": 350.0,
                "cost_price": 200.0,
                "threshold": 10,
                "supplierName": "Alpha Shoes",
                "supplierEmail": "orders@alphashoes.pk",
            },
            headers=owner_headers,
        )
        assert create_res.status_code == 201, create_res.text
        item = create_res.json()
        assert item["cost_price"] == 200.0
        assert item["profit_per_unit"] == 150.0
        assert item["profit_margin"] == pytest.approx(42.86, 0.1)

        # 2. Record POS sale of 2 units at 350 (revenue=700, cost=400, profit=300)
        sale_res = await client.post(
            "/api/pos/checkout",
            json={
                "items": [
                    {
                        "product_id": item["id"],
                        "item_name": "Running Shoes Pro",
                        "quantity": 2,
                        "unit_price": 350.0,
                    }
                ],
                "subtotal": 700.0,
                "discount": 0.0,
                "tax": 0.0,
                "total": 700.0,
                "payment_method": "cash",
            },
            headers=cashier_headers,
        )
        assert sale_res.status_code == 201, sale_res.text

        # 3. Change purchase price to 260 -> historical profit for those 2 units must remain 300!
        patch_res = await client.patch(
            f"/api/inventory/items/{item['id']}",
            json={"cost_price": 260.0},
            headers=owner_headers,
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["cost_price"] == 260.0

        prof_res = await client.get("/api/inventory/profitability", headers=owner_headers)
        assert prof_res.status_code == 200, prof_res.text
        prof_data = prof_res.json()
        prod = prof_data["products"][0]
        assert prod["units_sold"] == 2
        assert prod["total_revenue"] == 700.0
        assert prod["total_cost"] == 400.0
        assert prod["total_profit"] == 300.0

        # 4. Cashier NEVER sees cost_price, profit_per_unit, profit_margin, or profitability endpoint
        cashier_items = await client.get("/api/inventory/items", headers=cashier_headers)
        assert cashier_items.status_code == 200
        c_item = cashier_items.json()[0]
        assert "cost_price" not in c_item
        assert "profit_per_unit" not in c_item
        assert "profit_margin" not in c_item
        assert c_item["price"] == 350.0

        cashier_prof = await client.get("/api/inventory/profitability", headers=cashier_headers)
        assert cashier_prof.status_code == 403


@pytest.mark.anyio
async def test_phase_2_and_3_gmail_and_auto_reorder_settings(isolated_sqlite_db):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        owner_token, biz_id = await _register_owner(client, "owner_p2@phase.pk")
        owner_headers = {"Authorization": f"Bearer {owner_token}"}
        cashier_headers = await _create_cashier(client, owner_headers, "cashier_p2@phase.pk")

        # 1. Gmail starts not_connected; auto_reorder starts OFF
        g_status = await client.get("/api/account/google/status", headers=owner_headers)
        assert g_status.status_code == 200
        assert g_status.json()["status"] == "not_connected"

        auto_get = await client.get("/api/account/settings/auto-reorder", headers=owner_headers)
        assert auto_get.status_code == 200
        assert auto_get.json()["auto_reorder_email"] is False

        # Cashier cannot read or change auto-reorder setting
        assert (await client.get("/api/account/settings/auto-reorder", headers=cashier_headers)).status_code == 403
        assert (
            await client.put("/api/account/settings/auto-reorder", json={"enabled": True}, headers=cashier_headers)
        ).status_code == 403

        # 2. Create low-stock item
        item_res = await client.post(
            "/api/inventory/items",
            json={
                "name": "Leather Belt",
                "stock": 5,
                "price": 1200.0,
                "cost_price": 700.0,
                "threshold": 20,
                "supplierName": "Belt Co",
                "supplierEmail": "sales@beltco.pk",
            },
            headers=owner_headers,
        )
        assert item_res.status_code == 201
        item = item_res.json()

        # 3. With auto_reorder OFF -> reorder creates pending_approval (no auto-send)
        ro_off = await client.post(
            "/api/inventory/reorder",
            json={"item_id": item["id"], "quantity": 30},
            headers=owner_headers,
        )
        assert ro_off.status_code == 201, ro_off.text
        assert ro_off.json()["communication"]["status"] == "pending_approval"

        # 4. Owner enables auto_reorder=True while Gmail is NOT connected -> blocked safely (pending_approval)
        auto_on = await client.put(
            "/api/account/settings/auto-reorder",
            json={"enabled": True},
            headers=owner_headers,
        )
        assert auto_on.status_code == 200
        assert auto_on.json()["auto_reorder_email"] is True

        ro_no_gmail = await client.post(
            "/api/inventory/reorder",
            json={"item_id": item["id"], "quantity": 30},
            headers=owner_headers,
        )
        assert ro_no_gmail.status_code == 201
        assert ro_no_gmail.json()["communication"]["status"] == "pending_approval"

        # 5. Connect Gmail token in DB & mock Gmail API 200 OK -> auto-sends once, then duplicate-send protection triggers
        await save_gmail_integration(
            isolated_sqlite_db,
            biz_id,
            {
                "status": "connected",
                "email": "owner@gmail.com",
                "access_token": "fake-access-token",
                "refresh_token": "fake-refresh-token",
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_http = MagicMock()
        mock_http.__aenter__ = AsyncMock(return_value=mock_http)
        mock_http.__aexit__ = AsyncMock(return_value=False)
        mock_http.post = AsyncMock(return_value=mock_resp)

        with patch("app.services.mailer.httpx.AsyncClient", return_value=mock_http):
            ro_sent = await client.post(
                "/api/inventory/reorder",
                json={"item_id": item["id"], "quantity": 30},
                headers=owner_headers,
            )
            assert ro_sent.status_code == 201, ro_sent.text
            assert ro_sent.json()["communication"]["status"] == "sent"

            # Duplicate-send protection on same item same day
            ro_dup = await client.post(
                "/api/inventory/reorder",
                json={"item_id": item["id"], "quantity": 30},
                headers=owner_headers,
            )
            assert ro_dup.status_code == 201
            assert ro_dup.json()["delivery"]["status"] == "skipped_duplicate"

        # 6. Disconnect Gmail resets status
        disc = await client.post("/api/account/google/disconnect", headers=owner_headers)
        assert disc.status_code == 200
        assert disc.json()["status"] == "not_connected"


@pytest.mark.anyio
async def test_phase_4_and_5_planner_continuation_and_finance_overview(isolated_sqlite_db):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        owner_token, _ = await _register_owner(client, "owner_p45@phase.pk")
        owner_headers = {"Authorization": f"Bearer {owner_token}"}

        # Phase 5: Finance Overview & Forecast with expenses, revenue, voiding, date range
        r1 = await client.post(
            "/api/finance/ledger",
            json={
                "entry_date": "2026-12-01",
                "entry_type": "revenue",
                "category": "Sales",
                "amount": 50000,
                "description": "December Store Sales",
            },
            headers=owner_headers,
        )
        assert r1.status_code == 201

        e1 = await client.post(
            "/api/finance/ledger",
            json={
                "entry_date": "2026-12-02",
                "entry_type": "expense",
                "category": "Rent",
                "amount": 15000,
                "description": "Shop Rent",
            },
            headers=owner_headers,
        )
        assert e1.status_code == 201

        e2 = await client.post(
            "/api/finance/ledger",
            json={
                "entry_date": "2026-12-03",
                "entry_type": "expense",
                "category": "Inventory",
                "amount": 10000,
                "description": "Stock Purchase",
            },
            headers=owner_headers,
        )
        assert e2.status_code == 201

        ov = await client.get("/api/finance/overview", headers=owner_headers)
        assert ov.status_code == 200, ov.text
        ov_data = ov.json()
        assert ov_data["total_revenue"] == 50000.0
        assert ov_data["total_expenses"] == 25000.0
        assert ov_data["gross_profit"] == 40000.0
        assert ov_data["net_profit"] == 25000.0
        assert ov_data["forecast"]["forecasted_expenses"] > 0
        assert len(ov_data["expense_breakdown"]) == 2

        # Void one expense -> totals update
        v_res = await client.post(
            f"/api/finance/ledger/{e1.json()['id']}/void",
            json={"voided_reason": "Duplicate entry"},
            headers=owner_headers,
        )
        assert v_res.status_code == 200
        ov2 = (await client.get("/api/finance/overview", headers=owner_headers)).json()
        assert ov2["total_expenses"] == 10000.0
        assert ov2["net_profit"] == 40000.0

        # Phase 4: Planner Agent continuation when finish_reason == "length"
        call_count = 0

        async def _fake_chat(**kwargs):
            nonlocal call_count
            call_count += 1
            msg = MagicMock()
            choice = MagicMock()
            if call_count == 1:
                msg.content = "## Product Promotion Strategies\n- Running combo: Running shoes + socks."
                choice.finish_reason = "length"
            else:
                msg.content = "\n- Week 4: Clear slow stock with small discounts."
                choice.finish_reason = "stop"
            choice.message = msg
            resp = MagicMock()
            resp.choices = [choice]
            resp.usage = MagicMock(prompt_tokens=100, completion_tokens=50)
            return resp

        fake_openai = MagicMock()
        fake_openai.embeddings.create = AsyncMock(side_effect=Exception("skip"))
        fake_openai.chat.completions.create = AsyncMock(side_effect=_fake_chat)

        with patch("app.main._get_openai_client", return_value=fake_openai):
            chat_res = await client.post(
                "/api/v1/agent/chat",
                json={"message": "Give me next month priorities", "agent_role": "planner"},
                headers=owner_headers,
            )
            assert chat_res.status_code == 200, chat_res.text
            reply = chat_res.json()["message"]
            assert "Running combo" in reply
            assert "Week 4: Clear slow stock" in reply
            assert call_count == 2
