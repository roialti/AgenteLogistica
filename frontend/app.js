// Chat de Logística – llama al backend de la misma dirección (sin CORS).
const $ = (s) => document.querySelector(s);
const chat = $("#chat");
let historial = [];

const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const md = (t) => esc(t).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/^\s*[-*] (.+)$/gm, "• $1").replace(/\n/g, "<br>");

function burbuja(clase, html) {
  const d = document.createElement("div");
  d.className = "msg " + clase;
  d.innerHTML = html;
  chat.appendChild(d);
  chat.scrollTop = chat.scrollHeight;
  return d;
}

async function api(url, opciones) {
  const r = await fetch(url, opciones);
  const cuerpo = await r.json().catch(() => ({}));
  if (!r.ok) { const e = new Error(cuerpo.detail || cuerpo.mensaje || r.statusText); e.estado = r.status; e.cuerpo = cuerpo; throw e; }
  return cuerpo;
}
const post = (url, data) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });

// ---------- render genérico de respuestas de herramientas ----------
function tabla(t) {
  const ths = t.columnas.map((c) => `<th>${esc(c)}</th>`).join("");
  const trs = t.filas.map((f) => `<tr>${f.map((v) => `<td>${esc(v ?? "—")}</td>`).join("")}</tr>`).join("");
  return `<div class="tabla-w">${t.titulo ? `<b>${esc(t.titulo)}</b>` : ""}<table><tr>${ths}</tr>${trs}</table></div>`;
}
function renderResp(r) {
  let h = `<h4>${esc(r.titulo)}</h4>`;
  if (r.resumen) h += `<div class="kv">${Object.entries(r.resumen).map(([k, v]) => `<b>${esc(k)}</b><span>${esc(v)}</span>`).join("")}</div>`;
  (r.tablas || []).forEach((t) => (h += tabla(t)));
  if (r.descarga) h += `<p><a class="desc" href="${r.descarga}">⬇ Descargar lista de contingencia (Excel)</a></p>`;
  if (r.nota) h += `<div class="nota">${esc(r.nota)}</div>`;
  return h;
}

// ---------- chat con Gemini ----------
$("#form-chat").addEventListener("submit", async (e) => {
  e.preventDefault();
  const texto = $("#texto").value.trim();
  if (!texto) return;
  $("#texto").value = "";
  burbuja("yo", md(texto));
  const espera = burbuja("", "Pensando…");
  try {
    const { respuesta } = await post("/api/chat", { mensaje: texto, historial });
    espera.innerHTML = md(respuesta);
    historial.push({ rol: "usuario", texto }, { rol: "asistente", texto: respuesta });
  } catch (err) { espera.className = "msg sis"; espera.innerHTML = "⚠ " + esc(err.message); }
});

// ---------- tags (botones) ----------
const dlgPedir = $("#dlg-pedir");
document.querySelectorAll("#tags [data-tag]").forEach((b) =>
  b.addEventListener("click", async () => {
    const tag = b.dataset.tag, pide = b.dataset.pide;
    let q = "";
    if (pide) {
      $("#lbl-pedir").textContent = pide === "oc" ? "Número de OC (ej. 2393)" : "Producto (ID o descripción)";
      $("#valor-pedir").value = "";
      dlgPedir.showModal();
      const ok = await new Promise((res) => dlgPedir.addEventListener("close", () => res(dlgPedir.returnValue === "ok"), { once: true }));
      q = $("#valor-pedir").value.trim();
      if (!ok || !q) return;
      if (pide === "producto") q = q.split(" — ")[0] === q ? q : q.split(" — ")[1] || q;
    }
    burbuja("yo", esc(b.textContent + (q ? `: ${q}` : "")));
    try {
      const url = `/api/tag/${tag}` + (pide === "oc" ? `?oc=${encodeURIComponent(q)}` : pide === "producto" ? `?producto=${encodeURIComponent(q)}` : "");
      burbuja("", renderResp(await api(url)));
    } catch (err) { burbuja("sis", "⚠ " + esc(err.message)); }
  })
);
$("#valor-pedir").addEventListener("input", async (e) => {
  if (e.target.value.length < 2) return;
  try { const l = await api("/api/productos?q=" + encodeURIComponent(e.target.value));
    $("#lista-productos").innerHTML = l.map((x) => `<option value="${esc(x)}">`).join(""); } catch {}
});

