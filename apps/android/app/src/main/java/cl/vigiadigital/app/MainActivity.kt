package cl.vigiadigital.app

import android.Manifest
import android.app.NotificationManager
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.RelativeSizeSpan
import android.view.View
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import cl.vigiadigital.app.AlertStore.Connection
import cl.vigiadigital.app.core.Alert
import cl.vigiadigital.app.core.Elapsed
import cl.vigiadigital.app.core.Room
import cl.vigiadigital.app.core.UnitState
import cl.vigiadigital.app.databinding.ActivityMainBinding
import cl.vigiadigital.app.databinding.ItemAlertBinding
import cl.vigiadigital.app.databinding.ItemClosedBinding
import cl.vigiadigital.app.databinding.ItemRoomBinding
import cl.vigiadigital.app.databinding.ItemWarningBinding
import cl.vigiadigital.app.databinding.RowPermissionBinding
import java.time.Instant
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Pantalla principal, después de iniciar sesión. Arriba el estado de la recepción; abajo
 * tres secciones: Alertas (activas y cerradas), Unidad (conexión, avisos y salas) y Ajustes
 * (cuenta, permisos, prueba de la alarma, servidor y cierre de sesión).
 */
class MainActivity : AppCompatActivity() {
    private lateinit var binding: ActivityMainBinding
    private lateinit var auth: Auth
    private lateinit var settings: AppSettings
    private val main = Handler(Looper.getMainLooper())
    private var testPlayer: AlarmPlayer? = null

    private val notificationPermission =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { render() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        auth = Auth(this)
        settings = AppSettings(this)
        if (!auth.isLoggedIn) {
            openLogin()
            return
        }
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        binding.bottomNav.setOnItemSelectedListener { item ->
            showSection(item.itemId)
            true
        }
        binding.receiveButton.setOnClickListener {
            if (isReceiving()) AlertService.stop(this) else AlertService.start(this)
        }
        binding.reviewPermissions.setOnClickListener { binding.bottomNav.selectedItemId = R.id.tab_settings }
        binding.permNotifications.permLabel.setText(R.string.perm_notifications)
        binding.permFullScreen.permLabel.setText(R.string.perm_full_screen)
        binding.permBattery.permLabel.setText(R.string.perm_battery)
        binding.permNotifications.permButton.setOnClickListener {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
        binding.permFullScreen.permButton.setOnClickListener {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                startActivity(
                    Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT, Uri.parse("package:$packageName")),
                )
            }
        }
        binding.permBattery.permButton.setOnClickListener {
            startActivity(
                Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")),
            )
        }
        binding.testAlarmButton.setOnClickListener { testAlarm() }
        binding.serverButton.setOnClickListener {
            ServerDialog.show(this, settings, auth) {
                if (auth.isLoggedIn) render() else openLogin()
            }
        }
        binding.logoutButton.setOnClickListener {
            AlertService.stop(this)
            auth.logout {}
            openLogin()
        }
        binding.version.text = "Vigía Digital ${versionName()}"

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                launch { AlertStore.current.collect { render() } }
                launch {
                    while (true) {
                        delay(30_000) // los «hace 3 min» se mantienen al día
                        render()
                    }
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        if (!::binding.isInitialized) return
        if (!auth.isLoggedIn) {
            openLogin()
            return
        }
        render()
    }

    override fun onDestroy() {
        stopTestAlarm()
        auth.dispose()
        super.onDestroy()
    }

    private fun openLogin() {
        startActivity(Intent(this, LoginActivity::class.java))
        finish()
    }

    private fun showSection(itemId: Int) {
        binding.sectionAlerts.visibility = if (itemId == R.id.tab_alerts) View.VISIBLE else View.GONE
        binding.sectionUnit.visibility = if (itemId == R.id.tab_unit) View.VISIBLE else View.GONE
        binding.sectionSettings.visibility = if (itemId == R.id.tab_settings) View.VISIBLE else View.GONE
        binding.scroll.scrollTo(0, 0)
    }

    private fun isReceiving(): Boolean =
        AlertStore.current.value.connection in setOf(Connection.CONNECTING, Connection.CONNECTED, Connection.RETRYING)

