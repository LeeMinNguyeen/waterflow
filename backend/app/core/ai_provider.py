"""The OpenAI-compatible provider: which addresses may be called, and the streaming chat request.

A model on the operator's own network is allowed, plain HTTP too. Link-local and cloud metadata addresses never are,
and plain HTTP never to a public address. Redirects aren't followed and proxies aren't used, so the address checked is
the one that gets the key."""
import http.client
import ipaddress
import json
import time
from collections.abc import Iterator
from urllib.parse import urlsplit

TIMEOUT = 30                 # seconds without a byte
MAX_ANSWER = 4 * 2**20
METADATA = {ipaddress.ip_address(a) for a in ("100.100.100.200", "fd00:ec2::254")}


class ProviderError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _allowed(address: str, encrypted: bool) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip in METADATA:
        return False
    return encrypted or not ip.is_global


def clean_address(url: str) -> str:
    """The address as stored, without a trailing slash. ValueError for one that may not be called; a host name is
    checked again, by the address it resolves to, on each call."""
    url = url.strip().rstrip("/")
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc or "?" in url or "#" in url
            or any(c.isspace() or not c.isprintable() for c in url) or not url.isascii()):
        raise ValueError("not a provider address")
    _ = parts.port           # raises for one that isn't a port
    try:
        ipaddress.ip_address(parts.hostname.split("%", 1)[0])
    except ValueError:
        return url
    if not _allowed(parts.hostname, parts.scheme == "https"):
        raise ValueError("this address may not be called")
    return url


def stream_chat(base_url: str, key: str | None, payload: dict, seconds: int = 300) -> Iterator[dict]:
    """The chunks of one streamed chat completion. ProviderError with a code for the user."""
    parts = urlsplit(base_url)
    encrypted = parts.scheme == "https"
    kind = http.client.HTTPSConnection if encrypted else http.client.HTTPConnection
    deadline = time.monotonic() + seconds
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream", "User-Agent": "Waterflow"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    conn = None
    try:
        conn = kind(parts.hostname, parts.port, timeout=TIMEOUT)
        conn.connect()
        if not _allowed(conn.sock.getpeername()[0], encrypted):
            raise ProviderError("ai_address_invalid")
        conn.request("POST", f"{parts.path}/chat/completions", json.dumps(payload | {"stream": True}), headers)
        response = conn.getresponse()
        if response.status in (401, 403):
            raise ProviderError("ai_key_refused")
        if response.status != 200:
            raise ProviderError("ai_model_failed")
        if "text/event-stream" not in response.headers.get("Content-Type", ""):
            raise ProviderError("ai_no_stream")
        left = MAX_ANSWER
        while line := response.readline(left):
            left -= len(line)
            if left <= 0 or time.monotonic() > deadline:
                raise ProviderError("ai_model_failed")
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return
            chunk = json.loads(data)
            if not isinstance(chunk, dict) or "error" in chunk:
                raise ProviderError("ai_model_failed")
            yield chunk
        raise ProviderError("ai_model_failed")          # ended without [DONE]: the answer may be cut short
    except (OSError, http.client.HTTPException):
        raise ProviderError("ai_unreachable") from None
    except ValueError:
        raise ProviderError("ai_model_failed") from None
    finally:
        if conn:
            conn.close()


def check(base_url: str, model: str, key: str | None) -> str | None:
    """None when the model streams and calls a tool, else the problem's code."""
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Call the ping tool."}],
        "tools": [{"type": "function", "function": {
            "name": "ping", "description": "Answers pong.", "parameters": {"type": "object", "properties": {}}}}],
    }
    called = False
    try:
        for chunk in stream_chat(base_url, key, payload, seconds=60):
            for choice in chunk.get("choices") or []:
                for call in (choice.get("delta") or {}).get("tool_calls") or []:
                    called = called or (call.get("function") or {}).get("name") == "ping"
    except ProviderError as e:
        return e.code
    except (AttributeError, TypeError):
        return "ai_model_failed"
    return None if called else "ai_no_tools"