$("#btn-revisar").addEventListener("click", async () => {
  burbuja("yo", "Revisar alertas ahora");
  try {
    const r = await post("/api/alertas/revisar", {});
    let h = `<h4>Revisión de alertas</h4>${r.nuevas.length} alerta(s) nueva(s) por cambio de nivel.`;
    if (r.texto) h += `<div class="nota"><b>WhatsApp (${esc(r.envio.modo)}):</b><br>${md(r.texto)}</div>`;
    if (r.eventos_riesgo) h += `<div class="nota">${r.eventos_riesgo} evento(s) «entrega_en_riesgo» listos para Ventas.</div>`;
    burbuja("", h);
  } catch (err) { burbuja("sis", "⚠ " + esc(err.message)); }
});

// ---------- Subir PDF: leer -> revisar/corregir -> confirmar -> Excel ----------
const dlgPdf = $("#dlg-pdf");
$("#btn-pdf").addEventListener("click", () => dlgPdf.showModal());
dlgPdf.addEventListener("close", async () => {
  if (dlgPdf.returnValue !== "ok") return;
  const f = $("#pdf-archivo").files[0], tipo = $("#pdf-tipo").value;
  if (!f) return burbuja("sis", "Elige un archivo PDF.");
  burbuja("yo", `Subir ${tipo === "oc" ? "OC" : "guía"}: ${esc(f.name)}`);
  const espera = burbuja("", "Leyendo el documento con Gemini…");
  const fd = new FormData(); fd.append("tipo", tipo); fd.append("archivo", f);
  try { const r = await api("/api/pdf/leer", { method: "POST", body: fd }); espera.remove(); revisionDoc(r.datos, r.observaciones); }
  catch (err) { espera.className = "msg sis"; espera.innerHTML = "⚠ " + esc(err.message); }
});

function revisionDoc(d, obs) {
  const esOC = d.tipo === "oc";
  const cab = esOC
    ? [["id_orden", "ID ORDEN"], ["cliente_ruc", "RUC"], ["cliente_nombre", "Cliente"], ["fecha_orden", "Fecha orden"], ["fecha_entrega", "Fecha entrega"]]
    : [["id_guia", "ID GUIA"], ["id_orden", "ID ORDEN"], ["cliente_ruc", "RUC"], ["cliente_nombre", "Cliente"], ["fecha_traslado", "Fecha traslado"], ["placa", "Placa"], ["conductor", "Conductor"]];
  const colsIt = esOC ? ["id_producto", "cantidad", "unidad", "descripcion", "precio"] : ["id_producto", "cantidad", "unidad", "descripcion"];
  const campo = (obj, k, dud) => `<td class="${dud.includes(k) ? "dud" : ""}"><input data-k="${k}" value="${esc(obj[k] ?? "")}"></td>`;
  const caja = burbuja("", `<h4>${esOC ? "Orden de compra" : "Guía de remisión"} leída — revisa y corrige</h4>
    <div class="tabla-w"><table><tr>${cab.map((c) => `<th>${c[1]}</th>`).join("")}</tr><tr class="cab">${cab.map((c) => campo(d, c[0], d.dudosos)).join("")}</tr></table></div>
    <div class="tabla-w"><table><tr>${colsIt.map((c) => `<th>${c.toUpperCase()}</th>`).join("")}</tr>
      ${d.items.map((it) => `<tr class="it">${colsIt.map((c) => campo(it, c, it.dudosos)).join("")}</tr>`).join("")}</table></div>
    ${(d.avisos || []).map((a) => `<div class="obs-Error">⚠ ${esc(a)}</div>`).join("")}
    ${esOC ? `<div class="nota">Proveedor: ${esc(d.proveedor_nombre)} · RUC ${esc(d.proveedor_ruc)} · precios ${d.precios_sin_igv ? "sin" : "CON"} IGV</div>` : `<div class="nota">Remitente: ${esc(d.remitente_nombre)} · RUC ${esc(d.remitente_ruc)}</div>`}
    <div class="nota">Amarillo = campo dudoso. Nada se guarda hasta que confirmes.</div>
    <div class="obs"></div>
    <div class="acciones"><button class="acento" data-a="confirmar">Confirmar y guardar</button><button data-a="excel">Descargar Excel</button>${esOC ? "" : '<button data-a="revisar">Volver a revisar</button>'}</div>`);

  const leer = () => {
    const out = { ...d };
    caja.querySelectorAll("tr.cab input").forEach((i) => (out[i.dataset.k] = i.value.trim()));
    out.items = [...caja.querySelectorAll("tr.it")].map((tr, n) => {
      const it = { ...d.items[n] };
      tr.querySelectorAll("input").forEach((i) => (it[i.dataset.k] = ["cantidad", "precio"].includes(i.dataset.k) ? parseFloat(i.value) || 0 : i.value.trim()));
      return it;
    });
    return out;
  };
  const pintarObs = (lista) => {
    caja.querySelector(".obs").innerHTML = lista.length
      ? "<b>Revisión de datos de la guía</b><br>" + lista.map((o) => `<div class="obs-${o.nivel}">${esc(o.nivel)} · ${esc(o.control)}: <span style="font-weight:normal">${esc(o.detalle)}</span></div>`).join("")
      : (esOC ? "" : "<b>Revisión de datos de la guía:</b> sin observaciones.");
  };
  if (!esOC) pintarObs(obs);

  caja.addEventListener("click", async (e) => {
    const a = e.target.dataset.a; if (!a) return;
    try {
      if (a === "revisar") pintarObs((await post("/api/pdf/revisar", leer())).observaciones);
      if (a === "excel") {
        const r = await fetch("/api/pdf/excel", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(leer()) });
        const blob = await r.blob(), url = URL.createObjectURL(blob), l = document.createElement("a");
        l.href = url; l.download = (r.headers.get("Content-Disposition") || "").split('filename="')[1]?.replace('"', "") || "documento.xlsx"; l.click();
      }
      if (a === "confirmar") await confirmar(leer(), false);
    } catch (err) { burbuja("sis", "⚠ " + esc(err.message)); }
  });

  async function confirmar(datos, forzar) {
    try {
      const r = await post("/api/pdf/confirmar", { datos, forzar });
      burbuja("sis", "✔ " + esc(r.mensaje));
      caja.querySelector(".acciones button[data-a=confirmar]").disabled = true;
    } catch (err) {
      if (err.estado === 409 && err.cuerpo.requiere_confirmacion) {
        pintarObs(err.cuerpo.observaciones);
        if (confirm("La guía tiene ERRORES. ¿Guardar de todas formas? (queda registrado en la bitácora)")) await confirmar(datos, true);
      } else throw err;
    }
  }
}

