from __future__ import annotations
# Package facade re-exporting all Peer-to-Peer Mesh components for seamless `from core.mesh import ...`
from core.mesh.crypto import (
    CRYPTO_AVAILABLE,
    decrypt_aes_gcm,
    derive_pairing_key,
    encrypt_aes_gcm,
)
from core.mesh.lan_scanner import (
    ALLOWED_DISCOVERY_NETWORKS,
    ALLOWED_LAN_NETWORKS,
    get_local_lan_ips,
    is_private_lan_or_tailscale_ip,
    scan_active_lan_peers,
)
from core.mesh.manager import (
    BASE_DIR,
    MESH_DIR,
    PAIRED_PEERS_PATH,
    MeshManager,
    mesh_manager,
)
from core.mesh.network import (
    MESH_PORT_POOL,
    _MeshHTTPServer,
    _MeshRequestHandler,
    harvest_lan_candidate_ips,
    http_post_json,
)
from core.mesh.pairing import MeshPairingMixin
from core.mesh.rpc import MeshRpcMixin
from core.mesh.workers import (
    MeshPairWorker,
    MeshRpcWorker,
    MeshScanWorker,
)

__all__ = [
    "BASE_DIR",
    "MESH_DIR",
    "PAIRED_PEERS_PATH",
    "MESH_PORT_POOL",
    "ALLOWED_LAN_NETWORKS",
    "ALLOWED_DISCOVERY_NETWORKS",
    "CRYPTO_AVAILABLE",
    "is_private_lan_or_tailscale_ip",
    "get_local_lan_ips",
    "scan_active_lan_peers",
    "harvest_lan_candidate_ips",
    "http_post_json",
    "derive_pairing_key",
    "encrypt_aes_gcm",
    "decrypt_aes_gcm",
    "_MeshHTTPServer",
    "_MeshRequestHandler",
    "MeshScanWorker",
    "MeshPairWorker",
    "MeshRpcWorker",
    "MeshPairingMixin",
    "MeshRpcMixin",
    "MeshManager",
    "mesh_manager",
]
