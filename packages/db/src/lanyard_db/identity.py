"""Identity numbers: encrypted in the application, with a keyed hash for exact matching.

Architecture section 16: the raw number is never needed to find a past placement, because the
keyed hash (HMAC-SHA256) of the normalised number is stored next to the ciphertext. Both keys
come from the secret store (`.env` locally) and are separate, so one leaking does not expose
the other.
"""

from __future__ import annotations

import hmac
import os
import re
from dataclasses import dataclass
from hashlib import sha256

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_FORMAT_V1 = b"\x01"
_NONCE_BYTES = 12
_MIN_SECRET_LENGTH = 16
_SEPARATORS = re.compile(r"[\s\-/.]")


class IdentityKeyError(ValueError):
    """An identity key is missing or too short."""


def normalise(number: str) -> str:
    """Upper-case, without spaces or separators, so '9912 3456 7V' and '991234567v' match."""
    return _SEPARATORS.sub("", number).upper()


def _derive(secret: str, purpose: bytes) -> bytes:
    if len(secret) < _MIN_SECRET_LENGTH:
        raise IdentityKeyError(f"identity keys need at least {_MIN_SECRET_LENGTH} characters")
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"lanyard " + purpose)
    return hkdf.derive(secret.encode("utf-8"))


@dataclass(frozen=True)
class IdentityCipher:
    """Encrypts identity numbers (AES-256-GCM) and computes their keyed hashes."""

    encryption_key: bytes
    hash_key: bytes

    @classmethod
    def from_secrets(cls, encryption_secret: str, hash_secret: str) -> IdentityCipher:
        if encryption_secret == hash_secret:
            raise IdentityKeyError("the encryption and hash keys must differ")
        return cls(
            encryption_key=_derive(encryption_secret, b"identity encryption v1"),
            hash_key=_derive(hash_secret, b"identity hash v1"),
        )

    @classmethod
    def from_env(cls) -> IdentityCipher:
        encryption = os.environ.get("IDENTITY_ENCRYPTION_KEY", "")
        hashing = os.environ.get("IDENTITY_HASH_KEY", "")
        if not encryption or not hashing:
            raise IdentityKeyError("IDENTITY_ENCRYPTION_KEY and IDENTITY_HASH_KEY must be set")
        return cls.from_secrets(encryption, hashing)

    def encrypt(self, number: str) -> bytes:
        """Version byte, random nonce, then the ciphertext with its tag."""
        nonce = os.urandom(_NONCE_BYTES)
        sealed = AESGCM(self.encryption_key).encrypt(nonce, normalise(number).encode(), _FORMAT_V1)
        return _FORMAT_V1 + nonce + sealed

    def decrypt(self, blob: bytes) -> str:
        if blob[:1] != _FORMAT_V1:
            raise ValueError("unknown identity ciphertext format")
        nonce, sealed = blob[1 : 1 + _NONCE_BYTES], blob[1 + _NONCE_BYTES :]
        return AESGCM(self.encryption_key).decrypt(nonce, sealed, _FORMAT_V1).decode()

    def keyed_hash(self, number: str) -> bytes:
        """HMAC-SHA256 of the normalised number: equal numbers give equal hashes."""
        return hmac.new(self.hash_key, normalise(number).encode(), sha256).digest()
