from __future__ import annotations
import base64
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import Qt, QObject, QThread, Signal
from core.logger import logger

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
    CRYPTO_AVAILABLE = False


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Mesh persistent storage folder (stores paired peer metadata & keys without IPs)
MESH_DIR: Path = BASE_DIR / "userdata" / "mesh"
MESH_DIR.mkdir(parents=True, exist_ok=True)

# Paired peers manifest (strictly stores node_id, display_name, hostname, perm_key; NEVER IP addresses)
PAIRED_PEERS_PATH: Path = MESH_DIR / "paired_peers.json"

# Primary and fallback port pool for Peer-to-Peer Mesh HTTP server
MESH_PORT_POOL: List[int] = [11435, 11436, 11437, 11438]

# Allowed private LAN and CGNAT/Tailscale CIDR networks
ALLOWED_DISCOVERY_NETWORKS: List[ipaddress.IPv4Network] = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
]


def is_private_lan_or_tailscale_ip(ip_str: str) -> bool:
    # Restricts discovery strictly to RFC1918 private LAN and CGNAT/Tailscale address ranges
    try:
        addr = ipaddress.ip_address(ip_str.strip())
        if not isinstance(addr, ipaddress.IPv4Address):
            return False
        if addr.is_loopback or addr.is_multicast or addr.is_unspecified or addr.is_link_local:
            return False
        return any(addr in net for net in ALLOWED_DISCOVERY_NETWORKS)
    except ValueError:
        return False


def get_local_lan_ips() -> List[str]:
    # Collects local non-loopback IPv4 addresses bound to active interfaces
    found: Set[str] = set()
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("10.255.255.255", 1))
            primary_ip: str = sock.getsockname()[0]
            if is_private_lan_or_tailscale_ip(primary_ip):
                found.add(primary_ip)
        finally:
            sock.close()
    except Exception:
        logger.debug("UDP route probe for local LAN IP skipped.")

    try:
        hostname: str = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip_val: str = str(info[4][0])
            if is_private_lan_or_tailscale_ip(ip_val):
                found.add(ip_val)
    except Exception:
        logger.debug("Hostname IPv4 resolution fallback skipped.")

    return sorted(found)


def harvest_lan_candidate_ips(max_subnet_hosts: int = 254) -> List[str]:
    # Discovers active LAN peer IPs via unprivileged icmplib + getmac (no raw sockets or arp regex)
    from core.lan_scanner import scan_active_lan_peers

    peers: List[Dict[str, Any]] = scan_active_lan_peers(max_subnet_hosts=max_subnet_hosts)
    return [str(p["ip"]) for p in peers if p.get("ip")]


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


class _MeshHTTPServer(ThreadingHTTPServer):
    allow_reuse_address: bool = True
    daemon_threads: bool = True

    def __init__(self, server_address: Tuple[str, int], handler_cls: type, manager: MeshManager) -> None:
        self.mesh_manager: MeshManager = manager
        super().__init__(server_address, handler_cls)


class _MeshRequestHandler(BaseHTTPRequestHandler):
    # Suppress verbose default HTTP stderr logging in favor of Ethorax logger
    def log_message(self, format: str, *args: Any) -> None:
        logger.debug(f"[MeshHTTP] {self.client_address[0]} - {format % args}")

    def _send_json(self, status_code: int, body: Dict[str, Any]) -> None:
        raw: bytes = json.dumps(body).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> Optional[Dict[str, Any]]:
        try:
            length: int = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2_000_000:
                return None
            raw: bytes = self.rfile.read(length)
            return dict(json.loads(raw.decode("utf-8")))
        except Exception:
            return None

    def do_GET(self) -> None:
        manager: MeshManager = self.server.mesh_manager
        if self.path == "/ping" or self.path.startswith("/ping?"):
            client_ip: str = str(self.client_address[0])
            response: Dict[str, Any] = manager.handle_ping(client_ip)
            self._send_json(200, response)
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        manager: MeshManager = self.server.mesh_manager
        body: Optional[Dict[str, Any]] = self._read_json_body()
        if body is None:
            self._send_json(400, {"error": "Invalid JSON payload"})
            return

        client_ip: str = str(self.client_address[0])

        if self.path == "/pair/init":
            status, resp = manager.handle_pair_init(body, client_ip)
            self._send_json(status, resp)
            return

        if self.path == "/pair/complete":
            status, resp = manager.handle_pair_complete(body, client_ip)
            self._send_json(status, resp)
            return

        if self.path == "/rpc":
            status, resp = manager.handle_rpc(body, client_ip)
            self._send_json(status, resp)
            return

        self._send_json(404, {"error": "Unknown endpoint"})


