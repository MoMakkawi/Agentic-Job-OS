"""Table-free, LaTeX-grade executive A4 Word (.docx) motivation letter renderer."""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Mm, Pt, RGBColor

from layers.agentic.config import LetterStylingConfig
from layers.agentic.models import CandidateContact, LayoutMetrics, LetterDraft
from shared.logging import get_logger
from shared.models import JobOffer

logger = get_logger("agentic")

_A4_WIDTH_MM = 210.0
_A4_HEIGHT_MM = 297.0
_MM_TO_PT = 2.83465
_AVG_CHAR_WIDTH_FACTOR = 0.50  # Conservative width factor for Cambria serif

_FR_MONTHS = (
    "", "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)

_FR_SALUTATION_RE = re.compile(r"\b(?:madame|monsieur|cordialement|salutations)\b", re.IGNORECASE)
_EN_SALUTATION_RE = re.compile(r"\b(?:dear|best regards|kind regards|sincerely|yours truly|yours faithfully)\b", re.IGNORECASE)


@dataclass(frozen=True)
class _TypographyTier:
    name: str
    font_size_pt: float
    line_spacing: float
    margin_top_mm: float
    margin_bottom_mm: float
    margin_left_mm: float
    margin_right_mm: float
    para_space_after_pt: float
    max_height_ratio: float


def _build_tiers(styling: LetterStylingConfig) -> tuple[_TypographyTier, ...]:
    base_pt = styling.body_font_pt
    base_ls = styling.line_spacing
    return (
        _TypographyTier(
            name="standard",
            font_size_pt=base_pt,
            line_spacing=base_ls,
            margin_top_mm=styling.margin_top_mm,
            margin_bottom_mm=styling.margin_bottom_mm,
            margin_left_mm=styling.margin_left_mm,
            margin_right_mm=styling.margin_right_mm,
            para_space_after_pt=9.0,
            max_height_ratio=0.92,
        ),
        _TypographyTier(
            name="compact",
            font_size_pt=min(base_pt, 10.0),
            line_spacing=min(base_ls, 1.14),
            margin_top_mm=min(styling.margin_top_mm, 18.0),
            margin_bottom_mm=min(styling.margin_bottom_mm, 18.0),
            margin_left_mm=min(styling.margin_left_mm, 21.0),
            margin_right_mm=min(styling.margin_right_mm, 21.0),
            para_space_after_pt=7.0,
            max_height_ratio=0.92,
        ),
        _TypographyTier(
            name="tight",
            font_size_pt=min(base_pt, 9.5),
            line_spacing=min(base_ls, 1.10),
            margin_top_mm=min(styling.margin_top_mm, 15.0),
            margin_bottom_mm=min(styling.margin_bottom_mm, 15.0),
            margin_left_mm=min(styling.margin_left_mm, 19.0),
            margin_right_mm=min(styling.margin_right_mm, 19.0),
            para_space_after_pt=5.5,
            max_height_ratio=0.96,
        ),
    )


def _estimate_wrapped_lines(text: str, chars_per_line: int) -> int:
    clean = (text or "").strip()
    if not clean:
        return 0
    cpl = max(25, chars_per_line)
    total = 0
    for block in clean.splitlines():
        words = block.split()
        if not words:
            total += 1
            continue
        cur = 0
        lines = 1
        for w in words:
            wlen = len(w)
            if cur == 0:
                cur = wlen
            elif cur + 1 + wlen <= cpl:
                cur += 1 + wlen
            else:
                lines += 1
                cur = wlen
        total += lines
    return total


def estimate_layout_metrics(
    draft: LetterDraft,
    contact: CandidateContact,
    styling: LetterStylingConfig,
    tier: _TypographyTier,
) -> LayoutMetrics:
    """Conservatively estimate A4 single-page height consumption for the table-free layout."""
    printable_w_pt = (_A4_WIDTH_MM - tier.margin_left_mm - tier.margin_right_mm) * _MM_TO_PT
    printable_h_pt = (_A4_HEIGHT_MM - tier.margin_top_mm - tier.margin_bottom_mm) * _MM_TO_PT
    chars_per_line = max(40, int(printable_w_pt / max(3.5, tier.font_size_pt * _AVG_CHAR_WIDTH_FACTOR)))
    line_height_pt = tier.font_size_pt * tier.line_spacing * 1.16

    # Letterhead: name + primary contact line + links line + bottom rule
    height_pt = 64.0
    # Recipient & date block (3 lines + top spacing)
    height_pt += 58.0

    # Subject line + hairline divider + spacing
    total_lines = 0
    if draft.subject.strip():
        subj_lines = _estimate_wrapped_lines(draft.subject, max(35, chars_per_line - 8))
        height_pt += 16.0 + subj_lines * (line_height_pt + 1.0) + 20.0
        total_lines += subj_lines

    # Salutation + opening + body + closing
    for para in draft.all_paragraphs():
        lines = _estimate_wrapped_lines(para, chars_per_line)
        total_lines += lines
        height_pt += lines * line_height_pt + tier.para_space_after_pt

    # Signature block ("Best regards," + gap + name)
    if draft.sign_off.strip() or contact.full_name.strip():
        sign_lines = max(1, len([ln for ln in draft.sign_off.splitlines() if ln.strip()]))
        total_lines += sign_lines + 1
        height_pt += 12.0 + sign_lines * line_height_pt + 24.0

    ratio = height_pt / max(1.0, printable_h_pt)
    fits = ratio <= tier.max_height_ratio
    est_pages = 1 if fits else max(2, math.ceil(ratio / 0.96))
    return LayoutMetrics(
        tier_name=tier.name,
        font_size_pt=tier.font_size_pt,
        line_spacing=tier.line_spacing,
        margin_top_mm=tier.margin_top_mm,
        margin_bottom_mm=tier.margin_bottom_mm,
        margin_left_mm=tier.margin_left_mm,
        margin_right_mm=tier.margin_right_mm,
        estimated_lines=total_lines,
        estimated_height_pt=round(height_pt, 1),
        printable_height_pt=round(printable_h_pt, 1),
        height_ratio=round(ratio, 3),
        estimated_pages=est_pages,
        fits_one_page=fits,
    )


def select_best_typography_tier(
    draft: LetterDraft,
    contact: CandidateContact,
    styling: LetterStylingConfig,
) -> LayoutMetrics:
    """Pick the roomiest A4 typography tier that safely fits on one page."""
    tiers = _build_tiers(styling)
    last_metrics: Optional[LayoutMetrics] = None
    for tier in tiers:
        metrics = estimate_layout_metrics(draft, contact, styling, tier)
        last_metrics = metrics
        if metrics.fits_one_page:
            return metrics
    assert last_metrics is not None
    return last_metrics


def _hex_clean(hex_color: str, fallback: str = "1A365D") -> str:
    clean = (hex_color or "").strip().lstrip("#")
    if len(clean) == 6:
        try:
            int(clean, 16)
            return clean.upper()
        except ValueError:
            pass
    return fallback


def _hex_to_rgb(hex_color: str, fallback: tuple[int, int, int] = (26, 54, 93)) -> RGBColor:
    clean = _hex_clean(hex_color, f"{fallback[0]:02X}{fallback[1]:02X}{fallback[2]:02X}")
    return RGBColor(int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16))


