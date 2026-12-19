package cl.vigiadigital.app.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.put

/**
 * Mensajes entre la app y el servidor central (WebSocket /api/app/ws).
 *
 * Servidor → app: "estado" (todo el estado de las unidades de la persona) y "respuesta"
 * (resultado de tomar o cerrar). App → servidor: "tomar", "cerrar" y "token" (renovación).
 * Este archivo no depende de Android: se prueba en la JVM.
 */

data class Outcome(val id: String, val name: String)

data class Alert(
    val id: String,
    val type: String,
    val typeName: String,
    val priority: Int,
    val status: String,
    val statusName: String,
    val room: String,
    val bed: String?,
    val openedAt: String?,
    val takenAt: String?,
    val takenBy: String?,
    val outcomes: List<Outcome>,
) {
    val isOpen: Boolean get() = status == STATUS_OPEN
    val isTaken: Boolean get() = status == STATUS_TAKEN
    val place: String get() = if (bed.isNullOrBlank()) room else "$room · $bed"

    companion object {
        const val STATUS_OPEN = "abierta"
        const val STATUS_TAKEN = "tomada"
    }
}

/** Una sala de la unidad y cómo la están vigilando las cámaras. */
data class Room(val id: String, val name: String, val state: String, val stateName: String, val cameras: Int) {
    val isWatched: Boolean get() = state == WATCHED

    companion object {
        const val WATCHED = "vigilada"
        const val PARTIAL = "degradada"
        const val UNCOVERED = "sin_cobertura"
    }
}

/** Una alerta que ya se cerró, con su resultado. */
data class ClosedAlert(
    val id: String,
    val typeName: String,
    val room: String,
    val bed: String?,
    val closedAt: String?,
    val closedBy: String?,
    val outcome: String?,
) {
    val place: String get() = if (bed.isNullOrBlank()) room else "$room · $bed"
}

/** Un aviso técnico de la unidad (un nodo que no responde, el broker caído…). */
data class UnitWarning(val level: String, val text: String)

data class UnitState(
    val id: String,
    val name: String,
    val connected: Boolean,
    val canAct: Boolean,
    val alerts: List<Alert>,
    val updatedAt: String? = null,
    val rooms: List<Room> = emptyList(),
    val closed: List<ClosedAlert> = emptyList(),
    val warnings: List<UnitWarning> = emptyList(),
)

/** Cifras del resumen de la pantalla principal. */
data class Summary(val open: Int, val taken: Int, val watched: Int, val rooms: Int)

data class AppState(val username: String, val displayName: String, val units: List<UnitState>) {
    fun find(unitId: String, alertId: String): Pair<UnitState, Alert>? {
        val unit = units.firstOrNull { it.id == unitId } ?: return null
        val alert = unit.alerts.firstOrNull { it.id == alertId } ?: return null
        return unit to alert
    }

    fun summary(): Summary {
        val alerts = units.flatMap { it.alerts }
        val rooms = units.flatMap { it.rooms }
        return Summary(
            open = alerts.count { it.isOpen },
            taken = alerts.count { it.isTaken },
            watched = rooms.count { it.isWatched },
            rooms = rooms.size,
        )
    }
}

sealed interface ServerMessage {
    data class State(val state: AppState) : ServerMessage
    data class Reply(val ref: String?, val ok: Boolean, val error: String?) : ServerMessage
    data class Unknown(val raw: String) : ServerMessage
}

object Protocol {
    private val json = Json { ignoreUnknownKeys = true }

    fun parse(text: String): ServerMessage {
        val root = try {
            json.parseToJsonElement(text) as? JsonObject
        } catch (e: IllegalArgumentException) {
            null
        } ?: return ServerMessage.Unknown(text)
        return when (root.string("tipo")) {
            "estado" -> ServerMessage.State(parseState(root))
            "respuesta" -> ServerMessage.Reply(
                ref = root.string("ref"),
                ok = (root["ok"] as? JsonPrimitive)?.booleanOrNull ?: false,
                error = root.string("error"),
            )
            else -> ServerMessage.Unknown(text)
        }
    }

