from __future__ import annotations

import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional, Tuple, Union

import anthropic
import tenacity
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.models.schemas import (
    ImageElement,
    SemanticModule,
    TableElement,
    TextElement,
)

logger = logging.getLogger(__name__)


def _on_llm_exhausted(retry_state: tenacity.RetryCallState) -> Dict[str, str]:
    """Called by tenacity after all retries are exhausted — returns fallback, never raises."""
    exc = retry_state.outcome.exception()
    # args layout when decorating an unbound method: (self, elements, heading)
    heading = retry_state.args[2] if len(retry_state.args) > 2 else retry_state.kwargs.get("heading")
    logger.warning(
        "metadata LLM falló tras %d intentos: %s",
        retry_state.attempt_number,
        exc,
    )
    return {"titulo": heading if heading else "Sin título", "resumen": ""}


AnyElement = Union[TextElement, TableElement, ImageElement]

_IMAGE_PATTERNS = re.compile(
    r"\b(?:figura|fig\.|figure|imagen|ilustraci[oó]n)\s*\d+",
    re.IGNORECASE,
)
_TABLE_PATTERNS = re.compile(
    r"\b(?:tabla|table|cuadro)\s*\d+",
    re.IGNORECASE,
)


class SemanticModulator:
    MAX_CONTENT_CHARS = 2000  # reduced from 3000 — still enough context, faster tokens
    PAGE_GAP_THRESHOLD = 2
    LLM_WORKERS = int(os.getenv("LLM_WORKERS", "3"))

    def __init__(self, api_key: str, skip_llm: bool = False):
        self.client = anthropic.Anthropic(api_key=api_key)
        self.skip_llm = skip_llm

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def modulate(
        self,
        texts: List[TextElement],
        tables: List[TableElement],
        images: List[ImageElement],
    ) -> List[SemanticModule]:
        all_elements = self._merge_and_sort(texts, tables, images)
        if not all_elements:
            return []

        groups = self._split_into_groups(texts, all_elements)

        # Step 1: collect structural data for all groups (no LLM yet)
        group_data = []
        for order, (heading_text, group_elements) in enumerate(groups, start=1):
            group_texts  = [e for e in group_elements if isinstance(e, TextElement)]
            group_tables = [e for e in group_elements if isinstance(e, TableElement)]
            group_images = [e for e in group_elements if isinstance(e, ImageElement)]

            image_refs, table_refs = self._detect_cross_references(
                group_texts, group_tables, group_images
            )
            pages = [e.page for e in group_elements]
            group_data.append({
                "order": order,
                "heading": heading_text,
                "elements": group_elements,
                "image_refs": image_refs,
                "table_refs": table_refs,
                "page_start": min(pages) if pages else 1,
                "page_end":   max(pages) if pages else 1,
            })

        # Step 2: generate metadata — parallel when LLM is enabled
        metadatas: List[Optional[Dict[str, str]]] = [None] * len(group_data)

        if self.skip_llm:
            for i, g in enumerate(group_data):
                metadatas[i] = {"titulo": g["heading"] or f"Sección {g['order']}", "resumen": ""}
        else:
            with ThreadPoolExecutor(max_workers=self.LLM_WORKERS) as executor:
                futures = {}
                for i, g in enumerate(group_data):
                    if i > 0 and i % self.LLM_WORKERS == 0:
                        time.sleep(0.5)   # brief pause every LLM_WORKERS submits
                    futures[executor.submit(
                        self._generate_module_metadata,
                        g["elements"],
                        g["heading"],
                    )] = i
                for future in as_completed(futures):
                    idx = futures[future]
                    try:
                        metadatas[idx] = future.result()
                    except Exception as exc:
                        heading = group_data[idx]["heading"]
                        logger.warning("metadata LLM falló (módulo %d): %s", idx + 1, exc)
                        metadatas[idx] = {
                            "titulo": heading or f"Sección {idx + 1}",
                            "resumen": "",
                        }

        # Step 3: assemble SemanticModule objects
        modules: List[SemanticModule] = []
        for i, g in enumerate(group_data):
            meta = metadatas[i] or {"titulo": g["heading"] or f"Sección {g['order']}", "resumen": ""}
            modules.append(
                SemanticModule(
                    title=meta["titulo"],
                    summary=meta["resumen"],
                    page_start=g["page_start"],
                    page_end=g["page_end"],
                    order=g["order"],
                    elements=g["elements"],
                    image_refs=g["image_refs"],
                    table_refs=g["table_refs"],
                )
            )

        return modules

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _merge_and_sort(
        self,
        texts: List[TextElement],
        tables: List[TableElement],
        images: List[ImageElement],
    ) -> List[AnyElement]:
        all_elements: List[AnyElement] = []
        all_elements.extend(texts)
        all_elements.extend(tables)
        all_elements.extend(images)
        all_elements.sort(key=lambda e: (e.page, e.bbox.y0))
        return all_elements

    def _split_into_groups(
        self,
        texts: List[TextElement],
        all_elements: List[AnyElement],
    ) -> List[Tuple[Optional[str], List[AnyElement]]]:
        if not all_elements:
            return []

        heading_ids = {t.element_id for t in texts if t.is_heading}

        groups: List[Tuple[Optional[str], List[AnyElement]]] = []
        current_heading: Optional[str] = None
        current_group: List[AnyElement] = []
        last_page: Optional[int] = None

        for element in all_elements:
            is_heading_element = (
                isinstance(element, TextElement) and element.element_id in heading_ids
            )
            page_gap = (
                abs(element.page - last_page) > self.PAGE_GAP_THRESHOLD
                if last_page is not None
                else False
            )

            if is_heading_element or (page_gap and current_group):
                if current_group:
                    groups.append((current_heading, current_group))
                current_heading = element.content if is_heading_element else None
                current_group = []

            current_group.append(element)
            last_page = element.page

        if current_group:
            groups.append((current_heading, current_group))

        if not groups:
            groups = [(None, all_elements)]

        return groups

    def _detect_cross_references(
        self,
        group_texts: List[TextElement],
        group_tables: List[TableElement],
        group_images: List[ImageElement],
    ) -> Tuple[List[str], List[str]]:
        combined_text = " ".join(t.content for t in group_texts).lower()
        image_refs: List[str] = []
        table_refs: List[str] = []
        if _IMAGE_PATTERNS.search(combined_text):
            image_refs = [img.element_id for img in group_images]
        if _TABLE_PATTERNS.search(combined_text):
            table_refs = [tbl.element_id for tbl in group_tables]
        return image_refs, table_refs

    @retry(
        retry=retry_if_exception_type((anthropic.RateLimitError, anthropic.APIStatusError)),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        stop=stop_after_attempt(3),
        retry_error_callback=_on_llm_exhausted,
    )
    def _generate_module_metadata(
        self,
        elements: List[AnyElement],
        heading: Optional[str],
    ) -> Dict[str, str]:
        content_parts: List[str] = []
        for el in elements:
            if isinstance(el, TextElement):
                content_parts.append(el.content)
            elif isinstance(el, TableElement):
                content_parts.append(f"[TABLA]\n{el.markdown}")
            elif isinstance(el, ImageElement):
                content_parts.append(f"[IMAGEN pág {el.page}]")

        content_snippet = "\n".join(content_parts)[: self.MAX_CONTENT_CHARS]
        heading_hint = f'Encabezado: "{heading}".\n' if heading else ""

        prompt = (
            f"{heading_hint}"
            "Dado el contenido de este módulo de documento, genera un título conciso "
            "y un resumen de 1-2 oraciones. "
            "Responde SOLO en JSON con keys 'titulo' y 'resumen'.\n\n"
            f"CONTENIDO:\n{content_snippet}"
        )

        # API call is NOT inside a try/except — RateLimitError and APIStatusError
        # must propagate so tenacity can intercept and retry them.
        response = self.client.messages.create(
            model="claude-haiku-4-5",
            max_tokens=300,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = response.content[0].text.strip()

        # JSON parsing is non-retryable; handle inline and return fallback.
        try:
            start = raw.find('{')
            end = raw.rfind('}')
            if start != -1 and end != -1 and end > start:
                data = json.loads(raw[start:end + 1])
            else:
                raise ValueError(f"No JSON encontrado: {raw[:80]}")
            return {
                "titulo": str(data.get("titulo", heading or "Sin título")),
                "resumen": str(data.get("resumen", "")),
            }
        except Exception as e:
            logger.warning("metadata LLM falló (parse): %s", e)
            return {"titulo": heading if heading else "Sin título", "resumen": ""}
