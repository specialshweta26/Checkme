"""Web Push (docs/NUDGES.md): notifications that reach a browser or an installed phone app with no Lumio tab open.

Plain standards, no extra package: the message is encrypted for the one browser it goes to (RFC 8291) and signed with
this installation's own key (VAPID, RFC 8292), which is made on first use and kept encrypted in the database, so there is
nothing to configure. The browser's push service carries it and can't read it.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import struct
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuthSession, PushKey, PushSubscription

log = logging.getLogger(__name__)

MAX_PER_USER = 10
MAX_FAILURES = 8
TTL_S = 24 * 3600
TIMEOUT_S = 10


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def _hkdf(salt: bytes, secret: bytes, info: bytes, size: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=size, salt=salt, info=info).derive(secret)


def encrypt_for(data: bytes, p256dh: str, auth: str, *, salt: bytes | None = None,
                sender: ec.EllipticCurvePrivateKey | None = None) -> bytes:  # fmt: skip
    """``data`` as one aes128gcm record only the browser holding this subscription can open."""
    theirs = unb64(p256dh)
    salt, sender = salt or os.urandom(16), sender or ec.generate_private_key(ec.SECP256R1())
    ours = _point(sender.public_key())
    shared = sender.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), theirs))
    secret = _hkdf(unb64(auth), shared, b"WebPush: info\0" + theirs + ours, 32)
    key = _hkdf(salt, secret, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _hkdf(salt, secret, b"Content-Encoding: nonce\0", 12)
    return salt + struct.pack("!IB", 4096, len(ours)) + ours + AESGCM(key).encrypt(nonce, data + b"\x02", None)


async def keys(db: AsyncSession) -> tuple[str, str]:
    """(public key, private key as PEM), made once for the installation whichever process asks first."""
    from app.security import decrypt, encrypt

    row = await db.get(PushKey, 1)
    if row is None:
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        await db.execute(pg_insert(PushKey).values(id=1, public=b64(_point(key.public_key())), private=encrypt(pem.decode()))
                         .on_conflict_do_nothing(index_elements=["id"]))  # fmt: skip
        await db.commit()
        row = await db.get(PushKey, 1, populate_existing=True)
    return row.public, decrypt(row.private) or ""


async def subscribe(db: AsyncSession, user_id, session_id, endpoint: str, p256dh: str, auth: str, mobile: bool) -> None:
    """Save this browser for this user (a browser belongs to whoever is signed in on it now)."""
    from app.connectors.urlsafety import UnsafeUrl, validate_public_url

    if not endpoint.startswith("https://") or len(endpoint) > 2000:
        raise ValueError("This browser gave no usable push address.")
    try:
        await validate_public_url(endpoint)
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(p256dh))
        if len(unb64(auth)) != 16:
            raise ValueError("bad auth")
    except (UnsafeUrl, ValueError) as exc:
        raise ValueError("This browser's push details aren't valid.") from exc
    values = {"user_id": user_id, "session_id": session_id, "p256dh": p256dh, "auth": auth, "mobile": mobile, "failures": 0}
    stmt = pg_insert(PushSubscription).values(endpoint=endpoint, created_at=datetime.now(timezone.utc), **values)
    await db.execute(stmt.on_conflict_do_update(index_elements=["endpoint"], set_=values))
    keep = select(PushSubscription.id).where(PushSubscription.user_id == user_id).order_by(PushSubscription.id.desc()).limit(MAX_PER_USER)
    await db.execute(delete(PushSubscription).where(PushSubscription.user_id == user_id, PushSubscription.id.not_in(keep)))
    await db.commit()


async def unsubscribe(db: AsyncSession, user_id, endpoint: str) -> None:
    await db.execute(delete(PushSubscription).where(PushSubscription.user_id == user_id, PushSubscription.endpoint == endpoint))
    await db.commit()


def _live(user_id):
    """The user's browsers whose sign-in is still good: signing out stops its notifications."""
    return (
        select(PushSubscription).join(AuthSession, AuthSession.id == PushSubscription.session_id)
        .where(PushSubscription.user_id == user_id, AuthSession.user_id == user_id, AuthSession.revoked.is_(False),
               AuthSession.expires_at > datetime.now(timezone.utc))
    )  # fmt: skip


async def count(db: AsyncSession, user_id) -> int:
    return int((await db.execute(select(func.count()).select_from(_live(user_id).subquery()))).scalar_one())


async def send_user(db: AsyncSession, user_id, message: dict, *, phones_only: bool = False) -> str:
    """Send to every browser of the user's. Never raises. ``phones_only``: the desktop app on their computer already
    showed it."""
    from app.config import get_settings

    try:
        q = _live(user_id)
        if phones_only:
            q = q.where(PushSubscription.mobile.is_(True))
        subs = (await db.execute(q)).scalars().all()
        if not subs:
            return "none"
        public, private = await keys(db)
        text = {**message, "title": str(message.get("title") or "Lumio")[:120], "body": str(message.get("body") or "")[:600]}
        data = json.dumps(text, ensure_ascii=False).encode()
        site = get_settings().public_web_url or ""
        sent = 0
        async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False) as client:
            for sub in subs:
                sent += await _send(db, client, sub, data, public, private, site)
        await db.commit()
        return "sent" if sent else "failed"
    except Exception as exc:  # noqa: BLE001 - the app itself still shows it
        log.warning("web push failed: %s", type(exc).__name__)
        return "failed"


async def _send(db, client, sub: PushSubscription, data: bytes, public: str, private: str, site: str) -> bool:
    from app.connectors.urlsafety import UnsafeUrl, validate_public_url

    at = urlparse(sub.endpoint)
    claims = {"aud": f"{at.scheme}://{at.netloc}", "exp": int(time.time()) + 12 * 3600,
              "sub": site if site.startswith("https://") else "mailto:push@example.com"}  # fmt: skip
    token = jwt.encode(claims, private, algorithm="ES256")
    try:
        await validate_public_url(sub.endpoint)
        res = await client.post(sub.endpoint, content=encrypt_for(data, sub.p256dh, sub.auth), headers={
            "Authorization": f"vapid t={token}, k={public}", "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream", "TTL": str(TTL_S), "Urgency": "high",
        })  # fmt: skip
        status = res.status_code
    except (httpx.HTTPError, UnsafeUrl):
        status = 0
    if 200 <= status < 300:
        if sub.failures:
            await db.execute(update(PushSubscription).where(PushSubscription.id == sub.id).values(failures=0))
        return True
    log.info("web push: %s answered %s", at.netloc, status)
    if status in (404, 410) or sub.failures + 1 >= MAX_FAILURES:  # the browser turned it off, or it has been dead a while
        await db.execute(delete(PushSubscription).where(PushSubscription.id == sub.id))
    else:
        await db.execute(update(PushSubscription).where(PushSubscription.id == sub.id).values(failures=PushSubscription.failures + 1))
    return False
