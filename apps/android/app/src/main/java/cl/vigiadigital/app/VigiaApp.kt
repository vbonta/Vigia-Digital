package cl.vigiadigital.app

import android.app.Application
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager

class VigiaApp : Application() {
    override fun onCreate() {
        super.onCreate()
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ALARM, "Alertas de caída", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Alarma a pantalla completa cuando hay una alerta sin tomar"
                // El sonido en bucle y la vibración los maneja AlarmPlayer, con el volumen de alarma.
                setSound(null, null)
                enableVibration(false)
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            },
        )
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_SERVICE, "Conexión con el hospital", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Muestra si la app está recibiendo alertas"
                setShowBadge(false)
            },
        )
    }

    companion object {
        const val CHANNEL_ALARM = "alertas"
        const val CHANNEL_SERVICE = "conexion"
    }
}
