package cl.vigiadigital.app

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import cl.vigiadigital.app.AlertStore.Connection
import cl.vigiadigital.app.core.AlarmPolicy
import cl.vigiadigital.app.core.AppState
import cl.vigiadigital.app.core.Backoff
import cl.vigiadigital.app.core.CloseCodes
import cl.vigiadigital.app.core.Protocol
import cl.vigiadigital.app.core.ServerMessage
import cl.vigiadigital.app.core.TokenTiming
import java.util.concurrent.TimeUnit
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

/**
 * Conexión permanente con el servidor central mientras la persona recibe alertas.
 *
 * Corre en primer plano (con su notificación) para que Android no la corte. Se reconecta
 * sola con esperas crecientes, renueva el token antes de que venza y hace sonar la alarma
 * mientras haya alertas sin tomar. Todo ocurre en el hilo principal: los eventos de la red
 * se pasan a él con el Handler.
 */
class AlertService : Service() {
    private val handler = Handler(Looper.getMainLooper())
    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()
    private lateinit var auth: Auth
    private lateinit var settings: AppSettings
    private lateinit var alarm: AlarmPlayer
    private lateinit var notifications: NotificationManager

    private var socket: WebSocket? = null
    private var connectionId = 0
    private var running = false
    private var refreshedAfterReject = false
    /** El servidor aceptó el token de esta conexión: ya mandó el primer estado. */
    private var accepted = false
    private var lastState: AppState? = null
    private val backoff = Backoff()
    private var wakeLock: PowerManager.WakeLock? = null

