"""The Assistant in a book: its switch, each user's chats, questions (answered as server-sent events) and saving a
draft. A chat is its author's alone until shared; row-level security decides what each user sees."""
import json
import queue
import threading
import uuid
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, StringConstraints
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.routes.v1.books import get_book, require_role
from app.core import ai_keys
from app.core.auth import current_user
from app.core.db import user_session
from app.domain import ai_choice, assistant_chat, assistant_save

router = APIRouter(prefix="/books/{book_id}/assistant")

PING_SECONDS = 15
# One answer at a time for a user: each holds a thread and a provider request for minutes.
answering: set[UUID] = set()
answering_lock = threading.Lock()


class ModelOption(BaseModel):
    provider_id: UUID
    provider: str
    model: str
    own_key: bool


class Status(BaseModel):
    on: bool                        # the book's switch
    key: str | None                 # whose key a question would use: "server", "own", or none saved
    questions_used: int             # this month, on the server's key
    monthly_limit: int
    auto_save: bool                 # this user's, in this book
    models: list[ModelOption]       # what this user can ask
    default: ModelOption | None     # what a new chat uses


class Chat(BaseModel):
    id: UUID
    title: str
    shared: bool
    mine: bool
    author: str
    created_at: datetime
    last_message_at: datetime
    provider_id: UUID | None        # the model last used in the chat
    model: str | None
    own_key: bool | None


class Record(BaseModel):
    type: str                       # transaction, account, contact or category
    id: UUID
    gone: bool                      # an auto-saved record since deleted or archived


class Draft(BaseModel):
    id: UUID
    saved_at: datetime | None
    auto: bool                      # saved without asking
    steps: list[dict]               # what each step would save, as shown to the user
    records: list[Record]           # the record each step makes or changes


class Message(BaseModel):
    id: UUID
    role: str
    content: str
    tools: list[dict]               # what was read: {name, arguments}
    error: str | None
    created_at: datetime
    drafts: list[Draft]


class ChatWithMessages(Chat):
    messages: list[Message]


CHAT = ("select c.id, c.title, c.shared, c.user_id = current_app_user() as mine, c.created_at, c.last_message_at,"
        " c.provider_id, c.model, c.own_key,"
        " coalesce(p.display_name, p.name) as author"
        " from ai_chats c left join book_people p on p.book_id = c.book_id and p.user_id = c.user_id"
        " where c.book_id = :b")


LIVE = """
select 'transaction', id from transactions where book_id = :b and id = any (cast(:i as uuid[]))
 union all select 'account', id from accounts where book_id = :b and id = any (cast(:i as uuid[])) and archived_at is null
 union all select 'contact', id from contacts where book_id = :b and id = any (cast(:i as uuid[])) and archived_at is null
"""


def _status(db: Session, book_id: UUID) -> Status:
    row = db.execute(text(
        "select book_ai_on(:b) as on, ai_questions_used() as used, s.monthly_limit,"
        " exists (select 1 from ai_auto_save where book_id = :b) as auto from ai_settings() s"),
        {"b": book_id}).one()
    usable = ai_choice.options(db)
    default, _ = ai_choice.pick(db, usable)
    models = [ModelOption(provider_id=o.provider_id, provider=o.provider, model=o.model, own_key=o.own_key)
              for o in usable]
    return Status(on=row.on, key=("own" if default.own_key else "server") if default else None, questions_used=row.used,
                  monthly_limit=row.monthly_limit, auto_save=row.auto, models=models,
                  default=next((m for m, o in zip(models, usable) if o is default), None))


