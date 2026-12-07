import React, { useState, useEffect, useCallback } from "react";
import { Mail, Save, RefreshCw, Unlink, CheckCircle2, AlertTriangle, ShieldCheck } from "lucide-react";
import { C } from "../../data/constants.js";
import { useAppState } from "../../context/AppStateContext.jsx";
import { Card, Btn, Badge } from "../Primitives.jsx";
import ViewWrap from "../ViewWrap.jsx";
import {
  accountGetConnections,
  accountUpdateConnections,
  accountGoogleStatus,
  accountGoogleAuthUrl,
  accountGoogleDisconnect,
  accountGetAutoReorder,
  accountSetAutoReorder,
} from "../../utils/api.js";

const GMAIL_STATUS_META = {
  connected: { text: "Connected", tone: "positive" },
  not_connected: { text: "Not Connected", tone: "neutral" },
  authorization_expired: { text: "Authorization Expired", tone: "warning" },
  reauthorization_required: { text: "Reauthorization Required", tone: "negative" },
};

export default function ConnectionsView({ showToast }) {
  const { state } = useAppState();
  const isOwner = state.role === "owner";

  const [connections, setConnections] = useState({
    smtp: {
      host: "smtp.example.com",
      port: 587,
      username: "notifications@vantage.pk",
      password: "",
      sender_email: "notifications@vantage.pk",
      use_tls: true,
    },
  });
  const [gmail, setGmail] = useState({
    status: "not_connected",
    email: null,
    oauth_configured: true,
    required_env_vars: [],
  });
  const [autoReorder, setAutoReorder] = useState(false);
  const [emailLogs, setEmailLogs] = useState([]);
  const [togglingAuto, setTogglingAuto] = useState(false);
  const [gmailBusy, setGmailBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const loadAll = useCallback(async () => {
    try {
      setLoading(true);
      const [connRes, gRes, autoRes] = await Promise.allSettled([
        accountGetConnections(),
        accountGoogleStatus(),
        isOwner ? accountGetAutoReorder() : Promise.resolve(null),
      ]);
      if (connRes.status === "fulfilled" && connRes.value) {
        setConnections((prev) => ({
          ...prev,
          smtp: connRes.value.smtp || {
            ...prev.smtp,
            host: connRes.value.smtp_host || prev.smtp.host,
            username: connRes.value.smtp_user || prev.smtp.username,
          },
        }));
      }
      if (gRes.status === "fulfilled" && gRes.value) {
        setGmail(gRes.value);
      }
      if (autoRes.status === "fulfilled" && autoRes.value) {
        setAutoReorder(Boolean(autoRes.value.auto_reorder_email));
        setEmailLogs(Array.isArray(autoRes.value.email_logs) ? autoRes.value.email_logs : []);
      }
    } catch (err) {
      showToast(err.message || "Failed to load connection settings.", "error");
    } finally {
      setLoading(false);
    }
  }, [isOwner, showToast]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("gmail_connected") === "1") {
      const em = params.get("gmail_email") || "your Google account";
      showToast(`Connected Gmail account: ${em}`);
      window.history.replaceState({}, "", window.location.pathname);
    } else if (params.get("gmail_error")) {
      showToast(`Google connection failed: ${params.get("gmail_error")}`, "error");
      window.history.replaceState({}, "", window.location.pathname);
    }
    loadAll();
  }, [loadAll, showToast]);

  const handleConnectGoogle = async () => {
    try {
      setGmailBusy(true);
      const res = await accountGoogleAuthUrl();
      if (res?.auth_url) {
        window.location.href = res.auth_url;
      }
    } catch (err) {
      showToast(err.message || "Failed to start Google OAuth flow.", "error");
      setGmailBusy(false);
    }
  };

  const handleDisconnectGoogle = async () => {
    try {
      setGmailBusy(true);
      await accountGoogleDisconnect();
      setGmail((prev) => ({ ...prev, status: "not_connected", email: null }));
      showToast("Google account disconnected.");
    } catch (err) {
      showToast(err.message || "Failed to disconnect Google account.", "error");
    } finally {
      setGmailBusy(false);
    }
  };

  const handleToggleAutoReorder = async () => {
    if (!isOwner) return;
    const nextVal = !autoReorder;
    try {
      setTogglingAuto(true);
      await accountSetAutoReorder(nextVal);
      setAutoReorder(nextVal);
      showToast(
        nextVal
          ? "Automatic Reorder Email Sending is now ON (uses connected Gmail)."
          : "Automatic Reorder Email Sending is now OFF (manual approval required)."
      );
    } catch (err) {
      showToast(err.message || "Failed to update automatic reorder setting.", "error");
    } finally {
      setTogglingAuto(false);
    }
  };

  const handleSave = async (e) => {
    e.preventDefault();
    try {
      setSaving(true);
      await accountUpdateConnections({
        smtp_host: connections.smtp?.host,
        smtp_port: connections.smtp?.port,
        smtp_user: connections.smtp?.username,
        smtp_password: connections.smtp?.password || undefined,
      });
      showToast("SMTP credentials saved successfully.");
    } catch (err) {
      showToast(err.message || "Failed to save connections.", "error");
    } finally {
      setSaving(false);
    }
  };

  const gmailMeta = GMAIL_STATUS_META[gmail.status] || GMAIL_STATUS_META.not_connected;
  const needsReauth = gmail.status === "authorization_expired" || gmail.status === "reauthorization_required";

  return (
    <ViewWrap
      title="External Connections & Email Settings"
      subtitle="Connect your Google (Gmail) account for supplier reorder emails, configure owner automation, or set up SMTP fallback."
    >
      <div style={{ maxWidth: 820 }}>
        {/* 1. Google / Gmail Account Connection */}
        <Card style={{ marginBottom: 20 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12, flexWrap: "wrap", gap: 8 }}>
            <div style={{ fontWeight: 700, fontSize: 15, display: "flex", alignItems: "center", gap: 8, color: C.ink }}>
              <Mail size={17} color="#EA4335" /> Google Account (Gmail Sending)
            </div>
            <Badge text={gmailMeta.text} tone={gmailMeta.tone} />
          </div>

          <p style={{ fontSize: 12.5, color: C.inkSoft, margin: "0 0 14px" }}>
            Connect your own Google account via official OAuth2 (requests only Gmail send permission) to send supplier purchase orders and reorder emails directly from your business Gmail address.
          </p>

          {gmail.email && gmail.status !== "not_connected" && (
            <div style={{ background: C.bg, padding: "10px 14px", borderRadius: 8, marginBottom: 14, fontSize: 13, display: "flex", alignItems: "center", gap: 8 }}>
              <CheckCircle2 size={15} color={gmail.status === "connected" ? "#0A7873" : C.amberDeep} />
              <span>Connected Gmail: <strong>{gmail.email}</strong></span>
            </div>
          )}

          {gmail.oauth_configured === false && (
            <div style={{ background: C.amberSoft, color: C.amberDeep, padding: "10px 14px", borderRadius: 8, marginBottom: 14, fontSize: 12.5, display: "flex", alignItems: "flex-start", gap: 8 }}>
              <AlertTriangle size={15} style={{ flexShrink: 0, marginTop: 2 }} />
              <div>
                <strong>Google OAuth backend credentials required:</strong> Configure{" "}
                <code>{(gmail.required_env_vars || ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REDIRECT_URI"]).join(", ")}</code>{" "}
                in your backend environment (Render / <code>backend/.env</code>) before connecting.
              </div>
            </div>
          )}

          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            {gmail.status === "not_connected" && (
              <Btn type="button" variant="primary" onClick={handleConnectGoogle} disabled={gmailBusy || loading}>
                <Mail size={14} /> {gmailBusy ? "Connecting..." : "Connect Google Account"}
              </Btn>
            )}
            {needsReauth && (
              <Btn type="button" variant="primary" onClick={handleConnectGoogle} disabled={gmailBusy || loading}>
                <RefreshCw size={14} /> {gmailBusy ? "Reauthorizing..." : "Reconnect / Reauthorize Google"}
              </Btn>
            )}
            {gmail.status === "connected" && (
              <>
                <Btn type="button" variant="ghost" onClick={handleConnectGoogle} disabled={gmailBusy || loading}>
                  <RefreshCw size={14} /> Reconnect / Switch Account
                </Btn>
                <Btn type="button" variant="ghost" onClick={handleDisconnectGoogle} disabled={gmailBusy || loading}>
                  <Unlink size={14} color={C.coral} /> Disconnect Google Account
                </Btn>
              </>
            )}
          </div>
        </Card>

        {/* 2. Owner-Only Automatic Reorder Email Sending */}
        {isOwner && (
          <Card style={{ marginBottom: 20 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 15, display: "flex", alignItems: "center", gap: 8, color: C.ink }}>
                  <ShieldCheck size={17} color={C.teal} /> Automatic Reorder Email Sending
                  <Badge text={autoReorder ? "ON" : "OFF"} tone={autoReorder ? "positive" : "neutral"} />
                </div>
                <p style={{ fontSize: 12.5, color: C.inkSoft, margin: "6px 0 0" }}>
                  {autoReorder
                    ? "Enabled: Qualifying low-stock reorder emails are automatically sent via your connected Google account with duplicate-send protection."
                    : "Disabled (Default): Reorder recommendations generate a draft that requires manual approval before sending."}
                </p>
              </div>
              <button
                type="button"
                onClick={handleToggleAutoReorder}
                disabled={togglingAuto || loading}
                style={{
                  padding: "8px 18px",
                  borderRadius: 999,
                  border: "none",
                  fontWeight: 700,
                  fontSize: 13,
                  cursor: "pointer",
                  background: autoReorder ? "#0A7873" : C.line,
                  color: autoReorder ? "#fff" : C.navy,
                }}
              >
                {togglingAuto ? "Saving..." : autoReorder ? "Turn OFF" : "Turn ON"}
              </button>
            </div>

            {emailLogs.length > 0 && (
              <div style={{ marginTop: 14, borderTop: `1px solid ${C.line}`, paddingTop: 12 }}>
                <div style={{ fontSize: 12, fontWeight: 700, color: C.inkFaint, marginBottom: 8 }}>Recent Reorder Email Logs</div>
                <div style={{ maxHeight: 160, overflowY: "auto", fontSize: 12 }}>
                  {emailLogs.slice(0, 10).map((log, idx) => (
                    <div key={idx} style={{ display: "flex", justifyContent: "space-between", gap: 8, padding: "5px 0", borderBottom: `1px solid ${C.bg}` }}>
                      <div>
                        <strong>{log.recipient || "No recipient"}</strong> — {log.subject}
                        {log.error && <div style={{ color: C.coral, fontSize: 11 }}>{log.error}</div>}
                      </div>
                      <Badge text={log.status} tone={log.status === "sent" ? "positive" : "warning"} />
                    </div>
                  ))}
                </div>
              </div>
            )}
          </Card>
        )}

        {/* 3. SMTP Fallback Configuration */}
        <form onSubmit={handleSave}>
          <Card style={{ marginBottom: 20 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
              <div style={{ fontWeight: 700, fontSize: 15, display: "flex", alignItems: "center", gap: 8, color: C.ink }}>
                <Mail size={17} color={C.teal} /> SMTP Email Relay (Optional Fallback)
              </div>
              <Badge
                text={connections.smtp?.host ? "Configured" : "Not Connected"}
                tone={connections.smtp?.host ? "positive" : "warning"}
              />
            </div>

            <p style={{ fontSize: 12.5, color: C.inkSoft, margin: "0 0 14px" }}>
              Optional fallback relay used only if no Google account is connected.
            </p>

            <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr", gap: 14, marginBottom: 14 }}>
              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: C.inkSoft, marginBottom: 4 }}>
                  SMTP Server Host
                </label>
                <input
                  type="text"
                  placeholder="smtp.resend.com or smtp.gmail.com"
                  value={connections.smtp?.host || ""}
                  onChange={(e) =>
                    setConnections({
                      ...connections,
                      smtp: { ...connections.smtp, host: e.target.value },
                    })
                  }
                  style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13 }}
                />
              </div>

              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: C.inkSoft, marginBottom: 4 }}>
                  Port
                </label>
                <input
                  type="number"
                  placeholder="587"
                  value={connections.smtp?.port || 587}
                  onChange={(e) =>
                    setConnections({
                      ...connections,
                      smtp: { ...connections.smtp, port: Number(e.target.value) },
                    })
                  }
                  style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13 }}
                />
              </div>
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14, marginBottom: 14 }}>
              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: C.inkSoft, marginBottom: 4 }}>
                  Username / API Key
                </label>
                <input
                  type="text"
                  placeholder="apikey or username"
                  value={connections.smtp?.username || ""}
                  onChange={(e) =>
                    setConnections({
                      ...connections,
                      smtp: { ...connections.smtp, username: e.target.value },
                    })
                  }
                  style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13 }}
                />
              </div>

              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: C.inkSoft, marginBottom: 4 }}>
                  Sender Email Address
                </label>
                <input
                  type="email"
                  placeholder="orders@vantage.pk"
                  value={connections.smtp?.sender_email || ""}
                  onChange={(e) =>
                    setConnections({
                      ...connections,
                      smtp: { ...connections.smtp, sender_email: e.target.value },
                    })
                  }
                  style={{ width: "100%", padding: "9px 12px", borderRadius: 8, border: `1px solid ${C.line}`, fontSize: 13 }}
                />
              </div>
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <input
                type="checkbox"
                id="tls_toggle"
                checked={connections.smtp?.use_tls ?? true}
                onChange={(e) =>
                  setConnections({
                    ...connections,
                    smtp: { ...connections.smtp, use_tls: e.target.checked },
                  })
                }
                style={{ width: 16, height: 16, accentColor: C.teal }}
              />
              <label htmlFor="tls_toggle" style={{ fontSize: 13, color: C.ink, cursor: "pointer", fontWeight: 500 }}>
                Enforce TLS encryption on outgoing SMTP connections
              </label>
            </div>
          </Card>

          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <Btn type="submit" disabled={saving} style={{ gap: 6 }}>
              <Save size={15} /> {saving ? "Saving..." : "Save SMTP Credentials"}
            </Btn>
          </div>
        </form>
      </div>
    </ViewWrap>
  );
}
