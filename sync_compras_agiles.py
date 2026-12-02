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
# 1. CONFIGURACIÓN GENERAL Y TOKENS MULTI-WORKSPACE
# ==========================================
SPREADSHEET_ID_REGISTRO = "1fzB-ErFxBBedIiDh5V5ZrqcA5qIm2ApV4nlzrTCSmmA"
NOMBRE_HOJA_CA = "Detalle compras ágiles"
LOTE_GUARDADO_SHEETS = 250

LICITALAB_API_URL = os.environ.get(
    "LICITALAB_API_URL",
    "https://biapi.licitalab.cl/bi/v2/opportunities"
).strip()

def obtener_tokens_licitalab():
    """
    Recolecta todos los tokens configurados en el entorno:
    - LICITALAB_TOKEN / LICITALAB_API_KEY
    - LICITALAB_TOKENS (separados por coma o salto de línea)
    - Cualquier variable que comience con LICITALAB_TOKEN_ (ej. LICITALAB_TOKEN_AVANSALUD)
    """
    tokens = []
    for k in ("LICITALAB_TOKEN", "LICITALAB_API_KEY", "TOKEN_LICITALAB"):
        v = os.environ.get(k, "").strip()
        if v and v not in tokens:
            tokens.append(v)

    multi = os.environ.get("LICITALAB_TOKENS", "").strip()
    if multi:
        for t in re.split(r"[,;\n\r]+", multi):
            t = t.strip()
            if t and t not in tokens:
                tokens.append(t)

    for k, v in os.environ.items():
        if k.startswith("LICITALAB_TOKEN_") and v.strip():
            t = v.strip()
            if t not in tokens:
                tokens.append(t)

    return tokens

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

PATRON_HOLDING_REDSALUD = re.compile(
    r"\bRED\s*SALUD\b|MEGASALUD|INVERSALUD|AVANSALUD|TABANCURA|BICENTENARIO|"
    r"SALUD\s*INTEGRAL|ONCORED|SANATORIO\s*ALEMAN|UNIVERSIDAD\s*MAYOR|"
    r"CLINICA\s*IQUIQUE|CLINICA\s*MAGALLANES|CLINICA\s*VALPARAISO|"
    r"ESPECIALIDADES\s*MEDICAS\s*VALPARAISO|ESPECIALIDADES\s*MEDICAS\s*INTEGRALES|"
    r"CLINICA\s*REGIONAL\s*DEL\s*ELQUI|ESPECIALIDADES\s*MEDICAS\s*DEL\s*ELQUI",
    re.IGNORECASE
)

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

def es_bool_true(val):
    return str(val or "").strip().lower() in ("true", "1", "si", "sí", "yes")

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
    return bool(PATRON_HOLDING_REDSALUD.search(u))

def parsear_monto(val):
    if val is None or val == "":
        return 0
    if isinstance(val, (int, float)):
        return int(round(val))
    limpio = re.sub(r"[^\d]", "", str(val))
    return int(limpio) if limpio else 0

def puntaje_gestion_item(it):
    """
    Calcula qué tan completa es la gestión de un registro en LicitaLAB
    para priorizar el workspace que sí gestionó la compra ágil.
    """
    score = 0
    if str(it.get("COMMENTS") or "").strip():
        score += 10
    if str(it.get("MANAGED_STATUS_NAME") or it.get("MANAGED_STATUS") or "").strip():
        score += 6
    if str(it.get("TRANSLATED_TAGS") or "").strip():
        score += 4
    if es_bool_true(it.get("IS_DISCARDED")):
        score += 4
    if str(it.get("ACTUAL_APPLICATION_DATE") or "").strip():
        score += 5
    if str(it.get("AWARDED_PROVIDERS") or "").strip():
        score += 5
    if es_bool_true(it.get("IS_FOLLOWED")):
        score += 2
    if es_bool_true(it.get("IS_READ")):
        score += 1
    return score

# ==========================================
# 3. DESCARGA MULTI-WORKSPACE DE LICITALAB BI
# ==========================================
def descargar_indice_multi_workspace(tokens):
    indice = {}
    workspaces_detectados = set()
    fecha_desde = (datetime.now() - timedelta(days=120)).strftime("%Y-%m-%dT00:00:00Z")

    for t_idx, token in enumerate(tokens, start=1):
        headers = {
            "x-api-key": token,
            "Accept": "application/json",
            "User-Agent": "RedSalud-Sync/1.0"
        }
        print(f"Consultando Token #{t_idx} en LicitaLAB BI (desde {fecha_desde[:10]})...", flush=True)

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
                    print(f"  [Token #{t_idx} | Pág {page}] HTTP {resp.status_code}", flush=True)
                    break

                data = resp.json()
                items = data if isinstance(data, list) else (
                    data.get("data") or data.get("opportunities") or data.get("items") or []
                )
                if not items:
                    break

                nuevos_en_pag = 0
                actualizados_gestion = 0
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    ws_name = str(it.get("WORKSPACE_TITLE") or "").strip()
                    if ws_name:
                        workspaces_detectados.add(ws_name)

                    cod = limpiar_codigo(it.get("OPPORTUNITY_CODE") or it.get("code") or "")
                    if not cod:
                        continue

                    prev = indice.get(cod)
                    if not prev:
                        indice[cod] = it
                        nuevos_en_pag += 1
                    elif puntaje_gestion_item(it) > puntaje_gestion_item(prev):
                        indice[cod] = it
                        actualizados_gestion += 1

                print(
                    f"  [Token #{t_idx} | Pág {page}] {len(items)} recibidos | "
                    f"Nuevos: {nuevos_en_pag} | Mejorados con gestión: {actualizados_gestion} | Total: {len(indice)}",
                    flush=True
                )

                if (nuevos_en_pag == 0 and actualizados_gestion == 0) or len(items) < 1000:
                    break

                page += 1
                time.sleep(0.25)
            except Exception as e:
                print(f"  [AVISO Token #{t_idx} Pág {page}] {repr(e)}", flush=True)
                break

    print(f"Workspaces detectados en la descarga: {sorted(workspaces_detectados)}", flush=True)
    return indice

