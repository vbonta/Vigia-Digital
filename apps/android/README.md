# App Android del personal

La alarma de caída llega al celular: suena con el volumen de alarma (aunque el teléfono esté en silencio), vibra y se abre a pantalla completa sobre la pantalla de bloqueo, con la sala y la cama. Desde ahí se **toma** la alerta (la estación de enfermería muestra «En atención · tu nombre») y se **cierra** con su resultado.

| Pieza | Cómo |
| --- | --- |
| Inicio de sesión | Keycloak en el navegador del teléfono (clave + código de 6 dígitos), con AppAuth y PKCE. La app nunca ve la clave |
| Conexión | Servicio en primer plano con un WebSocket permanente al servidor central; se reconecta solo (1, 2, 4… hasta 30 s) y renueva el token antes de que venza |
| Alarma | Suena mientras haya alertas **sin tomar** en una unidad donde puedes actuar. Se apaga apenas alguien la toma, desde la estación o desde cualquier celular |
| Quién recibe | Por ahora, todo el personal de la unidad con la app abierta. El filtro por turno llega cuando retomemos la planilla |
| Datos | Sala, cama y tipo de alerta. Nunca el nombre del paciente |

El código está en Kotlin, sin Android Studio: lo compila GitHub Actions en cada push (`.github/workflows/ci.yml`, trabajo `android`), corre las pruebas y deja el APK como artefacto.

## Clave de firma (una sola vez por repositorio)

Android instala un APK encima de otro solo si los dos están firmados con la misma clave; si no, hay que desinstalar la app y volver a iniciar sesión. GitHub Actions no conserva nada entre una ejecución y otra, así que la clave vive en dos secretos del repositorio.

1. En el PC, con el entorno virtual activado:

   ```powershell
   python tools/crear_firma_android.py
   ```

   Crea la clave en `%USERPROFILE%\.vigia`, fuera del repositorio (el script se niega a dejarla dentro), y muestra su huella SHA-256.

2. En GitHub: el repositorio → *Settings → Secrets and variables → Actions → New repository secret*. Crea `ANDROID_FIRMA_BASE64` y `ANDROID_FIRMA_CLAVE`; el script muestra el comando que copia cada valor al portapapeles.

3. Guarda una copia de `%USERPROFILE%\.vigia` en un lugar seguro. Si se pierde, se crea otra con `--reemplazar` y cada teléfono desinstala la app una vez.

En cada ejecución, el paso *Clave de firma* muestra la huella con que se firmó el APK: debe ser la misma que mostró el script. Sin los secretos, el APK sale igual pero con una llave distinta cada vez, y Actions lo avisa.

Es una clave de desarrollo, solo para las compilaciones de prueba. La versión para los teléfonos del hospital usará otra clave.

## Probarla con el teléfono por USB

En desarrollo, el teléfono habla con el PC por el cable USB gracias a `adb reverse`: para la app, `localhost:8080` (Keycloak) y `localhost:8100` (servidor central) son los del PC. No importa el Wi‑Fi.

### 1. Una sola vez: adb y depuración USB

1. Descarga **SDK Platform-Tools para Windows** desde https://developer.android.com/tools/releases/platform-tools y descomprime la carpeta `platform-tools` en `C:\platform-tools`.
2. En el teléfono: *Ajustes → Acerca del teléfono* → toca **Número de compilación** siete veces. Luego, en *Ajustes → Sistema → Opciones de desarrollador*, activa **Depuración por USB**.
3. Conecta el cable y acepta en el teléfono «¿Permitir depuración por USB?».

```powershell
C:\platform-tools\adb devices
```

Debe aparecer tu teléfono con la palabra `device` (no `unauthorized`).

### 2. Instalar el APK

En GitHub: *Actions* → la última ejecución en verde → *Artifacts* → **vigia-app-debug**. Descomprime el zip y:

```powershell
C:\platform-tools\adb install -r $HOME\Downloads\vigia-app-debug\app-debug.apk
```

### 3. Cada vez que conectes el cable

```powershell
C:\platform-tools\adb reverse tcp:8080 tcp:8080
C:\platform-tools\adb reverse tcp:8100 tcp:8100
```

### 4. En la app

1. La app abre en la pantalla de inicio de sesión: toca **Iniciar sesión** y entra con tu usuario del reino vigia (por ejemplo, `victor`). Al volver, la recepción de alertas se activa sola.
2. La pantalla principal tiene tres secciones en la barra de abajo:
   - **Alertas**: el estado de la recepción, el resumen (sin tomar, en atención, salas vigiladas), las alertas activas y las cerradas recientemente.
   - **Unidad**: si la estación está conectada, los avisos técnicos y las salas con su estado.
   - **Ajustes**: tu cuenta, los permisos de la alarma, **Probar alarma**, el servidor y **Cerrar sesión**.
3. En **Ajustes → Permisos de la alarma**, da los que digan **Permitir**: notificaciones, alarma a pantalla completa y sin límite de batería.
4. Arriba debe decir **En línea** en verde.

## Si algo falla

| Síntoma | Causa probable |
| --- | --- |
| «No se pudo contactar a Keycloak» | Falta `adb reverse tcp:8080 tcp:8080`, o Keycloak no está corriendo |
| Keycloak dice *Invalid parameter: redirect_uri* o *Client not found* | Falta importar el cliente `vigia-app` en Keycloak (ver `services/central/README.md`) |
| «Sin conexión» en rojo | Falta `adb reverse tcp:8100 tcp:8100`, o el servidor central no está corriendo |
| Al instalar: `INSTALL_FAILED_UPDATE_INCOMPATIBLE` | El APK nuevo está firmado con otra clave. Desinstala una vez (`adb uninstall cl.vigiadigital.app`) e instala; para que no se repita, ver «Clave de firma» |
| «El servidor rechazó la sesión» justo después de iniciar sesión | En `services/central/config.yaml` falta `vigia-app` en `oidc.clients` (el servidor central lo avisa al arrancar) |
| «Sin permiso» | Tu rol no recibe alertas (informática) o tu cuenta no está en una unidad |
| Al tomar: «El usuario … no está en el personal de esta unidad» | En el maestro falta vincular tu cuenta: `vigia-master personal usuario <id> victor` |
| Al tomar: «La unidad no está conectada al servidor central» | El maestro no tiene el enlace configurado o está apagado |
| No se abre a pantalla completa | Falta el permiso de alarma a pantalla completa (Android 14 o más) |

## Pruebas

Las pruebas de la lógica (mensajes con el servidor, cuándo suena, esperas de reconexión, renovación del token) corren en la JVM, en GitHub Actions:

```
gradle -p apps/android testDebugUnitTest
```
