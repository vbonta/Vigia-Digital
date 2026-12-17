// Inicio de sesión con Keycloak: flujo de código de autorización con PKCE (RFC 7636),
// el recomendado para aplicaciones en el navegador (OAuth 2.0 for Browser-Based Apps).
//
// Este módulo no toca la página: solo arma direcciones, verifica respuestas y calcula
// tiempos. Así se puede probar en Node sin navegador.
//
// Reglas que se cumplen aquí:
// - El verificador PKCE, el "state" y el "nonce" son aleatorios (32 bytes) y de un solo uso.
// - Si Keycloak devuelve el emisor (RFC 9207), debe ser el esperado: evita la confusión
//   entre servidores de identidad.
// - Los tokens viven solo en memoria. Lo único que se guarda en sessionStorage, durante
//   el viaje de ida y vuelta a Keycloak, es el verificador PKCE, que no sirve sin el código.

export const PENDING_KEY = "vigia.gestion.pendiente";
export const PENDING_MAX_AGE_MS = 10 * 60 * 1000;

export function base64url(bytes) {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function randomToken(byteLength = 32, cryptoImpl = globalThis.crypto) {
  return base64url(cryptoImpl.getRandomValues(new Uint8Array(byteLength)));
}

export async function pkceChallenge(verifier, subtle = globalThis.crypto.subtle) {
  const digest = await subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64url(new Uint8Array(digest));
}

export function authorizationUrl(cfg, { state, nonce, challenge }) {
  const url = new URL(cfg.authorization_endpoint);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: cfg.client_id,
    redirect_uri: cfg.redirect_uri,
    scope: "openid",
    state,
    nonce,
    code_challenge: challenge,
    code_challenge_method: "S256",
  }).toString();
  return url.toString();
}

/** Lee la respuesta de Keycloak en la URL de retorno. null si no es una respuesta. */
export function readCallback(href) {
  const params = new URL(href).searchParams;
  if (!params.has("state") || !(params.has("code") || params.has("error"))) return null;
  return {
    code: params.get("code"),
    state: params.get("state"),
    error: params.get("error"),
    errorDescription: params.get("error_description"),
    issuer: params.get("iss"),
  };
}

export class LoginError extends Error {
  constructor(message, code = "login") {
    super(message);
    this.code = code;
  }
}

/** Revisa la respuesta contra lo que se guardó al salir. Devuelve el código. */
export function checkCallback(callback, pending, cfg, now = Date.now()) {
  if (!pending) throw new LoginError("No hay un inicio de sesión en curso en esta pestaña.");
  if (now - pending.created > PENDING_MAX_AGE_MS) {
    throw new LoginError("El inicio de sesión tardó demasiado. Inténtalo de nuevo.");
  }
  if (callback.state !== pending.state) {
    throw new LoginError("La respuesta no corresponde a este inicio de sesión.");
  }
  if (callback.issuer && callback.issuer !== cfg.issuer) {
    throw new LoginError("La respuesta viene de otro servidor de identidad.");
  }
  if (callback.error) {
    const cancelled = callback.error === "access_denied";
    throw new LoginError(
      cancelled ? "Se canceló el inicio de sesión." : "Keycloak no pudo iniciar la sesión.",
      callback.error,
    );
  }
  if (!callback.code) throw new LoginError("La respuesta no trae el código de autorización.");
  return callback.code;
}

export function tokenRequest(cfg, params) {
  return new URLSearchParams({ client_id: cfg.client_id, ...params });
}

export function codeExchange(cfg, code, verifier) {
  return tokenRequest(cfg, {
    grant_type: "authorization_code",
    code,
    redirect_uri: cfg.redirect_uri,
    code_verifier: verifier,
  });
}

export function refreshExchange(cfg, refreshToken) {
  return tokenRequest(cfg, { grant_type: "refresh_token", refresh_token: refreshToken });
}

/** Contenido de un JWT SIN verificar la firma: solo para mostrar o comparar el nonce.
    La API es la que verifica; el navegador nunca confía en esto para dar acceso. */
export function decodeJwt(token) {
  try {
    const payload = token.split(".")[1];
    const padded = payload.replace(/-/g, "+").replace(/_/g, "/").padEnd(
      Math.ceil(payload.length / 4) * 4, "=");
    const bytes = Uint8Array.from(atob(padded), (c) => c.charCodeAt(0));
    return JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    return null;
  }
}

export function checkIdToken(idToken, pending, cfg) {
  const claims = idToken ? decodeJwt(idToken) : null;
  if (!claims) throw new LoginError("Keycloak no entregó la identidad.");
  if (claims.nonce !== pending.nonce) throw new LoginError("La identidad no corresponde a este inicio de sesión.");
  if (claims.iss !== cfg.issuer) throw new LoginError("La identidad viene de otro servidor.");
  return claims;
}

/** Cuándo renovar el token: un minuto antes de que venza (o a la mitad, si dura poco). */
export function refreshDelayMs(expiresInS, { marginS = 60, minS = 5 } = {}) {
  const seconds = Math.max(minS, expiresInS - marginS, expiresInS / 2);
  return Math.round(seconds * 1000);
}

export function logoutUrl(cfg, idToken, reason) {
  const back = new URL(cfg.redirect_uri);
  if (reason) back.searchParams.set("salida", reason);
  const url = new URL(cfg.end_session_endpoint);
  const params = { client_id: cfg.client_id, post_logout_redirect_uri: back.toString() };
  if (idToken) params.id_token_hint = idToken;
  url.search = new URLSearchParams(params).toString();
  return url.toString();
}

export function savePending(storage, pending) {
  storage.setItem(PENDING_KEY, JSON.stringify(pending));
}

/** Lee y borra el inicio de sesión pendiente: cada uno se usa una sola vez. */
export function takePending(storage) {
  const raw = storage.getItem(PENDING_KEY);
  storage.removeItem(PENDING_KEY);
  try {
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

/** Estado de inactividad: "activo", "aviso" o "cerrar". El aviso aparece el último
    minuto (o el último cuarto del plazo, si el plazo es más corto que 4 minutos). */
export function idleState(lastActivity, now, idleMinutes) {
  const warnS = Math.min(60, idleMinutes * 15);
  const idleMs = now - lastActivity;
  const limitMs = idleMinutes * 60 * 1000;
  if (idleMs >= limitMs) return { state: "cerrar", remainingS: 0 };
  const remainingS = Math.ceil((limitMs - idleMs) / 1000);
  return { state: remainingS <= warnS ? "aviso" : "activo", remainingS };
}

export const EXIT_MESSAGES = {
  manual: "Cerraste la sesión.",
  inactividad: "La sesión se cerró por inactividad. Vuelve a ingresar para seguir.",
  vencida: "Tu sesión terminó. Vuelve a ingresar para seguir.",
  red: "Se perdió la conexión con Keycloak y la sesión venció. Vuelve a ingresar cuando haya conexión.",
};
