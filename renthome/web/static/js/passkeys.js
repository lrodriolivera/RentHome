// Entrar con la biometría del dispositivo (huella, rostro) mediante WebAuthn.
// La huella o el rostro los comprueba el propio dispositivo; aquí solo viaja una firma.
(() => {
  const supported = Boolean(window.PublicKeyCredential && navigator.credentials && window.isSecureContext);

  const toBytes = (text) => {
    const base64 = text.replace(/-/g, "+").replace(/_/g, "/");
    return Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
  };
  const toText = (buffer) => {
    let binary = "";
    new Uint8Array(buffer).forEach((byte) => { binary += String.fromCharCode(byte); });
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  };
  const withBinaryIds = (list) => (list || []).map((item) => ({ ...item, id: toBytes(item.id) }));

  const forCreate = (options) => ({
    ...options,
    challenge: toBytes(options.challenge),
    user: { ...options.user, id: toBytes(options.user.id) },
    excludeCredentials: withBinaryIds(options.excludeCredentials),
  });
  const forGet = (options) => ({
    ...options,
    challenge: toBytes(options.challenge),
    allowCredentials: withBinaryIds(options.allowCredentials),
  });

  const asJson = (credential) => {
    const { response } = credential;
    const base = { id: credential.id, rawId: toText(credential.rawId), type: credential.type };
    if (response.attestationObject) {
      return { ...base, response: {
        clientDataJSON: toText(response.clientDataJSON),
        attestationObject: toText(response.attestationObject),
      } };
    }
    return { ...base, response: {
      clientDataJSON: toText(response.clientDataJSON),
      authenticatorData: toText(response.authenticatorData),
      signature: toText(response.signature),
      userHandle: response.userHandle ? toText(response.userHandle) : null,
    } };
  };

  class Failure extends Error {
    constructor(message, status) { super(message); this.status = status; }
  }

  const post = async (url, token, body) => {
    let response;
    try {
      response = await fetch(url, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
        body: JSON.stringify(body || {}),
      });
    } catch (error) {
      throw new Failure("No hay conexión. Inténtalo de nuevo.");
    }
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      throw new Failure((data && data.error) || "La página ha caducado. Recárgala y vuelve a probar.", response.status);
    }
    return data;
  };

  // El usuario cancela, o el dispositivo no tiene nada guardado para esta web.
  const explain = (error, cancelled) => {
    if (error instanceof Failure) return error.message;
    if (error && error.name === "InvalidStateError") return "Este dispositivo ya estaba activado.";
    if (error && (error.name === "NotAllowedError" || error.name === "AbortError")) return cancelled;
    return "Tu dispositivo no ha podido completar la verificación.";
  };

  const tokenIn = (root) => {
    const input = root.querySelector("input[name=csrf_token]");
    return input ? input.value : "";
  };

  // Recordar que este dispositivo ya lo tiene activado, para ofrecerlo primero al entrar.
  const KNOWN = "renthome-biometria";
  const remember = () => { try { localStorage.setItem(KNOWN, "1"); } catch (error) { /* modo privado */ } };
  const forget = () => { try { localStorage.removeItem(KNOWN); } catch (error) { /* modo privado */ } };
  const isKnown = () => { try { return localStorage.getItem(KNOWN) === "1"; } catch (error) { return false; } };

  const run = async (button, status, task, cancelled) => {
    button.disabled = true;
    status.classList.remove("error");
    status.textContent = "Esperando a tu dispositivo…";
    try {
      const { redirect } = await task();
      remember();
      window.location.assign(redirect);
    } catch (error) {
      if (error instanceof Failure && error.status === 401) forget(); // el dispositivo ya no vale: se quitó en Cuenta
      status.classList.add("error");
      status.textContent = explain(error, cancelled);
      button.disabled = false;
    }
  };

  const login = document.querySelector("[data-passkey-login]");
  if (login && supported) {
    login.hidden = false;
    const button = login.querySelector("[data-passkey-enter]");
    if (isKnown()) {
      login.classList.add("is-known");
      button.classList.remove("btn-ghost");
    }
    const status = login.querySelector("[data-passkey-status]");
    button.addEventListener("click", () => run(button, status, async () => {
      const token = tokenIn(document);
      const options = await post("/login/biometria/opciones", token);
      const credential = await navigator.credentials.get({ publicKey: forGet(options) });
      return post("/login/biometria", token, asJson(credential));
    }, "No se ha completado. Si aún no lo has activado aquí, entra con tu contraseña y actívalo en Cuenta."));
  }

  const setup = document.querySelector("[data-passkey-setup]");
  if (setup && supported) {
    const form = setup.querySelector("[data-passkey-form]");
    const note = setup.querySelector("[data-passkey-unsupported]");
    const status = form.querySelector("[data-passkey-status]");
    const button = form.querySelector("button[type=submit]");
    const reveal = () => { form.hidden = false; note.hidden = true; };
    const check = window.PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable;
    if (check) check.call(window.PublicKeyCredential).then((ok) => { if (ok) reveal(); }).catch(() => {});
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      run(button, status, async () => {
        const token = tokenIn(form);
        const options = await post("/cuenta/biometria/opciones", token, { password: form.elements.password.value });
        const credential = await navigator.credentials.create({ publicKey: forCreate(options) });
        return post("/cuenta/biometria", token, asJson(credential));
      }, "No se ha completado. Vuelve a intentarlo cuando quieras.");
    });
  }
})();
