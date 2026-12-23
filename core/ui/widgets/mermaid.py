from __future__ import annotations
import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional
from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QFrame, QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget
from core.llm.attachments import BASE_DIR
from core.llm.mermaid_fixer import fix_mermaid_blocks
from core.theme import get_colors
from core.ui.widgets.code_block import CodeBlockWidget


def _find_mermaid_cli() -> Optional[str]:
    # Locates mmdc or mermaidx CLI binary in PATH for SVG diagram rendering
    for cmd in ("mmdc", "mmdc.cmd", "mermaidx", "mermaidx.cmd"):
        found: Optional[str] = shutil.which(cmd)
        if found:
            return found
    return None


class _MermaidRenderWorker(QThread):
    render_finished: Signal = Signal(bool, str, str)

    def __init__(self, mermaid_code: str, cache_png_path: Path, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._code: str = mermaid_code
        self._png_path: Path = cache_png_path

    def run(self) -> None:
        cli_bin: Optional[str] = shutil.which("mmdc") or shutil.which("mermaidx")
        if not cli_bin:
            self.render_finished.emit(
                False,
                "",
                "Mermaid CLI (mmdc) not found. Install it with: npm install -g @mermaid-js/mermaid-cli",
            )
            return

        if self._png_path.is_file() and self._png_path.stat().st_size > 20:
            self.render_finished.emit(True, str(self._png_path), "")
            return

        self._png_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(prefix="ethorax_mermaid_") as tmp_dir:
                in_mmd: Path = Path(tmp_dir) / "diagram.mmd"
                in_mmd.write_text(self._code, encoding="utf-8")

                cmd: List[str] = [
                    cli_bin,
                    "-i",
                    str(in_mmd),
                    "-o",
                    str(self._png_path),
                    "-e",
                    "png",
                    "-b",
                    "transparent",
                    "-s",
                    "2",
                ]

                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=25,
                )

                if (
                    proc.returncode == 0
                    and self._png_path.is_file()
                    and self._png_path.stat().st_size > 20
                ):
                    self.render_finished.emit(True, str(self._png_path), "")
                    return

                err_msg: str = (
                    proc.stderr
                    or proc.stdout
                    or f"exit code {proc.returncode}"
                ).strip()
                self.render_finished.emit(False, "", err_msg)

        except subprocess.TimeoutExpired:
            self.render_finished.emit(False, "", "Mermaid rendering timed out.")
        except Exception as exc:
            self.render_finished.emit(False, "", str(exc))


_ACTIVE_RENDER_WORKERS: set[_MermaidRenderWorker] = set()


def _release_render_worker(worker: _MermaidRenderWorker) -> None:
    _ACTIVE_RENDER_WORKERS.discard(worker)


