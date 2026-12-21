import base64
import json
import os
import re
import time
import gspread
import requests
from google.oauth2.service_account import Credentials

# ==========================================
# CONFIGURACIÓN GENERAL
# ==========================================
SPREADSHEET_ID = "1Lpuc3XXjss5QAhlmz7cuYUMmqlto7yLVpe_up8Yr6Ek"
WORKSHEET_NAME = "Sheet1"

MP_API_URL = "https://api.mercadopublico.cl/servicios/v1/publico/licitaciones.json"
MAX_CONSULTAS_POR_RUN = 150  # Evita saturar la cuota diaria de Mercado Público

SESSION = requests.Session()


# ==========================================
# TICKET MERCADO PÚBLICO Y AUTENTICACIÓN GCP
# ==========================================
def obtener_ticket_mp():
    posibles = (
        "MERCADO_PUBLICO_TICKET", "MP_TICKET", "TICKET_MP",
        "MERCADOPUBLICO_TICKET", "TICKET_MERCADO_PUBLICO", "MP_API_KEY"
    )
    for k in posibles:
        v = os.environ.get(k, "").strip()
        if v:
            return v
    # Respaldo: buscar cualquier variable que contenga TICKET o MERCADO
    for k, v in os.environ.items():
        if ("TICKET" in k.upper() or "MERCADO" in k.upper()) and v.strip():
            return v.strip()
    raise ValueError("No se encontró el Ticket de la API de Mercado Público en las variables de entorno.")


def obtener_cliente_gspread():
    posibles = (
        "GCP_JSON_BASE64", "GCP_SERVICE_ACCOUNT", "GCP_SA_KEY",
        "GOOGLE_CREDENTIALS", "GCP_JSON", "GCP_CREDENTIALS"
    )
    val = next((os.environ[k].strip() for k in posibles if k in os.environ and os.environ[k].strip()), None)
    if not val:
        raise ValueError("Sin credenciales GCP en el entorno.")

    if val.startswith("{"):
        creds_dict = json.loads(val)
    else:
        cleaned = re.sub(r"\s+", "", val)
        pad = len(cleaned) % 4
        if pad:
            cleaned += "=" * (4 - pad)
        creds_dict = json.loads(base64.b64decode(cleaned).decode("utf-8"))

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    return gspread.authorize(Credentials.from_service_account_info(creds_dict, scopes=scopes))


# ==========================================
# UTILIDADES
# ==========================================
def limpiar_codigo(val):
    s = str(val or "").strip().upper()
    m = re.search(r"\b\d{3,8}-\d{1,5}-[A-Z0-9]+\b", s)
    return m.group(0) if m else ""


def es_licitacion(codigo, tipo_proceso=""):
    tp = str(tipo_proceso or "").strip().lower()
    if "compra ágil" in tp or "compra agil" in tp:
        return False
    if "licitación" in tp or "licitacion" in tp:
        return True
    if codigo.endswith("COT"):
        return False
    return bool(re.search(r"-(L1|LE|LP|LQ|LR|LS|CO|O1)\d{2}$", codigo))


def consultar_licitacion_mp(codigo, ticket):
    params = {"codigo": codigo, "ticket": ticket}
    try:
        resp = SESSION.get(MP_API_URL, params=params, timeout=30)
        if resp.status_code != 200:
            print(f"  [{codigo}] HTTP {resp.status_code}", flush=True)
            return None
        data = resp.json()
        listado = data.get("Listado") or []
        if not listado:
            return None
        item = listado[0]

        estado = str(item.get("Estado") or "").strip()
        adj = item.get("Adjudicacion") or {}
        nro_resolucion = str(adj.get("Numero") or "").strip() if isinstance(adj, dict) else ""

        proveedor = ""
        monto_adj = ""
        items_obj = item.get("Items") or {}
        lista_items = items_obj.get("Listado") if isinstance(items_obj, dict) else []
        if isinstance(lista_items, list):
            proveedores = []
            total_monto = 0.0
            for it in lista_items:
                adj_it = it.get("Adjudicacion") or {}
                if isinstance(adj_it, dict):
                    nom_prov = str(adj_it.get("NombreProveedor") or "").strip()
                    if nom_prov and nom_prov not in proveedores:
                        proveedores.append(nom_prov)
                    try:
                        cant = float(adj_it.get("Cantidad") or 0)
                        monto_u = float(adj_it.get("MontoUnitario") or 0)
                        total_monto += cant * monto_u
                    except Exception:
                        pass
            proveedor = "; ".join(proveedores[:3])
            if total_monto > 0:
                monto_adj = str(round(total_monto))

        link_ficha = f'=HYPERLINK("https://www.mercadopublico.cl/Procurement/Modules/RFB/DetailsAcquisition.aspx?idlicitacion={codigo}", "Abrir Ficha MP")'

        return {
            "estado": estado,
            "nro_resolucion": nro_resolucion,
            "proveedor": proveedor,
            "monto_adj": monto_adj,
            "link_ficha": link_ficha,
        }
    except Exception as e:
        print(f"  [{codigo}] Error: {e}", flush=True)
        return None


