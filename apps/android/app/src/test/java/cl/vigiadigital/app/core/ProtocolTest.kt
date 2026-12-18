package cl.vigiadigital.app.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ProtocolTest {
    private val state = """
        {"tipo": "estado", "hora": "2026-12-18T21:00:02Z",
         "usuario": {"usuario": "victor", "nombre": "Victor Bonta"},
         "unidades": [
           {"id": "salud-mental", "nombre": "Salud Mental Adultos", "conectada": true,
            "actualizada_en": "2026-12-18T21:00:01Z", "puede_actuar": true,
            "alertas": [
              {"id": "a-1", "tipo": "caida", "tipo_nombre": "Caída", "prioridad": 1,
               "estado": "abierta", "estado_nombre": "Sin tomar", "sala": "Sala 1",
               "cama": "Cama 2", "abierta_en": "2026-12-18T21:00:00.000Z", "tomada_en": null,
               "tomada_por": null, "campo_nuevo": 5,
               "resultados": [{"id": "caida_sin_lesion", "nombre": "Caída sin lesión"},
                              {"id": "falsa_alarma", "nombre": "Falsa alarma"}]}
            ]},
           {"id": "psiquiatria", "nombre": "Psiquiatría", "conectada": false,
            "puede_actuar": false, "alertas": []}
         ]}
    """.trimIndent()

    @Test
    fun leeElEstado() {
        val message = Protocol.parse(state) as ServerMessage.State
        val app = message.state
        assertEquals("Victor Bonta", app.displayName)
        assertEquals(2, app.units.size)
        val unit = app.units[0]
        assertTrue(unit.connected)
        assertTrue(unit.canAct)
        val alert = unit.alerts.single()
        assertEquals("Caída", alert.typeName)
        assertEquals("Sala 1 · Cama 2", alert.place)
        assertTrue(alert.isOpen)
        assertNull(alert.takenBy)
        assertEquals(listOf("caida_sin_lesion", "falsa_alarma"), alert.outcomes.map { it.id })
        assertFalse(app.units[1].canAct)
        assertEquals(alert, app.find("salud-mental", "a-1")?.second)
        assertNull(app.find("salud-mental", "otra"))
    }

    @Test
    fun leeRespuestas() {
        assertEquals(ServerMessage.Reply("r1", true, null),
            Protocol.parse("""{"tipo":"respuesta","ref":"r1","ok":true,"error":null}"""))
        assertEquals(ServerMessage.Reply("r2", false, "Ya la tomó Ana"),
            Protocol.parse("""{"tipo":"respuesta","ref":"r2","ok":false,"error":"Ya la tomó Ana"}"""))
    }

    @Test
    fun mensajesRarosNoRompen() {
        assertTrue(Protocol.parse("no es json") is ServerMessage.Unknown)
        assertTrue(Protocol.parse("[1,2]") is ServerMessage.Unknown)
        assertTrue(Protocol.parse("""{"tipo":"otro"}""") is ServerMessage.Unknown)
        val empty = Protocol.parse("""{"tipo":"estado"}""") as ServerMessage.State
        assertTrue(empty.state.units.isEmpty())
        val noId = Protocol.parse("""{"tipo":"estado","unidades":[{"nombre":"x"}]}""") as ServerMessage.State
        assertTrue(noId.state.units.isEmpty())
    }

    private fun obj(text: String): JsonObject = Json.parseToJsonElement(text).jsonObject

    @Test
    fun armaLasOrdenes() {
        val take = obj(Protocol.take("r1", "salud-mental", "a-1"))
        assertEquals("tomar", take["tipo"]!!.jsonPrimitive.content)
        assertEquals("a-1", take["alerta"]!!.jsonPrimitive.content)
        val close = obj(Protocol.close("r2", "salud-mental", "a-1", "falsa_alarma"))
        assertEquals("cerrar", close["tipo"]!!.jsonPrimitive.content)
        assertEquals("falsa_alarma", close["resultado"]!!.jsonPrimitive.content)
        val token = obj(Protocol.token("abc\"def"))
        assertEquals("abc\"def", token["token"]!!.jsonPrimitive.content)  // se escapa bien
    }
}
