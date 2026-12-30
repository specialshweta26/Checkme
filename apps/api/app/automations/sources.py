"""Structured watches. Webhooks and reconciliation share one locked state transition."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import socket
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Literal
from urllib.parse import quote, urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.auth.tokens import ReauthRequired
from app.automations import service
from app.config import get_settings
from app.models import Account, Automation, working
from app.security import decrypt_json, encrypt

GOOGLE = {"gmail", "sheets", "drive"}
FEEDS = {"database", "sales", "api", "multi"}
MAX_RECORDS = 100
MAX_BYTES = 512 * 1024


def watch_cipher():
    key = get_settings().watch_encryption_key
    if not key:
        return None
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def seal(credentials):
    cipher = watch_cipher()
    if cipher is None:
        return encrypt(credentials)
    return "w1:" + cipher.encrypt(json.dumps(credentials).encode()).decode()


def unseal(value):
    if not value or not value.startswith("w1:"):
        return decrypt_json(value)
    cipher = watch_cipher()
    if cipher is None:
        return {}
    try:
        return json.loads(cipher.decrypt(value[3:].encode()))
    except InvalidToken:
        return {}


async def upgrade_watch_keys(factory):
    """The web role owns legacy ciphertext. Lock each batch against concurrent delivery."""
    if watch_cipher() is None:
        return
    after = 0
    while True:
        async with factory() as db:
            rows = list(
                await db.scalars(
                    select(Automation)
                    .where(
                        Automation.id > after,
                        Automation.trigger_type == "source",
                        Automation.state["private"].astext.is_not(None),
                        ~Automation.state["private"].astext.startswith("w1:"),
                    )
                    .order_by(Automation.id)
                    .limit(50)
                    .with_for_update(skip_locked=True)
                )
            )
            if not rows:
                return
            for row in rows:
                after = row.id
                credentials = unseal(row.state["private"])
                if "token" not in credentials or "signing" not in credentials:
                    logging.getLogger(__name__).warning("cannot migrate legacy watch %s", after)
                    continue
                private = seal(credentials) if any(credentials.values()) else None
                state = {**row.state, "private": private}
                if state.get("failures"):
                    state["next"] = 0
                row.state = state
            await db.commit()
        await asyncio.sleep(0.1)


async def migrate_watch_keys():
    from app.db import SessionLocal

    # A second sweep covers in-flight webhook locks and outgoing web instances.
    for delay in (0, 90, 600):
        await asyncio.sleep(delay)
        try:
            await upgrade_watch_keys(SessionLocal)
        except Exception as exc:
            logging.getLogger(__name__).warning("legacy watch migration failed: %s", type(exc).__name__)


class Rule(BaseModel):
    field: str = Field(min_length=1, max_length=128)
    op: Literal["eq", "ne", "gt", "gte", "lt", "lte", "contains", "drop_pct", "changed"]
    value: str = Field(default="", max_length=200)


class Source(BaseModel):
    kind: Literal["sheets", "gmail", "shopify", "sales", "database", "drive", "api", "multi"]
    target: str = Field(min_length=1, max_length=2048)
    semantic: str = Field(default="", max_length=400)
    account: str = Field(default="", max_length=320)
    token: str = Field(default="", max_length=4096, repr=False)
    signing_key: str = Field(default="", max_length=512, repr=False)
    rules: list[Rule] = Field(default_factory=list, max_length=8)
    mode: Literal["all", "any"] = "all"
    key: str = Field(default="id", min_length=1, max_length=100)
    path: str = Field(default="", max_length=128)


def now():
    return datetime.now(timezone.utc)


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def field(record, path):
    if not isinstance(record, dict):
        return None
    if path in record:
        return record[path]
    for part in path.split("."):
        if not isinstance(record, dict) or part not in record:
            return None
        record = record[part]
    return record


def number(v):
    if not re.fullmatch(r"-?\d{1,40}(?:\.\d{1,20})?", str(v).strip()):
        raise ValueError("Use a numeric threshold.")
    return Decimal(str(v).strip())


def matches(rule, record, old):
    val = field(record, rule["field"])
    if val is None or isinstance(val, (dict, list)):
        return False
    op, rhs = rule["op"], rule["value"]
    if op == "changed":
        return old is not None and old != digest(val)
    if op == "contains":
        return rhs.casefold() in str(val).casefold()
    if op in ("eq", "ne"):
        return (str(val).casefold() == rhs.casefold()) == (op == "eq")
    try:
        a, b = number(val), number(rhs)
        if op == "drop_pct":
            prev = number(old)
            return prev > 0 and (prev - a) * 100 >= prev * b
        return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
    except (ValueError, InvalidOperation):
        return False


async def public_target(url):
    # Pin the validated public IP for this connection. Never follow redirects or forward credentials.
    u = urlsplit(url)
    if (
        u.scheme != "https"
        or not u.hostname
        or u.username is not None
        or u.fragment
        or u.port not in (None, 443)
        or "\\" in url
        or not re.fullmatch(r"[a-zA-Z0-9.-]+", u.hostname)
    ):
        raise ValueError("Use a public HTTPS URL on port 443 without embedded credentials.")
    if any(re.search(r"token|secret|password|api.?key|signature", k, re.I) for k in u.query.split("&") if k):
        raise ValueError("Use the bearer token field instead of credentials in the URL.")
    try:
        infos = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM),
            4,
        )
    except (OSError, TimeoutError):
        raise ValueError("The source hostname could not be resolved.") from None
    ips = [ipaddress.ip_address(x[4][0]) for x in infos]
    if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
        raise ValueError("Only public network addresses are supported.")
    return str(next((ip for ip in ips if ip.version == 4), ips[0]))


async def create(db, user, agent, body):
    from app.automations.watches import every

    cfg = body.source
    if not cfg or not body.name.strip() or not body.action.strip():
        raise ValueError("Choose a source, a name and an action.")
    cfg.target = cfg.target.strip()
    if not cfg.target:
        raise ValueError("Enter a target.")
    if cfg.kind == "multi" and len(cfg.rules) < 2:
        raise ValueError("Add at least two conditions.")
    for rule in cfg.rules:
        if rule.op != "changed" and not rule.value.strip():
            raise ValueError("Enter a condition value.")
        if rule.op in ("gt", "lt", "gte", "lte", "drop_pct"):
            value = number(rule.value)
            if rule.op == "drop_pct" and not 0 < value <= 100:
                raise ValueError("Drop must be above 0 and at most 100 percent.")
    if cfg.kind in ("gmail", "drive", "shopify"):
        cfg.key = "id"
    if cfg.kind in FEEDS:
        await public_target(cfg.target)
    elif cfg.kind == "shopify":
        if not re.fullmatch(r"[a-z0-9-]+\.myshopify\.com", cfg.target) or not cfg.token:
            raise ValueError("Use the myshopify.com domain and an Admin API token with read_orders.")
    elif cfg.kind in GOOGLE:
        account = await db.scalar(
            select(Account).where(
                Account.user_id == user.id,
                Account.provider == "google",
                Account.email == cfg.account,
            )
        )
        if not account:
            raise ValueError("Link this Google account first.")
        if cfg.kind != "gmail" and not re.fullmatch(r"[a-zA-Z0-9_-]{5,160}", cfg.target):
            raise ValueError("Enter the spreadsheet or folder ID, without the URL.")
        if cfg.kind == "sheets" and not cfg.path:
            raise ValueError("Enter a sheet range including the header row.")
    owner = await service._routine_owner(db, user, agent)
    secret = secrets.token_urlsafe(32)
    spec = cfg.model_dump(exclude={"token", "signing_key"})
    private = seal(dict(token=cfg.token, signing=cfg.signing_key)) if cfg.token or cfg.signing_key else None
    row = Automation(
        user_id=user.id,
        agent_id=owner.id,
        trigger_type="source",
        trigger=cfg.kind,
        name=body.name.strip()[:200],
        action=body.action.strip()[:8000],
        condition=cfg.semantic.strip(),
        enabled=True,
        requires_approval=True,
        every_minutes=every(body.every_minutes),
        webhook_secret_hash=service._secret_hash(secret),
        state={"spec": spec, "private": private, "next": 0},
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {**service.serialize_automation(row), "secret": secret}


def transition(state, records, via, stamp):
    spec = state["spec"]
    seen = dict(state.get("seen", {}))
    batch_keys = set()
    baseline = via == "poll" and not state.get("baseline")
    hits = []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("Expected JSON objects.")
        key = field(record, spec["key"])
        if key is None and (len(records) > 1 or spec["kind"] in ("database", "sheets", "shopify", "gmail", "drive")):
            raise ValueError("Missing record key.")
        if key is not None and (isinstance(key, (dict, list, bool)) or not str(key).strip()):
            raise ValueError("Invalid record key.")
        k = digest(str(key)) if key is not None else digest(None)
        if k in batch_keys:
            raise ValueError("Duplicate record key.")
        batch_keys.add(k)
        prev = seen.pop(k, {})
        fp = digest(record)
        if (spec["kind"] in ("gmail", "shopify") and prev) or prev.get("fp") == fp:
            seen[k] = prev
            continue
        rules = spec["rules"]
        old = prev.get("old", {})
        results = [matches(r, record, old.get(str(i))) for i, r in enumerate(rules)]
        match = not rules or (all(results) if spec["mode"] == "all" else any(results))
        # Comparisons against the previous value are pulse events, thresholds are edge triggered.
        pulse = any(r["op"] in ("drop_pct", "changed") and v for r, v in zip(rules, results))
        new = {}
        for i, r in enumerate(rules):
            val = field(record, r["field"])
            if r["op"] == "drop_pct":
                new[str(i)] = str(val)[:64]
            elif r["op"] == "changed":
                new[str(i)] = digest(val)
        seen[k] = {"fp": fp, "match": match, "old": new}
        if (
            not baseline
            and match
            and (not prev.get("match") or pulse or (not rules and spec["kind"] in FEEDS | {"sheets"}))
        ):
            hits.append(record)
    result = {
        **state,
        "seen": dict(list(seen.items())[-256:]),
        "checked_at": stamp.isoformat(),
        "via": via,
        "error": "",
        "baseline": bool(state.get("baseline") or via == "poll"),
    }
    if hits:
        result.update(changed_at=stamp.isoformat(), fired=state.get("fired", 0) + 1)
    return result, hits


async def apply(db, row, records, via, event_id):
    from app.automations.triggers import _event_data

    if len(records) > MAX_RECORDS:
        raise ValueError("Too many records.")
    stamp = now()
    state, hits = transition(row.state, records, via, stamp)
    if via == "poll":
        state.update(next=int(stamp.timestamp()) + row.every_minutes * 60, failures=0)
    else:
        state.update(pushed_at=stamp.isoformat())
    row.state = state
    if not hits:
        await db.commit()
        return {"accepted": True, "ignored": True}
    text = json.dumps(hits, ensure_ascii=False)
    data = (
        {"matches": len(hits), "records": hits}
        if len(text) < 14000
        else {"matches": len(hits), "preview": text[:12000], "truncated": True}
    )
    prompt = f"Watch: {row.name}\nSource: {row.trigger}\nAction: {row.action}\n" + _event_data("watch_records", data)
    return await service.queue_event(db, row, event_id, f"{row.trigger} via {via}", prompt, records=hits)


async def fetch(client, url, headers, *, pinned=False, params=None, body=None):
    target = httpx.URL(url)
    ext = {}
    if pinned:
        ip = await public_target(url)
        headers = {**headers, "Host": target.host}
        ext = {"sni_hostname": target.host}
        target = target.copy_with(host=ip)
    headers = {**headers, "Accept-Encoding": "identity"}
    async with client.stream(
        "POST" if body else "GET",
        target,
        headers=headers,
        params=params,
        extensions=ext,
        json=body,
    ) as response:
        if not 200 <= response.status_code < 300:
            raise ValueError(f"Source HTTP {response.status_code}")
        if response.headers.get("content-encoding", "identity") not in ("identity", ""):
            raise ValueError("Unexpected compressed response")
        buf = bytearray()
        async for chunk in response.aiter_bytes(16384):
            buf.extend(chunk)
            if len(buf) > MAX_BYTES:
                raise ValueError("Response too large.")
        return json.loads(buf)


def order(data):
    return {
        "id": str(data["id"]).split("/")[-1],
        "total_price": str(data["total_price"]),
        "currency": data.get("currency"),
        "name": data.get("name"),
    }


async def read_source(db, row):
    from app.auth.tokens import account_access_token

    cfg = row.state["spec"]
    target, kind, path = cfg["target"], cfg["kind"], cfg["path"]
    creds = {}
    if kind in FEEDS or kind == "shopify":
        private = row.state["private"]
        if private is not None:
            creds = unseal(private)
            if "token" not in creds:
                raise ValueError("Saved source credentials cannot be decrypted.")
        elif kind == "shopify":
            raise ValueError("Missing Shopify credentials.")
    async with httpx.AsyncClient(timeout=8, trust_env=False, follow_redirects=False) as client:
        if kind in FEEDS:
            headers = {"Authorization": "Bearer " + creds["token"]} if creds.get("token") else {}
            data = await fetch(client, target, headers, pinned=True)
            if path:
                data = field(data, path)
            return data if isinstance(data, list) else [data]
        if kind == "shopify":
            query = "{orders(first:100,sortKey:CREATED_AT,reverse:true){nodes{id name totalPriceSet{shopMoney{amount currencyCode}}}}}"
            data = await fetch(
                client,
                f"https://{target}/admin/api/2026-10/graphql.json",
                {"X-Shopify-Access-Token": creds["token"]},
                body={"query": query},
            )
            return [
                order(
                    {
                        "id": o["id"],
                        "name": o["name"],
                        "total_price": o["totalPriceSet"]["shopMoney"]["amount"],
                        "currency": o["totalPriceSet"]["shopMoney"]["currencyCode"],
                    }
                )
                for o in data["data"]["orders"]["nodes"]
            ]
        account = await db.scalar(
            select(Account).where(
                Account.provider == "google",
                Account.user_id == row.user_id,
                Account.email == cfg["account"],
            )
        )
        if not account:
            raise ValueError("Account disconnected.")
        headers = {"Authorization": "Bearer " + await account_access_token(account.id)}
        await subscribe(client, row, headers)
        if kind == "sheets":
            data = await fetch(
                client,
                f"https://sheets.googleapis.com/v4/spreadsheets/{target}/values/{quote(path, safe='')}",
                headers,
                params={"valueRenderOption": "UNFORMATTED_VALUE"},
            )
            values = data.get("values", [])
            if not values:
                return []
            if len(set(values[0])) != len(values[0]) or cfg["key"] not in values[0]:
                raise ValueError("Missing or duplicate headers.")
            return [dict(zip(values[0], r)) for r in values[1:] if r]
        if kind == "drive":
            data = await fetch(
                client,
                "https://www.googleapis.com/drive/v3/files",
                headers,
                params={
                    "q": f"'{target}' in parents and trashed=false",
                    "orderBy": "createdTime desc",
                    "pageSize": 100,
                    "fields": "files(id,name,mimeType,createdTime,webViewLink)",
                },
            )
            return data["files"]
        base = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
        data = await fetch(client, base, headers, params={"q": target, "maxResults": 50})
        records = []
        for msg in data.get("messages", []):
            if digest(msg["id"]) in row.state.get("seen", {}) or not row.state.get("baseline"):
                records.append({"id": msg["id"]})
                continue
            meta = await fetch(
                client,
                base + "/" + quote(msg["id"], safe=""),
                headers,
                params={"format": "metadata", "metadataHeaders": ["From", "Subject"]},
            )
            records.append(
                {
                    "id": msg["id"],
                    "snippet": meta.get("snippet", ""),
                    **{h["name"].lower(): h["value"] for h in meta["payload"]["headers"]},
                }
            )
        return records


async def deliver(db, source_id, headers, raw):
    row = await db.scalar(
        select(Automation)
        .where(
            Automation.id == source_id,
            Automation.trigger_type == "source",
            Automation.enabled.is_(True),
        )
        .with_for_update()
    )
    if not row:
        raise LookupError
    state = dict(row.state)
    cfg = state["spec"]
    shop = headers.get("x-shopify-hmac-sha256")
    google = headers.get("x-goog-channel-token")
    if shop:
        key = unseal(state.get("private")).get("signing", "")
        signature = base64.b64encode(hmac.digest(key.encode(), raw, "sha256")).decode()
        if (
            row.trigger != "shopify"
            or not key
            or not hmac.compare_digest(shop.encode(), signature.encode())
            or headers.get("x-shopify-shop-domain") != cfg["target"]
            or headers.get("x-shopify-topic") != "orders/create"
        ):
            raise PermissionError
        eid = headers.get("x-shopify-webhook-id")
    elif google:
        if (
            row.trigger not in ("sheets", "drive")
            or not service._same_secret(google, state.get("channel_hash", ""))
            or headers.get("x-goog-channel-id") != state.get("channel_id")
            or not state.get("channel_id")
        ):
            raise PermissionError
        eid = str(state["channel_id"]) + ":" + headers.get("x-goog-message-number", "")
    else:
        if not service._same_secret(headers.get("x-checkme-secret", ""), row.webhook_secret_hash):
            raise PermissionError
        eid = headers.get("idempotency-key")
    if not eid or len(eid) > 255:
        raise ValueError("Supply Idempotency-Key.")
    recent = state.get("recent", [])
    signature = digest(eid)
    if signature in recent:
        return {"accepted": True, "duplicate": True}
    state["recent"] = [*recent[-255:], signature]
    payload = {} if google else json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object.")
    if google or (not shop and payload.get("refresh") is True):
        # Change-only notifications never perform authenticated reads in the request.
        row.state = {
            **state,
            "next": 0,
            "pending": True,
            "pushed_at": now().isoformat(),
        }
        await db.commit()
        return {"accepted": True, "refresh": True}
    record = order(payload) if shop else payload.get("record", payload)
    row.state = state
    return await apply(db, row, [record], "webhook", "source:" + signature)


async def poll(db, row, *, manual=False):
    if not row.enabled:
        raise ValueError("Resume this watch first.")
    start = now()
    state = dict(row.state)
    if not manual and state.get("next", 0) > start.timestamp():
        return {}
    try:
        async with asyncio.timeout(18):
            records = await read_source(db, row)
        state = dict(row.state)
        state["next"] = int(start.timestamp()) + row.every_minutes * 60
        state["failures"] = 0
        via = "webhook" if state.pop("pending", False) and state.get("baseline") else "poll"
        if via == "poll":
            state.pop("pending", None)
        row.state = state
        return await apply(db, row, records, via, "reconcile:" + str(uuid.uuid4()))
    except (
        ReauthRequired,
        TimeoutError,
        httpx.HTTPError,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        RecursionError,
        LookupError,
    ) as exc:
        failures = min(6, state.get("failures", 0) + 1)

        known = {
            "Saved source credentials cannot be decrypted.",
            "Missing record key.",
            "Invalid record key.",
            "Duplicate record key.",
            "Unexpected compressed response",
            "Response too large.",
            "The source hostname could not be resolved.",
            "Only public network addresses are supported.",
            "Expected JSON objects.",
            "Too many records.",
        }
        logging.getLogger(__name__).warning(
            "source poll id=%s manual=%s exception=%s", row.id, manual, type(exc).__name__
        )
        err = (
            str(exc)
            if str(exc) in known or re.fullmatch(r"Source HTTP [0-9]{3}", str(exc))
            else "Source connection failed."
            if isinstance(exc, (httpx.HTTPError, TimeoutError))
            else "Check access, record key and source format."
        )
        row.state = {
            **state,
            "checked_at": start.isoformat(),
            "error": err,
            "failures": failures,
            "next": int(start.timestamp()) + min(3600, 60 * 2**failures),
        }
        await db.commit()
        return {}


async def run_due(factory):
    """Bound each worker's reconciliation pass. Other workers skip claimed rows."""
    from sqlalchemy import BigInteger, literal_column

    due = literal_column("(state->>'next')::bigint", BigInteger)
    async with factory() as db:
        ids = list(
            await db.scalars(
                select(Automation.id)
                .where(
                    Automation.enabled.is_(True),
                    Automation.trigger_type == "source",
                    due <= int(now().timestamp()),
                    working(Automation.user_id),
                )
                .order_by(due, Automation.id)
                .limit(60)
            )
        )
    slots = asyncio.Semaphore(3)

    async def one(ident):
        async with slots, factory() as db:
            try:
                row = await db.scalar(
                    select(Automation)
                    .where(
                        Automation.id == ident,
                        Automation.trigger_type == "source",
                        Automation.enabled.is_(True),
                    )
                    .with_for_update(skip_locked=True)
                )
                if row:
                    out = await poll(db, row)
                    return int(bool(out.get("job_id")))
            except Exception as exc:
                logging.getLogger(__name__).warning("watch %s failed: %s", ident, type(exc).__name__)
            return 0

    return sum(await asyncio.gather(*(one(i) for i in ids)))


