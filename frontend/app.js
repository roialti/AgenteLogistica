"use strict";

// Chat de Logística – llama al backend de la misma dirección (sin CORS).
const $ = (s) => document.querySelector(s);
const chat = $("#chat");
let historial = [];

const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const md = (t) => esc(t).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/^\s*[-*] (.+)$/gm, "• $1").replace(/\n/g, "<br>");

/**
 * Crea una burbuja de chat con el estilo homologado de SEGCAL.
 * tipo: "cliente" (derecha), "sistema" (alerta amarilla) o "" / "bot" (izquierda).
 */
function burbuja(tipo, html) {
  const clase = tipo === "cliente" ? "bot cliente" : tipo === "sistema" ? "sistema" : "bot";
  const autor = tipo === "cliente" ? "Tú" : tipo === "sistema" ? "Sistema" : "Asistente Logística";

  const d = document.createElement("div");
  d.className = "burbuja " + clase;
  d.innerHTML = `<span class="autor">${autor}</span><div class="contenido">${html}</div>`;
  chat.appendChild(d);
  chat.scrollTop = chat.scrollHeight;
  return d;
}

/**
 * Crea el indicador animado de "El asistente está escribiendo..." (tomado de interacciones.js).
 */
function burbujaEscribiendo(texto = "El asistente está escribiendo") {
  const d = document.createElement("div");
  d.className = "burbuja bot escribiendo";
  d.setAttribute("role", "status");
  d.setAttribute("aria-label", texto);
  d.innerHTML = `<span>${esc(texto)}</span><span class="puntos" aria-hidden="true"><i></i><i></i><i></i></span>`;
  chat.appendChild(d);
  chat.scrollTop = chat.scrollHeight;
  return d;
}

async function api(url, opciones) {
  const r = await fetch(url, opciones);
  const cuerpo = await r.json().catch(() => ({}));
  if (!r.ok) {
    const e = new Error(cuerpo.detail || cuerpo.mensaje || r.statusText);
    e.estado = r.status;
    e.cuerpo = cuerpo;
    throw e;
  }
  return cuerpo;
}
const post = (url, data) =>
  api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });

function fechaInput(fecha) {
  const p = String(fecha || "").split("/");
  return p.length === 3 ? `${p[2]}-${p[1]}-${p[0]}` : "";
}

