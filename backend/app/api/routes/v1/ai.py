"""The Assistant's providers and keys. A key can be saved or removed, never read back.

The admin names the provider addresses, the models allowed on each and a default. A provider can have the server's key
(none if it needs none), and each user their own key for it unless the admin turns own keys off. Saving a key needs
`confirmed`: the apps send true only after the user ticks the box under the warning."""
import threading
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AfterValidator, BaseModel, Field, SecretStr, StringConstraints
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core import ai_keys, ai_provider
from app.core.auth import current_user
from app.core.db import user_session
from app.domain import ai_choice

router = APIRouter()


def _key(value: SecretStr) -> SecretStr:
    key = value.get_secret_value()
    if not (1 <= len(key) <= 500 and key.isascii() and key.isprintable() and " " not in key):
        raise ValueError("not a key")
    return value


Key = Annotated[SecretStr, AfterValidator(_key)]
ProviderName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Model = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ServerKey(BaseModel):
    has_key: bool
    usable: bool             # false: its key can't be read any more, and must be saved again


class Provider(BaseModel):
    id: UUID
    name: str
    base_url: str
    model: str               # one of `models`, empty when there are none
    models: list[str] = []
    server_key: ServerKey | None = None


class ServerAi(BaseModel):
    provider_id: UUID
    has_key: bool
    usable: bool
    monthly_limit: int       # questions per user


class OwnKey(BaseModel):
    provider_id: UUID
    usable: bool
    saved_at: datetime
    models: list[str] = []   # what the provider listed for this key, used when it has no ticked models


class Choice(BaseModel):
    provider_id: UUID
    model: Model
    own_key: bool = False


class Default(BaseModel):
    provider_id: UUID
    model: Model


class Ai(BaseModel):
    providers: list[Provider]
    server: ServerAi | None          # the default provider's server key, else another provider's
    own_key: OwnKey | None           # the first of `own_keys`
    own_keys: list[OwnKey]
    own_keys_allowed: bool
    default: Default | None
    choice: Choice | None            # what the user's new chats start with
    monthly_limit: int


def _providers(db: Session) -> dict[UUID, Provider]:
    models: dict[UUID, list[str]] = {}
    for provider_id, model in db.execute(text("select provider_id, model from ai_models order by model")):
        models.setdefault(provider_id, []).append(model)
    keys = {}
    stored = dict(db.execute(text("select * from ai_server_key_list()")).all())
    rows = db.execute(text("select id, name, base_url, coalesce(model, '') as model from ai_providers order by name")).mappings().all()
    for r in rows:
        if r["id"] in stored:
            key = stored[r["id"]]
            keys[r["id"]] = ServerKey(has_key=key is not None, usable=key is None
                                      or ai_keys.decrypt(key, ai_keys.SERVER, r["base_url"]) is not None)
    return {r["id"]: Provider(**r, models=models.get(r["id"], []), server_key=keys.get(r["id"])) for r in rows}


def _provider(db: Session, provider_id: UUID) -> Provider:
    provider = _providers(db).get(provider_id)
    if provider is None:
        raise HTTPException(404, "not_found")
    return provider


def _settings(db: Session) -> dict:
    return dict(db.execute(text("select * from ai_settings()")).mappings().one())


def _encrypted(key: SecretStr, owner: UUID | str, base_url: str) -> bytes:
    stored = ai_keys.encrypt(key.get_secret_value(), owner, base_url)
    if stored is None:
        raise HTTPException(409, "ai_unavailable")
    return stored


