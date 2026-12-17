import assert from "node:assert/strict";
import { test } from "node:test";

import * as oidc from "../../src/vigia_central/static/oidc.js";

const cfg = {
  issuer: "http://localhost:8080/realms/vigia",
  client_id: "vigia-panel",
  authorization_endpoint: "http://localhost:8080/realms/vigia/protocol/openid-connect/auth",
  token_endpoint: "http://localhost:8080/realms/vigia/protocol/openid-connect/token",
  end_session_endpoint: "http://localhost:8080/realms/vigia/protocol/openid-connect/logout",
  redirect_uri: "http://localhost:8100/",
};

class MemoryStorage {
  constructor() { this.data = new Map(); }
  getItem(key) { return this.data.has(key) ? this.data.get(key) : null; }
  setItem(key, value) { this.data.set(key, String(value)); }
  removeItem(key) { this.data.delete(key); }
}

function jwt(payload) {
  const part = (obj) => Buffer.from(JSON.stringify(obj)).toString("base64url");
  return `${part({ alg: "RS256" })}.${part(payload)}.firma`;
}

test("PKCE: el vector de ejemplo del RFC 7636", async () => {
  const verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
  assert.equal(await oidc.pkceChallenge(verifier), "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
});

test("los valores aleatorios son base64url de 43 caracteres y no se repiten", () => {
  const values = new Set(Array.from({ length: 200 }, () => oidc.randomToken(32)));
  assert.equal(values.size, 200);
  for (const value of values) assert.match(value, /^[A-Za-z0-9_-]{43}$/);
});

test("la dirección de inicio de sesión pide código con PKCE S256", () => {
  const url = new URL(oidc.authorizationUrl(cfg, { state: "s", nonce: "n", challenge: "c" }));
  assert.equal(url.origin + url.pathname, cfg.authorization_endpoint);
  const p = Object.fromEntries(url.searchParams);
  assert.deepEqual(p, {
    response_type: "code", client_id: "vigia-panel", redirect_uri: "http://localhost:8100/",
    scope: "openid", state: "s", nonce: "n", code_challenge: "c", code_challenge_method: "S256",
  });
});

test("reconoce la respuesta de Keycloak y nada más", () => {
  assert.equal(oidc.readCallback("http://localhost:8100/"), null);
  assert.equal(oidc.readCallback("http://localhost:8100/?code=abc"), null); // sin state
  assert.equal(oidc.readCallback("http://localhost:8100/?salida=manual"), null);
  assert.deepEqual(
    oidc.readCallback(`http://localhost:8100/?state=s&session_state=x&iss=${encodeURIComponent(cfg.issuer)}&code=abc`),
    { code: "abc", state: "s", error: null, errorDescription: null, issuer: cfg.issuer },
  );
  assert.equal(oidc.readCallback("http://localhost:8100/?state=s&error=access_denied").error, "access_denied");
});

test("valida la respuesta contra el inicio de sesión guardado", () => {
  const now = 1_000_000;
  const pending = { state: "s", nonce: "n", verifier: "v", created: now };
  const ok = { code: "abc", state: "s", issuer: cfg.issuer, error: null };
  assert.equal(oidc.checkCallback(ok, pending, cfg, now + 1000), "abc");
  assert.equal(oidc.checkCallback({ ...ok, issuer: null }, pending, cfg, now), "abc"); // iss es opcional

  const fails = (callback, p = pending, when = now) =>
    assert.throws(() => oidc.checkCallback(callback, p, cfg, when), oidc.LoginError);
  fails(ok, null);                                              // nada pendiente en esta pestaña
  fails({ ...ok, state: "otro" });                              // state distinto: posible CSRF
  fails({ ...ok, issuer: "https://otro/realms/vigia" });        // confusión de emisor (RFC 9207)
  fails({ ...ok, code: null });                                 // sin código
  fails(ok, pending, now + oidc.PENDING_MAX_AGE_MS + 1);        // demasiado tarde
  assert.throws(
    () => oidc.checkCallback({ ...ok, code: null, error: "access_denied" }, pending, cfg, now),
    { code: "access_denied", message: /cancel/ },
  );
});

test("el pendiente se usa una sola vez", () => {
  const storage = new MemoryStorage();
  oidc.savePending(storage, { state: "s" });
  assert.deepEqual(oidc.takePending(storage), { state: "s" });
  assert.equal(oidc.takePending(storage), null);
  storage.setItem(oidc.PENDING_KEY, "{roto");
  assert.equal(oidc.takePending(storage), null);
  assert.equal(storage.getItem(oidc.PENDING_KEY), null);
});

test("cuerpos de las solicitudes de token", () => {
  assert.deepEqual(Object.fromEntries(oidc.codeExchange(cfg, "abc", "ver")), {
    client_id: "vigia-panel", grant_type: "authorization_code", code: "abc",
    redirect_uri: "http://localhost:8100/", code_verifier: "ver",
  });
  assert.deepEqual(Object.fromEntries(oidc.refreshExchange(cfg, "r")), {
    client_id: "vigia-panel", grant_type: "refresh_token", refresh_token: "r",
  });
});

test("decodifica JWT con caracteres no ASCII y rechaza basura", () => {
  assert.deepEqual(oidc.decodeJwt(jwt({ name: "Víctor Sepúlveda", n: 1 })), { name: "Víctor Sepúlveda", n: 1 });
  assert.equal(oidc.decodeJwt("no-es-un-jwt"), null);
  assert.equal(oidc.decodeJwt("a.%%%.c"), null);
});

test("el ID token debe traer el nonce y el emisor esperados", () => {
  const pending = { nonce: "n" };
  assert.equal(oidc.checkIdToken(jwt({ nonce: "n", iss: cfg.issuer, sub: "1" }), pending, cfg).sub, "1");
  assert.throws(() => oidc.checkIdToken(jwt({ nonce: "x", iss: cfg.issuer }), pending, cfg), oidc.LoginError);
  assert.throws(() => oidc.checkIdToken(jwt({ nonce: "n", iss: "otro" }), pending, cfg), oidc.LoginError);
  assert.throws(() => oidc.checkIdToken(undefined, pending, cfg), oidc.LoginError);
});

test("renueva un minuto antes, o a la mitad si el token dura poco", () => {
  assert.equal(oidc.refreshDelayMs(300), 240_000);
  assert.equal(oidc.refreshDelayMs(60), 30_000);
  assert.equal(oidc.refreshDelayMs(20), 10_000);
  assert.equal(oidc.refreshDelayMs(4), 5_000); // nunca menos de 5 s
});

test("la salida vuelve al panel con el motivo", () => {
  const url = new URL(oidc.logoutUrl(cfg, "idtok", "inactividad"));
  assert.equal(url.origin + url.pathname, cfg.end_session_endpoint);
  assert.equal(url.searchParams.get("client_id"), "vigia-panel");
  assert.equal(url.searchParams.get("id_token_hint"), "idtok");
  assert.equal(url.searchParams.get("post_logout_redirect_uri"), "http://localhost:8100/?salida=inactividad");
  assert.equal(new URL(oidc.logoutUrl(cfg, null)).searchParams.has("id_token_hint"), false);
});

test("inactividad: activo, aviso en el último minuto y cierre", () => {
  const t0 = 0;
  const min = 60_000;
  assert.deepEqual(oidc.idleState(t0, t0 + 13 * min, 15), { state: "activo", remainingS: 120 });
  assert.deepEqual(oidc.idleState(t0, t0 + 14 * min, 15), { state: "aviso", remainingS: 60 });
  assert.deepEqual(oidc.idleState(t0, t0 + 15 * min - 500, 15), { state: "aviso", remainingS: 1 });
  assert.deepEqual(oidc.idleState(t0, t0 + 15 * min, 15), { state: "cerrar", remainingS: 0 });
  // Con un plazo de 1 minuto, el aviso es de 15 s y no aparece apenas se entra.
  assert.equal(oidc.idleState(t0, t0 + 1000, 1).state, "activo");
  assert.deepEqual(oidc.idleState(t0, t0 + 45_000, 1), { state: "aviso", remainingS: 15 });
});

test("todos los motivos de salida tienen mensaje", () => {
  for (const reason of ["manual", "inactividad", "vencida", "red"]) {
    assert.ok(oidc.EXIT_MESSAGES[reason]);
  }
});
