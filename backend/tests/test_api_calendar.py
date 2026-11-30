"""A member's calendar link: the book's upcoming days as an iCalendar feed, read without a session
(GET /v1/calendar/{token}.ics, and /v1/books/{id}/calendar-feed to manage the link)."""
import hashlib
import logging
import re
import secrets
import uuid
from datetime import date, timedelta

import pytest

from api_helpers import auth, new_book_with_accounts, signed_up
from sqlalchemy import text


def db_today(database) -> date:
    with database.connect() as c:
        return c.execute(text("select (now() at time zone 'UTC')::date")).scalar()


def item(client, u, bid, account, amount, starts_on, mode="remind", **more):
    r = client.post(f"/v1/books/{bid}/recurring", headers=auth(u), json={
        "id": str(uuid.uuid4()), "type": "expense", "account_id": account, "amount": amount, "mode": mode,
        "every": 1, "unit": "month", "starts_on": starts_on.isoformat(), **more})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def make_link(client, u, bid):
    r = client.post(f"/v1/books/{bid}/calendar-feed", headers=auth(u), json={})
    assert r.status_code == 201, r.text
    return r.json()


def unfold(body: str) -> list[str]:
    return body.replace("\r\n ", "").split("\r\n")


def events(body: str) -> list[dict]:
    out, cur = [], None
    for line in unfold(body):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT":
            out.append(cur)
            cur = None
        elif cur is not None and ":" in line and not line.startswith(("BEGIN:VALARM", "END:VALARM")):
            key, value = line.split(":", 1)
            cur.setdefault(key, value)
    return out


def member(client, owner, bid, role="viewer"):
    name = f"m_{uuid.uuid4().hex[:8]}"
    m = signed_up(client, name)
    assert client.post(f"/v1/books/{bid}/members", headers=auth(owner), json={"username": name, "role": role}).status_code == 201
    assert client.post(f"/v1/me/book-invites/{bid}/accept", headers=auth(m)).status_code == 204
    return m