@router.get("/ai")
def settings(user_id: UUID = Depends(current_user), db: Session = Depends(get_db)) -> Ai:
    providers, server = _providers(db), _settings(db)
    own = []
    for r in db.execute(text("select k.provider_id, k.key_ciphertext, k.confirmed_at, k.models from ai_user_keys k"
                             " join ai_providers p on p.id = k.provider_id order by p.name")):
        url = providers[r.provider_id].base_url
        own.append(OwnKey(provider_id=r.provider_id, saved_at=r.confirmed_at, models=r.models,
                          usable=ai_keys.decrypt(r.key_ciphertext, user_id, url) is not None))
    keyed = sorted((p for p in providers.values() if p.server_key), key=lambda p: p.id != server["provider_id"])
    choice = db.execute(text("select provider_id, model, own_key from ai_user_choice")).mappings().first()
    return Ai(providers=list(providers.values()),
              server=ServerAi(provider_id=keyed[0].id, monthly_limit=server["monthly_limit"],
                              **keyed[0].server_key.model_dump()) if keyed else None,
              own_key=own[0] if own else None, own_keys=own, own_keys_allowed=server["own_keys"],
              default=Default(provider_id=server["provider_id"], model=server["default_model"])
              if server["provider_id"] else None,
              choice=Choice(**choice) if choice else None, monthly_limit=server["monthly_limit"])


class SaveKey(BaseModel):
    provider_id: UUID
    key: Key
    confirmed: bool = False
    keep_others: bool = False    # false: the user's keys for other providers are removed


@router.put("/ai/key", status_code=204)
def save_key(body: SaveKey, user_id: UUID = Depends(current_user), db: Session = Depends(get_db)) -> Response:
    provider = _provider(db, body.provider_id)
    db.execute(text("select set_my_ai_key(:p, :k, :c)"), {
        "p": provider.id, "k": _encrypted(body.key, user_id, provider.base_url), "c": body.confirmed})
    db.execute(text("select set_my_ai_key_models(:p, '{}')"), {"p": provider.id})       # another key lists others
    if not body.keep_others:
        db.execute(text("delete from ai_user_keys where provider_id <> :p"), {"p": provider.id})
    db.commit()
    return Response(status_code=204)


@router.delete("/ai/key", status_code=204)
def remove_key(provider_id: UUID | None = None, db: Session = Depends(get_db)) -> Response:
    """Without a provider, every key of the user's."""
    db.execute(text("delete from ai_user_keys where cast(:p as uuid) is null or provider_id = :p"), {"p": provider_id})
    db.commit()
    return Response(status_code=204)


class Tested(BaseModel):
    ok: bool
    problem: str | None          # a ProviderError code, or ai_no_tools


class OwnTest(BaseModel):
    provider_id: UUID


# Names that are plainly not for chat, left out of a key's own list.
NOT_CHAT = ("embed", "whisper", "tts", "transcri", "moderation", "dall-e", "imagine", "image", "video", "rerank", "guard")


testing: set[UUID] = set()      # one test at a time for a user: each holds a thread while the provider answers
testing_lock = threading.Lock()


@router.post("/ai/key/test")
def test_own_key(body: OwnTest, user_id: UUID = Depends(current_user), db: Session = Depends(get_db)) -> Tested:
    """The same test as the admin's, with the user's saved key on the provider's first allowed model. With no model
    ticked, reads the key's list of models instead and keeps it."""
    provider = _provider(db, body.provider_id)
    stored = db.execute(text("select key_ciphertext from ai_user_keys where provider_id = :p"),
                        {"p": provider.id}).scalar()
    key = stored and ai_keys.decrypt(stored, user_id, provider.base_url)
    if not key or not _settings(db)["own_keys"] or (provider.server_key and not provider.server_key.has_key):
        raise HTTPException(409, "ai_no_key")
    db.commit()
    with testing_lock:
        if user_id in testing:
            raise HTTPException(429, "rate_limited")
        testing.add(user_id)
    listed = []
    try:
        if provider.models:
            problem = ai_provider.check(provider.base_url, provider.model, key)
        else:
            try:
                listed = [m for m in ai_provider.list_models(provider.base_url, key)
                          if not any(word in m.lower() for word in NOT_CHAT)]
                problem = None if listed else "ai_no_list"
            except ai_provider.ProviderError as e:
                problem = e.code
    finally:
        testing.discard(user_id)
    if listed:
        with user_session(user_id) as after:
            after.execute(text("select set_my_ai_key_models(:p, :m)"), {"p": provider.id, "m": listed})
    return Tested(ok=problem is None, problem=problem)


