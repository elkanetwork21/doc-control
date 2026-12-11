/* Library UI bersama: API client, identitas, badge, countdown, dialog, toast.
   Dimuat sebelum script halaman (classic script, berbagi global scope). */

"use strict";

const App = {
  users: [],
  actor: null,
  role: null,
  token: localStorage.getItem("editgw.token") || null,
  storageKey: "",
  onReload: null,
  config: { work_smb_base: null, doc_smb_base: null },
};

const ROLE_LABEL = {
  USER: "Pegawai",
  DOC_CONTROL: "Dokumen Control",
  ADMIN: "Administrator (IT)",
};

const ROLE_PAGE = {
  USER: "user",
  DOC_CONTROL: "doc-control",
  ADMIN: "administrator",
};

const STATUS_LABEL = {
  AVAILABLE: "Tersedia",
  CHECKED_OUT: "Sedang diedit",
  PENDING: "Menunggu",
  APPROVED: "Disetujui",
  REJECTED: "Ditolak",
  REDEEMED: "Sesi berjalan",
  CHECKED_IN: "Selesai",
  CONFLICT: "Konflik",
  EXPIRED: "Kedaluwarsa",
  CANCELLED: "Dibatalkan",
  ACTIVE: "Aktif",
  SUBMITTED: "Terkirim",
  REVOKED: "Dicabut",
};

const $ = (id) => document.getElementById(id);

function esc(value) {
  return String(value === null || value === undefined ? "" : value)
    .replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
}

function shortHash(hash) {
  return hash ? String(hash).slice(0, 10) : "—";
}

function personName(row) {
  if (!row) return "—";
  return row.requester_name || row.display_name || row.requester || row.username || "—";
}

function personDepartment(row) {
  return (row && (row.requester_department || row.department)) || "";
}

function personLabel(row) {
  const dept = personDepartment(row);
  return personName(row) + (dept ? " · " + dept : "");
}

function personCell(row) {
  const dept = personDepartment(row);
  return `<div class="cell-title">${esc(personName(row))}</div>` +
    (dept ? `<div class="cell-meta">${esc(dept)}</div>` : "");
}

function initials(name) {
  const clean = String(name || "?").replace(/[^A-Za-z0-9 ]/g, " ").trim();
  return (clean.slice(0, 1) || "?").toUpperCase();
}

function fmtDate(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  return new Intl.DateTimeFormat("id-ID", {
    dateStyle: "medium", timeStyle: "short",
  }).format(date);
}

function fmtTime(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  return new Intl.DateTimeFormat("id-ID", { timeStyle: "short" }).format(date);
}

function remainingMs(iso) {
  const target = new Date(iso).getTime();
  if (Number.isNaN(target)) return null;
  return target - Date.now();
}

function fmtRemaining(ms) {
  if (ms === null) return "—";
  if (ms <= 0) return "kedaluwarsa";
  const totalMinutes = Math.floor(ms / 60000);
  const days = Math.floor(totalMinutes / 1440);
  const hours = Math.floor((totalMinutes % 1440) / 60);
  const minutes = totalMinutes % 60;
  if (days > 0) return `${days} hari ${hours} jam`;
  if (hours > 0) return `${hours} jam ${minutes} mnt`;
  if (minutes > 0) return `${minutes} mnt`;
  return "< 1 mnt";
}

function statusLabel(status) {
  return STATUS_LABEL[status] || status || "—";
}

function badge(status) {
  return `<span class="badge s-${esc(status)}" title="${esc(status)}"><i></i>${esc(statusLabel(status))}</span>`;
}

// Badge kesegaran dokumen: server yang menentukan (< 24 jam dari created_at /
// updated_at). "Baru" untuk dokumen baru diupload/disinkron, "Diedit" untuk
// dokumen lama yang baru selesai revisi. Hilang sendiri setelah 1 hari.
function recencyBadge(item) {
  if (!item) return "";
  if (item.is_new) {
    return '<span class="badge recency s-baru" title="Diunggah dalam 24 jam terakhir">Baru</span>';
  }
  if (item.is_recently_edited) {
    return '<span class="badge recency s-diedit" title="Terakhir diubah dalam 24 jam terakhir">Diedit</span>';
  }
  return "";
}

function roleTag(role) {
  return `<span class="role-tag role-${esc(role)}">${esc(ROLE_LABEL[role] || role)}</span>`;
}

function kpi(label, value, sub) {
  return `<div class="kpi"><div class="kpi-label">${esc(label)}</div>` +
    `<div class="kpi-value">${value}</div>` +
    `<div class="kpi-sub">${esc(sub || "")}</div></div>`;
}

function updateCountdowns() {
  document.querySelectorAll("[data-expires]").forEach((el) => {
    const ms = remainingMs(el.getAttribute("data-expires"));
    el.textContent = fmtRemaining(ms);
    el.classList.toggle("is-urgent", ms !== null && ms > 0 && ms < 30 * 60000);
    el.classList.toggle("is-expired", ms !== null && ms <= 0);
  });
}

/* ------------------------------------------------------------------- fetch */
async function api(path, options) {
  options = options || {};
  const headers = { "Content-Type": "application/json" };
  if (App.token) headers["Authorization"] = "Bearer " + App.token;
  if (App.actor) headers["X-Actor"] = App.actor;
  const url = String(path).replace(/^\/+/, ""); // relatif terhadap <base href>
  let response;
  try {
    response = await fetch(url, {
      method: options.method || "GET",
      headers: headers,
      body: options.body ? JSON.stringify(options.body) : undefined,
      cache: "no-store",
    });
  } catch (networkError) {
    const err = new Error("Server tidak bisa dihubungi. Cek apakah gateway masih jalan.");
    err.cause = networkError;
    throw err;
  }
  let data = {};
  try { data = await response.json(); } catch (parseError) { data = {}; }
  if (!response.ok) {
    const err = new Error(data.message || ("HTTP " + response.status));
    err.status = response.status;
    err.payload = data;
    throw err;
  }
  return data;
}

