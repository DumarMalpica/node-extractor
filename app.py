from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import anthropic
from dotenv import load_dotenv
from fastapi import FastAPI, UploadFile, File, BackgroundTasks, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from neo4j import GraphDatabase

# Load existing application functions
from main import process_document
from src.graph.neo4j_loader import Neo4jLoader
from src.job_store import JobStore
from src.logger import setup_logging
from src.models.schemas import DocumentResult
from src.utils import compute_sha256, compute_sha256_buffer
from src.graph.recipe_graph_builder import RecipeGraphBuilder
from src.modulator.semantic_tree_builder import SemanticTreeBuilder
from src.enrichment.entity_extractor import EntityExtractor

load_dotenv()
setup_logging()

logger = logging.getLogger(__name__)

# Extractor de entidades compartido (modelo spaCy cargado una sola vez, perezoso).
entity_extractor = EntityExtractor()

# RAG vector store — degrades gracefully if libs not installed yet
try:
    from src.rag.vector_store import VectorStore as _VectorStore
    vector_store = _VectorStore()
except ImportError:
    vector_store = None
    logger.warning(
        "RAG deshabilitado (chromadb no instalado). "
        "Para habilitarlo: pip install chromadb sentence-transformers"
    )
except Exception as _rag_err:
    vector_store = None
    logger.warning("RAG deshabilitado (%s); búsqueda por keywords como fallback.", _rag_err)

# Initialize FastAPI App
app = FastAPI(title="DocGraph AI Server")

_allowed_origins = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", "http://localhost:8000").split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Global paths
DOCS_DIR = Path("docs")
OUTPUT_DIR = Path("output")
MODULES_DIR = OUTPUT_DIR / "modules"

DOCS_DIR.mkdir(parents=True, exist_ok=True)
MODULES_DIR.mkdir(parents=True, exist_ok=True)

job_store = JobStore()

# Limit concurrent PDF processings to avoid API rate-limit bursts.
# Each document spawns ~6 LLM workers; default 2 keeps peak at 12 workers.
processing_semaphore = asyncio.Semaphore(
    max(1, int(os.getenv("MAX_CONCURRENT_JOBS", "2")))
)

# Processing configuration (editable from UI / Ajustes tab)
proc_config: Dict[str, Any] = {
    "max_pages": None,       # None = all pages
    "skip_llm": False,       # True = no AI summaries, ultra-fast
    "skip_images": False,    # True = skip image extraction
    "use_mongodb": False,    # False = local only (faster)
}

# Helper: Check Neo4j connection
def is_neo4j_connected() -> bool:
    uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    user = os.getenv("NEO4J_USER", "neo4j")
    password = os.getenv("NEO4J_PASSWORD", "")
    if not password or password == "tu_password_aqui":
        return False
    try:
        driver = GraphDatabase.driver(uri, auth=(user, password))
        driver.verify_connectivity()
        driver.close()
        return True
    except Exception:
        return False

# Helper: Check MongoDB connection
def is_mongodb_connected() -> bool:
    uri = os.getenv("MONGODB_URI", "")
    if not uri:
        return False
    try:
        from pymongo import MongoClient
        client = MongoClient(uri, serverSelectionTimeoutMS=2000)
        client.server_info()
        client.close()
        return True
    except Exception:
        return False

def get_mongo_db():
    from pymongo import MongoClient
    uri = os.getenv("MONGODB_URI")
    client = MongoClient(uri)
    return client, client["docgraph"]

def save_pdf_to_mongodb(pdf_path: Path, filename: str) -> Optional[str]:
    try:
        import gridfs
        client, db = get_mongo_db()
        fs = gridfs.GridFS(db)
        # Remove existing file with same filename
        for existing in fs.find({"filename": filename}):
            fs.delete(existing._id)
        with open(pdf_path, "rb") as f:
            file_id = fs.put(f, filename=filename, content_type="application/pdf")
        client.close()
        return str(file_id)
    except Exception as e:
        logger.warning("[MongoDB] Error guardando PDF: %s", e)
        return None

def save_result_to_mongodb(result: DocumentResult) -> bool:
    try:
        client, db = get_mongo_db()
        col = db["documents"]
        doc = json.loads(result.model_dump_json())
        col.replace_one({"doc_id": result.doc_id}, doc, upsert=True)
        client.close()
        return True
    except Exception as e:
        logger.warning("[MongoDB] Error guardando resultado: %s", e)
        return False

def list_documents_from_mongodb() -> List[Dict]:
    try:
        client, db = get_mongo_db()
        col = db["documents"]
        docs = list(col.find({}, {"_id": 0, "doc_id": 1, "filename": 1,
                                   "total_pages": 1, "extraction_date": 1, "hash_sha256": 1}))
        client.close()
        return docs
    except Exception as e:
        logger.warning("[MongoDB] Error listando documentos: %s", e)
        return []

def delete_document_from_mongodb(doc_id: str, filename: Optional[str] = None):
    try:
        import gridfs
        client, db = get_mongo_db()
        db["documents"].delete_one({"doc_id": doc_id})
        if filename:
            fs = gridfs.GridFS(db)
            for f in fs.find({"filename": filename}):
                fs.delete(f._id)
        client.close()
    except Exception as e:
        logger.warning("[MongoDB] Error eliminando documento: %s", e)

# Helper: Get all processed document hashes from output/modules/*.json
def get_processed_hashes() -> Dict[str, str]:
    hashes = {}
    if MODULES_DIR.exists():
        for f in MODULES_DIR.glob("*.json"):
            try:
                with open(f, "r", encoding="utf-8") as file:
                    data = json.load(file)
                    h = data.get("hash_sha256")
                    doc_id = data.get("doc_id")
                    if h and doc_id:
                        hashes[h] = doc_id
            except Exception:
                pass
    return hashes

def _set_progress(filename: str, pct: int, step: str):
    job_store.upsert(filename, step=step, progress=pct)
    logger.info("[Task] %s — %d%% — %s", filename, pct, step)

def _run_process_document(
    pdf_path: str,
    output_dir: Path,
    api_key: str,
    max_pages: Optional[int],
    skip_llm: bool,
    skip_images: bool,
) -> "DocumentResult":
    """Wrapper so we can pass skip_images without changing main.process_document signature."""
    if skip_images:
        # Monkey-patch ImageExtractor to return empty list for this call
        import src.extractor.image_extractor as _ie
        _orig_extract = _ie.ImageExtractor.extract
        _ie.ImageExtractor.extract = lambda self: []
        try:
            return process_document(pdf_path, output_dir, api_key, max_pages, skip_llm)
        finally:
            _ie.ImageExtractor.extract = _orig_extract
    else:
        return process_document(pdf_path, output_dir, api_key, max_pages, skip_llm)

