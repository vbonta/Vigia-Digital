// Panel de turnos: quién está de turno (cambia solo a la hora del cambio), calendario con
// ausencias y reemplazos, ausencias y cambios recientes. Todo el texto que viene del
// servidor se pone con textContent.

import * as fmt from "./formato.js";

const $ = (id) => document.getElementById(id);
const COVERAGE_DAYS = 14;
const CALENDAR_DAYS = 7;

let ctx = null; // { api, cfg, me, unit, formats, ... }
let timers = { current: null, tick: null, flash: null };

// --- Utilidades de la página ----------------------------------------------------------

function el(tag, options = {}, ...children) {
  const node = document.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined) node.textContent = options.text;
  for (const [key, value] of Object.entries(options.attrs ?? {})) node.setAttribute(key, value);
  for (const child of children) if (child) node.append(child);
  return node;
}

const SVG = "http://www.w3.org/2000/svg";
const KPI_ICONS = {
  people: ["M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z", "M2.5 20c1-3.5 3.5-5.5 6.5-5.5s5.5 2 6.5 5.5",
    "M16 4.3a3.5 3.5 0 0 1 0 6.4", "M18 14.8c1.7.8 2.9 2.5 3.5 5.2"],
  clock: ["M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17z", "M12 7.5V12l3 2"],
  next: ["M4 12h13", "M12 6l6 6-6 6", "M20 5v14"],
  shield: ["M12 3l7.5 3v5.5c0 4.5-3.2 8-7.5 9.5-4.3-1.5-7.5-5-7.5-9.5V6z", "M8.8 12.2l2.2 2.2 4.2-4.4"],
  warn: ["M12 3.8L2.9 19.6h18.2z", "M12 9.6v4.4", "M12 16.9v.2"],
};

/** Una cifra del resumen: ícono en color, valor y etiqueta. */
function kpi(id, tone, iconName, value, label) {
  const icon = document.createElementNS(SVG, "svg");
  icon.setAttribute("viewBox", "0 0 24 24");
  icon.setAttribute("class", "icon");
  icon.setAttribute("aria-hidden", "true");
  for (const d of KPI_ICONS[iconName]) {
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", d);
    icon.append(path);
  }
  const node = $(id);
  node.className = `kpi ${tone}`;
  node.replaceChildren(el("span", { className: "kpi-icon" }, icon),
    el("span", {}, el("span", { className: "kpi-value num", text: value }),
      el("span", { className: "kpi-label", text: label })));
}

function flash(text, kind = "info") {
  const box = $("roster-message");
  box.textContent = text;
  box.className = `message ${kind}`;
  box.hidden = false;
  clearTimeout(timers.flash);
  if (kind === "info") timers.flash = setTimeout(() => { box.hidden = true; }, 6000);
}

function failed(error) {
  flash(error.message || "No se pudo completar la acción.", "error");
}

/** Botón de acción que pide una segunda pulsación para confirmar. */
function confirmButton(label, confirmLabel, action) {
  const button = el("button", { className: "button small sky", text: label, attrs: { type: "button" } });
  let armed = false;
  let timer = null;
  button.addEventListener("click", async () => {
    if (!armed) {
      armed = true;
      button.textContent = confirmLabel;
      button.classList.add("danger");
      timer = setTimeout(() => {
        armed = false;
        button.textContent = label;
        button.classList.remove("danger");
      }, 4000);
      return;
    }
    clearTimeout(timer);
    button.disabled = true;
    try {
      await action();
    } catch (error) {
      failed(error);
      button.disabled = false;
    }
  });
  return button;
}

function canEdit() {
  return ctx.me.gestiona_planilla.includes(ctx.unit);
}

function unitPath(suffix) {
  return `/api/unidades/${encodeURIComponent(ctx.unit)}/${suffix}`;
}

function serverNow() {
  return Date.now() + (ctx.serverOffsetMs ?? 0);
}

function shiftRange(instance) {
  return `${instance.turno.inicio}–${instance.turno.termino}`;
}

// --- Turno actual ---------------------------------------------------------------------

function initials(name) {
  const words = name.trim().split(/\s+/).filter(Boolean);
  return ((words[0]?.[0] ?? "") + (words.length > 1 ? words[words.length - 1][0] : "")).toUpperCase();
}

