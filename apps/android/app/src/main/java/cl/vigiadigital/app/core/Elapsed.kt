package cl.vigiadigital.app.core

import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import java.time.temporal.ChronoUnit

/** Textos de tiempo para las pantallas. */
object Elapsed {
    private val clock = DateTimeFormatter.ofPattern("HH:mm")

    fun since(iso: String?, now: Instant): String {
        val start = parse(iso) ?: return ""
        val seconds = Duration.between(start, now).seconds.coerceAtLeast(0)
        return when {
            seconds < 60 -> "Hace $seconds s"
            seconds < 3600 -> "Hace ${seconds / 60} min"
            else -> "Hace ${seconds / 3600} h ${(seconds % 3600) / 60} min"
        }
    }

    /** La hora local (21:05) de una fecha del servidor, o una raya si no se puede leer. */
    fun clock(iso: String?, zone: ZoneId = ZoneId.systemDefault()): String =
        parse(iso)?.atZone(zone)?.format(clock) ?: "—"

    /** "" si la fecha es de hoy, "ayer", o "17-12" si es anterior (según el calendario local). */
    fun day(iso: String?, now: Instant, zone: ZoneId = ZoneId.systemDefault()): String {
        val date = parse(iso)?.atZone(zone)?.toLocalDate() ?: return ""
        val today: LocalDate = now.atZone(zone).toLocalDate()
        return when (ChronoUnit.DAYS.between(date, today)) {
            in Long.MIN_VALUE..0L -> ""
            1L -> "ayer"
            else -> date.format(dayMonth)
        }
    }

    private val dayMonth = DateTimeFormatter.ofPattern("dd-MM")

    /**
     * Acepta "2026-12-18T21:00:00.000Z" (maestro) y "2026-12-18T21:00:01.123456+00:00"
     * (servidor central). OffsetDateTime lee las dos formas en cualquier versión de Android.
     */
    fun parse(iso: String?): Instant? = try {
        if (iso.isNullOrBlank()) null else OffsetDateTime.parse(iso).toInstant()
    } catch (e: DateTimeParseException) {
        null
    }
}
