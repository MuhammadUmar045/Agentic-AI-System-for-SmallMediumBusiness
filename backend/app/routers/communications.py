import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ..config import Settings, get_settings
from ..database import get_database
from ..security import require_role
from ..services.mailer import record_email_send_log, send_business_email

logger = logging.getLogger("vantage.communications")

router = APIRouter(prefix="/api/communications", tags=["Communication"])


async def _biz_id(token_payload: dict[str, Any]) -> str:
    biz_id = token_payload.get("business_id") or token_payload.get("sub")
    if not biz_id:
        raise HTTPException(status_code=401, detail="Authentication invalid: missing business_id")
    return str(biz_id)


class CommunicationCreate(BaseModel):
    recipient_name: str = Field(min_length=1, max_length=200)
    recipient_email: str | None = Field(default=None, max_length=200)
    recipient_phone: str | None = Field(default=None, max_length=50)
    channel: str = Field(default="email")
    subject: str | None = Field(default="", max_length=300)
    message: str = Field(min_length=1, max_length=5000)
    draft_type: str = Field(default="Follow-up", max_length=100)
    status: str = Field(default="draft")
    po_id: str | None = None
    po_reference: str | None = None


class CommunicationUpdate(BaseModel):
    recipient_name: str | None = None
    recipient_email: str | None = None
    recipient_phone: str | None = None
    subject: str | None = None
    message: str | None = None
    status: str | None = None


@router.get("")
async def list_communications(
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "hr_officer", "staff"])),
    db=Depends(get_database),
) -> list[dict[str, Any]]:
    business_id = await _biz_id(token_payload)
    return await db.get_communications(business_id)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_communication_endpoint(
    payload: CommunicationCreate,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "staff"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    allowed_statuses = {"draft", "pending_approval"}
    init_status = payload.status if payload.status in allowed_statuses else "draft"
    return await db.create_communication({
        "business_id": business_id,
        "recipient_name": payload.recipient_name.strip(),
        "recipient_email": (payload.recipient_email or "").strip(),
        "recipient_phone": (payload.recipient_phone or "").strip(),
        "channel": payload.channel,
        "direction": "outbound",
        "subject": (payload.subject or "").strip(),
        "message": payload.message.strip(),
        "draft_type": payload.draft_type,
        "status": init_status,
        "po_id": payload.po_id,
        "po_reference": payload.po_reference,
    })


@router.patch("/{comm_id}")
async def update_communication_endpoint(
    comm_id: str,
    payload: CommunicationUpdate,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "staff"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    if "status" in updates and updates["status"] not in ("draft", "pending_approval"):
        raise HTTPException(status_code=400, detail="Status can only be updated to 'draft' or 'pending_approval'; use /send to deliver.")
    updated = await db.update_communication(comm_id, business_id, updates)
    if not updated:
        raise HTTPException(status_code=404, detail="Communication record not found.")
    return updated


@router.post("/{comm_id}/approve")
async def approve_communication_endpoint(
    comm_id: str,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    updated = await db.update_communication(
        comm_id,
        business_id,
        {"status": "draft", "approved_by": token_payload.get("sub")},
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Communication record not found.")
    return updated


@router.post("/{comm_id}/send")
async def send_communication_endpoint(
    comm_id: str,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "staff"])),
    db=Depends(get_database),
    config: Settings = Depends(get_settings),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    comms = await db.get_communications(business_id)
    target = next((c for c in comms if str(c["id"]) == str(comm_id)), None)
    if not target:
        raise HTTPException(status_code=404, detail="Communication record not found.")
    if target.get("status") == "sent":
        return target

    channel = (target.get("channel") or "email").lower()
    if channel == "email":
        subj = target.get("subject") or f"Message from Vantage ({target.get('draft_type', 'Update')})"
        result = await send_business_email(
            db,
            config,
            business_id,
            target.get("recipient_email"),
            subj,
            target.get("message") or "",
        )
        now_iso = datetime.now(UTC).isoformat()
        updated = await db.update_communication(
            comm_id,
            business_id,
            {
                "status": result["status"],
                "error_message": result.get("error"),
                "sent_at": now_iso if result["sent"] else None,
            },
        )
        await record_email_send_log(
            db,
            business_id,
            recipient=str(target.get("recipient_email") or ""),
            subject=subj,
            trigger="manual_send",
            status=result["status"],
            provider=result.get("provider", "gmail"),
            error=result.get("error"),
            po_id=str(target.get("po_id") or ""),
        )
        if result["sent"] and target.get("po_id"):
            await db.update_purchase_order(str(target["po_id"]), business_id, {"status": "sent"})
        if not result["sent"]:
            raise HTTPException(status_code=502, detail=result.get("error") or "Email delivery failed.")
        return updated or target

    # Non-email channels (e.g. WhatsApp/SMS) require configured WhatsApp credentials
    if not config.whatsapp_configured:
        err = "WhatsApp Cloud API is not configured. Configure WhatsApp in Connections or switch channel to Email."
        await db.update_communication(comm_id, business_id, {"status": "failed", "error_message": err})
        raise HTTPException(status_code=502, detail=err)

    now_iso = datetime.now(UTC).isoformat()
    updated = await db.update_communication(
        comm_id,
        business_id,
        {"status": "sent", "error_message": None, "sent_at": now_iso},
    )
    return updated or target


@router.delete("/{comm_id}")
async def delete_communication_endpoint(
    comm_id: str,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "staff"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    deleted = await db.delete_communication(comm_id, business_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Communication record not found.")
    return {"ok": True, "deleted_id": comm_id}
