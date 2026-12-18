/* GeoDerecho · Geoportal de hechos */
"use strict";

const state = {
  data: null,
  selected: null,
  pickMode: false,
  draft: null,
  filters: {},
  popup: null,
  lastKey: "",
  ignoreUntil: 0,
  autenticado: false,
};

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

const FECHA = new Intl.DateTimeFormat("es-NI", {
  day: "2-digit", month: "short", year: "numeric",
});

function fecha(iso) {
  if (!iso) return "Fecha desconocida";
  const d = new Date(iso);
  return isNaN(d) ? "Fecha desconocida" : FECHA.format(d);
}

function toast(msg, err = false) {
  const el = $("toast");
  el.textContent = msg;
  el.className = "toast" + (err ? " err" : "");
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 3200);
}

function bboxActual() {
  const b = map.getBounds();
  return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]
    .map((v) => Math.max(-180, Math.min(180, v)).toFixed(4))
    .join(",");
}

function qs() {
  const p = new URLSearchParams();
  const q = $("q").value.trim();
  if (q) p.set("q", q);
  for (const k of ["tipo", "gravedad", "depto", "estado"]) {
    const v = $(k).value;
    if (v) p.set(k, v);
  }
  if ($("con-foto").checked) p.set("con_foto", "true");
  if ($("multi-fuente").checked) p.set("multi_fuente", "true");
  if (map.getBounds()) p.set("bbox", bboxActual());
  return p;
}

/* ------------------------------------------------------------------ */
/* Mapa                                                                */
/* ------------------------------------------------------------------ */
const map = new maplibregl.Map({
  container: "map",
  style: {
    version: 8,
    glyphs: "https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf",
    sources: {
      osm: {
        type: "raster",
        tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
        tileSize: 256,
        maxzoom: 19,
        attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
      },
    },
    layers: [{ id: "osm", type: "raster", source: "osm" }],
  },
  center: [-85.4, 12.9],
  zoom: 7.1,
  minZoom: 5,
  maxZoom: 17,
});

map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-left");
map.addControl(new maplibregl.ScaleControl({ maxWidth: 120, unit: "metric" }), "bottom-left");

map.on("load", () => {
  map.addSource("eventos", {
    type: "geojson",
    data: { type: "FeatureCollection", features: [] },
    cluster: true,
    clusterMaxZoom: 12,
    clusterRadius: 44,
  });

  map.addLayer({
    id: "clusters",
    type: "circle",
    source: "eventos",
    filter: ["has", "point_count"],
    paint: {
      "circle-color": ["step", ["get", "point_count"],
        "#38bdf8", 10, "#0ea5e9", 50, "#2563eb", 200, "#1e3a8a"],
      "circle-radius": ["step", ["get", "point_count"], 16, 10, 20, 50, 26, 200, 32],
      "circle-opacity": 0.88,
      "circle-stroke-width": 2,
      "circle-stroke-color": "#fff",
    },
  });
  map.addLayer({
    id: "cluster-count",
    type: "symbol",
    source: "eventos",
    filter: ["has", "point_count"],
    layout: {
      "text-field": ["get", "point_count_abbreviated"],
      "text-size": 12,
      "text-font": ["Noto Sans Regular"],
    },
    paint: { "text-color": "#fff" },
  });
  map.addLayer({
    id: "puntos",
    type: "circle",
    source: "eventos",
    filter: ["!", ["has", "point_count"]],
    paint: {
      "circle-color": ["get", "color"],
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 6, 4.5, 10, 6, 14, 9],
      "circle-stroke-width": 1.4,
      "circle-stroke-color": "#ffffff",
      "circle-opacity": 0.92,
    },
  });
  map.addLayer({
    id: "seleccionado",
    type: "circle",
    source: "eventos",
    filter: ["==", ["get", "id"], -1],
    paint: {
      "circle-color": "transparent",
      "circle-radius": 15,
      "circle-stroke-width": 3,
      "circle-stroke-color": "#0ea5e9",
    },
  });

  map.on("click", "clusters", (e) => {
    const f = map.queryRenderedFeatures(e.point, { layers: ["clusters"] })[0];
    if (!f) return;
    map.getSource("eventos").getClusterExpansionZoom(f.properties.cluster_id, (err, zoom) => {
      if (err) return;
      map.easeTo({ center: f.geometry.coordinates, zoom });
    });
  });

  map.on("click", "puntos", (e) => {
    const f = e.features[0];
    abrirEvento(f.properties.id);
  });

  map.on("mouseenter", "puntos", () => { map.getCanvas().style.cursor = "pointer"; });
  map.on("mouseleave", "puntos", () => { map.getCanvas().style.cursor = ""; });

  map.on("click", (e) => {
    if (!state.pickMode) return;
    state.draft = { lat: e.lngLat.lat, lon: e.lngLat.lng };
    marcarBorrador(e.lngLat);
    renderDrawer();
    toast("Punto movido. Pulsa «Guardar y aprobar».");
  });

  cargar();

  let moveTimer;
  map.on("moveend", () => {
    if (Date.now() < state.ignoreUntil) return;
    clearTimeout(moveTimer);
    moveTimer = setTimeout(() => cargar(), 450);
  });
});

