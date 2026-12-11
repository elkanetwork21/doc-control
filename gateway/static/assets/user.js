/* Halaman pegawai: dokumen, sesi edit, redeem token, riwayat permintaan. */

"use strict";

const U = {
  docs: [],
  abolishes: [],
  requests: [],
  checkouts: [],
  filter: "ALL",
  query: "",
  types: [],
  uploads: [],
  view: "list",
  tree: null,
  expanded: new Set(),
  collapsed: new Set(),
  page: 1,
};

const ACTIVE_REQUEST_STATUS = ["PENDING", "APPROVED"];
const DOC_PAGE_SIZE = 10;

async function load(quiet) {
  try {
    const [documents, requests, abolishes, checkouts, types, uploads, config] = await Promise.all([
      api("api/documents"),
      api("api/requests?scope=mine"),
      api("api/abolish-requests?scope=mine").catch(() => ({ requests: [] })),
      api("api/checkouts?scope=mine"),
      api("api/document-types"),
      api("api/new-documents?scope=mine"),
      api("api/config").catch(() => null),
    ]);
    U.docs = documents.documents || [];
    U.abolishes = abolishes.requests || [];
    U.requests = requests.requests || [];
    U.checkouts = checkouts.checkouts || [];
    U.types = types.document_types || [];
    U.uploads = uploads.requests || [];
    if (config && typeof config === "object") App.config = config;
    U.tree = null; // status dokumen bisa berubah; muat ulang saat tampilan folder
    render();
  } catch (err) {
    if (!quiet) toast("Gagal memuat data: " + err.message, "err");
  }
}

function render() {
  renderKpis();
  renderDocs();
  renderDocView();
  renderSessions();
  renderHistory();
  renderUploadForm();
  renderUploads();
  renderAccount();
  updateCountdowns();
}

/* ------------------------------------------------------------------ akun */
function renderAccount() {
  const me = (App.users && App.users[0]) || {};
  const set = (id, value) => {
    const el = document.getElementById(id);
    if (el) el.textContent = value;
  };
  set("accUsername", me.username || "—");
  set("accName", me.display_name || "—");
  set("accDepartment", me.department || "—");
  set("accRole", me.role ? (ROLE_LABEL[me.role] || me.role) : "—");
  set("accScope", me.role === "USER"
    ? (me.department ? "Dokumen departemen " + me.department : "Belum ada departemen — hubungi IT")
    : "Semua departemen");

  const hint = document.getElementById("docScopeHint");
  if (hint) {
    hint.textContent = me.role === "USER" && me.department
      ? "read-only · hanya departemen " + me.department
      : "read-only untuk pegawai";
  }
}

/* -------------------------------------------------------------------- KPI */
function renderKpis() {
  const available = U.docs.filter((doc) => doc.status === "AVAILABLE").length;
  const activeRequests = U.requests.filter((req) => ACTIVE_REQUEST_STATUS.includes(req.status));
  const activeSessions = U.checkouts.filter((item) => item.status === "ACTIVE");
  const soonest = activeSessions
    .map((item) => remainingMs(item.expires_at))
    .filter((ms) => ms !== null)
    .sort((a, b) => a - b)[0];

  let sessionSub = "tidak ada sesi berjalan";
  if (activeSessions.length && soonest !== undefined) {
    sessionSub = "sesi terdekat berakhir dalam " + fmtRemaining(soonest);
  }

  document.getElementById("kpis").innerHTML =
    kpi("Dokumen tersedia", available, "dari " + U.docs.length + " dokumen") +
    kpi("Permintaan aktif", activeRequests.length, "menunggu atau siap redeem") +
    kpi("Sesi edit", activeSessions.length, sessionSub);
}

/* ------------------------------------------------------------------ docs */
function renderDocs() {
  const counts = {
    ALL: U.docs.length,
    AVAILABLE: U.docs.filter((doc) => doc.status === "AVAILABLE").length,
    CHECKED_OUT: U.docs.filter((doc) => doc.status === "CHECKED_OUT").length,
  };
  document.getElementById("cAll").textContent = counts.ALL;
  document.getElementById("cAvailable").textContent = counts.AVAILABLE;
  document.getElementById("cLocked").textContent = counts.CHECKED_OUT;

  const query = U.query.toLowerCase();
  const rows = U.docs.filter((doc) => {
    if (U.filter !== "ALL" && doc.status !== U.filter) return false;
    if (!query) return true;
    return [doc.doc_code, doc.title, doc.department, doc.doc_type]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(query));
  });

  const pages = Math.max(1, Math.ceil(rows.length / DOC_PAGE_SIZE));
  U.page = Math.min(Math.max(1, U.page), pages);
  const start = (U.page - 1) * DOC_PAGE_SIZE;
  const pageRows = rows.slice(start, start + DOC_PAGE_SIZE);

  renderDocPager(rows.length, pages);

  const tbody = document.getElementById("docRows");
  if (!pageRows.length) {
    tbody.innerHTML = '<tr><td colspan="4"><div class="empty">Tidak ada dokumen yang cocok.</div></td></tr>';
    return;
  }

  tbody.innerHTML = pageRows.map((doc) => {
    const action = `<div class="toolbar justify-end">` +
      `<button class="btn sm" type="button" data-preview-doc="${esc(doc.doc_code)}">Pratinjau</button>` +
      (doc.status === "AVAILABLE"
        ? `<button class="btn primary sm" type="button" data-request="${esc(doc.doc_code)}">Minta edit</button>`
        : '<span class="muted small">menunggu selesai</span>') +
      (doc.status === "AVAILABLE"
        ? `<button class="btn danger sm" type="button" data-abolish="${esc(doc.doc_code)}">Ajukan abolish</button>`
        : "") +
      "</div>";
    return "<tr>" +
      `<td><div class="cell-title mono">${esc(doc.doc_code)} ${recencyBadge(doc)}</div>` +
      `<div class="cell-meta">${esc(doc.title)}</div></td>` +
      `<td class="hidden sm:table-cell">${esc(doc.department || "—")}</td>` +
      `<td>${badge(doc.status)}</td>` +
      `<td class="right">${action}</td>` +
      "</tr>";
  }).join("");
}

