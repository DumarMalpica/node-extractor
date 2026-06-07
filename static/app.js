// ── STATE MANAGEMENT ──────────────────────────────────────────
const API_BASE = (window.location.protocol === 'file:' || window.location.host === '')
    ? 'http://127.0.0.1:8000'
    : '';

let currentDocId = null;
let currentDocName = null;
let documents = [];
let allGraphNodes = [];
let allGraphEdges = [];
let currentCategoryFilter = 'Todos';
let visNetwork = null;
let visNodes = null;
let visEdges = null;
let executedCypherQuery = '';
let currentTab = 'extraccion';

// Pagination state
let currentPage = 1;
const itemsPerPage = 4;

// ── INITIALIZATION ───────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
    initApp();
});

function initApp() {
    fetchApiStatus();
    fetchDocuments();
    setupDragAndDrop();

    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') closeCypherModal();
    });

    // Poll every 2s when processing, 5s otherwise
    setInterval(() => {
        fetchDocuments();
        if (documents.some(d => d.status === 'Procesando' || d.status === 'En cola')) {
            setTimeout(fetchDocuments, 2000);
        }
    }, 5000);
}

// ── TAB SWITCHING ────────────────────────────────────────────
function switchTab(tabName) {
    currentTab = tabName;

    // Hide all panels
    document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
    const panel = document.getElementById(`tab-${tabName}`);
    if (panel) panel.classList.add('active');

    // Update sidebar active state
    document.querySelectorAll('.sidebar-nav ul li[data-tab]').forEach(li => {
        li.classList.toggle('active', li.dataset.tab === tabName);
    });

    // Load tab-specific data
    if (tabName === 'nodos') loadNodesTab();
    else if (tabName === 'historial') loadHistorial();
    else if (tabName === 'ajustes') loadAjustes();
    else if (tabName === 'consultas') {
        loadHistorySidebar();
    }
}

// ── API STATUS ───────────────────────────────────────────────
async function fetchApiStatus() {
    try {
        const res = await fetch(`${API_BASE}/api/status`);
        const data = await res.json();

        const autoProcBadge = document.getElementById('auto-proc-badge');
        if (data.background_observer) {
            autoProcBadge.className = 'status-badge green-badge active-badge';
            autoProcBadge.innerText = 'Activo';
        } else {
            autoProcBadge.className = 'status-badge red-badge active-badge';
            autoProcBadge.innerText = 'Inactivo';
        }
    } catch (e) {
        console.error('Error fetching API status:', e);
    }
}

// ── DOCUMENT OPERATIONS ──────────────────────────────────────
async function fetchDocuments(forceSelect = false) {
    try {
        const res = await fetch(`${API_BASE}/api/documents`);
        const data = await res.json();

        documents = data.documents || [];
        renderDocumentList();

        if (documents.length > 0 && !currentDocId) {
            const firstDoc = documents[0];
            selectDocument(firstDoc.doc_id, firstDoc.filename);
        } else if (forceSelect && currentDocId) {
            const activeDoc = documents.find(d => d.doc_id === currentDocId);
            if (activeDoc) selectDocument(activeDoc.doc_id, activeDoc.filename, false);
        }
    } catch (e) {
        console.error('Error fetching documents:', e);
    }
}

function renderDocumentList() {
    const container = document.getElementById('doc-list-container');
    if (!container) return;

    const searchQuery = document.getElementById('doc-search').value.toLowerCase();
    const statusFilter = document.getElementById('doc-status-filter').value;

    let filteredDocs = documents.filter(doc => {
        const matchesSearch = doc.filename.toLowerCase().includes(searchQuery);
        const matchesStatus = (statusFilter === 'Todos') || (doc.status === statusFilter);
        return matchesSearch && matchesStatus;
    });

    const totalDocs = filteredDocs.length;
    const totalPages = Math.ceil(totalDocs / itemsPerPage) || 1;
    if (currentPage > totalPages) currentPage = totalPages;

    const startIndex = (currentPage - 1) * itemsPerPage;
    const endIndex = Math.min(startIndex + itemsPerPage, totalDocs);
    const paginatedDocs = filteredDocs.slice(startIndex, endIndex);

    const pagInfo = document.getElementById('pagination-info');
    pagInfo.innerText = totalDocs === 0 ? '0-0 de 0' : `${startIndex + 1}-${endIndex} de ${totalDocs}`;

    if (paginatedDocs.length === 0) {
        container.innerHTML = '<div class="loader-placeholder">No se encontraron documentos</div>';
        return;
    }

    let html = '';
    paginatedDocs.forEach(doc => {
        const isActive = doc.doc_id === currentDocId ? 'active' : '';
        const sizeMb = (doc.size_bytes / (1024 * 1024)).toFixed(1);
        const pageText = doc.total_pages === 1 ? '1 página' : `${doc.total_pages} páginas`;

        const isProcessing = doc.status === 'Procesando' || doc.status === 'En cola';
        let badgeClass = 'green-badge';
        if (isProcessing) badgeClass = 'amber-badge';
        if (doc.status === 'Error') badgeClass = 'red-badge';

        let dateStr = 'Hoy';
        if (doc.extraction_date) {
            try {
                const date = new Date(doc.extraction_date);
                dateStr = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
                const now = new Date();
                if (now.toDateString() !== date.toDateString()) {
                    dateStr = date.toLocaleDateString([], { day: 'numeric', month: 'short' }) + ', ' + dateStr;
                }
            } catch (e) {
                dateStr = doc.extraction_date.slice(0, 10);
            }
        }

        const srcBadge = doc.source === 'mongodb'
            ? '<span class="source-mongo-badge">MongoDB</span>'
            : '';

        const pct = doc.progress || 0;
        const step = doc.step || '';

        const progressHtml = isProcessing ? `
            <div class="doc-progress-wrap">
                <div class="doc-progress-bar" style="width:${pct}%"></div>
            </div>
            <span class="doc-step-text">${step}</span>
        ` : '';

        html += `
            <div class="doc-item ${isActive}" onclick="selectDocument('${doc.doc_id}', '${doc.filename}')">
                <div class="doc-icon-box ${isProcessing ? 'processing-icon' : ''}">
                    <span class="material-icons-round">${isProcessing ? 'hourglass_top' : 'picture_as_pdf'}</span>
                </div>
                <div class="doc-info">
                    <span class="doc-name" title="${doc.filename}">${doc.filename}</span>
                    <span class="doc-meta">${pageText} • ${sizeMb} MB ${srcBadge}</span>
                    ${progressHtml}
                    <div class="doc-status-row">
                        <span class="status-badge ${badgeClass}">${doc.status}${isProcessing && pct > 0 ? ` ${pct}%` : ''}</span>
                        <span class="doc-date">${dateStr}</span>
                    </div>
                </div>
                <button class="doc-action-btn" title="Eliminar" onclick="event.stopPropagation(); deleteDocument('${doc.doc_id}')">
                    <span class="material-icons-round">delete_outline</span>
                </button>
            </div>
        `;
    });

    container.innerHTML = html;
}

