import asyncio
import logging
import smtplib
from email.message import EmailMessage
from typing import Any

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
) -> None:
    msg = EmailMessage()
    msg["From"] = user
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
                "Email provider (SMTP) is not configured. Add SMTP_HOST, SMTP_USER, and SMTP_PASSWORD "
                "in External Connections or backend/.env to deliver supplier emails."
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
        )
        logger.info("SMTP email delivered to %s (subject=%s)", normalized_email, subject)
        return {"sent": True, "status": "sent", "error": None}
    except Exception as exc:
        logger.warning("SMTP delivery failed for %s: %s", normalized_email, exc)
        return {"sent": False, "status": "failed", "error": f"SMTP delivery failed: {exc}"}