let draftMarker = null;
function marcarBorrador(lngLat) {
  if (draftMarker) draftMarker.remove();
  draftMarker = new maplibregl.Marker({ color: "#0ea5e9" }).setLngLat(lngLat).addTo(map);
}

/* ------------------------------------------------------------------ */
/* Datos                                                               */
/* ------------------------------------------------------------------ */
async function cargar(force = false) {
  if (!state.autenticado) return;
  const clave = qs().toString();
  if (!force && clave === state.lastKey) return;
  state.lastKey = clave;
  try {
    const r = await fetch("/api/eventos?" + clave);
    if (!r.ok) throw new Error("HTTP " + r.status);
    state.data = await r.json();
    pintar();
  } catch (e) {
    state.lastKey = "";
    $("conn").className = "status-dot bad";
    toast("No se pudieron cargar los eventos: " + e.message, true);
  }
}

async function cargarCatalogos() {
  const r = await fetch("/api/filtros");
  if (!r.ok) throw new Error("HTTP " + r.status);
  const f = await r.json();
  const st = await (await fetch("/api/stats")).json();

  $("conn").className = "status-dot ok";
  $("stats").innerHTML = [
    ["hechos", st.eventos], ["con foto", st.con_foto],
    ["fotos", st.fotos], ["muertes", st.muertes],
  ].map(([k, v]) => `<span class="stat"><b>${Number(v).toLocaleString("es-NI")}</b>${k}</span>`).join("");

  $("tipo").querySelectorAll("option:not(:first-child)").forEach((o) => o.remove());
  $("depto").querySelectorAll("option:not(:first-child)").forEach((o) => o.remove());
  for (const t of f.tipos) {
    const o = document.createElement("option");
    o.value = t.valor;
    o.textContent = `${t.etiqueta} (${t.n})`;
    $("tipo").appendChild(o);
  }
  for (const d of f.departamentos) {
    const o = document.createElement("option");
    o.value = d;
    o.textContent = d.replaceAll("_", " ");
    $("depto").appendChild(o);
  }
  $("legend").innerHTML = f.tipos
    .map((t) => `<span><i style="background:${t.color}"></i>${esc(t.etiqueta)}</span>`)
    .join("");
}

function pintar() {
  const data = state.data;
  const src = map.getSource("eventos");
  if (src) src.setData(data);
  $("count").textContent = `${data.total.toLocaleString("es-NI")} hechos`;
  $("empty-map").hidden = data.total !== 0;
  pintarLista(data.features);
}

function pintarLista(features) {
  const cont = $("event-list");
  if (!features.length) {
    cont.innerHTML = `<p style="padding:20px;color:#94a3b8;font-size:12px">Sin resultados.</p>`;
    return;
  }
  const html = features.slice(0, 300).map((f) => {
    const p = f.properties;
    const lugar = [p.municipio, p.departamento].filter(Boolean).join(", ") || p.direccion_texto || "Sin ubicación";
    const extra = [p.n_fotos ? `📷 ${p.n_fotos}` : "", p.muertes ? `† ${p.muertes}` : "",
                   p.n_fuentes > 1 ? `🔗 ${p.n_fuentes}` : ""]
      .filter(Boolean).join(" · ");
    const thumb = p.foto_id
      ? `<img class="event-thumb" src="/media/${p.foto_id}?w=400" loading="lazy" alt=""
             onerror="this.classList.add('sin-foto')" />`
      : `<span class="event-thumb ph" style="background:${p.color}">${esc((p.tipo_etiqueta || "H")[0])}</span>`;
    return `<div class="event-item" data-id="${p.id}">
      ${thumb}
      <div>
        <h3>${esc(p.titulo || p.tipo_etiqueta)}</h3>
        <p>${esc(lugar)}</p>
        <div class="event-meta"><span>${fecha(p.fecha_evento)}</span>${extra ? `<span>${extra}</span>` : ""}</div>
      </div>
      <span class="event-badge ${esc(p.geocode_status)}">${esc(p.geocode_status || "")}</span>
    </div>`;
  }).join("");
  cont.innerHTML = html;
  cont.querySelectorAll(".event-item").forEach((el) => {
    el.addEventListener("click", () => {
      const id = Number(el.dataset.id);
      abrirEvento(id, true);
    });
  });
}

