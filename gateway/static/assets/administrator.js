/* Halaman Administrator (IT): kesehatan layanan, pengguna, transaksi, audit. */

"use strict";

const A = {
  users: [],
  docs: [],
  requests: [],
  tokens: [],
  checkouts: [],
  audit: [],
  types: [],
  departments: [],
  sessions: [],
  dbTables: [],
  health: { ok: null, latency: null, at: null, error: null },
  settings: null,
  pathsDirty: false,
  rootsDirty: false,
  emailDirty: false,
  docQuery: "",
  docType: "ALL",
  docPage: 1,
  reqStatus: "ALL",
  coStatus: "ALL",
  auditAction: "ALL",
  auditActor: "",
};

async function load(quiet) {
  try {
    const results = await Promise.all([
      api("api/users"),
      api("api/documents"),
      api("api/requests?scope=all"),
      api("api/tokens?scope=unused"),
      api("api/checkouts?scope=all"),
      api("api/audit?limit=200"),
      api("api/document-types?include_inactive=1"),
      api("api/departments?include_inactive=1"),
      api("api/db/tables"),
      checkHealth(),
      api("api/config").catch(() => null),
      api("api/settings").catch(() => null),
      api("api/sessions"),
    ]);
    A.users = results[0].users || [];
    A.docs = results[1].documents || [];
    A.requests = results[2].requests || [];
    A.tokens = results[3].tokens || [];
    A.checkouts = results[4].checkouts || [];
    A.audit = results[5].audit || [];
    A.types = results[6].document_types || [];
    A.departments = results[7].departments || [];
    A.dbTables = (results[8].tables || []);
    if (results[10] && typeof results[10] === "object") {
      App.config = results[10];
    }
    if (results[11] && typeof results[11] === "object") {
      A.settings = results[11];
    }
    A.sessions = results[12].sessions || [];
    render();
    populateDbTables();
    loadDbTable();
  } catch (err) {
    if (!quiet) toast("Gagal memuat data: " + err.message, "err");
  }
}

async function checkHealth() {
  const started = performance.now();
  try {
    await api("api/health");
    A.health = {
      ok: true,
      latency: Math.max(1, Math.round(performance.now() - started)),
      at: new Date().toISOString(),
      error: null,
    };
  } catch (err) {
    A.health = {
      ok: false,
      latency: null,
      at: new Date().toISOString(),
      error: err.message,
    };
  }
  renderHealth();
}

function render() {
  renderKpis();
  renderHealth();
  renderHelper();
  renderPaths();
  renderRoots();
  renderEmail();
  renderUsers();
  renderSessions();
  renderDocs();
  renderTypes();
  renderDepartments();
  renderRequests();
  renderUnusedTokens();
  renderCheckouts();
  renderAudit();
  updateCountdowns();
}

/* -------------------------------------------------------------------- KPI */
function renderKpis() {
  const active = A.checkouts.filter((item) => item.status === "ACTIVE");
  const online = A.health.ok === true;
  document.getElementById("kpis").innerHTML =
    kpi("Gateway", online ? "Online" : (A.health.ok === false ? "Offline" : "…"),
      online ? A.health.latency + " ms respons" : "belum terhubung") +
    kpi("Pengguna aktif", A.users.length, "akun terdaftar") +
    kpi("Sesi edit aktif", active.length, "checkout berjalan") +
    kpi("Entri audit", A.audit.length, "200 terakhir dimuat");
}

function renderHealth() {
  const status = document.getElementById("healthStatus");
  const latency = document.getElementById("healthLatency");
  const time = document.getElementById("healthTime");
  if (!status) return;
  if (A.health.ok === true) {
    status.innerHTML = '<span class="badge s-AVAILABLE"><i></i>Online</span>';
    latency.textContent = A.health.latency + " ms";
  } else if (A.health.ok === false) {
    status.innerHTML = '<span class="badge s-CONFLICT"><i></i>Offline</span>';
    latency.textContent = "—";
  } else {
    status.textContent = "memeriksa…";
    latency.textContent = "—";
  }
  time.textContent = A.health.at ? fmtDate(A.health.at) : "—";
}

function renderHelper() {
  const base = (App.config && App.config.work_smb_base) || "belum diset (installer akan menanyakan path)";
  const label = document.getElementById("helperBase");
  if (label) label.textContent = base;
}

// Isi kolom path dari server, tapi jangan menimpa yang sedang diketik
// atau yang belum disimpan (pathsDirty).
function renderPaths() {
  if (A.pathsDirty) return;
  const config = App.config || {};
  [
    ["docBase", config.doc_smb_base],
    ["workBase", config.work_smb_base],
  ].forEach(([id, value]) => {
    const input = document.getElementById(id);
    if (!input || input === document.activeElement) return;
    input.value = value || "";
  });
}

async function savePaths() {
  const status = document.getElementById("pathStatus");
  const button = document.getElementById("savePaths");
  const doc = document.getElementById("docBase").value.trim();
  const work = document.getElementById("workBase").value.trim();
  button.disabled = true;
  status.textContent = "Menyimpan…";
  try {
    await api("api/settings", {
      method: "POST",
      body: { doc_smb_base: doc, work_smb_base: work },
    });
    App.config = await api("api/config");
    A.pathsDirty = false;
    renderHelper();
    renderPaths();
    status.textContent = "Tersimpan. Unduh ulang installer di kanan supaya PC pegawai memakai path baru.";
    toast("Path share disimpan.");
    await load(true);
  } catch (err) {
    status.textContent = "Gagal menyimpan: " + (err.message || err);
    toast("Gagal menyimpan path: " + err.message, "err");
  } finally {
    button.disabled = false;
  }
}

// Folder fisik di server: isi kolom dari setelan tersimpan, tampilkan folder
// yang benar-benar aktif, dan jangan menimpa ketikan yang belum disimpan.
function renderRoots() {
  const paths = (A.settings && A.settings.paths) || {};
  const activeDoc = document.getElementById("docRootActive");
  if (activeDoc) activeDoc.textContent = paths.doc_root || "—";
  const activeWork = document.getElementById("workRootActive");
  if (activeWork) activeWork.textContent = paths.work_root || "—";
  if (A.rootsDirty) return;
  const saved = (A.settings && A.settings.settings) || {};
  [
    ["docRootPath", saved.doc_root],
    ["workRootPath", saved.work_root],
  ].forEach(([id, value]) => {
    const input = document.getElementById(id);
    if (!input || input === document.activeElement) return;
    input.value = value || "";
  });
}

/* ------------------------------------------------------------ email SMTP */
function renderEmail() {
  if (A.emailDirty) return; // jangan timpa isian yang belum disimpan
  const saved = (A.settings && A.settings.settings) || {};
  const passwordSet = !!saved.smtp_password_set;
  const fields = [
    ["smtpHost", saved.smtp_host || ""],
    ["smtpPort", saved.smtp_port || ""],
    ["smtpUsername", saved.smtp_username || ""],
    ["smtpFrom", saved.smtp_from || ""],
  ];
  fields.forEach(([id, value]) => {
    const input = document.getElementById(id);
    if (!input || input === document.activeElement) return;
    input.value = value;
  });
  const security = document.getElementById("smtpSecurity");
  if (security && security !== document.activeElement) {
    security.value = saved.smtp_security || "starttls";
  }
  const password = document.getElementById("smtpPassword");
  if (password && password !== document.activeElement) {
    password.value = "";
    password.placeholder = passwordSet
      ? "•••••• sudah tersimpan (kosongkan bila tidak diubah)"
      : "password aplikasi SMTP";
  }
}

