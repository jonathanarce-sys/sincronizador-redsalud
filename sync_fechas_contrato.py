import base64
import json
import os
import re
import time
import gspread
import requests
from google.oauth2.service_account import Credentials

# Hoja consolidada de licitaciones (distinta a "Detalle compras ágiles")
SPREADSHEET_ID = "1gmydfZqsSqwaQfSKT2sKdTvK3BxIQVmTRoYuKPNkkmk"
WORKSHEET_NAME = "Hoja 1"

LICITALAB_API_URL = os.environ.get(
    "LICITALAB_API_URL",
    "https://biapi.licitalab.cl/bi/v2/opportunities"
).strip()

def obtener_tokens():
    tokens = []
    raw = os.environ.get("LICITALAB_TOKEN", "").strip()
    for t in re.split(r"[,;\n\r]+", raw):
        t = t.strip()
        if t and t not in tokens:
            tokens.append(t)
    return tokens

def conectar_sheets():
    raw = os.environ["GCP_JSON_BASE64"].strip()

    # Si ya viene como JSON directo
    if raw.startswith("{"):
        creds_dict = json.loads(raw)
    else:
        # Limpiar espacios/saltos de línea y corregir padding '='
        cleaned = re.sub(r"\s+", "", raw)
        missing_padding = len(cleaned) % 4
        if missing_padding:
            cleaned += "=" * (4 - missing_padding)
        creds_dict = json.loads(base64.b64decode(cleaned).decode("utf-8"))

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
    client = gspread.authorize(creds)
    return client.open_by_key(SPREADSHEET_ID).worksheet(WORKSHEET_NAME)

def limpiar_codigo(val):
    s = str(val or "").strip().upper()
    m = re.search(r"\b\d{3,8}-\d{1,5}-[A-Z0-9]+\b", s)
    return m.group(0) if m else ""

def formatear_fecha(val):
    if not val:
        return ""
    s = str(val).strip()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(3)}/{m.group(2)}/{m.group(1)}"
    return ""

def buscar_fechas_contrato_licitalab(tokens, codigos_objetivo):
    encontrados = {}
    session = requests.Session()

    for idx, token in enumerate(tokens, start=1):
        if len(encontrados) == len(codigos_objetivo):
            break
        headers = {
            "x-api-key": token,
            "Accept": "application/json",
            "User-Agent": "RedSalud-FechasContrato-Sync/1.0",
        }
        print(f"Consultando workspace #{idx}/{len(tokens)}...")
        page = 1
        while page <= 25:
            try:
                resp = session.get(
                    LICITALAB_API_URL,
                    headers=headers,
                    params={"page": page, "limit": 1000},
                    timeout=45,
                )
            except Exception as e:
                print(f"  Error de red en token #{idx}: {e}")
                break

            if resp.status_code == 429:
                retry = int(resp.headers.get("Retry-After", 15))
                if retry > 60:
                    print(f"  Cuota agotada en token #{idx}. Saltando al siguiente...")
                    break
                time.sleep(min(max(retry, 5), 30))
                continue

            if resp.status_code != 200:
                print(f"  HTTP {resp.status_code} en token #{idx}")
                break

            data = resp.json()
            items = data if isinstance(data, list) else (
                data.get("data") or data.get("opportunities") or data.get("items") or []
            )
            if not items:
                break

            for it in items:
                if not isinstance(it, dict):
                    continue
                cod = limpiar_codigo(it.get("OPPORTUNITY_CODE") or it.get("code") or "")
                if cod not in codigos_objetivo:
                    continue

                # MAPEO ESTRICTO: solo adjudicación y término de contrato
                f_adj = formatear_fecha(
                    it.get("AWARD_DATE")
                    or it.get("fecha_adjudicacion")
                    or it.get("ADJUDICATION_DATE")
                )
                f_term_contrato = formatear_fecha(
                    it.get("CONTRACT_END_DATE")
                    or it.get("fecha_termino_contrato")
                    or it.get("CONTRACT_EXPIRATION_DATE")
                )

                if f_adj or f_term_contrato:
                    prev_adj, prev_term = encontrados.get(cod, ("", ""))
                    encontrados[cod] = (f_adj or prev_adj, f_term_contrato or prev_term)

            if len(items) < 1000:
                break
            page += 1
            time.sleep(2.0)

        time.sleep(2.5)

    return encontrados

def main():
    tokens = obtener_tokens()
    if not tokens:
        raise ValueError("Falta LICITALAB_TOKEN en los Secrets.")

    ws = conectar_sheets()
    valores = ws.get_all_values()
    if not valores:
        print("La hoja está vacía.")
        return

    encabezados = [h.strip().lower() for h in valores[0]]
    col_id = encabezados.index("id licitación")
    col_ini = encabezados.index("fecha de inicio")
    col_fin = encabezados.index("fecha de termino")

    codigos_faltantes = set()
    for fila in valores[1:]:
        cod = limpiar_codigo(fila[col_id] if col_id < len(fila) else "")
        f_ini = (fila[col_ini] if col_ini < len(fila) else "").strip()
        f_fin = (fila[col_fin] if col_fin < len(fila) else "").strip()
        if cod and (not f_ini or not f_fin or f_fin.lower() == "meses"):
            codigos_faltantes.add(cod)

    print(f"IDs con fecha de adjudicación o término faltante: {len(codigos_faltantes)}")
    if not codigos_faltantes:
        return

    resultados = buscar_fechas_contrato_licitalab(tokens, codigos_faltantes)
    print(f"IDs con fechas contractuales encontradas: {len(resultados)}")

    actualizaciones = []
    for row_idx, fila in enumerate(valores[1:], start=2):
        cod = limpiar_codigo(fila[col_id] if col_id < len(fila) else "")
        if cod not in resultados:
            continue

        f_adj, f_term = resultados[cod]
        actual_ini = (fila[col_ini] if col_ini < len(fila) else "").strip()
        actual_fin = (fila[col_fin] if col_fin < len(fila) else "").strip()

        # Solo escribe si la celda está vacía (o tiene el texto erróneo "meses")
        if f_adj and not actual_ini:
            actualizaciones.append({
                "range": gspread.utils.rowcol_to_a1(row_idx, col_ini + 1),
                "values": [[f_adj]],
            })
        if f_term and (not actual_fin or actual_fin.lower() == "meses"):
            actualizaciones.append({
                "range": gspread.utils.rowcol_to_a1(row_idx, col_fin + 1),
                "values": [[f_term]],
            })

    if actualizaciones:
        ws.batch_update(actualizaciones, value_input_option="USER_ENTERED")
        print(f"Listo: {len(actualizaciones)} celdas actualizadas.")
    else:
        print("No se encontraron nuevas fechas de adjudicación o término de contrato para completar.")

if __name__ == "__main__":
    main()
