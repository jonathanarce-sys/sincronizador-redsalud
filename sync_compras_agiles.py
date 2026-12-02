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

def limpiar_codigo(val):
    s = str(val or "").strip().upper()
    m = re.search(r"\b\d{3,8}-\d{1,5}-[A-Z0-9]+\b", s)
    return m.group(0) if m else s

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
# 3. DESCARGA PAGINADA DE LICITALAB BI
# ==========================================
def obtener_headers_licitalab():
    return {
        "x-api-key": LICITALAB_TOKEN,
        "Accept": "application/json",
        "User-Agent": "RedSalud-Sync/1.0"
    }

def descargar_indice_completo_licitalab():
    """
    Descarga TODAS las páginas disponibles desde biapi.licitalab.cl/bi/v2/opportunities
    (evitando el límite de 1.000 registros por página).
    """
    indice = {}
    headers = obtener_headers_licitalab()
    fecha_desde = (datetime.now() - timedelta(days=180)).strftime("%Y-%m-%dT00:00:00Z")

    page = 1
    while page <= 25:
        try:
            resp = SESSION.get(
                LICITALAB_API_URL,
                headers=headers,
                params={"since": fecha_desde, "page": page, "limit": 1000},
                timeout=45
            )
            if resp.status_code != 200:
                print(f"  [Página {page}] HTTP {resp.status_code}", flush=True)
                break

            data = resp.json()
            items = data if isinstance(data, list) else (
                data.get("data") or data.get("opportunities") or data.get("items") or []
            )
            if not items:
                break

            nuevos_en_pagina = 0
            for it in items:
                if isinstance(it, dict):
                    cod = limpiar_codigo(it.get("OPPORTUNITY_CODE") or it.get("code") or "")
                    if cod and cod not in indice:
                        nuevos_en_pagina += 1
                    if cod:
                        indice[cod] = it

            print(f"  [Página {page}] {len(items)} registros recibidos | Nuevos únicos: {nuevos_en_pagina} | Total acumulado: {len(indice)}", flush=True)

            # Si la API ignora el parámetro 'page' y devuelve exactamente los mismos 1000, cortamos el ciclo
            if nuevos_en_pagina == 0 or len(items) < 1000:
                break

            page += 1
            time.sleep(0.3)
        except Exception as e:
            print(f"  [AVISO Página {page}] {repr(e)}", flush=True)
            break

    # Si hubo exactamente 1000 y no paginó por 'page', traemos también los últimos 20 días para asegurar los más recientes
    if len(indice) == 1000:
        fecha_reciente = (datetime.now() - timedelta(days=20)).strftime("%Y-%m-%dT00:00:00Z")
        try:
            resp_rec = SESSION.get(
                LICITALAB_API_URL,
                headers=headers,
                params={"since": fecha_reciente},
                timeout=45
            )
            if resp_rec.status_code == 200:
                data_r = resp_rec.json()
                items_r = data_r if isinstance(data_r, list) else (
                    data_r.get("data") or data_r.get("opportunities") or data_r.get("items") or []
                )
                for it in items_r:
                    if isinstance(it, dict):
                        cod = limpiar_codigo(it.get("OPPORTUNITY_CODE") or it.get("code") or "")
                        if cod:
                            indice[cod] = it
                print(f"  [Refresco últimos 20 días] Total acumulado en índice: {len(indice)}", flush=True)
        except Exception:
            pass

    if indice:
        muestra = list(indice.keys())[:5]
        print(f"Ejemplos de códigos en LicitaLAB: {muestra}", flush=True)

    return indice

def consultar_codigo_puntual_licitalab(codigo):
    headers = obtener_headers_licitalab()
    for param_key in ("code", "search", "q"):
        try:
            resp = SESSION.get(
                LICITALAB_API_URL,
                headers=headers,
                params={param_key: codigo},
                timeout=10
            )
            if resp.status_code == 200:
                data = resp.json()
                items = data if isinstance(data, list) else (
                    data.get("data") or data.get("opportunities") or data.get("items") or []
                )
                for it in items:
                    if isinstance(it, dict):
                        c = limpiar_codigo(it.get("OPPORTUNITY_CODE") or it.get("code") or "")
                        if c == codigo:
                            return it
        except Exception:
            continue
    return None

# ==========================================
# 4. MAPEO EXACTO DE CAMPOS DE LICITALAB BI
# ==========================================
def extraer_campos_licitalab(item, estado_clinica_actual):
    estado_ca = str(item.get("OPPORTUNITY_STATUS") or "").strip()
    adj_raw = str(item.get("AWARDED_PROVIDERS") or "").strip()

    # Priorizar WON_AMOUNT (monto ganado), luego TOTAL_AWARDED_AMOUNT, luego APPLIED_AMOUNT
    monto_adj = parsear_monto(item.get("WON_AMOUNT"))
    if monto_adj == 0:
        monto_adj = parsear_monto(item.get("TOTAL_AWARDED_AMOUNT"))
    if monto_adj == 0 and norm_txt(estado_ca) == "ADJUDICADA":
        monto_adj = parsear_monto(item.get("APPLIED_AMOUNT"))

    # Estado interno de gestión en LicitaLAB
    estado_ll = str(
        item.get("MANAGED_STATUS_NAME")
        or item.get("MANAGED_STATUS")
        or ""
    ).strip()

    # Comentarios y motivo
    comentario_ll = str(item.get("COMMENTS") or "").strip()
    is_discarded = str(item.get("IS_DISCARDED") or "").strip().lower() in ("true", "1", "si", "sí")
    tags = str(item.get("TRANSLATED_TAGS") or "").strip()

    motivo_ll = ""
    if is_discarded:
        motivo_ll = comentario_ll if comentario_ll else (tags if tags else "Descartada en LicitaLAB")
    elif "DESIERT" in norm_txt(estado_ca) or "REVOCAD" in norm_txt(estado_ca):
        motivo_ll = estado_ca

    nombre_fantasia = adj_raw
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
            holding = "COMPETENCIA"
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
    if not estado_clinica:
        if resultado == "Adjudicada RedSalud":
            estado_clinica = "Adjudicada"
        elif parsear_monto(item.get("APPLIED_AMOUNT")) > 0:
            estado_clinica = "Ofertada"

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
# 5. ORQUESTADOR DE ACTUALIZACIÓN EN SHEETS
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

    # Mostrar muestra de códigos de la hoja para diagnóstico
    codigos_hoja = [limpiar_codigo(r[idx_codigo]) for r in datos[1:10] if idx_codigo < len(r) and r[idx_codigo].strip()]
    print(f"Ejemplos de códigos en la hoja: {codigos_hoja[:5]}", flush=True)

    # 1. Descarga paginada completa desde LicitaLAB
    indice_ll = descargar_indice_completo_licitalab()

    celdas_actualizar = []
    coincidencias = 0
    consultas_puntuales = 0
    omitidas_cerradas = 0

    for r_idx in range(1, len(datos)):
        fila = datos[r_idx]
        codigo = limpiar_codigo(fila[idx_codigo]) if idx_codigo < len(fila) else ""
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
        if not item_ll and consultas_puntuales < 200:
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
            f"=== SIN CAMBIOS NUEVOS: {coincidencias} encontradas (consultas puntuales: {consultas_puntuales}) | "
            f"{omitidas_cerradas} ya cerradas omitidas ===",
            flush=True
        )

if __name__ == "__main__":
    actualizar_compras_agiles()
