/* Wizard penyiapan awal: status server, validasi 3 langkah, buat admin. */

"use strict";

const S = { status: null, step: 1, done: false };
const USERNAME_RE = /^[a-z0-9][a-z0-9._-]{2,31}$/;
const PANELS = {
  1: "step1",
  2: "step2",
  3: "step3",
};

function el(id) {
  return document.getElementById(id);
}

function showError(id, message) {
  const node = el(id);
  if (!node) return;
  node.textContent = message || "";
  node.classList.toggle("hide", !message);
}

function setStep(step) {
  S.step = step;
  Object.entries(PANELS).forEach(([number, id]) => {
    el(id).classList.toggle("hide", Number(number) !== step);
  });
  document.querySelectorAll("#setupSteps .setup-step").forEach((node) => {
    const number = Number(node.dataset.step);
    node.classList.toggle("is-active", number === step);
    node.classList.toggle("is-done", number < step);
  });
  window.scrollTo({ top: 0, behavior: "smooth" });
  if (step === 2) el("workBase").focus();
  if (step === 1) el("setupName").focus();
}

function renderChecks(checks) {
  const list = el("setupChecks");
  if (!list) return;
  list.innerHTML = checks.map((check) => `
    <li class="setup-check is-${esc(check.status || "ok")}">
      <span class="dot"></span>
      <div>
        <b>${esc(check.label)}</b>
        <em>${esc(check.detail || "")}</em>
      </div>
    </li>`).join("");
}

function readValues() {
  return {
    username: el("setupUsername").value.trim().toLowerCase(),
    display_name: el("setupName").value.trim(),
    password: el("setupPassword").value,
    work_smb_base: el("workBase").value.trim(),
    doc_smb_base: el("docBase").value.trim(),
  };
}

// Meter kekuatan password + penanda kecocokan, supaya kesalahan ketahuan
// sebelum menekan Lanjut.
function updatePasswordFeedback() {
  const password = el("setupPassword").value;
  const box = el("setupPwStrength");
  if (box) {
    const result = passwordStrength(password);
    box.hidden = !password;
    box.setAttribute("data-level", String(result.score));
    const label = box.querySelector(".pw-strength-label");
    if (label) label.textContent = result.label;
  }
  const hint = el("setupConfirmHint");
  if (hint) {
    const confirm = el("setupConfirm").value;
    const match = !!confirm && confirm === password;
    hint.textContent = !confirm ? "" : (match ? "Password cocok." : "Belum sama dengan password.");
    hint.classList.toggle("text-emerald-600", match);
    hint.classList.toggle("text-rose-600", !!confirm && !match);
  }
}

function validateStep1() {
  const values = readValues();
  const min = (S.status && S.status.min_password_length) || 6;
  if (!USERNAME_RE.test(values.username)) {
    return "Username 3-32 karakter: huruf kecil, angka, titik, garis bawah, atau strip.";
  }
  if (!values.display_name) return "Nama administrator wajib diisi.";
  if (values.display_name.length > 80) return "Nama maksimal 80 karakter.";
  if (!values.password) return "Password wajib diisi.";
  if (values.password.length < min) return `Password minimal ${min} karakter.`;
  if (values.password !== el("setupConfirm").value) {
    return "Ulangi password belum sama.";
  }
  return "";
}

function validNetworkPath(value) {
  if (!value) return true;
  if (/^[A-Za-z]:/.test(value)) return true;
  return /^\\\\[^\\\s]+\\[^\\\s]+/.test(value);
}

function validateStep2() {
  if (!validNetworkPath(el("workBase").value.trim())) {
    return "Workspace harus UNC (\\\\NAS\\WORK-AREA) atau drive (W:).";
  }
  if (!validNetworkPath(el("docBase").value.trim())) {
    return "Root dokumen harus UNC (\\\\NAS\\DOC-CONTROL) atau drive (W:).";
  }
  return "";
}

function fillSummary() {
  const values = readValues();
  el("sumUsername").textContent = values.username || "—";
  el("sumName").textContent = values.display_name || "—";
  el("sumWork").textContent = values.work_smb_base || "belum diatur";
  el("sumDoc").textContent = values.doc_smb_base || "belum diatur";
}

function markAllStepsDone() {
  document.querySelectorAll("#setupSteps .setup-step").forEach((node) => {
    node.classList.remove("is-active");
    node.classList.add("is-done");
  });
}

function showDone(username) {
  S.done = true;
  Object.values(PANELS).forEach((id) => el(id).classList.add("hide"));
  markAllStepsDone();
  el("doneUsername").textContent = username;
  el("setupDone").classList.remove("hide");
  el("doneLink").focus();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

async function reloadStatus() {
  try {
    const status = await api("api/setup/status");
    S.status = status;
    if (status.initialized) {
      location.replace("login");
      return false;
    }
    const suggested = status.suggested_username || "admin";
    if (!el("setupUsername").value.trim()) el("setupUsername").value = suggested;
    document.querySelectorAll("[data-min-pass]").forEach((node) => {
      node.textContent = status.min_password_length || 6;
    });
    renderChecks(status.checks || []);
    el("setupLoading").classList.add("hide");
    showError("setupLoadError", "");
    el("setupLoadError").classList.add("hide");
    el("step1").classList.remove("hide");
    setStep(1);
    return true;
  } catch (err) {
    el("setupLoading").classList.add("hide");
    el("setupLoadError").classList.remove("hide");
    return false;
  }
}

async function finishSetup() {
  const button = el("finishSetup");
  showError("step3Error", "");
  button.disabled = true;
  button.textContent = "Menyelesaikan…";
  try {
    const data = await api("api/setup", { method: "POST", body: readValues() });
    localStorage.setItem("editgw.token", data.token);
    App.token = data.token;
    showDone(data.user.username);
  } catch (err) {
    if (err.status === 403 || err.status === 409) {
      location.replace("login");
      return;
    }
    showError("step3Error", err.message || "Penyiapan gagal. Coba lagi.");
  } finally {
    button.disabled = false;
    button.textContent = "Selesaikan penyiapan";
  }
}

(function init() {
  const secure = el("secureTag");
  if (secure) {
    const ok = window.isSecureContext;
    secure.classList.toggle("is-ok", ok);
    secure.classList.toggle("is-warn", !ok);
    secure.innerHTML = `<span class="dot"></span> ${ok ? "Koneksi aman" : "HTTP — pasang HTTPS setelah selesai"}`;
  }

  el("step1Form").addEventListener("submit", (event) => {
    event.preventDefault();
    const error = validateStep1();
    showError("step1Error", error);
    if (!error) setStep(2);
  });

  el("step2Form").addEventListener("submit", (event) => {
    event.preventDefault();
    const error = validateStep2();
    showError("step2Error", error);
    if (error) return;
    fillSummary();
    setStep(3);
  });

  el("backTo1").addEventListener("click", () => setStep(1));
  el("backTo2").addEventListener("click", () => setStep(2));
  el("finishSetup").addEventListener("click", finishSetup);
  el("showPassword").addEventListener("change", (event) => {
    const type = event.target.checked ? "text" : "password";
    el("setupPassword").type = type;
    el("setupConfirm").type = type;
  });

  el("setupUsername").addEventListener("input", (event) => {
    const start = event.target.selectionStart;
    event.target.value = event.target.value.toLowerCase();
    event.target.setSelectionRange(start, start);
  });

  ["setupPassword", "setupConfirm"].forEach((id) => {
    el(id).addEventListener("input", updatePasswordFeedback);
  });

  reloadStatus();
})();
