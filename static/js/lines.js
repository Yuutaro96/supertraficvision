/* lines.js - configuración interactiva de líneas virtuales sobre canvas */

const canvas = document.getElementById("lineCanvas");
const ctx = canvas.getContext("2d");

let currentCam = null;
let frameImg = null;      // Image() cargada
let imgW = 0, imgH = 0;   // dimensiones reales del frame
let pointA = null, pointB = null; // en coordenadas de imagen
let existingLines = [];
let editingLineId = null; // id de la línea en edición, o null si es nueva

let mode = "line";        // "line" | "roi"
let existingRoi = [];     // puntos guardados en el servidor
let roiPoints = [];       // puntos en edición (antes de guardar)

// Arrastre de los extremos A/B de la línea en edición (para reposicionarla
// sin tener que volver a trazarla desde cero).
const POINT_HIT_RADIUS = 9;
let draggingPoint = null; // "A" | "B" | null
let dragMoved = false;
let suppressNextClick = false;

function scaleFactors() {
  return { sx: canvas.width / imgW, sy: canvas.height / imgH };
}

function canvasToImage(cx, cy) {
  const { sx, sy } = scaleFactors();
  return { x: Math.round(cx / sx), y: Math.round(cy / sy) };
}

function imageToCanvas(ix, iy) {
  const { sx, sy } = scaleFactors();
  return { x: ix * sx, y: iy * sy };
}

function eventToCanvas(e) {
  const rect = canvas.getBoundingClientRect();
  return {
    cx: (e.clientX - rect.left) * (canvas.width / rect.width),
    cy: (e.clientY - rect.top) * (canvas.height / rect.height),
  };
}

// Distancia (offset) y largo de las flechas de sentido, en px de canvas.
const ARROW_OFFSET = 24;
const ARROW_LEN = 20;
const ARROW_HIT_RADIUS = 14;

// Dadas las coordenadas de imagen de una línea, calcula los dos puntos donde
// se dibujan las flechas de sentido (una a cada lado, perpendicular a la
// línea) y cuál de los dos corresponde a "IN" y cuál a "OUT" según la MISMA
// fórmula de producto cruzado que usa sv.LineZone (counter.py) para decidir
// el sentido de cruce. Todo se calcula en coordenadas de canvas: como
// imageToCanvas es un escalado uniforme y positivo (sx === sy siempre, ver
// scaleFactors), el signo del producto cruzado no cambia respecto a hacerlo
// en coordenadas de imagen.
function sideArrows(pA, pB) {
  const a = imageToCanvas(pA.x, pA.y), b = imageToCanvas(pB.x, pB.y);
  const dx = b.x - a.x, dy = b.y - a.y;
  const len = Math.hypot(dx, dy) || 1;
  const nx = -dy / len, ny = dx / len; // perpendicular unitario (un lado)
  const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
  return [
    { nx, ny },
    { nx: -nx, ny: -ny },
  ].map(({ nx, ny }) => {
    const base = { x: mid.x + nx * ARROW_OFFSET, y: mid.y + ny * ARROW_OFFSET };
    const tip = { x: mid.x + nx * (ARROW_OFFSET + ARROW_LEN), y: mid.y + ny * (ARROW_OFFSET + ARROW_LEN) };
    // Misma fórmula que counter.py/sv.LineZone: cross < 0 => lado "IN".
    const cross = dx * (tip.y - a.y) - dy * (tip.x - a.x);
    return { side: cross < 0 ? "IN" : "OUT", base, tip };
  });
}

function drawArrowHead(base, tip, color) {
  const angle = Math.atan2(tip.y - base.y, tip.x - base.x);
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = 2.5;
  ctx.beginPath(); ctx.moveTo(base.x, base.y); ctx.lineTo(tip.x, tip.y); ctx.stroke();
  const headLen = 8;
  ctx.beginPath();
  ctx.moveTo(tip.x, tip.y);
  ctx.lineTo(tip.x - headLen * Math.cos(angle - Math.PI / 6), tip.y - headLen * Math.sin(angle - Math.PI / 6));
  ctx.lineTo(tip.x - headLen * Math.cos(angle + Math.PI / 6), tip.y - headLen * Math.sin(angle + Math.PI / 6));
  ctx.closePath();
  ctx.fill();
}

