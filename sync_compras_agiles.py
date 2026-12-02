import os
import re
import json
import time
import base64
import unicodedata
from datetime import datetime, timedelta
import requests
import gspread
from google.oauth2.service_account import Credentials

# ==========================================
# 1. CONFIGURACIÓN GENERAL
# ==========================================
SPREADSHEET_ID_REGISTRO = "1fzB-ErFxBBedIiDh5V5ZrqcA5qIm2ApV4nlzrTCSmmA"
NOMBRE_HOJA_CA = "Detalle compras ágiles"

LICITALAB_TOKEN = (
    os.environ.get("LICITALAB_TOKEN")
    or os.environ.get("LICITALAB_API_KEY")
    or os.environ.get("TOKEN_LICITALAB")
    or ""
).strip()

LICITALAB_API_URL = os.environ.get(
    "LICITALAB_API_URL",
    "https://biapi.licitalab.cl/bi/v2/opportunities"
).strip()

RUTS_BASE_REDSALUD = {
    "99533790", "96543000", "99568700", "96542000", "96537000",
    "96541000", "76542910", "96536000", "78053560", "96524000",
    "96598850", "76458120", "96856000", "96527000", "96559000",
    "96942400", "99568720"
}

CATALOGO_SOCIEDADES_RS = {
    "96598850": "RS Iquique",
    "99533790": "RS Elqui",
    "96543000": "RS Valparaíso",
    "99568700": "RS Valparaíso",
    "96542000": "RS Rancagua",
    "96537000": "RS Mayor Temuco",
    "96541000": "RS Magallanes",
    "76542910": "RS Magallanes",
    "96536000": "RS Providencia",
    "78053560": "RS Vitacura",
    "76458120": "RS Dental",
    "96524000": "RS Santiago",
    "96856000": "RS Santiago",
    "96942400": "RS Santiago",
}

SESSION = requests.Session()

# ==========================================
# 2. UTILIDADES DE AUTENTICACIÓN Y NORMALIZACIÓN
# ==========================================
def obtener_cliente_gspread():
    posibles = [
        "GCP_JSON_BASE64", "GCP_SERVICE_ACCOUNT", "GCP_SA_KEY",
        "GOOGLE_CREDENTIALS", "GCP_JSON", "GCP_CREDENTIALS"
    ]
    val = next((os.environ[k].strip() for k in posibles if k in os.environ and os.environ[k].strip()), None)
    if not val:
        raise ValueError("Sin credenciales GCP en el entorno.")
    try:
        pad = len(val) % 4
        if pad:
            val += "=" * (4 - pad)
        creds_dict = json.loads(base64.b64decode(val).decode("utf-8"))
    except Exception:
        creds_dict = json.loads(val)

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive"
    ]
    return gspread.authorize(Credentials.from_service_account_info(creds_dict, scopes=scopes))

def norm_txt(s):
    s = unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode("utf-8")
    return re.sub(r"\s+", " ", s).strip().upper()

def limpiar_rut_base(rut_str):
    m = re.search(r"(\d{1,2}\.?\d{3}\.?\d{3})-[\dkK]", str(rut_str or ""))
    if m:
        return m.group(1).replace(".", "")
    solo_dig = re.sub(r"[^\d]", "", str(rut_str or ""))
    return solo_dig[:-1] if len(solo_dig) in (8, 9) else solo_dig

def es_redsalud(rut_str, nombre_str=""):
    for r_raw in re.findall(r"(\d{1,2}\.?\d{3}\.?\d{3})-[\dkK]", str(rut_str or "")):
        r_base = re.sub(r"[^0-9]", "", r_raw)
        if r_base in RUTS_BASE_REDSALUD:
            return True
    base = limpiar_rut_base(rut_str)
    if base in RUTS_BASE_REDSALUD:
        return True
    u = norm_txt(nombre_str)
    return bool(re.search(
        r"\bRED\s*SALUD\b|MEGASALUD|INVERSALUD|ESPECIALIDADES\s*MEDICAS\s*VALPARAISO|CLINICA\s*REGIONAL\s*DEL\s*ELQUI",
        u
    ))

def parsear_monto(val):
    if val is None or val == "":
        return 0
    if isinstance(val, (int, float)):
        return int(round(val))
    limpio = re.sub(r"[^\d]", "", str(val))
    return int(limpio) if limpio else 0

# ==========================================
# 3. DESCARGA MASIVA Y CONSULTA LICITALAB BI
# ==========================================
def obtener_headers_licitalab():
    return {
        "x-api-key": LICITALAB_TOKEN,
        "Accept": "application/json",
        "User-Agent": "RedSalud-Sync/1.0"
    }