function burbujaPlan(data, oc) {
  const form = (data.tablas?.[0]?.filas || []).filter((f) => Number(f[7]) > 0).map((f, i) => `
    <div class="nota">
      <b>${esc(f[0])} ${esc(f[1])}</b>
      <label>Proveedor <input data-compra="proveedor-${i}" value="${esc(f[6])}"></label>
      <label>Fecha prometida <input type="date" data-compra="fecha-${i}" value="${fechaInput(f[8])}"></label>
      <label>Cantidad <input type="number" min="0.01" step="any" data-compra="cantidad-${i}" value="${esc(f[7])}"></label>
      <button type="button" class="chip" data-compra-enviar="${i}" data-id="${esc(f[0])}" data-desc="${esc(f[1])}">Registrar compra</button>
    </div>`).join("");
  const b = burbuja("bot", renderResp(data) + (data.tablas?.length ? `
    <div class="acciones-abast">${form || "<div class='nota'>No hay cantidad adicional sugerida para comprar.</div>"}
    <button type="button" class="chip" data-abast-aviso data-oc="${esc(oc)}">Avisar a Ventas</button></div>` : ""));

  b.querySelectorAll("[data-compra-enviar]").forEach((btn) => btn.addEventListener("click", async () => {
    const i = btn.dataset.compraEnviar;
    const proveedor = b.querySelector(`[data-compra="proveedor-${i}"]`).value.trim();
    const fecha = b.querySelector(`[data-compra="fecha-${i}"]`).value;
    const cantidad = b.querySelector(`[data-compra="cantidad-${i}"]`).value;
    if (!proveedor || !fecha || Number(cantidad) <= 0) {
      burbuja("sistema", "Completa proveedor, fecha prometida y una cantidad mayor que cero.");
      return;
    }
    btn.disabled = true;
    try {
      const r = await post("/api/compras", { oc, proveedor, id_producto: btn.dataset.id, descripcion: btn.dataset.desc, cantidad, fecha_prometida: fecha });
      burbuja("sistema", "✔ " + esc(r.mensaje));
      const actual = await api(`/api/tag/plan_abastecimiento?oc=${encodeURIComponent(oc)}`);
      burbujaPlan(actual, oc);
    } catch (err) {
      btn.disabled = false;
      burbuja("sistema", "⚠ " + esc(err.message));
    }
  }));

  b.querySelector("[data-abast-aviso]")?.addEventListener("click", async (e) => {
    e.currentTarget.disabled = true;
    const espera = burbujaEscribiendo("Preparando aviso para Ventas");
    try {
      const r = await post("/api/abastecimiento/avisar_ventas", { oc: e.currentTarget.dataset.oc });
      espera.remove();
      if (r.estado === "sin_riesgo") {
        burbuja("bot", esc("Ningún artículo está en riesgo para la fecha vigente; no se generó aviso."));
        return;
      }
      const aviso = burbuja("bot", `<div class="nota"><b>${esc(r.mensaje)}</b><br>${esc(r.texto)}<br>Evento: ${esc(r.id_evento)}</div>
        <button type="button" class="chip" data-copiar-aviso>Copiar</button><span data-estado-copia></span>`);
      aviso.querySelector("[data-copiar-aviso]").addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(r.texto);
          aviso.querySelector("[data-estado-copia]").textContent = " Texto copiado.";
        } catch {
          aviso.querySelector("[data-estado-copia]").textContent = " No se pudo copiar; selecciona el texto visible.";
        }
      });
    } catch (err) {
      espera.remove();
      e.currentTarget.disabled = false;
      burbuja("sistema", "⚠ " + esc(err.message));
    }
  });
}