    private val reconnect = Runnable { connect() }
    private val renewToken = Runnable { renew() }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        auth = Auth(this)
        settings = AppSettings(this)
        alarm = AlarmPlayer(this)
        notifications = getSystemService(NotificationManager::class.java)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            shutdown(Connection.OFF, null)
            return START_NOT_STICKY
        }
        try {
            startInForeground("Conectando con el hospital…")
        } catch (e: Exception) {
            // Android puede negar el primer plano (p. ej., si el sistema reinició el servicio
            // con la app en segundo plano). Sin primer plano no hay garantía de recibir: se
            // detiene y la persona lo verá al abrir la app.
            shutdown(Connection.OFF, "Android no permitió mantener la conexión: abre la app")
            return START_NOT_STICKY
        }
        if (!running) {
            running = true
            acquireWakeLock()
            AlertStore.sender = { text -> socket?.send(text) ?: false }
            connect()
        }
        return START_STICKY
    }

    override fun onDestroy() {
        if (running) shutdown(Connection.OFF, null, stopService = false)
        auth.dispose()
        super.onDestroy()
    }

    // --- Conexión -----------------------------------------------------------------------

    private fun connect() {
        if (!running) return
        handler.removeCallbacks(reconnect)
        setConnection(Connection.CONNECTING, null)
        auth.withFreshToken(forceRefresh = refreshedAfterReject) { result ->
            if (!running) return@withFreshToken
            when (result) {
                is Auth.TokenResult.Token -> open(result.value)
                is Auth.TokenResult.Expired -> shutdown(Connection.SESSION_EXPIRED, result.message)
                is Auth.TokenResult.Failed -> retryLater(result.message)
            }
        }
    }

    private fun open(token: String) {
        val id = ++connectionId
        accepted = false
        val request = Request.Builder()
            .url(settings.webSocketUrl)
            .header("Authorization", "Bearer $token")
            .build()
        socket = client.newWebSocket(request, object : WebSocketListener() {
            // Abrir el socket no basta: el servidor revisa el token después y puede cerrarlo.
            // Recién con el primer estado la conexión cuenta como aceptada.
            override fun onOpen(webSocket: WebSocket, response: Response) = onMain(id) {
                setConnection(Connection.CONNECTING, "Verificando la sesión…")
            }

            override fun onMessage(webSocket: WebSocket, text: String) = onMain(id) {
                handle(Protocol.parse(text))
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
                onMain(id) { closed(code, reason) }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) =
                onMain(id) { closed(null, "Sin conexión con el servidor") }
        })
    }

    private fun onMain(id: Int, block: () -> Unit) {
        handler.post { if (running && id == connectionId) block() }
    }

    private fun closed(code: Int?, reason: String) {
        socket = null
        handler.removeCallbacks(renewToken)
        when (code) {
            CloseCodes.SESSION_INVALID ->
                if (!refreshedAfterReject) {
                    refreshedAfterReject = true // un intento con un token recién renovado
                    connect()
                } else {
                    // Rechazada también con un token recién renovado: no se insiste.
                    shutdown(
                        Connection.SESSION_EXPIRED,
                        "El servidor rechazó la sesión. Inicia sesión otra vez; si se repite, avisa a informática",
                    )
                }
            CloseCodes.FORBIDDEN -> shutdown(Connection.FORBIDDEN, reason.ifBlank { "Tu rol no recibe alertas" })
            else -> retryLater(reason)
        }
    }

    private fun retryLater(reason: String) {
        val delay = backoff.nextDelayMs()
        setConnection(Connection.RETRYING, "$reason. Reintento en ${delay / 1000} s")
        handler.removeCallbacks(reconnect)
        handler.postDelayed(reconnect, delay)
    }

    private fun scheduleRenewal() {
        handler.removeCallbacks(renewToken)
        val delay = TokenTiming.renewInMs(auth.accessTokenExpiresAtMs, System.currentTimeMillis())
        handler.postDelayed(renewToken, delay)
    }

    private fun renew() {
        auth.withFreshToken(forceRefresh = true) { result ->
            if (!running) return@withFreshToken
            when (result) {
                is Auth.TokenResult.Token -> {
                    socket?.send(Protocol.token(result.value))
                    scheduleRenewal()
                }
                is Auth.TokenResult.Expired -> shutdown(Connection.SESSION_EXPIRED, result.message)
                is Auth.TokenResult.Failed -> handler.postDelayed(renewToken, 30_000)
            }
        }
    }

    // --- Mensajes y alarma ---------------------------------------------------------------

    private fun handle(message: ServerMessage) {
        when (message) {
            is ServerMessage.State -> {
                if (!accepted) onAccepted()
                val previous = lastState
                lastState = message.state
                AlertStore.update { it.copy(state = message.state) }
                updateAlarm(previous, message.state)
            }
            is ServerMessage.Reply -> AlertStore.reply(message)
            is ServerMessage.Unknown -> Unit
        }
    }

    private fun onAccepted() {
        accepted = true
        backoff.reset()
        refreshedAfterReject = false
        setConnection(Connection.CONNECTED, null)
        scheduleRenewal()
    }

    private fun updateAlarm(previous: AppState?, current: AppState) {
        val ringing = AlarmPolicy.ringing(current)
        if (ringing.isEmpty()) {
            alarm.stop()
            notifications.cancel(ALARM_NOTIFICATION)
            return
        }
        val fresh = AlarmPolicy.newlyRinging(previous, current)
        val shown = fresh.firstOrNull() ?: ringing.first()
        alarm.start()
        val open = AlertActivity.intent(this, shown.unit.id, shown.alert.id)
        val pending = PendingIntent.getActivity(
            this, 1, open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val text = if (ringing.size > 1) {
            "${ringing.size} alertas sin tomar, ${shown.unit.name}"
        } else {
            "Nadie la ha tomado, ${shown.unit.name}"
        }
        val notification = NotificationCompat.Builder(this, VigiaApp.CHANNEL_ALARM)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("${shown.alert.typeName}: ${shown.alert.place}")
            .setColor(ContextCompat.getColor(this, R.color.alarm_red))
            .setContentText(text)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setOngoing(true)
            .setOnlyAlertOnce(fresh.isEmpty())
            .setContentIntent(pending)
            .setFullScreenIntent(pending, true)
            .build()
        notifications.notify(ALARM_NOTIFICATION, notification)
    }

    // --- Estado, notificación del servicio y cierre --------------------------------------

    private fun setConnection(connection: Connection, detail: String?) {
        AlertStore.update { it.copy(connection = connection, detail = detail) }
        val text = when (connection) {
            Connection.CONNECTED -> "Recibiendo alertas"
            Connection.CONNECTING -> "Conectando con el hospital…"
            Connection.RETRYING -> "Sin conexión: reintentando"
            else -> detail ?: "Detenido"
        }
        if (running) notifications.notify(SERVICE_NOTIFICATION, serviceNotification(text))
    }

    private fun serviceNotification(text: String): Notification {
        val openApp = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )
        val stop = PendingIntent.getService(
            this, 2, Intent(this, AlertService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(this, VigiaApp.CHANNEL_SERVICE)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(text)
            .setColor(ContextCompat.getColor(this, R.color.vigia_blue))
            .setOngoing(true)
            .setContentIntent(openApp)
            .addAction(0, "Dejar de recibir", stop)
            .build()
    }

    private fun startInForeground(text: String) {
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
        } else {
            0
        }
        ServiceCompat.startForeground(this, SERVICE_NOTIFICATION, serviceNotification(text), type)
    }

    private fun shutdown(connection: Connection, detail: String?, stopService: Boolean = true) {
        running = false
        connectionId++
        handler.removeCallbacksAndMessages(null)
        socket?.close(1000, "Fin")
        socket = null
        AlertStore.sender = null
        alarm.stop()
        notifications.cancel(ALARM_NOTIFICATION)
        releaseWakeLock()
        lastState = null
        AlertStore.update { AlertStore.Ui(connection = connection, detail = detail) }
        if (stopService) {
            ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
            stopSelf()
        }
    }

    private fun acquireWakeLock() {
        if (wakeLock?.isHeld == true) return
        wakeLock = getSystemService(PowerManager::class.java)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "vigia:alertas")
            .apply { acquire(TimeUnit.HOURS.toMillis(13)) } // un turno largo, con margen
    }

    private fun releaseWakeLock() {
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
    }

    companion object {
        private const val ACTION_STOP = "cl.vigiadigital.app.DETENER"
        private const val SERVICE_NOTIFICATION = 1
        private const val ALARM_NOTIFICATION = 2

        fun start(context: Context) {
            ContextCompat.startForegroundService(context, Intent(context, AlertService::class.java))
        }

        fun stop(context: Context) {
            context.startService(Intent(context, AlertService::class.java).setAction(ACTION_STOP))
        }
    }
}