// ---------- Acciones manuales ----------
const dlgMan = $("#dlg-manual");
$("#btn-manual").addEventListener("click", () => dlgMan.showModal());
dlgMan.addEventListener("click", async (e) => {
  const a = e.target.dataset.accion; if (!a) return;
  const v = (id) => $("#" + id).value.trim();
  try {
    let r;
    if (a === "reprogramar") r = await post("/api/reprogramaciones", { oc: v("rp-oc"), fecha_nueva: v("rp-fecha"), acordado_por: v("rp-por"), motivo: v("rp-motivo") });
    if (a === "compra") r = await post("/api/compras", { proveedor: v("cp-prov"), producto: v("cp-prod").split(" — ")[0], cantidad: v("cp-cant"), fecha_prometida: v("cp-fecha") });
    if (a === "recepcion") r = await post("/api/compras/recepcion", { id_compra: v("rc-id"), fecha: v("rc-fecha") });
    if (a === "simular") r = await post("/api/simulador_ventas", { oc: v("sv-oc"), fecha_nueva: v("sv-fecha") });
    burbuja("sis", "✔ " + esc(r.mensaje)); dlgMan.close();
  } catch (err) { alert(err.message); }
});

// ---------- estado inicial ----------
(async () => {
  try {
    const s = await api("/api/estado");
    $("#estado").textContent = `Hoy: ${s.hoy}${s.fecha_simulada ? " (simulada)" : ""} · Pedidos: ${s.pedidos} · Productos: ${s.productos} · WhatsApp: ${s.whatsapp} · Gemini: ${s.gemini ? "ok" : "sin clave"}`;
    burbuja("", `Hola 👋 Soy el asistente de Logística de SEGCAL. Usa los botones rápidos o escríbeme.<br><span class="nota">${s.pedidos === 0 ? "⚠ La base está vacía: carga los datos con el seed (ver LEEME). " : ""}Todo lo que guarde lo confirmas tú antes.</span>`);
  } catch { burbuja("sis", "⚠ No hay conexión con el backend."); }
})();
