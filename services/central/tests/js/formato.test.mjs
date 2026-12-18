import assert from "node:assert/strict";
import { test } from "node:test";

import * as fmt from "../../src/vigia_central/static/formato.js";

test("duraciones legibles", () => {
  assert.equal(fmt.durationText(0), "menos de 1 min");
  assert.equal(fmt.durationText(59_999), "menos de 1 min");
  assert.equal(fmt.durationText(60_000), "1 min");
  assert.equal(fmt.durationText(35 * 60_000 + 10_000), "35 min");
  assert.equal(fmt.durationText(2 * 3_600_000), "2 h");
  assert.equal(fmt.durationText(4 * 3_600_000 + 12 * 60_000), "4 h 12 min");
});

test("vuelve a preguntar justo después del cambio, y al menos cada minuto", () => {
  const at = (s) => `2026-12-17T22:59:${s}Z`;
  assert.equal(fmt.nextRefreshMs({ ahora: at("40"), proximo_cambio: "2026-12-17T23:00:00Z" }), 21_000);
  assert.equal(fmt.nextRefreshMs({ ahora: at("00"), proximo_cambio: "2026-12-18T11:00:00Z" }), 60_000);
  assert.equal(fmt.nextRefreshMs({ ahora: "2026-12-17T23:00:05Z", proximo_cambio: "2026-12-17T23:00:00Z" }), 1_000);
  assert.equal(fmt.nextRefreshMs({ ahora: at("00"), proximo_cambio: null }), 60_000);
  assert.equal(fmt.nextRefreshMs(null), 60_000);
});

test("días del calendario sin correrse por la zona horaria", () => {
  assert.equal(fmt.addDays("2026-12-31", 1), "2027-01-01");
  assert.equal(fmt.addDays("2027-03-01", -1), "2027-02-28");
  assert.equal(fmt.addDays("2027-09-04", 1), "2027-09-05"); // día del cambio de hora en Chile
  const f = fmt.makeFormats("America/Santiago");
  assert.match(f.dayShort.format(fmt.dayDate("2026-12-17")), /17/);
});

test("hora del hospital, no la del equipo", () => {
  const f = fmt.makeFormats("America/Santiago");
  assert.equal(f.time.format(new Date("2026-12-17T23:00:00Z")), "20:00");
  assert.equal(fmt.localInputValue("2026-12-18T06:00:00Z", "America/Santiago"), "2026-12-18T03:00");
});

const instance = (dia, codigo, extra = {}) => ({
  clave: `${dia}/${codigo}`, dia, turno: { codigo }, equipos: [{ id: "a", nombre: "Equipo A" }],
  personas: [], ausentes: [], sin_jefatura: false, falta_personal: false, ...extra,
});

test("filas del calendario: un día por fila y un hueco donde no hay turno", () => {
  const rows = fmt.calendarRows({
    desde: "2026-12-17", hasta: "2026-12-18",
    tipos: [{ codigo: "L" }, { codigo: "N" }],
    turnos: [instance("2026-12-17", "L"), instance("2026-12-17", "N"), instance("2026-12-18", "N")],
  });
  assert.deepEqual(rows.map((r) => r.day), ["2026-12-17", "2026-12-18"]);
  assert.deepEqual(rows[1].cells.map((c) => c?.clave ?? null), [null, "2026-12-18/N"]);
});

test("candidatos a reemplazo: ni los que ya están ni los ausentes", () => {
  const staff = [{ id: "1" }, { id: "2" }, { id: "3" }, { id: "4" }];
  const shift = instance("2026-12-17", "L", {
    personas: [{ id: "1" }],
    ausentes: [{ persona: { id: "2" }, ausencia: {} }],
  });
  assert.deepEqual(fmt.replacementCandidates(staff, shift).map((p) => p.id), ["3", "4"]);
});

test("avisos de un turno, salvo si ya pasó", () => {
  const shift = instance("2026-12-17", "L", { sin_jefatura: true, falta_personal: true });
  assert.deepEqual(fmt.warningsOf(shift), ["Sin jefatura", "Falta personal"]);
  assert.deepEqual(fmt.warningsOf(shift, { past: true }), []);
  assert.equal(fmt.teamNames(instance("2026-12-17", "L", { equipos: [] })), "Solo reemplazos");
});

test("los tipos de ausencia coinciden con los de la base", () => {
  assert.deepEqual(fmt.ABSENCE_KINDS.map(([k]) => k), ["licencia", "feriado", "permiso", "capacitacion", "otro"]);
});