async function downloadFromApi(path, fallbackName) {
  const headers = {};
  if (App.token) headers["Authorization"] = "Bearer " + App.token;
  if (App.actor) headers["X-Actor"] = App.actor;
  const response = await fetch(String(path).replace(/^\/+/, ""), {
    headers: headers, cache: "no-store",
  });
  if (!response.ok) {
    let data = {};
    try { data = await response.json(); } catch (err) { data = {}; }
    throw new Error(data.message || ("HTTP " + response.status));
  }
  const disposition = response.headers.get("Content-Disposition") || "";
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
  const plain = disposition.match(/filename="([^"]+)"/i);
  let name = fallbackName || "download";
  try {
    if (encoded) name = decodeURIComponent(encoded[1]);
    else if (plain) name = plain[1];
  } catch (err) { /* pakai nama cadangan */ }
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
  return name;
}

/* ------------------------------------------------------------------- toast */
function toast(message, kind) {
  let stack = $("toasts");
  if (!stack) {
    stack = document.createElement("div");
    stack.id = "toasts";
    stack.className = "toast-stack";
    document.body.appendChild(stack);
  }
  const el = document.createElement("div");
  el.className = "toast " + (kind || "ok");
  el.setAttribute("role", "status");
  el.innerHTML = `<span class="toast-dot"></span><span>${esc(message)}</span>`;
  stack.appendChild(el);
  setTimeout(() => {
    el.classList.add("leaving");
    setTimeout(() => el.remove(), 260);
  }, 5200);
}

/* ------------------------------------------------------- protocol handler */
function isFramed() {
  try { return window.self !== window.top; } catch (err) { return true; }
}

// Browser menolak navigasi editgw:// dari dalam iframe (misal panel proxy VS Code).
function warnIfFramed() {
  if (!isFramed()) return false;
  const main = document.querySelector("main");
  if (!main || document.getElementById("frameNotice")) return true;
  const box = document.createElement("div");
  box.id = "frameNotice";
  box.className = "callout warn";
  box.style.marginBottom = "14px";
  box.innerHTML = "<strong>Halaman ini terbuka di dalam panel/iframe.</strong> " +
    "Browser memblokir link <code class=\"mono\">editgw://</code> dari iframe, jadi " +
    "tombol <b>Buka file</b> tidak akan bereaksi. " +
    `<a href="${esc(location.href)}" target="_blank" rel="noopener"><b>buka di tab baru</b></a> ` +
    "lalu klik Buka file dari sana.";
  main.insertBefore(box, main.firstChild);
  return true;
}

/* ------------------------------------------------------------------ dialog */
// Validasi field form dialog (dipakai semua halaman). Field boleh membawa
// metadata: required, minlength, maxlength, pattern, matches, duplicate,
// validate, uppercase/transform (normalisasi saat diketik), autoFrom (isi
// otomatis dari kolom lain), strength + reveal (khusus password).
function dialogNormalize(field, value) {
  let text = value === undefined || value === null ? "" : String(value);
  if (field.uppercase) text = text.toUpperCase();
  if (typeof field.transform === "function") text = field.transform(text);
  return text;
}

// Skor 0-4 untuk meter kekuatan password; dipakai dialog dan wizard setup.
function passwordStrength(value) {
  const text = String(value || "");
  if (!text) return { score: 0, label: "" };
  let score = 0;
  if (text.length >= 8) score += 1;
  if (text.length >= 12) score += 1;
  if (/[a-z]/.test(text) && /[A-Z]/.test(text)) score += 1;
  if (/\d/.test(text)) score += 1;
  if (/[^A-Za-z0-9]/.test(text)) score += 1;
  if (/(.)\1{2,}/.test(text)) score = Math.max(0, score - 1);
  const labels = ["Sangat lemah", "Lemah", "Cukup", "Kuat", "Sangat kuat"];
  const level = Math.min(4, Math.max(0, score - 1));
  return { score: level, label: labels[level] };
}

function dialogFieldError(field, value, values) {
  const text = value === undefined || value === null ? "" : String(value);
  if (field.required && !text.trim()) {
    return field.requiredMessage || "Kolom ini wajib diisi.";
  }
  if (field.minlength && text.length > 0 && text.length < field.minlength) {
    return field.minlengthMessage ||
      `Minimal ${field.minlength} karakter (sekarang ${text.length}).`;
  }
  if (field.maxlength && text.length > field.maxlength) {
    return field.maxlengthMessage || `Maksimal ${field.maxlength} karakter.`;
  }
  if (field.pattern && text.trim() && !new RegExp(field.pattern).test(text.trim())) {
    return field.patternMessage || "Format isian belum sesuai.";
  }
  if (typeof field.duplicate === "function" && text.trim()) {
    const message = field.duplicate(text.trim(), values);
    if (message) return message;
  }
  if (field.matches && text !== values[field.matches]) {
    return field.matchesMessage || "Isian tidak sama dengan kolom sebelumnya.";
  }
  if (typeof field.validate === "function") {
    return field.validate(text, values) || "";
  }
  return "";
}

