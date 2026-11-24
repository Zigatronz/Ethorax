from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import time

try:
    # PyMuPDF renderer
    import fitz
    HAS_FITZ = True
except ImportError:
    fitz = None
    HAS_FITZ = False

GS_BIN = shutil.which("gs") or shutil.which("gswin64c") or shutil.which("gswin32c")
PDFTOPPM_BIN = shutil.which("pdftoppm")
_NO_WINDOW_FLAGS: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def get_pdf_engine_name():
    if HAS_FITZ:
        return "PyMuPDF (fitz)"
    if PDFTOPPM_BIN:
        return "Poppler (pdftoppm)"
    if GS_BIN:
        return "Ghostscript (gs)"
    return None


def _count_pdf_pages_gs(pdf_path):
    if not GS_BIN:
        return 0
    try:
        escaped = str(pdf_path).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ps_cmd = f"({escaped}) (r) file runpdfbegin pdfpagecount = quit"
        proc = subprocess.run(
            [GS_BIN, "-q", "-dNODISPLAY", "-dNOSAFER", "-c", ps_cmd],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=_NO_WINDOW_FLAGS,
        )
        if proc.returncode == 0:
            for tok in proc.stdout.strip().splitlines()[::-1]:
                tok = tok.strip()
                if tok.isdigit():
                    return int(tok)
    except Exception as exc:
        _ = exc
    return 0


