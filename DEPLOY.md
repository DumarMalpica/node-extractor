# Guía de ejecución y despliegue

Cómo correr el proyecto **localmente** y cómo subirlo a **Railway**.

---

## 1. Ejecución local

### Requisitos

- Python 3.10–3.11
- Una API key de Anthropic

### Pasos

```bash
# 1. Clonar / entrar al proyecto
cd extractor

# 2. (Recomendado) crear un entorno virtual
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
source .venv/bin/activate

# 3. Instalar dependencias (incluye spaCy + modelo de español)
pip install -r requirements.txt
```

> El modelo de español (`es_core_news_md`) se instala automáticamente con
> `requirements.txt`. Si prefieres descargarlo a mano:
> `python -m spacy download es_core_news_md`

### Configurar variables de entorno

Crea un archivo `.env` en la raíz (si no existe, `run.py` genera uno básico):

```env
ANTHROPIC_API_KEY=sk-ant-...        # requerida

# Neo4j (opcional — el sistema funciona sin él, guardando solo JSON)
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=tu_password

# Opcionales
MONGODB_URI=
ALLOWED_ORIGINS=http://localhost:8000
MAX_CONCURRENT_JOBS=2
LLM_WORKERS=3
SPACY_MODEL=es_core_news_md         # cambia el modelo NER si lo deseas
ENTITY_REQUIRE_PROPN=1              # 1 = filtra entidades sin nombre propio (menos ruido)
```

> **Afinar entidades (opcional):** puedes reducir el ruido del NER editando dos
> archivos en `config/`:
> - `config/entity_blacklist.txt` — términos a descartar siempre (uno por línea).
> - `config/entity_patterns.jsonl` — patrones de dominio (EntityRuler) que tienen
>   prioridad sobre el NER, p.ej. para capturar platos, fármacos o normas.
>
> Ambos son opcionales; si no existen, se usa solo el NER genérico.

### Arrancar

**Servidor web (interfaz + API):**

```bash
python run.py
```

Abre <http://127.0.0.1:8000>. `run.py` verifica dependencias, crea el `.env` si falta y levanta FastAPI con recarga automática.

**Procesar PDFs por lote (sin servidor):**

```bash
# Coloca tus .pdf en docs/ y ejecuta:
python main.py

# Opciones útiles:
python main.py --max-pages 10      # solo primeras 10 páginas (pruebas)
python main.py --skip-llm          # sin llamadas al LLM (rápido)
python main.py --skip-entities     # sin extracción de entidades spaCy
```

Los resultados quedan en `output/modules/<doc_id>.json`.

---

## 2. Despliegue en Railway

Railway detecta el proyecto Python automáticamente (Nixpacks) e instala
`requirements.txt`. El arranque lo define el `Procfile` ya incluido:

```
web: uvicorn app:app --host 0.0.0.0 --port $PORT
```

> Importante: en Railway **no** se usa `run.py` (fija `127.0.0.1:8000`). El
> `Procfile` enlaza a `0.0.0.0` y usa el puerto que asigna Railway (`$PORT`).

### Pasos

1. **Sube el código a un repo de GitHub** (Railway despliega desde Git):

   ```bash
   git init
   git add .
   git commit -m "Deploy inicial"
   git branch -M main
   git remote add origin https://github.com/<tu-usuario>/<tu-repo>.git
   git push -u origin main
   ```

2. **Crea el proyecto en Railway:**
   - Entra a <https://railway.app> → **New Project** → **Deploy from GitHub repo**.
   - Selecciona tu repositorio. Railway instalará dependencias y usará el `Procfile`.

3. **Configura las variables de entorno** en Railway
   (pestaña **Variables** del servicio):

   | Variable | Valor |
   |---|---|
   | `ANTHROPIC_API_KEY` | tu key de Anthropic (**requerida**) |
   | `ALLOWED_ORIGINS` | la URL pública de tu app, p.ej. `https://tu-app.up.railway.app` |
   | `NEO4J_URI` | (opcional) URI de Neo4j AuraDB, p.ej. `neo4j+s://xxxx.databases.neo4j.io` |
   | `NEO4J_USER` | (opcional) `neo4j` |
   | `NEO4J_PASSWORD` | (opcional) tu password de AuraDB |
   | `MONGODB_URI` | (opcional) cadena de conexión de MongoDB Atlas |
   | `MAX_CONCURRENT_JOBS` | `2` |
   | `LLM_WORKERS` | `3` |

   > No definas `PORT`: Railway la inyecta sola y el `Procfile` la consume.

4. **Genera el dominio público:** en **Settings → Networking → Generate Domain**.
   Visita la URL: deberías ver la interfaz.

### Base de datos de grafo (opcional pero recomendada)

El grafo de conocimiento (nodos `Module`, `Entity`, relaciones `MENTIONS`, etc.)
requiere Neo4j. La forma más simple en la nube:

- Crea una instancia gratuita en **Neo4j AuraDB** (<https://neo4j.com/cloud/aura>).
- Copia `URI`, usuario y password a las variables `NEO4J_*` de Railway.

Sin Neo4j el sistema **igual funciona**: procesa los PDFs y guarda los módulos y
entidades en JSON, solo que no construye el grafo.

---

## 3. Verificación rápida

Tras desplegar (local o Railway):

1. Abre la URL → debería cargar la interfaz.
2. Sube un PDF o colócalo en `docs/`.
3. Revisa los logs: deberías ver las fases de extracción, modularización y
   `Entidades extraídas: N en M módulos`.
4. Si Neo4j está conectado, consulta el grafo:

   ```cypher
   MATCH (m:Module)-[:MENTIONS]->(e:Entity)
   RETURN e.text, e.label, count(m) AS modulos
   ORDER BY modulos DESC LIMIT 20
   ```
