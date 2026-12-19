import React, { useCallback, useEffect, useRef, useState } from "react";
import { Wifi, WifiOff, Laptop2, RotateCw, Store } from "lucide-react";
import { C } from "../data/constants.js";
import { useAppState } from "../context/AppStateContext.jsx";
import { getAccessToken, posListSales } from "../utils/api.js";
import { Card, Btn } from "./Primitives.jsx";
import ViewWrap from "./ViewWrap.jsx";

const SYNC_INTERVAL_MS = 15000;

// Shows sales actually recorded by the Counter Register (POST /api/pos/checkout),
// pulled from the backend. Nothing here is simulated.
export default function ConnectPOSView({ showToast, onNavigate }) {
  const { state, dispatch } = useAppState();
  const { status, lastSync, sales = [], error } = state.pos;
  const [syncing, setSyncing] = useState(false);
  const busyRef = useRef(false);
  const signedIn = Boolean(getAccessToken());

  const sync = useCallback(async (manual = false) => {
    if (!getAccessToken() || busyRef.current) return;
    busyRef.current = true;
    setSyncing(true);
    try {
      const rows = await posListSales(100);
      dispatch({ type: "POS_SYNCED", sales: Array.isArray(rows) ? rows : [] });
      if (manual) showToast(`POS synced — ${Array.isArray(rows) ? rows.length : 0} sale(s) on record.`);
    } catch (err) {
      dispatch({ type: "POS_SYNC_ERROR", error: err?.message });
      if (manual) showToast(err?.message || "Couldn't sync POS sales.");
    } finally {
      busyRef.current = false;
      setSyncing(false);
    }
  }, [dispatch, showToast]);

  useEffect(() => {
    if (!signedIn) return undefined;
    sync();
    const timer = setInterval(() => sync(), SYNC_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [signedIn, sync]);

  const today = new Date().toDateString();
  const todaysSales = sales.filter((s) => s.created_at && new Date(s.created_at).toDateString() === today);
  const todaysTotal = todaysSales.reduce((sum, s) => sum + (Number(s.total) || 0), 0);
  const connected = signedIn && status === "connected";
  const failed = signedIn && status === "error";

  return (
    <ViewWrap title="Connect POS" subtitle="Sales rung up on the Counter Register sync here and into Finance and Analytics automatically.">
      <Card style={{ background: C.navyDeep, border: "none", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 20, flexWrap: "wrap" }}>
        <div>
          <div style={{ color: C.amber, fontSize: 12, fontWeight: 700, letterSpacing: .4, textTransform: "uppercase", marginBottom: 8 }}>Vantage POS · Counter Register</div>
          <div className="font-display" style={{ color: "#fff", fontSize: 20, fontWeight: 600, marginBottom: 6 }}>Ring up sales from any browser on your counter device.</div>
          <div style={{ color: "rgba(255,255,255,.65)", fontSize: 13.5, maxWidth: 440 }}>
            Open the Counter Register on the device at your till and sign in with this business account.
            Every completed sale updates stock, the ledger and this page.
          </div>
        </div>
        {onNavigate && (
          <Btn variant="amber" onClick={() => onNavigate("pos")}>
            <Store size={14} /> Open Counter Register (POS)
          </Btn>
        )}
      </Card>

      <Card style={{ marginTop: 16 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <div style={{
              width: 42, height: 42, borderRadius: 11, display: "flex", alignItems: "center", justifyContent: "center",
              background: connected ? C.tealSoft : C.bg,
            }}>
              {connected ? <Wifi size={19} color="#0A7873" /> : failed ? <WifiOff size={19} color={C.coral} /> : <Laptop2 size={19} color={C.inkFaint} />}
            </div>
            <div>
              <div style={{ fontWeight: 700, fontSize: 14.5 }}>
                {!signedIn && "Sign in to sync POS sales"}
                {signedIn && !connected && !failed && "Connecting to the POS service…"}
                {connected && "Connected — syncing sales from the Counter Register"}
                {failed && "Can't reach the POS service"}
              </div>
              <div style={{ fontSize: 12.5, color: failed ? C.coral : C.inkFaint, marginTop: 2 }}>
                {connected && `Last synced: ${lastSync ? new Date(lastSync).toLocaleTimeString() : "—"} · refreshes every ${SYNC_INTERVAL_MS / 1000}s`}
                {failed && (error || "Check your connection and try again.")}
              </div>
            </div>
          </div>
          {signedIn && (
            <Btn variant="ghost" size="sm" onClick={() => sync(true)} disabled={syncing}>
              <RotateCw size={14} className={syncing ? "spin" : ""} /> {syncing ? "Syncing…" : "Sync now"}
            </Btn>
          )}
        </div>
      </Card>

      {connected && (
        <div className="anim-in">
          <div className="vantage-grid-3" style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: 14, marginTop: 16 }}>
            <Card style={{ padding: 16 }}>
              <div style={{ fontSize: 12.5, color: C.inkFaint, fontWeight: 600 }}>Today's POS sales</div>
              <div className="font-mono" style={{ fontSize: 20, fontWeight: 700, margin: "6px 0" }}>₨{todaysTotal.toLocaleString()}</div>
            </Card>
            <Card style={{ padding: 16 }}>
              <div style={{ fontSize: 12.5, color: C.inkFaint, fontWeight: 600 }}>Transactions today</div>
              <div className="font-mono" style={{ fontSize: 20, fontWeight: 700, margin: "6px 0" }}>{todaysSales.length}</div>
            </Card>
            <Card style={{ padding: 16 }}>
              <div style={{ fontSize: 12.5, color: C.inkFaint, fontWeight: 600 }}>Sales on record</div>
              <div className="font-mono" style={{ fontSize: 20, fontWeight: 700, margin: "6px 0" }}>{sales.length}</div>
            </Card>
          </div>

          <div style={{ marginTop: 18 }}>
            <div style={{ fontWeight: 700, marginBottom: 8 }}>Recent sales from the Counter Register</div>
            <Card style={{ padding: 0, overflow: "hidden" }}>
              {sales.length === 0 ? (
                <div style={{ padding: 20, textAlign: "center", color: C.inkFaint, fontSize: 13.5 }}>
                  No sales yet. Complete a sale on the Counter Register and it will appear here.
                </div>
              ) : sales.slice(0, 50).map((s, i) => (
                <div key={s.id || s.invoice_number || i} style={{ display: "flex", justifyContent: "space-between", padding: "11px 16px", borderTop: i ? `1px solid ${C.line}` : "none", fontSize: 13.5, flexWrap: "wrap", gap: 6 }}>
                  <span className="font-mono">{s.invoice_number || s.invoice || "—"}</span>
                  {/* Rows come from the server (snake_case) or, before the first sync, from sales
                      the Counter Register stored locally (camelCase, items as an array). Only
                      render strings here: rendering a raw object crashes the whole app. */}
                  <span style={{ color: C.inkSoft }}>{String(s.customer_name || s.customer || "Walk-in Customer")}</span>
                  <span style={{ color: C.inkFaint, textTransform: "capitalize" }}>{String(s.payment_method || s.paymentMethod || "")}</span>
                  <span style={{ color: C.inkFaint }}>{s.created_at ? new Date(s.created_at).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) : [s.date, s.time].filter(Boolean).join(" ")}</span>
                  <span className="font-mono" style={{ fontWeight: 700 }}>₨{Number(s.total || 0).toLocaleString()}</span>
                </div>
              ))}
            </Card>
          </div>
        </div>
      )}
    </ViewWrap>
  );
}
