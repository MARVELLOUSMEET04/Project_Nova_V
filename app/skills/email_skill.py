"""Gmail reading and confirmation-gated email drafting/sending skill for NOVA."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from email.header import decode_header
from email.message import EmailMessage
from email.utils import parseaddr
import imaplib
import os
import re
import smtplib
import ssl
from typing import Any, Callable
from urllib.parse import quote

from app.skills.google_workspace import GoogleAuthError, GoogleWorkspaceAuth


@dataclass
class PendingEmailDraft:
    to: str
    subject: str
    body: str


def validate_recipient_email(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("Provide a valid recipient email address.")
    cleaned = raw.strip()
    if any(ch in cleaned for ch in ("\r", "\n")):
        raise ValueError("Invalid characters in recipient email address.")
    _, addr = parseaddr(cleaned)
    if not addr or "@" not in addr or "." not in addr.split("@", 1)[1]:
        raise ValueError("Provide a valid recipient email address (e.g. name@example.com).")
    return addr


def _clean_subject(raw: str) -> str:
    text = " ".join(str(raw or "").replace("\r", " ").replace("\n", " ").split()).strip()
    if not text:
        raise ValueError("Email subject must not be empty.")
    return text[:180]


def _decode_mime_header(raw_val: str | None) -> str:
    if not raw_val:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw_val):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return " ".join("".join(parts).split()).strip()


class EmailSkill:
    """Read Gmail messages (OAuth API or App Password IMAP) and stage/send emails safely."""

    def __init__(
        self,
        auth: GoogleWorkspaceAuth | None = None,
        fetch_messages_fn: Callable[[str, int], list[dict[str, str]]] | None = None,
        send_message_fn: Callable[[str, str, str], str] | None = None,
    ):
        self.auth = auth or GoogleWorkspaceAuth()
        self._fetch_messages_fn = fetch_messages_fn
        self._send_message_fn = send_message_fn
        self.pending_draft: PendingEmailDraft | None = None

    def is_configured(self) -> bool:
        if self._fetch_messages_fn is not None:
            return True
        st = self.auth.status()
        return bool(st.get("email_ready"))

    def list_messages(self, query: str = "is:unread", limit: int = 5) -> list[dict[str, str]]:
        capped = max(1, min(int(limit), 10))
        if self._fetch_messages_fn is not None:
            return self._fetch_messages_fn(query, capped)
        st = self.auth.status()
        if st.get("google_connected"):
            return self._fetch_via_gmail_api(query, capped)
        if st.get("gmail_imap_configured"):
            return self._fetch_via_imap(query, capped)
        raise GoogleAuthError(
            "Gmail is not connected yet. Connect Google in Settings -> Integrations, or set "
            "NOVA_GMAIL_ADDRESS and NOVA_GMAIL_APP_PASSWORD in .env."
        )

    def _fetch_via_gmail_api(self, query: str, limit: int) -> list[dict[str, str]]:
        q_param = quote(query or "in:inbox", safe="")
        list_url = f"https://gmail.googleapis.com/gmail/v1/users/me/messages?maxResults={limit}&q={q_param}"
        listing = self.auth.api_json("GET", list_url)
        items: list[dict[str, str]] = []
        for entry in (listing.get("messages") or [])[:limit]:
            msg_id = str(entry.get("id") or "")
            if not msg_id:
                continue
            detail_url = (
                f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{quote(msg_id, safe='')}"
                "?format=metadata&metadataHeaders=From&metadataHeaders=Subject&metadataHeaders=Date"
            )
            detail = self.auth.api_json("GET", detail_url)
            headers = {
                str(h.get("name", "")).lower(): str(h.get("value", ""))
                for h in (detail.get("payload", {}).get("headers") or [])
                if isinstance(h, dict)
            }
            items.append(
                {
                    "id": msg_id,
                    "from": headers.get("from", "Unknown sender")[:120],
                    "subject": headers.get("subject", "(No subject)")[:160],
                    "date": headers.get("date", "")[:40],
                    "snippet": " ".join(str(detail.get("snippet") or "").split())[:200],
                }
            )
        return items

    @staticmethod
    def _fetch_via_imap(query: str, limit: int) -> list[dict[str, str]]:
        address = os.getenv("NOVA_GMAIL_ADDRESS", "").strip()
        password = os.getenv("NOVA_GMAIL_APP_PASSWORD", "").strip()
        if not address or not password:
            raise GoogleAuthError("Gmail IMAP credentials are missing.")

        import email as email_pkg

        imap_criteria = "UNSEEN" if "unread" in query.lower() else "ALL"
        cleaned_term = re.sub(r"\bis:\w+\b", "", query, flags=re.IGNORECASE).strip()
        context = ssl.create_default_context()
        results: list[dict[str, str]] = []
        with imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=context) as mail:
            mail.login(address, password)
            mail.select("INBOX", readonly=True)
            if cleaned_term:
                safe_term = cleaned_term.replace('"', "")[:80]
                status, data = mail.search(None, f'(OR SUBJECT "{safe_term}" FROM "{safe_term}")')
            else:
                status, data = mail.search(None, imap_criteria)
            if status != "OK" or not data or not data[0]:
                return []
            ids = data[0].split()[-limit:][::-1]
            for msg_num in ids:
                res, msg_data = mail.fetch(msg_num, "(RFC822.HEADER)")
                if res != "OK" or not msg_data:
                    continue
                raw_hdr = msg_data[0][1] if isinstance(msg_data[0], tuple) else b""
                parsed = email_pkg.message_from_bytes(raw_hdr)
                results.append(
                    {
                        "id": msg_num.decode("ascii", errors="ignore"),
                        "from": _decode_mime_header(parsed.get("From"))[:120] or "Unknown sender",
                        "subject": _decode_mime_header(parsed.get("Subject"))[:160] or "(No subject)",
                        "date": _decode_mime_header(parsed.get("Date"))[:40],
                        "snippet": "",
                    }
                )
        return results

    def _send_verified_email(self, to_addr: str, subject: str, body: str) -> str:
        valid_to = validate_recipient_email(to_addr)
        clean_subj = _clean_subject(subject)
        clean_body = str(body or "").strip()[:8000]
        if not clean_body:
            raise ValueError("Email body must not be empty.")
        if self._send_message_fn is not None:
            return str(self._send_message_fn(valid_to, clean_subj, clean_body))

        st = self.auth.status()
        if st.get("google_connected"):
            msg = EmailMessage()
            msg["To"] = valid_to
            msg["Subject"] = clean_subj
            msg.set_content(clean_body)
            raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
            self.auth.api_json(
                "POST",
                "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                payload={"raw": raw_b64},
            )
            return f"Sent email via Gmail to {valid_to} ('{clean_subj}')."

        if st.get("gmail_imap_configured"):
            sender = os.getenv("NOVA_GMAIL_ADDRESS", "").strip()
            password = os.getenv("NOVA_GMAIL_APP_PASSWORD", "").strip()
            msg = EmailMessage()
            msg["From"] = sender
            msg["To"] = valid_to
            msg["Subject"] = clean_subj
            msg.set_content(clean_body)
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context, timeout=15) as smtp:
                smtp.login(sender, password)
                smtp.send_message(msg)
            return f"Sent email via Gmail SMTP to {valid_to} ('{clean_subj}')."

        raise GoogleAuthError(
            "Gmail sending is not configured. Connect Google in Settings or set NOVA_GMAIL_ADDRESS / NOVA_GMAIL_APP_PASSWORD."
        )

    @staticmethod
    def _format_list(items: list[dict[str, str]], heading: str, empty_msg: str) -> str:
        if not items:
            return empty_msg
        lines = [heading]
        for idx, item in enumerate(items, start=1):
            line = f"[{idx}] {item.get('subject', '(No subject)')} — {item.get('from', 'Unknown')}"
            if item.get("snippet"):
                line += f"\n    {item['snippet']}"
            lines.append(line)
        return "\n".join(lines)

    def execute(self, action: str = "unread", value: Any = None) -> str:
        act = str(action or "unread").strip().lower()
        if act in {"unread", "inbox"}:
            query = "is:unread" if act == "unread" else "in:inbox"
            try:
                items = self.list_messages(query, limit=5)
            except GoogleAuthError as error:
                return str(error)
            heading = "Unread emails:" if act == "unread" else "Recent inbox emails:"
            empty = "You have no unread emails." if act == "unread" else "Your inbox is empty."
            return self._format_list(items, heading, empty)

        if act == "search":
            q = str(value or "").strip()
            if not q:
                raise ValueError("Provide a search term, e.g. `/email search invoice`.")
            try:
                items = self.list_messages(q, limit=5)
            except GoogleAuthError as error:
                return str(error)
            return self._format_list(items, f"Emails matching '{q}':", f"No emails matched '{q}'.")

        if act == "draft":
            if isinstance(value, (tuple, list)) and len(value) >= 3:
                raw_to, raw_subj, raw_body = value[0], value[1], value[2]
            else:
                raise ValueError("Use `/email draft <to> | <subject> | <body>`.")
            valid_to = validate_recipient_email(str(raw_to))
            clean_subj = _clean_subject(str(raw_subj))
            clean_body = str(raw_body or "").strip()[:8000]
            if not clean_body:
                raise ValueError("Email body must not be empty.")
            self.pending_draft = PendingEmailDraft(to=valid_to, subject=clean_subj, body=clean_body)
            return (
                "Staged email draft (not sent yet):\n"
                f"- To: {valid_to}\n"
                f"- Subject: {clean_subj}\n"
                f"- Body: {clean_body[:300]}\n\n"
                "Reply with `/email send confirm` to send or `/email cancel` to discard."
            )

        if act == "confirm_send":
            if self.pending_draft is None:
                return "There is no staged email draft to send. Create one with `/email draft <to> | <subject> | <body>`."
            draft = self.pending_draft
            try:
                result = self._send_verified_email(draft.to, draft.subject, draft.body)
            except (GoogleAuthError, ValueError, OSError, smtplib.SMTPException) as error:
                return f"Could not send email: {error}"
            self.pending_draft = None
            return result

        if act == "send_approved":
            if isinstance(value, (tuple, list)) and len(value) >= 3:
                to_addr, subj, body = str(value[0]), str(value[1]), str(value[2])
            else:
                raise ValueError("Approved email action requires to, subject, and body.")
            return self._send_verified_email(to_addr, subj, body)

        if act == "cancel":
            if self.pending_draft is None:
                return "No email draft is currently staged."
            self.pending_draft = None
            return "Discarded the staged email draft."

        raise ValueError("Supported email actions: unread, inbox, search, draft, confirm_send, cancel.")
