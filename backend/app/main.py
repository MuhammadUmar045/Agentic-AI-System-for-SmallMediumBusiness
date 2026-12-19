from datetime import UTC, datetime, timedelta
from uuid import uuid4
import json
import logging
import re
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import httpx
from openai import AsyncOpenAI, AuthenticationError, BadRequestError, RateLimitError

from .config import Settings, get_settings
from .csv_agent import map_and_normalize_csv
from .database import get_database, lifespan
from .routers.account import router as account_router
from .routers.admin import router as admin_router
from .routers.communications import router as communications_router
from .routers.finance import router as finance_router
from .routers.hr import router as hr_router
from .routers.inventory import execute_supplier_reorder_workflow, router as inventory_router
from .routers.pos import router as pos_router
from .routers.reports import router as reports_router
from .routers.whatsapp import router as whatsapp_router
from .services.quota import check_ai_quota, record_billable_ai_usage
from .schemas import (
    AddTeamMemberRequest,
    AuthResponse,
    ChatRequest,
    ChatResponse,
    KnowledgeIngestRequest,
    KnowledgeSearchRequest,
    LoginRequest,
    RegisterRequest,
    TeamMemberResponse,
    UserResponse,
    WorkspaceState,
    WorkspaceStateUpdate,
)
from .security import (
    create_access_token,
    get_current_user_id,
    hash_password,
    verify_password,
)

logger = logging.getLogger("vantage")
app = FastAPI(
    title="AI COO — Automated SMEO Platform API",
    version="2.0.0",
    lifespan=lifespan,
)
settings = get_settings()

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_origin_regex=r"https://.*\.vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(httpx.TimeoutException)
@app.exception_handler(httpx.ConnectError)
async def database_unreachable_handler(request: Request, exc: Exception) -> JSONResponse:
    # Upstream database (Supabase) timed out or refused the connection. Return a
    # handled 503 so CORS headers are kept and the client sees a readable message
    # instead of an opaque 500 that browsers report as a CORS failure.
    logger.warning("Database unreachable on %s %s: %r", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "The database is temporarily unreachable. Please try again in a moment."},
    )

# Include Subsystem Routers
app.include_router(hr_router)
app.include_router(finance_router)
app.include_router(account_router)
app.include_router(pos_router)
app.include_router(whatsapp_router)
app.include_router(inventory_router)
app.include_router(communications_router)
app.include_router(reports_router)
app.include_router(admin_router)


def public_user(document: dict, business_name: str | None = None) -> UserResponse:
    biz_id = str(document.get("business_id") or document.get("business") or document["id"])
    return UserResponse(
        id=str(document["id"]),
        business_id=biz_id,
        # A tenant UUID is an identifier, not a display name. Older user rows
        # may not contain the business label, so let callers resolve it from
        # the businesses table and keep the UI fallback human-readable.
        business=(document.get("business") if document.get("business") != biz_id else None)
        or business_name
        or "Your business",
        owner=document.get("full_name") or document.get("owner", ""),
        email=document["email"],
        phone_number=document.get("phone_number"),
        role=document.get("role", "owner"),
        status=document.get("status", "active"),
        plan=document.get("plan", "standard"),
        owner_id=document.get("owner_id"),
        email_verified=True,
    )


async def get_current_user(
    user_id: str = Depends(get_current_user_id),
    db=Depends(get_database),
) -> dict:
    user = await db.get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User no longer exists")
    if user.get("status") == "locked":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is locked due to failed attempts.")
    if user.get("status") == "suspended":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is suspended. Contact business owner.")
    return user


@app.get("/api/v1/health")
@app.get("/api/health")
async def health(config: Settings = Depends(get_settings)) -> dict[str, Any]:
    return {
        "status": "ok",
        "platform": "AI COO (SMEO)",
        "database": "supabase" if config.supabase_configured else "local-sqlite",
        "vector_store": "pgvector (1536-dim)",
        "version": "2.0.0",
    }


# ==================== AUTHENTICATION (FR-P.1, FR-P.2) ====================

