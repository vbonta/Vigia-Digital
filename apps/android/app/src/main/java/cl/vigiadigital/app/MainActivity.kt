package cl.vigiadigital.app

import android.Manifest
import android.app.NotificationManager
import android.content.Intent
import android.content.res.ColorStateList
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import cl.vigiadigital.app.AlertStore.Connection
import cl.vigiadigital.app.core.Elapsed
import cl.vigiadigital.app.databinding.ActivityMainBinding
import cl.vigiadigital.app.databinding.ItemAlertBinding
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import java.time.Instant
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

class MainActivity : AppCompatActivity() {
    private lateinit var binding: ActivityMainBinding
    private lateinit var auth: Auth
    private lateinit var settings: AppSettings

    private val login = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        auth.finishLogin(result.data) { error ->
            if (error == null) {
                toast("Sesión iniciada")
                AlertService.start(this)
            } else {
                toast(error)
            }
            render()
        }
    }

    private val notificationPermission =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { render() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)
        auth = Auth(this)
        settings = AppSettings(this)

        binding.loginButton.setOnClickListener {
            binding.loginButton.isEnabled = false
            auth.startLogin(
                onIntent = { login.launch(it) },
                onError = {
                    toast(it)
                    render()
                },
            )
        }
        binding.logoutButton.setOnClickListener {
            AlertService.stop(this)
            auth.logout { render() }
            render()
        }
        binding.receiveButton.setOnClickListener {
            if (isReceiving()) AlertService.stop(this) else AlertService.start(this)
        }
        binding.notificationsButton.setOnClickListener {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
        binding.fullScreenButton.setOnClickListener {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                startActivity(
                    Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT, Uri.parse("package:$packageName")),
                )
            }
        }
        binding.batteryButton.setOnClickListener {
            startActivity(
                Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")),
            )
        }
        binding.serverButton.setOnClickListener { editServer() }

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                launch { AlertStore.current.collect { render() } }
                launch {
                    while (true) {
                        delay(30_000) // "hace 3 min" en la lista se mantiene al día
                        render()
                    }
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        render()
    }

    override fun onDestroy() {
        auth.dispose()
        super.onDestroy()
    }

    private fun isReceiving(): Boolean =
        AlertStore.current.value.connection in setOf(Connection.CONNECTING, Connection.CONNECTED, Connection.RETRYING)

    private fun color(id: Int): Int = ContextCompat.getColor(this, id)

    private fun render() {
        val ui = AlertStore.current.value
        val loggedIn = auth.isLoggedIn
        val name = ui.state?.displayName?.takeIf { it.isNotBlank() }
        binding.user.text = when {
            !loggedIn -> "Sin sesión iniciada"
            name != null -> name
            else -> "Sesión iniciada"
        }
        binding.loginButton.isEnabled = true
        binding.loginButton.visibility = if (loggedIn) View.GONE else View.VISIBLE
        binding.logoutButton.visibility = if (loggedIn) View.VISIBLE else View.GONE

        val (title, dot) = when {
            !loggedIn -> "Inicia sesión para recibir alertas" to R.color.ink_2
            else -> when (ui.connection) {
                Connection.CONNECTED -> "Recibiendo alertas" to R.color.ok_green
                Connection.CONNECTING -> "Conectando…" to R.color.warn_amber
                Connection.RETRYING -> "Sin conexión" to R.color.alarm_red
                Connection.SESSION_EXPIRED -> "Sesión vencida" to R.color.alarm_red
                Connection.FORBIDDEN -> "Sin permiso" to R.color.alarm_red
                Connection.OFF -> "No estás recibiendo alertas" to R.color.warn_amber
            }
        }
        binding.status.text = title
        binding.status.setTextColor(color(if (dot == R.color.alarm_red) R.color.alarm_text else R.color.ink))
        binding.statusDot.backgroundTintList = ColorStateList.valueOf(color(dot))
        val offline = ui.state?.units.orEmpty().filter { !it.connected }.map { it.name }
        binding.statusDetail.text = listOfNotNull(
            ui.detail,
            offline.takeIf { it.isNotEmpty() && ui.connection == Connection.CONNECTED }
                ?.let { "Unidad sin conexión con el servidor: ${it.joinToString()}" },
        ).joinToString("\n")
        binding.statusDetail.visibility = if (binding.statusDetail.text.isNullOrBlank()) View.GONE else View.VISIBLE

        // Encendido: botón suave para apagar. Apagado: botón lleno para encender.
        val receiving = isReceiving()
        binding.receiveButton.visibility = if (loggedIn) View.VISIBLE else View.GONE
        binding.receiveButton.text = if (receiving) "Dejar de recibir alertas" else "Recibir alertas"
        binding.receiveButton.backgroundTintList =
            ColorStateList.valueOf(color(if (receiving) R.color.cobalt_soft else R.color.cobalt))
        binding.receiveButton.setTextColor(color(if (receiving) R.color.ink else R.color.on_cobalt))

        renderPermissions()
        renderAlerts(ui)
        binding.serverButton.text = "Servidor: ${settings.serverUrl}"
    }

    private fun renderPermissions() {
        val needsNotifications = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        val needsFullScreen = Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE &&
            !getSystemService(NotificationManager::class.java).canUseFullScreenIntent()
        val needsBattery = !getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(packageName)
        binding.notificationsButton.visibility = if (needsNotifications) View.VISIBLE else View.GONE
        binding.fullScreenButton.visibility = if (needsFullScreen) View.VISIBLE else View.GONE
        binding.batteryButton.visibility = if (needsBattery) View.VISIBLE else View.GONE
        binding.permissionsBox.visibility =
            if (needsNotifications || needsFullScreen || needsBattery) View.VISIBLE else View.GONE
    }

    private fun renderAlerts(ui: AlertStore.Ui) {
        binding.alertList.removeAllViews()
        val items = ui.state?.units.orEmpty().flatMap { unit -> unit.alerts.map { unit to it } }
        binding.emptyAlerts.visibility = if (items.isEmpty()) View.VISIBLE else View.GONE
        val now = Instant.now()
        for ((unit, alert) in items) {
            val item = ItemAlertBinding.inflate(layoutInflater, binding.alertList, false)
            val accent = color(if (alert.isOpen) R.color.alarm_text else R.color.vigia_blue)
            item.alertStripe.setBackgroundColor(color(if (alert.isOpen) R.color.alarm_red else R.color.vigia_blue))
            item.alertTitle.text = alert.typeName
            item.alertElapsed.text = Elapsed.since(alert.openedAt, now)
            item.alertPlace.text = alert.place
            item.alertUnit.text = unit.name
            item.alertStatus.text = if (alert.isTaken) "En atención: ${alert.takenBy ?: ""}" else "Nadie la ha tomado"
            item.alertStatus.setTextColor(accent)
            item.card.setOnClickListener { startActivity(AlertActivity.intent(this, unit.id, alert.id)) }
            binding.alertList.addView(item.root)
        }
    }

    private fun editServer() {
        val padding = (16 * resources.displayMetrics.density).toInt()
        val server = EditText(this).apply {
            hint = "Servidor central"
            setText(settings.serverUrl)
        }
        val issuer = EditText(this).apply {
            hint = "Keycloak (emisor)"
            setText(settings.issuer)
        }
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(padding, padding / 2, padding, 0)
            addView(server)
            addView(issuer)
        }
        MaterialAlertDialogBuilder(this)
            .setTitle("Servidor del hospital")
            .setMessage("Con el teléfono conectado por USB y adb reverse, deja localhost.")
            .setView(box)
            .setPositiveButton("Guardar") { _, _ ->
                val issuerChanged = issuer.text.toString().trim().trimEnd('/') != settings.issuer
                settings.serverUrl = server.text.toString()
                settings.issuer = issuer.text.toString()
                if (issuerChanged) {
                    AlertService.stop(this)
                    auth.clear() // la sesión era de otro Keycloak
                }
                render()
            }
            .setNegativeButton("Cancelar", null)
            .show()
    }

    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_LONG).show()
}
