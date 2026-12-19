// Pruebas de la lógica del panel: node --test "services/master/tests/js/*.test.mjs"
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  Alarm,
  alarmLevel,
  clockOffset,
  coverageSummary,
  dayTag,
  formatClock,
  formatElapsed,
  isOverdue,
  needsClosing,
  pushDigit,
  reconnectDelay,
  repeatsText,
} from "../../src/vigia_master/static/logic.js";

const T0 = Date.parse("2026-12-17T04:00:00.000+00:00");
const state = (alerts, mqtt = true) => ({
  alerts,
  settings: { escalate_sound_after_s: 60 },
  system: { mqtt },
});
const alert = (type, status, secondsAgo = 0) => ({
  type,
  status,
  opened_at: new Date(T0 - secondsAgo * 1000).toISOString(),
});

test("una caída sin tomar suena con prioridad alta", () => {
  assert.equal(alarmLevel(state([alert("fall", "abierta", 5)]), T0, true), Alarm.HIGH);
});

test("la alarma sube de nivel si nadie la toma en el tiempo de escalamiento", () => {
  assert.equal(alarmLevel(state([alert("fall", "abierta", 60)]), T0, true), Alarm.HIGH_ESCALATED);
});

test("tomar la alerta apaga el sonido aunque siga visible", () => {
  assert.equal(alarmLevel(state([alert("fall", "tomada", 90)]), T0, true), Alarm.NONE);
});

test("la caída manda sobre el riesgo inminente", () => {
  const alerts = [alert("imminent_risk", "abierta"), alert("fall", "abierta")];
  assert.equal(alarmLevel(state(alerts), T0, true), Alarm.HIGH);
  assert.equal(alarmLevel(state([alerts[0]]), T0, true), Alarm.MEDIUM);
});

test("sin conexión o sin broker, alarma técnica; recién cargada, silencio", () => {
  assert.equal(alarmLevel(state([]), T0, false), Alarm.TECHNICAL);
  assert.equal(alarmLevel(state([], false), T0, true), Alarm.TECHNICAL);
  assert.equal(alarmLevel(null, T0, true), Alarm.NONE);
  assert.equal(alarmLevel(state([]), T0, true), Alarm.NONE);
});

test("formato del tiempo transcurrido", () => {
  const ago = (s) => new Date(T0 - s * 1000).toISOString();
  assert.equal(formatElapsed(ago(42), T0), "hace 42 s");
  assert.equal(formatElapsed(ago(180), T0), "hace 3 min");
  assert.equal(formatElapsed(ago(3900), T0), "hace 1 h 05 min");
  assert.equal(formatElapsed(ago(-5), T0), "hace 0 s"); // reloj adelantado: nunca negativo
});

test("el reloj se corrige con la hora del maestro", () => {
  assert.equal(clockOffset("2026-12-17T04:00:05.000+00:00", T0), 5000);
});

test("vencida solo si sigue sin tomar", () => {
  assert.equal(isOverdue(alert("fall", "abierta", 61), T0, 60), true);
  assert.equal(isOverdue(alert("fall", "tomada", 61), T0, 60), false);
});

test("resumen de cobertura", () => {
  const rooms = [{ state: "vigilada" }, { state: "sin_cobertura" }, { state: "vigilada" }];
  assert.deepEqual(coverageSummary(rooms), { watched: 2, problems: 1, total: 3 });
});

test("reconexión con espera creciente hasta 10 s", () => {
  assert.deepEqual([0, 1, 2, 3, 4, 9].map(reconnectDelay), [1000, 2000, 4000, 8000, 10000, 10000]);
});

test("el PIN acepta solo 6 dígitos", () => {
  assert.equal(pushDigit("12345", "6"), "123456");
  assert.equal(pushDigit("123456", "7"), "123456");
  assert.equal(pushDigit("1", "x"), "1");
});

test("la hora se muestra en formato de 24 horas", () => {
  assert.equal(formatClock("2026-12-17T16:05:00Z", "UTC"), "16:05");
  assert.equal(formatClock("2026-12-17T04:05:00Z", "UTC"), "04:05");
});

test("las alertas de otro día llevan «ayer» o la fecha", () => {
  const now = Date.parse("2026-12-19T03:16:00Z"); // 00:16 del 19 en Santiago
  const zone = "America/Santiago";
  assert.equal(dayTag("2026-12-19T03:05:00Z", now, zone), "");
  assert.equal(dayTag("2026-12-18T23:26:00Z", now, zone), "ayer");
  assert.equal(dayTag("2026-12-17T23:26:00Z", now, zone), "17-12");
});

test("el texto de repeticiones respeta singular y plural", () => {
  assert.equal(repeatsText(1), "");
  assert.equal(repeatsText(2), "se repitió 1 vez");
  assert.equal(repeatsText(6), "se repitió 5 veces");
});

test("recuerda cerrar una alerta tomada hace mucho", () => {
  const taken = (minutesAgo) => ({
    status: "tomada",
    taken_at: new Date(T0 - minutesAgo * 60_000).toISOString(),
  });
  assert.equal(needsClosing(taken(9), T0, 10), false);
  assert.equal(needsClosing(taken(11), T0, 10), true);
  assert.equal(needsClosing({ status: "abierta", taken_at: null }, T0, 10), false);
});