function filterDocuments() {
    currentPage = 1;
    renderDocumentList();
}

function changePage(direction) {
    const searchQuery = document.getElementById('doc-search').value.toLowerCase();
    const statusFilter = document.getElementById('doc-status-filter').value;
    const filteredDocs = documents.filter(doc => {
        const matchesSearch = doc.filename.toLowerCase().includes(searchQuery);
        const matchesStatus = (statusFilter === 'Todos') || (doc.status === statusFilter);
        return matchesSearch && matchesStatus;
    });

    const totalPages = Math.ceil(filteredDocs.length / itemsPerPage) || 1;
    const newPage = currentPage + direction;
    if (newPage >= 1 && newPage <= totalPages) {
        currentPage = newPage;
        renderDocumentList();
    }
}

function selectDocument(docId, docName, fetchGraph = true) {
    currentDocId = docId;
    currentDocName = docName;
    renderDocumentList();

    if (fetchGraph) loadGraphData();

    // Update nodos tab subtitle
    const nodesSubtitle = document.getElementById('nodos-doc-subtitle');
    if (nodesSubtitle) nodesSubtitle.innerText = `Documento activo: ${docName}`;

    // Reload nodos tab if currently visible
    if (currentTab === 'nodos') loadNodesTab();
}

async function deleteDocument(docId) {
    if (!confirm('¿Estás seguro de que deseas eliminar este documento y su grafo?')) return;

    try {
        const res = await fetch(`${API_BASE}/api/documents/delete`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ doc_id: docId })
        });

        if (res.ok) {
            showToast('Documento eliminado con éxito', 'success');
            if (currentDocId === docId) {
                currentDocId = null;
                currentDocName = null;
            }
            fetchDocuments();
        } else {
            showToast('Error al eliminar el documento', 'error');
        }
    } catch (e) {
        showToast('Error de red al eliminar', 'error');
    }
}

// ── DRAG AND DROP UPLOADS ────────────────────────────────────
function setupDragAndDrop() {
    const dropZone = document.getElementById('drop-zone');
    if (!dropZone) return;

    dropZone.addEventListener('dragover', (e) => {
        e.preventDefault();
        dropZone.classList.add('dragover');
    });

    dropZone.addEventListener('dragleave', () => {
        dropZone.classList.remove('dragover');
    });

    dropZone.addEventListener('drop', (e) => {
        e.preventDefault();
        dropZone.classList.remove('dragover');
        const files = e.dataTransfer.files;
        if (files.length > 0) uploadFiles(files);
    });

    const fileInput = document.getElementById('file-input');
    fileInput.addEventListener('change', () => {
        if (fileInput.files.length > 0) uploadFiles(fileInput.files);
    });
}

function triggerFileInput() {
    document.getElementById('file-input').click();
}

async function uploadFiles(files) {
    const formData = new FormData();
    for (let i = 0; i < files.length; i++) {
        formData.append('files', files[i]);
    }

    showToast('Subiendo archivo(s)...', 'info');

    try {
        const res = await fetch(`${API_BASE}/api/documents/upload`, {
            method: 'POST',
            body: formData
        });

        if (res.ok) {
            showToast('Archivo subido — procesamiento iniciado', 'success');
            // Poll quickly to show progress right away
            fetchDocuments();
            setTimeout(fetchDocuments, 1500);
            setTimeout(fetchDocuments, 3500);
        } else {
            const err = await res.text();
            showToast(`Error al subir: ${err}`, 'error');
        }
    } catch (e) {
        showToast('Error al subir archivos', 'error');
    }
}

// ── GRAPH VISUALIZATION & FILTERING ──────────────────────────
async function loadGraphData() {
    if (!currentDocId) return;

    const refreshBtn = document.getElementById('btn-refresh-graph');
    if (refreshBtn) refreshBtn.classList.add('spinning');

    try {
        const res = await fetch(`${API_BASE}/api/graph?doc_id=${currentDocId}`);
        const data = await res.json();

        allGraphNodes = data.nodes || [];
        allGraphEdges = data.edges || [];
        updateHierarchyBadge(data.hierarchy_available !== false, currentDocId);

        updateCategoryCounts();
        filterGraph(currentCategoryFilter);
    } catch (e) {
        showToast('Error al cargar datos del grafo', 'error');
    } finally {
        if (refreshBtn) refreshBtn.classList.remove('spinning');
    }
}

function updateCategoryCounts() {
    const counts = { Todos: allGraphNodes.length, Entidad: 0, Concepto: 0, Clausula: 0, Relacion: allGraphEdges.length };

    allGraphNodes.forEach(node => {
        const type = node.group;
        if (type === 'Entidad') counts.Entidad++;
        else if (type === 'Concepto') counts.Concepto++;
        else if (type === 'Clausula') counts.Clausula++;
    });

    document.getElementById('count-all').innerText = counts.Todos;
    document.getElementById('count-entity').innerText = counts.Entidad;
    document.getElementById('count-concept').innerText = counts.Concepto;
    document.getElementById('count-clause').innerText = counts.Clausula;
    document.getElementById('count-rel').innerText = counts.Relacion;
}

