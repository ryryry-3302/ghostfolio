"""Single-port gateway: one address for both Ghostfolio and the analytics dashboard.

    /analytics/...  -> this analytics app (mounted in-process)
    everything else -> Ghostfolio (reverse proxy to GHOSTFOLIO_URL, which listens on loopback only)

Ghostfolio's HTML pages get one extra <script> tag that adds an "Analytics" tab to its top bar.
Nothing else is modified: bodies are streamed through untouched (still compressed), status codes,
cookies and caching headers are passed as-is. No request or response content is logged.
"""

from __future__ import annotations

import contextlib
import os

import httpx
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route

from .app import GHOSTFOLIO_URL
from .app import app as analytics_app

PREFIX = "/analytics"
TAB_SCRIPT = b'<script src="/analytics/static/gf-tab.js" defer></script>'
PROXY_TIMEOUT = float(os.environ.get("PROXY_TIMEOUT_SECONDS", "300"))
METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
# Hop-by-hop headers (RFC 9110 §7.6.1) are connection-specific and never forwarded.
HOP_BY_HOP = {b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
              b"te", b"trailer", b"transfer-encoding", b"upgrade", b"host"}


def inject_tab(html: bytes) -> bytes:
    """Insert the tab script before </body> (or append it); idempotent."""
    if TAB_SCRIPT in html:
        return html
    i = html.rfind(b"</body>")
    return html + TAB_SCRIPT if i < 0 else html[:i] + TAB_SCRIPT + html[i:]


def rewrite_location(location: str, upstream: str) -> str:
    """Absolute redirects to the internal upstream address become relative to the gateway."""
    if location.startswith(upstream):
        return location[len(upstream):] or "/"
    return location


def wants_html(method: str, accept: str) -> bool:
    return method == "GET" and "text/html" in accept


def forward_headers(raw: list[tuple[bytes, bytes]], *, drop: set[bytes] = frozenset()) -> list[tuple[bytes, bytes]]:
    return [(k, v) for k, v in raw if k.lower() not in HOP_BY_HOP and k.lower() not in drop]


async def proxy(request: Request) -> Response:
    client: httpx.AsyncClient = request.app.state.client
    raw_path = request.scope.get("raw_path") or request.url.path.encode()
    target = raw_path.decode("latin-1")
    if request.url.query:
        target += "?" + request.url.query
    html = wants_html(request.method, request.headers.get("accept", ""))
    # HTML pages are fetched uncompressed so the tab script can be inserted (they are small).
    headers = forward_headers(request.scope["headers"], drop={b"accept-encoding"} if html else set())
    upstream_req = client.build_request(request.method, target, headers=headers, content=request.stream())
    try:
        upstream = await client.send(upstream_req, stream=True)
    except httpx.HTTPError:
        return Response("Ghostfolio is not reachable right now. It may still be starting; retry in a minute.",
                        status_code=502, media_type="text/plain")

    out = forward_headers(upstream.headers.raw)
    out = [(k, rewrite_location(v.decode("latin-1"), GHOSTFOLIO_URL).encode("latin-1"))
           if k.lower() == b"location" else (k, v) for k, v in out]

    ctype = upstream.headers.get("content-type", "")
    if html and ctype.startswith("text/html") and "content-encoding" not in upstream.headers:
        body = inject_tab(await upstream.aread())
        await upstream.aclose()
        resp = Response(body, status_code=upstream.status_code)
        resp.raw_headers = [h for h in out if h[0].lower() != b"content-length"] + [
            (b"content-length", str(len(body)).encode())]
        return resp

    resp = StreamingResponse(upstream.aiter_raw(), status_code=upstream.status_code,
                             background=BackgroundTask(upstream.aclose))
    resp.raw_headers = out
    return resp


@contextlib.asynccontextmanager
async def lifespan(app: Starlette):
    # Mounted apps do not get lifespan events on their own: run the analytics startup hooks here.
    async with analytics_app.router.lifespan_context(analytics_app):
        async with httpx.AsyncClient(base_url=GHOSTFOLIO_URL, follow_redirects=False, trust_env=False,
                                     timeout=httpx.Timeout(PROXY_TIMEOUT, connect=5.0)) as client:
            app.state.client = client
            yield


gateway = Starlette(
    routes=[
        Route(PREFIX, lambda _r: RedirectResponse(f"{PREFIX}/", status_code=308), methods=["GET", "HEAD"]),
        Mount(PREFIX, app=analytics_app),
        Route("/{path:path}", proxy, methods=METHODS),
    ],
    lifespan=lifespan,
)
