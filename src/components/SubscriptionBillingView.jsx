import React, { useState, useEffect, useCallback } from "react";
import { Check, Sparkles, Zap, ShieldCheck, AlertTriangle, RefreshCcw } from "lucide-react";
import { C } from "../data/constants.js";
import { Card, Btn } from "./Primitives.jsx";
import ViewWrap from "./ViewWrap.jsx";
import { accountGetBillingDetails, accountPolarCheckout, accountPolarVerify } from "../utils/api.js";

const PLANS = [
  {
    id: "standard",
    name: "Standard",
    priceMonthly: 0,
    priceAnnual: 0,
    queryLimit: 500,
    desc: "Essential AI workspace for small shops starting digital operations.",
    features: ["500 AI Agent queries / month", "Up to 5 team seats", "HR attendance & basic payroll", "Standard POS & Ledger"],
  },
  {
    id: "pro",
    name: "Pro",
    priceMonthly: 8500,
    priceAnnual: 7000,
    queryLimit: 2500,
    desc: "High-capacity AI planning for growing retail stores and wholesalers.",
    features: ["2,500 AI Agent queries / month", "Unlimited team seats", "Automated anomaly detection", "WhatsApp & email automation", "HR Policy Assistant"],
    popular: true,
  },
  {
    id: "enterprise",
    name: "Enterprise",
    priceMonthly: 22000,
    priceAnnual: 18500,
    queryLimit: 10000,
    desc: "Full autonomy & priority operations for multi-branch retail.",
    features: ["10,000 AI Agent queries / month", "Priority AI reasoning", "Dedicated customer support", "Full audit logs & compliance"],
  },
];

