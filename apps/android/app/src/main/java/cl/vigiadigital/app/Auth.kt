package cl.vigiadigital.app

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Handler
import android.os.Looper
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import net.openid.appauth.AppAuthConfiguration
import net.openid.appauth.AuthState
import net.openid.appauth.AuthorizationException
import net.openid.appauth.AuthorizationRequest
import net.openid.appauth.AuthorizationResponse
import net.openid.appauth.AuthorizationService
import net.openid.appauth.AuthorizationServiceConfiguration
import net.openid.appauth.ResponseTypeValues
import net.openid.appauth.connectivity.ConnectionBuilder
import org.json.JSONException

/**
 * Inicio de sesión con Keycloak (AppAuth): código de autorización con PKCE en el navegador
 * del teléfono, que pide clave y código de 6 dígitos. La app nunca ve la clave.
 *
 * La sesión (incluido el token de renovación) se guarda en el almacenamiento privado de la
 * app, que no se respalda (allowBackup=false). Todos los métodos se usan desde el hilo
 * principal.
 */
class Auth(context: Context) {
    private val appContext = context.applicationContext
    private val settings = AppSettings(appContext)
    private val prefs = appContext.getSharedPreferences("sesion", Context.MODE_PRIVATE)
    private val service = AuthorizationService(
        appContext,
        AppAuthConfiguration.Builder()
            .setConnectionBuilder(LocalConnectionBuilder)
            // En desarrollo el emisor es http://localhost (por el cable USB). La configuración
            // de red de Android impide http hacia cualquier otro lugar.
            .setSkipIssuerHttpsCheck(true)
            .build(),
    )
    private val main = Handler(Looper.getMainLooper())

    var state: AuthState = load()
        private set

    val isLoggedIn: Boolean
        get() = state.isAuthorized && state.refreshToken != null

    val accessTokenExpiresAtMs: Long?
        get() = state.accessTokenExpirationTime

    sealed interface TokenResult {
        data class Token(val value: String) : TokenResult
        /** Keycloak ya no acepta la sesión: hay que volver a iniciar sesión. */
        data class Expired(val message: String) : TokenResult
        /** Falla pasajera (red, servidor): se puede reintentar. */
        data class Failed(val message: String) : TokenResult
    }

    fun startLogin(onIntent: (Intent) -> Unit, onError: (String) -> Unit) {
        AuthorizationServiceConfiguration.fetchFromIssuer(
            Uri.parse(settings.issuer),
            { config, error ->
                if (config == null) {
                    onError("No se pudo contactar a Keycloak: ${describe(error)}")
                } else {
                    state = AuthState(config)
                    val request = AuthorizationRequest.Builder(
                        config,
                        AppSettings.CLIENT_ID,
                        ResponseTypeValues.CODE,
                        Uri.parse(AppSettings.REDIRECT_URI),
                    ).setScope("openid").build()
                    onIntent(service.getAuthorizationRequestIntent(request))
                }
            },
            LocalConnectionBuilder,
        )
    }

    fun finishLogin(data: Intent?, onDone: (String?) -> Unit) {
        if (data == null) {
            onDone("Se canceló el inicio de sesión")
            return
        }
        val response = AuthorizationResponse.fromIntent(data)
        val error = AuthorizationException.fromIntent(data)
        if (response == null) {
            onDone(describe(error))
            return
        }
        state.update(response, null as AuthorizationException?)
        service.performTokenRequest(response.createTokenExchangeRequest()) { tokens, tokenError ->
            state.update(tokens, tokenError)
            save()
            onDone(if (tokens == null) describe(tokenError) else null)
        }
    }

    fun withFreshToken(forceRefresh: Boolean = false, callback: (TokenResult) -> Unit) {
        if (!isLoggedIn) {
            callback(TokenResult.Expired("Inicia sesión en la app"))
            return
        }
        if (forceRefresh) state.needsTokenRefresh = true
        state.performActionWithFreshTokens(service) { accessToken, _, error ->
            save()
            callback(
                when {
                    accessToken != null -> TokenResult.Token(accessToken)
                    error?.type == AuthorizationException.TYPE_OAUTH_TOKEN_ERROR ->
                        TokenResult.Expired("Tu sesión terminó: vuelve a iniciar sesión")
                    else -> TokenResult.Failed(describe(error))
                },
            )
        }
    }

    /** Cierra la sesión también en Keycloak (si hay red) y olvida los tokens. */
    fun logout(onDone: () -> Unit) {
        val refreshToken = state.refreshToken
        val endpoint = state.authorizationServiceConfiguration?.discoveryDoc?.endSessionEndpoint
            ?: Uri.parse(settings.issuer + "/protocol/openid-connect/logout")
        clear()
        if (refreshToken == null) {
            onDone()
            return
        }
        Thread {
            try {
                val connection = LocalConnectionBuilder.openConnection(endpoint)
                connection.requestMethod = "POST"
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", "application/x-www-form-urlencoded")
                val body = "client_id=" + URLEncoder.encode(AppSettings.CLIENT_ID, "UTF-8") +
                    "&refresh_token=" + URLEncoder.encode(refreshToken, "UTF-8")
                connection.outputStream.use { it.write(body.toByteArray()) }
                connection.responseCode
                connection.disconnect()
            } catch (_: Exception) {
                // Sin red: la sesión de Keycloak vence sola. Aquí ya se olvidó.
            }
            main.post(onDone)
        }.start()
    }

    fun clear() {
        state = AuthState()
        prefs.edit().remove(KEY_STATE).apply()
    }

    fun dispose() = service.dispose()

    private fun save() {
        prefs.edit().putString(KEY_STATE, state.jsonSerializeString()).apply()
    }

    private fun load(): AuthState {
        val saved = prefs.getString(KEY_STATE, null) ?: return AuthState()
        return try {
            AuthState.jsonDeserialize(saved)
        } catch (_: JSONException) {
            AuthState()
        }
    }

    private fun describe(error: AuthorizationException?): String = when {
        error == null -> "Error desconocido"
        error.type == AuthorizationException.TYPE_GENERAL_ERROR &&
            error.code == AuthorizationException.GeneralErrors.USER_CANCELED_AUTH_FLOW.code ->
            "Se canceló el inicio de sesión"
        error.type == AuthorizationException.TYPE_GENERAL_ERROR &&
            error.code == AuthorizationException.GeneralErrors.NETWORK_ERROR.code ->
            "Sin conexión con Keycloak"
        else -> error.errorDescription ?: error.error ?: "Error de inicio de sesión"
    }

    companion object {
        private const val KEY_STATE = "estado"
    }
}

/**
 * AppAuth solo acepta HTTPS por defecto. Este constructor acepta también http, pero la
 * configuración de red de Android (network_security_config) solo lo permite hacia
 * localhost: en el hospital todo va por HTTPS.
 */
object LocalConnectionBuilder : ConnectionBuilder {
    override fun openConnection(uri: Uri): HttpURLConnection {
        val connection = URL(uri.toString()).openConnection() as HttpURLConnection
        connection.connectTimeout = 15_000
        connection.readTimeout = 15_000
        connection.instanceFollowRedirects = false
        return connection
    }
}
