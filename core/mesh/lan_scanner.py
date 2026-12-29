from __future__ import annotations
import ipaddress
import socket
import time
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Any, Dict, List, Optional, Set, cast
from core.logger import logger


# Allowed private RFC1918 LAN and CGNAT/Tailscale IPv4 networks
ALLOWED_LAN_NETWORKS: List[ipaddress.IPv4Network] = [
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("100.64.0.0/10"),
]

# Backward-compatible alias used by Mesh discovery modules
ALLOWED_DISCOVERY_NETWORKS: List[ipaddress.IPv4Network] = ALLOWED_LAN_NETWORKS


_ICMP_PERMISSION_LOCK = threading.Lock()
_ICMP_UNPRIVILEGED_AVAILABLE: Optional[bool] = None


def _unprivileged_icmp_available() -> bool:
    """Check and cache whether this process can create unprivileged ICMP sockets."""
    global _ICMP_UNPRIVILEGED_AVAILABLE

    with _ICMP_PERMISSION_LOCK:
        if _ICMP_UNPRIVILEGED_AVAILABLE is not None:
            return _ICMP_UNPRIVILEGED_AVAILABLE

        from importlib import import_module

        sockets_module = import_module("icmplib.sockets")
        socket_type = getattr(sockets_module, "ICMPv4Socket")
        probe = None

        try:
            probe = socket_type(address=None, privileged=False)
        except Exception as exc:
            if exc.__class__.__name__ != "SocketPermissionError":
                raise

            _ICMP_UNPRIVILEGED_AVAILABLE = False
            logger.warning(
                "[LANScanner] Unprivileged ICMP is unavailable on this "
                "system (%s). ICMP discovery will be skipped for this "
                "process; continuing with getmac.",
                exc,
            )
        else:
            _ICMP_UNPRIVILEGED_AVAILABLE = True
            logger.info(
                "[LANScanner] Unprivileged ICMP socket permission confirmed."
            )
        finally:
            if probe is not None:
                probe.close()

        return bool(_ICMP_UNPRIVILEGED_AVAILABLE)



def is_private_lan_or_tailscale_ip(ip_str: str) -> bool:
    # Restricts discovery strictly to RFC1918 private LAN and CGNAT/Tailscale IPv4 ranges
    try:
        addr = ipaddress.ip_address(str(ip_str or "").strip())
        if not isinstance(addr, ipaddress.IPv4Address):
            return False
        if addr.is_loopback or addr.is_multicast or addr.is_unspecified or addr.is_link_local:
            return False
        return any(addr in net for net in ALLOWED_LAN_NETWORKS)
    except ValueError:
        return False


def get_local_lan_ips() -> List[str]:
    # Collects local non-loopback private/Tailscale IPv4 addresses bound to active interfaces
    found: Set[str] = set()
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("10.255.255.255", 1))
            primary_ip: str = str(sock.getsockname()[0])
            if is_private_lan_or_tailscale_ip(primary_ip):
                found.add(primary_ip)
        finally:
            sock.close()
    except Exception as exc:
        logger.debug(f"[LANScanner] UDP route probe for primary local IP skipped: {exc}")

    try:
        hostname: str = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip_val: str = str(info[4][0])
            if is_private_lan_or_tailscale_ip(ip_val):
                found.add(ip_val)
    except Exception as exc:
        logger.debug(f"[LANScanner] Hostname IPv4 resolution fallback skipped: {exc}")

    sorted_ips: List[str] = sorted(found)
    logger.debug(f"[LANScanner] Local active private/Tailscale IPv4 interface(s): {sorted_ips}")
    return sorted_ips


def _enumerate_local_subnet_hosts(
    local_ips: List[str],
    max_subnet_hosts: int = 254,
) -> List[str]:
    # Expands each active local private interface into its /24 peer host targets
    local_set: Set[str] = set(local_ips)
    targets: List[str] = []
    seen: Set[str] = set(local_set)

    for local_ip in local_ips:
        try:
            net = ipaddress.ip_network(f"{local_ip}/24", strict=False)
            added: int = 0
            for host_obj in net.hosts():
                host_str: str = str(host_obj)
                if host_str in seen:
                    continue
                if not is_private_lan_or_tailscale_ip(host_str):
                    continue
                seen.add(host_str)
                targets.append(host_str)
                added += 1
                if added >= max_subnet_hosts:
                    break
            logger.debug(f"[LANScanner] Enumerated {added} candidate host(s) in subnet {net}")
        except Exception as exc:
            logger.debug(f"[LANScanner] Failed to enumerate /24 subnet for {local_ip}: {exc}")

    return targets