function burbujaDespacho(data) {
  const filas = (data.items || []).map((it, i) => `
    <tr data-despacho-item="${i}"><td>${esc(it.id_producto)}</td><td>${esc(it.descripcion)}</td>
      <td>${esc(it.saldo)}</td><td>${esc(it.disponible ?? 0)}</td>
      <td><input type="number" min="0" max="${Number(it.disponible) || 0}" step="any" value="${Number(it.cantidad_propuesta) || 0}" data-despacho-cantidad="${i}" aria-label="Cantidad a despachar"></td></tr>`).join("");
  const sinStock = (data.items || []).filter((it) => !Number(it.disponible)).map((it) => `<div class="nota">${esc(it.id_producto)} ${esc(it.descripcion)}: Sin stock: coordinar abastecimiento</div>`).join("");
  const b = burbuja("bot", `<h4>Registrar despacho · OC ${esc(data.oc)}</h4>
    <div class="tabla-ancha"><table><thead><tr><th>ID</th><th>Artículo</th><th>Saldo</th><th>Disponible</th><th>Cantidad a despachar</th></tr></thead><tbody>${filas}</tbody></table></div>
    ${sinStock}<div class="nota">Fecha de traslado, placa y conductor</div>
    <label>Fecha de traslado <input type="date" data-despacho-fecha></label>
    <label>Placa <input data-despacho-placa maxlength="30"></label>
    <label>Conductor <input data-despacho-conductor maxlength="120"></label>
    <button type="button" class="chip" data-despacho-confirmar>Confirmar despacho</button><div data-despacho-error class="nota"></div>`);

  b.querySelectorAll("[data-despacho-cantidad]").forEach((input) => input.addEventListener("input", () => {
    const max = Number(input.max) || 0;
    if (Number(input.value) > max) input.value = String(max);
    if (Number(input.value) < 0) input.value = "0";
  }));
  b.querySelector("[data-despacho-confirmar]").addEventListener("click", async (e) => {
    const boton = e.currentTarget;
    const items = (data.items || []).map((it, i) => ({ ...it, cantidad: Number(b.querySelector(`[data-despacho-cantidad="${i}"]`).value) })).filter((it) => it.cantidad > 0);
    if (!items.length) {
      b.querySelector("[data-despacho-error]").textContent = "Indica al menos una cantidad mayor que cero.";
      return;
    }
    boton.disabled = true;
    b.querySelector("[data-despacho-error]").textContent = "";
    try {
      const r = await post("/api/despachos/confirmar", {
        oc: data.oc, items,
        fecha_traslado: b.querySelector("[data-despacho-fecha]").value,
        placa: b.querySelector("[data-despacho-placa]").value.trim(),
        conductor: b.querySelector("[data-despacho-conductor]").value.trim(),
      });
      const saldo = (r.saldo || []).map((s) => [s.id_producto, s.descripcion, s.saldo]);
      const htmlSaldo = `<div class="tabla-ancha"><table><thead><tr><th>ID</th><th>Artículo</th><th>Saldo restante</th></tr></thead><tbody>${saldo.map((s) => `<tr>${s.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
      const bResultado = burbuja("bot", `<h4>Despacho confirmado</h4><p>Guía: <b>${esc(r.id_guia)}</b><br>Estado nuevo de la OC: <b>${esc(r.estado)}</b></p>${htmlSaldo}
        <p><a class="desc" href="/api/despachos/${encodeURIComponent(r.id_guia)}/excel">⬇ Descargar guía (Excel)</a></p>
        ${r.saldo_pendiente ? `<div class="nota">Quedó saldo pendiente</div><button type="button" class="chip" data-ver-plan="${esc(data.oc)}">Ver plan de abastecimiento</button>` : ""}`);
      bResultado.querySelector("[data-ver-plan]")?.addEventListener("click", async (ev) => {
        ev.currentTarget.disabled = true;
        try { burbujaPlan(await api(`/api/tag/plan_abastecimiento?oc=${encodeURIComponent(data.oc)}`), data.oc); }
        catch (err) { ev.currentTarget.disabled = false; burbuja("sistema", "⚠ " + esc(err.message)); }
      });
      boton.textContent = "Despacho confirmado";
    } catch (err) {
      boton.disabled = false;
      b.querySelector("[data-despacho-error]").textContent = err.message;
      burbuja("sistema", "⚠ " + esc(err.message));
    }
  });
}

// ---------- Render genérico de respuestas de herramientas ----------
function tabla(t) {
  const ths = t.columnas.map((c) => `<th>${esc(c)}</th>`).join("");
  const trs = t.filas.map((f) => `<tr>${f.map((v) => `<td>${esc(v ?? "—")}</td>`).join("")}</tr>`).join("");
  return `<div class="tabla-ancha">${t.titulo ? `<div style="padding:8px 11px 0"><b>${esc(t.titulo)}</b></div>` : ""}<table><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`;
}

function renderResp(r) {
  let h = `<h4>${esc(r.titulo)}</h4>`;
  if (r.resumen) {
    h += `<div class="kv">${Object.entries(r.resumen).map(([k, v]) => `<b>${esc(k)}</b><span>${esc(v)}</span>`).join("")}</div>`;
  }
  (r.tablas || []).forEach((t) => (h += tabla(t)));
  if (r.descarga) h += `<p><a class="desc" href="${r.descarga}">⬇ Descargar lista de contingencia (Excel)</a></p>`;
  if (r.nota) h += `<div class="nota">${esc(r.nota)}</div>`;
  return h;
}

// ---------- Chat con Gemini ----------
$("#form-chat").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#texto");
  const btn = e.target.querySelector("button[type='submit']");
  const texto = input.value.trim();
  if (!texto) return;

  input.value = "";
  btn.disabled = true;
  burbuja("cliente", md(texto));
  const espera = burbujaEscribiendo();

  try {
    const { respuesta } = await post("/api/chat", { mensaje: texto, historial });
    espera.remove();
    burbuja("bot", md(respuesta));
    historial.push({ rol: "usuario", texto }, { rol: "asistente", texto: respuesta });
  } catch (err) {
    espera.remove();
    burbuja("sistema", "⚠ " + esc(err.message));
  } finally {
    btn.disabled = false;
    input.focus();
  }
});

