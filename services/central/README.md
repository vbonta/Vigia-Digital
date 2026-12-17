# Servidor central

Uno por hospital. Verifica las identidades que entrega Keycloak, conoce las unidades del hospital y sirve el **panel de gestión** (jefaturas, coordinación, calidad e informática). En las siguientes partes de la etapa 2 guardará la planilla en PostgreSQL, activará los turnos automáticamente y concentrará la auditoría.

Las unidades no dependen de él: si el servidor central se cae, los nodos, el maestro y la estación de enfermería siguen detectando y alertando.

## Cómo se protege

| Qué | Cómo |
| --- | --- |
| Inicio de sesión | Flujo de código de autorización con **PKCE S256** contra Keycloak: clave + código de 6 dígitos. El panel nunca ve la clave |
| Tokens | Solo en la memoria de la pestaña, nunca en `localStorage` ni en cookies. Duran 5 minutos y se renuevan solos mientras se usa el panel |
| Verificación en la API | Firma con las claves públicas del reino (solo algoritmos asimétricos: nunca `none` ni HS256), emisor, audiencia `vigia-api`, vigencia, tipo de token y aplicación que lo pidió |
| Respuesta de Keycloak | `state` y `nonce` aleatorios de un solo uso; si Keycloak informa el emisor (RFC 9207), debe ser el esperado |
| Rotación de claves | Si llega una clave desconocida, se vuelve a pedir el JWKS, como máximo una vez por minuto. Si Keycloak se cae, los tokens ya firmados se siguen aceptando hasta que venzan |
| Computadores compartidos | Tras 15 minutos sin teclado ni mouse, aviso y cierre de sesión **también en Keycloak** (no basta con recargar para volver a entrar) |
| Errores | 401 sin token o con uno inválido, 403 sin el rol o la unidad, 503 si Keycloak no responde. El motivo exacto va al registro, no al navegador |
| Cabeceras | Política de contenido estricta (scripts solo del propio servidor, conexiones solo a la API y a Keycloak), sin marcos y sin referer |

### Quién ve qué

| Rol | Unidades | Datos clínicos |
| --- | --- | --- |
| personal | las suyas | sí, de sus unidades |
| jefatura | las suyas | sí; además maneja la planilla y los turnos |
| coordinacion | las suyas | sí; además maneja la planilla y los turnos |
| calidad | todo el hospital | sí, para el análisis de casos y los planes de mejora |
| informatica | todo el hospital | **no**: solo equipos, cámaras, nodos y estaciones |

Las unidades de una persona son sus grupos `/unidades/<id>` en Keycloak. Un rol de unidad sin unidad asignada no ve nada.

## Ponerlo en marcha (Windows, PowerShell)

Requisitos: Keycloak corriendo (ver `infra/dev/README.md`) y una cuenta del reino **vigia** con rol y unidad.

```powershell
cd C:\Users\Victor\Proyectos\Vigia-Digital
.\.venv\Scripts\Activate.ps1
pip install -e "services/central[dev]"
copy services\central\config.example.yaml services\central\config.yaml

# Revisa que el servidor central pueda leer las claves de Keycloak
vigia-central --config services/central/config.yaml comprobar

# Inicia la API y el panel de gestión
vigia-central --config services/central/config.yaml servir
```

Abre http://localhost:8100 y presiona **Iniciar sesión**. Keycloak pide tu clave y el código del celular, y te devuelve al panel, que muestra tu cuenta, tus roles y las unidades que puedes ver.

## API

| Método y ruta | Acceso | Respuesta |
| --- | --- | --- |
| `GET /api/configuracion` | público | Lo que el panel necesita para iniciar sesión (sin secretos) |
| `GET /api/salud` | público | `200` si hay claves de Keycloak, `503` si no |
| `GET /api/yo` | con sesión | Usuario, nombre, correo, roles, unidades, unidades visibles |
| `GET /api/unidades` | con sesión | Unidades que esta persona puede ver |
| `GET /api/unidades/{id}` | con sesión y acceso a la unidad | La unidad, o `403` (también si no existe, para no revelar cuáles hay) |

Para probarla a mano con un token del panel: en el navegador, F12 → Red → cualquier llamada a `/api/yo` → cabecera `Authorization`.

## Si algo falla

| Síntoma | Causa probable |
| --- | --- |
| `comprobar` dice que no pudo leer el JWKS | Keycloak no está corriendo: `docker compose -f infra/dev/docker-compose.yml ps` |
| Keycloak dice *Invalid parameter: redirect_uri* | `web.public_url` no está entre las direcciones del cliente `vigia-panel` (por defecto, `http://localhost:8100/*`) |
| «Tu sesión no es válida» apenas entras | El emisor no calza: abre Keycloak con la misma dirección que `oidc.issuer` (`localhost`, no `127.0.0.1`) |
| «Tu cuenta no tiene un rol asignado» | Asigna un rol del reino en Keycloak (*Role mapping*) y vuelve a entrar |
| «Ninguna» en unidades que puedes ver | La cuenta no está en un grupo `/unidades/<id>`, o el `id` no está en `units` de `config.yaml` |

## Pruebas

```powershell
pytest services/central/tests
node --test "services/central/tests/js/*.test.mjs"
```

Las pruebas de Python generan sus propias claves y firman tokens con la misma forma que los de Keycloak: expirados, de otro reino, de otra audiencia, alterados, sin firma, firmados con HS256 usando la clave pública, con claves rotadas y con Keycloak caído.
