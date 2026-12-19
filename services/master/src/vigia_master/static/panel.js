// Panel de la estación de enfermería.
//
// Recibe por WebSocket el estado completo de la unidad y lo dibuja. Si deja de recibirlo,
// lo dice a pantalla completa: una pantalla que muestra datos viejos como si fueran
// actuales es peor que una pantalla en blanco.
//
// Todo el texto se inserta con textContent (nunca HTML), así ningún dato puede inyectar
// código en la página.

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
} from "./logic.js";
import { AlarmSound } from "./sound.js";

const STALE_MS = 40_000; // sin mensajes en este tiempo, la conexión se da por perdida
const GRACE_MS = 10_000; // desconexiones más cortas no hacen sonar la alarma técnica
const OVERLAY_AFTER_MS = 3_000;
const DIALOG_IDLE_MS = 60_000;

const $ = (id) => document.getElementById(id);
const app = {
  state: null,
  offset: 0,
  connected: false,
  lastMessage: 0,
  disconnectedSince: Date.now(),
  attempt: 0,
  unregistered: false,
};
const sound = new AlarmSound();

const now = () => Date.now() + app.offset;

/** Crea un elemento. Los hijos de texto se agregan como texto, nunca como HTML. */
function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value === true) node.setAttribute(key, "");
    else if (value !== false && value != null) node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

const SVG = "http://www.w3.org/2000/svg";
const ICONS = {
  check: [["path", { d: "M5 12.5l4.5 4.5L19 7.5" }]],
  warn: [["path", { d: "M12 3.8L2.9 19.6h18.2z" }], ["path", { d: "M12 9.6v4.4" }],
    ["circle", { cx: "12", cy: "16.9", r: "1.25", class: "solid" }]],
  cross: [["path", { d: "M7 7l10 10M17 7L7 17" }]],
  dash: [["path", { d: "M7 12h10" }]],
  person: [["circle", { cx: "12", cy: "8", r: "3.6" }], ["path", { d: "M4.8 20c1.2-3.7 4-5.6 7.2-5.6s6 1.9 7.2 5.6" }]],
  sound: [["path", { d: "M4 9.5h3.5L12 5.5v13l-4.5-4H4z" }], ["path", { d: "M15.5 9a4.2 4.2 0 0 1 0 6M18.2 6.4a8 8 0 0 1 0 11.2" }]],
  mute: [["path", { d: "M4 9.5h3.5L12 5.5v13l-4.5-4H4z" }], ["path", { d: "M16 9.5l5 5M21 9.5l-5 5" }]],
  plug: [["path", { d: "M9 4v5M15 4v5M6.5 9h11v2.5a5.5 5.5 0 0 1-11 0zM12 17v3.5" }]],
  lock: [["rect", { x: "5", y: "10.5", width: "14", height: "10", rx: "2.5" }], ["path", { d: "M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5" }]],
  bed: [["path", { d: "M3 18V7M3 14h18v4M21 14v-2.5a3 3 0 0 0-3-3h-7V14" }], ["circle", { cx: "7", cy: "11", r: "1.8" }]],
  done: [["circle", { cx: "12", cy: "12", r: "8.5" }], ["path", { d: "M8.2 12.3l2.6 2.6 5-5.2" }]],
};

/** Una cifra del resumen: ícono en color, número grande y su etiqueta. */
function stat(id, tone, iconName, value, label) {
  const node = $(id);
  node.className = `stat ${tone}`;
  node.replaceChildren(
    h("span", { class: "stat-icon" }, icon(iconName)),
    h("span", {}, h("span", { class: "stat-value num" }, value), h("span", { class: "stat-label" }, label)),
  );
}

/** Ícono SVG decorativo (el texto de al lado dice lo mismo). */
function icon(name) {
  const node = document.createElementNS(SVG, "svg");
  node.setAttribute("viewBox", "0 0 24 24");
  node.setAttribute("class", "icon");
  node.setAttribute("aria-hidden", "true");
  for (const [tag, attrs] of ICONS[name]) {
    const part = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) part.setAttribute(key, value);
    node.append(part);
  }
  return node;
}

/** La marca de Vigía Digital: punto, anillo y arco. */
function mark() {
  const node = document.createElementNS(SVG, "svg");
  node.setAttribute("viewBox", "0 0 48 48");
  node.setAttribute("class", "mark");
  node.setAttribute("aria-hidden", "true");
  const parts = [
    ["path", { class: "arc", d: "M40 24A16 16 0 1 1 24 8", fill: "none", stroke: "currentColor", "stroke-width": "3.5", "stroke-linecap": "round" }],
    ["circle", { cx: "24", cy: "24", r: "9.5", fill: "none", stroke: "currentColor", "stroke-width": "3.5" }],
    ["circle", { cx: "24", cy: "24", r: "4", fill: "currentColor" }],
  ];
  for (const [tag, attrs] of parts) {
    const part = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) part.setAttribute(key, value);
    node.append(part);
  }
  return node;
}

