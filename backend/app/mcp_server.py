import logging
import re
from hmac import compare_digest

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from app.core.config import Settings


def create_mcp_server(settings: Settings) -> FastMCP:
    from app.mcp_read import list_accounts, list_messages, read_message, search_messages

    # The SDK can log JSON-RPC payloads and validation errors.
    logging.getLogger("mcp.server").setLevel(logging.CRITICAL)
    mcp = FastMCP(
        "InboxOne",
        stateless_http=True,
        json_response=True,
        streamable_http_path="/mcp",
        # MCPAuthentication validates these headers before the transport reads the body.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    for tool in (list_accounts, list_messages, search_messages, read_message):
        mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))(tool)
    if settings.mcp_allow_send:
        from app.mcp_write import reply_email, send_email

        for tool in (send_email, reply_email):
            mcp.tool(
                annotations=ToolAnnotations(
                    readOnlyHint=False,
                    destructiveHint=False,
                    idempotentHint=False,
                    openWorldHint=True,
                )
            )(tool)
    return mcp


class MCPAuthentication:
    def __init__(self, settings: Settings):
        self.token = settings.mcp_token.get_secret_value().encode("ascii")
        self.allowed_hosts = {
            host.strip().lower() for host in settings.mcp_allowed_hosts.split(",") if host.strip()
        }
        self.allowed_origins = {
            origin.strip() for origin in settings.mcp_allowed_origins.split(",") if origin.strip()
        }

    def _allowed_host(self, host: str) -> bool:
        hostname, _, port = host.rpartition(":")
        if re.fullmatch(r"[0-9]{1,5}", port) and 1 <= int(port) <= 65535:
            return host in self.allowed_hosts or f"{hostname}:*" in self.allowed_hosts
        return "*" not in host and host in self.allowed_hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        origins = headers.getlist("origin")
        credentials = headers.getlist("authorization")
        scheme, _, token = credentials[0].partition(" ") if credentials else ("", "", "")
        if len(hosts) != 1 or not self._allowed_host(hosts[0].lower()):
            response = Response("Invalid Host header", status_code=421)
        elif origins and (len(origins) != 1 or origins[0] not in self.allowed_origins):
            response = Response("Invalid Origin header", status_code=403)
        elif (
            len(credentials) != 1
            or scheme.lower() != "bearer"
            or not compare_digest(token.encode("latin-1"), self.token)
        ):
            response = Response(
                "Unauthorized",
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        else:
            scope = {
                **scope,
                "headers": [
                    (name, value) for name, value in scope["headers"] if name != b"authorization"
                ],
            }
            await scope["app"].state.mcp_transport(scope, receive, send)
            return
        await response(scope, receive, send)