async function saveEmail() {
  const status = document.getElementById("emailStatus");
  const button = document.getElementById("saveEmail");
  const body = {
    smtp_host: document.getElementById("smtpHost").value.trim(),
    smtp_port: document.getElementById("smtpPort").value.trim(),
    smtp_security: document.getElementById("smtpSecurity").value,
    smtp_username: document.getElementById("smtpUsername").value.trim(),
    smtp_from: document.getElementById("smtpFrom").value.trim(),
  };
  const password = document.getElementById("smtpPassword").value;
  if (password) body.smtp_password = password;
  button.disabled = true;
  status.textContent = "Menyimpan…";
  try {
    A.settings = await api("api/settings", { method: "POST", body: body });
    A.emailDirty = false;
    renderEmail();
    status.textContent = "Konfigurasi email tersimpan." +
      (body.smtp_host ? " Notifikasi aktif." : " Notifikasi dimatikan (server SMTP kosong).");
    toast("Konfigurasi email disimpan.", "ok");
  } catch (err) {
    status.textContent = "Gagal menyimpan: " + (err.message || err);
    toast("Gagal menyimpan email: " + err.message, "err");
  } finally {
    button.disabled = false;
  }
}

async function testEmail() {
  const status = document.getElementById("emailStatus");
  const button = document.getElementById("testEmail");
  const to = document.getElementById("emailTestTo").value.trim();
  button.disabled = true;
  status.textContent = "Mengirim email tes…";
  try {
    const result = await api("api/settings/email/test", {
      method: "POST",
      body: { to: to },
    });
    status.textContent = "Email tes terkirim ke " + result.to + ".";
    toast("Email tes terkirim ke " + result.to + ".", "ok");
  } catch (err) {
    status.textContent = "Gagal kirim tes: " + (err.message || err);
    toast("Gagal kirim email tes: " + err.message, "err");
  } finally {
    button.disabled = false;
  }
}

// Hasil sinkronisasi dokumen (file yang sudah ada di folder) untuk pesan status.
function syncMessage(sync) {
  if (!sync) return "";
  if (sync.error) return " Sinkronisasi dokumen gagal: " + sync.error;
  const parts = [];
  if (sync.added) parts.push(sync.added + " dokumen didaftarkan dari isi folder.");
  if (sync.updated) parts.push(sync.updated + " dokumen lama dilengkapi departemennya.");
  if (sync.departments && sync.departments.length) {
    const names = sync.departments.slice(0, 5).map((d) => d.name);
    parts.push(sync.departments.length + " departemen dibuat dari nama folder: " +
      names.join(", ") + (sync.departments.length > names.length ? ", …" : "") + ".");
  }
  if (sync.truncated) parts.push("Pemindaian dipotong; jalankan lagi untuk sisanya.");
  if (!parts.length) return " Semua file di folder sudah terdaftar sebagai dokumen.";
  return " " + parts.join(" ");
}

async function saveRoots() {
  const status = document.getElementById("rootStatus");
  const button = document.getElementById("saveRoots");
  const doc = document.getElementById("docRootPath").value.trim();
  const work = document.getElementById("workRootPath").value.trim();
  button.disabled = true;
  status.textContent = "Menyimpan dan mendaftarkan dokumen di folder…";
  try {
    A.settings = await api("api/settings", {
      method: "POST",
      body: { doc_root: doc, work_root: work },
    });
    A.rootsDirty = false;
    renderRoots();
    const sync = A.settings.sync;
    status.textContent = "Tersimpan. Folder aktif: " + A.settings.paths.doc_root +
      " dan " + A.settings.paths.work_root + "." + syncMessage(sync);
    toast(sync && sync.added
      ? sync.added + " dokumen didaftarkan dari folder."
      : "Folder server disimpan.");
    await load(true);
  } catch (err) {
    status.textContent = "Gagal menyimpan: " + (err.message || err);
    toast("Gagal menyimpan folder: " + err.message, "err");
  } finally {
    button.disabled = false;
  }
}

// File yang ditambahkan langsung di NAS setelah folder disimpan tidak muncul
// di daftar dokumen sampai didaftarkan; tombol ini memindai folder lagi.
async function syncDocuments() {
  const status = document.getElementById("rootStatus");
  const button = document.getElementById("syncDocs");
  button.disabled = true;
  status.textContent = "Memindai folder DOC-CONTROL…";
  try {
    const result = await api("api/documents/sync", { method: "POST", body: {} });
    status.textContent = "Selesai memindai " + result.root + "." + syncMessage(result);
    toast(syncMessage(result).trim() || "Folder sudah sinkron.");
    await load(true);
  } catch (err) {
    status.textContent = "Gagal memindai folder: " + (err.message || err);
    toast("Gagal mendaftarkan dokumen: " + err.message, "err");
  } finally {
    button.disabled = false;
  }
}

/* ----------------------------------------------- pemilih folder server
   Browser tidak boleh membaca path absolut server, jadi penelusuran folder
   dilakukan lewat API (khusus ADMIN): /api/settings/browse?path=...
*/
const FolderPicker = { targetId: null, path: null, dialog: null };

function folderPickerDialog() {
  if (FolderPicker.dialog) return FolderPicker.dialog;
  const dlg = document.createElement("dialog");
  dlg.className = "folder-picker";
  dlg.innerHTML = `
    <div class="folder-picker-head">
      <div class="min-w-0">
        <h3 id="folderPickerTitle">Pilih folder</h3>
        <p class="small muted">Isi folder di server/mount NAS. Hanya folder yang ditampilkan.</p>
        <p class="small muted mb-0">Di Docker, induk volume di-mount sekali
          (<code class="mono">/volume1:/nas</code>); setelah itu semua folder di bawahnya
          bisa dipilih di sini tanpa mengubah <code class="mono">docker-compose.yml</code>.</p>
      </div>
      <span class="spacer"></span>
      <button class="btn ghost sm" type="button" data-folder-close>Tutup</button>
    </div>
    <div class="folder-picker-body">
      <div class="row">
        <input id="folderPickerPath" type="text" autocomplete="off" spellcheck="false"
               aria-label="Path folder" placeholder="/volume1">
        <button class="btn sm" type="button" data-folder-go>Buka</button>
      </div>
      <div class="folder-picker-roots" id="folderPickerRoots"></div>
      <div class="folder-picker-list" id="folderPickerList"></div>
      <p class="small muted mb-0" id="folderPickerStatus"></p>
    </div>
    <div class="folder-picker-actions">
      <span class="small muted" id="folderPickerWritable"></span>
      <span class="spacer"></span>
      <button class="btn ghost" type="button" data-folder-cancel>Batal</button>
      <button class="btn primary" type="button" data-folder-pick>Pakai folder ini</button>
    </div>`;
  dlg.addEventListener("click", (event) => {
    if (event.target === dlg) dlg.close();
    const row = event.target.closest("[data-folder-path]");
    if (row) loadPickerPath(row.getAttribute("data-folder-path"));
  });
  dlg.querySelector("[data-folder-close]").onclick = () => dlg.close();
  dlg.querySelector("[data-folder-cancel]").onclick = () => dlg.close();
  dlg.querySelector("[data-folder-go]").onclick = () => {
    loadPickerPath(dlg.querySelector("#folderPickerPath").value.trim());
  };
  dlg.querySelector("#folderPickerPath").addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    loadPickerPath(event.target.value.trim());
  });
  dlg.querySelector("[data-folder-pick]").onclick = () => {
    const input = document.getElementById(FolderPicker.targetId);
    if (!input || !FolderPicker.path) return;
    input.value = FolderPicker.path;
    A.rootsDirty = true;
    dlg.close();
    const status = document.getElementById("rootStatus");
    if (status) status.textContent = "Folder dipilih: " + FolderPicker.path +
      ". Klik Simpan folder untuk menerapkannya.";
  };
  document.body.appendChild(dlg);
  FolderPicker.dialog = dlg;
  return dlg;
}

