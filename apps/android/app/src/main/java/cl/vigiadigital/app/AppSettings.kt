package cl.vigiadigital.app

import android.content.Context

/** Dónde está el hospital. En desarrollo, adb reverse hace que localhost sea el PC. */
class AppSettings(context: Context) {
    private val prefs = context.getSharedPreferences("ajustes", Context.MODE_PRIVATE)

    var serverUrl: String
        get() = prefs.getString(KEY_SERVER, DEFAULT_SERVER) ?: DEFAULT_SERVER
        set(value) = prefs.edit().putString(KEY_SERVER, value.trim().trimEnd('/')).apply()

    var issuer: String
        get() = prefs.getString(KEY_ISSUER, DEFAULT_ISSUER) ?: DEFAULT_ISSUER
        set(value) = prefs.edit().putString(KEY_ISSUER, value.trim().trimEnd('/')).apply()

    val webSocketUrl: String
        get() = serverUrl.replaceFirst("https://", "wss://").replaceFirst("http://", "ws://") +
            "/api/app/ws"

    companion object {
        const val DEFAULT_SERVER = "http://localhost:8100"
        const val DEFAULT_ISSUER = "http://localhost:8080/realms/vigia"
        const val CLIENT_ID = "vigia-app"
        const val REDIRECT_URI = "cl.vigiadigital.app:/oauth2redirect"
        private const val KEY_SERVER = "servidor"
        private const val KEY_ISSUER = "emisor"
    }
}
