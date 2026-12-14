# Reglas del proyecto (Agente de Logística, SEGCAL, curso GE703)

- SmartClic sigue siendo el sistema oficial. El agente registra salidas de inventario SOLO por despachos manuales (tabla movimientos_inventario). Las guías cargadas por PDF NO descuentan stock, porque el inventario de SmartClic ya las refleja. El agente no emite guías oficiales: las que genera son internas y se marcan como tales.
- Reglas de negocio en código (backend/reglas.py), sin IA. Gemini solo lee PDFs y conversa.
- Las herramientas de Gemini (backend/herramientas.py, lista HERRAMIENTAS) son de SOLO LECTURA.
  Toda escritura va en endpoints con confirmación explícita y se anota en la bitácora (basedatos.anotar).
- Clave de producto = (id_producto, descripcion), porque los ID se repiten.
- El ID de orden lo calcula el código (reglas.construir_id_orden), nunca la IA.
- Estados y saldos se CALCULAN, no se guardan.
- Cambios de base de datos: solo aditivos, con ALTER TABLE ... ADD COLUMN IF NOT EXISTS en db/schema.sql.
  No usar `db.seed --reset` para probar (borra compras_proveedor).
- No cambiar firmas de funciones existentes. Preferir agregar funciones nuevas.
- Antes y después de cada cambio: `python -m pytest -q tests` debe pasar. Toda regla nueva lleva test.
- Mensajes y textos de interfaz en español; fechas dd/mm/aaaa.
