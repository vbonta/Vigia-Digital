// Panel de gestión: inicio de sesión con Keycloak y vista de la cuenta.
// Todo el texto que viene del servidor se pone con textContent, nunca como HTML.

import * as oidc from "./oidc.js";
import { bindRosterControls, startRoster, stopRoster } from "./turnos.js";

const AUTO_KEY = "vigia.gestion.activa"; // "ya inició sesión en esta pestaña": no es un token
const RETRY_MS = 15_000;

const $ = (id) => document.getElementById(id);

const session = {
  cfg: null,
  access: null,
  refresh: null,
  idToken: null,
  expiresAt: 0,
  refreshTimer: null,
  idleTimer: null,
  lastActivity: Date.now(),
};

// --- Vistas ---------------------------------------------------------------------------

function show(view) {
  document.body.dataset.view = view;
  for (const name of ["loading", "login", "panel"]) $(`view-${name}`).hidden = name !== view;
  $("user-box").hidden = view !== "panel";
  if (view !== "panel") $("idle-warning").hidden = true;
}

function setMessage(element, text, kind = "info") {
  element.hidden = !text;
  element.textContent = text ?? "";
  element.className = `message ${kind}`;
}

function showLogin(text, kind = "info") {
  show("login");
  setMessage($("login-message"), text, kind);
  $("login").disabled = false;
}

