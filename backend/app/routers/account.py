import base64
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
import logging
import urllib.parse
import uuid
from typing import Any

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from ..config import Settings, get_settings
from ..database import get_database
from ..services.mailer import get_gmail_integration, save_gmail_integration
from ..schemas import (
    AddTeamMemberRequest,
    BillingUsageResponse,
    BusinessSetupRequest,
    BusinessSetupResponse,
    ConnectionsResponse,
    ConnectionsUpdateRequest,
    PasswordChangeRequest,
    ProfileUpdateRequest,
    TeamMemberResponse,
    UserResponse,
    UserRoleUpdateRequest,
    UserStatusUpdateRequest,
)
from ..security import (
    hash_password,
    require_role,
    verify_password,
)

logger = logging.getLogger("vantage.account")
router = APIRouter(prefix="/api/account", tags=["Account & Administration"])


async def get_effective_business_id(payload: dict[str, Any]) -> str:
    biz_id = payload.get("business_id") or payload.get("sub")
    if not biz_id:
        raise HTTPException(status_code=401, detail="Authentication invalid: missing business_id")
    return str(biz_id)


# ==================== PROFILE (5.1) ====================

@router.get("/profile", response_model=UserResponse)
async def get_profile(
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "hr_officer", "cashier", "staff", "admin"])),
    db=Depends(get_database),
) -> UserResponse:
    user_id = token_payload.get("sub")
    user = await db.get_user_by_id(str(user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    return UserResponse(
        id=str(user["id"]),
        business_id=str(user.get("business_id", "")),
        business=user.get("business", ""),
        owner=user.get("full_name") or user.get("owner", ""),
        email=user["email"],
        phone_number=user.get("phone_number"),
        role=user.get("role", "staff"),
        status=user.get("status", "active"),
        plan=user.get("plan", "standard"),
        owner_id=user.get("owner_id"),
    )


@router.put("/profile", response_model=UserResponse)
async def update_profile(
    payload: ProfileUpdateRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "hr_officer", "cashier", "staff", "admin"])),
    db=Depends(get_database),
) -> UserResponse:
    user_id = token_payload.get("sub")
    updates = {}
    if payload.owner:
        updates["full_name"] = payload.owner.strip()
    if payload.phone_number:
        # Check phone uniqueness
        existing = await db.get_user_by_phone(payload.phone_number.strip())
        if existing and str(existing["id"]) != str(user_id):
            raise HTTPException(status_code=409, detail="This phone number is already registered to another account.")
        updates["phone_number"] = payload.phone_number.strip()

    updated = await db.update_user(str(user_id), updates)
    if not updated:
        raise HTTPException(status_code=404, detail="User not found")

    return UserResponse(
        id=str(updated["id"]),
        business_id=str(updated.get("business_id", "")),
        business=updated.get("business", ""),
        owner=updated.get("full_name") or updated.get("owner", ""),
        email=updated["email"],
        phone_number=updated.get("phone_number"),
        role=updated.get("role", "staff"),
        status=updated.get("status", "active"),
        plan=updated.get("plan", "standard"),
    )


