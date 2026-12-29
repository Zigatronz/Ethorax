from __future__ import annotations
import concurrent.futures
import html as html_lib
import ipaddress
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QObject, QThread, Signal

from core.logger import logger
from core.ui.settings.config_store import load_settings, save_settings, settings_notifier


# Common SearXNG HTTP ports scanned in order (localhost first, then LAN)
SEARXNG_COMMON_PORTS: List[int] = [8080, 8888, 8081, 8880, 8181]

# Required JSON keys in /config response to confirm an authentic SearXNG instance
SEARXNG_CONFIG_REQUIRED_KEYS: Set[str] = {"categories", "engines", "instance_name"}


@dataclass
class SearxngCandidate:
    # Represents a validated SearXNG endpoint discovered on localhost or LAN
    host: str
    port: int
    base_url: str
    instance_name: str = "SearXNG"
    validation_method: str = "config_json"
    is_local: bool = False
    is_ethorax_peer: bool = False
    ethorax_peer_name: str = ""
    categories_count: int = 0
    engines_count: int = 0
    extra: Dict[str, Any] = field(default_factory=dict)

    def peer_summary(self) -> str:
        if self.is_local:
            return "Local Ethorax Host"
        if self.is_ethorax_peer:
            label: str = self.ethorax_peer_name or self.host
            return f"Running Ethorax Peer ({label})"
        return "Not an Ethorax Peer"


def validate_searxng_endpoint(host: str, port: int, timeout: float = 2.5) -> Optional[SearxngCandidate]:
    # Validates a host:port as SearXNG via GET /config JSON keys, with root / HTML fallback
    clean_host: str = str(host).strip()
    clean_port: int = int(port)
    base_url: str = f"http://{clean_host}:{clean_port}"
    config_url: str = f"{base_url}/config"
    headers: Dict[str, str] = {
        "User-Agent": "Mozilla/5.0 (compatible; Ethorax-SearXNG-Probe/1.0)",
        "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
    }

    # Primary check: GET /config (avoids /search 403 Forbidden) and verify {"categories", "engines", "instance_name"}
    try:
        req = urllib.request.Request(config_url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code: int = int(getattr(resp, "status", 200))
            if status_code == 200:
                body_bytes: bytes = resp.read(262144)
                parsed: Any = json.loads(body_bytes.decode("utf-8", errors="ignore"))
                if isinstance(parsed, dict) and SEARXNG_CONFIG_REQUIRED_KEYS.issubset(set(parsed.keys())):
                    inst_name: str = str(parsed.get("instance_name", "SearXNG")).strip() or "SearXNG"
                    cats = parsed.get("categories", [])
                    engs = parsed.get("engines", [])
                    logger.debug(
                        f"[SearXNG] Validated {base_url} via /config JSON "
                        f"(instance='{inst_name}', categories={len(cats)}, engines={len(engs)})"
                    )
                    return SearxngCandidate(
                        host=clean_host,
                        port=clean_port,
                        base_url=base_url,
                        instance_name=inst_name,
                        validation_method="config_json",
                        is_local=clean_host in ("127.0.0.1", "localhost"),
                        categories_count=len(cats) if isinstance(cats, list) else 0,
                        engines_count=len(engs) if isinstance(engs, list) else 0,
                    )
    except Exception as exc:
        logger.debug(f"[SearXNG] /config probe on {base_url} did not match JSON schema: {exc}")

    # Fallback check: GET / HTML and look for "searxng" if /config is disabled
    try:
        root_req = urllib.request.Request(f"{base_url}/", headers=headers, method="GET")
        with urllib.request.urlopen(root_req, timeout=timeout) as resp:
            status_code = int(getattr(resp, "status", 200))
            if status_code == 200:
                html_text: str = resp.read(131072).decode("utf-8", errors="ignore")
                if "searxng" in html_text.lower():
                    title_match = re.search(r"<title[^>]*>(.*?)</title>", html_text, flags=re.IGNORECASE | re.DOTALL)
                    inst_name = (
                        html_lib.unescape(title_match.group(1)).strip()
                        if title_match is not None
                        else "SearXNG"
                    ) or "SearXNG"
                    logger.debug(f"[SearXNG] Validated {base_url} via root / HTML fallback (title='{inst_name}')")
                    return SearxngCandidate(
                        host=clean_host,
                        port=clean_port,
                        base_url=base_url,
                        instance_name=inst_name,
                        validation_method="root_html_fallback",
                        is_local=clean_host in ("127.0.0.1", "localhost"),
                    )
    except Exception as exc:
        logger.debug(f"[SearXNG] Root HTML fallback probe on {base_url} failed: {exc}")

    return None


def _is_tcp_port_open(host: str, port: int, timeout: float = 0.35) -> bool:
    # Fast non-blocking TCP connect check before sending HTTP validation requests
    sock: Optional[socket.socket] = None
    try:
        sock = socket.create_connection((host, int(port)), timeout=timeout)
        return True
    except Exception:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                sock = None


def _get_local_ipv4_addresses() -> List[str]:
    # Resolves primary non-loopback LAN IPv4 address(es) without external dependencies
    ips: List[str] = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("8.8.8.8", 80))
            local_ip: str = str(probe.getsockname()[0])
            if local_ip and not local_ip.startswith("127."):
                ips.append(local_ip)
        finally:
            probe.close()
    except Exception:
        logger.debug("[SearXNG] UDP route probe unavailable; falling back to hostname lookup.")

    try:
        host_ips = socket.gethostbyname_ex(socket.gethostname())[2]
        for addr in host_ips:
            if addr and not addr.startswith("127.") and addr not in ips:
                ips.append(addr)
    except Exception:
        logger.debug("[SearXNG] Hostname IPv4 lookup returned no extra addresses.")

    return ips


