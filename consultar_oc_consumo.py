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
HOJA_REPORTE = "Reporte_Consumo_OC"
HOJA_INSUMO_OC = "RAW_OC_MP"

MP_OC_API_URL = "https://api.mercadopublico.cl/servicios/v1/publico/ordenesdecompra.json"

# Para no demorar tanto en cada ejecución, consulta el último día (o 2)
DIAS_ATRAS = 1
LOTE_GUARDADO = 20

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


def obtener_prefijo_organismo(codigo):
    if not codigo or "-" not in codigo:
        return ""
    return codigo.split("-")[0].strip()


def a_numero(val):
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace("$", "").replace(" ", "")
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
    except Exception:
        return None


def calcular_estado_contrato(pct_consumo, cant_oc):
    if cant_oc == 0:
        return "Sin OCs emitidas"
    if pct_consumo >= 1.0:
        return "Presupuesto agotado / Sobregiro"
    if pct_consumo >= 0.8:
        return "Alto consumo (>=80%)"
    if pct_consumo >= 0.5:
        return "En ejecución (50%-79%)"
    return "En ejecución (<50%)"


# ==========================================
# 4. PROCESO PRINCIPAL
# ==========================================
def main():
    client = obtener_cliente_gspread()
    ss_maestra = client.open_by_key(SPREADSHEET_ID_MAESTRA)

    # 1. Leer Reporte_Consumo_OC (preservando columnas A a G)
    ws_rep = ss_maestra.worksheet(HOJA_REPORTE)
    vals_rep = ws_rep.get_all_values()
    if not vals_rep:
        print(f"{HOJA_REPORTE} está vacía.", flush=True)
        return

    codigos_interes = set()
    prefijos_organismos = set()
    for fila in vals_rep[1:]:
        cod = limpiar_codigo(fila[1] if len(fila) > 1 else "")  # Columna B: Código Proceso
        if cod:
            codigos_interes.add(cod)
            pref = obtener_prefijo_organismo(cod)
            if pref:
                prefijos_organismos.add(pref)

    print(
        f"Licitaciones en {HOJA_REPORTE}: {len(codigos_interes)} "
        f"| Organismos únicos: {len(prefijos_organismos)}",
        flush=True
    )

    # 2. Leer RAW_OC_MP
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

    # 3. Consultar nuevas OCs en Mercado Público (filtrando por prefijo de organismo)
    if TICKET_MERCADOPUBLICO and DIAS_ATRAS > 0:
        hoy = datetime.now()
        buffer_filas = []
        total_agregadas = 0

        for i in range(DIAS_ATRAS):
            fecha_str = (hoy - timedelta(days=i)).strftime("%d%m%Y")
            print(f"\nConsultando OCs del día {fecha_str}...", flush=True)
            listado_dia = consultar_ocs_por_fecha(fecha_str, TICKET_MERCADOPUBLICO)
            print(f"  -> {len(listado_dia)} OCs totales en el día.", flush=True)

            candidatas = []
            for oc_resumen in listado_dia:
                codigo_oc = str(oc_resumen.get("Codigo") or "").strip().upper()
                if not codigo_oc or codigo_oc in ocs_existentes:
                    continue
                if obtener_prefijo_organismo(codigo_oc) in prefijos_organismos:
                    candidatas.append(codigo_oc)

            print(f"  -> {len(candidatas)} OCs coinciden con tus organismos. Consultando detalle...", flush=True)

            for idx, codigo_oc in enumerate(candidatas, start=1):
                if idx % 100 == 0:
                    print(f"     Progreso día {fecha_str}: {idx}/{len(candidatas)} revisadas...", flush=True)

                detalle = consultar_detalle_oc(codigo_oc, TICKET_MERCADOPUBLICO)
                time.sleep(0.25)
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

                buffer_filas.append([
                    codigo_oc,
                    cod_lic,
                    rut_prov,
                    nom_prov,
                    estado_oc,
                    monto_neto_clp,
                    fecha_envio,
                ])
                ocs_existentes.add(codigo_oc)

                if len(buffer_filas) >= LOTE_GUARDADO:
                    ws_raw.append_rows(buffer_filas, value_input_option="USER_ENTERED")
                    total_agregadas += len(buffer_filas)
                    print(f"     [Guardado] +{len(buffer_filas)} OCs en {HOJA_INSUMO_OC}", flush=True)
                    buffer_filas = []

        if buffer_filas:
            ws_raw.append_rows(buffer_filas, value_input_option="USER_ENTERED")
            total_agregadas += len(buffer_filas)

        print(f"Nuevas OCs agregadas a {HOJA_INSUMO_OC}: {total_agregadas}", flush=True)

    # 4. Cruzar RAW_OC_MP y actualizar columnas H a M en Reporte_Consumo_OC
    vals_raw_actualizado = ws_raw.get_all_values()
    consumo_por_lic = {}

    for fila in vals_raw_actualizado[1:]:
        if len(fila) < 6:
            continue
        cod_oc = fila[0].strip().upper()
        cod_lic = limpiar_codigo(fila[1])
        estado_oc = fila[4].strip() if len(fila) > 4 else ""
        monto_neto = a_numero(fila[5])
        if not cod_lic:
            continue

        # Ignorar OCs canceladas en la suma de consumo
        if "cancelada" in estado_oc.lower():
            continue

        if cod_lic not in consumo_por_lic:
            consumo_por_lic[cod_lic] = {
                "ocs": [],
                "monto_total": 0.0,
            }
        if cod_oc and cod_oc not in consumo_por_lic[cod_lic]["ocs"]:
            consumo_por_lic[cod_lic]["ocs"].append(cod_oc)
            consumo_por_lic[cod_lic]["monto_total"] += monto_neto

    # Asegurar encabezados exactos de H1 a M1
    encabezados_hm = [[
        "N° OCs Emitidas",
        "Monto Total Consumido OC (CLP)",
        "Saldo Disponible (CLP)",
        "% Consumo",
        "Estado del Contrato / Consumo",
        "Registro de OCs"
    ]]

    filas_hm = []
    for fila in vals_rep[1:]:
        cod_lic = limpiar_codigo(fila[1] if len(fila) > 1 else "")
        presupuesto = a_numero(fila[6] if len(fila) > 6 else 0)  # Columna G

        info = consumo_por_lic.get(cod_lic)
        if info:
            cant_oc = len(info["ocs"])
            consumido = round(info["monto_total"])
            registro_ocs = ", ".join(info["ocs"])
        else:
            # Conservar datos manuales si ya existían en H/I y no están en RAW_OC_MP
            cant_prev = int(a_numero(fila[7] if len(fila) > 7 else 0))
            cons_prev = round(a_numero(fila[8] if len(fila) > 8 else 0))
            reg_prev = fila[12].strip() if len(fila) > 12 else ""
            cant_oc = cant_prev
            consumido = cons_prev
            registro_ocs = reg_prev

        saldo = round(presupuesto - consumido)
        pct_consumo = (consumido / presupuesto) if presupuesto > 0 else 0.0
        estado_contrato = calcular_estado_contrato(pct_consumo, cant_oc)

        filas_hm.append([
            cant_oc,
            consumido,
            saldo,
            f"{pct_consumo * 100:.1f}%",
            estado_contrato,
            registro_ocs,
        ])

    # Escribir encabezados H1:M1 y datos H2:M...
    ws_rep.update(values=encabezados_hm, range_name="H1:M1", value_input_option="USER_ENTERED")
    if filas_hm:
        rango_datos = f"H2:M{len(filas_hm) + 1}"
        ws_rep.update(values=filas_hm, range_name=rango_datos, value_input_option="USER_ENTERED")

    print(f"Listo: {HOJA_REPORTE} actualizado (columnas H:M) para {len(filas_hm)} filas.", flush=True)


if __name__ == "__main__":
    main()