// --- Conexión en vivo ---------------------------------------------------------------

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${scheme}://${location.host}/ws`);
  let opened = false;
  socket.onopen = () => {
    opened = true;
    app.attempt = 0;
  };
  socket.onmessage = (event) => {
    const data = JSON.parse(event.data);
    if (data.type === "state") receive(data);
  };
  socket.onclose = async () => {
    if (app.connected) app.disconnectedSince = Date.now();
    app.connected = false;
    app.socket = null;
    if (!opened) {
      // ¿Rechazada porque este equipo no está registrado?
      const response = await fetch("/api/estado", { cache: "no-store" }).catch(() => null);
      if (response?.status === 401) {
        app.unregistered = true;
        render();
        setTimeout(connect, 30_000);
        return;
      }
    }
    render();
    setTimeout(connect, reconnectDelay(app.attempt++));
  };
  app.socket = socket;
}

function receive(state) {
  app.state = state;
  app.offset = clockOffset(state.server_time, Date.now());
  app.lastMessage = Date.now();
  app.connected = true;
  app.unregistered = false;
  app.disconnectedSince = null;
  render();
  syncDialog();
}

/** Conectado para efectos de la alarma: se perdona un corte breve. */
function connectedForAlarm() {
  if (app.connected) return true;
  return app.disconnectedSince !== null && Date.now() - app.disconnectedSince < GRACE_MS;
}

// --- Dibujo -------------------------------------------------------------------------

function render() {
  const state = app.state;
  const t = now();
  renderOverlay();
  $("clock").textContent = formatClock(new Date(t).toISOString());
  renderConnection();
  renderSoundStatus();

  if (state) {
    $("unit-name").textContent = state.unit.name;
    const summary = coverageSummary(state.rooms);
    const note = $("coverage-summary");
    note.textContent = summary.problems
      ? `${summary.problems} con problemas`
      : summary.total ? "Todas vigiladas" : "";
    note.className = `block-note${summary.problems ? " warn" : ""}`;
    const open = state.alerts.filter((a) => a.status === "abierta").length;
    const taken = state.alerts.length - open;
    stat("stat-open", open ? "red" : "green", open ? "warn" : "check", String(open),
      open === 1 ? "Alerta sin tomar" : "Alertas sin tomar");
    stat("stat-taken", "blue", "person", String(taken), "En atención");
    stat("stat-rooms", summary.problems ? "amber" : "green", "bed",
      `${summary.watched}/${summary.total}`, "Salas vigiladas");
    stat("stat-closed", "sky", "done", String(state.closed.length),
      `Cerradas en ${state.settings.show_closed_hours ?? 12} h`);
    const warnings = [...state.warnings];
    if (sound.blocked) {
      warnings.unshift({ level: "critica", text: "El sonido está desactivado en esta pantalla. " +
        "Toca en cualquier parte para activarlo." });
    }
    $("warnings").replaceChildren(
      ...warnings.map((w) => h("div", { class: `warning ${w.level}` }, icon("warn"), h("span", {}, w.text))),
    );
    renderAlerts(state, t, summary);
    renderRooms(state);
    $("closed").replaceChildren(...state.closed.slice(0, 12).map(closedItem));
  }

  const level = app.unregistered ? Alarm.NONE : alarmLevel(state, t, connectedForAlarm());
  sound.setLevel(level);
  document.body.classList.toggle("alarm-high", level === Alarm.HIGH || level === Alarm.HIGH_ESCALATED);
  document.body.classList.toggle("alarm-medium", level === Alarm.MEDIUM);
  const open = state?.alerts.filter((a) => a.status === "abierta") ?? [];
  document.title = open.length
    ? `(${open.length}) ${open[0].type_label} · ${open[0].room_name}`
    : "Vigía Digital · Estación";
}

