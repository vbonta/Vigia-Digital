package cl.vigiadigital.app

import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.view.View
import android.view.WindowManager
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import cl.vigiadigital.app.AlertStore.Connection
import cl.vigiadigital.app.core.Elapsed
import cl.vigiadigital.app.core.Protocol
import cl.vigiadigital.app.databinding.ActivityAlertBinding
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import java.time.Instant
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** Pantalla completa de una alerta: se abre sola sobre la pantalla de bloqueo. */
class AlertActivity : AppCompatActivity() {
    private lateinit var binding: ActivityAlertBinding
    private var unitId = ""
    private var alertId = ""
    private var pendingRef: String? = null
    /** Resultado elegido al cerrar desde aquí, para distinguirlo de un cierre hecho por otra persona. */
    private var closingOutcome: String? = null
    private var seen = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        showOverLockScreen()
        binding = ActivityAlertBinding.inflate(layoutInflater)
        setContentView(binding.root)
        readIds(intent)

        binding.takeButton.setOnClickListener { take() }
        binding.closeButton.setOnClickListener { askOutcome() }
        binding.backButton.setOnClickListener { finish() }

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                launch { AlertStore.current.collect { render() } }
                launch {
                    AlertStore.replies.collect { reply ->
                        if (reply.ref != null && reply.ref == pendingRef) {
                            pendingRef = null
                            if (!reply.ok) {
                                closingOutcome = null
                                toast(reply.error ?: "No se pudo")
                            }
                            render()
                        }
                    }
                }
                launch {
                    while (true) {
                        renderElapsed()
                        delay(1_000)
                    }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        readIds(intent)
        seen = false
        render()
    }

    private fun readIds(intent: Intent) {
        unitId = intent.getStringExtra(EXTRA_UNIT).orEmpty()
        alertId = intent.getStringExtra(EXTRA_ALERT).orEmpty()
    }

    private fun showOverLockScreen() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        } else {
            @Suppress("DEPRECATION")
            window.addFlags(
                WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
                    WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON,
            )
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    private fun render() {
        val ui = AlertStore.current.value
        val found = ui.state?.find(unitId, alertId)
        if (found == null) {
            if (seen) {
                toast(closingOutcome?.let { "Alerta cerrada: $it" } ?: "La alerta ya se cerró")
                finish()
            }
            binding.state.text = "Cargando…"
            return
        }
        seen = true
        val (unit, alert) = found
        val color = if (alert.isOpen) R.color.alarm_red else R.color.taken_blue
        binding.root.setBackgroundColor(ContextCompat.getColor(this, color))
        binding.unitName.text = unit.name
        binding.stateIcon.setImageResource(if (alert.isOpen) R.drawable.ic_alert else R.drawable.ic_person)
        binding.type.text = alert.typeName
        binding.place.text = alert.place
        binding.state.text = if (alert.isTaken) "En atención: ${alert.takenBy ?: ""}" else "Nadie la ha tomado"
        val connected = ui.connection == Connection.CONNECTED && unit.connected
        binding.connectionWarning.visibility = if (connected) View.GONE else View.VISIBLE
        binding.connectionWarning.text = "Sin conexión con la unidad: no se puede actuar desde aquí. Ve a la estación."
        val busy = pendingRef != null
        binding.takeButton.visibility = if (alert.isOpen && unit.canAct) View.VISIBLE else View.GONE
        binding.closeButton.visibility = if (unit.canAct) View.VISIBLE else View.GONE
        binding.takeButton.isEnabled = connected && !busy
        binding.closeButton.isEnabled = connected && !busy
        binding.takeButton.text = if (busy) "…" else getString(R.string.take)
        renderElapsed()
    }

    private fun renderElapsed() {
        val alert = AlertStore.current.value.state?.find(unitId, alertId)?.second ?: return
        binding.elapsed.text = Elapsed.since(alert.openedAt, Instant.now())
    }

    private fun take() {
        val ref = AlertStore.newRef()
        if (AlertStore.send(Protocol.take(ref, unitId, alertId))) {
            pendingRef = ref
            render()
        } else {
            toast("Sin conexión: no se pudo tomar")
        }
    }

    private fun askOutcome() {
        val alert = AlertStore.current.value.state?.find(unitId, alertId)?.second ?: return
        val names = alert.outcomes.map { it.name as CharSequence }.toTypedArray()
        MaterialAlertDialogBuilder(this)
            .setTitle(R.string.how_did_it_end)
            .setItems(names) { _, which ->
                val ref = AlertStore.newRef()
                val outcome = alert.outcomes[which].id
                if (AlertStore.send(Protocol.close(ref, unitId, alertId, outcome))) {
                    pendingRef = ref
                    closingOutcome = alert.outcomes[which].name
                    render()
                } else {
                    toast("Sin conexión: no se pudo cerrar")
                }
            }
            .setNegativeButton("Cancelar", null)
            .show()
    }

    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_LONG).show()

    companion object {
        private const val EXTRA_UNIT = "unidad"
        private const val EXTRA_ALERT = "alerta"

        fun intent(context: Context, unitId: String, alertId: String): Intent =
            Intent(context, AlertActivity::class.java)
                .putExtra(EXTRA_UNIT, unitId)
                .putExtra(EXTRA_ALERT, alertId)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
    }
}
