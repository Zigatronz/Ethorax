from __future__ import annotations
from typing import TYPE_CHECKING, Any, Dict, List, Optional
from PySide6.QtCore import QObject, QThread, Signal

if TYPE_CHECKING:
    from core.mesh.manager import MeshManager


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