    private fun color(id: Int): Int = ContextCompat.getColor(this, id)

    private fun tint(view: View, id: Int) {
        view.backgroundTintList = ColorStateList.valueOf(color(id))
    }

    private fun render() {
        val ui = AlertStore.current.value
        val state = ui.state
        val name = state?.displayName?.takeIf { it.isNotBlank() }
        val firstName = name?.substringBefore(' ')
        binding.greeting.text = if (firstName != null) "Hola, $firstName" else getString(R.string.app_name)
        binding.unitLine.text = state?.units?.joinToString { it.name }?.takeIf { it.isNotBlank() } ?: "Conectando con el hospital…"

        renderStatus(ui)
        renderSummary(ui)
        renderPermissions()
        renderAlerts(ui)
        renderUnit(ui)
        renderAccount(ui)
    }

    private fun renderStatus(ui: AlertStore.Ui) {
        data class Look(val title: String, val pill: String, val dot: Int, val pillBg: Int, val pillText: Int)
        val look = when (ui.connection) {
            Connection.CONNECTED -> Look("Recibiendo alertas", "En línea", R.color.green, R.color.green_soft, R.color.green_ink)
            Connection.CONNECTING -> Look("Conectando…", "Conectando", R.color.amber, R.color.amber_soft, R.color.amber_ink)
            Connection.RETRYING -> Look("Sin conexión", "Sin conexión", R.color.red, R.color.red_soft, R.color.red_ink)
            Connection.SESSION_EXPIRED -> Look("Sesión vencida", "Sesión vencida", R.color.red, R.color.red_soft, R.color.red_ink)
            Connection.FORBIDDEN -> Look("Sin permiso", "Sin permiso", R.color.red, R.color.red_soft, R.color.red_ink)
            Connection.OFF -> Look("Recepción en pausa", "En pausa", R.color.ink_3, R.color.fill, R.color.ink_2)
        }
        binding.status.text = look.title
        tint(binding.statusDot, look.dot)
        binding.statusPill.text = look.pill
        tint(binding.statusPill, look.pillBg)
        binding.statusPill.setTextColor(color(look.pillText))

        val offline = ui.state?.units.orEmpty().filter { !it.connected }.map { it.name }
        val detail = listOfNotNull(
            ui.detail,
            offline.takeIf { it.isNotEmpty() && ui.connection == Connection.CONNECTED }
                ?.let { "Sin conexión con la unidad: ${it.joinToString()}" },
            "El teléfono sonará con cada caída de tu unidad.".takeIf {
                ui.detail == null && ui.connection == Connection.CONNECTED && offline.isEmpty()
            },
            "No sonará hasta que vuelvas a activarla.".takeIf { ui.connection == Connection.OFF },
        ).joinToString("\n")
        binding.statusDetail.text = detail
        binding.statusDetail.visibility = if (detail.isBlank()) View.GONE else View.VISIBLE

        // Encendida: botón celeste para pausar. En pausa: botón verde para activar.
        val receiving = isReceiving()
        binding.receiveButton.text = if (receiving) "Pausar la recepción" else "Recibir alertas"
        tint(binding.receiveButton, if (receiving) R.color.sky_soft else R.color.green)
        binding.receiveButton.setTextColor(color(if (receiving) R.color.sky_ink else R.color.white))
    }

    private fun renderSummary(ui: AlertStore.Ui) {
        val summary = ui.state?.summary()
        binding.statOpen.text = summary?.open?.toString() ?: "—"
        binding.statOpen.setTextColor(color(if ((summary?.open ?: 0) > 0) R.color.red_ink else R.color.green_ink))
        binding.statTaken.text = summary?.taken?.toString() ?: "—"
        binding.statRooms.text = if (summary == null || summary.rooms == 0) "—" else "${summary.watched}/${summary.rooms}"
        val allWatched = summary != null && summary.watched == summary.rooms
        binding.statRooms.setTextColor(color(if (allWatched) R.color.green_ink else R.color.amber_ink))
        val open = summary?.open ?: 0
        val badge = binding.bottomNav.getOrCreateBadge(R.id.tab_alerts)
        badge.isVisible = open > 0
        badge.number = open
        badge.backgroundColor = color(R.color.red)
    }

