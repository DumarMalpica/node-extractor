from __future__ import annotations

import logging
from typing import Any, List, Optional

import pdfplumber

from src.models.schemas import BoundingBox, TableElement

logger = logging.getLogger(__name__)


class TableExtractor:
    TABLE_SETTINGS = {
        "vertical_strategy": "lines",
        "horizontal_strategy": "lines",
        "snap_tolerance": 3,
        "join_tolerance": 3,
        "edge_min_length": 3,
        "min_words_vertical": 1,
        "min_words_horizontal": 1,
        "intersection_tolerance": 3,
    }
    MIN_ROWS = 2
    MIN_COLS = 2

    def __init__(self, pdf_path: str, max_pages: Optional[int] = None):
        self.pdf_path = pdf_path
        self.max_pages = max_pages

    def extract(self) -> List[TableElement]:
        elements: List[TableElement] = []

        with pdfplumber.open(self.pdf_path) as pdf:
            pages = pdf.pages[: self.max_pages] if self.max_pages else pdf.pages
            for page_num, page in enumerate(pages, start=1):
                try:
                    page_elements = self._extract_page(page, page_num)
                    elements.extend(page_elements)
                except Exception as e:
                    logger.warning("página %d (tablas): %s", page_num, e)

        return elements

    def _extract_page(self, page, page_num: int) -> List[TableElement]:
        elements: List[TableElement] = []

        try:
            found_tables = page.find_tables(table_settings=self.TABLE_SETTINGS)
        except Exception:
            found_tables = []

        raw_tables = page.extract_tables(table_settings=self.TABLE_SETTINGS)

        for idx, (raw_table, found_table) in enumerate(zip(raw_tables, found_tables)):
            if not raw_table:
                continue

            rows = self._clean_rows(raw_table)

            if len(rows) < self.MIN_ROWS or (rows and len(rows[0]) < self.MIN_COLS):
                continue

            bbox = self._get_bbox(found_table)
            markdown = self._to_markdown(rows)
            n_rows = len(rows)
            n_cols = max(len(r) for r in rows) if rows else 0

            elements.append(
                TableElement(
                    json_data=rows,
                    markdown=markdown,
                    page=page_num,
                    bbox=bbox,
                    n_rows=n_rows,
                    n_cols=n_cols,
                )
            )

        return elements

    def _clean_rows(self, raw_table: List[List[Any]]) -> List[List[str]]:
        cleaned = []
        for row in raw_table:
            cleaned_row = [
                self._clean_cell(cell) for cell in row
            ]
            cleaned.append(cleaned_row)
        return cleaned

    def _clean_cell(self, cell: Any) -> str:
        if cell is None:
            return ""
        text = str(cell)
        import re
        text = re.sub(r"\s+", " ", text)
        return text.strip()

    def _get_bbox(self, found_table) -> BoundingBox:
        try:
            bbox = found_table.bbox
            return BoundingBox(x0=bbox[0], y0=bbox[1], x1=bbox[2], y1=bbox[3])
        except Exception:
            return BoundingBox(x0=0.0, y0=0.0, x1=0.0, y1=0.0)

    def _to_markdown(self, rows: List[List[str]]) -> str:
        if not rows:
            return ""

        def escape_pipes(cell: str) -> str:
            return cell.replace("|", "\\|")

        lines = []
        header = rows[0]
        lines.append("| " + " | ".join(escape_pipes(c) for c in header) + " |")
        lines.append("| " + " | ".join("---" for _ in header) + " |")

        for row in rows[1:]:
            # Pad row to match header width
            padded = row + [""] * max(0, len(header) - len(row))
            lines.append("| " + " | ".join(escape_pipes(c) for c in padded) + " |")

        return "\n".join(lines)
