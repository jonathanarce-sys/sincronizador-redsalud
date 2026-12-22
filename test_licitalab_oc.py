import os
import json
import requests

TOKEN = (
    os.environ.get("LICITALAB_TOKEN") or
    os.environ.get("LICITALAB_API_KEY") or
    os.environ.get("TOKEN_LICITALAB") or
    os.environ.get("API_KEY_LICITALAB") or
    ""
).strip()

if not TOKEN:
    for k, v in os.environ.items():
        if "LICITALAB" in k.upper() and v.strip():
            TOKEN = v.strip()
            print(f"Usando secret detectado: {k}", flush=True)
            break

if not TOKEN:
    raise ValueError("No se encontró el token de LicitaLAB en las variables de entorno.")

HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/json",
}

BASE_URL = "https://biapi.licitalab.cl"
ENDPOINTS_A_PROBAR = [
    "/bi/v2/purchase_orders",
    "/bi/v2/purchase-orders",
    "/bi/v2/orders",
    "/bi/v2/oc",
    "/bi/v1/purchase_orders",
    "/bi/v1/orders",
]

print("=== INICIANDO DIAGNÓSTICO DE ENDPOINTS DE OC EN LICITALAB ===", flush=True)

for ep in ENDPOINTS_A_PROBAR:
    url = f"{BASE_URL}{ep}"
    try:
        resp = requests.get(url, headers=HEADERS, params={"limit": 2, "page": 1}, timeout=20)
        print(f"\n[{ep}] -> HTTP {resp.status_code}", flush=True)

        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                print("  Claves raíz:", list(data.keys()), flush=True)
                items = data.get("data") or data.get("results") or data.get("items") or []
                if isinstance(items, list) and items:
                    print("  Campos del primer registro:", list(items[0].keys()), flush=True)
                    print("  Muestra:", json.dumps(items[0], ensure_ascii=False)[:600], flush=True)
                else:
                    print("  Respuesta completa (recortada):", json.dumps(data, ensure_ascii=False)[:600], flush=True)
            elif isinstance(data, list) and data:
                print("  Lista con", len(data), "elementos. Campos del primero:", list(data[0].keys()), flush=True)
                print("  Muestra:", json.dumps(data[0], ensure_ascii=False)[:600], flush=True)
        else:
            print("  Respuesta:", resp.text[:250], flush=True)

    except Exception as e:
        print(f"\n[{ep}] -> ERROR: {e}", flush=True)

print("\n=== FIN DEL DIAGNÓSTICO ===", flush=True)
