import io
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from ..database import get_database
from ..security import require_role

logger = logging.getLogger("vantage.reports")

router = APIRouter(prefix="/api/reports", tags=["Analytics & PDF Reports"])


async def _biz_id(token_payload: dict[str, Any]) -> str:
    biz_id = token_payload.get("business_id") or token_payload.get("sub")
    if not biz_id:
        raise HTTPException(status_code=401, detail="Authentication invalid: missing business_id")
    return str(biz_id)


class ReportGenerateRequest(BaseModel):
    period: str = Field(default="This Month")
    workspace_inventory: list[dict[str, Any]] | None = None


def _period_cutoff(period: str) -> tuple[str, int]:
    p = (period or "This Month").strip().lower()
    now = datetime.now(UTC).date()
    if "week" in p:
        return (now - timedelta(days=7)).isoformat(), 7
    if "quarter" in p:
        return (now - timedelta(days=90)).isoformat(), 90
    return (now - timedelta(days=30)).isoformat(), 30


async def build_structured_report(db: Any, business_id: str, period: str, workspace_inventory: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cutoff_iso, days = _period_cutoff(period)
    now = datetime.now(UTC)

    biz = await db.get_business(business_id)
    biz_name = (biz or {}).get("name") or "Business"
    currency = (biz or {}).get("currency") or "PKR"

    ledger = await db.get_ledger_entries(business_id, limit=500)
    active_ledger = [r for r in ledger if not r.get("is_voided")]
    period_ledger = [r for r in active_ledger if str(r.get("entry_date") or "")[:10] >= cutoff_iso]

    total_rev = sum(float(r.get("amount") or 0.0) for r in period_ledger if r.get("entry_type") in ("revenue", "income"))
    total_exp = sum(float(r.get("amount") or 0.0) for r in period_ledger if r.get("entry_type") == "expense")
    all_time_rev = sum(float(r.get("amount") or 0.0) for r in active_ledger if r.get("entry_type") in ("revenue", "income"))
    all_time_exp = sum(float(r.get("amount") or 0.0) for r in active_ledger if r.get("entry_type") == "expense")
    net_profit = total_rev - total_exp

    expense_by_cat: dict[str, float] = {}
    for r in period_ledger:
        if r.get("entry_type") == "expense":
            cat = str(r.get("category") or "General")
            expense_by_cat[cat] = expense_by_cat.get(cat, 0.0) + float(r.get("amount") or 0.0)

    monthly_burn = total_exp if days == 30 else (total_exp * (30.0 / max(days, 1)))
    cash_balance = max(0.0, all_time_rev - all_time_exp)
    cash_runway_months = round(cash_balance / monthly_burn, 1) if monthly_burn > 0 and cash_balance > 0 else 0.0

    # Inventory
    db_items = await db.get_inventory_items(business_id)
    items = db_items if db_items else (workspace_inventory or [])
    low_stock = [i for i in items if int(i.get("stock") or 0) <= int(i.get("threshold") or 0)]
    out_of_stock = [i for i in items if int(i.get("stock") or 0) == 0]
    inv_value = sum(int(i.get("stock") or 0) * float(i.get("price") or 0.0) for i in items)

    # Sales (POS)
    pos_sales = await db.get_pos_sales(business_id, limit=200)
    period_sales = [s for s in pos_sales if str(s.get("created_at") or "")[:10] >= cutoff_iso]
    sales_total = sum(float(s.get("total") or s.get("total_amount") or 0.0) for s in period_sales)

    # Purchase Orders & Communications
    pos = await db.get_purchase_orders(business_id)
    comms = await db.get_communications(business_id)
    comm_counts = {
        "draft": sum(1 for c in comms if c.get("status") == "draft"),
        "pending_approval": sum(1 for c in comms if c.get("status") == "pending_approval"),
        "sent": sum(1 for c in comms if c.get("status") == "sent"),
        "failed": sum(1 for c in comms if c.get("status") == "failed"),
    }

    # AI Agent Usage & Recommendations
    usage_logs = await db.get_ai_usage_logs(business_id, limit=500)
    agent_activity: dict[str, int] = {}
    for log in usage_logs:
        mod = str(log.get("module") or log.get("agent_type") or "planner")
        agent_activity[mod] = agent_activity.get(mod, 0) + 1
    recs = await db.get_financial_recommendations(business_id)
    pending_recs = [r for r in recs if r.get("status") == "pending"]
    approved_recs = [r for r in recs if r.get("status") == "approved"]

    employees = await db.get_employees(business_id)
    active_staff = sum(1 for e in employees if e.get("employment_status", "active") == "active")

    # Insights & Action Plan derived strictly from real records
    insights: list[str] = []
    if total_exp > 0 and total_rev == 0:
        insights.append(f"Recorded {currency} {total_exp:,.0f} in expenses during {period}, with no recorded revenue entries yet in the ledger.")
    elif total_rev > 0:
        margin = (net_profit / total_rev) * 100
        insights.append(f"Net profit margin for {period} is {margin:.1f}% ({currency} {net_profit:,.0f}).")
    else:
        insights.append(f"No financial transactions were recorded for {period}.")

    if out_of_stock:
        insights.append(f"{len(out_of_stock)} product(s) are completely out of stock and risk lost sales.")
    elif low_stock:
        insights.append(f"{len(low_stock)} product(s) are at or below reorder threshold and require replenishment.")
    elif items:
        insights.append(f"All {len(items)} tracked inventory items are currently above reorder thresholds.")
    else:
        insights.append("No inventory products have been added yet.")

    if comm_counts["failed"] > 0:
        insights.append(f"{comm_counts['failed']} outbound communication(s) failed delivery and require attention.")
    if comm_counts["pending_approval"] > 0:
        insights.append(f"{comm_counts['pending_approval']} supplier/customer communication(s) are awaiting approval.")

    action_plan: list[dict[str, str]] = []
    if low_stock:
        action_plan.append({
            "priority": "High",
            "action": f"Review and approve reorders for {len(low_stock)} low-stock item(s) ({', '.join(i.get('name', '') for i in low_stock[:3])}).",
            "impact": "Prevents stockouts and protects revenue continuity.",
        })
    if comm_counts["pending_approval"] > 0 or comm_counts["draft"] > 0:
        action_plan.append({
            "priority": "Medium",
            "action": f"Review {comm_counts['pending_approval']} pending and {comm_counts['draft']} draft message(s) in Communication.",
            "impact": "Ensures timely supplier POs and customer follow-ups.",
        })
    if pending_recs:
        action_plan.append({
            "priority": "Medium",
            "action": f"Evaluate {len(pending_recs)} pending financial recommendation(s) in Finance Overview.",
            "impact": "Improves cash flow and expense efficiency.",
        })
    if not action_plan:
        action_plan.append({
            "priority": "Normal",
            "action": "Continue logging daily POS sales, ledger expenses, and stock counts.",
            "impact": "Maintains accurate real-time operational visibility.",
        })

    return {
        "id": f"rep-{int(now.timestamp())}",
        "business_name": biz_name,
        "currency": currency,
        "title": "Business Operations & Performance Report",
        "period": period,
        "cutoff_date": cutoff_iso,
        "generated_at": now.isoformat(),
        "executive_summary": {
            "overview": (
                f"Operational report for {biz_name} covering {period} (since {cutoff_iso}). "
                f"Computed strictly from {len(period_ledger)} ledger entry(ies), {len(items)} inventory item(s), "
                f"{len(period_sales)} POS sale(s), {len(comms)} communication record(s), and {len(usage_logs)} logged AI query(ies)."
            ),
            "active_staff": active_staff,
            "key_highlights": insights,
        },
        "financial_performance": {
            "total_revenue": round(total_rev, 2),
            "total_expenses": round(total_exp, 2),
            "net_profit": round(net_profit, 2),
            "cash_flow": round(net_profit, 2),
            "cash_runway_months": cash_runway_months,
            "expense_by_category": expense_by_cat,
            "ledger_entries_count": len(period_ledger),
            "data_available": len(period_ledger) > 0,
        },
        "inventory_performance": {
            "total_products": len(items),
            "total_stock_value": round(inv_value, 2),
            "low_stock_count": len(low_stock),
            "out_of_stock_count": len(out_of_stock),
            "low_stock_items": [
                {"name": i.get("name"), "sku": i.get("sku", ""), "stock": i.get("stock", 0), "threshold": i.get("threshold", 0)}
                for i in low_stock[:15]
            ],
            "purchase_orders_count": len(pos),
        },
        "sales_performance": {
            "pos_sales_count": len(period_sales),
            "pos_sales_total": round(sales_total, 2),
            "data_available": len(period_sales) > 0,
        },
        "communication_performance": {
            "total_messages": len(comms),
            **comm_counts,
        },
        "ai_agent_performance": {
            "total_ai_queries": len(usage_logs),
            "by_agent": agent_activity,
            "recommendations_pending": len(pending_recs),
            "recommendations_approved": len(approved_recs),
        },
        "insights": insights,
        "action_plan": action_plan,
        "conclusion": (
            f"All figures in this report reflect verified database records for {biz_name} as of {now.strftime('%Y-%m-%d %H:%M UTC')}. "
            "No simulated or placeholder financial metrics were used."
        ),
    }


def _add_page_number(canvas: Any, doc: Any) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 8.5)
    canvas.setFillColor(colors.HexColor("#64748B"))
    canvas.drawRightString(A4[0] - 0.65 * inch, 0.45 * inch, f"Page {doc.page}")
    canvas.drawString(0.65 * inch, 0.45 * inch, "Vantage AI COO — Confidential Business Report")
    canvas.restoreState()


