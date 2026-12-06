import React, { useState, useEffect, useCallback } from "react";
import { Send, RefreshCcw, Plus, Trash2, CheckCircle2, AlertTriangle, Clock, MessageCircle } from "lucide-react";
import { C } from "../data/constants.js";
import { useAppState } from "../context/AppStateContext.jsx";
import { openWhatsAppChat } from "../utils/whatsapp.js";
import {
  getAccessToken,
  commList,
  commCreate,
  commUpdate,
  commApprove,
  commSend,
  commDelete,
} from "../utils/api.js";
import { Card, Btn, Badge } from "./Primitives.jsx";
import ViewWrap from "./ViewWrap.jsx";

const STATUS_META = {
  draft: { label: "Draft", tone: "neutral" },
  pending_approval: { label: "Pending Approval", tone: "warning" },
  sent: { label: "Sent", tone: "ok" },
  failed: { label: "Failed", tone: "negative" },
};

export default function CommunicationView({ showToast }) {
  const { state, dispatch } = useAppState();
  const isAuth = Boolean(getAccessToken());
  const bizName = state.business?.name || "our store";

  const [dbComms, setDbComms] = useState([]);
  const [loading, setLoading] = useState(false);
  const [sending, setSending] = useState(false);
  const [tab, setTab] = useState("unsent");
  const [selectedId, setSelectedId] = useState(null);
  const [editBody, setEditBody] = useState("");
  const [editEmail, setEditEmail] = useState("");
  const [editPhone, setEditPhone] = useState("");
  const [editSubject, setEditSubject] = useState("");
  const [showNew, setShowNew] = useState(false);
  const [newForm, setNewForm] = useState({
    customer: "",
    email: "",
    phone: "",
    subject: "",
    draftType: "Follow-up",
    text: "",
  });

  const loadComms = useCallback(async () => {
    if (!isAuth) return;
    setLoading(true);
    try {
      const rows = await commList();
      setDbComms(Array.isArray(rows) ? rows : []);
    } catch {
      // Fallback gracefully
    } finally {
      setLoading(false);
    }
  }, [isAuth]);

  useEffect(() => {
    loadComms();
  }, [loadComms]);

  const records = isAuth
    ? dbComms.map((c) => ({
        id: c.id,
        customer: c.recipient_name || "Recipient",
        email: c.recipient_email || "",
        phone: c.recipient_phone || "",
        subject: c.subject || "",
        type: c.draft_type || "Follow-up",
        channel: c.channel || "email",
        text: c.message || "",
        status: c.status || "draft",
        sent: c.status === "sent",
        po_reference: c.po_reference,
        error_message: c.error_message,
        created_at: c.created_at,
      }))
    : (state.drafts || []).map((d) => ({
        ...d,
        status: d.sent ? "sent" : "draft",
        email: "",
        phone: d.phone || "",
        subject: d.type,
      }));

  const visible = records.filter((d) =>
    tab === "unsent" ? d.status !== "sent" : d.status === "sent"
  );
  const selected = visible.find((d) => d.id === selectedId) || visible[0] || null;

  useEffect(() => {
    if (selected) {
      setEditBody(selected.text || "");
      setEditEmail(selected.email || "");
      setEditPhone(selected.phone || "");
      setEditSubject(selected.subject || "");
    }
  }, [selected?.id, selected?.text, selected?.email, selected?.phone, selected?.subject]);

  const handleSaveEdit = async () => {
    if (!selected) return;
    if (isAuth) {
      try {
        await commUpdate(selected.id, {
          message: editBody,
          recipient_email: editEmail,
          recipient_phone: editPhone,
          subject: editSubject,
        });
        showToast("Changes saved.");
        loadComms();
      } catch (err) {
        showToast(err.message || "Failed to save changes.", "error");
      }
      return;
    }
    dispatch({ type: "UPDATE_DRAFT_TEXT", id: selected.id, text: editBody });
    showToast("Draft updated.");
  };

  const handleSendWhatsApp = async () => {
    if (!selected) return;
    const opened = openWhatsAppChat(editPhone, editBody, showToast);
    if (!opened) return;
    if (isAuth) {
      try {
        await commUpdate(selected.id, {
          message: editBody,
          recipient_email: editEmail,
          recipient_phone: editPhone,
          subject: editSubject,
        });
      } catch {
        // Non-blocking: WhatsApp draft already opened in browser
      }
    }
    showToast(`Opened WhatsApp with draft message for ${selected.customer}. Review and send manually in WhatsApp.`);
  };

  const regenerate = () => {
    const next = editBody
      ? `${editBody}\n\nBest regards,\n${bizName}`
      : `Hi ${selected?.customer || "there"}, thank you for choosing ${bizName}! Please let us know if you need anything else.`;
    setEditBody(next);
    if (!isAuth && selected) {
      dispatch({ type: "UPDATE_DRAFT_TEXT", id: selected.id, text: next });
    }
    showToast("Draft updated — review and click Save or Send.");
  };

  const handleApprove = async () => {
    if (!selected || !isAuth) return;
    try {
      await commApprove(selected.id);
      showToast("Communication approved and ready to send.");
      loadComms();
    } catch (err) {
      showToast(err.message || "Approval failed.", "error");
    }
  };

  const sendDraft = async () => {
    if (!selected) return;
    if (isAuth) {
      setSending(true);
      try {
        // Persist latest edits before sending
        await commUpdate(selected.id, {
          message: editBody,
          recipient_email: editEmail,
          subject: editSubject,
        });
        await commSend(selected.id);
        showToast(`Email sent to ${selected.customer}.`);
        loadComms();
      } catch (err) {
        showToast(err.message || "Delivery failed.", "error");
        loadComms();
      } finally {
        setSending(false);
      }
      return;
    }
    dispatch({ type: "SEND_DRAFT", id: selected.id });
    showToast(`Sent to ${selected.customer}.`);
  };

  const deleteDraft = async (id) => {
    if (isAuth) {
      try {
        await commDelete(id);
        showToast("Communication deleted.");
        loadComms();
      } catch (err) {
        showToast(err.message || "Failed to delete.", "error");
      }
      return;
    }
    dispatch({ type: "DELETE_DRAFT", id });
    showToast("Draft deleted.");
  };

  const createDraft = async (e) => {
    e.preventDefault();
    if (!newForm.customer.trim() || !newForm.text.trim()) {
      showToast("Recipient name and message text are required.", "error");
      return;
    }
    if (isAuth) {
      try {
        const created = await commCreate({
          recipient_name: newForm.customer.trim(),
          recipient_email: newForm.email.trim(),
          recipient_phone: newForm.phone.trim(),
          subject: newForm.subject.trim() || `${newForm.draftType} — ${newForm.customer.trim()}`,
          draft_type: newForm.draftType,
          message: newForm.text.trim(),
          channel: "email",
          status: "draft",
        });
        setTab("unsent");
        setSelectedId(created.id);
        setNewForm({ customer: "", email: "", phone: "", subject: "", draftType: "Follow-up", text: "" });
        setShowNew(false);
        showToast(`Draft created for ${created.recipient_name}.`);
        loadComms();
      } catch (err) {
        showToast(err.message || "Failed to create draft.", "error");
      }
      return;
    }
    dispatch({
      type: "ADD_DRAFT",
      customer: newForm.customer.trim(),
      draftType: newForm.draftType,
      text: newForm.text.trim(),
    });
    setTab("unsent");
    setNewForm({ customer: "", email: "", subject: "", draftType: "Follow-up", text: "" });
    setShowNew(false);
    showToast(`Draft created for ${newForm.customer.trim()}.`);
  };

  return (
    <ViewWrap title="Customer & Supplier Communication" subtitle="Review, approve, edit, and send supplier purchase orders and customer messages.">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10, marginBottom: 14 }}>
        <div style={{ display: "flex", gap: 4, background: C.bg, borderRadius: 10, padding: 4, width: "fit-content" }}>
          {[
            { id: "unsent", label: "Drafts / Queue", count: records.filter((d) => d.status !== "sent").length },
            { id: "sent", label: "Sent history", count: records.filter((d) => d.status === "sent").length },
          ].map((tb) => (
            <button
              key={tb.id}
              className="vantage-focus"
              onClick={() => setTab(tb.id)}
              style={{
                padding: "7px 14px",
                borderRadius: 8,
                border: "none",
                fontSize: 12.5,
                fontWeight: 700,
                background: tab === tb.id ? "#fff" : "transparent",
                color: tab === tb.id ? C.navy : C.inkFaint,
              }}
            >
              {tb.label} ({tb.count})
            </button>
          ))}
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          {isAuth && (
            <Btn variant="ghost" size="sm" onClick={loadComms} disabled={loading}>
              <RefreshCcw size={13} /> Refresh
            </Btn>
          )}
          <Btn variant="primary" size="sm" onClick={() => setShowNew((v) => !v)}>
            <Plus size={14} /> New Draft
          </Btn>
        </div>
      </div>

      {showNew && (
        <Card style={{ marginBottom: 16 }}>
          <form onSubmit={createDraft} style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr 150px", gap: 10 }}>
              <input
                required
                placeholder="Recipient / Supplier name *"
                value={newForm.customer}
                onChange={(e) => setNewForm({ ...newForm, customer: e.target.value })}
                className="vantage-focus"
                style={{ padding: "8px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
              />
              <input
                type="email"
                placeholder="Recipient email (optional)"
                value={newForm.email}
                onChange={(e) => setNewForm({ ...newForm, email: e.target.value })}
                className="vantage-focus"
                style={{ padding: "8px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
              />
              <input
                type="tel"
                placeholder="WhatsApp phone (e.g. +92 300 1234567)"
                value={newForm.phone}
                onChange={(e) => setNewForm({ ...newForm, phone: e.target.value })}
                className="vantage-focus"
                style={{ padding: "8px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
              />
              <select
                value={newForm.draftType}
                onChange={(e) => setNewForm({ ...newForm, draftType: e.target.value })}
                className="vantage-focus"
                style={{ padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5, background: "#fff" }}
              >
                <option value="Follow-up">Follow-up</option>
                <option value="Purchase Order">Purchase Order</option>
                <option value="Promo">Promo</option>
                <option value="Payment Reminder">Payment Reminder</option>
              </select>
            </div>
            <input
              placeholder="Email subject"
              value={newForm.subject}
              onChange={(e) => setNewForm({ ...newForm, subject: e.target.value })}
              className="vantage-focus"
              style={{ padding: "8px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5 }}
            />
            <textarea
              required
              rows={3}
              placeholder={`Write message for ${bizName}...`}
              value={newForm.text}
              onChange={(e) => setNewForm({ ...newForm, text: e.target.value })}
              className="vantage-focus"
              style={{ padding: "10px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13.5, resize: "vertical" }}
            />
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <Btn variant="ghost" size="sm" onClick={() => setShowNew(false)}>Cancel</Btn>
              <Btn variant="primary" size="sm" type="submit">Save Draft</Btn>
            </div>
          </form>
        </Card>
      )}

      <div style={{ display: "grid", gridTemplateColumns: "280px 1fr", gap: 16 }} className="vantage-grid-2">
        <Card style={{ padding: 8 }}>
          {loading && <div style={{ padding: 12, fontSize: 13, color: C.inkFaint }}>Loading communications…</div>}
          {!loading && visible.length === 0 && <div style={{ padding: 12, fontSize: 13, color: C.inkFaint }}>Nothing here yet.</div>}
          {visible.map((d) => {
            const meta = STATUS_META[d.status] || STATUS_META.draft;
            return (
              <button
                key={d.id}
                className="vantage-focus"
                onClick={() => setSelectedId(d.id)}
                style={{
                  display: "block",
                  width: "100%",
                  textAlign: "left",
                  padding: 12,
                  borderRadius: 10,
                  border: "none",
                  background: selected?.id === d.id ? C.bg : "transparent",
                  marginBottom: 4,
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                  <span style={{ fontWeight: 700, fontSize: 13.5 }}>{d.customer}</span>
                  <Badge tone={meta.tone}>{meta.label}</Badge>
                </div>
                <div style={{ fontSize: 12, color: C.inkFaint, marginTop: 3 }}>
                  {d.type}{d.po_reference ? ` · ${d.po_reference}` : ""}
                </div>
              </button>
            );
          })}
        </Card>

        {selected ? (
          <Card>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12, flexWrap: "wrap", gap: 8 }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 15 }}>{selected.customer}</div>
                <div style={{ fontSize: 12, color: C.inkFaint }}>
                  {selected.type}{selected.po_reference ? ` · ${selected.po_reference}` : ""}
                </div>
              </div>
              <Badge tone={(STATUS_META[selected.status] || STATUS_META.draft).tone}>
                {(STATUS_META[selected.status] || STATUS_META.draft).label}
              </Badge>
            </div>

            {selected.status === "failed" && selected.error_message && (
              <div style={{ marginBottom: 12, padding: "10px 12px", borderRadius: 8, background: C.coralSoft, color: C.coral, fontSize: 12.5, display: "flex", alignItems: "center", gap: 8 }}>
                <AlertTriangle size={15} style={{ flexShrink: 0 }} />
                <span>{selected.error_message}</span>
              </div>
            )}

            {selected.status === "pending_approval" && (
              <div style={{ marginBottom: 12, padding: "10px 12px", borderRadius: 8, background: C.amberSoft, color: C.amberDeep, fontSize: 12.5, display: "flex", alignItems: "center", gap: 8 }}>
                <Clock size={15} style={{ flexShrink: 0 }} />
                <span>Awaiting human approval before sending. Review the recipient email and message, then click Approve or Send.</span>
              </div>
            )}

            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 10, marginBottom: 10 }}>
              <div>
                <label style={{ fontSize: 11.5, fontWeight: 700, color: C.inkFaint }}>Recipient Email</label>
                <input
                  type="email"
                  disabled={selected.sent}
                  placeholder="supplier@example.com"
                  value={editEmail}
                  onChange={(e) => setEditEmail(e.target.value)}
                  className="vantage-focus"
                  style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13, marginTop: 4 }}
                />
              </div>
              <div>
                <label style={{ fontSize: 11.5, fontWeight: 700, color: C.inkFaint }}>Recipient Phone (WhatsApp)</label>
                <input
                  type="tel"
                  disabled={selected.sent}
                  placeholder="+92 300 1234567"
                  value={editPhone}
                  onChange={(e) => setEditPhone(e.target.value)}
                  className="vantage-focus"
                  style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13, marginTop: 4 }}
                />
              </div>
              <div>
                <label style={{ fontSize: 11.5, fontWeight: 700, color: C.inkFaint }}>Subject</label>
                <input
                  disabled={selected.sent}
                  placeholder="Email subject"
                  value={editSubject}
                  onChange={(e) => setEditSubject(e.target.value)}
                  className="vantage-focus"
                  style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13, marginTop: 4 }}
                />
              </div>
            </div>

            <textarea
              value={editBody}
              disabled={selected.sent}
              onChange={(e) => setEditBody(e.target.value)}
              rows={7}
              className="vantage-focus"
              style={{ width: "100%", padding: 14, borderRadius: 10, border: `1.5px solid ${C.line}`, fontSize: 13.5, resize: "vertical" }}
            />

            <div style={{ display: "flex", gap: 8, marginTop: 12, justifyContent: "space-between", flexWrap: "wrap" }}>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <Btn variant="ghost" onClick={regenerate} disabled={selected.sent}><RefreshCcw size={14} /> Regenerate</Btn>
                {!selected.sent && <Btn variant="ghost" onClick={handleSaveEdit}>Save Edits</Btn>}
                {isAuth && selected.status === "pending_approval" && (
                  <Btn variant="ghost" onClick={handleApprove}><CheckCircle2 size={14} color={C.teal} /> Approve</Btn>
                )}
                <Btn
                  variant="primary"
                  onClick={handleSendWhatsApp}
                  disabled={selected.sent}
                  style={{ background: "#25D366", borderColor: "#25D366", color: "#fff" }}
                >
                  <MessageCircle size={14} /> Send via WhatsApp
                </Btn>
                <Btn variant="primary" onClick={sendDraft} disabled={selected.sent || sending}>
                  <Send size={14} /> {sending ? "Sending…" : selected.sent ? "Sent" : "Send Email"}
                </Btn>
              </div>
              <Btn variant="ghost" onClick={() => deleteDraft(selected.id)}><Trash2 size={14} color={C.coral} /> Delete</Btn>
            </div>
          </Card>
        ) : (
          <Card style={{ display: "flex", alignItems: "center", justifyContent: "center", minHeight: 200, color: C.inkFaint, fontSize: 13.5 }}>
            {tab === "unsent" ? "No drafts or pending messages. Click \"New Draft\" to compose one." : "No sent messages yet."}
          </Card>
        )}
      </div>
    </ViewWrap>
  );
}