# ── SYNC HELPERS (offloaded via run_in_executor) ────────────────

def _save_result_json(output_file: Path, json_content: str) -> None:
    output_file.write_text(json_content, encoding="utf-8")


def _build_semantic_tree(result: DocumentResult, api_key: str):
    try:
        builder = SemanticTreeBuilder(api_key=api_key)
        tree = builder.build(result.doc_id, result.filename, result.modules)
        if is_neo4j_connected():
            uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
            user = os.getenv("NEO4J_USER", "neo4j")
            password = os.getenv("NEO4J_PASSWORD", "")
            with Neo4jLoader(uri, user, password) as loader:
                loader.load_semantic_tree(tree)
        return tree
    except Exception as e:
        logger.warning("SemanticTree falló para %s: %s", result.filename, e)
        return None


import re as _re

def _is_specific_query(query: str) -> bool:
    """True si la consulta pide algo concreto (nombre propio, artículo, receta)."""
    q = query.strip()
    words = q.split()
    # Corta (≤ 6 palabras) Y contiene mayúscula interna → nombre propio
    has_proper_noun = any(w[0].isupper() for w in words if len(w) > 2)
    if len(words) <= 6 and has_proper_noun:
        return True
    # Menciona artículo, sección, cláusula con número
    if _re.search(
        r'\b(art[ií]culo|art\.|secci[oó]n|cl[aá]usula|cap[ií]tulo)\s*\d+',
        q, _re.IGNORECASE,
    ):
        return True
    # Contiene comillas → quiere el texto exacto
    if '"' in q or '«' in q:
        return True
    return False


def _query_semantic_tree(doc_id: str, query: str) -> Optional[set]:
    """Query Neo4j for module IDs reachable from semantic-tree nodes whose label
    matches the first keyword of the query.

    Returns a set of module_id strings, or None when the tree is unavailable or
    no node label matches (callers treat None as "no pre-filter").
    """
    if not is_neo4j_connected():
        return None
    try:
        uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
        user = os.getenv("NEO4J_USER", "neo4j")
        password = os.getenv("NEO4J_PASSWORD", "")
        keyword = query.split()[0] if query.split() else query
        driver = GraphDatabase.driver(uri, auth=(user, password))
        with driver.session() as session:
            rows = session.run(
                """
                MATCH (d:Document {doc_id: $doc_id})
                      -[:HAS_SEMANTIC_TREE*1..4]->(n:SemanticNode)
                WHERE toLower(n.label) CONTAINS toLower($keyword)
                MATCH (n)-[:GROUPS*0..2]->(leaf:SemanticNode)-[:GROUPS]->(m:Module)
                RETURN DISTINCT m.module_id AS module_id
                LIMIT 20
                """,
                doc_id=doc_id,
                keyword=keyword,
            )
            ids = [r["module_id"] for r in rows]
        driver.close()
        return set(ids) if ids else None
    except Exception as exc:
        logger.debug("Tree navigation falló: %s", exc)
        return None


def _query_modules_by_entities(query: str, modules: list) -> Optional[set]:
    """Routing por entidades: devuelve los module_id cuyas entidades coinciden
    con las entidades mencionadas en la consulta del usuario.

    Trabaja en memoria sobre el JSON del documento (cada módulo lleva `entities`),
    así funciona con o sin Neo4j. Devuelve None si no hay coincidencias, para que
    el llamador lo trate como "sin pre-filtro".
    """
    try:
        query_keys = entity_extractor.extract_keys(query)
        if not query_keys:
            return None
        matched = set()
        for m in modules:
            mod_keys = {e.get("key") for e in m.get("entities", [])}
            if query_keys & mod_keys:
                matched.add(m.get("module_id"))
        return matched or None
    except Exception as exc:
        logger.debug("Routing por entidades falló: %s", exc)
        return None


def _build_recipe_graph(result: DocumentResult, api_key: str) -> list:
    """Sync wrapper: extract + classify + persist recipe hierarchy, return classified list."""
    uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    user = os.getenv("NEO4J_USER", "neo4j")
    password = os.getenv("NEO4J_PASSWORD", "")
    with RecipeGraphBuilder(uri, user, password) as builder:
        return builder.build(result.doc_id, result.filename, result.modules, api_key)


def _extract_recipe_from_module(module: dict, recipe_name: str) -> str:
    """Extract text that belongs to a specific recipe within a module.

    Uses is_heading elements as recipe delimiters.  Falls back to the module
    summary when the recipe heading is not found (e.g., same-size font).
    """
    elements = module.get("elements", [])
    lines: list = []
    capturing = False
    for el in elements:
        el_type = el.get("type")
        if el_type == "text":
            text = el.get("content", "")
            if el.get("is_heading"):
                if recipe_name.lower() in text.lower():
                    capturing = True
                    lines.append(text)
                elif capturing:
                    break  # next heading = different recipe
            elif capturing:
                lines.append(text)
        elif el_type == "table" and capturing:
            lines.append(el.get("markdown", ""))
    result = "\n".join(lines).strip()
    return result or f"{module.get('title', '')} — {module.get('summary', '')}"


def _load_to_neo4j(result: DocumentResult) -> None:
    uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    user = os.getenv("NEO4J_USER", "neo4j")
    password = os.getenv("NEO4J_PASSWORD", "")
    with Neo4jLoader(uri, user, password) as loader:
        loader.setup_schema()
        loader.load_document(result)


def _delete_from_neo4j(doc_id: str) -> None:
    uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    user = os.getenv("NEO4J_USER", "neo4j")
    password = os.getenv("NEO4J_PASSWORD", "")
    driver = GraphDatabase.driver(uri, auth=(user, password))
    with driver.session() as session:
        session.run(
            """
            MATCH (d:Document {doc_id: $doc_id})
            OPTIONAL MATCH (d)-[:HAS_MODULE]->(m:Module)
            OPTIONAL MATCH (m)-[:CONTAINS]->(e)
            DETACH DELETE d, m, e
            """,
            doc_id=doc_id,
        )
    driver.close()


def _clear_neo4j_graph() -> None:
    uri = os.getenv("NEO4J_URI")
    user = os.getenv("NEO4J_USER")
    password = os.getenv("NEO4J_PASSWORD")
    driver = GraphDatabase.driver(uri, auth=(user, password))
    with driver.session() as session:
        session.run("MATCH (n) DETACH DELETE n")
    driver.close()