class MermaidDiagramWidget(QFrame):
    # Renders Mermaid diagrams using mmdc/mermaidx -> PNG -> QGraphicsPixmapItem inside a zoomable QGraphicsView
    size_changed: Signal = Signal()

    def __init__(
        self,
        mermaid_code: str,
        max_width: int = 520,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._raw_code: str = fix_mermaid_blocks(f"```mermaid\n{mermaid_code.strip()}\n```")
        inner_m = re.search(r"```mermaid\s*\n([\s\S]*?)```", self._raw_code)
        self._mermaid_source: str = inner_m.group(1).strip() if inner_m is not None else mermaid_code.strip()
        self._max_width: int = max(240, int(max_width))
        self._png_path: str = ""
        self._zoom: float = 1.0
        self._worker: Optional[_MermaidRenderWorker] = None
        self._show_source: bool = False

        self.setObjectName("mermaidDiagramCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._hdr: QFrame = QFrame(self)
        self._hdr.setObjectName("mermaidCardHdr")
        hdr_row: QHBoxLayout = QHBoxLayout(self._hdr)
        hdr_row.setContentsMargins(10, 5, 8, 5)
        hdr_row.setSpacing(6)

        self._title_lbl: QLabel = QLabel("Mermaid Diagram", self._hdr)
        hdr_row.addWidget(self._title_lbl)
        hdr_row.addStretch()

        self._btn_zoom_out: QPushButton = QPushButton("-", self._hdr)
        self._btn_zoom_out.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_zoom_out.clicked.connect(lambda: self._scale_view(1.0 / 1.2))
        hdr_row.addWidget(self._btn_zoom_out)

        self._btn_fit: QPushButton = QPushButton("Fit", self._hdr)
        self._btn_fit.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_fit.clicked.connect(self._fit_view)
        hdr_row.addWidget(self._btn_fit)

        self._btn_zoom_in: QPushButton = QPushButton("+", self._hdr)
        self._btn_zoom_in.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_zoom_in.clicked.connect(lambda: self._scale_view(1.2))
        hdr_row.addWidget(self._btn_zoom_in)

        self._btn_source: QPushButton = QPushButton("Code", self._hdr)
        self._btn_source.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_source.clicked.connect(self._toggle_source)
        hdr_row.addWidget(self._btn_source)

        self._btn_copy: QPushButton = QPushButton("Copy", self._hdr)
        self._btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_copy.clicked.connect(self._copy_source)
        hdr_row.addWidget(self._btn_copy)
        layout.addWidget(self._hdr)

        self._status_lbl: QLabel = QLabel("Rendering Mermaid diagram...", self)
        self._status_lbl.setWordWrap(True)
        layout.addWidget(self._status_lbl)

        self._scene: QGraphicsScene = QGraphicsScene(self)
        self._view: QGraphicsView = QGraphicsView(self._scene, self)
        self._view.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._view.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self._view.setFrameShape(QFrame.Shape.NoFrame)
        self._view.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self._view.setFixedHeight(260)
        self._view.setVisible(False)
        layout.addWidget(self._view)

        self._source_widget: CodeBlockWidget = CodeBlockWidget(self._mermaid_source, language="mermaid", collapsed_lines=5, parent=self)
        self._source_widget.setVisible(False)
        self._source_widget.size_changed.connect(self.size_changed.emit)
        layout.addWidget(self._source_widget)

        self.refresh_theme()
        self._start_render()

    def _start_render(self) -> None:
        digest: str = hashlib.sha256(self._mermaid_source.encode("utf-8")).hexdigest()[:24]
        cache_png: Path = BASE_DIR / "userdata" / "cache" / "mermaid" / f"diagram_{digest}.png"
        if cache_png.is_file() and cache_png.stat().st_size > 20:
            self._on_render_finished(True, str(cache_png), "")
            return

        worker: _MermaidRenderWorker = _MermaidRenderWorker(self._mermaid_source, cache_png)
        self._worker = worker
        _ACTIVE_RENDER_WORKERS.add(worker)
        worker.render_finished.connect(self._on_render_finished)
        worker.finished.connect(lambda worker=worker: _release_render_worker(worker))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_render_finished(self, ok: bool, png_path: str, error_msg: str) -> None:
        self._worker = None
        if ok and png_path:
            try:
                self._scene.clear()
                pixmap: QPixmap = QPixmap(png_path)
                if pixmap.isNull():
                    raise RuntimeError("Qt could not load the rendered PNG image.")

                pixmap_item: QGraphicsPixmapItem = QGraphicsPixmapItem(pixmap)
                self._scene.addItem(pixmap_item)
                bounds = pixmap_item.boundingRect()
                if bounds.isValid() and not bounds.isEmpty():
                    self._scene.setSceneRect(bounds)
                    target_h: int = max(180, min(420, int(bounds.height() + 28)))
                    self._view.setFixedHeight(target_h)
                self._png_path = png_path
                self._status_lbl.setVisible(False)
                self._view.setVisible(not self._show_source)
                QTimer.singleShot(0, self._fit_view)
                self.size_changed.emit()
                return
            except Exception as exc:
                error_msg = f"PNG display error: {exc}"

        self._view.setVisible(False)
        self._status_lbl.setText(f"Diagram preview unavailable: {error_msg}")
        self._status_lbl.setVisible(True)
        self._source_widget.setVisible(True)
        self._show_source = True
        self.size_changed.emit()

    def _fit_view(self) -> None:
        if not self._view.isVisible() or self._scene.sceneRect().isEmpty():
            return
        self._view.resetTransform()
        self._view.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self._zoom = 1.0

    def _scale_view(self, factor: float) -> None:
        if not self._view.isVisible():
            return
        self._zoom = max(0.25, min(5.0, self._zoom * factor))
        self._view.scale(factor, factor)

    def _toggle_source(self) -> None:
        self._show_source = not self._show_source
        self._source_widget.setVisible(self._show_source)
        if self._png_path:
            self._view.setVisible(not self._show_source)
        self.size_changed.emit()

    def _copy_source(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._mermaid_source)
        self._btn_copy.setText("Copied!")
        QTimer.singleShot(1400, self._restore_copy_label)

    def _restore_copy_label(self) -> None:
        try:
            self._btn_copy.setText("Copy")
        except RuntimeError:
            return

    def set_max_width(self, max_w: int) -> None:
        self._max_width = max(220, int(max_w))
        if self._view.isVisible():
            QTimer.singleShot(0, self._fit_view)

    def refresh_theme(self) -> None:
        from core.theme import get_colors

        c = get_colors()
        self.setStyleSheet(
            f"""
            QFrame#mermaidDiagramCard {{
                background-color: {c['bg_canvas']};
                border: 1px solid {c['border']};
                border-radius: 8px;
            }}
            QFrame#mermaidCardHdr {{
                background-color: {c['bg_surface']};
                border-bottom: 1px solid {c['border_subtle']};
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
            }}
            """
        )
        self._title_lbl.setStyleSheet(
            f"color: {c['accent_bright']}; font-family: monospace; font-size: 11px; font-weight: 700; background: transparent; border: none;"
        )
        btn_style: str = (
            f"QPushButton {{ background-color: {c['bg_elevated']}; color: {c['text_primary']}; "
            f"border: 1px solid {c['border']}; border-radius: 5px; padding: 2px 7px; font-size: 10px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {c['accent_muted']}; border-color: {c['accent']}; }}"
        )
        for btn in (self._btn_zoom_out, self._btn_fit, self._btn_zoom_in, self._btn_source, self._btn_copy):
            btn.setStyleSheet(btn_style)
        self._status_lbl.setStyleSheet(
            f"color: {c['text_muted']}; font-size: 11px; padding: 8px 10px; background: transparent; border: none;"
        )
        self._view.setStyleSheet("QGraphicsView { background: #ffffff; border: none; border-radius: 6px; }")
        self._source_widget.refresh_theme()
