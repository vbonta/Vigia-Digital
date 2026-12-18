-- 002 · Enlace de los nodos maestros con el servidor central.
--
-- Cada unidad tiene un token con el que su nodo maestro se identifica. Aquí se guarda solo
-- su hash SHA-256: una copia de la base no sirve para hacerse pasar por un maestro.

CREATE TABLE master_link (
    unit_id    text PRIMARY KEY REFERENCES unit ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by text NOT NULL
);