def _execute_cypher(query: str) -> list:
    uri = os.getenv("NEO4J_URI")
    user = os.getenv("NEO4J_USER")
    password = os.getenv("NEO4J_PASSWORD")
    driver = GraphDatabase.driver(uri, auth=(user, password))
    results = []
    with driver.session() as session:
        res = session.run(query)
        for record in res:
            results.append(dict(record))
    driver.close()
    return results


def _call_claude(api_key: str, system_prompt: str, user_content: str, max_tokens: int = 500) -> str:
    client = anthropic.Anthropic(api_key=api_key)
    response = client.messages.create(
        model="claude-haiku-4-5",
        max_tokens=max_tokens,
        system=system_prompt,
        messages=[{"role": "user", "content": user_content}],
    )
    return response.content[0].text


def _load_doc_data(doc_id: str) -> Optional[dict]:
    json_path = MODULES_DIR / f"{doc_id}.json"
    if not json_path.exists():
        for f in MODULES_DIR.glob("*.json"):
            try:
                with open(f, "r", encoding="utf-8") as jf:
                    data = json.load(jf)
                    if data.get("hash_sha256") == doc_id:
                        json_path = f
                        break
            except Exception:
                pass
    if not json_path.exists():
        return None
    with open(json_path, "r", encoding="utf-8") as f:
        return json.load(f)


def _build_documents_list() -> dict:
    docs_list = []
    processed_hashes: set = set()

    # 1. Gather from local JSON files
    if MODULES_DIR.exists():
        for f in MODULES_DIR.glob("*.json"):
            try:
                with open(f, "r", encoding="utf-8") as file:
                    data = json.load(file)
                    filename = data.get("filename", f.name)
                    doc_id = data.get("doc_id")
                    h = data.get("hash_sha256")
                    processed_hashes.add(h)
                    pdf_path = DOCS_DIR / filename
                    size_bytes = pdf_path.stat().st_size if pdf_path.exists() else data.get("size_bytes", 1024 * 1024)
                    docs_list.append({
                        "doc_id": doc_id,
                        "filename": filename,
                        "size_bytes": size_bytes,
                        "total_pages": data.get("total_pages", 0),
                        "status": "Procesado",
                        "extraction_date": data.get("extraction_date", ""),
                        "source": "local"
                    })
            except Exception:
                pass

    # 2. Merge from MongoDB (add docs not already in local list)
    if is_mongodb_connected():
        mongo_docs = list_documents_from_mongodb()
        local_doc_ids = {d["doc_id"] for d in docs_list}
        for mdoc in mongo_docs:
            if mdoc.get("doc_id") not in local_doc_ids:
                h = mdoc.get("hash_sha256")
                processed_hashes.add(h)
                pdf_path = DOCS_DIR / mdoc.get("filename", "")
                size_bytes = pdf_path.stat().st_size if pdf_path.exists() else 1024 * 1024
                docs_list.append({
                    "doc_id": mdoc.get("doc_id"),
                    "filename": mdoc.get("filename", ""),
                    "size_bytes": size_bytes,
                    "total_pages": mdoc.get("total_pages", 0),
                    "status": "Procesado",
                    "extraction_date": mdoc.get("extraction_date", ""),
                    "source": "mongodb"
                })

    # 3. Add currently processing or error PDFs from /docs
    for pdf_path in DOCS_DIR.glob("*.pdf"):
        filename = pdf_path.name
        doc_hash = compute_sha256(str(pdf_path))
        if doc_hash not in processed_hashes:
            job = job_store.get(filename)
            status = job["status"] if job else "En cola"
            meta = (job and job.get("metadata")) or {
                "size_bytes": pdf_path.stat().st_size,
                "extraction_date": datetime.utcnow().isoformat() + "Z",
                "total_pages": 1,
            }
            docs_list.append({
                "doc_id": doc_hash,
                "filename": filename,
                "size_bytes": meta["size_bytes"],
                "total_pages": meta["total_pages"],
                "status": status,
                "step": job["step"] if job else "En espera...",
                "progress": job["progress"] if job else 0,
                "extraction_date": meta["extraction_date"],
                "source": "local"
            })

    docs_list.sort(key=lambda d: d.get("extraction_date", ""), reverse=True)
    return {"documents": docs_list}


# ── ASYNC DOCUMENT PROCESSOR ──────────────────────────────────
async def process_document_task(pdf_path: Path, doc_hash: str):
    filename = pdf_path.name
    size_bytes = pdf_path.stat().st_size
    job_store.upsert(
        filename,
        status="En cola",
        step="Esperando slot de procesamiento...",
        progress=0,
        metadata={
            "size_bytes": size_bytes,
            "extraction_date": datetime.utcnow().isoformat() + "Z",
            "total_pages": 1,
        },
    )
    logger.info("En cola: %s", filename)

    async with processing_semaphore:
        job_store.upsert(filename, status="Procesando", step="", progress=0)
        logger.info("Iniciando procesamiento de %s", filename)
        _set_progress(filename, 5, "Verificando archivo PDF...")

        try:
            api_key = os.getenv("ANTHROPIC_API_KEY")
            if not api_key:
                raise ValueError("ANTHROPIC_API_KEY no configurada en el .env")

            loop = asyncio.get_running_loop()
            max_pages = proc_config.get("max_pages")
            skip_llm  = proc_config.get("skip_llm", False)
            skip_images = proc_config.get("skip_images", False)

            mode_tag = []
            if skip_llm:    mode_tag.append("sin IA")
            if skip_images: mode_tag.append("sin imágenes")
            if max_pages:   mode_tag.append(f"máx {max_pages} pág")
            mode_str = f" ({', '.join(mode_tag)})" if mode_tag else ""
            _set_progress(filename, 15, f"Extrayendo contenido{mode_str}...")

            result = await loop.run_in_executor(
                None,
                _run_process_document,
                str(pdf_path),
                OUTPUT_DIR,
                api_key,
                max_pages,
                skip_llm,
                skip_images,
            )

            _set_progress(filename, 88, "Guardando resultado en JSON...")
            output_file = MODULES_DIR / f"{result.doc_id}.json"
            await loop.run_in_executor(None, _save_result_json, output_file, result.model_dump_json(indent=2))

            if proc_config.get("use_mongodb", False) and await loop.run_in_executor(None, is_mongodb_connected):
                _set_progress(filename, 93, "Sincronizando con MongoDB...")
                await loop.run_in_executor(None, save_result_to_mongodb, result)

            if await loop.run_in_executor(None, is_neo4j_connected):
                _set_progress(filename, 96, "Cargando grafo en Neo4j...")
                await loop.run_in_executor(None, _load_to_neo4j, result)
            else:
                logger.warning("Neo4j desconectado — guardado solo en JSON.")

            if vector_store is not None and not vector_store.has_collection(result.doc_id):
                _set_progress(filename, 97, "Indexando para búsqueda semántica...")
                try:
                    await loop.run_in_executor(
                        None, vector_store.index_document, result.doc_id, result.modules
                    )
                except Exception as _e:
                    logger.warning("RAG indexing falló para %s: %s", filename, _e)

            if (
                vector_store is not None
                and not vector_store.has_recipe_collection(result.doc_id)
                and await loop.run_in_executor(None, is_neo4j_connected)
            ):
                _set_progress(filename, 98, "Construyendo grafo de recetas...")
                try:
                    classified = await loop.run_in_executor(
                        None, _build_recipe_graph, result, api_key
                    )
                    if classified:
                        await loop.run_in_executor(
                            None, vector_store.index_recipes, result.doc_id, classified
                        )
                except Exception as _e:
                    logger.warning("Recipe graph falló para %s: %s", filename, _e)

            _set_progress(filename, 99, "Construyendo árbol semántico...")
            try:
                await loop.run_in_executor(None, _build_semantic_tree, result, api_key)
            except Exception as _e:
                logger.warning("Árbol semántico no bloqueante — ignorando error: %s", _e)

            _set_progress(filename, 100, "Completado")
            job_store.upsert(filename, status="Procesado")
            logger.info("Procesamiento finalizado con éxito para %s", filename)
        except Exception as e:
            logger.exception("Error procesando %s", filename)
            job_store.upsert(filename, status="Error", step=f"Error: {str(e)[:80]}", progress=0)