    private fun renderPermissions() {
        val notifications = Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
        val fullScreen = Build.VERSION.SDK_INT < Build.VERSION_CODES.UPSIDE_DOWN_CAKE ||
            getSystemService(NotificationManager::class.java).canUseFullScreenIntent()
        val battery = getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(packageName)
        showPermission(binding.permNotifications, notifications)
        showPermission(binding.permFullScreen, fullScreen)
        showPermission(binding.permBattery, battery)
        binding.permissionsNotice.visibility = if (notifications && fullScreen && battery) View.GONE else View.VISIBLE
    }

    private fun showPermission(row: RowPermissionBinding, granted: Boolean) {
        row.permOk.visibility = if (granted) View.VISIBLE else View.GONE
        row.permButton.visibility = if (granted) View.GONE else View.VISIBLE
    }

    private fun renderAlerts(ui: AlertStore.Ui) {
        val now = Instant.now()
        val units = ui.state?.units.orEmpty()
        // Primero lo que nadie ha tomado; dentro de eso, la más antigua arriba.
        val items = units.flatMap { unit -> unit.alerts.map { unit to it } }
            .sortedWith(compareBy({ !it.second.isOpen }, { it.second.openedAt ?: "" }))
        binding.emptyAlerts.visibility = if (items.isEmpty()) View.VISIBLE else View.GONE
        binding.alertList.removeAllViews()
        for ((unit, alert) in items) binding.alertList.addView(alertItem(unit, alert, now))

        val closed = units.flatMap { unit -> unit.closed }.take(10)
        binding.noClosed.visibility = if (closed.isEmpty()) View.VISIBLE else View.GONE
        binding.closedList.removeAllViews()
        for (item in closed) {
            val row = ItemClosedBinding.inflate(layoutInflater, binding.closedList, false)
            row.closedTime.text = timeAndDay(item.closedAt, now)
            row.closedWhat.text = "${item.typeName}, ${item.place}"
            row.closedHow.text = listOfNotNull(item.outcome, item.closedBy?.let { "cerró $it" })
                .joinToString(", ").replaceFirstChar { it.uppercase() }
            binding.closedList.addView(row.root)
        }
    }

