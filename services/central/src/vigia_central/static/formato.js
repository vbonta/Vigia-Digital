// Funciones puras del panel de turnos: fechas en la hora del hospital, duraciones y
// armado del calendario. No tocan la página, así se prueban en Node.

export function makeFormats(timeZone) {
  const base = { timeZone, hourCycle: "h23" };
  return {
    time: new Intl.DateTimeFormat("es-CL", { ...base, hour: "2-digit", minute: "2-digit" }),
    dayShort: new Intl.DateTimeFormat("es-CL", { timeZone: "UTC", weekday: "short", day: "2-digit", month: "2-digit" }),
    dayLong: new Intl.DateTimeFormat("es-CL", { timeZone: "UTC", weekday: "long", day: "numeric", month: "long" }),
    dateTime: new Intl.DateTimeFormat("es-CL", {
      ...base, weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
    }),
  };
}

/** "2026-12-17" (día del calendario, sin hora) → Date a mediodía UTC, para formatearlo
    sin que la zona horaria del equipo lo corra de día. */
export function dayDate(isoDay) {
  return new Date(`${isoDay}T12:00:00Z`);
}

export function addDays(isoDay, n) {
  const d = dayDate(isoDay);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

/** Duración legible: "4 h 12 min", "35 min", "menos de 1 min". */
export function durationText(ms) {
  if (ms < 60_000) return "menos de 1 min";
  const totalMin = Math.floor(ms / 60_000);
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  if (h === 0) return `${m} min`;
  return m === 0 ? `${h} h` : `${h} h ${m} min`;
}

/** Cuánto esperar para volver a preguntar: justo después del próximo cambio, y nunca
    más de un minuto (así llegan también los cambios que hizo otra persona). */
export function nextRefreshMs(data, { maxMs = 60_000, afterMs = 1_000 } = {}) {
  if (!data?.proximo_cambio || !data?.ahora) return maxMs;
  const untilChange = Date.parse(data.proximo_cambio) - Date.parse(data.ahora) + afterMs;
  return Math.max(afterMs, Math.min(maxMs, untilChange));
}

/** Filas del calendario: una por día, una celda por tipo de turno (null si no hay). */
export function calendarRows(data) {
  const byKey = new Map(data.turnos.map((t) => [t.clave, t]));
  const rows = [];
  for (let day = data.desde; day <= data.hasta; day = addDays(day, 1)) {
    rows.push({
      day,
      cells: data.tipos.map((tipo) => byKey.get(`${day}/${tipo.codigo}`) ?? null),
    });
  }
  return rows;
}

/** Personas que se pueden agregar como reemplazo a un turno: activas, que no están ya en
    él y que no están ausentes ese día. */
export function replacementCandidates(staff, instance) {
  const taken = new Set([
    ...instance.personas.map((p) => p.id),
    ...instance.ausentes.map((a) => a.persona.id),
  ]);
  return staff.filter((p) => !taken.has(p.id));
}

/** Valor para un <input type="datetime-local"> con la hora del hospital. */
export function localInputValue(iso, timeZone) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", {
      timeZone, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit",
    }).formatToParts(new Date(iso)).map((p) => [p.type, p.value]),
  );
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
}

export function teamNames(instance) {
  return instance.equipos.length ? instance.equipos.map((e) => e.nombre).join(", ") : "Solo reemplazos";
}

export function warningsOf(instance, { past = false } = {}) {
  if (past) return [];
  const list = [];
  if (instance.sin_jefatura) list.push("Sin jefatura");
  if (instance.falta_personal) list.push("Falta personal");
  return list;
}

export const ABSENCE_KINDS = [
  ["licencia", "Licencia"],
  ["feriado", "Feriado legal"],
  ["permiso", "Permiso"],
  ["capacitacion", "Capacitación"],
  ["otro", "Otro motivo"],
];