function renderOverlay() {
  const overlay = $("overlay");
  let content = null;
  let kind = "bad";
  if (app.unregistered) {
    kind = "info";
    content = h("div", { class: "box" },
      h("span", { class: "badge" }, icon("lock")),
      h("h1", {}, "Este equipo no está registrado"),
      h("p", {}, "Para mostrar las alertas de la unidad, Informática debe registrarlo como " +
        "estación con el comando «vigia-master estacion registrar»."));
  } else if (!app.connected && app.disconnectedSince !== null
             && Date.now() - app.disconnectedSince > OVERLAY_AFTER_MS) {
    const since = formatClock(new Date(app.disconnectedSince + app.offset).toISOString());
    content = h("div", { class: "box" },
      h("span", { class: "badge" }, icon("plug")),
      h("h1", {}, "Sin conexión con el nodo maestro"),
      h("p", {}, `Desde las ${since}. Las alertas no se están mostrando en esta pantalla.`),
      h("p", {}, "Reintentando… Si no se resuelve en un minuto, avisa a Informática."));
  }
  overlay.hidden = content === null;
  overlay.className = `overlay ${kind}`;
  overlay.replaceChildren(...(content ? [content] : []));
}

function renderConnection() {
  const chip = $("connection");
  chip.replaceChildren(h("span", { class: "dot", "aria-hidden": "true" }), app.connected ? "En línea" : "Sin conexión");
  chip.className = `pill${app.connected ? "" : " bad"}`;
}

function renderSoundStatus() {
  const chip = $("sound-status");
  const blocked = sound.blocked;
  chip.replaceChildren(icon(blocked ? "mute" : "sound"), blocked ? "Sonido desactivado: toca para activar" : "Sonido activo");
  chip.className = `pill sound${blocked ? " bad" : ""}`;
}

function renderAlerts(state, t, summary) {
  const container = $("alerts");
  $("alerts-count").textContent = state.alerts.length ? String(state.alerts.length) : "";
  if (state.alerts.length === 0) {
    container.className = "alerts";
    container.replaceChildren(h("div", { class: "calm" },
      mark(),
      h("div", {},
        h("h3", {}, "Sin alertas activas"),
        h("p", {}, `${summary.watched} de ${summary.total} salas vigiladas. Si alguien se cae, ` +
          "la alerta aparece aquí con sonido."))));
    return;
  }
  // Primero lo que nadie ha tomado (caídas antes que riesgo, la más antigua arriba);
  // las que ya están en atención van abajo y más compactas.
  const rank = (alert) => (alert.status === "abierta" ? 0 : 2) + (alert.type === "fall" ? 0 : 1);
  const alerts = [...state.alerts].sort((a, b) =>
    rank(a) - rank(b) || Date.parse(a.opened_at) - Date.parse(b.opened_at));
  container.className = `alerts${alerts[0].status === "abierta" ? " lead" : ""}`;
  container.replaceChildren(...alerts.map((alert) => alertCard(alert, state, t)));
}

function alertCard(alert, state, t) {
  const overdue = isOverdue(alert, t, state.settings.escalate_sound_after_s);
  const pending = needsClosing(alert, t, state.settings.remind_close_after_min);
  const open = alert.status === "abierta";
  const meta = [];
  let actions;
  if (open) {
    const minutes = Math.round(state.settings.escalate_sound_after_s / 60);
    meta.push(h("p", { class: "alert-meta" }, overdue ? `Nadie la ha tomado en más de ${minutes} min` : "Nadie la ha tomado"));
    actions = [
      h("button", { class: "btn green big", type: "button", onclick: () => openDialog("take", alert.id) }, "Voy"),
      h("button", { class: "btn sky", type: "button", onclick: () => openDialog("close", alert.id) }, "Cerrar"),
    ];
  } else {
    meta.push(h("p", { class: "alert-meta" }, `${alert.taken_by_name} la tomó ${formatElapsed(alert.taken_at, t)}`));
    if (pending) meta.push(h("p", { class: "alert-meta reminder" }, "Falta cerrarla con su resultado"));
    actions = [
      h("button", { class: "btn blue", type: "button", onclick: () => openDialog("close", alert.id) },
        "Cerrar con resultado"),
    ];
  }
  if (alert.event_count > 1) meta.push(h("p", { class: "alert-meta" }, `La detección ${repeatsText(alert.event_count)}`));
  const label = open ? alert.type_label : `${alert.type_label}, en atención`;
  const classes = `alert ${alert.type} ${alert.status}${overdue ? " overdue" : ""}${pending ? " pending-close" : ""}`;
  return h("article", { class: classes, "aria-label": `${label}: ${alert.room_name}` },
    h("div", { class: "alert-head" },
      h("span", { class: "alert-tag" }, icon(open ? "warn" : "person"), label),
      h("span", { class: "alert-elapsed num" }, formatElapsed(alert.opened_at, t))),
    h("div", { class: "alert-body" },
      h("div", { class: "alert-where" },
        h("span", { class: "alert-room" }, alert.room_name),
        alert.bed_name ? h("span", { class: "alert-bed" }, alert.bed_name) : null),
      meta),
    h("div", { class: "alert-actions" }, actions));
}