function openFolderPicker(targetId) {
  const dlg = folderPickerDialog();
  const input = document.getElementById(targetId);
  FolderPicker.targetId = targetId;
  dlg.querySelector("#folderPickerTitle").textContent =
    targetId === "docRootPath" ? "Pilih folder DOC-CONTROL" : "Pilih folder WORK-AREA";
  const paths = (A.settings && A.settings.paths) || {};
  const fallback = targetId === "docRootPath" ? paths.doc_root : paths.work_root;
  const start = (input && input.value.trim()) || fallback || "";
  dlg.querySelector("#folderPickerList").innerHTML = "";
  dlg.querySelector("#folderPickerStatus").textContent = "";
  dlg.querySelector("#folderPickerWritable").textContent = "";
  dlg.showModal();
  loadPickerPath(start);
}

async function loadPickerPath(path) {
  const dlg = FolderPicker.dialog;
  if (!dlg) return;
  const list = dlg.querySelector("#folderPickerList");
  const status = dlg.querySelector("#folderPickerStatus");
  const previous = FolderPicker.path;
  status.textContent = "Memuat…";
  try {
    const query = path ? "?path=" + encodeURIComponent(path) : "";
    const data = await api("api/settings/browse" + query);
    FolderPicker.path = data.path;
    dlg.querySelector("#folderPickerPath").value = data.path;
    dlg.querySelector("#folderPickerWritable").textContent =
      data.writable ? "Gateway bisa menulis folder ini" : "Gateway tidak bisa menulis folder ini";
    renderPicker(data);
    status.textContent = data.truncated
      ? "Daftar dipotong; ketik path tujuan langsung bila folder tidak terlihat."
      : (data.readable ? "" : "Folder ini tidak bisa dibaca proses gateway.");
  } catch (err) {
    FolderPicker.path = previous;
    dlg.querySelector("#folderPickerPath").value = path;
    status.textContent = "Tidak bisa membuka folder: " + (err.message || err);
    toast("Gagal membuka folder: " + (err.message || err), "err");
  }
}

function renderPicker(data) {
  const dlg = FolderPicker.dialog;
  dlg.querySelector("#folderPickerRoots").innerHTML = (data.shortcuts || []).map((item) =>
    `<button class="btn sm" type="button" data-folder-path="${esc(item.path)}">${esc(item.label)}</button>`).join("");

  const rows = [];
  if (data.parent) {
    rows.push(`<button class="folder-picker-item" type="button" data-folder-path="${esc(data.parent)}" title="${esc(data.parent)}">
      <span class="folder-picker-icon">↑</span><span class="truncate">.. (naik satu folder)</span></button>`);
  }
  (data.entries || []).forEach((entry) => {
    rows.push(`<button class="folder-picker-item" type="button" data-folder-path="${esc(entry.path)}" title="${esc(entry.path)}">
      <span class="folder-picker-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path></svg></span><span class="truncate">${esc(entry.name)}</span>${entry.writable ? "" : '<span class="ro">read-only</span>'}</button>`);
  });
  if (!rows.length) {
    rows.push('<div class="folder-picker-empty">Tidak ada sub-folder di sini.</div>');
  }
  dlg.querySelector("#folderPickerList").innerHTML = rows.join("");
}

/* ------------------------------------------------------------------ tables */
function renderTypes() {
  const tbody = document.getElementById("typeRows");
  const count = document.getElementById("typeCount");
  if (!tbody) return;
  if (count) count.textContent = A.types.length + " tipe";
  if (!A.types.length) {
    tbody.innerHTML = '<tr><td colspan="5"><div class="empty">Belum ada tipe dokumen.</div></td></tr>';
    return;
  }
  tbody.innerHTML = A.types.map((t) => `
    <tr>
      <td class="mono">${esc(t.code)}</td>
      <td>${esc(t.name)}</td>
      <td class="cell-meta">${esc(t.description || "—")}</td>
      <td>${t.active ? '<span class="badge s-AVAILABLE"><i></i>aktif</span>' : '<span class="badge s-EXPIRED"><i></i>nonaktif</span>'}</td>
      <td class="right">
        <button class="btn ghost sm" type="button" data-edit-type="${t.id}">Edit</button>
        ${t.active ? `<button class="btn danger sm" type="button" data-del-type="${t.id}">Nonaktifkan</button>` : ""}
      </td>
    </tr>`).join("");
}

