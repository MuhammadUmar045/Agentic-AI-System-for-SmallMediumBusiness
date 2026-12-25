import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..database import get_database
from ..config import Settings, get_settings
from ..security import create_workspace_token, require_role

logger = logging.getLogger("vantage.admin")
router = APIRouter(prefix="/api/admin", tags=["Platform Admin"])


class BusinessStatusUpdate(BaseModel):
    status: str = Field(pattern="^(active|suspended)$")


class BusinessPlanUpdate(BaseModel):
    plan: str = Field(pattern="^(basic|standard|premium|free|pro|enterprise)$")
    ai_query_allowance: int | None = Field(default=None, ge=10, le=100000)


class AdminUserStatusUpdate(BaseModel):
    status: str = Field(pattern="^(active|suspended)$")


class AdminUserRoleUpdate(BaseModel):
    role: str = Field(pattern="^(owner|hr_officer|manager|staff|cashier|admin)$")


@router.get("/overview")
async def get_platform_admin_overview(
    token_payload: dict[str, Any] = Depends(require_role(["admin"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    """Return all registered businesses, user counts, subscription plans, and platform KPIs."""
    businesses = await db.list_all_businesses()
    users = await db.list_all_users_global()
    subs = await db.list_all_subscriptions_global()

    users_by_biz: dict[str, list[dict[str, Any]]] = {}
    for u in users:
        bid = str(u.get("business_id") or "")
        users_by_biz.setdefault(bid, []).append({
            "id": str(u["id"]),
            "full_name": u.get("full_name") or "",
            "email": u.get("email") or "",
            "role": u.get("role") or "staff",
            "status": u.get("status") or "active",
            "created_at": str(u.get("created_at") or ""),
        })

    sub_by_biz = {str(s.get("business_id") or ""): s for s in subs if s}

    enriched = []
    active_count = 0
    suspended_count = 0
    plan_counts: dict[str, int] = {}

    for b in businesses:
        bid = str(b["id"])
        biz_users = users_by_biz.get(bid, [])
        owner = next((u for u in biz_users if u["role"] == "owner"), None) or (biz_users[0] if biz_users else None)
        sub = sub_by_biz.get(bid) or {}

        biz_status = (b.get("status") or sub.get("status") or "active").lower()
        if biz_status == "suspended":
            suspended_count += 1
        else:
            biz_status = "active"
            active_count += 1

        plan = (sub.get("plan") or "standard").lower()
        plan_counts[plan] = plan_counts.get(plan, 0) + 1

        enriched.append({
            "id": bid,
            "name": b.get("name") or "Unnamed Business",
            "industry": b.get("industry") or "Retail",
            "currency": b.get("currency") or "PKR",
            "status": biz_status,
            "plan": plan,
            "ai_queries_used": int(sub.get("ai_queries_used") or 0),
            "ai_query_allowance": int(sub.get("ai_query_allowance") or 500),
            "owner_name": owner["full_name"] if owner else "—",
            "owner_email": owner["email"] if owner else "—",
            "user_count": len(biz_users),
            "users": biz_users,
            "created_at": str(b.get("created_at") or ""),
        })

    return {
        "kpis": {
            "total_businesses": len(enriched),
            "active_businesses": active_count,
            "suspended_businesses": suspended_count,
            "total_users": len(users),
            "plan_distribution": plan_counts,
        },
        "businesses": enriched,
    }


@router.post("/businesses/{business_id}/workspace")
async def open_workspace(
    business_id: str,
    actor: dict = Depends(require_role(["admin"])),
    db=Depends(get_database),
    settings: Settings = Depends(get_settings),
):
    business = await db.get_business(business_id)
    if not business:
        raise HTTPException(status_code=404, detail="Business not found.")
    if business.get("status") == "suspended":
        raise HTTPException(status_code=403, detail="Reactivate this business before opening it.")
    await db.record_audit_log(
        business_id=business_id, user_id=actor["sub"], action="admin_workspace_opened",
        entity_type="business", entity_id=business_id, details={"name": business.get("name")},
    )
    return {"access_token": create_workspace_token(actor, business_id, settings)}


@router.get("/businesses/{business_id}/users")
async def list_business_users_for_admin(
    business_id: str,
    token_payload: dict[str, Any] = Depends(require_role(["admin"])),
    db=Depends(get_database),
) -> list[dict[str, Any]]:
    biz = await db.get_business(business_id)
    if not biz:
        raise HTTPException(status_code=404, detail="Business not found.")
    users = await db.list_all_users_global()
    return [
        {
            "id": str(u["id"]),
            "business_id": str(u.get("business_id") or ""),
            "full_name": u.get("full_name") or "",
            "email": u.get("email") or "",
            "role": u.get("role") or "staff",
            "status": u.get("status") or "active",
            "created_at": str(u.get("created_at") or ""),
        }
        for u in users
        if str(u.get("business_id") or "") == str(business_id)
    ]


@router.patch("/businesses/{business_id}/status")
async def update_business_status(
    business_id: str,
    payload: BusinessStatusUpdate,
    token_payload: dict[str, Any] = Depends(require_role(["admin"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    biz = await db.get_business(business_id)
    if not biz:
        raise HTTPException(status_code=404, detail="Business not found.")

    if not await db.update_business(business_id, {"status": payload.status}):
        raise HTTPException(status_code=502, detail="Unable to update this business.")

    sub = await db.get_subscription(business_id)
    if sub:
        try:
            await db.update_subscription(business_id, {"status": payload.status})
        except Exception:
            pass

    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action=f"admin_business_{payload.status}",
        entity_type="business",
        entity_id=business_id,
        details={"status": payload.status},
    )
    return {"ok": True, "business_id": business_id, "status": payload.status}


@router.patch("/businesses/{business_id}/plan")
async def update_business_plan(
    business_id: str,
    payload: BusinessPlanUpdate,
    token_payload: dict[str, Any] = Depends(require_role(["admin"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    biz = await db.get_business(business_id)
    if not biz:
        raise HTTPException(status_code=404, detail="Business not found.")

    allowance_map = {"basic": 200, "free": 200, "standard": 500, "pro": 1500, "premium": 2000, "enterprise": 10000}
    new_allowance = payload.ai_query_allowance or allowance_map.get(payload.plan.lower(), 500)

    await db.update_subscription(
        business_id,
        {"plan": payload.plan.lower(), "ai_query_allowance": new_allowance},
    )
    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action="admin_business_plan_updated",
        entity_type="subscription",
        entity_id=business_id,
        details={"plan": payload.plan.lower(), "ai_query_allowance": new_allowance},
    )
    return {"ok": True, "business_id": business_id, "plan": payload.plan.lower(), "ai_query_allowance": new_allowance}


@router.patch("/users/{user_id}/status")
async def admin_update_user_status(
    user_id: str,
    payload: AdminUserStatusUpdate,
    token_payload: dict[str, Any] = Depends(require_role(["admin"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    if str(token_payload.get("sub")) == str(user_id) and payload.status == "suspended":
        raise HTTPException(status_code=400, detail="You cannot suspend your own admin account.")
    updated = await db.update_user_by_id(user_id, {"status": payload.status})
    if not updated:
        raise HTTPException(status_code=404, detail="User not found.")
    await db.record_audit_log(
        business_id=str(updated["business_id"]), user_id=token_payload["sub"],
        action="admin_user_status_updated", entity_type="user", entity_id=user_id,
        details={"status": payload.status},
    )
    return {"ok": True, "user_id": user_id, "status": payload.status}


@router.patch("/users/{user_id}/role")
async def admin_update_user_role(
    user_id: str,
    payload: AdminUserRoleUpdate,
    token_payload: dict[str, Any] = Depends(require_role(["admin"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    if str(token_payload["sub"]) == user_id and payload.role != "admin":
        raise HTTPException(status_code=400, detail="You cannot remove your own admin access.")
    updated = await db.update_user_by_id(user_id, {"role": payload.role})
    if not updated:
        raise HTTPException(status_code=404, detail="User not found.")
    await db.record_audit_log(
        business_id=str(updated["business_id"]), user_id=token_payload["sub"],
        action="admin_user_role_updated", entity_type="user", entity_id=user_id,
        details={"role": payload.role},
    )
    return {"ok": True, "user_id": user_id, "role": payload.role}


@router.get("/audit-logs")
async def get_platform_audit_logs(
    limit: int = 50,
    token_payload: dict[str, Any] = Depends(require_role(["admin"])),
    db=Depends(get_database),
) -> list[dict[str, Any]]:
    return await db.list_recent_audit_logs_global(limit=min(max(1, limit), 200))
