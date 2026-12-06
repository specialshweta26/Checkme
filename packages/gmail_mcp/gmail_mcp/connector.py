from __future__ import annotations

import base64
import re
import uuid
from datetime import timedelta
from email.message import EmailMessage
from email.utils import getaddresses
from typing import Any

import httpx

from connector_core import MAIL_CALENDAR_TOOLS, BaseConnector, BinaryResult, ToolError, TokenProvider
from connector_core.mail_tools import canonical_mail_folder, folder_from_query, merge_message_lists, recipient_role
from connector_core.calendar import DEFAULT_TZ, as_local, format_local, free_slots, iana_tz, local_wall, now_local, parse_iso, tz_label
from connector_core.http import ApiClient, gather_limited
from connector_core.text import clean_body, clip

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CAL = "https://www.googleapis.com/calendar/v3"
PEOPLE = "https://people.googleapis.com/v1"
_SYSTEM_LABELS = {"inbox", "sent", "draft", "spam", "trash", "starred", "important", "unread"}
_META_HEADERS = ["From", "To", "Cc", "Subject", "Date", "Message-ID", "References", "Reply-To"]


def _b64url_decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def to_gmail_query(query: str) -> str:
    """Accept neutral 'after:2026-07-01' style dates; Gmail wants slashes."""
    return re.sub(r"\b(after|before):(\d{4})-(\d{2})-(\d{2})", r"\1:\2/\3/\4", query)


def _headers(msg: dict) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}


def _walk(part: dict):
    yield part
    for child in part.get("parts", []) or []:
        yield from _walk(child)


def _bodies(payload: dict) -> tuple[str, bool]:
    plain, html = None, None
    for part in _walk(payload):
        mime = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if not data or part.get("filename"):
            continue
        if mime == "text/plain" and plain is None:
            plain = _b64url_decode(data).decode("utf-8", "replace")
        elif mime == "text/html" and html is None:
            html = _b64url_decode(data).decode("utf-8", "replace")
    if plain is not None:
        return plain, False
    return html or "", True


def _attachments(payload: dict) -> list[dict]:
    out = []
    for part in _walk(payload):
        body = part.get("body", {})
        if part.get("filename") and body.get("attachmentId"):
            # Gmail attachment ids change on every fetch; the part id is stable.
            out.append(
                {
                    "attachment_id": part.get("partId"),
                    "filename": part["filename"],
                    "mime_type": part.get("mimeType"),
                    "size": body.get("size", 0),
                }
            )
    return out


def _summary(msg: dict, my_email: str = "") -> dict:
    h = _headers(msg)
    labels = msg.get("labelIds", [])
    to = h.get("to", "")
    cc = h.get("cc", "")
    return {
        "message_id": msg["id"],
        "thread_id": msg.get("threadId") or msg.get("id") or "",
        "subject": h.get("subject", ""),
        "from": h.get("from", ""),
        "to": to,
        "cc": cc,
        "recipient_role": recipient_role(my_email, to, cc),
        "date": format_local(h.get("date", ""), DEFAULT_TZ),
        "snippet": clip(msg.get("snippet", ""), 200),
        "unread": "UNREAD" in labels,
    }


def _event(e: dict) -> dict:
    start, end = e.get("start", {}), e.get("end", {})
    return {
        "event_id": e.get("id"),
        "title": e.get("summary", "(no title)"),
        "start": format_local(start.get("dateTime") or start.get("date"), DEFAULT_TZ),
        "end": format_local(end.get("dateTime") or end.get("date"), DEFAULT_TZ),
        "start_iso": start.get("dateTime") or start.get("date"),
        "end_iso": end.get("dateTime") or end.get("date"),
        "timezone": tz_label(DEFAULT_TZ),
        "all_day": "date" in start,
        "location": e.get("location"),
        "organizer": (e.get("organizer") or {}).get("email"),
        "attendee_count": len(e.get("attendees", []) or []),
        # Who was invited (capped): lets memory learn who the user meets with.
        "attendees": [
            (f"{a.get('displayName')} <{a.get('email')}>" if a.get("displayName") else a.get("email"))
            for a in (e.get("attendees") or [])[:15]
            if a.get("email")
        ],
        "meeting_link": e.get("hangoutLink")
        or next(
            (p.get("uri") for p in (e.get("conferenceData") or {}).get("entryPoints") or [] if p.get("uri")),
            None,
        ),
        "status": e.get("status"),
    }