def _format_localized_date(target_language: str, when: Optional[datetime] = None) -> str:
    dt = when or datetime.now()
    if (target_language or "").lower() == "fr":
        return f"le {dt.day} {_FR_MONTHS[dt.month]} {dt.year}"
    return dt.strftime("%B %d, %Y").replace(" 0", " ")


def _sanitize_salutation_and_signoff(
    salutation: str,
    sign_off: str,
    target_language: str,
) -> tuple[str, str]:
    """Final safety guard so EN letters never ship with French salutations/sign-offs (or vice versa)."""
    is_fr = (target_language or "").lower() == "fr"
    sal = (salutation or "").strip()
    sign = (sign_off or "").strip()
    if is_fr:
        if not sal or _EN_SALUTATION_RE.search(sal):
            sal = "Madame, Monsieur,"
        if not sign or _EN_SALUTATION_RE.search(sign):
            sign = "Cordialement,"
    else:
        if not sal or _FR_SALUTATION_RE.search(sal):
            sal = "Dear Hiring Team,"
        if not sign or _FR_SALUTATION_RE.search(sign):
            sign = "Best regards,"
    return sal, sign


def _normalize_contact_url(item: str) -> Optional[str]:
    """Convert raw email/LinkedIn/GitHub/URL display text into a valid external URI."""
    raw = (item or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if "@" in raw and " " not in raw:
        return raw if low.startswith("mailto:") else f"mailto:{raw}"
    if low.startswith(("http://", "https://")):
        return raw
    if "linkedin.com" in low:
        path = raw.lstrip("/")
        if path.lower().startswith("linkedin.com"):
            return f"https://www.{path}"
        return f"https://{path}"
    if "github.com" in low:
        return f"https://{raw.lstrip('/')}"
    return None


def _clean_link_display(item: str) -> str:
    return (
        (item or "")
        .strip()
        .replace("https://www.", "")
        .replace("http://www.", "")
        .replace("https://", "")
        .replace("http://", "")
        .rstrip("/")
    )


def _set_run_font(run, font_name: str, size_pt: float, color_rgb: RGBColor, *, bold: bool = False) -> None:
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.color.rgb = color_rgb
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rFonts.set(qn(attr), font_name)


def _add_hyperlink(
    paragraph,
    text: str,
    url: str,
    *,
    font_name: str,
    font_size_pt: float,
    color_hex: str,
    underline: bool = True,
) -> None:
    """Append a real clickable OOXML `<w:hyperlink>` element to `paragraph`."""
    r_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)

    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)
    hyperlink.set(qn("w:history"), "1")

    run = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")

    rFonts = OxmlElement("w:rFonts")
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rFonts.set(qn(attr), font_name)
    rPr.append(rFonts)

    color = OxmlElement("w:color")
    color.set(qn("w:val"), _hex_clean(color_hex, "2B6CB0"))
    rPr.append(color)

    sz_half_pt = str(int(round(font_size_pt * 2)))
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), sz_half_pt)
    rPr.append(sz)
    szCs = OxmlElement("w:szCs")
    szCs.set(qn("w:val"), sz_half_pt)
    rPr.append(szCs)

    if underline:
        u = OxmlElement("w:u")
        u.set(qn("w:val"), "single")
        rPr.append(u)

    run.append(rPr)
    t = OxmlElement("w:t")
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text
    run.append(t)

    hyperlink.append(run)
    paragraph._p.append(hyperlink)