def consultar_codigo_puntual_tokens(codigo, tokens):
    mejor_item = None
    for token in tokens:
        headers = {
            "x-api-key": token,
            "Accept": "application/json",
            "User-Agent": "RedSalud-Sync/1.0"
        }
        for param_key in ("code", "search"):
            try:
                resp = SESSION.get(
                    LICITALAB_API_URL,
                    headers=headers,
                    params={param_key: codigo},
                    timeout=8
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
                                if not mejor_item or puntaje_gestion_item(it) > puntaje_gestion_item(mejor_item):
                                    mejor_item = it
            except Exception:
                continue
    return mejor_item

# ==========================================
# 4. MAPEO EXACTO DE CAMPOS DE LICITALAB BI
# ==========================================
def extraer_campos_licitalab(item, estado_clinica_actual):
    estado_ca = str(item.get("OPPORTUNITY_STATUS") or "").strip()
    adj_raw = str(item.get("AWARDED_PROVIDERS") or "").strip()

    monto_adj = parsear_monto(item.get("WON_AMOUNT"))
    if monto_adj == 0:
        monto_adj = parsear_monto(item.get("TOTAL_AWARDED_AMOUNT"))
    if monto_adj == 0 and norm_txt(estado_ca) == "ADJUDICADA":
        monto_adj = parsear_monto(item.get("APPLIED_AMOUNT"))

    managed_name = str(item.get("MANAGED_STATUS_NAME") or "").strip()
    managed_code = str(item.get("MANAGED_STATUS") or "").strip()
    is_discarded = es_bool_true(item.get("IS_DISCARDED"))
    is_followed = es_bool_true(item.get("IS_FOLLOWED"))
    is_read = es_bool_true(item.get("IS_READ"))
    app_date = str(item.get("ACTUAL_APPLICATION_DATE") or "").strip()

    if managed_name:
        estado_ll = managed_name
    elif managed_code:
        estado_ll = managed_code
    elif is_discarded:
        estado_ll = "Descartada"
    elif app_date:
        estado_ll = "Postulada"
    elif is_followed:
        estado_ll = "En seguimiento"
    elif is_read:
        estado_ll = "Leída"
    else:
        estado_ll = "Sin gestionar"

    comentario_ll = str(item.get("COMMENTS") or "").strip()
    tags_raw = item.get("TRANSLATED_TAGS")
    if isinstance(tags_raw, list):
        tags = ", ".join(str(t).strip() for t in tags_raw if str(t).strip())
    else:
        tags = str(tags_raw or "").strip()

    motivo_ll = ""
    if is_discarded:
        motivo_ll = comentario_ll or tags or "Descartada en LicitaLAB"
    elif tags:
        motivo_ll = tags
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
        elif app_date or parsear_monto(item.get("APPLIED_AMOUNT")) > 0:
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
    print("=== INICIANDO ACTUALIZACIÓN DE COMPRAS ÁGILES (LICITALAB MULTI-WORKSPACE) ===", flush=True)
    tokens = obtener_tokens_licitalab()
    if not tokens:
        raise ValueError("No se encontraron tokens de LicitaLAB en el entorno.")
    print(f"Total de tokens de LicitaLAB cargados: {len(tokens)}", flush=True)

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

    indice_ll = descargar_indice_multi_workspace(tokens)

    celdas_lote = []
    total_celdas_escritas = 0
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
        if not item_ll and consultas_puntuales < 150:
            item_ll = consultar_codigo_puntual_tokens(codigo, tokens)
            consultas_puntuales += 1
            time.sleep(0.08)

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
                celdas_lote.append(gspread.Cell(fila_excel, col_idx + 1, nuevo_val))

        if len(celdas_lote) >= LOTE_GUARDADO_SHEETS:
            ws.update_cells(celdas_lote, value_input_option="USER_ENTERED")
            total_celdas_escritas += len(celdas_lote)
            celdas_lote = []
            print(f"  [Guardado parcial] Coincidencias: {coincidencias} | Celdas escritas: {total_celdas_escritas}", flush=True)

    if celdas_lote:
        ws.update_cells(celdas_lote, value_input_option="USER_ENTERED")
        total_celdas_escritas += len(celdas_lote)

    print(
        f"=== ACTUALIZACIÓN COMPLETADA: {coincidencias} encontradas | "
        f"{total_celdas_escritas} celdas escritas | {omitidas_cerradas} cerradas omitidas ===",
        flush=True
    )

if __name__ == "__main__":
    actualizar_compras_agiles()
