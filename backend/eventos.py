"""Eventos entre agentes (propuesta 5.6). Formato fijo + confirmación de recepción + sin duplicados."""
import json

from . import alertas, datos, reglas
from .basedatos import anotar


def registrar_reprogramacion(conn, id_orden, fecha_nueva, acordado_por, motivo, origen="manual", id_evento=None, fecha_acuerdo=None):
    """Guarda una reprogramación como registro nuevo (sin borrar nada) y cancela las alertas pendientes del pedido."""
    conn.execute(
        """INSERT INTO reprogramaciones (id_orden, fecha_nueva, acordado_por, fecha_acuerdo, motivo, origen, id_evento)
           VALUES (%s,%s,%s,COALESCE(%s, now()),%s,%s,%s)""",
        (id_orden, reglas.a_fecha(fecha_nueva), acordado_por, fecha_acuerdo, motivo, origen, id_evento),
    )
    alertas.cancelar_alertas_pedido(conn, id_orden)
    anotar(conn, "reprogramar", f"{id_orden} -> {reglas.f(reglas.a_fecha(fecha_nueva))} ({origen}) por {acordado_por}")


def procesar_evento(conn, ev: dict) -> dict:
    """Valida, aplica y registra un evento entrante. Devuelve {estado, mensaje}."""
    for campo in ("id_evento", "tipo", "origen", "contenido"):
        if not ev.get(campo):
            return {"estado": "rechazado", "mensaje": f"Falta el campo «{campo}»."}
    previo = conn.execute("SELECT estado FROM eventos WHERE id_evento=%s", (ev["id_evento"],)).fetchone()
    if previo:
        return {"estado": "duplicado", "mensaje": f"El evento ya fue recibido ({previo['estado']}). No se aplica otra vez."}

    c = ev["contenido"]
    estado, mensaje = "procesado", ""
    try:
        id_orden = datos.resolver_orden(conn, str(c.get("id_orden", "")))
        if not id_orden:
            raise ValueError(f"La orden «{c.get('id_orden')}» no existe.")
        if ev["tipo"] == "pedido_reprogramado":
            registrar_reprogramacion(conn, id_orden, c["fecha_nueva"], c.get("acordado_por"), c.get("motivo"),
                                     origen=f"agente de {ev['origen']}", id_evento=ev["id_evento"],
                                     fecha_acuerdo=c.get("fecha_acuerdo"))
            mensaje = f"{ev['origen'].capitalize()} reprogramó la OC {id_orden} al {reglas.f(reglas.a_fecha(c['fecha_nueva']))}. Agenda actualizada."
        elif ev["tipo"] == "pedido_modificado":
            nuevos = c.get("items") or []
            if not nuevos:
                raise ValueError("El evento no trae artículos.")
            conn.execute("DELETE FROM pedido_items WHERE id_orden=%s", (id_orden,))
            for i in nuevos:
                conn.execute(
                    "INSERT INTO pedido_items (id_orden, id_producto, descripcion, cantidad, unidad, precio) VALUES (%s,%s,%s,%s,%s,%s)",
                    (id_orden, i["id_producto"], i["descripcion"], i["cantidad"], i.get("unidad"), i.get("precio")),
                )
            alertas.cancelar_alertas_pedido(conn, id_orden)
            anotar(conn, "pedido_modificado", f"{id_orden}: {len(nuevos)} artículos (origen {ev['origen']})")
            mensaje = f"{ev['origen'].capitalize()} modificó la OC {id_orden}. Saldo y alertas recalculados."
        else:
            raise ValueError(f"Tipo de evento no soportado: {ev['tipo']}")
    except Exception as e:  # noqa: BLE001
        estado, mensaje = "rechazado", str(e)

    conn.execute(
        """INSERT INTO eventos (id_evento, tipo, origen, destino, contenido, estado, detalle)
           VALUES (%s,%s,%s,'logistica',%s::jsonb,%s,%s)""",
        (ev["id_evento"], ev["tipo"], ev["origen"], json.dumps(c), estado, mensaje),
    )
    anotar(conn, f"evento_{estado}", f"{ev['tipo']} {ev['id_evento']}: {mensaje}", usuario=ev["origen"])
    return {"estado": estado, "mensaje": mensaje}
