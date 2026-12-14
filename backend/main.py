"""Backend FastAPI: sirve el chat HTML y la API. Se corre con un solo comando."""
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import alertas, config, datos, documentos, eventos, excel, gemini, herramientas, programador, reglas
from .basedatos import anotar, conexion, iniciar

logging.basicConfig(level=logging.INFO)
FRONT = Path(__file__).resolve().parent.parent / "frontend"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@asynccontextmanager
async def vida(app):
    iniciar()
    programador.iniciar()
    yield
    programador.detener()


app = FastAPI(title="Agente SIE – Logística (SEGCAL)", lifespan=vida)
app.mount("/static", StaticFiles(directory=FRONT), name="static")


@app.get("/")
def inicio():
    return FileResponse(FRONT / "index.html")


@app.get("/api/estado")
def estado():
    with conexion() as conn:
        inv = conn.execute("SELECT MIN(fecha_carga) AS f, COUNT(*) AS n FROM inventario").fetchone()
        n_ped = conn.execute("SELECT COUNT(*) AS n FROM pedidos").fetchone()["n"]
    return herramientas.limpiar({
        "hoy": config.hoy(), "fecha_simulada": bool(config.FECHA_SIMULADA), "whatsapp": config.WHATSAPP_MODO,
        "gemini": bool(config.GEMINI_API_KEY), "inventario_cargado": inv["f"], "productos": inv["n"], "pedidos": n_ped,
    })


# -------------------------------------------------------------------- chat
@app.post("/api/chat")
def chat(cuerpo: dict = Body(...)):
    mensaje = (cuerpo.get("mensaje") or "").strip()
    if not mensaje:
        raise HTTPException(400, "Mensaje vacío.")
    try:
        return {"respuesta": gemini.chat(mensaje, cuerpo.get("historial", []))}
    except RuntimeError as e:
        raise HTTPException(503, f"{e}. Los botones rápidos siguen funcionando sin Gemini.")
    except Exception as e:  # noqa: BLE001
        logging.exception("Error en el chat")
        raise HTTPException(502, f"Gemini no respondió ({e}). Usa los botones rápidos mientras tanto.")


# -------------------------------------------------------------------- tags
@app.get("/api/tag/{nombre}")
def tag(nombre: str, oc: str = "", producto: str = ""):
    fn = herramientas.TAGS.get(nombre)
    if not fn:
        raise HTTPException(404, "Tag desconocido.")
    if nombre in ("pedido", "plan_abastecimiento"):
        if not oc:
            raise HTTPException(400, "Falta el número de OC.")
        return fn(oc)
    if nombre == "producto":
        if not producto:
            raise HTTPException(400, "Falta el producto.")
        return fn(producto)
    return fn()


@app.get("/api/productos")
def productos(q: str = ""):
    with conexion() as conn:
        inv = datos.cargar_inventario(conn)
    return [f"{r['id_producto']} — {r['descripcion']}" for r in datos.buscar_inventario(inv, q, 15)]


# ------------------------------------------------------------ PDF -> tabla
@app.post("/api/pdf/leer")
async def pdf_leer(tipo: str = Form(...), archivo: UploadFile = File(...)):
    if tipo not in ("oc", "guia"):
        raise HTTPException(400, "El tipo debe ser 'oc' o 'guia'.")
    pdf = await archivo.read()
    if not pdf.startswith(b"%PDF"):
        raise HTTPException(400, "El archivo no parece un PDF.")
    try:
        raw = gemini.leer_pdf(tipo, pdf)
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    except Exception as e:  # noqa: BLE001
        logging.exception("Error leyendo PDF")
        raise HTTPException(502, f"Gemini no pudo leer el PDF ({e}).")
    d = documentos.normalizar_oc(raw) if tipo == "oc" else documentos.normalizar_guia(raw)
    obs = []
    if tipo == "guia":
        with conexion() as conn:
            obs = documentos.revisar_guia(conn, d)
    return {"datos": d, "observaciones": obs}


@app.post("/api/pdf/revisar")
def pdf_revisar(d: dict = Body(...)):
    """Vuelve a revisar una guía después de que la persona corrigió la tabla."""
    with conexion() as conn:
        return {"observaciones": documentos.revisar_guia(conn, d)}