class MeshScanWorker(QThread):
    # Emits list of discovered peer dictionaries when LAN scan completes
    scan_completed: Signal = Signal(list)

    def __init__(self, manager: MeshManager, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.manager: MeshManager = manager

    def run(self) -> None:
        results: List[Dict[str, Any]] = self.manager.discover_lan_peers()
        self.scan_completed.emit(results)


class MeshPairWorker(QThread):
    # Emits (success, message, peer_node_id)
    pairing_finished: Signal = Signal(bool, str, str)

    def __init__(
        self,
        manager: MeshManager,
        target_ip: str,
        target_port: int,
        pairing_code: str,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.manager: MeshManager = manager
        self.target_ip: str = target_ip
        self.target_port: int = target_port
        self.pairing_code: str = pairing_code

    def run(self) -> None:
        ok, msg, node_id = self.manager.initiate_pairing(
            target_ip=self.target_ip,
            target_port=self.target_port,
            pairing_code=self.pairing_code,
        )
        self.pairing_finished.emit(ok, msg, node_id)


class MeshRpcWorker(QThread):
    # Emits (success, response_dict, error_message)
    rpc_completed: Signal = Signal(bool, dict, str)

    def __init__(
        self,
        manager: MeshManager,
        target_peer: str,
        action: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: float = 15.0,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.manager: MeshManager = manager
        self.target_peer: str = target_peer
        self.action: str = action
        self.payload: Dict[str, Any] = payload or {}
        self.timeout: float = timeout

    def run(self) -> None:
        ok, resp, err = self.manager.send_rpc(
            target_peer=self.target_peer,
            action=self.action,
            payload=self.payload,
            timeout=self.timeout,
        )
        self.rpc_completed.emit(ok, resp, err)


class MeshManager(QObject):
    # Thread-safe Qt signals marshaling background HTTP/discovery events to main Qt UI thread
    peers_updated: Signal = Signal()
    discovery_finished: Signal = Signal(list)
    incoming_notification: Signal = Signal(str, str, str)
    pairing_completed: Signal = Signal(str, str)
    pairing_window_changed: Signal = Signal(bool, str, int)
    main_thread_call_requested: Signal = Signal(object, object)
    remote_sessions_changed: Signal = Signal()

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._lock: threading.RLock = threading.RLock()
        self._server: Optional[_MeshHTTPServer] = None
        self._server_thread: Optional[threading.Thread] = None
        self.active_mesh_port: int = MESH_PORT_POOL[0]
        self._is_running: bool = False
        self._cached_node_id: str = ""
        self._cached_node_name: str = ""

        # In-memory dynamic routing cache: node_id -> (current_ip, active_port). NEVER persisted to disk.
        self._routing_cache: Dict[str, Tuple[str, int]] = {}
        self._discovered_nodes: List[Dict[str, Any]] = []
        self._paired_peers: Dict[str, Dict[str, Any]] = {}

        # Ephemeral pairing window state
        self._pairing_code: Optional[str] = None
        self._pairing_expires_at: float = 0.0
        self._pairing_failed_attempts: int = 0
        self._pairing_sessions: Dict[str, Dict[str, Any]] = {}

        # Load persisted paired peers (without IPs)
        self._load_paired_peers()

        # Connect main-thread marshaling slot explicitly via QueuedConnection
        self.main_thread_call_requested.connect(
            self._execute_on_main_thread,
            Qt.ConnectionType.QueuedConnection,
        )

    def _execute_on_main_thread(self, fn: Callable[[], Any], holder: Dict[str, Any]) -> None:
        # Runs a callable safely on the Qt main UI thread and unblocks waiting HTTP worker
        try:
            holder["result"] = fn()
        except Exception as exc:
            holder["error"] = str(exc)
        finally:
            ev: threading.Event = holder["event"]
            ev.set()

    def _run_on_main_thread(self, fn: Callable[[], Any], timeout: float = 20.0) -> Tuple[bool, Any]:
        # Marshals execution from background HTTP thread to Qt main thread synchronously
        if threading.current_thread() is threading.main_thread():
            try:
                return True, fn()
            except Exception as exc:
                return False, str(exc)

        ev: threading.Event = threading.Event()
        holder: Dict[str, Any] = {"event": ev, "result": None, "error": None}
        self.main_thread_call_requested.emit(fn, holder)
        completed: bool = ev.wait(timeout=timeout)
        if not completed:
            return False, "Main thread execution timed out."
        if holder["error"] is not None:
            return False, holder["error"]
        return True, holder["result"]

    def invalidate_identity_cache(self) -> None:
        # Clears cached node identity so settings changes take effect immediately
        with self._lock:
            self._cached_node_id = ""
            self._cached_node_name = ""

    def ensure_identity(self, force_reload: bool = False) -> Tuple[str, str]:
        # Guarantees persistent UUID4 mesh_node_id and default hostname with lock-free fast path
        if not force_reload and self._cached_node_id and self._cached_node_name:
            return self._cached_node_id, self._cached_node_name

        from core.settings import load_settings, save_settings

        settings: Dict[str, Any] = load_settings()
        changed: bool = False

        node_id: str = str(settings.get("mesh_node_id", "")).strip()
        if not node_id:
            node_id = str(uuid.uuid4())
            settings["mesh_node_id"] = node_id
            changed = True

        node_name: str = str(settings.get("mesh_node_name", "")).strip()
        if not node_name:
            try:
                node_name = socket.gethostname().strip() or "Ethorax-Node"
            except Exception:
                node_name = "Ethorax-Node"
            settings["mesh_node_name"] = node_name
            changed = True

        if changed:
            save_settings(settings)

        with self._lock:
            self._cached_node_id = node_id
            self._cached_node_name = node_name

        return node_id, node_name

    def get_node_identity(self) -> Tuple[str, str]:
        # Returns (mesh_node_id, mesh_node_name) from fast in-memory cache
        return self.ensure_identity()

    def _load_paired_peers(self) -> None:
        # Loads paired peers from userdata/mesh/paired_peers.json (strictly without IP addresses)
        with self._lock:
            self._paired_peers.clear()
            if not PAIRED_PEERS_PATH.is_file():
                return
            try:
                with open(PAIRED_PEERS_PATH, "r", encoding="utf-8") as file_handle:
                    data: Dict[str, Any] = json.load(file_handle)
                peers_map: Dict[str, Any] = data.get("peers", {})
                for nid, info in peers_map.items():
                    # Strip any legacy IP/port fields defensively to enforce zero static IP persistence
                    clean_info: Dict[str, Any] = {
                        "node_id": str(info.get("node_id", nid)),
                        "display_name": str(info.get("display_name", info.get("hostname", nid[:8]))),
                        "hostname": str(info.get("hostname", info.get("display_name", nid[:8]))),
                        "perm_key": str(info.get("perm_key", "")),
                        "paired_at": str(info.get("paired_at", "")),
                    }
                    if clean_info["perm_key"]:
                        self._paired_peers[clean_info["node_id"]] = clean_info
            except Exception as exc:
                logger.error(f"Failed to load paired peers from {PAIRED_PEERS_PATH}: {exc}")

    def _save_paired_peers(self) -> None:
        # Persists paired peers to userdata/mesh/paired_peers.json (4-space indent, NO IP addresses)
        with self._lock:
            MESH_DIR.mkdir(parents=True, exist_ok=True)
            serializable: Dict[str, Dict[str, str]] = {}
            for nid, info in self._paired_peers.items():
                serializable[nid] = {
                    "node_id": str(info["node_id"]),
                    "display_name": str(info["display_name"]),
                    "hostname": str(info["hostname"]),
                    "perm_key": str(info["perm_key"]),
                    "paired_at": str(info.get("paired_at", datetime.now().isoformat())),
                }
            payload: Dict[str, Any] = {"peers": serializable}
            try:
                with open(PAIRED_PEERS_PATH, "w", encoding="utf-8") as file_handle:
                    json.dump(payload, file_handle, indent=4)
            except Exception as exc:
                logger.error(f"Failed to save paired peers to {PAIRED_PEERS_PATH}: {exc}")

    def start(self) -> bool:
        # Starts zero-overhead ThreadingHTTPServer with automatic port hunting [11435..11438]
        from core.settings import load_settings

        settings: Dict[str, Any] = load_settings()
        self.ensure_identity()

        if not bool(settings.get("mesh_enabled", True)):
            logger.info("Peer-to-Peer Mesh is disabled in settings.")
            return False

        if not CRYPTO_AVAILABLE:
            from core.dependencies import notify_missing_dependency
            notify_missing_dependency("cryptography", feature_name="Peer-to-Peer Mesh AES-128-GCM encryption")
            logger.warning(
                "Python package 'cryptography' is not installed; Peer-to-Peer Mesh server cannot start. "
                "Install it via: pip install cryptography"
            )
            return False

        with self._lock:
            if self._is_running:
                return True

            bound_server: Optional[_MeshHTTPServer] = None
            for candidate_port in MESH_PORT_POOL:
                try:
                    bound_server = _MeshHTTPServer(("0.0.0.0", candidate_port), _MeshRequestHandler, self)
                    self.active_mesh_port = candidate_port
                    break
                except OSError as os_err:
                    logger.debug(f"Mesh port {candidate_port} busy ({os_err}); probing fallback port...")
                    continue

            if bound_server is None:
                logger.error(f"Failed to bind Peer-to-Peer Mesh server on any port in {MESH_PORT_POOL}.")
                return False

            self._server = bound_server
            self._is_running = True
            self._server_thread = threading.Thread(
                target=self._server.serve_forever,
                kwargs={"poll_interval": 0.4},
                name="EthoraxMeshServer",
                daemon=True,
            )
            self._server_thread.start()
            node_id, node_name = self.get_node_identity()
            logger.info(
                f"Ethorax Peer-to-Peer Mesh server listening on 0.0.0.0:{self.active_mesh_port} "
                f"(node='{node_name}', id='{node_id[:8]}...')"
            )

        # Run async background LAN discovery if enabled
        if bool(settings.get("mesh_discovery_enabled", True)):
            self.start_background_discovery()

        return True

    def stop(self) -> None:
        # Cleanly shuts down the background HTTP server thread without holding _lock during blocking shutdown
        with self._lock:
            self._is_running = False
            server_ref: Optional[_MeshHTTPServer] = self._server
            self._server = None
            self._server_thread = None

        if server_ref is not None:
            try:
                server_ref.shutdown()
                server_ref.server_close()
            except Exception as exc:
                logger.debug(f"Mesh server stop notice: {exc}")
        logger.info("Ethorax Peer-to-Peer Mesh server stopped.")

    def is_running(self) -> bool:
        return self._is_running

    def start_background_discovery(self) -> None:
        # Triggers non-blocking LAN discovery in a daemon thread
        def _worker() -> None:
            found: List[Dict[str, Any]] = self.discover_lan_peers()
            self.discovery_finished.emit(found)
            self.peers_updated.emit()

        threading.Thread(target=_worker, name="EthoraxMeshDiscovery", daemon=True).start()

    def _probe_single_endpoint(self, ip: str, port: int, self_node_id: str) -> Optional[Dict[str, Any]]:
        # Probes a single IP:port via unauthenticated GET /ping with strict 0.35s timeout
        url: str = f"http://{ip}:{port}/ping"
        try:
            req: urllib.request.Request = urllib.request.Request(
                url,
                headers={"User-Agent": "Ethorax-Mesh/1.0"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=0.35) as resp:
                data: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))
                if data.get("app") != "Ethorax":
                    return None
                remote_id: str = str(data.get("node_id", "")).strip()
                if not remote_id or remote_id == self_node_id:
                    return None
                remote_port: int = int(data.get("port", port))
                remote_host: str = str(data.get("hostname", ip))
                return {
                    "node_id": remote_id,
                    "hostname": remote_host,
                    "ip": ip,
                    "port": remote_port,
                    "paired": remote_id in self._paired_peers,
                }
        except Exception:
            return None

    def discover_lan_peers(self) -> List[Dict[str, Any]]:
        # Discovers Ethorax instances on private LAN & Tailscale networks using icmplib + getmac ARP-like scan
        from core.lan_scanner import scan_active_lan_peers

        scan_start: float = time.time()
        self_node_id, _ = self.get_node_identity()

        cached_ips: List[str] = []
        with self._lock:
            for cached_ip, _cached_port in self._routing_cache.values():
                if is_private_lan_or_tailscale_ip(cached_ip) and cached_ip not in cached_ips:
                    cached_ips.append(cached_ip)

        logger.info("[Mesh] Starting LAN peer discovery via icmplib (privileged=False) + getmac...")
        active_lan_peers: List[Dict[str, Any]] = scan_active_lan_peers(
            extra_candidate_ips=cached_ips,
            max_subnet_hosts=254,
            icmp_timeout=0.75,
            icmp_count=1,
        )

        mac_by_ip: Dict[str, str] = {}
        candidate_ips: List[str] = []
        for entry in active_lan_peers:
            ip_val: str = str(entry.get("ip", "")).strip()
            if ip_val:
                candidate_ips.append(ip_val)
                mac_by_ip[ip_val] = str(entry.get("mac", "")).strip()

        # Also ensure previously cached peer IPs (e.g., Tailscale peers) are probed even if ICMP is filtered
        for cached_ip in cached_ips:
            if cached_ip not in candidate_ips:
                candidate_ips.insert(0, cached_ip)

        if not candidate_ips:
            logger.info("[Mesh] No active LAN peers discovered to probe for Ethorax Mesh.")
            return []

        logger.debug(
            f"[Mesh] Probing {len(candidate_ips)} active LAN peer(s) across Mesh ports {MESH_PORT_POOL}..."
        )
        discovered_by_id: Dict[str, Dict[str, Any]] = {}
        tasks: List[Tuple[str, int]] = []
        for ip in candidate_ips:
            for port in MESH_PORT_POOL:
                tasks.append((ip, port))

        max_workers: int = min(64, max(8, len(tasks)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(self._probe_single_endpoint, ip, port, self_node_id) for ip, port in tasks]
            for fut in as_completed(futures):
                result: Optional[Dict[str, Any]] = fut.result()
                if result is not None:
                    nid: str = result["node_id"]
                    peer_ip: str = str(result["ip"])
                    result["mac"] = mac_by_ip.get(peer_ip, "")
                    discovered_by_id[nid] = result
                    logger.info(
                        f"[Mesh] Discovered Ethorax peer '{result['hostname']}' at {peer_ip}:{result['port']} "
                        f"(MAC={result['mac'] or 'N/A'}, node_id={nid[:8]}..., paired={result['paired']})"
                    )
                    with self._lock:
                        self._routing_cache[nid] = (peer_ip, int(result["port"]))

        discovered_list: List[Dict[str, Any]] = sorted(
            discovered_by_id.values(),
            key=lambda item: str(item.get("hostname", "")).lower(),
        )
        with self._lock:
            self._discovered_nodes = discovered_list

        elapsed_ms: float = (time.time() - scan_start) * 1000.0
        logger.info(
            f"[Mesh] LAN Mesh discovery finished in {elapsed_ms:.0f}ms: found {len(discovered_list)} Ethorax peer(s)."
        )
        return discovered_list

    def get_discovered_nodes(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._discovered_nodes]

    def get_paired_peers(self) -> List[Dict[str, Any]]:
        # Returns list of paired peers enriched with live in-memory routing status (Online/Offline)
        with self._lock:
            items: List[Dict[str, Any]] = []
            for nid, info in self._paired_peers.items():
                route: Optional[Tuple[str, int]] = self._routing_cache.get(nid)
                items.append({
                    "node_id": nid,
                    "display_name": info["display_name"],
                    "hostname": info["hostname"],
                    "paired_at": info.get("paired_at", ""),
                    "online": route is not None,
                    "ip": route[0] if route else "",
                    "port": route[1] if route else 0,
                })
        items.sort(key=lambda p: (0 if p["online"] else 1, p["display_name"].lower()))
        logger.debug(f"[Mesh] get_paired_peers returned {len(items)} peer(s) ({sum(1 for p in items if p['online'])} online)")
        return items

    def resolve_peer_id(self, peer_query: str) -> Optional[str]:
        # Resolves a peer by exact node_id, display_name, or hostname (case-insensitive)
        q: str = peer_query.strip().lower()
        if not q:
            return None
        with self._lock:
            if peer_query in self._paired_peers:
                return peer_query
            for nid, info in self._paired_peers.items():
                if (
                    nid.lower() == q
                    or nid.lower().startswith(q)
                    or info["display_name"].lower() == q
                    or info["hostname"].lower() == q
                ):
                    return nid
            for nid, info in self._paired_peers.items():
                if q in info["display_name"].lower() or q in info["hostname"].lower():
                    return nid
        return None

    def rename_peer(self, node_id: str, new_display_name: str) -> bool:
        clean_name: str = new_display_name.strip()
        if not clean_name:
            return False
        with self._lock:
            if node_id not in self._paired_peers:
                return False
            self._paired_peers[node_id]["display_name"] = clean_name
            self._save_paired_peers()
        self.peers_updated.emit()
        return True

    def remove_peer(self, node_id: str) -> bool:
        # Deletes a paired peer, revokes its AES key, and clears its routing cache entry
        with self._lock:
            if node_id not in self._paired_peers:
                return False
            self._paired_peers.pop(node_id, None)
            self._routing_cache.pop(node_id, None)
            self._save_paired_peers()
        self.peers_updated.emit()
        logger.info(f"Revoked and removed paired Mesh peer '{node_id}'.")
        return True

    def ping_peer(self, node_id: str) -> Tuple[bool, str]:
        # Tests live reachability of a paired peer (discovering its current IP if cache is empty)
        route: Optional[Tuple[str, int]] = self._get_or_discover_route(node_id)
        if route is None:
            return False, "Peer not found on LAN / Tailscale."
        ip, port = route
        self_id, _ = self.get_node_identity()
        probe = self._probe_single_endpoint(ip, port, self_id)
        if probe is not None and probe.get("node_id") == node_id:
            return True, f"Online at {ip}:{port} ({probe.get('hostname', '')})"
        with self._lock:
            self._routing_cache.pop(node_id, None)
        self.peers_updated.emit()
        return False, "Peer did not respond to ping."

    def _get_or_discover_route(self, node_id: str) -> Optional[Tuple[str, int]]:
        with self._lock:
            route: Optional[Tuple[str, int]] = self._routing_cache.get(node_id)
        if route is not None:
            return route
        # Refresh dynamic routing table on demand
        self.discover_lan_peers()
        with self._lock:
            return self._routing_cache.get(node_id)

    # ------------------------------------------------------------------
    # Pairing Protocol (Receiver — Machine A)
    # ------------------------------------------------------------------
    def open_pairing_window(self) -> Dict[str, Any]:
        # Opens a 60-second pairing window with a cryptographically random 6-digit code
        code_int: int = secrets.randbelow(1_000_000)
        code_str: str = f"{code_int:06d}"
        with self._lock:
            self._pairing_code = code_str
            self._pairing_expires_at = time.monotonic() + 60.0
            self._pairing_failed_attempts = 0
            self._pairing_sessions.clear()

        logger.info("Opened 60-second Mesh pairing window with fresh 6-digit code.")
        self.pairing_window_changed.emit(True, code_str, 0)
        return {
            "code": code_str,
            "expires_in": 60,
            "failed_attempts": 0,
            "port": self.active_mesh_port,
        }

    def close_pairing_window(self) -> None:
        # Destroys active pairing code and ephemeral X25519 sessions
        with self._lock:
            self._pairing_code = None
            self._pairing_expires_at = 0.0
            self._pairing_sessions.clear()
        self.pairing_window_changed.emit(False, "", self._pairing_failed_attempts)

    def get_pairing_window_status(self) -> Dict[str, Any]:
        with self._lock:
            if not self._pairing_code:
                return {"open": False, "remaining_seconds": 0, "failed_attempts": self._pairing_failed_attempts}
            rem: float = self._pairing_expires_at - time.monotonic()
            if rem <= 0:
                self._pairing_code = None
                self._pairing_sessions.clear()
                return {"open": False, "remaining_seconds": 0, "failed_attempts": self._pairing_failed_attempts}
            return {
                "open": True,
                "code": self._pairing_code,
                "remaining_seconds": int(rem),
                "failed_attempts": self._pairing_failed_attempts,
            }

    def _is_pairing_open_locked(self) -> bool:
        if not self._pairing_code:
            return False
        if time.monotonic() > self._pairing_expires_at:
            self._pairing_code = None
            self._pairing_sessions.clear()
            return False
        if self._pairing_failed_attempts >= 3:
            self._pairing_code = None
            self._pairing_sessions.clear()
            return False
        return True

    def handle_ping(self, client_ip: str) -> Dict[str, Any]:
        node_id, node_name = self.get_node_identity()
        return {
            "app": "Ethorax",
            "node_id": node_id,
            "hostname": node_name,
            "port": self.active_mesh_port,
            "paired": False,
        }

    def handle_pair_init(self, body: Dict[str, Any], client_ip: str) -> Tuple[int, Dict[str, Any]]:
        if not CRYPTO_AVAILABLE:
            return 503, {"error": "Cryptography backend unavailable."}

        with self._lock:
            if not self._is_pairing_open_locked():
                return 403, {"error": "Pairing window is closed or expired."}

            b_pub_b64: str = str(body.get("public_key", "")).strip()
            b_node_id: str = str(body.get("node_id", "")).strip()
            b_hostname: str = str(body.get("hostname", client_ip)).strip()
            b_port: int = int(body.get("port", MESH_PORT_POOL[0]))

            if not b_pub_b64 or not b_node_id:
                return 400, {"error": "Missing public_key or node_id."}

            try:
                b_pub_bytes: bytes = base64.b64decode(b_pub_b64.encode("ascii"))
                peer_pub: X25519PublicKey = X25519PublicKey.from_public_bytes(b_pub_bytes)
                priv_a: X25519PrivateKey = X25519PrivateKey.generate()
                pub_a_bytes: bytes = priv_a.public_key().public_bytes(
                    encoding=serialization.Encoding.Raw,
                    format=serialization.PublicFormat.Raw,
                )
                shared_secret: bytes = priv_a.exchange(peer_pub)
            except Exception as exc:
                logger.warning(f"X25519 pair/init failed from {client_ip}: {exc}")
                return 400, {"error": "Invalid X25519 public key."}

            session_id: str = secrets.token_hex(16)
            self._pairing_sessions[session_id] = {
                "shared_secret": shared_secret,
                "peer_node_id": b_node_id,
                "peer_hostname": b_hostname,
                "peer_ip": client_ip,
                "peer_port": b_port,
                "created_at": time.monotonic(),
            }

            a_node_id, a_hostname = self.get_node_identity()
            return 200, {
                "session_id": session_id,
                "public_key": base64.b64encode(pub_a_bytes).decode("ascii"),
                "node_id": a_node_id,
                "hostname": a_hostname,
                "port": self.active_mesh_port,
            }

    def handle_pair_complete(self, body: Dict[str, Any], client_ip: str) -> Tuple[int, Dict[str, Any]]:
        if not CRYPTO_AVAILABLE:
            return 503, {"error": "Cryptography backend unavailable."}

        with self._lock:
            if not self._is_pairing_open_locked():
                return 403, {"error": "Pairing window is closed or expired."}

            session_id: str = str(body.get("session_id", "")).strip()
            b_node_id: str = str(body.get("node_id", "")).strip()
            packet_b64: str = str(body.get("packet", "")).strip()

            sess: Optional[Dict[str, Any]] = self._pairing_sessions.get(session_id)
            if sess is None or sess.get("peer_node_id") != b_node_id:
                return 403, {"error": "Invalid or expired pairing session."}

            pairing_code: str = str(self._pairing_code or "")
            pairing_key: bytes = derive_pairing_key(sess["shared_secret"], pairing_code)

            try:
                proof: Dict[str, Any] = decrypt_aes_gcm(
                    key=pairing_key,
                    packet_b64=packet_b64,
                    associated_data=b_node_id.encode("utf-8"),
                )
            except (InvalidTag, Exception):
                self._pairing_failed_attempts += 1
                attempts: int = self._pairing_failed_attempts
                locked_out: bool = attempts >= 3
                if locked_out:
                    logger.warning("Mesh pairing brute-force lockout triggered (3 failed attempts). Code destroyed.")
                    self._pairing_code = None
                    self._pairing_sessions.clear()
                self.pairing_window_changed.emit(not locked_out, self._pairing_code or "", attempts)
                return 401, {
                    "error": "Invalid 6-digit pairing code.",
                    "locked_out": locked_out,
                    "failed_attempts": attempts,
                }

            if proof.get("node_id") != b_node_id or proof.get("session_id") != session_id:
                return 401, {"error": "Pairing proof mismatch."}

            peer_hostname: str = str(proof.get("hostname", sess.get("peer_hostname", "Ethorax-Peer"))).strip()
            perm_key: bytes = secrets.token_bytes(16)
            perm_key_b64: str = base64.b64encode(perm_key).decode("ascii")

            # Save Machine B into paired_peers.json (strictly WITHOUT IP address)
            self._paired_peers[b_node_id] = {
                "node_id": b_node_id,
                "display_name": peer_hostname,
                "hostname": peer_hostname,
                "perm_key": perm_key_b64,
                "paired_at": datetime.now().isoformat(),
            }
            self._save_paired_peers()

            # Update in-memory dynamic routing cache only
            self._routing_cache[b_node_id] = (client_ip, int(sess.get("peer_port", MESH_PORT_POOL[0])))

            a_node_id, a_hostname = self.get_node_identity()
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

            # Immediately invalidate pairing window on successful pairing
            self._pairing_code = None
            self._pairing_expires_at = 0.0
            self._pairing_sessions.clear()

        self.pairing_window_changed.emit(False, "", 0)
        self.pairing_completed.emit(b_node_id, peer_hostname)
        self.peers_updated.emit()
        logger.info(f"Successfully paired with Mesh peer '{peer_hostname}' ({b_node_id[:8]}...).")
        return 200, {"node_id": a_node_id, "packet": encrypted_resp}

    # ------------------------------------------------------------------
    # Pairing Protocol (Initiator — Machine B)
    # ------------------------------------------------------------------
    def initiate_pairing(
        self,
        target_ip: str,
        target_port: int,
        pairing_code: str,
    ) -> Tuple[bool, str, str]:
        if not CRYPTO_AVAILABLE:
            return False, "Python 'cryptography' library is required for Mesh pairing.", ""

        clean_ip: str = target_ip.strip()
        clean_code: str = pairing_code.strip()
        if not clean_ip or len(clean_code) != 6 or not clean_code.isdigit():
            return False, "Please provide a valid target IP/hostname and 6-digit numeric pairing code.", ""

        b_node_id, b_hostname = self.get_node_identity()

        # Step 2: Ephemeral X25519 Key Exchange (POST /pair/init)
        priv_b: X25519PrivateKey = X25519PrivateKey.generate()
        pub_b_bytes: bytes = priv_b.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        init_payload: Dict[str, Any] = {
            "public_key": base64.b64encode(pub_b_bytes).decode("ascii"),
            "node_id": b_node_id,
            "hostname": b_hostname,
            "port": self.active_mesh_port,
        }

        try:
            init_resp = self._http_post_json(f"http://{clean_ip}:{target_port}/pair/init", init_payload, timeout=5.0)
        except urllib.error.HTTPError as http_err:
            if http_err.code == 403:
                return False, "Target device pairing window is closed or expired.", ""
            return False, f"Pairing init rejected (HTTP {http_err.code}).", ""
        except Exception as exc:
            return False, f"Could not connect to {clean_ip}:{target_port} ({exc}).", ""

        session_id: str = str(init_resp.get("session_id", "")).strip()
        a_pub_b64: str = str(init_resp.get("public_key", "")).strip()
        a_node_id: str = str(init_resp.get("node_id", "")).strip()
        a_port: int = int(init_resp.get("port", target_port))

        if not session_id or not a_pub_b64 or not a_node_id:
            return False, "Malformed /pair/init response from target device.", ""

        try:
            a_pub: X25519PublicKey = X25519PublicKey.from_public_bytes(base64.b64decode(a_pub_b64.encode("ascii")))
            shared_secret: bytes = priv_b.exchange(a_pub)
            pairing_key: bytes = derive_pairing_key(shared_secret, clean_code)
        except Exception as exc:
            return False, f"Key derivation failed: {exc}", ""

        # Step 3: Authenticated Session Key Exchange (POST /pair/complete)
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
            complete_resp = self._http_post_json(
                f"http://{clean_ip}:{target_port}/pair/complete",
                complete_payload,
                timeout=5.0,
            )
        except urllib.error.HTTPError as http_err:
            if http_err.code == 401:
                return False, "Incorrect 6-digit pairing code (check target machine).", ""
            if http_err.code == 403:
                return False, "Pairing window expired or locked out after 3 failed attempts.", ""
            return False, f"Pairing completion rejected (HTTP {http_err.code}).", ""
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
            # Validate 16-byte key length
            if len(base64.b64decode(perm_key_b64.encode("ascii"))) != 16:
                return False, "Received invalid permanent key length.", ""
        except Exception as exc:
            return False, f"Failed to verify permanent session key: {exc}", ""

        with self._lock:
            self._paired_peers[a_node_id] = {
                "node_id": a_node_id,
                "display_name": a_hostname,
                "hostname": a_hostname,
                "perm_key": perm_key_b64,
                "paired_at": datetime.now().isoformat(),
            }
            self._save_paired_peers()
            self._routing_cache[a_node_id] = (clean_ip, a_port)

        self.pairing_completed.emit(a_node_id, a_hostname)
        self.peers_updated.emit()
        logger.info(f"Paired successfully with '{a_hostname}' ({a_node_id[:8]}...).")
        return True, f"Paired with {a_hostname}!", a_node_id

    # ------------------------------------------------------------------
    # Encrypted Runtime Transport (POST /rpc)
    # ------------------------------------------------------------------
    def _http_post_json(self, url: str, payload: Dict[str, Any], timeout: float = 10.0) -> Dict[str, Any]:
        raw: bytes = json.dumps(payload).encode("utf-8")
        req: urllib.request.Request = urllib.request.Request(
            url,
            data=raw,
            headers={"Content-Type": "application/json", "User-Agent": "Ethorax-Mesh/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return dict(json.loads(resp.read().decode("utf-8")))

    def send_rpc(
        self,
        target_peer: str,
        action: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: float = 20.0,
    ) -> Tuple[bool, Dict[str, Any], str]:
        # Encrypts and dispatches an authenticated AES-128-GCM RPC command to a paired peer
        if not CRYPTO_AVAILABLE:
            return False, {}, "Python 'cryptography' library is not installed."

        peer_id: Optional[str] = self.resolve_peer_id(target_peer)
        if peer_id is None:
            return False, {}, f"Paired peer '{target_peer}' not found."

        with self._lock:
            peer_info: Optional[Dict[str, Any]] = self._paired_peers.get(peer_id)
        if peer_info is None:
            return False, {}, f"Paired peer '{target_peer}' key not available."

        route: Optional[Tuple[str, int]] = self._get_or_discover_route(peer_id)
        if route is None:
            return False, {}, f"Peer '{peer_info['display_name']}' is currently offline or unreachable on LAN."

        ip, port = route
        self_id, self_name = self.get_node_identity()
        peer_key: bytes = base64.b64decode(peer_info["perm_key"].encode("ascii"))

        inner_payload: Dict[str, Any] = {
            "action": action,
            "payload": payload or {},
            "timestamp": time.time(),
            "sender_hostname": self_name,
        }
        packet_b64: str = encrypt_aes_gcm(
            key=peer_key,
            payload_dict=inner_payload,
            associated_data=self_id.encode("utf-8"),
        )
        envelope: Dict[str, str] = {
            "sender_id": self_id,
            "packet": packet_b64,
        }

        try:
            raw_resp = self._http_post_json(f"http://{ip}:{port}/rpc", envelope, timeout=timeout)
        except urllib.error.HTTPError as http_err:
            if http_err.code == 403:
                return False, {}, "Remote peer rejected request (403 Forbidden: unpaired)."
            if http_err.code == 401:
                return False, {}, "Remote peer rejected request (401 Unauthorized: authentication failed)."
            return False, {}, f"Remote RPC error (HTTP {http_err.code})."
        except Exception as exc:
            # Invalidate stale IP route on connection failure
            with self._lock:
                self._routing_cache.pop(peer_id, None)
            self.peers_updated.emit()
            return False, {}, f"Could not reach peer '{peer_info['display_name']}' at {ip}:{port}: {exc}"

        try:
            resp_packet: str = str(raw_resp.get("packet", ""))
            decrypted_resp: Dict[str, Any] = decrypt_aes_gcm(
                key=peer_key,
                packet_b64=resp_packet,
                associated_data=peer_id.encode("utf-8"),
            )
            return True, decrypted_resp, ""
        except Exception as exc:
            return False, {}, f"Failed to decrypt peer response: {exc}"

    def handle_rpc(self, body: Dict[str, Any], client_ip: str) -> Tuple[int, Dict[str, Any]]:
        # Decrypts, verifies replay timestamp (±30s), dispatches RPC action, and encrypts response
        if not CRYPTO_AVAILABLE:
            return 503, {"error": "Cryptography backend unavailable."}

        sender_id: str = str(body.get("sender_id", "")).strip()
        packet_b64: str = str(body.get("packet", "")).strip()

        if not sender_id or not packet_b64:
            return 400, {"error": "Missing sender_id or packet."}

        with self._lock:
            peer_info: Optional[Dict[str, Any]] = self._paired_peers.get(sender_id)
        if peer_info is None:
            return 403, {"error": "Unpaired peer rejected."}

        peer_key: bytes = base64.b64decode(peer_info["perm_key"].encode("ascii"))
        try:
            decrypted: Dict[str, Any] = decrypt_aes_gcm(
                key=peer_key,
                packet_b64=packet_b64,
                associated_data=sender_id.encode("utf-8"),
            )
        except (InvalidTag, Exception):
            return 401, {"error": "AES-GCM decryption or authentication failed."}

        # Replay attack protection (±30s window)
        pkt_ts: float = float(decrypted.get("timestamp", 0.0))
        if abs(time.time() - pkt_ts) > 30.0:
            logger.warning(f"Rejected stale/replayed Mesh RPC packet from {sender_id[:8]}...")
            return 401, {"error": "Packet timestamp outside ±30s replay window."}

        action: str = str(decrypted.get("action", "")).strip()
        payload: Dict[str, Any] = dict(decrypted.get("payload", {}) or {})
        sender_label: str = str(peer_info.get("display_name", sender_id[:8]))

        result_dict: Dict[str, Any] = self._dispatch_rpc_action(action, payload, sender_label)
        self_id, _ = self.get_node_identity()
        encrypted_reply: str = encrypt_aes_gcm(
            key=peer_key,
            payload_dict=result_dict,
            associated_data=self_id.encode("utf-8"),
        )
        return 200, {"sender_id": self_id, "packet": encrypted_reply}

    def _dispatch_rpc_action(
        self,
        action: str,
        payload: Dict[str, Any],
        sender_label: str,
    ) -> Dict[str, Any]:
        # Dispatches authenticated RPC actions safely (marshaling ONLY UI-bound tools to Qt main thread)
        from core.settings import (
            get_configured_main_model,
            get_configured_tool_filter_model,
            load_settings,
        )
        from core.toolextractor import (
            _extract_semantic_keyword_tools,
            is_ui_bound_tool,
            tool_extractor,
        )
        from core.chat import chat_session_manager

        logger.debug(f"[MeshRPC] Dispatching action='{action}' from '{sender_label}'")

        if action == "notify":
            title: str = str(payload.get("title", f"Message from {sender_label}")).strip()
            message: str = str(payload.get("message", "")).strip()
            level: str = str(payload.get("level", "notify")).strip().lower()
            if level not in ("notify", "warning", "error"):
                level = "notify"
            self.incoming_notification.emit(title, message, level)
            return {"status": "success", "message": f"Notification displayed on {self.get_node_identity()[1]}"}

        if action == "execute_tool":
            tool_name: str = str(payload.get("tool_name", "")).strip()
            arguments: Dict[str, Any] = dict(payload.get("arguments", {}) or {})
            settings: Dict[str, Any] = load_settings()
            allowed_tools: List[str] = list(settings.get("mesh_allowed_tools", []))
            if allowed_tools and "*" not in allowed_tools and tool_name not in allowed_tools:
                return {
                    "status": "error",
                    "message": f"Tool '{tool_name}' is not permitted by remote mesh_allowed_tools whitelist.",
                }

            if is_ui_bound_tool(tool_name):
                ok, res = self._run_on_main_thread(lambda: tool_extractor.execute_tool(tool_name, arguments))
                if not ok:
                    return {"status": "error", "message": str(res)}
                result_data, _persist = res
            else:
                result_data, _persist = tool_extractor.execute_tool(tool_name, arguments)
            return {"status": "success", "tool_name": tool_name, "result": result_data}

        if action == "get_state":
            from core.memory import get_all_memory_entries

            settings = load_settings()
            _, node_name = self.get_node_identity()
            sessions: List[Dict[str, Any]] = chat_session_manager.list_sessions()
            active_session: Dict[str, Any] = chat_session_manager.get_or_create_active_session()
            tools: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
            memories: List[Dict[str, Any]] = get_all_memory_entries()
            return {
                "status": "success",
                "hostname": node_name,
                "main_model": get_configured_main_model(settings),
                "slm_model": get_configured_tool_filter_model(settings),
                "tool_filter_model": get_configured_tool_filter_model(settings),
                "sessions": sessions,
                "active_session": active_session,
                "tools": tools,
                "memories": memories,
            }

        if action == "load_session":
            session_id: str = str(payload.get("session_id", "")).strip()
            loaded: Optional[Dict[str, Any]] = chat_session_manager.load_session(session_id)
            if loaded is None:
                return {"status": "error", "message": f"Remote session '{session_id}' not found."}
            self.remote_sessions_changed.emit()
            return {"status": "success", "session": loaded}

        if action == "create_session":
            created: Dict[str, Any] = chat_session_manager.create_new_session()
            self.remote_sessions_changed.emit()
            return {
                "status": "success",
                "session": created,
                "sessions": chat_session_manager.list_sessions(),
            }

        if action == "rename_session":
            session_id = str(payload.get("session_id", "")).strip()
            new_title: str = str(payload.get("new_title", "")).strip()
            renamed: bool = chat_session_manager.rename_session(session_id, new_title)
            if renamed:
                self.remote_sessions_changed.emit()
            return {
                "status": "success" if renamed else "error",
                "sessions": chat_session_manager.list_sessions(),
            }

        if action == "delete_session":
            session_id = str(payload.get("session_id", "")).strip()
            deleted: bool = chat_session_manager.delete_session(session_id)
            if deleted:
                self.remote_sessions_changed.emit()
            return {
                "status": "success" if deleted else "error",
                "sessions": chat_session_manager.list_sessions(),
                "active_session": chat_session_manager.get_or_create_active_session(),
            }

        if action == "slm_filter":
            prompt_text: str = str(payload.get("prompt", "")).strip()
            summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
            if not prompt_text:
                return {"status": "success", "matched_tools": []}
            matched: List[str] = self._run_remote_slm_filter_sync(prompt_text, summaries)
            return {"status": "success", "matched_tools": matched}

        if action == "remote_chat":
            prompt_text = str(payload.get("prompt", "")).strip()
            session_id = str(payload.get("session_id", "")).strip()
            result = self._run_remote_chat_sync(prompt_text, session_id)
            self.remote_sessions_changed.emit()
            return result

        return {"status": "error", "message": f"Unsupported RPC action '{action}'."}

    def _run_remote_slm_filter_sync(
        self,
        prompt_text: str,
        summaries: List[Dict[str, str]],
    ) -> List[str]:
        # Runs local Ollama tool filter + semantic keyword union synchronously for an incoming remote filter request
        from core.settings import get_configured_tool_filter_model, load_settings
        from core.toolextractor import _extract_semantic_keyword_tools

        keyword_matches: List[str] = _extract_semantic_keyword_tools(prompt_text, summaries)
        settings: Dict[str, Any] = load_settings()
        host: str = str(settings.get("ollama_host", "127.0.0.1"))
        port: int = int(settings.get("ollama_port", 11434))
        filter_model: str = get_configured_tool_filter_model(settings)
        endpoint: str = f"http://{host}:{port}/api/generate"

        tools_formatted: str = "\n".join([f"- {t['name']}: {t['description']}" for t in summaries])
        request_body: Dict[str, Any] = {
            "model": filter_model,
            "prompt": f"Available Tools:\n{tools_formatted}\n\nUser Prompt:\n{prompt_text}\n\nJSON array of relevant tool names:",
            "system": (
                "You are a strict tool selector. Output ONLY a valid JSON array of tool name strings "
                "needed for the user prompt. If none, output []."
            ),
            "stream": False,
            "think": False,
            "keep_alive": "10m",
            "options": {"temperature": 0.0, "num_predict": 128},
        }
        matched: List[str] = []
        try:
            resp = self._http_post_json(endpoint, request_body, timeout=15.0)
            raw_text: str = str(resp.get("response", "")).strip()
            match = re.search(r"\[.*?\]", raw_text, re.DOTALL)
            if match:
                parsed = json.loads(match.group(0))
                valid_set: Set[str] = {t["name"] for t in summaries}
                if isinstance(parsed, list):
                    matched = [str(item) for item in parsed if str(item) in valid_set]
        except Exception:
            matched = []

        for kw in keyword_matches:
            if kw not in matched:
                matched.append(kw)
        return matched

    def _run_remote_chat_sync(self, prompt_text: str, session_id: str) -> Dict[str, Any]:
        # Executes a full multi-step chat turn on this machine for an authenticated remote controller
        from core.settings import get_configured_main_model, load_settings
        from core.toolextractor import is_ui_bound_tool, tool_extractor
        from core.chat import (
            build_default_system_prompt,
            chat_session_manager,
            sync_system_message_date,
        )

        if not prompt_text:
            return {"status": "error", "message": "Empty prompt."}

        settings: Dict[str, Any] = load_settings()
        host: str = str(settings.get("ollama_host", "127.0.0.1"))
        port: int = int(settings.get("ollama_port", 11434))
        main_model: str = get_configured_main_model(settings)
        allowed_tools: List[str] = list(settings.get("mesh_allowed_tools", []))

        session_data: Optional[Dict[str, Any]] = (
            chat_session_manager.load_session(session_id) if session_id else None
        )
        if session_data is None:
            session_data = chat_session_manager.get_or_create_active_session()

        if len(session_data.get("messages", [])) <= 1:
            session_data["title"] = prompt_text[:28] + ("..." if len(prompt_text) > 28 else "")

        from core.memory import collect_injection_for_prompt, get_all_memory_entries

        prev_injected: Dict[str, str] = dict(session_data.get("injected_memories") or {})
        mem_pack: Dict[str, Any] = collect_injection_for_prompt(
            prompt=prompt_text,
            already_injected=prev_injected,
            max_items=4,
        )
        remote_injected_block: str = str(mem_pack.get("formatted_block", ""))
        if mem_pack.get("injected"):
            session_data["injected_memories"] = dict(mem_pack.get("injected_map", {}))
            session_data["messages"].append(
                {
                    "role": "memory_injection",
                    "titles": list(mem_pack.get("titles", [])),
                    "content": remote_injected_block,
                }
            )

        session_data["model"] = main_model
        session_data["messages"].append({"role": "user", "content": prompt_text})
        chat_session_manager.save_session(session_data)

        summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
        candidate_names: List[str] = self._run_remote_slm_filter_sync(prompt_text, summaries)
        if allowed_tools and "*" not in allowed_tools:
            candidate_names = [t for t in candidate_names if t in allowed_tools]

        executed_tools: Set[str] = set()
        endpoint: str = f"http://{host}:{port}/api/chat"
        final_reply: str = ""

        from core.tool_registry import ensure_save_memory_schema

        pending_remote_saved_memories: List[Dict[str, Any]] = []
        for _step in range(4):
            remaining: List[str] = [t for t in candidate_names if t not in executed_tools]
            schemas: List[Dict[str, Any]] = ensure_save_memory_schema(
                tool_extractor.filter_schemas_by_names(remaining)
            )

            clean_msgs: List[Dict[str, Any]] = []
            has_sys: bool = False
            for m in session_data["messages"]:
                role_str: str = str(m.get("role", "user"))
                if role_str in ("memory_injection", "memory_saved"):
                    continue
                content_val: str = str(m.get("content", ""))
                if role_str == "system":
                    has_sys = True
                    content_val = sync_system_message_date(content_val)
                entry: Dict[str, Any] = {"role": role_str, "content": content_val}
                if role_str == "assistant" and m.get("tool_calls"):
                    entry["tool_calls"] = m["tool_calls"]
                clean_msgs.append(entry)
            if not has_sys:
                clean_msgs.insert(0, {"role": "system", "content": build_default_system_prompt()})
            clean_msgs[0]["content"] = (
                f"{clean_msgs[0]['content']}\n"
                "Memory Tool Rule: Whenever the user states a durable personal fact, preference, or asks you to remember something, "
                "call 'save_memory' with third-person 'summary' (under 90 chars starting with 'User'), 'content', and 'tags', "
                "and reply warmly in natural second-person conversation."
            )
            if remote_injected_block:
                clean_msgs.append({"role": "system", "content": remote_injected_block})

            req_payload: Dict[str, Any] = {
                "model": main_model,
                "messages": clean_msgs,
                "stream": False,
                "think": False,
                "keep_alive": "10m",
                "options": {"temperature": 0.2, "num_ctx": 4096},
            }
            if schemas:
                req_payload["tools"] = schemas

            try:
                try:
                    resp = self._http_post_json(endpoint, req_payload, timeout=90.0)
                except urllib.error.HTTPError as http_err:
                    if http_err.code == 400 and "think" in req_payload:
                        req_payload.pop("think", None)
                        resp = self._http_post_json(endpoint, req_payload, timeout=90.0)
                    else:
                        raise
            except Exception as exc:
                return {"status": "error", "message": f"Remote Ollama chat failed: {exc}"}

            from core.chat import (
                _extract_text_tool_calls,
                _normalize_single_tool_call,
                _normalize_tool_arguments,
            )

            msg_obj: Dict[str, Any] = resp.get("message", {})
            raw_tool_calls: List[Dict[str, Any]] = list(msg_obj.get("tool_calls", []) or [])
            tool_calls: List[Dict[str, Any]] = []
            for raw_tc in raw_tool_calls:
                norm_tc = _normalize_single_tool_call(raw_tc)
                if norm_tc is not None:
                    tool_calls.append(norm_tc)

            raw_content: str = str(msg_obj.get("content", "")).strip()
            if not tool_calls and raw_content and schemas:
                valid_names = {
                    str(s.get("function", {}).get("name", "")).strip()
                    for s in schemas
                    if isinstance(s, dict) and s.get("function", {}).get("name")
                }
                extracted = _extract_text_tool_calls(raw_content)
                tool_calls = [
                    tc
                    for tc in extracted
                    if str(tc.get("function", {}).get("name", "")).strip() in valid_names
                ]

            if tool_calls:
                for call in tool_calls:
                    fn_data: Dict[str, Any] = call.get("function", {})
                    t_name: str = str(fn_data.get("name", ""))
                    t_args: Dict[str, Any] = _normalize_tool_arguments(
                        fn_data.get("arguments", fn_data.get("parameters", {}))
                    )

                    if allowed_tools and "*" not in allowed_tools and t_name not in allowed_tools and t_name != "save_memory":
                        tool_res_data: Dict[str, Any] = {
                            "status": "error",
                            "message": f"Tool '{t_name}' blocked by mesh_allowed_tools.",
                        }
                    else:
                        if is_ui_bound_tool(t_name):
                            ok, exec_res = self._run_on_main_thread(
                                lambda n=t_name, a=t_args: tool_extractor.execute_tool(n, a)
                            )
                            if ok:
                                tool_res_data = exec_res[0]
                            else:
                                tool_res_data = {"status": "error", "message": str(exec_res)}
                        else:
                            tool_res_data, _ = tool_extractor.execute_tool(t_name, t_args)

                    executed_tools.add(t_name)
                    if t_name == "save_memory" and isinstance(tool_res_data, dict) and tool_res_data.get("status") == "success":
                        pending_remote_saved_memories.append(dict(tool_res_data))
                    formatted_res: str = json.dumps(tool_res_data, indent=4)
                    session_data["messages"].append({
                        "role": "assistant",
                        "model": main_model,
                        "content": "",
                        "tool_calls": [{"function": {"name": t_name, "arguments": t_args}}],
                    })
                    session_data["messages"].append({
                        "role": "tool",
                        "name": t_name,
                        "content": formatted_res,
                    })
                chat_session_manager.save_session(session_data)
                continue

            content: str = str(msg_obj.get("content", "")).strip()
            if "<think>" in content and "</think>" in content:
                content = content[content.rfind("</think>") + len("</think>"):].strip()
            final_reply = content
            session_data["messages"].append({
                "role": "assistant",
                "model": main_model,
                "content": final_reply,
            })
            chat_session_manager.save_session(session_data)
            break

        if pending_remote_saved_memories:
            for saved_res in pending_remote_saved_memories:
                mem_obj = dict(saved_res.get("memory") or {})
                act_str = str(saved_res.get("action", "created")).strip().lower()
                badge_w = "Merged" if act_str == "merged" else "Saved"
                sum_t = str(mem_obj.get("summary", "Memory")).strip()
                tags_joined = ", ".join(mem_obj.get("tags", [])) or "general"
                formatted_block = (
                    "<saved_memory>\n"
                    f"- Action: {act_str}\n"
                    f"- Summary: {sum_t}\n"
                    f"- Details: {mem_obj.get('content', '')}\n"
                    f"- Tags: {tags_joined}\n"
                    "</saved_memory>"
                )
                session_data["messages"].append(
                    {
                        "role": "memory_saved",
                        "title": f"Memory {badge_w}: {sum_t}",
                        "summary": sum_t,
                        "action": act_str,
                        "content": formatted_block,
                    }
                )
            chat_session_manager.save_session(session_data)

        return {
            "status": "success",
            "model": main_model,
            "reply": final_reply,
            "matched_tools": candidate_names,
            "memories": get_all_memory_entries(),
            "session": session_data,
            "sessions": chat_session_manager.list_sessions(),
        }


# Global singleton Peer-to-Peer Mesh manager
mesh_manager: MeshManager = MeshManager()
