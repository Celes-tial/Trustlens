"""POST /api/complaints: the Help & support form (ported from Akua's unified app, 2026-11-13).

Emails the complaint to the helpdesk and a receipt with a reference number to the person. Signed-in users only,
at most 5 per account per hour. Configuration comes from the environment only (never the frontend):
HELPDESK_EMAIL, SMTP_HOST, SMTP_PORT (587), SMTP_SECURE (false = STARTTLS, true = SSL), SMTP_USER, SMTP_PASS,
SMTP_FROM (defaults to SMTP_USER). Without them the form gets a clear "not configured" answer and nothing is sent.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import smtplib
import threading
import time
from datetime import datetime, timezone
from email.message import EmailMessage

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from sourceroot.api.auth import AuthUser, current_user

_LOG = logging.getLogger("trustlens.complaints")
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
MAX_PER_HOUR = 5
_times: dict[str, list[float]] = {}        # user id -> recent submission times (this process)
_lock = threading.Lock()

router = APIRouter()


class Complaint(BaseModel):
    name: str = ""
    email: str = ""
    type: str = ""
    subject: str = ""
    message: str = ""


def _clean(value: str, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _error(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail})


# Kept out of the OpenAPI document, like /api/news: the committed API contract covers investigations only.
@router.post("/api/complaints", include_in_schema=False)
def submit_complaint(body: Complaint, user: AuthUser = Depends(current_user)) -> JSONResponse:
    helpdesk = os.getenv("HELPDESK_EMAIL", "").strip()
    host, login, password = os.getenv("SMTP_HOST", "").strip(), os.getenv("SMTP_USER", "").strip(), os.getenv("SMTP_PASS", "")
    if not (helpdesk and host and login and password):
        return _error(503, "Helpdesk email is not configured yet. Set HELPDESK_EMAIL and the SMTP_* values in backend/.env and restart.")
    name, email = _clean(body.name, 120), _clean(body.email, 254)
    kind, subject, message = _clean(body.type, 80), _clean(body.subject, 120), _clean(body.message, 5000)
    if not name or not EMAIL_RE.match(email) or not kind or not subject or len(message) < 10:
        return _error(400, "Please complete all complaint fields with a valid email and at least 10 message characters.")
    if any(ch in field for field in (name, email, subject, kind) for ch in "\r\n"):   # these end up in mail headers
        return _error(400, "Names, emails, topics and subjects must be a single line.")

    now = time.time()
    with _lock:
        recent = [t for t in _times.get(user.user_id, []) if now - t < 3600]
        if len(recent) >= MAX_PER_HOUR:
            return _error(429, "Too many complaints were submitted from this account. Please try again later.")
        _times[user.user_id] = [*recent, now]

    reference = "TL-" + datetime.now(timezone.utc).strftime("%Y%m%d") + "-" + secrets.token_hex(3).upper()
    received = datetime.now(timezone.utc).strftime("%b %d, %Y, %H:%M") + " UTC"
    sender = os.getenv("SMTP_FROM", "").strip() or login
    to_desk = EmailMessage()
    to_desk["From"], to_desk["To"], to_desk["Reply-To"] = sender, helpdesk, email
    to_desk["Subject"] = f"[{reference}] {subject}"
    to_desk.set_content("\n".join([
        "TrustLens complaint", "", f"Reference: {reference}", f"Received: {received}", f"Account: {user.user_id}",
        f"Name: {name}", f"Reply-to: {email}", f"Category: {kind}", f"Subject: {subject}", "", "Details:", message,
    ]))
    receipt = EmailMessage()
    receipt["From"], receipt["To"] = sender, email
    receipt["Subject"] = f"TrustLens complaint receipt — {reference}"
    receipt.set_content("\n".join([
        f"Hello {name},", "", "We received your complaint and sent it to the TrustLens helpdesk.",
        f"Reference number: {reference}", f"Received: {received}", f"Topic: {kind}", f"Subject: {subject}", "",
        "Keep this email so you can quote the reference in a follow-up.", "", "TrustLens Support",
    ]))
    try:
        port = int(os.getenv("SMTP_PORT", "587"))
        if os.getenv("SMTP_SECURE", "false").strip().lower() == "true":
            smtp = smtplib.SMTP_SSL(host, port, timeout=20)
        else:
            smtp = smtplib.SMTP(host, port, timeout=20)
            smtp.starttls()
        with smtp:
            smtp.login(login, password)
            smtp.send_message(to_desk)
            smtp.send_message(receipt)
    except Exception as exc:  # noqa: BLE001 - never show mail-server details to the browser
        _LOG.warning("complaint email failed: %s", type(exc).__name__)
        return _error(502, "The helpdesk email could not be delivered. Your complaint was not confirmed; please try again later.")
    return JSONResponse(status_code=201, content={"reference": reference, "receivedAt": received, "email": email})
