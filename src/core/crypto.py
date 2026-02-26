from __future__ import annotations

import base64
import hashlib
import os
from os import urandom

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes


TOKEN_PREFIX = "v2:"


def _derive_key(key_id: str) -> bytes:
    master_b64 = os.getenv("ENCRYPTION_MASTER_KEY_B64", "").strip()
    if master_b64:
        master_key = base64.urlsafe_b64decode(master_b64.encode("ascii"))
    else:
        master = os.getenv("LOCAL_KEK", "local-dev-kek-change-me")
        master_key = hashlib.sha256(master.encode("utf-8")).digest()
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=f"acs:{key_id}".encode("utf-8"),
    )
    return hkdf.derive(master_key)


def get_active_key_id() -> str:
    return os.getenv("ENCRYPTION_KEY_ID", "local-key-v1")


def encrypt_text(plaintext: str, *, key_id: str | None = None) -> tuple[str, str]:
    actual_key_id = key_id or get_active_key_id()
    key = _derive_key(actual_key_id)
    data = plaintext.encode("utf-8")
    nonce = urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, data, actual_key_id.encode("utf-8"))
    token_body = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
    token = f"{TOKEN_PREFIX}{token_body}"
    return token, actual_key_id


def decrypt_text(ciphertext: str, *, key_id: str) -> str:
    key = _derive_key(key_id)
    if ciphertext.startswith(TOKEN_PREFIX):
        body = ciphertext[len(TOKEN_PREFIX) :]
        blob = base64.urlsafe_b64decode(body.encode("ascii"))
        nonce = blob[:12]
        encrypted = blob[12:]
        plain = AESGCM(key).decrypt(nonce, encrypted, key_id.encode("utf-8"))
        return plain.decode("utf-8")

    # Backward compatibility for legacy local-dev XOR payloads.
    data = base64.urlsafe_b64decode(ciphertext.encode("ascii"))
    plain = bytes(byte ^ key[index % len(key)] for index, byte in enumerate(data))
    return plain.decode("utf-8")
