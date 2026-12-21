"""Which client is calling (web vs desktop).

The desktop app works on its own computer. A website turn uses the cloud computer, unless the user lets website
chats use their computer while its desktop app is online (app/desktop/prefs.py): then the turn runs as a desktop
turn, and `on_my_computer_from_web()` says so."""

from __future__ import annotations

from contextvars import ContextVar, Token

CLIENT_WEB = "web"
CLIENT_DESKTOP = "desktop"
_CLIENT: ContextVar[str] = ContextVar("lumio_client", default=CLIENT_WEB)
_FROM_WEB: ContextVar[bool] = ContextVar("lumio_web_on_my_computer", default=False)


def set_client_kind(kind: str) -> Token:
    value = (kind or "").strip().lower()
    if value not in {CLIENT_WEB, CLIENT_DESKTOP}:
        value = CLIENT_WEB
    return _CLIENT.set(value)


def reset_client_kind(token: Token) -> None:
    _CLIENT.reset(token)


def client_kind() -> str:
    return _CLIENT.get()


def prefer_local() -> bool:
    """Desktop app uses the laptop when it is online; the website always stays on E2B."""
    return client_kind() == CLIENT_DESKTOP


def set_from_web(value: bool) -> Token:
    return _FROM_WEB.set(bool(value))


def reset_from_web(token: Token) -> None:
    _FROM_WEB.reset(token)


def on_my_computer_from_web() -> bool:
    """This turn came from the website but works on the user's computer, because its desktop app is online."""
    return _FROM_WEB.get()