// ---------- Tags (botones rápidos) ----------
const dlgPedir = $("#dlg-pedir");
document.querySelectorAll("#tags [data-tag]").forEach((b) =>
  b.addEventListener("click", async () => {
    const tag = b.dataset.tag;
    const pide = b.dataset.pide;
    let q = "";
    if (pide) {
      $("#titulo-pedir").textContent = pide === "oc" ? (tag === "registrar_despacho" ? "Registrar despacho" : "Consultar orden de compra") : "Consultar producto";
      $("#lbl-pedir").textContent = pide === "oc" ? "Número de OC (ej. 2393)" : "Producto (ID o descripción)";
      $("#valor-pedir").value = "";
      dlgPedir.showModal();
      const ok = await new Promise((res) =>
        dlgPedir.addEventListener("close", () => res(dlgPedir.returnValue === "ok"), { once: true })
      );
      q = $("#valor-pedir").value.trim();
      if (!ok || !q) return;
      if (pide === "producto") q = q.split(" — ")[0] === q ? q : q.split(" — ")[1] || q;
    }

    burbuja("cliente", esc(b.textContent + (q ? `: ${q}` : "")));
    const espera = burbujaEscribiendo("Consultando información");
    try {
      const url =
        `/api/tag/${tag}` +
        (pide === "oc" ? `?oc=${encodeURIComponent(q)}` : pide === "producto" ? `?producto=${encodeURIComponent(q)}` : "");
      const data = tag === "registrar_despacho" ? await post("/api/despachos/preparar", { oc: q }) : await api(url);
      espera.remove();
      if (tag === "registrar_despacho") {
        burbujaDespacho(data);
      }
      else if (tag === "plan_abastecimiento") burbujaPlan(data, q);
      else burbuja("bot", renderResp(data));
    } catch (err) {
      espera.remove();
      burbuja("sistema", "⚠ " + esc(err.message));
    }
  })
);

$("#valor-pedir").addEventListener("input", async (e) => {
  if (e.target.value.length < 2) return;
  try {
    const l = await api("/api/productos?q=" + encodeURIComponent(e.target.value));
    $("#lista-productos").innerHTML = l.map((x) => `<option value="${esc(x)}">`).join("");
  } catch {}
});

$("#btn-revisar").addEventListener("click", async () => {
  burbuja("cliente", "Revisar alertas ahora");
  const espera = burbujaEscribiendo("Verificando alertas");
  try {
    const r = await post("/api/alertas/revisar", {});
    espera.remove();
    let h = `<h4>Revisión de alertas</h4>${r.nuevas.length} alerta(s) nueva(s) por cambio de nivel.`;
    if (r.texto) h += `<div class="nota"><b>WhatsApp (${esc(r.envio.modo)}):</b><br>${md(r.texto)}</div>`;
    if (r.eventos_riesgo) h += `<div class="nota">${r.eventos_riesgo} evento(s) «entrega_en_riesgo» listos para Ventas.</div>`;
    burbuja("bot", h);
  } catch (err) {
    espera.remove();
    burbuja("sistema", "⚠ " + esc(err.message));
  }
});

// ---------- Subir PDF: leer -> revisar/corregir -> confirmar -> Excel ----------
const dlgPdf = $("#dlg-pdf");
$("#btn-pdf").addEventListener("click", () => dlgPdf.showModal());
dlgPdf.addEventListener("close", async () => {
  if (dlgPdf.returnValue !== "ok") return;
  const f = $("#pdf-archivo").files[0];
  const tipo = $("#pdf-tipo").value;
  if (!f) return burbuja("sistema", "Elige un archivo PDF.");

  burbuja("cliente", `Subir ${tipo === "oc" ? "OC" : "guía"}: ${esc(f.name)}`);
  const espera = burbujaEscribiendo("Leyendo el documento con Gemini");
  const fd = new FormData();
  fd.append("tipo", tipo);
  fd.append("archivo", f);

  try {
    const r = await api("/api/pdf/leer", { method: "POST", body: fd });
    espera.remove();
    revisionDoc(r.datos, r.observaciones);
  } catch (err) {
    espera.remove();
    burbuja("sistema", "⚠ " + esc(err.message));
  }
});

