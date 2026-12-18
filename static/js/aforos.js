/* aforos.js - crear, activar y fotografiar aforos por intersección */

let aforos = [];
let cameras = [];

function fmtDate(iso) {
  return iso ? new Date(iso).toLocaleString() : "—";
}

async function loadCameras() {
  cameras = await API.get("/api/cameras");
  document.getElementById("aCamera").innerHTML = cameras
    .map((c) => `<option value="${c.id}">${escapeHtml(c.name)} (#${c.id})</option>`).join("");
}

async function loadAforos() {
  aforos = await API.get("/api/aforos");
  const tbody = document.getElementById("aTable");
  if (aforos.length === 0) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">Sin aforos todavía.</td></tr>`;
    return;
  }
  tbody.innerHTML = aforos.map((a) => {
    const cam = cameras.find((c) => c.id === a.camera_id);
    const estado = a.active
      ? `<span class="tag in">Activo</span>`
      : `<span class="muted">Cerrado ${fmtDate(a.ended_at)}</span>`;
    const foto = a.foto_path
      ? `<a href="/api/aforos/${a.id}/photo" target="_blank">Ver</a>`
      : `<span class="muted">—</span>`;
    return `<tr>
      <td>${escapeHtml(a.name)}<br><span class="muted small">${escapeHtml(cam ? cam.name : "")} · ${fmtDate(a.started_at)}</span></td>
      <td>${escapeHtml(a.interseccion || "")}<br><span class="muted small">${escapeHtml(a.tipo || "")} ${escapeHtml(a.carriles || "")}</span></td>
      <td>${estado}</td>
      <td>${foto}<br>
        <input type="file" accept="image/*" onchange="uploadPhoto(${a.id}, this)" style="margin-top:4px;min-width:0;width:150px">
      </td>
      <td class="right">${a.active ? "" : `<button class="btn sm" onclick="activateAforo(${a.id})">Activar</button>`}</td>
    </tr>`;
  }).join("");
}

async function saveAforo() {
  const name = document.getElementById("aName").value.trim();
  if (!name) { toast("Ingresa un nombre para el aforo", true); return; }
  try {
    await API.post("/api/aforos", {
      camera_id: parseInt(document.getElementById("aCamera").value),
      name,
      interseccion: document.getElementById("aInter").value.trim() || null,
      tipo: document.getElementById("aTipo").value.trim() || null,
      carriles: document.getElementById("aCarriles").value.trim() || null,
      anchos_via: document.getElementById("aAnchos").value.trim() || null,
      notas: document.getElementById("aNotas").value.trim() || null,
      activate: document.getElementById("aActivate").checked,
    });
    toast("Aforo creado");
    ["aName", "aInter", "aTipo", "aCarriles", "aAnchos", "aNotas"].forEach((id) => {
      document.getElementById(id).value = "";
    });
    await loadAforos();
  } catch (e) { toast(e.message, true); }
}

async function activateAforo(id) {
  try {
    await API.post(`/api/aforos/${id}/activate`, {});
    toast("Aforo activado");
    await loadAforos();
  } catch (e) { toast(e.message, true); }
}

async function uploadPhoto(id, input) {
  const file = input.files[0];
  if (!file) return;
  const form = new FormData();
  form.append("file", file);
  try {
    const r = await fetch(`/api/aforos/${id}/photo`, { method: "POST", body: form });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    toast("Foto guardada");
    await loadAforos();
  } catch (e) { toast(e.message, true); }
}

document.getElementById("aSave").addEventListener("click", saveAforo);

(async function init() {
  await loadCameras();
  await loadAforos();
})();
