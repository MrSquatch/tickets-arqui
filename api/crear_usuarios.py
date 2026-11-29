"""Crea o actualiza un usuario (contraseña con hash argon2).

Uso (dentro del contenedor):
  docker compose exec api python crear_usuarios.py correo@unmsm.edu.pe soporte
  docker compose exec api python crear_usuarios.py correo@unmsm.edu.pe docente --password MiClave123
"""
import os, sys, argparse, getpass
import psycopg2
from argon2 import PasswordHasher

p = argparse.ArgumentParser()
p.add_argument("email")
p.add_argument("rol", choices=["docente", "soporte"])
p.add_argument("--password", help="Si se omite, se pide por teclado.")
a = p.parse_args()

clave = a.password or getpass.getpass("Contraseña (mínimo 8 caracteres): ")
if len(clave) < 8:
    sys.exit("La contraseña debe tener al menos 8 caracteres.")

con = psycopg2.connect(os.environ["DATABASE_URL"])
with con, con.cursor() as cur:
    cur.execute(
        "insert into usuarios (email, password_hash, rol) values (lower(%s), %s, %s) "
        "on conflict (email) do update set password_hash = excluded.password_hash, rol = excluded.rol",
        (a.email.strip(), PasswordHasher().hash(clave), a.rol))
con.close()
print(f"Usuario {a.email.lower()} ({a.rol}) listo.")