@router.post("/password")
async def change_password(
    payload: PasswordChangeRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "hr_officer", "cashier", "staff"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    user_id = token_payload.get("sub")
    user = await db.get_user_by_id(str(user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if not verify_password(payload.current_password, user["password_hash"]):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")

    await db.update_user(str(user_id), {"password_hash": hash_password(payload.new_password)})
    return {"ok": True, "message": "Password updated successfully."}


# ==================== MANAGE ROLES (OWNER ONLY) ====================

@router.get("/roles", response_model=list[TeamMemberResponse])
async def list_tenant_users(
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> list[TeamMemberResponse]:
    business_id = await get_effective_business_id(token_payload)
    members = await db.get_team_members(business_id)
    return [
        TeamMemberResponse(
            id=str(m["id"]),
            business_id=business_id,
            business=m.get("business"),
            owner=m.get("full_name") or m.get("owner", ""),
            email=m["email"],
            phone_number=m.get("phone_number"),
            role=m["role"],
            status=m.get("status", "active"),
            plan=m.get("plan", "standard"),
            created_at=str(m.get("created_at", "")),
        )
        for m in members
    ]


@router.post("/roles", response_model=TeamMemberResponse, status_code=status.HTTP_201_CREATED)
async def invite_tenant_user(
    payload: AddTeamMemberRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> TeamMemberResponse:
    business_id = await get_effective_business_id(token_payload)
    user_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()

    doc = {
        "id": user_id,
        "business_id": business_id,
        "business": business_id,
        "full_name": payload.name.strip(),
        "email": str(payload.email).lower(),
        "phone_number": payload.phone_number,
        "password_hash": hash_password(payload.password),
        "role": payload.role,
        "status": "active",
        "plan": "standard",
        "owner_id": token_payload.get("sub"),
        "created_at": now,
    }
    created = await db.create_user(doc, auth_password=payload.password)

    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action="user_invited",
        entity_type="user",
        entity_id=user_id,
        details={"name": payload.name, "role": payload.role, "email": payload.email},
    )

    return TeamMemberResponse(
        id=user_id,
        business_id=business_id,
        business=business_id,
        owner=payload.name,
        email=payload.email,
        phone_number=payload.phone_number,
        role=payload.role,
        status="active",
        plan="standard",
        created_at=now,
    )


@router.patch("/roles/{member_id}/status")
async def toggle_user_status(
    member_id: str,
    payload: UserStatusUpdateRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await get_effective_business_id(token_payload)
    target = await db.get_user_by_id(member_id)
    if not target or str(target.get("business_id")) != business_id or target.get("role") == "admin":
        raise HTTPException(status_code=404, detail="User not found")

    # Protection: Cannot suspend/lock last owner
    if target.get("role") == "owner" and payload.status in ("suspended", "locked"):
        members = await db.get_team_members(business_id)
        owners = [m for m in members if m.get("role") == "owner" and m.get("status") == "active"]
        if len(owners) <= 1:
            raise HTTPException(status_code=400, detail="Cannot suspend the last active business owner.")

    await db.update_user(member_id, {"status": payload.status})
    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action=f"user_status_{payload.status}",
        entity_type="user",
        entity_id=member_id,
    )
    return {"ok": True, "message": f"User status updated to {payload.status}."}


@router.patch("/roles/{member_id}/role")
async def update_user_role(
    member_id: str,
    payload: UserRoleUpdateRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await get_effective_business_id(token_payload)
    target = await db.get_user_by_id(member_id)
    if not target or str(target.get("business_id")) != business_id or target.get("role") == "admin":
        raise HTTPException(status_code=404, detail="User not found")

    # Protection: Cannot demote the last owner
    if target.get("role") == "owner" and payload.role != "owner":
        members = await db.get_team_members(business_id)
        owners = [m for m in members if m.get("role") == "owner" and m.get("status") == "active"]
        if len(owners) <= 1:
            raise HTTPException(status_code=400, detail="Cannot demote the last active business owner.")

    await db.update_user(member_id, {"role": payload.role})
    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action="user_role_changed",
        entity_type="user",
        entity_id=member_id,
        details={"new_role": payload.role},
    )
    return {"ok": True, "role": payload.role}


# ==================== BUSINESS SETUP (5.1) ====================

@router.get("/business-setup", response_model=BusinessSetupResponse)
async def get_business_setup(
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> BusinessSetupResponse:
    business_id = await get_effective_business_id(token_payload)
    biz = await db.get_business(business_id)
    if not biz:
        biz = await db.create_business({
            "id": business_id,
            "name": "My Business Store",
            "industry": "Retail & Superstore",
            "currency": "PKR",
            "tax_rate": 0.0,
            "annual_leave_days": 14,
            "working_days_per_month": 26,
            "low_stock_threshold_default": 20,
        })
    return BusinessSetupResponse(
        id=str(biz["id"]),
        name=biz.get("name", "Store"),
        industry=biz.get("industry", "Retail"),
        currency=biz.get("currency", "PKR"),
        tax_rate=float(biz.get("tax_rate", 0.0)),
        annual_leave_days=int(biz.get("annual_leave_days", 14)),
        working_days_per_month=int(biz.get("working_days_per_month", 26)),
        low_stock_threshold_default=int(biz.get("low_stock_threshold_default", 20)),
    )


@router.put("/business-setup", response_model=BusinessSetupResponse)
async def update_business_setup(
    payload: BusinessSetupRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> BusinessSetupResponse:
    business_id = await get_effective_business_id(token_payload)
    updates = payload.model_dump()
    updated = await db.update_business(business_id, updates)
    if not updated:
        updated = await db.create_business({"id": business_id, **updates})

    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action="business_setup_updated",
        entity_type="business_setup",
        entity_id=business_id,
        details=updates,
    )

    return BusinessSetupResponse(
        id=str(updated["id"]),
        name=updated["name"],
        industry=updated["industry"],
        currency=updated["currency"],
        tax_rate=float(updated["tax_rate"]),
        annual_leave_days=int(updated["annual_leave_days"]),
        working_days_per_month=int(updated["working_days_per_month"]),
        low_stock_threshold_default=int(updated["low_stock_threshold_default"]),
    )


# ==================== BILLING & USAGE METER (FR-P.5) ====================

@router.get("/billing", response_model=BillingUsageResponse)
async def get_billing_usage(
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> BillingUsageResponse:
    from ..services.quota import ensure_subscription_and_reset_if_needed
    business_id = await get_effective_business_id(token_payload)
    sub = await ensure_subscription_and_reset_if_needed(db, business_id)

    allowance = int(sub.get("ai_query_allowance", 500))
    used = int(sub.get("ai_queries_used", 0))
    remaining = max(0, allowance - used)

    return BillingUsageResponse(
        plan=sub.get("plan", "standard"),
        ai_query_allowance=allowance,
        ai_queries_used=used,
        ai_queries_remaining=remaining,
        status=sub.get("status", "active"),
        current_period_end=str(sub.get("current_period_end", "")),
    )


@router.get("/billing/details")
async def get_billing_details(
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    config: Settings = Depends(get_settings),
    db=Depends(get_database),
) -> dict[str, Any]:
    from ..services.quota import ensure_subscription_and_reset_if_needed
    business_id = await get_effective_business_id(token_payload)
    sub = await ensure_subscription_and_reset_if_needed(db, business_id)

    allowance = int(sub.get("ai_query_allowance", 500))
    used = int(sub.get("ai_queries_used", 0))
    remaining = max(0, allowance - used)
    usage_pct = round((used / allowance) * 100, 1) if allowance > 0 else 0.0

    logs = await db.get_ai_usage_logs(business_id, limit=100)
    agent_breakdown: dict[str, int] = {}
    for row in logs:
        mod = str(row.get("module") or row.get("agent_type") or "planner")
        agent_breakdown[mod] = agent_breakdown.get(mod, 0) + 1

    return {
        "plan": sub.get("plan", "standard"),
        "ai_query_allowance": allowance,
        "ai_queries_used": used,
        "ai_queries_remaining": remaining,
        "usage_pct": min(100.0, usage_pct),
        "status": sub.get("status", "active"),
        "current_period_start": str(sub.get("current_period_start", "")),
        "current_period_end": str(sub.get("current_period_end", "")),
        "agent_breakdown": agent_breakdown,
        "recent_logs": logs[:25],
        "polar_configured": config.polar_configured,
        "polar_sandbox": config.polar_sandbox,
        "required_env_vars": [
            "POLAR_ACCESS_TOKEN",
            "POLAR_WEBHOOK_SECRET",
            "POLAR_PRODUCT_ID_PRO",
            "POLAR_PRODUCT_ID_ENTERPRISE",
            "POLAR_PRODUCT_ID_PRO_ANNUAL",
            "POLAR_PRODUCT_ID_ENTERPRISE_ANNUAL",
            "FRONTEND_URL",
        ],
        "payment_provider_note": (
            ("Polar sandbox · Test payments only." if config.polar_sandbox else "Polar.sh live billing is configured.")
            if config.polar_configured
            else "Polar.sh requires POLAR_ACCESS_TOKEN, POLAR_WEBHOOK_SECRET, and Polar Product IDs in backend environment."
        ),
    }


PLAN_ALLOWANCE_MAP = {
    "basic": 200,
    "free": 500,
    "standard": 500,
    "premium": 2000,
    "pro": 2500,
    "enterprise": 10000,
}


def _polar_product_id_for_plan(plan: str, config: Settings, cycle: str) -> str:
    p = plan.lower().strip()
    if p == "basic":
        return config.polar_product_id_basic.strip()
    if p in ("pro", "premium"):
        if cycle == "annual":
            return config.polar_product_id_pro_annual.strip()
        return config.polar_product_id_pro.strip()
    if p == "enterprise":
        if cycle == "annual":
            return config.polar_product_id_enterprise_annual.strip()
        return config.polar_product_id_enterprise.strip()
    return ""


class PolarCheckoutRequest(BaseModel):
    target_plan: str
    billing_cycle: str = "annual"


class PolarVerifyRequest(BaseModel):
    checkout_id: str


@router.post("/billing/upgrade")
async def upgrade_plan(
    target_plan: str,
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await get_effective_business_id(token_payload)
    plan_key = target_plan.lower().strip()
    new_allowance = PLAN_ALLOWANCE_MAP.get(plan_key, 500)

    sub = await db.get_subscription(business_id)
    if sub:
        await db.update_subscription(
            business_id,
            {"plan": plan_key, "ai_query_allowance": new_allowance},
        )

    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action="plan_upgrade_requested",
        entity_type="billing",
        entity_id=plan_key,
    )

    return {
        "ok": True,
        "plan": plan_key,
        "ai_query_allowance": new_allowance,
        "checkout_url": f"https://polar.sh/checkout/{plan_key}",
        "message": f"Upgraded to {plan_key.title()} plan ({new_allowance} AI queries/month).",
    }


@router.post("/billing/polar/checkout")
async def create_polar_checkout_session(
    payload: PolarCheckoutRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    config: Settings = Depends(get_settings),
    db=Depends(get_database),
) -> dict[str, Any]:
    """Create a real Polar.sh Checkout Session for paid plans, or switch directly for the free Standard tier."""
    business_id = await get_effective_business_id(token_payload)
    plan_key = payload.target_plan.lower().strip()

    if plan_key in ("standard", "free"):
        new_allowance = PLAN_ALLOWANCE_MAP["standard"]
        await db.update_subscription(business_id, {"plan": "standard", "ai_query_allowance": new_allowance, "status": "active"})
        await db.record_audit_log(
            business_id=business_id,
            user_id=token_payload.get("sub"),
            action="polar_plan_switched_standard",
            entity_type="billing",
            entity_id=business_id,
        )
        return {
            "ok": True,
            "mode": "free_tier",
            "plan": "standard",
            "ai_query_allowance": new_allowance,
            "message": "Switched to Standard plan (500 AI queries/month).",
        }

    if payload.billing_cycle not in ("monthly", "annual"):
        raise HTTPException(status_code=400, detail="Select monthly or annual billing.")
    product_id = _polar_product_id_for_plan(plan_key, config, payload.billing_cycle)
    if not config.polar_access_token.strip() or not product_id:
        raise HTTPException(
            status_code=400,
            detail=(
                "Polar.sh is not configured for this plan. Set POLAR_ACCESS_TOKEN, POLAR_WEBHOOK_SECRET, "
                "and the matching monthly or annual product ID in the backend environment."
            ),
        )

    user = await db.get_user_by_id(str(token_payload.get("sub") or ""))
    customer_email = (user or {}).get("email") or None
    frontend = (config.frontend_url or "http://localhost:5173").rstrip("/")
    success_url = f"{frontend}/?polar_checkout=success&plan={urllib.parse.quote(plan_key)}&checkout_id={{CHECKOUT_ID}}"

    checkout_body: dict[str, Any] = {
        "products": [product_id],
        "success_url": success_url,
        "metadata": {
            "business_id": business_id,
            "user_id": str(token_payload.get("sub") or ""),
            "target_plan": plan_key,
            "billing_cycle": payload.billing_cycle,
        },
    }
    if customer_email:
        checkout_body["customer_email"] = customer_email

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{config.polar_api_base}/checkouts/",
                headers={
                    "Authorization": f"Bearer {config.polar_access_token.strip()}",
                    "Content-Type": "application/json",
                },
                json=checkout_body,
            )
        if resp.status_code not in (200, 201):
            raise HTTPException(
                status_code=502,
                detail=f"Polar.sh checkout creation failed ({resp.status_code}): {resp.text[:250]}",
            )
        data = resp.json()
        return {
            "ok": True,
            "mode": "polar_checkout",
            "checkout_id": data.get("id"),
            "checkout_url": data.get("url"),
            "plan": plan_key,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Polar checkout request failed")
        raise HTTPException(status_code=502, detail=f"Polar.sh request failed: {exc}") from exc


@router.post("/billing/polar/verify")
async def verify_polar_checkout(
    payload: PolarVerifyRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    config: Settings = Depends(get_settings),
    db=Depends(get_database),
) -> dict[str, Any]:
    """Verify a completed Polar.sh checkout session and activate the upgraded subscription."""
    if not config.polar_access_token.strip():
        raise HTTPException(status_code=400, detail="POLAR_ACCESS_TOKEN is not configured.")
    business_id = await get_effective_business_id(token_payload)

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(
            f"{config.polar_api_base}/checkouts/{payload.checkout_id}",
            headers={"Authorization": f"Bearer {config.polar_access_token.strip()}"},
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=400, detail="Unable to verify Polar.sh checkout session.")

    data = resp.json()
    meta = data.get("metadata") or {}
    if str(meta.get("business_id") or "") != business_id:
        raise HTTPException(status_code=403, detail="Checkout session does not belong to this business.")

    checkout_status = str(data.get("status") or "").lower()
    if checkout_status not in ("confirmed", "succeeded"):
        raise HTTPException(status_code=400, detail=f"Checkout is not completed yet (status={checkout_status}).")

    plan_key = str(meta.get("target_plan") or "pro").lower().strip()
    new_allowance = PLAN_ALLOWANCE_MAP.get(plan_key, 2500)
    await db.update_subscription(
        business_id,
        {"plan": plan_key, "ai_query_allowance": new_allowance, "status": "active"},
    )
    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action="polar_checkout_verified",
        entity_type="billing",
        entity_id=payload.checkout_id,
        details={"plan": plan_key, "ai_query_allowance": new_allowance},
    )
    return {"ok": True, "plan": plan_key, "ai_query_allowance": new_allowance, "status": "active"}


def _verify_standard_webhook_signature(raw_body: bytes, headers: Any, secret: str) -> bool:
    """Verify Polar Standard Webhooks HMAC-SHA256 signature (`webhook-id`, `webhook-timestamp`, `webhook-signature`)."""
    wh_id = headers.get("webhook-id") or ""
    wh_ts = headers.get("webhook-timestamp") or ""
    wh_sig = headers.get("webhook-signature") or ""
    if not (wh_id and wh_ts and wh_sig and secret):
        return False

    secret_clean = secret.strip()
    if secret_clean.startswith("whsec_"):
        key_bytes = base64.b64decode(secret_clean[len("whsec_"):])
    else:
        key_bytes = secret_clean.encode("utf-8")

    signed_payload = f"{wh_id}.{wh_ts}.".encode("utf-8") + raw_body
    expected_b64 = base64.b64encode(hmac.new(key_bytes, signed_payload, hashlib.sha256).digest()).decode("ascii")

    for part in wh_sig.split(" "):
        if part.startswith("v1,"):
            candidate = part[3:]
            if hmac.compare_digest(candidate, expected_b64):
                return True
    return False


@router.post("/billing/polar/webhook")
async def polar_webhook_handler(
    request: Request,
    config: Settings = Depends(get_settings),
    db=Depends(get_database),
) -> dict[str, Any]:
    raw_body = await request.body()
    if not config.polar_webhook_secret.strip():
        raise HTTPException(status_code=503, detail="Polar webhooks are not configured.")
    if not _verify_standard_webhook_signature(raw_body, request.headers, config.polar_webhook_secret):
        raise HTTPException(status_code=403, detail="Invalid Polar webhook signature.")

    try:
        event = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON webhook payload.") from exc

    ev_type = str(event.get("type") or "")
    data = event.get("data") or {}
    meta = data.get("metadata") or {}
    business_id = str(meta.get("business_id") or "")

    if not business_id:
        return {"ok": True, "ignored": True, "reason": "No business_id in metadata"}
    if not await db.get_business(business_id):
        return {"ok": True, "ignored": True, "reason": "Unknown business"}

    plan_key = str(meta.get("target_plan") or "pro").lower().strip()
    new_allowance = PLAN_ALLOWANCE_MAP.get(plan_key, 2500)

    if ev_type in ("order.paid", "subscription.active", "subscription.updated"):
        sub_status = str(data.get("status") or "active").lower()
        mapped_status = "suspended" if sub_status in ("canceled", "revoked", "past_due") else "active"
        await db.update_subscription(
            business_id,
            {"plan": plan_key, "ai_query_allowance": new_allowance, "status": mapped_status},
        )
    elif ev_type in ("subscription.canceled", "subscription.revoked"):
        await db.update_subscription(
            business_id,
            {"plan": "standard", "ai_query_allowance": PLAN_ALLOWANCE_MAP["standard"], "status": "active"},
        )

    await db.record_audit_log(
        business_id=business_id,
        user_id=None,
        action=f"polar_webhook_{ev_type}",
        entity_type="billing",
        entity_id=str(data.get("id") or business_id),
        details={"event_type": ev_type, "plan": plan_key},
    )
    return {"ok": True, "event_type": ev_type}


# ==================== CONNECTIONS (WHATSAPP & SMTP) ====================

@router.get("/connections", response_model=ConnectionsResponse)
async def get_connections(
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    config: Settings = Depends(get_settings),
) -> ConnectionsResponse:
    return ConnectionsResponse(
        whatsapp_connected=bool(config.whatsapp_phone_number_id and config.whatsapp_access_token),
        whatsapp_phone_number_id=config.whatsapp_phone_number_id or None,
        smtp_connected=config.smtp_configured,
        smtp_host=config.smtp_host,
        smtp_user=config.smtp_user,
    )


@router.put("/connections", response_model=ConnectionsResponse)
async def update_connections(
    payload: ConnectionsUpdateRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    config: Settings = Depends(get_settings),
    db=Depends(get_database),
) -> ConnectionsResponse:
    business_id = await get_effective_business_id(token_payload)

    # Persist in config / business records
    if payload.whatsapp_phone_number_id is not None:
        config.whatsapp_phone_number_id = payload.whatsapp_phone_number_id
    if payload.whatsapp_access_token is not None:
        config.whatsapp_access_token = payload.whatsapp_access_token
    if payload.whatsapp_app_secret is not None:
        config.whatsapp_app_secret = payload.whatsapp_app_secret

    if payload.smtp_host is not None:
        config.smtp_host = payload.smtp_host
    if payload.smtp_user is not None:
        config.smtp_user = payload.smtp_user
    if payload.smtp_password is not None:
        config.smtp_password = payload.smtp_password
    if payload.smtp_port is not None:
        config.smtp_port = payload.smtp_port

    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action="connections_settings_updated",
        entity_type="connections",
        entity_id=business_id,
    )

    return ConnectionsResponse(
        whatsapp_connected=bool(config.whatsapp_phone_number_id and config.whatsapp_access_token),
        whatsapp_phone_number_id=config.whatsapp_phone_number_id or None,
        smtp_connected=config.smtp_configured,
        smtp_host=config.smtp_host,
        smtp_user=config.smtp_user,
    )


# ==================== GOOGLE / GMAIL OAUTH2 CONNECTION ====================

GOOGLE_GMAIL_SCOPES = "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/userinfo.email"


def _resolve_google_redirect_uri(request: Request, config: Settings) -> str:
    if config.google_redirect_uri.strip():
        return config.google_redirect_uri.strip()
    base = str(request.base_url).rstrip("/")
    return f"{base}/api/account/google/callback"


@router.get("/google/status")
async def get_google_connection_status(
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager"])),
    config: Settings = Depends(get_settings),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await get_effective_business_id(token_payload)
    gmail = await get_gmail_integration(db, business_id)
    status_val = gmail.get("status") or "not_connected"

    # Check token expiry dynamically
    if status_val == "connected" and gmail.get("expires_at"):
        try:
            exp_dt = datetime.fromisoformat(str(gmail["expires_at"]).replace("Z", "+00:00"))
            if datetime.now(UTC) >= exp_dt and not gmail.get("refresh_token"):
                status_val = "authorization_expired"
                await save_gmail_integration(db, business_id, {**gmail, "status": status_val})
        except ValueError:
            pass

    return {
        "status": status_val,
        "connected": status_val == "connected",
        "email": gmail.get("email") or None,
        "updated_at": gmail.get("updated_at") or None,
        "oauth_configured": config.google_oauth_configured,
        "required_env_vars": ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REDIRECT_URI", "FRONTEND_URL"],
    }


@router.get("/google/auth-url")
async def get_google_oauth_url(
    request: Request,
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    config: Settings = Depends(get_settings),
) -> dict[str, Any]:
    if not config.google_oauth_configured:
        raise HTTPException(
            status_code=400,
            detail=(
                "Google OAuth credentials are not configured on the backend. "
                "Set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, and GOOGLE_REDIRECT_URI in Render / backend/.env."
            ),
        )
    business_id = await get_effective_business_id(token_payload)
    state_token = jwt.encode(
        {
            "sub": str(token_payload.get("sub")),
            "business_id": business_id,
            "exp": datetime.now(UTC) + timedelta(minutes=10),
        },
        config.jwt_secret,
        algorithm=config.jwt_algorithm,
    )
    redirect_uri = _resolve_google_redirect_uri(request, config)
    params = urllib.parse.urlencode(
        {
            "client_id": config.google_client_id.strip(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": GOOGLE_GMAIL_SCOPES,
            "access_type": "offline",
            "prompt": "consent select_account",
            "include_granted_scopes": "true",
            "state": state_token,
        }
    )
    return {
        "auth_url": f"https://accounts.google.com/o/oauth2/v2/auth?{params}",
        "redirect_uri": redirect_uri,
    }


@router.get("/google/callback")
async def google_oauth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    config: Settings = Depends(get_settings),
    db=Depends(get_database),
):
    frontend = (config.frontend_url or "http://localhost:5173").rstrip("/")
    if error:
        return RedirectResponse(f"{frontend}/?gmail_error={urllib.parse.quote(error)}")
    if not code or not state:
        return RedirectResponse(f"{frontend}/?gmail_error={urllib.parse.quote('Missing authorization code or state.')}")
    if not config.google_oauth_configured:
        return RedirectResponse(f"{frontend}/?gmail_error={urllib.parse.quote('Google OAuth is not configured on backend.')}")

    try:
        decoded = jwt.decode(state, config.jwt_secret, algorithms=[config.jwt_algorithm])
        business_id = str(decoded.get("business_id") or "")
        user_id = str(decoded.get("sub") or "")
        if not business_id:
            raise ValueError("Missing business_id in OAuth state.")
    except Exception as exc:
        return RedirectResponse(f"{frontend}/?gmail_error={urllib.parse.quote(f'Invalid or expired OAuth state: {exc}')}")

    redirect_uri = _resolve_google_redirect_uri(request, config)
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            tok_resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": config.google_client_id.strip(),
                    "client_secret": config.google_client_secret.strip(),
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            if tok_resp.status_code != 200:
                return RedirectResponse(f"{frontend}/?gmail_error={urllib.parse.quote('Failed to exchange Google authorization code.')}")
            tok_data = tok_resp.json()
            access_token = tok_data.get("access_token") or ""
            refresh_token = tok_data.get("refresh_token") or ""
            expires_in = int(tok_data.get("expires_in") or 3600)
            expires_at = (datetime.now(UTC) + timedelta(seconds=max(60, expires_in - 60))).isoformat()

            info_resp = await client.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            email_addr = ""
            if info_resp.status_code == 200:
                email_addr = info_resp.json().get("email") or ""

        prev = await get_gmail_integration(db, business_id)
        await save_gmail_integration(
            db,
            business_id,
            {
                "status": "connected",
                "email": email_addr or prev.get("email") or "",
                "access_token": access_token,
                "refresh_token": refresh_token or prev.get("refresh_token") or "",
                "expires_at": expires_at,
                "scope": tok_data.get("scope") or GOOGLE_GMAIL_SCOPES,
            },
        )
        await db.record_audit_log(
            business_id=business_id,
            user_id=user_id,
            action="google_gmail_connected",
            entity_type="connections",
            entity_id=business_id,
            details={"email": email_addr},
        )
        return RedirectResponse(f"{frontend}/?gmail_connected=1&gmail_email={urllib.parse.quote(email_addr)}")
    except Exception as exc:
        logger.exception("Google OAuth callback failed")
        return RedirectResponse(f"{frontend}/?gmail_error={urllib.parse.quote(str(exc))}")


@router.post("/google/disconnect")
async def disconnect_google_account(
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await get_effective_business_id(token_payload)
    gmail = await get_gmail_integration(db, business_id)
    tok = gmail.get("access_token") or gmail.get("refresh_token")
    if tok:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post("https://oauth2.googleapis.com/revoke", params={"token": tok})
        except Exception:
            pass
    await save_gmail_integration(
        db,
        business_id,
        {
            "status": "not_connected",
            "email": "",
            "access_token": "",
            "refresh_token": "",
            "expires_at": "",
            "scope": "",
        },
    )
    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action="google_gmail_disconnected",
        entity_type="connections",
        entity_id=business_id,
    )
    return {"ok": True, "status": "not_connected"}


# ==================== OWNER-ONLY AUTOMATIC REORDER EMAIL SETTING ====================

class AutoReorderSettingRequest(BaseModel):
    enabled: bool


@router.get("/settings/auto-reorder")
async def get_auto_reorder_setting(
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await get_effective_business_id(token_payload)
    ws = await db.get_workspace(business_id)
    state = (ws or {}).get("state") or {}
    return {
        "auto_reorder_email": bool(state.get("auto_reorder_email", False)),
        "email_logs": list(state.get("email_send_logs") or [])[:50],
    }


@router.put("/settings/auto-reorder")
async def update_auto_reorder_setting(
    payload: AutoReorderSettingRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await get_effective_business_id(token_payload)
    ws = await db.get_workspace(business_id)
    state = dict((ws or {}).get("state") or {})
    state["auto_reorder_email"] = bool(payload.enabled)
    state["auto_reorder_email_updated_at"] = datetime.now(UTC).isoformat()
    state["auto_reorder_email_updated_by"] = str(token_payload.get("sub") or "")
    await db.save_workspace(business_id, state)

    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action="auto_reorder_email_toggled",
        entity_type="settings",
        entity_id=business_id,
        details={"enabled": bool(payload.enabled)},
    )
    return {"ok": True, "auto_reorder_email": bool(payload.enabled)}