function personItem(person, { muted = false } = {}) {
  const item = el("li", { className: muted ? "person muted" : "person" },
    el("span", { className: "avatar", text: initials(person.nombre), attrs: { "aria-hidden": "true" } }),
    el("span", { className: "person-name", text: person.nombre }));
  if (person.rol === "jefatura") item.append(el("span", { className: "tag lead", text: "Jefatura de turno" }));
  if (person.reemplazo) item.append(el("span", { className: "tag", text: "Reemplazo" }));
  return item;
}

function shiftBlock(instance, { title, muted = false } = {}) {
  const block = el("div", { className: muted ? "shift handover" : "shift" });
  block.append(el("p", { className: "shift-title" },
    el("span", { className: "shift-name", text: title ?? instance.turno.nombre }),
    el("span", { className: "shift-hours num", text: shiftRange(instance) }),
    el("span", { className: "shift-team", text: fmt.teamNames(instance) })));
  const people = el("ul", { className: "people" });
  if (!instance.personas.length) people.append(el("li", { className: "muted", text: "Nadie asignado" }));
  for (const person of instance.personas) people.append(personItem(person, { muted }));
  block.append(people);
  if (instance.ausentes.length) {
    block.append(el("p", {
      className: "absent",
      text: "Ausentes: " + instance.ausentes.map((a) => `${a.persona.nombre} (${a.ausencia.tipo_nombre})`).join(", "),
    }));
  }
  if (!muted && instance.sin_jefatura) block.append(el("p", { className: "warn-line", text: "Este turno no tiene jefatura." }));
  return block;
}

function renderCurrent(data) {
  ctx.current = data;
  ctx.serverOffsetMs = Date.parse(data.ahora) - Date.now();
  const body = $("now-body");
  body.replaceChildren();
  $("now-title").textContent = data.otro_momento ? "De turno en ese momento" : "De turno ahora";
  $("now-when").textContent = data.otro_momento
    ? ctx.formats.dateTime.format(new Date(data.en))
    : `Actualizado a las ${ctx.formats.time.format(new Date(data.ahora))}`;
  $("now-when").classList.add("num");
  $("moment-reset").hidden = !data.otro_momento;

  if (data.planilla_vacia) {
    body.append(el("p", { className: "muted", text: "Esta unidad aún no tiene planilla. Se carga con «vigia-central planilla cargar»." }));
  } else if (!data.turnos.length && !data.entrega.length) {
    body.append(el("p", { className: "warn-line", text: "Nadie de turno en este momento según la planilla." }));
  }
  for (const instance of data.turnos) body.append(shiftBlock(instance));
  for (const instance of data.entrega) {
    const until = ctx.formats.time.format(new Date(data.entrega_hasta));
    body.append(shiftBlock(instance, { title: `${instance.turno.nombre}, en entrega hasta las ${until}`, muted: true }));
  }
  if (!data.otro_momento && data.turnos.length) {
    body.prepend(el("p", { className: "on-duty-count", text: `${data.personas} ${data.personas === 1 ? "persona recibe" : "personas reciben"} las alertas` }));
  }
  const people = data.personas ?? data.turnos.reduce((total, instance) => total + instance.personas.length, 0);
  kpi("kpi-people", "blue", "people", String(people), data.otro_momento ? "Estaban de turno" : "Reciben las alertas");
  const shift = data.turnos[0];
  kpi("kpi-shift", "sky", "clock", shift ? shift.turno.nombre : "Sin turno",
    shift ? `Turno ${shiftRange(shift)}` : "Según la planilla");
  tick();
}

function tick() {
  const data = ctx?.current;
  if (!data) return;
  if (data.otro_momento || !data.proximo_cambio) {
    $("now-next").textContent = "";
    kpi("kpi-next", "green", "next", "—", "Próximo cambio");
    return;
  }
  const next = Date.parse(data.proximo_cambio);
  const left = fmt.durationText(Math.max(0, next - serverNow()));
  $("now-next").textContent = `Próximo cambio a las ${ctx.formats.time.format(new Date(next))}, en ${left}`;
  kpi("kpi-next", "green", "next", ctx.formats.time.format(new Date(next)), `Próximo cambio, en ${left}`);
}

