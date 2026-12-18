import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ..config import Settings, get_settings
from ..database import get_database
from ..security import require_role
from ..services.mailer import (
    get_gmail_integration,
    record_email_send_log,
    send_business_email,
    validate_recipient_email,
)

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
    cost_price: float | None = Field(default=None, ge=0.0)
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
    cost_price: float | None = Field(default=None, ge=0.0)
    threshold: int | None = Field(default=None, ge=1)
    supplierName: str | None = None
    reordered: bool | None = None


def _can_view_cost_data(role: str | None) -> bool:
    return (role or "").lower() in ("owner", "manager")


def _compute_profit_fields(selling_price: float, cost_price: float) -> tuple[float, float]:
    profit_per_unit = round(selling_price - cost_price, 2)
    profit_margin = round((profit_per_unit / selling_price) * 100.0, 2) if selling_price > 0 else 0.0
    return profit_per_unit, profit_margin


def _sanitize_item_for_role(item: dict[str, Any], role: str | None) -> dict[str, Any]:
    out = dict(item)
    if _can_view_cost_data(role):
        selling = float(out.get("price") or 0.0)
        cost = float(out.get("cost_price") if out.get("cost_price") is not None else 0.0)
        profit_per_unit, profit_margin = _compute_profit_fields(selling, cost)
        out["cost_price"] = cost
        out["profit_per_unit"] = profit_per_unit
        out["profit_margin"] = profit_margin
    else:
        out.pop("cost_price", None)
        out.pop("purchase_price", None)
        out.pop("profit_per_unit", None)
        out.pop("profit_margin", None)
    return out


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
    role = token_payload.get("role")
    items = await db.get_inventory_items(business_id)
    if not items:
        # Reconcile legacy workspace-only inventory items into the authoritative DB table once
        try:
            ws = await db.get_workspace(business_id)
            ws_inv = ((ws or {}).get("state") or {}).get("inventory") or []
            if isinstance(ws_inv, list) and ws_inv:
                seen_names: set[str] = set()
                seen_skus: set[str] = set()
                for row in ws_inv:
                    if not isinstance(row, dict):
                        continue
                    cname = str(row.get("name") or "").strip()
                    csku = str(row.get("sku") or "").strip()
                    if not cname or cname.lower() in seen_names:
                        continue
                    if csku and csku.lower() in seen_skus:
                        csku = f"SKU-{uuid.uuid4().hex[:6].upper()}"
                    seen_names.add(cname.lower())
                    if csku:
                        seen_skus.add(csku.lower())
                    await db.create_inventory_item({
                        "business_id": business_id,
                        "name": cname,
                        "sku": csku or f"SKU-{uuid.uuid4().hex[:6].upper()}",
                        "category": str(row.get("category") or "General"),
                        "stock": max(0, int(row.get("stock") or 0)),
                        "price": max(0.0, float(row.get("price") or 0.0)),
                        "cost_price": max(0.0, float(row.get("cost_price") if row.get("cost_price") is not None else 0.0)),
                        "threshold": max(1, int(row.get("threshold") or 20)),
                        "supplierName": str(row.get("supplierName") or "Local Supplier"),
                        "supplierEmail": str(row.get("supplierEmail") or ""),
                        "supplierPhone": str(row.get("supplierPhone") or ""),
                    })
                items = await db.get_inventory_items(business_id)
        except Exception as exc:
            logger.warning("Workspace inventory reconciliation skipped for %s: %s", business_id, exc)
    return [_sanitize_item_for_role(it, role) for it in items]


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

    cost_val = float(payload.cost_price) if payload.cost_price is not None else 0.0
    created = await db.create_inventory_item({
        "business_id": business_id,
        "name": clean_name,
        "sku": payload.sku.strip() if payload.sku else f"SKU-{uuid.uuid4().hex[:6].upper()}",
        "category": payload.category.strip() or "General",
        "stock": payload.stock,
        "price": payload.price,
        "cost_price": cost_val,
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
    return _sanitize_item_for_role(created, token_payload.get("role"))


@router.patch("/items/{item_id}")
async def update_inventory_item_endpoint(
    item_id: str,
    payload: InventoryItemUpdate,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "staff"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    role = token_payload.get("role")
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    if "cost_price" in updates and not _can_view_cost_data(role):
        raise HTTPException(status_code=403, detail="Only Business Owner or Store Manager can modify purchase prices.")
    if not updates:
        raise HTTPException(status_code=400, detail="No valid fields provided to update.")
    updated = await db.update_inventory_item(item_id, business_id, updates)
    if not updated:
        raise HTTPException(status_code=404, detail="Inventory item not found.")
    return _sanitize_item_for_role(updated, role)


@router.get("/profitability")
async def get_inventory_profitability(
    sort_by: str = "total_profit",
    order: str = "desc",
    category: str | None = None,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    """Owner & authorized management product profitability report using historical COGS snapshots."""
    business_id = await _biz_id(token_payload)
    items = await db.get_inventory_items(business_id)
    sale_items = await db.get_pos_sale_items(business_id)

    sales_agg: dict[str, dict[str, float]] = {}
    for si in sale_items:
        pid = str(si.get("product_id") or "")
        qty = int(si.get("quantity") or 0)
        rev = float(si.get("subtotal") if si.get("subtotal") is not None else qty * float(si.get("unit_price") or 0.0))
        hist_cost = si.get("cost_price")
        bucket = sales_agg.setdefault(pid, {"units_sold": 0, "total_revenue": 0.0, "total_cost": 0.0, "missing_cost_qty": 0})
        bucket["units_sold"] += qty
        bucket["total_revenue"] += rev
        if hist_cost is not None and float(hist_cost) > 0:
            bucket["total_cost"] += qty * float(hist_cost)
        else:
            bucket["missing_cost_qty"] += qty

    products_report = []
    for it in items:
        if category and category.lower() != "all" and (it.get("category") or "").lower() != category.lower():
            continue
        pid = str(it["id"])
        selling = float(it.get("price") or 0.0)
        purchase = float(it.get("cost_price") or 0.0)
        profit_per_unit, profit_margin = _compute_profit_fields(selling, purchase)

        agg = sales_agg.get(pid, {"units_sold": 0, "total_revenue": 0.0, "total_cost": 0.0, "missing_cost_qty": 0})
        units_sold = int(agg["units_sold"])
        total_revenue = round(agg["total_revenue"], 2)
        total_cost = round(agg["total_cost"] + (agg["missing_cost_qty"] * purchase), 2)
        total_profit = round(total_revenue - total_cost, 2)

        products_report.append({
            "product_id": pid,
            "name": it.get("name") or "",
            "sku": it.get("sku") or "",
            "category": it.get("category") or "General",
            "stock": int(it.get("stock") or 0),
            "purchase_price": round(purchase, 2),
            "selling_price": round(selling, 2),
            "profit_per_unit": profit_per_unit,
            "profit_margin": profit_margin,
            "units_sold": units_sold,
            "total_revenue": total_revenue,
            "total_cost": total_cost,
            "total_profit": total_profit,
        })

    valid_sorts = {"total_profit", "units_sold", "profit_margin", "total_revenue", "profit_per_unit", "purchase_price", "selling_price"}
    sort_key = sort_by if sort_by in valid_sorts else "total_profit"
    reverse = (order or "desc").lower() != "asc"
    products_report.sort(key=lambda r: r.get(sort_key, 0), reverse=reverse)

    sum_rev = round(sum(r["total_revenue"] for r in products_report), 2)
    sum_cost = round(sum(r["total_cost"] for r in products_report), 2)
    sum_profit = round(sum_rev - sum_cost, 2)
    overall_margin = round((sum_profit / sum_rev) * 100.0, 2) if sum_rev > 0 else 0.0

    return {
        "products": products_report,
        "summary": {
            "total_products": len(products_report),
            "total_units_sold": sum(r["units_sold"] for r in products_report),
            "total_revenue": sum_rev,
            "total_cost": sum_cost,
            "total_profit": sum_profit,
            "overall_margin": overall_margin,
        },
    }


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

    ws = await db.get_workspace(business_id)
    auto_reorder_enabled = bool(((ws or {}).get("state") or {}).get("auto_reorder_email", False))

    # Duplicate-send protection when auto_reorder is enabled
    today_prefix = datetime.now(UTC).strftime("%Y-%m-%d")
    if auto_reorder_enabled and channel == "email":
        existing_comms = await db.get_communications(business_id)
        item_name_lower = str(item.get("name") or "").strip().lower()
        dup = next(
            (
                c
                for c in existing_comms
                if c.get("draft_type") == "Purchase Order"
                and item_name_lower in str(c.get("subject") or "").lower()
                and c.get("status") == "sent"
                and str(c.get("created_at") or "").startswith(today_prefix)
            ),
            None,
        )
        if dup:
            return {
                "purchase_order": None,
                "communication": dup,
                "delivery": {"sent": False, "status": "skipped_duplicate", "error": "Duplicate reorder email prevented (already sent today)."},
                "po_reference": dup.get("po_reference") or "",
                "quantity": rec_qty,
                "supplier_name": sup_name,
                "supplier_email": sup_email,
                "auto_reorder_enabled": auto_reorder_enabled,
            }

    comm_status = "pending_approval" if (require_approval and not auto_reorder_enabled) else "draft"
    delivery_result = None

    if auto_reorder_enabled and channel == "email":
        gmail = await get_gmail_integration(db, business_id)
        if gmail.get("status") != "connected":
            err_msg = (
                f"Automatic reorder email skipped: Google account status is '{gmail.get('status', 'not_connected')}'. "
                "Please connect or reauthorize Gmail in Connections."
            )
            comm_status = "pending_approval"
            delivery_result = {"sent": False, "status": "failed", "error": err_msg, "provider": "gmail"}
            await record_email_send_log(
                db,
                business_id,
                recipient=sup_email,
                subject=subject,
                trigger="auto_reorder",
                status="failed",
                provider="gmail",
                error=err_msg,
                po_id=str(po.get("id") or ""),
            )
        else:
            delivery_result = await send_business_email(
                db,
                settings,
                business_id,
                sup_email,
                subject,
                body,
                require_gmail=True,
            )
            comm_status = delivery_result["status"]
            await record_email_send_log(
                db,
                business_id,
                recipient=sup_email,
                subject=subject,
                trigger="auto_reorder",
                status=delivery_result["status"],
                provider=delivery_result.get("provider", "gmail"),
                error=delivery_result.get("error"),
                po_id=str(po.get("id") or ""),
            )
            if delivery_result.get("sent"):
                await db.update_purchase_order(str(po["id"]), business_id, {"status": "sent"})
                if item.get("id") and len(str(item.get("id"))) > 10:
                    await db.update_inventory_item(str(item["id"]), business_id, {"reordered": True})
    elif send_immediately and not require_approval and channel == "email":
        delivery_result = await send_business_email(db, settings, business_id, sup_email, subject, body)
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
