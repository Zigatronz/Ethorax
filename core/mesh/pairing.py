
from __future__ import annotations

import base64
import secrets
import time
import urllib.error

from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from core.logger import logger

from core.mesh.crypto import (
    CRYPTO_AVAILABLE,
    decrypt_aes_gcm,
    derive_pairing_key,
    encrypt_aes_gcm,
    exchange_x25519,
    generate_x25519_keypair,
)

from core.mesh.network import MESH_PORT_POOL


class MeshPairingMixin:
    # Pairing protocol mixin for Receiver (Machine A) and Initiator (Machine B)
    # X25519 handshakes.

    def open_pairing_window(self) -> Dict[str, Any]:
        # Opens a 60-second pairing window with a cryptographically random 6-digit code.
        code_int: int = secrets.randbelow(1_000_000)
        code_str: str = f"{code_int:06d}"

        with self._lock:  # type: ignore[attr-defined]
            self._pairing_code = code_str  # type: ignore[attr-defined]
            self._pairing_expires_at = time.monotonic() + 60.0  # type: ignore[attr-defined]
            self._pairing_failed_attempts = 0  # type: ignore[attr-defined]
            self._pairing_sessions.clear()  # type: ignore[attr-defined]

        logger.info("Opened 60-second Mesh pairing window with fresh 6-digit code.")

        self.pairing_window_changed.emit(True, code_str, 0)  # type: ignore[attr-defined]

        return {
            "code": code_str,
            "expires_in": 60,
            "failed_attempts": 0,
            "port": self.active_mesh_port,  # type: ignore[attr-defined]
        }

    def close_pairing_window(self) -> None:
        # Destroys active pairing code and ephemeral X25519 sessions.
        with self._lock:  # type: ignore[attr-defined]
            self._pairing_code = None  # type: ignore[attr-defined]
            self._pairing_expires_at = 0.0  # type: ignore[attr-defined]
            self._pairing_sessions.clear()  # type: ignore[attr-defined]

        self.pairing_window_changed.emit(  # type: ignore[attr-defined]
            False,
            "",
            self._pairing_failed_attempts,  # type: ignore[attr-defined]
        )

    def get_pairing_window_status(self) -> Dict[str, Any]:
        with self._lock:  # type: ignore[attr-defined]
            if not self._pairing_code:  # type: ignore[attr-defined]
                return {
                    "open": False,
                    "remaining_seconds": 0,
                    "failed_attempts": self._pairing_failed_attempts,  # type: ignore[attr-defined]
                }

            rem: float = (
                self._pairing_expires_at - time.monotonic()  # type: ignore[attr-defined]
            )

            if rem <= 0:
                self._pairing_code = None  # type: ignore[attr-defined]
                self._pairing_sessions.clear()  # type: ignore[attr-defined]

                return {
                    "open": False,
                    "remaining_seconds": 0,
                    "failed_attempts": self._pairing_failed_attempts,  # type: ignore[attr-defined]
                }

            return {
                "open": True,
                "code": self._pairing_code,  # type: ignore[attr-defined]
                "remaining_seconds": int(rem),
                "failed_attempts": self._pairing_failed_attempts,  # type: ignore[attr-defined]
            }

    def _is_pairing_open_locked(self) -> bool:
        if not self._pairing_code:  # type: ignore[attr-defined]
            return False

        if time.monotonic() > self._pairing_expires_at:  # type: ignore[attr-defined]
            self._pairing_code = None  # type: ignore[attr-defined]
            self._pairing_sessions.clear()  # type: ignore[attr-defined]
            return False

        if self._pairing_failed_attempts >= 3:  # type: ignore[attr-defined]
            self._pairing_code = None  # type: ignore[attr-defined]
            self._pairing_sessions.clear()  # type: ignore[attr-defined]
            return False

        return True

    def handle_pair_init(
        self,
        body: Dict[str, Any],
        client_ip: str,
    ) -> Tuple[int, Dict[str, Any]]:

        if not CRYPTO_AVAILABLE:
            return 503, {"error": "Cryptography backend unavailable."}

        with self._lock:  # type: ignore[attr-defined]
            if not self._is_pairing_open_locked():
                return 403, {"error": "Pairing window is closed or expired."}

            b_pub_b64: str = str(body.get("public_key", "")).strip()
            b_node_id: str = str(body.get("node_id", "")).strip()
            b_hostname: str = str(body.get("hostname", client_ip)).strip()
            b_port: int = int(body.get("port", MESH_PORT_POOL[0]))

            if not b_pub_b64 or not b_node_id:
                return 400, {"error": "Missing public_key or node_id."}

            try:
                b_pub_bytes: bytes = base64.b64decode(
                    b_pub_b64.encode("ascii")
                )

                priv_a_bytes, pub_a_bytes = generate_x25519_keypair()

                shared_secret: bytes = exchange_x25519(
                    priv_a_bytes,
                    b_pub_bytes,
                )

            except Exception as exc:
                logger.warning(
                    f"X25519 pair/init failed from {client_ip}: {exc}"
                )
                return 400, {"error": "Invalid X25519 public key."}

            session_id: str = secrets.token_hex(16)

            self._pairing_sessions[session_id] = {  # type: ignore[attr-defined]
                "shared_secret": shared_secret,
                "peer_node_id": b_node_id,
                "peer_hostname": b_hostname,
                "peer_ip": client_ip,
                "peer_port": b_port,
                "created_at": time.monotonic(),
            }

            a_node_id, a_hostname = self.get_node_identity()  # type: ignore[attr-defined]

            return 200, {
                "session_id": session_id,
                "public_key": base64.b64encode(pub_a_bytes).decode("ascii"),
                "node_id": a_node_id,
                "hostname": a_hostname,
                "port": self.active_mesh_port,  # type: ignore[attr-defined]
            }

    def handle_pair_complete(
        self,
        body: Dict[str, Any],
        client_ip: str,
    ) -> Tuple[int, Dict[str, Any]]:

        if not CRYPTO_AVAILABLE:
            return 503, {"error": "Cryptography backend unavailable."}

        with self._lock:  # type: ignore[attr-defined]
            if not self._is_pairing_open_locked():
                return 403, {"error": "Pairing window is closed or expired."}

            session_id: str = str(body.get("session_id", "")).strip()
            b_node_id: str = str(body.get("node_id", "")).strip()
            packet_b64: str = str(body.get("packet", "")).strip()

            sess: Optional[Dict[str, Any]] = (
                self._pairing_sessions.get(session_id)  # type: ignore[attr-defined]
            )

            if sess is None or sess.get("peer_node_id") != b_node_id:
                return 403, {"error": "Invalid or expired pairing session."}

            pairing_code: str = str(
                self._pairing_code or ""  # type: ignore[attr-defined]
            )

            pairing_key: bytes = derive_pairing_key(
                sess["shared_secret"],
                pairing_code,
            )

            try:
                proof: Dict[str, Any] = decrypt_aes_gcm(
                    key=pairing_key,
                    packet_b64=packet_b64,
                    associated_data=b_node_id.encode("utf-8"),
                )

            except Exception:
                self._pairing_failed_attempts += 1  # type: ignore[attr-defined]

                attempts: int = self._pairing_failed_attempts  # type: ignore[attr-defined]
                locked_out: bool = attempts >= 3

                if locked_out:
                    logger.warning(
                        "Mesh pairing brute-force lockout triggered "
                        "(3 failed attempts). Code destroyed."
                    )

                    self._pairing_code = None  # type: ignore[attr-defined]
                    self._pairing_sessions.clear()  # type: ignore[attr-defined]

                self.pairing_window_changed.emit(  # type: ignore[attr-defined]
                    not locked_out,
                    self._pairing_code or "",  # type: ignore[attr-defined]
                    attempts,
                )

                return 401, {
                    "error": "Invalid 6-digit pairing code.",
                    "locked_out": locked_out,
                    "failed_attempts": attempts,
                }

            if (
                proof.get("node_id") != b_node_id
                or proof.get("session_id") != session_id
            ):
                return 401, {"error": "Pairing proof mismatch."}

            peer_hostname: str = str(
                proof.get(
                    "hostname",
                    sess.get("peer_hostname", "Ethorax-Peer"),
                )
            ).strip()

            perm_key: bytes = secrets.token_bytes(16)
            perm_key_b64: str = base64.b64encode(perm_key).decode("ascii")

            # Save Machine B into paired_peers.json (strictly WITHOUT IP address).
            self._paired_peers[b_node_id] = {  # type: ignore[attr-defined]
                "node_id": b_node_id,
                "display_name": peer_hostname,
                "hostname": peer_hostname,
                "perm_key": perm_key_b64,
                "paired_at": datetime.now().isoformat(),
            }

            self._save_paired_peers()  # type: ignore[attr-defined]

            # Update in-memory dynamic routing cache only.
            self._routing_cache[b_node_id] = (  # type: ignore[attr-defined]
                client_ip,
                int(sess.get("peer_port", MESH_PORT_POOL[0])),
            )

            a_node_id, a_hostname = self.get_node_identity()  # type: ignore[attr-defined]

            response_plain: Dict[str, Any] = {
                "node_id": a_node_id,
                "hostname": a_hostname,
                "perm_key": perm_key_b64,
            }

            encrypted_resp: str = encrypt_aes_gcm(
                key=pairing_key,
                payload_dict=response_plain,
                associated_data=a_node_id.encode("utf-8"),
            )

            # Immediately invalidate pairing window on successful pairing.
            self._pairing_code = None  # type: ignore[attr-defined]
            self._pairing_expires_at = 0.0  # type: ignore[attr-defined]
            self._pairing_sessions.clear()  # type: ignore[attr-defined]

        self.pairing_window_changed.emit(False, "", 0)  # type: ignore[attr-defined]
        self.pairing_completed.emit(b_node_id, peer_hostname)  # type: ignore[attr-defined]
        self.peers_updated.emit()  # type: ignore[attr-defined]

        logger.info(
            f"Successfully paired with Mesh peer '{peer_hostname}' "
            f"({b_node_id[:8]}...)."
        )

        return 200, {
            "node_id": a_node_id,
            "packet": encrypted_resp,
        }

    def initiate_pairing(
        self,
        target_ip: str,
        target_port: int,
        pairing_code: str,
    ) -> Tuple[bool, str, str]:

        if not CRYPTO_AVAILABLE:
            return (
                False,
                "Python 'cryptography' library is required for Mesh pairing.",
                "",
            )

        clean_ip: str = target_ip.strip()
        clean_code: str = pairing_code.strip()

        if not clean_ip or len(clean_code) != 6 or not clean_code.isdigit():
            return (
                False,
                "Please provide a valid target IP/hostname and "
                "6-digit numeric pairing code.",
                "",
            )

        b_node_id, b_hostname = self.get_node_identity()  # type: ignore[attr-defined]

        # Step 2: Ephemeral X25519 Key Exchange (POST /pair/init).
        priv_b_bytes, pub_b_bytes = generate_x25519_keypair()

        init_payload: Dict[str, Any] = {
            "public_key": base64.b64encode(pub_b_bytes).decode("ascii"),
            "node_id": b_node_id,
            "hostname": b_hostname,
            "port": self.active_mesh_port,  # type: ignore[attr-defined]
        }

        try:
            init_resp = self._http_post_json(  # type: ignore[attr-defined]
                f"http://{clean_ip}:{target_port}/pair/init",
                init_payload,
                timeout=5.0,
            )

        except urllib.error.HTTPError as http_err:
            if http_err.code == 403:
                return (
                    False,
                    "Target device pairing window is closed or expired.",
                    "",
                )

            return (
                False,
                f"Pairing init rejected (HTTP {http_err.code}).",
                "",
            )

        except Exception as exc:
            return (
                False,
                f"Could not connect to {clean_ip}:{target_port} ({exc}).",
                "",
            )

        session_id: str = str(init_resp.get("session_id", "")).strip()
        a_pub_b64: str = str(init_resp.get("public_key", "")).strip()
        a_node_id: str = str(init_resp.get("node_id", "")).strip()
        a_port: int = int(init_resp.get("port", target_port))

        if not session_id or not a_pub_b64 or not a_node_id:
            return (
                False,
                "Malformed /pair/init response from target device.",
                "",
            )

        try:
            a_pub_bytes: bytes = base64.b64decode(
                a_pub_b64.encode("ascii")
            )

            shared_secret: bytes = exchange_x25519(
                priv_b_bytes,
                a_pub_bytes,
            )

            pairing_key: bytes = derive_pairing_key(
                shared_secret,
                clean_code,
            )

        except Exception as exc:
            return False, f"Key derivation failed: {exc}", ""

        # Step 3: Authenticated Session Key Exchange (POST /pair/complete).
        proof_plain: Dict[str, Any] = {
            "node_id": b_node_id,
            "hostname": b_hostname,
            "session_id": session_id,
        }

        proof_packet: str = encrypt_aes_gcm(
            key=pairing_key,
            payload_dict=proof_plain,
            associated_data=b_node_id.encode("utf-8"),
        )

        complete_payload: Dict[str, Any] = {
            "session_id": session_id,
            "node_id": b_node_id,
            "packet": proof_packet,
        }

        try:
            complete_resp = self._http_post_json(  # type: ignore[attr-defined]
                f"http://{clean_ip}:{target_port}/pair/complete",
                complete_payload,
                timeout=5.0,
            )

        except urllib.error.HTTPError as http_err:
            if http_err.code == 401:
                return (
                    False,
                    "Incorrect 6-digit pairing code (check target machine).",
                    "",
                )

            if http_err.code == 403:
                return (
                    False,
                    "Pairing window expired or locked out after 3 failed attempts.",
                    "",
                )

            return (
                False,
                f"Pairing completion rejected (HTTP {http_err.code}).",
                "",
            )

        except Exception as exc:
            return False, f"Pairing completion failed: {exc}", ""

        try:
            resp_packet: str = str(complete_resp.get("packet", ""))

            decrypted: Dict[str, Any] = decrypt_aes_gcm(
                key=pairing_key,
                packet_b64=resp_packet,
                associated_data=a_node_id.encode("utf-8"),
            )

            perm_key_b64: str = str(decrypted["perm_key"])
            a_hostname: str = str(decrypted.get("hostname", clean_ip))

            if len(base64.b64decode(perm_key_b64.encode("ascii"))) != 16:
                return False, "Received invalid permanent key length.", ""

        except Exception as exc:
            return (
                False,
                f"Failed to verify permanent session key: {exc}",
                "",
            )

        with self._lock:  # type: ignore[attr-defined]
            self._paired_peers[a_node_id] = {  # type: ignore[attr-defined]
                "node_id": a_node_id,
                "display_name": a_hostname,
                "hostname": a_hostname,
                "perm_key": perm_key_b64,
                "paired_at": datetime.now().isoformat(),
            }

            self._save_paired_peers()  # type: ignore[attr-defined]

            self._routing_cache[a_node_id] = (  # type: ignore[attr-defined]
                clean_ip,
                a_port,
            )

        self.pairing_completed.emit(a_node_id, a_hostname)  # type: ignore[attr-defined]
        self.peers_updated.emit()  # type: ignore[attr-defined]

        logger.info(
            f"Paired successfully with '{a_hostname}' "
            f"({a_node_id[:8]}...)."
        )

        return True, f"Paired with {a_hostname}!", a_node_id
