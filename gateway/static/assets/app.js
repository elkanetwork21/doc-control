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
function openDialog(opts) {
  const dlg = $("dlg");
  if (!dlg) return;
  const fields = opts.fields || [];

  const fieldHtml = fields.map((field) => {
    const id = "dlgf_" + field.name;
    const required = field.required ? "required" : "";
    if (field.type === "select") {
      const options = (field.options || []).map((opt) =>
        `<option value="${esc(opt.value)}"${String(opt.value) === String(field.value) ? " selected" : ""}>` +
        `${esc(opt.label)}</option>`).join("");
      return `<label class="field" for="${id}"><span>${esc(field.label)}</span>` +
        `<select id="${id}" name="${esc(field.name)}" ${required}>${options}</select></label>`;
    }
    if (field.type === "textarea") {
      return `<label class="field" for="${id}"><span>${esc(field.label)}</span>` +
        `<textarea id="${id}" name="${esc(field.name)}" rows="${field.rows || 3}" ` +
        `placeholder="${esc(field.placeholder || "")}" ${required}>${esc(field.value || "")}</textarea></label>`;
    }
    return `<label class="field" for="${id}"><span>${esc(field.label)}</span>` +
      `<input id="${id}" name="${esc(field.name)}" type="${esc(field.type || "text")}" ` +
      `value="${esc(field.value === undefined ? "" : field.value)}" ` +
      `placeholder="${esc(field.placeholder || "")}" ` +
      `${field.readonly ? "readonly" : ""} ` +
      `${field.min !== undefined ? `min="${esc(field.min)}"` : ""} ` +
      `${field.max !== undefined ? `max="${esc(field.max)}"` : ""} ` +
      `${field.step !== undefined ? `step="${esc(field.step)}"` : ""} ${required}></label>`;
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

  dlg.onclick = (event) => { if (event.target === dlg) close(); };
  form.querySelector("[data-close]").onclick = close;

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = {};
    fields.forEach((field) => {
      const input = form.elements[field.name];
      values[field.name] = input ? input.value : "";
    });
    submitBtn.disabled = true;
    errorBox.hidden = true;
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

  dlg.showModal();
  const first = form.querySelector("input, textarea, select");
  if (first) setTimeout(() => first.focus(), 40);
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