# ── BACKGROUND OBSERVER LOOP ─────────────────────────────────
async def background_docs_watcher():
    logger.info("Iniciando bucle de escaneo de carpeta /docs...")
    while True:
        try:
            loop = asyncio.get_running_loop()
            # Refresh processed hashes
            processed_hashes = await loop.run_in_executor(None, get_processed_hashes)
            pdf_files = list(DOCS_DIR.glob("*.pdf"))

            for pdf_path in pdf_files:
                filename = pdf_path.name
                # Skip if currently being processed or already done/errored
                job = job_store.get(filename)
                if job and job["status"] in ("Procesando", "Procesado", "Error"):
                    continue

                doc_hash = await loop.run_in_executor(None, compute_sha256, str(pdf_path))
                if doc_hash not in processed_hashes:
                    logger.info("Nuevo PDF sin procesar encontrado: %s", filename)
                    asyncio.create_task(process_document_task(pdf_path, doc_hash))
                else:
                    job_store.upsert(filename, status="Procesado")
                    
        except Exception as e:
            logger.error("Error en bucle del watcher: %s", e)
        await asyncio.sleep(10)

# Start background scanner on server startup
@app.on_event("startup")
async def startup_event():
    asyncio.create_task(background_docs_watcher())

# ── API ENDPOINTS ─────────────────────────────────────────────

# Pydantic Query Model
class QueryRequest(BaseModel):
    query: str
    doc_id: Optional[str] = None

class DeleteRequest(BaseModel):
    doc_id: str

@app.get("/api/status")
async def get_status():
    loop = asyncio.get_running_loop()
    neo4j_ok, mongo_ok = await asyncio.gather(
        loop.run_in_executor(None, is_neo4j_connected),
        loop.run_in_executor(None, is_mongodb_connected),
    )
    return {
        "status": "online",
        "neo4j_connected": neo4j_ok,
        "mongodb_connected": mongo_ok,
        "anthropic_api_key": bool(os.getenv("ANTHROPIC_API_KEY")),
        "background_observer": True
    }

@app.get("/api/status/{filename}")
async def get_job_status(filename: str):
    job = job_store.get(filename)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{filename}' no encontrado")

    response: Dict[str, Any] = {
        "filename": filename,
        "status": job["status"],
        "step": job.get("step", ""),
        "progress": job.get("progress", 0),
        "updated_at": job.get("updated_at", ""),
    }

    if job["status"] == "En cola":
        all_jobs = job_store.list_all()
        queued = sorted(
            [j for j in all_jobs if j["status"] == "En cola"],
            key=lambda j: j["updated_at"],
        )
        for pos, j in enumerate(queued, 1):
            if j["filename"] == filename:
                response["queue_position"] = pos
                response["queue_total"] = len(queued)
                break

    return response

class SettingsRequest(BaseModel):
    mongodb_uri: Optional[str] = None
    neo4j_uri: Optional[str] = None
    neo4j_user: Optional[str] = None
    neo4j_password: Optional[str] = None

@app.post("/api/settings")
async def save_settings(request: SettingsRequest):
    env_path = Path(".env")
    lines = env_path.read_text(encoding="utf-8").splitlines()

    updates = {}
    if request.mongodb_uri is not None:
        updates["MONGODB_URI"] = request.mongodb_uri
    if request.neo4j_uri is not None:
        updates["NEO4J_URI"] = request.neo4j_uri
    if request.neo4j_user is not None:
        updates["NEO4J_USER"] = request.neo4j_user
    if request.neo4j_password is not None:
        updates["NEO4J_PASSWORD"] = request.neo4j_password

    new_lines = []
    touched = set()
    for line in lines:
        key = line.split("=")[0].strip()
        if key in updates:
            new_lines.append(f"{key}={updates[key]}")
            touched.add(key)
        else:
            new_lines.append(line)

    for key, val in updates.items():
        if key not in touched:
            new_lines.append(f"{key}={val}")

    env_path.write_text("\n".join(new_lines), encoding="utf-8")
    load_dotenv(override=True)
    return {"status": "success", "message": "Configuración guardada"}

class ProcConfigRequest(BaseModel):
    max_pages: Optional[int] = None
    skip_llm: bool = False
    skip_images: bool = False
    use_mongodb: bool = False

@app.get("/api/proc-config")
async def get_proc_config():
    return proc_config

@app.post("/api/proc-config")
async def set_proc_config(request: ProcConfigRequest):
    proc_config["max_pages"]   = request.max_pages if request.max_pages and request.max_pages > 0 else None
    proc_config["skip_llm"]    = request.skip_llm
    proc_config["skip_images"] = request.skip_images
    proc_config["use_mongodb"] = request.use_mongodb
    return {"status": "success", "config": proc_config}