def _set_paragraph_bottom_border(
    paragraph,
    color_hex: str,
    *,
    size_eighths_pt: int = 6,
    space_pt: int = 8,
) -> None:
    """Attach a crisp edge-to-edge bottom border directly to a paragraph."""
    hex_val = _hex_clean(color_hex, "1A365D")
    pPr = paragraph._p.get_or_add_pPr()
    old = pPr.find(qn("w:pBdr"))
    if old is not None:
        pPr.remove(old)
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'  <w:bottom w:val="single" w:sz="{size_eighths_pt}" w:space="{space_pt}" w:color="{hex_val}"/>'
        f"</w:pBdr>"
    )
    pPr.append(pBdr)


def _append_inline_items(
    paragraph,
    items: list[str],
    *,
    font_name: str,
    font_size_pt: float,
    text_rgb: RGBColor,
    link_hex: str,
    separator: str = "  |  ",
) -> None:
    for idx, item in enumerate(items):
        if idx > 0:
            sep = paragraph.add_run(separator)
            _set_run_font(sep, font_name, font_size_pt, text_rgb)
        url = _normalize_contact_url(item)
        if url:
            display = item if "@" in item else _clean_link_display(item)
            _add_hyperlink(
                paragraph,
                display,
                url,
                font_name=font_name,
                font_size_pt=font_size_pt,
                color_hex=link_hex,
                underline=True,
            )
        else:
            run = paragraph.add_run(item)
            _set_run_font(run, font_name, font_size_pt, text_rgb)


