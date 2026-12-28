from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from cryptography.fernet import Fernet, InvalidToken
from itsdangerous import BadData, URLSafeTimedSerializer

from app.config import get_settings

log = logging.getLogger(__name__)

SESSION_COOKIE = "pa_session"
OAUTH_COOKIE = "pa_oauth"


def _fernet() -> Fernet:
    key = get_settings().token_encryption_key
    if not key:
        key = base64.urlsafe_b64encode(hashlib.sha256(get_settings().session_secret.encode()).digest()).decode()
    try:
        return Fernet(key.encode())
    except ValueError:
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def check_secrets(role: str) -> None:
    """Refuse to start a server of a split deployment that lacks the shared secrets.

    Found live: the worker had neither, so it fell back to the development key, couldn't unlock any saved sign-in or key,
    and called other services without one. Nothing said so."""
    s = get_settings()
    if role != "all" and not s.token_encryption_key and s.session_secret == type(s).model_fields["session_secret"].default:
        raise RuntimeError(
            f"TOKEN_ENCRYPTION_KEY and SESSION_SECRET are not set on this {role} server, so it can't unlock saved sign-ins and keys. "
            "Give it the same values as the API (on Render: link the API's environment group to it)."
        )


def encrypt(value: str | dict) -> str:
    raw = value if isinstance(value, str) else json.dumps(value)
    return _fernet().encrypt(raw.encode()).decode()


def decrypt(token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        log.warning("a saved secret can't be unlocked: is TOKEN_ENCRYPTION_KEY the same on every server?")
        return None


LOCKED = "Its saved sign-in can't be read any more. Connect it again to keep using it."


def locked(token: str | None) -> bool:
    """Something is saved, but this server's key doesn't open it: whoever saved it has to sign in again."""
    if not token:
        return False
    try:
        _fernet().decrypt(token.encode())
    except InvalidToken:
        return True
    return False


def decrypt_json(token: str | None) -> dict:
    raw = decrypt(token)
    return json.loads(raw) if raw else {}


def issue_session_jwt(user_id: uuid.UUID, session_id: uuid.UUID, expires_at: datetime) -> str:
    payload = {"sub": str(user_id), "sid": str(session_id), "exp": int(expires_at.timestamp())}
    return jwt.encode(payload, get_settings().session_secret, algorithm="HS256")


def read_session_jwt(token: str) -> dict | None:
    try:
        return jwt.decode(token, get_settings().session_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None


def session_expiry() -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=get_settings().session_ttl_days)


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().session_secret, salt="oauth-state")


def _file_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().session_secret, salt="file-link")


def file_link_ttl_s() -> int:
    days = max(1, int(get_settings().file_link_ttl_days or 90))
    return days * 86400


def sign_state(data: dict[str, Any]) -> str:
    return _serializer().dumps(data)


def load_state(value: str, max_age: int = 600) -> dict[str, Any] | None:
    try:
        return _serializer().loads(value, max_age=max_age)
    except BadData:
        return None


def sign_file_token(data: dict[str, Any]) -> str:
    return _file_serializer().dumps(data)


def load_file_token(value: str, max_age: int | None = None) -> dict[str, Any] | None:
    age = file_link_ttl_s() if max_age is None else max_age
    try:
        return _file_serializer().loads(value, max_age=age)
    except BadData:
        try:
            return _serializer().loads(value, max_age=age)
        except BadData:
            return None


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def random_token(n: int = 32) -> str:
    return secrets.token_urlsafe(n)
