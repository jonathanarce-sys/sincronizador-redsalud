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
    Recolecta todos los tokens guardados en LICITALAB_TOKEN (separados por coma o salto de línea)
    y cualquier otra variable de respaldo.
    """
    tokens = []
    for k in ("LICITALAB_TOKEN", "LICITALAB_API_KEY", "TOKEN_LICITALAB", "LICITALAB_TOKENS"):
        v = os.environ.get(k, "").strip()
        if v:
            for t in re.split(r"[,;\n\r]+", v):
                t = t.strip()
                if t and t not in tokens:
                    tokens.append(t)

    for k, v in os.environ.items():
        if k.startswith("LICITALAB_TOKEN_") and v.strip():
            for t in re.split(r"[,;\n\r]+", v):
                t = t.strip()
                if t and t not in tokens:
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
# 3. DESCARGA MULTI-WORKSPACE CON CONTROL HTTP 429
# ==========================================
def peticion_con_reintento(headers, params, etiqueta):
    for intento in range(1, 3):
        try:
