import base64

import pytest
from cryptography.exceptions import InvalidTag

from media import crypto

KEY = base64.b64encode(bytes(range(32))).decode()
# Produced by apps/web/src/lib/crypto.ts with the same key; proves both sides share one format.
WEB_VECTOR = "djEAAQIDBAUGBwgJCgsvZ7p3qsi2dOYk+VRMn/4reTUkfKjsnWgZ7zQ="


def test_round_trip() -> None:
    blob = crypto.encrypt("ya29.token", KEY, aad=b"social_account:1")
    assert blob.startswith(b"v1")
    assert crypto.decrypt(blob, KEY, aad=b"social_account:1") == "ya29.token"


def test_wrong_aad_fails() -> None:
    blob = crypto.encrypt("secret", KEY, aad=b"a")
    with pytest.raises(InvalidTag):
        crypto.decrypt(blob, KEY, aad=b"b")


def test_decrypts_web_vector() -> None:
    assert crypto.decrypt(base64.b64decode(WEB_VECTOR), KEY, aad=b"test") == "hello-token"
