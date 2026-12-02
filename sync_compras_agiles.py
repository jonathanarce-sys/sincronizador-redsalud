import os
import re
import json
import time
import base64
import unicodedata
import requests
import gspread
from google.oauth2.service_account import Credentials

# ==========================================
# 1. CONFIGURACIÓN GENERAL
# ==========================================
SPREADSHEET_ID_REGISTRO = "1fzB-ErFxBBedIiDh5V5ZrqcA5qIm2ApV4nlzrTCSmmA"
NOMBRE_HOJA_CA = "Detalle compras ágiles"
LOTE_GUARDADO_SHEETS = 50  # Guarda en Google Sheets cada 50 filas procesadas

MP_TICKET = next(
    (os.environ[k].strip() for k in [
        "MERCADOPUBLICO_TICKET", "MP_TICKET", "TICKET_MP", "MERCADO_PUBLICO_TICKET"
    ] if k in os.environ and os.environ[k].strip()),
    ""
)

LICITALAB_URL = next(
    (os.environ[k].strip() for k in [
        "LICITALAB_API_URL", "LICITALAB_URL", "LICITALAB_ENDPOINT", "URL_LICITALAB"
    ] if k in os.environ and os.environ[k].strip()),
    "https://api.licitalab.cl/v1/licitaciones"
)

LICITALAB_TOKEN = next(
    (os.environ[k].strip() for k in [
        "LICITALAB_TOKEN", "LICITALAB_API_KEY", "TOKEN_LICITALAB", "API_KEY_LICITALAB"
    ] if k in os.environ and os.environ[k].strip()),
    ""
)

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

