# Entorno de desarrollo

PostgreSQL y Keycloak en Docker, solo en la máquina local (escuchan en 127.0.0.1). Es la base de la etapa 2: el servidor central guarda sus datos en PostgreSQL y las cuentas, roles y doble factor viven en Keycloak.

Requisito: Docker Desktop abierto ("Engine running").

## 1. Claves aleatorias

Desde la raíz del repositorio, genera `infra/dev/.env`, que nunca se sube al repositorio:

```powershell
function New-Secret {
  $bytes = New-Object byte[] 18
  [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  ($bytes | ForEach-Object { $_.ToString("x2") }) -join ""
}
@"
POSTGRES_PASSWORD=$(New-Secret)
KEYCLOAK_DB_PASSWORD=$(New-Secret)
CENTRAL_DB_PASSWORD=$(New-Secret)
KEYCLOAK_ADMIN_PASSWORD=$(New-Secret)
"@ | Set-Content -Encoding ascii infra\dev\.env
```

Las claves de la base se fijan la primera vez que arranca PostgreSQL. Si ya lo habías levantado con otras, bórralo todo y parte de cero con `docker compose -f infra/dev/docker-compose.yml down -v` (pierdes los datos de desarrollo).

## 2. Levantar

```powershell
docker compose -f infra/dev/docker-compose.yml --env-file infra/dev/.env up -d
docker compose -f infra/dev/docker-compose.yml logs -f keycloak
```

La primera vez descarga las imágenes (unos minutos). Espera a ver una línea con `Keycloak 26.8` y `started`, y sal de los registros con Ctrl+C (Keycloak sigue corriendo).

El broker MQTT de Docker es opcional, porque en Windows puede haber un Mosquitto instalado como servicio en el mismo puerto: si lo necesitas, agrega `mosquitto` al final del comando `up -d`.

## 3. Entrar a la consola de Keycloak

Abre http://localhost:8080/admin con el usuario `admin` y la clave que muestra:

```powershell
(Get-Content infra\dev\.env | Select-String KEYCLOAK_ADMIN_PASSWORD) -replace ".*=", ""
```

Arriba a la izquierda, cambia del reino `master` al reino **vigia**. Ya trae:

| Qué | Cómo quedó |
| --- | --- |
| Roles | personal, jefatura, coordinacion, calidad, informatica |
| Unidades | grupo `/unidades/salud-mental` |
| Doble factor | obligatorio: cada cuenta nueva configura un código de 6 dígitos (Google o Microsoft Authenticator) en su primer inicio |
| Contraseñas | 12 caracteres como mínimo, distintas del usuario y del correo, sin repetir las últimas 5 |
| Fuerza bruta | tras 5 intentos fallidos, la cuenta espera 1 minuto, y más cada vez (hasta 15) |
| Sesiones | token de acceso de 5 minutos; la sesión se cierra tras 30 minutos sin uso o 12 horas en total |
| Registro | no hay registro público: las cuentas las crea la administración |
| Clientes | `vigia-panel` (web, con PKCE y sin secreto) y `vigia-api` (solo recibe tokens) |

## 4. Crear tu cuenta

En el reino **vigia**:

1. **Users → Create new user.** Escribe el nombre de usuario, el correo, el nombre y el apellido. En **Join groups**, elige `unidades / salud-mental`. Presiona **Create**.
2. Pestaña **Credentials → Set password.** Escribe una clave temporal y deja **Temporary** activado.
3. Pestaña **Role mapping → Assign role.** Cambia el filtro a **Filter by realm roles** y elige `jefatura`.

## 5. Probar el inicio de sesión con doble factor

En una ventana privada del navegador, abre http://localhost:8080/realms/vigia/account e inicia sesión con tu usuario y la clave temporal. Keycloak te pedirá:

1. una clave nueva, de al menos 12 caracteres;
2. escanear un código QR con Google Authenticator, Microsoft Authenticator o FreeOTP, y escribir el código de 6 dígitos.

Cierra sesión y vuelve a entrar: ahora te pide la clave **y** el código del celular.

Para ver la protección contra fuerza bruta, equivócate de clave 5 veces seguidas: la cuenta queda bloqueada un minuto.

## 6. Servidor central y panel de gestión

Con PostgreSQL y Keycloak corriendo, el servidor central guarda la planilla en la base `vigia_central`, verifica los tokens de Keycloak y sirve el panel de gestión en http://localhost:8100. Puesta en marcha: `services/central/README.md`.

## 7. Cliente de la app Android

Un reino creado antes de la etapa 3 no tiene el cliente `vigia-app`. Impórtalo una vez: consola de Keycloak → reino **vigia** → *Clients → Import client* → archivo `infra/dev/keycloak/client-vigia-app.json` → *Save*.

En `services/central/config.yaml`, la línea de aplicaciones permitidas debe incluir la app: `clients: [vigia-panel, vigia-app]`.

## Detener

```powershell
docker compose -f infra/dev/docker-compose.yml stop     # detiene y conserva los datos
docker compose -f infra/dev/docker-compose.yml down -v  # borra todo, incluidas las bases
```