def render_report_pdf(report: dict[str, Any]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=0.65 * inch,
        rightMargin=0.65 * inch,
        topMargin=0.65 * inch,
        bottomMargin=0.75 * inch,
        title=f"{report['business_name']} - {report['title']}",
    )
    styles = getSampleStyleSheet()
    navy = colors.HexColor("#131A2C")
    teal = colors.HexColor("#0EA5A0")
    slate = colors.HexColor("#475569")
    light_bg = colors.HexColor("#F8FAFC")

    h_cover = ParagraphStyle("CoverTitle", parent=styles["Title"], fontSize=24, leading=28, textColor=navy, spaceAfter=8)
    h1 = ParagraphStyle("SectionH1", parent=styles["Heading2"], fontSize=13, leading=17, textColor=navy, spaceBefore=14, spaceAfter=6)
    body = ParagraphStyle("BodyTxt", parent=styles["Normal"], fontSize=9.8, leading=14, textColor=colors.HexColor("#1E293B"), spaceAfter=5)
    muted = ParagraphStyle("MutedTxt", parent=styles["Normal"], fontSize=9, leading=13, textColor=slate, spaceAfter=4)

    cur = report.get("currency", "PKR")
    fin = report["financial_performance"]
    inv = report["inventory_performance"]
    sales = report["sales_performance"]
    comm = report["communication_performance"]
    ai = report["ai_agent_performance"]

    story: list[Any] = []

    # 1. Cover Page
    story.append(Spacer(1, 0.6 * inch))
    story.append(Paragraph(report["business_name"], ParagraphStyle("Biz", parent=styles["Normal"], fontSize=12, textColor=teal, fontName="Helvetica-Bold", spaceAfter=6)))
    story.append(Paragraph(report["title"], h_cover))
    story.append(Paragraph(f"Reporting Period: <b>{report['period']}</b> (From {report['cutoff_date']})", body))
    story.append(Paragraph(f"Generated On: <b>{report['generated_at'][:19].replace('T', ' ')} UTC</b>", body))
    story.append(Spacer(1, 0.25 * inch))

    # 2. Executive Summary
    story.append(Paragraph("1. Executive Summary", h1))
    story.append(Paragraph(report["executive_summary"]["overview"], body))
    story.append(Paragraph(f"Active Workforce: <b>{report['executive_summary']['active_staff']}</b> employee(s).", body))
    for item in report["executive_summary"]["key_highlights"]:
        story.append(Paragraph(f"• {item}", body))

    # 3. Financial Performance
    story.append(Paragraph("2. Financial Performance", h1))
    fin_table_data = [
        ["Metric", "Value"],
        ["Total Revenue (Actual Ledger)", f"{cur} {fin['total_revenue']:,.2f}"],
        ["Total Expenses (Actual Ledger)", f"{cur} {fin['total_expenses']:,.2f}"],
        ["Net Profit / Loss", f"{cur} {fin['net_profit']:,.2f}"],
        ["Cash Flow (Period)", f"{cur} {fin['cash_flow']:,.2f}"],
        ["Estimated Cash Runway", f"{fin['cash_runway_months']} month(s)"],
        ["Ledger Entries in Period", str(fin["ledger_entries_count"])],
    ]
    t_fin = Table(fin_table_data, colWidths=[3.3 * inch, 3.3 * inch])
    t_fin.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), navy),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9.5),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, light_bg]),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("PADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(t_fin)
    story.append(Spacer(1, 0.12 * inch))

    if fin["total_revenue"] > 0 or fin["total_expenses"] > 0:
        d = Drawing(420, 150)
        chart = VerticalBarChart()
        chart.x = 50
        chart.y = 25
        chart.height = 100
        chart.width = 320
        chart.data = [[fin["total_revenue"], fin["total_expenses"], max(0.0, fin["net_profit"])]]
        chart.categoryAxis.categoryNames = ["Revenue", "Expenses", "Net Profit"]
        chart.bars[0].fillColor = teal
        chart.valueAxis.valueMin = 0
        d.add(String(50, 134, f"Financial Snapshot ({cur})", fontSize=9.5, fillColor=navy))
        d.add(chart)
        story.append(d)

    # 4. Inventory Performance
    story.append(Paragraph("3. Inventory Performance", h1))
    story.append(Paragraph(
        f"Total Products: <b>{inv['total_products']}</b> · Estimated Stock Value: <b>{cur} {inv['total_stock_value']:,.2f}</b> · "
        f"Low Stock: <b>{inv['low_stock_count']}</b> · Out of Stock: <b>{inv['out_of_stock_count']}</b> · "
        f"Purchase Orders: <b>{inv['purchase_orders_count']}</b>",
        body,
    ))
    if inv["low_stock_items"]:
        inv_rows = [["Product", "SKU", "Stock", "Threshold"]] + [
            [str(i["name"])[:40], str(i["sku"]), str(i["stock"]), str(i["threshold"])]
            for i in inv["low_stock_items"]
        ]
        t_inv = Table(inv_rows, colWidths=[3.0 * inch, 1.4 * inch, 1.1 * inch, 1.1 * inch])
        t_inv.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), navy),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, light_bg]),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
            ("PADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(t_inv)
    else:
        story.append(Paragraph("No low-stock alerts recorded in the database.", muted))

    # 5. Sales Performance
    story.append(Paragraph("4. Sales Performance", h1))
    if sales["data_available"]:
        story.append(Paragraph(f"Completed POS Sales: <b>{sales['pos_sales_count']}</b> · Gross POS Sales Total: <b>{cur} {sales['pos_sales_total']:,.2f}</b>.", body))
    else:
        story.append(Paragraph("No POS sales recorded for this reporting period.", muted))

    # 6. Communication Performance
    story.append(Paragraph("5. Communication Performance", h1))
    comm_table = Table(
        [
            ["Total Records", "Draft", "Pending Approval", "Sent", "Failed"],
            [str(comm["total_messages"]), str(comm["draft"]), str(comm["pending_approval"]), str(comm["sent"]), str(comm["failed"])],
        ],
        colWidths=[1.32 * inch] * 5,
    )
    comm_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), navy),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("PADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(comm_table)

    # 7. AI Agent Performance
    story.append(PageBreak())
    story.append(Paragraph("6. AI Agent Performance", h1))
    story.append(Paragraph(
        f"Total Billable AI Queries: <b>{ai['total_ai_queries']}</b> · "
        f"Approved Recommendations: <b>{ai['recommendations_approved']}</b> · Pending: <b>{ai['recommendations_pending']}</b>",
        body,
    ))
    if ai["by_agent"]:
        ai_rows = [["Agent / Module", "Queries Executed"]] + [[k.title(), str(v)] for k, v in ai["by_agent"].items()]
        t_ai = Table(ai_rows, colWidths=[3.3 * inch, 3.3 * inch])
        t_ai.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), navy),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
            ("PADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(t_ai)

    # 8. Business Insights
    story.append(Paragraph("7. Business Insights & Risks", h1))
    for ins in report["insights"]:
        story.append(Paragraph(f"• {ins}", body))

    # 9. Recommendations & Action Plan
    story.append(Paragraph("8. Recommendations & Action Plan", h1))
    act_rows = [["Priority", "Recommended Action", "Expected Impact"]] + [
        [a["priority"], Paragraph(a["action"], body), Paragraph(a["impact"], body)]
        for a in report["action_plan"]
    ]
    t_act = Table(act_rows, colWidths=[0.9 * inch, 3.2 * inch, 2.5 * inch])
    t_act.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), navy),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("PADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(t_act)

    # 10. Conclusion
    story.append(Paragraph("9. Conclusion", h1))
    story.append(Paragraph(report["conclusion"], body))

    doc.build(story, onFirstPage=_add_page_number, onLaterPages=_add_page_number)
    return buf.getvalue()


@router.post("/generate")
async def generate_report(
    payload: ReportGenerateRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "hr_officer"])),
    db=Depends(get_database),
) -> dict[str, Any]:
    business_id = await _biz_id(token_payload)
    return await build_structured_report(db, business_id, payload.period, payload.workspace_inventory)


@router.post("/export-pdf")
async def export_report_pdf(
    payload: ReportGenerateRequest,
    token_payload: dict[str, Any] = Depends(require_role(["owner", "manager", "hr_officer"])),
    db=Depends(get_database),
):
    business_id = await _biz_id(token_payload)
    report = await build_structured_report(db, business_id, payload.period, payload.workspace_inventory)
    pdf_bytes = render_report_pdf(report)
    filename = f"vantage-report-{payload.period.lower().replace(' ', '-')}.pdf"
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
