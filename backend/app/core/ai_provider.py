"""The OpenAI-compatible provider: which addresses may be called, and the streaming chat request.

A model on the operator's own network is allowed, plain HTTP too. Link-local and cloud metadata addresses never are,
and plain HTTP never to a public address. Redirects aren't followed and proxies aren't used, so the address checked is
the one that gets the key."""
import http.client
import ipaddress
import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

CONNECT_TIMEOUT = 15
MAX_ANSWER = 4 * 2**20
MAX_CONTINUES = 10
METADATA = {ipaddress.ip_address(a) for a in (
    "100.100.100.200", "168.63.129.16", "192.0.0.192", "fd00:ec2::254", "fd20:ce::254")}


class ProviderError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _Response(http.client.HTTPResponse):
    continues = 0

    # http.client skips any number of 100 Continue replies, using a whole core while they keep coming.
    def _read_status(self):
        status = super()._read_status()
        if status[1] == http.client.CONTINUE:
            self.continues += 1
            if self.continues > MAX_CONTINUES:
                raise ProviderError("ai_model_failed")
        return status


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


def _lines(response: http.client.HTTPResponse) -> Iterator[bytes]:
    buffer, size = bytearray(), 0
    while not response.isclosed():
        data = response.read1(65536)
        if not data:
            break
        size += len(data)
        if size > MAX_ANSWER:
            raise ProviderError("ai_model_failed")
        buffer += data
        if b"\n" in data:
            *lines, buffer = buffer.split(b"\n")
            yield from lines
    yield buffer


def _cut(sock: socket.socket, expired: threading.Event) -> None:
    expired.set()
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)     # SSLSocket.shutdown would leave later reads unencrypted
    except OSError:
        pass


def _problem(status: int, body: bytes) -> str:
    if status in (401, 403):
        return "ai_key_refused"
    if status == 404:
        return "ai_model_missing"
    if status == 402 or (status == 429 and b"insufficient_quota" in body):      # OpenAI's 429 for an empty balance
        return "ai_no_credit"
    return "ai_busy" if status == 429 else "ai_model_failed"


@contextmanager
def _connection(base_url: str, key: str | None, seconds: float):
    """Yields a function that sends one request under the address and returns the response. The whole exchange is cut
    after `seconds`; every failure is a ProviderError."""
    parts = urlsplit(base_url)
    encrypted = parts.scheme == "https"
    kind = http.client.HTTPSConnection if encrypted else http.client.HTTPConnection
    expired, timer = threading.Event(), None
    headers = {"Content-Type": "application/json", "User-Agent": "Waterflow"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    conn, connected = None, False
    try:
        conn = kind(parts.hostname, parts.port, timeout=min(CONNECT_TIMEOUT, seconds))
        conn.response_class = _Response
        started = time.monotonic()
        conn.connect()
        connected = True
        sock = conn.sock              # getresponse() drops conn.sock for a response that closes the connection
        if not _allowed(sock.getpeername()[0], encrypted):
            raise ProviderError("ai_address_invalid")

        # A socket timeout restarts with every byte, so only shutting the socket ends an answer that keeps coming.
        sock.settimeout(seconds)
        timer = threading.Timer(seconds - (time.monotonic() - started), _cut, (sock, expired))
        timer.daemon = True
        timer.start()

        def send(method: str, path: str, body: str | None = None, accept: str = "application/json"):
            conn.request(method, f"{parts.path}{path}", body, headers | {"Accept": accept})
            return conn.getresponse()

        yield send
    except (ProviderError, OSError, http.client.HTTPException, ValueError, RecursionError) as error:
        # A shut socket reads as an ended or broken answer, whatever the deadline interrupted.
        if expired.is_set() or (connected and isinstance(error, TimeoutError)):
            raise ProviderError("ai_too_slow") from None
        if isinstance(error, ProviderError):
            raise
        if isinstance(error, (OSError, http.client.HTTPException)):
            raise ProviderError("ai_unreachable") from None
        raise ProviderError("ai_model_failed") from None
    finally:
        if timer:
            timer.cancel()
        if conn:
            conn.close()


def stream_chat(base_url: str, key: str | None, payload: dict, seconds: float = 300) -> Iterator[dict]:
    """The chunks of one streamed chat completion, within `seconds`: a local model can take minutes to load before
    its first byte. ProviderError with a code for the user."""
    with _connection(base_url, key, seconds) as send:
        response = send("POST", "/chat/completions", json.dumps(payload | {"stream": True}), "text/event-stream")
        if response.status != 200:
            body = b""
            while response.status == 429 and len(body) < 65536 and not response.isclosed():
                data = response.read1(65536)
                if not data:
                    break
                body += data
            raise ProviderError(_problem(response.status, body))
        if "text/event-stream" not in response.headers.get("Content-Type", ""):
            raise ProviderError("ai_no_stream")
        for line in _lines(response):
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return
            chunk = json.loads(data)
            if not isinstance(chunk, dict) or chunk.get("error"):
                raise ProviderError("ai_model_failed")
            yield chunk
        raise ProviderError("ai_model_failed")          # ended without [DONE]: the answer may be cut short


def list_models(base_url: str, key: str | None, seconds: float = 20) -> list[str]:
    """The names the provider offers. ProviderError, ai_no_list when it has no list to read."""
    with _connection(base_url, key, seconds) as send:
        response = send("GET", "/models")
        if response.status != 200:
            raise ProviderError("ai_no_list" if response.status == 404 else _problem(response.status, b""))
        body = bytearray()
        while data := response.read1(65536):
            body += data
            if len(body) > MAX_ANSWER:
                raise ProviderError("ai_no_list")
        try:
            names = [m["id"] for m in json.loads(body.decode())["data"]]
        except (ValueError, KeyError, TypeError, RecursionError):
            raise ProviderError("ai_no_list") from None
        names = sorted({n for n in names if isinstance(n, str) and 0 < len(n) <= 200 and n.isprintable()})[:2000]
        if not names:
            raise ProviderError("ai_no_list")
    return names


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
        for chunk in stream_chat(base_url, key, payload):
            for choice in chunk.get("choices") or []:
                for call in (choice.get("delta") or {}).get("tool_calls") or []:
                    called = called or (call.get("function") or {}).get("name") == "ping"
    except ProviderError as e:
        return e.code
    except (AttributeError, TypeError):
        return "ai_model_failed"
    return None if called else "ai_no_tools"
