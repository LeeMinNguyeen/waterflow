"""The Assistant's providers and keys. A key can be saved or removed, never read back.

The admin names the provider addresses. The server's own setting (a provider, with a key unless it needs none) is used
when there is one; otherwise each user saves a key for one of those addresses. Saving either needs `confirmed`: the
apps send true only after the user ticks the box under the warning."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AfterValidator, BaseModel, Field, SecretStr, StringConstraints
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core import ai_keys, ai_provider
from app.core.auth import current_user

router = APIRouter()


def _key(value: SecretStr) -> SecretStr:
    key = value.get_secret_value()
    if not (1 <= len(key) <= 500 and key.isascii() and key.isprintable() and " " not in key):
        raise ValueError("not a key")
    return value


Key = Annotated[SecretStr, AfterValidator(_key)]
ProviderName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Model = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class Provider(BaseModel):
    id: UUID
    name: str
    base_url: str
    model: str


class ServerAi(BaseModel):
    provider_id: UUID
    has_key: bool
    usable: bool             # false: its key can't be read any more, and must be saved again
    monthly_limit: int       # questions per user


class OwnKey(BaseModel):
    provider_id: UUID
    usable: bool


class Ai(BaseModel):
    providers: list[Provider]
    server: ServerAi | None
    own_key: OwnKey | None
    monthly_limit: int


def _providers(db: Session) -> dict[UUID, Provider]:
    rows = db.execute(text("select id, name, base_url, model from ai_providers order by name")).mappings()
    return {r["id"]: Provider(**r) for r in rows}


def _provider(db: Session, provider_id: UUID) -> Provider:
    provider = _providers(db).get(provider_id)
    if provider is None:
        raise HTTPException(404, "not_found")
    return provider


def _server(db: Session) -> dict:
    return dict(db.execute(text("select * from ai_server_settings()")).mappings().one())


def _own(db: Session) -> dict | None:
    row = db.execute(text("select provider_id, key_ciphertext from ai_user_keys")).mappings().first()
    return dict(row) if row else None


def _encrypted(key: SecretStr, owner: UUID | str, base_url: str) -> bytes:
    stored = ai_keys.encrypt(key.get_secret_value(), owner, base_url)
    if stored is None:
        raise HTTPException(409, "ai_unavailable")
    return stored


@router.get("/ai")
def settings(user_id: UUID = Depends(current_user), db: Session = Depends(get_db)) -> Ai:
    providers, server, own = _providers(db), _server(db), _own(db)
    server_ai = own_key = None
    if server["provider_id"]:
        stored = server["key_ciphertext"]
        url = providers[server["provider_id"]].base_url
        server_ai = ServerAi(
            provider_id=server["provider_id"], has_key=stored is not None, monthly_limit=server["monthly_limit"],
            usable=stored is None or ai_keys.decrypt(stored, ai_keys.SERVER, url) is not None)
    if own:
        url = providers[own["provider_id"]].base_url
        own_key = OwnKey(provider_id=own["provider_id"],
                         usable=ai_keys.decrypt(own["key_ciphertext"], user_id, url) is not None)
    return Ai(providers=list(providers.values()), server=server_ai, own_key=own_key,
              monthly_limit=server["monthly_limit"])


class SaveKey(BaseModel):
    provider_id: UUID
    key: Key
    confirmed: bool = False


@router.put("/ai/key", status_code=204)
def save_key(body: SaveKey, user_id: UUID = Depends(current_user), db: Session = Depends(get_db)) -> Response:
    provider = _provider(db, body.provider_id)
    db.execute(text("select set_my_ai_key(:p, :k, :c)"), {
        "p": provider.id, "k": _encrypted(body.key, user_id, provider.base_url), "c": body.confirmed})
    db.commit()
    return Response(status_code=204)


@router.delete("/ai/key", status_code=204)
def remove_key(db: Session = Depends(get_db)) -> Response:
    db.execute(text("delete from ai_user_keys"))
    db.commit()
    return Response(status_code=204)


class NewProvider(BaseModel):
    name: ProviderName
    base_url: Annotated[str, StringConstraints(max_length=200)]      # up to and including /v1, as the provider gives it
    model: Model


@router.post("/admin/ai/providers", status_code=201)
def add_provider(body: NewProvider, db: Session = Depends(get_db)) -> Provider:
    db.execute(text("select require_admin()"))
    try:
        url = ai_provider.clean_address(body.base_url)
    except ValueError:
        raise HTTPException(422, "ai_address_invalid") from None
    new_id = db.execute(text("select admin_add_ai_provider(:n, :u, :m)"),
                        {"n": body.name, "u": url, "m": body.model}).scalar()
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
    monthly_limit: int = Field(ge=0, le=100000)


@router.patch("/admin/ai/server", status_code=204)
def change_limit(body: ChangeLimit, db: Session = Depends(get_db)) -> Response:
    db.execute(text("select admin_set_ai_limit(:n)"), {"n": body.monthly_limit})
    db.commit()
    return Response(status_code=204)


class Test(BaseModel):
    key: Key | None = None       # left out: the server's saved key, if this is the server's provider


class Tested(BaseModel):
    ok: bool
    problem: str | None          # ai_unreachable, ai_address_invalid, ai_key_refused, ai_model_failed, ai_no_stream, ai_no_tools, ai_too_slow


@router.post("/admin/ai/providers/{provider_id}/test")
def test_provider(provider_id: UUID, body: Test, db: Session = Depends(get_db)) -> Tested:
    """Whether the model streams and calls tools: not every model behind a compatible address does."""
    db.execute(text("select require_admin()"))
    provider = _provider(db, provider_id)
    key = body.key.get_secret_value() if body.key else None
    if key is None:
        server = _server(db)
        if server["provider_id"] == provider.id and server["key_ciphertext"] is not None:
            key = ai_keys.decrypt(server["key_ciphertext"], ai_keys.SERVER, provider.base_url)
    db.commit()                  # no database connection is held while the model answers
    problem = ai_provider.check(provider.base_url, provider.model, key)
    return Tested(ok=problem is None, problem=problem)