function openDialog(opts) {
  const dlg = $("dlg");
  if (!dlg) return;
  const fields = opts.fields || [];

  const fieldHtml = fields.map((field) => {
    const id = "dlgf_" + field.name;
    const required = field.required ? "required" : "";
    const hint = field.hint ? `<p class="field-hint">${esc(field.hint)}</p>` : "";
    const counter = field.maxlength
      ? `<small class="char-counter" data-counter="${esc(field.name)}">0/${field.maxlength}</small>`
      : "";
    const strength = field.strength
      ? `<div class="pw-strength" data-strength-for="${esc(field.name)}" hidden>` +
        '<span class="pw-strength-track"><i></i></span>' +
        '<small class="pw-strength-label"></small></div>'
      : "";
    let control;
    if (field.type === "select") {
      const options = (field.options || []).map((opt) =>
        `<option value="${esc(opt.value)}"${String(opt.value) === String(field.value) ? " selected" : ""}>` +
        `${esc(opt.label)}</option>`).join("");
      control = `<select id="${id}" name="${esc(field.name)}" ${required}>${options}</select>`;
    } else if (field.type === "textarea") {
      control = `<textarea id="${id}" name="${esc(field.name)}" rows="${field.rows || 3}" ` +
        `placeholder="${esc(field.placeholder || "")}" ` +
        `${field.maxlength ? `maxlength="${field.maxlength}"` : ""} ${required}>` +
        `${esc(field.value || "")}</textarea>`;
    } else {
      control = `<input id="${id}" name="${esc(field.name)}" type="${esc(field.type || "text")}" ` +
        `value="${esc(field.value === undefined ? "" : field.value)}" ` +
        `placeholder="${esc(field.placeholder || "")}" ` +
        `${field.readonly ? "readonly" : ""} ` +
        `${field.autocomplete ? `autocomplete="${esc(field.autocomplete)}"` : ""} ` +
        `${field.inputmode ? `inputmode="${esc(field.inputmode)}"` : ""} ` +
        `${field.minlength ? `minlength="${field.minlength}"` : ""} ` +
        `${field.maxlength ? `maxlength="${field.maxlength}"` : ""} ` +
        `${field.min !== undefined ? `min="${esc(field.min)}"` : ""} ` +
        `${field.max !== undefined ? `max="${esc(field.max)}"` : ""} ` +
        `${field.step !== undefined ? `step="${esc(field.step)}"` : ""} ${required}>`;
    }
    if (field.reveal) {
      control = `<div class="input-reveal">${control}` +
        `<button type="button" class="btn ghost sm" data-reveal="${esc(field.name)}">Lihat</button></div>`;
    }
    return `<label class="field" for="${id}"><span>${esc(field.label)}` +
      (field.required ? ' <em class="req" aria-hidden="true">*</em>' : "") + `</span>` +
      control + hint + counter + strength +
      `<p class="field-error" data-error-for="${esc(field.name)}" hidden></p></label>`;
  }).join("");

  dlg.innerHTML = `<form class="dialog-form" novalidate>
      <div class="dialog-head"><h3>${esc(opts.title)}</h3>` +
      (opts.desc ? `<p class="muted">${opts.desc}</p>` : "") +
      `</div>
      ${fieldHtml}
      <p class="dialog-error" hidden></p>
      <div class="dialog-actions">
        <button type="button" class="btn ghost" data-close>Batal</button>
        <button type="submit" class="btn ${opts.danger ? "danger" : "primary"}">${esc(opts.confirm || "Simpan")}</button>
      </div>
    </form>`;

  const form = dlg.querySelector("form");
  const errorBox = dlg.querySelector(".dialog-error");
  const submitBtn = form.querySelector('button[type="submit"]');
  const close = () => { if (dlg.open) dlg.close(); };

  const showFieldError = (field, message) => {
    const box = form.querySelector(`[data-error-for="${field.name}"]`);
    const input = form.elements[field.name];
    if (box) {
      box.textContent = message || "";
      box.hidden = !message;
    }
    if (input) {
      input.classList.toggle("is-invalid", !!message);
      if (message) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    }
  };

  const readValues = () => {
    const values = {};
    fields.forEach((field) => {
      const input = form.elements[field.name];
      let value = input ? input.value : "";
      // Password tidak di-trim; kolom lain dibersihkan dari spasi tepi.
      if (field.type !== "password") value = String(value).trim();
      values[field.name] = value;
    });
    return values;
  };

  const updateCounter = (field) => {
    if (!field.maxlength) return;
    const counter = form.querySelector(`[data-counter="${field.name}"]`);
    const input = form.elements[field.name];
    if (counter && input) {
      counter.textContent = `${input.value.length}/${field.maxlength}`;
      counter.classList.toggle("is-near-limit", input.value.length > field.maxlength * 0.9);
    }
  };

  const updateStrength = (field) => {
    if (!field.strength) return;
    const box = form.querySelector(`[data-strength-for="${field.name}"]`);
    const input = form.elements[field.name];
    if (!box || !input) return;
    const result = passwordStrength(input.value);
    box.hidden = !input.value;
    box.setAttribute("data-level", String(result.score));
    const label = box.querySelector(".pw-strength-label");
    if (label) label.textContent = result.label;
  };

  // Kolom turunan (mis. kode dari nama) hanya terisi otomatis selama pengguna
  // belum menyentuhnya, jadi isian manual tidak pernah ditimpa.
  const touched = new Set();

  form.querySelectorAll("[data-reveal]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.preventDefault();
      const input = form.elements[button.getAttribute("data-reveal")];
      if (!input) return;
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      button.textContent = show ? "Sembunyikan" : "Lihat";
      input.focus();
    });
  });

  form.addEventListener("input", (event) => {
    const field = fields.find((item) => form.elements[item.name] === event.target);
    if (!field) return;
    touched.add(field.name);
    const normalized = dialogNormalize(field, event.target.value);
    if (normalized !== event.target.value) {
      const start = event.target.selectionStart;
      event.target.value = normalized;
      try { event.target.setSelectionRange(start, start); } catch (err) { /* tipe input tanpa seleksi */ }
    }
    fields.forEach((other) => {
      if (!other.autoFrom || other.autoFrom.field !== field.name) return;
      if (touched.has(other.name)) return;
      const target = form.elements[other.name];
      if (!target) return;
      target.value = other.autoFrom.derive(event.target.value) || "";
      updateCounter(other);
      updateStrength(other);
    });
    updateCounter(field);
    updateStrength(field);
    // Bersihkan error begitu pengguna memperbaiki isian.
    if (!dialogFieldError(field, event.target.value, readValues())) {
      showFieldError(field, "");
    }
  });
  form.addEventListener("change", (event) => {
    const field = fields.find((item) => form.elements[item.name] === event.target);
    if (field) {
      updateCounter(field);
      updateStrength(field);
    }
  });
  // Tampilkan kesalahan saat kolom ditinggalkan, bukan hanya saat submit.
  form.addEventListener("focusout", (event) => {
    const field = fields.find((item) => form.elements[item.name] === event.target);
    if (!field || field.readonly) return;
    const message = dialogFieldError(field, event.target.value, readValues());
    if (message) showFieldError(field, message);
  });

  form.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.ctrlKey) {
      event.preventDefault();
      form.requestSubmit ? form.requestSubmit() : submitBtn.click();
    }
  });

  dlg.onclick = (event) => { if (event.target === dlg) close(); };
  form.querySelector("[data-close]").onclick = close;

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    // Normalisasi akhir (mis. kode jadi huruf besar) sebelum divalidasi.
    fields.forEach((field) => {
      const input = form.elements[field.name];
      if (!input || field.type === "password") return;
      const normalized = dialogNormalize(field, input.value);
      if (normalized !== input.value) input.value = normalized;
    });
    const values = readValues();
    let firstInvalid = null;
    fields.forEach((field) => {
      const message = field.readonly ? "" : dialogFieldError(field, values[field.name], values);
      showFieldError(field, message);
      if (message && !firstInvalid) firstInvalid = form.elements[field.name];
    });
    errorBox.hidden = true;
    if (firstInvalid) {
      firstInvalid.focus();
      return;
    }
    submitBtn.disabled = true;
    try {
      await opts.onSubmit(values);
      close();
    } catch (err) {
      errorBox.textContent = err.message || String(err);
      errorBox.hidden = false;
    } finally {
      submitBtn.disabled = false;
    }
  });

  fields.forEach(updateCounter);
  fields.forEach(updateStrength);
  dlg.showModal();
  const first = form.querySelector("input:not([readonly]), textarea, select");
  if (first) setTimeout(() => first.focus(), 40);
}