@app.post("/api/v1/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
@app.post("/api/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, db=Depends(get_database)) -> AuthResponse:
    email = str(payload.email).lower()
    if await db.get_user_by_email(email):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An account with this email already exists.")

    now = datetime.now(UTC)
    user_id = str(uuid4())
    biz_id = str(uuid4())

    document = {
        "id": user_id,
        "business_id": biz_id,
        "business": payload.business.strip(),
        "owner": payload.owner.strip(),
        "full_name": payload.owner.strip(),
        "email": email,
        "phone_number": payload.phone_number,
        "password_hash": hash_password(payload.password),
        "role": payload.role,
        "status": "active",
        "failed_login_count": 0,
        "plan": "standard",
        "owner_id": None,
        "created_at": now.isoformat(),
    }
    # The users table references businesses(id) in Supabase. Create the tenant
    # row first so registration works against the production schema as well as SQLite.
    await db.create_business({"id": biz_id, "name": payload.business.strip()})
    created = await db.create_user(document, auth_password=payload.password)
    token = create_access_token(
        str(created["id"]),
        settings,
        business_id=biz_id,
        role=created.get("role", "owner"),
    )
    return AuthResponse(access_token=token, user=public_user(created, payload.business.strip()))


@app.post("/api/v1/auth/login", response_model=AuthResponse)
@app.post("/api/auth/login", response_model=AuthResponse)
async def login(payload: LoginRequest, db=Depends(get_database)) -> AuthResponse:
    email = str(payload.email).lower()
    user = await db.get_user_by_email(email)

    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Email or password is incorrect")

    # Lockout / suspension checks
    if user.get("status") == "locked":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is locked after 5 failed login attempts. Contact your store owner to unlock.",
        )
    if user.get("status") == "suspended":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your account has been suspended. Contact your administrator.",
        )

    if not verify_password(payload.password, user["password_hash"]):
        failed_count = int(user.get("failed_login_count", 0)) + 1
        updates: dict[str, Any] = {"failed_login_count": failed_count}
        if failed_count >= 5:
            updates["status"] = "locked"
        await db.update_user(str(user["id"]), updates)

        if failed_count >= 5:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account has been locked due to 5 consecutive failed login attempts.",
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Email or password is incorrect. (Attempt {failed_count} of 5 before lockout)",
        )

    # Reset failed attempts on success
    if user.get("failed_login_count", 0) > 0:
        await db.update_user(str(user["id"]), {"failed_login_count": 0})

    biz_id = str(user.get("business_id") or user.get("business") or user["id"])
    if user.get("role") != "admin":
        biz_rec = await db.get_business(biz_id)
        if biz_rec and (biz_rec.get("status") or "").lower() == "suspended":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This business workspace has been suspended by the Platform Admin.",
            )
    token = create_access_token(
        str(user["id"]),
        settings,
        business_id=biz_id,
        role=user.get("role", "staff"),
    )
    biz = await db.get_business(biz_id)
    return AuthResponse(access_token=token, user=public_user(user, (biz or {}).get("name")))


@app.get("/api/v1/auth/me", response_model=UserResponse)
@app.get("/api/auth/me", response_model=UserResponse)
async def me(
    current_user: dict = Depends(get_current_user),
    db=Depends(get_database),
) -> UserResponse:
    business_id = str(current_user.get("business_id") or current_user.get("owner_id") or current_user["id"])
    biz = await db.get_business(business_id)
    return public_user(current_user, (biz or {}).get("name"))


# ==================== TEAM & ROLES (COMPATIBILITY) ====================

@app.get("/api/v1/team/users", response_model=list[TeamMemberResponse])
async def list_team_members(
    current_user: dict = Depends(get_current_user),
    db=Depends(get_database),
) -> list[TeamMemberResponse]:
    if current_user.get("role") not in ("owner", "manager", "admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only business owners and managers can view team members")

    biz_id = str(current_user.get("business_id") or current_user.get("owner_id") or current_user["id"])
    members = await db.get_team_members(biz_id)
    return [
        TeamMemberResponse(
            id=str(m["id"]),
            business_id=biz_id,
            business=m.get("business", current_user.get("business", "")),
            owner=m.get("full_name") or m.get("owner", ""),
            email=m["email"],
            phone_number=m.get("phone_number"),
            role=m.get("role", "staff"),
            status=m.get("status", "active"),
            plan=m.get("plan", "standard"),
            created_at=str(m.get("created_at", "")),
        )
        for m in members
    ]