function filterGraph(category) {
    currentCategoryFilter = category;

    const pills = document.querySelectorAll('.category-pills .pill');
    pills.forEach(pill => pill.classList.remove('active'));

    if (category === 'Todos') document.getElementById('pill-all').classList.add('active');
    else if (category === 'Entidad') document.getElementById('pill-entity').classList.add('active');
    else if (category === 'Concepto') document.getElementById('pill-concept').classList.add('active');
    else if (category === 'Clausula') document.getElementById('pill-clause').classList.add('active');
    else if (category === 'Relacion') document.getElementById('pill-rel').classList.add('active');

    let nodesToRender = [];
    let edgesToRender = [];

    if (category === 'Todos' || category === 'Relacion') {
        nodesToRender = [...allGraphNodes];
        edgesToRender = [...allGraphEdges];
    } else {
        nodesToRender = allGraphNodes.filter(n => n.group === category || n.group === 'Documento');
        const nodeIds = new Set(nodesToRender.map(n => n.id));
        edgesToRender = allGraphEdges.filter(e => nodeIds.has(e.from) && nodeIds.has(e.to));
    }

    renderVisNetwork(nodesToRender, edgesToRender);
}

// ── GRAPH STYLE MAPS ─────────────────────────────────────────

// Maps Neo4j node labels (from the backend) to display properties.
// Used by getNodeType() as the authoritative resolver for both the Neo4j
// and JSON graph paths.
const NODE_TYPE_MAP = {
    // Existing Neo4j labels
    Document:     { label: 'Documento',       color: '#7F77DD' },
    Module:       { label: 'Concepto',        color: '#1D9E75' },
    TextElement:  { label: 'Entidad',         color: '#378ADD' },
    TableElement: { label: 'Cláusula',        color: '#ED93B1' },
    ImageElement: { label: 'Entidad',         color: '#378ADD' },
    // SemanticTree labels
    SemanticNode:      { label: 'Grupo semántico', color: '#D85A30' },
    semantic_group:    { label: 'Grupo semántico', color: '#D85A30' },
    semantic_subgroup: { label: 'Subgrupo',        color: '#F0997B' },
};

/**
 * Resolve a node's display type.
 * Checks node.labels (Neo4j array) first, then node.type (enriched JSON path).
 * Returns { label, color } or the default "Relación" entry.
 */
function getNodeType(node) {
    if (Array.isArray(node.labels)) {
        for (const lbl of node.labels) {
            if (NODE_TYPE_MAP[lbl]) return NODE_TYPE_MAP[lbl];
        }
    }
    if (node.type && NODE_TYPE_MAP[node.type]) return NODE_TYPE_MAP[node.type];
    return { label: 'Relación', color: '#BA7517' };
}

const NODE_STYLES = {
    document_root:    { radius: 36, color: '#534AB7', borderColor: '#3C3489', labelSize: 14, shape: 'diamond',  fontColor: '#fff' },
    semantic_root:    { radius: 32, color: '#534AB7', borderColor: '#3C3489', labelSize: 13, shape: 'diamond',  fontColor: '#fff' },
    semantic_group:   { radius: 26, color: '#1D9E75', borderColor: '#0F6E56', labelSize: 12, shape: 'hexagon',  fontColor: '#fff' },
    semantic_subgroup:{ radius: 20, color: '#5DCAA5', borderColor: '#1D9E75', labelSize: 11, shape: 'hexagon',  fontColor: '#0f172a' },
    module:           { radius: 16, color: '#378ADD', borderColor: '#185FA5', labelSize: 10, shape: 'dot',      fontColor: '#fff' },
};
const DEFAULT_STYLE = { radius: 14, color: '#888780', borderColor: '#5F5E5A', labelSize: 10, shape: 'dot', fontColor: '#fff' };

const EDGE_STYLES = {
    HAS_CHILD:  { color: '#534AB7', width: 2,   dashes: false },
    GROUPS:     { color: '#1D9E75', width: 1.5, dashes: [5, 3] },
    HAS_MODULE: { color: '#378ADD', width: 1,   dashes: [3, 3] },
    CONTAINS:   { color: '#888780', width: 1,   dashes: false },
};

function buildTooltip(node) {
    const t = node.type;
    if (t === 'document_root') {
        return `<div class="vis-tooltip"><strong>${node.label}</strong><br>Módulos: ${node.element_count ?? '–'}</div>`;
    }
    if (t === 'semantic_root' || t === 'semantic_group' || t === 'semantic_subgroup') {
        return `<div class="vis-tooltip"><strong>${node.label}</strong><br>Nivel: ${node.depth ?? '–'} · Módulos agrupados: ${node.item_count ?? '–'}</div>`;
    }
    if (t === 'module') {
        const pages = (node.page_start && node.page_end) ? `Págs. ${node.page_start}–${node.page_end} · ` : '';
        const summ = node.summary ? `<br><em>${node.summary}</em>` : '';
        return `<div class="vis-tooltip"><strong>${node.label}</strong><br>${pages}Elementos: ${node.element_count ?? '–'}${summ}</div>`;
    }
    return node.details || node.label || '';
}

function updateHierarchyBadge(hierarchyAvailable, docId) {
    const container = document.querySelector('.graph-canvas-container');
    if (!container) return;
    const existing = document.getElementById('hierarchy-badge');
    if (existing) existing.remove();
    if (!hierarchyAvailable) {
        const badge = document.createElement('div');
        badge.id = 'hierarchy-badge';
        badge.className = 'hierarchy-badge';
        badge.innerHTML = `
            <span class="material-icons-round" style="font-size:14px;vertical-align:middle">account_tree</span>
            Árbol semántico no generado — visualización plana
            <button class="badge-rebuild-btn" onclick="rebuildSemanticTree('${docId}')">Generar árbol</button>
        `;
        container.appendChild(badge);
    }
}

async function rebuildSemanticTree(docId) {
    const btn = document.querySelector('.badge-rebuild-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Generando…'; }
    try {
        const res = await fetch(`${API_BASE}/api/documents/${docId}/rebuild-tree`, { method: 'POST' });
        const data = await res.json();
        if (data.status === 'ok') {
            showToast(`Árbol generado: ${data.total_nodes} nodos, profundidad ${data.max_depth}`, 'success');
            loadGraphData();
        } else {
            showToast('Error generando árbol semántico', 'error');
            if (btn) { btn.disabled = false; btn.textContent = 'Generar árbol'; }
        }
    } catch (e) {
        showToast('Error de conexión', 'error');
        if (btn) { btn.disabled = false; btn.textContent = 'Generar árbol'; }
    }
}

