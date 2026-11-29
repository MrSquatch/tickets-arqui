"""API de Tickets FISI (versión local).

- Autenticación propia: contraseñas con argon2 y sesiones con JWT.
- Registro de tickets con Transactional Outbox: el ticket y su aviso pendiente
  se guardan en UNA sola transacción de PostgreSQL.
- El envío del correo NO ocurre aquí: lo hace el worker leyendo la tabla outbox.
"""
import os, json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
import psycopg2
import psycopg2.extras
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

DATABASE_URL = os.environ["DATABASE_URL"]
JWT_SECRET = os.environ["JWT_SECRET"]
JWT_EXPIRA_MIN = int(os.environ.get("JWT_EXPIRA_MIN", "480"))

# El catálogo (categorías, subcategorías, pabellones, laboratorios) es configuración.
with open(os.path.join(os.path.dirname(__file__), "categorias.json"), encoding="utf-8") as f:
    CATALOGO = json.load(f)
CATEGORIAS = {c["id"]: c for c in CATALOGO["categorias"]}

# Estados del TICKET (el estado del aviso vive en la tabla outbox).
TRANSICIONES = {
    "Registrado": ["En atención", "Resuelto"],
    "En atención": ["Resuelto"],
}

ph = PasswordHasher()
app = FastAPI(title="Tickets FISI")


@contextmanager
def conexion():
    """Una conexión = una transacción: confirma al salir o revierte si hay error."""
    con = psycopg2.connect(DATABASE_URL, connect_timeout=5)
    try:
        with con:
            with con.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                yield cur
    finally:
        con.close()


# ---------- Modelos ----------
class LoginIn(BaseModel):
    email: str
    password: str


class TicketIn(BaseModel):
    pabellon: str
    laboratorio: str
    categoria: str          # id de categoría, p. ej. "proyector"
    subcategoria: str
    afectados: Optional[str] = None
    comentario: Optional[str] = Field(default=None, max_length=500)


class EstadoIn(BaseModel):
    estado: str


# ---------- Autenticación ----------
def usuario_actual(authorization: str = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Falta el token")
    try:
        datos = jwt.decode(authorization[7:], JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "Sesión inválida o expirada")
    return {"id": int(datos["sub"]), "email": datos["email"], "rol": datos["rol"]}


@app.post("/login")
def login(d: LoginIn):
    with conexion() as cur:
        cur.execute("select id, email, password_hash, rol from usuarios where lower(email)=lower(%s)",
                    (d.email.strip(),))
        u = cur.fetchone()
    if not u:
        raise HTTPException(401, "Correo o contraseña incorrectos")
    try:
        ph.verify(u["password_hash"], d.password)
    except (VerifyMismatchError, InvalidHashError):
        raise HTTPException(401, "Correo o contraseña incorrectos")
    exp = datetime.now(timezone.utc) + timedelta(minutes=JWT_EXPIRA_MIN)
    token = jwt.encode({"sub": str(u["id"]), "email": u["email"], "rol": u["rol"], "exp": exp},
                       JWT_SECRET, algorithm="HS256")
    return {"access_token": token, "email": u["email"], "rol": u["rol"]}


# ---------- Utilidades ----------
@app.get("/salud")
def salud():
    with conexion() as cur:
        cur.execute("select 1")
    return {"ok": True}


@app.get("/categorias")
def categorias():
    return CATALOGO


# ---------- Tickets ----------
@app.post("/tickets", status_code=201)
def crear_ticket(t: TicketIn, u=Depends(usuario_actual)):
    cat = CATEGORIAS.get(t.categoria)
    if not cat:
        raise HTTPException(400, "Categoría inválida")
    if t.subcategoria not in cat["subcategorias"]:
        raise HTTPException(400, "Subcategoría inválida para esa categoría")
    if t.pabellon not in CATALOGO["pabellones"]:
        raise HTTPException(400, "Pabellón inválido")
    if t.laboratorio not in CATALOGO["laboratorios"]:
        raise HTTPException(400, "Laboratorio inválido")
    if cat["pide_afectados"]:
        if t.afectados not in CATALOGO["afectados"]:
            raise HTTPException(400, "Indica la cantidad de equipos afectados")
        afectados = t.afectados
    else:
        afectados = None
    comentario = (t.comentario or "").strip() or None

    # Transactional Outbox: ticket y aviso pendiente en la MISMA transacción.
    with conexion() as cur:
        cur.execute(
            "insert into tickets (usuario_id, pabellon, laboratorio, categoria, subcategoria, afectados, comentario) "
            "values (%s,%s,%s,%s,%s,%s,%s) returning id",
            (u["id"], t.pabellon, t.laboratorio, cat["nombre"], t.subcategoria, afectados, comentario))
        id_ = cur.fetchone()["id"]
        cur.execute("insert into outbox (ticket_id) values (%s)", (id_,))
    return {"id": id_, "estado": "Registrado", "notificacion": "pendiente"}


@app.get("/tickets")
def listar_tickets(u=Depends(usuario_actual)):
    es_soporte = u["rol"] == "soporte"
    filtro = "" if es_soporte else "where t.usuario_id = %(uid)s"
    with conexion() as cur:
        cur.execute(
            "select t.id, t.pabellon, t.laboratorio, t.categoria, t.subcategoria, t.afectados, "
            "       t.comentario, t.estado, t.creado_en, usr.email as docente, "
            "       o.estado as notificacion, o.intentos, o.ultimo_error "
            "from tickets t join usuarios usr on usr.id = t.usuario_id "
            "left join outbox o on o.ticket_id = t.id " + filtro +
            " order by t.id desc limit 100", {"uid": u["id"]})
        filas = cur.fetchall()
    if not es_soporte:
        for f in filas:
            f.pop("ultimo_error", None)
    return filas


@app.patch("/tickets/{id_}/estado")
def cambiar_estado(id_: int, e: EstadoIn, u=Depends(usuario_actual)):
    if u["rol"] != "soporte":
        raise HTTPException(403, "Solo el personal de soporte puede cambiar el estado")
    with conexion() as cur:
        cur.execute("select estado from tickets where id=%s for update", (id_,))
        fila = cur.fetchone()
        if not fila:
            raise HTTPException(404, "El ticket no existe")
        if e.estado not in TRANSICIONES.get(fila["estado"], []):
            raise HTTPException(400, f"Transición inválida: {fila['estado']} -> {e.estado}")
        cur.execute("update tickets set estado=%s, actualizado_en=now() where id=%s", (e.estado, id_))
    return {"id": id_, "estado": e.estado}