def _atomic_save_docx(
    doc: Document,
    target_path: Path,
    *,
    allow_pending_fallback: bool = True,
) -> Path:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.parent / f".{target_path.stem}.tmp.docx"
    pending_path = target_path.parent / f"{target_path.stem}.pending.docx"
    doc.save(str(tmp_path))
    try:
        os.replace(str(tmp_path), str(target_path))
        return target_path
    except PermissionError:
        if not allow_pending_fallback:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        logger.warning(
            "'%s' is currently locked (open in Word). Saved to '%s' instead.",
            target_path,
            pending_path,
        )
        os.replace(str(tmp_path), str(pending_path))
        return pending_path


class WordLetterRenderer:
    """Renders a LetterDraft into a clean, table-free, one-page A4 executive Word letter."""

    def __init__(self, styling: Optional[LetterStylingConfig] = None) -> None:
        self.styling = styling or LetterStylingConfig()

    def measure(self, draft: LetterDraft, contact: CandidateContact) -> LayoutMetrics:
        return select_best_typography_tier(draft, contact, self.styling)

    def render(
        self,
        draft: LetterDraft,
        contact: CandidateContact,
        job: JobOffer,
        output_path: str | Path,
        *,
        target_language: str = "en",
        layout: Optional[LayoutMetrics] = None,
        date_override: Optional[datetime] = None,
        allow_pending_fallback: bool = True,
    ) -> tuple[Path, LayoutMetrics]:
        metrics = layout or self.measure(draft, contact)
        styling = self.styling
        is_fr = (target_language or "").lower() == "fr"
        font_name = styling.font_family or "Cambria"
        primary_rgb = _hex_to_rgb(styling.primary_color, (26, 54, 93))
        text_rgb = _hex_to_rgb(styling.text_color, (31, 41, 55))
        muted_rgb = _hex_to_rgb(styling.muted_color, (74, 85, 104))
        link_hex = _hex_clean(styling.accent_color, "2B6CB0")
        para_space = 9.0 if metrics.tier_name == "standard" else (7.0 if metrics.tier_name == "compact" else 5.5)
        printable_w_mm = _A4_WIDTH_MM - metrics.margin_left_mm - metrics.margin_right_mm

        doc = Document()

        # Core properties
        doc.core_properties.author = contact.full_name or ""
        doc.core_properties.title = f"Motivation Letter — {job.company} — {job.title}"
        doc.core_properties.subject = draft.subject or f"Application: {job.title}"

        # Page setup (A4, balanced executive margins)
        section = doc.sections[0]
        section.page_width = Mm(_A4_WIDTH_MM)
        section.page_height = Mm(_A4_HEIGHT_MM)
        section.top_margin = Mm(metrics.margin_top_mm)
        section.bottom_margin = Mm(metrics.margin_bottom_mm)
        section.left_margin = Mm(metrics.margin_left_mm)
        section.right_margin = Mm(metrics.margin_right_mm)
        section.header_distance = Mm(10)
        section.footer_distance = Mm(10)

        # Base Normal style
        normal_style = doc.styles["Normal"]
        normal_style.font.name = font_name
        normal_style.font.size = Pt(metrics.font_size_pt)
        normal_style.font.color.rgb = text_rgb

        # ---------------------------------------------------------------- 1. Letterhead (table-free)
        p_name = doc.add_paragraph()
        p_name.paragraph_format.space_before = Pt(0)
        p_name.paragraph_format.space_after = Pt(4)
        p_name.paragraph_format.line_spacing = 1.05
        r_name = p_name.add_run((contact.full_name or "Candidate").strip())
        _set_run_font(r_name, font_name, 18.0 if metrics.tier_name != "tight" else 16.5, primary_rgb, bold=True)

        primary_items = [x.strip() for x in (contact.phone, contact.email, contact.location) if (x or "").strip()]
        link_items = [x.strip() for x in (contact.linkedin, contact.github) if (x or "").strip()]

        if primary_items:
            p_c1 = doc.add_paragraph()
            p_c1.paragraph_format.space_before = Pt(0)
            p_c1.paragraph_format.space_after = Pt(2 if link_items else 10)
            p_c1.paragraph_format.line_spacing = 1.1
            _append_inline_items(
                p_c1,
                primary_items,
                font_name=font_name,
                font_size_pt=9.2,
                text_rgb=muted_rgb,
                link_hex=link_hex,
            )
            if not link_items:
                _set_paragraph_bottom_border(p_c1, styling.primary_color, size_eighths_pt=6, space_pt=8)

        if link_items:
            p_c2 = doc.add_paragraph()
            p_c2.paragraph_format.space_before = Pt(0)
            p_c2.paragraph_format.space_after = Pt(12 if metrics.tier_name != "tight" else 8)
            p_c2.paragraph_format.line_spacing = 1.1
            _append_inline_items(
                p_c2,
                link_items,
                font_name=font_name,
                font_size_pt=9.2,
                text_rgb=muted_rgb,
                link_hex=link_hex,
            )
            _set_paragraph_bottom_border(p_c2, styling.primary_color, size_eighths_pt=6, space_pt=8)
        elif not primary_items:
            _set_paragraph_bottom_border(p_name, styling.primary_color, size_eighths_pt=6, space_pt=8)

        # ---------------------------------------------------------------- 2. Recipient & Date (right tab stop)
        p_rec1 = doc.add_paragraph()
        p_rec1.paragraph_format.space_before = Pt(16 if metrics.tier_name != "tight" else 11)
        p_rec1.paragraph_format.space_after = Pt(1.5)
        p_rec1.paragraph_format.line_spacing = 1.12
        p_rec1.paragraph_format.tab_stops.add_tab_stop(Mm(printable_w_mm), WD_TAB_ALIGNMENT.RIGHT)

        comp_name = (job.company or "").strip() or ("Entreprise" if is_fr else "Company")
        r_comp = p_rec1.add_run(comp_name)
        _set_run_font(r_comp, font_name, metrics.font_size_pt, primary_rgb, bold=True)

        date_str = _format_localized_date(target_language, date_override)
        full_date = f"{contact.location}, {date_str}" if contact.location else date_str
        r_date = p_rec1.add_run("\t" + full_date)
        _set_run_font(r_date, font_name, 9.5, muted_rgb)

        p_rec2 = doc.add_paragraph()
        p_rec2.paragraph_format.space_before = Pt(0)
        p_rec2.paragraph_format.space_after = Pt(1.5 if (job.location or "").strip() else 0)
        p_rec2.paragraph_format.line_spacing = 1.12
        to_label = "À l'attention de l'équipe recrutement" if is_fr else "Hiring Team"
        r_to = p_rec2.add_run(to_label)
        _set_run_font(r_to, font_name, 9.5, muted_rgb)

        if (job.location or "").strip():
            p_loc = doc.add_paragraph()
            p_loc.paragraph_format.space_before = Pt(0)
            p_loc.paragraph_format.space_after = Pt(0)
            p_loc.paragraph_format.line_spacing = 1.12
            r_loc = p_loc.add_run(job.location.strip())
            _set_run_font(r_loc, font_name, 9.5, muted_rgb)

        # ---------------------------------------------------------------- 3. Subject Line + Hairline Rule
        subject_prefix = "Objet : " if is_fr else "Subject: "
        subj_body = (draft.subject or job.title or "").strip()
        for existing_prefix in ("Objet :", "Objet:", "Subject:"):
            if subj_body.lower().startswith(existing_prefix.lower()):
                subj_body = subj_body[len(existing_prefix):].strip()
                break

        p_subj = doc.add_paragraph()
        p_subj.paragraph_format.space_before = Pt(16 if metrics.tier_name != "tight" else 11)
        p_subj.paragraph_format.space_after = Pt(14 if metrics.tier_name != "tight" else 10)
        p_subj.paragraph_format.line_spacing = 1.15
        p_subj.paragraph_format.keep_with_next = True
        r_pref = p_subj.add_run(subject_prefix)
        _set_run_font(r_pref, font_name, metrics.font_size_pt, primary_rgb, bold=True)
        r_subj = p_subj.add_run(subj_body)
        _set_run_font(r_subj, font_name, metrics.font_size_pt, text_rgb, bold=True)
        _set_paragraph_bottom_border(p_subj, "CBD5E1", size_eighths_pt=4, space_pt=6)

        # ---------------------------------------------------------------- 4. Salutation & Body Prose
        salutation, closing_line = _sanitize_salutation_and_signoff(
            draft.salutation, draft.sign_off, target_language
        )

        p_sal = doc.add_paragraph()
        p_sal.paragraph_format.space_before = Pt(2)
        p_sal.paragraph_format.space_after = Pt(10 if metrics.tier_name != "tight" else 7)
        p_sal.paragraph_format.keep_with_next = True
        r_sal = p_sal.add_run(salutation)
        _set_run_font(r_sal, font_name, metrics.font_size_pt, text_rgb)

        body_list = [p.strip() for p in (draft.opening, *draft.body_paragraphs, draft.closing) if (p or "").strip()]
        for idx, text in enumerate(body_list):
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(para_space if idx < len(body_list) - 1 else para_space + 6)
            p.paragraph_format.line_spacing = metrics.line_spacing
            p.paragraph_format.widow_control = True
            r = p.add_run(text)
            _set_run_font(r, font_name, metrics.font_size_pt, text_rgb)

        # ---------------------------------------------------------------- 5. Signature Block
        sign_lines = [ln.strip() for ln in closing_line.splitlines() if ln.strip()]
        if contact.full_name and sign_lines and contact.full_name.lower() in sign_lines[-1].lower():
            final_closing = "\n".join(sign_lines[:-1]) or ("Cordialement," if is_fr else "Best regards,")
        else:
            final_closing = "\n".join(sign_lines) or ("Cordialement," if is_fr else "Best regards,")

        p_sign = doc.add_paragraph()
        p_sign.paragraph_format.space_before = Pt(6)
        p_sign.paragraph_format.space_after = Pt(16 if metrics.tier_name != "tight" else 11)
        p_sign.paragraph_format.line_spacing = 1.15
        p_sign.paragraph_format.keep_with_next = True
        r_sign = p_sign.add_run(final_closing)
        _set_run_font(r_sign, font_name, metrics.font_size_pt, text_rgb)

        if contact.full_name:
            p_sig_name = doc.add_paragraph()
            p_sig_name.paragraph_format.space_before = Pt(0)
            p_sig_name.paragraph_format.space_after = Pt(0)
            p_sig_name.paragraph_format.keep_together = True
            r_sig_name = p_sig_name.add_run(contact.full_name.strip())
            _set_run_font(r_sig_name, font_name, metrics.font_size_pt, primary_rgb, bold=True)

        saved_path = _atomic_save_docx(
            doc, Path(output_path), allow_pending_fallback=allow_pending_fallback
        )
        return saved_path, metrics