function renderDocPager(total, pages) {
  const box = document.getElementById("docPager");
  if (!box) return;
  if (!total) {
    box.innerHTML = "";
    return;
  }
  box.innerHTML =
    `<span class="small muted">${total} dokumen · halaman ${U.page} dari ${pages}</span>` +
    '<span class="spacer"></span>' +
    `<button class="btn sm" type="button" data-doc-page="${U.page - 1}"` +
    `${U.page <= 1 ? " disabled" : ""}>‹ Sebelumnya</button>` +
    `<button class="btn sm" type="button" data-doc-page="${U.page + 1}"` +
    `${U.page >= pages ? " disabled" : ""}>Berikutnya ›</button>`;
}

/* ------------------------------------------- tampilan folder (seperti NAS)
   Daftar dokumen di atas hanya berisi file terdaftar. Tampilan folder memakai
   /api/document-tree supaya susunan folder di NAS ikut terlihat; pegawai
   hanya menerima folder departemennya sendiri dari server.
*/
function renderDocView() {
  const view = U.view || "list";
  document.querySelectorAll("#docViews button").forEach((btn) => {
    btn.classList.toggle("is-on", btn.getAttribute("data-doc-view") === view);
  });
  const table = document.getElementById("docTableWrap");
  if (table) table.classList.toggle("hidden", view !== "list");
  const pager = document.getElementById("docPager");
  if (pager) pager.classList.toggle("hidden", view !== "list");
  const tree = document.getElementById("docTree");
  if (tree) tree.classList.toggle("hidden", view !== "folder");
  if (view === "folder") loadTree();
}

async function loadTree(force) {
  const box = document.getElementById("docTree");
  if (!box) return;
  if (U.tree && !force) { renderTree(); return; }
  box.innerHTML = '<div class="empty">Memuat folder…</div>';
  try {
    U.tree = await api("api/document-tree");
    renderTree();
  } catch (err) {
    box.innerHTML = '<div class="empty">Gagal memuat folder: ' +
      esc(err.message || err) + "</div>";
  }
}

function renderTree() {
  const box = document.getElementById("docTree");
  if (!box) return;
  if (!U.tree) { box.innerHTML = '<div class="empty">Memuat folder…</div>'; return; }
  const children = (U.tree.children || []).map((child) =>
    renderTreeNode(child, child.name)).join("");
  const rootName = U.tree.name || "Dokumen";
  box.innerHTML = `<div class="ft-node" data-path="">` +
    `<div class="ft-folder ft-row"><span class="ft-icon">${folderIcon}</span>` +
    `<span>${esc(rootName)}</span>` +
    `<span class="ft-meta">${(U.tree.children || []).length} item</span></div>` +
    `<div class="ft-children">${children || '<div class="muted small">Folder masih kosong.</div>'}</div>` +
    "</div>";
}

const folderIcon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 8a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path></svg>';
const fileIcon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"></path><path d="M14 3v5h5"></path></svg>';

function fmtSize(bytes) {
  if (bytes === undefined || bytes === null) return "";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(1) + " MB";
}

// Rantai folder dari DOC-CONTROL menuju folder departemen (satu folder di
// dalam satu folder) langsung terbuka, jadi struktur NAS kelihatan tanpa
// harus mengklik folder satu per satu. Folder lain tetap tertutup.
function isNodeOpen(node, path) {
  if (U.collapsed.has(path)) return false;
  if (U.expanded.has(path)) return true;
  if (node.open) return true; // folder departemen dari server
  const kids = node.children || [];
  return kids.length === 1 && kids[0].type === "folder";
}

function renderTreeNode(node, path) {
  if (node.type === "file") {
    let actions;
    if (node.doc_code) {
      actions = `<span class="ft-actions">` +
        `<button class="btn link" type="button" data-preview-doc="${esc(node.doc_code)}">Pratinjau</button>` +
        (node.status === "AVAILABLE"
          ? `<button class="btn link" type="button" data-request="${esc(node.doc_code)}">Minta edit</button>`
          : badge(node.status)) + `</span>`;
    } else {
      actions = '<span class="ft-actions"><span class="ft-meta">belum terdaftar</span></span>';
    }
    const meta = `<span class="ft-meta">` +
      (node.doc_code ? esc(node.doc_code) + " · " : "") +
      `${esc(fmtSize(node.size))}</span>`;
    return `<div class="ft-file"><div class="ft-row"><span class="ft-icon">${fileIcon}</span>` +
      `<span>${esc(node.name)}</span>${recencyBadge(node)}${meta}${actions}</div></div>`;
  }
  const expanded = isNodeOpen(node, path);
  const childrenHtml = (node.children || []).map((child) =>
    renderTreeNode(child, path + "/" + child.name)).join("");
  const chevron = '<svg class="' + (expanded ? "is-open" : "") + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 6 6 6-6 6"></path></svg>';
  return `<div class="ft-node" data-path="${esc(path)}">` +
    `<div class="ft-folder ft-row" data-user-toggle="${esc(path)}">` +
    `<span class="ft-toggle">${chevron}</span>` +
    `<span class="ft-icon">${folderIcon}</span><span>${esc(node.name)}</span>` +
    `<span class="ft-meta">${(node.children || []).length} item</span></div>` +
    (expanded ? `<div class="ft-children">${childrenHtml || '<div class="muted small">kosong</div>'}</div>` : "") +
    "</div>";
}

