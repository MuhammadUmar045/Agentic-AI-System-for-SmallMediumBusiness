"""
Tests for Platform Admin role:
- Non-admin roles (owner, cashier) are blocked (403) from /api/admin/*
- Platform Admin sees all registered businesses, owners, user counts, plans, and audit logs
- Platform Admin can suspend/activate businesses (blocking/allowing tenant login) and update plans
"""

import os
import sys

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.database import SQLiteAdapter
from app.main import app
from grant_admin import grant_admin


@pytest.fixture
async def isolated_sqlite_db(tmp_path):
    db_file = str(tmp_path / "test_platform_admin.sqlite3")
    db = SQLiteAdapter(db_file)
    await db.connect()
    prev_db = getattr(app.state, "db", None)
    app.state.db = db
    try:
        yield db
    finally:
        app.state.db = prev_db
        await db.close()


@pytest.mark.anyio
async def test_platform_admin_sees_all_businesses_and_enforces_rbac(isolated_sqlite_db):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Register Business A & Business B
        reg_a = await client.post(
            "/api/auth/register",
            json={
                "email": "owner_a@biz.pk",
                "password": "Password123!",
                "full_name": "Owner A",
                "business_name": "Alpha Footwear",
                "country": "Pakistan",
                "currency": "PKR",
            },
        )
        assert reg_a.status_code == 201
        biz_a_id = reg_a.json()["user"]["business_id"]
        owner_a_headers = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}

        reg_b = await client.post(
            "/api/auth/register",
            json={
                "email": "owner_b@biz.pk",
                "password": "Password123!",
                "full_name": "Owner B",
                "business_name": "Beta Mart",
                "country": "Pakistan",
                "currency": "PKR",
            },
        )
        assert reg_b.status_code == 201
        biz_b_id = reg_b.json()["user"]["business_id"]

        # Register an account and promote it to Platform Admin in DB
        reg_adm = await client.post(
            "/api/auth/register",
            json={
                "email": "superadmin@vantage.pk",
                "password": "Password123!",
                "full_name": "Platform Admin",
                "business_name": "Vantage HQ",
                "country": "Pakistan",
                "currency": "PKR",
            },
        )
        assert reg_adm.status_code == 201
        admin_user_id = reg_adm.json()["user"]["id"]
        await grant_admin(isolated_sqlite_db, "superadmin@vantage.pk")

        # Non-admin owner gets 403 on all admin endpoints
        assert (await client.get("/api/admin/overview", headers=owner_a_headers)).status_code == 403
        assert (
            await client.patch(
                f"/api/admin/businesses/{biz_b_id}/status",
                json={"status": "suspended"},
                headers=owner_a_headers,
            )
        ).status_code == 403

        # Admin logs in -> gets role="admin"
        adm_login = await client.post(
            "/api/auth/login",
            json={"email": "superadmin@vantage.pk", "password": "Password123!"},
        )
        assert adm_login.status_code == 200
        assert adm_login.json()["user"]["role"] == "admin"
        adm_headers = {"Authorization": f"Bearer {adm_login.json()['access_token']}"}

        # Admin overview lists all registered businesses
        ov = await client.get("/api/admin/overview", headers=adm_headers)
        assert ov.status_code == 200, ov.text
        data = ov.json()
        biz_names = [b["name"] for b in data["businesses"]]
        assert "Alpha Footwear" in biz_names
        assert "Beta Mart" in biz_names
        assert data["kpis"]["total_businesses"] >= 3

        # Admin suspends Alpha Footwear -> Owner A login blocked (403)
        susp = await client.patch(
            f"/api/admin/businesses/{biz_a_id}/status",
            json={"status": "suspended"},
            headers=adm_headers,
        )
        assert susp.status_code == 200
        blocked_login = await client.post(
            "/api/auth/login",
            json={"email": "owner_a@biz.pk", "password": "Password123!"},
        )
        assert blocked_login.status_code == 403

        # Admin reactivates Alpha Footwear -> Owner A login works again
        act = await client.patch(
            f"/api/admin/businesses/{biz_a_id}/status",
            json={"status": "active"},
            headers=adm_headers,
        )
        assert act.status_code == 200
        ok_login = await client.post(
            "/api/auth/login",
            json={"email": "owner_a@biz.pk", "password": "Password123!"},
        )
        assert ok_login.status_code == 200

        # Admin upgrades Beta Mart plan
        plan_res = await client.patch(
            f"/api/admin/businesses/{biz_b_id}/plan",
            json={"plan": "premium", "ai_query_allowance": 2000},
            headers=adm_headers,
        )
        assert plan_res.status_code == 200
        assert plan_res.json()["plan"] == "premium"
        assert plan_res.json()["ai_query_allowance"] == 2000

        # Admin audit logs readable
        logs = await client.get("/api/admin/audit-logs", headers=adm_headers)
        assert logs.status_code == 200
        assert len(logs.json()) >= 2

        path = f"/api/admin/businesses/{biz_b_id}/workspace"
        assert (await client.post(path, headers=owner_a_headers)).status_code == 403
        opened = await client.post(path, headers=adm_headers)
        assert opened.status_code == 200, opened.text
        scoped = {"Authorization": f"Bearer {opened.json()['access_token']}"}
        who = (await client.get("/api/auth/me", headers=scoped)).json()
        assert who["id"] == admin_user_id and who["business_id"] == biz_b_id
        assert (await client.get("/api/inventory/items", headers=scoped)).status_code == 200
        assert (await client.get("/api/admin/overview", headers=scoped)).status_code == 403
        assert (await client.delete(
            f"/api/v1/team/users/{reg_a.json()['user']['id']}", headers=scoped
        )).status_code == 404
        saved = await client.put("/api/workspace", headers=scoped, json={"state": {"marker": "Beta"}})
        assert saved.status_code == 200, saved.text
        beta = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}
        assert (await client.get("/api/workspace", headers=beta)).json()["state"]["marker"] == "Beta"
        assert "marker" not in (await client.get("/api/workspace", headers=owner_a_headers)).json()["state"]
        logs = (await client.get("/api/admin/audit-logs", headers=adm_headers)).json()
        assert any(row["action"] == "admin_workspace_opened" and row["user_id"] == admin_user_id for row in logs)
        await isolated_sqlite_db.update_business(biz_b_id, {"status": "suspended"})
        assert (await client.post(path, headers=adm_headers)).status_code == 403
        assert (await client.get("/api/workspace", headers=scoped)).status_code == 403
        await isolated_sqlite_db.update_business(biz_b_id, {"status": "active"})
        await isolated_sqlite_db.update_user_by_id(admin_user_id, {"role": "staff"})
        assert (await client.get("/api/workspace", headers=scoped)).status_code == 403
        assert (await client.get("/api/admin/overview", headers=adm_headers)).status_code == 403
