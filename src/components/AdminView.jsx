import React, { useState, useEffect, useCallback } from "react";
import {
  Building2, Users, ShieldCheck, RefreshCw, Search, ListChecks,
  CheckCircle2, Ban, CreditCard, Eye, X
} from "lucide-react";
import { C } from "../data/constants.js";
import { Card, Badge, Btn, ConfirmDialog } from "./Primitives.jsx";
import ViewWrap from "./ViewWrap.jsx";
import {
  adminGetOverview,
  adminUpdateBusinessStatus,
  adminUpdateBusinessPlan,
  adminUpdateUserStatus,
  adminUpdateUserRole,
  adminGetAuditLogs,
} from "../utils/api.js";

export default function AdminView({ showToast, onOpenWorkspace, adminId }) {
  const [overview, setOverview] = useState(null);
  const [auditLogs, setAuditLogs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");

  const [selectedBiz, setSelectedBiz] = useState(null);
  const [planModalBiz, setPlanModalBiz] = useState(null);
  const [planForm, setPlanForm] = useState({ plan: "standard", ai_query_allowance: 500 });
  const [confirmBizStatus, setConfirmBizStatus] = useState(null);
  const [busy, setBusy] = useState(false);

  const loadAdminData = useCallback(async () => {
    try {
      setLoading(true);
      const [ovRes, logRes] = await Promise.allSettled([
        adminGetOverview(),
        adminGetAuditLogs(30),
      ]);
      if (ovRes.status === "fulfilled" && ovRes.value) {
        setOverview(ovRes.value);
        setSelectedBiz(prev => prev && ovRes.value.businesses.find(b => b.id === prev.id));
      } else {
        throw ovRes.reason;
      }
      if (logRes.status === "fulfilled" && Array.isArray(logRes.value)) {
        setAuditLogs(logRes.value);
      }
    } catch (err) {
      showToast?.(err.message || "Failed to load platform admin overview.", "error");
    } finally {
      setLoading(false);
    }
  }, [showToast]);

  useEffect(() => {
    loadAdminData();
  }, [loadAdminData]);

  const handleConfirmStatus = async () => {
    if (!confirmBizStatus) return;
    const { biz, nextStatus } = confirmBizStatus;
    try {
      setBusy(true);
      await adminUpdateBusinessStatus(biz.id, nextStatus);
      showToast?.(`Business "${biz.name}" is now ${nextStatus}.`);
      setConfirmBizStatus(null);
      await loadAdminData();
    } catch (err) {
      showToast?.(err.message || "Failed to update business status.", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleSavePlan = async (e) => {
    e.preventDefault();
    if (!planModalBiz) return;
    try {
      setBusy(true);
      await adminUpdateBusinessPlan(planModalBiz.id, planForm.plan, planForm.ai_query_allowance);
      showToast?.(`Updated plan for "${planModalBiz.name}" to ${planForm.plan}.`);
      setPlanModalBiz(null);
      await loadAdminData();
    } catch (err) {
      showToast?.(err.message || "Failed to update plan.", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleToggleUserStatus = async (u) => {
    const next = u.status === "active" ? "suspended" : "active";
    try {
      await adminUpdateUserStatus(u.id, next);
      showToast?.(`${u.full_name || u.email} is now ${next}.`);
      await loadAdminData();
    } catch (err) {
      showToast?.(err.message || "Failed to update user status.", "error");
    }
  };

  const handleChangeUserRole = async (u, nextRole) => {
    if (nextRole === "admin" && !window.confirm(`Give ${u.email} full access to every business?`)) return;
    try {
      await adminUpdateUserRole(u.id, nextRole);
      showToast?.(`Updated role for ${u.full_name || u.email} to ${nextRole}.`);
      await loadAdminData();
    } catch (err) {
      showToast?.(err.message || "Failed to update user role.", "error");
    }
  };

  const businesses = overview?.businesses || [];
  const kpis = overview?.kpis || {
    total_businesses: 0,
    active_businesses: 0,
    suspended_businesses: 0,
    total_users: 0,
  };

  const filteredBusinesses = businesses.filter((b) => {
    if (statusFilter !== "all" && b.status !== statusFilter) return false;
    if (!search.trim()) return true;
    const q = search.trim().toLowerCase();
    return (
      (b.name || "").toLowerCase().includes(q) ||
      (b.owner_name || "").toLowerCase().includes(q) ||
      (b.owner_email || "").toLowerCase().includes(q) ||
      (b.industry || "").toLowerCase().includes(q) ||
      b.users?.some(u => [u.email, u.full_name].some(value => value?.toLowerCase().includes(q)))
    );
  });

  return (
    <ViewWrap
      title="Admin panel"
      subtitle="Open a workspace to use its business tools. Changes are live and workspace access is logged."
    >
      {/* KPI Cards */}
      <div className="vantage-grid-4" style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 14, marginBottom: 18 }}>
        {[
          { label: "Registered Businesses", value: kpis.total_businesses, icon: Building2, color: C.navy },
          { label: "Active Businesses", value: kpis.active_businesses, icon: CheckCircle2, color: "#0A7873" },
          { label: "Suspended", value: kpis.suspended_businesses, icon: Ban, color: C.coral },
          { label: "Total Platform Users", value: kpis.total_users, icon: Users, color: C.amberDeep },
        ].map((k) => (
          <Card key={k.label} style={{ padding: 16 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span style={{ fontSize: 12.5, color: C.inkFaint, fontWeight: 600 }}>{k.label}</span>
              <k.icon size={16} color={k.color} />
            </div>
            <div style={{ fontSize: 24, fontWeight: 800, marginTop: 6, color: k.color }} className="font-mono">
              {k.value}
            </div>
          </Card>
        ))}
      </div>

      {/* Filter & Refresh Toolbar */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 14 }}>
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", flex: 1 }}>
          <div style={{ position: "relative", minWidth: 260, flex: "0 1 320px" }}>
            <Search size={14} color={C.inkFaint} style={{ position: "absolute", left: 10, top: 10 }} />
            <input
              type="text"
              placeholder="Search businesses or users..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              style={{ width: "100%", padding: "8px 12px 8px 32px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13 }}
            />
          </div>
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            style={{ padding: "8px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13, background: "#fff" }}
          >
            <option value="all">All Statuses</option>
            <option value="active">Active Only</option>
            <option value="suspended">Suspended Only</option>
          </select>
        </div>
        <Btn variant="ghost" size="sm" onClick={loadAdminData} disabled={loading}>
          <RefreshCw size={13} /> {loading ? "Refreshing..." : "Refresh"}
        </Btn>
      </div>

      {/* Registered Businesses Table */}
      <Card style={{ padding: 0, overflow: "hidden", marginBottom: 18 }}>
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
            <thead>
              <tr style={{ background: C.bg, textAlign: "left" }}>
                {["Business", "Owner", "Industry", "Plan & AI Usage", "Users", "Status", "Registered", "Actions"].map((h) => (
                  <th key={h} style={{ padding: "11px 14px", color: C.inkFaint, fontWeight: 700, fontSize: 11.5, textAlign: h === "Actions" ? "right" : "left" }}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {loading && businesses.length === 0 ? (
                <tr><td colSpan={8} style={{ padding: 28, textAlign: "center", color: C.inkFaint }}>Loading registered businesses...</td></tr>
              ) : filteredBusinesses.length === 0 ? (
                <tr><td colSpan={8} style={{ padding: 28, textAlign: "center", color: C.inkFaint }}>No businesses match your filters.</td></tr>
              ) : (
                filteredBusinesses.map((b) => (
                  <tr key={b.id} style={{ borderTop: `1px solid ${C.line}` }}>
                    <td style={{ padding: "12px 14px" }}>
                      <div style={{ fontWeight: 700, color: C.navy }}>{b.name}</div>
                      {b.status === "active" && (
                        <button disabled={busy} onClick={async () => {
                          setBusy(true);
                          try { await onOpenWorkspace(b); }
                          catch (error) { showToast(error.message); }
                          finally { setBusy(false); }
                        }} style={{ border: 0, background: "none", color: "#086c65", fontWeight: 700, cursor: "pointer", padding: "5px 0", whiteSpace: "nowrap" }}>
                          Open workspace →
                        </button>
                      )}
                      <div style={{ fontSize: 11, color: C.inkFaint }} className="font-mono">{b.id.slice(0, 8)}...</div>
                    </td>
                    <td style={{ padding: "12px 14px" }}>
                      <div style={{ fontWeight: 600, color: C.ink }}>{b.owner_name}</div>
                      <div style={{ fontSize: 11.5, color: C.inkFaint }}>{b.owner_email}</div>
                    </td>
                    <td style={{ padding: "12px 14px", color: C.inkSoft }}>
                      {b.industry} · {b.currency}
                    </td>
                    <td style={{ padding: "12px 14px" }}>
                      <Badge tone="neutral">{b.plan}</Badge>
                      <div style={{ fontSize: 11, color: C.inkFaint, marginTop: 3 }} className="font-mono">
                        {b.ai_queries_used} / {b.ai_query_allowance} AI
                      </div>
                    </td>
                    <td style={{ padding: "12px 14px" }} className="font-mono">{b.user_count}</td>
                    <td style={{ padding: "12px 14px" }}>
                      <Badge tone={b.status === "active" ? "ok" : "critical"}>{b.status}</Badge>
                    </td>
                    <td style={{ padding: "12px 14px", fontSize: 12, color: C.inkFaint }}>
                      {b.created_at ? new Date(b.created_at).toLocaleDateString() : "—"}
                    </td>
                    <td style={{ padding: "12px 14px", textAlign: "right" }}>
                      <div style={{ display: "inline-flex", gap: 6 }}>
                        <Btn variant="ghost" size="sm" onClick={() => setSelectedBiz(b)}>
                          <Eye size={13} /> Users
                        </Btn>
                        <Btn
                          variant="ghost"
                          size="sm"
                          onClick={() => {
                            setPlanModalBiz(b);
                            setPlanForm({ plan: b.plan || "standard", ai_query_allowance: b.ai_query_allowance || 500 });
                          }}
                        >
                          <CreditCard size={13} /> Plan
                        </Btn>
                        <Btn
                          variant="ghost"
                          size="sm"
                          onClick={() =>
                            setConfirmBizStatus({
                              biz: b,
                              nextStatus: b.status === "active" ? "suspended" : "active",
                            })
                          }
                        >
                          {b.status === "active" ? (
                            <span style={{ color: C.coral }}>Suspend</span>
                          ) : (
                            <span style={{ color: "#0A7873" }}>Activate</span>
                          )}
                        </Btn>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </Card>

      {/* Platform Audit Logs */}
      {auditLogs.length > 0 && (
        <Card>
          <div style={{ fontWeight: 700, marginBottom: 10, display: "flex", alignItems: "center", gap: 6 }}>
            <ListChecks size={15} /> Recent Platform Audit Activity
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 220, overflowY: "auto" }} className="vantage-scroll">
            {auditLogs.map((a, idx) => (
              <div key={a.id || idx} style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, fontSize: 12.5, padding: "6px 10px", borderRadius: 7, background: C.bg }}>
                <div>
                  <strong style={{ color: C.navy }}>{a.action}</strong>
                  <span style={{ color: C.inkFaint }}> · {a.entity_type} ({String(a.business_id || "").slice(0, 8)})</span>
                </div>
                <span style={{ color: C.inkFaint, fontSize: 11 }}>
                  {a.created_at ? new Date(a.created_at).toLocaleString() : ""}
                </span>
              </div>
            ))}
          </div>
        </Card>
      )}

      {/* Business Users Modal */}
      {selectedBiz && (
        <div
          style={{ position: "fixed", inset: 0, background: "rgba(15, 23, 42, 0.45)", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 9999, padding: 16 }}
          onClick={() => setSelectedBiz(null)}
        >
          <div
            style={{ background: "#fff", borderRadius: 16, width: "100%", maxWidth: 680, maxHeight: "85vh", display: "flex", flexDirection: "column", overflow: "hidden", border: `1px solid ${C.line}` }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "14px 18px", borderBottom: `1px solid ${C.line}`, background: C.bg }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 15, color: C.navy }}>{selectedBiz.name} — Users & Roles</div>
                <div style={{ fontSize: 12, color: C.inkFaint }}>{selectedBiz.users?.length || 0} account(s)</div>
              </div>
              <button onClick={() => setSelectedBiz(null)} style={{ background: "none", border: "none", cursor: "pointer" }}><X size={18} /></button>
            </div>
            <div style={{ overflowY: "auto", padding: 16 }}>
              {(selectedBiz.users || []).length === 0 ? (
                <div style={{ color: C.inkFaint, fontSize: 13 }}>No users found for this business.</div>
              ) : (
                <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
                  <thead>
                    <tr style={{ textAlign: "left", color: C.inkFaint, fontSize: 11.5 }}>
                      <th style={{ padding: "8px 10px" }}>User</th>
                      <th style={{ padding: "8px 10px" }}>Role</th>
                      <th style={{ padding: "8px 10px" }}>Status</th>
                      <th style={{ padding: "8px 10px", textAlign: "right" }}>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selectedBiz.users.map((u) => (
                      <tr key={u.id} style={{ borderTop: `1px solid ${C.line}` }}>
                        <td style={{ padding: "10px" }}>
                          <div style={{ fontWeight: 600 }}>{u.full_name}</div>
                          <div style={{ fontSize: 11.5, color: C.inkFaint }}>{u.email}</div>
                        </td>
                        <td style={{ padding: "10px" }}>
                          <select
                            disabled={u.id === adminId} value={u.role}
                            onChange={(e) => handleChangeUserRole(u, e.target.value)}
                            style={{ padding: "4px 8px", borderRadius: 6, border: `1px solid ${C.line}`, fontSize: 12, background: "#fff" }}
                          >
                            {["owner", "hr_officer", "manager", "staff", "cashier", "admin"].map((r) => (
                              <option key={r} value={r}>{r}</option>
                            ))}
                          </select>
                        </td>
                        <td style={{ padding: "10px" }}>
                          <Badge tone={u.status === "active" ? "ok" : "critical"}>{u.status}</Badge>
                        </td>
                        <td style={{ padding: "10px", textAlign: "right" }}>
                          <Btn variant="ghost" size="sm" disabled={u.id === adminId} onClick={() => handleToggleUserStatus(u)}>
                            {u.status === "active" ? "Suspend" : "Activate"}
                          </Btn>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Change Plan Modal */}
      {planModalBiz && (
        <div
          style={{ position: "fixed", inset: 0, background: "rgba(15, 23, 42, 0.45)", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 9999, padding: 16 }}
          onClick={() => setPlanModalBiz(null)}
        >
          <div
            style={{ background: "#fff", borderRadius: 16, width: "100%", maxWidth: 420, overflow: "hidden", border: `1px solid ${C.line}` }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "14px 18px", borderBottom: `1px solid ${C.line}`, background: C.bg }}>
              <div style={{ fontWeight: 700, fontSize: 15, color: C.navy }}>Update Plan — {planModalBiz.name}</div>
              <button onClick={() => setPlanModalBiz(null)} style={{ background: "none", border: "none", cursor: "pointer" }}><X size={18} /></button>
            </div>
            <form onSubmit={handleSavePlan} style={{ padding: 18, display: "flex", flexDirection: "column", gap: 12 }}>
              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 700, marginBottom: 4 }}>Subscription Plan</label>
                <select
                  value={planForm.plan}
                  onChange={(e) => setPlanForm({ ...planForm, plan: e.target.value })}
                  style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13 }}
                >
                  <option value="basic">Basic (200 AI/mo)</option>
                  <option value="standard">Standard (500 AI/mo)</option>
                  <option value="pro">Pro (1,500 AI/mo)</option>
                  <option value="premium">Premium (2,000 AI/mo)</option>
                  <option value="enterprise">Enterprise (10,000 AI/mo)</option>
                </select>
              </div>
              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 700, marginBottom: 4 }}>AI Query Allowance</label>
                <input
                  type="number"
                  min="10"
                  max="100000"
                  value={planForm.ai_query_allowance}
                  onChange={(e) => setPlanForm({ ...planForm, ai_query_allowance: Number(e.target.value) })}
                  style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13 }}
                />
              </div>
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 6 }}>
                <Btn type="button" variant="ghost" size="sm" onClick={() => setPlanModalBiz(null)}>Cancel</Btn>
                <Btn type="submit" variant="primary" size="sm" disabled={busy}>{busy ? "Saving..." : "Save Plan"}</Btn>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Confirm Business Suspend / Activate */}
      <ConfirmDialog
        open={!!confirmBizStatus}
        title={confirmBizStatus?.nextStatus === "suspended" ? "Suspend this business?" : "Activate this business?"}
        body={
          confirmBizStatus
            ? `"${confirmBizStatus.biz.name}" will ${confirmBizStatus.nextStatus === "suspended" ? "lose login access" : "regain login access"} immediately.`
            : ""
        }
        confirmLabel={confirmBizStatus?.nextStatus === "suspended" ? "Suspend Business" : "Activate Business"}
        danger={confirmBizStatus?.nextStatus === "suspended"}
        onCancel={() => setConfirmBizStatus(null)}
        onConfirm={handleConfirmStatus}
      />
    </ViewWrap>
  );
}