class GmailConnector(BaseConnector):
    provider = "gmail"
    tool_specs = MAIL_CALENDAR_TOOLS

    def __init__(self, token_provider: TokenProvider, http: httpx.AsyncClient | None = None, body_limit: int = 2000):
        super().__init__(token_provider)
        self.api = ApiClient("Gmail", token_provider, http)
        self.body_limit = body_limit
        self._me: str | None = None

    async def _my_email(self) -> str:
        if self._me is None:
            self._me = (await self.api.json("GET", f"{GMAIL}/profile")).get("emailAddress", "")
        return self._me

    async def _list_ids(self, q: str | None, label_ids: list[str] | None, limit: int, page_token: str | None = None):
        params: dict[str, Any] = {"maxResults": min(limit, 500)}
        if q:
            params["q"] = q
        if label_ids:
            params["labelIds"] = label_ids
        if page_token:
            params["pageToken"] = page_token
        data = await self.api.json("GET", f"{GMAIL}/messages", params=params)
        return [m["id"] for m in data.get("messages") or []], data.get("nextPageToken")

    async def _collect_ids(self, q: str | None, limit: int, label_ids: list[str] | None = None) -> list[str]:
        ids: list[str] = []
        token = None
        while len(ids) < limit:
            batch, token = await self._list_ids(q, label_ids, limit - len(ids), token)
            ids.extend(batch)
            if not token or not batch:
                break
        return ids[:limit]

    async def _collect_draft_ids(self, limit: int) -> list[tuple[str, str | None]]:
        rows: list[tuple[str, str | None]] = []
        token = None
        while len(rows) < limit:
            params: dict[str, Any] = {"maxResults": min(100, limit - len(rows))}
            if token:
                params["pageToken"] = token
            data = await self.api.json("GET", f"{GMAIL}/drafts", params=params)
            for row in data.get("drafts") or []:
                draft_id = row.get("id")
                if draft_id:
                    rows.append((draft_id, (row.get("message") or {}).get("id")))
            token = data.get("nextPageToken")
            if not token or not data.get("drafts"):
                break
        return rows[:limit]

    async def _meta(self, ids: list[str]) -> list[dict]:
        params = {"format": "metadata", "metadataHeaders": _META_HEADERS}
        msgs = await gather_limited([self.api.json("GET", f"{GMAIL}/messages/{i}", params=params) for i in ids], 10)
        me = ""
        try:
            me = await self._my_email()
        except Exception:  # noqa: BLE001
            me = ""
        return [_summary(m, me) for m in msgs]

    async def _full(self, message_id: str) -> dict:
        return await self.api.json("GET", f"{GMAIL}/messages/{message_id}", params={"format": "full"})

    # ---- mail read -------------------------------------------------------

    async def tool_list_messages(self, folder: str = "INBOX", unread_only: bool = False, limit: int = 15, page_token: str | None = None):
        label = folder.upper() if folder.lower() in _SYSTEM_LABELS else folder
        ids, nxt = await self._list_ids("is:unread" if unread_only else None, [label], limit, page_token)
        messages = await self._meta(ids)
        if label == "INBOX" and not page_token:
            cc_q = "cc:me is:unread" if unread_only else "cc:me"
            try:
                cc_ids, _ = await self._list_ids(cc_q, None, min(limit, 20), None)
            except Exception:  # noqa: BLE001
                cc_ids = []
            extra = [i for i in cc_ids if i not in ids]
            if extra:
                messages = merge_message_lists(messages, await self._meta(extra), limit=max(limit, len(messages) + len(extra)))
        return {"messages": messages, "next_page_token": nxt}

    async def tool_search_messages(self, query: str, limit: int = 15, page_token: str | None = None):
        ids, nxt = await self._list_ids(to_gmail_query(query), None, limit, page_token)
        return {"messages": await self._meta(ids), "next_page_token": nxt}

    async def tool_get_message(self, message_id: str):
        msg = await self._full(message_id)
        h = _headers(msg)
        body, is_html = _bodies(msg.get("payload", {}))
        me = ""
        try:
            me = await self._my_email()
        except Exception:  # noqa: BLE001
            me = ""
        return {
            **_summary(msg, me),
            "body": clean_body(body, is_html, self.body_limit),
            "attachments": _attachments(msg.get("payload", {})),
        }

    async def _resolve_thread_id(self, thread_id: str = "", message_id: str = "") -> str:
        tid = (thread_id or "").strip()
        mid = (message_id or "").strip()
        if tid and (" " in tid or "<>" in tid or tid.lower().startswith(("re:", "fw:", "fwd:"))):
            found = await self.tool_search_messages(tid, limit=5)
            hit = (found.get("messages") or [None])[0]
            if isinstance(hit, dict):
                tid = (hit.get("thread_id") or "").strip() or tid
                mid = mid or (hit.get("message_id") or "")
        if not tid and mid:
            msg = await self.api.json("GET", f"{GMAIL}/messages/{mid}", params={"format": "minimal"})
            tid = (msg.get("threadId") or "").strip()
        if tid:
            return tid
        if mid:
            return mid
        raise ToolError("thread_id or message_id is required")

    async def tool_get_thread(self, thread_id: str = "", max_messages: int = 50, message_id: str = "", full: bool = False):
        tid = await self._resolve_thread_id(thread_id, message_id)
        try:
            data = await self.api.json("GET", f"{GMAIL}/threads/{tid}", params={"format": "full"})
        except Exception:
            msg = await self.api.json("GET", f"{GMAIL}/messages/{tid}", params={"format": "minimal"})
            tid = (msg.get("threadId") or tid).strip()
            data = await self.api.json("GET", f"{GMAIL}/threads/{tid}", params={"format": "full"})
        msgs = data.get("messages", [])[-max_messages:]
        keep_quoted = full or len(msgs) <= 1
        body_limit = 20000 if full else 2500
        out = []
        for m in msgs:
            h = _headers(m)
            body, is_html = _bodies(m.get("payload", {}))
            atts = _attachments(m.get("payload", {}))
            out.append(
                {
                    "message_id": m["id"],
                    "thread_id": m.get("threadId") or tid,
                    "from": h.get("from", ""),
                    "to": h.get("to", ""),
                    "cc": h.get("cc", ""),
                    "date": format_local(h.get("date", ""), DEFAULT_TZ),
                    "subject": h.get("subject", ""),
                    "body": clean_body(body, is_html, body_limit, keep_quoted=keep_quoted),
                    "attachments": [a["filename"] for a in atts],
                    "has_attachments": bool(atts),
                }
            )
        first = _headers(msgs[0]) if msgs else {}
        return {
            "thread_id": tid,
            "subject": first.get("subject", ""),
            "message_count": len(data.get("messages", [])),
            "last_message_id": msgs[-1]["id"] if msgs else None,
            "messages": out,
        }

    async def tool_list_folders(self):
        data = await self.api.json("GET", f"{GMAIL}/labels")
        return {"folders": [{"id": l["id"], "name": l["name"], "type": l.get("type")} for l in data.get("labels", [])]}

    # ---- mail manage -----------------------------------------------------

    async def _batch_modify(self, ids: list[str], add: list[str] | None = None, remove: list[str] | None = None):
        for i in range(0, len(ids), 1000):
            await self.api.json(
                "POST",
                f"{GMAIL}/messages/batchModify",
                json={"ids": ids[i : i + 1000], "addLabelIds": add or [], "removeLabelIds": remove or []},
            )

    async def tool_mark_read(self, message_ids: list[str], read: bool = True):
        await self._batch_modify(message_ids, remove=["UNREAD"] if read else None, add=None if read else ["UNREAD"])
        return {"updated": len(message_ids), "read": read}

    async def tool_archive_messages(self, message_ids: list[str]):
        await self._batch_modify(message_ids, remove=["INBOX"])
        return {"archived": len(message_ids)}

    async def tool_bulk_delete(
        self,
        message_ids: list[str] | None = None,
        query: str | None = None,
        permanent: bool = False,
        limit: int = 500,
        dry_run: bool = True,
    ):
        limit = max(1, min(limit, 1000))
        if message_ids:
            ids = list(dict.fromkeys(message_ids))[:limit]
        elif query:
            folder = folder_from_query(query)
            if folder == "drafts":
                ids = [mid or did for did, mid in await self._collect_draft_ids(limit) if (mid or did)]
            elif folder == "spam":
                ids = await self._collect_ids(None, limit, ["SPAM"])
            elif folder == "trash":
                ids = await self._collect_ids(None, limit, ["TRASH"])
            else:
                ids = await self._collect_ids(to_gmail_query(query), limit)
        else:
            raise ToolError("Provide message_ids or query")
        if dry_run:
            sample = await self._meta(ids[:5])
            return {"count": len(ids), "permanent": permanent, "sample": sample, "message_ids": ids}
        if permanent:
            for i in range(0, len(ids), 1000):
                await self.api.json("POST", f"{GMAIL}/messages/batchDelete", json={"ids": ids[i : i + 1000]})
        else:
            await self._batch_modify(ids, add=["TRASH"], remove=["INBOX"])
        return {"deleted": len(ids), "permanent": permanent, "message_ids": ids}

    async def tool_empty_folder(self, folder: str, dry_run: bool = True, limit: int = 1000):
        key = canonical_mail_folder(folder)
        limit = max(1, min(limit, 1000))
        if key == "drafts":
            drafts = await self._collect_draft_ids(limit)
            ids = [did for did, _ in drafts]
            if dry_run:
                sample = []
                for draft_id in ids[:5]:
                    try:
                        sample.append(await self.tool_get_draft(draft_id))
                    except Exception:  # noqa: BLE001
                        sample.append({"draft_id": draft_id})
                return {"folder": key, "count": len(ids), "sample": sample, "draft_ids": ids}
            deleted = 0
            for draft_id in ids:
                try:
                    await self.api.json("DELETE", f"{GMAIL}/drafts/{draft_id}")
                    deleted += 1
                except Exception:  # noqa: BLE001
                    continue
            return {"folder": key, "deleted": deleted, "permanent": True}
        label = "SPAM" if key == "spam" else "TRASH"
        ids = await self._collect_ids(None, limit, [label])
        if dry_run:
            sample = await self._meta(ids[:5]) if ids else []
            return {"folder": key, "count": len(ids), "sample": sample, "message_ids": ids}
        for i in range(0, len(ids), 1000):
            chunk = ids[i : i + 1000]
            if chunk:
                await self.api.json("POST", f"{GMAIL}/messages/batchDelete", json={"ids": chunk})
        return {"folder": key, "deleted": len(ids), "permanent": True, "message_ids": ids}

    # ---- mail write ------------------------------------------------------

    @staticmethod
    def _raw(msg: EmailMessage) -> str:
        return base64.urlsafe_b64encode(msg.as_bytes()).decode()

    @staticmethod
    def _compose(to, subject, body, cc=None, bcc=None, headers: dict | None = None) -> EmailMessage:
        from connector_core.text import address_list

        msg = EmailMessage()
        msg["To"] = ", ".join(address_list(to))
        if address_list(cc):
            msg["Cc"] = ", ".join(address_list(cc))
        if address_list(bcc):
            msg["Bcc"] = ", ".join(address_list(bcc))
        msg["Subject"] = subject
        for k, v in (headers or {}).items():
            msg[k] = v
        msg.set_content(body)
        return msg

    @staticmethod
    def _attach_files(msg: EmailMessage, files: list[dict] | None) -> None:
        for item in files or []:
            data = item.get("data") or b""
            if not data:
                continue
            filename = item.get("filename") or "file"
            ctype = item.get("content_type") or "application/octet-stream"
            maintype, _, subtype = ctype.partition("/")
            msg.add_attachment(data, maintype=maintype or "application", subtype=subtype or "octet-stream", filename=filename)

    async def tool_create_draft(self, to: list[str], subject: str, body: str, cc: list[str] | None = None, files: list | None = None):
        msg = self._compose(to, subject, body, cc)
        self._attach_files(msg, files)
        data = await self.api.json("POST", f"{GMAIL}/drafts", json={"message": {"raw": self._raw(msg)}})
        return {"draft_id": data.get("id"), "message_id": data.get("message", {}).get("id")}

    async def tool_send_message(
        self,
        to: list[str],
        subject: str,
        body: str,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        files: list | None = None,
    ):
        msg = self._compose(to, subject, body, cc, bcc)
        self._attach_files(msg, files)
        data = await self.api.json("POST", f"{GMAIL}/messages/send", json={"raw": self._raw(msg)})
        return {"sent": True, "message_id": data.get("id"), "thread_id": data.get("threadId")}

    async def tool_reply(
        self,
        message_id: str,
        body: str,
        reply_all: bool = False,
        files: list | None = None,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
    ):
        params = {"format": "metadata", "metadataHeaders": _META_HEADERS}
        orig = await self.api.json("GET", f"{GMAIL}/messages/{message_id}", params=params)
        h = _headers(orig)
        me = (await self._my_email()).lower()
        to = [a for _, a in getaddresses([h.get("reply-to") or h.get("from", "")]) if a]
        copied: list[str] = []
        if reply_all:
            others = [a for _, a in getaddresses([h.get("to", ""), h.get("cc", "")]) if a and a.lower() != me]
            copied = [a for a in dict.fromkeys(others) if a not in to]
        from connector_core.text import address_list

        extra = address_list(cc)
        copied = list(dict.fromkeys(copied + extra))
        copied = [a for a in copied if a not in to]
        blind = [a for a in address_list(bcc) if a not in to and a not in copied]
        subject = h.get("subject", "")
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}"
        mid = h.get("message-id", "")
        refs = (h.get("references", "") + " " + mid).strip()
        msg = self._compose(to, subject, body, copied, blind, headers={"In-Reply-To": mid, "References": refs})
        self._attach_files(msg, files)
        data = await self.api.json(
            "POST", f"{GMAIL}/messages/send", json={"raw": self._raw(msg), "threadId": orig.get("threadId")}
        )
        return {"sent": True, "message_id": data.get("id"), "to": to, "cc": copied, "bcc": blind}

    async def tool_delete_message(self, message_id: str, permanent: bool = False):
        if permanent:
            await self.api.json("DELETE", f"{GMAIL}/messages/{message_id}")
        else:
            await self.api.json("POST", f"{GMAIL}/messages/{message_id}/trash")
        return {"deleted": True, "message_id": message_id, "permanent": permanent}

    async def tool_list_threads(self, query: str | None = None, limit: int = 15, page_token: str | None = None):
        params: dict[str, Any] = {"maxResults": min(limit, 50)}
        if query:
            params["q"] = to_gmail_query(query)
        if page_token:
            params["pageToken"] = page_token
        data = await self.api.json("GET", f"{GMAIL}/threads", params=params)
        threads = []
        for row in data.get("threads") or []:
            threads.append({"thread_id": row.get("id"), "snippet": clip(row.get("snippet") or "", 200)})
        return {"threads": threads, "next_page_token": data.get("nextPageToken")}

    async def tool_trash_thread(self, thread_id: str):
        await self.api.json("POST", f"{GMAIL}/threads/{thread_id}/trash")
        return {"trashed": True, "thread_id": thread_id}

    async def tool_delete_thread(self, thread_id: str):
        await self.api.json("DELETE", f"{GMAIL}/threads/{thread_id}")
        return {"deleted": True, "thread_id": thread_id, "permanent": True}

    async def tool_modify_thread_labels(self, thread_id: str, add_label_ids: list[str] | None = None, remove_label_ids: list[str] | None = None):
        await self.api.json(
            "POST",
            f"{GMAIL}/threads/{thread_id}/modify",
            json={"addLabelIds": add_label_ids or [], "removeLabelIds": remove_label_ids or []},
        )
        return {"updated": True, "thread_id": thread_id}

    async def tool_list_drafts(self, limit: int = 15, page_token: str | None = None):
        params: dict[str, Any] = {"maxResults": min(limit, 50)}
        if page_token:
            params["pageToken"] = page_token
        data = await self.api.json("GET", f"{GMAIL}/drafts", params=params)
        ids = [d.get("id") for d in data.get("drafts") or [] if d.get("id")]
        drafts = []
        for draft_id in ids:
            try:
                drafts.append(await self.tool_get_draft(draft_id))
            except Exception:  # noqa: BLE001
                drafts.append({"draft_id": draft_id})
        return {"drafts": drafts, "next_page_token": data.get("nextPageToken")}

    async def tool_get_draft(self, draft_id: str):
        data = await self.api.json("GET", f"{GMAIL}/drafts/{draft_id}", params={"format": "full"})
        msg = data.get("message") or {}
        h = _headers(msg)
        body, is_html = _bodies(msg.get("payload") or {})
        return {
            "draft_id": data.get("id") or draft_id,
            "message_id": msg.get("id"),
            "thread_id": msg.get("threadId"),
            "subject": h.get("subject", ""),
            "to": h.get("to", ""),
            "cc": h.get("cc", ""),
            "body": clean_body(body, is_html, self.body_limit),
        }

    async def tool_send_draft(self, draft_id: str):
        data = await self.api.json("POST", f"{GMAIL}/drafts/send", json={"id": draft_id})
        return {"sent": True, "draft_id": draft_id, "message_id": data.get("id"), "thread_id": data.get("threadId")}

    async def tool_delete_draft(self, draft_id: str):
        await self.api.json("DELETE", f"{GMAIL}/drafts/{draft_id}")
        return {"deleted": True, "draft_id": draft_id}

    async def tool_modify_labels(self, message_id: str, add_label_ids: list[str] | None = None, remove_label_ids: list[str] | None = None):
        await self.api.json(
            "POST",
            f"{GMAIL}/messages/{message_id}/modify",
            json={"addLabelIds": add_label_ids or [], "removeLabelIds": remove_label_ids or []},
        )
        return {"updated": True, "message_id": message_id}

    async def tool_batch_modify_messages(
        self, message_ids: list[str], add_label_ids: list[str] | None = None, remove_label_ids: list[str] | None = None
    ):
        await self._batch_modify(message_ids, add=add_label_ids, remove=remove_label_ids)
        return {"updated": len(message_ids)}

    async def tool_create_label(self, name: str):
        data = await self.api.json(
            "POST",
            f"{GMAIL}/labels",
            json={"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"},
        )
        return {"label_id": data.get("id"), "name": data.get("name")}

    async def tool_get_label(self, label_id: str):
        data = await self.api.json("GET", f"{GMAIL}/labels/{label_id}")
        return {
            "label_id": data.get("id"),
            "name": data.get("name"),
            "type": data.get("type"),
            "messages_total": data.get("messagesTotal"),
            "messages_unread": data.get("messagesUnread"),
            "threads_total": data.get("threadsTotal"),
        }

    async def tool_patch_label(self, label_id: str, name: str):
        data = await self.api.json("PATCH", f"{GMAIL}/labels/{label_id}", json={"name": name})
        return {"label_id": data.get("id"), "name": data.get("name")}

    async def tool_delete_label(self, label_id: str):
        await self.api.json("DELETE", f"{GMAIL}/labels/{label_id}")
        return {"deleted": True, "label_id": label_id}

    async def tool_list_filters(self):
        data = await self.api.json("GET", f"{GMAIL}/settings/filters")
        return {"filters": data.get("filter") or []}

    async def tool_get_filter(self, filter_id: str):
        return await self.api.json("GET", f"{GMAIL}/settings/filters/{filter_id}")

    async def tool_create_filter(
        self,
        name: str | None = None,
        from_email: str | None = None,
        subject: str | None = None,
        query: str | None = None,
        add_label_ids: list[str] | None = None,
        skip_inbox: bool = False,
        trash: bool = False,
    ):
        del name
        criteria: dict[str, Any] = {}
        if from_email:
            criteria["from"] = from_email
        if subject:
            criteria["subject"] = subject
        if query:
            criteria["query"] = query
        if not criteria:
            raise ToolError("Provide from_email, subject, or query")
        action: dict[str, Any] = {}
        add = list(add_label_ids or [])
        if trash:
            add.append("TRASH")
        if add:
            action["addLabelIds"] = add
        remove = []
        if skip_inbox:
            remove.append("INBOX")
        if remove:
            action["removeLabelIds"] = remove
        data = await self.api.json("POST", f"{GMAIL}/settings/filters", json={"criteria": criteria, "action": action})
        return {"filter_id": data.get("id"), "criteria": data.get("criteria"), "action": data.get("action")}

    async def tool_delete_filter(self, filter_id: str):
        await self.api.json("DELETE", f"{GMAIL}/settings/filters/{filter_id}")
        return {"deleted": True, "filter_id": filter_id}

    async def tool_get_profile(self):
        data = await self.api.json("GET", f"{GMAIL}/profile")
        return {
            "email": data.get("emailAddress"),
            "messages_total": data.get("messagesTotal"),
            "threads_total": data.get("threadsTotal"),
            "history_id": data.get("historyId"),
        }

    async def tool_get_vacation_settings(self):
        data = await self.api.json("GET", f"{GMAIL}/settings/vacation")
        return {
            "enabled": data.get("enableAutoReply"),
            "subject": data.get("responseSubject"),
            "body": data.get("responseBodyPlainText") or data.get("responseBodyHtml"),
            "start": data.get("startTime"),
            "end": data.get("endTime"),
        }

    async def tool_get_auto_forwarding(self):
        data = await self.api.json("GET", f"{GMAIL}/settings/autoForwarding")
        return {
            "enabled": data.get("enabled"),
            "email": data.get("emailAddress"),
            "disposition": data.get("disposition"),
        }

    async def tool_list_forwarding_addresses(self):
        data = await self.api.json("GET", f"{GMAIL}/settings/forwardingAddresses")
        return {
            "addresses": [
                {"email": row.get("forwardingEmail"), "status": row.get("verificationStatus")}
                for row in data.get("forwardingAddresses") or []
            ]
        }

    async def tool_list_send_as(self):
        data = await self.api.json("GET", f"{GMAIL}/settings/sendAs")
        return {
            "aliases": [
                {
                    "email": row.get("sendAsEmail"),
                    "name": row.get("displayName"),
                    "primary": row.get("isPrimary"),
                    "default": row.get("isDefault"),
                }
                for row in data.get("sendAs") or []
            ]
        }

    async def tool_get_language_settings(self):
        data = await self.api.json("GET", f"{GMAIL}/settings/language")
        return {"language": data.get("displayLanguage")}

    async def tool_get_imap_settings(self):
        return await self.api.json("GET", f"{GMAIL}/settings/imap")

    async def tool_get_pop_settings(self):
        return await self.api.json("GET", f"{GMAIL}/settings/pop")

    def _contact(self, person: dict) -> dict:
        names = person.get("names") or []
        emails = person.get("emailAddresses") or []
        phones = person.get("phoneNumbers") or []
        orgs = person.get("organizations") or []
        return {
            "contact_id": person.get("resourceName"),
            "name": (names[0] or {}).get("displayName") if names else "",
            "emails": [e.get("value") for e in emails if e.get("value")],
            "phones": [p.get("value") for p in phones if p.get("value")],
            "organization": (orgs[0] or {}).get("name") if orgs else "",
        }

    async def tool_get_contacts(self, limit: int = 15, page_token: str | None = None):
        params: dict[str, Any] = {
            "pageSize": min(limit, 50),
            "personFields": "names,emailAddresses,phoneNumbers,organizations",
        }
        if page_token:
            params["pageToken"] = page_token
        data = await self.api.json("GET", f"{PEOPLE}/people/me/connections", params=params)
        return {
            "contacts": [self._contact(p) for p in data.get("connections") or []],
            "next_page_token": data.get("nextPageToken"),
        }

    async def tool_search_people(self, query: str, limit: int = 15):
        data = await self.api.json(
            "GET",
            f"{PEOPLE}/people:searchContacts",
            params={
                "query": query,
                "pageSize": min(limit, 30),
                "readMask": "names,emailAddresses,phoneNumbers,organizations",
            },
        )
        people = [self._contact(row.get("person") or {}) for row in data.get("results") or []]
        return {"contacts": [p for p in people if p.get("contact_id")]}

    async def tool_get_people(self, contact_id: str | None = None, other_contacts: bool = False):
        if other_contacts:
            data = await self.api.json(
                "GET",
                f"{PEOPLE}/otherContacts",
                params={"pageSize": 20, "readMask": "names,emailAddresses,phoneNumbers"},
            )
            return {"contacts": [self._contact(p) for p in data.get("otherContacts") or []]}
        if not contact_id:
            raise ToolError("Provide contact_id or set other_contacts=true")
        rid = contact_id if contact_id.startswith("people/") or contact_id.startswith("otherContacts/") else f"people/{contact_id}"
        person = await self.api.json(
            "GET",
            f"{PEOPLE}/{rid}",
            params={"personFields": "names,emailAddresses,phoneNumbers,organizations"},
        )
        return self._contact(person)

    async def tool_forward(self, message_id: str, to: list[str], comment: str = ""):
        orig = await self._full(message_id)
        h = _headers(orig)
        body, is_html = _bodies(orig.get("payload", {}))
        quoted = clean_body(body, is_html, limit=50_000, keep_quoted=True)
        text = (
            f"{comment}\n\n---------- Forwarded message ---------\n"
            f"From: {h.get('from', '')}\nDate: {format_local(h.get('date', ''), DEFAULT_TZ)}\nSubject: {h.get('subject', '')}\n"
            f"To: {h.get('to', '')}\n\n{quoted}"
        )
        subject = h.get("subject", "")
        msg = self._compose(to, subject if subject.lower().startswith("fwd:") else f"Fwd: {subject}", text)
        for att in _attachments(orig.get("payload", {})):
            blob = await self.tool_download_attachment(message_id, att["attachment_id"], _message=orig)
            maintype, _, subtype = (blob.content_type or "application/octet-stream").partition("/")
            msg.add_attachment(blob.data, maintype=maintype, subtype=subtype or "octet-stream", filename=blob.filename)
        data = await self.api.json("POST", f"{GMAIL}/messages/send", json={"raw": self._raw(msg)})
        return {"sent": True, "message_id": data.get("id")}

    # ---- attachments -----------------------------------------------------

    async def tool_list_attachments(self, message_id: str):
        msg = await self._full(message_id)
        return {"message_id": message_id, "attachments": _attachments(msg.get("payload", {}))}

    async def tool_download_attachment(self, message_id: str, attachment_id: str, _message: dict | None = None):
        msg = _message or await self._full(message_id)
        part = next((p for p in _walk(msg.get("payload", {})) if p.get("partId") == attachment_id), None)
        if not part or not part.get("body", {}).get("attachmentId"):
            raise ToolError("Attachment not found; call list_attachments for valid ids")
        data = await self.api.json(
            "GET", f"{GMAIL}/messages/{message_id}/attachments/{part['body']['attachmentId']}"
        )
        return BinaryResult(
            filename=part.get("filename") or "attachment",
            content_type=part.get("mimeType") or "application/octet-stream",
            data=_b64url_decode(data.get("data", "")),
        )

    # ---- calendar --------------------------------------------------------

    async def tool_list_events(self, start: str, end: str, limit: int = 25):
        params = {
            "timeMin": parse_iso(start, DEFAULT_TZ).isoformat(),
            "timeMax": parse_iso(end, DEFAULT_TZ).isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": min(limit, 100),
            "timeZone": DEFAULT_TZ,
        }
        data = await self.api.json("GET", f"{CAL}/calendars/primary/events", params=params)
        return {"events": [_event(e) for e in data.get("items", [])]}

    async def tool_get_event(self, event_id: str):
        e = await self.api.json("GET", f"{CAL}/calendars/primary/events/{event_id}")
        return {
            **_event(e),
            "description": clean_body(e.get("description", ""), True, 1500),
            "attendees": [
                {"email": a.get("email"), "response": a.get("responseStatus")} for a in e.get("attendees", []) or []
            ],
        }

    async def tool_search_events(self, query: str, start: str | None = None, end: str | None = None):
        now = now_local(DEFAULT_TZ)
        params = {
            "q": query,
            "timeMin": (parse_iso(start, DEFAULT_TZ) if start else now).isoformat(),
            "timeMax": (parse_iso(end, DEFAULT_TZ) if end else now + timedelta(days=30)).isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": 50,
            "timeZone": DEFAULT_TZ,
        }
        data = await self.api.json("GET", f"{CAL}/calendars/primary/events", params=params)
        return {"events": [_event(e) for e in data.get("items", [])]}

    async def tool_find_free_slots(
        self,
        start: str,
        end: str,
        duration_minutes: int = 30,
        work_hours_start: str = "09:00",
        work_hours_end: str = "18:00",
        timezone: str = DEFAULT_TZ,
    ):
        s, e = parse_iso(start, timezone), parse_iso(end, timezone)
        data = await self.api.json(
            "POST",
            f"{CAL}/freeBusy",
            json={"timeMin": s.isoformat(), "timeMax": e.isoformat(), "items": [{"id": "primary"}]},
        )
        busy = [
            (parse_iso(b["start"], timezone), parse_iso(b["end"], timezone))
            for b in data.get("calendars", {}).get("primary", {}).get("busy", [])
        ]
        return {"slots": free_slots(busy, s, e, duration_minutes, work_hours_start, work_hours_end, timezone)}

    async def tool_create_event(
        self,
        title: str,
        start: str,
        end: str | None = None,
        duration_minutes: int = 30,
        attendees: list[str] | None = None,
        description: str = "",
        location: str = "",
        timezone: str = DEFAULT_TZ,
        send_invites: bool = True,
        conference: str = "none",
    ):
        zone = timezone or DEFAULT_TZ
        start_dt = as_local(start, zone)
        end_dt = as_local(end, zone) if end else start_dt + timedelta(minutes=duration_minutes or 30)
        kind = (conference or "none").lower()
        loc = location or ""
        note = description or ""
        body: dict[str, Any] = {
            "summary": title,
            "description": note,
            "location": loc,
            "start": {"dateTime": local_wall(start_dt, zone), "timeZone": iana_tz(zone)},
            "end": {"dateTime": local_wall(end_dt, zone), "timeZone": iana_tz(zone)},
            "attendees": [{"email": a} for a in (attendees or []) if a],
        }
        params: dict[str, Any] = {"sendUpdates": "all" if send_invites else "none"}
        if kind in {"google_meet", "meet", "hangouts"}:
            body["conferenceData"] = {
                "createRequest": {
                    "requestId": uuid.uuid4().hex,
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            }
            params["conferenceDataVersion"] = 1
        elif kind == "teams":
            body["location"] = loc or "Microsoft Teams"
            body["description"] = (
                (note + "\n\n" if note else "")
                + "Teams join links are created from Outlook. This Gmail event has no Teams URL."
            )
        e = await self.api.json("POST", f"{CAL}/calendars/primary/events", params=params, json=body)
        out = {**_event(e), "invites_sent": bool(send_invites and attendees), "timezone": tz_label(zone), "conference": kind}
        if kind == "teams":
            out["hint"] = "Use Outlook create_teams_meeting for a Teams join URL."
        return out

    async def tool_create_google_meet(self, title: str, start: str, attendees: list[str], end: str | None = None, duration_minutes: int = 30, description: str = "", timezone: str = DEFAULT_TZ):
        return await self.tool_create_event(
            title=title,
            start=start,
            end=end,
            duration_minutes=duration_minutes,
            attendees=attendees,
            description=description,
            timezone=timezone,
            conference="google_meet",
        )

    async def tool_create_teams_meeting(self, title: str, start: str, attendees: list[str], end: str | None = None, duration_minutes: int = 30, description: str = "", timezone: str = DEFAULT_TZ):
        return await self.tool_create_event(
            title=title,
            start=start,
            end=end,
            duration_minutes=duration_minutes,
            attendees=attendees,
            description=description,
            timezone=timezone,
            conference="teams",
        )