def convert_pdf_to_pngs(pdf_path, dpi=300, progress_callback=None):
    """
    Converts a PDF file to high-resolution PNG images (300 DPI by default).
    Input:  /parent/notes.pdf
    Output: /parent/notes/<page_number>.png  (1.png, 2.png, ...)
    Uses PyMuPDF (fitz) when available (matching page.get_pixmap(dpi=300)),
    with automatic Poppler (pdftoppm) or Ghostscript (gs) fallback.
    """
    t0 = time.perf_counter()
    raw = str(pdf_path or "").strip().strip('"').strip("'")
    if not raw or not os.path.exists(raw) or not os.path.isfile(raw):
        return {
            "status": "error",
            "name": os.path.basename(raw) or "PDF",
            "message": f"PDF file not found on disk: {raw}",
        }

    src_path = Path(raw).resolve()
    if src_path.suffix.lower() != ".pdf":
        return {
            "status": "error",
            "name": src_path.name,
            "message": f"Not a PDF file: {src_path.name}",
        }

    target_dir = src_path.parent / src_path.stem
    target_dir.mkdir(parents=True, exist_ok=True)

    engine = get_pdf_engine_name()
    if not engine:
        try:
            from core.dependencies import notify_missing_dependency

            notify_missing_dependency("PyMuPDF", "MediaForge Studio PDF to PNG")
        except Exception as dep_exc:
            _ = dep_exc
        return {
            "status": "error",
            "name": src_path.name,
            "message": "No PDF renderer found. Install PyMuPDF (`pip install PyMuPDF`) or Ghostscript (`gs`).",
        }

    generated_pages = []

    if HAS_FITZ:
        doc = None
        try:
            doc = fitz.open(str(src_path))
            total_pages = len(doc)
            if total_pages <= 0:
                return {
                    "status": "error",
                    "name": src_path.name,
                    "message": "PDF contains 0 pages.",
                }
            for page_index in range(total_pages):
                page = doc[page_index]
                pix = page.get_pixmap(dpi=dpi)
                page_num = page_index + 1
                out_path = target_dir / f"{page_num}.png"
                pix.save(str(out_path))
                generated_pages.append({
                    "page": page_num,
                    "name": out_path.name,
                    "path": str(out_path),
                    "width": pix.width,
                    "height": pix.height,
                    "size": out_path.stat().st_size if out_path.exists() else 0,
                })
                if progress_callback:
                    progress_callback(page_num, total_pages)
        except Exception as exc:
            return {
                "status": "error",
                "name": src_path.name,
                "message": f"PyMuPDF failed: {exc}",
            }
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception as exc:
                    _ = exc

    elif PDFTOPPM_BIN:
        try:
            prefix = target_dir / "_page"
            proc = subprocess.run(
                [PDFTOPPM_BIN, "-png", "-r", str(dpi), str(src_path), str(prefix)],
                capture_output=True,
                text=True,
                timeout=300,
                creationflags=_NO_WINDOW_FLAGS,
            )
            if proc.returncode != 0:
                return {
                    "status": "error",
                    "name": src_path.name,
                    "message": proc.stderr.strip() or "pdftoppm conversion failed.",
                }
            produced = sorted(
                target_dir.glob("_page-*.png"),
                key=lambda p: int(p.stem.rsplit("-", 1)[-1]) if p.stem.rsplit("-", 1)[-1].isdigit() else 0,
            )
            total_pages = len(produced)
            for idx, tmp_file in enumerate(produced, start=1):
                final_path = target_dir / f"{idx}.png"
                if final_path.exists():
                    final_path.unlink()
                tmp_file.rename(final_path)
                generated_pages.append({
                    "page": idx,
                    "name": final_path.name,
                    "path": str(final_path),
                    "size": final_path.stat().st_size if final_path.exists() else 0,
                })
                if progress_callback:
                    progress_callback(idx, total_pages)
        except Exception as exc:
            return {
                "status": "error",
                "name": src_path.name,
                "message": f"pdftoppm failed: {exc}",
            }

    else:
        # Ghostscript fallback (renders <target_dir>/%d.png at 300 DPI)
        total_pages = _count_pdf_pages_gs(src_path)
        # Clear any pre-existing numbered PNGs only? No, overwrite directly via %d.png
        out_pattern = str(target_dir / "%d.png")
        try:
            proc = subprocess.Popen(
                [
                    GS_BIN,
                    "-dNOPAUSE",
                    "-dBATCH",
                    "-dQUIET",
                    "-dSAFER",
                    "-sDEVICE=png16m",
                    f"-r{dpi}",
                    f"-sOutputFile={out_pattern}",
                    str(src_path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=_NO_WINDOW_FLAGS,
            )

            last_seen = 0
            while proc.poll() is None:
                if total_pages > 0 and progress_callback:
                    current_count = sum(
                        1 for f in target_dir.iterdir()
                        if f.suffix.lower() == ".png" and f.stem.isdigit()
                    )
                    if current_count > last_seen:
                        last_seen = current_count
                        progress_callback(min(current_count, total_pages), total_pages)
                time.sleep(0.15)

            _, stderr = proc.communicate()
            if proc.returncode != 0:
                return {
                    "status": "error",
                    "name": src_path.name,
                    "message": (stderr or "").strip() or f"Ghostscript exited with code {proc.returncode}",
                }

            numbered = sorted(
                (
                    f for f in target_dir.iterdir()
                    if f.suffix.lower() == ".png"
                    and f.stem.isdigit()
                    and (total_pages <= 0 or 1 <= int(f.stem) <= total_pages)
                ),
                key=lambda f: int(f.stem),
            )
            total_pages = len(numbered)
            for idx, p in enumerate(numbered, start=1):
                generated_pages.append({
                    "page": int(p.stem),
                    "name": p.name,
                    "path": str(p),
                    "size": p.stat().st_size if p.exists() else 0,
                })
                if progress_callback and idx > last_seen:
                    progress_callback(idx, total_pages)
        except Exception as exc:
            return {
                "status": "error",
                "name": src_path.name,
                "message": f"Ghostscript conversion failed: {exc}",
            }

    if not generated_pages:
        return {
            "status": "error",
            "name": src_path.name,
            "message": "No PNG pages were generated from the PDF.",
        }

    total_out_bytes = sum(p.get("size", 0) for p in generated_pages)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    return {
        "status": "success",
        "pdf_path": str(src_path),
        "pdf_name": src_path.name,
        "output_dir": str(target_dir),
        "page_count": len(generated_pages),
        "dpi": dpi,
        "engine": engine,
        "total_output_size": total_out_bytes,
        "elapsed_ms": elapsed_ms,
        "first_page_path": generated_pages[0]["path"],
        "pages": generated_pages,
    }