// Bantu isi kode/nama akun dari nama yang diketik: "Human Resources" ->
// "HUMAN_RESOURCES", "Budi Santoso" -> "budi.santoso".
function codeFromName(value) {
  return String(value || "")
    .normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
    .toUpperCase().replace(/[^A-Z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "").slice(0, 20);
}

function usernameFromName(value) {
  return String(value || "")
    .normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
    .toLowerCase().replace(/[^a-z0-9._-]+/g, ".")
    .replace(/^[._-]+|[._-]+$/g, "").slice(0, 32);
}

function openUserDialog(username) {
  const user = username ? A.users.find((u) => u.username === username) : null;
  const isEdit = !!user;
  const hasDepartment = A.departments.some((d) => d.active);
  openDialog({
    title: isEdit ? `Edit pengguna ${username}` : "Tambah pengguna",
    confirm: isEdit ? "Simpan" : "Tambah",
    fields: [
      { name: "username", label: "Username", required: true,
        value: user ? user.username : "", readonly: isEdit,
        placeholder: "nama.pengguna", autocomplete: "off",
        transform: (value) => value.toLowerCase(),
        autoFrom: isEdit ? null : { field: "display_name", derive: usernameFromName },
        pattern: "^[a-z0-9][a-z0-9._-]{2,31}$",
        patternMessage: "3-32 karakter: huruf kecil, angka, titik, garis bawah, strip.",
        duplicate: (value) => (!isEdit && A.users.some((u) => u.username === value)
          ? "Username sudah dipakai." : ""),
        hint: "Terisi otomatis dari nama; dipakai login dan tidak bisa diubah setelah dibuat." },
      { name: "display_name", label: "Nama lengkap", required: true,
        maxlength: 80, value: user ? (user.display_name || "") : "" },
      { name: "email", label: "Email", value: user ? (user.email || "") : "",
        type: "email", autocomplete: "off",
        pattern: "^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$",
        patternMessage: "Format email belum valid (contoh: nama@perusahaan.local).",
        hint: "Dipakai untuk kirim token & notifikasi persetujuan." },
      { name: "role", label: "Peran", type: "select", required: true,
        options: [
          { value: "USER", label: "USER (Pegawai)" },
          { value: "DOC_CONTROL", label: "DOC_CONTROL (Dokumen Control)" },
          { value: "ADMIN", label: "ADMIN (IT)" },
        ],
        value: user ? user.role : "USER" },
      { name: "department", label: "Departemen (wajib untuk USER)", type: "select",
        options: [{ value: "", label: hasDepartment
          ? "— tidak perlu (DC/IT) —"
          : "— belum ada departemen aktif —" }].concat(
          A.departments
            .filter((d) => d.active || (user && d.code === user.department))
            .map((d) => ({
              value: d.code,
              label: `${d.code} — ${d.name}${d.active ? "" : " (nonaktif)"}`,
            }))),
        value: user ? (user.department || "") : "",
        validate: (value, values) => {
          if (values.role !== "USER" || value) return "";
          return hasDepartment
            ? "Pilih departemen untuk peran USER."
            : "Belum ada departemen aktif. Tambahkan dulu di menu Departemen.";
        } },
      { name: "password", label: isEdit ? "Password baru (opsional)" : "Password",
        type: "password", required: !isEdit, autocomplete: "new-password",
        minlength: 8, strength: true, reveal: true,
        placeholder: isEdit ? "Kosongkan bila tidak diubah" : "Minimal 8 karakter",
        hint: "Minimal 8 karakter dan tidak sama dengan username.",
        validate: (value, values) =>
          (value && values.username &&
            value.trim().toLowerCase() === values.username.trim().toLowerCase()
            ? "Password tidak boleh sama dengan username." : "") },
      { name: "password_confirm",
        label: isEdit ? "Ulangi password baru" : "Ulangi password",
        type: "password", required: !isEdit, autocomplete: "new-password",
        reveal: true,
        matches: "password",
        matchesMessage: "Ulangi password tidak sama." },
      ...(isEdit ? [{ name: "active", label: "Aktif", type: "select", required: true,
        options: [{ value: "1", label: "Aktif" }, { value: "0", label: "Nonaktif" }],
        value: user.active ? "1" : "0" }] : []),
    ],
    onSubmit: async (values) => {
      try {
        if (isEdit) {
          await api(`api/users/${encodeURIComponent(username)}/update`, {
            method: "POST",
            body: {
              display_name: values.display_name,
              email: values.email || null,
              role: values.role,
              department: values.department || "",
              password: values.password || undefined,
              active: values.active === "1",
            },
          });
          toast("Pengguna diperbarui.", "ok");
        } else {
          await api("api/users", {
            method: "POST",
            body: {
              username: values.username,
              display_name: values.display_name,
              email: values.email || null,
              role: values.role,
              department: values.department || "",
              password: values.password,
            },
          });
          toast("Pengguna ditambahkan.", "ok");
        }
        await load();
      } catch (err) {
        toast(err.message || "Gagal.", "err");
        throw err;
      }
    },
  });
}

function renderUsers() {
  const total = A.users.length;
  const active = A.users.filter((u) => u.active).length;
  document.getElementById("userCount").textContent = `${active}/${total} aktif`;
  document.getElementById("userRows").innerHTML = A.users.map((user) => `
    <tr>
      <td class="mono">${esc(user.username)}</td>
      <td>${esc(user.display_name || "—")}</td>
      <td>${esc(user.email || "—")}</td>
      <td>${roleTag(user.role)}</td>
      <td>${user.department ? `<span class="mono">${esc(user.department)}</span>` : '<span class="muted small">semua</span>'}</td>
      <td>${user.active ? '<span class="badge s-CHECKED_IN"><i></i>Aktif</span>' : '<span class="badge s-EXPIRED"><i></i>Nonaktif</span>'}</td>
      <td class="right">
        <div class="row" style="justify-content:flex-end">
          <button class="btn ghost sm" type="button" data-edit-user="${esc(user.username)}">Edit</button>
          ${user.active
            ? `<button class="btn ghost sm" type="button" data-toggle-user="${esc(user.username)}" data-active="0">Nonaktifkan</button>`
            : `<button class="btn sm" type="button" data-toggle-user="${esc(user.username)}" data-active="1">Aktifkan</button>`}
          <button class="btn danger sm" type="button" data-del-user="${esc(user.username)}">Hapus</button>
        </div>
      </td>
    </tr>`).join("") || '<tr><td colspan="7"><div class="empty">Belum ada pengguna.</div></td></tr>';
}

function renderSessions() {
  const count = document.getElementById("sessionCount");
  if (count) count.textContent = `${A.sessions.length} sesi aktif`;
  const rows = document.getElementById("sessionRows");
  if (!rows) return;
  rows.innerHTML = A.sessions.map((session) => {
    const self = session.username === App.actor;
    const name = session.display_name
      ? `${esc(session.display_name)}<div class="mono muted small">${esc(session.username)}</div>`
      : `<span class="mono">${esc(session.username)}</span>`;
    return `
    <tr>
      <td>${name}${self ? ' <span class="badge s-CHECKED_IN"><i></i>Anda</span>' : ""}</td>
      <td>${roleTag(session.role)}</td>
      <td title="${esc(session.user_agent || "")}">${esc(session.device || "Tidak dikenal")}</td>
      <td class="mono">${esc(session.ip || "—")}</td>
      <td>${esc(fmtDate(session.created_at))}</td>
      <td>${esc(fmtDate(session.last_seen_at))}</td>
      <td>${esc(fmtDate(session.expires_at))}
        <span class="muted small">(${esc(fmtRemaining(remainingMs(session.expires_at)))})</span></td>
      <td class="right">
        <button class="btn danger sm" type="button" data-revoke-session="${esc(session.username)}">Cabut</button>
      </td>
    </tr>`;
  }).join("") ||
    '<tr><td colspan="8"><div class="empty">Tidak ada sesi login aktif.</div></td></tr>';
}

function departmentUsage(code) {
  const users = A.users.filter((u) => u.department === code).length;
  const docs = A.docs.filter((d) => d.department === code).length;
  return `${users} user · ${docs} dokumen`;
}

function renderDepartments() {
  const tbody = document.getElementById("deptRows");
  if (!tbody) return;
  const count = document.getElementById("deptCount");
  if (count) {
    count.textContent = `${A.departments.filter((d) => d.active).length} aktif`;
  }
  if (!A.departments.length) {
    tbody.innerHTML = '<tr><td colspan="5"><div class="empty">Belum ada departemen.</div></td></tr>';
    return;
  }
  tbody.innerHTML = A.departments.map((dept) => `
    <tr>
      <td class="mono">${esc(dept.code)}</td>
      <td>
        <div>${esc(dept.name)}</div>
        <div class="cell-meta mono">${esc(dept.folder || "folder mengikuti nama")}</div>
      </td>
      <td class="cell-meta">${esc(departmentUsage(dept.code))}</td>
      <td>${dept.active
        ? '<span class="badge s-CHECKED_IN"><i></i>Aktif</span>'
        : '<span class="badge s-EXPIRED"><i></i>Nonaktif</span>'}</td>
      <td class="right">
        <div class="row" style="justify-content:flex-end">
          <button class="btn ghost sm" type="button" data-edit-dept="${dept.id}">Edit</button>
          ${dept.active
            ? `<button class="btn danger sm" type="button" data-toggle-dept="${dept.id}" data-active="0">Nonaktifkan</button>`
            : `<button class="btn sm" type="button" data-toggle-dept="${dept.id}" data-active="1">Aktifkan</button>`}
        </div>
      </td>
    </tr>`).join("");
}

function openDepartmentDialog(deptId) {
  const dept = deptId ? A.departments.find((d) => d.id === deptId) : null;
  const isEdit = !!dept;
  openDialog({
    title: isEdit ? `Edit departemen ${dept.code}` : "Tambah departemen",
    desc: isEdit
      ? "Ganti kode akan memperbarui referensi di pengguna dan dokumen terkait."
      : "Kode dipakai sebagai batas akses pegawai. Folder diisi nama folder departemen di NAS (mis. FINANCE).",
    fields: [
      { name: "code", label: "Kode", required: true,
        value: dept ? dept.code : "", placeholder: "FIN",
        uppercase: true, maxlength: 20,
        pattern: "^[A-Z0-9][A-Z0-9_-]{1,19}$",
        patternMessage: "2-20 karakter: huruf, angka, garis bawah, strip.",
        autoFrom: isEdit ? null : { field: "name", derive: codeFromName },
        duplicate: (value) => (A.departments.some((d) => d.code === value &&
          (!isEdit || d.id !== deptId)) ? "Kode departemen sudah ada." : ""),
        hint: "Terisi otomatis dari nama; bisa diubah." },
      { name: "name", label: "Nama", required: true, maxlength: 80,
        value: dept ? dept.name : "", placeholder: "Finance" },
      { name: "folder", label: "Folder di DOC-CONTROL (opsional)",
        value: dept ? (dept.folder || "") : "",
        autoFrom: isEdit ? null : { field: "name", derive: (value) => value.trim().toUpperCase() },
        placeholder: "FINANCE atau 1.1. DOKUMEN PRW/FINANCE",
        hint: "Kosongkan untuk mengikuti nama folder yang sudah ada di NAS." },
      ...(isEdit ? [{ name: "active", label: "Status", type: "select",
        options: [{ value: "1", label: "Aktif" }, { value: "0", label: "Nonaktif" }],
        value: dept.active ? "1" : "0" }] : []),
    ],
    confirm: isEdit ? "Simpan" : "Tambah",
    onSubmit: async (values) => {
      try {
        if (isEdit) {
          await api(`api/departments/${deptId}/update`, {
            method: "POST",
            body: {
              code: values.code,
              name: values.name,
              folder: values.folder,
              active: values.active === "1",
            },
          });
          toast("Departemen diperbarui.", "ok");
        } else {
          await api("api/departments", {
            method: "POST",
            body: { code: values.code, name: values.name, folder: values.folder },
          });
          toast("Departemen ditambahkan.", "ok");
        }
        await load(true);
      } catch (err) {
        toast(err.message || "Gagal.", "err");
        throw err;
      }
    },
  });
}

const DOC_PAGE_SIZE = 10;

function docTypes() {
  return Array.from(new Set(A.docs.map((doc) => (doc.doc_type || "").trim())
    .filter(Boolean))).sort((a, b) => a.localeCompare(b));
}

function renderDocTypeFilter() {
  const select = document.getElementById("docTypeFilter");
  if (!select) return;
  const types = docTypes();
  const current = A.docType;
  select.innerHTML = '<option value="ALL">Semua jenis</option>' +
    types.map((type) => `<option value="${esc(type)}">${esc(type)}</option>`).join("");
  select.value = types.includes(current) ? current : "ALL";
  A.docType = select.value;
}

function filteredDocs() {
  const query = A.docQuery.toLowerCase();
  return A.docs.filter((doc) => {
    if (A.docType !== "ALL" && (doc.doc_type || "") !== A.docType) return false;
    if (!query) return true;
    return [doc.doc_code, doc.title, doc.department, doc.doc_type]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(query));
  });
}

