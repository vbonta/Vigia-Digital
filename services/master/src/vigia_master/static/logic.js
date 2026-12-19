// Lógica del panel sin acceso al DOM ni al audio: se prueba con `node --test`.

/** Nivel de alarma sonora que corresponde al estado actual. */
export const Alarm = Object.freeze({
  NONE: "none",
  HIGH: "high", // caída sin tomar
  HIGH_ESCALATED: "high-escalated", // caída sin tomar por más del tiempo de escalamiento
  MEDIUM: "medium", // riesgo inminente sin tomar
  TECHNICAL: "technical", // la pantalla no está recibiendo alertas
});

/**
 * Decide qué debe sonar. Solo suenan las alertas que nadie ha tomado: al presionar «Voy»
 * el sonido se apaga en la estación, aunque la alerta siga visible.
 * @param {object|null} state último estado recibido del maestro
 * @param {number} now hora actual corregida con el reloj del maestro (ms)
 * @param {boolean} connected si la conexión en vivo está activa y al día
 */
export function alarmLevel(state, now, connected) {
  if (!connected) return Alarm.TECHNICAL;
  if (!state) return Alarm.NONE; // recién cargada, esperando el primer estado
  const open = state.alerts.filter((alert) => alert.status === "abierta");
  const falls = open.filter((alert) => alert.type === "fall");
  if (falls.length > 0) {
    const limit = state.settings.escalate_sound_after_s * 1000;
    const oldest = Math.min(...falls.map((alert) => Date.parse(alert.opened_at)));
    return now - oldest >= limit ? Alarm.HIGH_ESCALATED : Alarm.HIGH;
  }
  if (open.length > 0) return Alarm.MEDIUM;
  if (!state.system.mqtt) return Alarm.TECHNICAL;
  return Alarm.NONE;
}

/** "hace 42 s", "hace 3 min", "hace 1 h 05 min". */
export function formatElapsed(fromIso, now) {
  const seconds = Math.max(0, Math.floor((now - Date.parse(fromIso)) / 1000));
  if (seconds < 60) return `hace ${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `hace ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return `hace ${hours} h ${String(minutes % 60).padStart(2, "0")} min`;
}

/** Hora local HH:MM (24 horas) de una marca ISO. */
export function formatClock(iso, timeZone) {
  return new Date(iso).toLocaleTimeString("es-CL", {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZone,
  });
}

/**
 * Día de una marca ISO respecto de `nowMs`: "" si es hoy, "ayer", o "dd-mm" si es anterior.
 * Compara fechas del calendario local, así que un cambio de horario no lo confunde.
 */
export function dayTag(iso, nowMs, timeZone) {
  const ymd = (ms) => new Date(ms).toLocaleDateString("en-CA", { timeZone }).split("-").map(Number);
  const [y, m, d] = ymd(Date.parse(iso));
  const [ny, nm, nd] = ymd(nowMs);
  const days = Math.round((Date.UTC(ny, nm - 1, nd) - Date.UTC(y, m - 1, d)) / 86_400_000);
  if (days <= 0) return "";
  if (days === 1) return "ayer";
  return `${String(d).padStart(2, "0")}-${String(m).padStart(2, "0")}`;
}

/** Diferencia entre el reloj del maestro y el de este equipo (ms). */
export function clockOffset(serverIso, localNow) {
  return Date.parse(serverIso) - localNow;
}

/** Si una alerta superó el tiempo de escalamiento sin que nadie la tomara. */
export function isOverdue(alert, now, escalateSeconds) {
  return alert.status === "abierta" && now - Date.parse(alert.opened_at) >= escalateSeconds * 1000;
}

/** Si una alerta tomada lleva demasiado tiempo sin cerrarse. */
export function needsClosing(alert, now, remindMinutes) {
  return alert.status === "tomada" && alert.taken_at !== null
    && now - Date.parse(alert.taken_at) >= remindMinutes * 60_000;
}

/** Resumen de cobertura para la barra superior. */
export function coverageSummary(rooms) {
  const watched = rooms.filter((room) => room.state === "vigilada").length;
  const problems = rooms.filter((room) => room.state !== "vigilada").length;
  return { watched, problems, total: rooms.length };
}

/** Siguiente espera para reconectar: 1, 2, 4, 8 y luego 10 s. */
export function reconnectDelay(attempt) {
  return Math.min(10_000, 1000 * 2 ** Math.max(0, attempt));
}

/** "se repitió 1 vez" / "se repitió 4 veces"; vacío si llegó un solo evento. */
export function repeatsText(eventCount) {
  const repeats = eventCount - 1;
  if (repeats < 1) return "";
  return `se repitió ${repeats} ${repeats === 1 ? "vez" : "veces"}`;
}

/** Agrega un dígito al PIN en curso (máximo 6). */
export function pushDigit(pin, digit) {
  if (!/^\d$/.test(digit) || pin.length >= 6) return pin;
  return pin + digit;
}
