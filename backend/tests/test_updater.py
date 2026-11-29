"""The updater helper's script from docker-compose.yml, run once with stand-ins for docker, git and su-exec."""
import os
import subprocess
from pathlib import Path

import yaml

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"

STUBS = {
    "su-exec": 'echo "$1 ${2:-}" >> "$LOG/su-exec"; shift; exec "$@"',
    "git": 'echo "git $*" >> "$LOG/calls"',
    "docker": 'echo "docker $*" >> "$LOG/calls"; case "$*" in *" ps "*) printf "waterflow\\nupdater\\n";; esac',
    "chown": ":",
    "sleep": 'kill -TERM "$PPID"',
}


def run_once(tmp_path: Path, *, requested: bool = True) -> tuple[Path, Path]:
    updates, project, bin_, log = (tmp_path / n for n in ("updates", "project", "bin", "log"))
    for d in (updates, project, bin_, log):
        d.mkdir(exist_ok=True)
    for name, body in STUBS.items():
        (bin_ / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_ / name).chmod(0o755)
    if requested:
        (updates / "requested").write_text("1")
    script = yaml.safe_load(COMPOSE.read_text())["services"]["updater"]["command"][2]
    script = script.replace("$$", "$").replace("/updates", str(updates)).replace("/project", str(project))
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "LOG": str(log)}
    subprocess.run(["sh", "-c", script], env=env, cwd=project, timeout=30)
    return updates, log


def test_an_update_runs_and_says_done(tmp_path):
    updates, log = run_once(tmp_path)
    assert (updates / "status").read_text().startswith("done ")
    assert not (updates / "requested").exists()
    assert (updates / "updater_alive").exists()
    assert "docker compose up -d --build --no-deps waterflow" in (log / "calls").read_text()


def test_links_left_in_the_updates_folder_are_replaced_not_followed(tmp_path):
    (tmp_path / "updates").mkdir()
    secret = tmp_path / "compose.yml"
    secret.write_text("services: {}\n")
    (tmp_path / "updates" / "status").symlink_to(secret)
    (tmp_path / "updates" / "updater_alive").symlink_to(secret)
    updates, _ = run_once(tmp_path)
    assert secret.read_text() == "services: {}\n"
    for name in ("status", "updater_alive"):
        assert not (updates / name).is_symlink()
    assert (updates / "status").read_text().startswith("done ")


def test_a_folder_or_a_link_to_one_in_place_of_the_status_gets_nothing(tmp_path):
    (tmp_path / "updates").mkdir()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "updates" / "status").symlink_to(tmp_path / "elsewhere")
    (tmp_path / "updates" / "updater_alive").mkdir()
    updates, _ = run_once(tmp_path)
    assert not list((tmp_path / "elsewhere").iterdir())
    assert not list((updates / "updater_alive").iterdir())
    assert {p.name for p in updates.iterdir()} == {"status", "updater_alive"}


def test_files_left_half_written_are_cleared_at_start(tmp_path):
    (tmp_path / "updates").mkdir()
    (tmp_path / "updates" / "status.AbC123").write_text("")
    (tmp_path / "updates" / "updater_alive.XyZ789").write_text("")
    updates, _ = run_once(tmp_path, requested=False)
    assert {p.name for p in updates.iterdir()} == {"updater_alive"}


def test_it_writes_into_the_updates_folder_only_as_an_unprivileged_user(tmp_path):
    updates, log = run_once(tmp_path)
    users = {line.split()[0] for line in (log / "su-exec").read_text().splitlines() if line.split()[1:2] != ["git"]}
    assert users == {"10001:10003"}
    assert oct((updates / "status").stat().st_mode & 0o777) == "0o640"
    assert {p.name for p in updates.iterdir()} == {"status", "updater_alive"}
