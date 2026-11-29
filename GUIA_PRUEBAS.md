# Tickets FISI – versión local: puesta en marcha y pruebas manuales

Componentes: `frontend` (Nginx) · `api` (FastAPI) · `db` (PostgreSQL con volumen) · `worker` (Outbox → SMTP).
Solo el puerto **8081** del frontend queda expuesto; la base de datos no publica puertos.

## 1. Preparar el repositorio

Crea una rama o carpeta nueva y no toques la versión del parcial (`parcial-hibrido`):

```powershell
git checkout -b version-local
```

Copia el contenido de este paquete a la raíz de esa rama. En esa rama ya no hacen falta `vercel/`, `supabase.sql`, `notificaciones/` ni el `docker-compose.yml` anterior.

## 2. Configurar `.env`

```powershell
copy .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"
```

Pega el resultado en `JWT_SECRET` y completa en `.env`:

- `POSTGRES_PASSWORD`: una clave sin símbolos como `@ : / # ?`.
- `SOPORTE_EMAIL`: el correo de soporte.
- `SMTP_PASS`: la API key de Resend.
- `SMTP_FROM`: el remitente que usabas en el parcial. Está en `vercel/api/enviar-email.py`.

Con el remitente de prueba `onboarding@resend.dev`, Resend solo entrega al correo con el que se registró la cuenta de Resend. Si el destinatario es otro, el envío será rechazado y el aviso quedará como fallido.

No subas `.env` a GitHub.

## 3. Levantar y crear usuarios

```powershell
docker compose up -d --build
docker compose ps
docker compose exec api python crear_usuarios.py jean.lavaud@unmsm.edu.pe soporte
docker compose exec api python crear_usuarios.py david.sandoval2@unmsm.edu.pe soporte
docker compose exec api python crear_usuarios.py docente.prueba@unmsm.edu.pe docente
```

Cada comando pide la contraseña por teclado. Abre http://localhost:8081.

Si necesitas reiniciar la base desde cero (se borran los datos):

```powershell
docker compose down -v
```

## 4. Consultas útiles

```powershell
docker compose exec db psql -U tickets -d tickets -c "select id, estado, intentos, left(ultimo_error,60) as error, proximo_intento from outbox order by id;"
docker compose exec db psql -U tickets -d tickets -c "select id, categoria, subcategoria, estado from tickets order by id;"
docker compose logs -f worker
```

## 5. Pruebas manuales

Para que la recuperación no tarde minutos, pon `BACKOFF_MAX_SEG=30` en `.env` mientras pruebas y ejecuta `docker compose up -d`.

Guarda como evidencia una captura de la pantalla y la salida de las consultas de cada prueba.

| ID | Prueba | Pasos | Resultado esperado |
|---|---|---|---|
| PF01 | Registro con internet | Inicia sesión como docente y registra un ticket. | El ticket aparece en la lista. El correo llega. En `outbox`, el estado es `enviada`. |
| PF02 | Registro sin internet | Desconecta el Wi-Fi de tu PC. Recarga http://localhost:8081, inicia sesión y registra un ticket. | La página carga y el ticket se registra. En `outbox`, el estado es `pendiente` y `ultimo_error` tiene un error de red. |
| PF03 | Fallo SMTP | Con internet, pon una `SMTP_PASS` incorrecta, ejecuta `docker compose up -d` y registra un ticket. | El ticket queda registrado. En `outbox`, `intentos` aumenta y `ultimo_error` muestra el rechazo. |
| PF04 | Recuperación | Reconecta el Wi-Fi o corrige `SMTP_PASS` y ejecuta `docker compose up -d`. Espera al siguiente reintento. | El aviso pasa a `enviada` y llega el correo. |
| PF05 | Reinicio | Ejecuta `docker compose restart` y luego `docker compose down` y `docker compose up -d` (**sin** `-v`). | Los tickets y los usuarios siguen ahí. |
| PF06 | Acceso desde la LAN | Obtén tu IP con `ipconfig`. Desde otro dispositivo de la misma red abre `http://IP:8081`. | La página carga y permite iniciar sesión. Si no abre, permite el puerto 8081 en el firewall de Windows. |
| PF07 | Estados | Inicia sesión como soporte. Marca un ticket como "En atención" y luego como "Resuelto". | Los cambios se conservan al recargar y tras reiniciar. |
| PF08 | Avisos pendientes | Ejecuta `docker compose stop worker`. Registra 3 tickets. Revisa `outbox` y ejecuta `docker compose start worker`. | Los 3 avisos están `pendiente` mientras el worker está apagado y pasan a `enviada` al encenderlo. |
| PF09 | Autenticación | Intenta iniciar sesión con una clave incorrecta. Luego ejecuta `curl.exe -i -X POST http://localhost:8081/api/tickets -H "Content-Type: application/json" -d "{}"`. | La clave incorrecta es rechazada. El POST sin token devuelve 401. |
| PF10 | Reportes simultáneos | `python pruebas/concurrencia.py --email docente.prueba@unmsm.edu.pe --password TuClave --n 20` | Todos se registran y hay tantos tickets y avisos como solicitudes. El script imprime los tiempos. |

Para PF10 y los demás, la tasa de notificación se calcula con una consulta:

```sql
select count(*) filter (where estado='enviada') as enviadas, count(*) as solicitadas from outbox;
```

## 6. Qué está verificado y qué no

**Verificado en un entorno de desarrollo (sin Docker, PostgreSQL real):**

- Atomicidad del ticket con su aviso.
- Reintentos con espera creciente y límite.
- Recuperación de avisos `procesando` huérfanos.
- Estados separados del ticket y del aviso.
- Roles y validación del catálogo.
- 25 solicitudes simultáneas.

**No verificado todavía (te toca a ti, y se reporta recién cuando lo ejecutes):**

- Construcción de las imágenes con Docker.
- Envío real por Resend.
- Interfaz en navegador.
- Todo lo que dice la tabla de la sección 5.

## 7. Limitaciones que conviene declarar en el artículo

- La entrega del aviso es *at-least-once*: ante una caída justo entre el envío y el registro del resultado, el correo puede repetirse. El asunto lleva el número de ticket para detectar duplicados.
- Tras `MAX_INTENTOS` el aviso queda `fallida`. Para reencolarlo: `update outbox set estado='pendiente', intentos=0, proximo_intento=now() where estado='fallida';`
- Hay un solo servidor y una sola base de datos, así que no hay alta disponibilidad. Los respaldos de PostgreSQL no están implementados.
- No hay limitación de intentos de login ni HTTPS: el tráfico circula sin cifrar dentro de la LAN.
- El catálogo de categorías está en `api/categorias.json`: agregar un equipo es editar ese archivo y reiniciar la API.