def test_a_calendar_link(client, database):
    """R-CAL-1: a member makes their own link, shown once and stored only as its SHA-256; the feed lists the book's
    upcoming days, the same as Upcoming, by name only unless amounts are turned on, with UIDs that stay the same;
    replacing the link stops the old one, turning it off stops it; the book's other members and strangers can't see
    or change it."""
    today = db_today(database)
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    power = item(client, u, bid, accts["Bank"], 812_345, today + timedelta(days=2), payee="EVN")
    rent = item(client, u, bid, accts["Bank"], 5_000_000, today - timedelta(days=60), payee="Rent")

    assert client.get(f"/v1/books/{bid}/calendar-feed", headers=auth(u)).json() is None
    link = make_link(client, u, bid)
    token = link["token"]
    assert link["path"] == f"/v1/calendar/{token}.ics" and len(token) >= 43 and link["show_amounts"] is False
    with database.connect() as c:
        stored = c.execute(text("select token_sha256 from calendar_feeds where book_id = :b"), {"b": bid}).scalar()
    assert bytes(stored) == hashlib.sha256(token.encode()).digest()
    shown = client.get(f"/v1/books/{bid}/calendar-feed", headers=auth(u)).json()
    assert "token" not in shown and "path" not in shown and shown["last_read_at"] is None

    r = client.get(link["path"])
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/calendar") and r.headers["cache-control"] == "no-store"
    body = r.text
    assert body.startswith("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n") and body.endswith("END:VCALENDAR\r\n")
    got = events(body)
    upcoming = [x for x in client.get(f"/v1/books/{bid}/upcoming?days=365", headers=auth(u)).json()
                if x["due_on"] >= (today - timedelta(days=31)).isoformat()]
    assert sorted((e["DTSTART;VALUE=DATE"], e["SUMMARY"]) for e in got) == sorted(
        (x["due_on"].replace("-", ""), x["name"]) for x in upcoming)
    assert {e["SUMMARY"] for e in got} == {"EVN", "Rent"} and "VND" not in body
    first = next(e for e in got if e["SUMMARY"] == "EVN")
    assert first["DTSTART;VALUE=DATE"] == (today + timedelta(days=2)).strftime("%Y%m%d")
    assert first["DTEND;VALUE=DATE"] == (today + timedelta(days=3)).strftime("%Y%m%d")
    assert power in first["UID"] and "TRIGGER:-PT15H" in body
    assert any(rent in e["UID"] for e in got)
    assert client.get(f"/v1/books/{bid}/calendar-feed", headers=auth(u)).json()["last_read_at"] is not None
    assert sorted(e["UID"] for e in events(client.get(link["path"]).text)) == sorted(e["UID"] for e in got)

    r = client.patch(f"/v1/books/{bid}/calendar-feed", headers=auth(u), json={"show_amounts": True})
    assert r.status_code == 200 and r.json()["show_amounts"] is True
    item(client, u, bid, accts["Bank"], 9_000_000, today + timedelta(days=5), payee="Salary", type="income")
    shown = {e["SUMMARY"] for e in events(client.get(link["path"]).text)}
    assert {"EVN · 812\\,345 VND", "Salary · +9\\,000\\,000 VND"} <= shown

    viewer = member(client, u, bid)
    assert client.get(f"/v1/books/{bid}/calendar-feed", headers=auth(viewer)).json() is None
    theirs = make_link(client, viewer, bid)
    assert theirs["show_amounts"] is False and client.get(theirs["path"]).status_code == 200
    assert client.delete(f"/v1/books/{bid}/calendar-feed", headers=auth(viewer)).status_code == 204
    assert client.get(theirs["path"]).status_code == 404 and client.get(link["path"]).status_code == 200

    stranger = signed_up(client)
    for method in ("get", "post", "patch", "delete"):
        kw = {"json": {"show_amounts": False}} if method in ("post", "patch") else {}
        assert getattr(client, method)(f"/v1/books/{bid}/calendar-feed", headers=auth(stranger), **kw).status_code == 404

    again = make_link(client, u, bid)
    assert again["token"] != token and again["show_amounts"] is True
    gone = client.get(link["path"])
    assert gone.status_code == 404 and gone.json() == {"detail": "not_found"}
    assert client.get(again["path"]).status_code == 200
    assert client.delete(f"/v1/books/{bid}/calendar-feed", headers=auth(u)).status_code == 204
    assert client.get(again["path"]).status_code == 404
    assert client.get(f"/v1/books/{bid}/calendar-feed", headers=auth(u)).json() is None
    assert client.patch(f"/v1/books/{bid}/calendar-feed", headers=auth(u), json={"show_amounts": False}).status_code == 404
    for bad in ("/v1/calendar/nothing.ics", f"/v1/calendar/{token}", "/v1/calendar/" + "a" * 43 + ".ics"):
        r = client.get(bad)
        assert r.status_code == 404 and r.json() == {"detail": "not_found"}


def test_a_calendar_link_stops_with_its_member(client, database):
    """R-CAL-2: the link works only while its user is a member with an open, enabled account, and not again once the
    account is enabled or reopened, even a link made while it was being disabled or closed; it shows only its own
    book."""
    today = db_today(database)
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    other, other_accts = new_book_with_accounts(client, u)
    item(client, u, bid, accts["Bank"], 1, today + timedelta(days=1), payee="Here")
    item(client, u, other, other_accts["Bank"], 1, today + timedelta(days=1), payee="Elsewhere")
    mine = make_link(client, u, bid)
    assert {e["SUMMARY"] for e in events(client.get(mine["path"]).text)} == {"Here"}

    left = member(client, u, bid)
    link = make_link(client, left, bid)
    assert client.get(link["path"]).status_code == 200
    assert client.delete(f"/v1/books/{bid}/members/{left}", headers=auth(u)).status_code == 204
    assert client.get(link["path"]).status_code == 404
    with database.connect() as c:
        assert c.execute(text("select count(*) from calendar_feeds where user_id = :u"), {"u": left}).scalar() == 0

    for column in ("disabled_at", "deletion_requested_at"):
        m = member(client, u, bid)
        link = make_link(client, m, bid)
        assert client.get(link["path"]).status_code == 200
        with database.begin() as c:
            c.execute(text(f"update users set {column} = now() where id = :u"), {"u": m})
        assert client.get(link["path"]).status_code == 404
        late = secrets.token_urlsafe(32)
        with database.begin() as c:
            c.execute(text("insert into calendar_feeds (book_id, user_id, token_sha256) values (:b, :u, sha256(convert_to(:t, 'utf8')))"),
                      {"b": bid, "u": m, "t": late})
        assert client.get(f"/v1/calendar/{late}.ics").status_code == 404
        with database.begin() as c:
            c.execute(text(f"update users set {column} = null where id = :u"), {"u": m})
        assert client.get(link["path"]).status_code == 404 and client.get(f"/v1/calendar/{late}.ics").status_code == 404


