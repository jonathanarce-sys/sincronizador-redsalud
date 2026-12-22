import os
import re
import json
import base64
import time
import requests
import gspread
from datetime import datetime, timedelta
from google.oauth2.service_account import Credentials

# ==========================================
# 1. CONFIGURACIÓN Y CONSTANTES
# ==========================================
SPREADSHEET_ID_MAESTRA = "1Lpuc3XXjss5QAhlmz7cuYUMmqlto7yLVpe_up8Yr6Ek".strip()
SPREADSHEET_ID_CONTRATOS = "1kiOFcktRWHexAOzCwLqPMzu1py0mGlANmvNogFCDbRE".strip()
NOMBRE_HOJA_CONTRATOS = "consolidado"
HOJA_ORIGEN = "Sheet1"
HOJA_REPORTE = "Reporte_Consumo_OC"
HOJA_INSUMO_OC = "RAW_OC_MP"

MP_OC_API_URL = "https://api.mercadopublico.cl/servicios/v1/publico/ordenesdecompra.json"

# Cantidad de días hacia atrás para consultar nuevas OCs en Mercado Público
DIAS_ATRAS = 7

TICKET_MERCADOPUBLICO = (
    os.environ.get("MERCADOPUBLICO_TICKET") or
    os.environ.get("MERCADO_PUBLICO_TICKET") or
    os.environ.get("TICKET_MERCADOPUBLICO") or
    os.environ.get("MP_TICKET") or
    os.environ.get("TICKET_MP") or
    os.environ.get("API_TICKET_MP") or
    ""
).strip()

SESSION = requests.Session()


# ==========================================
# 2. AUTENTICACIÓN GOOGLE SHEETS
# ==========================================
def obtener_cliente_gspread():
    posibles = (
        "GCP_JSON_BASE64", "GCP_SERVICE_ACCOUNT", "GCP_SA_KEY",
        "GOOGLE_CREDENTIALS", "GCP_JSON", "GCP_CREDENTIALS"
    )
    val = next((os.environ[k].strip() for k in posibles if k in os.environ and os.environ[k].strip()), None)
    if not val:
        raise ValueError("Sin credenciales GCP en las variables de entorno.")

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
# 3. UTILIDADES
# ==========================================
def limpiar_codigo(val):
    s = str(val or "").strip().upper()
    m = re.search(r"\b\d{3,8}-\d{1,5}-[A-Z0-9]+\b", s)
    return m.group(0) if m else ""


