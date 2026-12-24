import ipaddress
import os

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

PROBE = "203.0.113.178"


class Forwarded:
    """Takes the client's address from X-Forwarded-For: the last entry, and only from a proxy on a private address.
    On Cloud Run it still takes the first."""

    def __init__(self, app):
        self.app = ProxyHeadersMiddleware(app, trusted_hosts="*")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            sent = ",".join(v.decode("latin1") for k, v in scope["headers"] if k == b"x-forwarded-for")
            if not os.environ.get("K_SERVICE"):
                peer = scope["client"][0] if scope.get("client") else ""
                last = sent.rsplit(",", 1)[-1].strip() if _private(peer) else ""
                headers = [(k, v) for k, v in scope["headers"] if k != b"x-forwarded-for"]
                scope["headers"] = headers + ([(b"x-forwarded-for", last.encode("latin1"))] if last else [])
            elif sent.startswith(PROBE):
                # Sent by hand, to see where Cloud Run puts the caller's address.
                print(f"forwarded probe: {sent[:200]!r}", flush=True)
        await self.app(scope, receive, send)


def _private(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False