function requestEdit(docCode) {
  const doc = U.docs.find((item) => item.doc_code === docCode);
  if (!doc) return;
  const duplicate = U.requests.find((req) =>
    req.doc_code === docCode && ACTIVE_REQUEST_STATUS.includes(req.status));
  if (duplicate) {
    toast(`Sudah ada permintaan aktif (#${duplicate.id}) untuk ${docCode}.`, "err");
    return;
  }

  openDialog({
    title: "Minta akses edit",
    desc: `<strong>${esc(doc.doc_code)}</strong> — ${esc(doc.title)}<br>` +
      '<span class="muted">Dokumen tidak diubah izinnya; Anda nanti mengerjakan salinan di work area.</span>',
    fields: [
      {
        name: "reason",
        label: "Alasan revisi",
        type: "textarea",
        required: true,
        minlength: 5,
        maxlength: 500,
        placeholder: "Contoh: update prosedur penerimaan barang",
        hint: "Tulis singkat apa yang akan diubah; alasan ini dibaca Dokumen Control.",
      },
      {
        name: "duration_hours",
        label: "Durasi sesi edit",
        type: "select",
        value: "4",
        options: [1, 2, 4, 8, 12, 24, 48].map((hours) => ({
          value: hours,
          label: hours + " jam",
        })),
        hint: "Waktu mulai dihitung saat token di-redeem, bukan saat disetujui.",
      },
    ],
    confirm: "Kirim permintaan",
    onSubmit: async (values) => {
      const created = await api("api/requests", {
        method: "POST",
        body: {
          doc_code: docCode,
          reason: values.reason,
          duration_hours: Number(values.duration_hours),
        },
      });
      toast(`Permintaan #${created.id} terkirim. Menunggu persetujuan Dokumen Control.`);
      await load(true);
    },
  });
}

/* --------------------------------------------------------------- abolish */
function requestAbolish(docCode) {
  const doc = U.docs.find((item) => item.doc_code === docCode);
  if (!doc) return;
  const duplicate = (U.abolishes || []).find((req) =>
    req.doc_code === docCode && req.status === "PENDING");
  if (duplicate) {
    toast(`Sudah ada pengajuan abolish aktif (#${duplicate.id}) untuk ${docCode}.`, "err");
    return;
  }
  openDialog({
    title: "Ajukan abolish dokumen",
    desc: `<strong>${esc(doc.doc_code)}</strong> — ${esc(doc.title)}<br>` +
      '<span class="muted">Dokumen tidak dihapus permanen. Bila disetujui Dokumen Control, ' +
      "file dipindah ke arsip (soft delete) dan bisa di-restore bila dibutuhkan kembali.</span>",
    fields: [
      {
        name: "reason",
        label: "Alasan abolish",
        type: "textarea",
        required: true,
        minlength: 5,
        maxlength: 500,
        placeholder: "Contoh: dokumen sudah diganti SOP baru per 1 Januari",
        hint: "Alasan ini dibaca Dokumen Control sebelum menyetujui.",
      },
    ],
    confirm: "Ajukan abolish",
    danger: true,
    onSubmit: async (values) => {
      const created = await api("api/abolish-requests", {
        method: "POST",
        body: { doc_code: docCode, reason: values.reason },
      });
      toast(`Pengajuan abolish #${created.id} terkirim. Menunggu persetujuan Dokumen Control.`);
      await load(true);
    },
  });
}

/* --------------------------------------------------------------- sessions */
function renderSessions() {
  const active = U.checkouts.filter((item) => item.status === "ACTIVE");
  const box = document.getElementById("sessions");
  if (!active.length) {
    box.innerHTML = `<div class="empty"><strong>Belum ada sesi edit</strong>` +
      "Redeem token di panel sebelah untuk membuka file salinan beserta sisa waktunya." +
      "<div class=\"mt-2\"><a class=\"btn sm\" href=\"#dokumen\">Lihat dokumen</a></div></div>";
    return;
  }

  box.innerHTML = active.map((item) => {
    const smb = smbFullPath(item.work_path);
    const pathBlock = smb
      ? `<div class="session-path">
           <span class="path-code">${esc(smb)}</span>
           <a class="btn link" href="${esc(editGwLink(smb))}" data-open-file>Buka file</a>
           <button class="btn link" type="button" data-copy="${esc(smb)}">salin path</button>
         </div>`
      : `<div class="session-path">
           <span class="path-code">${esc(item.work_path)}</span>
           <button class="btn link" type="button" data-copy="${esc(item.work_path)}">salin path</button>
           <span class="muted small">path SMB belum diatur (--smb-base)</span>
         </div>`;
    return `
    <div class="session">
      <div class="session-main">
        <div class="row-between">
          <strong class="mono">${esc(item.doc_code)}</strong>
          ${badge(item.status)}
        </div>
        <div class="cell-meta">${esc(item.title)}</div>
        <div class="small">Sisa waktu <span class="countdown" data-expires="${esc(item.expires_at)}">—</span></div>
        ${pathBlock}
      </div>
      <div class="session-actions">
        <button class="btn primary sm" type="button" data-submit="${item.id}">Submit</button>
        <button class="btn danger sm" type="button" data-cancel="${item.id}">Batalkan</button>
      </div>
    </div>`;
  }).join("") +
    '<p class="muted small" style="margin-top:10px">' +
    "Klik <strong>Buka file</strong> untuk membuka langsung di Word/Excel; Ctrl+S tersimpan ke salinan ini. " +
    "Setelah selesai, klik Submit. Kalau tombol tidak bereaksi, minta IT memasang " +
    "<span class=\"mono\">install-editgw.ps1</span> sekali di PC ini.</p>";
}

