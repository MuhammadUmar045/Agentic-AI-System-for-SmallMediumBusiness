import asyncio
import base64
import logging
import smtplib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

import httpx
from email_validator import EmailNotValidError, validate_email

from ..config import Settings

logger = logging.getLogger("vantage.mailer")


def validate_recipient_email(raw_email: str | None) -> tuple[bool, str]:
    email_str = str(raw_email or "").strip()
    if not email_str:
        return False, "Recipient email address is missing."
    try:
        info = validate_email(email_str, check_deliverability=False)
        return True, info.normalized
    except EmailNotValidError as exc:
        return False, f"Invalid email address: {exc}"


def _send_smtp_sync(
    host: str,
    port: int,
    user: str,
    password: str,
    to_email: str,
    subject: str,
    body: str,
    sender: str | None = None,
) -> None:
    msg = EmailMessage()
    # Gmail/Outlook log in with the mailbox address, so it doubles as the sender.
    # Resend/SendGrid/Brevo log in with a token-style username ("resend", "apikey"),
    # so use the configured SMTP_FROM address instead.
    msg["From"] = user if "@" in (user or "") else (sender or user)
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=15) as server:
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(user, password)
            server.send_message(msg)


async def send_email_message(
    settings: Settings,
    to_email: str | None,
    subject: str,
    body: str,
) -> dict[str, Any]:
    ok, result_or_err = validate_recipient_email(to_email)
    if not ok:
        return {"sent": False, "status": "failed", "error": result_or_err}

    if not settings.smtp_configured:
        return {
            "sent": False,
            "status": "failed",
            "error": (
                "Email provider is not configured. Connect your Google Account (Gmail) in Connections "
                "or configure SMTP credentials."
            ),
        }

    normalized_email = result_or_err
    try:
        await asyncio.to_thread(
            _send_smtp_sync,
            settings.smtp_host,
            int(settings.smtp_port or 587),
            settings.smtp_user,
            settings.smtp_password,
            normalized_email,
            subject or "Business Communication",
            body,
            settings.smtp_from,
        )
        logger.info("SMTP email delivered to %s (subject=%s)", normalized_email, subject)
        return {"sent": True, "status": "sent", "error": None, "provider": "smtp"}
    except Exception as exc:
        logger.warning("SMTP delivery failed for %s: %s", normalized_email, exc)
        return {"sent": False, "status": "failed", "error": f"SMTP delivery failed: {exc}"}


async def get_gmail_integration(db: Any, business_id: str) -> dict[str, Any]:
    ws = await db.get_workspace(business_id)
    state = (ws or {}).get("state") or {}
    integrations = state.get("integrations") or {}
    gmail = integrations.get("gmail") or {}
    return {
        "status": gmail.get("status") or "not_connected",
        "email": gmail.get("email") or "",
        "access_token": gmail.get("access_token") or "",
        "refresh_token": gmail.get("refresh_token") or "",
        "expires_at": gmail.get("expires_at") or "",
        "scope": gmail.get("scope") or "",
        "updated_at": gmail.get("updated_at") or "",
    }