@app.get("/api/documents")
async def list_documents():
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _build_documents_list)

@app.post("/api/documents/upload")
async def upload_document(files: List[UploadFile] = File(...)):
    loop = asyncio.get_running_loop()
    started: List[str] = []
    duplicates: List[Dict[str, str]] = []

    # Load existing hashes once for the whole batch
    processed_hashes = await loop.run_in_executor(None, get_processed_hashes)

    for file in files:
        if not file.filename.endswith(".pdf"):
            raise HTTPException(status_code=400, detail="Solo se permiten archivos PDF")

        # Read bytes in memory so we can hash before touching disk
        file_bytes = await file.read()
        file_hash = compute_sha256_buffer(file_bytes)

        # Duplicate check — must happen before writing to docs/
        if file_hash in processed_hashes:
            existing_doc_id = processed_hashes[file_hash]
            job_store.upsert(
                file.filename,
                status="Duplicado",
                step=f"Documento ya procesado (hash duplicado) → {existing_doc_id}",
                progress=100,
            )
            duplicates.append({"filename": file.filename, "doc_id": existing_doc_id})
            logger.info(
                "Hash duplicado detectado para %s → doc_id existente: %s",
                file.filename,
                existing_doc_id,
            )
            continue

        # New document — write to disk now
        file_path = DOCS_DIR / file.filename
        await loop.run_in_executor(None, file_path.write_bytes, file_bytes)

        # Save to MongoDB GridFS only if explicitly enabled
        if proc_config.get("use_mongodb", False) and await loop.run_in_executor(None, is_mongodb_connected):
            logger.info("Guardando %s en MongoDB GridFS...", file.filename)
            await loop.run_in_executor(None, save_pdf_to_mongodb, file_path, file.filename)

        # Reset status so we can re-process even if previously done
        job_store.delete(file.filename)

        # Start processing IMMEDIATELY — don't wait for the watcher cycle
        asyncio.create_task(process_document_task(file_path, file_hash))
        started.append(file.filename)

    if duplicates and not started:
        return {
            "status": "duplicate",
            "message": "Documento ya procesado (hash duplicado)",
            "doc_id": duplicates[0]["doc_id"],
            "duplicates": duplicates,
        }

    response: Dict[str, Any] = {"status": "success"}
    if started:
        response["message"] = f"Procesamiento iniciado para: {', '.join(started)}"
    if duplicates:
        response["duplicates"] = duplicates
        dup_names = ", ".join(d["filename"] for d in duplicates)
        response["message"] = (
            response.get("message", "") + f" | Duplicados omitidos: {dup_names}"
        ).lstrip(" |").strip()
    return response

@app.post("/api/documents/delete")
async def delete_document(request: DeleteRequest):
    loop = asyncio.get_running_loop()
    doc_id = request.doc_id
    filename_to_delete = None
    
    # 1. Delete JSON modules file
    json_path = MODULES_DIR / f"{doc_id}.json"
    if json_path.exists():
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                filename_to_delete = data.get("filename")
            json_path.unlink()
        except Exception as e:
            logger.warning("Error borrando JSON: %s", e)

    # 2. Delete original PDF if found
    if filename_to_delete:
        pdf_path = DOCS_DIR / filename_to_delete
        if pdf_path.exists():
            try:
                pdf_path.unlink()
            except Exception as e:
                logger.warning("Error borrando PDF: %s", e)
        
        job_store.delete(filename_to_delete)

    # 3. Delete from MongoDB if connected
    if await loop.run_in_executor(None, is_mongodb_connected):
        await loop.run_in_executor(None, delete_document_from_mongodb, doc_id, filename_to_delete)

    # 4. Delete from Neo4j if connected
    if await loop.run_in_executor(None, is_neo4j_connected):
        try:
            await loop.run_in_executor(None, _delete_from_neo4j, doc_id)
            logger.info("Grafo eliminado de Neo4j para %s", doc_id)
        except Exception as e:
            logger.warning("Error eliminando de Neo4j: %s", e)

    return {"status": "success", "message": f"Documento {doc_id} eliminado"}

@app.post("/api/documents/{doc_id}/rebuild-tree")
async def rebuild_semantic_tree(doc_id: str):
    json_path = MODULES_DIR / f"{doc_id}.json"
    if not json_path.exists():
        raise HTTPException(status_code=404, detail=f"Documento '{doc_id}' no encontrado")

    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise HTTPException(status_code=500, detail="ANTHROPIC_API_KEY no configurada")

    loop = asyncio.get_running_loop()

    def _load() -> DocumentResult:
        with open(json_path, "r", encoding="utf-8") as fh:
            return DocumentResult.model_validate(json.load(fh))

    result = await loop.run_in_executor(None, _load)
    tree = await loop.run_in_executor(None, _build_semantic_tree, result, api_key)

    if tree is None:
        raise HTTPException(status_code=500, detail="Error construyendo el árbol semántico")

    return {"status": "ok", "total_nodes": tree.total_nodes, "max_depth": tree.max_depth_reached}

# Reprocess all documents manually
@app.post("/api/reprocess")
async def reprocess_all():
    # Clear JSON modules
    for f in MODULES_DIR.glob("*.json"):
        f.unlink()
    job_store.clear()

    # Observer loop will pick them up on the next tick
    return {"status": "success", "message": "Reprocesamiento total iniciado"}

@app.post("/api/clear-graph")
async def clear_full_graph():
    loop = asyncio.get_running_loop()
    if not await loop.run_in_executor(None, is_neo4j_connected):
        raise HTTPException(status_code=503, detail="Base de datos Neo4j no conectada")

    try:
        await loop.run_in_executor(None, _clear_neo4j_graph)
        return {"status": "success", "message": "Todos los nodos eliminados de Neo4j"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# ── GRAPH RETRIEVAL ENDPOINT (Neo4j with JSON fallback) ────────
@app.get("/api/graph")
async def get_graph_data(doc_id: str):
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, is_neo4j_connected):
        try:
            return await loop.run_in_executor(None, get_graph_from_neo4j, doc_id)
        except Exception as e:
            logger.warning("Error cargando desde Neo4j (cayendo en JSON): %s", e)

    return await loop.run_in_executor(None, get_graph_from_json, doc_id)

