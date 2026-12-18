package cl.vigiadigital.app

import cl.vigiadigital.app.core.AppState
import cl.vigiadigital.app.core.ServerMessage
import java.util.UUID
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update

/** Estado compartido entre el servicio (que tiene la conexión) y las pantallas. */
object AlertStore {
    enum class Connection { OFF, CONNECTING, CONNECTED, RETRYING, SESSION_EXPIRED, FORBIDDEN }

    data class Ui(
        val connection: Connection = Connection.OFF,
        val state: AppState? = null,
        val detail: String? = null,
    )

    private val ui = MutableStateFlow(Ui())
    val current: StateFlow<Ui> = ui

    private val replyFlow = MutableSharedFlow<ServerMessage.Reply>(extraBufferCapacity = 16)
    val replies: SharedFlow<ServerMessage.Reply> = replyFlow

    /** Lo pone el servicio mientras hay conexión. Devuelve false si no se pudo enviar. */
    @Volatile
    var sender: ((String) -> Boolean)? = null

    fun update(transform: (Ui) -> Ui) = ui.update(transform)

    fun reply(reply: ServerMessage.Reply) {
        replyFlow.tryEmit(reply)
    }

    fun send(text: String): Boolean = sender?.invoke(text) ?: false

    fun newRef(): String = UUID.randomUUID().toString()
}
