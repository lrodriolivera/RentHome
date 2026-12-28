// Copiar al portapapeles (enlace de invitación, borrador de mensaje). Sin dependencias.
document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const input = document.getElementById(button.dataset.copy);
  if (!input) return;
  try {
    await navigator.clipboard.writeText(input.value);
    button.textContent = "Copiado";
  } catch (error) {
    input.select(); // el navegador no permite copiar: se deja seleccionado
    button.textContent = "Selecciona y copia";
  }
});

// Mientras hay inmobiliarias en cola, se consulta el avance y se recarga al terminar.
(() => {
  const bar = document.getElementById("rastreo");
  if (!bar || Number(bar.dataset.pending) === 0) return;
  const counter = document.getElementById("rastreo-pendientes");
  const POLL_MS = 6000;
  const poll = async () => {
    try {
      const response = await fetch(`/api/rastreo?areas=${encodeURIComponent(bar.dataset.areas)}`, { cache: "no-store" });
      if (!response.ok) return;
      const { pending } = await response.json();
      if (pending === 0) { window.location.reload(); return; }
      if (counter) counter.textContent = pending;
    } catch (error) {
      // sin conexión: se reintenta en la siguiente vuelta
    }
    window.setTimeout(poll, POLL_MS);
  };
  window.setTimeout(poll, POLL_MS);
})();

// Autocompletar municipios (campos con data-municipios). En los de varios valores, solo se
// completa el último trozo tras la coma.
(() => {
  const DELAY_MS = 200;
  document.querySelectorAll("input[data-municipios]").forEach((input) => {
    const list = document.getElementById(input.getAttribute("list"));
    if (!list) return;
    const single = input.hasAttribute("data-single");
    let timer = null;
    let lastQuery = "";
    input.addEventListener("input", () => {
      window.clearTimeout(timer);
      const parts = input.value.split(",");
      const term = (single ? input.value : parts[parts.length - 1]).trim();
      if (term.length < 2 || term === lastQuery) return;
      timer = window.setTimeout(async () => {
        lastQuery = term;
        try {
          const response = await fetch(`/api/municipios?q=${encodeURIComponent(term)}`, { cache: "no-store" });
          if (!response.ok) return;
          const towns = await response.json();
          const prefix = single ? "" : parts.slice(0, -1).map((p) => p.trim()).filter(Boolean).join(", ");
          list.replaceChildren(...towns.map((town) => {
            const option = document.createElement("option");
            option.value = prefix ? `${prefix}, ${town.label}` : town.label;
            option.textContent = `${town.population.toLocaleString("es-ES")} hab.`;
            return option;
          }));
        } catch (error) {
          // sin conexión: el campo sigue funcionando como texto libre
        }
      }, DELAY_MS);
    });
  });
})();

// Provincia que depende de la comunidad: al elegir comunidad solo quedan sus provincias (y se
// suelta la provincia si era de otra); al elegir provincia se marca su comunidad. Se rehacen las
// opciones en vez de ocultarlas porque Safari no oculta <option hidden>.
(() => {
  document.querySelectorAll("select[data-province-select]").forEach((provinces) => {
    const regions = document.getElementById(provinces.dataset.provinceSelect);
    if (!regions) return;
    const all = Array.from(provinces.options).map((option) => option.cloneNode(true));
    const fill = () => {
      const region = regions.value;
      const current = provinces.value;
      const kept = all.filter((o) => !o.value || !region || o.dataset.region === region).map((o) => o.cloneNode(true));
      provinces.replaceChildren(...kept);
      provinces.value = kept.some((o) => o.value === current) ? current : "";
    };
    regions.addEventListener("change", fill);
    provinces.addEventListener("change", () => {
      const chosen = provinces.selectedOptions[0];
      if (chosen && chosen.dataset.region && regions.value !== chosen.dataset.region) {
        regions.value = chosen.dataset.region;
        fill();
      }
    });
    fill();
  });
})();

// Formularios de filtro que se aplican solos al cambiar un desplegable o una casilla (el texto
// sigue necesitando Intro o el botón, para no recargar con cada letra).
(() => {
  document.querySelectorAll("form[data-autosubmit]").forEach((form) => {
    form.addEventListener("change", (event) => {
      if (event.target.matches("select, input[type=checkbox], input[type=radio]")) {
        const page = form.querySelector("input[name=pagina]");
        if (page) page.remove();
        // Un valor que lleva a otra página (el municipio elegido) no debe viajar con otro filtro:
        // al volver atrás, el navegador lo deja marcado.
        form.querySelectorAll("[data-transient]").forEach((field) => { if (field !== event.target) field.value = ""; });
        form.requestSubmit();
      }
    });
  });
})();