const ROOM_ICONS = { vigilada: "check", degradada: "warn", sin_cobertura: "cross", sin_camara: "dash" };

function renderRooms(state) {
  const tiles = state.rooms.map((room) => {
    const cameras = room.cameras.length;
    const chips = [h("span", { class: `chip ${room.state}` }, icon(ROOM_ICONS[room.state] ?? "dash"), room.state_label)];
    let extra = "";
    if (room.alert_status === "abierta") {
      chips.unshift(h("span", { class: "chip alert" }, icon("warn"), "Alerta activa"));
      extra = " with-alert";
    } else if (room.alert_status === "tomada") {
      chips.unshift(h("span", { class: "chip attention" }, icon("person"), room.attended_by));
      extra = " with-attention";
    }
    return h("div", { class: `room ${room.state}${extra}` },
      h("div", { class: "room-top" },
        h("span", { class: "room-name" }, room.name),
        h("span", { class: "room-cams" }, cameras === 1 ? "1 cámara" : `${cameras} cámaras`)),
      h("div", { class: "room-chips" }, chips));
  });
  $("rooms").replaceChildren(...tiles);
}

function whenDay(iso) {
  const tag = dayTag(iso, Date.now() + app.offset);
  return tag ? [h("small", {}, tag)] : [];
}

function closedItem(alert) {
  return h("li", {},
    h("time", { class: "when num", datetime: alert.closed_at }, formatClock(alert.closed_at),
      ...whenDay(alert.closed_at)),
    h("span", { class: "what" }, `${alert.type_label}, ${alert.room_name}`),
    h("span", { class: "how" }, `${alert.outcome_label}. Cerró ${alert.closed_by_name}.`));
}

// --- Acciones: Voy y cerrar, con PIN -----------------------------------------------------

const dialog = {
  el: null, mode: null, alertId: null, step: null, outcome: null, person: null, pin: "",
  message: "", busy: false, idle: null,
};

function currentAlert() {
  return app.state?.alerts.find((alert) => alert.id === dialog.alertId) ?? null;
}

function openDialog(mode, alertId) {
  Object.assign(dialog, {
    el: $("action-dialog"), mode, alertId, outcome: null, person: null, pin: "", message: "",
    busy: false, step: mode === "close" ? "outcome" : "person",
  });
  renderDialog();
  if (!dialog.el.open) dialog.el.showModal();
  touchDialog();
}

function closeDialog() {
  clearTimeout(dialog.idle);
  if (dialog.el?.open) dialog.el.close();
  dialog.mode = null;
}

function touchDialog() {
  clearTimeout(dialog.idle);
  dialog.idle = setTimeout(closeDialog, DIALOG_IDLE_MS);
}

/** Si la alerta cambió mientras el diálogo estaba abierto (otra persona la tomó), avisa. */
function syncDialog() {
  if (!dialog.mode || !dialog.el?.open || dialog.busy) return;
  const alert = currentAlert();
  if (!alert) {
    closeDialog();
    toast("La alerta ya fue cerrada.");
  } else if (dialog.mode === "take" && alert.status !== "abierta") {
    closeDialog();
    toast(`Ya la tomó ${alert.taken_by_name}.`);
  }
}