function submitCheckout(id) {
  const item = U.checkouts.find((row) => row.id === id);
  openDialog({
    title: "Submit hasil edit",
    desc: `File <span class="mono">${esc(item ? item.doc_code : "#" + id)}</span> akan ditulis kembali ` +
      "ke DOC-CONTROL dan sesi edit langsung ditutup. Pastikan file sudah disimpan.",
    fields: [
      {
        name: "note",
        label: "Catatan perubahan (opsional)",
        type: "textarea",
        rows: 2,
        placeholder: "Contoh: perbaikan langkah 3 & 4",
      },
    ],
    confirm: "Submit sekarang",
    onSubmit: async (values) => {
      const result = await api(`api/checkouts/${id}/submit`, {
        method: "POST",
        body: { note: values.note },
      });
      toast(`Submit berhasil untuk ${result.doc_code}. Dokumen kembali tersedia.`);
      await load(true);
    },
  });
}

function cancelCheckout(id) {
  openDialog({
    title: "Batalkan sesi edit?",
    desc: "File kerja akan diarsipkan dan tidak ditulis ke dokumen. Dokumen kembali tersedia untuk permintaan lain.",
    fields: [],
    confirm: "Ya, batalkan",
    danger: true,
    onSubmit: async () => {
      await api(`api/checkouts/${id}/cancel`, { method: "POST", body: {} });
      toast("Sesi edit dibatalkan.");
      await load(true);
    },
  });
}

