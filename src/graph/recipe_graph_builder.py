from __future__ import annotations

import json
import logging
import re
from typing import Dict, List

import anthropic
from neo4j import GraphDatabase, Driver

from src.models.schemas import SemanticModule

logger = logging.getLogger(__name__)

# ── Prompts ───────────────────────────────────────────────────────────────────

_EXTRACT_SYSTEM = (
    "Eres un extractor de recetas. Responde SIEMPRE con JSON válido, sin texto adicional."
)

_EXTRACT_USER_TMPL = """\
Del siguiente listado de secciones de un recetario, extrae TODOS los nombres de recetas \
individuales que aparezcan (no categorías generales, sino platos concretos).
Para cada receta indica el module_id de la sección donde aparece.

{modules_text}

Responde SOLO en JSON (array):
[{{"recipe_name": "Nombre exacto del plato", "module_id": "id-del-modulo"}}, ...]
"""

_CLASSIFY_SYSTEM = (
    "Eres un clasificador de recetas. Responde SIEMPRE con JSON válido, sin texto adicional."
)

_CLASSIFY_USER_TMPL = """\
Para cada receta de la lista determina:
- dietary_type: "Vegetariano" o "Carnivoro"
- main_ingredient: familia principal en UNA palabra en español
  (Cordero, Pollo, Cerdo, Res, Pescado, Mariscos, Pavo, Verduras, Legumbres, Huevo, etc.)

Lista (en orden):
{recipe_list}

Responde SOLO en JSON con el MISMO ORDEN que la lista:
[{{"name": "...", "dietary_type": "...", "main_ingredient": "..."}}, ...]
"""


def _strip_fence(text: str) -> str:
    return re.sub(r"^```[^\n]*\n?|```\s*$", "", text.strip(), flags=re.MULTILINE).strip()


# ── Main class ────────────────────────────────────────────────────────────────

