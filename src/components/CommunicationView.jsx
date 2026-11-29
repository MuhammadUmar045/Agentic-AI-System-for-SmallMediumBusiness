import React, { useState } from "react";
import { Send, RefreshCcw, Plus, Trash2 } from "lucide-react";
import { C } from "../data/constants.js";
import { useAppState } from "../context/AppStateContext.jsx";
import { Card, Btn, Badge } from "./Primitives.jsx";
import ViewWrap from "./ViewWrap.jsx";

export default function CommunicationView({ showToast }) {
  const { state, dispatch } = useAppState();
  const drafts = state.drafts || [];
  const [tab, setTab] = useState("unsent");
  const visible = drafts.filter((d) => (tab === "unsent" ? !d.sent : d.sent));
  const [selectedId, setSelectedId] = useState(drafts[0]?.id);
  const selected = visible.find((d) => d.id === selectedId) || visible[0] || null;
  const [showNew, setShowNew] = useState(false);
  const [newForm, setNewForm] = useState({ customer: "", draftType: "Follow-up", text: "" });
  const bizName = state.business?.name || "our store";

  const updateText = (text) => dispatch({ type: "UPDATE_DRAFT_TEXT", id: selected.id, text });
  const regenerate = () => {
    updateText(
      selected.text
        ? `${selected.text} — Thank you for shopping with ${bizName}!`
        : `Hi ${selected.customer}, thank you for choosing ${bizName}! Let us know if we can help with your next order.`
    );
    showToast("Draft regenerated.");
  };
  const sendDraft = () => { dispatch({ type: "SEND_DRAFT", id: selected.id }); showToast(`Sent to ${selected.customer}.`); };
  const deleteDraft = (id) => {
    dispatch({ type: "DELETE_DRAFT", id });
    showToast("Draft deleted.");
  };
  const createDraft = (e) => {
    e.preventDefault();
    if (!newForm.customer.trim() || !newForm.text.trim()) {
      showToast("Customer name and message text are required.");
      return;
    }
    dispatch({
      type: "ADD_DRAFT",
      customer: newForm.customer.trim(),
      draftType: newForm.draftType,
      text: newForm.text.trim(),
    });
    setTab("unsent");
    setNewForm({ customer: "", draftType: "Follow-up", text: "" });
    setShowNew(false);
    showToast(`Draft created for ${newForm.customer.trim()}.`);
  };

  return (
    <ViewWrap title="Customer Communication" subtitle="Drafted from each customer's order history — nothing sends without your review.">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10, marginBottom: 14 }}>
        <div style={{ display: "flex", gap: 4, background: C.bg, borderRadius: 10, padding: 4, width: "fit-content" }}>
          {[{ id: "unsent", label: "Unsent" }, { id: "sent", label: "Sent history" }].map((tb) => (
            <button key={tb.id} className="vantage-focus" onClick={() => setTab(tb.id)} style={{
              padding: "7px 14px", borderRadius: 8, border: "none", fontSize: 12.5, fontWeight: 700,
              background: tab === tb.id ? "#fff" : "transparent", color: tab === tb.id ? C.navy : C.inkFaint,
            }}>{tb.label} ({drafts.filter((d) => (tb.id === "unsent" ? !d.sent : d.sent)).length})</button>
          ))}
        </div>
        <Btn variant="primary" size="sm" onClick={() => setShowNew((v) => !v)}>
          <Plus size={14} /> New Draft
        </Btn>
      </div>

      {showNew && (
        <Card style={{ marginBottom: 16 }}>
          <form onSubmit={createDraft} style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 180px", gap: 10 }}>
              <input
                required
                placeholder="Customer name"
                value={newForm.customer}
                onChange={(e) => setNewForm({ ...newForm, customer: e.target.value })}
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
                <option value="Promo">Promo</option>
                <option value="Payment Reminder">Payment Reminder</option>
              </select>
            </div>
            <textarea
              required
              rows={3}
              placeholder={`Write message for ${bizName} customer...`}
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

      <div style={{ display: "grid", gridTemplateColumns: "260px 1fr", gap: 16 }} className="vantage-grid-2">
        <Card style={{ padding: 8 }}>
          {visible.length === 0 && <div style={{ padding: 12, fontSize: 13, color: C.inkFaint }}>Nothing here yet.</div>}
          {visible.map((d) => (
            <button key={d.id} className="vantage-focus" onClick={() => setSelectedId(d.id)} style={{
              display: "block", width: "100%", textAlign: "left", padding: 12, borderRadius: 10, border: "none",
              background: selected?.id === d.id ? C.bg : "transparent", marginBottom: 4,
            }}>
              <div style={{ fontWeight: 700, fontSize: 13.5 }}>{d.customer}</div>
              <div style={{ fontSize: 12, color: C.inkFaint, marginTop: 2 }}>{d.type}</div>
              {d.sent && <Badge tone="ok">Sent</Badge>}
            </button>
          ))}
        </Card>
        {selected ? (
          <Card>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
              <div>
                <div style={{ fontWeight: 700 }}>{selected.customer}</div>
                <div style={{ fontSize: 12, color: C.inkFaint }}>{selected.type} · drafted using purchase history context</div>
              </div>
              {selected.sent && <Badge tone="ok">Sent</Badge>}
            </div>
            <textarea value={selected.text} disabled={selected.sent} onChange={(e) => updateText(e.target.value)} rows={6}
              className="vantage-focus" style={{ width: "100%", padding: 14, borderRadius: 10, border: `1.5px solid ${C.line}`, fontSize: 14, resize: "vertical" }} />
            <div style={{ display: "flex", gap: 8, marginTop: 12, justifyContent: "space-between", flexWrap: "wrap" }}>
              <div style={{ display: "flex", gap: 8 }}>
                <Btn variant="ghost" onClick={regenerate} disabled={selected.sent}><RefreshCcw size={14} /> Regenerate</Btn>
                <Btn variant="primary" onClick={sendDraft} disabled={selected.sent}><Send size={14} /> {selected.sent ? "Sent" : "Send"}</Btn>
              </div>
              <Btn variant="ghost" onClick={() => deleteDraft(selected.id)}><Trash2 size={14} color={C.coral} /> Delete</Btn>
            </div>
          </Card>
        ) : (
          <Card style={{ display: "flex", alignItems: "center", justifyContent: "center", minHeight: 180, color: C.inkFaint, fontSize: 13.5 }}>
            {tab === "unsent" ? "No unsent drafts. Click \"New Draft\" to compose one." : "No sent messages yet."}
          </Card>
        )}
      </div>
    </ViewWrap>
  );
}