def _chat(db: Session, book_id: UUID, chat_id: UUID) -> Chat:
    row = db.execute(text(CHAT + " and c.id = :c"), {"b": book_id, "c": chat_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "not_found")
    return Chat(**row)


def _own_chat(db: Session, book_id: UUID, chat_id: UUID) -> Chat:
    chat = _chat(db, book_id, chat_id)
    if not chat.mine:
        raise HTTPException(403, "forbidden")
    return chat


@router.get("")
def status(book_id: UUID, db: Session = Depends(get_db)) -> Status:
    get_book(db, book_id)
    return _status(db, book_id)


class Switch(BaseModel):
    on: bool
    confirmed: bool = False


@router.put("/switch", status_code=204)
def switch(book_id: UUID, body: Switch, db: Session = Depends(get_db)) -> Response:
    get_book(db, book_id)
    db.execute(text("select set_book_ai(:b, :o, :c)"), {"b": book_id, "o": body.on, "c": body.confirmed})
    db.commit()
    return Response(status_code=204)


class AutoSave(BaseModel):
    on: bool


@router.put("/auto-save", status_code=204)
def auto_save(book_id: UUID, body: AutoSave, db: Session = Depends(get_db)) -> Response:
    require_role(get_book(db, book_id), "owner", "editor")
    db.execute(text("insert into ai_auto_save (book_id) values (:b) on conflict do nothing" if body.on else
                    "delete from ai_auto_save where book_id = :b"), {"b": book_id})
    db.commit()
    return Response(status_code=204)


@router.get("/chats")
def chats(book_id: UUID, db: Session = Depends(get_db)) -> list[Chat]:
    get_book(db, book_id)
    rows = db.execute(text(CHAT + " order by c.last_message_at desc, c.id"), {"b": book_id}).mappings()
    return [Chat(**r) for r in rows]


@router.get("/chats/{chat_id}")
def chat(book_id: UUID, chat_id: UUID, db: Session = Depends(get_db)) -> ChatWithMessages:
    one = _chat(db, book_id, chat_id)
    drafts: dict[UUID, list[Draft]] = {}
    found = db.execute(text("select id, message_id, saved_at, auto, steps from ai_drafts where chat_id = :c"
                            " order by seq"), {"c": chat_id}).all()
    records = [assistant_save.records(r.steps) for r in found]
    there = {(kind, i) for kind, i in db.execute(text(LIVE), {
        "b": book_id, "i": [i for r, made in zip(found, records) if r.auto for _, i in made]})}
    for r, made in zip(found, records):
        drafts.setdefault(r.message_id, []).append(
            Draft(id=r.id, saved_at=r.saved_at, auto=r.auto, steps=[s["shows"] for s in r.steps],
                  records=[Record(type=kind, id=i, gone=r.auto and (kind, i) not in there) for kind, i in made]))
    rows = db.execute(text("select id, role, content, tools, error, created_at from ai_messages where chat_id = :c"
                           " order by seq"), {"c": chat_id}).mappings()
    return ChatWithMessages(**one.model_dump(), messages=[
        Message(**{**r, "tools": [{**t, "arguments": assistant_chat.shallow(t["arguments"])} for t in r["tools"]]},
                drafts=drafts.get(r["id"], [])) for r in rows])


class Rename(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


@router.patch("/chats/{chat_id}")
def rename(book_id: UUID, chat_id: UUID, body: Rename, db: Session = Depends(get_db)) -> Chat:
    _own_chat(db, book_id, chat_id)
    db.execute(text("update ai_chats set title = :t where id = :c"), {"t": body.title, "c": chat_id})
    db.commit()
    return _chat(db, book_id, chat_id)


class Share(BaseModel):
    on: bool


@router.put("/chats/{chat_id}/shared", status_code=204)
def share(book_id: UUID, chat_id: UUID, body: Share, db: Session = Depends(get_db)) -> Response:
    _own_chat(db, book_id, chat_id)
    db.execute(text("update ai_chats set shared = :s where id = :c"), {"s": body.on, "c": chat_id})
    db.commit()
    return Response(status_code=204)


@router.delete("/chats/{chat_id}", status_code=204)
def delete(book_id: UUID, chat_id: UUID, db: Session = Depends(get_db)) -> Response:
    _own_chat(db, book_id, chat_id)
    db.execute(text("delete from ai_chats where id = :c"), {"c": chat_id})
    db.commit()
    return Response(status_code=204)


class Ask(BaseModel):
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000,
                                              pattern=r"^[^\x00]*$")]
    provider_id: UUID | None = None          # with model: what to ask, else what the chat last used
    model: str | None = None
    own_key: bool = False


