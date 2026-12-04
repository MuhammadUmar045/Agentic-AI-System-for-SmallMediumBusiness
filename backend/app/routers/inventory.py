import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ..config import Settings, get_settings
from ..database import get_database
from ..security import require_role
from ..services.mailer import send_email_message, validate_recipient_email

logger = logging.getLogger("vantage.inventory")

router = APIRouter(prefix="/api/inventory", tags=["Inventory & Procurement"])


async def _biz_id(token_payload: dict[str, Any]) -> str:
    biz_id = token_payload.get("business_id") or token_payload.get("sub")
    if not biz_id:
        raise HTTPException(status_code=401, detail="Authentication invalid: missing business_id")
    return str(biz_id)


class InventoryItemCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    sku: str | None = Field(default=None, max_length=64)
    category: str = Field(default="General", max_length=100)
    stock: int = Field(ge=0)
    price: float = Field(ge=0.0)
    threshold: int = Field(default=20, ge=1)
    supplierName: str = Field(default="Local Supplier", max_length=200)
    supplierEmail: str | None = Field(default=None, max_length=200)
    supplierPhone: str | None = Field(default=None, max_length=50)
    description: str | None = Field(default=None, max_length=1000)


class InventoryItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    sku: str | None = Field(default=None, max_length=64)
    category: str | None = Field(default=None, max_length=100)
    stock: int | None = Field(default=None, ge=0)
    price: float | None = Field(default=None, ge=0.0)
    threshold: int | None = Field(default=None, ge=1)
    supplierName: str | None = None
    reordered: bool | None = None


class ReorderRequest(BaseModel):
    item_id: str | None = None
    item_name: str | None = None
    quantity: int | None = Field(default=None, gt=0)
    supplier_name: str | None = None
    supplier_email: str | None = None
    supplier_phone: str | None = None
    channel: str = Field(default="email")
    require_approval: bool = Field(default=True)
    send_immediately: bool = Field(default=False)


@router.get("/items")
async def list_inventory_items(
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "hr_officer", "cashier", "staff"])),
    db=Depends(get_database),
) -> list[dict[str, Any]]:
    business_id = await _biz_id(token_payload)
    return await db.get_inventory_items(business_id)


@router.post("/items", status_code=status.HTTP_201_CREATED)
async def create_inventory_item_endpoint(
    payload: InventoryItemCreate,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "staff"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    clean_name = payload.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Product name is required.")

    existing = await db.get_inventory_items(business_id)
    for item in existing:
        if item.get("name", "").strip().lower() == clean_name.lower():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A product named '{clean_name}' already exists in inventory.",
            )
        if payload.sku and item.get("sku", "").strip().lower() == payload.sku.strip().lower():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"SKU '{payload.sku.strip()}' already exists in inventory.",
            )

    created = await db.create_inventory_item({
        "business_id": business_id,
        "name": clean_name,
        "sku": payload.sku.strip() if payload.sku else f"SKU-{uuid.uuid4().hex[:6].upper()}",
        "category": payload.category.strip() or "General",
        "stock": payload.stock,
        "price": payload.price,
        "threshold": payload.threshold,
        "supplierName": payload.supplierName.strip() or "Local Supplier",
        "supplierEmail": (payload.supplierEmail or "").strip(),
        "supplierPhone": (payload.supplierPhone or "").strip(),
        "description": (payload.description or "").strip(),
    })

    await db.record_audit_log(
        business_id=business_id,
        user_id=token_payload.get("sub"),
        action="inventory_item_created",
        entity_type="inventory_item",
        entity_id=str(created["id"]),
        details={"name": clean_name, "stock": payload.stock, "price": payload.price},
    )
    return created


@router.patch("/items/{item_id}")
async def update_inventory_item_endpoint(
    item_id: str,
    payload: InventoryItemUpdate,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "staff"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(status_code=400, detail="No valid fields provided to update.")
    updated = await db.update_inventory_item(item_id, business_id, updates)
    if not updated:
        raise HTTPException(status_code=404, detail="Inventory item not found.")
    return updated


@router.delete("/items/{item_id}")
async def delete_inventory_item_endpoint(
    item_id: str,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    deleted = await db.delete_inventory_item(item_id, business_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Inventory item not found.")
    return {"ok": True, "deleted_id": item_id}


@router.get("/purchase-orders")
async def list_purchase_orders(
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "staff"])),
    db=Depends(get_database),
) -> list[dict[str, Any]]:
    business_id = await _biz_id(token_payload)
    return await db.get_purchase_orders(business_id)