async function loadCurrent() {
  clearTimeout(timers.current);
  const query = ctx.moment ? `?en=${encodeURIComponent(ctx.moment)}` : "";
  try {
    const data = await ctx.api(unitPath(`turno${query}`));
    renderCurrent(data);
    if (!ctx.moment) timers.current = setTimeout(refreshAll, fmt.nextRefreshMs(data));
  } catch (error) {
    if (error.status === 401) return;
    failed(error);
    timers.current = setTimeout(loadCurrent, 15_000);
  }
}

async function loadCoverage() {
  const list = $("coverage-list");
  try {
    const data = await ctx.api(unitPath(`cobertura?dias=${COVERAGE_DAYS}`));
    list.replaceChildren();
    const count = data.avisos.length;
    kpi("kpi-warnings", count ? "amber" : "green", count ? "warn" : "shield", String(count),
      count === 1 ? "Aviso en 14 días" : "Avisos en 14 días");
    if (!data.avisos.length) list.append(el("li", { className: "ok", text: "Todos los turnos tienen jefatura y personal suficiente." }));
    for (const warning of data.avisos) list.append(el("li", { className: "warn", text: warning.mensaje }));
  } catch (error) {
    if (error.status !== 401) failed(error);
  }
}

// --- Calendario -----------------------------------------------------------------------

async function loadCalendar() {
  try {
    const data = await ctx.api(unitPath(`calendario?desde=${ctx.calendarStart}&dias=${CALENDAR_DAYS}`));
    ctx.calendar = data;
    renderCalendar(data);
    if (ctx.selectedKey) {
      const instance = data.turnos.find((t) => t.clave === ctx.selectedKey);
      if (instance) renderDetail(instance);
      else closeDetail();
    }
  } catch (error) {
    if (error.status !== 401) failed(error);
  }
}

function renderCalendar(data) {
  $("cal-range").textContent =
    `${ctx.formats.dayShort.format(fmt.dayDate(data.desde))} al ${ctx.formats.dayShort.format(fmt.dayDate(data.hasta))}`;
  const head = el("tr", {}, el("th", { text: "Día", attrs: { scope: "col" } }));
  for (const tipo of data.tipos) {
    head.append(el("th", { attrs: { scope: "col" } }, el("span", { text: tipo.nombre }),
      el("span", { className: "muted num", text: ` ${tipo.inicio}–${tipo.termino}` })));
  }
  $("cal-head").replaceChildren(head);

  const now = Date.parse(data.ahora);
  const body = $("cal-body");
  body.replaceChildren();
  for (const row of fmt.calendarRows(data)) {
    const tr = el("tr", { className: row.day === data.hoy ? "today" : "" });
    const label = el("th", { attrs: { scope: "row" } }, el("span", { text: ctx.formats.dayShort.format(fmt.dayDate(row.day)) }));
    if (row.day === data.hoy) label.append(el("span", { className: "tag lead today-tag", text: "Hoy" }));
    tr.append(label);
    for (const instance of row.cells) {
      const td = el("td");
      if (instance) {
        const past = Date.parse(instance.termino) <= now;
        const current = Date.parse(instance.inicio) <= now && !past;
        const button = el("button", {
          className: `cell${past ? " past" : ""}${current ? " current" : ""}${instance.clave === ctx.selectedKey ? " selected" : ""}`,
          attrs: { type: "button", "data-clave": instance.clave },
        },
        el("span", { className: "cell-team", text: fmt.teamNames(instance) }),
        el("span", { className: "cell-count", text: `${instance.personas.length} ${instance.personas.length === 1 ? "persona" : "personas"}` }));
        if (current) button.append(el("span", { className: "tag now", text: "Ahora" }));
        for (const warning of fmt.warningsOf(instance, { past })) button.append(el("span", { className: "tag warn", text: warning }));
        button.addEventListener("click", () => {
          ctx.selectedKey = instance.clave;
          for (const other of body.querySelectorAll(".cell.selected")) other.classList.remove("selected");
          button.classList.add("selected");
          renderDetail(instance);
        });
        td.append(button);
      } else {
        td.append(el("span", { className: "muted", text: "—" }));
      }
      tr.append(td);
    }
    body.append(tr);
  }
}

function closeDetail() {
  ctx.selectedKey = null;
  $("cal-detail").hidden = true;
}