function revisionDoc(d, obs) {
  const esOC = d.tipo === "oc";
  const cab = esOC
    ? [
        ["id_orden", "ID ORDEN"],
        ["cliente_ruc", "RUC"],
        ["cliente_nombre", "Cliente"],
        ["fecha_orden", "Fecha orden"],
        ["fecha_entrega", "Fecha entrega"],
      ]
    : [
        ["id_guia", "ID GUIA"],
        ["id_orden", "ID ORDEN"],
        ["cliente_ruc", "RUC"],
        ["cliente_nombre", "Cliente"],
        ["fecha_traslado", "Fecha traslado"],
        ["placa", "Placa"],
        ["conductor", "Conductor"],
      ];
  const colsIt = esOC
    ? ["id_producto", "cantidad", "unidad", "descripcion", "precio"]
    : ["id_producto", "cantidad", "unidad", "descripcion"];
  const campo = (obj, k, dud) => `<td class="${dud.includes(k) ? "dud" : ""}"><input data-k="${k}" value="${esc(obj[k] ?? "")}"></td>`;

  const caja = burbuja(
    "bot",
    `<h4>${esOC ? "Orden de compra" : "Guía de remisión"} leída — revisa y corrige</h4>
    <div class="tabla-ancha"><table><thead><tr>${cab.map((c) => `<th>${c[1]}</th>`).join("")}</tr></thead><tbody><tr class="cab">${cab.map((c) => campo(d, c[0], d.dudosos)).join("")}</tr></tbody></table></div>
    <div class="tabla-ancha"><table><thead><tr>${colsIt.map((c) => `<th>${c.toUpperCase()}</th>`).join("")}</tr></thead>
      <tbody>${d.items.map((it) => `<tr class="it">${colsIt.map((c) => campo(it, c, it.dudosos)).join("")}</tr>`).join("")}</tbody></table></div>
    ${(d.avisos || []).map((a) => `<div class="obs-Error">⚠ ${esc(a)}</div>`).join("")}
    ${
      esOC
        ? `<div class="nota">Proveedor: ${esc(d.proveedor_nombre)} · RUC ${esc(d.proveedor_ruc)} · precios ${d.precios_sin_igv ? "sin" : "CON"} IGV</div>`
        : `<div class="nota">Remitente: ${esc(d.remitente_nombre)} · RUC ${esc(d.remitente_ruc)}</div>`
    }
    <div class="nota">Amarillo = campo dudoso. Nada se guarda hasta que confirmes.</div>
    <div class="obs"></div>
    <div class="acciones">
      <button type="button" class="primario" data-a="confirmar">Confirmar y guardar</button>
      <button type="button" class="secundario-verde" data-a="excel">Descargar Excel</button>
      ${esOC ? "" : '<button type="button" class="secundario-verde" data-a="revisar">Volver a revisar</button>'}
    </div>`
  );

  const leer = () => {
    const out = { ...d };
    caja.querySelectorAll("tr.cab input").forEach((i) => (out[i.dataset.k] = i.value.trim()));
    out.items = [...caja.querySelectorAll("tr.it")].map((tr, n) => {
      const it = { ...d.items[n] };
      tr.querySelectorAll("input").forEach(
        (i) => (it[i.dataset.k] = ["cantidad", "precio"].includes(i.dataset.k) ? parseFloat(i.value) || 0 : i.value.trim())
      );
      return it;
    });
    return out;
  };

  const pintarObs = (lista) => {
    caja.querySelector(".obs").innerHTML = lista.length
      ? "<b>Revisión de datos de la guía</b><br>" +
        lista
          .map(
            (o) =>
              `<div class="obs-${o.nivel}">${esc(o.nivel)} · ${esc(o.control)}: <span style="font-weight:normal">${esc(o.detalle)}</span></div>`
          )
          .join("")
      : esOC
      ? ""
      : "<b>Revisión de datos de la guía:</b> sin observaciones.";
  };
  if (!esOC) pintarObs(obs);

  caja.addEventListener("click", async (e) => {
    const a = e.target.dataset.a;
    if (!a) return;
    try {
      if (a === "revisar") pintarObs((await post("/api/pdf/revisar", leer())).observaciones);
      if (a === "excel") {
        const r = await fetch("/api/pdf/excel", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(leer()),
        });
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        const l = document.createElement("a");
        l.href = url;
        l.download = (r.headers.get("Content-Disposition") || "").split('filename="')[1]?.replace('"', "") || "documento.xlsx";
        l.click();
      }
      if (a === "confirmar") await confirmar(leer(), false);
    } catch (err) {
      burbuja("sistema", "⚠ " + esc(err.message));
    }
  });

  async function confirmar(datos, forzar) {
    try {
      const r = await post("/api/pdf/confirmar", { datos, forzar });
      burbuja("sistema", "✔ " + esc(r.mensaje));
      caja.querySelector(".acciones button[data-a=confirmar]").disabled = true;
    } catch (err) {
      if (err.estado === 409 && err.cuerpo.requiere_confirmacion) {
        pintarObs(err.cuerpo.observaciones);
        if (confirm("La guía tiene ERRORES. ¿Guardar de todas formas? (queda registrado en la bitácora)")) {
          await confirmar(datos, true);
        }
      } else throw err;
    }
  }
}