/* ---------------------------------------------------------------- preview */
// Pratinjau dokumen langsung di browser (modal). Format yang didukung sengaja
// terbatas pada yang bisa dirender aman: PDF, gambar raster, dan teks.
const PreviewState = { url: null };

function setPreviewObjectUrl(url) {
  if (PreviewState.url && PreviewState.url !== url) {
    URL.revokeObjectURL(PreviewState.url);
  }
  PreviewState.url = url;
}

function fmtBytes(bytes) {
  if (typeof bytes !== "number" || Number.isNaN(bytes)) return "—";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + " KB";
  return (bytes / (1024 * 1024)).toFixed(1).replace(".0", "") + " MB";
}

function previewDialog() {
  let dlg = $("previewDlg");
  if (dlg) return dlg;
  dlg = document.createElement("dialog");
  dlg.id = "previewDlg";
  dlg.className = "preview-dialog";
  dlg.innerHTML = `<div class="preview-head">
      <div class="min-w-0">
        <h3 id="previewTitle">Pratinjau</h3>
        <p class="muted small" id="previewMeta"></p>
      </div>
      <span class="spacer"></span>
      <div class="toolbar" id="previewActions"></div>
      <button class="btn ghost sm" type="button" data-preview-close>Tutup</button>
    </div>
    <div class="preview-body" id="previewBody"></div>`;
  dlg.addEventListener("click", (event) => {
    if (event.target === dlg) { dlg.close(); return; }
    if (event.target.closest("[data-preview-close]")) { dlg.close(); return; }
    if (event.target.closest("[data-preview-tab]") && PreviewState.url) {
      window.open(PreviewState.url, "_blank", "noopener");
    }
  });
  dlg.addEventListener("close", () => {
    if (PreviewState.url) URL.revokeObjectURL(PreviewState.url);
    PreviewState.url = null;
    $("previewActions").innerHTML = "";
    $("previewBody").innerHTML = "";
  });
  document.body.appendChild(dlg);
  return dlg;
}

function previewHeader(title, meta, objectUrl) {
  $("previewTitle").textContent = title || "Pratinjau";
  $("previewMeta").textContent = meta || "";
  $("previewActions").innerHTML = objectUrl
    ? '<button class="btn sm" type="button" data-preview-tab>Buka di tab baru</button>'
    : "";
}

function previewFallback(title, message) {
  return `<div class="preview-fallback">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"
           stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"></path>
        <path d="M14 3v5h5"></path>
        <path d="M9 13h6M9 17h4"></path>
      </svg>
      <strong>${esc(title || "File")}</strong>
      <p class="small muted">${esc(message || "Pratinjau tidak tersedia.")}</p>
      <p class="small muted">PDF, Word (DOCX), Excel (XLSX/XLS), gambar
        (PNG/JPG/GIF/WebP), dan teks (TXT/CSV) bisa dipratinjau langsung di browser.</p>
    </div>`;
}

