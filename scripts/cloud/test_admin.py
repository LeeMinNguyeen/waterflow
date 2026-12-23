"""test_admin.py URL STATE SEED PSQL [NAME=VALUE...]: fill a fresh database (with the seed script, when SEED names
one, run with the extra environment given; else a test admin and a book), then save the admin's session token."""
import json
import os
import re
import runpy
import secrets
import subprocess
import sys
import urllib.request
import uuid
from pathlib import Path

url, state, seed, psql = sys.argv[1], Path(sys.argv[2]), sys.argv[3], sys.argv[4]


def api(path, body=None, token=None):
    headers = {"content-type": "application/json", **({"authorization": f"Bearer {token}"} if token else {})}
    request = urllib.request.Request(url + path, None if body is None else json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def save(name, value):
    with os.fdopen(os.open(state / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(value)


if api("/v1/instance")["setup_needed"]:
    code = re.findall(r"\b[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}\b", (state / "app.log").read_text())[-1]
    if seed:
        save("admin.password", runpy.run_path(seed)["PASSWORD"])
        env = {**os.environ, **dict(pair.split("=", 1) for pair in sys.argv[5:])}
        with os.fdopen(os.open(state / "seed.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as log:
            done = subprocess.run([sys.executable, "-I", seed, "--server", url, "--setup-code", code, "--psql", psql],
                                  env=env, stdout=log, stderr=subprocess.STDOUT)
        if done.returncode:
            sys.exit(f"the seed script failed, see {state / 'seed.log'}; app.sh reset before trying again")
        save("seeded", "")
    else:
        password = secrets.token_urlsafe(18)
        save("admin.password", password)
        api("/v1/setup", {"setup_code": code, "username": "admin", "password": password, "timezone": "Asia/Ho_Chi_Minh"})
elif seed and not (state / "seeded").exists():
    print("this database has no seeded test data: app.sh reset, then start, to get it")

token = api("/v1/auth/sign-in", {"username": "admin", "password": (state / "admin.password").read_text()})["token"]
save("admin.token", token)
if not api("/v1/books", token=token):
    api("/v1/books", {"id": str(uuid.uuid4()), "name": "Cá nhân", "base_currency": "VND",
                      "timezone": "Asia/Ho_Chi_Minh"}, token)
