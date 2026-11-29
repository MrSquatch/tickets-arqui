"""Envía N reportes simultáneos y mide el tiempo de registro (solo biblioteca estándar).

Uso:
  python pruebas/concurrencia.py --url http://localhost:8081 --email docente.prueba@unmsm.edu.pe --password TuClave --n 20

No es una prueba de carga ni de escalabilidad: comprueba que reportes simultáneos
se registran sin pérdida y registra el tiempo de respuesta de POST /tickets.
"""
import argparse, json, statistics, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

p = argparse.ArgumentParser()
p.add_argument("--url", default="http://localhost:8081")
p.add_argument("--email", required=True)
p.add_argument("--password", required=True)
p.add_argument("--n", type=int, default=20)
a = p.parse_args()


def llamar(ruta, cuerpo, token=None):
    req = urllib.request.Request(a.url + "/api" + ruta, data=json.dumps(cuerpo).encode(),
                                 headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read()), time.perf_counter() - t0
    except urllib.error.HTTPError as e:
        return e.code, None, time.perf_counter() - t0


st, d, _ = llamar("/login", {"email": a.email, "password": a.password})
if st != 200:
    raise SystemExit(f"Login falló ({st}).")
token = d["access_token"]
ticket = {"pabellon": "Nuevo pabellón", "laboratorio": "1", "categoria": "proyector",
          "subcategoria": "No enciende", "comentario": "prueba de concurrencia"}

t0 = time.perf_counter()
with ThreadPoolExecutor(max_workers=a.n) as ex:
    resultados = list(ex.map(lambda _: llamar("/tickets", ticket, token), range(a.n)))
total = time.perf_counter() - t0

ok = [r for r in resultados if r[0] == 201]
ids = sorted(r[1]["id"] for r in ok)
tiempos = [r[2] * 1000 for r in ok]
print(f"Solicitudes enviadas:   {a.n}")
print(f"Registradas (201):      {len(ok)}  ({100 * len(ok) / a.n:.0f} %)")
print(f"IDs distintos:          {len(set(ids))}")
if tiempos:
    print(f"Tiempo de registro ms:  mín {min(tiempos):.0f} | media {statistics.mean(tiempos):.0f} | máx {max(tiempos):.0f}")
print(f"Duración total:         {total:.2f} s")
print("Verifica en la base de datos que existan tantos tickets (y avisos) como registradas.")