function renderDocPager(total, pages) {
  const box = document.getElementById("docPager");
  if (!box) return;
  box.innerHTML = !total ? "" :
    `<span class="small muted">${total} dokumen · halaman ${A.docPage} dari ${pages}</span>` +
    '<span class="spacer"></span>' +
    `<button class="btn sm" type="button" data-doc-page="${A.docPage - 1}"` +
    `${A.docPage <= 1 ? " disabled" : ""}>‹ Sebelumnya</button>` +
    `<button class="btn sm" type="button" data-doc-page="${A.docPage + 1}"` +
    `${A.docPage >= pages ? " disabled" : ""}>Berikutnya ›</button>`;
}

function renderDocs() {
  renderDocTypeFilter();
  const rows = filteredDocs();
  const pages = Math.max(1, Math.ceil(rows.length / DOC_PAGE_SIZE));
  A.docPage = Math.min(Math.max(1, A.docPage), pages);
  const start = (A.docPage - 1) * DOC_PAGE_SIZE;
  const pageRows = rows.slice(start, start + DOC_PAGE_SIZE);

  document.getElementById("docRows").innerHTML = pageRows.map((doc) => `
    <tr>
      <td>
        <div class="cell-title mono">${esc(doc.doc_code)}</div>
        <div class="cell-meta">${esc(doc.title)}</div>
      </td>
      <td>${esc(doc.doc_type || "—")}</td>
      <td>${esc(doc.department || "—")}</td>
      <td>${badge(doc.status)}</td>
      <td class="mono cell-meta">${esc(shortHash(doc.hash))}</td>
      <td class="right"><button class="btn sm" type="button"
        data-preview-doc="${esc(doc.doc_code)}"
        data-preview-label="${esc(doc.title || doc.doc_code)}">Pratinjau</button></td>
    </tr>`).join("") || '<tr><td colspan="6"><div class="empty">Belum ada dokumen.</div></td></tr>';
  renderDocPager(rows.length, pages);
}

function renderRequests() {
  const rows = A.requests.filter((req) =>
    A.reqStatus === "ALL" || req.status === A.reqStatus);
  document.getElementById("reqRows").innerHTML = rows.map((req) => `
    <tr>
      <td class="mono">#${req.id}</td>
      <td>
        <div class="cell-title mono">${esc(req.doc_code)}</div>
        <div class="cell-meta">${esc(req.title)}</div>
      </td>
      <td>${personCell(req)}</td>
      <td>${badge(req.status)}</td>
      <td class="cell-meta nowrap">${esc(fmtDate(req.created_at))}</td>
      <td class="cell-meta prewrap">${req.reviewer_note ? esc(req.reviewer_note) : "—"}</td>
    </tr>`).join("") || '<tr><td colspan="6"><div class="empty">Tidak ada permintaan yang cocok.</div></td></tr>';
}

function renderUnusedTokens() {
  const tbody = document.getElementById("unusedTokenRows");
  if (!tbody) return;
  const count = document.getElementById("unusedTokenCount");
  if (count) count.textContent = A.tokens.length ? (A.tokens.length + " token") : "";
  if (!A.tokens.length) {
    tbody.innerHTML = '<tr><td colspan="6"><div class="empty">Tidak ada token yang disetujui tapi belum digunakan.</div></td></tr>';
    return;
  }
  tbody.innerHTML = A.tokens.map((t) => `
    <tr>
      <td class="mono">#${t.request_id}</td>
      <td>
        <div class="cell-title mono">${esc(t.doc_code)}</div>
        <div class="cell-meta">${esc(t.title || "")}</div>
      </td>
      <td>${personCell(t)}</td>
      <td class="mono" style="word-break:break-all">${t.token ? esc(t.token) : '<span class="muted">—</span>'}</td>
      <td class="nowrap">
        ${t.token_expires_at
          ? `<span class="countdown" data-expires="${esc(t.token_expires_at)}">—</span>` +
            `<div class="cell-meta">${esc(fmtDate(t.token_expires_at))}</div>`
          : '<span class="muted small">mulai saat redeem</span>'}
      </td>
      <td>
        ${t.token ? `<button class="btn sm" type="button" data-copy="${esc(t.token)}">Salin</button>` : "—"}
        ${badge("APPROVED")}
      </td>
    </tr>`).join("");
}

function renderCheckouts() {
  const rows = A.checkouts.filter((item) =>
    A.coStatus === "ALL" || item.status === A.coStatus);
  document.getElementById("coRows").innerHTML = rows.map((item) => {
    const expiry = item.status === "ACTIVE"
      ? `<span class="countdown" data-expires="${esc(item.expires_at)}">—</span>`
      : esc(fmtDate(item.expires_at));
    return `
      <tr>
        <td class="mono">#${item.id}</td>
        <td class="mono">${esc(item.doc_code)}</td>
        <td>${personCell(item)}</td>
        <td>${badge(item.status)}</td>
        <td class="nowrap">${expiry}</td>
        <td class="mono cell-meta truncate" style="max-width:280px" title="${esc(item.work_path)}">${esc(item.work_path)}</td>
      </tr>`;
  }).join("") || '<tr><td colspan="6"><div class="empty">Tidak ada checkout yang cocok.</div></td></tr>';
}

function renderAuditActions() {
  const select = document.getElementById("auditAction");
  const actions = Array.from(new Set(A.audit.map((row) => row.action))).sort();
  if (select.options.length - 1 === actions.length) return;
  select.innerHTML = '<option value="ALL">Semua aksi</option>' +
    actions.map((action) => `<option value="${esc(action)}">${esc(action)}</option>`).join("");
  select.value = A.auditAction;
}

function filteredAudit() {
  const actor = A.auditActor.toLowerCase();
  return A.audit.filter((row) => {
    if (A.auditAction !== "ALL" && row.action !== A.auditAction) return false;
    if (actor && !String(row.actor).toLowerCase().includes(actor)) return false;
    return true;
  });
}

