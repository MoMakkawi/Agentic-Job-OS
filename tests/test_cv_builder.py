"""Unit tests for automatic, change-aware LaTeX CV -> PDF compilation."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from shared.cv_builder import (
    CVBuildError,
    build_latex_cv,
    ensure_cv_pdfs_up_to_date,
)
from shared.models import SearchConfig


def _install_fake_pdflatex(monkeypatch, *, calls: list[list[str]], returncode: int = 0, write_pdf: bool = True, log_text: str = ""):
    def _fake_which(name: str):
        return r"C:\fake\pdflatex.exe" if name == "pdflatex" else None

    def _fake_run(cmd, cwd=None, **kwargs):
        calls.append(list(cmd))
        out_dir = ""
        jobname = "main"
        for arg in cmd:
            if arg.startswith("-output-directory="):
                out_dir = arg.split("=", 1)[1]
            elif arg.startswith("-jobname="):
                jobname = arg.split("=", 1)[1]
        if out_dir:
            if write_pdf:
                (Path(out_dir) / f"{jobname}.pdf").write_bytes(b"%PDF-1.4 mock compiled cv")
            (Path(out_dir) / f"{jobname}.log").write_text(log_text, encoding="utf-8")
            (Path(out_dir) / f"{jobname}.aux").write_text("aux", encoding="utf-8")
        return SimpleNamespace(returncode=returncode, stdout=log_text, stderr="")

    monkeypatch.setattr("shared.cv_builder.shutil.which", _fake_which)
    monkeypatch.setattr("shared.cv_builder.subprocess.run", _fake_run)


def test_build_latex_cv_builds_cleanly_skips_unchanged_and_rebuilds_on_change(tmp_path: Path, monkeypatch):
    cv_dir = tmp_path / "en"
    cv_dir.mkdir()
    tex = cv_dir / "main.tex"
    tex.write_text(r"\documentclass{article}\begin{document}v1\end{document}", encoding="utf-8")
    pic = cv_dir / "photo.jpeg"
    pic.write_bytes(b"img-v1")
    stamps = tmp_path / "stamps"

    calls: list[list[str]] = []
    _install_fake_pdflatex(monkeypatch, calls=calls)

    # First build compiles into cv_dir with no aux/log junk left behind
    r1 = build_latex_cv(tex, pdf_filename="MAKKAWI_Mohamad_CV.pdf", stamp_dir=stamps, lang="en")
    assert r1.status == "built"
    assert r1.pdf_path == cv_dir / "MAKKAWI_Mohamad_CV.pdf"
    assert r1.pdf_path.exists()
    assert not (cv_dir / "MAKKAWI_Mohamad_CV.aux").exists()
    assert not (cv_dir / "MAKKAWI_Mohamad_CV.log").exists()
    assert len(calls) == 1

    # Unchanged source + assets -> skipped without calling pdflatex
    r2 = build_latex_cv(tex, pdf_filename="MAKKAWI_Mohamad_CV.pdf", stamp_dir=stamps, lang="en")
    assert r2.status == "up_to_date"
    assert len(calls) == 1

    # Editing main.tex triggers automatic rebuild
    tex.write_text(r"\documentclass{article}\begin{document}v2\end{document}", encoding="utf-8")
    r3 = build_latex_cv(tex, pdf_filename="MAKKAWI_Mohamad_CV.pdf", stamp_dir=stamps, lang="en")
    assert r3.status == "built"
    assert len(calls) == 2

    # Updating a sibling image asset also triggers rebuild
    pic.write_bytes(b"img-v2")
    r4 = build_latex_cv(tex, pdf_filename="MAKKAWI_Mohamad_CV.pdf", stamp_dir=stamps, lang="en")
    assert r4.status == "built"
    assert len(calls) == 3


def test_build_latex_cv_keeps_valid_pdf_on_recoverable_warning_and_errors_on_failure(tmp_path: Path, monkeypatch):
    cv_dir = tmp_path / "cv"
    cv_dir.mkdir()
    tex = cv_dir / "main.tex"
    tex.write_text(r"\documentclass{article}\begin{document}hi\end{document}", encoding="utf-8")
    stamps = tmp_path / "stamps"

    calls: list[list[str]] = []
    _install_fake_pdflatex(
        monkeypatch,
        calls=calls,
        returncode=1,
        write_pdf=True,
        log_text="! Missing number, treated as zero.\nRerun to get outlines right.",
    )
    res = build_latex_cv(tex, stamp_dir=stamps)
    assert res.status == "built"
    assert res.pdf_path.exists()
    assert any("Missing number" in w for w in res.warnings)
    assert len(calls) == 2  # rerun triggered

    # No PDF produced -> raises CVBuildError
    calls_fail: list[list[str]] = []
    _install_fake_pdflatex(monkeypatch, calls=calls_fail, returncode=1, write_pdf=False, log_text="! Fatal error.")
    with pytest.raises(CVBuildError, match="no valid PDF produced"):
        build_latex_cv(tex, stamp_dir=stamps, force=True)

    # Missing compiler -> raises CVBuildError
    monkeypatch.setattr("shared.cv_builder.shutil.which", lambda name: None)
    with pytest.raises(CVBuildError, match="not found on PATH"):
        build_latex_cv(tex, stamp_dir=stamps, compiler="nonexistent_tex", force=True)


def test_ensure_cv_pdfs_up_to_date_deduplicates_paths_and_skips_non_tex(tmp_path: Path, monkeypatch):
    en_dir = tmp_path / "en"
    fr_dir = tmp_path / "fr"
    en_dir.mkdir()
    fr_dir.mkdir()
    en_tex = en_dir / "main.tex"
    fr_tex = fr_dir / "main.tex"
    en_tex.write_text("EN", encoding="utf-8")
    fr_tex.write_text("FR", encoding="utf-8")

    cfg = SearchConfig(
        cv_path=str(en_tex),
        cv_paths={"en": str(en_tex), "fr": str(fr_tex), "md": str(tmp_path / "resume.md")},
        cv_pdf_filename="MAKKAWI_Mohamad_CV.pdf",
    )

    calls: list[list[str]] = []
    _install_fake_pdflatex(monkeypatch, calls=calls)

    results = ensure_cv_pdfs_up_to_date(cfg, stamp_dir=tmp_path / "stamps")
    assert set(results.keys()) == {"en", "fr", "default"}
    assert results["en"].status == "built"
    assert results["fr"].status == "built"
    assert results["default"].pdf_path == en_dir / "MAKKAWI_Mohamad_CV.pdf"
    # en_tex is referenced by both `en` and `default` but compiled only once!
    assert len(calls) == 2
