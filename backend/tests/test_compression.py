import dataclasses

import pytest


@pytest.fixture
def app_files(tmp_path, monkeypatch):
    from app.api import main
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html>")
    (tmp_path / "assets" / "app.js").write_text("const waterflow = 1\n" * 500)
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, web_dir=tmp_path))


@pytest.mark.parametrize("path", ["/assets/app.js", "/v1/openapi.json"])
def test_a_large_answer_is_compressed_when_asked(client, app_files, path):
    packed = client.get(path, headers={"Accept-Encoding": "gzip"})
    plain = client.get(path, headers={"Accept-Encoding": "identity"})
    assert packed.headers["content-encoding"] == "gzip" and "content-encoding" not in plain.headers
    assert packed.content == plain.content and packed.num_bytes_downloaded < len(plain.content) / 3
    assert packed.headers["cache-control"] == plain.headers["cache-control"]


def test_a_small_answer_is_not(client):
    assert "content-encoding" not in client.get("/v1/health", headers={"Accept-Encoding": "gzip"}).headers


def test_a_file_of_an_earlier_build_is_not_the_start_page(client, app_files):
    assert client.get("/assets/Admin-old.js").status_code == 404
    assert client.get("/books/x").text == "<!doctype html>"