def _turn(db: Session, user_id: UUID, book_id: UUID, chat_id: UUID, asked: tuple | None) \
        -> tuple[assistant_chat.Turn, ai_choice.Option, bool]:
    """The provider and key a question uses, and whether what was asked for or kept on the chat couldn't be."""
    kept = db.execute(text("select provider_id, model, own_key from ai_chats"
                           " where id = :c and user_id = current_app_user()"), {"c": chat_id}).first()
    option, fell_back = ai_choice.pick(db, ai_choice.options(db), asked,
                                       tuple(kept) if kept and kept.model else None)
    if option is None:
        raise HTTPException(409, "ai_no_key")
    key = None
    if option.key_ciphertext is not None:
        key = ai_keys.decrypt(option.key_ciphertext, user_id if option.own_key else ai_keys.SERVER, option.base_url)
        if key is None:
            raise HTTPException(409, "ai_key_unreadable")
    return assistant_chat.Turn(user_id, book_id, chat_id, option.base_url, option.model, key, not option.own_key), option, fell_back


@router.post("/chats/{chat_id}/messages")
def ask(book_id: UUID, chat_id: UUID, body: Ask, user_id: UUID = Depends(current_user)) -> StreamingResponse:
    """Asks in this chat, which the first question makes (the client picks its id). Events, one JSON object each:
    text, tool, draft, then done or error."""
    with answering_lock:
        if user_id in answering:
            raise HTTPException(409, "ai_answering")
        answering.add(user_id)
    try:
        question_id, message_id = uuid.uuid4(), uuid.uuid4()
        typed, first = " ".join(body.content.split())[:100], False
        with user_session(user_id) as db:
            get_book(db, book_id)
            if not db.execute(text("select book_ai_on(:b)"), {"b": book_id}).scalar():
                raise HTTPException(409, "ai_off")
            asked = (body.provider_id, body.model, body.own_key) if body.provider_id and body.model else None
            turn, option, fell_back = _turn(db, user_id, book_id, chat_id, asked)
            existing = db.execute(text("select book_id, user_id = current_app_user() as mine from ai_chats"
                                       " where id = :c"), {"c": chat_id}).first()
            if existing is None:
                # Nothing is inserted when the id is another user's chat, which this user can't see.
                made = db.execute(text("insert into ai_chats (id, book_id, title) values (:c, :b, :t)"
                                       " on conflict (id) do nothing"),
                                  {"c": chat_id, "b": book_id, "t": typed}).rowcount
                if not made:
                    raise HTTPException(404, "not_found")
                first = True
            elif existing.book_id != book_id:
                raise HTTPException(404, "not_found")
            elif not existing.mine:
                raise HTTPException(403, "forbidden")
            if asked or fell_back:       # a chat nobody picked a model for follows the defaults
                db.execute(text("update ai_chats set provider_id = :p, model = :m, own_key = :o where id = :c"),
                           {"p": option.provider_id, "m": option.model, "o": option.own_key, "c": chat_id})
            if not option.own_key:
                db.execute(text("select ai_count_question()"))
            db.execute(text("insert into ai_messages (id, chat_id, role, content) values (:i, :c, 'user', :t)"),
                       {"i": question_id, "c": chat_id, "t": body.content})
    except BaseException:
        answering.discard(user_id)
        raise

    events: queue.Queue = queue.Queue()
    if fell_back:
        events.put({"type": "model", "provider_id": option.provider_id, "model": option.model,
                    "own_key": option.own_key, "fell_back": True})

    # Its own thread, so a client that goes away still leaves the answer in the chat.
    def work():
        try:
            reply = assistant_chat.answer(turn, question_id, message_id, events.put)
        finally:
            answering.discard(user_id)
            events.put(None)
        if first and reply:
            assistant_chat.name_chat(turn, typed, body.content, reply)

    def stream():
        while True:
            try:
                event = events.get(timeout=PING_SECONDS)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            if event is None:
                return
            yield f"data: {json.dumps(event, default=str)}\n\n"

    threading.Thread(target=work, daemon=True).start()
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.post("/chats/{chat_id}/drafts/{draft_id}/save", status_code=204)
def save_draft(book_id: UUID, chat_id: UUID, draft_id: UUID, user_id: UUID = Depends(current_user)) -> Response:
    assistant_save.save(user_id, book_id, chat_id, draft_id)
    return Response(status_code=204)
