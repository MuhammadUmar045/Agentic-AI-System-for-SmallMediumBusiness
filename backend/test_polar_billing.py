"""
Tests for Polar.sh Billing Integration:
- Billing details exposes polar_configured & required_env_vars
- Polar checkout session creation (unconfigured 400 vs configured 200)
- Polar checkout verification upgrades plan & AI allowance
- Polar webhook Standard Webhooks HMAC-SHA256 signature verification & plan updates
"""

import base64
import hashlib
import hmac
import json
import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.config import Settings
from app.database import SQLiteAdapter
from app.main import app


@pytest.fixture
async def isolated_sqlite_db(tmp_path):
    db_file = str(tmp_path / "test_polar_billing.sqlite3")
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
async def test_polar_checkout_verify_and_webhook(isolated_sqlite_db):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        reg = await client.post(
            "/api/auth/register",
            json={
                "email": "polar_owner@biz.pk",
                "password": "Password123!",
                "full_name": "Polar Owner",
                "business_name": "Polar Test Store",
                "country": "Pakistan",
                "currency": "PKR",
            },
        )
        assert reg.status_code == 201
        biz_id = reg.json()["user"]["business_id"]
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # 1. Billing details shows polar_configured field
        details = await client.get("/api/account/billing/details", headers=headers)
        assert details.status_code == 200
        assert "polar_configured" in details.json()

        # 2. Unconfigured Polar checkout returns 400 with required env vars
        unconf_settings = Settings(polar_access_token="", polar_webhook_secret="", polar_product_id_pro="")
        from app.config import get_settings
        app.dependency_overrides[get_settings] = lambda: unconf_settings
        try:
            r_unconf = await client.post(
                "/api/account/billing/polar/checkout",
                json={"target_plan": "pro", "billing_cycle": "annual"},
                headers=headers,
            )
            assert r_unconf.status_code == 400
            assert "POLAR_ACCESS_TOKEN" in r_unconf.json()["detail"]
            unsigned = await client.post("/api/account/billing/polar/webhook", json={})
            assert unsigned.status_code == 503

            # 3. Configured Polar checkout & verify
            wh_secret_raw = b"super-secret-polar-key-12345"
            wh_secret = "whsec_" + base64.b64encode(wh_secret_raw).decode("ascii")
            conf_settings = Settings(
                polar_access_token="polar_oat_test",
                polar_webhook_secret=wh_secret,
                polar_product_id_pro="prod_pro_123",
                polar_product_id_pro_annual="prod_pro_annual",
                polar_product_id_enterprise="prod_ent_456",
                polar_sandbox=True,
                frontend_url="https://agentic-ai-system-for-small-medium.vercel.app",
            )
            app.dependency_overrides[get_settings] = lambda: conf_settings

            mock_post_resp = MagicMock()
            mock_post_resp.status_code = 201
            mock_post_resp.json.return_value = {
                "id": "chk_test_123",
                "url": "https://sandbox.polar.sh/checkout/chk_test_123",
            }
            mock_get_resp = MagicMock()
            mock_get_resp.status_code = 200
            mock_get_resp.json.return_value = {
                "id": "chk_test_123",
                "status": "confirmed",
                "metadata": {"business_id": biz_id, "target_plan": "pro"},
            }
            mock_http = MagicMock()
            mock_http.__aenter__ = AsyncMock(return_value=mock_http)
            mock_http.__aexit__ = AsyncMock(return_value=False)
            mock_http.post = AsyncMock(return_value=mock_post_resp)
            mock_http.get = AsyncMock(return_value=mock_get_resp)

            with patch("app.routers.account.httpx.AsyncClient", return_value=mock_http):
                co = await client.post(
                    "/api/account/billing/polar/checkout",
                    json={"target_plan": "pro", "billing_cycle": "annual"},
                    headers=headers,
                )
                assert co.status_code == 200, co.text
                assert mock_http.post.call_args.kwargs["json"]["products"] == ["prod_pro_annual"]
                assert co.json()["checkout_url"] == "https://sandbox.polar.sh/checkout/chk_test_123"

                ver = await client.post(
                    "/api/account/billing/polar/verify",
                    json={"checkout_id": "chk_test_123"},
                    headers=headers,
                )
                assert ver.status_code == 200, ver.text
                assert ver.json()["plan"] == "pro"
                assert ver.json()["ai_query_allowance"] == 2500

            # 4. Webhook rejects invalid signature
            payload_bytes = json.dumps({
                "type": "subscription.active",
                "data": {"id": "sub_999", "status": "active", "metadata": {"business_id": biz_id, "target_plan": "enterprise"}},
            }).encode("utf-8")

            bad_wh = await client.post(
                "/api/account/billing/polar/webhook",
                content=payload_bytes,
                headers={"webhook-id": "msg_1", "webhook-timestamp": "1700000000", "webhook-signature": "v1,invalid"},
            )
            assert bad_wh.status_code == 403

            # Valid signature updates plan to enterprise (10000 queries)
            signed = b"msg_1.1700000000." + payload_bytes
            sig_b64 = base64.b64encode(hmac.new(wh_secret_raw, signed, hashlib.sha256).digest()).decode("ascii")
            good_wh = await client.post(
                "/api/account/billing/polar/webhook",
                content=payload_bytes,
                headers={"webhook-id": "msg_1", "webhook-timestamp": "1700000000", "webhook-signature": f"v1,{sig_b64}"},
            )
            assert good_wh.status_code == 200

            after = (await client.get("/api/account/billing/details", headers=headers)).json()
            assert after["plan"] == "enterprise"
            assert after["ai_query_allowance"] == 10000
        finally:
            app.dependency_overrides.clear()
