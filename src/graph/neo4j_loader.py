from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List

from neo4j import GraphDatabase, Driver

from src.models.schemas import (
    DocumentResult,
    ImageElement,
    LegalNode,
    SemanticModule,
    SemanticTree,
    SemanticTreeNode,
    TableElement,
    TextElement,
)


logger = logging.getLogger(__name__)

CONSTRAINTS = [
    "CREATE CONSTRAINT doc_id IF NOT EXISTS FOR (d:Document) REQUIRE d.doc_id IS UNIQUE",
    "CREATE CONSTRAINT module_id IF NOT EXISTS FOR (m:Module) REQUIRE m.module_id IS UNIQUE",
    "CREATE CONSTRAINT element_id IF NOT EXISTS FOR (e:TextElement) REQUIRE e.element_id IS UNIQUE",
    "CREATE CONSTRAINT table_id IF NOT EXISTS FOR (t:TableElement) REQUIRE t.element_id IS UNIQUE",
    "CREATE CONSTRAINT image_id IF NOT EXISTS FOR (i:ImageElement) REQUIRE i.element_id IS UNIQUE",
    "CREATE CONSTRAINT tree_node_id IF NOT EXISTS "
    "FOR (n:SemanticNode) REQUIRE n.node_id IS UNIQUE",
    # Entidad global: deduplicada por (key, label) para conectar módulos
    # (incluso de documentos distintos) que mencionan la misma entidad.
    "CREATE CONSTRAINT entity_key IF NOT EXISTS "
    "FOR (e:Entity) REQUIRE (e.key, e.label) IS UNIQUE",
]

INDEXES = [
    "CREATE INDEX module_page IF NOT EXISTS FOR (m:Module) ON (m.page_start)",
    "CREATE INDEX text_page IF NOT EXISTS FOR (e:TextElement) ON (e.page)",
    "CREATE INDEX text_heading IF NOT EXISTS FOR (e:TextElement) ON (e.is_heading)",
    "CREATE INDEX table_page IF NOT EXISTS FOR (t:TableElement) ON (t.page)",
    "CREATE INDEX image_page IF NOT EXISTS FOR (i:ImageElement) ON (i.page)",
    "CREATE INDEX semantic_node_doc IF NOT EXISTS FOR (n:SemanticNode) ON (n.doc_id)",
    "CREATE INDEX semantic_node_depth IF NOT EXISTS FOR (n:SemanticNode) ON (n.depth)",
    "CREATE INDEX entity_label IF NOT EXISTS FOR (e:Entity) ON (e.label)",
]


