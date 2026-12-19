package cl.vigiadigital.app

import android.content.Intent
import android.os.Bundle
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import cl.vigiadigital.app.databinding.ActivityLoginBinding

/**
 * Primera pantalla: solo para iniciar sesión con Keycloak. Si ya hay sesión pasa directo a
 * la pantalla principal; al iniciarla, la recepción de alertas parte sola.
 */
class LoginActivity : AppCompatActivity() {
    private lateinit var binding: ActivityLoginBinding
    private lateinit var auth: Auth
    private lateinit var settings: AppSettings

    private val login = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        auth.finishLogin(result.data) { error ->
            if (error == null) {
                AlertService.start(this)
                openMain()
            } else {
                Toast.makeText(this, error, Toast.LENGTH_LONG).show()
                render()
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        auth = Auth(this)
        settings = AppSettings(this)
        if (auth.isLoggedIn) {
            openMain()
            return
        }
        binding = ActivityLoginBinding.inflate(layoutInflater)
        setContentView(binding.root)
        binding.loginButton.setOnClickListener {
            binding.loginButton.isEnabled = false
            binding.loginButton.text = "Abriendo…"
            auth.startLogin(
                onIntent = { login.launch(it) },
                onError = {
                    Toast.makeText(this, it, Toast.LENGTH_LONG).show()
                    render()
                },
            )
        }
        binding.serverButton.setOnClickListener {
            ServerDialog.show(this, settings, auth) { render() }
        }
        render()
    }

    override fun onResume() {
        super.onResume()
        if (::binding.isInitialized) render()
    }

    override fun onDestroy() {
        auth.dispose()
        super.onDestroy()
    }

    private fun render() {
        binding.loginButton.isEnabled = true
        binding.loginButton.text = getString(R.string.login)
        binding.serverButton.text = "Servidor: ${settings.serverUrl}"
    }

    private fun openMain() {
        startActivity(Intent(this, MainActivity::class.java))
        finish()
    }
}
