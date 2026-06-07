from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Set

from src.models.schemas import Entity, SemanticModule, TextElement

logger = logging.getLogger(__name__)

# Archivos de configuración opcionales (no es obligatorio que existan).
_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
_PATTERNS_FILE = _CONFIG_DIR / "entity_patterns.jsonl"
_BLACKLIST_FILE = _CONFIG_DIR / "entity_blacklist.txt"


class EntityExtractor:
    """Enriquece SemanticModules con entidades nombradas usando spaCy NER.

    Es genérico: funciona para cualquier tipo de documento porque se apoya en el
    reconocimiento de entidades del modelo de lenguaje, no en reglas de dominio.

    Limpieza de ruido (configurable):
      * **EntityRuler** — patrones de dominio opcionales (`config/entity_patterns.jsonl`)
        que tienen prioridad sobre el NER. Útil para capturar términos propios de
        un dominio (platos, fármacos, productos) que el modelo genérico no conoce.
      * **Filtro POS** — para las etiquetas genéricas del NER (PER/ORG/LOC/MISC)
        exige que el span contenga al menos un nombre propio (PROPN); descarta
        falsos positivos de nombres comunes capitalizados.
      * **Blacklist** — términos a descartar siempre (`config/entity_blacklist.txt`).

    El modelo se carga de forma perezosa y, si no está instalado, no rompe el
    pipeline: registra una advertencia y deja los módulos sin entidades.
    """

    # Etiquetas NER genéricas de es_core_news_md.
    DEFAULT_LABELS = {"PER", "ORG", "LOC", "MISC"}
    MIN_LEN = 3
    MAX_PER_MODULE = 40
    BATCH_SIZE = 16

    def __init__(
        self,
        model_name: Optional[str] = None,
        labels: Optional[set] = None,
        require_propn: Optional[bool] = None,
    ) -> None:
        self.model_name = model_name or os.getenv("SPACY_MODEL", "es_core_news_md")
        self.labels: Set[str] = set(labels) if labels else set(self.DEFAULT_LABELS)
        if require_propn is None:
            require_propn = os.getenv("ENTITY_REQUIRE_PROPN", "1") != "0"
        self.require_propn = require_propn

        self._patterns = self._load_patterns()        # patrones EntityRuler
        self._blacklist = self._load_blacklist()       # claves normalizadas a descartar
        # Las etiquetas de los patrones del ruler también son válidas.
        for p in self._patterns:
            if isinstance(p, dict) and p.get("label"):
                self.labels.add(p["label"])

        self._nlp = None
        self._load_failed = False

    # ── Carga de configuración opcional ──────────────────────────

    def _load_patterns(self) -> List[dict]:
        if not _PATTERNS_FILE.exists():
            return []
        patterns: List[dict] = []
        try:
            for line in _PATTERNS_FILE.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    patterns.append(json.loads(line))
            logger.info("EntityRuler: %d patrones cargados de %s", len(patterns), _PATTERNS_FILE.name)
        except Exception as exc:
            logger.warning("No se pudieron cargar patrones de %s: %s", _PATTERNS_FILE, exc)
        return patterns

    def _load_blacklist(self) -> Set[str]:
        if not _BLACKLIST_FILE.exists():
            return set()
        try:
            terms = {
                self._normalize(line)
                for line in _BLACKLIST_FILE.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")
            }
            terms.discard("")
            logger.info("Blacklist de entidades: %d términos", len(terms))
            return terms
        except Exception as exc:
            logger.warning("No se pudo cargar la blacklist %s: %s", _BLACKLIST_FILE, exc)
            return set()

    # ── Carga perezosa del modelo ────────────────────────────────

    def _ensure_model(self):
        if self._nlp is not None or self._load_failed:
            return self._nlp
        try:
            import spacy  # import local: spaCy es opcional

            # Mantenemos morphologizer (POS) para el filtro; quitamos parser/lemmatizer.
            self._nlp = spacy.load(self.model_name, exclude=["parser", "lemmatizer"])
            if self._patterns:
                ruler = self._nlp.add_pipe(
                    "entity_ruler", before="ner", config={"overwrite_ents": True}
                )
                ruler.add_patterns(self._patterns)
            logger.info("Modelo spaCy '%s' cargado para extracción de entidades", self.model_name)
        except Exception as exc:
            self._load_failed = True
            logger.warning(
                "No se pudo cargar el modelo spaCy '%s' (%s). "
                "Instálalo con: python -m spacy download %s. "
                "Continuando sin entidades.",
                self.model_name, exc, self.model_name,
            )
        return self._nlp

    # ── API pública ──────────────────────────────────────────────

    def enrich(self, modules: List[SemanticModule]) -> List[SemanticModule]:
        """Rellena `module.entities` in-place y devuelve la misma lista."""
        nlp = self._ensure_model()
        if nlp is None or not modules:
            return modules

        texts = [self._module_text(m) for m in modules]
        total = 0
        for module, doc in zip(modules, nlp.pipe(texts, batch_size=self.BATCH_SIZE)):
            module.entities = self._entities_from_doc(doc)
            total += len(module.entities)

        logger.info(
            "Entidades extraídas: %d en %d módulos (modelo %s)",
            total, len(modules), self.model_name,
        )
        return modules

    def extract_keys(self, text: str) -> Set[str]:
        """Devuelve el conjunto de claves normalizadas de entidades de un texto.

        Usado para el routing de consultas: extrae las entidades de la pregunta
        del usuario para localizar módulos que las mencionan.
        """
        nlp = self._ensure_model()
        if nlp is None or not text.strip():
            return set()
        return {e.key for e in self._entities_from_doc(nlp(text))}

    # ── Internos ─────────────────────────────────────────────────

    def _module_text(self, module: SemanticModule) -> str:
        return "\n".join(
            el.content for el in module.elements if isinstance(el, TextElement)
        )

    def _entities_from_doc(self, doc) -> List[Entity]:
        agg: Dict[str, dict] = {}
        for ent in doc.ents:
            if ent.label_ not in self.labels:
                continue
            text = ent.text.strip()
            if len(text) < self.MIN_LEN:
                continue
            # Filtro POS solo para las etiquetas genéricas del NER; los términos
            # del EntityRuler (etiquetas de dominio) lo omiten a propósito.
            if (
                self.require_propn
                and ent.label_ in self.DEFAULT_LABELS
                and not any(tok.pos_ == "PROPN" for tok in ent)
            ):
                continue
            key = self._normalize(text)
            if not key or key in self._blacklist:
                continue
            bucket = agg.get(key)
            if bucket is None:
                agg[key] = {"text": text, "label": ent.label_, "count": 1}
            else:
                bucket["count"] += 1
                if len(text) > len(bucket["text"]):
                    bucket["text"] = text

        entities = [
            Entity(text=b["text"], label=b["label"], key=key, count=b["count"])
            for key, b in agg.items()
        ]
        entities.sort(key=lambda e: e.count, reverse=True)
        return entities[: self.MAX_PER_MODULE]

    @staticmethod
    def _normalize(text: str) -> str:
        text = unicodedata.normalize("NFKD", text)
        text = "".join(c for c in text if not unicodedata.combining(c))
        text = re.sub(r"\s+", " ", text).strip().lower()
        return text.strip(" .,:;-_\"'()[]")
