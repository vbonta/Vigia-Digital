#!/bin/sh
# Crea una base y un usuario por componente, cada uno con su propia clave (menor privilegio).
# Corre solo la primera vez, cuando el volumen de PostgreSQL está vacío.
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
     -v kc_pw="$KEYCLOAK_DB_PASSWORD" -v central_pw="$CENTRAL_DB_PASSWORD" <<'EOSQL'
CREATE ROLE keycloak LOGIN PASSWORD :'kc_pw';
CREATE DATABASE keycloak OWNER keycloak;
CREATE ROLE vigia_central LOGIN PASSWORD :'central_pw';
CREATE DATABASE vigia_central OWNER vigia_central;
REVOKE ALL ON DATABASE keycloak FROM PUBLIC;
REVOKE ALL ON DATABASE vigia_central FROM PUBLIC;
EOSQL