function renderDetail(instance) {
  const detail = $("cal-detail");
  const ended = Date.parse(instance.termino) <= serverNow();
  const editable = canEdit() && !ended;
  detail.replaceChildren(el("header", { className: "box-head" },
    el("h2", { text: `${instance.turno.nombre}, ${ctx.formats.dayLong.format(fmt.dayDate(instance.dia))}` }),
    el("p", { className: "muted", text: `${shiftRange(instance)}, ${fmt.teamNames(instance)}${ended ? ". Ya terminó." : ""}` })));

  const people = el("ul", { className: "rows" });
  for (const person of instance.personas) {
    const row = personItem(person);
    if (editable) {
      const actions = el("span", { className: "row-actions" });
      if (person.reemplazo) {
        actions.append(confirmButton("Quitar reemplazo", "¿Quitar? Confirma", async () => {
          await ctx.api(unitPath(`reemplazos/${person.reemplazo}`), { method: "DELETE" });
          flash(`Se quitó el reemplazo de ${person.nombre}.`);
          await refreshAll();
        }));
      } else {
        actions.append(confirmButton("Ausente este día", "¿Marcar? Confirma", async () => {
          await ctx.api(unitPath("ausencias"), {
            method: "POST",
            body: { persona: person.id, tipo: "permiso", desde: instance.dia, hasta: instance.dia },
          });
          flash(`${person.nombre} quedó ausente el ${ctx.formats.dayShort.format(fmt.dayDate(instance.dia))} (permiso). Puedes cambiar el tipo en Ausencias.`);
          await refreshAll();
        }));
      }
      row.append(actions);
    }
    people.append(row);
  }
  if (!instance.personas.length) people.append(el("li", { className: "empty", text: "Nadie asignado" }));
  detail.append(el("h3", { text: "En el turno" }), people);

  if (instance.ausentes.length) {
    const absent = el("ul", { className: "rows" });
    for (const { persona, ausencia } of instance.ausentes) {
      const range = ausencia.desde === ausencia.hasta
        ? ctx.formats.dayShort.format(fmt.dayDate(ausencia.desde))
        : `${ctx.formats.dayShort.format(fmt.dayDate(ausencia.desde))} al ${ctx.formats.dayShort.format(fmt.dayDate(ausencia.hasta))}`;
      const row = el("li", { className: "person muted" },
        el("span", { className: "avatar", text: initials(persona.nombre), attrs: { "aria-hidden": "true" } }),
        el("span", { className: "person-name", text: persona.nombre }),
        el("span", { className: "tag", text: ausencia.tipo_nombre }),
        el("span", { className: "muted small", text: range }));
      if (canEdit()) {
        row.append(el("span", { className: "row-actions" }, confirmButton("Quitar ausencia", "¿Quitar? Confirma", async () => {
          await ctx.api(unitPath(`ausencias/${ausencia.id}`), { method: "DELETE" });
          flash(`Se quitó la ausencia de ${persona.nombre}.`);
          await refreshAll();
        })));
      }
      absent.append(row);
    }
    detail.append(el("h3", { text: "Ausentes" }), absent);
  }

  if (editable) {
    const add = el("button", { className: "button green", text: "Agregar reemplazo", attrs: { type: "button" } });
    add.addEventListener("click", () => openExtraDialog(instance));
    detail.append(el("div", { className: "detail-actions" }, add));
  }
  detail.hidden = false;
}

async function openExtraDialog(instance) {
  let staff;
  try {
    staff = await ctx.api(unitPath("personal"));
  } catch (error) {
    if (error.status !== 401) failed(error);
    return;
  }
  const candidates = fmt.replacementCandidates(staff, instance);
  const select = $("extra-person");
  select.replaceChildren(...candidates.map((p) =>
    el("option", { text: p.equipo_nombre ? `${p.nombre} (${p.equipo_nombre})` : `${p.nombre} (sin equipo)`, attrs: { value: p.id } })));
  $("extra-shift").textContent =
    `${instance.turno.nombre} del ${ctx.formats.dayLong.format(fmt.dayDate(instance.dia))} (${shiftRange(instance)})`;
  $("extra-role").value = "personal";
  $("extra-submit").disabled = !candidates.length;
  ctx.extraFor = instance;
  $("extra-dialog").showModal();
}

