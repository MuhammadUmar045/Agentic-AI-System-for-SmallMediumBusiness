import React, { useState, useEffect, useCallback } from "react";
import { FileDown, History, RefreshCcw } from "lucide-react";
import { BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from "recharts";
import { C } from "../data/constants.js";
import { useAppState } from "../context/AppStateContext.jsx";
import { getAccessToken, reportsGenerate, reportsExportPdf } from "../utils/api.js";
import { Card, Btn } from "./Primitives.jsx";
import ViewWrap from "./ViewWrap.jsx";

export default function AnalyticsView({ showToast }) {
  const { state } = useAppState();
  const isAuth = Boolean(getAccessToken());
  const [range, setRange] = useState("This Month");
  const [loading, setLoading] = useState(false);
  const [downloadingPdf, setDownloadingPdf] = useState(false);
  const [report, setReport] = useState(null);
  const [history, setHistory] = useState([]);

  const generate = useCallback(async (targetRange = range) => {
    if (!isAuth) return;
    setLoading(true);
    try {
      const res = await reportsGenerate(targetRange, state.inventory || []);
      setReport(res);
      setHistory((prev) => [res, ...prev.filter((h) => h.id !== res.id)].slice(0, 8));
    } catch (err) {
      showToast(err.message || "Failed to generate report.", "error");
    } finally {
      setLoading(false);
    }
  }, [isAuth, range, state.inventory, showToast]);

  useEffect(() => {
    generate(range);
  }, [range]);

  const downloadPdf = async () => {
    if (!isAuth) {
      showToast("Please sign in to export PDF reports.", "error");
      return;
    }
    setDownloadingPdf(true);
    try {
      const blob = await reportsExportPdf(range, state.inventory || []);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `vantage-report-${range.toLowerCase().replace(/\s+/g, "-")}.pdf`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      showToast("PDF report downloaded.");
    } catch (err) {
      showToast(err.message || "PDF export failed.", "error");
    } finally {
      setDownloadingPdf(false);
    }
  };

  const fin = report?.financial_performance;
  const inv = report?.inventory_performance;
  const sales = report?.sales_performance;
  const comm = report?.communication_performance;
  const ai = report?.ai_agent_performance;
  const cur = report?.currency || "PKR";

  const chartData = fin
    ? [
        { name: "Revenue", amount: fin.total_revenue },
        { name: "Expenses", amount: fin.total_expenses },
        { name: "Net Profit", amount: Math.max(0, fin.net_profit) },
      ]
    : [];

  return (
    <ViewWrap title="Analytics & Business Reports" subtitle="Comprehensive 10-section operational performance report generated from live database records.">
      <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
        <select
          value={range}
          onChange={(e) => setRange(e.target.value)}
          className="vantage-focus"
          style={{ padding: "9px 12px", borderRadius: 10, border: `1.5px solid ${C.line}`, fontSize: 13.5, background: "#fff" }}
        >
          {["This Week", "This Month", "This Quarter"].map((r) => <option key={r}>{r}</option>)}
        </select>
        <Btn variant="primary" onClick={() => generate(range)} disabled={loading}>
          <RefreshCcw size={14} /> {loading ? "Generating…" : "Generate Report"}
        </Btn>
        <Btn variant="ghost" onClick={downloadPdf} disabled={downloadingPdf || !report}>
          <FileDown size={14} /> {downloadingPdf ? "Preparing PDF…" : "Download PDF"}
        </Btn>
      </div>

      {report && (
        <div className="anim-in" style={{ marginTop: 20, display: "flex", flexDirection: "column", gap: 16 }}>
          {/* 1. Cover Header */}
          <Card style={{ background: C.navyDeep, color: "#fff", border: "none" }}>
            <div style={{ fontSize: 12, fontWeight: 700, color: C.amber, textTransform: "uppercase", letterSpacing: 0.6 }}>
              {report.business_name} · {report.period}
            </div>
            <div className="font-display" style={{ fontSize: 22, fontWeight: 700, marginTop: 4 }}>{report.title}</div>
            <div style={{ fontSize: 12.5, color: "rgba(255,255,255,0.7)", marginTop: 6 }}>
              Reporting Window: Since {report.cutoff_date} · Generated {new Date(report.generated_at).toLocaleString()}
            </div>
          </Card>

          {/* 2. Executive Summary */}
          <Card>
            <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 8 }}>1. Executive Summary</div>
            <p style={{ fontSize: 13.5, color: C.inkSoft, lineHeight: 1.6, margin: 0 }}>{report.executive_summary.overview}</p>
            <div style={{ fontSize: 13, color: C.ink, marginTop: 8 }}>Active Staff: <strong>{report.executive_summary.active_staff}</strong></div>
          </Card>

          {/* 3. Financial Performance */}
          <div className="vantage-grid-4" style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 14 }}>
            <Card style={{ padding: 16 }}>
              <div style={{ fontSize: 12, color: C.inkFaint, fontWeight: 600 }}>Total Revenue</div>
              <div className="font-mono" style={{ fontSize: 20, fontWeight: 700, marginTop: 6 }}>{cur} {fin.total_revenue.toLocaleString()}</div>
            </Card>
            <Card style={{ padding: 16 }}>
              <div style={{ fontSize: 12, color: C.inkFaint, fontWeight: 600 }}>Total Expenses</div>
              <div className="font-mono" style={{ fontSize: 20, fontWeight: 700, marginTop: 6, color: C.coral }}>{cur} {fin.total_expenses.toLocaleString()}</div>
            </Card>
            <Card style={{ padding: 16 }}>
              <div style={{ fontSize: 12, color: C.inkFaint, fontWeight: 600 }}>Net Profit / Loss</div>
              <div className="font-mono" style={{ fontSize: 20, fontWeight: 700, marginTop: 6, color: fin.net_profit >= 0 ? "#0A7873" : C.coral }}>{cur} {fin.net_profit.toLocaleString()}</div>
            </Card>
            <Card style={{ padding: 16 }}>
              <div style={{ fontSize: 12, color: C.inkFaint, fontWeight: 600 }}>Cash Runway</div>
              <div className="font-mono" style={{ fontSize: 20, fontWeight: 700, marginTop: 6 }}>{fin.cash_runway_months} mo</div>
            </Card>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1.1fr 0.9fr", gap: 16 }} className="vantage-grid-2">
            <Card>
              <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 12 }}>2. Financial Breakdown ({cur})</div>
              <div style={{ width: "100%", height: 220 }}>
                <ResponsiveContainer>
                  <BarChart data={chartData}>
                    <CartesianGrid strokeDasharray="3 3" stroke={C.line} />
                    <XAxis dataKey="name" tick={{ fontSize: 12, fill: C.inkSoft }} />
                    <YAxis tick={{ fontSize: 11, fill: C.inkSoft }} />
                    <Tooltip />
                    <Bar dataKey="amount" fill={C.teal} radius={[6, 6, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </Card>

            <Card>
              <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 10 }}>3. Inventory &amp; 4. Sales Snapshot</div>
              <div style={{ display: "flex", flexDirection: "column", gap: 8, fontSize: 13.5, color: C.inkSoft }}>
                <div>Total Products: <strong style={{ color: C.ink }}>{inv.total_products}</strong> (Stock Value: <strong>{cur} {inv.total_stock_value.toLocaleString()}</strong>)</div>
                <div>Low Stock Items: <strong style={{ color: inv.low_stock_count > 0 ? C.coral : C.ink }}>{inv.low_stock_count}</strong> · Out of Stock: <strong>{inv.out_of_stock_count}</strong></div>
                <div>Purchase Orders Created: <strong style={{ color: C.ink }}>{inv.purchase_orders_count}</strong></div>
                <div>POS Sales ({report.period}): <strong style={{ color: C.ink }}>{sales.pos_sales_count}</strong> ({cur} {sales.pos_sales_total.toLocaleString()})</div>
                <div>Communications: <strong style={{ color: C.ink }}>{comm.total_messages}</strong> total ({comm.sent} sent, {comm.pending_approval} pending approval, {comm.draft} draft, {comm.failed} failed)</div>
                <div>AI Agent Queries Logged: <strong style={{ color: C.ink }}>{ai.total_ai_queries}</strong> ({ai.recommendations_approved} approved recs, {ai.recommendations_pending} pending)</div>
              </div>
            </Card>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16 }} className="vantage-grid-2">
            <Card>
              <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 10 }}>5. Business Insights &amp; Risks</div>
              <ul style={{ margin: 0, paddingLeft: 18, display: "flex", flexDirection: "column", gap: 6, fontSize: 13.5, color: C.inkSoft }}>
                {report.insights.map((ins, idx) => <li key={idx}>{ins}</li>)}
              </ul>
            </Card>

            <Card>
              <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 10 }}>6. Recommendations &amp; Action Plan</div>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {report.action_plan.map((a, idx) => (
                  <div key={idx} style={{ padding: "8px 10px", borderRadius: 8, background: C.bg, fontSize: 13 }}>
                    <strong>[{a.priority}]</strong> {a.action}
                    <div style={{ fontSize: 12, color: C.inkFaint, marginTop: 2 }}>{a.impact}</div>
                  </div>
                ))}
              </div>
            </Card>
          </div>

          <Card>
            <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 6 }}>Conclusion</div>
            <p style={{ margin: 0, fontSize: 13.5, color: C.inkSoft }}>{report.conclusion}</p>
          </Card>

          {history.length > 0 && (
            <Card>
              <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 10, display: "flex", alignItems: "center", gap: 6 }}>
                <History size={15} /> Report History
              </div>
              {history.map((h) => (
                <div key={h.id} style={{ display: "flex", justifyContent: "space-between", padding: "8px 0", borderBottom: `1px solid ${C.line}`, fontSize: 13 }}>
                  <span><strong>{h.period}</strong> · {h.financial_performance.ledger_entries_count} ledger entries · {h.inventory_performance.total_products} products</span>
                  <span style={{ color: C.inkFaint }}>{new Date(h.generated_at).toLocaleTimeString()}</span>
                </div>
              ))}
            </Card>
          )}
        </div>
      )}
    </ViewWrap>
  );
}