function renderVisNetwork(nodesArray, edgesArray) {
    const container = document.getElementById('graph-network-view');
    if (!container) return;

    if (typeof vis === 'undefined') {
        container.innerHTML = `
            <div class="loader-placeholder" style="flex-direction:column;padding:2rem;text-align:center;height:100%;display:flex;justify-content:center;align-items:center">
                <span class="material-icons-round" style="font-size:3.5rem;color:#6366f1;margin-bottom:1rem">wifi_off</span>
                <h3 style="font-size:1.1rem;font-weight:600;margin-bottom:.5rem">Visualizador desconectado</h3>
                <p style="font-size:.875rem;color:#64748b;max-width:320px">La librería Vis.js no pudo cargarse. Verifica tu conexión a internet.</p>
            </div>
        `;
        return;
    }

    visNodes = new vis.DataSet(nodesArray.map(node => {
        const truncLabel = node.label.length > 30 ? node.label.slice(0, 28) + '…' : node.label;
        const tooltip = buildTooltip(node);

        // Type-based styling for enriched nodes from the new backend
        if (node.type && NODE_STYLES[node.type]) {
            const s = NODE_STYLES[node.type];
            return {
                id: node.id,
                label: truncLabel,
                title: tooltip,
                shape: s.shape,
                size: s.radius,
                borderWidth: 2,
                color: {
                    background: s.color,
                    border: s.borderColor,
                    highlight: { background: s.color, border: '#ffffff' },
                    hover:      { background: s.color, border: '#ffffff' },
                },
                font: { face: 'Inter', size: s.labelSize, color: s.fontColor, bold: true },
            };
        }

        // Legacy group-based styling — unchanged
        let colorConfig = {};
        if (node.group === 'Documento') {
            colorConfig = { background: '#f5f3ff', border: '#8b5cf6', highlight: { background: '#ede9fe', border: '#7c3aed' } };
        } else if (node.group === 'Entidad') {
            colorConfig = { background: '#eff6ff', border: '#3b82f6', highlight: { background: '#dbeafe', border: '#2563eb' } };
        } else if (node.group === 'Concepto') {
            colorConfig = { background: '#ecfdf5', border: '#10b981', highlight: { background: '#d1fae5', border: '#059669' } };
        } else if (node.group === 'Clausula') {
            colorConfig = { background: '#fdf2f8', border: '#ec4899', highlight: { background: '#fce7f3', border: '#db2777' } };
        } else {
            colorConfig = { background: '#fffbeb', border: '#f59e0b', highlight: { background: '#fef3c7', border: '#d97706' } };
        }
        return {
            id: node.id,
            label: truncLabel,
            title: tooltip,
            shape: 'box',
            margin: { top: 8, bottom: 8, left: 14, right: 14 },
            borderWidth: 1.5,
            color: colorConfig,
            shapeProperties: { borderRadius: 8 },
            font: { face: 'Inter', size: 12, color: '#0f172a', bold: node.group === 'Documento' ? 'bold' : false },
        };
    }));

    visEdges = new vis.DataSet(edgesArray.map(edge => {
        const eStyle = EDGE_STYLES[edge.type] || {};
        return {
            id: edge.id,
            from: edge.from || edge.source,
            to: edge.to || edge.target,
            label: edge.label || '',
            arrows: { to: { enabled: true, scaleFactor: 0.8 } },
            color: { color: eStyle.color || '#cbd5e1', highlight: '#6366f1', hover: '#94a3b8' },
            font: { face: 'Inter', size: 9, color: '#64748b', align: 'middle' },
            width: eStyle.width || 1.2,
            dashes: eStyle.dashes !== undefined ? eStyle.dashes : false,
            smooth: { type: 'cubicBezier', roundness: 0.4 },
        };
    }));

    const options = {
        interaction: {
            hover: true,
            tooltipDelay: 200,
            navigationButtons: false,
            zoomView: true,
            dragNodes: true
        },
        physics: {
            solver: 'forceAtlas2Based',
            forceAtlas2Based: {
                gravitationalConstant: -60,
                centralGravity: 0.01,
                springLength: 120,
                springConstant: 0.08,
                damping: 0.5,
                avoidOverlap: 1
            },
            stabilization: { iterations: 200, fit: true }
        }
    };

    if (visNetwork) {
        visNetwork.destroy();
    }
    visNetwork = new vis.Network(container, { nodes: visNodes, edges: visEdges }, options);

    // Disable physics once layout is stable — graph becomes static
    visNetwork.once('stabilizationIterationsDone', () => {
        visNetwork.setOptions({ physics: { enabled: false } });
    });

    visNetwork.on('click', (params) => {
        if (params.nodes.length > 0) {
            const nodeId = params.nodes[0];
            const node = visNodes.get(nodeId);
            if (node && node.label) {
                const queryInput = document.getElementById('query-input');
                if (queryInput && queryInput.value.trim() === '' && node.label !== currentDocName) {
                    queryInput.value = `Háblame de ${node.label} en el documento.`;
                }
            }
        }
    });
}

function zoomGraph(factor) {
    if (!visNetwork) return;
    visNetwork.moveTo({ scale: visNetwork.getScale() * factor });
}

function resetZoomGraph() {
    if (!visNetwork) return;
    visNetwork.moveTo({ scale: 1.0, position: { x: 0, y: 0 } });
}

function fitGraph() {
    if (!visNetwork) return;
    visNetwork.fit({ animation: false });
}

function searchNodeInGraph() {
    const term = document.getElementById('node-search').value.toLowerCase();
    if (!term || !visNodes) {
        if (visNetwork) visNetwork.fit({ animation: false });
        return;
    }

    const matchedNode = allGraphNodes.find(n => n.label.toLowerCase().includes(term));
    if (matchedNode && visNetwork) {
        visNetwork.focus(matchedNode.id, {
            scale: 1.5,
            animation: { duration: 400, easingFunction: 'easeInOutQuad' }
        });
        visNetwork.selectNodes([matchedNode.id]);
    }
}

function toggleFullscreen() {
    const container = document.querySelector('.graph-canvas-container');
    if (!document.fullscreenElement) {
        container.requestFullscreen().catch(() => showToast('Error al activar pantalla completa', 'error'));
    } else {
        document.exitFullscreen();
    }
}