@app.post("/api/v1/team/users", response_model=TeamMemberResponse, status_code=status.HTTP_201_CREATED)
async def add_team_member(
    payload: AddTeamMemberRequest,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_database),
) -> TeamMemberResponse:
    if current_user.get("role") not in ("owner", "admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only business owners can add staff members")

    biz_id = str(current_user.get("business_id") or current_user["id"])
    now = datetime.now(UTC)
    member_id = str(uuid4())
    document = {
        "id": member_id,
        "business_id": biz_id,
        "business": current_user.get("business", ""),
        "full_name": payload.name.strip(),
        "owner": payload.name.strip(),
        "email": str(payload.email).lower(),
        "phone_number": payload.phone_number,
        "password_hash": hash_password(payload.password),
        "role": payload.role,
        "status": "active",
        "plan": current_user.get("plan", "standard"),
        "owner_id": current_user["id"],
        "created_at": now.isoformat(),
    }
    created = await db.create_user(document, auth_password=payload.password)
    return TeamMemberResponse(
        id=str(created["id"]),
        business_id=biz_id,
        business=created.get("business"),
        owner=created.get("full_name") or created.get("owner"),
        email=created["email"],
        phone_number=created.get("phone_number"),
        role=created["role"],
        status="active",
        plan=created.get("plan", "standard"),
        created_at=str(created.get("created_at", "")),
    )


@app.delete("/api/v1/team/users/{member_id}")
async def remove_team_member(
    member_id: str,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_database),
) -> dict[str, Any]:
    if current_user.get("role") not in ("owner", "admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only business owners can remove staff members")

    biz_id = str(current_user.get("business_id") or current_user["id"])
    target = await db.get_user_by_id(member_id)
    if not target:
        raise HTTPException(status_code=404, detail="Team member not found")

    # Demote/suspend or soft remove
    await db.update_user(member_id, {"status": "suspended"})
    return {"ok": True, "message": "Staff member account deactivated successfully"}


# ==================== WORKSPACE (SHARED STATE) ====================

@app.get("/api/v1/workspace", response_model=WorkspaceState)
@app.get("/api/workspace", response_model=WorkspaceState)
async def get_workspace(
    current_user: dict = Depends(get_current_user),
    db=Depends(get_database),
) -> WorkspaceState:
    business_id = str(current_user.get("business_id") or current_user.get("owner_id") or current_user["id"])
    workspace = await db.get_workspace(business_id)
    return WorkspaceState(
        state=workspace["state"] if workspace else {},
        updated_at=workspace.get("updated_at") if workspace else None,
    )


@app.put("/api/v1/workspace", response_model=WorkspaceState)
@app.put("/api/workspace", response_model=WorkspaceState)
async def save_workspace(
    payload: WorkspaceStateUpdate,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_database),
) -> WorkspaceState:
    business_id = str(current_user.get("business_id") or current_user.get("owner_id") or current_user["id"])
    saved = await db.save_workspace(business_id, payload.state)
    return WorkspaceState(state=payload.state, updated_at=saved.get("updated_at"))


# ==================== AI PLANNER AGENT (FR-1.1 - 1.3) ====================

ROLE_DIRECTIVES: dict[str, str] = {
    "planner": (
        "You are **Vantage Planner**, the AI COO for this specific business. "
        "You coordinate across Finance, Inventory, Communication, HR, and Analytics using ONLY the business's live data and knowledge base."
    ),
    "finance": (
        "You are the **Finance Intelligence Agent** for this specific business. "
        "Answer ONLY finance-related questions (profit & loss, cash runway, revenue, expenses, budgets, pending recommendations, customer debits/Khata, receivables, ledger). "
        "Strictly decline non-finance questions (such as inventory/stock, HR, or general external topics) and direct the user to the appropriate Vantage agent."
    ),
    "inventory": (
        "You are the **Inventory Optimization Agent** for this specific business. "
        "Answer ONLY inventory-related questions (stock levels, reorder thresholds, low-stock alerts, suppliers, SKUs, purchase orders, restocking). "
        "Strictly decline non-inventory questions (such as finance/runway, HR, or general external topics) and direct the user to the appropriate Vantage agent."
    ),
    "communication": (
        "You are the **Communication Agent** for this specific business. "
        "Answer ONLY customer communication questions (drafting/sending WhatsApp or email messages, promos, follow-ups, customer outreach). "
        "Strictly decline unrelated questions."
    ),
    "hr": (
        "You are the **HR & People Agent** for this specific business. "
        "Answer ONLY HR-related questions (employees, attendance, leave, payroll, HR policies). "
        "Strictly decline unrelated questions."
    ),
    "analytics": (
        "You are the **Analytics Agent** for this specific business. "
        "Answer ONLY reporting, KPI, trend, and cross-department performance questions for this business. "
        "Strictly decline unrelated questions."
    ),
}