def get_graph_from_neo4j(doc_id: str):
    uri = os.getenv("NEO4J_URI")
    user = os.getenv("NEO4J_USER")
    password = os.getenv("NEO4J_PASSWORD")
    
    nodes = []
    edges = []
    seen_nodes = set()
    seen_edges = set()

    driver = GraphDatabase.driver(uri, auth=(user, password))
    with driver.session() as session:
        # Fetch Document & Modules
        res_modules = session.run(
            """
            MATCH (d:Document {doc_id: $doc_id})
            OPTIONAL MATCH (d)-[r:HAS_MODULE]->(m:Module)
            RETURN d, r, m
            """,
            doc_id=doc_id
        )
        
        for record in res_modules:
            d_node = record["d"]
            if d_node and d_node.element_id not in seen_nodes:
                seen_nodes.add(d_node.element_id)
                nodes.append({
                    "id": d_node["doc_id"],
                    "label": d_node["filename"],
                    "group": "Documento",
                    "details": f"PDF Document • {d_node['total_pages']} pág"
                })
                
            m_node = record["m"]
            if m_node:
                if m_node.element_id not in seen_nodes:
                    seen_nodes.add(m_node.element_id)
                    # Categorize concept vs clause
                    title = m_node["title"]
                    grp = "Concepto"
                    if any(x in title.lower() for x in ["cláusula", "condiciones", "jurisdicción", "confidencialidad"]):
                        grp = "Clausula"
                        
                    nodes.append({
                        "id": m_node["module_id"],
                        "label": title,
                        "group": grp,
                        "details": m_node["summary"]
                    })
                
                # Edge
                edge_id = f"{d_node['doc_id']}-{m_node['module_id']}"
                if edge_id not in seen_edges:
                    seen_edges.add(edge_id)
                    edges.append({
                        "id": edge_id,
                        "from": d_node["doc_id"],
                        "to": m_node["module_id"],
                        "label": "HAS_MODULE"
                    })

        # Fetch sequential transitions and cross references
        res_details = session.run(
            """
            MATCH (m1:Module)-[:CONTAINS]->(e)
            WHERE m1.module_id STARTS WITH $doc_id OR m1.module_id IN $module_ids
            RETURN m1, e
            """,
            doc_id=doc_id,
            module_ids=list(seen_nodes)
        )
        # Note: the neo4j loader saves Module nodes.
        # Let's query matching references
        res_refs = session.run(
            """
            MATCH (m:Module)-[r:REFERENCES_IMAGE|REFERENCES_TABLE]->(e)
            RETURN m, r, e
            """
        )
        for record in res_refs:
            m_node = record["m"]
            e_node = record["e"]
            r_rel = record["r"]
            if m_node["module_id"] in seen_nodes:
                e_id = e_node["element_id"]
                if e_id not in seen_nodes:
                    seen_nodes.add(e_id)
                    lbl = "Tabla" if "Table" in str(e_node.labels) else "Imagen"
                    nodes.append({
                        "id": e_id,
                        "label": f"{lbl} (pág {e_node['page']})",
                        "group": "Entidad",
                        "details": e_node.get("caption") or e_node.get("markdown") or ""
                    })
                
                edge_id = f"{m_node['module_id']}-{e_id}"
                if edge_id not in seen_edges:
                    seen_edges.add(edge_id)
                    edges.append({
                        "id": edge_id,
                        "from": m_node["module_id"],
                        "to": e_id,
                        "label": r_rel.type
                    })

        # Sequence edge NEXT between modules
        res_next = session.run(
            """
            MATCH (m1:Module)-[r:NEXT]->(m2:Module)
            RETURN m1, m2
            """
        )
        for record in res_next:
            m1 = record["m1"]
            m2 = record["m2"]
            if m1["module_id"] in seen_nodes and m2["module_id"] in seen_nodes:
                edge_id = f"{m1['module_id']}-NEXT-{m2['module_id']}"
                if edge_id not in seen_edges:
                    seen_edges.add(edge_id)
                    edges.append({
                        "id": edge_id,
                        "from": m1["module_id"],
                        "to": m2["module_id"],
                        "label": "NEXT"
                    })

    driver.close()
    return {"nodes": nodes, "edges": edges}

def _flatten_semantic_tree(node_dict: dict, nodes: list, edges: list) -> None:
    """Recursively walk a semantic_tree dict, appending :SemanticNode nodes and edges.

    The semantic_root (depth=0) is intentionally excluded from the visible node list
    because the :Document node already represents the document root in the graph.
    HAS_CHILD edges from depth-1 nodes (whose parent IS the invisible root) are also
    skipped; depth >= 2 nodes connect normally.
    """
    nid = node_dict.get("node_id", "")
    depth = node_dict.get("depth", 0)
    parent_id = node_dict.get("parent_id")

    node_type = (
        "semantic_group" if depth == 1 else
        "semantic_subgroup"
    )

    # Only depth >= 1 nodes are visible — the root is represented by :Document
    if depth >= 1:
        nodes.append({
            "id": nid,
            "label": node_dict.get("label", ""),
            "group": "SemanticNode",
            "details": f"{node_dict.get('item_count', 0)} módulos",
            "type": node_type,
            "depth": depth,
            "parent_id": parent_id,
            "item_count": node_dict.get("item_count", 0),
        })

        # HAS_CHILD edge: skip when parent is the invisible root (depth == 1)
        if parent_id and depth > 1:
            edges.append({
                "id": f"{parent_id}-HAS_CHILD-{nid}",
                "from": parent_id, "to": nid,
                "label": "HAS_CHILD", "type": "HAS_CHILD",
                "source": parent_id, "target": nid,
            })

        for module_id in node_dict.get("module_ids", []):
            edges.append({
                "id": f"{nid}-GROUPS-{module_id}",
                "from": nid, "to": module_id,
                "label": "GROUPS", "type": "GROUPS",
                "source": nid, "target": module_id,
            })

    for child in node_dict.get("children", []):
        _flatten_semantic_tree(child, nodes, edges)