function toggleGridView() {
    const canvas = document.getElementById('graph-network-view');
    canvas.classList.toggle('grid-view-active');
    if (canvas.classList.contains('grid-view-active')) {
        canvas.style.backgroundImage = 'radial-gradient(#e2e8f0 1.2px, transparent 1.2px)';
        canvas.style.backgroundSize = '24px 24px';
    } else {
        canvas.style.backgroundImage = 'none';
    }
}

// ── NODOS TAB ────────────────────────────────────────────────
function loadNodesTab() {
    const container = document.getElementById('nodes-table-container');
    if (!container) return;

    if (!currentDocId || allGraphNodes.length === 0) {
        if (!currentDocId) {
            container.innerHTML = `<div class="loader-placeholder" style="padding:3rem 0;text-align:center">
                Selecciona un documento desde la pestaña <strong>Extracción</strong> para explorar sus nodos.
            </div>`;
        } else {
            container.innerHTML = `<div class="loader-placeholder" style="padding:3rem 0;text-align:center">
                El documento activo no tiene nodos cargados. Espera a que termine el procesamiento.
            </div>`;
        }
        return;
    }

    renderNodesStats();
    renderNodesTable(allGraphNodes, allGraphEdges);
}

function renderNodesStats() {
    const row = document.getElementById('nodos-stats-row');
    if (!row) return;

    const counts = { Todos: allGraphNodes.length, Documento: 0, Concepto: 0, Clausula: 0, Entidad: 0 };
    allGraphNodes.forEach(n => { if (counts[n.group] !== undefined) counts[n.group]++; });

    const items = [
        { label: 'Total nodos', val: counts.Todos, color: 'var(--primary)', bg: 'var(--primary-bg)' },
        { label: 'Conceptos', val: counts.Concepto, color: 'var(--green)', bg: 'var(--green-bg)' },
        { label: 'Cláusulas', val: counts.Clausula, color: 'var(--pink)', bg: 'var(--pink-bg)' },
        { label: 'Entidades', val: counts.Entidad, color: 'var(--blue)', bg: 'var(--blue-bg)' },
        { label: 'Relaciones', val: allGraphEdges.length, color: 'var(--amber)', bg: 'var(--amber-bg)' }
    ];

    row.innerHTML = items.map(it => `
        <div class="nodo-stat-card" style="background:${it.bg}">
            <span class="nodo-stat-val" style="color:${it.color}">${it.val}</span>
            <span class="nodo-stat-label">${it.label}</span>
        </div>
    `).join('');
}

function filterNodesTable() {
    const typeFilter = document.getElementById('nodos-type-filter').value;
    const search = document.getElementById('nodos-search').value.toLowerCase();

    let nodes = allGraphNodes.filter(n => {
        const matchType = typeFilter === 'Todos' || n.group === typeFilter;
        const matchSearch = !search || n.label.toLowerCase().includes(search) || (n.details || '').toLowerCase().includes(search);
        return matchType && matchSearch;
    });

    renderNodesTable(nodes, allGraphEdges);
}

function renderNodesTable(nodes, edges) {
    const container = document.getElementById('nodes-table-container');
    if (!container) return;

    if (nodes.length === 0) {
        container.innerHTML = `<div class="loader-placeholder" style="padding:3rem 0;text-align:center">No se encontraron nodos con los filtros aplicados.</div>`;
        return;
    }

    const groupColors = {
        Documento: { color: 'var(--primary)', bg: 'var(--primary-bg)', border: 'var(--primary-border)' },
        Concepto: { color: 'var(--green)', bg: 'var(--green-bg)', border: 'var(--green-border)' },
        Clausula: { color: 'var(--pink)', bg: 'var(--pink-bg)', border: 'var(--pink-border)' },
        Entidad: { color: 'var(--blue)', bg: 'var(--blue-bg)', border: 'var(--blue-border)' }
    };

    const edgeMap = {};
    edges.forEach(e => {
        edgeMap[e.from] = (edgeMap[e.from] || 0) + 1;
        edgeMap[e.to] = (edgeMap[e.to] || 0) + 1;
    });

    let html = `
        <table class="nodes-table">
            <thead>
                <tr>
                    <th style="width:110px">Tipo</th>
                    <th>Etiqueta</th>
                    <th style="width:60px;text-align:center">Rel.</th>
                    <th>Detalle</th>
                </tr>
            </thead>
            <tbody>
    `;

    nodes.forEach(node => {
        const style = groupColors[node.group] || groupColors.Concepto;
        const relCount = edgeMap[node.id] || 0;
        const detail = (node.details || '').slice(0, 120) + ((node.details || '').length > 120 ? '…' : '');

        html += `
            <tr class="nodes-table-row" onclick="highlightNodeInGraph('${node.id}')">
                <td>
                    <span class="node-type-badge" style="color:${style.color};background:${style.bg};border:1px solid ${style.border}">
                        ${node.group}
                    </span>
                </td>
                <td class="node-label-cell">${escapeHtml(node.label)}</td>
                <td style="text-align:center">
                    <span class="rel-count-badge">${relCount}</span>
                </td>
                <td class="node-detail-cell">${escapeHtml(detail)}</td>
            </tr>
        `;
    });

    html += `</tbody></table>`;
    container.innerHTML = html;
}

function highlightNodeInGraph(nodeId) {
    // Switch to extraccion tab and focus the node
    switchTab('extraccion');
    if (visNetwork && visNodes) {
        setTimeout(() => {
            visNetwork.focus(nodeId, { scale: 1.6, animation: { duration: 400, easingFunction: 'easeInOutQuad' } });
            visNetwork.selectNodes([nodeId]);
        }, 100);
    }
}

function exportNodesCSV() {
    if (!allGraphNodes.length) {
        showToast('No hay nodos para exportar', 'info');
        return;
    }

    const headers = ['tipo', 'etiqueta', 'detalle'];
    const rows = allGraphNodes.map(n => [
        `"${n.group}"`,
        `"${(n.label || '').replace(/"/g, '""')}"`,
        `"${(n.details || '').replace(/"/g, '""')}"`
    ]);

    const csv = [headers.join(','), ...rows.map(r => r.join(','))].join('\n');
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `nodos_${currentDocName || 'documento'}.csv`;
    a.click();
    URL.revokeObjectURL(url);
    showToast('CSV exportado', 'success');
}

