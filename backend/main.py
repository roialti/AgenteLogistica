"""Backend FastAPI: sirve el chat HTML y la API. Se corre con un solo comando."""
import json
import logging
from contextlib import asynccontextmanager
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
    if nombre == "pedido":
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


@app.post("/api/pdf/excel")
def pdf_excel(d: dict = Body(...)):
    if d.get("tipo") == "oc":
        datos_xlsx, nombre = excel.excel_oc(d), f"Orden_Compra_{d.get('id_orden') or 'sin_id'}.xlsx"
    elif d.get("tipo") == "guia":
        datos_xlsx, nombre = excel.excel_guia(d), f"Guia_Remision_{d.get('id_guia') or 'sin_id'}.xlsx"
    else:
        raise HTTPException(400, "Tipo de documento desconocido.")
    return Response(datos_xlsx, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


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
            conn.execute(
                """INSERT INTO compras_proveedor (fecha_compra, ruc_proveedor, id_producto, descripcion, cantidad, fecha_prometida)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (fc, prov[0]["ruc"], r["id_producto"], r["descripcion"], float(c.get("cantidad", 0)), fp))
            anotar(conn, "registrar_compra", f"{prov[0]['nombre']} · {r['id_producto']} x{c.get('cantidad')} · prometida {fp}")
        return {"mensaje": f"Compra registrada a {prov[0]['nombre']}: {r['descripcion']}, llega ~{reglas.f(fp)}."}
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))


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
