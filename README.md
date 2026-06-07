# PDF Knowledge Graph RAG — Indexador Inteligente

## El problema

Los sistemas RAG tradicionales dividen documentos en chunks de tamaño fijo. Esto destruye el contexto relacional: una tabla en la página 5 pierde su conexión con el texto que la explica en la página 4. Los papers académicos, manuales técnicos y reportes con tablas se indexan mal porque sus elementos (texto, tablas, imágenes, figuras) están intrínsecamente relacionados.

## La solución

Este sistema extrae y modulariza documentos PDF en **módulos semánticos cohesionados**: unidades temáticas que agrupan texto, tablas e imágenes relacionadas, preservando las referencias cruzadas entre ellos. Estos módulos serán nodos de un Knowledge Graph (Neo4j) que permite recuperación precisa y contextual.

---

## Instalación

```bash
pip install -r requirements.txt
```

Asegúrate de tener el archivo `.env` con:

```
ANTHROPIC_API_KEY=sk-ant-...
```

---

## Variables de entorno

Variables disponibles en `.env`:

| Variable | Descripción | Valor por defecto |
|---|---|---|
| `ANTHROPIC_API_KEY` | Clave de API de Anthropic (requerida) | — |
| `NEO4J_URI` | URI de conexión a Neo4j | `bolt://localhost:7687` |
| `NEO4J_USER` | Usuario de Neo4j | `neo4j` |
| `NEO4J_PASSWORD` | Contraseña de Neo4j | — |
| `MONGODB_URI` | URI de MongoDB (opcional) | — |
| `ALLOWED_ORIGINS` | Orígenes CORS permitidos, separados por coma | `http://localhost:8000` |
| `LOG_LEVEL` | Nivel de logging (`DEBUG`, `INFO`, `WARNING`, `ERROR`) | `INFO` |
| `MAX_CONCURRENT_JOBS` | Máximo de PDFs procesándose en paralelo (cada uno lanza ~6 workers LLM) | `2` |

**`ALLOWED_ORIGINS`**: controla qué dominios pueden hacer peticiones al servidor desde un navegador. En desarrollo basta con `http://localhost:8000`. En producción, especifica el dominio exacto de tu frontend, por ejemplo:

```
ALLOWED_ORIGINS=https://mi-app.ejemplo.com,https://www.mi-app.ejemplo.com
```

> **Nota de seguridad:** el servidor nunca acepta `*` con credenciales. Si necesitas autenticación basada en cookies o cabeceras `Authorization`, añade el origen explícito en `ALLOWED_ORIGINS`.

---

## Uso

1. Coloca uno o más archivos `.pdf` en la carpeta `docs/`
2. Ejecuta:

```bash
python main.py
```

El sistema procesa cada PDF y guarda el resultado en `output/modules/<doc_id>.json`.

---

## Fases implementadas

### Fase 1A — Extractor de texto (`src/extractor/text_extractor.py`)

Usa `pdfplumber` para extraer bloques de texto con metadatos completos:
- Posición exacta (bounding box)
- Tamaño de fuente promedio de la línea
- Detección dinámica de headings: font_size > promedio × 1.2, o texto en mayúsculas con ≤10 palabras

### Fase 1B — Extractor de tablas (`src/extractor/table_extractor.py`)

Usa `pdfplumber` con estrategia de detección por líneas:
- Extrae el contenido estructurado como `List[List[str]]`
- Genera representación Markdown lista para consumo por LLMs
- Filtra tablas-ruido (menos de 2×2 celdas)

### Fase 1C — Extractor de imágenes (`src/extractor/image_extractor.py`)

Usa `pymupdf` (fitz) para extraer imágenes embebidas:
- Guarda cada imagen en `output/images/` con nombre único basado en hash del documento
- Obtiene bounding box de cada imagen en la página
- Filtra íconos y ruido visual (< 50×50 px)

### Fase 2 — Modularizador semántico (`src/modulator/semantic_modulator.py`)

Agrupa elementos en módulos temáticos cohesionados:
1. **Detección de cortes**: nuevo módulo en cada heading o salto de más de 2 páginas
2. **Asignación**: todos los elementos (texto, tablas, imágenes) de una sección van al mismo módulo
3. **Referencias cruzadas**: detecta menciones de "Figura N", "Tabla N" en el texto
4. **Metadata LLM**: llama a `claude-haiku-4-5` para generar título y resumen de cada módulo

---

## Estructura de carpetas

```
project/
├── .env                          # API key de Anthropic
├── docs/                         # PDFs a procesar
├── output/
│   ├── images/                   # imágenes extraídas (.png, .jpeg)
│   ├── tables/                   # (reservado para fase 3)
│   └── modules/                  # resultado completo en JSON por documento
├── src/
│   ├── extractor/
│   │   ├── text_extractor.py
│   │   ├── table_extractor.py
│   │   └── image_extractor.py
│   ├── modulator/
│   │   └── semantic_modulator.py
│   └── models/
│       └── schemas.py            # Pydantic v2 models
├── main.py
├── requirements.txt
└── README.md
```

---

## Output esperado

```
============================================================
Procesando: mi_documento.pdf
============================================================
  Calculando hash SHA-256...
  [1/3] Extrayendo texto...
         → 342 bloques de texto extraídos
  [2/3] Extrayendo tablas...
         → 12 tablas extraídas
  [3/3] Extrayendo imágenes...
         → 8 imágenes extraídas
  [4/4] Modularizando semánticamente (llamando a LLM)...
         → 18 módulos semánticos generados

  Páginas        : 45
  Elementos      : 362
  Módulos        : 18
  Resultado JSON : output/modules/abc123.json

────────────────────────────────────────────────────────────
  Resumen de módulos — mi_documento.pdf
────────────────────────────────────────────────────────────
  Módulo 1: "Introducción" (págs 1-2, 15 elementos)
  Módulo 2: "Metodología EOQ" (págs 3-7, 24 elementos)
  ...
```

El archivo JSON en `output/modules/` contiene la representación completa del documento con todos los módulos, elementos, bounding boxes y referencias cruzadas.

---

## Próximos pasos (Fases 3-6)

| Fase | Componente | Descripción |
|------|-----------|-------------|
| 3 | Agente Juez (LangGraph) | Valida calidad de cada módulo. Si el resumen es pobre o el agrupamiento incorrecto, retroalimenta al modularizador |
| 4 | Knowledge Graph Neo4j | Crea nodos `(:Module)`, `(:Element)`, relaciones `CONTAINS`, `REFERENCES`, embeddings vectoriales en cada nodo |
| 5 | Agente Orquestador (LangGraph) | Analiza la consulta del usuario y hace routing inteligente hacia los nodos relevantes del grafo |
| 6 | RAG Dirigido | Recupera chunks del nodo correcto, genera respuesta con contexto completo preservado |
