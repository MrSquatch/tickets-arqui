"""Worker de notificaciones (patrón Transactional Outbox).

Lee la tabla outbox, envía el correo por SMTP y registra el resultado.
- Entrega "al menos una vez" (at-least-once): si el proceso se cae después de enviar
  y antes de marcar la fila como enviada, el correo puede repetirse. El asunto lleva
  el número de ticket para poder identificar duplicados.
- Reintentos con espera creciente (backoff exponencial con tope) y límite de intentos.
- Filas "procesando" cuyo bloqueo venció se recuperan (el worker pudo caerse a medias).
"""
import os, ssl, time, smtplib
from datetime import timezone, timedelta
from email.message import EmailMessage
from email.utils import formatdate

import psycopg2
import psycopg2.extras

DATABASE_URL = os.environ["DATABASE_URL"]
SOPORTE_EMAIL = [e.strip() for e in os.environ["SOPORTE_EMAIL"].split(",") if e.strip()]
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
SMTP_FROM = os.environ.get("SMTP_FROM") or SMTP_USER or "tickets@localhost"
MAX_INTENTOS = int(os.environ.get("MAX_INTENTOS", "10"))
BACKOFF_BASE = float(os.environ.get("BACKOFF_BASE_SEG", "10"))
BACKOFF_MAX = float(os.environ.get("BACKOFF_MAX_SEG", "300"))
POLL = float(os.environ.get("WORKER_POLL_SEG", "3"))
LIMA = timezone(timedelta(hours=-5))  # Perú: UTC-5, sin horario de verano
BLOQUEO_SEG = 120  # tiempo máximo que una fila puede estar "procesando"


def reclamar(cur):
    """Toma UN aviso listo para procesar y lo marca 'procesando' (sin bloquear a otros workers)."""
    cur.execute(
        "update outbox set estado='procesando', intentos=intentos+1, "
        "       bloqueado_hasta = now() + %s * interval '1 second' "
        "where id = (select id from outbox "
        "            where (estado='pendiente' and proximo_intento <= now()) "
        "               or (estado='procesando' and bloqueado_hasta < now()) "
        "            order by id for update skip locked limit 1) "
        "returning id, ticket_id, intentos", (BLOQUEO_SEG,))
    return cur.fetchone()


def cargar_ticket(cur, ticket_id):
    cur.execute(
        "select t.id, t.pabellon, t.laboratorio, t.categoria, t.subcategoria, t.afectados, "
        "       t.comentario, t.creado_en, u.email as docente "
        "from tickets t join usuarios u on u.id = t.usuario_id where t.id = %s", (ticket_id,))
    return cur.fetchone()


def armar_correo(t):
    msg = EmailMessage()
    msg["Subject"] = (f"[Tickets FISI] #{t['id']} {t['categoria']}: {t['subcategoria']} "
                      f"(Lab {t['laboratorio']}, {t['pabellon']})")
    msg["From"] = SMTP_FROM
    msg["To"] = ", ".join(SOPORTE_EMAIL)
    msg["Date"] = formatdate(localtime=True)
    msg.set_content(
        f"Se registró un nuevo ticket de incidencia técnica.\n\n"
        f"Ticket:        #{t['id']}\n"
        f"Pabellón:      {t['pabellon']}\n"
        f"Laboratorio:   {t['laboratorio']}\n"
        f"Categoría:     {t['categoria']}\n"
        f"Subcategoría:  {t['subcategoria']}\n"
        f"Afectados:     {t['afectados'] or 'No aplica'}\n"
        f"Reportado por: {t['docente']}\n"
        f"Fecha:         {t['creado_en'].astimezone(LIMA):%d/%m/%Y %H:%M}\n\n"
        f"Comentario del docente:\n{t['comentario'] or 'Sin comentarios adicionales'}\n")
    return msg


def enviar(t):
    if not SMTP_HOST:
        print(f"[SIMULADO] correo por ticket #{t['id']} (SMTP_HOST vacío)", flush=True)
        return
    msg = armar_correo(t)
    if SMTP_PORT == 465:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20, context=ssl.create_default_context()) as s:
            if SMTP_USER:
                s.login(SMTP_USER, SMTP_PASS)
            s.send_message(msg)
    else:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
            s.starttls(context=ssl.create_default_context())
            if SMTP_USER:
                s.login(SMTP_USER, SMTP_PASS)
            s.send_message(msg)


def marcar_enviada(cur, outbox_id):
    cur.execute("update outbox set estado='enviada', enviado_en=now(), ultimo_error=null, "
                "bloqueado_hasta=null where id=%s", (outbox_id,))


def registrar_fallo(cur, outbox_id, intentos, error):
    error = str(error)[:500]
    if intentos >= MAX_INTENTOS:
        cur.execute("update outbox set estado='fallida', ultimo_error=%s, bloqueado_hasta=null where id=%s",
                    (error, outbox_id))
        print(f"  aviso {outbox_id}: FALLIDO tras {intentos} intentos", flush=True)
    else:
        espera = min(BACKOFF_BASE * 2 ** (intentos - 1), BACKOFF_MAX)
        cur.execute("update outbox set estado='pendiente', ultimo_error=%s, bloqueado_hasta=null, "
                    "proximo_intento = now() + %s * interval '1 second' where id=%s",
                    (error, espera, outbox_id))
        print(f"  aviso {outbox_id}: intento {intentos}/{MAX_INTENTOS} falló; reintento en {espera:.0f} s", flush=True)


def procesar_uno(cur):
    fila = reclamar(cur)
    if not fila:
        return False
    t = cargar_ticket(cur, fila["ticket_id"])
    print(f"Procesando aviso {fila['id']} (ticket #{t['id']}, intento {fila['intentos']})", flush=True)
    try:
        enviar(t)
    except Exception as e:  # cualquier fallo de red/SMTP
        registrar_fallo(cur, fila["id"], fila["intentos"], f"{type(e).__name__}: {e}")
    else:
        marcar_enviada(cur, fila["id"])
        print(f"  aviso {fila['id']}: enviado", flush=True)
    return True


def main():
    modo = f"SMTP {SMTP_HOST}:{SMTP_PORT}" if SMTP_HOST else "SIMULADO (sin SMTP)"
    print(f"Worker iniciado. Envío: {modo}. Destino: {SOPORTE_EMAIL}. "
          f"Máx. intentos: {MAX_INTENTOS}", flush=True)
    while True:
        try:
            con = psycopg2.connect(DATABASE_URL, connect_timeout=5)
            con.autocommit = True  # cada UPDATE se confirma por separado
            cur = con.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            while True:
                if not procesar_uno(cur):
                    time.sleep(POLL)
        except Exception as e:  # base de datos no disponible: reconectar
            print("Sin conexión a la base de datos, reintento en 5 s:", e, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
