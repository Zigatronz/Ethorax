from __future__ import annotations
import json
import socket
import threading
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from PySide6.QtCore import Qt, QObject, Signal
from core.logger import logger
from core.mesh.crypto import CRYPTO_AVAILABLE
from core.mesh.lan_scanner import is_private_lan_or_tailscale_ip, scan_active_lan_peers
from core.mesh.network import MESH_PORT_POOL, _MeshHTTPServer, _MeshRequestHandler
from core.mesh.pairing import MeshPairingMixin
from core.mesh.rpc import MeshRpcMixin


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent

# Mesh persistent storage folder (stores paired peer metadata & keys without IPs)
MESH_DIR: Path = BASE_DIR / "userdata" / "mesh"
MESH_DIR.mkdir(parents=True, exist_ok=True)

# Paired peers manifest (strictly stores node_id, display_name, hostname, perm_key; NEVER IP addresses)
PAIRED_PEERS_PATH: Path = MESH_DIR / "paired_peers.json"


class MeshManager(QObject, MeshPairingMixin, MeshRpcMixin):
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

    def handle_ping(self, client_ip: str) -> Dict[str, Any]:
        node_id, node_name = self.get_node_identity()
        return {
            "app": "Ethorax",
            "node_id": node_id,
            "hostname": node_name,
            "port": self.active_mesh_port,
            "paired": False,
        }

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
        logger.debug(
            f"[Mesh] get_paired_peers returned {len(items)} peer(s) ({sum(1 for p in items if p['online'])} online)"
        )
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
        self.discover_lan_peers()
        with self._lock:
            return self._routing_cache.get(node_id)


# Global singleton Peer-to-Peer Mesh manager
mesh_manager: MeshManager = MeshManager()
