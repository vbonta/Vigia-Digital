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
    $("coverage-summary").replaceChildren(
      h("strong", {}, `${summary.watched} de ${summary.total}`),
      " salas vigiladas",
      summary.problems ? ` · ${summary.problems} con problemas` : "",
    );
    const warnings = [...state.warnings];
    if (sound.blocked) {
      warnings.unshift({ level: "critica", text: "El sonido está desactivado en esta pantalla. " +
        "Toca en cualquier parte para activarlo." });
    }
    $("warnings").replaceChildren(
      ...warnings.map((w) => h("div", { class: `warning ${w.level}` }, w.text)),
    );
    renderAlerts(state, t);
    renderRooms(state);
    $("closed").replaceChildren(...state.closed.slice(0, 8).map(closedItem));
  }

  const level = app.unregistered ? Alarm.NONE : alarmLevel(state, t, connectedForAlarm());
  sound.setLevel(level);
  document.body.classList.toggle("alarm-high", level === Alarm.HIGH || level === Alarm.HIGH_ESCALATED);
  document.body.classList.toggle("alarm-medium", level === Alarm.MEDIUM);
  const open = state?.alerts.filter((a) => a.status === "abierta") ?? [];
  document.title = open.length
    ? `(${open.length}) ${open[0].type_label.toUpperCase()} · ${open[0].room_name}`
    : "Vigía Digital · Estación";
}

function renderOverlay() {
  const overlay = $("overlay");
  let content = null;
  if (app.unregistered) {
    content = h("div", { class: "box" },
      h("h1", {}, "Este equipo no está registrado"),
      h("p", {}, "Para mostrar las alertas de la unidad, Informática debe registrarlo como " +
        "estación con el comando «vigia-master estacion registrar»."));
  } else if (!app.connected && app.disconnectedSince !== null
             && Date.now() - app.disconnectedSince > OVERLAY_AFTER_MS) {
    const since = formatClock(new Date(app.disconnectedSince + app.offset).toISOString());
    content = h("div", { class: "box" },
      h("h1", {}, "Sin conexión con el nodo maestro"),
      h("p", {}, `Desde las ${since}. Las alertas no se están mostrando en esta pantalla.`),
      h("p", {}, "Reintentando… Si no se resuelve en un minuto, avisa a Informática."));
  }
  overlay.hidden = content === null;
  overlay.className = `overlay${content ? " bad" : ""}`;
  overlay.replaceChildren(...(content ? [content] : []));
}

function renderConnection() {
  const chip = $("connection");
  chip.textContent = app.connected ? "En línea" : "Sin conexión";
  chip.className = `chip ${app.connected ? "ok" : "bad"}`;
}

function renderSoundStatus() {
  const chip = $("sound-status");
  const blocked = sound.blocked;
  chip.textContent = blocked ? "Sonido desactivado: toca para activar" : "Sonido activo";
  chip.className = `chip ${blocked ? "bad" : "ok"}`;
}

function renderAlerts(state, t) {
  const container = $("alerts");
  if (state.alerts.length === 0) {
    container.replaceChildren(h("div", { class: "calm" },
      h("span", { class: "mark", "aria-hidden": "true" }, "✓"),
      h("strong", {}, "Sin alertas activas"),
      h("span", {}, "Las alertas aparecen aquí con sonido y luz.")));
    return;
  }
  container.replaceChildren(...state.alerts.map((alert) => alertCard(alert, state, t)));
}

function alertCard(alert, state, t) {
  const overdue = isOverdue(alert, t, state.settings.escalate_sound_after_s);
  const repeats = alert.event_count > 1 ? ` · ${repeatsText(alert.event_count)}` : "";
  let meta;
  let actions;
  if (alert.status === "abierta") {
    meta = overdue ? `Sin tomar · más de ${Math.round(state.settings.escalate_sound_after_s / 60)} min` : "Sin tomar";
    actions = [
      h("button", { class: "primary", type: "button", onclick: () => openDialog("take", alert.id) }, "Voy"),
      h("button", { class: "secondary", type: "button", onclick: () => openDialog("close", alert.id) }, "Cerrar"),
    ];
  } else {
    meta = `Tomada por ${alert.taken_by_name} ${formatElapsed(alert.taken_at, t)}`;
    if (needsClosing(alert, t, state.settings.remind_close_after_min)) {
      meta += " · falta cerrarla";
    }
    actions = [
      h("button", { class: "primary", type: "button", onclick: () => openDialog("close", alert.id) },
        "Cerrar con resultado"),
    ];
  }
  const pending = needsClosing(alert, t, state.settings.remind_close_after_min);
  const classes = `alert-card ${alert.type} ${alert.status}${overdue ? " overdue" : ""}${pending ? " pending-close" : ""}`;
  return h("article", { class: classes },
    h("div", { class: "alert-head" },
      h("span", { class: "alert-type" }, alert.type_label.toUpperCase()),
      h("span", { class: "alert-elapsed" }, formatElapsed(alert.opened_at, t))),
    h("div", { class: "alert-place" },
      alert.room_name,
      alert.bed_name ? h("span", { class: "bed" }, ` · ${alert.bed_name}`) : null),
    h("div", { class: "alert-meta" }, meta + repeats),
    h("div", { class: "alert-actions" }, actions));
}

function renderRooms(state) {
  const tiles = state.rooms.map((room) => {
    const cameras = room.cameras.length;
    const detail = cameras > 1 ? `${room.state_label} · ${cameras} cámaras` : room.state_label;
    let badge = null;
    let extra = "";
    if (room.alert_status === "abierta") {
      badge = h("span", { class: "room-alert" }, "Alerta activa");
      extra = " with-alert";
    } else if (room.alert_status === "tomada") {
      badge = h("span", { class: "room-attention" }, `En atención · ${room.attended_by}`);
      extra = " with-attention";
    }
    return h("div", { class: `room ${room.state}${extra}` },
      h("span", { class: "room-name" }, room.name),
      badge,
      h("span", { class: "room-state" }, detail));
  });
  $("rooms").replaceChildren(...tiles);
}

function closedItem(alert) {
  return h("li", {},
    h("strong", {}, `${formatClock(alert.closed_at)} · ${alert.room_name}`),
    ` · ${alert.outcome_label} · ${alert.closed_by_name}`);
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
  const place = `${alert.type_label} en ${alert.room_name}${alert.bed_name ? ` · ${alert.bed_name}` : ""}`;
  const back = (step) => h("button", { class: "secondary", type: "button", onclick: () => go(step) }, "Atrás");
  const cancel = h("button", { class: "secondary", type: "button", onclick: closeDialog }, "Cancelar");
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
      : h("p", {}, "No hay personal registrado en esta unidad. Pide a coordinación que te agregue.");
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

  const action = dialog.mode === "take" ? "Tomar la alerta" : `Cerrar como «${dialog.outcome?.label ?? "…"}»`;
  dialog.el.replaceChildren(
    h("h2", { id: "dialog-title" }, title),
    h("p", { class: "context" }, `${action} · ${place}`),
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