async def execute_supplier_reorder_workflow(
    db: Any,
    settings: Settings,
    *,
    business_id: str,
    user_id: str | None,
    item: dict[str, Any],
    quantity: int | None = None,
    supplier_name: str | None = None,
    supplier_email: str | None = None,
    supplier_phone: str | None = None,
    channel: str = "email",
    require_approval: bool = True,
    send_immediately: bool = False,
) -> dict[str, Any]:
    """Create a real Purchase Order and Supplier Communication record in the DB."""
    biz = await db.get_business(business_id)
    biz_name = (biz or {}).get("name") or "Business Procurement Team"

    stock = int(item.get("stock") or 0)
    threshold = int(item.get("threshold") or 20)
    unit_price = float(item.get("cost_price") or item.get("price") or 0.0)
    rec_qty = int(quantity) if quantity and quantity > 0 else max(threshold * 2 - stock, threshold, 10)

    sup_name = (supplier_name or item.get("supplierName") or "Supplier").strip()
    sup_email = (supplier_email or item.get("supplierEmail") or "").strip()
    sup_phone = (supplier_phone or item.get("supplierPhone") or "").strip()

    # Lookup supplier directory if email missing
    if not sup_email:
        suppliers = await db.get_suppliers(business_id)
        sup_match = next((s for s in suppliers if s.get("name", "").strip().lower() == sup_name.lower()), None)
        if sup_match:
            sup_email = sup_match.get("email") or ""
            sup_phone = sup_phone or sup_match.get("phone") or ""

    po_ref = f"PO-{datetime.now(UTC).strftime('%Y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
    total_amount = round(rec_qty * unit_price, 2)

    po = await db.create_purchase_order({
        "business_id": business_id,
        "supplier_name": sup_name,
        "supplier_email": sup_email,
        "supplier_phone": sup_phone,
        "status": "pending_approval" if require_approval else "approved",
        "total_amount": total_amount,
        "notes": f"{po_ref} | {item.get('name')} ({item.get('sku', 'N/A')}) x {rec_qty} units",
        "requested_by": user_id,
        "product_id": str(item.get("id")) if item.get("id") and len(str(item.get("id"))) > 10 else None,
        "quantity": rec_qty,
        "unit_cost": unit_price,
    })

    sku_label = item.get("sku") or "N/A"
    price_line = f"Estimated Unit Price: Rs. {unit_price:,.0f}\nEstimated Total: Rs. {total_amount:,.0f}\n" if unit_price > 0 else ""
    subject = f"Purchase Order {po_ref} — {item.get('name')}"
    body = (
        f"Dear {sup_name},\n\n"
        f"We would like to place a restock order ({po_ref}) for:\n"
        f"- Product: {item.get('name')} (SKU: {sku_label})\n"
        f"- Requested Quantity: {rec_qty} units\n"
        f"{price_line}"
        f"\nPlease confirm product availability, pricing, and the expected delivery date.\n\n"
        f"Regards,\n{biz_name} Procurement Team"
    )

    comm_status = "pending_approval" if require_approval else "draft"
    delivery_result = None

    if send_immediately and not require_approval and channel == "email":
        delivery_result = await send_email_message(settings, sup_email, subject, body)
        comm_status = delivery_result["status"]

    comm = await db.create_communication({
        "business_id": business_id,
        "recipient_name": sup_name,
        "recipient_email": sup_email,
        "recipient_phone": sup_phone,
        "channel": channel,
        "direction": "outbound",
        "subject": subject,
        "message": body,
        "draft_type": "Purchase Order",
        "status": comm_status,
        "po_id": str(po["id"]),
        "po_reference": po_ref,
        "error_message": delivery_result.get("error") if delivery_result else None,
        "sent_at": datetime.now(UTC).isoformat() if (delivery_result and delivery_result["sent"]) else None,
    })

    # Mark item reordered if it exists in DB
    if item.get("id") and len(str(item["id"])) > 10:
        try:
            await db.update_inventory_item(str(item["id"]), business_id, {"reordered": True})
        except Exception:
            pass

    if delivery_result and delivery_result["sent"]:
        await db.update_purchase_order(str(po["id"]), business_id, {"status": "sent"})

    return {
        "purchase_order": po,
        "po_reference": po_ref,
        "recommended_quantity": rec_qty,
        "communication": comm,
        "delivery": delivery_result,
        "workflow_stage": (
            "email_sent" if (delivery_result and delivery_result["sent"])
            else "email_failed" if (delivery_result and not delivery_result["sent"])
            else "awaiting_approval" if require_approval
            else "message_drafted"
        ),
    }


@router.post("/reorder", status_code=status.HTTP_201_CREATED)
async def create_reorder_request(
    payload: ReorderRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "staff"])),
    db=Depends(get_database),
    config: Settings = Depends(get_settings),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    items = await db.get_inventory_items(business_id)
    target = None
    if payload.item_id:
        target = next((i for i in items if str(i["id"]) == str(payload.item_id)), None)
    if not target and payload.item_name:
        q = payload.item_name.strip().lower()
        target = next((i for i in items if q in i.get("name", "").lower()), None)
    if not target:
        if payload.item_name:
            target = {
                "id": None,
                "name": payload.item_name.strip(),
                "sku": "N/A",
                "stock": 0,
                "threshold": 20,
                "price": 0.0,
                "supplierName": payload.supplier_name or "Local Supplier",
                "supplierEmail": payload.supplier_email or "",
                "supplierPhone": payload.supplier_phone or "",
            }
        else:
            raise HTTPException(status_code=404, detail="Inventory item not found for reorder.")

    if payload.send_immediately and not payload.require_approval and payload.channel == "email":
        ok, err = validate_recipient_email(payload.supplier_email or target.get("supplierEmail"))
        if not ok:
            raise HTTPException(status_code=400, detail=err)

    return await execute_supplier_reorder_workflow(
        db,
        config,
        business_id=business_id,
        user_id=token_payload.get("sub"),
        item=target,
        quantity=payload.quantity,
        supplier_name=payload.supplier_name,
        supplier_email=payload.supplier_email,
        supplier_phone=payload.supplier_phone,
        channel=payload.channel,
        require_approval=payload.require_approval,
        send_immediately=payload.send_immediately,
    )
