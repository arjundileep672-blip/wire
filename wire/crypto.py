"""End-to-end encryption helpers built on PyNaCl (libsodium).

We use NaCl's `Box`: X25519 key agreement + XSalsa20-Poly1305 authenticated
encryption. Each message gets a fresh random nonce. Anyone without one of the
two private keys (including the relay) can neither read nor alter messages.
"""

from __future__ import annotations

import hashlib

from nacl.exceptions import CryptoError
from nacl.public import Box, PrivateKey, PublicKey

__all__ = ["CryptoError", "encrypt", "decrypt", "fingerprint", "safety_number"]


def encrypt(my_key: PrivateKey, their_pubkey_hex: str, plaintext: bytes) -> bytes:
    box = Box(my_key, PublicKey(bytes.fromhex(their_pubkey_hex)))
    return bytes(box.encrypt(plaintext))  # nonce + ciphertext + MAC


def decrypt(my_key: PrivateKey, their_pubkey_hex: str, data: bytes) -> bytes:
    """Raises CryptoError if the data was tampered with or the key is wrong."""
    box = Box(my_key, PublicKey(bytes.fromhex(their_pubkey_hex)))
    return box.decrypt(data)


def fingerprint(pubkey_hex: str) -> str:
    """Short, readable fingerprint of one public key, e.g. 'A1B2 C3D4 ...'."""
    digest = hashlib.sha256(bytes.fromhex(pubkey_hex)).hexdigest()[:32].upper()
    return " ".join(digest[i:i + 4] for i in range(0, 32, 4))


def safety_number(pubkey_a_hex: str, pubkey_b_hex: str) -> str:
    """60-digit number both people see identically (keys are sorted first).

    Compare it out of band (phone call, in person). If it matches, nobody in
    the middle swapped your keys.
    """
    keys = sorted([bytes.fromhex(pubkey_a_hex), bytes.fromhex(pubkey_b_hex)])
    digest = hashlib.sha512(b"wire-safety-number-v1" + keys[0] + keys[1]).digest()
    groups = []
    for i in range(12):  # 12 groups of 5 digits = 60 digits
        chunk = int.from_bytes(digest[i * 5:(i + 1) * 5], "big")
        groups.append(f"{chunk % 100000:05d}")
    return " ".join(groups)