def descargar_indice_licitalab(dias_atras=120):
    """
    Descarga en bloque las oportunidades recientes desde biapi.licitalab.cl
    para cruzar cientos de códigos en milisegundos sin hacer miles de llamadas.
    """
    indice = {}
    headers = obtener_headers_licitalab()
    fecha_desde = (datetime.now() - timedelta(days=dias_atras)).strftime("%Y-%m-%dT00:00:00Z")
    print(f"Descargando índice masivo desde LicitaLAB BI (desde {fecha_desde[:10]})...", flush=True)

    try:
        resp = SESSION.get(
            LICITALAB_API_URL,
            headers=headers,
            params={"since": fecha_desde},
            timeout=45
        )
        print(f"Respuesta LicitaLAB masiva HTTP: {resp.status_code}", flush=True)
        if resp.status_code == 200:
            data = resp.json()
            items = data if isinstance(data, list) else (
                data.get("data") or data.get("opportunities") or data.get("items") or []
            )
            for it in items:
                if isinstance(it, dict):
                    cod = str(it.get("OPPORTUNITY_CODE") or it.get("code") or "").strip().upper()
                    if cod:
                        indice[cod] = it
            print(f"Índice LicitaLAB cargado en memoria: {len(indice)} oportunidades.", flush=True)
            if items and isinstance(items[0], dict):
                print(f"Campos disponibles en LicitaLAB: {list(items[0].keys())}", flush=True)
    except Exception as e:
        print(f"[AVISO] Error en descarga masiva LicitaLAB: {repr(e)}", flush=True)

    return indice

def consultar_codigo_puntual_licitalab(codigo):
    headers = obtener_headers_licitalab()
    try:
        resp = SESSION.get(
            LICITALAB_API_URL,
            headers=headers,
            params={"code": codigo},
            timeout=10
        )
        if resp.status_code == 200:
            data = resp.json()
            items = data if isinstance(data, list) else (
                data.get("data") or data.get("opportunities") or data.get("items") or []
            )
            for it in items:
                if isinstance(it, dict):
                    c = str(it.get("OPPORTUNITY_CODE") or it.get("code") or "").strip().upper()
                    if c == codigo:
                        return it
    except Exception:
        pass
    return None

def extraer_campos_licitalab(item, estado_clinica_actual):
    estado_ca = str(item.get("OPPORTUNITY_STATUS") or item.get("status") or "").strip()
    adj_raw = str(item.get("AWARDED_PROVIDERS") or item.get("award") or item.get("awarded_providers") or "").strip()

    m_raw = item.get("TOTAL_AWARDED_AMOUNT")
    if m_raw is None or m_raw == "":
        m_raw = item.get("AVAILABLE_AMOUNT")
    monto_adj = parsear_monto(m_raw)

    motivo_ll = str(
        item.get("DISCARD_REASON")
        or item.get("MOTIVO")
        or item.get("reason")
        or item.get("motivo")
        or ""
    ).strip()

    estado_ll = str(
        item.get("INTERNAL_STATUS")
        or item.get("ESTADO_LICITALAB")
        or item.get("stage")
        or estado_ca
    ).strip()

    comentario_ll = str(
        item.get("COMMENTS")
        or item.get("COMMENT")
        or item.get("OBSERVATIONS")
        or item.get("notes")
        or item.get("comentario")
        or ""
    ).strip()

    nombre_fantasia = str(
        item.get("FANTASY_NAME")
        or item.get("NOMBRE_FANTASIA")
        or adj_raw
    ).strip()

    sociedad_adj = adj_raw
    holding = ""
    resultado = ""

    if adj_raw:
        if es_redsalud(adj_raw, adj_raw):
            holding = "REDSALUD"
            resultado = "Adjudicada RedSalud"
            ruts_m = re.findall(r"(\d{1,2}\.?\d{3}\.?\d{3})-[\dkK]", adj_raw)
            if ruts_m:
                base = re.sub(r"[^0-9]", "", ruts_m[0])
                if base in CATALOGO_SOCIEDADES_RS:
                    sociedad_adj = f"{CATALOGO_SOCIEDADES_RS[base]} ({adj_raw})"
        else:
            holding = str(item.get("HOLDING") or "COMPETENCIA").strip()
            resultado = "Adjudicada Tercero"

    est_u = norm_txt(estado_ca)
    if not resultado:
        if "DESIERT" in est_u:
            resultado = "Desierta"
        elif "REVOCAD" in est_u or "CANCELAD" in est_u or "SUSPENDID" in est_u:
            resultado = "Cancelada / Revocada"
        elif "ADJUDICAD" in est_u:
            resultado = "Adjudicada"
        elif "CERRAD" in est_u:
            resultado = "Cerrada / En evaluación"
        elif estado_ca:
            resultado = "En proceso"

    estado_monto = "Con monto adjudicado" if monto_adj > 0 else "Sin monto / Pendiente"

    estado_clinica = estado_clinica_actual
    if not estado_clinica and resultado == "Adjudicada RedSalud":
        estado_clinica = "Adjudicada"

    return {
        "Monto Adjudicado": monto_adj if monto_adj > 0 else "",
        "Estado monto": estado_monto,
        "Estado clínica": estado_clinica,
        "Estado Compra ágil": estado_ca,
        "Resultado": resultado,
        "Sociedad adjudicada": sociedad_adj,
        "Motivo Licitalab": motivo_ll,
        "NOMBRE FANTASIA": nombre_fantasia,
        "HOLDING": holding,
        "Estado Licitalab": estado_ll,
        "Comentario licitalab": comentario_ll,
    }