function previewFilenameFromDisposition(header) {
  const value = String(header || "");
  const star = value.match(/filename\*=(?:UTF-8'')?["']?([^"';]+)/i);
  if (star) {
    try { return decodeURIComponent(star[1]); } catch (err) { return star[1]; }
  }
  const plain = value.match(/filename="?([^";]+)"?/i);
  return plain ? plain[1].trim() : "";
}

async function previewBlobPayload(url) {
  const headers = {};
  if (App.token) headers.Authorization = "Bearer " + App.token;
  if (App.actor) headers["X-Actor"] = App.actor;
  const response = await fetch(String(url).replace(/^\/+/, ""), {
    headers: headers,
    cache: "no-store",
  });
  if (!response.ok) {
    let message = "HTTP " + response.status;
    try {
      const data = await response.json();
      message = data.message || message;
    } catch (err) { /* bukan JSON */ }
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return {
    blob: await response.blob(),
    type: (response.headers.get("Content-Type") || "").split(";")[0].trim().toLowerCase(),
    filename: previewFilenameFromDisposition(
      response.headers.get("Content-Disposition")),
  };
}

function previewTypeFromName(name) {
  const ext = String(name || "").toLowerCase().match(/\.([a-z0-9]+)$/);
  const map = {
    pdf: "application/pdf", txt: "text/plain", csv: "text/csv",
    png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg",
    gif: "image/gif", webp: "image/webp", bmp: "image/bmp",
    docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    xls: "application/vnd.ms-excel",
  };
  return ext ? (map[ext[1]] || "") : "";
}

function previewOfficeExt(filename, type) {
  // Content-Type dari server lebih dipercaya daripada nama file: nama bisa
  // berisi karakter khusus atau ekstensi yang tidak cocok dengan isinya.
  if (type === "application/vnd.openxmlformats-officedocument.wordprocessingml.document") return "docx";
  if (type === "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet") return "xlsx";
  if (type === "application/vnd.ms-excel") return "xls";
  const ext = (String(filename || "").toLowerCase().match(/\.([a-z0-9]+)$/) || [])[1];
  if (ext === "docx" || ext === "xlsx" || ext === "xls") return ext;
  return "";
}

// FileReader dipakai bila Blob.arrayBuffer() belum ada (browser lama di PC
// pegawai), supaya pratinjau Word/Excel tetap jalan.
function readArrayBuffer(source) {
  if (source && typeof source.arrayBuffer === "function") {
    return source.arrayBuffer();
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error || new Error("File tidak bisa dibaca."));
    reader.readAsArrayBuffer(source);
  });
}

async function paintOfficePreview(opts, ext) {
  const body = $("previewBody");
  const source = opts.blob || opts.file;
  if (!source) throw new Error("File pratinjau tidak tersedia.");
  if (ext === "docx") {
    if (!window.mammoth) throw new Error("Library pratinjau Word belum termuat.");
    const result = await window.mammoth.convertToHtml(
      { arrayBuffer: await readArrayBuffer(source) });
    body.innerHTML = `<article class="preview-office">` +
      (result.value || '<p class="muted small">Dokumen kosong.</p>') +
      `</article>`;
    return true;
  }
  if (ext === "xlsx" || ext === "xls") {
    if (!window.XLSX) throw new Error("Library pratinjau Excel belum termuat.");
    const workbook = window.XLSX.read(
      new Uint8Array(await readArrayBuffer(source)), { type: "array" });
    body.innerHTML = workbook.SheetNames.map((name) => {
      const table = window.XLSX.utils.sheet_to_html(workbook.Sheets[name],
        { editable: false });
      return `<section class="preview-sheet"><h4>${esc(name)}</h4>${table}</section>`;
    }).join("") || '<p class="muted small">Workbook kosong.</p>';
    return true;
  }
  return false;
}

async function paintPreview(opts) {
  const body = $("previewBody");
  const type = String(opts.type || "").toLowerCase();
  if (type === "application/pdf") {
    body.innerHTML = `<div class="preview-doc-text">
        <iframe class="preview-frame" src="${opts.url}" title="Pratinjau PDF"></iframe>
        <p class="preview-note">Jika PDF tidak tampil di sini (kebijakan browser),
          klik <b>Buka di tab baru</b>.</p>
      </div>`;
    return;
  }
  if (type.startsWith("image/") && type !== "image/svg+xml") {
    body.innerHTML = `<img class="preview-image" src="${opts.url}" alt="Pratinjau ${esc(opts.title || "gambar")}">`;
    return;
  }
  if (type.startsWith("text/")) {
    const source = opts.blob || opts.file;
    const size = source ? source.size : 0;
    const slice = source ? source.slice(0, 512 * 1024) : null;
    const text = slice ? await slice.text() : "";
    body.innerHTML = `<div class="preview-doc-text">
        <pre class="preview-text">${esc(text)}</pre>` +
      (size > 512 * 1024
        ? '<p class="preview-note">Hanya 512 KB pertama yang ditampilkan.</p>'
        : "") +
      `</div>`;
    return;
  }
  const officeExt = previewOfficeExt(opts.filename || opts.title, type);
  if (officeExt && await paintOfficePreview(opts, officeExt)) return;
  body.innerHTML = previewFallback(opts.title, "Format file ini tidak bisa dipratinjau di browser.");
}

async function openPreviewFromUrl(url, title) {
  const dlg = previewDialog();
  previewHeader(title, "Memuat…", "");
  $("previewBody").innerHTML = '<div class="preview-loading">Memuat pratinjau…</div>';
  PreviewState.url = null;
  if (!dlg.open) dlg.showModal();
  try {
    const { blob, type, filename } = await previewBlobPayload(url);
    const objectUrl = URL.createObjectURL(blob);
    setPreviewObjectUrl(objectUrl);
    previewHeader(title, (type || "file") + " · " + fmtBytes(blob.size), objectUrl);
    await paintPreview({
      title: title, filename: filename, type: type, blob: blob, url: objectUrl,
    });
  } catch (err) {
    previewHeader(title, "", "");
    $("previewBody").innerHTML = previewFallback(
      title, err.message || "Gagal memuat pratinjau.");
  }
}

