"""Security headers on every response, with a strict Content-Security-Policy.

The pages load only their own CSS and the vendored HTMX file, so the policy allows 'self' and
nothing inline. Swagger UI at /docs is FastAPI's: it loads from cdn.jsdelivr.net and starts with
an inline script, so /docs alone gets a wider policy.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)
DOCS_CSP = (
    "default-src 'none'; script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
    "style-src 'self' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
DOCS_PATHS = ("/docs", "/docs/oauth2-redirect")
HSTS = (
    b"max-age=63072000"  # two years; no includeSubDomains: the host's other subdomains aren't ours
)
HEADERS = {
    b"x-content-type-options": b"nosniff",
    b"referrer-policy": b"no-referrer",
    b"x-frame-options": b"DENY",
    b"cross-origin-opener-policy": b"same-origin",
    b"permissions-policy": b"camera=(), microphone=(), geolocation=()",
}


class SecurityHeaders:
    """Pure ASGI middleware (no BaseHTTPMiddleware: it would buffer streaming responses)."""

    def __init__(
        self, app: ASGIApp, csp: str = CSP, docs_csp: str = DOCS_CSP, hsts: bool = False
    ) -> None:
        self.app = app
        self.csp = csp
        self.docs_csp = docs_csp
        # Strict-Transport-Security, only for a site that is served over https alone.
        self.extra = [(b"strict-transport-security", HSTS)] if hsts else []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        csp = self.docs_csp if scope.get("path") in DOCS_PATHS else self.csp

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() not in HEADERS and k.lower() != b"content-security-policy"
                ]
                if self.extra:
                    headers = [h for h in headers if h[0].lower() != b"strict-transport-security"]
                headers += list(HEADERS.items()) + self.extra
                headers.append((b"content-security-policy", csp.encode()))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)