/* ------------------------------------------------------------------ */
/* Ficha                                                               */
/* ------------------------------------------------------------------ */
async function abrirEvento(id, centrar = true) {
  try {
    const r = await fetch(`/api/eventos/${id}`);
    if (!r.ok) throw new Error("HTTP " + r.status);
    state.selected = await r.json();
    state.pickMode = false;
    state.draft = null;
    if (draftMarker) { draftMarker.remove(); draftMarker = null; }
    map.setFilter("seleccionado", ["==", ["get", "id"], id]);
    if (centrar && state.selected.lon != null) {
      state.ignoreUntil = Date.now() + 1200;
      map.easeTo({ center: [state.selected.lon, state.selected.lat], zoom: Math.max(map.getZoom(), 13), duration: 700 });
    }
    renderDrawer();
    document.querySelectorAll(".event-item").forEach((el) => {
      el.classList.toggle("active", Number(el.dataset.id) === id);
    });
    $("drawer").scrollTop = 0;
  } catch (e) {
    toast("No se pudo abrir el hecho: " + e.message, true);
  }
}

function renderDrawer() {
  const ev = state.selected;
  if (!ev) return;
  const d = $("drawer");
  d.hidden = false;
  $("map-hint").style.opacity = "0";

  const medios = ev.medios || [];
  const portada = medios[0];
  const galeria = portada
    ? `<img class="gallery-main" id="gallery-main" src="${portada.url}?w=1200" alt="${esc(portada.descripcion || "Foto del hecho")}" />
       ${medios.length > 1 ? `<div class="gallery-strip">${medios.map((m, i) =>
          `<img src="${m.url}?w=400" data-full="${m.url}?w=1200" class="${i === 0 ? "active" : ""}" loading="lazy" alt="Foto ${i + 1}" />`).join("")}</div>` : ""}`
    : `<div class="gallery-empty">Sin fotografía registrada</div>`;

  const lugar = [ev.barrio, ev.municipio, ev.departamento].filter(Boolean).join(" · ")
    || ev.direccion_texto || "Sin ubicación";
  const coords = state.draft
    ? `${state.draft.lat.toFixed(5)}, ${state.draft.lon.toFixed(5)} <em>(nuevo)</em>`
    : (ev.lat != null ? `${ev.lat.toFixed(5)}, ${ev.lon.toFixed(5)}` : "Sin coordenada");

  const fuente = ev.fuente_url
    ? `<a class="source-link" href="${esc(ev.fuente_url)}" target="_blank" rel="noopener">🔗 Ver nota original</a>`
    : "";

  const estadoTxt = {
    pendiente: "Pendiente de revisión", automatico: "Geocodificado automáticamente",
    revisado: "Revisado · visible en el mapa público", rechazado: "Rechazado",
    sin_direccion: "Sin dirección",
  }[ev.geocode_status] || ev.geocode_status;

  $("drawer-body").innerHTML = `
    <div class="gallery">${galeria}</div>
    <div class="ficha">
      <div class="kicker">
        <span class="pill" style="background:${ev.color}">${esc(ev.tipo_etiqueta)}</span>
        ${ev.gravedad ? `<span class="event-badge">${esc(ev.gravedad)}</span>` : ""}
        <span class="event-badge ${esc(ev.geocode_status)}">${esc(estadoTxt)}</span>
      </div>
      <h2>${esc(ev.titulo || "Hecho sin título")}</h2>
      <p class="sub">${esc(fecha(ev.fecha_evento))} · ${esc(lugar)}</p>

      <div class="facts">
        <div class="full">
          <div class="fact-label">Dirección registrada</div>
          <div class="fact-value">${esc(ev.direccion_texto || "No disponible")}</div>
        </div>
        <div>
          <div class="fact-label">Muertes</div>
          <div class="fact-value">${ev.muertes ?? "—"}</div>
        </div>
        <div>
          <div class="fact-label">Heridos</div>
          <div class="fact-value">${ev.heridos ?? "—"}</div>
        </div>
        <div>
          <div class="fact-label">Departamento</div>
          <div class="fact-value">${esc(ev.departamento || "—")}</div>
        </div>
        <div>
          <div class="fact-label">Municipio</div>
          <div class="fact-value">${esc(ev.municipio || "—")}</div>
        </div>
        <div class="full">
          <div class="fact-label">Coordenada</div>
          <div class="fact-value coords">${coords}</div>
        </div>
        ${ev.subtipo ? `<div class="full"><div class="fact-label">Subtipo</div><div class="fact-value">${esc(ev.subtipo)}</div></div>` : ""}
        ${ev.victimas_nombres && !(ev.personas || []).length ? `<div class="full"><div class="fact-label">Víctimas</div><div class="fact-value">${esc(ev.victimas_nombres)}</div></div>` : ""}
      </div>

      ${ev.detalle ? `<div class="detail">${esc(ev.detalle)}</div>` : ""}
      ${fuente}

      <div id="gestion-ficha" class="gestion-ficha"></div>

      <div class="qa">
        <h4>Control de calidad</h4>
        <div class="row">
          <button class="btn-ok" id="qa-ok">✓ Aprobar</button>
          <button class="btn-move" id="qa-move">📍 Reubicar</button>
          <button class="btn-reject" id="qa-reject">✕ Rechazar</button>
          ${state.draft ? `<button class="btn-save" id="qa-save">Guardar y aprobar</button>` : ""}
        </div>
        <p class="qa-note">${state.pickMode
          ? "Haz clic en el mapa para colocar el punto correcto."
          : "Aprobar publica el hecho (punto redondeado a ~1 km). Reubicar permite mover el punto."}</p>
      </div>
    </div>`;

  if (medios.length) {
    const main = $("gallery-main");
    document.querySelectorAll(".gallery-strip img").forEach((img) => {
      img.addEventListener("click", () => {
        main.src = img.dataset.full;
        document.querySelectorAll(".gallery-strip img").forEach((i) => i.classList.remove("active"));
        img.classList.add("active");
      });
    });
  }

  $("qa-ok")?.addEventListener("click", () => revisar("aprobado"));
  $("qa-reject")?.addEventListener("click", () => revisar("rechazado"));
  $("qa-move")?.addEventListener("click", () => {
    state.pickMode = true;
    toast("Haz clic en el mapa para mover el punto.");
    renderDrawer();
  });
  $("qa-save")?.addEventListener("click", () => revisar("corregido"));

  document.dispatchEvent(new CustomEvent("gd:ficha", { detail: ev }));
}