/* ---------------------------------------------------------------- redeem */
const TOKEN_FORMAT = /^DC-[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$/;

// Rapikan token sambil diketik/ditempel: huruf besar, hanya A-Z/0-9, dan
// otomatis disisipi strip sesuai format DC-XXXX-XXXX-XXXX.
function formatToken(raw) {
  let clean = String(raw || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
  if (clean.startsWith("DC")) clean = clean.slice(2);
  const groups = [];
  for (let i = 0; i < clean.length && groups.length < 3; i += 4) {
    groups.push(clean.slice(i, i + 4));
  }
  return "DC-" + groups.join("-");
}

const tokenField = document.getElementById("tokenInput");
if (tokenField) {
  // maxlength hanya memotong paste mentah; format ulang sesudahnya supaya
  // strip yang disisipkan formatter tidak mengurangi isi yang tertempel.
  tokenField.addEventListener("paste", (event) => {
    const text = (event.clipboardData || window.clipboardData).getData("text");
    if (!text) return;
    event.preventDefault();
    tokenField.value = formatToken(text);
  });
  tokenField.addEventListener("input", () => {
    const formatted = formatToken(tokenField.value);
    if (formatted !== tokenField.value) tokenField.value = formatted;
  });
}

document.getElementById("redeemForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = document.getElementById("tokenInput");
  const token = (input.value || "").trim().toUpperCase();
  if (!token) {
    toast("Isi token dulu.", "err");
    input.focus();
    return;
  }
  if (!TOKEN_FORMAT.test(token)) {
    toast("Format token belum lengkap. Contoh: DC-ABCD-EFGH-JKLM.", "err");
    input.focus();
    return;
  }
  try {
    const checkout = await api("api/tokens/redeem", {
      method: "POST",
      body: { token: token },
    });
    input.value = "";
    // Tampilkan sesi barunya langsung, tanpa menunggu reload berikutnya.
    U.checkouts = [checkout].concat(U.checkouts.filter((row) => row.id !== checkout.id));
    renderSessions();
    renderKpis();
    toast(`Token diterima. Sesi ${checkout.doc_code} aktif sampai ${fmtDate(checkout.expires_at)}.`);
    if (App.showView) App.showView("sesi");
    await load(true);
  } catch (err) {
    toast("Redeem gagal: " + err.message, "err");
  }
});

/* ------------------------------------------------------------- uploads */
const UPLOAD_LIMIT = 20 * 1024 * 1024;
const Upload = { file: null, titleEdited: false, busy: false };

function renderUploadForm() {
  const sel = document.getElementById("uploadType");
  if (!sel) return;
  const hint = document.getElementById("uploadTypeHint");
  const current = sel.value;
  if (!U.types.length) {
    sel.innerHTML = '<option value="">Belum ada tipe dokumen</option>';
    if (hint) {
      hint.textContent = "Minta IT menambahkan tipe dokumen di halaman " +
        "Administrator sebelum mengunggah.";
      hint.hidden = false;
    }
    syncUploadSubmit();
    return;
  }
  if (hint) hint.hidden = true;
  sel.innerHTML = '<option value="" disabled selected>Pilih tipe dokumen…</option>' +
    U.types.map((t) =>
      `<option value="${esc(t.id)}">${esc(t.code)} — ${esc(t.name)}</option>`).join("");
  // Satu tipe = tidak perlu memilih; langsung dipakai.
  if (U.types.length === 1) sel.value = String(U.types[0].id);
  else if (current) sel.value = current;
  syncUploadSubmit();
}

function renderUploads() {
  const box = document.getElementById("uploadList");
  if (!box) return;
  const countEl = document.getElementById("uploadCount");
  if (countEl) countEl.textContent = U.uploads.length ? U.uploads.length + " permintaan" : "";
  if (!U.uploads.length) {
    box.innerHTML = '<div class="empty"><strong>Belum ada unggahan</strong>' +
      "File yang Anda unggah akan tampil di sini beserta hasil tinjauan.</div>";
    return;
  }
  box.innerHTML = '<div class="table-wrap"><table><thead><tr><th>File</th><th>Tipe</th><th>Status</th><th>Hasil</th><th class="right">Aksi</th></tr></thead><tbody>' +
    U.uploads.map((u) => {
      const type = u.doc_type ? esc(u.doc_type.code) : "—";
      const result = u.status === "APPROVED"
        ? `<span class="mono">${esc(u.doc_code)}</span> <span class="muted small">(${esc(u.department)})</span>`
        : (u.status === "REJECTED" ? esc(u.reviewer_note || "ditolak") : "menunggu tinjauan");
      const scan = u.scan || {};
      const scanInfo = scan.status === "CLEAN"
        ? `<div class="cell-meta">Pemindaian ${esc(scan.engine || "ClamAV")}: bersih</div>`
        : (scan.status === "SKIPPED" || scan.status === "UNAVAILABLE"
          ? '<div class="cell-meta">Belum dipindai antivirus</div>' : "");
      const action = u.status === "PENDING"
        ? `<button class="btn sm" type="button" data-preview-upload="${u.id}">Pratinjau</button>`
        : (u.doc_code
          ? `<button class="btn sm" type="button" data-preview-doc="${esc(u.doc_code)}">Pratinjau</button>`
          : '<span class="muted small">—</span>');
      return `<tr><td><div class="cell-title">${esc(u.title || u.original_filename)}</div>` +
        `<div class="cell-meta">${esc(u.original_filename)}</div></td>` +
        `<td>${type}</td><td>${badge(u.status)}</td>` +
        `<td>${result}${scanInfo}</td><td class="right">${action}</td></tr>`;
    }).join("") + '</tbody></table></div>';
}

function prettyBytes(bytes) {
  if (typeof bytes !== "number" || Number.isNaN(bytes)) return "—";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + " KB";
  return (bytes / (1024 * 1024)).toFixed(1).replace(".0", "") + " MB";
}

function fileExt(name) {
  const match = String(name || "").match(/\.([A-Za-z0-9]+)$/);
  return match ? match[1].toUpperCase() : "FILE";
}

function titleFromFilename(name) {
  const base = String(name || "")
    .replace(/\.[^.]+$/, "")
    .replace(/[_]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!base) return "";
  return base.charAt(0).toUpperCase() + base.slice(1);
}

function syncUploadSubmit() {
  const submit = document.getElementById("uploadSubmit");
  if (!submit) return;
  const typeEl = document.getElementById("uploadType");
  const file = Upload.file;
  const ready = !!file && file.size <= UPLOAD_LIMIT && !!(typeEl && typeEl.value);
  submit.disabled = Upload.busy || !ready;
}

function setUploadFile(file) {
  Upload.file = file || null;
  const info = document.getElementById("uploadFileInfo");
  const title = document.getElementById("uploadTitle");
  if (info) info.classList.toggle("hide", !file);
  if (!file) {
    if (title && !Upload.titleEdited) title.value = "";
    syncUploadSubmit();
    return;
  }
  const ext = fileExt(file.name);
  const tooBig = file.size > UPLOAD_LIMIT;
  const extEl = document.getElementById("uploadFileExt");
  const nameEl = document.getElementById("uploadFileName");
  const metaEl = document.getElementById("uploadFileMeta");
  if (extEl) extEl.textContent = ext;
  if (nameEl) nameEl.textContent = file.name;
  if (metaEl) {
    metaEl.textContent = tooBig
      ? prettyBytes(file.size) + " · melebihi batas 20 MB"
      : prettyBytes(file.size) + " · siap diunggah";
    metaEl.classList.toggle("text-rose-600", tooBig);
  }
  if (title && !Upload.titleEdited) title.value = titleFromFilename(file.name);
  syncUploadSubmit();
}

function resetUploadForm() {
  const form = document.getElementById("uploadForm");
  const fileInput = document.getElementById("uploadFile");
  if (form) form.reset();
  if (fileInput) fileInput.value = "";
  Upload.titleEdited = false;
  setUploadFile(null);
}

async function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result || "");
      const idx = result.indexOf(",");
      resolve(idx >= 0 ? result.slice(idx + 1) : result);
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("uploadForm");
  if (!form) return;

  const drop = document.getElementById("uploadDrop");
  const fileInput = document.getElementById("uploadFile");
  const titleInput = document.getElementById("uploadTitle");
  const clearBtn = document.getElementById("uploadFileClear");
  const previewBtn = document.getElementById("uploadPreview");

  if (fileInput) {
    fileInput.addEventListener("change", () => {
      setUploadFile(fileInput.files && fileInput.files[0]);
    });
  }

  if (drop && fileInput) {
    drop.addEventListener("click", (event) => {
      if (event.target === fileInput) return;
      fileInput.click();
    });
    drop.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        fileInput.click();
      }
    });
    ["dragenter", "dragover"].forEach((name) => {
      drop.addEventListener(name, (event) => {
        event.preventDefault();
        drop.classList.add("is-drag");
      });
    });
    ["dragleave", "dragend"].forEach((name) => {
      drop.addEventListener(name, () => drop.classList.remove("is-drag"));
    });
    drop.addEventListener("drop", (event) => {
      event.preventDefault();
      drop.classList.remove("is-drag");
      const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
      if (file) setUploadFile(file);
    });
  }

  if (previewBtn) {
    previewBtn.addEventListener("click", () => {
      if (Upload.file) openPreviewFromFile(Upload.file);
    });
  }

  if (clearBtn && fileInput) {
    clearBtn.addEventListener("click", () => {
      fileInput.value = "";
      setUploadFile(null);
      fileInput.click();
    });
  }

  if (titleInput) {
    titleInput.addEventListener("input", () => {
      Upload.titleEdited = titleInput.value.trim().length > 0;
    });
  }

  const typeSelect = document.getElementById("uploadType");
  if (typeSelect) typeSelect.addEventListener("change", syncUploadSubmit);

  setUploadFile(null);

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const file = Upload.file;
    if (!file) { toast("Tarik atau pilih file dulu.", "err"); return; }
    if (file.size > UPLOAD_LIMIT) { toast("File melebihi batas 20 MB.", "err"); return; }
    const typeValue = document.getElementById("uploadType").value;
    if (!typeValue) { toast("Pilih tipe dokumen dulu.", "err"); return; }

    const submit = document.getElementById("uploadSubmit");
    Upload.busy = true;
    if (submit) { submit.disabled = true; submit.textContent = "Mengunggah & memindai…"; }
    try {
      const b64 = await fileToBase64(file);
      await api("api/documents/upload", {
        method: "POST",
        body: {
          filename: file.name,
          content_base64: b64,
          doc_type_id: Number(typeValue),
          title: document.getElementById("uploadTitle").value.trim() || titleFromFilename(file.name),
          reason: document.getElementById("uploadReason").value.trim(),
        },
      });
      toast("Unggahan dikirim, menunggu persetujuan Dokumen Control.", "ok");
      resetUploadForm();
      await load(true);
    } catch (err) {
      toast(err.message || "Gagal mengunggah.", "err");
    } finally {
      Upload.busy = false;
      if (submit) submit.textContent = "Unggah untuk persetujuan";
      syncUploadSubmit();
    }
  });
});

