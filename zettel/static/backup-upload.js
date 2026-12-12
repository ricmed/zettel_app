(() => {
  const form = document.querySelector("form[data-restore-upload]");
  if (!form) return;

  const maxBytes = Number(form.dataset.maxBytes);
  const fileInput = form.querySelector('input[type="file"][name="arquivo"]');
  const submit = form.querySelector('button[type="submit"]');
  const panel = form.querySelector("[data-restore-panel]");
  const bar = form.querySelector("progress");
  const label = form.querySelector("[data-restore-label]");
  const chosen = form.querySelector("[data-restore-chosen]");
  const cancel = form.querySelector("[data-restore-cancel]");
  const tooBig = "O arquivo passa de 10 GB.";
  let request = null;

  function formatBytes(bytes) {
    const units = ["B", "KB", "MB", "GB"];
    let value = bytes;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
      value /= 1024;
      unit += 1;
    }
    const digits = unit === 0 ? 0 : 1;
    const text = value.toLocaleString("pt-BR", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
    return text + " " + units[unit];
  }

  function overLimit(file) {
    return !!file && Number.isFinite(maxBytes) && file.size > maxBytes;
  }

  function showChosen(file) {
    if (!file) {
      chosen.hidden = true;
      chosen.textContent = "";
      return;
    }
    chosen.hidden = false;
    chosen.textContent = overLimit(file)
      ? tooBig
      : file.name + " (" + formatBytes(file.size) + ")";
  }

  function release() {
    window.removeEventListener("beforeunload", keepOpen);
    request = null;
    cancel.disabled = false;
    submit.disabled = overLimit(fileInput.files && fileInput.files[0]);
  }

  function keepOpen(event) {
    event.preventDefault();
    event.returnValue = "";
  }

  function showMessage(text) {
    panel.hidden = false;
    label.textContent = text;
  }

  fileInput.addEventListener("change", () => {
    const file = fileInput.files && fileInput.files[0];
    showChosen(file);
    if (!request) submit.disabled = overLimit(file);
  });

  cancel.addEventListener("click", () => {
    if (request) request.abort();
  });

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (request) return;
    const file = fileInput.files && fileInput.files[0];
    if (!file) return;
    if (overLimit(file)) {
      showChosen(file);
      submit.disabled = true;
      return;
    }

    const next = new XMLHttpRequest();
    request = next;
    submit.disabled = true;
    cancel.disabled = false;
    panel.hidden = false;
    bar.max = 100;
    bar.value = 0;
    label.textContent = "Enviando… 0%";
    window.addEventListener("beforeunload", keepOpen);

    let started = 0;
    next.upload.onprogress = (progress) => {
      if (!progress.lengthComputable || progress.total <= 0) {
        bar.removeAttribute("value");
        label.textContent = "Enviando…";
        return;
      }
      const pct = Math.min(100, Math.round((progress.loaded / progress.total) * 100));
      bar.value = pct;
      if (!started) started = performance.now();
      const seconds = (performance.now() - started) / 1000;
      const rate = seconds > 0 ? formatBytes(progress.loaded / seconds) + "/s" : "";
      label.textContent = rate ? "Enviando… " + pct + "% · " + rate : "Enviando… " + pct + "%";
    };
    next.upload.onload = () => {
      if (request !== next) return;
      bar.value = 100;
      label.textContent = "Processando no servidor…";
      cancel.disabled = true;
    };
    next.onload = () => {
      if (request !== next) return;
      window.removeEventListener("beforeunload", keepOpen);
      const current = new URL(next.responseURL, window.location.href);
      const path = current.pathname;
      if (path.startsWith("/jobs/") || path === "/login" || path.startsWith("/login/")) {
        window.location.assign(next.responseURL);
        return;
      }
      const body = next.responseText || "";
      const trimmed = body.trimStart();
      if (trimmed.startsWith("<!") || trimmed.toLowerCase().startsWith("<html")) {
        document.open();
        document.write(body);
        document.close();
        return;
      }
      release();
      showMessage((body && body.trim()) || "Não foi possível enviar o arquivo.");
    };
    next.onerror = () => {
      if (request !== next) return;
      release();
      showMessage("Não foi possível enviar o arquivo.");
    };
    next.onabort = () => {
      if (request !== next) return;
      bar.value = 0;
      release();
      showMessage("Envio cancelado.");
    };

    next.open("POST", form.action);
    next.send(new FormData(form));
  });
})();