function renderAudit() {
  renderAuditActions();
  const rows = filteredAudit();
  document.getElementById("auditCount").textContent = rows.length + " entri";
  document.getElementById("auditRows").innerHTML = rows.map((row) => {
    const meta = JSON.stringify(row.meta || {});
    return `<tr>
      <td class="cell-meta nowrap">${esc(fmtDate(row.created_at))}</td>
      <td>${esc(row.actor)}</td>
      <td class="mono nowrap">${esc(row.action)}</td>
      <td class="mono nowrap">${esc(row.entity)}#${esc(row.entity_id)}</td>
      <td class="mono cell-meta truncate" style="max-width:360px" title="${esc(meta)}">${esc(meta)}</td>
    </tr>`;
  }).join("") || '<tr><td colspan="5"><div class="empty">Tidak ada entri audit yang cocok.</div></td></tr>';
}

/* -------------------------------------------------------------- activities */
function expireSweep() {
  openDialog({
    title: "Jalankan expire sweep?",
    desc: "Semua sesi edit yang lewat batas waktu akan ditutup dan file kerjanya diarsipkan. " +
      "Dokumen terkait kembali tersedia. Worker menjalankan ini otomatis setiap menit.",
    fields: [],
    confirm: "Jalankan",
    onSubmit: async () => {
      const result = await api("api/maintenance/expire", { method: "POST", body: {} });
      toast("Expire sweep selesai: " + result.expired.length + " sesi ditutup.");
      await load(true);
    },
  });
}

function exportCsv() {
  const rows = filteredAudit();
  if (!rows.length) {
    toast("Tidak ada data audit untuk diekspor.", "err");
    return;
  }
  const header = ["waktu", "aktor", "aksi", "entitas", "entity_id", "meta"];
  const lines = rows.map((row) => [
    row.created_at,
    row.actor,
    row.action,
    row.entity,
    row.entity_id,
    JSON.stringify(row.meta || {}),
  ]);
  const csv = [header].concat(lines).map((cols) =>
    cols.map((value) => '"' + String(value).replace(/"/g, '""') + '"').join(",")
  ).join("\r\n");
  const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "audit-gateway-" + new Date().toISOString().slice(0, 10) + ".csv";
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  toast("Audit diekspor: " + rows.length + " entri.");
}

/* ------------------------------------------------------------------ wiring */
document.getElementById("recheckBtn").addEventListener("click", async () => {
  await checkHealth();
  toast(A.health.ok ? "Gateway online (" + A.health.latency + " ms)." : "Gateway tidak merespons.", A.health.ok ? "ok" : "err");
});

document.getElementById("savePaths").addEventListener("click", savePaths);
["docBase", "workBase"].forEach((id) => {
  const input = document.getElementById(id);
  if (input) {
    input.addEventListener("input", () => { A.pathsDirty = true; });
  }
});

document.getElementById("saveRoots").addEventListener("click", saveRoots);
document.getElementById("syncDocs").addEventListener("click", syncDocuments);
document.querySelectorAll("[data-browse-root]").forEach((button) => {
  button.addEventListener("click", () => openFolderPicker(button.getAttribute("data-browse-root")));
});
["docRootPath", "workRootPath"].forEach((id) => {
  const input = document.getElementById(id);
  if (input) {
    input.addEventListener("input", () => { A.rootsDirty = true; });
  }
});
const addUserBtn = document.getElementById("addUserBtn");
if (addUserBtn) {
  addUserBtn.addEventListener("click", () => openUserDialog());
}

const userTemplateBtn = document.getElementById("userTemplateBtn");
if (userTemplateBtn) {
  userTemplateBtn.addEventListener("click", async () => {
    try {
      const name = await downloadFromApi("api/users/template", "template-pengguna.csv");
      toast("Template diunduh: " + name, "ok");
    } catch (err) {
      toast(err.message || "Gagal mengunduh template.", "err");
    }
  });
}

const userImportBtn = document.getElementById("userImportBtn");
const userImportFile = document.getElementById("userImportFile");
if (userImportBtn && userImportFile) {
  userImportBtn.addEventListener("click", () => {
    userImportFile.value = "";
    userImportFile.click();
  });
  userImportFile.addEventListener("change", async () => {
    const file = userImportFile.files && userImportFile.files[0];
    if (!file) return;
    const status = document.getElementById("userImportStatus");
    if (file.size > 2 * 1024 * 1024) {
      if (status) status.textContent = "File CSV maksimal 2 MB.";
      toast("File CSV maksimal 2 MB.", "err");
      userImportFile.value = "";
      return;
    }
    userImportBtn.disabled = true;
    if (status) status.textContent = "Mengimpor " + file.name + "…";
    try {
      const content = await readFileBase64(file);
      const result = await api("api/users/import", {
        method: "POST",
        body: { content_base64: content },
      });
      const summary = `${result.created.length} dibuat, ${result.skipped.length} dilewati, ` +
        `${result.errors.length} gagal`;
      if (status) status.textContent = "Impor selesai: " + summary + ".";
      toast("Impor pengguna: " + summary + ".", result.errors.length ? "err" : "ok");
      if (result.created.length) await load();
      if (result.errors.length) {
        const detail = result.errors.slice(0, 3).map((item) =>
          `baris ${item.row}${item.username ? " (" + item.username + ")" : ""}: ${item.message}`).join("; ");
        toast("Gagal: " + detail, "err");
      }
    } catch (err) {
      if (status) status.textContent = "Gagal impor: " + (err.message || err);
      toast(err.message || "Gagal impor pengguna.", "err");
    } finally {
      userImportBtn.disabled = false;
      userImportFile.value = "";
    }
  });
}

const addDeptBtn = document.getElementById("addDeptBtn");
if (addDeptBtn) {
  addDeptBtn.addEventListener("click", () => openDepartmentDialog());
}
const deptRowsEl = document.getElementById("deptRows");
if (deptRowsEl) {
  deptRowsEl.addEventListener("click", async (event) => {
    const editBtn = event.target.closest("[data-edit-dept]");
    if (editBtn) {
      openDepartmentDialog(Number(editBtn.getAttribute("data-edit-dept")));
      return;
    }
    const toggleBtn = event.target.closest("[data-toggle-dept]");
    if (!toggleBtn) return;
    const dept = A.departments.find((d) => d.id === Number(toggleBtn.getAttribute("data-toggle-dept")));
    if (!dept) return;
    const active = toggleBtn.getAttribute("data-active") === "1";
    try {
      await api(`api/departments/${dept.id}/update`, {
        method: "POST",
        body: { code: dept.code, name: dept.name, active: active },
      });
      toast(active ? "Departemen diaktifkan." : "Departemen dinonaktifkan.", "ok");
      await load(true);
    } catch (err) {
      toast(err.message || "Gagal mengubah status.", "err");
    }
  });
}
const saveEmailBtn = document.getElementById("saveEmail");
if (saveEmailBtn) saveEmailBtn.addEventListener("click", saveEmail);
const testEmailBtn = document.getElementById("testEmail");
if (testEmailBtn) testEmailBtn.addEventListener("click", testEmail);
["smtpHost", "smtpPort", "smtpSecurity", "smtpUsername", "smtpPassword", "smtpFrom"]
  .forEach((id) => {
    const input = document.getElementById(id);
    if (input) {
      const dirty = () => { A.emailDirty = true; };
      input.addEventListener("input", dirty);
      input.addEventListener("change", dirty);
    }
  });

// Pilih keamanan = isi port yang lazim, tanpa menimpa port yang sudah diubah manual.
const smtpSecurityEl = document.getElementById("smtpSecurity");
if (smtpSecurityEl) {
  smtpSecurityEl.addEventListener("change", () => {
    const port = document.getElementById("smtpPort");
    if (!port) return;
    const current = port.value.trim();
    if (current && !["25", "465", "587"].includes(current)) return;
    const preset = { starttls: "587", ssl: "465", none: "25" }[smtpSecurityEl.value];
    if (preset) {
      port.value = preset;
      A.emailDirty = true;
    }
  });
}

const docSearchEl = document.getElementById("docSearch");
if (docSearchEl) {
  docSearchEl.addEventListener("input", (event) => {
    A.docQuery = event.target.value.trim();
    A.docPage = 1;
    renderDocs();
  });
}

const docTypeFilterEl = document.getElementById("docTypeFilter");
if (docTypeFilterEl) {
  docTypeFilterEl.addEventListener("change", (event) => {
    A.docType = event.target.value;
    A.docPage = 1;
    renderDocs();
  });
}

const docPagerEl = document.getElementById("docPager");
if (docPagerEl) {
  docPagerEl.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-doc-page]");
    if (!button || button.disabled) return;
    A.docPage = Number(button.getAttribute("data-doc-page"));
    renderDocs();
  });
}

