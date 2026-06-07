from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Tuple

import anthropic

from src.models.schemas import SemanticModule, SemanticTree, SemanticTreeNode

logger = logging.getLogger(__name__)


class SemanticTreeBuilder:
    """Discovers a semantic hierarchy from a flat list of SemanticModules.

    The LLM decides the grouping labels level by level without knowing the
    document type in advance.  The algorithm terminates when groups are too
    small to split further or when MAX_DEPTH is reached.

    This class is fully synchronous and is designed to be called from an
    asyncio app via ``loop.run_in_executor``.
    """

    MAX_DEPTH = 3
    MIN_ITEMS_TO_SPLIT = 3
    MAX_GROUPS_PER_LEVEL = 7
    SUMMARY_CHARS = 80

    # Workers must exceed MAX_GROUPS_PER_LEVEL × (MAX_DEPTH − 1) to prevent
    # deadlocks: workers at depth N submit sub-tasks and block with
    # as_completed(), so there must be free workers for depth N+1.
    # 7 × 2 + 4 = 18 covers three levels of nesting with a small margin.
    _EXECUTOR_WORKERS = 18

    def __init__(self, api_key: str) -> None:
        self._client = anthropic.Anthropic(api_key=api_key)

    # ── Public API ───────────────────────────────────────────────

    def build(
        self,
        doc_id: str,
        filename: str,
        modules: List[SemanticModule],
    ) -> SemanticTree:
        """Build and return a SemanticTree from a flat list of SemanticModules."""
        root = SemanticTreeNode(
            label="Árbol semántico",
            node_type="root",
            depth=0,
            doc_id=doc_id,
        )
        with ThreadPoolExecutor(max_workers=self._EXECUTOR_WORKERS) as executor:
            self._recurse(root, modules, depth=0, executor=executor)

        total_nodes, max_depth = self._walk(root)
        return SemanticTree(
            doc_id=doc_id,
            filename=filename,
            root=root,
            total_nodes=total_nodes,
            max_depth_reached=max_depth,
        )

    # ── Tree construction ─────────────────────────────────────────

    def _recurse(
        self,
        parent_node: SemanticTreeNode,
        modules: List[SemanticModule],
        depth: int,
        executor: ThreadPoolExecutor,
    ) -> None:
        # ── Leaf conditions ──────────────────────────────────────
        if len(modules) < self.MIN_ITEMS_TO_SPLIT or depth >= self.MAX_DEPTH:
            parent_node.module_ids = [m.module_id for m in modules]
            if depth > 0:
                parent_node.node_type = "leaf"
            return

        group_names = self._discover_groups(modules, parent_node.label)

        if len(group_names) <= 1:
            parent_node.module_ids = [m.module_id for m in modules]
            if depth > 0:
                parent_node.node_type = "leaf"
            return

        assignments = self._assign_modules(modules, group_names)

        # ── Create children; recurse in parallel where profitable ──
        futures = []
        for group_name in group_names:
            group_modules = assignments.get(group_name, [])
            if not group_modules:
                continue

            child = SemanticTreeNode(
                label=group_name,
                node_type="group",
                depth=depth + 1,
                parent_id=parent_node.node_id,
                doc_id=parent_node.doc_id,
            )
            parent_node.children.append(child)

            needs_split = (
                len(group_modules) >= self.MIN_ITEMS_TO_SPLIT
                and depth + 1 < self.MAX_DEPTH
            )
            if needs_split:
                futures.append(
                    executor.submit(
                        self._recurse, child, group_modules, depth + 1, executor
                    )
                )
            else:
                child.module_ids = [m.module_id for m in group_modules]
                child.node_type = "leaf"

        # Wait for all sibling branches at this depth to finish
        for future in as_completed(futures):
            future.result()

    # ── LLM calls ────────────────────────────────────────────────

    def _discover_groups(
        self, modules: List[SemanticModule], context_label: str
    ) -> List[str]:
        """Ask the LLM for natural group names.  Returns [] on any failure."""
        items = "\n".join(
            f'- "{m.title}": {m.summary[:self.SUMMARY_CHARS]}'
            for m in modules
        )
        prompt = (
            f'Contenido a organizar (contexto: "{context_label}"):\n{items}\n\n'
            f"¿Cuáles son los grupos naturales para organizar este contenido?\n"
            f"Responde SOLO con un JSON array de strings con los nombres de grupo.\n"
            f"Máximo {self.MAX_GROUPS_PER_LEVEL} grupos. "
            f"Si no hay sub-grupos claros, responde [].\n"
            f'Ejemplo: ["Grupo A", "Grupo B", "Grupo C"]'
        )
        try:
            raw = self._call_llm(prompt, max_tokens=200)
            parsed = self._parse_json(raw)
            if isinstance(parsed, list):
                return [str(g) for g in parsed if g][: self.MAX_GROUPS_PER_LEVEL]
        except Exception as exc:
            logger.warning("_discover_groups falló (%s): %s", context_label, exc)
        return []

    def _assign_modules(
        self,
        modules: List[SemanticModule],
        group_names: List[str],
    ) -> Dict[str, List[SemanticModule]]:
        """Ask the LLM to map each module to one of the group names.

        Uses numeric indices instead of UUIDs in the prompt so the JSON
        response stays small (~600 B for 158 modules vs ~10 KB with UUIDs),
        avoiding truncation from a tight max_tokens budget.
        """
        groups_text = "\n".join(f"- {g}" for g in group_names)
        # Numeric index as key — title + short summary only
        modules_text = "\n".join(
            f'{i}: "{m.title}" — {m.summary[:self.SUMMARY_CHARS]}'
            for i, m in enumerate(modules)
        )
        prompt = (
            f"Grupos disponibles:\n{groups_text}\n\n"
            f"Módulos a asignar:\n{modules_text}\n\n"
            "Asigna cada módulo al grupo más apropiado.\n"
            'Responde SOLO con JSON: {"0": "Nombre del grupo", "1": "Nombre del grupo", ...}\n'
            "Usa exactamente los nombres de grupo dados."
        )
        # ~15 tokens per entry ("0": "Grupo X",) + 100 overhead
        max_tokens = min(4000, len(modules) * 15 + 100)

        result: Dict[str, List[SemanticModule]] = {g: [] for g in group_names}
        idx_to_module = {str(i): m for i, m in enumerate(modules)}

        try:
            raw = self._call_llm(prompt, max_tokens=max_tokens)
            mapping: Dict[str, str] = self._parse_json(raw)
            for idx, group_name in mapping.items():
                mod = idx_to_module.get(str(idx))
                if mod is None:
                    continue
                target = group_name if group_name in result else group_names[0]
                result[target].append(mod)
        except Exception as exc:
            logger.warning("_assign_modules falló (%s); distribuyendo en round-robin", exc)
            # Round-robin across all groups rather than dumping everything in group[0]
            for i, mod in enumerate(modules):
                result[group_names[i % len(group_names)]].append(mod)
            return result

        # Modules omitted by the LLM → round-robin across all groups
        assigned = {m.module_id for mods in result.values() for m in mods}
        unassigned = [m for m in modules if m.module_id not in assigned]
        for i, mod in enumerate(unassigned):
            result[group_names[i % len(group_names)]].append(mod)

        return result

    # ── Tree statistics ───────────────────────────────────────────

    def _walk(self, node: SemanticTreeNode) -> Tuple[int, int]:
        """DFS post-order: set item_count on every node.

        Returns (total_node_count, max_depth_reached).
        """
        if not node.children:
            node.item_count = len(node.module_ids)
            return 1, node.depth

        total_nodes = 1
        max_depth = node.depth
        item_total = len(node.module_ids)  # direct module_ids on this node

        for child in node.children:
            child_nodes, child_depth = self._walk(child)
            total_nodes += child_nodes
            max_depth = max(max_depth, child_depth)
            item_total += child.item_count

        node.item_count = item_total
        return total_nodes, max_depth

    # ── Internal helpers ──────────────────────────────────────────

    def _call_llm(self, prompt: str, max_tokens: int = 200) -> str:
        resp = self._client.messages.create(
            model="claude-haiku-4-5",
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        return resp.content[0].text

    @staticmethod
    def _parse_json(text: str):
        clean = re.sub(
            r"^```[^\n]*\n?|```\s*$", "", text.strip(), flags=re.MULTILINE
        ).strip()
        return json.loads(clean)