// Flechas interactivas de la línea en edición: clickeables para asignar
// count_side directamente sobre el video, sin adivinar IN/OUT.
function drawInteractiveArrows(pA, pB) {
  const current = document.getElementById("lineCountSide").value;
  sideArrows(pA, pB).forEach(({ side, base, tip }) => {
    const selected = current === side;
    const color = selected ? "#3fb950" : "#e3b341";
    drawArrowHead(base, tip, color);
    ctx.font = selected ? "bold 12px sans-serif" : "12px sans-serif";
    ctx.fillStyle = color;
    ctx.fillText(side, tip.x - 8, tip.y + (tip.y > base.y ? 16 : -6));
  });
}

// Flecha estática (no clickeable) mostrando el sentido ya configurado en
// una línea guardada, para identificar de un vistazo qué lado cuenta cada una.
function drawSavedArrow(l) {
  if (!l.count_side || l.count_side === "AMBOS") return;
  const arrow = sideArrows({ x: l.x1, y: l.y1 }, { x: l.x2, y: l.y2 }).find((a) => a.side === l.count_side);
  if (arrow) drawArrowHead(arrow.base, arrow.tip, "#2f81f7");
}

function redraw() {
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (frameImg) {
    ctx.drawImage(frameImg, 0, 0, canvas.width, canvas.height);
  } else {
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = "#8b949e";
    ctx.font = "16px sans-serif";
    ctx.fillText("Carga el frame de una cámara para empezar", 210, 225);
  }

  // Dibujar líneas existentes (azul)
  ctx.lineWidth = 3;
  existingLines.forEach((l) => {
    const a = imageToCanvas(l.x1, l.y1), b = imageToCanvas(l.x2, l.y2);
    ctx.strokeStyle = "#2f81f7";
    ctx.lineWidth = 3;
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
    ctx.fillStyle = "#2f81f7";
    ctx.font = "13px sans-serif";
    ctx.fillText(`${l.name} (${l.movement})`, a.x + 4, a.y - 6);
    drawSavedArrow(l);
  });

  // ROI guardado (naranja, semitransparente)
  if (existingRoi.length >= 3) {
    ctx.beginPath();
    existingRoi.forEach((p, i) => {
      const c = imageToCanvas(p[0], p[1]);
      if (i === 0) ctx.moveTo(c.x, c.y); else ctx.lineTo(c.x, c.y);
    });
    ctx.closePath();
    ctx.fillStyle = "rgba(240,136,0,0.15)";
    ctx.fill();
    ctx.strokeStyle = "#f08800";
    ctx.lineWidth = 2;
    ctx.stroke();
  }

  // ROI en edición (amarillo)
  if (roiPoints.length > 0) {
    ctx.strokeStyle = "#e3b341";
    ctx.fillStyle = "#e3b341";
    ctx.lineWidth = 2;
    ctx.beginPath();
    roiPoints.forEach((p, i) => {
      const c = imageToCanvas(p[0], p[1]);
      if (i === 0) ctx.moveTo(c.x, c.y); else ctx.lineTo(c.x, c.y);
    });
    if (roiPoints.length >= 3) {
      const first = imageToCanvas(roiPoints[0][0], roiPoints[0][1]);
      ctx.setLineDash([5, 5]);
      ctx.lineTo(first.x, first.y);
    }
    ctx.stroke();
    ctx.setLineDash([]);
    roiPoints.forEach((p) => {
      const c = imageToCanvas(p[0], p[1]);
      ctx.beginPath(); ctx.arc(c.x, c.y, 4, 0, Math.PI * 2); ctx.fill();
    });
  }

  // Línea en edición (verde)
  if (mode === "line" && pointA) {
    const a = imageToCanvas(pointA.x, pointA.y);
    ctx.fillStyle = "#3fb950";
    ctx.beginPath(); ctx.arc(a.x, a.y, 5, 0, Math.PI * 2); ctx.fill();
  }
  if (pointA && pointB) {
    const a = imageToCanvas(pointA.x, pointA.y), b = imageToCanvas(pointB.x, pointB.y);
    ctx.strokeStyle = "#3fb950";
    ctx.lineWidth = 3;
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
    ctx.fillStyle = "#3fb950";
    ctx.beginPath(); ctx.arc(b.x, b.y, 5, 0, Math.PI * 2); ctx.fill();
    drawInteractiveArrows(pointA, pointB);
  }
}

