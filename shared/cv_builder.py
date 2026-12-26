"""Automatic, change-aware LaTeX CV -> PDF compiler kept inside each CV folder.

Strict architecture rule: `shared/` never imports from `layers/`.
All auxiliary files (`.aux`, `.log`, `.out`, etc.) are compiled inside a temporary
directory so each LaTeX CV folder only receives the clean output PDF.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Optional
import uuid

from shared.control import get_runtime_dir
from shared.logging import get_logger, log_event
from shared.models import SearchConfig
from shared.text import sha1_of

logger = get_logger("cv")

_SOURCE_EXTS = frozenset({".tex", ".bib", ".cls", ".sty", ".jpg", ".jpeg", ".png", ".eps"})


class CVBuildError(RuntimeError):
    """Raised when compiling a LaTeX CV into a valid PDF fails."""


@dataclass
class CVBuildResult:
    lang: str
    tex_path: Path
    pdf_path: Path
    status: str  # "built" | "up_to_date" | "skipped"
    warnings: list[str] = field(default_factory=list)


def target_pdf_for_tex(
    tex_path: str | Path,
    pdf_filename: str = "MAKKAWI_Mohamad_CV.pdf",
) -> Path:
    """Return the output PDF path inside the `.tex` file's own folder."""
    tex = Path(tex_path)
    name = (pdf_filename or "MAKKAWI_Mohamad_CV.pdf").strip()
    if not name.lower().endswith(".pdf"):
        name = f"{name}.pdf"
    return tex.parent / name


def compute_cv_source_fingerprint(tex_path: str | Path) -> str:
    """Compute a deterministic SHA-1 fingerprint over all source/asset files in the CV folder."""
    tex = Path(tex_path)
    folder = tex.parent
    h = hashlib.sha1()
    if not folder.exists():
        return sha1_of(str(tex))
    entries = sorted(
        (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in _SOURCE_EXTS),
        key=lambda p: p.name.lower(),
    )
    for item in entries:
        h.update(item.name.encode("utf-8"))
        h.update(b"\x00")
        h.update(item.read_bytes())
        h.update(b"\x00")
    return h.hexdigest()[:16]


def _extract_latex_errors(log_text: str) -> list[str]:
    errors: list[str] = []
    for raw in (log_text or "").splitlines():
        line = raw.strip()
        if line.startswith("! "):
            errors.append(line)
            if len(errors) >= 10:
                break
    return errors