# ==========================================
# PROCESO PRINCIPAL
# ==========================================
def main():
    ticket = obtener_ticket_mp()
    client = obtener_cliente_gspread()
    ss = client.open_by_key(SPREADSHEET_ID)

    try:
        ws = ss.worksheet(WORKSHEET_NAME)
    except gspread.WorksheetNotFound:
        ws = ss.get_worksheet(0)
        print(f"AVISO: No se encontró '{WORKSHEET_NAME}'. Usando primera pestaña: '{ws.title}'", flush=True)

    valores = ws.get_all_values()
    if not valores:
        print("La hoja está vacía.", flush=True)
        return

    encabezados = [h.strip() for h in valores[0]]
    encabezados_low = [h.lower() for h in encabezados]

    col_id = None
    for nombre in ("código proceso", "codigo proceso", "id licitación", "id licitacion"):
        if nombre in encabezados_low:
            col_id = encabezados_low.index(nombre)
            break
    if col_id is None:
        raise ValueError(f"No se encontró columna de código. Encabezados: {encabezados}")

    col_tipo = encabezados_low.index("tipo proceso") if "tipo proceso" in encabezados_low else None

    # Asegurar columnas destino sin borrar nada existente
    def asegurar_col(nombre_col):
        low = nombre_col.lower()
        if low in encabezados_low:
            return encabezados_low.index(low), None
        idx = len(encabezados)
        encabezados.append(nombre_col)
        encabezados_low.append(low)
        return idx, {"range": gspread.utils.rowcol_to_a1(1, idx + 1), "values": [[nombre_col]]}

    columnas_def = [
        ("Link Ficha MP", "link_ficha"),
        ("Estado MP", "estado"),
        ("N° Resolución / Contrato MP", "nro_resolucion"),
        ("Proveedor Adjudicado MP", "proveedor"),
        ("Monto Adjudicado MP", "monto_adj"),
    ]

    indices = {}
    nuevos_headers = []
    for nombre_col, clave in columnas_def:
        idx, req = asegurar_col(nombre_col)
        indices[clave] = idx
        if req:
            nuevos_headers.append(req)

    if nuevos_headers:
        ws.batch_update(nuevos_headers, value_input_option="USER_ENTERED")
        print(f"Se crearon {len(nuevos_headers)} columnas nuevas en {ws.title}.", flush=True)

    # Identificar filas de licitaciones donde falte Estado MP o N° Resolución
    filas_pendientes = []
    for row_idx, fila in enumerate(valores[1:], start=2):
        cod = limpiar_codigo(fila[col_id] if col_id < len(fila) else "")
        tipo = fila[col_tipo] if (col_tipo is not None and col_tipo < len(fila)) else ""
        if not cod or not es_licitacion(cod, tipo):
            continue

        estado_actual = (fila[indices["estado"]] if indices["estado"] < len(fila) else "").strip()
        if not estado_actual:
            filas_pendientes.append((row_idx, cod, fila))

    print(f"Licitaciones pendientes de consulta en Mercado Público: {len(filas_pendientes)}", flush=True)
    lote = filas_pendientes[:MAX_CONSULTAS_POR_RUN]

    actualizaciones = []
    consultadas = 0
    cache = {}

    for row_idx, cod, fila in lote:
        if cod not in cache:
            info = consultar_licitacion_mp(cod, ticket)
            cache[cod] = info
            consultadas += 1
            time.sleep(0.6)  # Pausa amigable con la API pública
        else:
            info = cache[cod]

        if not info:
            continue

        for _, clave in columnas_def:
            c_idx = indices[clave]
            val_actual = (fila[c_idx] if c_idx < len(fila) else "").strip()
            val_nuevo = str(info.get(clave) or "").strip()
            if val_nuevo and not val_actual:
                actualizaciones.append({
                    "range": gspread.utils.rowcol_to_a1(row_idx, c_idx + 1),
                    "values": [[val_nuevo]],
                })

    for i in range(0, len(actualizaciones), 500):
        ws.batch_update(actualizaciones[i:i + 500], value_input_option="USER_ENTERED")

    print(f"Listo: {consultadas} licitaciones consultadas, {len(actualizaciones)} celdas actualizadas.", flush=True)


if __name__ == "__main__":
    main()
