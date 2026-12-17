"""Encryption for OAuth tokens at rest. Same format as apps/web/src/lib/crypto.ts.

Format (bytes stored in a bytea column): b"v1" || nonce(12) || ciphertext || tag(16), AES-256-GCM.
Key: TOKEN_ENCRYPTION_KEY, base64 of 32 random bytes (`openssl rand -base64 32`).
"""

from __future__ import annotations

import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = b"v1"


def _key(key_b64: str) -> bytes:
    key = base64.b64decode(key_b64)
    if len(key) != 32:
        raise ValueError("TOKEN_ENCRYPTION_KEY must be base64 of exactly 32 bytes")
    return key


def encrypt(plaintext: str, key_b64: str, aad: bytes = b"") -> bytes:
    nonce = os.urandom(12)
    return VERSION + nonce + AESGCM(_key(key_b64)).encrypt(nonce, plaintext.encode(), aad or None)


def decrypt(blob: bytes, key_b64: str, aad: bytes = b"") -> str:
    if blob[:2] != VERSION:
        raise ValueError("unknown token ciphertext version")
    nonce, ct = blob[2:14], blob[14:]
    return AESGCM(_key(key_b64)).decrypt(nonce, ct, aad or None).decode()