export default function SubscriptionBillingView({ showToast, profile, setProfile }) {
  const [billing, setBilling] = useState(null);
  const [loading, setLoading] = useState(true);
  const [annual, setAnnual] = useState(true);
  const [upgrading, setUpgrading] = useState(null);

  const loadBilling = useCallback(async () => {
    try {
      setLoading(true);
      const data = await accountGetBillingDetails();
      setBilling(data);
    } catch {
      // Fallback gracefully
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const polarStatus = params.get("polar_checkout");
    const checkoutId = params.get("checkout_id");
    if (polarStatus === "success" && checkoutId) {
      window.history.replaceState({}, "", window.location.pathname);
      accountPolarVerify(checkoutId)
        .then((res) => {
          showToast(`Polar.sh payment verified! Plan upgraded to ${String(res.plan || "").toUpperCase()}.`);
          setProfile((prev) => ({ ...prev, plan: res.plan || prev.plan }));
          loadBilling();
        })
        .catch((err) => {
          showToast(err.message || "Failed to verify Polar.sh checkout.", "error");
          loadBilling();
        });
      return;
    }
    loadBilling();
  }, [loadBilling, setProfile, showToast]);

  const handleUpgrade = async (targetPlanId) => {
    try {
      setUpgrading(targetPlanId);
      const res = await accountPolarCheckout(targetPlanId, annual ? "annual" : "monthly");
      if (res?.mode === "polar_checkout" && res?.checkout_url) {
        window.location.href = res.checkout_url;
        return;
      }
      showToast(res?.message || `Subscription updated to ${targetPlanId.toUpperCase()}!`);
      setProfile((prev) => ({ ...prev, plan: targetPlanId }));
      loadBilling();
    } catch (err) {
      showToast(err.message || "Failed to start Polar.sh checkout.", "error");
    } finally {
      setUpgrading(null);
    }
  };

  const queriesUsed = billing?.ai_queries_used ?? 0;
  const queriesAllowance = billing?.ai_query_allowance ?? 500;
  const queriesRemaining = billing?.ai_queries_remaining ?? Math.max(0, queriesAllowance - queriesUsed);
  const pct = billing?.usage_pct ?? Math.min(100, Math.round((queriesUsed / (queriesAllowance || 1)) * 1000) / 10);
  const isLimitReached = queriesRemaining <= 0;
  const currentPlan = (billing?.plan || profile?.plan || "standard").toLowerCase();
  const breakdownEntries = Object.entries(billing?.agent_breakdown || {});
  const recentLogs = billing?.recent_logs || [];

  return (
    <ViewWrap
      title="Subscription & AI Usage Meter"
      subtitle="Track your monthly AI query consumption across all agent tasks, HR assistance, and operational planners."
    >
      {/* Real-time AI Query Meter */}
      <Card style={{ marginBottom: 24, border: isLimitReached ? "1px solid #FCA5A5" : `1px solid ${C.line}` }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12, marginBottom: 12 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Sparkles size={18} color={C.teal} />
            <span style={{ fontWeight: 700, fontSize: 15, color: C.ink }}>
              AI Query Consumption Meter ({currentPlan.toUpperCase()} Plan)
            </span>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <div style={{ fontSize: 22, fontWeight: 700, color: isLimitReached ? "#DC4C3E" : C.ink }}>
              {queriesUsed} <span style={{ fontSize: 13.5, fontWeight: 500, color: C.inkSoft }}>/ {queriesAllowance} queries used</span>
            </div>
            <div style={{ fontSize: 13, fontWeight: 600, color: isLimitReached ? "#DC4C3E" : C.teal }}>
              {queriesRemaining} remaining ({pct}%)
            </div>
            <Btn variant="ghost" size="sm" onClick={loadBilling} disabled={loading}>
              <RefreshCcw size={13} />
            </Btn>
          </div>
        </div>

        <div style={{ width: "100%", background: "#E2E8F0", height: 10, borderRadius: 6, overflow: "hidden" }}>
          <div
            style={{
              height: "100%",
              width: `${Math.min(100, pct)}%`,
              background: isLimitReached ? "#DC4C3E" : pct > 80 ? "#E3A008" : C.teal,
              transition: "width 0.4s ease",
            }}
          />
        </div>

        {(billing?.current_period_start || billing?.current_period_end) && (
          <div style={{ marginTop: 10, fontSize: 12, color: C.inkFaint }}>
            Billing Cycle: {billing.current_period_start ? new Date(billing.current_period_start).toLocaleDateString() : "Current"} → {billing.current_period_end ? new Date(billing.current_period_end).toLocaleDateString() : "Monthly"}
          </div>
        )}

        {isLimitReached && (
          <div style={{ marginTop: 12, padding: "10px 14px", borderRadius: 8, background: "#FEF2F2", color: "#991B1B", fontSize: 13, display: "flex", alignItems: "center", gap: 8 }}>
            <AlertTriangle size={16} color="#DC4C3E" />
            <span>
              You have reached your monthly AI query limit. Please upgrade your plan or wait until your next billing cycle to continue using AI-powered features.
            </span>
          </div>
        )}
      </Card>

      {/* Agent Breakdown & Usage History */}
      <div style={{ display: "grid", gridTemplateColumns: "0.9fr 1.1fr", gap: 16, marginBottom: 28 }} className="vantage-grid-2">
        <Card>
          <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 10 }}>Agent-wise Usage Breakdown</div>
          {breakdownEntries.length === 0 ? (
            <div style={{ fontSize: 13, color: C.inkFaint }}>No billable AI queries recorded in this cycle yet.</div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {breakdownEntries.map(([agent, count]) => (
                <div key={agent} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "8px 10px", background: C.bg, borderRadius: 8, fontSize: 13 }}>
                  <span style={{ fontWeight: 600, textTransform: "capitalize" }}>{agent.replace(/_/g, " ")}</span>
                  <span className="font-mono" style={{ fontWeight: 700, color: C.navy }}>{count} query(ies)</span>
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card>
          <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 10 }}>Recent AI Usage History</div>
          {recentLogs.length === 0 ? (
            <div style={{ fontSize: 13, color: C.inkFaint }}>No recent AI requests logged yet.</div>
          ) : (
            <div style={{ maxHeight: 200, overflowY: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
                <thead>
                  <tr style={{ textAlign: "left", color: C.inkFaint, borderBottom: `1px solid ${C.line}` }}>
                    <th style={{ padding: "6px 8px" }}>Agent</th>
                    <th style={{ padding: "6px 8px" }}>Tokens</th>
                    <th style={{ padding: "6px 8px" }}>Time</th>
                  </tr>
                </thead>
                <tbody>
                  {recentLogs.slice(0, 10).map((log, i) => (
                    <tr key={log.id || i} style={{ borderBottom: `1px solid ${C.line}` }}>
                      <td style={{ padding: "6px 8px", textTransform: "capitalize", fontWeight: 600 }}>{String(log.module || log.agent_type || "planner").replace(/_/g, " ")}</td>
                      <td style={{ padding: "6px 8px" }} className="font-mono">{log.total_tokens || ((log.prompt_tokens || 0) + (log.completion_tokens || 0))}</td>
                      <td style={{ padding: "6px 8px", color: C.inkFaint }}>{log.created_at ? new Date(log.created_at).toLocaleString() : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>

      {/* Billing Cycle Toggle */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 20, flexWrap: "wrap", gap: 12 }}>
        <div>
          <h3 style={{ margin: 0, fontSize: 18, fontWeight: 700, color: C.navy }}>Available Subscription Plans</h3>
          <div style={{ fontSize: 12.5, color: C.inkSoft, marginTop: 2 }}>
            {billing?.payment_provider_note || "Instant plan switching updates your monthly AI query quota immediately."}
          </div>
        </div>
        <div style={{ display: "inline-flex", background: "#E2E8F0", padding: 4, borderRadius: 10, gap: 4 }}>
          <button
            onClick={() => setAnnual(false)}
            style={{
              padding: "6px 14px",
              borderRadius: 7,
              border: "none",
              background: !annual ? "#FFF" : "transparent",
              fontWeight: 600,
              fontSize: 13,
              color: !annual ? C.navy : C.inkSoft,
              cursor: "pointer",
            }}
          >
            Monthly
          </button>
          <button
            onClick={() => setAnnual(true)}
            style={{
              padding: "6px 14px",
              borderRadius: 7,
              border: "none",
              background: annual ? "#FFF" : "transparent",
              fontWeight: 600,
              fontSize: 13,
              color: annual ? C.navy : C.inkSoft,
              cursor: "pointer",
            }}
          >
            Annual (Save ~17%)
          </button>
        </div>
      </div>

      {/* Plan Cards */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 20 }}>
        {PLANS.map((plan) => {
          const isCurrent = currentPlan === plan.id;
          const price = annual ? plan.priceAnnual : plan.priceMonthly;

          return (
            <Card
              key={plan.id}
              style={{
                display: "flex",
                flexDirection: "column",
                justifyContent: "space-between",
                border: plan.popular ? `2px solid ${C.teal}` : `1px solid ${C.line}`,
                position: "relative",
              }}
            >
              {plan.popular && (
                <div style={{ position: "absolute", top: -11, right: 16, background: C.teal, color: "#FFF", fontSize: 11, fontWeight: 700, padding: "2px 10px", borderRadius: 12 }}>
                  RECOMMENDED
                </div>
              )}

              <div>
                <div style={{ fontSize: 18, fontWeight: 700, color: C.navy, marginBottom: 4 }}>{plan.name}</div>
                <div style={{ fontSize: 13, color: C.inkSoft, marginBottom: 16, minHeight: 38 }}>{plan.desc}</div>
                <div style={{ marginBottom: 20 }}>
                  <span style={{ fontSize: 28, fontWeight: 800, color: C.ink }}>
                    {price === 0 ? "Free" : `₨${price.toLocaleString()}`}
                  </span>
                  {price > 0 && <span style={{ fontSize: 13, color: C.inkFaint }}> / month</span>}
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: 10, marginBottom: 24 }}>
                  {plan.features.map((feat, idx) => (
                    <div key={idx} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, color: C.ink }}>
                      <Check size={15} color={C.teal} style={{ flexShrink: 0 }} />
                      <span>{feat}</span>
                    </div>
                  ))}
                </div>
              </div>

              <Btn
                variant={isCurrent ? "ghost" : "primary"}
                disabled={isCurrent || upgrading === plan.id}
                onClick={() => handleUpgrade(plan.id)}
                style={{
                  width: "100%",
                  justifyContent: "center",
                  background: isCurrent ? "#E2E8F0" : C.teal,
                  color: isCurrent ? C.inkSoft : "#FFF",
                }}
              >
                {upgrading === plan.id ? "Processing..." : isCurrent ? "Current Plan" : (
                  <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <Zap size={14} /> Switch to {plan.name}
                  </span>
                )}
              </Btn>
            </Card>
          );
        })}
      </div>

      {billing && billing.polar_configured === false && (
        <div style={{ marginTop: 18, padding: "12px 16px", borderRadius: 10, background: C.amberSoft, color: C.amberDeep, fontSize: 12.5, display: "flex", alignItems: "flex-start", gap: 8 }}>
          <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 1 }} />
          <div>
            <strong>Polar.sh checkout configuration required for paid plans:</strong> Set{" "}
            <code>{(billing.required_env_vars || ["POLAR_ACCESS_TOKEN", "POLAR_WEBHOOK_SECRET", "POLAR_PRODUCT_ID_PRO", "POLAR_PRODUCT_ID_ENTERPRISE"]).join(", ")}</code>{" "}
            in your backend environment (Render / <code>backend/.env</code>).
          </div>
        </div>
      )}

      <div style={{ marginTop: 16, display: "flex", alignItems: "center", gap: 8, fontSize: 12, color: C.inkLighter }}>
        <ShieldCheck size={16} />
        <span>Payments powered by <strong>Polar.sh</strong> with multi-tenant row-level isolation and webhook signature verification.</span>
      </div>
    </ViewWrap>
  );
}