const docRowsEl = document.getElementById("docRows");
if (docRowsEl) {
  docRowsEl.addEventListener("click", (event) => {
    const previewBtn = event.target.closest("button[data-preview-doc]");
    if (!previewBtn) return;
    const code = previewBtn.getAttribute("data-preview-doc");
    openPreviewFromUrl(
      "api/documents/" + encodeURIComponent(code) + "/preview",
      previewBtn.getAttribute("data-preview-label") || code);
  });
}

const sessionRowsEl = document.getElementById("sessionRows");
if (sessionRowsEl) {
  sessionRowsEl.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-revoke-session]");
    if (!button) return;
    const username = button.getAttribute("data-revoke-session");
    const self = username === App.actor;
    if (!confirm(self
      ? "Cabut sesi login Anda sendiri? Anda akan keluar dari halaman ini."
      : `Cabut sesi login ${username}? Pengguna harus login ulang.`)) return;
    try {
      await api(`api/users/${encodeURIComponent(username)}/sessions/revoke`, {
        method: "POST", body: {},
      });
      if (self) {
        localStorage.removeItem("editgw.token");
        App.token = null;
        App.actor = null;
        location.replace("login.html");
        return;
      }
      toast(`Sesi ${username} dicabut.`, "ok");
      await load(true);
    } catch (err) {
      toast(err.message || "Gagal mencabut sesi.", "err");
    }
  });
}
const sessionRefreshBtn = document.getElementById("sessionRefreshBtn");
if (sessionRefreshBtn) {
  sessionRefreshBtn.addEventListener("click", () => load(true));
}

const userRowsEl = document.getElementById("userRows");
if (userRowsEl) {
  userRowsEl.addEventListener("click", async (event) => {
    const editBtn = event.target.closest("[data-edit-user]");
    if (editBtn) { openUserDialog(editBtn.getAttribute("data-edit-user")); return; }
    const toggleBtn = event.target.closest("[data-toggle-user]");
    if (toggleBtn) {
      const username = toggleBtn.getAttribute("data-toggle-user");
      const active = toggleBtn.getAttribute("data-active") === "1";
      try {
        await api(`api/users/${encodeURIComponent(username)}/update`, {
          method: "POST",
          body: { active: active },
        });
        toast(`Status ${username} diperbarui.`, "ok");
        await load();
      } catch (err) { toast(err.message || "Gagal.", "err"); }
      return;
    }
    const delBtn = event.target.closest("[data-del-user]");
    if (delBtn) {
      const username = delBtn.getAttribute("data-del-user");
      if (!confirm(`Hapus pengguna ${username}?`)) return;
      try {
        await api(`api/users/${encodeURIComponent(username)}/delete`, { method: "POST", body: {} });
        toast(`${username} dihapus.`, "ok");
        await load();
      } catch (err) { toast(err.message || "Gagal.", "err"); }
      return;
    }
  });
}

document.getElementById("expireBtn").addEventListener("click", expireSweep);
document.getElementById("exportBtn").addEventListener("click", exportCsv);

document.getElementById("reqStatus").addEventListener("change", (event) => {
  A.reqStatus = event.target.value;
  renderRequests();
});

document.getElementById("coStatus").addEventListener("change", (event) => {
  A.coStatus = event.target.value;
  renderCheckouts();
});

document.getElementById("auditAction").addEventListener("change", (event) => {
  A.auditAction = event.target.value;
  renderAudit();
});

document.getElementById("auditActor").addEventListener("input", (event) => {
  A.auditActor = event.target.value.trim();
  renderAudit();
});

const redeemForm = document.getElementById("redeemForm");
if (redeemForm) {
  redeemForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = document.getElementById("tokenInput");
    const token = (input.value || "").trim().toUpperCase();
    if (!token) {
      toast("Isi token dulu.", "err");
      return;
    }
    try {
      const checkout = await api("api/tokens/redeem", {
        method: "POST",
        body: { token: token },
      });
      input.value = "";
      A.checkouts = [checkout].concat(A.checkouts.filter((row) => row.id !== checkout.id));
      renderCheckouts();
      renderKpis();
      toast(`Token diterima. Sesi ${checkout.doc_code} aktif sampai ${fmtDate(checkout.expires_at)}.`);
      if (App.showView) App.showView("checkout");
      await load(true);
    } catch (err) {
      toast("Redeem gagal: " + err.message, "err");
    }
  });
}

initRolePage("ADMIN", load);


const addTypeBtn = document.getElementById("addTypeBtn");
if (addTypeBtn) {
  addTypeBtn.addEventListener("click", () => {
    openDialog({
      title: "Tambah tipe dokumen",
      fields: [
        { name: "code", label: "Kode", required: true, placeholder: "SOP",
          uppercase: true,
          autoFrom: { field: "name", derive: codeFromName },
          duplicate: (value) => (A.types.some((t) => t.code === value)
            ? "Kode tipe dokumen sudah ada." : ""),
          hint: "Terisi otomatis dari nama; bisa diubah." },
        { name: "name", label: "Nama", required: true, placeholder: "SOP / Prosedur" },
        { name: "description", label: "Deskripsi", type: "textarea", rows: 2 },
      ],
      confirm: "Simpan",
      onSubmit: async (values) => {
        await api("api/document-types", {
          method: "POST",
          body: { code: values.code, name: values.name, description: values.description },
        });
        toast("Tipe dokumen ditambahkan.", "ok");
        await load(true);
      },
    });
  });
}

const typeTemplateBtn = document.getElementById("typeTemplateBtn");
if (typeTemplateBtn) {
  typeTemplateBtn.addEventListener("click", async () => {
    try {
      const name = await downloadFromApi("api/document-types/template", "template-tipe-dokumen.csv");
      toast("Template diunduh: " + name, "ok");
    } catch (err) {
      toast(err.message || "Gagal mengunduh template.", "err");
    }
  });
}

const typeImportBtn = document.getElementById("typeImportBtn");
const typeImportFile = document.getElementById("typeImportFile");
if (typeImportBtn && typeImportFile) {
  typeImportBtn.addEventListener("click", () => {
    typeImportFile.value = "";
    typeImportFile.click();
  });
  typeImportFile.addEventListener("change", async () => {
    const file = typeImportFile.files && typeImportFile.files[0];
    if (!file) return;
    const status = document.getElementById("typeImportStatus");
    if (file.size > 2 * 1024 * 1024) {
      if (status) status.textContent = "File CSV maksimal 2 MB.";
      toast("File CSV maksimal 2 MB.", "err");
      typeImportFile.value = "";
      return;
    }
    typeImportBtn.disabled = true;
    if (status) status.textContent = "Mengimpor " + file.name + "…";
    try {
      const content = await readFileBase64(file);
      const result = await api("api/document-types/import", {
        method: "POST",
        body: { content_base64: content },
      });
      const summary = `${result.created.length} dibuat, ${result.skipped.length} dilewati, ` +
        `${result.errors.length} gagal`;
      if (status) status.textContent = "Impor selesai: " + summary + ".";
      toast("Impor tipe dokumen: " + summary + ".", result.errors.length ? "err" : "ok");
      if (result.created.length) await load();
      if (result.errors.length) {
        const detail = result.errors.slice(0, 3).map((item) =>
          `baris ${item.row}${item.code ? " (" + item.code + ")" : ""}: ${item.message}`).join("; ");
        toast("Gagal: " + detail, "err");
      }
    } catch (err) {
      if (status) status.textContent = "Gagal impor: " + (err.message || err);
      toast(err.message || "Gagal impor tipe dokumen.", "err");
    } finally {
      typeImportBtn.disabled = false;
      typeImportFile.value = "";
    }
  });
}