// ---------- Acciones manuales ----------
const dlgMan = $("#dlg-manual");
$("#btn-manual").addEventListener("click", () => dlgMan.showModal());
dlgMan.addEventListener("click", async (e) => {
  const a = e.target.dataset.accion;
  if (!a) return;
  const v = (id) => $("#" + id).value.trim();
  try {
    let r;
    if (a === "reprogramar")
      r = await post("/api/reprogramaciones", {
        oc: v("rp-oc"),
        fecha_nueva: v("rp-fecha"),
        acordado_por: v("rp-por"),
        motivo: v("rp-motivo"),
      });
    if (a === "compra")
      r = await post("/api/compras", {
        proveedor: v("cp-prov"),
        producto: v("cp-prod").split(" — ")[0],
        cantidad: v("cp-cant"),
        fecha_prometida: v("cp-fecha"),
      });
    if (a === "recepcion") r = await post("/api/compras/recepcion", { id_compra: v("rc-id"), fecha: v("rc-fecha") });
    if (a === "simular") r = await post("/api/simulador_ventas", { oc: v("sv-oc"), fecha_nueva: v("sv-fecha") });
    burbuja("sistema", "✔ " + esc(r.mensaje));
    dlgMan.close();
  } catch (err) {
    alert(err.message);
  }
});

// ---------- Estado inicial ----------
(async () => {
  try {
    const s = await api("/api/estado");
    $("#estado").innerHTML = `Hoy: <strong>${s.hoy}${s.fecha_simulada ? " (sim.)" : ""}</strong> · Pedidos: ${s.pedidos} · Productos: ${s.productos} · WA: ${s.whatsapp} · Gemini: <span class="rol">${s.gemini ? "activo" : "sin clave"}</span>`;
    burbuja(
      "bot",
      `Hola 👋 Soy el asistente de Logística de SEGCAL. Usa los botones rápidos o escríbeme tu consulta.<div class="nota">${
        s.pedidos === 0 ? "⚠ La base está vacía: carga los datos con el seed (ver LEEME). " : ""
      }Todo lo que guarde lo confirmas tú antes.</div>`
    );
  } catch {
    $("#estado").textContent = "Sin conexión con el servidor";
    burbuja("sistema", "⚠ No hay conexión con el backend.");
  }
})();