canvas.addEventListener("mousedown", (e) => {
  if (mode !== "line" || !pointA || !pointB) return;
  const { cx, cy } = eventToCanvas(e);
  const a = imageToCanvas(pointA.x, pointA.y), b = imageToCanvas(pointB.x, pointB.y);
  if (Math.hypot(cx - a.x, cy - a.y) <= POINT_HIT_RADIUS) draggingPoint = "A";
  else if (Math.hypot(cx - b.x, cy - b.y) <= POINT_HIT_RADIUS) draggingPoint = "B";
  else return;
  dragMoved = false;
  e.preventDefault();
});

canvas.addEventListener("mousemove", (e) => {
  const { cx, cy } = eventToCanvas(e);
  if (draggingPoint) {
    dragMoved = true;
    const p = canvasToImage(cx, cy);
    if (draggingPoint === "A") pointA = p; else pointB = p;
    updateCoords();
    redraw();
    return;
  }
  if (mode === "line" && pointA && pointB) {
    const a = imageToCanvas(pointA.x, pointA.y), b = imageToCanvas(pointB.x, pointB.y);
    const overPoint = Math.hypot(cx - a.x, cy - a.y) <= POINT_HIT_RADIUS
      || Math.hypot(cx - b.x, cy - b.y) <= POINT_HIT_RADIUS;
    canvas.style.cursor = overPoint ? "grab" : "crosshair";
  }
});

window.addEventListener("mouseup", () => {
  if (draggingPoint) {
    if (dragMoved) suppressNextClick = true; // evita que el click posterior cree un punto nuevo
    draggingPoint = null;
    canvas.style.cursor = "crosshair";
  }
});

canvas.addEventListener("click", (e) => {
  if (suppressNextClick) { suppressNextClick = false; return; }
  if (!frameImg) { toast("Primero carga el frame de una cámara", true); return; }
  const { cx, cy } = eventToCanvas(e);
  const p = canvasToImage(cx, cy);

  if (mode === "roi") {
    roiPoints.push([p.x, p.y]);
    document.getElementById("saveRoi").disabled = roiPoints.length < 3;
    redraw();
    return;
  }

  // Si hay una línea trazada, un clic cerca de una de sus flechas de sentido
  // asigna ese count_side (clic de nuevo sobre la ya elegida = volver a Ambos)
  // en vez de reiniciar el trazo de puntos.
  if (pointA && pointB) {
    const sel = document.getElementById("lineCountSide");
    const hit = sideArrows(pointA, pointB).find(
      (arrow) => Math.hypot(cx - arrow.tip.x, cy - arrow.tip.y) <= ARROW_HIT_RADIUS
    );
    if (hit) {
      sel.value = sel.value === hit.side ? "AMBOS" : hit.side;
      redraw();
      return;
    }
  }

  if (!pointA || (pointA && pointB)) {
    pointA = p; pointB = null;
  } else {
    pointB = p;
  }
  updateCoords();
  redraw();
});

function updateCoords() {
  const el = document.getElementById("coords");
  const saveBtn = document.getElementById("saveLine");
  if (pointA && pointB) {
    el.textContent = `A(${pointA.x}, ${pointA.y}) → B(${pointB.x}, ${pointB.y})`;
    saveBtn.disabled = false;
  } else if (pointA) {
    el.textContent = `A(${pointA.x}, ${pointA.y}) → marca el punto B`;
    saveBtn.disabled = true;
  } else {
    el.textContent = "Coordenadas: —";
    saveBtn.disabled = true;
  }
}

async function loadCamsSelect() {
  const cams = await API.get("/api/cameras");
  const sel = document.getElementById("camSelect");
  sel.innerHTML = cams.map((c) => `<option value="${c.id}">${escapeHtml(c.name)} (#${c.id})</option>`).join("");
  if (cams.length) {
    currentCam = parseInt(sel.value);
    loadCachedFrameFor(currentCam);
    await loadLines();
    await loadPairs();
  }
}

