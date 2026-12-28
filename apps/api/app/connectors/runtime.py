from __future__ import annotations

from typing import Any

from connector_core import BinaryResult, ToolError
from gmail_mcp import GmailConnector
from outlook_mcp import OutlookConnector

from app.auth.tokens import ReauthRequired, account_access_token, mcp_access_token
from app.connectors.mcp_client import call_mcp_tool
from app.models import Connector
from app.security import LOCKED, decrypt_json, locked

_BUILTIN = {"gmail": GmailConnector, "outlook": OutlookConnector}


class RuntimeConnector:
    def __init__(self, row: Connector):
        self.row = row
        self.id = row.id
        self.kind = row.kind
        self.provider = row.provider
        self.name = row.alias or row.name
        self.slug = row.slug

    async def call(self, name: str, args: dict[str, Any]) -> Any:
        """Call a tool. Actions that leave the app (send, reply, create an event…) happen once per exact content
        within a few minutes, even if a request is retried (app/connectors/idempotency.py)."""
        from app.connectors import idempotency

        computer = self.kind == "builtin" and self.provider in ("daytona", "trusted_local", "local", "computer_local")
        builtin_mail = self.kind == "builtin" and self.provider in _BUILTIN
        if not computer and idempotency.is_side_effect(name, builtin_mail):
            return await idempotency.once(self.row.user_id, self.slug, name, args, lambda: self._call(name, args))
        return await self._call(name, args)

    async def _call(self, name: str, args: dict[str, Any]) -> Any:
        if self.kind == "builtin":
            if self.provider == "daytona":
                from app.connectors.daytona_box import call_daytona
                from app.jobs import computer_lock

                await computer_lock.ensure()
                return await call_daytona(self.row, name, args)
            if self.provider in ("trusted_local", "local", "computer_local"):
                from app.desktop.agent import LocalOffline, call_local
                from app.jobs import computer_lock

                await computer_lock.ensure()
                try:
                    result = await call_local(self.row.user_id, name, args)
                except LocalOffline as vis_exc:
                    raise ToolError(str(vis_exc) or "desktop app is not connected") from vis_exc
                if name == "publish_file" and isinstance(result, dict) and result.get("content_b64"):
                    import base64

                    from app.storage import guess_media_type

                    raw = base64.b64decode(result["content_b64"])
                    filename = str(result.get("filename") or "file")
                    return BinaryResult(
                        filename=filename,
                        content_type=str(result.get("content_type") or guess_media_type(filename)),
                        data=raw,
                    )
                return result
            if self.provider in ("composio_github", "github_app"):
                from app.connectors.github import call_github

                return await call_github(self.row, name, args)
            if self.provider == "composio":
                from app.connectors.composio_box import call_composio

                return await call_composio(self.row, name, args)
            cls = _BUILTIN.get(self.provider)
            if cls is None:
                raise ToolError(f"Unknown builtin provider {self.provider}")
            account_id = self.row.account_id
            if account_id is None:
                raise ToolError("Builtin connector is missing its OAuth account")

            async def token():
                return await account_access_token(account_id)

            return await cls(token).call(name, args)

        if locked(self.row.credentials_enc):
            raise ReauthRequired(LOCKED)
        creds = decrypt_json(self.row.credentials_enc)
        if self.row.auth_type == "oauth":
            creds["access_token"] = await mcp_access_token(self.row.id)
        if not self.row.server_url:
            raise ToolError("MCP connector has no server URL")
        try:
            from app.connectors import mcp_policy

            from app.connectors.mcp_client import MANAGED

            token = MANAGED.set(True)
            try:
                return await mcp_policy.run(
                    self.row, name, args, lambda: call_mcp_tool(self.row.server_url, creds, name, args)
                )
            finally:
                MANAGED.reset(token)
        except ReauthRequired as exc:
            raise ToolError(str(exc)) from exc


def is_binary(result: Any) -> bool:
    return isinstance(result, BinaryResult)