class RecipeGraphBuilder:
    """Extracts individual recipes from SemanticModules, classifies them via LLM,
    and persists a domain-specific hierarchy in Neo4j:

        (:Document)-[:HAS_RECIPE_BOOK]->(:RecipeBook)
          -[:HAS_CATEGORY]->(:DietaryCategory {name: "Carnivoro"})
            -[:HAS_FAMILY]->(:IngredientFamily {name: "Cordero"})
              -[:HAS_RECIPE]->(:Recipe {name: "Carnero a la Plancha"})
    """

    def __init__(self, uri: str, user: str, password: str):
        self._driver: Driver = GraphDatabase.driver(uri, auth=(user, password))

    def close(self) -> None:
        self._driver.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    # ── Public API ───────────────────────────────────────────────

    def build(
        self,
        doc_id: str,
        filename: str,
        modules: List[SemanticModule],
        api_key: str,
    ) -> List[Dict[str, str]]:
        """Extract recipes, classify them, persist graph. Returns classified dicts."""
        recipes = self._extract_recipes(modules, api_key)
        if not recipes:
            logger.info("No se encontraron recetas individuales en %s", filename)
            return []

        classified = self._classify_recipes(recipes, api_key)
        self._persist(doc_id, filename, classified)
        logger.info(
            "%d recetas persistidas en grafo (doc %s)", len(classified), doc_id
        )
        return classified

    # ── LLM calls ────────────────────────────────────────────────

    def _extract_recipes(
        self, modules: List[SemanticModule], api_key: str
    ) -> List[Dict[str, str]]:
        lines = [
            f'module_id="{m.module_id}" título="{m.title}" resumen="{m.summary[:300]}"'
            for m in modules
        ]
        prompt = _EXTRACT_USER_TMPL.format(modules_text="\n".join(lines))
        client = anthropic.Anthropic(api_key=api_key)
        try:
            resp = client.messages.create(
                model="claude-haiku-4-5",
                max_tokens=4096,
                system=_EXTRACT_SYSTEM,
                messages=[{"role": "user", "content": prompt}],
            )
            return json.loads(_strip_fence(resp.content[0].text))
        except Exception as e:
            logger.warning("Error extrayendo recetas vía LLM: %s", e)
            return []

    def _classify_recipes(
        self, recipes: List[Dict[str, str]], api_key: str
    ) -> List[Dict[str, str]]:
        recipe_list = "\n".join(
            f"{i + 1}. {r['recipe_name']}" for i, r in enumerate(recipes)
        )
        prompt = _CLASSIFY_USER_TMPL.format(recipe_list=recipe_list)
        client = anthropic.Anthropic(api_key=api_key)
        try:
            resp = client.messages.create(
                model="claude-haiku-4-5",
                max_tokens=4096,
                system=_CLASSIFY_SYSTEM,
                messages=[{"role": "user", "content": prompt}],
            )
            classifications: List[dict] = json.loads(_strip_fence(resp.content[0].text))
        except Exception as e:
            logger.warning("Error clasificando recetas vía LLM: %s", e)
            classifications = []

        # Merge by position (LLM preserves order)
        result = []
        for i, r in enumerate(recipes):
            cls = classifications[i] if i < len(classifications) else {}
            result.append({
                "recipe_name": r["recipe_name"],
                "module_id": r["module_id"],
                "dietary_type": cls.get("dietary_type", "Carnivoro"),
                "main_ingredient": cls.get("main_ingredient", "Sin clasificar"),
            })
        return result

    # ── Neo4j persistence ─────────────────────────────────────────

    def _persist(
        self, doc_id: str, filename: str, classified: List[Dict[str, str]]
    ) -> None:
        with self._driver.session() as session:
            self._setup_schema(session)
            self._create_recipe_book(session, doc_id, filename)
            for item in classified:
                self._upsert_recipe(session, doc_id, item)

    def _setup_schema(self, session) -> None:
        for stmt in [
            "CREATE CONSTRAINT recipe_book_id IF NOT EXISTS "
            "FOR (rb:RecipeBook) REQUIRE rb.doc_id IS UNIQUE",
            "CREATE INDEX diet_cat IF NOT EXISTS "
            "FOR (d:DietaryCategory) ON (d.doc_id, d.name)",
            "CREATE INDEX ing_fam IF NOT EXISTS "
            "FOR (f:IngredientFamily) ON (f.doc_id, f.name)",
            "CREATE INDEX recipe_node IF NOT EXISTS "
            "FOR (r:Recipe) ON (r.doc_id, r.name)",
        ]:
            try:
                session.run(stmt)
            except Exception as e:
                logger.warning("RecipeBook schema: %s", e)

    def _create_recipe_book(self, session, doc_id: str, filename: str) -> None:
        session.run(
            """
            MATCH (d:Document {doc_id: $doc_id})
            MERGE (rb:RecipeBook {doc_id: $doc_id})
            SET rb.filename = $filename
            MERGE (d)-[:HAS_RECIPE_BOOK]->(rb)
            """,
            doc_id=doc_id,
            filename=filename,
        )

    def _upsert_recipe(self, session, doc_id: str, item: Dict[str, str]) -> None:
        session.run(
            """
            MATCH (rb:RecipeBook {doc_id: $doc_id})
            MERGE (dc:DietaryCategory {doc_id: $doc_id, name: $dietary_type})
            MERGE (rb)-[:HAS_CATEGORY]->(dc)
            MERGE (fam:IngredientFamily {doc_id: $doc_id, name: $main_ingredient})
            MERGE (dc)-[:HAS_FAMILY]->(fam)
            MERGE (rec:Recipe {doc_id: $doc_id, name: $recipe_name})
            SET rec.module_id = $module_id
            MERGE (fam)-[:HAS_RECIPE]->(rec)
            """,
            doc_id=doc_id,
            dietary_type=item["dietary_type"],
            main_ingredient=item["main_ingredient"],
            recipe_name=item["recipe_name"],
            module_id=item["module_id"],
        )