const COUNT_SIDE_LABELS = { AMBOS: "Ambos lados", IN: "Solo IN", OUT: "Solo OUT" };

async function loadMovements() {
  await loadMeta();
  const sel = document.getElementById("lineMovement");
  sel.innerHTML = META.movements.map((m) => `<option value="${m}">${m}</option>`).join("");
  const sideSel = document.getElementById("lineCountSide");
  sideSel.innerHTML = META.count_sides
    .map((s) => `<option value="${s}">${COUNT_SIDE_LABELS[s] || s}</option>`).join("");
  document.getElementById("pairMovement").innerHTML =
    META.movements.map((m) => `<option value="${m}">${m}</option>`).join("");
}

// El frame de referencia se guarda en localStorage (por cámara) para no
// perderlo cada vez que se entra a /lines o se cambia de cámara: no hace
// falta que la cámara esté conectada en ese momento para poder seguir
// editando sus líneas sobre la última imagen vista.
const FRAME_CACHE_PREFIX = "linesFrameCache_";

function cacheFrame(camId, img) {
  try {
    const c = document.createElement("canvas");
    c.width = img.naturalWidth; c.height = img.naturalHeight;
    c.getContext("2d").drawImage(img, 0, 0);
    localStorage.setItem(FRAME_CACHE_PREFIX + camId, c.toDataURL("image/jpeg", 0.75));
  } catch (e) { /* localStorage lleno o bloqueado: no es crítico, se sigue sin cache */ }
}

function getCachedFrame(camId) {
  try {
    return localStorage.getItem(FRAME_CACHE_PREFIX + camId);
  } catch (e) { return null; }
}

function applyFrameImage(img) {
  frameImg = img;
  imgW = img.naturalWidth;
  imgH = img.naturalHeight;
  // Ajustar el canvas a proporción de la imagen (ancho fijo 800)
  canvas.width = 800;
  canvas.height = Math.round(800 * imgH / imgW);
  redraw();
}

// Carga silenciosa desde cache (sin pedirle nada a la cámara). Se usa al
// entrar a la página o cambiar de cámara, para mostrar algo de inmediato.
function loadCachedFrameFor(camId) {
  const cached = getCachedFrame(camId);
  if (!cached) return;
  const img = new Image();
  img.onload = () => applyFrameImage(img);
  img.src = cached;
}

async function loadFrame() {
  if (!currentCam) return;
  const img = new Image();
  img.onload = () => {
    applyFrameImage(img);
    cacheFrame(currentCam, img);
    toast("Frame cargado");
  };
  img.onerror = () => toast("No se pudo obtener el frame (¿cámara conectada?)", true);
  img.src = `/api/frame/${currentCam}?t=${Date.now()}`;
}

async function loadActiveAforo() {
  const el = document.getElementById("activeAforo");
  const aforos = await API.get(`/api/aforos?camera_id=${currentCam}`);
  const active = aforos.find((a) => a.active);
  el.innerHTML = active
    ? `Aforo activo: <strong>${escapeHtml(active.name)}</strong> · <a href="/aforos">Cambiar en Aforos</a>`
    : `Esta cámara no tiene aforo activo. <a href="/aforos">Crea uno en Aforos</a> antes de dibujar líneas.`;
}

async function loadLines() {
  if (!currentCam) return;
  await loadActiveAforo();
  existingLines = await API.get(`/api/lines/${currentCam}`);
  renderLineTable();
  refreshPairLineSelects();
  redraw();
}

// ---------------------------------------------------------------------------
// Pares de líneas (giros confirmados por tracker_id: entrada + salida)
// ---------------------------------------------------------------------------
let linePairs = [];

function refreshPairLineSelects() {
  const options = existingLines
    .map((l) => `<option value="${l.id}">${escapeHtml(l.name)} (${escapeHtml(l.movement)})</option>`)
    .join("");
  const empty = `<option value="">— dibuja al menos 2 líneas primero —</option>`;
  document.getElementById("pairEntryLine").innerHTML = options || empty;
  document.getElementById("pairExitLine").innerHTML = options || empty;
  document.getElementById("savePair").disabled = existingLines.length < 2;
}