def build_agent_instructions(
    workspace_state: dict | None,
    rag_context: str = "",
    agent_role: str = "planner",
    live_db_context: dict[str, Any] | None = None,
) -> str:
    try:
        snapshot = json.dumps(workspace_state or {}, default=str)[:8000]
    except (TypeError, ValueError):
        snapshot = "{}"

    try:
        db_snapshot = json.dumps(live_db_context or {}, default=str)[:8000]
    except (TypeError, ValueError):
        db_snapshot = "{}"

    role_key = (agent_role or "planner").strip().lower()
    role_intro = ROLE_DIRECTIVES.get(role_key, ROLE_DIRECTIVES["planner"])

    rag_block = ""
    if rag_context:
        rag_block = f"\nRelevant Business Knowledge Base:\n{rag_context}\n"

    return (
        f"{role_intro}\n\n"
        "STRICT BUSINESS-CONTEXT & SCOPE RULES:\n"
        "1. Answer ONLY using the Live Database Snapshot, Dashboard Snapshot, Relevant Business Knowledge Base, and Vantage SME business operations.\n"
        "2. Always prefer Live Database Snapshot numbers (ledger revenue, expenses, net profit, inventory, purchase orders, communications) as the single source of truth.\n"
        "3. If the user asks an external, general-knowledge, coding/programming (e.g. 'what is python'), trivia, or off-topic question unrelated to operating this business, "
        "politely decline in 1-2 sentences, state your role for this business, and offer relevant business actions you can help with instead. NEVER write general code tutorials or answer non-business trivia.\n"
        "4. Never fabricate numbers, products, customers, employees, or financial figures not present in the Live Database or Dashboard Snapshot. If no revenue exists, state 0 rather than inventing figures.\n"
        "5. Never claim a supplier email or external order was sent unless confirmed; when creating a reorder, explain that a Purchase Order and Communication draft were created for review/sending.\n"
        "6. Keep answers concise and practical (all currency in PKR / Rs.).\n\n"
        f"{rag_block}\n"
        "ACTION RULES:\n"
        "When the user explicitly asks to perform an operational task (approve, reject, reorder, add, update, delete, send, draft), "
        "you MUST include an action block at the very end of your response in this exact format:\n"
        '<!-- ACTIONS: [{"type": "ACTION_TYPE", ...fields}] -->\n\n'
        "Valid action formats:\n"
        '  {"type": "APPROVE_REC", "id": <number_or_string>}\n'
        '  {"type": "REJECT_REC", "id": <number_or_string>}\n'
        '  {"type": "PLACE_REORDER", "id": <number_or_string>, "name": "<product name>", "quantity": <number>}\n'
        '  {"type": "SEND_SUPPLIER_REORDER", "id": <number_or_string>, "name": "<product name>", "quantity": <number>, "supplierName": "<string>", "supplierEmail": "<string>", "channel": "email"}\n'
        '  {"type": "SEND_DRAFT", "id": <number_or_string>}\n'
        '  {"type": "ADD_INVENTORY_ITEM", "name": "<string>", "sku": "<optional string>", "category": "<string>", "stock": <number>, "price": <number>, "threshold": <number>, "supplierName": "<string>", "description": "<optional string>"}\n'
        '  {"type": "UPDATE_INVENTORY_STOCK", "id": <number_or_string>, "name": "<optional string>", "stock": <number>}\n'
        '  {"type": "DELETE_INVENTORY_ITEM", "id": <number_or_string>}\n'
        '  {"type": "ADD_DRAFT", "customer": "<string>", "draftType": "<string>", "text": "<string>"}\n'
        '  {"type": "DELETE_DRAFT", "id": <number_or_string>}\n\n'
        "Human-in-the-Loop Rule: Never claim an external payment, bank transfer, or unconfirmed email was executed.\n"
        f"Live Database Snapshot (Single Source of Truth):\n{db_snapshot}\n\n"
        f"Dashboard Workspace Snapshot:\n{snapshot}"
    )