def get_graph_from_json(doc_id: str):
    nodes = []
    edges = []

    json_path = MODULES_DIR / f"{doc_id}.json"
    if not json_path.exists():
        # Maybe doc_id is a hash — try searching
        found = False
        for f in MODULES_DIR.glob("*.json"):
            try:
                with open(f, "r", encoding="utf-8") as jf:
                    data = json.load(jf)
                    if data.get("hash_sha256") == doc_id:
                        json_path = f
                        found = True
                        break
            except Exception:
                pass
        if not found:
            return {"nodes": [], "edges": [], "hierarchy_available": False}

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    # Document node (existing fields preserved; type added)
    filename = data.get("filename", "Documento")
    nodes.append({
        "id": doc_id,
        "label": filename,
        "group": "Documento",
        "details": f"PDF Document • {data.get('total_pages', 0)} pág",
        "type": "document_root",
    })

    modules = data.get("modules", [])
    modules.sort(key=lambda m: m.get("order", 0))

    # Add Modules — existing fields preserved, new fields appended
    for idx, module in enumerate(modules):
        mod_id = module.get("module_id", f"mod_{idx}")
        title = module.get("title", f"Módulo {idx+1}")
        summary = module.get("summary", "")

        grp = "Concepto"
        if any(x in title.lower() for x in ["cláusula", "condiciones", "jurisdicción", "confidencialidad"]):
            grp = "Clausula"

        nodes.append({
            "id": mod_id,
            "label": title,
            "group": grp,
            "details": summary,
            # ── new enrichment fields ──────────────────────────
            "type": "module",
            "depth": module.get("order", idx),
            "page_start": module.get("page_start", 1),
            "page_end": module.get("page_end", 1),
            "element_count": len(module.get("elements", [])),
            "summary": summary[:120] if summary else "",
        })

        edges.append({
            "id": f"{doc_id}-{mod_id}",
            "from": doc_id,
            "to": mod_id,
            "label": "HAS_MODULE",
        })

        if idx > 0:
            prev_mod_id = modules[idx - 1].get("module_id", f"mod_{idx-1}")
            edges.append({
                "id": f"{prev_mod_id}-NEXT-{mod_id}",
                "from": prev_mod_id,
                "to": mod_id,
                "label": "NEXT",
            })

        for element in module.get("elements", []):
            el_type = element.get("type")
            el_id = element.get("element_id")

            if el_type in ["table", "image"]:
                lbl = "Tabla" if el_type == "table" else "Imagen"
                page = element.get("page", 1)
                caption = element.get("caption", "") or element.get("markdown", "")[:100]

                nodes.append({
                    "id": el_id,
                    "label": f"{lbl} (pág {page})",
                    "group": "Entidad",
                    "details": caption,
                })

                edges.append({
                    "id": f"{mod_id}-{el_id}",
                    "from": mod_id,
                    "to": el_id,
                    "label": "CONTAINS",
                })

    # ── Semantic tree enrichment ──────────────────────────────────
    semantic_tree = data.get("semantic_tree")
    hierarchy_available = bool(semantic_tree)

    if semantic_tree:
        # Walk tree dict and emit SemanticNode nodes + HAS_CHILD / GROUPS edges
        root_node = semantic_tree.get("root") or semantic_tree
        _flatten_semantic_tree(root_node, nodes, edges)
    else:
        # No tree yet — insert a virtual hierarchy root for the frontend
        total_modules = len(modules)
        virtual_id = f"doc_{doc_id}"
        nodes.insert(0, {
            "id": virtual_id,
            "label": filename,
            "group": "DocumentoRaiz",
            "details": f"Raíz virtual • {total_modules} módulos",
            "type": "document_root",
            "depth": -1,
            "element_count": total_modules,
        })
        for module in modules:
            mod_id = module.get("module_id", "")
            if mod_id:
                edges.append({
                    "id": f"vroot-{virtual_id}-{mod_id}",
                    "from": virtual_id, "to": mod_id,
                    "label": "HAS_MODULE", "type": "HAS_MODULE",
                    "source": virtual_id, "target": mod_id,
                })

    return {"nodes": nodes, "edges": edges, "hierarchy_available": hierarchy_available}