@router.put("/ai/choice", status_code=204)
def save_choice(body: Choice, user_id: UUID = Depends(current_user), db: Session = Depends(get_db)) -> Response:
    if (body.provider_id, body.model, body.own_key) not in {o.id for o in ai_choice.options(db)}:
        raise HTTPException(404, "not_found")
    db.execute(text("insert into ai_user_choice (user_id, provider_id, model, own_key) values (:u, :p, :m, :o)"
                    " on conflict (user_id) do update set provider_id = :p, model = :m, own_key = :o"),
               {"u": user_id, "p": body.provider_id, "m": body.model, "o": body.own_key})
    db.commit()
    return Response(status_code=204)


class Target(BaseModel):
    """A saved provider, or an address about to be added."""
    provider_id: UUID | None = None
    base_url: str | None = Field(None, max_length=200)    # ignored with provider_id
    key: Key | None = None       # left out: the server's saved key for the saved provider


class Models(BaseModel):
    models: list[str]
    problem: str | None          # why there is no list: a ProviderError code


class TestModel(Target):
    model: Model


def _clean(url: str) -> str:
    try:
        return ai_provider.clean_address(url)
    except ValueError:
        raise HTTPException(422, "ai_address_invalid") from None


def _target(db: Session, body: Target) -> tuple[str, str | None]:
    """The address and key to try, for the admin. Ends the transaction: no database connection is held while the
    provider answers."""
    db.execute(text("select require_admin()"))
    key = body.key.get_secret_value() if body.key else None
    if body.provider_id:
        url = _provider(db, body.provider_id).base_url
        stored = dict(db.execute(text("select * from ai_server_key_list()")).all()).get(body.provider_id)
        if key is None and stored is not None:
            key = ai_keys.decrypt(stored, ai_keys.SERVER, url)
    elif body.base_url:
        url = _clean(body.base_url)
    else:
        raise HTTPException(422, "invalid")
    db.commit()
    return url, key


@router.post("/admin/ai/models")
def provider_models(body: Target, db: Session = Depends(get_db)) -> Models:
    url, key = _target(db, body)
    try:
        return Models(models=ai_provider.list_models(url, key), problem=None)
    except ai_provider.ProviderError as e:
        return Models(models=[], problem=e.code)


@router.post("/admin/ai/models/test")
def test_model(body: TestModel, db: Session = Depends(get_db)) -> Tested:
    url, key = _target(db, body)
    problem = ai_provider.check(url, body.model, key)
    return Tested(ok=problem is None, problem=problem)


class NewProvider(BaseModel):
    name: ProviderName
    base_url: Annotated[str, StringConstraints(max_length=200)]      # up to and including /v1, as the provider gives it
    model: Model | None = None
    models: list[Model] | None = Field(None, max_length=100)    # the allowed models, or `model` alone; may be none


@router.post("/admin/ai/providers", status_code=201)
def add_provider(body: NewProvider, db: Session = Depends(get_db)) -> Provider:
    db.execute(text("select require_admin()"))
    if body.models is None and not body.model:
        raise HTTPException(422, "invalid")
    models = body.models or ([body.model] if body.model else [])
    new_id = db.execute(text("select admin_add_ai_provider(:n, :u, :m)"),
                        {"n": body.name, "u": _clean(body.base_url), "m": models[0] if models else None}).scalar()
    db.execute(text("select admin_set_ai_models(:p, :m)"), {"p": new_id, "m": models})
    db.commit()
    return _provider(db, new_id)


class ChangeProvider(BaseModel):
    name: ProviderName | None = None
    model: Model | None = None


@router.patch("/admin/ai/providers/{provider_id}")
def change_provider(provider_id: UUID, body: ChangeProvider, db: Session = Depends(get_db)) -> Provider:
    db.execute(text("select admin_change_ai_provider(:i, :n, :m)"),
               {"i": provider_id, "n": body.name, "m": body.model})
    db.commit()
    return _provider(db, provider_id)


@router.delete("/admin/ai/providers/{provider_id}", status_code=204)
def delete_provider(provider_id: UUID, db: Session = Depends(get_db)) -> Response:
    """Removes every key saved for it, the server's included."""
    db.execute(text("select admin_delete_ai_provider(:i)"), {"i": provider_id})
    db.commit()
    return Response(status_code=204)


