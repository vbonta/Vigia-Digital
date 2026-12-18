package cl.vigiadigital.app.core

/**
 * Cuándo suena el celular.
 *
 * Suena mientras haya alertas SIN TOMAR en una unidad donde la persona puede actuar. Deja
 * de sonar apenas alguien la toma (desde la estación o desde cualquier celular), porque
 * entonces ya hay alguien yendo. Calidad ve las alertas pero su celular no suena.
 */
object AlarmPolicy {
    data class Ringing(val unit: UnitState, val alert: Alert)

    fun ringing(state: AppState?): List<Ringing> =
        state?.units.orEmpty()
            .filter { it.canAct }
            .flatMap { unit -> unit.alerts.filter { it.isOpen }.map { Ringing(unit, it) } }
            .sortedWith(compareBy({ it.alert.priority }, { it.alert.openedAt ?: "" }))

    /** Alertas sin tomar que no estaban en el estado anterior: abren la pantalla completa. */
    fun newlyRinging(previous: AppState?, current: AppState?): List<Ringing> {
        val before = ringing(previous).map { it.unit.id to it.alert.id }.toSet()
        return ringing(current).filter { (it.unit.id to it.alert.id) !in before }
    }
}

/** Esperas crecientes entre reconexiones: 1, 2, 4, 8, 16, 30, 30… segundos. */
class Backoff(private val initialMs: Long = 1_000, private val maxMs: Long = 30_000) {
    private var next = initialMs

    fun nextDelayMs(): Long {
        val current = next
        next = (next * 2).coerceAtMost(maxMs)
        return current
    }

    fun reset() {
        next = initialMs
    }
}

/** Cuándo renovar el token: un minuto antes de que venza, y nunca antes de 10 segundos. */
object TokenTiming {
    fun renewInMs(expiresAtMs: Long?, nowMs: Long, marginMs: Long = 60_000): Long {
        if (expiresAtMs == null) return 60_000
        return (expiresAtMs - nowMs - marginMs).coerceAtLeast(10_000)
    }
}