async def subscribe(client, row, headers):
    """A Google push channel carries a wake-up only. Always reread under the owner's OAuth identity."""

    settings = get_settings()
    cfg = row.state["spec"]
    kind = cfg["kind"]
    ts = int(now().timestamp())
    if row.state.get("renew", 0) > ts:
        return
    callback = settings.public_web_url.rstrip("/") + "/api/webhooks/watches/" + str(row.id)
    try:
        if kind == "gmail":
            if not settings.gmail_watch_topic or not (
                settings.gmail_watch_push_email or settings.gmail_watch_push_secret
            ):
                row.state = {**row.state, "subscription": "Relay or polling"}
                return
            result = await fetch(
                client,
                "https://gmail.googleapis.com/gmail/v1/users/me/watch",
                headers,
                body={"topicName": settings.gmail_watch_topic},
            )
            expiry = int(result["expiration"]) // 1000
            extra = {}
        else:
            channel = str(uuid.uuid4())
            secret = secrets.token_urlsafe(32)
            base = "https://www.googleapis.com/drive/v3/"
            params = {}
            if kind == "drive":
                token = await fetch(client, base + "changes/startPageToken", headers)
                params["pageToken"] = token["startPageToken"]
                url = base + "changes/watch"
            else:
                url = base + "files/" + cfg["target"] + "/watch"
            result = await fetch(
                client,
                url,
                headers,
                params=params,
                body={
                    "id": channel,
                    "type": "web_hook",
                    "address": callback,
                    "token": secret,
                    "expiration": str((ts + 82800) * 1000),
                },
            )
            expiry = int(result["expiration"]) // 1000
            extra = {
                "channel_id": channel,
                "channel_hash": service._secret_hash(secret),
            }
        row.state = {
            **row.state,
            **extra,
            "renew": max(ts + 600, expiry - 3600),
            "subscription": "Google push registered",
        }
    except Exception as exc:
        logging.getLogger(__name__).info("watch %s subscription unavailable: %s", row.id, type(exc).__name__)
        row.state = {
            **row.state,
            "renew": ts + 3600,
            "subscription": "Polling · retrying Google push",
        }


