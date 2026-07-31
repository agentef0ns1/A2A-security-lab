import concurrent.futures
import requests

TARGET_URL = "http://127.0.0.1:9999/"  # Ajusta tu puerto
NUM_REQUESTS = 2000
CONCURRENCY = 100

def send_request(i):
    try:
        response = requests.get(TARGET_URL, timeout=3)
        return response.status_code
    except Exception as e:
        return f"Error: {e}"

print(f"Lanzando {NUM_REQUESTS} peticiones a {TARGET_URL}...")
with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as executor:
    results = list(executor.map(send_request, range(NUM_REQUESTS)))

exitosas = sum(1 for r in results if r == 200)
print(f"Peticiones 200 OK: {exitosas} / {NUM_REQUESTS}")