// Al volver atrás desde la ficha de un municipio, el navegador lo deja elegido en el desplegable y
// no se podría volver a escoger el mismo: se vacía cada vez que se muestra la página.
window.addEventListener("pageshow", () => {
  document.querySelectorAll("select[data-transient]").forEach((field) => { field.value = ""; });
});

// «Cerca de mí»: pide la posición al GPS del móvil y abre /cerca con ella redondeada a dos
// decimales (≈1 km). Sin JavaScript, el enlace lleva a /cerca, donde se puede elegir un pueblo.
(() => {
  const DECIMALS = 2;
  const OPTIONS = { enableHighAccuracy: false, timeout: 15000, maximumAge: 5 * 60 * 1000 };
  const ERRORS = {
    1: "No has dado permiso para usar tu ubicación. Actívalo en los ajustes del navegador para esta web, o elige un pueblo.",
    2: "El móvil no ha podido saber dónde estás. Comprueba que la ubicación está activada, o elige un pueblo.",
    3: "La ubicación ha tardado demasiado. Inténtalo otra vez, mejor con cobertura o al aire libre.",
  };
  const status = () => document.querySelector("[data-locate-status]");
  const say = (text, isError) => {
    const box = status();
    if (box) { box.textContent = text; box.classList.toggle("error", Boolean(isError)); return; }
    if (isError) window.alert(text);
  };
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-locate]");
    if (!button) return;
    if (!("geolocation" in navigator) || !window.isSecureContext) return; // sigue el enlace a /cerca
    event.preventDefault();
    if (button.getAttribute("aria-busy") === "true") return;
    button.setAttribute("aria-busy", "true");
    say("Buscando tu ubicación…");
    navigator.geolocation.getCurrentPosition((position) => {
      const params = new URLSearchParams(button.dataset.params || "");
      params.set("lat", position.coords.latitude.toFixed(DECIMALS));
      params.set("lon", position.coords.longitude.toFixed(DECIMALS));
      params.delete("desde");
      say("Ubicación encontrada. Cargando lo que hay cerca…");
      window.location.assign(`/cerca?${params.toString()}`);
    }, (error) => {
      button.removeAttribute("aria-busy");
      if (!status() && window.location.pathname !== "/cerca") { window.location.assign("/cerca?gps=error"); return; }
      say(ERRORS[error.code] || "No se ha podido obtener la ubicación.", true);
    }, OPTIONS);
  });
})();

// App instalable: registra el service worker, ofrece «Instalar la app» cuando el navegador lo
// permite y, en el iPhone (que no tiene ese aviso), explica cómo añadirla a la pantalla de inicio.
(() => {
  if ("serviceWorker" in navigator && window.isSecureContext) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
    });
  }
  const standalone = window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true;
  const button = document.querySelector("[data-install]");
  let pending = null;
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    pending = event;
    if (button) button.hidden = false;
  });
  button?.addEventListener("click", async () => {
    if (!pending) return;
    pending.prompt();
    await pending.userChoice;
    pending = null;
    button.hidden = true;
  });
  window.addEventListener("appinstalled", () => { if (button) button.hidden = true; });
  const ios = /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const hint = document.querySelector("[data-install-ios]");
  if (hint && ios && !standalone) hint.hidden = false;
})();

// Menú «Más» del móvil: se cierra con Escape, al elegir un enlace y al volver atrás
// (el navegador puede restaurar la página con la casilla todavía marcada).
(() => {
  const toggle = document.getElementById("menu");
  if (!toggle) return;
  const close = () => { toggle.checked = false; };
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
  window.addEventListener("pageshow", close);
  document.querySelector(".rail .nav")?.addEventListener("click", (event) => { if (event.target.closest("a")) close(); });
})();

// «Volver»: lleva a la página desde la que se llegó (con sus filtros), no solo al inicio de la sección.
// Se guarda el recorrido de esta pestaña; guardar o enviar un formulario no cuenta como página nueva.
(() => {
  const KEY = "renthome-recorrido";
  const MAX_TRAIL = 30;
  const here = window.location.pathname + window.location.search;
  let trail = [];
  try { trail = JSON.parse(window.sessionStorage.getItem(KEY) || "[]"); } catch (error) { trail = []; }
  if (!Array.isArray(trail)) trail = [];
  const seen = trail.lastIndexOf(here);
  trail = seen >= 0 ? trail.slice(0, seen + 1) : [...trail, here].slice(-MAX_TRAIL);
  try { window.sessionStorage.setItem(KEY, JSON.stringify(trail)); } catch (error) { /* modo privado */ }
  const link = document.querySelector("[data-back]");
  if (!link) return;
  const path = window.location.pathname;
  const previous = trail.slice(0, -1).reverse().find((url) => url.split("?")[0] !== path);
  if (previous && previous.startsWith("/") && !previous.startsWith("//")) link.setAttribute("href", previous);
})();
