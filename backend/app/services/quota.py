import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException

logger = logging.getLogger("vantage.quota")

_business_locks: dict[str, asyncio.Lock] = {}
_recorded_request_ids: dict[str, float] = {}

QUOTA_EXCEEDED_MESSAGE = (
    "You have reached your monthly AI query limit. Please upgrade your plan or wait "
    "until your next billing cycle to continue using AI-powered features."
)


def _get_lock(business_id: str) -> asyncio.Lock:
    if business_id not in _business_locks:
        _business_locks[business_id] = asyncio.Lock()
    return _business_locks[business_id]


async def ensure_subscription_and_reset_if_needed(db: Any, business_id: str) -> dict[str, Any]:
    now = datetime.now(UTC)
    sub = await db.get_subscription(business_id)
    if not sub:
        period_start = now.isoformat()
        period_end = (now + timedelta(days=30)).isoformat()
        sub = await db.create_subscription({
            "business_id": business_id,
            "plan": "standard",
            "ai_query_allowance": 500,
            "ai_queries_used": 0,
            "status": "active",
            "current_period_start": period_start,
            "current_period_end": period_end,
        })
        return sub

    period_end_raw = sub.get("current_period_end")
    if period_end_raw:
        try:
            end_dt = datetime.fromisoformat(str(period_end_raw).replace("Z", "+00:00"))
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=UTC)
            if now >= end_dt:
                new_start = now.isoformat()
                new_end = (now + timedelta(days=30)).isoformat()
                updated = await db.update_subscription(
                    business_id,
                    {
                        "ai_queries_used": 0,
                        "current_period_start": new_start,
                        "current_period_end": new_end,
                    },
                )
                if updated:
                    logger.info("Reset monthly AI quota for business %s (new cycle until %s)", business_id, new_end)
                    return updated
        except ValueError:
            pass
    else:
        # Initialize billing cycle dates if missing
        new_start = sub.get("current_period_start") or now.isoformat()
        new_end = (now + timedelta(days=30)).isoformat()
        updated = await db.update_subscription(
            business_id,
            {"current_period_start": new_start, "current_period_end": new_end},
        )
        if updated:
            return updated

    return sub


async def check_ai_quota(db: Any, business_id: str) -> dict[str, Any]:
    """Atomically verify remaining AI query allowance before invoking any LLM."""
    async with _get_lock(business_id):
        sub = await ensure_subscription_and_reset_if_needed(db, business_id)
        allowance = int(sub.get("ai_query_allowance", 500))
        used = int(sub.get("ai_queries_used", 0))
        if used >= allowance:
            raise HTTPException(status_code=429, detail=QUOTA_EXCEEDED_MESSAGE)
        return sub


async def record_billable_ai_usage(
    db: Any,
    *,
    business_id: str,
    user_id: str | None,
    module: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    endpoint: str = "/api/v1/agent/chat",
    request_id: str | None = None,
) -> dict[str, Any]:
    """Record a billable AI execution with idempotency and atomic counter update."""
    async with _get_lock(business_id):
        if request_id:
            cache_key = f"{business_id}:{request_id}"
            if cache_key in _recorded_request_ids:
                sub = await ensure_subscription_and_reset_if_needed(db, business_id)
                allowance = int(sub.get("ai_query_allowance", 500))
                used = int(sub.get("ai_queries_used", 0))
                return {"duplicate": True, "ai_queries_used": used, "ai_queries_remaining": max(0, allowance - used)}
            _recorded_request_ids[cache_key] = datetime.now(UTC).timestamp()
            if len(_recorded_request_ids) > 2000:
                oldest = sorted(_recorded_request_ids.items(), key=lambda kv: kv[1])[:500]
                for k, _ in oldest:
                    _recorded_request_ids.pop(k, None)

        total_tokens = int(prompt_tokens) + int(completion_tokens)
        est_cost = round((prompt_tokens * 0.0000015) + (completion_tokens * 0.000006), 6)
        await db.record_ai_usage({
            "business_id": business_id,
            "user_id": user_id,
            "module": module,
            "agent_type": module,
            "model": model,
            "prompt_tokens": int(prompt_tokens),
            "completion_tokens": int(completion_tokens),
            "total_tokens": total_tokens,
            "cost": est_cost,
            "endpoint": endpoint,
            "success": True,
        })
        sub = await db.get_subscription(business_id)
        allowance = int(sub.get("ai_query_allowance", 500)) if sub else 500
        used = int(sub.get("ai_queries_used", 0)) if sub else 1
        return {
            "duplicate": False,
            "ai_queries_used": used,
            "ai_queries_remaining": max(0, allowance - used),
        }
