"""
Carga los documentos procesados (output/modules/*.json) en Neo4j.

Uso:
    python load_to_neo4j.py
    python load_to_neo4j.py --uri bolt://localhost:7687 --user neo4j --password <tu_password>
    python load_to_neo4j.py --file output/modules/abc123.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from src.graph.neo4j_loader import Neo4jLoader
from src.models.schemas import DocumentResult


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Carga módulos semánticos en Neo4j")
    parser.add_argument("--uri",      default=None, help="URI de Neo4j (default: NEO4J_URI del .env o bolt://localhost:7687)")
    parser.add_argument("--user",     default=None, help="Usuario Neo4j (default: NEO4J_USER del .env o neo4j)")
    parser.add_argument("--password", default=None, help="Password Neo4j (default: NEO4J_PASSWORD del .env)")
    parser.add_argument("--file",     default=None, metavar="JSON_PATH", help="Cargar un solo archivo JSON (default: todos en output/modules/)")
    parser.add_argument("--clear",    action="store_true", help="ELIMINAR todos los nodos antes de cargar (cuidado!)")
    return parser.parse_args()


def resolve_connection(args) -> tuple[str, str, str]:
    load_dotenv()
    uri      = args.uri      or os.getenv("NEO4J_URI",      "bolt://localhost:7687")
    user     = args.user     or os.getenv("NEO4J_USER",     "neo4j")
    password = args.password or os.getenv("NEO4J_PASSWORD", "")

    if not password:
        print("[ERROR] Necesitas pasar --password o definir NEO4J_PASSWORD en .env")
        sys.exit(1)

    return uri, user, password


def clear_graph(uri: str, user: str, password: str) -> None:
    from neo4j import GraphDatabase
    driver = GraphDatabase.driver(uri, auth=(user, password))
    with driver.session() as session:
        session.run("MATCH (n) DETACH DELETE n")
    driver.close()
    print("  Grafo limpiado.")


def load_file(json_path: Path, uri: str, user: str, password: str) -> None:
    print(f"\nCargando: {json_path.name}")
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    result = DocumentResult.model_validate(data)
    print(f"  Documento : {result.filename}")
    print(f"  Modulos   : {len(result.modules)}")
    print(f"  Elementos : {result.total_elements}")

    with Neo4jLoader(uri, user, password) as loader:
        loader.setup_schema()
        loader.load_document(result)

    print(f"  OK -> http://localhost:7474")


def main() -> None:
    args = parse_args()
    uri, user, password = resolve_connection(args)

    print(f"Conectando a Neo4j: {uri} (usuario: {user})")

    # Verify connection
    try:
        from neo4j import GraphDatabase
        driver = GraphDatabase.driver(uri, auth=(user, password))
        driver.verify_connectivity()
        driver.close()
        print("Conexion OK\n")
    except Exception as e:
        print(f"[ERROR] No se pudo conectar a Neo4j: {e}")
        sys.exit(1)

    if args.clear:
        confirm = input("Esto eliminara TODOS los nodos. Escribe 'si' para confirmar: ")
        if confirm.strip().lower() != "si":
            print("Cancelado.")
            sys.exit(0)
        clear_graph(uri, user, password)

    if args.file:
        json_files = [Path(args.file)]
    else:
        modules_dir = Path("output/modules")
        json_files = sorted(modules_dir.glob("*.json"))
        if not json_files:
            print("No se encontraron archivos JSON en output/modules/")
            print("Ejecuta primero: python main.py --max-pages 20 --skip-llm")
            sys.exit(1)

    for json_path in json_files:
        try:
            load_file(json_path, uri, user, password)
        except Exception as e:
            print(f"[ERROR] {json_path.name}: {e}")
            import traceback
            traceback.print_exc()

    print("\nCarga completada.")
    print("Abre Neo4j Browser en: http://localhost:7474")
    print("Consultas de inicio:")
    print("  MATCH (d:Document) RETURN d")
    print("  MATCH (d:Document)-[:HAS_MODULE]->(m:Module) RETURN d,m LIMIT 30")
    print("  MATCH p=(m:Module)-[:NEXT*..5]->(n:Module) RETURN p LIMIT 1")


if __name__ == "__main__":
    main()
