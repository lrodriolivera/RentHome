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