function openPreviewFromFile(file) {
  if (!file) { toast("Pilih file dulu.", "err"); return; }
  const dlg = previewDialog();
  const type = (file.type || "").toLowerCase() || previewTypeFromName(file.name);
  const objectUrl = URL.createObjectURL(file);
  setPreviewObjectUrl(objectUrl);
  previewHeader(file.name, (type || "file") + " · " + fmtBytes(file.size), objectUrl);
  if (!dlg.open) dlg.showModal();
  paintPreview({ title: file.name, filename: file.name, type: type, file: file, url: objectUrl })
    .catch((err) => {
      $("previewBody").innerHTML = previewFallback(file.name, err.message);
    });
}

/* ------------------------------------------------------------ notifikasi */
const NotifState = { items: [], unread: 0, loading: false };

const NotifPageState = { items: [], total: 0, status: "", q: "", loading: false, loaded: false };
const NOTIF_PAGE_LIMIT = 30;

function renderNotifBadge() {
  const text = NotifState.unread > 99 ? "99+" : String(NotifState.unread);
  ["notifBadge", "notifMenuBadge"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.textContent = text;
    el.classList.toggle("hide", NotifState.unread <= 0);
  });
  const count = $("notifPageUnreadCount");
  if (count) count.textContent = NotifState.unread ? String(NotifState.unread) : "";
}

function notifItemHtml(item, full) {
  const unread = !item.read_at;
  const cls = "notif-item" + (unread ? " unread" : "");
  const inner = '<span class="notif-dot"></span>' +
    '<span class="notif-body">' +
    "<strong>" + esc(item.title) + "</strong>" +
    "<span>" + esc(item.body) + "</span>" +
    "<small>" + esc(fmtDate(item.created_at)) + " \u00b7 " + (unread ? "Belum dibaca" : "Sudah dibaca") + "</small>" +
    "</span>";
  const attrs = 'data-notif-id="' + item.id + '" data-notif-link="' + esc(item.link || "") + '"';
  if (!full) {
    return '<button type="button" class="' + cls + '" ' + attrs + ">" + inner + "</button>";
  }
  const action = unread
    ? '<button type="button" class="btn ghost sm notif-mark" data-notif-mark="' + item.id + '">Tandai dibaca</button>' : "";
  return '<div class="' + cls + ' notif-page-item">' +
    '<button type="button" class="notif-main" ' + attrs + ">" + inner + "</button>" + action + "</div>";
}

function renderNotifPage() {
  renderNotifBadge();
  const list = $("notifPageList");
  if (!list) return;
  const moreBtn = $("notifPageMore");
  const meta = $("notifPageMeta");
  if (NotifPageState.loading && !NotifPageState.items.length) {
    list.innerHTML = '<div class="notif-empty">Memuat notifikasi\u2026</div>';
  } else if (!NotifPageState.items.length) {
    const empty = (NotifPageState.q || NotifPageState.status)
      ? "Tidak ada notifikasi yang cocok. Coba ubah filter atau kata kunci."
      : "Belum ada notifikasi.";
    list.innerHTML = '<div class="notif-empty">' + esc(empty) + "</div>";
  } else {
    list.innerHTML = NotifPageState.items.map((item) => notifItemHtml(item, true)).join("");
  }
  const shown = NotifPageState.items.length;
  if (meta) meta.textContent = NotifPageState.loaded ? "Menampilkan " + shown + " dari " + NotifPageState.total + " notifikasi" : "";
  if (moreBtn) {
    moreBtn.hidden = !(shown < NotifPageState.total);
    moreBtn.disabled = NotifPageState.loading;
    moreBtn.textContent = (NotifPageState.loading && shown) ? "Memuat\u2026" : "Muat lebih banyak";
  }
}

async function loadNotifPage(reset) {
  const list = $("notifPageList");
  if (!list || NotifPageState.loading) return;
  if (reset) { NotifPageState.items = []; NotifPageState.total = 0; }
  const offset = reset ? 0 : NotifPageState.items.length;
  NotifPageState.loading = true;
  renderNotifPage();
  const params = new URLSearchParams({ limit: String(NOTIF_PAGE_LIMIT), offset: String(offset) });
  if (NotifPageState.status) params.set("status", NotifPageState.status);
  if (NotifPageState.q) params.set("q", NotifPageState.q);
  try {
    const data = await api("api/notifications?" + params.toString());
    const incoming = data.notifications || [];
    if (reset) {
      NotifPageState.items = incoming;
    } else {
      const seen = new Set(NotifPageState.items.map((item) => item.id));
      incoming.forEach((item) => { if (!seen.has(item.id)) NotifPageState.items.push(item); });
    }
    NotifPageState.total = typeof data.total === "number" ? data.total : NotifPageState.items.length;
    NotifState.unread = data.unread || 0;
    NotifPageState.loaded = true;
  } catch (err) {
    if (err.status !== 401) toast("Gagal memuat notifikasi: " + err.message, "err");
  } finally {
    NotifPageState.loading = false;
    renderNotifPage();
  }
}

function syncNotifAfterRead(ids) {
  const now = new Date().toISOString();
  const all = ids === null;
  const isTarget = (id) => all || ids.indexOf(Number(id)) !== -1;
  NotifState.items.forEach((item) => { if (isTarget(item.id) && !item.read_at) item.read_at = now; });
  if (NotifPageState.status === "unread") {
    const before = NotifPageState.items.length;
    NotifPageState.items = all ? [] : NotifPageState.items.filter((item) => !isTarget(item.id));
    if (all) {
      NotifPageState.total = 0;
    } else {
      NotifPageState.total = Math.max(0, NotifPageState.total - (before - NotifPageState.items.length));
    }
  } else {
    NotifPageState.items.forEach((item) => { if (isTarget(item.id) && !item.read_at) item.read_at = now; });
    if (all && NotifPageState.status === "read") NotifPageState.total = NotifPageState.items.length;
  }
  renderNotifications();
  renderNotifPage();
}

