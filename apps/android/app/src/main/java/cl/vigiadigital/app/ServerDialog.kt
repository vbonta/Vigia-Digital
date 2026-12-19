package cl.vigiadigital.app

import android.content.Context
import android.widget.EditText
import android.widget.LinearLayout
import com.google.android.material.dialog.MaterialAlertDialogBuilder

/** Diálogo para cambiar el servidor central y el Keycloak (emisor) del hospital. */
object ServerDialog {
    fun show(context: Context, settings: AppSettings, auth: Auth, onSaved: () -> Unit) {
        val padding = (20 * context.resources.displayMetrics.density).toInt()
        val server = EditText(context).apply {
            hint = "Servidor central"
            setText(settings.serverUrl)
        }
        val issuer = EditText(context).apply {
            hint = "Keycloak (emisor)"
            setText(settings.issuer)
        }
        val box = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(padding, padding / 2, padding, 0)
            addView(server)
            addView(issuer)
        }
        MaterialAlertDialogBuilder(context)
            .setTitle("Servidor del hospital")
            .setMessage("Con el teléfono conectado por USB y adb reverse, deja localhost.")
            .setView(box)
            .setPositiveButton("Guardar") { _, _ ->
                val issuerChanged = issuer.text.toString().trim().trimEnd('/') != settings.issuer
                settings.serverUrl = server.text.toString()
                settings.issuer = issuer.text.toString()
                if (issuerChanged) {
                    AlertService.stop(context)
                    auth.clear() // la sesión era de otro Keycloak
                }
                onSaved()
            }
            .setNegativeButton("Cancelar", null)
            .show()
    }
}
