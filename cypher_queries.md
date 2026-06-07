# Consultas Cypher para Neo4j Browser
# Abre http://localhost:7474 y pega cada bloque en la barra de consulta

---

## 1. Vista general del documento
```cypher
MATCH (d:Document)-[:HAS_MODULE]->(m:Module)
RETURN d, m
```

## 2. Todos los módulos ordenados (tabla)
```cypher
MATCH (d:Document)-[:HAS_MODULE]->(m:Module)
RETURN m.order AS orden, m.title AS titulo, 
       m.page_start AS pag_inicio, m.page_end AS pag_fin,
       size([(m)-[:CONTAINS]->() | 1]) AS n_elementos
ORDER BY m.order
```

## 3. Cadena de módulos (flujo del documento)
```cypher
MATCH p = (m1:Module)-[:NEXT*..10]->(m2:Module)
WHERE NOT ()-[:NEXT]->(m1)
RETURN p LIMIT 1
```

## 4. Un módulo con todos sus elementos
```cypher
MATCH (m:Module)-[:CONTAINS]->(e)
WHERE m.order = 1
RETURN m, e
```

## 5. Módulos que contienen tablas
```cypher
MATCH (m:Module)-[:CONTAINS {type: 'table'}]->(t:TableElement)
RETURN m.title AS modulo, t.n_rows AS filas, t.n_cols AS columnas, 
       t.page AS pagina, t.markdown AS tabla
ORDER BY t.page
```

## 6. Módulos con referencias cruzadas (texto -> imagen o tabla)
```cypher
MATCH (m:Module)-[r:REFERENCES_IMAGE|REFERENCES_TABLE]->(e)
RETURN m.title AS modulo, type(r) AS tipo_referencia, 
       labels(e)[0] AS tipo_elemento, e.page AS pagina
ORDER BY m.order
```

## 7. Buscar texto por palabra clave
```cypher
MATCH (m:Module)-[:CONTAINS]->(t:TextElement)
WHERE toLower(t.content) CONTAINS 'instalacion'
RETURN m.title AS modulo, m.page_start AS pagina, 
       substring(t.content, 0, 200) AS fragmento
LIMIT 20
```

## 8. Solo headings (títulos de sección extraídos)
```cypher
MATCH (m:Module)-[:CONTAINS]->(t:TextElement {is_heading: true})
RETURN m.order AS orden_modulo, t.page AS pagina, 
       t.content AS heading, t.font_size AS tamano_fuente
ORDER BY t.page
LIMIT 50
```

## 9. Imágenes grandes (posibles diagramas importantes)
```cypher
MATCH (m:Module)-[:CONTAINS]->(i:ImageElement)
WHERE i.width > 500 AND i.height > 500
RETURN m.title AS modulo, i.page AS pagina,
       i.width AS ancho, i.height AS alto, i.file_path AS archivo
ORDER BY (i.width * i.height) DESC
LIMIT 20
```

## 10. Grafo completo — muestra nodos y aristas (limitar a pocos módulos)
```cypher
MATCH (d:Document)-[:HAS_MODULE]->(m:Module)
WITH d, m ORDER BY m.order LIMIT 5
MATCH (m)-[:CONTAINS]->(e)
RETURN d, m, e
```

## 11. Estadísticas del grafo
```cypher
MATCH (d:Document) WITH count(d) AS docs
MATCH (m:Module)   WITH docs, count(m) AS modules
MATCH (t:TextElement)  WITH docs, modules, count(t) AS texts
MATCH (tb:TableElement) WITH docs, modules, texts, count(tb) AS tables
MATCH (i:ImageElement)  WITH docs, modules, texts, tables, count(i) AS images
RETURN docs, modules, texts, tables, images
```

## 12. Módulo más denso (más elementos)
```cypher
MATCH (m:Module)-[:CONTAINS]->(e)
RETURN m.title AS titulo, m.page_start AS pagina, count(e) AS elementos
ORDER BY elementos DESC
LIMIT 10
```