/* --------------------------------------------------------------- history */
function dotForStatus(status) {
  if (["CHECKED_IN", "SUBMITTED"].includes(status)) return "ok";
  if (["PENDING", "APPROVED"].includes(status)) return "warn";
  if (["REJECTED", "CONFLICT", "EXPIRED", "CANCELLED"].includes(status)) return "err";
  return "brand";
}

function renderHistory() {
  const box = document.getElementById("requestHistory");
  if (!U.requests.length && !(U.abolishes || []).length) {
    box.innerHTML = `<div class="empty"><strong>Belum ada permintaan</strong>` +
      "Mulai dari tombol <em>Minta edit</em> pada daftar dokumen, atau unggah dokumen baru lewat menu <em>Unggah baru</em>.</div>";
    return;
  }

  box.innerHTML = '<div class="timeline">' + U.requests.map((req) => {
    if (req.kind === "upload") {
      const label = req.doc_code && req.doc_code !== "—"
        ? `<strong class="mono">${esc(req.doc_code)}</strong>`
        : "<strong>Dokumen baru</strong>";
      return `
    <div class="tl-item">
      <div class="tl-rail"><span class="tl-dot ${dotForStatus(req.status)}"></span></div>
      <div class="tl-body">
        <div class="row-between">
          <div>${label} ${recencyBadge(req)}
            <span class="cell-meta">${esc(req.title)}</span></div>
          ${badge(req.status)}
        </div>
        <div class="cell-meta">
          Unggahan #${req.id} · ${esc(fmtDate(req.created_at))} · ${esc(req.filename || "")}
        </div>
        ${req.reason ? `<div class="small prewrap" style="margin-top:3px">“${esc(req.reason)}”</div>` : ""}
        ${req.reviewer_note ? `<div class="small muted" style="margin-top:2px">Catatan reviewer: ${esc(req.reviewer_note)}</div>` : ""}
        ${req.status === "APPROVED" ? '<div class="callout ok" style="margin-top:6px">Unggahan disetujui dan sudah menjadi dokumen resmi.</div>' : ""}
        ${req.status === "PENDING" ? '<div class="callout" style="margin-top:6px">Menunggu tinjauan Dokumen Control.</div>' : ""}
      </div>
    </div>`;
    }
    return `
    <div class="tl-item">
      <div class="tl-rail"><span class="tl-dot ${dotForStatus(req.status)}"></span></div>
      <div class="tl-body">
        <div class="row-between">
          <div><strong class="mono">${esc(req.doc_code)}</strong>
            <span class="cell-meta">${esc(req.title)}</span></div>
          ${badge(req.status)}
        </div>
        <div class="cell-meta">
          Permintaan #${req.id} · ${esc(fmtDate(req.created_at))} · durasi ${esc(req.duration_hours)} jam
        </div>
        <div class="small prewrap" style="margin-top:3px">“${esc(req.reason)}”</div>
        ${req.reviewer_note ? `<div class="small muted" style="margin-top:2px">Catatan reviewer: ${esc(req.reviewer_note)}</div>` : ""}
        ${req.status === "APPROVED" ? '<div class="callout" style="margin-top:6px">Token sudah terbit. Minta token ke Dokumen Control, lalu redeem di panel kanan.</div>' : ""}
        ${req.status === "CHECKED_IN" ? '<div class="callout ok" style="margin-top:6px">Revisi sudah masuk ke dokumen otoritatif.</div>' : ""}
      </div>
    </div>`;
  }).join("") + (U.abolishes || []).map((req) => `
    <div class="tl-item">
      <div class="tl-rail"><span class="tl-dot ${dotForStatus(req.status)}"></span></div>
      <div class="tl-body">
        <div class="row-between">
          <div><strong class="mono">${esc(req.doc_code)}</strong>
            <span class="cell-meta">${esc(req.title)}</span></div>
          ${badge(req.status)}
        </div>
        <div class="cell-meta">
          Pengajuan abolish #${req.id} · ${esc(fmtDate(req.created_at))}
        </div>
        <div class="small prewrap" style="margin-top:3px">\u201c${esc(req.reason)}\u201d</div>
        ${req.reviewer_note ? `<div class="small muted" style="margin-top:2px">Catatan reviewer: ${esc(req.reviewer_note)}</div>` : ""}
        ${req.status === "APPROVED" ? '<div class="callout" style="margin-top:6px">Abolish disetujui: file dipindah ke arsip (soft delete), bukan dihapus. Dokumen Control bisa me-restore bila dibutuhkan.</div>' : ""}
        ${req.status === "PENDING" ? '<div class="callout" style="margin-top:6px">Menunggu tinjauan Dokumen Control.</div>' : ""}
      </div>
    </div>`).join("") + "</div>";
}

