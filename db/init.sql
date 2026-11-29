-- Se ejecuta solo la primera vez que se crea el volumen de PostgreSQL.

CREATE TABLE usuarios (
  id            SERIAL PRIMARY KEY,
  email         TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  rol           TEXT NOT NULL CHECK (rol IN ('docente', 'soporte')),
  creado_en     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Estado del TICKET (la atención). El estado del aviso vive en "outbox".
CREATE TABLE tickets (
  id             BIGSERIAL PRIMARY KEY,
  usuario_id     INT NOT NULL REFERENCES usuarios(id),
  pabellon       TEXT NOT NULL,
  laboratorio    TEXT NOT NULL,
  categoria      TEXT NOT NULL,
  subcategoria   TEXT NOT NULL,
  afectados      TEXT,
  comentario     TEXT,
  estado         TEXT NOT NULL DEFAULT 'Registrado'
                 CHECK (estado IN ('Registrado', 'En atención', 'Resuelto')),
  creado_en      TIMESTAMPTZ NOT NULL DEFAULT now(),
  actualizado_en TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Bandeja de salida (patrón Transactional Outbox): un aviso por ticket.
-- Se inserta en la MISMA transacción que el ticket.
CREATE TABLE outbox (
  id              BIGSERIAL PRIMARY KEY,
  ticket_id       BIGINT NOT NULL UNIQUE REFERENCES tickets(id),
  estado          TEXT NOT NULL DEFAULT 'pendiente'
                  CHECK (estado IN ('pendiente', 'procesando', 'enviada', 'fallida')),
  intentos        INT NOT NULL DEFAULT 0,
  ultimo_error    TEXT,
  proximo_intento TIMESTAMPTZ NOT NULL DEFAULT now(),
  bloqueado_hasta TIMESTAMPTZ,
  creado_en       TIMESTAMPTZ NOT NULL DEFAULT now(),
  enviado_en      TIMESTAMPTZ
);

CREATE INDEX idx_outbox_cola ON outbox (estado, proximo_intento);
CREATE INDEX idx_tickets_usuario ON tickets (usuario_id);
