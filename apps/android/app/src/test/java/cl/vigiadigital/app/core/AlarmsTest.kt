package cl.vigiadigital.app.core

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AlarmsTest {
    private fun alert(id: String, status: String = "abierta", priority: Int = 1, opened: String = "2026-12-18T21:00:00Z") =
        Alert(id, "caida", "Caída", priority, status, status, "Sala 1", null, opened, null, null, emptyList())

    private fun state(vararg alerts: Alert, canAct: Boolean = true) = AppState(
        "victor", "Victor Bonta",
        listOf(UnitState("salud-mental", "Salud Mental", true, canAct, alerts.toList())),
    )

    @Test
    fun suenaSoloConAlertasSinTomar() {
        assertTrue(AlarmPolicy.ringing(null).isEmpty())
        assertTrue(AlarmPolicy.ringing(state()).isEmpty())
        assertEquals(listOf("a"), AlarmPolicy.ringing(state(alert("a"), alert("b", "tomada"))).map { it.alert.id })
    }

    @Test
    fun calidadNoSuena() {
        assertTrue(AlarmPolicy.ringing(state(alert("a"), canAct = false)).isEmpty())
    }

    @Test
    fun primeroLaMasUrgenteYLaMasAntigua() {
        val ordered = AlarmPolicy.ringing(state(
            alert("riesgo", priority = 2, opened = "2026-12-18T20:00:00Z"),
            alert("caida-nueva", opened = "2026-12-18T21:05:00Z"),
            alert("caida-vieja", opened = "2026-12-18T21:00:00Z"),
        )).map { it.alert.id }
        assertEquals(listOf("caida-vieja", "caida-nueva", "riesgo"), ordered)
    }

    @Test
    fun soloLasNuevasAbrenLaPantalla() {
        val before = state(alert("a"))
        val after = state(alert("a"), alert("b"))
        assertEquals(listOf("b"), AlarmPolicy.newlyRinging(before, after).map { it.alert.id })
        assertTrue(AlarmPolicy.newlyRinging(after, after).isEmpty())
        // Si la tomaron y vuelve a abrirse (otra caída), suena de nuevo
        val taken = state(alert("a", "tomada"))
        assertEquals(listOf("a"), AlarmPolicy.newlyRinging(taken, before).map { it.alert.id })
    }

    @Test
    fun esperasCrecientes() {
        val backoff = Backoff()
        assertEquals(listOf(1_000L, 2_000L, 4_000L, 8_000L, 16_000L, 30_000L, 30_000L),
            List(7) { backoff.nextDelayMs() })
        backoff.reset()
        assertEquals(1_000L, backoff.nextDelayMs())
    }

    @Test
    fun renovacionDelToken() {
        assertEquals(240_000L, TokenTiming.renewInMs(expiresAtMs = 300_000, nowMs = 0))
        assertEquals(10_000L, TokenTiming.renewInMs(expiresAtMs = 30_000, nowMs = 0))
        assertEquals(60_000L, TokenTiming.renewInMs(expiresAtMs = null, nowMs = 0))
    }

    @Test
    fun tiempoTranscurrido() {
        val now = Instant.parse("2026-12-18T21:10:30Z")
        assertEquals("Hace 30 s", Elapsed.since("2026-12-18T21:10:00Z", now))
        assertEquals("Hace 10 min", Elapsed.since("2026-12-18T21:00:00.000Z", now))
        assertEquals("Hace 2 h 10 min", Elapsed.since("2026-12-18T19:00:00Z", now))
        assertEquals("", Elapsed.since("ayer", now))
        assertEquals("", Elapsed.since(null, now))
        // El servidor central manda la hora con +00:00 en vez de Z.
        assertEquals("Hace 1 min", Elapsed.since("2026-12-18T21:09:00.123456+00:00", now))
        assertEquals("18:05", Elapsed.clock("2026-12-18T21:05:00.000Z", java.time.ZoneId.of("America/Santiago")))
        assertEquals("—", Elapsed.clock(null))
    }

    @Test
    fun diaDeLasCerradas() {
        val zone = java.time.ZoneId.of("America/Santiago")
        val now = Instant.parse("2026-12-19T03:16:00Z") // 00:16 del 19 en Santiago
        assertEquals("", Elapsed.day("2026-12-19T03:05:00Z", now, zone))
        assertEquals("ayer", Elapsed.day("2026-12-18T23:26:00Z", now, zone))
        assertEquals("17-12", Elapsed.day("2026-12-17T23:26:00+00:00", now, zone))
        assertEquals("", Elapsed.day(null, now, zone))
    }
}
