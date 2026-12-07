import uuid

import pytest
from cryptography.exceptions import InvalidTag

from reachloop.security.crypto import (
    FieldCipher,
    LocalKeyWrapper,
    hash_api_key,
    keyed_hash,
    new_api_key,
    new_data_key,
)


def test_data_keys_wrap_per_workspace():
    wrapper = LocalKeyWrapper(b"k" * 32)
    workspace, other = uuid.uuid4(), uuid.uuid4()
    key = new_data_key()
    wrapped = wrapper.wrap(key, workspace)
    assert wrapper.unwrap(wrapped, workspace) == key
    with pytest.raises(InvalidTag):
        wrapper.unwrap(wrapped, other)  # bound to its workspace


def test_field_cipher_round_trips_and_binds_context():
    cipher = FieldCipher(new_data_key())
    blob = cipher.encrypt_text("+919876543210", "contact.phone")
    assert b"9876543210" not in blob
    assert cipher.decrypt_text(blob, "contact.phone") == "+919876543210"
    with pytest.raises(InvalidTag):
        cipher.decrypt_text(blob, "contact.name")
    with pytest.raises(InvalidTag):
        FieldCipher(new_data_key()).decrypt_text(blob, "contact.phone")  # another workspace's key
    assert cipher.encrypt_text("same", "c") != cipher.encrypt_text("same", "c")  # fresh nonce each time


def test_keyed_hash_is_stable_and_keyed():
    assert keyed_hash("+919876543210", b"a" * 32) == keyed_hash("+919876543210", b"a" * 32)
    assert keyed_hash("+919876543210", b"a" * 32) != keyed_hash("+919876543210", b"b" * 32)


def test_api_keys():
    full, prefix, digest = new_api_key()
    assert full.startswith(f"rl_{prefix}_")
    assert hash_api_key(full) == digest
    assert new_api_key()[0] != full