function renderNotifications() {
  renderNotifBadge();
  const list = $("notifList");
  if (!list) return;
  if (NotifState.loading) {
    list.innerHTML = '<div class="notif-empty">Memuat notifikasi\u2026</div>';
    return;
  }
  if (!NotifState.items.length) {
    list.innerHTML = '<div class="notif-empty">Belum ada notifikasi.</div>';
    return;
  }
  list.innerHTML = NotifState.items.map((item) => notifItemHtml(item, false)).join("");
}

async function loadNotifications(quiet) {
  if (!$("notifBtn")) return;
  if (!NotifState.items.length) {
    NotifState.loading = true;
    renderNotifications();
  }
  try {
    const data = await api("api/notifications?limit=30");
    NotifState.items = data.notifications || [];
    NotifState.unread = data.unread || 0;
  } catch (err) {
    if (!quiet && err.status !== 401) toast("Gagal memuat notifikasi: " + err.message, "err");
  } finally {
    NotifState.loading = false;
    renderNotifications();
  }
}

function setNotifOpen(open) {
  const panel = $("notifPanel");
  const button = $("notifBtn");
  if (!panel || !button) return;
  panel.classList.toggle("hide", !open);
  button.setAttribute("aria-expanded", open ? "true" : "false");
  if (open) loadNotifications(true);
}

async function markNotificationRead(id) {
  try {
    await api("api/notifications/read", { method: "POST", body: { ids: [id] } });
  } catch (err) {
    return;
  }
  const num = Number(id);
  const popupItem = NotifState.items.find((row) => row.id === num);
  const pageItem = NotifPageState.items.find((row) => row.id === num);
  const wasUnread = Boolean((popupItem && !popupItem.read_at) || (pageItem && !pageItem.read_at));
  if (wasUnread) NotifState.unread = Math.max(0, NotifState.unread - 1);
  syncNotifAfterRead([num]);
  if (wasUnread && NotifPageState.status === "read" && NotifPageState.loaded) loadNotifPage(true);
}

function openNotification(target) {
  const id = Number(target.getAttribute("data-notif-id"));
  const link = target.getAttribute("data-notif-link") || "";
  if (id) markNotificationRead(id);
  setNotifOpen(false);
  const [page, hash] = link.split("#");
  const current = (location.pathname.split("/").pop() || "index").replace(/\.html$/, "");
  if (!page || page === current || (page === "index" && current === "")) {
    if (hash && App.showView) App.showView(hash);
    return;
  }
  if (link) location.href = link;
}

async function markAllNotificationsRead() {
  try {
    const data = await api("api/notifications/read", { method: "POST", body: {} });
    NotifState.unread = data.unread || 0;
    syncNotifAfterRead(null);
    if (NotifPageState.loaded) loadNotifPage(true);
  } catch (err) {
    toast(err.message || "Gagal menandai notifikasi.", "err");
  }
}

function initNotifications() {
  const button = $("notifBtn");
  const list = $("notifList");
  const readAll = $("notifReadAll");
  if (!button) return;
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    setNotifOpen($("notifPanel").classList.contains("hide"));
  });
  if (readAll) readAll.addEventListener("click", (event) => {
    event.stopPropagation();
    markAllNotificationsRead();
  });
  if (list) list.addEventListener("click", (event) => {
    const target = event.target.closest("[data-notif-id]");
    if (target) openNotification(target);
  });
  document.addEventListener("click", (event) => {
    if (!event.target.closest("#notifWrap")) setNotifOpen(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") setNotifOpen(false);
  });

  // Halaman notifikasi penuh (bila ada di halaman ini).
  const pageList = $("notifPageList");
  if (pageList) {
    const openPage = () => { loadNotifPage(true); };
    const seeAll = $("notifSeeAll");
    if (seeAll) seeAll.addEventListener("click", () => {
      setNotifOpen(false);
      if (App.showView) App.showView("notifikasi");
    });
    const pageReadAll = $("notifPageReadAll");
    if (pageReadAll) pageReadAll.addEventListener("click", () => { markAllNotificationsRead(); });
    const filters = $("notifPageFilters");
    if (filters) filters.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-filter]");
      if (!btn || btn === filters) return;
      filters.querySelectorAll("[data-filter]").forEach((b) => {
        const on = b === btn;
        b.classList.toggle("is-on", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
      NotifPageState.status = btn.getAttribute("data-filter") || "";
      loadNotifPage(true);
    });
    const search = $("notifPageSearch");
    if (search) {
      let timer = null;
      search.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          NotifPageState.q = search.value.trim();
          loadNotifPage(true);
        }, 300);
      });
    }
    const more = $("notifPageMore");
    if (more) more.addEventListener("click", () => { loadNotifPage(false); });
    pageList.addEventListener("click", (event) => {
      const mark = event.target.closest("[data-notif-mark]");
      if (mark) {
        event.preventDefault();
        event.stopPropagation();
        markNotificationRead(Number(mark.getAttribute("data-notif-mark")));
        return;
      }
      const target = event.target.closest("[data-notif-id]");
      if (target) openNotification(target);
    });
    if (App.showView && !App.showView._notifWrapped) {
      const original = App.showView;
      const wrapped = (view) => {
        original(view);
        if (view === "notifikasi") openPage();
      };
      wrapped._notifWrapped = true;
      App.showView = wrapped;
    }
    window.addEventListener("hashchange", () => {
      if ((location.hash || "").replace(/^#/, "") === "notifikasi") openPage();
    });
    document.querySelectorAll('.sidebar-link[data-view="notifikasi"]').forEach((a) => {
      a.addEventListener("click", () => { openPage(); });
    });
    if ((location.hash || "").replace(/^#/, "") === "notifikasi") openPage();
  }

  loadNotifications(true);
  setInterval(() => { if (!document.hidden) loadNotifications(true); }, 20000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initNotifications);
} else {
  initNotifications();
}

/* --------------------------------------------------------------- identity */
function updateIdentity() {
  const me = App.users.find((user) => user.username === App.actor) || {};
  const nameEl = $("whoami");
  if (nameEl) nameEl.textContent = me.display_name ? (me.display_name + " (" + me.username + ")") : (App.actor || "—");
  const roleEl = $("rolePill");
  if (roleEl) roleEl.textContent = ROLE_LABEL[App.role] || App.role || "";
}

async function initRolePage(role, reload) {
  App.role = role;
  warnIfFramed();
  App.onReload = reload;

  if (!App.token) {
    location.replace("login.html");
    return;
  }

  try {
    const me = await api("api/me");
    const user = me.user || {};
    if (!user.username) throw new Error("unauthenticated");
    if (user.role !== role) {
      const page = user.role === "ADMIN" ? "administrator" : user.role === "DOC_CONTROL" ? "doc-control" : "user";
      location.replace(page + location.search);
      return;
    }
    App.actor = user.username;
    App.users = [user];
    App.role = user.role;

    updateIdentity();

    try {
      App.config = await api("api/config");
    } catch (err) {
      App.config = { work_smb_base: null, doc_smb_base: null };
    }

    const logoutBtn = $("logoutBtn");
    if (logoutBtn) logoutBtn.onclick = async () => {
      try { await api("api/logout", { method: "POST", body: { token: App.token } }); } catch (e) {}
      localStorage.removeItem("editgw.token");
      App.token = null; App.actor = null;
      location.replace("login.html");
    };

    updateCountdowns();
    setInterval(updateCountdowns, 1000);
    setInterval(() => { if (!document.hidden) reload(true); }, 15000);

    await reload(true);
  } catch (err) {
    if (err && (err.status === 401 || /unauth/i.test(String(err.message || "")))) {
      localStorage.removeItem("editgw.token");
      App.token = null; App.actor = null;
      location.replace("login.html");
      return;
    }
    toast("Gagal memuat pengguna: " + err.message, "err");
  }
}

/* ------------------------------------------------------- path work area */
function smbFullPath(relativePath) {
  const base = String((App.config && App.config.work_smb_base) || "").trim();
  if (!base || !relativePath) return "";
  const rel = String(relativePath).replace(/^[\\/]+/, "").replace(/\//g, "\\");
  const separator = /[\\/]$/.test(base) ? "" : "\\";
  return base + separator + rel;
}

function editGwLink(smbPath) {
  if (!smbPath) return "";
  const bytes = new TextEncoder().encode(smbPath);
  let binary = "";
  bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
  const token = btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  return "editgw://open?path=" + token;
}

/* ------------------------------------------------------------- clipboard */
function copyText(value) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(value);
  }
  return new Promise((resolve, reject) => {
    const area = document.createElement("textarea");
    area.value = value;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand("copy") ? resolve() : reject(new Error("copy ditolak"));
    } catch (err) {
      reject(err);
    } finally {
      area.remove();
    }
  });
}