async def save_gmail_integration(db: Any, business_id: str, gmail_data: dict[str, Any]) -> dict[str, Any]:
    ws = await db.get_workspace(business_id)
    state = dict((ws or {}).get("state") or {})
    integrations = dict(state.get("integrations") or {})
    integrations["gmail"] = {
        **gmail_data,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    state["integrations"] = integrations
    await db.save_workspace(business_id, state)
    return integrations["gmail"]


async def record_email_send_log(
    db: Any,
    business_id: str,
    *,
    recipient: str,
    subject: str,
    trigger: str,
    status: str,
    provider: str = "gmail",
    error: str | None = None,
    po_id: str | None = None,
) -> None:
    try:
        ws = await db.get_workspace(business_id)
        state = dict((ws or {}).get("state") or {})
        logs = list(state.get("email_send_logs") or [])
        logs.insert(0, {
            "recipient": recipient,
            "subject": subject,
            "trigger": trigger,
            "status": status,
            "provider": provider,
            "error": error or "",
            "po_id": po_id or "",
            "timestamp": datetime.now(UTC).isoformat(),
        })
        state["email_send_logs"] = logs[:200]
        await db.save_workspace(business_id, state)
    except Exception as exc:
        logger.warning("Failed to persist email send log: %s", exc)


async def _refresh_gmail_token(
    db: Any,
    settings: Settings,
    business_id: str,
    gmail: dict[str, Any],
) -> tuple[bool, str, str]:
    refresh_token = gmail.get("refresh_token") or ""
    if not refresh_token or not settings.google_oauth_configured:
        await save_gmail_integration(db, business_id, {**gmail, "status": "authorization_expired"})
        return False, "", "Google authorization expired. Please reconnect your Google account in Connections."

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        if resp.status_code != 200:
            new_status = "reauthorization_required" if "invalid_grant" in resp.text else "authorization_expired"
            await save_gmail_integration(db, business_id, {**gmail, "status": new_status})
            return False, "", "Google authorization expired or was revoked. Please reauthorize your Google account."

        tok = resp.json()
        new_access = tok.get("access_token") or ""
        expires_in = int(tok.get("expires_in") or 3600)
        expires_at = (datetime.now(UTC) + timedelta(seconds=max(60, expires_in - 60))).isoformat()
        updated = await save_gmail_integration(
            db,
            business_id,
            {
                **gmail,
                "access_token": new_access,
                "expires_at": expires_at,
                "status": "connected",
            },
        )
        return True, updated["access_token"], ""
    except Exception as exc:
        logger.warning("Gmail token refresh failed: %s", exc)
        return False, "", f"Failed to refresh Google authorization: {exc}"


async def send_email_via_gmail(
    db: Any,
    settings: Settings,
    business_id: str,
    to_email: str | None,
    subject: str,
    body: str,
) -> dict[str, Any]:
    ok, norm_email = validate_recipient_email(to_email)
    if not ok:
        return {"sent": False, "status": "failed", "error": norm_email, "provider": "gmail"}

    gmail = await get_gmail_integration(db, business_id)
    g_status = gmail.get("status")
    if g_status in ("not_connected", "") or not gmail.get("access_token"):
        return {
            "sent": False,
            "status": "failed",
            "error": "Google account is not connected. Connect your Gmail account in Connections first.",
            "provider": "gmail",
        }
    if g_status in ("authorization_expired", "reauthorization_required"):
        # Attempt refresh if refresh_token exists
        if gmail.get("refresh_token") and settings.google_oauth_configured:
            ref_ok, access_token, ref_err = await _refresh_gmail_token(db, settings, business_id, gmail)
            if not ref_ok:
                return {"sent": False, "status": "failed", "error": ref_err, "provider": "gmail"}
        else:
            return {
                "sent": False,
                "status": "failed",
                "error": "Google authorization expired or requires reauthorization. Reconnect in Connections.",
                "provider": "gmail",
            }
    else:
        access_token = gmail["access_token"]
        expires_at = gmail.get("expires_at")
        if expires_at:
            try:
                exp_dt = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
                if datetime.now(UTC) >= exp_dt:
                    ref_ok, new_tok, ref_err = await _refresh_gmail_token(db, settings, business_id, gmail)
                    if not ref_ok:
                        return {"sent": False, "status": "failed", "error": ref_err, "provider": "gmail"}
                    access_token = new_tok
            except ValueError:
                pass

    mime = EmailMessage()
    if gmail.get("email"):
        mime["From"] = gmail["email"]
    mime["To"] = norm_email
    mime["Subject"] = subject or "Purchase Order / Business Communication"
    mime.set_content(body or "")
    raw_b64 = base64.urlsafe_b64encode(mime.as_bytes()).decode("ascii")

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                headers={"Authorization": f"Bearer {access_token}"},
                json={"raw": raw_b64},
            )
            if resp.status_code == 401 and gmail.get("refresh_token") and settings.google_oauth_configured:
                ref_ok, new_tok, ref_err = await _refresh_gmail_token(db, settings, business_id, gmail)
                if not ref_ok:
                    return {"sent": False, "status": "failed", "error": ref_err, "provider": "gmail"}
                resp = await client.post(
                    "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                    headers={"Authorization": f"Bearer {new_tok}"},
                    json={"raw": raw_b64},
                )

        if resp.status_code in (200, 201):
            logger.info("Gmail API email delivered to %s from %s", norm_email, gmail.get("email"))
            return {"sent": True, "status": "sent", "error": None, "provider": "gmail"}

        if resp.status_code in (401, 403):
            await save_gmail_integration(db, business_id, {**gmail, "status": "reauthorization_required"})
            return {
                "sent": False,
                "status": "failed",
                "error": "Gmail permission was revoked or expired. Please reauthorize your Google account in Connections.",
                "provider": "gmail",
            }

        return {
            "sent": False,
            "status": "failed",
            "error": f"Gmail API error ({resp.status_code}): {resp.text[:250]}",
            "provider": "gmail",
        }
    except Exception as exc:
        logger.warning("Gmail API delivery error for %s: %s", norm_email, exc)
        return {"sent": False, "status": "failed", "error": f"Gmail delivery failed: {exc}", "provider": "gmail"}


async def send_business_email(
    db: Any,
    settings: Settings,
    business_id: str,
    to_email: str | None,
    subject: str,
    body: str,
    *,
    require_gmail: bool = False,
) -> dict[str, Any]:
    gmail = await get_gmail_integration(db, business_id)
    if gmail.get("status") == "connected" and gmail.get("access_token"):
        return await send_email_via_gmail(db, settings, business_id, to_email, subject, body)
    if gmail.get("status") in ("authorization_expired", "reauthorization_required"):
        return await send_email_via_gmail(db, settings, business_id, to_email, subject, body)
    if require_gmail:
        return {
            "sent": False,
            "status": "failed",
            "error": "Google account is not connected. Connect Gmail in Connections to enable automatic reorder emails.",
            "provider": "gmail",
        }
    return await send_email_message(settings, to_email, subject, body)
