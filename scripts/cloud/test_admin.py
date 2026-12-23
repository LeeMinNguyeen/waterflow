"""test_admin.py URL STATE: create the test admin and a book on a fresh database, then save a session token."""
import json
import os
import re
import secrets
import sys
import urllib.request
import uuid
from pathlib import Path

url, state = sys.argv[1], Path(sys.argv[2])


def api(path, body=None, token=None):
    headers = {"content-type": "application/json", **({"authorization": f"Bearer {token}"} if token else {})}
    request = urllib.request.Request(url + path, None if body is None else json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def save(name, value):
    with os.fdopen(os.open(state / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(value)


if api("/v1/instance")["setup_needed"]:
    password = secrets.token_urlsafe(18)
    save("admin.password", password)
    code = re.findall(r"\b[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}\b", (state / "app.log").read_text())[-1]
    api("/v1/setup", {"setup_code": code, "username": "admin", "password": password, "timezone": "Asia/Ho_Chi_Minh"})

token = api("/v1/auth/sign-in", {"username": "admin", "password": (state / "admin.password").read_text()})["token"]
save("admin.token", token)
if not api("/v1/books", token=token):
    api("/v1/books", {"id": str(uuid.uuid4()), "name": "Cá nhân", "base_currency": "VND",
                      "timezone": "Asia/Ho_Chi_Minh"}, token)