// ── AI ASSISTANT ─────────────────────────────────────────────
function switchAiTab(tab) {
    const btnNatural = document.getElementById('tab-natural');
    const btnCypher = document.getElementById('tab-cypher');
    const textarea = document.getElementById('query-input');

    if (tab === 'natural') {
        btnNatural.classList.add('active');
        btnCypher.classList.remove('active');
        textarea.placeholder = 'Escribe tu pregunta sobre los documentos...';
    } else {
        btnNatural.classList.remove('active');
        btnCypher.classList.add('active');
        textarea.placeholder = 'Escribe tu consulta Cypher (ej. MATCH (n:Module) RETURN n LIMIT 5)...';
    }
}

function switchAiTabFull(tab) {
    const btnNatural = document.getElementById('tab-natural-full');
    const btnCypher = document.getElementById('tab-cypher-full');
    const textarea = document.getElementById('query-input-full');

    if (tab === 'natural') {
        btnNatural.classList.add('active');
        btnCypher.classList.remove('active');
        textarea.placeholder = 'Escribe tu pregunta sobre el documento activo...';
    } else {
        btnNatural.classList.remove('active');
        btnCypher.classList.add('active');
        textarea.placeholder = 'Escribe tu consulta Cypher...';
    }
}

async function sendAiQuery() {
    const input = document.getElementById('query-input');
    const query = input.value.trim();
    if (!query) return;

    const isCypher = document.getElementById('tab-cypher').classList.contains('active');

    document.getElementById('ai-empty-state').style.display = 'none';
    document.getElementById('ai-skeleton').style.display = 'block';
    document.getElementById('ai-output').style.display = 'none';

    try {
        const endpoint = isCypher ? '/api/run-cypher' : '/api/query';
        const res = await fetch(`${API_BASE}${endpoint}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ query, doc_id: currentDocId })
        });

        if (!res.ok) throw new Error(await res.text());

        const data = await res.json();

        document.getElementById('ai-skeleton').style.display = 'none';
        document.getElementById('ai-output').style.display = 'block';

        document.getElementById('ai-answer-text').innerHTML = formatMarkdown(data.answer);
        executedCypherQuery = data.cypher_query || '';

        const pathBlock = document.getElementById('answer-path-block');
        const pathFlow = document.getElementById('ai-answer-path-flow');
        if (!isCypher && data.answer_path && data.answer_path.length > 0) {
            pathBlock.style.display = 'block';
            pathFlow.innerHTML = renderAnswerPath(data.answer_path);
        } else {
            pathBlock.style.display = 'none';
        }

        const nodesBlock = document.getElementById('visited-nodes-block');
        const nodesList = document.getElementById('ai-visited-nodes-list');
        document.getElementById('visited-nodes-title').innerText = `Nodos visitados (${(data.visited_nodes || []).length})`;
        if (!isCypher && data.visited_nodes && data.visited_nodes.length > 0) {
            nodesBlock.style.display = 'block';
            nodesList.innerHTML = data.visited_nodes.map((node, idx) => `
                <div class="visited-node-item">
                    <div class="visited-num">${idx + 1}</div>
                    <span class="visited-name">${node.name}</span>
                    <span class="visited-type">(${node.type})</span>
                </div>
            `).join('');
        } else {
            nodesBlock.style.display = 'none';
        }

        document.getElementById('ai-exec-time').innerText = `Tiempo de ejecución: ${data.execution_time}`;
        input.value = '';

        // Save to history
        if (!isCypher) {
            saveToHistorial({
                query,
                answer: data.answer,
                docId: currentDocId,
                docName: currentDocName,
                path: data.answer_path || [],
                time: data.execution_time,
                timestamp: new Date().toISOString()
            });
        }
    } catch (e) {
        document.getElementById('ai-skeleton').style.display = 'none';
        document.getElementById('ai-empty-state').style.display = 'flex';
        showToast(`Error al consultar IA: ${e.message}`, 'error');
    }
}

async function sendAiQueryFull() {
    const input = document.getElementById('query-input-full');
    const query = input.value.trim();
    if (!query) return;

    const isCypher = document.getElementById('tab-cypher-full').classList.contains('active');

    document.getElementById('full-ai-empty').style.display = 'none';
    document.getElementById('full-ai-skeleton').style.display = 'block';
    document.getElementById('full-ai-output').style.display = 'none';

    try {
        const endpoint = isCypher ? '/api/run-cypher' : '/api/query';
        const res = await fetch(`${API_BASE}${endpoint}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ query, doc_id: currentDocId })
        });

        if (!res.ok) throw new Error(await res.text());

        const data = await res.json();

        document.getElementById('full-ai-skeleton').style.display = 'none';
        document.getElementById('full-ai-output').style.display = 'flex';
        document.getElementById('full-ai-output').style.flexDirection = 'column';

        document.getElementById('full-ai-answer-text').innerHTML = formatMarkdown(data.answer);
        executedCypherQuery = data.cypher_query || '';

        const pathBlock = document.getElementById('full-answer-path-block');
        const pathFlow = document.getElementById('full-ai-answer-path-flow');
        if (!isCypher && data.answer_path && data.answer_path.length > 0) {
            pathBlock.style.display = 'block';
            pathFlow.innerHTML = renderAnswerPath(data.answer_path);
        } else {
            pathBlock.style.display = 'none';
        }

        document.getElementById('full-ai-exec-time').innerText = `Tiempo de ejecución: ${data.execution_time}`;
        input.value = '';

        if (!isCypher) {
            saveToHistorial({
                query,
                answer: data.answer,
                docId: currentDocId,
                docName: currentDocName,
                path: data.answer_path || [],
                time: data.execution_time,
                timestamp: new Date().toISOString()
            });
            loadHistorySidebar();
        }
    } catch (e) {
        document.getElementById('full-ai-skeleton').style.display = 'none';
        document.getElementById('full-ai-empty').style.display = 'flex';
        showToast(`Error al consultar IA: ${e.message}`, 'error');
    }
}

