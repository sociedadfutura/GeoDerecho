/* GeoDerecho · Gestión del geoportal
   Sesión, formulario de hechos, fotos, moderación de reportes,
   cuentas/permisos y bitácora. Se apoya en app.js (mapa, lista, ficha). */
"use strict";

(() => {
  const GD = {
    sesion: null,
    catalogs: null,
    editando: null,
    fotosNuevas: [],
    fotosExistentes: [],
    personasForm: [],
    paso: 1,
    cuentas: null,
    ingesta: { id: null, timer: null },
    formMap: null,
    formMarker: null,
  };

  const ROLES_PERSONA = [["victima", "Víctima"], ["agresor", "Agresor"],
    ["accidentado", "Accidentado"], ["desaparecido", "Desaparecido"],
    ["testigo", "Testigo"], ["otro", "Otro"]];
  const CONDICIONES_PERSONA = [["desconocido", "Desconocido"], ["fallecido", "Fallecido"],
    ["herido", "Herido"], ["ileso", "Ileso"], ["desaparecido", "Desaparecido"]];
  const SEXOS_PERSONA = [["", "Sin dato"], ["f", "Femenino"], ["m", "Masculino"],
    ["otro", "Otro"]];

  const tiene = (p) => Boolean(GD.sesion?.permisos?.includes(p));
  const $todos = (sel, raiz = document) => [...raiz.querySelectorAll(sel)];

  /* ---------------------------------------------------------------- API */
  async function api(url, opts = {}) {
    const r = await fetch(url, { credentials: "same-origin", ...opts });
    const ct = r.headers.get("content-type") || "";
    const data = ct.includes("json") ? await r.json() : await r.text();
    if (!r.ok) {
      const det = data?.detail;
      const msg = typeof det === "string" ? det : (det?.mensaje || `Error HTTP ${r.status}`);
      if (det?.codigo === "cambiar_password") mostrarPassword(true);
      if (r.status === 401) mostrarLogin();
      throw new Error(msg);
    }
    return data;
  }

  const jsonApi = (url, method, cuerpo) => api(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(cuerpo ?? {}),
  });

  /* ------------------------------------------------------------ sesión */
  function mostrarLogin() {
    // Nunca dejar dos ventanas de sesión abiertas a la vez.
    $("password-overlay").hidden = true;
    $("login-overlay").hidden = false;
    $("login-form").hidden = false;
    $("bootstrap-form").hidden = true;
    $("login-title").textContent = "Entrar al geoportal";
    $("login-hint").textContent = "Usa tu cuenta del geoportal.";
    $("login-hint").className = "hint";
    setTimeout(() => $("login-usuario").focus(), 60);
  }

  function mostrarBootstrap() {
    $("login-overlay").hidden = false;
    $("login-form").hidden = true;
    $("bootstrap-form").hidden = false;
    $("login-title").textContent = "Primera cuenta";
    setTimeout(() => $("boot-password").focus(), 60);
  }

  function mostrarPassword(forzado) {
    $("login-overlay").hidden = true;
    $("password-overlay").hidden = false;
    $("password-cerrar").hidden = Boolean(forzado);
    $("password-hint").textContent = forzado
      ? "Debes cambiar la contraseña antes de usar el portal."
      : "Cambia tu contraseña cuando quieras.";
    $("password-form").reset();
    setTimeout(() => $("password-actual").focus(), 60);
  }

  async function entrar() {
    $("login-overlay").hidden = true;
    $("password-overlay").hidden = true;
    $("user-chip").hidden = false;
    $("user-name").textContent = GD.sesion.nombre || GD.sesion.usuario;
    $("btn-nuevo").hidden = !tiene("eventos.crear");
    $("btn-ingesta").hidden = !tiene("ingesta.ejecutar");
    $("btn-reportes").hidden = !tiene("reportes.moderar");
    $("btn-usuarios").hidden = !tiene("usuarios.gestionar");
    $("btn-bitacora").hidden = !(tiene("bitacora.ver") || tiene("eventos.eliminar"));
    state.autenticado = true;
    if (tiene("eventos.ver")) {
      await cargarCatalogos();
      await cargar(true);
    } else {
      $("conn").className = "status-dot ok";
    }
    if (tiene("reportes.moderar")) actualizarBadge();
  }

  async function iniciar() {
    conectar();
    // Si el usuario acaba de pulsar «Salir», pedir usuario y contraseña sí o sí,
    // aunque la sesión siga viva en el servidor (cookie no borrada o caché).
    if (sessionStorage.getItem("gd_salir") === "1") {
      sessionStorage.removeItem("gd_salir");
      GD.sesion = null;
      return mostrarLogin();
    }
    try {
      const estado = await (await fetch("/api/auth/estado")).json();
      if (estado.bootstrap) return mostrarBootstrap();
      if (!estado.cuenta) return mostrarLogin();
      GD.sesion = estado.cuenta;
      if (estado.cuenta.debe_cambiar_password) return mostrarPassword(true);
      await entrar();
    } catch (e) {
      toast("No se pudo comprobar la sesión: " + e.message, true);
    }
  }

  /* --------------------------------------------------- estilos de mapa */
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

  /* ------------------------------------------------------------- utils */
  function llenarSelect(el, pares, vacio) {
    el.innerHTML = "";
    if (vacio !== null) el.insertAdjacentHTML("beforeend", `<option value="">${esc(vacio)}</option>`);
    for (const [v, t] of pares) {
      el.insertAdjacentHTML("beforeend", `<option value="${esc(v)}">${esc(t)}</option>`);
    }
  }

  function etiquetaSelect(id) {
    const el = $(id);
    return el.selectedOptions[0]?.textContent || "";
  }

  function dentroNicaragua(lat, lon) {
    return lat >= 10.5 && lat <= 15.5 && lon >= -87.8 && lon <= -82.5;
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
    } catch { /* si el navegador no puede, el servidor comprime igual */ }
    return file;
  }

  /* --------------------------------------------------- catálogos form */
  async function cargarCatalogosForm(force = false) {
    if (!GD.catalogs || force) GD.catalogs = await api("/api/catalogos");
    const c = GD.catalogs;
    llenarSelect($("f-tipo"), c.tipos.map((t) => [t.valor, t.etiqueta]), "Elige tipo…");
    llenarSelect($("f-gravedad"), c.gravedades.map((t) => [t.valor, t.etiqueta]), "Sin gravedad");
    llenarSelect($("f-precision"), c.precisiones.map((t) => [t.valor, t.etiqueta]), null);
    llenarSelect($("f-depto"), c.departamentos.map((d) => [d.nombre, d.nombre]),
                 "Elige departamento…");
    llenarMunicipios();
    $("lista-barrios").innerHTML = c.barrios.map((b) => `<option value="${esc(b)}">`).join("");
  }

  function llenarMunicipios(actual = null) {
    const d = GD.catalogs?.departamentos.find((x) => x.nombre === $("f-depto").value);
    llenarSelect($("f-municipio"), (d?.municipios || []).map((m) => [m, m]),
                 "Elige municipio…");
    if (actual) $("f-municipio").value = actual;
  }

  /* --------------------------------------------------------- formulario */
  const PASOS = ["Datos", "Ubicación", "Fotos", "Resumen"];

  function construirPasos() {
    $("form-steps").innerHTML = PASOS.map((p, i) =>
      `<button type="button" class="step" data-paso="${i + 1}">${i + 1} · ${p}</button>`).join("");
    $todos("#form-steps .step").forEach((b) =>
      b.addEventListener("click", () => irPaso(Number(b.dataset.paso))));
  }

  function irPaso(n) {
    GD.paso = Math.min(4, Math.max(1, n));
    $todos("#evento-form .paso").forEach((s) => {
      s.hidden = Number(s.dataset.paso) !== GD.paso;
    });
    $todos("#form-steps .step").forEach((s) => {
      s.classList.toggle("on", Number(s.dataset.paso) === GD.paso);
      s.classList.toggle("hecho", Number(s.dataset.paso) < GD.paso);
    });
    $("form-atras").disabled = GD.paso === 1;
    $("form-siguiente").hidden = GD.paso === 4;
    $("form-guardar").hidden = GD.paso !== 4;
    $("form-pos").textContent = `Paso ${GD.paso} de 4`;
    if (GD.paso === 2) prepararMapaFormulario();
    if (GD.paso === 3) pintarFotosFormulario();
    if (GD.paso === 4) pintarResumen();
  }

  async function abrirFormulario(ev = null) {
    try {
      await cargarCatalogosForm();
    } catch (e) {
      return toast("No se pudieron cargar los catálogos: " + e.message, true);
    }
    if (ev?.id) {
      try { ev = await api(`/api/eventos/${ev.id}`); }
      catch (e) { return toast("No se pudo cargar el hecho: " + e.message, true); }
    }
    GD.editando = ev;
    GD.fotosNuevas.forEach((f) => URL.revokeObjectURL(f.preview));
    GD.fotosNuevas = [];
    GD.fotosExistentes = ev?.medios || [];

    $("form-title").textContent = ev ? `Editar hecho #${ev.id}` : "Nuevo hecho";
    $("f-id").value = ev?.id || "";
    const set = (id, v) => { $(id).value = v ?? ""; };
    set("f-titulo", ev?.titulo);
    set("f-tipo", ev?.tipo_suceso);
    set("f-gravedad", ev?.gravedad);
    set("f-subtipo", ev?.subtipo);
    set("f-fecha", ev?.fecha_evento ? String(ev.fecha_evento).slice(0, 10) : "");
    set("f-precision", ev?.fecha_precision || "desconocida");
    set("f-muertes", ev?.muertes);
    set("f-heridos", ev?.heridos);
    set("f-victimas", ev?.victimas);
    set("f-detalle", ev?.detalle);
    set("f-fuente", ev?.fuente_url);
    set("f-direccion", ev?.direccion_texto);
    set("f-depto", ev?.departamento);
    llenarMunicipios(ev?.municipio);
    set("f-barrio", ev?.barrio);
    set("f-lat", ev?.lat);
    set("f-lon", ev?.lon);
    $("f-punto-info").textContent = "";
    GD.personasForm = (ev?.personas || []).map((p) => ({ ...p }));
    renderPersonasForm();
    $("f-personas-wrap").hidden = !tiene("eventos.ver_reservado");
    $("f-publicar").checked = false;
    $("f-publicar-wrap").hidden = !tiene("eventos.publicar") || ev?.geocode_status === "revisado";
    $("f-publicar-nota").textContent = ev?.geocode_status === "revisado"
      ? "Este hecho ya está publicado."
      : "Si lo marcas, pasa a revisado y aparece en el mapa público.";

    if (GD.formMarker) { GD.formMarker.remove(); GD.formMarker = null; }

    $("form-overlay").hidden = false;
    construirPasos();
    irPaso(1);
  }

  function cerrarFormulario() {
    $("form-overlay").hidden = true;
    GD.fotosNuevas.forEach((f) => URL.revokeObjectURL(f.preview));
    GD.fotosNuevas = [];
    GD.editando = null;
  }

  function ponerPunto(lat, lon) {
    $("f-lat").value = Number(lat).toFixed(6);
    $("f-lon").value = Number(lon).toFixed(6);
    if (!GD.formMap) return;
    if (!GD.formMarker) {
      GD.formMarker = new maplibregl.Marker({ color: "#0ea5e9", draggable: true })
        .setLngLat([lon, lat]).addTo(GD.formMap);
      GD.formMarker.on("dragend", () => {
        const p = GD.formMarker.getLngLat();
        ponerPunto(p.lat, p.lng);
      });
    } else {
      GD.formMarker.setLngLat([lon, lat]);
    }
    $("f-punto-info").textContent =
      `Punto: ${Number(lat).toFixed(5)}, ${Number(lon).toFixed(5)} · ` +
      (dentroNicaragua(lat, lon) ? "dentro de Nicaragua" : "fuera del área de Nicaragua");
  }

  function prepararMapaFormulario() {
    const lat = parseFloat($("f-lat").value);
    const lon = parseFloat($("f-lon").value);
    const valido = Number.isFinite(lat) && Number.isFinite(lon);
    const centro = valido ? [lon, lat]
      : (state.selected?.lon != null ? [state.selected.lon, state.selected.lat] : [-85.4, 12.9]);
    if (!GD.formMap) {
      GD.formMap = new maplibregl.Map({
        container: "form-map", style: estiloMapa(), center: centro,
        zoom: valido ? 13 : 7.2, minZoom: 5, maxZoom: 17,
      });
      GD.formMap.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
      GD.formMap.on("click", (e) => ponerPunto(e.lngLat.lat, e.lngLat.lng));
    } else {
      GD.formMap.resize();
      GD.formMap.easeTo({ center: centro, zoom: valido ? Math.max(GD.formMap.getZoom(), 12) : 7.2 });
    }
    if (valido) ponerPunto(lat, lon);
    setTimeout(() => GD.formMap?.resize(), 80);
  }

  function pintarFotosFormulario() {
    const existentes = GD.fotosExistentes.map((m) => `
      <figure class="foto-item">
        <img src="${m.url}?w=400" alt="" loading="lazy" />
        <button type="button" class="foto-del" data-media="${m.id}" title="Borrar foto">×</button>
      </figure>`).join("");
    const nuevas = GD.fotosNuevas.map((f, i) => `
      <figure class="foto-item">
        <img src="${f.preview}" alt="" />
        <button type="button" class="foto-del" data-nueva="${i}" title="Quitar">×</button>
      </figure>`).join("");
    $("f-fotos").innerHTML = existentes + nuevas ||
      `<p class="hint">Sin fotos todavía.</p>`;

    $todos("#f-fotos .foto-del").forEach((b) => b.addEventListener("click", async () => {
      if (b.dataset.nueva != null) {
        const i = Number(b.dataset.nueva);
        URL.revokeObjectURL(GD.fotosNuevas[i].preview);
        GD.fotosNuevas.splice(i, 1);
        return pintarFotosFormulario();
      }
      const id = Number(b.dataset.media);
      if (!confirm("¿Borrar esta foto del hecho? No se puede deshacer.")) return;
      try {
        await api(`/api/eventos/${GD.editando.id}/medios/${id}`, { method: "DELETE" });
        GD.fotosExistentes = GD.fotosExistentes.filter((m) => m.id !== id);
        toast("Foto borrada.");
        pintarFotosFormulario();
      } catch (e) { toast("No se pudo borrar: " + e.message, true); }
    }));
  }

  function leerFormulario() {
    const num = (id) => {
      const v = $(id).value.trim();
      return v === "" ? null : Number(v);
    };
    const txt = (id) => {
      const v = $(id).value.trim();
      return v === "" ? null : v;
    };
    const fechaVal = $("f-fecha").value || null;
    const salida = {
      titulo: txt("f-titulo"),
      tipo_suceso: $("f-tipo").value || null,
      subtipo: txt("f-subtipo"),
      gravedad: $("f-gravedad").value || null,
      detalle: txt("f-detalle"),
      fecha_evento: fechaVal,
      fecha_precision: $("f-precision").value || (fechaVal ? "dia" : "desconocida"),
      direccion_texto: txt("f-direccion"),
      departamento: $("f-depto").value || null,
      municipio: $("f-municipio").value || null,
      barrio: txt("f-barrio"),
      lat: num("f-lat"),
      lon: num("f-lon"),
      victimas: num("f-victimas"),
      muertes: num("f-muertes"),
      heridos: num("f-heridos"),
      fuente_url: txt("f-fuente"),
    };
    if (tiene("eventos.ver_reservado")) {
      salida.personas = leerPersonasDOM().filter((p) => p.nombre);
    }
    return salida;
  }

  function opciones(pares, valor) {
    return pares.map(([v, t]) =>
      `<option value="${esc(v)}" ${v === valor ? "selected" : ""}>${esc(t)}</option>`).join("");
  }

  function etiqueta(pares, valor) {
    return (pares.find(([v]) => v === valor) || [null, valor])[1];
  }

  function renderPersonasForm() {
    const cont = $("f-personas");
    if (!cont) return;
    if (!GD.personasForm.length) {
      cont.innerHTML = `<p class="hint">Sin personas registradas.</p>`;
      return;
    }
    cont.innerHTML = GD.personasForm.map((p, i) => `
      <div class="persona-fila ${p.es_menor ? "menor" : ""}" data-i="${i}">
        <input class="p-nombre" placeholder="Nombre completo" maxlength="200" value="${esc(p.nombre || "")}" />
        <select class="p-rol">${opciones(ROLES_PERSONA, p.rol || "victima")}</select>
        <select class="p-condicion">${opciones(CONDICIONES_PERSONA, p.condicion || "desconocido")}</select>
        <input class="p-edad" type="number" min="0" max="120" placeholder="Edad" value="${p.edad ?? ""}" />
        <select class="p-sexo">${opciones(SEXOS_PERSONA, p.sexo || "")}</select>
        <label class="check p-menor"><input type="checkbox" ${p.es_menor ? "checked" : ""}/> Menor</label>
        <input class="p-notas" placeholder="Notas" maxlength="500" value="${esc(p.notas || "")}" />
        <button type="button" class="foto-del p-quitar" title="Quitar">×</button>
      </div>`).join("");

    $todos(".p-quitar", cont).forEach((b) => b.addEventListener("click", () => {
      GD.personasForm = leerPersonasDOM();
      GD.personasForm.splice(Number(b.closest(".persona-fila").dataset.i), 1);
      renderPersonasForm();
    }));
    $todos(".p-menor input", cont).forEach((chk) => chk.addEventListener("change", () => {
      const fila = chk.closest(".persona-fila");
      fila.classList.toggle("menor", chk.checked);
      if (chk.checked) fila.querySelector(".p-edad").focus();
    }));
    $todos(".p-edad", cont).forEach((inp) => inp.addEventListener("input", () => {
      const fila = inp.closest(".persona-fila");
      if (inp.value === "") return;
      const edad = Number(inp.value);
      if (!Number.isFinite(edad)) return;
      fila.querySelector(".p-menor input").checked = edad < 18;
      fila.classList.toggle("menor", edad < 18);
    }));
  }

  function leerPersonasDOM() {
    return $todos("#f-personas .persona-fila").map((fila) => ({
      nombre: fila.querySelector(".p-nombre").value.trim(),
      rol: fila.querySelector(".p-rol").value,
      condicion: fila.querySelector(".p-condicion").value,
      edad: fila.querySelector(".p-edad").value === ""
        ? null : Number(fila.querySelector(".p-edad").value),
      sexo: fila.querySelector(".p-sexo").value || null,
      es_menor: fila.querySelector(".p-menor input").checked,
      notas: fila.querySelector(".p-notas").value.trim() || null,
    }));
  }

  function pintarResumen() {
    const d = leerFormulario();
    const lugar = [d.barrio, d.municipio, d.departamento].filter(Boolean).join(" · ")
      || d.direccion_texto || "Sin ubicación";
    const punto = d.lat != null && d.lon != null
      ? `${d.lat.toFixed(5)}, ${d.lon.toFixed(5)}` +
        (dentroNicaragua(d.lat, d.lon) ? "" : " (fuera de Nicaragua)")
      : "Sin punto";
    const filas = [
      ["Título", d.titulo],
      ["Tipo", etiquetaSelect("f-tipo")],
      ["Gravedad", etiquetaSelect("f-gravedad")],
      ["Fecha", d.fecha_evento ? fecha(d.fecha_evento) : "Desconocida"],
      ["Lugar", lugar],
      ["Dirección", d.direccion_texto],
      ["Punto", punto],
      ["Muertes / heridos", `${d.muertes ?? "—"} / ${d.heridos ?? "—"}`],
      ["Fotos", `${GD.fotosExistentes.length + GD.fotosNuevas.length}`],
      ["Personas", tiene("eventos.ver_reservado")
        ? String((d.personas || []).length) : null],
      ["Fuente", d.fuente_url],
    ];
    $("f-resumen").innerHTML = filas.map(([k, v]) => `
      <div class="resumen-fila"><span>${esc(k)}</span><b>${esc(v ?? "—")}</b></div>`).join("");
  }

  async function guardarFormulario(e) {
    e.preventDefault();
    const id = $("f-id").value;
    const payload = leerFormulario();
    const sinEdad = (payload.personas || []).filter((p) => p.es_menor && p.edad == null);
    if (sinEdad.length) {
      toast(`Falta la edad de: ${sinEdad.map((p) => p.nombre).join(", ")}`, true);
      return irPaso(1);
    }
    const publicar = $("f-publicar").checked && tiene("eventos.publicar");
    if (publicar && (payload.lat == null || payload.lon == null)) {
      toast("Marca el punto en el mapa antes de publicar.", true);
      return irPaso(2);
    }
    const btn = $("form-guardar");
    btn.disabled = true;
    btn.textContent = "Guardando…";
    try {
      let eventoId;
      if (id) {
        await jsonApi(`/api/eventos/${id}`, "PUT", payload);
        eventoId = Number(id);
        if (publicar) await api(`/api/eventos/${eventoId}/publicar`, { method: "POST" });
      } else {
        const r = await jsonApi("/api/eventos", "POST", { ...payload, publicar });
        eventoId = r.id;
      }
      let subidas = 0;
      for (const f of GD.fotosNuevas) {
        const fd = new FormData();
        fd.append("archivo", f.file, f.file.name);
        fd.append("descripcion", "Captura desde el formulario");
        await api(`/api/eventos/${eventoId}/medios`, { method: "POST", body: fd });
        subidas += 1;
      }
      cerrarFormulario();
      toast((id ? "Hecho actualizado." : "Hecho creado.") +
            (subidas ? ` ${subidas} foto(s) subidas.` : ""));
      await cargarCatalogos();
      await cargar(true);
      await abrirEvento(eventoId, false);
    } catch (err) {
      toast("No se pudo guardar: " + err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Guardar hecho";
    }
  }

  /* ------------------------------------------------------- ficha hecho */
  function pintarAccionesFicha(ev) {
    const cont = $("gestion-ficha");
    if (!cont) return;
    const qa = document.querySelector(".drawer .qa");
    if (qa) qa.hidden = !tiene("eventos.publicar");

    const botones = [];
    if (tiene("eventos.editar")) botones.push(`<button class="ghost" id="gf-editar">✎ Editar</button>`);
    if (tiene("eventos.editar")) botones.push(`<button class="ghost" id="gf-foto">📷 Agregar foto</button>`);
    if (tiene("eventos.publicar") && ev.geocode_status !== "revisado") {
      botones.push(`<button class="btn-ok" id="gf-publicar">✓ Publicar</button>`);
    }
    if (tiene("eventos.eliminar")) botones.push(`<button class="btn-reject" id="gf-eliminar">🗑 Eliminar</button>`);
    botones.push(`<button class="ghost" id="gf-siguiente">Siguiente →</button>`);
    const personas = ev.personas || [];
    const bloquePersonas = personas.length ? `
      <div class="personas-ficha">
        <h4>Personas del hecho</h4>
        ${personas.map((p) => `
          <div class="persona-chip">
            <b>${esc(p.nombre)}</b>
            <span>${esc(etiqueta(ROLES_PERSONA, p.rol))} · ${esc(etiqueta(CONDICIONES_PERSONA, p.condicion))}${p.edad != null ? ` · ${p.edad} años` : ""}${p.es_menor ? " · menor de edad" : ""}${p.notas ? ` · ${esc(p.notas)}` : ""}</span>
          </div>`).join("")}
      </div>` : "";
    const fuentes = ev.fuentes_relacionadas || [];
    const bloqueFuentes = fuentes.length ? `
      <div class="fuentes-ficha">
        <h4>Fuentes de esta noticia (${fuentes.length})</h4>
        ${fuentes.map((f) => `
          <a class="fuente-url" href="${esc(f.url)}" target="_blank" rel="noopener">
            <b>${esc(f.medio || "fuente")}</b>
            <span>${esc(f.titulo || f.url)}</span>
          </a>`).join("")}
      </div>` : "";
    const historial = ev.historial || [];
    const bloqueHistorial = historial.length ? `
      <div class="historial-ficha">
        <h4>Continuidad (${historial.length})</h4>
        ${historial.map((h) => `
          <div class="historial-item">
            <div>
              <b>${h.estado === "revertido" ? "Revertida" : "Fusionada"}</b>
              <span class="hint">${fecha(h.created_at)} · puntaje ${h.score ?? "—"}${h.revisado ? " · revisada" : " · por revisar"}</span>
              ${h.articulo_url ? `<a href="${esc(h.articulo_url)}" target="_blank" rel="noopener">nota</a>` : ""}
            </div>
            <div class="row">
              ${h.estado !== "revertido" ? `<button type="button" class="ghost" data-revertir="${h.id}">Revertir</button>` : ""}
              ${h.estado !== "revertido" && !h.revisado ? `<button type="button" class="ghost" data-revisado="${h.id}">Marcar revisada</button>` : ""}
            </div>
          </div>`).join("")}
      </div>` : "";
    cont.innerHTML = `${bloquePersonas}${bloqueFuentes}${bloqueHistorial}
      <div class="gestion-botones">${botones.join("")}</div>
      <input type="file" id="gf-file" accept="image/jpeg,image/png,image/webp,image/gif" hidden />`;

    $("gf-editar")?.addEventListener("click", () => abrirFormulario(ev));
    $("gf-publicar")?.addEventListener("click", async () => {
      try {
        await api(`/api/eventos/${ev.id}/publicar`, { method: "POST" });
        toast("Hecho publicado.");
        await cargarCatalogos();
        await cargar(true);
        await abrirEvento(ev.id, false);
      } catch (e) { toast("No se pudo publicar: " + e.message, true); }
    });
    $("gf-eliminar")?.addEventListener("click", async () => {
      if (!confirm(`¿Eliminar el hecho #${ev.id}? Queda en la papelera y se puede restaurar.`)) return;
      try {
        await api(`/api/eventos/${ev.id}`, { method: "DELETE" });
        toast("Hecho eliminado (se puede restaurar).");
        $("drawer-close").click();
        await cargarCatalogos();
        await cargar(true);
      } catch (e) { toast("No se pudo eliminar: " + e.message, true); }
    });
    $("gf-foto")?.addEventListener("click", () => $("gf-file").click());
    $("gf-siguiente")?.addEventListener("click", () => {
      const feats = state.data?.features || [];
      const i = feats.findIndex((f) => f.properties.id === ev.id);
      if (i < 0) return toast("Ese hecho no está en la lista filtrada.", true);
      const siguiente = feats.slice(i + 1).find((f) => f.properties.geocode_status !== "revisado")
        || feats[i + 1];
      if (!siguiente) return toast("No hay más hechos en la lista.", true);
      abrirEvento(siguiente.properties.id, true);
    });
    $todos("[data-revertir]", cont).forEach((b) => b.addEventListener("click", async () => {
      if (!confirm("¿Revertir esta fusión? Se restauran los datos anteriores y se quitan las fotos agregadas.")) return;
      try {
        await api(`/api/eventos/${ev.id}/historial/${b.dataset.revertir}/revertir`, { method: "POST" });
        toast("Fusión revertida.");
        await cargarCatalogos();
        await cargar(true);
        await abrirEvento(ev.id, false);
      } catch (e) { toast("No se pudo revertir: " + e.message, true); }
    }));
    $todos("[data-revisado]", cont).forEach((b) => b.addEventListener("click", async () => {
      try {
        await api(`/api/eventos/${ev.id}/historial/${b.dataset.revisado}/revisar`, { method: "POST" });
        toast("Fusión marcada como revisada.");
        await abrirEvento(ev.id, false);
      } catch (e) { toast("No se pudo marcar: " + e.message, true); }
    }));
    $("gf-file")?.addEventListener("change", async (e) => {
      const file = e.target.files[0];
      if (!file) return;
      try {
        const comp = await comprimirImagen(file);
        const fd = new FormData();
        fd.append("archivo", comp, comp.name);
        await api(`/api/eventos/${ev.id}/medios`, { method: "POST", body: fd });
        toast("Foto agregada.");
        await abrirEvento(ev.id, false);
      } catch (err) { toast("No se pudo subir: " + err.message, true); }
    });
  }

  /* ---------------------------------------------------- reportes público */
  let reportesEstado = "pendiente";

  async function actualizarBadge() {
    try {
      const d = await api("/api/reportes?estado=pendiente&limit=1");
      const n = d.conteos.pendiente || 0;
      $("reportes-badge").hidden = n === 0;
      $("reportes-badge").textContent = n > 99 ? "99+" : String(n);
    } catch { /* sin permisos o sin sesión */ }
  }

  async function abrirReportes(estado = "pendiente") {
    reportesEstado = estado;
    $("reportes-overlay").hidden = false;
    await recargarReportes();
  }

  async function recargarReportes(seleccionar = null) {
    const data = await api(`/api/reportes?estado=${encodeURIComponent(reportesEstado)}`);
    const estados = [["pendiente", "Pendientes"], ["aprobado", "Aprobados"],
                     ["rechazado", "Rechazados"], ["duplicado", "Duplicados"]];
    $("reportes-tabs").innerHTML = estados.map(([k, t]) =>
      `<button type="button" class="tab ${k === reportesEstado ? "on" : ""}" data-estado="${k}">
         ${t}${data.conteos[k] ? `<span class="badge">${data.conteos[k]}</span>` : ""}</button>`).join("");
    $todos("#reportes-tabs .tab").forEach((b) =>
      b.addEventListener("click", () => abrirReportes(b.dataset.estado)));

    if (!data.filas.length) {
      $("reportes-lista").innerHTML = `<p class="hint">No hay reportes ${esc(reportesEstado)}.</p>`;
      $("reportes-detalle").innerHTML = `<p class="hint">Nada que mostrar.</p>`;
      return;
    }
    $("reportes-lista").innerHTML = data.filas.map((r) => `
      <button type="button" class="reporte-item ${r.id === seleccionar ? "on" : ""}" data-id="${r.id}">
        <span class="reporte-folio">#${r.id}</span>
        <span class="reporte-tit">${esc(r.titulo || r.tipo_suceso || "Reporte sin título")}</span>
        <span class="reporte-sub">${esc(r.direccion_texto || (r.lat != null ? `${r.lat}, ${r.lon}` : "Sin ubicación"))}</span>
        <span class="reporte-fecha">${fecha(r.created_at)}</span>
      </button>`).join("");
    $todos("#reportes-lista .reporte-item").forEach((b) =>
      b.addEventListener("click", () => {
        $todos("#reportes-lista .reporte-item").forEach((x) => x.classList.remove("on"));
        b.classList.add("on");
        pintarReporte(data.filas.find((r) => r.id === Number(b.dataset.id)));
      }));
    const primero = data.filas.find((r) => r.id === seleccionar) || data.filas[0];
    pintarReporte(primero);
  }

  function pintarReporte(rep) {
    if (!rep) return;
    const fotos = (rep.fotos || []).map((_, i) => `
      <a href="/api/reportes/${rep.id}/foto/${i}" target="_blank" rel="noopener">
        <img src="/api/reportes/${rep.id}/foto/${i}" loading="lazy" alt="Foto ${i + 1}" />
      </a>`).join("");
    const filas = [
      ["Título", rep.titulo], ["Tipo", rep.tipo_suceso],
      ["Fecha del hecho", rep.fecha_evento ? fecha(rep.fecha_evento) : null],
      ["Lugar", [rep.barrio, rep.municipio, rep.departamento].filter(Boolean).join(" · ")],
      ["Dirección", rep.direccion_texto],
      ["Punto", rep.lat != null ? `${rep.lat}, ${rep.lon}` : null],
      ["Contacto", [rep.contacto_nombre, rep.contacto_email, rep.contacto_telefono]
        .filter(Boolean).join(" · ")],
      ["Recibido", fecha(rep.created_at)],
    ];
    $("reportes-detalle").innerHTML = `
      <h3>Reporte #${rep.id}</h3>
      <p class="detalle-texto">${esc(rep.detalle || "")}</p>
      <dl class="detalle-lista">
        ${filas.filter(([, v]) => v).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}
      </dl>
      <div class="fotos-grid">${fotos || `<p class="hint">Sin fotos.</p>`}</div>
      ${rep.estado === "pendiente" ? `
        <div class="grid2">
          <label>Latitud <input id="rep-lat" type="number" step="any" value="${rep.lat ?? ""}" /></label>
          <label>Longitud <input id="rep-lon" type="number" step="any" value="${rep.lon ?? ""}" /></label>
        </div>
        <div class="row">
          <button class="btn-ok" id="rep-aprobar">✓ Aprobar y crear hecho</button>
          <input id="rep-motivo" placeholder="Motivo del rechazo" />
          <button class="btn-reject" id="rep-rechazar">✕ Rechazar</button>
        </div>` : `
        <p class="hint">Estado: <b>${esc(rep.estado)}</b>
          ${rep.evento_id ? `· hecho #${rep.evento_id}` : ""}
          ${rep.motivo ? `· ${esc(rep.motivo)}` : ""}</p>`}`;

    $("rep-aprobar")?.addEventListener("click", async () => {
      const cuerpo = {};
      const lat = $("rep-lat").value.trim();
      const lon = $("rep-lon").value.trim();
      if (lat !== "" && lon !== "") { cuerpo.lat = Number(lat); cuerpo.lon = Number(lon); }
      try {
        const r = await api(`/api/reportes/${rep.id}/aprobar`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(cuerpo),
        });
        toast(r.publicado ? `Hecho #${r.evento_id} creado y publicado.` : `Hecho #${r.evento_id} creado (sin punto).`);
        await recargarReportes();
        await actualizarBadge();
        await cargarCatalogos();
        await cargar(true);
        $("reportes-overlay").hidden = true;
        await abrirEvento(r.evento_id, false);
      } catch (e) { toast("No se pudo aprobar: " + e.message, true); }
    });
    $("rep-rechazar")?.addEventListener("click", async () => {
      const motivo = $("rep-motivo").value.trim();
      if (!motivo) return toast("Escribe el motivo del rechazo.", true);
      try {
        await api(`/api/reportes/${rep.id}/rechazar`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ motivo }),
        });
        toast("Reporte rechazado.");
        await recargarReportes();
        await actualizarBadge();
      } catch (e) { toast("No se pudo rechazar: " + e.message, true); }
    });
  }

  /* ------------------------------------------------------------- cuentas */
  async function abrirUsuarios() {
    $("usuarios-overlay").hidden = false;
    limpiarFormCuenta();
    await recargarCuentas();
  }

  async function recargarCuentas() {
    const d = await api("/api/cuentas");
    GD.cuentas = d;
    $("c-permisos").innerHTML = d.permisos.map((p) => `
      <label class="check permiso">
        <input type="checkbox" value="${esc(p.clave)}" />
        <span><b>${esc(p.clave)}</b><br><span class="hint">${esc(p.descripcion)}</span></span>
      </label>`).join("");
    $("usuarios-lista").innerHTML = d.cuentas.map((c) => `
      <div class="cuenta-item">
        <div>
          <b>${esc(c.nombre)}</b> <span class="hint">@${esc(c.usuario)}</span>
          ${c.activo ? "" : `<span class="event-badge rechazado">inactiva</span>`}
          ${c.debe_cambiar_password ? `<span class="event-badge pendiente">contraseña temporal</span>` : ""}
        </div>
        <div class="cuenta-permisos">${c.permisos.map((p) => `<span class="chip">${esc(p)}</span>`).join("")}</div>
        <div class="row">
          <button type="button" class="ghost" data-editar="${c.id}">Editar</button>
          <button type="button" class="ghost" data-reset="${c.id}">Reset contraseña</button>
        </div>
      </div>`).join("");
    $todos("#usuarios-lista [data-editar]").forEach((b) =>
      b.addEventListener("click", () => editarCuenta(Number(b.dataset.editar))));
    $todos("#usuarios-lista [data-reset]").forEach((b) =>
      b.addEventListener("click", () => resetCuenta(Number(b.dataset.reset))));
  }

  function limpiaFormularioCuenta() {
    $("cuenta-form").reset();
    $("c-id").value = "";
    $("c-usuario").disabled = false;
    $("c-activo").checked = true;
    $todos("#c-permisos input").forEach((i) => { i.checked = false; });
    $("cuenta-form-title").textContent = "Nueva cuenta";
    $("c-guardar").textContent = "Crear cuenta";
    $("c-cancelar").hidden = true;
  }

  // El formulario se limpia cuando ya existen los checkboxes.
  function limpiarFormCuenta() {
    $("cuenta-form").reset();
    $("c-id").value = "";
    $("c-usuario").disabled = false;
    $("c-activo").checked = true;
    $("cuenta-form-title").textContent = "Nueva cuenta";
    $("c-guardar").textContent = "Crear cuenta";
    $("c-cancelar").hidden = true;
    $("c-resultado").textContent = "";
  }

  function editarCuenta(id) {
    const c = GD.cuentas.cuentas.find((x) => x.id === id);
    if (!c) return;
    $("c-id").value = c.id;
    $("c-usuario").value = c.usuario;
    $("c-usuario").disabled = true;
    $("c-nombre").value = c.nombre;
    $("c-activo").checked = c.activo;
    $todos("#c-permisos input").forEach((i) => { i.checked = c.permisos.includes(i.value); });
    $("cuenta-form-title").textContent = `Editar cuenta @${c.usuario}`;
    $("c-guardar").textContent = "Guardar cambios";
    $("c-cancelar").hidden = false;
    $("c-resultado").textContent = "";
    $("cuenta-form").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function resetCuenta(id) {
    if (!confirm("¿Generar una contraseña temporal? La cuenta deberá cambiarla al entrar y se cerrarán sus sesiones.")) return;
    try {
      const r = await api(`/api/cuentas/${id}/password`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      $("c-resultado").textContent = `Contraseña temporal: ${r.password_temporal}`;
      navigator.clipboard?.writeText(r.password_temporal).catch(() => {});
      toast("Contraseña temporal generada (copiada si el navegador lo permite).");
    } catch (e) { toast("No se pudo resetear: " + e.message, true); }
  }

  async function guardarCuenta(e) {
    e.preventDefault();
    const id = $("c-id").value;
    const permisos = $todos("#c-permisos input:checked").map((i) => i.value);
    const cuerpo = { nombre: $("c-nombre").value.trim(), permisos, activo: $("c-activo").checked };
    try {
      if (id) {
        await jsonApi(`/api/cuentas/${id}`, "PUT", cuerpo);
        toast("Cuenta actualizada.");
      } else {
        cuerpo.usuario = $("c-usuario").value.trim();
        const r = await jsonApi("/api/cuentas", "POST", cuerpo);
        $("c-resultado").textContent = `Contraseña temporal: ${r.password_temporal}`;
        navigator.clipboard?.writeText(r.password_temporal).catch(() => {});
        toast("Cuenta creada.");
      }
      await recargarCuentas();
      limpiarFormCuenta();
    } catch (err) { toast("No se pudo guardar: " + err.message, true); }
  }

  /* ------------------------------------------------------------- bitácora */
  async function abrirBitacora(tab = "bitacora") {
    $("bitacora-overlay").hidden = false;
    const tabs = [["bitacora", "Bitácora"]];
    if (tiene("eventos.eliminar")) tabs.push(["papelera", "Papelera"]);
    $("bitacora-tabs").innerHTML = tabs.map(([k, t]) =>
      `<button type="button" class="tab ${k === tab ? "on" : ""}" data-tab="${k}">${t}</button>`).join("");
    $todos("#bitacora-tabs .tab").forEach((b) =>
      b.addEventListener("click", () => abrirBitacora(b.dataset.tab)));
    if (tab === "papelera") await cargarPapelera();
    else await cargarBitacora();
  }

  async function cargarBitacora() {
    const d = await api("/api/bitacora?limit=100");
    $("bitacora-contenido").innerHTML = `
      <p class="hint">${d.total.toLocaleString("es-NI")} movimientos · últimos 100</p>` +
      d.filas.map((f) => `
        <details class="bitacora-item">
          <summary>
            <b>${esc(f.accion)}</b> · ${esc(f.entidad)}${f.entidad_id ? ` #${esc(f.entidad_id)}` : ""}
            <span class="hint">${esc(f.usuario || f.cuenta_nombre || "sistema")} · ${fecha(f.created_at)}</span>
          </summary>
          ${f.datos_antes ? `<div><b>Antes</b><pre>${esc(JSON.stringify(f.datos_antes, null, 2))}</pre></div>` : ""}
          ${f.datos_despues ? `<div><b>Después</b><pre>${esc(JSON.stringify(f.datos_despues, null, 2))}</pre></div>` : ""}
        </details>`).join("");
  }

  async function cargarPapelera() {
    const d = await api("/api/eventos-eliminados");
    $("bitacora-contenido").innerHTML = d.filas.length ? d.filas.map((f) => `
      <div class="cuenta-item">
        <div>
          <b>#${f.id} ${esc(f.titulo || f.tipo_suceso || "Sin título")}</b>
          <div class="hint">${esc(f.direccion_texto || f.municipio || f.departamento || "Sin ubicación")}
            · eliminado ${fecha(f.eliminado_en)} · ${f.n_fotos} foto(s)</div>
        </div>
        <button type="button" class="ghost" data-restaurar="${f.id}">Restaurar</button>
      </div>`).join("") : `<p class="hint">La papelera está vacía.</p>`;
    $todos("#bitacora-contenido [data-restaurar]").forEach((b) =>
      b.addEventListener("click", async () => {
        try {
          await api(`/api/eventos/${b.dataset.restaurar}/restaurar`, { method: "POST" });
          toast("Hecho restaurado.");
          await cargarPapelera();
          await cargar(true);
        } catch (e) { toast("No se pudo restaurar: " + e.message, true); }
      }));
  }

  /* ------------------------------------------------------------- ingesta */
  function pararPoll() {
    if (GD.ingesta.timer) {
      clearTimeout(GD.ingesta.timer);
      GD.ingesta.timer = null;
    }
  }

  async function abrirIngesta() {
    $("ingesta-overlay").hidden = false;
    $("ing-log").hidden = true;
    $("ing-estado").textContent = "";
    $("ing-cancelar").hidden = true;
    try {
      const d = await api("/api/ingesta");
      if (d.trabajos[0]) await mostrarTrabajo(d.trabajos[0].id);
    } catch (e) {
      toast("No se pudo leer la ingesta: " + e.message, true);
    }
  }

  async function mostrarTrabajo(id) {
    const t = await api(`/api/ingesta/${id}`);
    GD.ingesta.id = t.id;
    const etiquetas = {
      corriendo: "Corriendo…", ok: "Terminada correctamente",
      error: "Terminó con error", cancelado: "Cancelada", pendiente: "En cola",
    };
    const resumen = t.resumen && Object.keys(t.resumen).length
      ? " · " + Object.entries(t.resumen).map(([k, v]) => `${k}: ${v}`).join(", ")
      : "";
    $("ing-estado").textContent = `#${t.id} · ${etiquetas[t.estado] || t.estado}${resumen}`;
    $("ing-log").hidden = !t.salida;
    $("ing-log").textContent = t.salida || "";
    $("ing-log").scrollTop = $("ing-log").scrollHeight;
    $("ing-cancelar").hidden = t.estado !== "corriendo";
    $("ing-iniciar").disabled = t.estado === "corriendo";
    if (t.estado === "corriendo") {
      pararPoll();
      GD.ingesta.timer = setTimeout(() => {
        mostrarTrabajo(t.id).catch((e) => toast("Ingesta: " + e.message, true));
      }, 2500);
    }
  }

  async function iniciarIngesta() {
    $("ing-iniciar").disabled = true;
    try {
      const r = await jsonApi("/api/ingesta", "POST", {
        desde: $("ing-desde").value || null,
        hasta: $("ing-hasta").value || null,
        limite: $("ing-limite").value === "" ? null : Number($("ing-limite").value),
        reprocesar: $("ing-reprocesar").checked,
        dry_run: $("ing-dry").checked,
      });
      toast(`Ingesta #${r.id} iniciada.`);
      await mostrarTrabajo(r.id);
    } catch (e) {
      $("ing-iniciar").disabled = false;
      toast("No se pudo iniciar: " + e.message, true);
    }
  }

  async function cancelarIngesta() {
    if (!GD.ingesta.id || !confirm("¿Cancelar la ingesta en curso?")) return;
    try {
      await api(`/api/ingesta/${GD.ingesta.id}/cancelar`, { method: "POST" });
      toast("Ingesta cancelada.");
      await mostrarTrabajo(GD.ingesta.id);
    } catch (e) {
      toast("No se pudo cancelar: " + e.message, true);
    }
  }

  /* ------------------------------------------------------------- conexión */
  function conectar() {
    $("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const j = await jsonApi("/api/auth/login", "POST", {
          usuario: $("login-usuario").value.trim(),
          password: $("login-password").value,
        });
        GD.sesion = j.cuenta;
        $("login-password").value = "";
        if (j.cuenta.debe_cambiar_password) mostrarPassword(true);
        else await entrar();
      } catch (err) {
        $("login-hint").textContent = err.message;
        $("login-hint").className = "hint err";
      }
    });

    $("bootstrap-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      if ($("boot-password").value !== $("boot-password2").value) {
        return toast("Las contraseñas no coinciden.", true);
      }
      try {
        const j = await jsonApi("/api/auth/bootstrap", "POST", {
          usuario: $("boot-usuario").value.trim(),
          nombre: $("boot-nombre").value.trim(),
          password: $("boot-password").value,
        });
        GD.sesion = j.cuenta;
        await entrar();
      } catch (err) { toast("No se pudo crear la cuenta: " + err.message, true); }
    });

    $("password-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      if ($("password-nueva").value !== $("password-nueva2").value) {
        return toast("Las contraseñas nuevas no coinciden.", true);
      }
      try {
        await jsonApi("/api/auth/password", "POST", {
          actual: $("password-actual").value,
          nueva: $("password-nueva").value,
        });
        GD.sesion.debe_cambiar_password = false;
        $("password-overlay").hidden = true;
        toast("Contraseña actualizada.");
        await entrar();
      } catch (err) { toast("No se pudo cambiar: " + err.message, true); }
    });

    $("password-cerrar").addEventListener("click", () => {
      $("password-overlay").hidden = true;
    });
    $("btn-cuenta").addEventListener("click", () => mostrarPassword(false));
    $("btn-salir").addEventListener("click", async () => {
      sessionStorage.setItem("gd_salir", "1");
      try { await api("/api/auth/logout", { method: "POST" }); } catch { /* da igual */ }
      location.reload();
    });

    $("btn-nuevo").addEventListener("click", () => abrirFormulario());
    $("form-cerrar").addEventListener("click", cerrarFormulario);
    $("form-siguiente").addEventListener("click", () => irPaso(GD.paso + 1));
    $("form-atras").addEventListener("click", () => irPaso(GD.paso - 1));
    $("evento-form").addEventListener("submit", guardarFormulario);
    $("f-depto").addEventListener("change", () => llenarMunicipios());
    $("f-persona-add").addEventListener("click", () => {
      GD.personasForm = leerPersonasDOM();
      const muertes = Number($("f-muertes").value || 0);
      const heridos = Number($("f-heridos").value || 0);
      const condicion = muertes > 0 ? "fallecido" : (heridos > 0 ? "herido" : "desconocido");
      GD.personasForm.push({ rol: "victima", condicion });
      renderPersonasForm();
    });
    $("f-foto").addEventListener("change", async (e) => {
      for (const file of e.target.files) {
        const comp = await comprimirImagen(file);
        GD.fotosNuevas.push({ file: comp, preview: URL.createObjectURL(comp) });
      }
      e.target.value = "";
      pintarFotosFormulario();
    });
    for (const id of ["f-lat", "f-lon"]) {
      $(id).addEventListener("change", () => {
        const lat = parseFloat($("f-lat").value);
        const lon = parseFloat($("f-lon").value);
        if (Number.isFinite(lat) && Number.isFinite(lon)) {
          ponerPunto(lat, lon);
          GD.formMap?.easeTo({ center: [lon, lat] });
        }
      });
    }

    $("btn-reportes").addEventListener("click", () => abrirReportes("pendiente"));
    $("btn-ingesta").addEventListener("click", abrirIngesta);
    $("ingesta-cerrar").addEventListener("click", () => {
      $("ingesta-overlay").hidden = true;
      pararPoll();
    });
    $("ing-iniciar").addEventListener("click", iniciarIngesta);
    $("ing-cancelar").addEventListener("click", cancelarIngesta);
    $("reportes-cerrar").addEventListener("click", () => { $("reportes-overlay").hidden = true; });
    $("btn-usuarios").addEventListener("click", abrirUsuarios);
    $("usuarios-cerrar").addEventListener("click", () => { $("usuarios-overlay").hidden = true; });
    $("cuenta-form").addEventListener("submit", guardarCuenta);
    $("c-cancelar").addEventListener("click", limpiarFormCuenta);
    $("btn-bitacora").addEventListener("click", () => abrirBitacora("bitacora"));
    $("bitacora-cerrar").addEventListener("click", () => { $("bitacora-overlay").hidden = true; });

    // Cerrar modales informativos con el fondo o Esc.
    for (const [overlay, modal] of [["form-overlay", "form-cerrar"],
                                   ["reportes-overlay", "reportes-cerrar"],
                                   ["usuarios-overlay", "usuarios-cerrar"],
                                   ["bitacora-overlay", "bitacora-cerrar"]]) {
      $(overlay).addEventListener("click", (e) => {
        if (e.target === $(overlay)) $(modal).click();
      });
    }
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      if (!$("form-overlay").hidden) return cerrarFormulario();
      for (const [overlay, boton] of [["reportes-overlay", "reportes-cerrar"],
                                     ["usuarios-overlay", "usuarios-cerrar"],
                                     ["bitacora-overlay", "bitacora-cerrar"]]) {
        if (!$(overlay).hidden) return $(boton).click();
      }
    });
  }

  document.addEventListener("gd:listo", iniciar);
  document.addEventListener("gd:ficha", (e) => pintarAccionesFicha(e.detail));
})();