def test_a_calendar_feed_escapes_and_folds(client, database):
    """R-CAL-3: names keep their commas, semicolons, backslashes and new lines escaped, other line breaks and control
    characters are left out, lines are folded at 75 octets without splitting a character, and the calendar is named
    after the book."""
    today = db_today(database)
    u = signed_up(client)
    bid, accts = new_book_with_accounts(client, u)
    name = "Điện, nước; gas\\Internet\u2028 " + "tiếng Việt " * 8
    item(client, u, bid, accts["Bank"], 1, today + timedelta(days=1), payee=name, note="line one\nline two")
    body = client.get(make_link(client, u, bid)["path"]).content
    assert b"\n" not in body.replace(b"\r\n", b"")
    for line in body.split(b"\r\n"):
        assert len(line) <= 75
        line.decode("utf-8")
    text_body = body.decode()
    summary = events(text_body)[0]["SUMMARY"]
    assert summary == name.strip().replace("\u2028", "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;")
    assert "line one" not in text_body
    assert "X-WR-CALNAME:B\r\n" in text_body


def test_the_calendar_route_is_rate_limited_and_left_out_of_the_access_log(client, database, monkeypatch, caplog):
    """R-CAL-4: the feed is rate limited per address, and the access log writes its path without the token."""
    import app.api.main  # noqa: F401  (adds the access log's filter)
    from app.api.routes.v1 import calendar
    monkeypatch.setattr(calendar, "per_ip", calendar.RateLimit(3, 60))
    u = signed_up(client)
    bid, _ = new_book_with_accounts(client, u)
    path = make_link(client, u, bid)["path"]
    assert [client.get(path).status_code for _ in range(4)] == [200, 200, 200, 429]
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        logging.getLogger("uvicorn.access").info('%s - "%s %s HTTP/%s" %d', "1.2.3.4:5", "GET", path + "?x=1", "1.1", 200)
    token = path.removeprefix("/v1/calendar/").removesuffix(".ics")
    assert '"GET /v1/calendar/… HTTP/1.1" 200' in caplog.text and token not in caplog.text


def test_calendar_feeds_in_the_database(client, database):
    """R-CAL-5: the API's login can't read a link's hash or another member's row, and reads a feed only through
    calendar_feed_reader()."""
    u = signed_up(client)
    bid, _ = new_book_with_accounts(client, u)
    viewer = member(client, u, bid)
    make_link(client, u, bid)
    make_link(client, viewer, bid)
    from app.core.db import user_session
    with user_session(u) as s:
        rows = s.execute(text("select user_id from calendar_feeds where book_id = :b"), {"b": bid}).scalars().all()
        assert rows == [u]
    with pytest.raises(Exception, match="permission denied"):
        with user_session(u) as s:
            s.execute(text("select token_sha256 from calendar_feeds"))
    with database.connect() as c:
        definer, config = c.execute(text("select prosecdef, proconfig from pg_proc where proname = 'calendar_feed_reader'")).one()
    assert definer and any(re.match(r"search_path=pg_catalog, public, pg_temp", x) for x in config)
