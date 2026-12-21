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
