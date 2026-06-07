from __future__ import annotations

import uuid
from enum import Enum
from typing import Any, List, Optional, Union

from pydantic import BaseModel, Field


class ElementType(str, Enum):
    TEXT = "text"
    TABLE = "table"
    IMAGE = "image"


class BoundingBox(BaseModel):
    x0: float
    y0: float
    x1: float
    y1: float


class TextElement(BaseModel):
    element_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: ElementType = ElementType.TEXT
    content: str
    page: int
    bbox: BoundingBox
    font_size: Optional[float] = None
    is_heading: bool = False


class TableElement(BaseModel):
    element_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: ElementType = ElementType.TABLE
    json_data: List[List[Any]]
    markdown: str
    page: int
    bbox: BoundingBox
    n_rows: int
    n_cols: int


class ImageElement(BaseModel):
    element_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: ElementType = ElementType.IMAGE
    file_path: str
    page: int
    bbox: BoundingBox
    format: str
    width: int
    height: int
    caption: str = ""


class Entity(BaseModel):
    """Entidad nombrada extraída con spaCy (PER, ORG, LOC, MISC, ...).

    `key` es la forma normalizada (minúsculas, espacios colapsados) que se usa
    para deduplicar la misma entidad mencionada con grafías ligeramente
    distintas. `count` es el nº de menciones dentro de un módulo.
    """
    entity_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    text: str               # forma para mostrar, p.ej. "Ministerio de Salud"
    label: str              # etiqueta spaCy: PER | ORG | LOC | MISC | ...
    key: str                # forma normalizada para deduplicar
    count: int = 1          # menciones dentro del módulo


class SemanticModule(BaseModel):
    module_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    title: str
    summary: str
    page_start: int
    page_end: int
    order: int
    elements: List[Union[TextElement, TableElement, ImageElement]]
    image_refs: List[str] = Field(default_factory=list)
    table_refs: List[str] = Field(default_factory=list)
    entities: List[Entity] = Field(default_factory=list)


class DocumentResult(BaseModel):
    doc_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    filename: str
    file_path: str
    hash_sha256: str
    total_pages: int
    total_elements: int
    modules: List[SemanticModule]
    extraction_date: str


# ── Hierarchical legal document model ────────────────────────────────────────
# Represents deep structure: Libro → Título → Capítulo → Artículo → Parágrafo.
# Coexists with the flat Document → Module model above; neither replaces the other.

class LegalNodeType(str, Enum):
    BOOK = "book"
    TITLE = "title"
    CHAPTER = "chapter"
    ARTICLE = "article"
    PARAGRAPH = "paragraph"
    ANNEX = "annex"


class LegalNode(BaseModel):
    node_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    node_type: LegalNodeType
    number: Optional[str] = None        # "5", "III", "2°", "Único"
    heading: str                         # texto completo del encabezado
    parent_id: Optional[str] = None
    doc_id: str
    page_start: int
    page_end: int
    elements: List[Union[TextElement, TableElement, ImageElement]]


# ── LLM-discovered semantic tree ─────────────────────────────────────────────
# Generic n-ary tree whose structure is determined at runtime by the LLM.
# Works for any document domain (recipes, legal texts, manuals, …).

class SemanticTreeNode(BaseModel):
    node_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    label: str                        # nombre del grupo/categoría descubierto por el LLM
    node_type: str = "group"          # "root" | "group" | "leaf"
    depth: int = 0
    parent_id: Optional[str] = None
    doc_id: str
    module_ids: List[str] = Field(default_factory=list)   # IDs de SemanticModule asignados
    children: List["SemanticTreeNode"] = Field(default_factory=list)
    item_count: int = 0               # total de módulos en este nodo y sus descendientes

SemanticTreeNode.model_rebuild()      # necesario para la referencia circular


class SemanticTree(BaseModel):
    tree_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    doc_id: str
    filename: str
    root: SemanticTreeNode
    total_nodes: int = 0
    max_depth_reached: int = 0