    /** "20:26", y debajo, más chico, "ayer" o la fecha si no fue hoy. */
    private fun timeAndDay(iso: String?, now: Instant): CharSequence {
        val text = SpannableStringBuilder(Elapsed.clock(iso))
        val day = Elapsed.day(iso, now)
        if (day.isNotEmpty()) {
            text.append("\n").append(day, RelativeSizeSpan(0.78f), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        }
        return text
    }

    private fun alertItem(unit: UnitState, alert: Alert, now: Instant): View {
        val item = ItemAlertBinding.inflate(layoutInflater, binding.alertList, false)
        val open = alert.isOpen
        item.alertStripe.setBackgroundColor(color(if (open) R.color.red else R.color.blue))
        item.alertTag.text = if (open) alert.typeName else "${alert.typeName}, en atención"
        tint(item.alertTag, if (open) R.color.red_soft else R.color.blue_soft)
        item.alertTag.setTextColor(color(if (open) R.color.red_ink else R.color.blue_strong))
        item.alertElapsed.text = Elapsed.since(alert.openedAt, now).replaceFirstChar { it.lowercase() }
        item.alertPlace.text = alert.place
        item.alertUnit.text = unit.name
        item.alertStatus.text = if (alert.isTaken) "Va ${alert.takenBy ?: "alguien"}" else "Nadie la ha tomado: toca para ir"
        item.alertStatus.setTextColor(color(if (open) R.color.red_ink else R.color.blue_strong))
        item.card.strokeColor = color(if (open) R.color.red else R.color.line)
        item.card.setOnClickListener { startActivity(AlertActivity.intent(this, unit.id, alert.id)) }
        return item.root
    }

    private fun renderUnit(ui: AlertStore.Ui) {
        val units = ui.state?.units.orEmpty()
        val unit = units.firstOrNull()
        binding.unitName.text = unit?.name ?: "Sin unidad"
        val connected = unit?.connected == true
        binding.unitConnection.text = if (connected) "Conectada al servidor central" else "Sin conexión con la estación"
        tint(binding.unitConnection, if (connected) R.color.green_soft else R.color.red_soft)
        binding.unitConnection.setTextColor(color(if (connected) R.color.green_ink else R.color.red_ink))
        val updated = unit?.updatedAt?.let { Elapsed.since(it, Instant.now()) }
        binding.unitUpdated.text = if (updated.isNullOrBlank()) "" else "Último informe de la estación: ${updated.lowercase()}"

        val warnings = units.flatMap { it.warnings }
        binding.noWarnings.visibility = if (warnings.isEmpty()) View.VISIBLE else View.GONE
        binding.warningList.removeAllViews()
        for (warning in warnings) {
            val row = ItemWarningBinding.inflate(layoutInflater, binding.warningList, false)
            row.root.text = warning.text
            if (warning.level == "critica") {
                tint(row.root, R.color.red_soft)
                row.root.setTextColor(color(R.color.red_ink))
            }
            binding.warningList.addView(row.root)
        }

        val rooms = units.flatMap { it.rooms }
        val problems = rooms.count { !it.isWatched }
        binding.roomsSummary.text = when {
            rooms.isEmpty() -> ""
            problems == 0 -> "Todas vigiladas"
            problems == 1 -> "1 con problemas"
            else -> "$problems con problemas"
        }
        binding.roomsSummary.setTextColor(color(if (problems == 0) R.color.green_ink else R.color.amber_ink))
        binding.noRooms.visibility = if (rooms.isEmpty()) View.VISIBLE else View.GONE
        binding.roomList.removeAllViews()
        for (room in rooms) binding.roomList.addView(roomItem(room))
    }

    private fun roomItem(room: Room): View {
        val row = ItemRoomBinding.inflate(layoutInflater, binding.roomList, false)
        row.roomName.text = room.name
        row.roomCameras.text = if (room.cameras == 1) "1 cámara" else "${room.cameras} cámaras"
        row.roomState.text = room.stateName
        val (background, text) = when (room.state) {
            Room.WATCHED -> R.color.green_soft to R.color.green_ink
            Room.PARTIAL -> R.color.amber_soft to R.color.amber_ink
            Room.UNCOVERED -> R.color.red_soft to R.color.red_ink
            else -> R.color.fill to R.color.ink_2
        }
        tint(row.roomState, background)
        row.roomState.setTextColor(color(text))
        return row.root
    }

    private fun renderAccount(ui: AlertStore.Ui) {
        val state = ui.state
        val name = state?.displayName?.takeIf { it.isNotBlank() } ?: "Sesión iniciada"
        val words = name.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }
        binding.avatar.text = ((words.firstOrNull()?.take(1) ?: "") + (if (words.size > 1) words.last().take(1) else ""))
            .uppercase()
        binding.accountName.text = name
        binding.accountUser.text = state?.username?.takeIf { it.isNotBlank() }?.let { "Usuario: $it" } ?: ""
        binding.serverText.text = settings.serverUrl
    }

    private fun testAlarm() {
        if (testPlayer != null) return
        val player = AlarmPlayer(this)
        testPlayer = player
        player.start()
        binding.testAlarmButton.isEnabled = false
        binding.testAlarmButton.text = "Sonando…"
        main.postDelayed({ stopTestAlarm() }, 3_000)
    }

    private fun stopTestAlarm() {
        testPlayer?.stop()
        testPlayer = null
        if (::binding.isInitialized) {
            binding.testAlarmButton.isEnabled = true
            binding.testAlarmButton.setText(R.string.test_alarm)
        }
    }

    @Suppress("DEPRECATION")
    private fun versionName(): String = try {
        packageManager.getPackageInfo(packageName, 0).versionName ?: ""
    } catch (_: PackageManager.NameNotFoundException) {
        ""
    }
}
