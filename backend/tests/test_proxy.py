import asyncio

import pytest

from app.api.proxy import Forwarded


def seen(peer: str, *forwarded: str, proto: str = "https") -> tuple[str, str]:
    out = {}

    async def app(scope, receive, send):
        out.update(client=scope["client"][0], scheme=scope["scheme"])

    headers = [(b"x-forwarded-for", f.encode()) for f in forwarded] + [(b"x-forwarded-proto", proto.encode())]
    scope = {"type": "http", "scheme": "http", "client": (peer, 1234), "headers": headers}
    asyncio.run(Forwarded(app)(scope, None, None))
    return out["client"], out["scheme"]


@pytest.fixture(autouse=True)
def not_cloud_run(monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)


def test_a_proxy_on_a_private_address_gives_the_last_entry():
    assert seen("172.18.0.5", "1.2.3.4, 198.51.100.7") == ("198.51.100.7", "https")
    assert seen("127.0.0.1", "1.2.3.4", "198.51.100.7")[0] == "198.51.100.7"
    assert seen("172.18.0.5", "192.168.1.9")[0] == "192.168.1.9"


def test_anyone_else_is_who_they_connect_as():
    assert seen("8.8.8.8", "1.2.3.4") == ("8.8.8.8", "https")


def test_cloud_run_gives_the_last_entry_whatever_it_connects_from(monkeypatch):
    monkeypatch.setenv("K_SERVICE", "waterflow")
    for peer in ("169.254.1.1", "8.8.8.8"):
        assert seen(peer, "1.2.3.4, 198.51.100.7")[0] == "198.51.100.7"