def choose_agents(text: str) -> list[str]:
    lower = text.lower()
    agents = []
    if any(word in lower for word in ("profit", "revenue", "expense", "budget", "cash", "finance", "financial", "debit", "khata", "receivable", "runway", "ledger", "invoice", "tax", "recommendation", "approve", "reject", "payment", "margin", "sales")):
        agents.append("finance")
    if any(word in lower for word in ("stock", "inventory", "reorder", "supply", "warehouse", "supplier", "restock", "product", "item", "sku", "threshold", "vendor")):
        agents.append("inventory")
    if any(word in lower for word in ("customer", "message", "email", "follow", "promo", "draft", "whatsapp", "reminder", "outreach")):
        agents.append("communication")
    if any(word in lower for word in ("employee", "salary", "payroll", "attendance", "leave", "hr", "staff", "team")):
        agents.append("hr")
    if any(word in lower for word in ("report", "analytics", "performance", "kpi", "summary", "forecast", "trend", "overview")):
        agents.append("analytics")
    return agents


def parse_actions(text: str) -> tuple[str, list[dict]]:
    pattern = r'<!--\s*ACTIONS:\s*(\[.*?\])\s*-->'
    match = re.search(pattern, text, re.DOTALL)
    if not match:
        return text.strip(), []
    try:
        actions = json.loads(match.group(1))
        clean_message = text[:match.start()].strip()
        valid_types = {
            "APPROVE_REC", "REJECT_REC", "PLACE_REORDER", "SEND_DRAFT",
            "ADD_INVENTORY_ITEM", "UPDATE_INVENTORY_STOCK", "DELETE_INVENTORY_ITEM",
            "ADD_DRAFT", "DELETE_DRAFT", "SEND_SUPPLIER_REORDER",
            "SEND_CUSTOMER_DEBIT_REMINDER", "RECORD_CUSTOMER_PAYMENT",
        }
        validated = []
        for a in actions:
            if not isinstance(a, dict) or a.get("type") not in valid_types:
                continue
            cleaned = {"type": a["type"]}
            for f in ("id", "name", "sku", "category", "stock", "price", "threshold", "supplierName", "supplierEmail", "description", "quantity", "channel", "customer", "draftType", "text"):
                if f in a:
                    cleaned[f] = a[f]
            validated.append(cleaned)
        return clean_message, validated
    except Exception as exc:
        logger.warning("Failed to parse actions: %s", exc)
        return text.strip(), []


_openai_client: AsyncOpenAI | None = None


def _get_openai_client(config: Settings) -> AsyncOpenAI:
    global _openai_client
    if _openai_client is None:
        _openai_client = AsyncOpenAI(api_key=config.openai_api_key)
    return _openai_client