document.getElementById("typeRows").addEventListener("click", async (event) => {
  const editBtn = event.target.closest("[data-edit-type]");
  const delBtn = event.target.closest("[data-del-type]");
  if (editBtn) {
    const id = Number(editBtn.getAttribute("data-edit-type"));
    const t = A.types.find((x) => x.id === id);
    openDialog({
      title: "Edit tipe dokumen",
      fields: [
        { name: "code", label: "Kode", required: true, value: t ? t.code : "",
          uppercase: true,
          duplicate: (value) => (A.types.some((x) => x.code === value && x.id !== id)
            ? "Kode tipe dokumen sudah ada." : "") },
        { name: "name", label: "Nama", required: true, value: t ? t.name : "" },
        { name: "description", label: "Deskripsi", type: "textarea", rows: 2, value: t ? (t.description || "") : "" },
        { name: "active", label: "Status", type: "select",
          options: [{ value: "1", label: "Aktif" }, { value: "0", label: "Nonaktif" }],
          value: t ? (t.active ? "1" : "0") : "1" },
      ],
      confirm: "Simpan",
      onSubmit: async (values) => {
        await api(`api/document-types/${id}/update`, {
          method: "POST",
          body: {
            code: values.code,
            name: values.name,
            description: values.description,
            active: values.active === "1",
          },
        });
        toast("Tipe dokumen diperbarui.", "ok");
        await load(true);
      },
    });
    return;
  }
  if (delBtn) {
    const id = Number(delBtn.getAttribute("data-del-type"));
    if (!confirm("Nonaktifkan tipe dokumen ini?")) return;
    await api(`api/document-types/${id}/delete`, { method: "POST", body: {} });
    toast("Tipe dokumen dinonaktifkan.", "ok");
    await load(true);
  }
});

/* ------------------------------------------------------------- database */
function populateDbTables() {
  const sel = document.getElementById("dbTable");
  if (!sel) return;
  sel.innerHTML = (A.dbTables || []).map((t) =>
    `<option value="${esc(t.name)}">${esc(t.name)} (${t.rows ?? "?"})</option>`).join("");
}

function renderDbResult(headId, bodyId, cols, rows) {
  const head = document.getElementById(headId);
  const body = document.getElementById(bodyId);
  if (!head || !body) return;
  const columns = (cols && cols.length) ? cols : ["—"];
  head.innerHTML = "<tr>" + columns.map((c) => `<th>${esc(c)}</th>`).join("") + "</tr>";
  if (!rows || !rows.length) {
    body.innerHTML = `<tr><td colspan="${columns.length}"><div class="empty">Tidak ada baris.</div></td></tr>`;
    return;
  }
  body.innerHTML = rows.map((r) =>
    "<tr>" + columns.map((c) =>
      `<td class="cell-meta">${esc(r[c] === null ? "NULL" : r[c])}</td>`).join("") + "</tr>").join("");
}

async function loadDbTable() {
  const sel = document.getElementById("dbTable");
  const table = sel ? sel.value : "";
  if (!table) return;
  try {
    const data = await api("api/db/tables/" + encodeURIComponent(table) + "?limit=100");
    renderDbResult("dbHead", "dbRows", data.columns, data.rows);
  } catch (err) {
    toast(err.message || "Gagal memuat tabel.", "err");
  }
}

async function runDbQuery() {
  const sql = document.getElementById("dbQuery").value;
  const status = document.getElementById("dbQueryStatus");
  const verb = (sql.trim().split(/\s+/)[0] || "").toLowerCase();
  const write = ["insert", "replace", "update", "delete"].includes(verb);
  if (write && !confirm("Jalankan query " + verb.toUpperCase() +
      " ini? Perubahan langsung tersimpan di database.")) return;
  if (status) status.textContent = "Menjalankan…";
  try {
    const data = await api("api/db/query", { method: "POST", body: { sql: sql } });
    renderDbResult("dbQHead", "dbQRows", data.columns, data.rows);
    if (write) {
      await load(true);
      toast("Query " + verb.toUpperCase() + " berhasil: " +
        (data.affected ?? 0) + " baris terpengaruh.", "ok");
      if (status) status.textContent =
        "Berhasil · " + (data.affected ?? 0) + " baris terpengaruh";
      return;
    }
    if (status) status.textContent = (data.rows ? data.rows.length : 0) + " baris";
  } catch (err) {
    if (status) status.textContent = "Gagal: " + (err.message || err);
    toast(err.message || "Gagal query.", "err");
  }
}

function readFileBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
    reader.onerror = () => reject(reader.error || new Error("File tidak bisa dibaca."));
    reader.readAsDataURL(file);
  });
}

async function downloadDbBackup(event) {
  const button = (event && event.currentTarget) || document.getElementById("dbBackupBtn");
  if (button) button.disabled = true;
  try {
    const name = await downloadFromApi("api/db/backup", "editgateway-backup.db");
    toast("Backup diunduh: " + name, "ok");
  } catch (err) {
    toast(err.message || "Gagal membuat backup.", "err");
  } finally {
    if (button) button.disabled = false;
  }
}

async function restoreDbBackup() {
  const input = document.getElementById("dbRestoreFile");
  const button = document.getElementById("dbRestoreBtn");
  const status = document.getElementById("dbRestoreStatus");
  const file = input && input.files && input.files[0];
  if (!file) return;
  if (file.size > 256 * 1024 * 1024) {
    toast("Ukuran backup maksimal 256 MB.", "err");
    return;
  }
  if (!confirm(`Restore database dari "${file.name}"?\n\n` +
      "Data saat ini akan ditimpa. Snapshot pengaman dibuat otomatis " +
      "sebelum restore.")) return;
  if (button) button.disabled = true;
  if (status) status.textContent = "Membaca file…";
  try {
    const content = await readFileBase64(file);
    if (status) status.textContent = "Memulihkan database…";
    const result = await api("api/db/restore", {
      method: "POST",
      body: { filename: file.name, content_base64: content },
    });
    toast("Restore selesai. Snapshot sebelumnya: " + result.safety_backup, "ok");
    if (status) status.textContent = "Restore selesai · memuat ulang…";
    setTimeout(() => location.reload(), 1500);
  } catch (err) {
    if (status) status.textContent = "Gagal: " + (err.message || err);
    toast(err.message || "Gagal restore database.", "err");
    if (button) button.disabled = false;
  }
}

const dbLoadBtn = document.getElementById("dbLoadBtn");
if (dbLoadBtn) dbLoadBtn.addEventListener("click", loadDbTable);
const dbTableSel = document.getElementById("dbTable");
if (dbTableSel) dbTableSel.addEventListener("change", loadDbTable);
const dbRunBtn = document.getElementById("dbRunBtn");
if (dbRunBtn) dbRunBtn.addEventListener("click", runDbQuery);
document.querySelectorAll("[data-db-backup]").forEach((button) =>
  button.addEventListener("click", downloadDbBackup));
const dbRestoreFile = document.getElementById("dbRestoreFile");
if (dbRestoreFile) dbRestoreFile.addEventListener("change", () => {
  const button = document.getElementById("dbRestoreBtn");
  const status = document.getElementById("dbRestoreStatus");
  const file = dbRestoreFile.files && dbRestoreFile.files[0];
  if (button) button.disabled = !file;
  if (status) status.textContent = file ? file.name : "";
});
const dbRestoreBtn = document.getElementById("dbRestoreBtn");
if (dbRestoreBtn) dbRestoreBtn.addEventListener("click", restoreDbBackup);
