from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

import pdfplumber

from src.enrichment.entity_extractor import EntityExtractor
from src.extractor.image_extractor import ImageExtractor
from src.extractor.table_extractor import TableExtractor
from src.extractor.text_extractor import TextExtractor
from src.logger import setup_logging
from src.models.schemas import DocumentResult
from src.modulator.semantic_modulator import SemanticModulator
from src.utils import compute_sha256

logger = logging.getLogger(__name__)


def process_document(
    pdf_path: str,
    output_dir: Path,
    api_key: str,
    max_pages: Optional[int] = None,
    skip_llm: bool = False,
    skip_entities: bool = False,
) -> DocumentResult:
    pdf_path_obj = Path(pdf_path)
    filename = pdf_path_obj.name

    logger.info("Calculando hash SHA-256...")
    doc_hash = compute_sha256(pdf_path)

    if max_pages:
        logger.info("Procesando solo las primeras %d páginas", max_pages)

    # ── Fase 1A: Texto ──────────────────────────────────────────────────
    logger.info("[1/3] Extrayendo texto...")
    text_extractor = TextExtractor(pdf_path, max_pages=max_pages)
    texts = text_extractor.extract()
    logger.info("%d bloques de texto extraídos", len(texts))

    # ── Fase 1B: Tablas ─────────────────────────────────────────────────
    logger.info("[2/3] Extrayendo tablas...")
    table_extractor = TableExtractor(pdf_path, max_pages=max_pages)
    tables = table_extractor.extract()
    logger.info("%d tablas extraídas", len(tables))

    # ── Fase 1C: Imágenes ───────────────────────────────────────────────
    logger.info("[3/3] Extrayendo imágenes...")
    images_dir = output_dir / "images"
    image_extractor = ImageExtractor(pdf_path, str(images_dir), doc_hash, max_pages=max_pages)
    images = image_extractor.extract()
    logger.info("%d imágenes extraídas", len(images))

    total_elements = len(texts) + len(tables) + len(images)

    # ── Fase 2: Modularización semántica ────────────────────────────────
    if skip_llm:
        logger.info("[4/4] Modularizando (sin LLM — modo rápido)...")
    else:
        logger.info("[4/4] Modularizando semánticamente (llamando a LLM)...")

    modulator = SemanticModulator(api_key=api_key, skip_llm=skip_llm)
    modules = modulator.modulate(texts, tables, images)
    logger.info("%d módulos semánticos generados", len(modules))

    # ── Fase 2B: Entidades (spaCy NER) ──────────────────────────────────
    if skip_entities:
        logger.info("[5/5] Entidades omitidas (--skip-entities)")
    else:
        logger.info("[5/5] Extrayendo entidades (spaCy NER)...")
        EntityExtractor().enrich(modules)

    # Página real del documento, no el máximo de páginas que contienen elementos
    with pdfplumber.open(pdf_path) as _pdf:
        total_pages = len(_pdf.pages)

    return DocumentResult(
        filename=filename,
        file_path=str(pdf_path_obj.resolve()),
        hash_sha256=doc_hash,
        total_pages=total_pages,
        total_elements=total_elements,
        modules=modules,
        extraction_date=datetime.utcnow().isoformat() + "Z",
    )


def print_module_summary(result: DocumentResult) -> None:
    logger.info("─" * 60)
    logger.info("Resumen de módulos — %s", result.filename)
    logger.info("─" * 60)
    for module in result.modules:
        n = len(module.elements)
        pages = (
            f"pág {module.page_start}"
            if module.page_start == module.page_end
            else f"págs {module.page_start}-{module.page_end}"
        )
        logger.info('Módulo %d: "%s" (%s, %d elementos)', module.order, module.title, pages, n)
        if module.summary:
            preview = module.summary[:100].replace("\n", " ")
            if len(module.summary) > 100:
                preview += "..."
            logger.info("    %s", preview)
    logger.info("─" * 60)


if __name__ == "__main__":
    import argparse
    from dotenv import load_dotenv

    def parse_args() -> argparse.Namespace:
        parser = argparse.ArgumentParser(
            description="Pipeline de indexación inteligente de PDFs (Fases 1 y 2)"
        )
        parser.add_argument(
            "--max-pages",
            type=int,
            default=None,
            metavar="N",
            help="Procesar solo las primeras N páginas (útil para pruebas rápidas)",
        )
        parser.add_argument(
            "--skip-llm",
            action="store_true",
            help="Omitir llamadas al LLM en la modularización (usa headings como títulos)",
        )
        parser.add_argument(
            "--skip-entities",
            action="store_true",
            help="Omitir extracción de entidades con spaCy",
        )
        parser.add_argument(
            "--docs-dir",
            type=Path,
            default=Path("docs"),
            metavar="DIR",
            help="Directorio con los PDFs a procesar (default: docs/)",
        )
        return parser.parse_args()

    def main() -> None:
        load_dotenv()
        setup_logging()
        args = parse_args()

        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise EnvironmentError("ANTHROPIC_API_KEY no está definida en .env")

        docs_dir: Path = args.docs_dir
        output_dir = Path("output")
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "modules").mkdir(parents=True, exist_ok=True)
        (output_dir / "images").mkdir(parents=True, exist_ok=True)
        (output_dir / "tables").mkdir(parents=True, exist_ok=True)

        pdfs = list(docs_dir.glob("*.pdf"))
        if not pdfs:
            logger.warning("No se encontraron PDFs en %s/", docs_dir)
            return

        for pdf_path in pdfs:
            logger.info("=" * 60)
            logger.info("Procesando: %s", pdf_path.name)
            if args.max_pages:
                logger.info("Modo: primeras %d páginas", args.max_pages)
            if args.skip_llm:
                logger.info("Modo: sin LLM (rápido)")
            logger.info("=" * 60)

            try:
                result = process_document(
                    str(pdf_path),
                    output_dir,
                    api_key,
                    max_pages=args.max_pages,
                    skip_llm=args.skip_llm,
                    skip_entities=args.skip_entities,
                )
            except Exception:
                logger.exception("No se pudo procesar %s", pdf_path.name)
                continue

            output_file = output_dir / "modules" / f"{result.doc_id}.json"
            with open(output_file, "w", encoding="utf-8") as f:
                f.write(result.model_dump_json(indent=2))

            logger.info("Páginas        : %d", result.total_pages)
            logger.info("Elementos      : %d", result.total_elements)
            logger.info("Módulos        : %d", len(result.modules))
            logger.info("Resultado JSON : %s", output_file)

            print_module_summary(result)

    main()