function renderDialog() {
  const alert = currentAlert();
  if (!alert) return closeDialog();
  const place = `${alert.type_label.toLowerCase()} en ${alert.room_name}${alert.bed_name ? `, ${alert.bed_name}` : ""}`;
  const back = (step) => h("button", { class: "btn sky", type: "button", onclick: () => go(step) }, "Atrás");
  const cancel = h("button", { class: "btn sky", type: "button", onclick: closeDialog }, "Cancelar");
  let title;
  let body;
  let footer = [cancel];

  if (dialog.step === "outcome") {
    title = "¿Cómo terminó?";
    body = h("div", { class: "options" }, alert.outcomes.map((outcome) =>
      h("button", { class: "option", type: "button", onclick: () => { dialog.outcome = outcome; go("person"); } },
        outcome.label)));
  } else if (dialog.step === "person") {
    title = "¿Quién eres?";
    const staff = app.state.staff;
    body = staff.length
      ? h("div", { class: "options" }, staff.map((person) =>
          h("button", { class: "option", type: "button", onclick: () => { dialog.person = person; go("pin"); } },
            person.name)))
      : h("p", { class: "context" }, "No hay personal registrado en esta unidad. Pide a coordinación que te agregue.");
    if (dialog.mode === "close") footer = [back("outcome"), cancel];
  } else {
    title = `PIN de ${dialog.person.name}`;
    const dots = h("div", { class: "pin-dots", "aria-label": `${dialog.pin.length} de 6 dígitos` },
      [...Array(6)].map((_, i) => h("span", { class: i < dialog.pin.length ? "filled" : "" })));
    const key = (label, action, extra = "") =>
      h("button", { type: "button", class: extra, onclick: action, disabled: dialog.busy }, label);
    const keypad = h("div", { class: "keypad" },
      ["1", "2", "3", "4", "5", "6", "7", "8", "9"].map((d) => key(d, () => typeDigit(d))),
      key("Borrar", () => { dialog.pin = dialog.pin.slice(0, -1); renderDialog(); }, "small"),
      key("0", () => typeDigit("0")),
      key("Limpiar", () => { dialog.pin = ""; renderDialog(); }, "small"));
    body = h("div", {}, dots, keypad);
    footer = [back("person"), cancel];
  }

  const action = dialog.mode === "take" ? "Vas a tomar" : `Cierras como «${dialog.outcome?.label ?? "…"}»`;
  dialog.el.replaceChildren(
    h("h2", { id: "dialog-title" }, title),
    h("p", { class: "context" }, `${action} la ${place}.`),
    body,
    h("p", { class: "message", role: "alert" }, dialog.message),
    h("div", { class: "dialog-footer" }, footer));
}

function go(step) {
  dialog.step = step;
  dialog.message = "";
  if (step !== "pin") dialog.pin = "";
  renderDialog();
  touchDialog();
}

function typeDigit(digit) {
  if (dialog.busy) return;
  dialog.pin = pushDigit(dialog.pin, digit);
  dialog.message = "";
  renderDialog();
  touchDialog();
  if (dialog.pin.length === 6) submit();
}

async function submit() {
  const alert = currentAlert();
  if (!alert) return closeDialog();
  dialog.busy = true;
  renderDialog();
  const path = `/api/alertas/${encodeURIComponent(alert.id)}/${dialog.mode === "take" ? "tomar" : "cerrar"}`;
  const body = { staff_id: dialog.person.id, pin: dialog.pin };
  if (dialog.mode === "close") body.outcome = dialog.outcome.id;
  let status = 0;
  let message = "No se pudo contactar al nodo maestro. Intenta de nuevo.";
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      credentials: "same-origin",
      cache: "no-store",
    });
    status = response.status;
    message = (await response.json().catch(() => ({}))).error ?? message;
  } catch {
    // sin red: se muestra el mensaje por defecto
  }
  dialog.busy = false;
  dialog.pin = "";
  if (status === 200) {
    const took = dialog.mode === "take";
    closeDialog();
    toast(took ? "Alerta tomada. El sonido se apagó." : "Alerta cerrada.");
    return;
  }
  if (status === 409 || status === 404) {
    closeDialog();
    toast(message);
    return;
  }
  dialog.message = message;
  if (status === 423) dialog.step = "person";
  renderDialog();
  touchDialog();
}

let toastTimer = null;
function toast(text) {
  const node = $("toast");
  node.textContent = text;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 5000);
}

// --- Arranque ------------------------------------------------------------------------

document.addEventListener("keydown", (event) => {
  if (!dialog.mode || dialog.step !== "pin") return;
  if (/^\d$/.test(event.key)) typeDigit(event.key);
  else if (event.key === "Backspace") { dialog.pin = dialog.pin.slice(0, -1); renderDialog(); }
});

// Cualquier toque activa el sonido si el navegador lo tenía bloqueado.
document.addEventListener("pointerdown", () => {
  if (sound.blocked) sound.unlock().then(render);
}, { capture: true });

$("sound-status").addEventListener("click", () => sound.unlock().then(render));
$("test-sound").addEventListener("click", async () => {
  await sound.unlock();
  sound.test(Alarm.HIGH);
  render();
});
$("action-dialog").addEventListener("close", () => {
  clearTimeout(dialog.idle);
  dialog.mode = null;
});
sound.onBlocked = renderSoundStatus;

// En modo quiosco (--autoplay-policy=no-user-gesture-required) esto basta para sonar.
sound.unlock().catch(() => {}).finally(render);

setInterval(() => {
  if (app.connected && Date.now() - app.lastMessage > STALE_MS) {
    app.connected = false;
    app.disconnectedSince = app.lastMessage;
    app.socket?.close();
  }
  render();
}, 1000);

connect();