const timeFormat = new Intl.DateTimeFormat("es-CL", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

function listInto(list, items, render) {
  list.replaceChildren(...items.map((item) => {
    const li = document.createElement("li");
    render(li, item);
    return li;
  }));
}

function renderMe(me) {
  $("user-name").textContent = me.nombre;
  const words = me.nombre.trim().split(/\s+/).filter(Boolean);
  $("user-initials").textContent =
    ((words[0]?.[0] ?? "") + (words.length > 1 ? words[words.length - 1][0] : "")).toUpperCase();
  $("me-user").textContent = me.usuario;
  $("me-email").textContent = me.correo ?? "—";
  listInto($("me-roles"), me.roles.length ? me.roles : [{ nombre: "Sin rol" }],
    (li, role) => { li.textContent = role.nombre; });
  listInto($("me-units"), me.unidades.length ? me.unidades : [{ nombre: "Sin unidad asignada" }],
    (li, unit) => { li.textContent = unit.nombre; });
  listInto($("visible-units"), me.unidades_visibles, (li, unit) => {
    const name = document.createElement("span");
    name.className = "unit-label";
    name.textContent = unit.nombre;
    const id = document.createElement("span");
    id.className = "unit-id";
    id.textContent = unit.id;
    li.append(name, id);
  });
  if (!me.unidades_visibles.length) {
    listInto($("visible-units"), [null], (li) => { li.textContent = "Ninguna por ahora."; });
  }
  $("session-client").textContent = me.aplicacion;
  $("session-idle").textContent = `${session.cfg.idle_logout_min} min sin uso`;
  $("account-link").href = session.cfg.account_url;

  const notes = [];
  if (!me.roles.length) notes.push("Tu cuenta no tiene un rol asignado. Pide a Informática que te asigne uno.");
  if (me.unidades_desconocidas.length) {
    notes.push(`Tu cuenta pertenece a unidades que este hospital no tiene: ${me.unidades_desconocidas.join(", ")}.`);
  }
  setMessage($("panel-message"), notes.join(" "), "warn");
}

function renderTokenTimes(renewed) {
  $("session-expires").textContent = timeFormat.format(new Date(session.expiresAt));
  if (renewed) $("session-renewed").textContent = timeFormat.format(new Date());
}

// --- Tokens ---------------------------------------------------------------------------

async function postToken(body) {
  let response;
  try {
    response = await fetch(session.cfg.token_endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body,
      credentials: "omit",
      cache: "no-store",
    });
  } catch {
    throw new oidc.LoginError("No se pudo contactar a Keycloak.", "red");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new oidc.LoginError("Keycloak rechazó la solicitud.", data.error ?? "token");
  return data;
}

function acceptTokens(tokens) {
  session.access = tokens.access_token;
  session.refresh = tokens.refresh_token ?? session.refresh;
  session.idToken = tokens.id_token ?? session.idToken;
  session.expiresAt = Date.now() + tokens.expires_in * 1000;
  clearTimeout(session.refreshTimer);
  session.refreshTimer = setTimeout(refreshNow, oidc.refreshDelayMs(tokens.expires_in));
}

async function refreshNow() {
  clearTimeout(session.refreshTimer);
  if (!session.refresh) return endSession("vencida");
  try {
    acceptTokens(await postToken(oidc.refreshExchange(session.cfg, session.refresh)));
    renderTokenTimes(true);
    return true;
  } catch (error) {
    if (error.code === "red" && Date.now() < session.expiresAt) {
      session.refreshTimer = setTimeout(refreshNow, RETRY_MS); // Keycloak en reinicio: reintentar
      return false;
    }
    endSession(error.code === "red" ? "red" : "vencida");
    return false;
  }
}

function forget() {
  stopRoster();
  clearTimeout(session.refreshTimer);
  clearInterval(session.idleTimer);
  Object.assign(session, { access: null, refresh: null, idToken: null, expiresAt: 0 });
  sessionStorage.removeItem(AUTO_KEY);
}

/** La sesión ya no existe en Keycloak: basta con olvidarla aquí. */
function endSession(reason) {
  forget();
  showLogin(oidc.EXIT_MESSAGES[reason], reason === "manual" ? "info" : "warn");
}

/** Cierra la sesión también en Keycloak, para que nadie entre sin clave en este equipo. */
function logout(reason) {
  const url = oidc.logoutUrl(session.cfg, session.idToken, reason);
  forget();
  show("loading");
  location.assign(url);
}

// --- Inicio de sesión -----------------------------------------------------------------

async function startLogin() {
  $("login").disabled = true;
  const pending = {
    verifier: oidc.randomToken(32),
    state: oidc.randomToken(16),
    nonce: oidc.randomToken(16),
    created: Date.now(),
  };
  oidc.savePending(sessionStorage, pending);
  const challenge = await oidc.pkceChallenge(pending.verifier);
  location.assign(oidc.authorizationUrl(session.cfg, { ...pending, challenge }));
}

async function finishLogin(callback) {
  const pending = oidc.takePending(sessionStorage);
  const code = oidc.checkCallback(callback, pending, session.cfg);
  const tokens = await postToken(oidc.codeExchange(session.cfg, code, pending.verifier));
  oidc.checkIdToken(tokens.id_token, pending, session.cfg);
  acceptTokens(tokens);
  sessionStorage.setItem(AUTO_KEY, "1");
}

// --- API ------------------------------------------------------------------------------

class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function api(path, options = {}, retried = false) {
  const init = {
    method: options.method ?? "GET",
    headers: { Authorization: `Bearer ${session.access}` },
    cache: "no-store",
  };
  if (options.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  const response = await fetch(path, init);
  if (response.status === 401 && !retried && (await refreshNow())) return api(path, options, true);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, data.error ?? `Error ${response.status}`);
  return data;
}

async function enterPanel() {
  try {
    const me = await api("/api/yo");
    renderMe(me);
    renderTokenTimes(false);
    show("panel");
    watchIdle();
    await startRoster({ api, cfg: session.cfg, me });
  } catch (error) {
    if (!session.access) return; // la sesión ya terminó y se mostró el motivo
    forget();
    const text = error.status === 503
      ? "El servidor central no puede contactar a Keycloak. Inténtalo en un momento."
      : `No se pudo cargar tu cuenta: ${error.message}`;
    showLogin(text, "error");
  }
}

// --- Inactividad ----------------------------------------------------------------------

function touch() {
  session.lastActivity = Date.now();
  $("idle-warning").hidden = true;
}

function watchIdle() {
  touch();
  clearInterval(session.idleTimer);
  session.idleTimer = setInterval(() => {
    const idle = oidc.idleState(session.lastActivity, Date.now(), session.cfg.idle_logout_min);
    if (idle.state === "cerrar") return logout("inactividad");
    $("idle-warning").hidden = idle.state !== "aviso";
    if (idle.state === "aviso") {
      $("idle-text").textContent = `Por inactividad, la sesión se cerrará en ${idle.remainingS} s.`;
    }
  }, 1000);
}

for (const kind of ["pointerdown", "keydown", "wheel", "touchstart"]) {
  addEventListener(kind, () => { if (session.access) touch(); }, { passive: true });
}

// --- Arranque -------------------------------------------------------------------------

async function main() {
  $("login").addEventListener("click", startLogin);
  $("logout").addEventListener("click", () => logout("manual"));
  $("stay").addEventListener("click", touch);
  bindRosterControls();

  try {
    const response = await fetch("/api/configuracion", { cache: "no-store" });
    if (!response.ok) throw new Error();
    session.cfg = await response.json();
  } catch {
    showLogin("No se pudo cargar el panel. Revisa que el servidor central esté corriendo.", "error");
    $("login").disabled = true;
    return;
  }
  $("hospital").textContent = session.cfg.hospital;
  $("login-hospital").textContent = session.cfg.hospital;

  const callback = oidc.readCallback(location.href);
  const exitReason = new URL(location.href).searchParams.get("salida");
  if (callback || exitReason) history.replaceState(null, "", "/"); // el código no queda en el historial

  if (callback) {
    try {
      await finishLogin(callback);
    } catch (error) {
      forget();
      showLogin(error.message, "error");
      return;
    }
    await enterPanel();
    return;
  }
  if (exitReason) {
    sessionStorage.removeItem(AUTO_KEY);
    showLogin(oidc.EXIT_MESSAGES[exitReason] ?? oidc.EXIT_MESSAGES.manual, exitReason === "manual" ? "info" : "warn");
    return;
  }
  if (sessionStorage.getItem(AUTO_KEY)) {
    // Recargó la página: Keycloak aún tiene su sesión y devuelve un código sin pedir clave.
    await startLogin();
    return;
  }
  showLogin();
}

main();