async function revisar(decision) {
  const ev = state.selected;
  const body = { decision };
  if (decision === "corregido") {
    if (!state.draft) return toast("Primero haz clic en el mapa.", true);
    body.lat = state.draft.lat;
    body.lon = state.draft.lon;
  }
  try {
    const r = await fetch(`/api/eventos/${ev.id}/revisar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error("HTTP " + r.status);
    toast(decision === "rechazado" ? "Hecho rechazado." : "Hecho aprobado y publicado.");
    state.pickMode = false;
    state.draft = null;
    if (draftMarker) { draftMarker.remove(); draftMarker = null; }
    await cargar(true);
    await cargarCatalogos();
    await abrirEvento(ev.id, false);
  } catch (e) {
    toast("No se pudo guardar: " + e.message, true);
  }
}

/* ------------------------------------------------------------------ */
/* Eventos de UI                                                       */
/* ------------------------------------------------------------------ */
let debounce;
for (const id of ["q", "tipo", "gravedad", "depto", "estado", "con-foto", "multi-fuente"]) {
  $(id).addEventListener(id === "q" ? "input" : "change", () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => cargar(true), id === "q" ? 250 : 0);
  });
}

$("btn-reset").addEventListener("click", () => {
  $("q").value = "";
  for (const id of ["tipo", "gravedad", "depto", "estado"]) $(id).value = "";
  $("con-foto").checked = false;
  $("multi-fuente").checked = false;
  state.ignoreUntil = Date.now() + 900;
  map.easeTo({ center: [-85.4, 12.9], zoom: 7.1, duration: 600 });
  setTimeout(() => cargar(true), 700);
});

$("drawer-close").addEventListener("click", () => {
  $("drawer").hidden = true;
  state.selected = null;
  state.pickMode = false;
  state.draft = null;
  if (draftMarker) { draftMarker.remove(); draftMarker = null; }
  map.setFilter("seleccionado", ["==", ["get", "id"], -1]);
  $("map-hint").style.opacity = "1";
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("drawer").hidden) $("drawer-close").click();
});

/* La interfaz de gestión (login, formulario, moderación) vive en gestion.js.
   Se avisa cuando todo está cargado para que ella arranque el portal. */
window.addEventListener("load", () => {
  document.dispatchEvent(new Event("gd:listo"));
});