function renderAnswerPath(path) {
    return path.map((step, idx) => {
        let icon = 'article';
        if (step.type === 'Concepto') icon = 'grain';
        else if (step.type === 'Entidad') icon = 'person';
        else if (step.type === 'Clausula') icon = 'gavel';
        else if (step.type === 'Relacion') icon = 'share';

        const arrow = idx < path.length - 1
            ? `<span class="material-icons-round path-arrow">keyboard_arrow_right</span>`
            : '';

        return `
            <div class="path-step ${step.type.toLowerCase()}">
                <span class="material-icons-round">${icon}</span>
                <span>${step.name}</span>
            </div>
            ${arrow}
        `;
    }).join('');
}

function formatMarkdown(text) {
    if (!text) return '';
    let formatted = text.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
    formatted = formatted.replace(/`(.*?)`/g, '<code class="inline-code">$1</code>');
    formatted = formatted.replace(/\n/g, '<br>');
    return formatted;
}

// ── HISTORIAL ────────────────────────────────────────────────
const HISTORIAL_KEY = 'docgraph_historial';

function saveToHistorial(entry) {
    try {
        const historial = getHistorial();
        historial.unshift({ ...entry, id: Date.now() });
        // Keep last 100 entries
        localStorage.setItem(HISTORIAL_KEY, JSON.stringify(historial.slice(0, 100)));
    } catch (e) {
        console.warn('Error saving to historial:', e);
    }
}

function getHistorial() {
    try {
        return JSON.parse(localStorage.getItem(HISTORIAL_KEY) || '[]');
    } catch {
        return [];
    }
}

function clearHistorial() {
    if (!confirm('¿Deseas limpiar todo el historial de consultas?')) return;
    localStorage.removeItem(HISTORIAL_KEY);
    loadHistorial();
    loadHistorySidebar();
    showToast('Historial eliminado', 'success');
}

function loadHistorial() {
    const container = document.getElementById('historial-list-container');
    if (!container) return;

    const search = (document.getElementById('historial-search')?.value || '').toLowerCase();
    let entries = getHistorial();

    if (search) {
        entries = entries.filter(e =>
            (e.query || '').toLowerCase().includes(search) ||
            (e.docName || '').toLowerCase().includes(search) ||
            (e.answer || '').toLowerCase().includes(search)
        );
    }

    if (entries.length === 0) {
        container.innerHTML = `
            <div class="loader-placeholder" style="padding:4rem 0;text-align:center">
                <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1" style="color:var(--text-light);margin-bottom:12px"><path d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>
                <p style="color:var(--text-light);font-size:13px">${search ? 'Sin resultados para esa búsqueda.' : 'No hay consultas en el historial todavía.'}</p>
            </div>
        `;
        return;
    }

    container.innerHTML = entries.map(entry => `
        <div class="historial-card" id="hcard-${entry.id}">
            <div class="historial-card-header">
                <div class="historial-meta">
                    <span class="historial-doc">
                        <span class="material-icons-round" style="font-size:13px;vertical-align:middle">picture_as_pdf</span>
                        ${escapeHtml(entry.docName || 'Documento desconocido')}
                    </span>
                    <span class="historial-time">${formatRelativeTime(entry.timestamp)}</span>
                </div>
                <button class="btn-icon-sm" onclick="deleteHistorialEntry(${entry.id})" title="Eliminar">
                    <span class="material-icons-round" style="font-size:14px">close</span>
                </button>
            </div>
            <div class="historial-query">
                <span class="material-icons-round" style="font-size:14px;color:var(--primary);flex-shrink:0">search</span>
                <strong>${escapeHtml(entry.query)}</strong>
            </div>
            <div class="historial-answer">${formatMarkdown(entry.answer)}</div>
            ${entry.path && entry.path.length > 0 ? `
            <div class="historial-path">
                ${entry.path.slice(0, 3).map(s => `<span class="historial-path-step">${escapeHtml(s.name)}</span>`).join('<span style="color:var(--text-light);font-size:11px">›</span>')}
                ${entry.path.length > 3 ? `<span style="color:var(--text-light);font-size:11px">+${entry.path.length - 3} más</span>` : ''}
            </div>` : ''}
            <div class="historial-footer">
                <span class="historial-exec-time">${entry.time || ''}</span>
                <button class="btn-text-sm" onclick="reuseQuery(${JSON.stringify(entry.query).replace(/'/g, "\\'")})">Reutilizar consulta</button>
            </div>
        </div>
    `).join('');
}

function filterHistorial() {
    loadHistorial();
}

function deleteHistorialEntry(id) {
    const entries = getHistorial().filter(e => e.id !== id);
    localStorage.setItem(HISTORIAL_KEY, JSON.stringify(entries));
    loadHistorial();
    loadHistorySidebar();
}

function reuseQuery(query) {
    switchTab('consultas');
    const input = document.getElementById('query-input-full');
    if (input) input.value = query;
    showToast('Consulta cargada', 'info');
}

function loadHistorySidebar() {
    const container = document.getElementById('history-sidebar-list');
    if (!container) return;

    const entries = getHistorial().slice(0, 10);

    if (entries.length === 0) {
        container.innerHTML = `<div style="padding:1.5rem 1rem;text-align:center;font-size:12px;color:var(--text-light)">Sin consultas recientes.</div>`;
        return;
    }

    container.innerHTML = entries.map(entry => `
        <div class="history-sidebar-item" onclick="reuseQuery(${JSON.stringify(entry.query).replace(/'/g, "\\'")})">
            <div class="hsi-query">${escapeHtml(entry.query)}</div>
            <div class="hsi-meta">
                <span>${escapeHtml((entry.docName || '').slice(0, 20))}</span>
                <span>${formatRelativeTime(entry.timestamp)}</span>
            </div>
        </div>
    `).join('');
}

function formatRelativeTime(iso) {
    if (!iso) return '';
    try {
        const diff = Date.now() - new Date(iso).getTime();
        const mins = Math.floor(diff / 60000);
        if (mins < 1) return 'ahora';
        if (mins < 60) return `hace ${mins} min`;
        const hrs = Math.floor(mins / 60);
        if (hrs < 24) return `hace ${hrs} h`;
        const days = Math.floor(hrs / 24);
        return `hace ${days} día${days > 1 ? 's' : ''}`;
    } catch {
        return '';
    }
}

