from __future__ import annotations
import json
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple
from core.logger import logger
from core.mesh.lan_scanner import scan_active_lan_peers

if TYPE_CHECKING:
    from core.mesh.manager import MeshManager


# Primary and fallback port pool for Peer-to-Peer Mesh HTTP server
MESH_PORT_POOL: List[int] = [11435, 11436, 11437, 11438]


def harvest_lan_candidate_ips(max_subnet_hosts: int = 254) -> List[str]:
    # Discovers active LAN peer IPs via unprivileged icmplib + getmac (no raw sockets or arp regex)
    peers: List[Dict[str, Any]] = scan_active_lan_peers(max_subnet_hosts=max_subnet_hosts)
    return [str(p["ip"]) for p in peers if p.get("ip")]


def http_post_json(url: str, payload: Dict[str, Any], timeout: float = 10.0) -> Dict[str, Any]:
    # Sends a JSON POST request and returns the parsed JSON response dictionary
    raw: bytes = json.dumps(payload).encode("utf-8")
    req: urllib.request.Request = urllib.request.Request(
        url,
        data=raw,
        headers={"Content-Type": "application/json", "User-Agent": "Ethorax-Mesh/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return dict(json.loads(resp.read().decode("utf-8")))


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
            if length <= 0 or length > 16_000_000:
                return None
            raw: bytes = self.rfile.read(length)
            return dict(json.loads(raw.decode("utf-8")))
        except Exception:
            return None

    def do_GET(self) -> None:
        manager: MeshManager = self.server.mesh_manager  # type: ignore[attr-defined]
        if self.path == "/ping" or self.path.startswith("/ping?"):
            client_ip: str = str(self.client_address[0])
            response: Dict[str, Any] = manager.handle_ping(client_ip)
            self._send_json(200, response)
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        manager: MeshManager = self.server.mesh_manager  # type: ignore[attr-defined]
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