async function submitExtra(event) {
  event.preventDefault();
  if (event.submitter?.value === "cancel") {
    $("extra-dialog").close();
    return;
  }
  const instance = ctx.extraFor;
  $("extra-submit").disabled = true;
  try {
    await ctx.api(unitPath("reemplazos"), {
      method: "POST",
      body: { persona: $("extra-person").value, dia: instance.dia, turno: instance.turno.codigo, rol: $("extra-role").value },
    });
    $("extra-dialog").close();
    flash(`Reemplazo agregado al ${instance.turno.nombre.toLowerCase()} del ${ctx.formats.dayShort.format(fmt.dayDate(instance.dia))}.`);
    await refreshAll();
  } catch (error) {
    $("extra-dialog").close();
    failed(error);
  } finally {
    $("extra-submit").disabled = false;
  }
}

// --- Ausencias ------------------------------------------------------------------------

async function loadAbsences() {
  const list = $("absence-list");
  try {
    const absences = await ctx.api(unitPath("ausencias"));
    list.replaceChildren();
    if (!absences.length) list.append(el("li", { className: "empty", text: "No hay ausencias registradas desde hoy." }));
    for (const a of absences) {
      const range = a.desde === a.hasta
        ? ctx.formats.dayShort.format(fmt.dayDate(a.desde))
        : `${ctx.formats.dayShort.format(fmt.dayDate(a.desde))} al ${ctx.formats.dayShort.format(fmt.dayDate(a.hasta))}`;
      const row = el("li", { className: "person" },
        el("span", { className: "avatar", text: initials(a.persona.nombre), attrs: { "aria-hidden": "true" } }),
        el("span", { className: "person-name", text: a.persona.nombre }),
        el("span", { className: "tag", text: a.tipo_nombre }),
        el("span", { className: "muted small", text: range }));
      if (canEdit()) {
        row.append(el("span", { className: "row-actions" }, confirmButton("Quitar", "¿Quitar? Confirma", async () => {
          await ctx.api(unitPath(`ausencias/${a.id}`), { method: "DELETE" });
          flash(`Se quitó la ausencia de ${a.persona.nombre}.`);
          await refreshAll();
        })));
      }
      list.append(row);
    }
  } catch (error) {
    if (error.status !== 401) failed(error);
  }
}

async function prepareAbsenceForm() {
  $("absence-form-card").hidden = !canEdit();
  if (!canEdit()) return;
  let staff;
  try {
    staff = await ctx.api(unitPath("personal"));
  } catch (error) {
    if (error.status !== 401) failed(error);
    return;
  }
  $("absence-person").replaceChildren(...staff.map((p) =>
    el("option", { text: p.equipo_nombre ? `${p.nombre} (${p.equipo_nombre})` : p.nombre, attrs: { value: p.id } })));
  $("absence-kind").replaceChildren(...fmt.ABSENCE_KINDS.map(([value, label]) => el("option", { text: label, attrs: { value } })));
  const today = ctx.calendar?.hoy ?? ctx.calendarStart;
  $("absence-from").value = today;
  $("absence-to").value = today;
}

async function submitAbsence(event) {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  try {
    const created = await ctx.api(unitPath("ausencias"), {
      method: "POST",
      body: {
        persona: $("absence-person").value,
        tipo: $("absence-kind").value,
        desde: $("absence-from").value,
        hasta: $("absence-to").value,
      },
    });
    flash(`Ausencia registrada: ${created.persona.nombre}, ${created.tipo_nombre.toLowerCase()}.`);
    await refreshAll();
  } catch (error) {
    failed(error);
  } finally {
    button.disabled = false;
  }
}

// --- Cambios --------------------------------------------------------------------------

function changeSummary(entry) {
  const d = entry.detalle ?? {};
  const dayText = (iso) => ctx.formats.dayShort.format(fmt.dayDate(iso));
  if (entry.accion === "planilla.cargada") return `${d.personas ?? "?"} personas, ${(d.equipos ?? []).length} equipos`;
  if (d.desde) return `${d.persona}, ${d.tipo}, ${d.desde === d.hasta ? dayText(d.desde) : `${dayText(d.desde)} al ${dayText(d.hasta)}`}`;
  if (d.dia) return `${d.persona}, turno ${d.turno} del ${dayText(d.dia)}`;
  return "";
}