// ── AJUSTES TAB ──────────────────────────────────────────────
async function loadAjustes() {
    try {
        const [statusRes, configRes] = await Promise.all([
            fetch(`${API_BASE}/api/status`),
            fetch(`${API_BASE}/api/proc-config`)
        ]);
        const data   = await statusRes.json();
        const config = await configRes.json();

        updateStatusCard('anthropic', data.anthropic_api_key, 'API configurada', 'Sin API key');
        updateStatusCard('neo4j', data.neo4j_connected, 'Conectado', 'Desconectado');
        updateStatusCard('mongodb', data.mongodb_connected, 'Conectado', 'Desconectado');

        // Populate processing config fields
        const maxPagesEl = document.getElementById('aj-max-pages');
        if (maxPagesEl) maxPagesEl.value = config.max_pages || '';

        const skipLlmEl = document.getElementById('aj-skip-llm');
        if (skipLlmEl) skipLlmEl.checked = !!config.skip_llm;

        const skipImgEl = document.getElementById('aj-skip-images');
        if (skipImgEl) skipImgEl.checked = !!config.skip_images;

        const useMongoEl = document.getElementById('aj-use-mongodb');
        if (useMongoEl) useMongoEl.checked = !!config.use_mongodb;
    } catch (e) {
        console.error('Error loading ajustes:', e);
    }
}

async function saveProcConfig() {
    const maxPagesRaw = document.getElementById('aj-max-pages')?.value;
    const body = {
        max_pages:   maxPagesRaw ? parseInt(maxPagesRaw, 10) : null,
        skip_llm:    document.getElementById('aj-skip-llm')?.checked || false,
        skip_images: document.getElementById('aj-skip-images')?.checked || false,
        use_mongodb: document.getElementById('aj-use-mongodb')?.checked || false,
    };

    try {
        const res = await fetch(`${API_BASE}/api/proc-config`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        if (res.ok) {
            const d = await res.json();
            const maxP = d.config.max_pages ? `${d.config.max_pages} pág` : 'todas';
            const mode = d.config.skip_llm ? 'ultrarrápido' : 'con IA';
            showToast(`Config aplicada: ${maxP}, modo ${mode}`, 'success');
        } else {
            showToast('Error guardando configuración', 'error');
        }
    } catch (e) {
        showToast('Error de red', 'error');
    }
}

function updateStatusCard(key, isOk, okText, failText) {
    const badge = document.getElementById(`sc-${key}-badge`);
    const val = document.getElementById(`sc-${key}`);
    if (!badge || !val) return;

    if (isOk) {
        badge.className = 'status-badge green-badge';
        badge.innerText = okText;
        val.style.color = 'var(--green)';
        val.innerText = okText;
    } else {
        badge.className = 'status-badge red-badge';
        badge.innerText = failText;
        val.style.color = 'var(--red)';
        val.innerText = failText;
    }
}

async function saveAjustes() {
    const mongoUri = document.getElementById('aj-mongodb-uri').value.trim();
    const neo4jUri = document.getElementById('aj-neo4j-uri').value.trim();
    const neo4jUser = document.getElementById('aj-neo4j-user').value.trim();
    const neo4jPassword = document.getElementById('aj-neo4j-password').value;

    const body = {};
    if (mongoUri !== '') body.mongodb_uri = mongoUri;
    if (neo4jUri !== '') body.neo4j_uri = neo4jUri;
    if (neo4jUser !== '') body.neo4j_user = neo4jUser;
    if (neo4jPassword !== '') body.neo4j_password = neo4jPassword;

    if (Object.keys(body).length === 0) {
        showToast('No hay cambios para guardar', 'info');
        return;
    }

    try {
        const res = await fetch(`${API_BASE}/api/settings`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        if (res.ok) {
            showToast('Configuración guardada. Recarga para aplicar cambios.', 'success');
            loadAjustes();
        } else {
            showToast('Error guardando configuración', 'error');
        }
    } catch (e) {
        showToast('Error de red al guardar', 'error');
    }
}

async function reprocessAll() {
    if (!confirm('¿Deseas reprocesar todos los documentos? Se eliminará el resultado actual.')) return;
    try {
        const res = await fetch(`${API_BASE}/api/reprocess`, { method: 'POST' });
        if (res.ok) {
            showToast('Reprocesamiento iniciado', 'success');
            fetchDocuments();
        } else {
            showToast('Error al iniciar reprocesamiento', 'error');
        }
    } catch (e) {
        showToast('Error de red', 'error');
    }
}

async function clearGraphConfirm() {
    if (!confirm('¿Seguro que deseas eliminar TODOS los nodos del grafo Neo4j? Esta acción no se puede deshacer.')) return;
    try {
        const res = await fetch(`${API_BASE}/api/clear-graph`, { method: 'POST' });
        if (res.ok) {
            showToast('Grafo Neo4j eliminado', 'success');
        } else {
            const err = await res.json();
            showToast(`Error: ${err.detail}`, 'error');
        }
    } catch (e) {
        showToast('Error de red', 'error');
    }
}

// ── CYPHER DIALOG ─────────────────────────────────────────────
function openCypherModal() {
    const modal = document.getElementById('cypher-modal');
    const codeBlock = document.getElementById('cypher-code-block');
    codeBlock.innerText = executedCypherQuery || '// No se ha ejecutado ninguna consulta Cypher todavía';
    modal.classList.add('show');
}

function closeCypherModal() {
    document.getElementById('cypher-modal').classList.remove('show');
}

function copyCypherCode() {
    const code = document.getElementById('cypher-code-block').innerText;
    navigator.clipboard.writeText(code).then(() => {
        showToast('Consulta Cypher copiada al portapapeles', 'success');
    }).catch(() => {});
}

// ── TOAST NOTIFICATIONS ──────────────────────────────────────
function showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    if (!container) return;

    const toast = document.createElement('div');
    toast.className = `toast ${type}`;

    let icon = 'info';
    if (type === 'success') icon = 'check_circle';
    if (type === 'error') icon = 'error_outline';

    toast.innerHTML = `<span class="material-icons-round">${icon}</span><span>${message}</span>`;
    container.appendChild(toast);

    setTimeout(() => {
        toast.style.animation = 'toast-slide-in 0.3s reverse forwards';
        toast.addEventListener('animationend', () => toast.remove());
    }, 4000);
}

// ── UTILS ────────────────────────────────────────────────────
function escapeHtml(str) {
    if (!str) return '';
    return str
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}