def _collect_mesh_peer_ip_map() -> Dict[str, str]:
    # Maps IP addresses of known paired/discovered Ethorax Mesh peers to their display names
    peer_map: Dict[str, str] = {}
    try:
        from core.mesh.manager import mesh_manager

        for peer in mesh_manager.get_paired_peers():
            ip_val: str = str(peer.get("ip", "")).strip()
            name_val: str = str(peer.get("display_name", "") or peer.get("hostname", "")).strip()
            if ip_val:
                peer_map[ip_val] = name_val or ip_val

        for disc in mesh_manager.get_discovered_nodes():
            ip_val = str(disc.get("ip", "")).strip()
            name_val = str(disc.get("hostname", "") or disc.get("node_id", "")[:8]).strip()
            if ip_val and ip_val not in peer_map:
                peer_map[ip_val] = name_val or ip_val
    except Exception as exc:
        logger.debug(f"[SearXNG] Could not read Mesh peer map: {exc}")

    return peer_map


def _parse_html_search_results(raw_html: str, max_results: int) -> List[Dict[str, str]]:
    # Fallback HTML result parser when a SearXNG instance disables format=json
    results: List[Dict[str, str]] = []
    article_blocks = re.findall(
        r"<article[^>]*class=\"[^\"]*result[^\"]*\"[^>]*>(.*?)</article>",
        raw_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    for block in article_blocks:
        link_match = re.search(
            r"<a[^>]*href=\"(https?://[^\"]+)\"[^>]*>(.*?)</a>",
            block,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if link_match is None:
            continue
        url_val: str = html_lib.unescape(link_match.group(1)).strip()
        raw_title: str = re.sub(r"<[^>]+>", "", link_match.group(2))
        title_val: str = html_lib.unescape(re.sub(r"\s+", " ", raw_title)).strip()

        content_match = re.search(
            r"<p[^>]*class=\"[^\"]*content[^\"]*\"[^>]*>(.*?)</p>",
            block,
            flags=re.IGNORECASE | re.DOTALL,
        )
        snippet_val: str = ""
        if content_match is not None:
            raw_snip: str = re.sub(r"<[^>]+>", "", content_match.group(1))
            snippet_val = html_lib.unescape(re.sub(r"\s+", " ", raw_snip)).strip()

        if url_val:
            results.append({
                "title": title_val or url_val,
                "url": url_val,
                "snippet": snippet_val,
                "engine": "searxng_html",
            })
        if len(results) >= max_results:
            break
    return results


class SearxngPingWorker(QThread):
    # Emits (is_online, latency_ms, status_message, candidate_or_none)
    ping_completed: Signal = Signal(bool, float, str, object)

    def __init__(self, manager: "SearxngManager", raw_url: str, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._manager: SearxngManager = manager
        self._raw_url: str = raw_url

    def run(self) -> None:
        try:
            if self._manager.is_stopping():
                return
    
            ok, latency_ms, msg, cand = self._manager.ping_endpoint(
                self._raw_url
            )
    
            if self._manager.is_stopping():
                return
    
            self.ping_completed.emit(ok, latency_ms, msg, cand)
        except Exception:
            logger.exception("[SearXNG] Ping worker failed.")


class SearxngScanWorker(QThread):
    # Emits (candidate_or_none, needs_user_prompt)
    scan_completed: Signal = Signal(object, bool)

    def __init__(self, manager: "SearxngManager", force_prompt: bool = False, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._manager: SearxngManager = manager
        self._force_prompt: bool = force_prompt

    def run(self) -> None:
        try:
            if self._manager.is_stopping():
                return
    
            candidate, needs_prompt = self._manager._discover_sync(
                force_prompt=self._force_prompt
            )
    
            if self._manager.is_stopping():
                return
    
            self.scan_completed.emit(candidate, needs_prompt)
        except Exception:
            logger.exception("[SearXNG] Discovery worker failed.")


class SearxngManager(QObject):
    # Emits when a newly discovered SearXNG instance needs Prompt Overlay Yes/No user confirmation
    approval_requested: Signal = Signal(object)
    # Emits whenever active availability or URL changes
    status_changed: Signal = Signal(bool, str)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._lock: threading.Lock = threading.Lock()
        self._available: bool = False
        self._active_url: str = ""
        self._active_candidate: Optional[SearxngCandidate] = None
        self._scan_worker: Optional[SearxngScanWorker] = None
        self._ping_workers: Set[SearxngPingWorker] = set()
        self._stopping: bool = False
        self._cancel_event: threading.Event = threading.Event()

    def is_stopping(self) -> bool:
        with self._lock:
            return self._stopping
    
    def stop(self, timeout_ms: int = 1000) -> None:
        # Reject new work and wait for every owned worker against one deadline.
        stop_started = time.monotonic()
        bounded_timeout = max(0, int(timeout_ms))
        deadline = stop_started + bounded_timeout / 1000.0

        with self._lock:
            if self._stopping:
                logger.debug("[SearXNG] Stop already requested.")
                first_stop = False
            else:
                self._stopping = True
                self._cancel_event.set()
                self._available = False
                self._active_url = ""
                self._active_candidate = None
                first_stop = True

            scan_worker = self._scan_worker
            ping_workers: Tuple[SearxngPingWorker, ...] = tuple(
                self._ping_workers
            )

        if first_stop:
            logger.info(
                "[SearXNG] Shutdown requested; discovery cancellation "
                "signalled and new ping workers rejected."
            )
            self._notify_status_changed(False, "")

        worker_items: List[Tuple[str, QThread]] = []

        if scan_worker is not None:
            worker_items.append(("discovery", scan_worker))

        for ping_worker in ping_workers:
            worker_items.append(("ping", ping_worker))

        if not worker_items:
            logger.debug("[SearXNG] No owned workers require shutdown waits.")
            return

        for worker_kind, worker in worker_items:
            try:
                if not worker.isRunning():
                    logger.debug(
                        f"[SearXNG] {worker_kind} worker is already stopped."
                    )
                    if worker_kind == "ping":
                        self._discard_ping_worker(worker)
                    continue

                remaining_ms = max(
                    0,
                    int((deadline - time.monotonic()) * 1000),
                )

                logger.debug(
                    f"[SearXNG] Waiting up to {remaining_ms}ms for "
                    f"{worker_kind} worker; total budget={bounded_timeout}ms."
                )

                if worker.wait(remaining_ms):
                    logger.info(
                        f"[SearXNG] {worker_kind} worker stopped cleanly."
                    )
                else:
                    logger.warning(
                        f"[SearXNG] {worker_kind} worker remains active "
                        "after the shared shutdown deadline."
                    )

                if worker_kind == "ping" and not worker.isRunning():
                    self._discard_ping_worker(worker)

            except RuntimeError:
                logger.debug(
                    f"[SearXNG] {worker_kind} worker was already deleted."
                )
                if worker_kind == "ping":
                    self._discard_ping_worker(worker)

        elapsed_ms = (time.monotonic() - stop_started) * 1000.0
        logger.info(
            "[SearXNG] Shutdown worker coordination finished in "
            f"{elapsed_ms:.0f}ms."
        )


    def start_ping_worker(self, worker: SearxngPingWorker) -> bool:
        # Register and start under the lifecycle lock so stop() cannot miss
        # a worker accepted by the manager but not yet started.
        with self._lock:
            if self._stopping:
                logger.debug(
                    "[SearXNG] Ping worker rejected because shutdown has started."
                )
                rejected = True
            else:
                rejected = False
                self._ping_workers.add(worker)

                worker.finished.connect(
                    lambda current=worker: self._discard_ping_worker(current)
                )
                worker.finished.connect(worker.deleteLater)

                try:
                    worker.start()
                except Exception:
                    self._ping_workers.discard(worker)
                    logger.exception(
                        "[SearXNG] Failed to start settings ping worker."
                    )
                    try:
                        worker.deleteLater()
                    except RuntimeError:
                        pass
                    return False

        if rejected:
            try:
                worker.deleteLater()
            except RuntimeError:
                pass
            return False

        logger.debug("[SearXNG] Settings ping worker started and registered.")
        return True


    def _discard_ping_worker(self, worker: QThread) -> None:
        # The shutdown snapshot is typed as QThread because it contains
        # both discovery and ping workers. Narrow before touching the set.
        if not isinstance(worker, SearxngPingWorker):
            return

        with self._lock:
            self._ping_workers.discard(worker)

    def is_available(self) -> bool:
        with self._lock:
            return self._available and bool(self._active_url)

    def get_active_url(self) -> str:
        with self._lock:
            return self._active_url

    def _notify_status_changed(self, available: bool, active_url: str) -> None:
        try:
            from core.tool_registry import tool_registry

            tool_registry.invalidate_metadata_cache()
        except Exception:
            pass
        self.status_changed.emit(available, active_url)

    def ping_endpoint(
        self,
        raw_url: str,
        timeout: float = 3.5,
    ) -> Tuple[bool, float, str, Optional[SearxngCandidate]]:
        if self.is_stopping():
            return False, 0.0, "SearXNG is shutting down.", None
    
        target_raw: str = (
            str(raw_url or "").strip().rstrip("/")
            or self.get_active_url()
            or "http://127.0.0.1:8080"
        )
        parsed = urllib.parse.urlparse(
            target_raw if "://" in target_raw else f"http://{target_raw}"
        )
        host: str = str(parsed.hostname or "").strip()
        port: int = int(
            parsed.port or (443 if parsed.scheme == "https" else 80)
        )
    
        if not host:
            return False, 0.0, f"Invalid SearXNG URL: '{target_raw}'", None
    
        t0: float = time.perf_counter()
        cand = validate_searxng_endpoint(host, port, timeout=timeout)
        latency_ms: float = (time.perf_counter() - t0) * 1000.0
    
        if self.is_stopping():
            return False, latency_ms, "SearXNG is shutting down.", None
    
        if cand is None:
            return (
                False,
                latency_ms,
                f"Unreachable or invalid SearXNG at {host}:{port} "
                f"({latency_ms:.0f}ms)",
                None,
            )
    
        peer_map: Dict[str, str] = _collect_mesh_peer_ip_map()
    
        if self.is_stopping():
            return False, latency_ms, "SearXNG is shutting down.", None
    
        self._enrich_peer_info(cand, peer_map)
    
        details: List[str] = [cand.instance_name]
        if cand.engines_count > 0:
            details.append(f"{cand.engines_count} engines")
        if cand.categories_count > 0:
            details.append(f"{cand.categories_count} categories")
    
        summary: str = (
            f"Online at {cand.base_url} "
            f"({latency_ms:.0f}ms · {', '.join(details)})"
        )
        return True, latency_ms, summary, cand

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            cand = self._active_candidate
            return {
                "available": self._available,
                "url": self._active_url,
                "instance_name": cand.instance_name if cand else "",
                "is_local": cand.is_local if cand else False,
                "is_ethorax_peer": cand.is_ethorax_peer if cand else False,
                "peer_summary": cand.peer_summary() if cand else "",
            }

    def start_background_scan(self, force_prompt: bool = False) -> None:
        # Launches non-blocking startup or manual SearXNG discovery.
        with self._lock:
            if self._stopping:
                logger.debug(
                    "[SearXNG] Discovery request ignored during shutdown."
                )
                return
    
            existing = self._scan_worker
    
            if existing is not None:
                try:
                    if existing.isRunning():
                        logger.debug(
                            "[SearXNG] Background discovery scan already running."
                        )
                        return
                except RuntimeError:
                    self._scan_worker = None
    
        worker: SearxngScanWorker = SearxngScanWorker(
            self,
            force_prompt=force_prompt,
            parent=self,
        )
    
        def _on_done(
            candidate: Optional[SearxngCandidate],
            needs_prompt: bool,
        ) -> None:
            with self._lock:
                if self._scan_worker is worker:
                    self._scan_worker = None
                stopping = self._stopping
    
            if stopping:
                logger.debug(
                    "[SearXNG] Discovery completion ignored during shutdown."
                )
                return
    
            if candidate is None:
                with self._lock:
                    if self._stopping:
                        return
    
                    self._available = False
                    self._active_url = ""
                    self._active_candidate = None
    
                if not self.is_stopping():
                    self._notify_status_changed(False, "")
                    logger.info(
                        "[SearXNG] No SearXNG instance detected on "
                        "localhost or LAN; online search disabled."
                    )
                return
    
            if self.is_stopping():
                return
    
            if needs_prompt:
                logger.info(
                    f"[SearXNG] Discovered {candidate.base_url} "
                    f"({candidate.peer_summary()}); prompting user "
                    "via Prompt Overlay."
                )
    
                if not self.is_stopping():
                    self.approval_requested.emit(candidate)
            else:
                self._activate_candidate(candidate, persist=False)
    
        def _on_finished() -> None:
            with self._lock:
                if self._scan_worker is worker:
                    self._scan_worker = None
    
            logger.debug("[SearXNG] Discovery worker finished.")
            try:
                worker.deleteLater()
            except RuntimeError:
                logger.debug(
                    "[SearXNG] Discovery worker was already deleted."
                )
    
        worker.scan_completed.connect(_on_done)
        worker.finished.connect(_on_finished)
    
        # Keep assignment and start atomic with respect to stop().
        with self._lock:
            if self._stopping:
                logger.debug(
                    "[SearXNG] Discovery cancelled before worker start."
                )
                worker.deleteLater()
                return
    
            existing = self._scan_worker
            if existing is not None:
                try:
                    if existing.isRunning():
                        worker.deleteLater()
                        logger.debug(
                            "[SearXNG] Another discovery worker is running."
                        )
                        return
                except RuntimeError:
                    pass
    
            self._scan_worker = worker
    
            try:
                worker.start()
            except Exception:
                self._scan_worker = None
                worker.deleteLater()
                logger.exception(
                    "[SearXNG] Failed to start discovery worker."
                )

    def _activate_candidate(
        self,
        candidate: SearxngCandidate,
        persist: bool = True,
    ) -> None:
        with self._lock:
            if self._stopping:
                logger.debug(
                    "[SearXNG] Ignoring candidate activation during shutdown."
                )
                return
    
            self._available = True
            self._active_url = candidate.base_url
            self._active_candidate = candidate
    
        if persist:
            if self.is_stopping():
                return
    
            settings: Dict[str, Any] = load_settings()
            settings["searxng_enabled"] = True
            settings["searxng_url"] = candidate.base_url
    
            approved: List[str] = list(
                settings.get("searxng_approved_urls", []) or []
            )
            if candidate.base_url not in approved:
                approved.append(candidate.base_url)
    
            denied: List[str] = [
                u
                for u in list(
                    settings.get("searxng_denied_urls", []) or []
                )
                if u != candidate.base_url
            ]
    
            settings["searxng_approved_urls"] = approved
            settings["searxng_denied_urls"] = denied
    
            if self.is_stopping():
                return
    
            # Best-effort shutdown guard. Settings I/O is deliberately
            # performed outside the manager lock.
            save_settings(settings)
    
            if not self.is_stopping():
                settings_notifier.all_settings_reloaded.emit()
    
        if self.is_stopping():
            return
    
        logger.info(
            f"[SearXNG] Online search ENABLED using {candidate.base_url} "
            f"(instance='{candidate.instance_name}', {candidate.peer_summary()})"
        )
        self._notify_status_changed(True, candidate.base_url)

    def apply_user_decision(
        self,
        candidate: SearxngCandidate,
        allowed: bool,
    ) -> None:
        # Records the user's Prompt Overlay Yes/No decision.
        if self.is_stopping():
            logger.debug(
                "[SearXNG] Ignoring user decision during shutdown."
            )
            return
    
        if allowed:
            self._activate_candidate(candidate, persist=True)
            return
    
        with self._lock:
            if self._stopping:
                return
    
            self._available = False
            self._active_url = ""
            self._active_candidate = None
    
        settings: Dict[str, Any] = load_settings()
    
        if self.is_stopping():
            return
    
        settings["searxng_enabled"] = False
        denied: List[str] = list(
            settings.get("searxng_denied_urls", []) or []
        )
    
        if candidate.base_url not in denied:
            denied.append(candidate.base_url)
    
        approved: List[str] = [
            u
            for u in list(
                settings.get("searxng_approved_urls", []) or []
            )
            if u != candidate.base_url
        ]
    
        settings["searxng_denied_urls"] = denied
        settings["searxng_approved_urls"] = approved
    
        if self.is_stopping():
            return
    
        save_settings(settings)
    
        if not self.is_stopping():
            settings_notifier.all_settings_reloaded.emit()
            logger.info(
                f"[SearXNG] User denied SearXNG at {candidate.base_url}; "
                "online search remains disabled."
            )
            self._notify_status_changed(False, "")

    def configure_manual_url(
        self,
        raw_url: str,
        enabled: bool,
    ) -> Tuple[bool, str]:
        if self.is_stopping():
            return False, "SearXNG is shutting down."
    
        clean_url: str = str(raw_url or "").strip().rstrip("/")
    
        if not enabled or not clean_url:
            with self._lock:
                if self._stopping:
                    return False, "SearXNG is shutting down."
    
                self._available = False
                self._active_url = ""
                self._active_candidate = None
    
            self._notify_status_changed(False, "")
            return True, "SearXNG online search disabled."
    
        parsed = urllib.parse.urlparse(
            clean_url if "://" in clean_url else f"http://{clean_url}"
        )
        host: str = str(parsed.hostname or "").strip()
        port: int = int(
            parsed.port or (443 if parsed.scheme == "https" else 80)
        )
    
        if not host:
            return False, f"Invalid SearXNG URL: '{raw_url}'"
    
        cand = validate_searxng_endpoint(host, port, timeout=3.0)
    
        if self.is_stopping():
            return False, "SearXNG is shutting down."
    
        if cand is None:
            with self._lock:
                if self._stopping:
                    return False, "SearXNG is shutting down."
    
                self._available = False
                self._active_url = ""
                self._active_candidate = None
    
            self._notify_status_changed(False, "")
            return (
                False,
                f"Could not validate a SearXNG instance at {host}:{port}.",
            )
    
        peer_map: Dict[str, str] = _collect_mesh_peer_ip_map()
    
        if self.is_stopping():
            return False, "SearXNG is shutting down."
    
        if host in peer_map:
            cand.is_ethorax_peer = True
            cand.ethorax_peer_name = peer_map[host]
    
        if self.is_stopping():
            return False, "SearXNG is shutting down."
    
        self._activate_candidate(cand, persist=True)
    
        if self.is_stopping():
            return False, "SearXNG is shutting down."
    
        return (
            True,
            f"Connected to SearXNG '{cand.instance_name}' at {cand.base_url}.",
        )

    def _enrich_peer_info(self, candidate: SearxngCandidate, peer_map: Dict[str, str]) -> SearxngCandidate:
        if candidate.is_local:
            candidate.is_ethorax_peer = True
            candidate.ethorax_peer_name = "Local Machine"
        elif candidate.host in peer_map:
            candidate.is_ethorax_peer = True
            candidate.ethorax_peer_name = peer_map[candidate.host]
        else:
            candidate.is_ethorax_peer = False
            candidate.ethorax_peer_name = ""
        return candidate

    def _discover_sync(
        self,
        force_prompt: bool = False,
    ) -> Tuple[Optional[SearxngCandidate], bool]:
        # Preserve the original four-stage discovery pipeline.
        start_ts: float = time.time()
    
        if self.is_stopping():
            return None, False
    
        settings: Dict[str, Any] = load_settings()
    
        if self.is_stopping():
            return None, False
    
        saved_url: str = str(
            settings.get("searxng_url", "")
        ).strip().rstrip("/")
        saved_enabled: bool = bool(
            settings.get("searxng_enabled", False)
        )
        approved_urls: Set[str] = set(
            settings.get("searxng_approved_urls", []) or []
        )
        denied_urls: Set[str] = set(
            settings.get("searxng_denied_urls", []) or []
        )
    
        peer_map: Dict[str, str] = _collect_mesh_peer_ip_map()
    
        if self.is_stopping():
            return None, False
    
        # Stage 0: Re-verify explicitly saved and enabled URL.
        if saved_url and saved_enabled and not force_prompt:
            parsed = urllib.parse.urlparse(
                saved_url if "://" in saved_url else f"http://{saved_url}"
            )
    
            if parsed.hostname:
                saved_port: int = int(parsed.port or 8080)
                cand = validate_searxng_endpoint(
                    parsed.hostname,
                    saved_port,
                    timeout=2.2,
                )
    
                if self.is_stopping():
                    return None, False
    
                if cand is not None:
                    self._enrich_peer_info(cand, peer_map)
                    logger.debug(
                        f"[SearXNG] Re-verified configured instance "
                        f"{cand.base_url} in "
                        f"{(time.time() - start_ts) * 1000:.0f}ms"
                    )
                    return cand, False
    
        if self.is_stopping():
            return None, False
    
        # Stage 1: Localhost common ports.
        logger.debug(
            f"[SearXNG] Scanning localhost on ports {SEARXNG_COMMON_PORTS}..."
        )
    
        for port in SEARXNG_COMMON_PORTS:
            if self.is_stopping():
                return None, False
    
            if not _is_tcp_port_open(
                "127.0.0.1",
                port,
                timeout=0.25,
            ):
                continue
    
            if self.is_stopping():
                return None, False
    
            cand = validate_searxng_endpoint(
                "127.0.0.1",
                port,
                timeout=2.0,
            )
    
            if self.is_stopping():
                return None, False
    
            if cand is not None:
                self._enrich_peer_info(cand, peer_map)
    
                if not force_prompt and cand.base_url in denied_urls:
                    logger.debug(
                        "[SearXNG] Skipping previously denied "
                        f"localhost instance {cand.base_url}"
                    )
                    continue
    
                needs_prompt: bool = (
                    force_prompt or cand.base_url not in approved_urls
                )
    
                logger.info(
                    f"[SearXNG] Localhost discovery found {cand.base_url} "
                    f"in {(time.time() - start_ts) * 1000:.0f}ms "
                    f"(needs_prompt={needs_prompt})"
                )
                return cand, needs_prompt
    
        if self.is_stopping():
            return None, False
    
        # Stage 2: Known Ethorax Mesh peers.
        local_ips: Set[str] = set(_get_local_ipv4_addresses())
        mesh_ips: List[str] = [
            ip
            for ip in peer_map.keys()
            if ip not in local_ips and not ip.startswith("127.")
        ]
    
        if self.is_stopping():
            return None, False
    
        if mesh_ips:
            logger.debug(
                f"[SearXNG] Scanning {len(mesh_ips)} Ethorax Mesh "
                "peer host(s) on LAN..."
            )
    
            cand = self._scan_hosts_parallel(
                mesh_ips,
                peer_map,
                denied_urls,
                force_prompt,
            )
    
            if self.is_stopping():
                return None, False
    
            if cand is not None:
                needs_prompt = (
                    force_prompt or cand.base_url not in approved_urls
                )
    
                logger.info(
                    f"[SearXNG] Found SearXNG on Ethorax Mesh peer "
                    f"{cand.base_url} in "
                    f"{(time.time() - start_ts) * 1000:.0f}ms "
                    f"(needs_prompt={needs_prompt})"
                )
                return cand, needs_prompt
    
        if self.is_stopping():
            return None, False
    
        # Stage 3: Active LAN peer discovery.
        from core.mesh.lan_scanner import scan_active_lan_peers
    
        logger.info(
            "[SearXNG] Localhost and known Mesh peers had no SearXNG; "
            "launching icmplib + getmac LAN peer scan..."
        )
    
        active_lan_peers: List[Dict[str, Any]] = scan_active_lan_peers(
            max_subnet_hosts=254,
            icmp_timeout=0.75,
            icmp_count=1,
            cancel_event=self._cancel_event,
        )
    
        if self.is_stopping():
            return None, False
    
        seen_hosts: Set[str] = (
            set(mesh_ips) | local_ips | {"127.0.0.1"}
        )
        lan_targets: List[str] = []
    
        for peer_entry in active_lan_peers:
            if self.is_stopping():
                return None, False
    
            h_str: str = str(peer_entry.get("ip", "")).strip()
    
            if h_str and h_str not in seen_hosts:
                seen_hosts.add(h_str)
                lan_targets.append(h_str)
    
                logger.debug(
                    f"[SearXNG] Queued active LAN peer {h_str} "
                    f"(MAC={peer_entry.get('mac') or 'N/A'}) "
                    f"for SearXNG port probing on {SEARXNG_COMMON_PORTS}."
                )
    
        if self.is_stopping():
            return None, False
    
        if lan_targets:
            logger.info(
                f"[SearXNG] Probing {len(lan_targets)} active LAN peer(s) "
                f"across ports {SEARXNG_COMMON_PORTS}..."
            )
    
            cand = self._scan_hosts_parallel(
                lan_targets,
                peer_map,
                denied_urls,
                force_prompt,
            )
    
            if self.is_stopping():
                return None, False
    
            if cand is not None:
                needs_prompt = (
                    force_prompt or cand.base_url not in approved_urls
                )
    
                logger.info(
                    f"[SearXNG] LAN discovery found {cand.base_url} "
                    f"({cand.peer_summary()}) in "
                    f"{(time.time() - start_ts) * 1000:.0f}ms "
                    f"(needs_prompt={needs_prompt})"
                )
                return cand, needs_prompt
    
        logger.debug(
            f"[SearXNG] Discovery finished in "
            f"{(time.time() - start_ts) * 1000:.0f}ms (none found)."
        )
        return None, False

    def _scan_hosts_parallel(
        self,
        hosts: List[str],
        peer_map: Dict[str, str],
        denied_urls: Set[str],
        force_prompt: bool,
    ) -> Optional[SearxngCandidate]:
        # Running probes are allowed to finish within their own timeouts.
        # Pending futures are cancelled; no executor context-manager wait.
        local_stop: threading.Event = threading.Event()
    
        pairs: List[Tuple[str, int]] = [
            (host, port)
            for port in SEARXNG_COMMON_PORTS
            for host in hosts
        ]
    
        if self.is_stopping():
            return None
    
        def _probe_pair(
            host: str,
            port: int,
        ) -> Optional[SearxngCandidate]:
            if local_stop.is_set() or self.is_stopping():
                return None
    
            base_url: str = f"http://{host}:{port}"
    
            if not force_prompt and base_url in denied_urls:
                return None
    
            if not _is_tcp_port_open(host, port, timeout=0.30):
                return None
    
            if local_stop.is_set() or self.is_stopping():
                return None
    
            cand = validate_searxng_endpoint(
                host,
                port,
                timeout=1.8,
            )
    
            if self.is_stopping():
                return None
    
            if cand is not None:
                enriched = self._enrich_peer_info(cand, peer_map)
                local_stop.set()
                return enriched
    
            return None
    
        max_workers: int = min(48, max(8, len(pairs)))
    
        executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers
        )
        futures = []
    
        try:
            for host, port in pairs:
                if self.is_stopping() or local_stop.is_set():
                    break
    
                futures.append(
                    executor.submit(_probe_pair, host, port)
                )
    
            for future in concurrent.futures.as_completed(futures):
                # local_stop means a probe found a candidate. Do not
                # confuse it with manager cancellation: the candidate
                # future still needs to be collected.
                if self.is_stopping():
                    break
    
                try:
                    result = future.result()
                except Exception:
                    logger.debug(
                        "[SearXNG] Host probe failed.",
                        exc_info=True,
                    )
                    continue
    
                if result is not None:
                    return result
    
            return None
    
        finally:
            if self.is_stopping() or local_stop.is_set():
                for future in futures:
                    if not future.done():
                        future.cancel()
    
            executor.shutdown(
                wait=False,
                cancel_futures=True,
            )

    def search(
        self,
        query: str,
        categories: str = "general",
        max_results: int = 6,
        timeout: float = 15.0,
        time_range: str = "",
    ) -> Dict[str, Any]:
        if self.is_stopping():
            return {
                "status": "error",
                "message": "SearXNG is shutting down.",
            }
    
        clean_query: str = str(query or "").strip()
    
        if not clean_query:
            return {
                "status": "error",
                "message": "Search query cannot be empty.",
            }
    
        base_url: str = self.get_active_url()
    
        if self.is_stopping():
            return {
                "status": "error",
                "message": "SearXNG is shutting down.",
            }
    
        if not self.is_available() or not base_url:
            return {
                "status": "error",
                "message": (
                    "SearXNG online search is not available or not enabled."
                ),
            }
    
        clamped_max: int = max(1, min(12, int(max_results or 6)))
        params: Dict[str, str] = {
            "q": clean_query,
            "format": "json",
        }
    
        if str(categories or "").strip():
            params["categories"] = str(categories).strip()
    
        if str(time_range or "").strip():
            params["time_range"] = str(time_range).strip()
    
        start_ts: float = time.time()
        json_url: str = (
            f"{base_url}/search?{urllib.parse.urlencode(params)}"
        )
    
        headers: Dict[str, str] = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
        }
    
        logger.debug(
            f"[SearXNG] Searching '{clean_query}' via {json_url}"
        )
    
        # Attempt 1: Standard JSON API.
        try:
            if self.is_stopping():
                return {
                    "status": "error",
                    "message": "SearXNG is shutting down.",
                }
    
            req = urllib.request.Request(
                json_url,
                headers=headers,
                method="GET",
            )
    
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_json: Dict[str, Any] = json.loads(
                    resp.read().decode("utf-8", errors="ignore")
                )
    
            if self.is_stopping():
                return {
                    "status": "error",
                    "message": "SearXNG is shutting down.",
                }
    
            raw_results: List[Dict[str, Any]] = list(
                raw_json.get("results", []) or []
            )
            formatted: List[Dict[str, Any]] = []
    
            for item in raw_results[:clamped_max]:
                if self.is_stopping():
                    return {
                        "status": "error",
                        "message": "SearXNG is shutting down.",
                    }
    
                url_val: str = str(item.get("url", "")).strip()
                img_src: str = str(
                    item.get("img_src", "") or ""
                ).strip()
                thumb_src: str = str(
                    item.get("thumbnail_src", "")
                    or item.get("thumbnail", "")
                    or ""
                ).strip()
    
                if not url_val and not img_src:
                    continue
    
                entry: Dict[str, Any] = {
                    "title": (
                        str(item.get("title", "")).strip()
                        or url_val
                        or img_src
                    ),
                    "url": url_val or img_src,
                    "snippet": str(
                        item.get("content", "")
                    ).strip(),
                    "engine": str(
                        item.get("engine", "")
                    ).strip(),
                    "published_date": str(
                        item.get("publishedDate", "") or ""
                    ),
                }
    
                if img_src:
                    entry["img_src"] = img_src
    
                if thumb_src:
                    entry["thumbnail_src"] = thumb_src
    
                formatted.append(entry)
    
            elapsed_ms: float = (
                time.time() - start_ts
            ) * 1000.0
    
            logger.info(
                f"[SearXNG] Query '{clean_query}' returned "
                f"{len(formatted)} JSON result(s) "
                f"in {elapsed_ms:.0f}ms"
            )
    
            return {
                "status": "success",
                "query": clean_query,
                "source": base_url,
                "count": len(formatted),
                "results": formatted,
            }
    
        except urllib.error.HTTPError as http_err:
            logger.warning(
                f"[SearXNG] JSON search returned HTTP "
                f"{http_err.code} on {base_url}; "
                "attempting HTML fallback."
            )
        except Exception as exc:
            logger.warning(
                f"[SearXNG] JSON search failed on {base_url}: "
                f"{exc}; attempting HTML fallback."
            )
    
        # Do not start the fallback request after shutdown.
        if self.is_stopping():
            return {
                "status": "error",
                "message": "SearXNG is shutting down.",
            }
    
        # Attempt 2: HTML /search fallback.
        try:
            html_params: Dict[str, str] = {
                "q": clean_query,
            }
    
            if str(categories or "").strip():
                html_params["categories"] = str(categories).strip()
    
            form_data: bytes = urllib.parse.urlencode(
                html_params
            ).encode("utf-8")
    
            if self.is_stopping():
                return {
                    "status": "error",
                    "message": "SearXNG is shutting down.",
                }
    
            html_req = urllib.request.Request(
                f"{base_url}/search",
                data=form_data,
                headers={
                    "User-Agent": headers["User-Agent"],
                    "Content-Type": (
                        "application/x-www-form-urlencoded"
                    ),
                    "Accept": "text/html,application/xhtml+xml",
                },
                method="POST",
            )
    
            with urllib.request.urlopen(
                html_req,
                timeout=timeout,
            ) as resp:
                html_body: str = resp.read().decode(
                    "utf-8",
                    errors="ignore",
                )
    
            if self.is_stopping():
                return {
                    "status": "error",
                    "message": "SearXNG is shutting down.",
                }
    
            parsed_results: List[Dict[str, str]] = (
                _parse_html_search_results(
                    html_body,
                    clamped_max,
                )
            )
    
            elapsed_ms = (time.time() - start_ts) * 1000.0
    
            logger.info(
                f"[SearXNG] HTML fallback query '{clean_query}' "
                f"returned {len(parsed_results)} result(s) "
                f"in {elapsed_ms:.0f}ms"
            )
    
            return {
                "status": "success",
                "query": clean_query,
                "source": base_url,
                "count": len(parsed_results),
                "results": parsed_results,
            }
    
        except Exception as exc:
            logger.error(
                f"[SearXNG] Search failed for '{clean_query}': {exc}",
                exc_info=True,
            )
            return {
                "status": "error",
                "message": f"SearXNG search failed: {exc}",
            }

    def search_images(
        self,
        query: str,
        max_results: int = 4,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        if self.is_stopping():
            return {
                "status": "error",
                "message": "SearXNG is shutting down.",
            }
    
        clean_query: str = str(query or "").strip()
    
        if not clean_query:
            return {
                "status": "error",
                "message": "Image search query cannot be empty.",
            }
    
        base_url: str = self.get_active_url()
    
        if self.is_stopping():
            return {
                "status": "error",
                "message": "SearXNG is shutting down.",
            }
    
        if not self.is_available() or not base_url:
            return {
                "status": "error",
                "message": (
                    "SearXNG online search is not available or not enabled."
                ),
            }
    
        clamped_max: int = max(1, min(6, int(max_results or 4)))
    
        raw_res: Dict[str, Any] = self.search(
            query=clean_query,
            categories="images",
            max_results=max(clamped_max * 3, 10),
            timeout=timeout,
        )
    
        if self.is_stopping():
            return {
                "status": "error",
                "message": "SearXNG is shutting down.",
            }
    
        if raw_res.get("status") != "success":
            return raw_res
    
        from core.llm.attachments import (
            download_remote_image_to_attachments,
        )
    
        candidates: List[Dict[str, Any]] = list(
            raw_res.get("results", []) or []
        )
        saved_items: List[Dict[str, Any]] = []
        image_paths: List[str] = []
        seen_urls: Set[str] = set()
    
        for item in candidates:
            if self.is_stopping():
                return {
                    "status": "error",
                    "message": "SearXNG is shutting down.",
                }
    
            if len(image_paths) >= clamped_max:
                break
    
            primary_img: str = str(
                item.get("img_src", "") or ""
            ).strip()
            thumb_img: str = str(
                item.get("thumbnail_src", "") or ""
            ).strip()
            page_url: str = str(
                item.get("url", "") or ""
            ).strip()
            title: str = str(
                item.get("title", "") or clean_query
            ).strip()
    
            rel_path: Optional[str] = None
            used_url: str = ""
    
            for candidate_url in (primary_img, thumb_img):
                if self.is_stopping():
                    return {
                        "status": "error",
                        "message": "SearXNG is shutting down.",
                    }
    
                if (
                    not candidate_url
                    or not candidate_url.lower().startswith(
                        ("http://", "https://")
                    )
                ):
                    continue
    
                if candidate_url in seen_urls:
                    continue
    
                seen_urls.add(candidate_url)
    
                if self.is_stopping():
                    return {
                        "status": "error",
                        "message": "SearXNG is shutting down.",
                    }
    
                rel_path = download_remote_image_to_attachments(
                    candidate_url,
                    timeout=min(10.0, timeout),
                )
    
                if rel_path:
                    used_url = candidate_url
                    break
    
            if rel_path:
                image_paths.append(rel_path)
                saved_items.append({
                    "title": title,
                    "image_path": rel_path,
                    "image_url": used_url,
                    "source_url": page_url,
                    "engine": str(
                        item.get("engine", "") or ""
                    ),
                })
    
        if self.is_stopping():
            return {
                "status": "error",
                "message": "SearXNG is shutting down.",
            }
    
        if not image_paths:
            return {
                "status": "error",
                "query": clean_query,
                "message": (
                    "SearXNG returned results, but no downloadable "
                    "image files could be verified."
                ),
                "results": candidates[:clamped_max],
            }
    
        logger.info(
            f"[SearXNG] Image search '{clean_query}' downloaded "
            f"{len(image_paths)} verified image(s)."
        )
    
        return {
            "status": "success",
            "query": clean_query,
            "source": base_url,
            "count": len(image_paths),
            "image_paths": image_paths,
            "results": saved_items,
            "note": (
                "Downloaded images are automatically rendered inline "
                "as thumbnails in the Ethorax chat UI."
            ),
        }


# Global singleton SearXNG discovery and search manager
searxng_manager: SearxngManager = SearxngManager()