def a_numero(val):
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace("$", "").replace(" ", "")
    # Manejo de formato chileno (1.234.567 o 1.234,56)
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "." in s and len(s.split(".")[-1]) == 3:
        s = s.replace(".", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except Exception:
        return 0.0


def consultar_ocs_por_fecha(fecha_ddmmaaaa, ticket):
    params = {"fecha": fecha_ddmmaaaa, "ticket": ticket}
    try:
        resp = SESSION.get(MP_OC_API_URL, params=params, timeout=45)
        if resp.status_code != 200:
            print(f"  [Fecha {fecha_ddmmaaaa}] HTTP {resp.status_code}", flush=True)
            return []
        data = resp.json()
        return data.get("Listado") or []
    except Exception as e:
        print(f"  [Fecha {fecha_ddmmaaaa}] Error: {e}", flush=True)
        return []


def consultar_detalle_oc(codigo_oc, ticket):
    params = {"codigo": codigo_oc, "ticket": ticket}
    try:
        resp = SESSION.get(MP_OC_API_URL, params=params, timeout=30)
        if resp.status_code != 200:
            return None
        data = resp.json()
        listado = data.get("Listado") or []
        return listado[0] if listado else None
    except Exception as e:
        print(f"  [OC {codigo_oc}] Error: {e}", flush=True)
        return None


# ==========================================
# 4. PROCESO PRINCIPAL
# ==========================================
def main():
    client = obtener_cliente_gspread()
    ss_maestra = client.open_by_key(SPREADSHEET_ID_MAESTRA)

    # 1. Leer códigos de licitación desde Sheet1
    ws_origen = ss_maestra.worksheet(HOJA_ORIGEN)
    vals_origen = ws_origen.get_all_values()
    if not vals_origen:
        print(f"{HOJA_ORIGEN} está vacía.", flush=True)
        return

    headers_orig = [h.strip().lower() for h in vals_origen[0]]
    col_id = None
    for nombre in ("código proceso", "codigo proceso", "id licitación", "id licitacion"):
        if nombre in headers_orig:
            col_id = headers_orig.index(nombre)
            break
    if col_id is None:
        raise ValueError(f"No se encontró columna de código en {HOJA_ORIGEN}. Encabezados: {vals_origen[0]}")

    codigos_interes = set()
    for fila in vals_origen[1:]:
        cod = limpiar_codigo(fila[col_id] if col_id < len(fila) else "")
        if cod:
            codigos_interes.add(cod)

    print(f"Licitaciones cargadas desde {HOJA_ORIGEN}: {len(codigos_interes)}", flush=True)

    # 2. Leer hoja RAW_OC_MP (y asegurar encabezados)
    try:
        ws_raw = ss_maestra.worksheet(HOJA_INSUMO_OC)
    except gspread.WorksheetNotFound:
        ws_raw = ss_maestra.add_worksheet(title=HOJA_INSUMO_OC, rows=1000, cols=10)
        ws_raw.append_row([
            "Codigo_OC", "Codigo_Licitacion", "RUT_Proveedor",
            "Nombre_Proveedor", "Estado_OC", "Monto_Neto_CLP", "Fecha_Envio"
        ])

    vals_raw = ws_raw.get_all_values()
    if not vals_raw:
        ws_raw.append_row([
            "Codigo_OC", "Codigo_Licitacion", "RUT_Proveedor",
            "Nombre_Proveedor", "Estado_OC", "Monto_Neto_CLP", "Fecha_Envio"
        ])
        vals_raw = ws_raw.get_all_values()

    ocs_existentes = set()
    for fila in vals_raw[1:]:
        if fila and fila[0].strip():
            ocs_existentes.add(fila[0].strip().upper())

    print(f"OCs ya existentes en {HOJA_INSUMO_OC}: {len(ocs_existentes)}", flush=True)

    # 3. Consultar nuevas OCs en Mercado Público (si hay ticket configurado)
    nuevas_filas = []
    if TICKET_MERCADOPUBLICO:
        hoy = datetime.now()
        for i in range(DIAS_ATRAS):
            fecha_str = (hoy - timedelta(days=i)).strftime("%d%m%Y")
            print(f"Consultando OCs del día {fecha_str}...", flush=True)
            listado_dia = consultar_ocs_por_fecha(fecha_str, TICKET_MERCADOPUBLICO)
            print(f"  -> {len(listado_dia)} OCs encontradas.", flush=True)

            for oc_resumen in listado_dia:
                codigo_oc = str(oc_resumen.get("Codigo") or "").strip().upper()
                if not codigo_oc or codigo_oc in ocs_existentes:
                    continue

                detalle = consultar_detalle_oc(codigo_oc, TICKET_MERCADOPUBLICO)
                time.sleep(0.3)
                if not detalle:
                    continue

                cod_lic = limpiar_codigo(detalle.get("CodigoLicitacion") or "")
                if not cod_lic or cod_lic not in codigos_interes:
                    continue

                prov = detalle.get("Proveedor") or {}
                rut_prov = str(prov.get("RutSucursal") or "").strip()
                nom_prov = str(prov.get("Nombre") or "").strip()
                estado_oc = str(detalle.get("Estado") or "").strip()

                total_neto = detalle.get("TotalNeto")
                if total_neto is None:
                    total_neto = detalle.get("Total") or 0
                monto_neto_clp = round(a_numero(total_neto))

                fechas = detalle.get("Fechas") or {}
                fecha_envio = str(fechas.get("FechaEnvio") or "").strip()[:10]

                nuevas_filas.append([
                    codigo_oc,
                    cod_lic,
                    rut_prov,
                    nom_prov,
                    estado_oc,
                    monto_neto_clp,
                    fecha_envio,
                ])
                ocs_existentes.add(codigo_oc)

        if nuevas_filas:
            ws_raw.append_rows(nuevas_filas, value_input_option="USER_ENTERED")
            print(f"Se agregaron {len(nuevas_filas)} nuevas OCs en {HOJA_INSUMO_OC}.", flush=True)
        else:
            print("No se encontraron nuevas OCs para agregar en este barrido.", flush=True)
    else:
        print("AVISO: Sin Ticket de Mercado Público. Se recalculará el reporte solo con lo ya cargado en RAW_OC_MP.", flush=True)

    # 4. Recalcular consolidado en Reporte_Consumo_OC a partir de RAW_OC_MP
    vals_raw_act = ws_raw.get_all_values()
    consumo_por_lic = {}
    for fila in vals_raw_act[1:]:
        if len(fila) < 6:
            continue
        cod_oc = fila[0].strip()
        cod_lic = limpiar_codigo(fila[1])
        monto_neto = a_numero(fila[5])
        fecha_envio = fila[6].strip() if len(fila) > 6 else ""
        if not cod_lic:
            continue

        if cod_lic not in consumo_por_lic:
            consumo_por_lic[cod_lic] = {
                "cant_oc": 0,
                "monto_neto_total": 0.0,
                "ultima_fecha": "",
                "ocs": [],
            }
        consumo_por_lic[cod_lic]["cant_oc"] += 1
        consumo_por_lic[cod_lic]["monto_neto_total"] += monto_neto
        if fecha_envio and fecha_envio > consumo_por_lic[cod_lic]["ultima_fecha"]:
            consumo_por_lic[cod_lic]["ultima_fecha"] = fecha_envio
        if cod_oc and cod_oc not in consumo_por_lic[cod_lic]["ocs"]:
            consumo_por_lic[cod_lic]["ocs"].append(cod_oc)

    # Escribir resumen en Reporte_Consumo_OC
    try:
        ws_rep = ss_maestra.worksheet(HOJA_REPORTE)
    except gspread.WorksheetNotFound:
        ws_rep = ss_maestra.add_worksheet(title=HOJA_REPORTE, rows=1000, cols=10)

    filas_reporte = [[
        "Codigo_Licitacion", "Cantidad_OC", "Monto_Neto_Total_CLP",
        "Monto_IVA_CLP", "Monto_Bruto_CLP", "Ultima_Fecha_Envio", "Lista_OCs"
    ]]

    for cod_lic, d in sorted(consumo_por_lic.items()):
        neto = round(d["monto_neto_total"])
        iva = round(neto * 0.19)
        bruto = neto + iva
        filas_reporte.append([
            cod_lic,
            d["cant_oc"],
            neto,
            iva,
            bruto,
            d["ultima_fecha"],
            ", ".join(d["ocs"][:20]),
        ])

    ws_rep.clear()
    ws_rep.update(values=filas_reporte, range_name="A1", value_input_option="USER_ENTERED")
    print(f"Listo: {HOJA_REPORTE} actualizado con {len(consumo_por_lic)} licitaciones.", flush=True)


if __name__ == "__main__":
    main()