    private fun parseState(root: JsonObject): AppState {
        val user = root["usuario"] as? JsonObject
        val units = (root["unidades"] as? JsonArray).orEmpty().mapNotNull { element ->
            val unit = element as? JsonObject ?: return@mapNotNull null
            UnitState(
                id = unit.string("id") ?: return@mapNotNull null,
                name = unit.string("nombre") ?: unit.string("id").orEmpty(),
                connected = unit.bool("conectada"),
                canAct = unit.bool("puede_actuar"),
                alerts = (unit["alertas"] as? JsonArray).orEmpty().mapNotNull { parseAlert(it) },
                updatedAt = unit.string("actualizada_en"),
                rooms = (unit["salas"] as? JsonArray).orEmpty().mapNotNull { parseRoom(it) },
                closed = (unit["cerradas"] as? JsonArray).orEmpty().mapNotNull { parseClosed(it) },
                warnings = (unit["avisos"] as? JsonArray).orEmpty().mapNotNull {
                    val warning = it as? JsonObject ?: return@mapNotNull null
                    UnitWarning(warning.string("nivel").orEmpty(), warning.string("texto") ?: return@mapNotNull null)
                },
            )
        }
        return AppState(
            username = user?.string("usuario").orEmpty(),
            displayName = user?.string("nombre").orEmpty(),
            units = units,
        )
    }

    private fun parseRoom(element: JsonElement): Room? {
        val room = element as? JsonObject ?: return null
        return Room(
            id = room.string("id") ?: return null,
            name = room.string("nombre") ?: room.string("id").orEmpty(),
            state = room.string("estado").orEmpty(),
            stateName = room.string("estado_nombre") ?: room.string("estado").orEmpty(),
            cameras = (room["camaras"] as? JsonPrimitive)?.intOrNull ?: 0,
        )
    }

    private fun parseClosed(element: JsonElement): ClosedAlert? {
        val alert = element as? JsonObject ?: return null
        return ClosedAlert(
            id = alert.string("id") ?: return null,
            typeName = alert.string("tipo_nombre") ?: alert.string("tipo").orEmpty(),
            room = alert.string("sala").orEmpty(),
            bed = alert.string("cama"),
            closedAt = alert.string("cerrada_en"),
            closedBy = alert.string("cerrada_por"),
            outcome = alert.string("resultado"),
        )
    }

    private fun parseAlert(element: JsonElement): Alert? {
        val alert = element as? JsonObject ?: return null
        return Alert(
            id = alert.string("id") ?: return null,
            type = alert.string("tipo").orEmpty(),
            typeName = alert.string("tipo_nombre") ?: alert.string("tipo").orEmpty(),
            priority = (alert["prioridad"] as? JsonPrimitive)?.intOrNull ?: 9,
            status = alert.string("estado").orEmpty(),
            statusName = alert.string("estado_nombre") ?: alert.string("estado").orEmpty(),
            room = alert.string("sala").orEmpty(),
            bed = alert.string("cama"),
            openedAt = alert.string("abierta_en"),
            takenAt = alert.string("tomada_en"),
            takenBy = alert.string("tomada_por"),
            outcomes = (alert["resultados"] as? JsonArray).orEmpty().mapNotNull {
                val outcome = it as? JsonObject ?: return@mapNotNull null
                Outcome(outcome.string("id") ?: return@mapNotNull null,
                        outcome.string("nombre") ?: outcome.string("id").orEmpty())
            },
        )
    }

    fun take(ref: String, unitId: String, alertId: String): String = buildJsonObject {
        put("tipo", "tomar")
        put("ref", ref)
        put("unidad", unitId)
        put("alerta", alertId)
    }.toString()

    fun close(ref: String, unitId: String, alertId: String, outcomeId: String): String =
        buildJsonObject {
            put("tipo", "cerrar")
            put("ref", ref)
            put("unidad", unitId)
            put("alerta", alertId)
            put("resultado", outcomeId)
        }.toString()

    fun token(accessToken: String): String = buildJsonObject {
        put("tipo", "token")
        put("token", accessToken)
    }.toString()

    private fun JsonObject.string(key: String): String? {
        val value = this[key]
        if (value == null || value is JsonNull) return null
        return (value as? JsonPrimitive)?.contentOrNull
    }

    private fun JsonObject.bool(key: String): Boolean =
        (this[key] as? JsonPrimitive)?.booleanOrNull ?: false
}

/** Códigos con que el servidor cierra la conexión. */
object CloseCodes {
    const val SESSION_INVALID = 4401
    const val FORBIDDEN = 4403
}
