/* GeoDerecho · Formulario público de reportes */
"use strict";

(() => {
  let catalogos = null;
  let mapa = null;
  let marcador = null;
  const fotos = [];
  const $ = (id) => document.getElementById(id);

  async function iniciar() {
    try {
      const r = await fetch("/api/publico/catalogos");
      if (!r.ok) throw new Error("HTTP " + r.status);
      catalogos = await r.json();
    } catch (e) {
      return mostrarError("No se pudo cargar el formulario: " + e.message);
    }
    llenarSelect($("r-tipo"), catalogos.tipos.map((t) => [t.valor, t.etiqueta]), "No lo sé");
    llenarSelect($("r-depto"), catalogos.departamentos.map((d) => [d.nombre, d.nombre]), "Elige…");
    $("r-fotos-hint").textContent =
      `Hasta ${catalogos.max_fotos} fotos, ${Math.round(catalogos.max_bytes / 1024 / 1024)} MB cada una. Se comprimen antes de enviar.`;
    iniciarMapa();
    conectar();
    if (catalogos.captcha_site_key) cargarCaptcha();
  }

  function llenarSelect(el, pares, vacio) {
    el.innerHTML = "";
    if (vacio !== null) el.insertAdjacentHTML("beforeend", `<option value="">${vacio}</option>`);
    for (const [v, t] of pares) {
      el.insertAdjacentHTML("beforeend", `<option value="${v}">${t}</option>`);
    }
  }

  function estiloMapa() {
    return {
      version: 8,
      glyphs: "https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf",
      sources: {
        osm: {
          type: "raster",
          tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
          tileSize: 256, maxzoom: 19,
          attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
        },
      },
      layers: [{ id: "osm", type: "raster", source: "osm" }],
    };
  }

  function iniciarMapa() {
    mapa = new maplibregl.Map({
      container: "r-map", style: estiloMapa(),
      center: [-85.4, 12.9], zoom: 7.1, minZoom: 5, maxZoom: 17,
    });
    mapa.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    mapa.on("click", (e) => {
      const { lat, lng } = e.lngLat;
      $("r-lat").value = lat.toFixed(6);
      $("r-lon").value = lng.toFixed(6);
      if (!marcador) {
        marcador = new maplibregl.Marker({ color: "#0ea5e9", draggable: true })
          .setLngLat([lng, lat]).addTo(mapa);
        marcador.on("dragend", () => {
          const p = marcador.getLngLat();
          $("r-lat").value = p.lat.toFixed(6);
          $("r-lon").value = p.lng.toFixed(6);
        });
      } else {
        marcador.setLngLat([lng, lat]);
      }
    });
  }

  async function comprimirImagen(file) {
    if (!file.type.startsWith("image/")) return file;
    try {
      const bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
      const escala = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(bmp.width * escala));
      canvas.height = Math.max(1, Math.round(bmp.height * escala));
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#fff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(bmp, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((res) => canvas.toBlob(res, "image/webp", 0.8));
      if (blob && blob.size < file.size) {
        return new File([blob], file.name.replace(/\.\w+$/, "") + ".webp",
                        { type: "image/webp" });
      }
    } catch { /* el servidor comprime igual */ }
    return file;
  }

  function pintarFotos() {
    $("r-fotos-lista").innerHTML = fotos.map((f, i) => `
      <figure class="foto-item">
        <img src="${f.preview}" alt="" />
        <button type="button" class="foto-del" data-i="${i}" title="Quitar">×</button>
      </figure>`).join("");
    [...document.querySelectorAll("#r-fotos-lista .foto-del")].forEach((b) =>
      b.addEventListener("click", () => {
        const i = Number(b.dataset.i);
        URL.revokeObjectURL(fotos[i].preview);
        fotos.splice(i, 1);
        pintarFotos();
      }));
  }

  function cargarCaptcha() {
    const s = document.createElement("script");
    s.src = "https://challenges.cloudflare.com/turnstile/v0/api.js";
    s.async = true;
    s.defer = true;
    document.head.appendChild(s);
    $("r-captcha").innerHTML =
      `<div class="cf-turnstile" data-sitekey="${catalogos.captcha_site_key}" data-language="es"></div>`;
  }

  function mostrarError(msg) {
    const el = $("r-error");
    el.textContent = msg;
    el.hidden = false;
  }

  function limpiar() {
    $("reporte-form").reset();
    fotos.forEach((f) => URL.revokeObjectURL(f.preview));
    fotos.length = 0;
    pintarFotos();
    $("r-error").hidden = true;
    $("r-lat").value = "";
    $("r-lon").value = "";
    if (marcador) { marcador.remove(); marcador = null; }
    window.turnstile?.reset();
  }

  function conectar() {
    $("r-depto").addEventListener("change", () => {
      const d = catalogos.departamentos.find((x) => x.nombre === $("r-depto").value);
      llenarSelect($("r-municipio"), (d?.municipios || []).map((m) => [m, m]), "Elige…");
    });

    $("r-fotos").addEventListener("change", async (e) => {
      for (const file of e.target.files) {
        if (fotos.length >= catalogos.max_fotos) {
          mostrarError(`Máximo ${catalogos.max_fotos} fotos.`);
          break;
        }
        if (file.size > catalogos.max_bytes) {
          mostrarError(`«${file.name}» supera el tamaño máximo.`);
          continue;
        }
        const comp = await comprimirImagen(file);
        fotos.push({ file: comp, preview: URL.createObjectURL(comp) });
      }
      e.target.value = "";
      pintarFotos();
    });

    $("r-otro").addEventListener("click", () => {
      limpiar();
      $("reporte-ok").hidden = true;
      $("reporte-form").hidden = false;
    });

    $("reporte-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      $("r-error").hidden = true;
      const btn = $("r-enviar");
      btn.disabled = true;
      btn.textContent = "Enviando…";
      try {
        const fd = new FormData();
        const campos = {
          detalle: "r-detalle", titulo: "r-titulo", tipo_suceso: "r-tipo",
          fecha_evento: "r-fecha", direccion_texto: "r-direccion",
          departamento: "r-depto", municipio: "r-municipio", barrio: "r-barrio",
          lat: "r-lat", lon: "r-lon", contacto_nombre: "r-nombre",
          contacto_email: "r-email", contacto_telefono: "r-telefono",
        };
        for (const [campo, id] of Object.entries(campos)) fd.append(campo, $(id).value);
        fd.append("sitio_web", $("r-sitio").value);
        fd.append("captcha_token",
                  document.querySelector('[name="cf-turnstile-response"]')?.value || "");
        for (const f of fotos) fd.append("fotos", f.file, f.file.name);

        const r = await fetch("/api/publico/reportes", { method: "POST", body: fd });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) {
          throw new Error(typeof j.detail === "string" ? j.detail
            : "No se pudo enviar el reporte. Revisa los datos.");
        }
        $("r-folio").textContent = "#" + j.folio;
        $("reporte-ok").hidden = false;
        $("reporte-form").hidden = true;
      } catch (err) {
        mostrarError(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = "Enviar reporte";
      }
    });
  }

  iniciar();
})();
