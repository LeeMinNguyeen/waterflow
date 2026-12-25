"""Which provider, model and key a question uses."""
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session


@dataclass
class Option:
    provider_id: UUID
    provider: str
    base_url: str
    model: str
    own_key: bool
    key_ciphertext: bytes | None

    @property
    def id(self) -> tuple[UUID, str, bool]:
        return self.provider_id, self.model, self.own_key


def options(db: Session) -> list[Option]:
    """Every usable model with each key the signed-in user may use for it."""
    server = dict(db.execute(text("select * from ai_server_key_list()")).all())
    own = {}
    if db.execute(text("select own_keys from ai_settings()")).scalar():
        own = dict(db.execute(text("select provider_id, key_ciphertext from ai_user_keys")).all())
    # A provider the server uses without a key would ignore an own one, and its questions would escape the limit.
    own = {p: k for p, k in own.items() if p not in server or server[p] is not None}
    rows = db.execute(text("select p.id, p.name, p.base_url, m.model from ai_models m"
                           " join ai_providers p on p.id = m.provider_id order by p.name, m.model")).all()
    usable = [Option(r.id, r.name, r.base_url, r.model, mine, keys[r.id])
              for r in rows for keys, mine in ((server, False), (own, True)) if r.id in keys]
    # With no model ticked, an own key offers what the provider listed for it; the server's key offers nothing.
    listed = db.execute(text("select p.id, p.name, p.base_url, m.model from ai_user_keys k"
                             " join ai_providers p on p.id = k.provider_id cross join unnest(k.models) as m (model)"
                             " where not exists (select 1 from ai_models a where a.provider_id = p.id)")).all()
    usable += [Option(r.id, r.name, r.base_url, r.model, True, own[r.id]) for r in listed if r.id in own]
    return sorted(usable, key=lambda o: (o.provider.lower(), o.model, o.own_key))


def pick(db: Session, usable: list[Option], *wanted: tuple | None) -> tuple[Option | None, bool]:
    """The first of `wanted` (provider, model, own key) that can be used, else the user's own default, the server's,
    or any. True when the first one asked for couldn't be."""
    by_id = {o.id: o for o in usable}
    asked = next((w for w in wanted if w), None)
    choice = db.execute(text("select provider_id, model, own_key from ai_user_choice")).first()
    server = db.execute(text("select provider_id, default_model from ai_settings()")).one()
    for want in (*wanted, choice and tuple(choice), (*server, False), (*server, True)):
        if want and want in by_id:
            return by_id[want], asked is not None and asked != want
    found = next((o for o in usable if not o.own_key), usable[0] if usable else None)
    return found, asked is not None and found is not None