@app.post("/api/v1/agent/chat", response_model=ChatResponse)
@app.post("/api/agent/chat", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_database),
    config: Settings = Depends(get_settings),
) -> ChatResponse:
    # Cashier cannot access general AI Planner chat
    if current_user.get("role") == "cashier":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cashiers only have access to Point of Sale (POS) counter.",
        )

    business_id = str(current_user.get("business_id") or current_user.get("owner_id") or current_user["id"])

    # Enforce AI usage meter limit atomically before invoking LLM
    sub = await check_ai_quota(db, business_id)

    if not config.openai_api_key:
        raise HTTPException(status_code=503, detail="AI service is not configured. Add OPENAI_API_KEY to backend/.env.")

    conversation_id = payload.conversation_id or str(uuid4())
    user_id = str(current_user["id"])
    conv = await db.get_conversation(conversation_id, user_id)
    history = conv.get("messages", [])[-12:] if conv else []

    input_messages = [{"role": item["role"], "content": item["content"]} for item in history]
    input_messages.append({"role": "user", "content": payload.message})

    # Build real-time Live Database Context (Single Source of Truth)
    now_utc = datetime.now(UTC)
    today_iso = now_utc.date().isoformat()
    week_cutoff = (now_utc.date() - timedelta(days=7)).isoformat()
    month_cutoff = (now_utc.date() - timedelta(days=30)).isoformat()

    import asyncio
    ledger, db_inventory, db_pos, db_pos_orders, db_comms, db_recs = await asyncio.gather(
        db.get_ledger_entries(business_id, limit=300),
        db.get_inventory_items(business_id),
        db.get_pos_sales(business_id, limit=50),
        db.get_purchase_orders(business_id),
        db.get_communications(business_id),
        db.get_financial_recommendations(business_id),
    )
    active_ledger = [r for r in ledger if not r.get("is_voided")]
    total_rev = sum(float(r.get("amount") or 0.0) for r in active_ledger if r.get("entry_type") in ("revenue", "income"))
    total_exp = sum(float(r.get("amount") or 0.0) for r in active_ledger if r.get("entry_type") == "expense")
    monthly_exp = sum(float(r.get("amount") or 0.0) for r in active_ledger if r.get("entry_type") == "expense" and str(r.get("entry_date") or "")[:10] >= month_cutoff)
    weekly_exp = sum(float(r.get("amount") or 0.0) for r in active_ledger if r.get("entry_type") == "expense" and str(r.get("entry_date") or "")[:10] >= week_cutoff)
    net_profit = total_rev - total_exp
    cash_runway = round(max(0.0, net_profit) / monthly_exp, 1) if monthly_exp > 0 and net_profit > 0 else 0.0

    live_db_context = {
        "as_of_date": today_iso,
        "currency": "PKR",
        "finance_summary": {
            "total_revenue": round(total_rev, 2),
            "total_expenses": round(total_exp, 2),
            "monthly_expenses_30d": round(monthly_exp, 2),
            "weekly_expenses_7d": round(weekly_exp, 2),
            "net_profit": round(net_profit, 2),
            "cash_runway_months": cash_runway,
            "ledger_entry_count": len(active_ledger),
            "recent_ledger_entries": [
                {
                    "date": r.get("entry_date"),
                    "type": r.get("entry_type"),
                    "category": r.get("category"),
                    "amount": r.get("amount"),
                    "description": r.get("description"),
                    "contact": r.get("contact_name"),
                }
                for r in active_ledger[:15]
            ],
        },
        "inventory_items": db_inventory[:40],
        "recent_pos_sales": db_pos[:15],
        "purchase_orders": db_pos_orders[:15],
        "communications_summary": {
            "total": len(db_comms),
            "draft": sum(1 for c in db_comms if c.get("status") == "draft"),
            "pending_approval": sum(1 for c in db_comms if c.get("status") == "pending_approval"),
            "sent": sum(1 for c in db_comms if c.get("status") == "sent"),
            "failed": sum(1 for c in db_comms if c.get("status") == "failed"),
        },
        "financial_recommendations": db_recs[:10],
    }

    # Retrieve RAG context via pgvector
    rag_context = ""
    client = _get_openai_client(config)
    try:
        embed_resp = await client.embeddings.create(
            model="text-embedding-3-small",
            input=payload.message,
        )
        query_vector = embed_resp.data[0].embedding
        matches = await db.search_knowledge(query_vector, business_id=business_id, count=4)
        if matches:
            rag_context = "\n---\n".join([
                f"[{m.get('category', 'general').upper()}] {m.get('title')}: {m.get('content')}"
                for m in matches
            ])
    except Exception as exc:
        logger.debug("RAG semantic retrieval skipped: %s", exc)

    effective_role = (payload.agent_role or "planner").strip().lower()
    if effective_role not in ROLE_DIRECTIVES:
        effective_role = "planner"

    system_prompt_content = build_agent_instructions(
        payload.workspace_state,
        rag_context=rag_context,
        agent_role=effective_role,
        live_db_context=live_db_context,
    )
    chat_messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt_content},
        *input_messages,
    ]

    try:
        raw_parts: list[str] = []
        prompt_tokens = 0
        completion_tokens = 0
        max_continuations = 3

        for attempt in range(max_continuations + 1):
            response = await client.chat.completions.create(
                model=config.openai_model,
                messages=chat_messages,
                max_completion_tokens=4096,
                temperature=0.3,
            )
            choice = response.choices[0]
            chunk_text = (choice.message.content or "").strip()
            if chunk_text:
                # Avoid repeating overlapping tail/head on continuation
                if raw_parts and len(chunk_text) > 20:
                    prev_tail = raw_parts[-1][-120:]
                    overlap_idx = prev_tail.find(chunk_text[:40])
                    if overlap_idx != -1:
                        overlap_len = len(prev_tail) - overlap_idx
                        if chunk_text.startswith(prev_tail[overlap_idx:]):
                            chunk_text = chunk_text[overlap_len:].lstrip()
                raw_parts.append(chunk_text)

            if response.usage:
                prompt_tokens += int(response.usage.prompt_tokens or 0)
                completion_tokens += int(response.usage.completion_tokens or 0)

            finish_reason = getattr(choice, "finish_reason", None)
            if finish_reason != "length" or not chunk_text:
                break

            chat_messages.append({"role": "assistant", "content": chunk_text})
            chat_messages.append({
                "role": "user",
                "content": "Continue your previous response from the exact point where it stopped. Do not repeat any text already written.",
            })

        raw_answer = "\n".join(raw_parts).strip()
        if completion_tokens == 0:
            completion_tokens = 120
    except AuthenticationError as error:
        raise HTTPException(status_code=503, detail="OpenAI API key on the server is invalid or expired.") from error
    except RateLimitError as error:
        raise HTTPException(status_code=429, detail="AI rate limit reached. Please try again shortly.") from error
    except BadRequestError as error:
        raise HTTPException(status_code=400, detail=f"AI request error: {error.message}") from error
    except Exception as error:
        logger.exception("Unexpected AI error")
        raise HTTPException(status_code=502, detail="The AI service could not complete this request.") from error

    # Record billable AI query usage atomically
    req_id = request.headers.get("X-Idempotency-Key")
    usage_res = await record_billable_ai_usage(
        db,
        business_id=business_id,
        user_id=user_id,
        module=effective_role,
        model=config.openai_model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        endpoint="/api/v1/agent/chat",
        request_id=req_id,
    )

    clean_message, actions = parse_actions(raw_answer)

    # Managers cannot perform owner-only finance actions
    if current_user.get("role") != "owner":
        actions = [a for a in actions if a.get("type") not in ("APPROVE_REC", "REJECT_REC")]

    # Execute persisted database actions for Inventory & Supplier Reorder & Communications
    executed_notes: list[str] = []
    for act in actions:
        atype = act.get("type")
        if atype == "ADD_INVENTORY_ITEM":
            item_name = str(act.get("name") or "").strip()
            if item_name:
                existing_match = next((i for i in db_inventory if i.get("name", "").strip().lower() == item_name.lower()), None)
                if existing_match:
                    executed_notes.append(f"Product '{item_name}' already exists in inventory (SKU: {existing_match.get('sku')}).")
                else:
                    created_item = await db.create_inventory_item({
                        "business_id": business_id,
                        "name": item_name,
                        "sku": act.get("sku") or f"SKU-{uuid4().hex[:6].upper()}",
                        "category": act.get("category") or "General",
                        "stock": max(0, int(act.get("stock") or 0)),
                        "price": max(0.0, float(act.get("price") or 0.0)),
                        "threshold": max(1, int(act.get("threshold") or 20)),
                        "supplierName": act.get("supplierName") or "Local Supplier",
                        "supplierEmail": act.get("supplierEmail") or "",
                        "description": act.get("description") or "",
                    })
                    act["item"] = created_item
                    db_inventory.append(created_item)
                    executed_notes.append(f"Saved '{created_item['name']}' (SKU: {created_item['sku']}, Stock: {created_item['stock']}, Price: Rs. {created_item['price']:,.0f}, Threshold: {created_item['threshold']}) to database.")

        elif atype == "UPDATE_INVENTORY_STOCK":
            target = next(
                (i for i in db_inventory if str(i["id"]) == str(act.get("id")) or (act.get("name") and act["name"].lower() in i.get("name", "").lower())),
                None,
            )
            if target and act.get("stock") is not None:
                await db.update_inventory_item(str(target["id"]), business_id, {"stock": max(0, int(act["stock"]))})
                executed_notes.append(f"Updated stock for '{target['name']}' to {int(act['stock'])} units.")

        elif atype == "DELETE_INVENTORY_ITEM":
            if act.get("id"):
                await db.delete_inventory_item(str(act["id"]), business_id)

        elif atype in ("PLACE_REORDER", "SEND_SUPPLIER_REORDER"):
            target = next(
                (
                    i for i in (db_inventory + (payload.workspace_state or {}).get("inventory", []))
                    if str(i.get("id")) == str(act.get("id")) or (act.get("name") and act["name"].lower() in str(i.get("name", "")).lower())
                ),
                None,
            )
            if not target and act.get("name"):
                target = {
                    "id": None,
                    "name": act["name"],
                    "sku": "N/A",
                    "stock": 0,
                    "threshold": 20,
                    "price": float(act.get("price") or 0.0),
                    "supplierName": act.get("supplierName") or "Local Supplier",
                    "supplierEmail": act.get("supplierEmail") or "",
                }
            if target:
                wf = await execute_supplier_reorder_workflow(
                    db,
                    config,
                    business_id=business_id,
                    user_id=user_id,
                    item=target,
                    quantity=int(act["quantity"]) if act.get("quantity") else None,
                    supplier_name=act.get("supplierName"),
                    supplier_email=act.get("supplierEmail"),
                    channel=act.get("channel") or "email",
                    require_approval=True,
                    send_immediately=False,
                )
                act["po_reference"] = wf["po_reference"]
                act["communication"] = wf["communication"]
                executed_notes.append(
                    f"Created Purchase Order {wf['po_reference']} ({wf['recommended_quantity']} units of {target['name']}) and saved supplier message in Communication (Status: Pending Approval)."
                )

        elif atype == "ADD_DRAFT":
            comm = await db.create_communication({
                "business_id": business_id,
                "recipient_name": act.get("customer") or "Customer",
                "channel": "email",
                "direction": "outbound",
                "subject": f"{act.get('draftType') or 'Follow-up'} — {act.get('customer') or 'Customer'}",
                "message": act.get("text") or "",
                "draft_type": act.get("draftType") or "Follow-up",
                "status": "draft",
            })
            act["communication"] = comm

    if executed_notes:
        clean_message = f"{clean_message}\n\n" + "\n".join(f"• {n}" for n in executed_notes)

    now = datetime.now(UTC)
    now_iso = now.isoformat()
    messages = (
        history
        + [
            {"role": "user", "content": payload.message, "created_at": now_iso},
            {"role": "assistant", "content": clean_message, "created_at": now_iso},
        ]
    )[-24:]

    await db.save_conversation(conversation_id, user_id, messages)
    agents = [effective_role] if effective_role != "planner" else choose_agents(payload.message)

    remaining_queries = usage_res["ai_queries_remaining"]

    return ChatResponse(
        conversation_id=conversation_id,
        message=clean_message,
        agents=agents,
        actions=actions,
        created_at=now,
        ai_queries_remaining=remaining_queries,
    )