def verify_pubsub(token, settings):
    import jwt

    try:
        key = google_keys().get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=settings.public_web_url.rstrip("/") + "/api/webhooks/google/gmail",
            issuer="https://accounts.google.com",
            options={"require": ["exp", "iat", "sub"]},
        )
        return claims.get("email_verified") is True and claims.get("email") == settings.gmail_watch_push_email
    except (jwt.PyJWTError, ValueError, TypeError):
        return False


@lru_cache(maxsize=1)
def google_keys():
    import jwt

    return jwt.PyJWKClient("https://www.googleapis.com/oauth2/v3/certs", timeout=5)


async def gmail_push(db, payload, secret, bearer=""):

    settings = get_settings()
    expected = settings.gmail_watch_push_secret
    if not expected or not hmac.compare_digest(secret.encode(), expected.encode()):
        if (
            not settings.gmail_watch_push_email
            or not bearer.startswith("Bearer ")
            or not await asyncio.to_thread(verify_pubsub, bearer[7:], settings)
        ):
            raise PermissionError
    msg = payload["message"]
    data = json.loads(base64.urlsafe_b64decode(msg["data"] + "==="))
    address = data["emailAddress"]
    if (
        not isinstance(address, str)
        or not address
        or not isinstance(msg.get("messageId"), str)
        or not 0 < len(msg["messageId"]) <= 255
    ):
        raise ValueError
    rows = await db.scalars(
        select(Automation)
        .where(
            Automation.enabled.is_(True),
            Automation.trigger_type == "source",
            Automation.trigger == "gmail",
            Automation.state["spec"]["account"].astext == address,
        )
        .with_for_update()
    )
    for row in rows:
        if row.state.get("message_id") != msg["messageId"]:
            row.state = {
                **row.state,
                "next": 0,
                "pending": True,
                "message_id": msg["messageId"],
                "pushed_at": now().isoformat(),
            }
    await db.commit()


async def source_loop():

    from app.db import SessionLocal
    from app.jobs.worker import wake

    while True:
        try:
            if await run_due(SessionLocal):
                wake()
        except Exception as exc:
            logging.getLogger(__name__).warning("Source watch pass failed: %s", type(exc).__name__)
        await asyncio.sleep(30)