def _resolve_mac_for_ip(ip_addr: str) -> str:
    # Resolves MAC address for an IP using cross-platform getmac without raw sockets or regex parsing
    try:
        from getmac import get_mac_address

        mac_val: Optional[str] = get_mac_address(ip=ip_addr)
        clean_mac: str = str(mac_val or "").strip().lower()
        if clean_mac and clean_mac not in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
            return clean_mac
        return ""
    except ImportError:
        from core.dependencies import notify_missing_dependency

        notify_missing_dependency("getmac", feature_name="LAN peer MAC resolution")
        logger.warning(
            "[LANScanner] 'getmac' package is not installed; MAC resolution skipped. "
            "Install via: pip install getmac"
        )
        return ""
    except Exception as exc:
        logger.debug(f"[LANScanner] getmac lookup failed for {ip_addr}: {exc}")
        return ""


def scan_active_lan_peers(
    extra_candidate_ips: Optional[List[str]] = None,
    max_subnet_hosts: int = 254,
    icmp_timeout: float = 0.8,
    icmp_count: int = 1,
    cancel_event: Optional[threading.Event] = None,
) -> List[Dict[str, Any]]:
    # Discovers active LAN peers (IP + MAC) via unprivileged icmplib multiping and getmac
    scan_start: float = time.time()

    if cancel_event is not None and cancel_event.is_set():
        logger.info("[LANScanner] Scan cancelled before local network discovery.")
        return []

    local_ips: List[str] = get_local_lan_ips()
    local_set: Set[str] = set(local_ips)
    subnet_targets: List[str] = _enumerate_local_subnet_hosts(local_ips, max_subnet_hosts=max_subnet_hosts)

    ordered_targets: List[str] = []
    seen_targets: Set[str] = set(local_set)
    for extra_ip in list(extra_candidate_ips or []):
        clean_extra: str = str(extra_ip or "").strip()
        if clean_extra and clean_extra not in seen_targets and is_private_lan_or_tailscale_ip(clean_extra):
            seen_targets.add(clean_extra)
            ordered_targets.append(clean_extra)

    for subnet_ip in subnet_targets:
        if subnet_ip not in seen_targets:
            seen_targets.add(subnet_ip)
            ordered_targets.append(subnet_ip)

    if cancel_event is not None and cancel_event.is_set():
        logger.info("[LANScanner] Scan cancelled during candidate preparation.")
        return []

    if not ordered_targets:
        logger.info("[LANScanner] No candidate private LAN hosts available to scan.")
        return []

    logger.info(
        f"[LANScanner] Starting unprivileged ARP-like LAN scan across {len(ordered_targets)} host(s) "
        f"(local_ips={local_ips}, icmp_timeout={icmp_timeout}s, count={icmp_count})..."
    )

    alive_entries: Dict[str, Dict[str, Any]] = {}
    icmp_used: bool = False

    # Stage 1: Unprivileged ICMP sweep via icmplib (privileged=False) populates OS neighbor cache and finds live IPs
    if cancel_event is not None and cancel_event.is_set():
        logger.info("[LANScanner] Scan cancelled before ICMP discovery.")
        return []

    try:
        from icmplib import multiping

        if not _unprivileged_icmp_available():
            logger.debug(
                "[LANScanner] Skipping ICMP sweep because unprivileged "
                "ICMP socket permission is unavailable."
            )
        else:
            icmp_start: float = time.time()
            logger.debug(
                f"[LANScanner] Running icmplib.multiping(privileged=False) on {len(ordered_targets)} host(s)..."
            )
            hosts = multiping(
                ordered_targets,
                count=max(1, int(icmp_count)),
                interval=0.1,
                timeout=cast(int, icmp_timeout),
                concurrent_tasks=64,
                privileged=False,
            )

            if cancel_event is not None and cancel_event.is_set():
                logger.info(
                    "[LANScanner] Scan cancelled after ICMP discovery; "
                    "discarding ICMP results."
                )
                return []

            icmp_used = True
            icmp_ms: float = (time.time() - icmp_start) * 1000.0
            for host_res in hosts:
                if getattr(host_res, "is_alive", False):
                    ip_val: str = str(getattr(host_res, "address", "")).strip()
                    rtt_val: float = float(getattr(host_res, "avg_rtt", 0.0) or 0.0)
                    if ip_val:
                        alive_entries[ip_val] = {
                            "ip": ip_val,
                            "mac": "",
                            "rtt_ms": round(rtt_val, 2),
                            "icmp_alive": True,
                        }
            logger.info(
                f"[LANScanner] icmplib sweep finished in {icmp_ms:.0f}ms: "
                f"{len(alive_entries)}/{len(ordered_targets)} host(s) responded to ICMP."
            )
    except ImportError:
        from core.dependencies import notify_missing_dependency

        notify_missing_dependency("icmplib", feature_name="Unprivileged LAN peer discovery")
        logger.warning(
            "[LANScanner] 'icmplib' is not installed; install via 'pip install icmplib'. "
            "Falling back to getmac neighbor discovery."
        )
    except Exception as exc:
        logger.warning(
            f"[LANScanner] icmplib.multiping(privileged=False) encountered an error ({exc}); "
            "continuing with getmac resolution."
        )

    # Stage 2: Resolve MAC addresses via getmac for alive hosts (and neighbor check for hosts that block ICMP)
    if cancel_event is not None and cancel_event.is_set():
        logger.info("[LANScanner] Scan cancelled before MAC resolution.")
        return []

    mac_start: float = time.time()
    mac_targets: List[str] = list(alive_entries.keys())
    if not icmp_used:
        mac_targets = list(ordered_targets)
    else:
        for ip_candidate in ordered_targets:
            if ip_candidate not in alive_entries:
                mac_targets.append(ip_candidate)

    logger.debug(f"[LANScanner] Resolving MAC addresses via getmac for {len(mac_targets)} candidate IP(s)...")

    getmac_available: bool = True
    try:
        from getmac import get_mac_address

        def _lookup_pair(ip_addr: str) -> Optional[Dict[str, Any]]:
            try:
                raw_mac: Optional[str] = get_mac_address(ip=ip_addr)
                clean_mac: str = str(raw_mac or "").strip().lower()
                if clean_mac and clean_mac not in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
                    return {"ip": ip_addr, "mac": clean_mac}
            except Exception as exc:
                logger.debug(f"[LANScanner] getmac error on {ip_addr}: {exc}")
            return None

        max_workers: int = min(32, max(4, len(mac_targets)))
        pool = ThreadPoolExecutor(max_workers=max_workers)
        futures = [
            pool.submit(_lookup_pair, ip_addr)
            for ip_addr in mac_targets
        ]
        pending = set(futures)
        cancelled = False

        try:
            while pending:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    logger.info(
                        "[LANScanner] Cancellation detected during MAC resolution; "
                        "cancelling pending lookups."
                    )
                    break

                completed, pending = wait(
                    pending,
                    timeout=0.1,
                    return_when=FIRST_COMPLETED,
                )

                for fut in completed:
                    if fut.cancelled():
                        continue

                    res = fut.result()
                    if res is not None:
                        ip_key: str = res["ip"]
                        mac_val: str = res["mac"]
                        if ip_key in alive_entries:
                            alive_entries[ip_key]["mac"] = mac_val
                        else:
                            alive_entries[ip_key] = {
                                "ip": ip_key,
                                "mac": mac_val,
                                "rtt_ms": None,
                                "icmp_alive": False,
                            }
        finally:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True

            if cancelled:
                for fut in pending:
                    fut.cancel()

            # Running getmac calls cannot be forcibly terminated. Do not block
            # the caller waiting for them after cancellation.
            pool.shutdown(
                wait=not cancelled,
                cancel_futures=cancelled,
            )

        if cancelled:
            logger.info(
                "[LANScanner] MAC resolution cancelled; "
                "discarding partial discovery results."
            )
            return []
    except ImportError:
        getmac_available = False
        from core.dependencies import notify_missing_dependency

        notify_missing_dependency("getmac", feature_name="LAN peer MAC resolution")
        logger.warning(
            "[LANScanner] 'getmac' is not installed; MAC addresses will be omitted. "
            "Install via: pip install getmac"
        )
    except Exception as exc:
        logger.warning(f"[LANScanner] getmac batch resolution failed: {exc}")

    if cancel_event is not None and cancel_event.is_set():
        logger.info("[LANScanner] Scan cancelled after MAC resolution.")
        return []

    mac_ms: float = (time.time() - mac_start) * 1000.0
    if getmac_available:
        mac_count: int = sum(1 for entry in alive_entries.values() if entry.get("mac"))
        logger.debug(
            f"[LANScanner] getmac resolution finished in {mac_ms:.0f}ms "
            f"({mac_count} peer(s) resolved with MAC address)."
        )

    active_peers: List[Dict[str, Any]] = sorted(
        alive_entries.values(),
        key=lambda item: tuple(int(part) for part in str(item["ip"]).split(".")),
    )

    total_ms: float = (time.time() - scan_start) * 1000.0
    logger.info(
        f"[LANScanner] Active LAN scan complete in {total_ms:.0f}ms: "
        f"found {len(active_peers)} active peer(s)."
    )
    for peer in active_peers:
        logger.debug(
            f"[LANScanner] Active LAN peer -> IP={peer['ip']}, "
            f"MAC={peer['mac'] or 'N/A'}, ICMP_alive={peer['icmp_alive']}, RTT={peer['rtt_ms']}ms"
        )

    return active_peers