# ==================== KNOWLEDGE BASE (PGVECTOR) ====================

@app.post("/api/v1/rag/documents", status_code=status.HTTP_201_CREATED)
async def ingest_knowledge_document(
    payload: KnowledgeIngestRequest,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_database),
    config: Settings = Depends(get_settings),
) -> dict[str, Any]:
    if current_user.get("role") not in ("owner", "manager", "admin"):
        raise HTTPException(status_code=403, detail="Only owners and managers can add knowledge documents")

    client = _get_openai_client(config)
    try:
        embed_resp = await client.embeddings.create(
            model="text-embedding-3-small",
            input=payload.content,
        )
        embedding = embed_resp.data[0].embedding
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to generate embedding: {exc}") from exc

    business_id = str(current_user.get("business_id") or current_user.get("owner_id") or current_user["id"])
    doc = {
        "id": str(uuid4()),
        "business_id": business_id,
        "category": payload.category,
        "title": payload.title,
        "content": payload.content,
        "metadata": payload.metadata,
        "embedding": embedding,
        "created_at": datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    created = await db.insert_knowledge(doc)
    return {
        "ok": True,
        "id": created.get("id"),
        "title": payload.title,
        "category": payload.category,
        "message": "Document embedded and stored in pgvector knowledge base successfully",
    }


@app.post("/api/v1/rag/search")
async def search_knowledge_base(
    payload: KnowledgeSearchRequest,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_database),
    config: Settings = Depends(get_settings),
) -> list[dict[str, Any]]:
    client = _get_openai_client(config)
    try:
        embed_resp = await client.embeddings.create(
            model="text-embedding-3-small",
            input=payload.query,
        )
        query_vector = embed_resp.data[0].embedding
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Embedding error: {exc}") from exc

    business_id = str(current_user.get("business_id") or current_user.get("owner_id") or current_user["id"])
    return await db.search_knowledge(
        query_vector,
        business_id=business_id,
        threshold=payload.threshold,
        count=payload.limit,
        category=payload.category,
    )


@app.post("/api/v1/agent/map-csv")
@app.post("/api/agent/map-csv")
async def map_csv_to_schema(
    payload: dict[str, Any],
    current_user: dict = Depends(get_current_user),
    config: Settings = Depends(get_settings),
) -> dict[str, Any]:
    target_schema = str(payload.get("target_schema", "")).strip().lower()
    csv_text = str(payload.get("csv_text", ""))
    if target_schema not in ("inventory", "ledger", "employees"):
        raise HTTPException(status_code=400, detail="target_schema must be 'inventory', 'ledger', or 'employees'.")
    return await map_and_normalize_csv(target_schema, csv_text, config)