# ==========================================
# 4. ORQUESTADOR DE ACTUALIZACIÓN EN SHEETS
# ==========================================
def actualizar_compras_agiles():
    print("=== INICIANDO ACTUALIZACIÓN DE COMPRAS ÁGILES (100% LICITALAB BI) ===", flush=True)
    if not LICITALAB_TOKEN:
        raise ValueError("Falta LICITALAB_TOKEN en las variables de entorno.")

    client = obtener_cliente_gspread()
    ss = client.open_by_key(SPREADSHEET_ID_REGISTRO)
    pestanas = ss.worksheets()

    ws = next((w for w in pestanas if norm_txt(w.title) == norm_txt(NOMBRE_HOJA_CA)), None)
    if not ws:
        ws = next((w for w in pestanas if "COMPRA" in norm_txt(w.title) and "AGIL" in norm_txt(w.title)), None)
    if not ws:
        raise ValueError(f"No se encontró la pestaña '{NOMBRE_HOJA_CA}'. Disponibles: {[w.title for w in pestanas]}")

    print(f"Pestaña seleccionada: '{ws.title}'", flush=True)
    datos = ws.get_all_values()
    if len(datos) < 2:
        print("La hoja no tiene registros.", flush=True)
        return

    cabecera = datos[0]
    mapa_col = {}
    for idx, h in enumerate(cabecera):
        k = norm_txt(h)
        if k and k not in mapa_col:
            mapa_col[k] = idx

    idx_codigo = mapa_col.get("CODIGO")
    if idx_codigo is None:
        raise ValueError("No se encontró el encabezado 'Código' en la hoja.")

    columnas_objetivo = [
        "Monto Adjudicado",
        "Estado monto",
        "Estado clínica",
        "Estado Compra ágil",
        "Resultado",
        "Sociedad adjudicada",
        "Motivo Licitalab",
        "NOMBRE FANTASIA",
        "HOLDING",
        "Estado Licitalab",
        "Comentario licitalab",
    ]
    indices_destino = {c: mapa_col[norm_txt(c)] for c in columnas_objetivo if norm_txt(c) in mapa_col}

    # 1. Descarga masiva en 1 sola petición
    indice_ll = descargar_indice_licitalab(dias_atras=120)

    celdas_actualizar = []
    coincidencias = 0
    consultas_puntuales = 0
    omitidas_cerradas = 0

    for r_idx in range(1, len(datos)):
        fila = datos[r_idx]
        codigo = str(fila[idx_codigo]).strip().upper() if idx_codigo < len(fila) else ""
        if not codigo or "-" not in codigo:
            continue

        idx_res = indices_destino.get("Resultado")
        idx_est_ca = indices_destino.get("Estado Compra ágil")
        idx_soc = indices_destino.get("Sociedad adjudicada")
        res_actual = norm_txt(fila[idx_res]) if (idx_res is not None and idx_res < len(fila)) else ""
        est_ca_actual = norm_txt(fila[idx_est_ca]) if (idx_est_ca is not None and idx_est_ca < len(fila)) else ""
        soc_actual = str(fila[idx_soc]).strip() if (idx_soc is not None and idx_soc < len(fila)) else ""

        ya_cerrada_completa = (
            ("ADJUDICAD" in res_actual and soc_actual != "")
            or ("DESIERT" in est_ca_actual and res_actual != "")
            or ("REVOCAD" in est_ca_actual and res_actual != "")
        )
        if ya_cerrada_completa:
            omitidas_cerradas += 1
            continue

        item_ll = indice_ll.get(codigo)
        if not item_ll and consultas_puntuales < 150:
            item_ll = consultar_codigo_puntual_licitalab(codigo)
            consultas_puntuales += 1
            time.sleep(0.1)

        if not item_ll:
            continue

        coincidencias += 1
        idx_est_cli = indices_destino.get("Estado clínica")
        est_cli_actual = str(fila[idx_est_cli]).strip() if (idx_est_cli is not None and idx_est_cli < len(fila)) else ""

        valores_nuevos = extraer_campos_licitalab(item_ll, est_cli_actual)
        fila_excel = r_idx + 1

        for col_name, col_idx in indices_destino.items():
            nuevo_val = valores_nuevos.get(col_name, "")
            val_anterior = str(fila[col_idx]).strip() if col_idx < len(fila) else ""
            if str(nuevo_val).strip() != val_anterior and str(nuevo_val).strip() != "":
                celdas_actualizar.append(gspread.Cell(fila_excel, col_idx + 1, nuevo_val))

    if celdas_actualizar:
        ws.update_cells(celdas_actualizar, value_input_option="USER_ENTERED")
        print(
            f"=== ACTUALIZACIÓN COMPLETADA: {coincidencias} compras ágiles encontradas | "
            f"{len(celdas_actualizar)} celdas escritas | {omitidas_cerradas} ya cerradas omitidas ===",
            flush=True
        )
    else:
        print(
            f"=== SIN CAMBIOS NUEVOS: {coincidencias} encontradas | {omitidas_cerradas} ya cerradas omitidas ===",
            flush=True
        )

if __name__ == "__main__":
    actualizar_compras_agiles()
