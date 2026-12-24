import ipaddress
import os

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


class Forwarded:
    """Takes the client's address from the last X-Forwarded-For entry, and only from a proxy on a private address or
    on Cloud Run, whose front end adds it."""

    def __init__(self, app):
        self.app = ProxyHeadersMiddleware(app, trusted_hosts="*")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            sent = ",".join(v.decode("latin1") for k, v in scope["headers"] if k == b"x-forwarded-for")
            peer = scope["client"][0] if scope.get("client") else ""
            last = sent.rsplit(",", 1)[-1].strip() if os.environ.get("K_SERVICE") or _private(peer) else ""
            headers = [(k, v) for k, v in scope["headers"] if k != b"x-forwarded-for"]
            scope["headers"] = headers + ([(b"x-forwarded-for", last.encode("latin1"))] if last else [])
        await self.app(scope, receive, send)


def _private(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False