def _is_valid_pdf(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        if path.stat().st_size <= 0:
            return False
        with path.open("rb") as fh:
            return fh.read(5) == b"%PDF-"
    except OSError:
        return False


def build_latex_cv(
    tex_path: str | Path,
    *,
    pdf_filename: str = "MAKKAWI_Mohamad_CV.pdf",
    stamp_dir: Optional[str | Path] = None,
    compiler: str = "pdflatex",
    force: bool = False,
    timeout_sec: float = 120.0,
    lang: str = "",
) -> CVBuildResult:
    """Compile `tex_path` to `<tex_dir>/<pdf_filename>` when source/asset bytes change."""
    tex = Path(tex_path)
    pdf_path = target_pdf_for_tex(tex, pdf_filename)
    if tex.suffix.lower() != ".tex" or not tex.is_file():
        return CVBuildResult(lang=lang, tex_path=tex, pdf_path=pdf_path, status="skipped")

    fingerprint = compute_cv_source_fingerprint(tex)
    stamps_root = Path(stamp_dir) if stamp_dir is not None else (get_runtime_dir() / "cv_builds")
    stamp_path = stamps_root / f"{sha1_of(str(tex.resolve()).lower())}.sha1"

    if (
        not force
        and _is_valid_pdf(pdf_path)
        and stamp_path.is_file()
        and stamp_path.read_text(encoding="utf-8").strip() == fingerprint
    ):
        return CVBuildResult(lang=lang, tex_path=tex, pdf_path=pdf_path, status="up_to_date")

    exe = shutil.which(compiler) or (compiler if Path(compiler).is_file() else "")
    if not exe:
        raise CVBuildError(f"LaTeX compiler '{compiler}' not found on PATH.")

    jobname = pdf_path.stem
    warnings: list[str] = []
    with tempfile.TemporaryDirectory(prefix="jobos_cv_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        cmd = [
            exe,
            "-interaction=nonstopmode",
            f"-jobname={jobname}",
            f"-output-directory={tmp_dir}",
            tex.name,
        ]
        last_stdout = ""
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(tex.parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
            last_stdout = proc.stdout or ""
            tmp_log = tmp_dir / f"{jobname}.log"
            log_text = tmp_log.read_text(encoding="utf-8", errors="replace") if tmp_log.is_file() else last_stdout
            if "Rerun" in log_text:
                proc2 = subprocess.run(
                    cmd,
                    cwd=str(tex.parent),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_sec,
                )
                last_stdout = proc2.stdout or ""
                log_text = tmp_log.read_text(encoding="utf-8", errors="replace") if tmp_log.is_file() else last_stdout
                rc = int(proc2.returncode or 0)
            else:
                rc = int(proc.returncode or 0)
        except subprocess.TimeoutExpired as exc:
            raise CVBuildError(f"Compiling '{tex}' timed out after {timeout_sec:.0f}s.") from exc
        except OSError as exc:
            raise CVBuildError(f"Failed to launch '{compiler}' for '{tex}': {exc}") from exc

        warnings = _extract_latex_errors(log_text)
        tmp_pdf = tmp_dir / f"{jobname}.pdf"
        if not _is_valid_pdf(tmp_pdf):
            detail = "; ".join(warnings[:3]) or last_stdout.strip()[-300:] or f"exit code {rc}"
            raise CVBuildError(f"LaTeX build failed for '{tex}' (no valid PDF produced): {detail}")

        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_dest = pdf_path.with_suffix(f".pdf.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        try:
            shutil.copyfile(str(tmp_pdf), str(tmp_dest))
            os.replace(str(tmp_dest), str(pdf_path))
        except PermissionError as exc:
            tmp_dest.unlink(missing_ok=True)
            raise CVBuildError(
                f"Cannot update '{pdf_path}' because it is locked (close it in your PDF viewer and retry)."
            ) from exc
        except Exception:
            tmp_dest.unlink(missing_ok=True)
            raise

    stamps_root.mkdir(parents=True, exist_ok=True)
    stamp_path.write_text(fingerprint, encoding="utf-8")

    log_event(
        logger,
        20,
        f"cv_built: {tex} -> {pdf_path}" + (f" ({len(warnings)} warning(s))" if warnings else ""),
        event="cv_built",
        lang=lang,
        tex_path=str(tex),
        pdf_path=str(pdf_path),
        warnings=warnings[:5],
    )
    return CVBuildResult(
        lang=lang,
        tex_path=tex,
        pdf_path=pdf_path,
        status="built",
        warnings=warnings,
    )


def ensure_cv_pdfs_up_to_date(
    config: SearchConfig,
    *,
    stamp_dir: Optional[str | Path] = None,
    compiler: str = "pdflatex",
    force: bool = False,
    strict: bool = False,
) -> dict[str, CVBuildResult]:
    """Ensure every configured LaTeX `.tex` CV has an up-to-date compiled PDF in its folder."""
    pdf_filename = (getattr(config, "cv_pdf_filename", "") or "MAKKAWI_Mohamad_CV.pdf").strip()
    candidates: list[tuple[str, str]] = []
    for lang_key, raw_path in (config.cv_paths or {}).items():
        if raw_path:
            candidates.append((str(lang_key).strip().lower(), str(raw_path).strip()))
    if config.cv_path:
        candidates.append(("default", str(config.cv_path).strip()))

    results: dict[str, CVBuildResult] = {}
    built_by_resolved: dict[Path, CVBuildResult] = {}

    for lang_key, raw_path in candidates:
        tex = Path(raw_path)
        if tex.suffix.lower() != ".tex" or not tex.is_file():
            continue
        resolved = tex.resolve()
        if resolved in built_by_resolved:
            cached = built_by_resolved[resolved]
            results[lang_key] = CVBuildResult(
                lang=lang_key,
                tex_path=cached.tex_path,
                pdf_path=cached.pdf_path,
                status=cached.status,
                warnings=list(cached.warnings),
            )
            continue
        try:
            res = build_latex_cv(
                tex,
                pdf_filename=pdf_filename,
                stamp_dir=stamp_dir,
                compiler=compiler,
                force=force,
                lang=lang_key,
            )
        except CVBuildError as exc:
            if strict:
                raise
            logger.warning("CV PDF auto-build failed for '%s': %s", tex, exc)
            continue
        built_by_resolved[resolved] = res
        results[lang_key] = res

    return results
