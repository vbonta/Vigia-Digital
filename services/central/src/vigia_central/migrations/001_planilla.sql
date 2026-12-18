-- 001 · Planilla, turnos y auditoría del servidor central.
--
-- La planilla no guarda un calendario: guarda las reglas (tipos de turno, patrones,
-- equipos, personal) y las excepciones (ausencias y reemplazos). El calendario y quién
-- está de turno se calculan en el servidor a partir de esto.
--
-- Las ausencias guardan solo el tipo y las fechas, sin texto libre: así no terminan en la
-- base diagnósticos ni otros datos de salud del personal.

-- Para impedir en la base que una persona tenga dos ausencias que se traslapen.
-- btree_gist es una extensión "de confianza": la puede crear el dueño de la base.
CREATE EXTENSION IF NOT EXISTS btree_gist SCHEMA public;

CREATE TABLE unit (
    id           text PRIMARY KEY
                 CHECK (id ~ '^[a-z0-9]+(-[a-z0-9]+)*$' AND length(id) <= 40),
    name         text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    handover_min integer NOT NULL DEFAULT 15 CHECK (handover_min BETWEEN 0 AND 120),
    min_staff    integer NOT NULL DEFAULT 2 CHECK (min_staff BETWEEN 1 AND 50)
);

CREATE TABLE shift_type (
    unit_id text NOT NULL REFERENCES unit ON DELETE CASCADE,
    code    text NOT NULL CHECK (code ~ '^[A-Z][A-Z0-9]{0,3}$'),
    name    text NOT NULL CHECK (length(name) BETWEEN 1 AND 40),
    starts  time NOT NULL,
    ends    time NOT NULL,
    PRIMARY KEY (unit_id, code),
    CHECK (ends <> starts)
);

CREATE TABLE rotation (
    unit_id text NOT NULL REFERENCES unit ON DELETE CASCADE,
    id      text NOT NULL CHECK (id ~ '^[a-z0-9]+(-[a-z0-9]+)*$' AND length(id) <= 40),
    name    text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    -- Códigos de turno separados por coma; "-" es día libre. Hasta 8 semanas.
    pattern text NOT NULL
            CHECK (pattern ~ '^([A-Z][A-Z0-9]{0,3}|-)(,([A-Z][A-Z0-9]{0,3}|-)){0,55}$'),
    anchor  date NOT NULL,
    PRIMARY KEY (unit_id, id)
);

CREATE TABLE team (
    unit_id     text NOT NULL REFERENCES unit ON DELETE CASCADE,
    id          text NOT NULL CHECK (id ~ '^[a-z0-9]+(-[a-z0-9]+)*$' AND length(id) <= 40),
    name        text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    rotation_id text NOT NULL,
    offset_days integer NOT NULL CHECK (offset_days BETWEEN 0 AND 55),
    PRIMARY KEY (unit_id, id),
    FOREIGN KEY (unit_id, rotation_id) REFERENCES rotation (unit_id, id)
);

CREATE TABLE staff (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    unit_id    text NOT NULL REFERENCES unit ON DELETE CASCADE,
    code       text NOT NULL CHECK (code ~ '^[a-z0-9]+(-[a-z0-9]+)*$' AND length(code) <= 40),
    full_name  text NOT NULL CHECK (length(full_name) BETWEEN 1 AND 80),
    -- Cuenta de Keycloak (preferred_username), si la persona tiene una.
    username   text CHECK (username IS NULL OR length(username) BETWEEN 1 AND 80),
    shift_role text NOT NULL CHECK (shift_role IN ('personal', 'jefatura')),
    team_id    text,
    -- Quien deja la planilla queda inactivo, no se borra: su historia sigue en la auditoría.
    active     boolean NOT NULL DEFAULT true,
    UNIQUE (unit_id, code),
    FOREIGN KEY (unit_id, team_id) REFERENCES team (unit_id, id)
);
CREATE UNIQUE INDEX staff_username_per_unit ON staff (unit_id, username)
    WHERE username IS NOT NULL AND active;

CREATE TABLE absence (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    staff_id   uuid NOT NULL REFERENCES staff ON DELETE CASCADE,
    kind       text NOT NULL
               CHECK (kind IN ('licencia', 'feriado', 'permiso', 'capacitacion', 'otro')),
    first_day  date NOT NULL,
    last_day   date NOT NULL,
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (last_day >= first_day AND last_day - first_day <= 366),
    CONSTRAINT absence_no_overlap
        EXCLUDE USING gist (staff_id WITH =, daterange(first_day, last_day, '[]') WITH &&)
);

CREATE TABLE extra_shift (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    staff_id   uuid NOT NULL REFERENCES staff ON DELETE CASCADE,
    unit_id    text NOT NULL,
    day        date NOT NULL,
    shift_code text NOT NULL,
    shift_role text NOT NULL CHECK (shift_role IN ('personal', 'jefatura')),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT extra_shift_once UNIQUE (staff_id, day, shift_code),
    -- Sin ON DELETE CASCADE: borrar un tipo de turno con reemplazos se rechaza.
    FOREIGN KEY (unit_id, shift_code) REFERENCES shift_type (unit_id, code)
);
CREATE INDEX extra_shift_unit_day ON extra_shift (unit_id, day);

-- Auditoría encadenada: cada entrada guarda el hash de la anterior. La base además
-- rechaza modificarla o borrarla.
CREATE TABLE audit_log (
    seq       bigint PRIMARY KEY CHECK (seq > 0),
    at        timestamptz NOT NULL,
    actor     text NOT NULL,
    action    text NOT NULL,
    unit_id   text,
    target    text,
    detail    text NOT NULL,  -- el JSON exacto que entró al hash
    prev_hash text NOT NULL CHECK (prev_hash ~ '^[0-9a-f]{64}$'),
    hash      text NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$')
);

CREATE FUNCTION audit_log_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'La auditoría no se puede modificar ni borrar'
        USING ERRCODE = 'insufficient_privilege';
END
$$;

CREATE TRIGGER audit_log_no_update_delete BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_immutable();
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_log_immutable();
