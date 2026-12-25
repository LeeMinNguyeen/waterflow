"""AI provider keys at rest. AI_SECRET comes from the launcher and is never in the database, so a backup holds only
ciphertext. Each ciphertext opens only for the owner and the provider address it was saved for."""
import hashlib
import os
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SERVER = "server"


def _cipher() -> AESGCM | None:
    secret = os.environ.get("AI_SECRET")
    return AESGCM(hashlib.sha256(f"waterflow ai keys {secret}".encode()).digest()) if secret else None


def _bound_to(owner: UUID | str, base_url: str) -> bytes:
    return f"{owner}|{base_url}".encode()


def encrypt(key: str, owner: UUID | str, base_url: str) -> bytes | None:
    """None when the server has no secret to encrypt with."""
    cipher = _cipher()
    if cipher is None:
        return None
    nonce = os.urandom(12)
    return nonce + cipher.encrypt(nonce, key.encode(), _bound_to(owner, base_url))


def decrypt(stored: bytes, owner: UUID | str, base_url: str) -> str | None:
    """None when it can't be opened: the secret changed (a restore onto another server), or it isn't this one's."""
    cipher = _cipher()
    if cipher is None:
        return None
    try:
        return cipher.decrypt(stored[:12], stored[12:], _bound_to(owner, base_url)).decode()
    except (InvalidTag, ValueError):
        return None
