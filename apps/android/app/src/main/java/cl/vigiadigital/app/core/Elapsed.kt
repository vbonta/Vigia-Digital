package cl.vigiadigital.app.core

import java.time.Duration
import java.time.Instant
import java.time.format.DateTimeParseException

/** Textos de tiempo para la pantalla de alerta. */
object Elapsed {
    fun since(iso: String?, now: Instant): String {
        val start = parse(iso) ?: return ""
        val seconds = Duration.between(start, now).seconds.coerceAtLeast(0)
        return when {
            seconds < 60 -> "Hace $seconds s"
            seconds < 3600 -> "Hace ${seconds / 60} min"
            else -> "Hace ${seconds / 3600} h ${(seconds % 3600) / 60} min"
        }
    }

    fun parse(iso: String?): Instant? = try {
        if (iso.isNullOrBlank()) null else Instant.parse(iso)
    } catch (e: DateTimeParseException) {
        null
    }
}