async function loadPairs() {
  if (!currentCam) return;
  linePairs = await API.get(`/api/line-pairs/${currentCam}`);
  renderPairTable();
}

function lineNameById(id) {
  const l = existingLines.find((x) => x.id === id);
  return l ? l.name : `#${id}`;
}

function renderPairTable() {
  const tbody = document.getElementById("pairTable");
  if (linePairs.length === 0) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">Sin giros confirmados definidos.</td></tr>`;
    return;
  }
  tbody.innerHTML = linePairs.map((p) =>
    `<tr>
      <td>${escapeHtml(p.name)}</td>
      <td>${escapeHtml(p.movement)}</td>
      <td class="muted">${escapeHtml(lineNameById(p.entry_line_id))} → ${escapeHtml(lineNameById(p.exit_line_id))}</td>
      <td class="muted">${p.max_seconds}s</td>
      <td class="right"><button class="btn sm red" onclick="delPair(${p.id})">Eliminar</button></td>
    </tr>`
  ).join("");
}

async function savePair() {
  if (!currentCam) return;
  const entry_line_id = parseInt(document.getElementById("pairEntryLine").value);
  const exit_line_id = parseInt(document.getElementById("pairExitLine").value);
  const name = document.getElementById("pairName").value.trim();
  const movement = document.getElementById("pairMovement").value;
  const max_seconds = parseInt(document.getElementById("pairMaxSeconds").value) || 15;
  if (!name) { toast("Ingresa un nombre para el giro", true); return; }
  if (!entry_line_id || !exit_line_id) { toast("Elige línea de entrada y de salida", true); return; }
  if (entry_line_id === exit_line_id) { toast("La entrada y la salida deben ser líneas distintas", true); return; }
  try {
    await API.post("/api/line-pairs", {
      camera_id: currentCam, name, movement, entry_line_id, exit_line_id, max_seconds,
    });
    toast("Giro confirmado creado");
    document.getElementById("pairName").value = "";
    await loadPairs();
  } catch (e) { toast(e.message, true); }
}

async function delPair(id) {
  if (!confirm("¿Eliminar este giro confirmado?")) return;
  try {
    await API.del(`/api/line-pairs/${id}`);
    toast("Giro eliminado");
    await loadPairs();
  } catch (e) { toast(e.message, true); }
}

async function loadRoi() {
  if (!currentCam) return;
  const r = await API.get(`/api/cameras/${currentCam}/roi`);
  existingRoi = r.points || [];
  roiPoints = [];
  document.getElementById("saveRoi").disabled = true;
  redraw();
}

async function saveRoi() {
  if (!currentCam || roiPoints.length < 3) return;
  try {
    await API.put(`/api/cameras/${currentCam}/roi`, { points: roiPoints });
    toast("ROI guardado");
    await loadRoi();
  } catch (e) { toast(e.message, true); }
}

async function clearRoi() {
  if (!currentCam) return;
  if (!confirm("¿Borrar la zona de interés de esta cámara? Volverá a detectar en todo el frame.")) return;
  try {
    await API.del(`/api/cameras/${currentCam}/roi`);
    toast("ROI eliminado");
    await loadRoi();
  } catch (e) { toast(e.message, true); }
}

function setMode(newMode) {
  mode = newMode;
  document.getElementById("modeGroup").querySelectorAll(".opt-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === mode);
  });
  document.getElementById("lineForm").classList.toggle("hidden", mode !== "line");
  document.getElementById("roiForm").classList.toggle("hidden", mode !== "roi");
  document.getElementById("hint").textContent = mode === "roi"
    ? "Haz clic para agregar cada punto del polígono ROI."
    : "Haz clic para marcar el punto A, luego el punto B.";
  pointA = pointB = null;
  roiPoints = [];
  updateCoords();
  redraw();
}

