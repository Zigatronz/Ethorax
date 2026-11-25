from __future__ import annotations
import base64
import json
import os
from typing import Any, Dict

try:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    CRYPTO_AVAILABLE: bool = True
except ImportError:
    InvalidTag = Exception  # type: ignore[misc, assignment]
    hashes = None  # type: ignore[assignment]
    serialization = None  # type: ignore[assignment]
    X25519PrivateKey = None  # type: ignore[misc, assignment]
    X25519PublicKey = None  # type: ignore[misc, assignment]
    AESGCM = None  # type: ignore[misc, assignment]
    HKDF = None  # type: ignore[misc, assignment]
    CRYPTO_AVAILABLE = False


def derive_pairing_key(shared_secret: bytes, pairing_code: str) -> bytes:
    # Derives a temporary 16-byte AES-128-GCM pairing key using HKDF-SHA256
    return HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=pairing_code.encode("utf-8"),
        info=b"ethorax-mesh-pair-v1",
    ).derive(shared_secret)


def encrypt_aes_gcm(key: bytes, payload_dict: Dict[str, Any], associated_data: bytes) -> str:
    # Encrypts JSON payload with AES-128-GCM and returns base64(12-byte nonce + ciphertext + tag)
    nonce: bytes = os.urandom(12)
    plaintext: bytes = json.dumps(payload_dict, separators=(",", ":")).encode("utf-8")
    ciphertext: bytes = AESGCM(key).encrypt(nonce, plaintext, associated_data)
    return base64.b64encode(nonce + ciphertext).decode("ascii")


def decrypt_aes_gcm(key: bytes, packet_b64: str, associated_data: bytes) -> Dict[str, Any]:
    # Decodes base64(12-byte nonce + ciphertext + tag) and decrypts JSON payload with AES-128-GCM
    raw: bytes = base64.b64decode(packet_b64.encode("ascii"))
    if len(raw) < 28:
        raise ValueError("Encrypted mesh packet is too short.")
    nonce: bytes = raw[:12]
    ciphertext: bytes = raw[12:]
    plaintext: bytes = AESGCM(key).decrypt(nonce, ciphertext, associated_data)
    return dict(json.loads(plaintext.decode("utf-8")))