document.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-copy]");
  if (!btn) return;
  const value = btn.getAttribute("data-copy");
  copyText(value)
    .then(() => toast("Disalin: " + value, "ok"))
    .catch(() => toast("Gagal menyalin. Salin manual: " + value, "err"));
});


/* ------------------------------------------------------------- view switcher (1 menu = 1 halaman) */
(function () {
  const links = Array.from(document.querySelectorAll(".sidebar-link[data-view]"));
  if (!links.length) return;

  const panels = Array.from(document.querySelectorAll("[data-view]")).filter((el) => !el.classList.contains("sidebar-link"));

  // Hash lama (bookmark) tetap diarahkan ke halaman gabungannya, tapi hanya
  // kalau halaman target memang ada di halaman ini. Contoh: "sesi" adalah
  // halaman sendiri di ruang pegawai, jangan dialihkan ke "permintaan"
  // (halaman itu hanya ada di Dokumen Control).
  const VIEW_ALIAS = {
    pemeliharaan: "setting", helper: "setting",
    antrean: "permintaan", sesi: "permintaan", riwayat: "permintaan",
  };

  function resolveView(rawView) {
    const target = VIEW_ALIAS[rawView];
    if (target && panels.some((el) => el.getAttribute("data-view") === target)) {
      return target;
    }
    return rawView;
  }

  function showView(rawView) {
    const view = resolveView(rawView);
    panels.forEach((el) => {
      el.style.display = (el.getAttribute("data-view") === view) ? "" : "none";
    });
    // hide grid/stack wrappers that have no visible child (innermost first)
    [".stack", ".grid-2", ".grid-equal"].forEach((sel) => {
      document.querySelectorAll(sel).forEach((wrap) => {
        // Wrapper yang sekaligus panel (punya data-view) sudah diatur di atas;
        // jangan ditimpa oleh pengecekan anak yang terlihat.
        if (wrap.hasAttribute("data-view")) return;
        const visible = Array.from(wrap.children).some((c) => c.style.display !== "none");
        wrap.style.display = visible ? "" : "none";
      });
    });
    links.forEach((a) => {
      a.classList.toggle("active", a.getAttribute("data-view") === view);
    });
    if (location.hash.replace(/^#/, "") !== view) {
      history.replaceState(null, "", "#" + view);
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  links.forEach((a) => {
    a.addEventListener("click", (e) => {
      e.preventDefault();
      showView(a.getAttribute("data-view"));
    });
  });

  // Halaman lain boleh pindah tab lewat App.showView("sesi"), mis. setelah redeem token.
  App.showView = showView;

  window.addEventListener("hashchange", () => {
    const next = (location.hash || "").replace(/^#/, "");
    if (next) showView(next);
  });

  const initial = (location.hash || "").replace(/^#/, "") || (links[0] ? links[0].getAttribute("data-view") : "");
  if (initial) showView(initial);
})();