class SaveServerKey(BaseModel):
    key: Key | None = None       # left out: the provider needs none (a model on the operator's own network)
    confirmed: bool = False


@router.put("/admin/ai/providers/{provider_id}/key", status_code=204)
def save_server_key(provider_id: UUID, body: SaveServerKey, db: Session = Depends(get_db)) -> Response:
    db.execute(text("select require_admin()"))
    provider = _provider(db, provider_id)
    stored = _encrypted(body.key, ai_keys.SERVER, provider.base_url) if body.key else None
    db.execute(text("select admin_set_ai_key(:p, :k, :c)"), {"p": provider.id, "k": stored, "c": body.confirmed})
    db.commit()
    return Response(status_code=204)


@router.delete("/admin/ai/providers/{provider_id}/key", status_code=204)
def remove_server_key(provider_id: UUID, db: Session = Depends(get_db)) -> Response:
    db.execute(text("select admin_remove_ai_key(:p)"), {"p": provider_id})
    db.commit()
    return Response(status_code=204)


class AllowedModels(BaseModel):
    models: list[Model] = Field(max_length=100)    # none: each own key picks from its own list


@router.put("/admin/ai/providers/{provider_id}/models")
def allow_models(provider_id: UUID, body: AllowedModels, db: Session = Depends(get_db)) -> Provider:
    db.execute(text("select admin_set_ai_models(:p, :m)"), {"p": provider_id, "m": body.models})
    db.commit()
    return _provider(db, provider_id)


@router.put("/admin/ai/default", status_code=204)
def set_default(body: Default, db: Session = Depends(get_db)) -> Response:
    db.execute(text("select admin_set_ai_default(:p, :m)"), {"p": body.provider_id, "m": body.model})
    db.commit()
    return Response(status_code=204)


class SetServer(BaseModel):
    provider_id: UUID
    key: Key | None = None       # left out: the provider needs none (a model on the operator's own network)
    confirmed: bool = False


@router.put("/admin/ai/server", status_code=204)
def set_server(body: SetServer, db: Session = Depends(get_db)) -> Response:
    db.execute(text("select require_admin()"))
    provider = _provider(db, body.provider_id)
    stored = _encrypted(body.key, ai_keys.SERVER, provider.base_url) if body.key else None
    db.execute(text("select admin_set_ai_server(:p, :k, :c)"), {"p": provider.id, "k": stored, "c": body.confirmed})
    db.commit()
    return Response(status_code=204)


@router.delete("/admin/ai/server", status_code=204)
def remove_server(db: Session = Depends(get_db)) -> Response:
    db.execute(text("select admin_remove_ai_server()"))
    db.commit()
    return Response(status_code=204)


class ChangeLimit(BaseModel):
    monthly_limit: int | None = Field(None, ge=0, le=100000)
    own_keys: bool | None = None          # false: saved keys are kept and not used


@router.patch("/admin/ai/server", status_code=204)
def change_limit(body: ChangeLimit, db: Session = Depends(get_db)) -> Response:
    db.execute(text("select require_admin()"))
    if body.monthly_limit is not None:
        db.execute(text("select admin_set_ai_limit(:n)"), {"n": body.monthly_limit})
    if body.own_keys is not None:
        db.execute(text("select admin_set_ai_own_keys(:n)"), {"n": body.own_keys})
    db.commit()
    return Response(status_code=204)


class Test(BaseModel):
    key: Key | None = None       # left out: the server's saved key for this provider
    model: Model | None = None   # left out: the provider's first


@router.post("/admin/ai/providers/{provider_id}/test")
def test_provider(provider_id: UUID, body: Test, db: Session = Depends(get_db)) -> Tested:
    """Whether the model streams and calls tools: not every model behind a compatible address does."""
    db.execute(text("select require_admin()"))
    model = body.model or _provider(db, provider_id).model
    if not model:
        raise HTTPException(409, "ai_models_required")
    url, key = _target(db, Target(provider_id=provider_id, key=body.key))
    problem = ai_provider.check(url, model, key)
    return Tested(ok=problem is None, problem=problem)