@app.post("/api/pdf/confirmar")
def pdf_confirmar(cuerpo: dict = Body(...)):
    d, forzar = cuerpo.get("datos", {}), bool(cuerpo.get("forzar"))
    try:
        with conexion() as conn:
            if d.get("tipo") == "oc":
                return documentos.guardar_oc(conn, d)
            if d.get("tipo") == "guia":
                return documentos.guardar_guia(conn, d, forzar=forzar)
    except PermissionError as e:
        return JSONResponse(status_code=409, content={"requiere_confirmacion": True, "observaciones": json.loads(str(e))})
    except ValueError as e:
        raise HTTPException(400, str(e))
    raise HTTPException(400, "Tipo de documento desconocido.")


def _datos_despacho(conn, id_orden):
    pedidos = datos.cargar_pedidos(conn, config.hoy())
    p = next((x for x in pedidos if x["id_orden"] == id_orden), None)
    if p is None:
        raise ValueError("La OC no existe.")
    inv = datos.cargar_inventario(conn)
    disponibilidad = datos.disponibilidad_pedido(p, pedidos, inv)
    saldos = {(str(s["id_producto"]).strip(), reglas.normalizar(s["descripcion"])): s["saldo"] for s in p["saldo"]}
    return p, inv, saldos, disponibilidad


@app.post("/api/despachos/preparar")
def preparar_despacho(c: dict = Body(...)):
    with conexion() as conn:
        id_orden = datos.resolver_orden(conn, c.get("oc", ""))
        if not id_orden:
            raise HTTPException(404, "La OC no existe.")
        p, inv, _saldos, disponibilidad = _datos_despacho(conn, id_orden)
    filas = []
    for s in p["saldo"]:
        clave = (str(s["id_producto"]).strip(), reglas.normalizar(s["descripcion"]))
        disp = disponibilidad.get(clave)
        cantidad = reglas.cantidad_despachable(s["saldo"], disp)
        filas.append({"id_producto": s["id_producto"], "descripcion": s["descripcion"], "saldo": s["saldo"],
                      "disponible": disp, "cantidad_propuesta": cantidad,
                      "nota": "Sin stock: coordinar abastecimiento" if not disp else None,
                      "requiere_abastecimiento": cantidad < s["saldo"]})
    return {"oc": id_orden, "items": filas}


