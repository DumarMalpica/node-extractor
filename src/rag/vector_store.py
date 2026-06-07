from __future__ import annotations

import logging
from typing import List

import chromadb
from sentence_transformers import SentenceTransformer

from src.models.schemas import SemanticModule

logger = logging.getLogger(__name__)

_EMBED_MODEL = "all-MiniLM-L6-v2"
_CHROMA_DIR = "./chroma_db"


class VectorStore:
    def __init__(self, persist_dir: str = _CHROMA_DIR):
        self._client = chromadb.PersistentClient(path=persist_dir)
        self._model = SentenceTransformer(_EMBED_MODEL)
        logger.info("VectorStore listo (modelo: %s, dir: %s)", _EMBED_MODEL, persist_dir)

    # ── Helpers ──────────────────────────────────────────────────

    def _coll_name(self, doc_id: str) -> str:
        # ChromaDB: 3–63 chars, alphanumeric/hyphen/underscore
        return f"doc_{doc_id}"[:63]

    def has_collection(self, doc_id: str) -> bool:
        try:
            self._client.get_collection(self._coll_name(doc_id))
            return True
        except Exception:
            return False

    # ── Public API ───────────────────────────────────────────────

    def index_document(self, doc_id: str, modules: List[SemanticModule]) -> None:
        """Embed and store each module's summary+title in a per-document collection."""
        if not modules:
            return
        name = self._coll_name(doc_id)
        collection = self._client.get_or_create_collection(
            name,
            metadata={"hnsw:space": "cosine"},
        )
        if collection.count() > 0:
            logger.info("Colección %s ya indexada (%d docs), saltando.", name, collection.count())
            return

        texts = [f"{m.summary} {m.title}" for m in modules]
        ids = [m.module_id for m in modules]
        metadatas = [
            {
                "module_id": m.module_id,
                "title": m.title,
                "page_start": m.page_start,
                "page_end": m.page_end,
            }
            for m in modules
        ]
        embeddings = self._model.encode(texts, show_progress_bar=False).tolist()
        collection.add(ids=ids, embeddings=embeddings, documents=texts, metadatas=metadatas)
        logger.info("Indexados %d módulos en colección %s", len(modules), name)

    def search(self, doc_id: str, query: str, n_results: int = 5) -> List[dict]:
        """Return up to n_results metadata dicts ranked by semantic similarity.

        Returns [] if the collection does not exist (document not yet indexed).
        """
        name = self._coll_name(doc_id)
        try:
            collection = self._client.get_collection(name)
        except Exception:
            return []
        count = collection.count()
        if count == 0:
            return []
        query_embedding = self._model.encode([query], show_progress_bar=False).tolist()
        results = collection.query(
            query_embeddings=query_embedding,
            n_results=min(n_results, count),
        )
        return results.get("metadatas", [[]])[0]

    # ── Recipe-level index (finer granularity than modules) ──────

    def _recipe_coll_name(self, doc_id: str) -> str:
        return f"recipes_{doc_id}"[:63]

    def has_recipe_collection(self, doc_id: str) -> bool:
        try:
            self._client.get_collection(self._recipe_coll_name(doc_id))
            return True
        except Exception:
            return False

    def index_recipes(self, doc_id: str, classified: List[dict]) -> None:
        """Index individual recipe names for precise per-recipe retrieval.

        `classified` is the list returned by RecipeGraphBuilder.build():
        [{recipe_name, module_id, dietary_type, main_ingredient}, ...]
        """
        if not classified:
            return
        name = self._recipe_coll_name(doc_id)
        collection = self._client.get_or_create_collection(
            name, metadata={"hnsw:space": "cosine"}
        )
        if collection.count() > 0:
            logger.info("Colección %s ya indexada, saltando.", name)
            return

        # Embed the recipe name — that's the unit of retrieval
        ids = [f"{doc_id}_{i}" for i in range(len(classified))]
        texts = [r["recipe_name"] for r in classified]
        metadatas = [
            {
                "recipe_name": r["recipe_name"],
                "module_id": r["module_id"],
                "dietary_type": r.get("dietary_type", ""),
                "main_ingredient": r.get("main_ingredient", ""),
            }
            for r in classified
        ]
        embeddings = self._model.encode(texts, show_progress_bar=False).tolist()
        collection.add(ids=ids, embeddings=embeddings, documents=texts, metadatas=metadatas)
        logger.info("Indexadas %d recetas en colección %s", len(classified), name)

    def search_recipes(self, doc_id: str, query: str, n_results: int = 5) -> List[dict]:
        """Search the recipe-level collection.

        Returns [{recipe_name, module_id, dietary_type, main_ingredient}, ...]
        or [] if the collection does not exist.
        """
        name = self._recipe_coll_name(doc_id)
        try:
            collection = self._client.get_collection(name)
        except Exception:
            return []
        count = collection.count()
        if count == 0:
            return []
        query_embedding = self._model.encode([query], show_progress_bar=False).tolist()
        results = collection.query(
            query_embeddings=query_embedding,
            n_results=min(n_results, count),
        )
        return results.get("metadatas", [[]])[0]
