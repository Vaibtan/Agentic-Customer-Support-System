from __future__ import annotations

from src.core.crypto import decrypt_text, encrypt_text
from src.core.redaction import redact_pii


def test_redact_pii_masks_email_phone_and_ssn() -> None:
    raw = "Email me at a@b.com or call 212-555-1212. SSN 123-45-6789."
    redacted = redact_pii(raw)
    assert "[REDACTED_EMAIL]" in redacted
    assert "[REDACTED_PHONE]" in redacted
    assert "[REDACTED_SSN]" in redacted


def test_encrypt_decrypt_roundtrip() -> None:
    plaintext = "hello support"
    ciphertext, key_id = encrypt_text(plaintext)
    assert ciphertext != plaintext
    restored = decrypt_text(ciphertext, key_id=key_id)
    assert restored == plaintext