@app.post("/api/despachos/confirmar")
def confirmar_despacho(c: dict = Body(...)):
    try:
        with conexion() as conn:
            id_orden = datos.resolver_orden(conn, c.get("oc", ""))
            if not id_orden:
                raise ValueError("La OC no existe.")
            # Serializa despachos concurrentes de la misma OC antes de recalcular saldo y stock.
            conn.execute("SELECT id_orden FROM pedidos WHERE id_orden=%s FOR UPDATE", (id_orden,))
            p, inv, saldos, disponibilidad = _datos_despacho(conn, id_orden)
            items = c.get("items") or []
            if not items:
                raise ValueError("El despacho debe incluir al menos un artículo.")
            reglas.validar_despacho(items, saldos, disponibilidad)
            numero = id_orden.rsplit("-", 1)[-1].lstrip("0") or "0"
            prefijo = f"MAN-{numero}-"
            existentes = conn.execute("SELECT id_guia FROM guias WHERE id_guia LIKE %s", (prefijo + "%",)).fetchall()
            usados = {int(x["id_guia"][len(prefijo):]) for x in existentes if x["id_guia"][len(prefijo):].isdigit()}
            id_guia = c.get("id_guia") or f"{prefijo}{next(n for n in range(1, len(usados) + 2) if n not in usados)}"
            if c.get("id_guia") and conn.execute("SELECT 1 FROM guias WHERE id_guia=%s", (id_guia,)).fetchone():
                raise ValueError("La guía indicada ya existe.")
            fecha = reglas.a_fecha(c.get("fecha_traslado")) or config.hoy()
            guia = {"tipo": "guia", "id_guia": id_guia, "id_orden": id_orden, "fecha_traslado": fecha,
                    "placa": c.get("placa"), "conductor": c.get("conductor"), "cliente_ruc": p.get("cliente_ruc"),
                    "cliente_nombre": p.get("cliente_nombre"), "origen": "manual",
                    "items": [{**i, "unidad": None} for i in items]}
            documentos.guardar_guia(conn, guia, forzar=bool(c.get("forzar")))
            usuario = c.get("usuario") or "logistica"
            for i in items:
                fila_inv = reglas.producto_exacto(i["id_producto"], i["descripcion"], inv)
                if fila_inv is None:
                    raise ValueError(f"No hay datos de inventario para {i['id_producto']} {i['descripcion']}.")
                cur = conn.execute("UPDATE inventario SET stock_actual=stock_actual-%s WHERE id_producto=%s AND descripcion=%s AND stock_actual >= %s",
                                   (i["cantidad"], fila_inv["id_producto"], fila_inv["descripcion"], i["cantidad"]))
                if cur.rowcount != 1:
                    raise ValueError("El inventario cambió o no hay stock suficiente; vuelve a preparar el despacho.")
                conn.execute("INSERT INTO movimientos_inventario (id_producto,descripcion,cantidad,tipo,id_orden,id_guia,usuario) VALUES (%s,%s,%s,'salida_despacho_manual',%s,%s,%s)",
                             (fila_inv["id_producto"], fila_inv["descripcion"], i["cantidad"], id_orden, id_guia, usuario))
            anotar(conn, "despacho_manual", f"{id_guia} -> {id_orden} · {len(items)} artículos", usuario)
            actualizado = next(x for x in datos.cargar_pedidos(conn, config.hoy()) if x["id_orden"] == id_orden)
            return {"id_guia": id_guia, "estado": actualizado["estado"], "saldo": actualizado["saldo"],
                    "saldo_pendiente": actualizado["saldo_total"] > 0}
    except PermissionError as e:
        return JSONResponse(status_code=409, content={"requiere_confirmacion": True, "observaciones": json.loads(str(e))})
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/pdf/excel")
def pdf_excel(d: dict = Body(...)):
    if d.get("tipo") == "oc":
        datos_xlsx, nombre = excel.excel_oc(d), f"Orden_Compra_{d.get('id_orden') or 'sin_id'}.xlsx"
    elif d.get("tipo") == "guia":
        datos_xlsx, nombre = excel.excel_guia(d), f"Guia_Remision_{d.get('id_guia') or 'sin_id'}.xlsx"
    else:
        raise HTTPException(400, "Tipo de documento desconocido.")
    return Response(datos_xlsx, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@app.get("/api/despachos/{id_guia}/excel")
def despacho_excel(id_guia: str):
    with conexion() as conn:
        guia = conn.execute("SELECT * FROM guias WHERE id_guia=%s", (id_guia,)).fetchone()
        if not guia:
            raise HTTPException(404, "La guía no existe.")
        guia["items"] = conn.execute("SELECT id_producto, descripcion, cantidad, unidad FROM guia_items WHERE id_guia=%s ORDER BY id", (id_guia,)).fetchall()
    datos_xlsx = excel.excel_guia(guia)
    return Response(datos_xlsx, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="Guia_Remision_{id_guia}.xlsx"'})


# ------------------------------------------------------------------ alertas
@app.post("/api/alertas/revisar")
def revisar_alertas():
    with conexion() as conn:
        r = alertas.revisar(conn, config.hoy())
    return herramientas.limpiar(r)


# ---------------------------------------------- escrituras manuales (confirmadas)
@app.post("/api/reprogramaciones")
def reprogramar(c: dict = Body(...)):
    try:
        with conexion() as conn:
            id_orden = datos.resolver_orden(conn, c.get("oc", ""))
            if not id_orden:
                raise ValueError("La OC no existe.")
            if not reglas.a_fecha(c.get("fecha_nueva")):
                raise ValueError("Fecha nueva inválida (AAAA-MM-DD).")
            eventos.registrar_reprogramacion(conn, id_orden, c["fecha_nueva"], c.get("acordado_por") or "Logística",
                                             c.get("motivo"), origen="manual")
        return {"mensaje": f"OC {id_orden} reprogramada al {reglas.f(reglas.a_fecha(c['fecha_nueva']))}."}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/compras")
def registrar_compra(c: dict = Body(...)):
    try:
        with conexion() as conn:
            inv = datos.cargar_inventario(conn)
            if c.get("id_producto") is not None and c.get("descripcion") is not None:
                exacto = reglas.producto_exacto(c.get("id_producto"), c.get("descripcion"), inv)
                hallados = [exacto] if exacto else []
            else:
                hallados = datos.buscar_inventario(inv, c.get("producto", ""), 5)
            if len(hallados) != 1:
                raise ValueError("Precisa el producto: " + ("no hay coincidencias." if not hallados else
                                 "coincide con " + "; ".join(f"{r['id_producto']} {r['descripcion']}" for r in hallados)))
            q = c.get("proveedor", "").strip()
            prov = conn.execute("SELECT * FROM proveedores WHERE ruc=%s OR nombre ILIKE %s LIMIT 2", (q, f"%{q}%")).fetchall()
            if len(prov) != 1:
                raise ValueError("Precisa el proveedor (RUC o nombre único).")
            r = hallados[0]
            fc = reglas.a_fecha(c.get("fecha_compra")) or config.hoy()
            fp = reglas.a_fecha(c.get("fecha_prometida"))
            if not fp:
                raise ValueError("Falta la fecha prometida (AAAA-MM-DD).")
            oc_id = datos.resolver_orden(conn, c.get("oc", "")) if c.get("oc") else None
            if c.get("oc") and not oc_id:
                raise ValueError("La OC indicada no existe.")
            conn.execute(
                """INSERT INTO compras_proveedor (fecha_compra, ruc_proveedor, id_producto, descripcion, cantidad, fecha_prometida, id_orden)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (fc, prov[0]["ruc"], r["id_producto"], r["descripcion"], float(c.get("cantidad", 0)), fp, oc_id))
            anotar(conn, "registrar_compra", f"{prov[0]['nombre']} · {r['id_producto']} x{c.get('cantidad')} · prometida {fp}")
        return {"mensaje": f"Compra registrada a {prov[0]['nombre']}: {r['descripcion']}, llega ~{reglas.f(fp)}."}
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/abastecimiento/avisar_ventas")
def avisar_ventas(c: dict = Body(...)):
    import hashlib
    oc = c.get("oc", "")
    plan = herramientas.plan_abastecimiento(oc)
    if plan["titulo"] == "Pedido no encontrado":
        raise HTTPException(404, plan.get("nota", "OC no encontrada."))
    with conexion() as conn:
        id_orden = datos.resolver_orden(conn, oc)
        pedidos = datos.cargar_pedidos(conn, config.hoy())
        p = next(x for x in pedidos if x["id_orden"] == id_orden)
        propuesta_txt = plan.get("resumen", {}).get("Fecha más temprana de pedido completo")
        propuesta = reglas.a_fecha(propuesta_txt)
        if propuesta is None and propuesta_txt:
            try:
                propuesta = datetime.strptime(str(propuesta_txt), "%d/%m/%Y").date()
            except ValueError:
                pass
        if not reglas.fecha_posterior_a_entrega(propuesta, p["fecha_vigente"]):
            return {"estado": "sin_riesgo", "mensaje": "Ningún artículo está en riesgo para la fecha vigente; no se generó aviso."}
        tabla_plan = (plan.get("tablas") or [{}])[0]
        filas_plan = {}
        for fila in tabla_plan.get("filas", []):
            try:
                faltante = float(fila[5])
            except (TypeError, ValueError):
                continue
            if faltante > 0:
                clave = (str(fila[0]).strip(), reglas.normalizar(fila[1]))
                filas_plan[clave] = faltante
        items = [{"id_producto": fila[0], "descripcion": fila[1], "faltante": faltante}
                 for clave, faltante in filas_plan.items()
                 for fila in tabla_plan.get("filas", [])
                 if (str(fila[0]).strip(), reglas.normalizar(fila[1])) == clave]
        fecha_propuesta = propuesta or config.hoy()
        fecha_txt = fecha_propuesta.isoformat()
        digest = hashlib.sha256(f"{id_orden}|{fecha_txt}".encode()).hexdigest()[:16]
        id_evento = f"abast-{digest}"
        contenido = {"id_orden": id_orden, "fecha_mas_temprana_posible": fecha_txt, "articulos_faltantes": items}
        cur = conn.execute("""INSERT INTO eventos (id_evento,tipo,origen,destino,contenido)
                        VALUES (%s,'entrega_en_riesgo','logistica','ventas',%s::jsonb) ON CONFLICT DO NOTHING""",
                     (id_evento, json.dumps(contenido)))
        ya_existia = cur.rowcount == 0
        if ya_existia:
            evento_guardado = conn.execute("SELECT contenido FROM eventos WHERE id_evento=%s", (id_evento,)).fetchone()
            contenido = evento_guardado["contenido"]
            if isinstance(contenido, str):
                contenido = json.loads(contenido)
            items = contenido.get("articulos_faltantes", [])
            id_orden = contenido.get("id_orden", id_orden)
            fecha_propuesta = reglas.a_fecha(contenido.get("fecha_mas_temprana_posible")) or fecha_propuesta
        anotar(conn, "avisar_ventas_abastecimiento", f"{id_orden} propuesta {fecha_txt}; evento {id_evento}" + (" (ya existía)" if ya_existia else ""))
    articulos_tardios = []
    for articulo in items:
        fila = next((f for f in tabla_plan.get("filas", [])
                     if str(f[0]).strip() == str(articulo["id_producto"]).strip()
                     and reglas.normalizar(f[1]) == reglas.normalizar(articulo["descripcion"])), None)
        if not fila or not fila[8] or fila[8] == "—":
            continue
        llegada = reglas.a_fecha(fila[8])
        if llegada is None:
            try:
                llegada = datetime.strptime(str(fila[8]), "%d/%m/%Y").date()
            except ValueError:
                continue
        if llegada > p["fecha_vigente"]:
            articulos_tardios.append({**articulo, "fecha_llegada": llegada})
    texto = (f"La OC {id_orden} tiene artículos pendientes. La fecha más temprana estimada para completar la entrega es {reglas.f(fecha_propuesta)}. "
             f"Artículos que llegarían después de la entrega: {reglas.texto_articulos_faltantes(articulos_tardios)}.")
    return {"estado": "existente" if ya_existia else "registrado", "mensaje": "El evento ya existía." if ya_existia else "Evento registrado para Ventas.", "texto": texto, "id_evento": id_evento}


@app.post("/api/compras/recepcion")
def recibir_compra(c: dict = Body(...)):
    with conexion() as conn:
        cur = conn.execute("UPDATE compras_proveedor SET fecha_recepcion=%s WHERE id_compra=%s AND fecha_recepcion IS NULL",
                           (reglas.a_fecha(c.get("fecha")) or config.hoy(), c.get("id_compra")))
        if cur.rowcount == 0:
            raise HTTPException(400, "Compra no encontrada o ya recibida.")
        anotar(conn, "recepcion_compra", f"compra {c.get('id_compra')}")
    return {"mensaje": "Recepción registrada."}


# -------------------------------------------------------------- contingencia
@app.get("/api/contingencia/descargar")
def contingencia():
    with conexion() as conn:
        pedidos = [p for p in datos.cargar_pedidos(conn, config.hoy()) if p["estado"] != reglas.ESTADO_COMPLETO]
        anotar(conn, "contingencia", f"{len(pedidos)} pedidos")
    nombre = f"Contingencia_{config.hoy().isoformat()}.xlsx"
    return Response(excel.excel_contingencia(pedidos, config.ahora()), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


# ------------------------------------------------------- orquestación (5.6)
@app.post("/eventos")
def recibir_evento(ev: dict = Body(...)):
    """Recibe un evento de otro agente (p. ej. Ventas -> pedido_reprogramado)."""
    with conexion() as conn:
        return eventos.procesar_evento(conn, ev)


@app.get("/eventos/salida")
def eventos_salida(destino: str = "ventas", solo_pendientes: bool = True):
    """Eventos que Logística emite (entrega_en_riesgo, pedido_despachado). Cómo se transportan está [PENDIENTE]."""
    with conexion() as conn:
        filas = conn.execute(
            "SELECT * FROM eventos WHERE origen='logistica' AND destino=%s" + (" AND estado='pendiente'" if solo_pendientes else "")
            + " ORDER BY fecha_hora", (destino,)).fetchall()
    return herramientas.limpiar(filas)


@app.post("/eventos/salida/{id_evento}/confirmar")
def confirmar_salida(id_evento: str):
    """El receptor confirma que recibió el evento."""
    with conexion() as conn:
        cur = conn.execute("UPDATE eventos SET estado='procesado' WHERE id_evento=%s AND origen='logistica'", (id_evento,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Evento no encontrado.")
    return {"estado": "procesado"}


@app.get("/consulta_disponibilidad")
def api_disponibilidad(articulo: str, cantidad: int, fecha_deseada: str = ""):
    return herramientas.consulta_disponibilidad(articulo, cantidad, fecha_deseada)


@app.post("/api/simulador_ventas")
def simulador_ventas(c: dict = Body(...)):
    """Simulador de Ventas para la demo: envía un `pedido_reprogramado` a este mismo agente."""
    import uuid

    ev = {"id_evento": f"sim-{uuid.uuid4().hex[:10]}", "tipo": "pedido_reprogramado", "origen": "ventas",
          "contenido": {"id_orden": c.get("oc", ""), "fecha_nueva": c.get("fecha_nueva", ""),
                        "acordado_por": "Ventas (simulado)", "motivo": c.get("motivo") or "Falta de stock"}}
    with conexion() as conn:
        return eventos.procesar_evento(conn, ev)