ESTADOS_MP_MAP = {
    "5": "Publicada",
    "6": "Cerrada",
    "7": "Desierta",
    "8": "Adjudicada",
    "18": "Revocada",
    "19": "Suspendida",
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
# 3. CONSULTA RÁPIDA A MERCADO PÚBLICO Y LICITALAB
# ==========================================
def consultar_mercado_publico(codigo):
    if not MP_TICKET:
        return None
    url = "https://api.mercadopublico.cl/servicios/v1/publico/licitaciones.json"
    params = {"codigo": codigo, "ticket": MP_TICKET}
    for intento in range(2):
        try:
            resp = SESSION.get(url, params=params, timeout=8)
            if resp.status_code == 200:
                data = resp.json()
                listado = data.get("Listado") or []
                return listado[0] if listado else None
            if resp.status_code in (429, 500, 502, 503):
                time.sleep(1.5)
        except Exception:
            time.sleep(0.5)
    return None

def consultar_licitalab(codigo):
    if not LICITALAB_TOKEN:
        return None
    headers = {
        "Authorization": f"Bearer {LICITALAB_TOKEN}",
        "x-api-key": LICITALAB_TOKEN,
        "Accept": "application/json",
    }
    try:
        resp = SESSION.get(LICITALAB_URL, headers=headers, params={"codigo": codigo}, timeout=6)
        if resp.status_code == 200:
            payload = resp.json()
            if isinstance(payload, dict):
                if "data" in payload:
                    d = payload["data"]
                    if isinstance(d, list) and d:
                        return d[0]
                    if isinstance(d, dict):
                        return d
                if "results" in payload and payload["results"]:
                    return payload["results"][0]
                if payload.get("codigo") or payload.get("estado"):
                    return payload
            elif isinstance(payload, list) and payload:
                return payload[0]
    except Exception:
        pass
    return None

def consolidar_respuesta_apis(codigo, mp_data, ll_data, estado_clinica_actual):
    estado_ca = ""
    monto_adj = 0
    sociedad_adj = ""
    nombre_fantasia = ""
    holding = ""
    resultado = ""
    motivo_ll = ""
    estado_ll = ""
    comentario_ll = ""
    rs_participo = False

    if mp_data:
        cod_est = str(mp_data.get("CodigoEstado") or "").strip()
        estado_ca = str(mp_data.get("Estado") or ESTADOS_MP_MAP.get(cod_est, "")).strip()

        items = (mp_data.get("Items") or {}).get("Listado") or []
        ganadores_rs = []
        ganadores_otros = []
        fantasias = []
        monto_rs_total = 0
        monto_otros_total = 0

        for it in items:
            adj = it.get("Adjudicacion") or {}
            rut_p = str(adj.get("RutProveedor") or "").strip()
            nom_p = str(adj.get("NombreProveedor") or "").strip()
            cant = float(adj.get("Cantidad") or 1)
            monto_u = float(adj.get("MontoUnitario") or 0)
            monto_item = int(round(cant * monto_u)) if monto_u > 0 else parsear_monto(adj.get("MontoTotal"))

            if rut_p or nom_p:
                if nom_p:
                    fantasias.append(nom_p)
                if es_redsalud(rut_p, nom_p):
                    rs_participo = True
                    monto_rs_total += monto_item
                    base = limpiar_rut_base(rut_p)
                    etiqueta_rs = CATALOGO_SOCIEDADES_RS.get(base, nom_p)
                    ganadores_rs.append(f"{etiqueta_rs} ({rut_p})" if rut_p else etiqueta_rs)
                else:
                    monto_otros_total += monto_item
                    ganadores_otros.append(f"{nom_p} ({rut_p})" if rut_p else nom_p)

        if fantasias:
            nombre_fantasia = " / ".join(dict.fromkeys(fantasias))

        if ganadores_rs:
            monto_adj = monto_rs_total
            sociedad_adj = " / ".join(dict.fromkeys(ganadores_rs))
            holding = "REDSALUD"
            resultado = "Adjudicada RedSalud"
        elif ganadores_otros:
            monto_adj = monto_otros_total
            sociedad_adj = " / ".join(dict.fromkeys(ganadores_otros))
            holding = "COMPETENCIA"
            resultado = "Adjudicada Tercero"

    if ll_data:
        estado_ll = str(ll_data.get("estado_licitalab") or ll_data.get("estado") or ll_data.get("status") or "").strip()
        motivo_ll = str(ll_data.get("motivo") or ll_data.get("motivo_no_adjudicacion") or ll_data.get("causal") or "").strip()
        comentario_ll = str(ll_data.get("comentario") or ll_data.get("observacion") or ll_data.get("comentarios") or "").strip()

        if not nombre_fantasia:
            nombre_fantasia = str(ll_data.get("nombre_fantasia") or ll_data.get("fantasia") or "").strip()

        if not estado_ca:
            estado_ca = str(ll_data.get("estado_mercado_publico") or estado_ll).strip()

        if monto_adj == 0:
            monto_adj = parsear_monto(ll_data.get("monto_adjudicado") or ll_data.get("monto"))

        if not sociedad_adj:
            soc_ll = str(ll_data.get("sociedad_adjudicada") or ll_data.get("adjudicatario") or "").strip()
            rut_ll = str(ll_data.get("rut_adjudicado") or "").strip()
            if soc_ll or rut_ll:
                sociedad_adj = f"{soc_ll} ({rut_ll})".strip(" ()")
                if es_redsalud(rut_ll, soc_ll):
                    holding = "REDSALUD"
                    resultado = "Adjudicada RedSalud"
                else:
                    holding = str(ll_data.get("holding") or "COMPETENCIA").strip()
                    resultado = "Adjudicada Tercero"

        if not holding and ll_data.get("holding"):
            holding = str(ll_data.get("holding")).strip()

    est_u = norm_txt(estado_ca)
    if not resultado:
        if "DESIERT" in est_u:
            resultado = "Desierta"
        elif "REVOCAD" in est_u or "CANCELAD" in est_u or "SUSPENDID" in est_u:
            resultado = "Cancelada / Revocada"
        elif "ADJUDICAD" in est_u:
            resultado = "Adjudicada"
        elif estado_ca:
            resultado = "En proceso"

    estado_monto = "Con monto adjudicado" if monto_adj > 0 else "Sin monto / Pendiente"

    estado_clinica = estado_clinica_actual
    if not estado_clinica:
        if resultado == "Adjudicada RedSalud":
            estado_clinica = "Adjudicada"
        elif rs_participo:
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
# 4. ORQUESTADOR CON GUARDADO INCREMENTAL
# ==========================================
def actualizar_compras_agiles():
    print("=== INICIANDO ACTUALIZACIÓN DE COMPRAS ÁGILES (MP + LICITALAB) ===", flush=True)
    print(f"Estado Credenciales -> MP_TICKET: {'OK' if MP_TICKET else 'VACÍO'} | LICITALAB_TOKEN: {'OK' if LICITALAB_TOKEN else 'VACÍO'}", flush=True)

    if not MP_TICKET and not LICITALAB_TOKEN:
        raise ValueError("Faltan los Secrets de Mercado Público y LicitaLAB en el workflow YAML.")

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
        print("La hoja no tiene registros para procesar.", flush=True)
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
    indices_destino = {}
    for col_name in columnas_objetivo:
        k = norm_txt(col_name)
        if k in mapa_col:
            indices_destino[col_name] = mapa_col[k]

    pendientes = []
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
        else:
            pendientes.append((r_idx, fila, codigo))

    total_pendientes = len(pendientes)
    print(f"Total filas en hoja: {len(datos) - 1} | Pendientes a consultar: {total_pendientes} | Ya cerradas omitidas: {omitidas_cerradas}", flush=True)

    celdas_lote = []
    total_celdas_guardadas = 0
    procesadas = 0

    for idx_p, (r_idx, fila, codigo) in enumerate(pendientes, start=1):
        idx_est_cli = indices_destino.get("Estado clínica")
        est_cli_actual = str(fila[idx_est_cli]).strip() if (idx_est_cli is not None and idx_est_cli < len(fila)) else ""

        mp_data = consultar_mercado_publico(codigo)
        ll_data = consultar_licitalab(codigo)

        if mp_data or ll_data:
            valores_nuevos = consolidar_respuesta_apis(codigo, mp_data, ll_data, est_cli_actual)
            fila_excel = r_idx + 1

            for col_name, col_idx in indices_destino.items():
                nuevo_val = valores_nuevos.get(col_name, "")
                val_anterior = str(fila[col_idx]).strip() if col_idx < len(fila) else ""
                if str(nuevo_val).strip() != val_anterior and str(nuevo_val).strip() != "":
                    celdas_lote.append(gspread.Cell(fila_excel, col_idx + 1, nuevo_val))

        procesadas += 1

        # Log y guardado incremental cada 50 filas
        if idx_p % LOTE_GUARDADO_SHEETS == 0 or idx_p == total_pendientes:
            if celdas_lote:
                ws.update_cells(celdas_lote, value_input_option="USER_ENTERED")
                total_celdas_guardadas += len(celdas_lote)
                celdas_lote = []
            print(f"  [Progreso] {idx_p}/{total_pendientes} evaluadas | Celdas escritas acumuladas: {total_celdas_guardadas}", flush=True)

        time.sleep(0.2)

    print(f"=== ACTUALIZACIÓN COMPLETADA: {procesadas} evaluadas | {total_celdas_guardadas} celdas actualizadas | {omitidas_cerradas} cerradas omitidas ===", flush=True)

if __name__ == "__main__":
    actualizar_compras_agiles()