/* ------------------------------------------------------------------ wiring */
document.getElementById("docFilters").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-filter]");
  if (!button) return;
  U.filter = button.getAttribute("data-filter");
  U.page = 1;
  document.querySelectorAll("#docFilters button").forEach((btn) => {
    btn.classList.toggle("is-on", btn === button);
  });
  renderDocs();
});

document.getElementById("docSearch").addEventListener("input", (event) => {
  U.query = event.target.value.trim();
  U.page = 1;
  renderDocs();
});

document.getElementById("docPager").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-doc-page]");
  if (!button || button.disabled) return;
  U.page = Number(button.getAttribute("data-doc-page"));
  renderDocs();
});

document.getElementById("docRows").addEventListener("click", (event) => {
  const requestBtn = event.target.closest("button[data-request]");
  if (requestBtn) { requestEdit(requestBtn.getAttribute("data-request")); return; }
  const abolishBtn = event.target.closest("button[data-abolish]");
  if (abolishBtn) { requestAbolish(abolishBtn.getAttribute("data-abolish")); return; }
  const previewBtn = event.target.closest("button[data-preview-doc]");
  if (previewBtn) {
    const code = previewBtn.getAttribute("data-preview-doc");
    const doc = U.docs.find((item) => item.doc_code === code) || {};
    openPreviewFromUrl(
      "api/documents/" + encodeURIComponent(code) + "/preview",
      doc.title || code);
  }
});

document.getElementById("docViews").addEventListener("click", (event) => {
  const btn = event.target.closest("button[data-doc-view]");
  if (!btn) return;
  U.view = btn.getAttribute("data-doc-view");
  renderDocView();
});

// Tampilan folder: folder diklik untuk buka/tutup, file memakai aksi yang sama
// dengan daftar (Pratinjau / Minta edit) bila sudah terdaftar sebagai dokumen.
document.getElementById("docTree").addEventListener("click", (event) => {
  const requestBtn = event.target.closest("button[data-request]");
  if (requestBtn) { requestEdit(requestBtn.getAttribute("data-request")); return; }
  const abolishBtn = event.target.closest("button[data-abolish]");
  if (abolishBtn) { requestAbolish(abolishBtn.getAttribute("data-abolish")); return; }
  const previewBtn = event.target.closest("button[data-preview-doc]");
  if (previewBtn) {
    const code = previewBtn.getAttribute("data-preview-doc");
    const doc = U.docs.find((item) => item.doc_code === code) || {};
    openPreviewFromUrl(
      "api/documents/" + encodeURIComponent(code) + "/preview",
      doc.title || code);
    return;
  }
  const toggle = event.target.closest("[data-user-toggle]");
  if (toggle) {
    const path = toggle.getAttribute("data-user-toggle");
    const nodeEl = toggle.closest(".ft-node");
    const open = !!(nodeEl && nodeEl.querySelector(".ft-children"));
    if (open) {
      U.collapsed.add(path);
      U.expanded.delete(path);
    } else {
      U.expanded.add(path);
      U.collapsed.delete(path);
    }
    renderTree();
  }
});

