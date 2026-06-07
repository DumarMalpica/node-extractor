from __future__ import annotations

import logging
import re
import unicodedata
from typing import List, Optional

import pdfplumber

from src.models.schemas import BoundingBox, TextElement

logger = logging.getLogger(__name__)


class TextExtractor:
    MIN_CHARS = 10
    HEADING_FONT_MULTIPLIER = 1.2
    # Matches Colombian legal heading keywords at line start, followed by a
    # number (Arabic or Roman) or a period.  Compiled once at class level.
    LEGAL_HEADING_RE = re.compile(
        r"^(?:ART[IÍ]CULO|Art\.|CAP[IÍ]TULO|SECCI[OÓ]N|T[IÍ]TULO|LIBRO|PARTE|ANEXO|PAR[AÁ]GRAFO)"
        r"\s+(?:[0-9]+[°º]?|[IVXLCDM]+\b|\.)",
        re.IGNORECASE,
    )

    def __init__(self, pdf_path: str, max_pages: Optional[int] = None):
        self.pdf_path = pdf_path
        self.max_pages = max_pages
        self._avg_font_size: Optional[float] = None

    def extract(self) -> List[TextElement]:
        elements: List[TextElement] = []

        with pdfplumber.open(self.pdf_path) as pdf:
            self._avg_font_size = self._compute_avg_font_size(pdf)
            pages = pdf.pages[: self.max_pages] if self.max_pages else pdf.pages

            for page_num, page in enumerate(pages, start=1):
                try:
                    page_elements = self._extract_page(page, page_num)
                    elements.extend(page_elements)
                except Exception as e:
                    logger.warning("página %d (texto): %s", page_num, e)

        elements.sort(key=lambda el: (el.page, el.bbox.y0))
        return elements

    def _extract_page(self, page, page_num: int) -> List[TextElement]:
        elements: List[TextElement] = []
        words = page.extract_words(
            extra_attrs=["fontname", "size"],
            keep_blank_chars=False,
            x_tolerance=3,
            y_tolerance=3,
        )
        if not words:
            return elements

        # Group words into lines by proximity in y0
        lines = self._group_words_into_lines(words)

        for line_words in lines:
            text = " ".join(w["text"] for w in line_words)
            text = self._clean_text(text)
            if len(text) < self.MIN_CHARS:
                continue

            x0 = min(w["x0"] for w in line_words)
            y0 = min(w["top"] for w in line_words)
            x1 = max(w["x1"] for w in line_words)
            y1 = max(w["bottom"] for w in line_words)

            sizes = [w.get("size") for w in line_words if w.get("size")]
            font_size = sum(sizes) / len(sizes) if sizes else None

            is_heading = self._is_heading(text, font_size)

            elements.append(
                TextElement(
                    content=text,
                    page=page_num,
                    bbox=BoundingBox(x0=x0, y0=y0, x1=x1, y1=y1),
                    font_size=font_size,
                    is_heading=is_heading,
                )
            )

        return elements

    def _group_words_into_lines(self, words: list, y_tolerance: float = 3.0) -> list:
        if not words:
            return []

        sorted_words = sorted(words, key=lambda w: (round(w["top"] / y_tolerance), w["x0"]))
        lines: List[List[dict]] = []
        current_line: List[dict] = [sorted_words[0]]
        current_y = sorted_words[0]["top"]

        for word in sorted_words[1:]:
            if abs(word["top"] - current_y) <= y_tolerance:
                current_line.append(word)
            else:
                lines.append(current_line)
                current_line = [word]
                current_y = word["top"]

        if current_line:
            lines.append(current_line)

        return lines

    def _compute_avg_font_size(self, pdf) -> float:
        sizes = []
        sample_pages = min(5, len(pdf.pages))
        for page in pdf.pages[:sample_pages]:
            try:
                words = page.extract_words(extra_attrs=["size"])
                for w in words:
                    if w.get("size") and w["size"] > 0:
                        sizes.append(w["size"])
            except Exception:
                pass
        return sum(sizes) / len(sizes) if sizes else 12.0

    def _is_heading(self, text: str, font_size: Optional[float]) -> bool:
        if self.LEGAL_HEADING_RE.match(text):
            return True

        if font_size is not None and self._avg_font_size:
            if font_size >= self._avg_font_size * self.HEADING_FONT_MULTIPLIER:
                return True

        words = text.split()
        if len(words) <= 10 and text == text.upper() and len(text) > self.MIN_CHARS:
            return True

        return False

    def _clean_text(self, text: str) -> str:
        # Normalize unicode and remove control characters
        text = unicodedata.normalize("NFKC", text)
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
        text = re.sub(r"\s+", " ", text)
        return text.strip()


# --- Test manual LEGAL_HEADING_RE (ejecutar con: python -m src.extractor.text_extractor) ---
# if __name__ == "__main__":
#     _re = TextExtractor.LEGAL_HEADING_RE
#     cases = [
#         # (texto, esperado)
#         ("ARTÍCULO 5°. De las obligaciones generales",    True),   # ARTÍCULO + número arábigo
#         ("Capítulo III — Disposiciones generales",        True),   # CAPÍTULO + romano (case-insensitive)
#         ("SECCIÓN 2. Del objeto del contrato",            True),   # SECCIÓN + número
#         ("El artículo siguiente establece condiciones",   False),  # no inicia con keyword
#         ("PARTE DE LAS OBLIGACIONES GENERALES",           False),  # DE rompe word boundary tras PARTE
#     ]
#     for text, expected in cases:
#         result = bool(_re.match(text))
#         status = "OK" if result == expected else "FAIL"
#         print(f"[{status}] {result!s:5} | {text}")