class Neo4jLoader:
    def __init__(self, uri: str, user: str, password: str):
        self.driver: Driver = GraphDatabase.driver(uri, auth=(user, password))

    def close(self):
        self.driver.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def setup_schema(self) -> None:
        with self.driver.session() as session:
            for stmt in CONSTRAINTS:
                try:
                    session.run(stmt)
                except Exception as e:
                    logger.warning("Constraint: %s", e)
            for stmt in INDEXES:
                try:
                    session.run(stmt)
                except Exception as e:
                    logger.warning("Index: %s", e)

    def load_document(self, result: DocumentResult) -> None:
        logger.info("Cargando documento: %s", result.filename)
        with self.driver.session() as session:
            self._create_document_node(session, result)

            for module in result.modules:
                self._create_module_node(session, result.doc_id, module)
                self._create_elements(session, module)
                self._create_cross_ref_rels(session, module)
                self._create_entities(session, module)

            # Link modules sequentially: Module(n) -[:NEXT]-> Module(n+1)
            self._link_modules_sequentially(session, result.doc_id, result.modules)

        logger.info("%d módulos cargados en Neo4j", len(result.modules))

    @classmethod
    def load_from_json(cls, json_path: str, uri: str, user: str, password: str) -> None:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        result = DocumentResult.model_validate(data)
        with cls(uri, user, password) as loader:
            loader.setup_schema()
            loader.load_document(result)

    # ------------------------------------------------------------------
    # Node creation
    # ------------------------------------------------------------------

    def _create_document_node(self, session, result: DocumentResult) -> None:
        session.run(
            """
            MERGE (d:Document {doc_id: $doc_id})
            SET d.filename       = $filename,
                d.file_path      = $file_path,
                d.hash_sha256    = $hash_sha256,
                d.total_pages    = $total_pages,
                d.total_elements = $total_elements,
                d.extraction_date = $extraction_date
            """,
            doc_id=result.doc_id,
            filename=result.filename,
            file_path=result.file_path,
            hash_sha256=result.hash_sha256,
            total_pages=result.total_pages,
            total_elements=result.total_elements,
            extraction_date=result.extraction_date,
        )

    def _create_module_node(self, session, doc_id: str, module: SemanticModule) -> None:
        session.run(
            """
            MERGE (m:Module {module_id: $module_id})
            SET m.title      = $title,
                m.summary    = $summary,
                m.page_start = $page_start,
                m.page_end   = $page_end,
                m.order      = $order
            WITH m
            MATCH (d:Document {doc_id: $doc_id})
            MERGE (d)-[:HAS_MODULE {order: $order}]->(m)
            """,
            module_id=module.module_id,
            title=module.title,
            summary=module.summary,
            page_start=module.page_start,
            page_end=module.page_end,
            order=module.order,
            doc_id=doc_id,
        )

    def _create_elements(self, session, module: SemanticModule) -> None:
        for pos, element in enumerate(module.elements):
            if isinstance(element, TextElement):
                self._create_text_element(session, module.module_id, element, pos)
            elif isinstance(element, TableElement):
                self._create_table_element(session, module.module_id, element, pos)
            elif isinstance(element, ImageElement):
                self._create_image_element(session, module.module_id, element, pos)

    def _create_text_element(self, session, module_id: str, el: TextElement, pos: int) -> None:
        _limit = 500
        if len(el.content) > _limit:
            logger.warning(
                "Truncando contenido de elemento %s: %d chars → %d",
                el.element_id, len(el.content), _limit,
            )
        content = el.content[:_limit]
        session.run(
            """
            MERGE (e:TextElement {element_id: $element_id})
            SET e.content    = $content,
                e.page       = $page,
                e.font_size  = $font_size,
                e.is_heading = $is_heading,
                e.bbox_x0    = $x0, e.bbox_y0 = $y0,
                e.bbox_x1    = $x1, e.bbox_y1 = $y1
            WITH e
            MATCH (m:Module {module_id: $module_id})
            MERGE (m)-[:CONTAINS {position: $pos, type: 'text'}]->(e)
            """,
            element_id=el.element_id,
            content=content,
            page=el.page,
            font_size=el.font_size,
            is_heading=el.is_heading,
            x0=el.bbox.x0, y0=el.bbox.y0,
            x1=el.bbox.x1, y1=el.bbox.y1,
            module_id=module_id,
            pos=pos,
        )

    def _create_table_element(self, session, module_id: str, el: TableElement, pos: int) -> None:
        _limit = 2000
        if len(el.markdown) > _limit:
            logger.warning(
                "Truncando contenido de elemento %s: %d chars → %d",
                el.element_id, len(el.markdown), _limit,
            )
        markdown = el.markdown[:_limit]
        session.run(
            """
            MERGE (t:TableElement {element_id: $element_id})
            SET t.markdown = $markdown,
                t.page     = $page,
                t.n_rows   = $n_rows,
                t.n_cols   = $n_cols,
                t.bbox_x0  = $x0, t.bbox_y0 = $y0,
                t.bbox_x1  = $x1, t.bbox_y1 = $y1
            WITH t
            MATCH (m:Module {module_id: $module_id})
            MERGE (m)-[:CONTAINS {position: $pos, type: 'table'}]->(t)
            """,
            element_id=el.element_id,
            markdown=markdown,
            page=el.page,
            n_rows=el.n_rows,
            n_cols=el.n_cols,
            x0=el.bbox.x0, y0=el.bbox.y0,
            x1=el.bbox.x1, y1=el.bbox.y1,
            module_id=module_id,
            pos=pos,
        )

    def _create_image_element(self, session, module_id: str, el: ImageElement, pos: int) -> None:
        session.run(
            """
            MERGE (i:ImageElement {element_id: $element_id})
            SET i.file_path = $file_path,
                i.page      = $page,
                i.format    = $format,
                i.width     = $width,
                i.height    = $height,
                i.caption   = $caption,
                i.bbox_x0   = $x0, i.bbox_y0 = $y0,
                i.bbox_x1   = $x1, i.bbox_y1 = $y1
            WITH i
            MATCH (m:Module {module_id: $module_id})
            MERGE (m)-[:CONTAINS {position: $pos, type: 'image'}]->(i)
            """,
            element_id=el.element_id,
            file_path=el.file_path,
            page=el.page,
            format=el.format,
            width=el.width,
            height=el.height,
            caption=el.caption,
            x0=el.bbox.x0, y0=el.bbox.y0,
            x1=el.bbox.x1, y1=el.bbox.y1,
            module_id=module_id,
            pos=pos,
        )

    # ------------------------------------------------------------------
    # Relationships
    # ------------------------------------------------------------------

    def _create_cross_ref_rels(self, session, module: SemanticModule) -> None:
        for img_id in module.image_refs:
            session.run(
                """
                MATCH (m:Module {module_id: $module_id})
                MATCH (i:ImageElement {element_id: $element_id})
                MERGE (m)-[:REFERENCES_IMAGE]->(i)
                """,
                module_id=module.module_id,
                element_id=img_id,
            )
        for tbl_id in module.table_refs:
            session.run(
                """
                MATCH (m:Module {module_id: $module_id})
                MATCH (t:TableElement {element_id: $element_id})
                MERGE (m)-[:REFERENCES_TABLE]->(t)
                """,
                module_id=module.module_id,
                element_id=tbl_id,
            )

    def _create_entities(self, session, module: SemanticModule) -> None:
        """Crea/actualiza nodos (:Entity) globales y aristas Module-[:MENTIONS]->Entity.

        La entidad se deduplica por (key, label), de modo que dos módulos —del
        mismo o de distinto documento— que mencionan la misma entidad apuntan al
        MISMO nodo, conectando el grafo de forma transversal.
        """
        if not module.entities:
            return
        rows = [
            {"key": e.key, "label": e.label, "text": e.text, "count": e.count}
            for e in module.entities
        ]
        session.run(
            """
            MATCH (m:Module {module_id: $module_id})
            UNWIND $entities AS ent
            MERGE (e:Entity {key: ent.key, label: ent.label})
            SET e.text = ent.text
            MERGE (m)-[r:MENTIONS]->(e)
            SET r.count = ent.count
            """,
            module_id=module.module_id,
            entities=rows,
        )

    def _link_modules_sequentially(
        self, session, doc_id: str, modules: List[SemanticModule]
    ) -> None:
        sorted_modules = sorted(modules, key=lambda m: m.order)
        for i in range(len(sorted_modules) - 1):
            session.run(
                """
                MATCH (a:Module {module_id: $id_a})
                MATCH (b:Module {module_id: $id_b})
                MERGE (a)-[:NEXT]->(b)
                """,
                id_a=sorted_modules[i].module_id,
                id_b=sorted_modules[i + 1].module_id,
            )

    # ------------------------------------------------------------------
    # Legal hierarchy (LegalNode)
    # ------------------------------------------------------------------

    def load_legal_nodes(self, doc_id: str, nodes: List[LegalNode]) -> None:
        """Persist a list of LegalNode objects as a hierarchy in Neo4j.

        Creates:
          - (:LegalNode) nodes with full metadata.
          - (:Document)-[:HAS_LEGAL_NODE]->(:LegalNode) edges.
          - (:LegalNode)-[:HAS_CHILD]->(:LegalNode) parent→child edges.
        """
        with self.driver.session() as session:
            self._setup_legal_schema(session)
            for node in nodes:
                self._create_legal_node(session, node)
            for node in nodes:
                self._link_legal_node_to_document(session, doc_id, node.node_id)
            for node in nodes:
                if node.parent_id:
                    self._link_legal_node_to_parent(session, node.parent_id, node.node_id)
        logger.info("%d nodos legales cargados en Neo4j para doc %s", len(nodes), doc_id)

    def _setup_legal_schema(self, session) -> None:
        stmts = [
            "CREATE CONSTRAINT legal_node_id IF NOT EXISTS "
            "FOR (n:LegalNode) REQUIRE n.node_id IS UNIQUE",
            "CREATE INDEX legal_node_type IF NOT EXISTS "
            "FOR (n:LegalNode) ON (n.node_type)",
            "CREATE INDEX legal_node_doc IF NOT EXISTS "
            "FOR (n:LegalNode) ON (n.doc_id)",
        ]
        for stmt in stmts:
            try:
                session.run(stmt)
            except Exception as e:
                logger.warning("LegalNode schema: %s", e)

    def _create_legal_node(self, session, node: LegalNode) -> None:
        session.run(
            """
            MERGE (n:LegalNode {node_id: $node_id})
            SET n.node_type  = $node_type,
                n.number     = $number,
                n.heading    = $heading,
                n.doc_id     = $doc_id,
                n.page_start = $page_start,
                n.page_end   = $page_end
            """,
            node_id=node.node_id,
            node_type=node.node_type.value,
            number=node.number,
            heading=node.heading,
            doc_id=node.doc_id,
            page_start=node.page_start,
            page_end=node.page_end,
        )

    def _link_legal_node_to_document(self, session, doc_id: str, node_id: str) -> None:
        session.run(
            """
            MATCH (d:Document {doc_id: $doc_id})
            MATCH (n:LegalNode {node_id: $node_id})
            MERGE (d)-[:HAS_LEGAL_NODE]->(n)
            """,
            doc_id=doc_id,
            node_id=node_id,
        )

    def _link_legal_node_to_parent(
        self, session, parent_id: str, child_id: str
    ) -> None:
        session.run(
            """
            MATCH (parent:LegalNode {node_id: $parent_id})
            MATCH (child:LegalNode  {node_id: $child_id})
            MERGE (parent)-[:HAS_CHILD]->(child)
            """,
            parent_id=parent_id,
            child_id=child_id,
        )

    # ------------------------------------------------------------------
    # Semantic tree  (SemanticTreeNode / SemanticTree)
    # ------------------------------------------------------------------

    def load_semantic_tree(self, tree: SemanticTree) -> None:
        """Persist a SemanticTree as a hierarchy of :SemanticNode nodes.

        Nodes are written in DFS pre-order so every parent already exists
        when its children's HAS_CHILD relationships are created.
        """
        with self.driver.session() as session:
            self._persist_node(session, tree.root, tree.doc_id)
        logger.info(
            "Árbol semántico persistido: %d nodos para doc %s",
            tree.total_nodes,
            tree.doc_id,
        )

    def _persist_node(
        self, session, node: SemanticTreeNode, doc_id: str
    ) -> None:
        # 1. Upsert the node itself
        session.run(
            """
            MERGE (n:SemanticNode {node_id: $node_id})
            SET n.label      = $label,
                n.node_type  = $node_type,
                n.depth      = $depth,
                n.doc_id     = $doc_id,
                n.item_count = $item_count
            """,
            node_id=node.node_id,
            label=node.label,
            node_type=node.node_type,
            depth=node.depth,
            doc_id=doc_id,
            item_count=node.item_count,
        )

        # 2. Parent → child edge (parent was already persisted in pre-order)
        if node.parent_id:
            session.run(
                """
                MATCH (p:SemanticNode {node_id: $parent_id})
                MATCH (c:SemanticNode {node_id: $node_id})
                MERGE (p)-[:HAS_CHILD]->(c)
                """,
                parent_id=node.parent_id,
                node_id=node.node_id,
            )

        # 3. Document → root edge
        if node.depth == 0:
            session.run(
                """
                MATCH (d:Document {doc_id: $doc_id})
                MATCH (n:SemanticNode {node_id: $node_id})
                MERGE (d)-[:HAS_SEMANTIC_TREE]->(n)
                """,
                doc_id=doc_id,
                node_id=node.node_id,
            )

        # 4. SemanticNode → Module grouping edges
        for module_id in node.module_ids:
            session.run(
                """
                MATCH (m:Module {module_id: $module_id})
                MATCH (n:SemanticNode {node_id: $node_id})
                MERGE (n)-[:GROUPS]->(m)
                """,
                module_id=module_id,
                node_id=node.node_id,
            )

        # 5. Recurse — children are processed after their parent is committed
        for child in node.children:
            self._persist_node(session, child, doc_id)