document.getElementById("uploadList").addEventListener("click", (event) => {
  const uploadBtn = event.target.closest("button[data-preview-upload]");
  if (uploadBtn) {
    const id = uploadBtn.getAttribute("data-preview-upload");
    const item = U.uploads.find((u) => String(u.id) === id) || {};
    openPreviewFromUrl(
      "api/new-documents/" + encodeURIComponent(id) + "/preview",
      item.original_filename || item.title || "Unggahan #" + id);
    return;
  }
  const previewBtn = event.target.closest("button[data-preview-doc]");
  if (previewBtn) {
    const code = previewBtn.getAttribute("data-preview-doc");
    const item = U.uploads.find((u) => u.doc_code === code) || {};
    openPreviewFromUrl(
      "api/documents/" + encodeURIComponent(code) + "/preview",
      item.title || code);
  }
});

document.getElementById("sessions").addEventListener("click", (event) => {
  const openLink = event.target.closest("a[data-open-file]");
  if (openLink) {
    if (isFramed()) {
      event.preventDefault();
      warnIfFramed();
      toast("Buka halaman ini di tab baru dulu — browser memblokir editgw:// dari dalam iframe.", "err");
      return;
    }
    // Kalau handler terpasang, fokus pindah ke Word/Excel. Kalau tidak, tetap di sini.
    let launched = document.hidden;
    const markLaunched = () => { launched = true; };
    window.addEventListener("blur", markLaunched, { once: true });
    document.addEventListener("visibilitychange", markLaunched, { once: true });
    setTimeout(() => {
      window.removeEventListener("blur", markLaunched);
      document.removeEventListener("visibilitychange", markLaunched);
      if (launched) return;
      toast("Tidak ada aplikasi yang terbuka. Cek: jalankan Pasang-EditGateway.cmd sekali, " +
        "lalu klik Buka file lagi (Chrome/Edge bisa minta izin dulu). " +
        "Log error: %LOCALAPPDATA%\\EditGateway\\open-editgw.log", "err");
    }, 1800);
    return;
  }
  const submitBtn = event.target.closest("button[data-submit]");
  if (submitBtn) {
    submitCheckout(Number(submitBtn.getAttribute("data-submit")));
    return;
  }
  const cancelBtn = event.target.closest("button[data-cancel]");
  if (cancelBtn) cancelCheckout(Number(cancelBtn.getAttribute("data-cancel")));
});

/* --------------------------------------------------------------- password */
function passwordHint(value, confirmValue) {
  if (!value) return "Belum ada perubahan.";
  const checks = [
    value.length >= 8, /[a-z]/.test(value), /[A-Z]/.test(value) || /[0-9]/.test(value),
  ];
  const score = checks.filter(Boolean).length;
  const label = score >= 3 ? "kuat" : score === 2 ? "cukup" : "lemah";
  if (confirmValue !== undefined && confirmValue && confirmValue !== value) {
    return "Password belum sama (" + label + ").";
  }
  if (value.length < 8) return "Minimal 8 karakter (" + label + ").";
  return "Kekuatan password: " + label + ".";
}

const passwordForm = document.getElementById("passwordForm");
if (passwordForm) {
  const pwdNewInput = document.getElementById("pwdNew");
  const pwdConfirmInput = document.getElementById("pwdConfirm");
  const pwdStatusEl = document.getElementById("pwdStatus");
  const refreshPasswordHint = () => {
    if (!pwdStatusEl || !pwdNewInput) return;
    pwdStatusEl.textContent = passwordHint(
      pwdNewInput.value,
      pwdConfirmInput ? pwdConfirmInput.value : undefined);
  };
  if (pwdNewInput) pwdNewInput.addEventListener("input", refreshPasswordHint);
  if (pwdConfirmInput) pwdConfirmInput.addEventListener("input", refreshPasswordHint);

  passwordForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const current = document.getElementById("pwdCurrent").value;
    const next = document.getElementById("pwdNew").value;
    const confirm = document.getElementById("pwdConfirm").value;
    const status = document.getElementById("pwdStatus");
    const submit = document.getElementById("pwdSubmit");
    const fail = (message) => {
      if (status) status.textContent = message;
      toast(message, "err");
    };

    if (!current || !next || !confirm) { fail("Isi semua kolom password."); return; }
    if (next.length < 8) { fail("Password baru minimal 8 karakter."); return; }
    if (next !== confirm) { fail("Ulangi password baru tidak sama."); return; }
    if (next === current) { fail("Password baru harus berbeda dari password lama."); return; }

    if (status) status.textContent = "Menyimpan…";
    if (submit) { submit.disabled = true; submit.textContent = "Menyimpan…"; }
    try {
      await api("api/me/password", {
        method: "POST",
        body: { current_password: current, new_password: next },
      });
      passwordForm.reset();
      if (status) status.textContent = "Password berhasil diubah.";
      toast("Password berhasil diubah. Gunakan password baru saat login berikutnya.", "ok");
    } catch (err) {
      const message = err.message || "Gagal mengubah password.";
      if (status) status.textContent = message;
      toast(message, "err");
    } finally {
      if (submit) { submit.disabled = false; submit.textContent = "Simpan password"; }
    }
  });
}

initRolePage("USER", load);