async function loadChanges() {
  if (!ctx.me.ve_cambios.includes(ctx.unit)) return;
  const list = $("changes-list");
  try {
    const entries = await ctx.api(unitPath("cambios"));
    list.replaceChildren(...entries.map((entry) => el("li", { className: "change" },
      el("time", { className: "num", text: ctx.formats.dateTime.format(new Date(entry.en)), attrs: { datetime: entry.en } }),
      el("span", { className: "what", text: entry.accion_nombre }),
      el("span", { className: "who", text: entry.quien }),
      el("span", { className: "summary", text: changeSummary(entry) }))));
    if (!entries.length) list.append(el("li", { className: "change empty", text: "Sin cambios todavía." }));
  } catch (error) {
    if (error.status !== 401) failed(error);
  }
}

// --- Pestañas y arranque ---------------------------------------------------------------

function selectTab(name) {
  for (const button of document.querySelectorAll(".tabs [data-tab]")) {
    const active = button.dataset.tab === name;
    button.setAttribute("aria-selected", String(active));
    button.classList.toggle("active", active);
    $(`tab-${button.dataset.tab}`).hidden = !active;
  }
}

async function refreshAll() {
  await Promise.all([loadCurrent(), loadCoverage(), loadCalendar(), loadAbsences(), loadChanges()]);
}

async function selectUnit(unit) {
  ctx.unit = unit;
  ctx.selectedKey = null;
  ctx.moment = null;
  closeDetail();
  $("tab-btn-cambios").hidden = !ctx.me.ve_cambios.includes(unit);
  await refreshAll();
  await prepareAbsenceForm();
}

export async function startRoster({ api, cfg, me }) {
  stopRoster();
  const units = me.ve_planilla;
  ctx = { api, cfg, me, formats: fmt.makeFormats(cfg.zona_horaria), calendarStart: null };
  const rosterTabs = ["turno", "calendario", "ausencias", "cambios"];
  for (const name of rosterTabs) $(`tab-btn-${name}`).hidden = !units.length;
  if (!units.length) {
    $("unit-picker").hidden = true;
    selectTab("cuenta");
    return;
  }
  const select = $("unit-select");
  select.replaceChildren(...units.map((id) => {
    const unit = me.unidades_visibles.find((u) => u.id === id);
    return el("option", { text: unit?.nombre ?? id, attrs: { value: id } });
  }));
  $("unit-picker").hidden = units.length < 2;
  $("unit-name").textContent = me.unidades_visibles.find((u) => u.id === units[0])?.nombre ?? units[0];
  ctx.calendarStart = new Date(Date.now()).toLocaleDateString("en-CA", { timeZone: cfg.zona_horaria });
  selectTab("turno");
  timers.tick = setInterval(tick, 1000);
  await selectUnit(units[0]);
}

export function stopRoster() {
  clearTimeout(timers.current);
  clearInterval(timers.tick);
  clearTimeout(timers.flash);
  ctx = null;
}

export function bindRosterControls() {
  for (const button of document.querySelectorAll(".tabs [data-tab]")) {
    button.addEventListener("click", () => selectTab(button.dataset.tab));
  }
  $("unit-select").addEventListener("change", (event) => {
    $("unit-name").textContent = event.target.selectedOptions[0].textContent;
    selectUnit(event.target.value);
  });
  $("moment-form").addEventListener("submit", (event) => {
    event.preventDefault();
    ctx.moment = $("moment-input").value;
    loadCurrent();
  });
  $("moment-reset").addEventListener("click", () => {
    ctx.moment = null;
    loadCurrent();
  });
  const move = (days) => {
    ctx.calendarStart = fmt.addDays(ctx.calendarStart, days);
    closeDetail();
    loadCalendar();
  };
  $("cal-prev").addEventListener("click", () => move(-CALENDAR_DAYS));
  $("cal-next").addEventListener("click", () => move(CALENDAR_DAYS));
  $("cal-today").addEventListener("click", () => {
    ctx.calendarStart = ctx.calendar?.hoy ?? ctx.calendarStart;
    closeDetail();
    loadCalendar();
  });
  $("extra-form").addEventListener("submit", submitExtra);
  $("absence-form").addEventListener("submit", submitAbsence);
  $("moment-input").addEventListener("focus", () => {
    if (!$("moment-input").value && ctx?.current) {
      $("moment-input").value = fmt.localInputValue(ctx.current.en, ctx.cfg.zona_horaria);
    }
  });
}