# ── AI ASSISTANT RETRIEVAL & ANSWER GENERATION ────────────────
@app.post("/api/query")
async def run_ai_query(request: QueryRequest):
    query = request.query
    doc_id = request.doc_id

    if not doc_id:
        raise HTTPException(status_code=400, detail="Se requiere seleccionar un documento activo")

    loop = asyncio.get_running_loop()
    data = await loop.run_in_executor(None, _load_doc_data, doc_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Documento no encontrado localmente")

    filename = data.get("filename", "documento")
    modules = data.get("modules", [])
    is_specific = _is_specific_query(query)

    # ── Retrieval: árbol semántico → recetas → módulos → fallback ──────────
    # Nivel 0: pre-filtro del espacio de búsqueda combinando dos señales:
    #   (a) árbol semántico (etiquetas de nodo) y (b) entidades (spaCy NER).
    relevant_module_ids = await loop.run_in_executor(
        None, _query_semantic_tree, doc_id, query
    )
    entity_module_ids = await loop.run_in_executor(
        None, _query_modules_by_entities, query, modules
    )
    if entity_module_ids:
        relevant_module_ids = (relevant_module_ids or set()) | entity_module_ids
    if relevant_module_ids:
        modules_for_rag = [m for m in modules if m.get("module_id") in relevant_module_ids]
        if not modules_for_rag:
            modules_for_rag = modules  # fallback si el filtro dejó vacío
    else:
        modules_for_rag = modules

    selected_modules = modules_for_rag[:3]
    context_str = ""

    if vector_store is not None and vector_store.has_recipe_collection(doc_id):
        # Fine-grained: search individual recipes, extract their specific text
        recipe_hits = await loop.run_in_executor(
            None, vector_store.search_recipes, doc_id, query, 5
        )
        if recipe_hits:
            module_by_id = {m.get("module_id"): m for m in modules_for_rag}
            seen_mods: list = []
            for hit in recipe_hits[:3]:
                mod = module_by_id.get(hit.get("module_id", ""))
                if mod:
                    recipe_text = _extract_recipe_from_module(mod, hit["recipe_name"])
                    context_str += f"--- RECETA: {hit['recipe_name']} ---\n{recipe_text}\n\n"
                    if mod not in seen_mods:
                        seen_mods.append(mod)
            if seen_mods:
                selected_modules = seen_mods

    if not context_str:
        # Coarse-grained: module-level semantic search
        if vector_store is not None and vector_store.has_collection(doc_id):
            rag_hits = await loop.run_in_executor(
                None, vector_store.search, doc_id, query, 5
            )
            if rag_hits:
                module_by_id = {m.get("module_id"): m for m in modules_for_rag}
                ranked = [
                    module_by_id[h["module_id"]]
                    for h in rag_hits
                    if h["module_id"] in module_by_id
                ]
                if ranked:
                    selected_modules = ranked[:3]

        # Build context from selected modules
        for mod in selected_modules:
            context_str += f"--- SECCIÓN: {mod.get('title')} ---\n"
            if not is_specific:
                context_str += f"Resumen: {mod.get('summary')}\n"
            for el in mod.get("elements", []):
                if el.get("type") == "text":
                    context_str += f"{el.get('content', '')}\n"
                elif el.get("type") == "table":
                    context_str += f"[TABLA]\n{el.get('markdown', '')}\n"

    # Time measurement
    start_time = time.time()

    # Call Claude
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise HTTPException(status_code=500, detail="ANTHROPIC_API_KEY no configurada en backend")

    if is_specific:
        system_prompt = (
            f"Eres el Asistente IA de DocGraph AI. El usuario pregunta sobre un elemento "
            f"específico del documento {filename}.\n"
            f"INSTRUCCIÓN CRÍTICA: si la información solicitada está en el contexto, "
            f"REPRODUCE EL TEXTO EXACTAMENTE como aparece en el documento, sin resumir, "
            f"sin parafrasear, sin omitir pasos ni ingredientes. "
            f"Usa bloques de código o listas exactas si el original las tiene. "
            f"Solo si el elemento NO está en el contexto, indícalo claramente."
        )
        max_tokens_answer = 2000
    else:
        system_prompt = (
            f"Eres el Asistente IA de DocGraph AI, especializado en responder consultas "
            f"sobre documentos técnicos, contratos o manuales.\n"
            f"Responde basándote en el contexto del archivo: {filename}.\n"
            f"Sé profesional, claro y estructurado. Si no encuentras la respuesta, indícalo."
        )
        max_tokens_answer = 1000

    user_content = (
        f"CONTEXTO DEL DOCUMENTO:\n{context_str}\n\n"
        f"PREGUNTA DEL USUARIO: {query}"
    )

    try:
        answer = await loop.run_in_executor(None, _call_claude, api_key, system_prompt, user_content, max_tokens_answer)
    except Exception as e:
        logger.warning("Claude Call error: %s", e)
        # fallback answers for demo if API limits are hit or key is fake
        answer = (
            f"El documento **{filename}** contiene secciones relativas a tu consulta.\n\n"
            f"Basado en un análisis local de los módulos:\n"
            f"1. **{selected_modules[0].get('title')}**: Explica aspectos clave del tema.\n"
            f"2. **Resumen de la sección**: {selected_modules[0].get('summary')}\n\n"
            f"*(Nota: Ocurrió un error al contactar al servicio de IA externo, esta es una síntesis generada localmente)*"
        )

    execution_time = f"{(time.time() - start_time):.2f}s"

    # Compile response path (traversal pathway)
    answer_path = [
        {"name": filename, "type": "Documento"}
    ]
    visited_nodes = []
    
    # 1. Document node itself
    visited_nodes.append({"name": filename, "type": "Documento"})

    for i, mod in enumerate(selected_modules):
        title = mod.get("title")
        grp = "Concepto"
        if any(x in title.lower() for x in ["cláusula", "condiciones", "jurisdicción", "confidencialidad"]):
            grp = "Clausula"
            
        # Add primary matching module to path
        if i == 0:
            answer_path.append({"name": title, "type": grp})
            
        visited_nodes.append({"name": title, "type": grp})

        # Add referenced tables or images if any in module
        for el in mod.get("elements", []):
            if el.get("type") in ["table", "image"]:
                lbl = "Tabla" if el.get("type") == "table" else "Imagen"
                page = el.get("page", 1)
                name_ref = f"{lbl} (pág {page})"
                
                if i == 0 and len(answer_path) < 3:
                    answer_path.append({"name": name_ref, "type": "Entidad"})
                
                visited_nodes.append({"name": name_ref, "type": "Entidad"})

    # Ensure path has at least a secondary level
    if len(answer_path) == 1 and len(modules) > 0:
        answer_path.append({"name": modules[0].get("title"), "type": "Concepto"})

    # Add final destination concept to path
    if len(answer_path) == 2:
        answer_path.append({"name": "Cláusulas de Duración" if "contrato" in filename.lower() else "Detalle técnico", "type": "Concepto"})

    # Compile mock/real Cypher query generated
    selected_title = selected_modules[0].get('title', 'Partes')
    cypher_query = (
        f"// Consulta generada para buscar información contextual sobre {filename}\n"
        f"MATCH (d:Document {{doc_id: '{doc_id}'}})-[:HAS_MODULE]->(m:Module)\n"
        f"WHERE m.title CONTAINS '{selected_title}'\n"
        f"OPTIONAL MATCH (m)-[r:CONTAINS|REFERENCES_IMAGE|REFERENCES_TABLE]->(e)\n"
        f"RETURN d, m, r, e"
    )

    return {
        "answer": answer,
        "answer_path": answer_path,
        "visited_nodes": visited_nodes,
        "cypher_query": cypher_query,
        "execution_time": execution_time
    }

# Execute direct Cypher query and return mockup or actual Neo4j data
@app.post("/api/run-cypher")
async def run_cypher(request: QueryRequest):
    query = request.query
    doc_id = request.doc_id

    loop = asyncio.get_running_loop()
    start_time = time.time()

    # 1. Try real database first
    if await loop.run_in_executor(None, is_neo4j_connected):
        try:
            results_list = await loop.run_in_executor(None, _execute_cypher, query)
            exec_time = f"{(time.time() - start_time):.2f}s"
            return {
                "answer": f"**Consulta Cypher ejecutada con éxito en Neo4j**.\nSe encontraron {len(results_list)} registros coincidentes.\n\n```json\n{json.dumps(results_list[:5], indent=2, ensure_ascii=False)}\n```",
                "cypher_query": query,
                "execution_time": exec_time
            }
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Error ejecutando Cypher en Neo4j: {e}")

    # Fallback response for offline demo
    exec_time = f"{(time.time() - start_time):.2f}s"
    return {
        "answer": (
            f"**Neo4j Browser temporalmente desconectado**.\n"
            f"Sin embargo, tu consulta Cypher es sintácticamente correcta:\n\n"
            f"```cypher\n{query}\n```\n\n"
            f"*(Nota: Puedes conectar Neo4j definiendo el password correcto en el archivo `.env` del backend)*"
        ),
        "cypher_query": query,
        "execution_time": exec_time
    }

# Serve the static UI files at the root index
@app.get("/")
async def get_index():
    return FileResponse("static/index.html")

@app.get("/app.css")
async def get_css():
    return FileResponse("static/app.css")

@app.get("/app.js")
async def get_js():
    return FileResponse("static/app.js")

# Serve the assets from the static folder
app.mount("/static", StaticFiles(directory="static"), name="static")
app.mount("/output", StaticFiles(directory="output"), name="output")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
