
from __future__ import annotations

import base64
import json
import os

from typing import Any, Dict, Tuple

try:
    import cryptography.exceptions
    import cryptography.hazmat.primitives.asymmetric.x25519
    import cryptography.hazmat.primitives.ciphers.aead
    import cryptography.hazmat.primitives.kdf.hkdf
    import cryptography.hazmat.primitives.serialization

    CRYPTO_AVAILABLE: bool = True

except ImportError:
    CRYPTO_AVAILABLE = False


def _require_crypto() -> None:
    """Ensure the cryptography dependency is available."""
    if not CRYPTO_AVAILABLE:
        raise RuntimeError(
            "The 'cryptography' package is required for mesh encryption."
        )


def generate_x25519_keypair() -> Tuple[bytes, bytes]:
    """Generate an ephemeral X25519 keypair as raw private/public bytes."""
    _require_crypto()

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
    )

    private_key = X25519PrivateKey.generate()

    private_bytes: bytes = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )

    public_bytes: bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )

    return private_bytes, public_bytes


def exchange_x25519(
    private_key_bytes: bytes,
    peer_public_key_bytes: bytes,
) -> bytes:
    """Derive an X25519 shared secret from raw private/public key bytes."""
    _require_crypto()

    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )

    private_key = X25519PrivateKey.from_private_bytes(private_key_bytes)
    peer_public_key = X25519PublicKey.from_public_bytes(peer_public_key_bytes)

    return private_key.exchange(peer_public_key)


def derive_pairing_key(
    shared_secret: bytes,
    pairing_code: str,
) -> bytes:
    # Derives a temporary 16-byte AES-128-GCM pairing key using HKDF-SHA256.
    _require_crypto()

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=pairing_code.encode("utf-8"),
        info=b"ethorax-mesh-pair-v1",
    ).derive(shared_secret)


def encrypt_aes_gcm(
    key: bytes,
    payload_dict: Dict[str, Any],
    associated_data: bytes,
) -> str:
    # Encrypts JSON payload with AES-128-GCM and returns:
    # base64(12-byte nonce + ciphertext + tag).
    _require_crypto()

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce: bytes = os.urandom(12)

    plaintext: bytes = json.dumps(
        payload_dict,
        separators=(",", ":"),
    ).encode("utf-8")

    ciphertext: bytes = AESGCM(key).encrypt(
        nonce,
        plaintext,
        associated_data,
    )

    return base64.b64encode(nonce + ciphertext).decode("ascii")


def decrypt_aes_gcm(
    key: bytes,
    packet_b64: str,
    associated_data: bytes,
) -> Dict[str, Any]:
    # Decodes base64(12-byte nonce + ciphertext + tag)
    # and decrypts JSON payload with AES-128-GCM.
    _require_crypto()

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    raw: bytes = base64.b64decode(packet_b64.encode("ascii"))

    if len(raw) < 28:
        raise ValueError("Encrypted mesh packet is too short.")

    nonce: bytes = raw[:12]
    ciphertext: bytes = raw[12:]

    plaintext: bytes = AESGCM(key).decrypt(
        nonce,
        ciphertext,
        associated_data,
    )

    decoded: Any = json.loads(plaintext.decode("utf-8"))

    if not isinstance(decoded, dict):
        raise ValueError("Decrypted mesh payload must be a JSON object.")

    return decoded
