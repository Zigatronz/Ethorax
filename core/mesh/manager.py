from __future__ import annotations
import json
import socket
import threading
import time
import urllib.request
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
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
        self._discovery_thread: Optional[threading.Thread] = None

        # Each manager lifecycle owns a fresh cancellation event and generation.
        self._lifecycle_generation: int = 0
        self._lifecycle_cancel_event: threading.Event = threading.Event()
        self._stopping: bool = False

        # Independent scans are also registered so shutdown can cancel them.
        self._active_discovery_events: set[threading.Event] = set()
        self._discovery_lock: threading.Lock = threading.Lock()

        # Pending synchronous Qt dispatches, keyed by holder identity.
        self._pending_main_thread_calls: Dict[int, Dict[str, Any]] = {}

        self.active_mesh_port: int = MESH_PORT_POOL[0]
        self._is_running: bool = False
        self._cached_node_id: str = ""
        self._cached_node_name: str = ""

        # In-memory dynamic routing cache: node_id -> (current_ip, active_port).
        # NEVER persisted to disk.
        self._routing_cache: Dict[str, Tuple[str, int]] = {}
        self._discovered_nodes: List[Dict[str, Any]] = []
        self._paired_peers: Dict[str, Dict[str, Any]] = {}

        # Ephemeral pairing window state.
        self._pairing_code: Optional[str] = None
        self._pairing_expires_at: float = 0.0
        self._pairing_failed_attempts: int = 0
        self._pairing_sessions: Dict[str, Dict[str, Any]] = {}

        self._load_paired_peers()

        self.main_thread_call_requested.connect(
            self._execute_on_main_thread,
            Qt.ConnectionType.QueuedConnection,
        )

    def _execute_on_main_thread(self, fn: Callable[[], Any], holder: Dict[str, Any]) -> None:
        # Reject queued work if shutdown invalidated its dispatch generation.
        holder_id: int = id(holder)
        with self._lock:
            registered: Optional[Dict[str, Any]] = (
                self._pending_main_thread_calls.get(holder_id)
            )
            valid: bool = (
                not self._stopping
                and registered is holder
                and holder.get("generation") == self._lifecycle_generation
            )
            if registered is holder:
                self._pending_main_thread_calls.pop(holder_id, None)

        try:
            if not valid:
                holder["error"] = "Mesh manager is stopping; main-thread call cancelled."
                return

            holder["result"] = fn()
        except Exception as exc:
            holder["error"] = str(exc)
        finally:
            ev: threading.Event = holder["event"]
            ev.set()

    def _run_on_main_thread(self, fn: Callable[[], Any], timeout: float = 20.0) -> Tuple[bool, Any]:
        # Marshals worker-thread execution to Qt while remaining cancellable by stop().
        if threading.current_thread() is threading.main_thread():
            with self._lock:
                if self._stopping:
                    return False, "Mesh manager is stopping."
            try:
                return True, fn()
            except Exception as exc:
                return False, str(exc)

        ev: threading.Event = threading.Event()
        holder: Dict[str, Any] = {
            "event": ev,
            "result": None,
            "error": None,
        }

        with self._lock:
            if self._stopping:
                return False, "Mesh manager is stopping."

            holder["generation"] = self._lifecycle_generation
            self._pending_main_thread_calls[id(holder)] = holder

            # Emit while holding the lock. The queued slot cannot pass its
            # registration check until this critical section has completed.
            self.main_thread_call_requested.emit(fn, holder)

        completed: bool = ev.wait(timeout=max(0.0, timeout))
        if not completed:
            with self._lock:
                self._pending_main_thread_calls.pop(id(holder), None)
            return False, "Main thread execution timed out."

        if holder["error"] is not None:
            return False, holder["error"]

        return True, holder["result"]

    def get_discovery_generation(self) -> int:
        """Return the current discovery lifecycle generation."""
        with self._lock:
            return self._lifecycle_generation

    def is_discovery_generation_current(self, generation: int) -> bool:
        """Check whether a scan still belongs to the active manager lifecycle."""
        with self._lock:
            return (
                not self._stopping
                and generation == self._lifecycle_generation
            )

    def _is_discovery_current(
        self,
        generation: int,
        cancel_event: threading.Event,
    ) -> bool:
        with self._lock:
            return (
                not self._stopping
                and generation == self._lifecycle_generation
                and not cancel_event.is_set()
            )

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
        # Starts the HTTP server and establishes a fresh lifecycle when required.
        from core.settings import load_settings

        settings: Dict[str, Any] = load_settings()
        self.ensure_identity()

        if not bool(settings.get("mesh_enabled", True)):
            logger.info("Peer-to-Peer Mesh is disabled in settings.")
            return False

        if not CRYPTO_AVAILABLE:
            from core.dependencies import notify_missing_dependency

            notify_missing_dependency(
                "cryptography",
                feature_name="Peer-to-Peer Mesh AES-128-GCM encryption",
            )
            logger.warning(
                "Python package 'cryptography' is not installed; "
                "Peer-to-Peer Mesh server cannot start. "
                "Install it via: pip install cryptography"
            )
            return False

        with self._lock:
            if self._stopping:
                logger.warning(
                    "[Mesh] Start rejected because shutdown is still in progress."
                )
                return False

            if self._is_running:
                return True

            # Do not overlap a new lifecycle with threads from the previous one.
            # Retain live references so a later start can retry after termination.
            previous_threads = (
                ("server", self._server_thread),
                ("discovery", self._discovery_thread),
            )

            for thread_name, previous_thread in previous_threads:
                if previous_thread is None:
                    continue

                if previous_thread.is_alive():
                    logger.warning(
                        f"[Mesh] Start rejected: previous {thread_name} "
                        f"thread '{previous_thread.name}' is still alive."
                    )
                    return False

                if thread_name == "server":
                    self._server_thread = None
                else:
                    self._discovery_thread = None

                logger.debug(
                    f"[Mesh] Cleared terminated previous {thread_name} thread reference."
                )

            # Never reuse a cancellation event after it has been set.
            if self._lifecycle_cancel_event.is_set():
                self._lifecycle_generation += 1
                self._lifecycle_cancel_event = threading.Event()

            bound_server: Optional[_MeshHTTPServer] = None
            for candidate_port in MESH_PORT_POOL:
                try:
                    bound_server = _MeshHTTPServer(
                        ("0.0.0.0", candidate_port),
                        _MeshRequestHandler,
                        self,
                    )
                    self.active_mesh_port = candidate_port
                    break
                except OSError as os_err:
                    logger.debug(
                        f"Mesh port {candidate_port} busy ({os_err}); "
                        "probing fallback port..."
                    )

            if bound_server is None:
                logger.error(
                    "Failed to bind Peer-to-Peer Mesh server on any port "
                    f"in {MESH_PORT_POOL}."
                )
                return False

            self._server = bound_server
            self._is_running = True

            self._server_thread = threading.Thread(
                target=bound_server.serve_forever,
                kwargs={"poll_interval": 0.4},
                name="EthoraxMeshServer",
                daemon=True,
            )
            self._server_thread.start()

            node_id, node_name = self.get_node_identity()
            logger.info(
                f"Ethorax Peer-to-Peer Mesh server listening on "
                f"0.0.0.0:{self.active_mesh_port} "
                f"(node='{node_name}', id='{node_id[:8]}...')"
            )

        if bool(settings.get("mesh_discovery_enabled", True)):
            self.start_background_discovery()

        return True

    def stop(self, timeout: float = 1.0) -> None:
        # Invalidate the lifecycle before performing any potentially blocking work.
        stop_start: float = time.monotonic()
        deadline: float = stop_start + max(0.0, timeout)

        with self._lock:
            if self._stopping:
                logger.debug("[Mesh] Stop ignored; shutdown is already in progress.")
                return

            self._stopping = True
            self._is_running = False
            self._lifecycle_generation += 1
            self._lifecycle_cancel_event.set()

            for active_event in tuple(self._active_discovery_events):
                active_event.set()

            pending_calls = tuple(self._pending_main_thread_calls.values())
            self._pending_main_thread_calls.clear()

            for holder in pending_calls:
                holder["error"] = (
                    "Mesh manager is stopping; main-thread call cancelled."
                )
                holder["event"].set()

            server_ref: Optional[_MeshHTTPServer] = self._server
            server_thread: Optional[threading.Thread] = self._server_thread
            discovery_thread: Optional[threading.Thread] = self._discovery_thread

            # Retain thread references until their termination is confirmed.
            self._server = None

        logger.info(
            "[Mesh] Shutdown started; discovery generation invalidated and "
            f"{len(pending_calls)} pending Qt dispatch(es) released."
        )

        try:
            if server_ref is not None:
                try:
                    if (
                        server_thread is not None
                        and threading.current_thread() is server_thread
                    ):
                        logger.warning(
                            "[Mesh] stop() called from the server thread; "
                            "skipping self-shutdown."
                        )
                    else:
                        server_ref.shutdown()
                    server_ref.server_close()
                except Exception as exc:
                    logger.warning(f"[Mesh] Server shutdown notice: {exc}")

            if server_thread is not None:
                if server_thread is threading.current_thread():
                    logger.warning("[Mesh] Cannot join the current server thread.")
                else:
                    remaining: float = max(0.0, deadline - time.monotonic())
                    server_thread.join(timeout=remaining)
                    if server_thread.is_alive():
                        logger.warning(
                            "[Mesh] Server thread exceeded the shutdown deadline; "
                            "it remains active."
                        )
                    else:
                        logger.info("[Mesh] Server thread stopped.")

            if discovery_thread is not None:
                if discovery_thread is threading.current_thread():
                    logger.warning(
                        "[Mesh] Cannot join the current discovery thread."
                    )
                else:
                    remaining = max(0.0, deadline - time.monotonic())
                    discovery_thread.join(timeout=remaining)
                    if discovery_thread.is_alive():
                        logger.warning(
                            "[Mesh] Discovery thread exceeded the shutdown "
                            "deadline. Its generation is invalid, so it cannot "
                            "commit results."
                        )
                    else:
                        logger.info("[Mesh] Background discovery thread stopped.")

        finally:
            with self._lock:
                if (
                    server_thread is not None
                    and not server_thread.is_alive()
                    and self._server_thread is server_thread
                ):
                    self._server_thread = None

                if (
                    discovery_thread is not None
                    and not discovery_thread.is_alive()
                    and self._discovery_thread is discovery_thread
                ):
                    self._discovery_thread = None

                self._stopping = False

            elapsed_ms: float = (time.monotonic() - stop_start) * 1000.0
            logger.info(
                f"[Mesh] Shutdown coordination finished in {elapsed_ms:.0f}ms."
            )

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
        # Starts at most one tracked discovery operation per active lifecycle.
        with self._lock:
            if self._stopping:
                logger.debug(
                    "[Mesh] Background discovery rejected during shutdown."
                )
                return

            existing: Optional[threading.Thread] = self._discovery_thread
            if existing is not None and existing.is_alive():
                logger.debug(
                    "[Mesh] Background discovery request ignored; "
                    "a discovery thread is already active."
                )
                return

            generation: int = self._lifecycle_generation
            cancel_event: threading.Event = self._lifecycle_cancel_event

            if cancel_event.is_set():
                logger.debug(
                    "[Mesh] Background discovery rejected because its "
                    "lifecycle cancellation event is set."
                )
                return

            def _worker() -> None:
                try:
                    found: List[Dict[str, Any]] = self.discover_lan_peers(
                        cancel_event=cancel_event,
                        _generation=generation,
                    )

                    if not self._is_discovery_current(generation, cancel_event):
                        logger.info(
                            "[Mesh] Background discovery result discarded; "
                            "its lifecycle is no longer current."
                        )
                        return

                    self.discovery_finished.emit(found)
                    self.peers_updated.emit()
                except Exception as exc:
                    logger.exception(
                        f"[Mesh] Background discovery failed: {exc}"
                    )
                finally:
                    with self._lock:
                        if self._discovery_thread is threading.current_thread():
                            self._discovery_thread = None

            worker = threading.Thread(
                target=_worker,
                name="EthoraxMeshDiscovery",
                daemon=True,
            )
            self._discovery_thread = worker
            worker.start()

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

    def discover_lan_peers(
        self,
        cancel_event: Optional[threading.Event] = None,
        _generation: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        # Discovers peers without allowing cancelled or obsolete scans to commit.
        scan_start: float = time.time()

        with self._lock:
            if self._stopping:
                logger.info("[Mesh] Discovery rejected while shutdown is active.")
                return []

            generation: int = (
                self._lifecycle_generation
                if _generation is None
                else _generation
            )

            if cancel_event is None:
                if self._is_running:
                    scan_event = self._lifecycle_cancel_event
                else:
                    # Settings scans remain available while the HTTP server is off.
                    scan_event = threading.Event()
            else:
                scan_event = cancel_event

            if (
                generation != self._lifecycle_generation
                or scan_event.is_set()
            ):
                logger.info(
                    "[Mesh] Discovery rejected because its lifecycle is obsolete."
                )
                return []

            self._active_discovery_events.add(scan_event)

        acquired_discovery_lock: bool = False
        try:
            # Poll acquisition so a queued scan can respond to shutdown too.
            while not acquired_discovery_lock:
                if not self._is_discovery_current(generation, scan_event):
                    logger.info(
                        "[Mesh] Discovery cancelled before scan lock acquisition."
                    )
                    return []

                acquired_discovery_lock = self._discovery_lock.acquire(
                    timeout=0.1
                )

            if not self._is_discovery_current(generation, scan_event):
                logger.info("[Mesh] Discovery cancelled before LAN scanning.")
                return []

            self_node_id, _ = self.get_node_identity()

            cached_ips: List[str] = []
            with self._lock:
                for cached_ip, _cached_port in self._routing_cache.values():
                    if (
                        is_private_lan_or_tailscale_ip(cached_ip)
                        and cached_ip not in cached_ips
                    ):
                        cached_ips.append(cached_ip)

            logger.info(
                "[Mesh] Starting LAN peer discovery via icmplib "
                "(privileged=False) + getmac..."
            )

            active_lan_peers: List[Dict[str, Any]] = scan_active_lan_peers(
                extra_candidate_ips=cached_ips,
                max_subnet_hosts=254,
                icmp_timeout=0.75,
                icmp_count=1,
                cancel_event=scan_event,
            )

            if not self._is_discovery_current(generation, scan_event):
                logger.info(
                    "[Mesh] Discovery cancelled after LAN scanning; "
                    "discarding results."
                )
                return []

            mac_by_ip: Dict[str, str] = {}
            candidate_ips: List[str] = []

            for entry in active_lan_peers:
                ip_val: str = str(entry.get("ip", "")).strip()
                if ip_val:
                    candidate_ips.append(ip_val)
                    mac_by_ip[ip_val] = str(entry.get("mac", "")).strip()

            # Preserve cached Tailscale/private routes even when ICMP is filtered.
            for cached_ip in cached_ips:
                if cached_ip not in candidate_ips:
                    candidate_ips.insert(0, cached_ip)

            if not candidate_ips:
                logger.info(
                    "[Mesh] No active LAN peers discovered to probe for Ethorax Mesh."
                )
                return []

            logger.debug(
                f"[Mesh] Probing {len(candidate_ips)} active LAN peer(s) "
                f"across Mesh ports {MESH_PORT_POOL}..."
            )

            discovered_by_id: Dict[str, Dict[str, Any]] = {}
            tasks: List[Tuple[str, int]] = [
                (ip, port)
                for ip in candidate_ips
                for port in MESH_PORT_POOL
            ]

            max_workers: int = min(64, max(8, len(tasks)))
            pool = ThreadPoolExecutor(max_workers=max_workers)
            futures = [
                pool.submit(
                    self._probe_single_endpoint,
                    ip,
                    port,
                    self_node_id,
                )
                for ip, port in tasks
            ]
            pending = set(futures)
            cancelled: bool = False

            try:
                while pending:
                    if not self._is_discovery_current(
                        generation,
                        scan_event,
                    ):
                        cancelled = True
                        logger.info(
                            "[Mesh] Cancellation detected during endpoint "
                            "probing; cancelling pending probes."
                        )
                        break

                    completed, pending = wait(
                        pending,
                        timeout=0.1,
                        return_when=FIRST_COMPLETED,
                    )

                    for future in completed:
                        if future.cancelled():
                            continue

                        result: Optional[Dict[str, Any]] = future.result()
                        if result is None:
                            continue

                        if not self._is_discovery_current(
                            generation,
                            scan_event,
                        ):
                            cancelled = True
                            break

                        node_id: str = result["node_id"]
                        peer_ip: str = str(result["ip"])
                        result["mac"] = mac_by_ip.get(peer_ip, "")
                        discovered_by_id[node_id] = result

                        logger.info(
                            f"[Mesh] Discovered Ethorax peer "
                            f"'{result['hostname']}' at "
                            f"{peer_ip}:{result['port']} "
                            f"(MAC={result['mac'] or 'N/A'}, "
                            f"node_id={node_id[:8]}..., "
                            f"paired={result['paired']})"
                        )

                    if cancelled:
                        break
            finally:
                if (
                    scan_event.is_set()
                    or not self.is_discovery_generation_current(generation)
                ):
                    cancelled = True

                if cancelled:
                    for future in pending:
                        future.cancel()

                # Running urlopen calls cannot be forcibly terminated.
                # Do not wait for them once this scan has been invalidated.
                pool.shutdown(
                    wait=not cancelled,
                    cancel_futures=cancelled,
                )

            if cancelled or not self._is_discovery_current(
                generation,
                scan_event,
            ):
                logger.info(
                    "[Mesh] Endpoint discovery cancelled; "
                    "discarding partial results."
                )
                return []

            discovered_list: List[Dict[str, Any]] = sorted(
                discovered_by_id.values(),
                key=lambda item: str(item.get("hostname", "")).lower(),
            )

            # Commit all cache mutations atomically after lifecycle validation.
            with self._lock:
                if (
                    self._stopping
                    or generation != self._lifecycle_generation
                    or scan_event.is_set()
                ):
                    logger.info(
                        "[Mesh] Discovery commit rejected; lifecycle changed."
                    )
                    return []

                for node_id, result in discovered_by_id.items():
                    self._routing_cache[node_id] = (
                        str(result["ip"]),
                        int(result["port"]),
                    )

                self._discovered_nodes = discovered_list

            elapsed_ms: float = (time.time() - scan_start) * 1000.0
            logger.info(
                f"[Mesh] LAN Mesh discovery finished in {elapsed_ms:.0f}ms: "
                f"found {len(discovered_list)} Ethorax peer(s)."
            )
            return discovered_list

        finally:
            if acquired_discovery_lock:
                self._discovery_lock.release()

            with self._lock:
                self._active_discovery_events.discard(scan_event)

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