function renderLineTable() {
  const tbody = document.getElementById("lineTable");
  if (existingLines.length === 0) {
    tbody.innerHTML = `<tr><td colspan="4" class="muted">Sin líneas.</td></tr>`;
    return;
  }
  tbody.innerHTML = existingLines.map((l) =>
    `<tr>
      <td>${escapeHtml(l.name)}</td>
      <td>${escapeHtml(l.movement)}</td>
      <td class="muted">${COUNT_SIDE_LABELS[l.count_side] || l.count_side || "Ambos lados"}</td>
      <td class="muted">${l.x1},${l.y1} → ${l.x2},${l.y2}</td>
      <td class="right">
        <button class="btn sm" onclick="startEditLine(${l.id})">Editar</button>
        <button class="btn sm red" onclick="delLine(${l.id})">Eliminar</button>
      </td>
    </tr>`
  ).join("");
}

function startEditLine(id) {
  const line = existingLines.find((l) => l.id === id);
  if (!line) return;
  if (mode !== "line") setMode("line");
  editingLineId = id;
  pointA = { x: line.x1, y: line.y1 };
  pointB = { x: line.x2, y: line.y2 };
  document.getElementById("lineName").value = line.name;
  document.getElementById("lineMovement").value = line.movement;
  document.getElementById("lineCountSide").value = line.count_side || "AMBOS";
  document.getElementById("saveLine").textContent = "Guardar cambios";
  document.getElementById("resetDraw").textContent = "Cancelar edición";
  updateCoords();
  redraw();
}

function exitEditMode() {
  editingLineId = null;
  document.getElementById("saveLine").textContent = "Guardar línea";
  document.getElementById("resetDraw").textContent = "Reiniciar dibujo";
}

async function saveLine() {
  if (!currentCam || !pointA || !pointB) return;
  const name = document.getElementById("lineName").value.trim();
  const movement = document.getElementById("lineMovement").value;
  const count_side = document.getElementById("lineCountSide").value;
  if (!name) { toast("Ingresa un nombre para la línea", true); return; }
  try {
    if (editingLineId) {
      await API.put(`/api/lines/${editingLineId}`, {
        name, x1: pointA.x, y1: pointA.y, x2: pointB.x, y2: pointB.y, movement, count_side,
      });
      toast("Línea actualizada");
    } else {
      await API.post("/api/lines", {
        camera_id: currentCam, name,
        x1: pointA.x, y1: pointA.y, x2: pointB.x, y2: pointB.y, movement, count_side,
      });
      toast("Línea guardada");
    }
    exitEditMode();
    pointA = pointB = null;
    document.getElementById("lineName").value = "";
    updateCoords();
    await loadLines();
  } catch (e) { toast(e.message, true); }
}

async function delLine(id) {
  if (!confirm("¿Eliminar esta línea?")) return;
  try {
    await API.del(`/api/lines/${id}`);
    toast("Línea eliminada");
    await loadLines();
  } catch (e) { toast(e.message, true); }
}

document.getElementById("camSelect").addEventListener("change", async (e) => {
  currentCam = parseInt(e.target.value);
  frameImg = null; pointA = pointB = null; roiPoints = [];
  updateCoords();
  loadCachedFrameFor(currentCam);
  await loadLines();
  await loadRoi();
  await loadPairs();
});
document.getElementById("savePair").addEventListener("click", savePair);
document.getElementById("loadFrame").addEventListener("click", loadFrame);
document.getElementById("saveLine").addEventListener("click", saveLine);
document.getElementById("lineCountSide").addEventListener("change", redraw);
document.getElementById("resetDraw").addEventListener("click", () => {
  exitEditMode();
  pointA = pointB = null;
  document.getElementById("lineName").value = "";
  updateCoords(); redraw();
});

document.getElementById("modeGroup").querySelectorAll(".opt-btn").forEach((b) => {
  b.addEventListener("click", () => setMode(b.dataset.mode));
});
document.getElementById("saveRoi").addEventListener("click", saveRoi);
document.getElementById("clearRoi").addEventListener("click", clearRoi);
document.getElementById("undoRoiPoint").addEventListener("click", () => {
  roiPoints.pop();
  document.getElementById("saveRoi").disabled = roiPoints.length < 3;
  redraw();
});

(async function init() {
  await loadMovements();
  await loadCamsSelect();
  await loadRoi();
  redraw();
})();
