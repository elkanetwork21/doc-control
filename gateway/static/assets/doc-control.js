/* Halaman Dokumen Control: antrean, token, monitor sesi, riwayat, audit. */

"use strict";

const D = {
  pending: [],
  active: [],
  all: [],
  audit: [],
  newDocs: [],
  abolishes: [],
  abolished: [],
  tokens: [],
  folders: [],
  departments: [],
  tree: null,
  expanded: new Set([""]),
  token: null,
  historyStatus: "ALL",
  historyQuery: "",
  auditAction: "ALL",
};

async function load(quiet) {
  try {
    const [pending, active, all, audit, newDocs, tokens, folders, tree, departments, config, abolishes, abolished] = await Promise.all([
      api("api/requests?scope=pending"),
      api("api/checkouts?scope=active"),
      api("api/requests?scope=all"),
      api("api/audit?limit=100"),
      api("api/new-documents?scope=pending"),
      api("api/tokens?scope=unused"),
      api("api/document-folders"),
      api("api/document-tree"),
      api("api/departments"),
      api("api/config").catch(() => null),
      api("api/abolish-requests?scope=pending").catch(() => ({ requests: [] })),
      api("api/documents/abolished").catch(() => ({ documents: [] })),
    ]);
    D.pending = pending.requests || [];
    D.active = active.checkouts || [];
    D.all = all.requests || [];
    D.audit = audit.audit || [];
    D.newDocs = newDocs.requests || [];
    D.tokens = tokens.tokens || [];
    D.folders = folders.folders || [];
    D.tree = tree || null;
    D.departments = departments.departments || [];
    D.abolishes = abolishes.requests || [];
    D.abolished = abolished.documents || [];
    if (config && typeof config === "object") App.config = config;
    render();
  } catch (err) {
    if (!quiet) toast("Gagal memuat data: " + err.message, "err");
  }
}

function render() {
  renderKpis();
  renderQueue();
  renderNewDocs();
  renderUnusedTokens();
  renderTree();
  renderActive();
  renderAbolishQueue();
  renderAbolished();
  renderHistory();
  renderAudit();
  renderTokenPanel();
  updateCountdowns();
}

/* -------------------------------------------------------------------- KPI */
function renderKpis() {
  const waitingRedeem = D.all.filter((req) => req.status === "APPROVED").length;
  const done = D.all.filter((req) => req.status === "CHECKED_IN").length;
  document.getElementById("kpis").innerHTML =
    kpi("Menunggu persetujuan", D.pending.length, D.pending.length ? "perlu ditinjau" : "antrean bersih") +
    kpi("Sesi edit aktif", D.active.length, "checkout berjalan") +
    kpi("Sudah disetujui", waitingRedeem, "menunggu user redeem token") +
    kpi("Selesai", done, "revisi sudah masuk dokumen");
}

/* ------------------------------------------------------------------ queue */
function renderQueue() {
  const queue = document.getElementById("queue");
  const count = document.getElementById("queueCount");
  const items = D.pending.slice().sort((a, b) => a.id - b.id);
  count.textContent = items.length ? items.length + " permintaan" : "";

  if (!items.length) {
    queue.innerHTML = `<div class="empty"><strong>Tidak ada antrean</strong>` +
      "Permintaan baru akan muncul di sini secara otomatis.</div>";
    return;
  }

  queue.innerHTML = items.map((req) => `
    <article class="queue-item">
      <div class="avatar">${esc(initials(personName(req)))}</div>
      <div class="queue-body">
        <div class="row-between">
          <div>
            <strong class="mono">${esc(req.doc_code)}</strong>
            <span class="cell-meta">${esc(req.title)}</span>
          </div>
          ${badge(req.status)}
        </div>
        <div class="cell-meta">
          #${req.id} · ${esc(personLabel(req))} · ${esc(fmtDate(req.created_at))} · minta ${esc(req.duration_hours)} jam
        </div>
        <p class="queue-reason">“${esc(req.reason)}”</p>
      </div>
      <div class="queue-actions">
        <button class="btn sm" type="button" data-preview-doc="${esc(req.doc_code)}"
                data-preview-label="${esc(req.title || req.doc_code)}">Pratinjau</button>
        <button class="btn primary sm" type="button" data-approve="${req.id}">Setujui</button>
        <button class="btn danger sm" type="button" data-reject="${req.id}">Tolak</button>
      </div>
    </article>`).join("");
}

function findRequest(id) {
  return D.pending.find((req) => req.id === id) ||
    D.all.find((req) => req.id === id) || { id: id, doc_code: "#" + id, requester: "—" };
}

function approveRequest(id) {
  const req = findRequest(id);
  openDialog({
    title: "Setujui permintaan #" + id,
    desc: `<strong class="mono">${esc(req.doc_code)}</strong> untuk <strong>${esc(personLabel(req))}</strong><br>` +
      `<span class="muted">${esc(req.title || "")} · durasi sesi ${esc(req.duration_hours)} jam ` +
      "(dihitung sejak token di-redeem)</span>",
    fields: [
      {
        name: "note",
        label: "Catatan untuk pemohon (opsional)",
        type: "textarea",
        rows: 2,
        placeholder: "Contoh: fokus ke bagian prosedur penerimaan",
      },
    ],
    confirm: "Setujui & terbitkan token",
    onSubmit: async (values) => {
      const result = await api(`api/requests/${id}/approve`, {
        method: "POST",
        body: { note: values.note },
      });
      D.token = {
        value: result.token,
        expires_at: result.token_expires_at,
        doc_code: result.doc_code,
        requester: result.requester,
        requester_name: result.requester_name,
        requester_department: result.requester_department,
        duration_hours: result.duration_hours,
      };
      toast("Permintaan #" + id + " disetujui. Token siap diberikan ke " + personLabel(result) + ".");
      await load(true);
      const panel = document.getElementById("tokenPanel");
      if (panel) panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    },
  });
}

function rejectRequest(id) {
  const req = findRequest(id);
  openDialog({
    title: "Tolak permintaan #" + id,
    desc: `<strong class="mono">${esc(req.doc_code)}</strong> dari <strong>${esc(personLabel(req))}</strong>`,
    fields: [
      {
        name: "note",
        label: "Alasan penolakan",
        type: "textarea",
        required: true,
        placeholder: "Contoh: revisi menunggu hasil rapat divisi",
      },
    ],
    confirm: "Tolak permintaan",
    danger: true,
    onSubmit: async (values) => {
      await api(`api/requests/${id}/reject`, {
        method: "POST",
        body: { note: values.note },
      });
      toast("Permintaan #" + id + " ditolak.");
      await load(true);
    },
  });
}

/* ----------------------------------------------------------------- token */
function scanLabel(scan) {
  const s = scan || {};
  if (s.status === "CLEAN") {
    return "Pemindaian " + (s.engine || "ClamAV") + ": bersih";
  }
  if (s.status === "INFECTED") return "Pemindaian: TERINFEKSI";
  if (s.status === "UNAVAILABLE") return "Pemindaian: pemindai tidak tersedia";
  if (s.status === "SKIPPED") return "Pemindaian: dilewati (pemindai mati)";
  return "Pemindaian: belum dipindai";
}

/* -------------------------------------------------------------- abolish */
function findAbolish(id) {
  return (D.abolishes || []).find((r) => r.id === id) || { id: id, doc_code: "#" + id, requester: "-" };
}

function renderAbolishQueue() {
  const box = document.getElementById("abolishQueue");
  const count = document.getElementById("abolishCount");
  if (!box) return;
  if (count) count.textContent = D.abolishes.length ? (D.abolishes.length + " menunggu") : "";
  if (!D.abolishes.length) {
    box.innerHTML = '<div class="empty"><strong>Tidak ada pengajuan abolish</strong></div>';
    return;
  }
  box.innerHTML = D.abolishes.map((r) => `
    <article class="queue-item">
      <div class="avatar">${esc(initials(personName(r)))}</div>
      <div class="queue-body">
        <div class="row-between">
          <div><strong class="mono">${esc(r.doc_code)}</strong>
            <span class="cell-meta">${esc(r.title)}</span></div>
          ${badge("PENDING")}
        </div>
        <div class="cell-meta">#${r.id} \u00b7 ${esc(personLabel(r))} \u00b7 ${esc(fmtDate(r.created_at))}</div>
        <p class="queue-reason">\u201c${esc(r.reason)}\u201d</p>
      </div>
      <div class="queue-actions">
        <button class="btn sm" type="button" data-preview-doc="${esc(r.doc_code)}">Pratinjau</button>
        <button class="btn danger sm" type="button" data-approve-abolish="${r.id}">Setujui abolish</button>
        <button class="btn sm" type="button" data-reject-abolish="${r.id}">Tolak</button>
      </div>
    </article>`).join("");
}

function approveAbolish(id) {
  const req = findAbolish(id);
  openDialog({
    title: "Setujui abolish #" + id,
    desc: `<strong class="mono">${esc(req.doc_code)}</strong> untuk <strong>${esc(personLabel(req))}</strong><br>` +
      '<span class="muted">File dipindah ke arsip internal (soft delete), bukan dihapus. ' +
      "Dokumen bisa di-restore dari daftar arsip dibawah.</span>",
    fields: [{ name: "note", label: "Catatan untuk pemohon (opsional)", type: "textarea", rows: 2 }],
    confirm: "Setujui abolish",
    danger: true,
    onSubmit: async (values) => {
      await api(`api/abolish-requests/${id}/approve`, { method: "POST", body: { note: values.note } });
      toast(`Abolish #${id} disetujui. File ${req.doc_code} dipindah ke arsip.`);
      await load(true);
    },
  });
}

function rejectAbolish(id) {
  const req = findAbolish(id);
  openDialog({
    title: "Tolak abolish #" + id,
    desc: `<strong class="mono">${esc(req.doc_code)}</strong> dari <strong>${esc(personLabel(req))}</strong>`,
    fields: [{ name: "note", label: "Alasan penolakan", type: "textarea", required: true, placeholder: "Contoh: dokumen masih berlaku" }],
    confirm: "Tolak pengajuan",
    danger: true,
    onSubmit: async (values) => {
      await api(`api/abolish-requests/${id}/reject`, { method: "POST", body: { note: values.note } });
      toast(`Pengajuan abolish #${id} ditolak.`);
      await load(true);
    },
  });
}

function renderAbolished() {
  const tbody = document.getElementById("abolishedRows");
  const count = document.getElementById("abolishedCount");
  if (!tbody) return;
  if (count) count.textContent = D.abolished.length ? (D.abolished.length + " dokumen") : "";
  if (!D.abolished.length) {
    tbody.innerHTML = '<tr><td colspan="5"><div class="empty">Belum ada dokumen yang diabolish.</div></td></tr>';
    return;
  }
  tbody.innerHTML = D.abolished.map((doc) => `
    <tr>
      <td><div class="cell-title mono">${esc(doc.doc_code)}</div><div class="cell-meta">${esc(doc.title)} \u00b7 ${esc(doc.nas_path || "")}</div></td>
      <td class="cell-meta nowrap">${esc(fmtDate(doc.abolished_at))}</td>
      <td>${esc(doc.abolish_requester || "\u2014")}</td>
      <td class="cell-meta prewrap">${esc(doc.abolish_reason || "\u2014")}</td>
      <td class="right"><button class="btn primary sm" type="button" data-restore="${esc(doc.doc_code)}">Restore</button></td>
    </tr>`).join("");
}

function restoreDocument(docCode) {
  const doc = (D.abolished || []).find((d) => d.doc_code === docCode) || { doc_code: docCode };
  openDialog({
    title: "Restore dokumen?",
    desc: `File <span class="mono">${esc(docCode)}</span> akan dipindah kembali ke DOC-CONTROL dan tampil lagi di daftar dokumen.`,
    fields: [],
    confirm: "Ya, restore",
    onSubmit: async () => {
      await api(`api/documents/${encodeURIComponent(docCode)}/restore`, { method: "POST", body: {} });
      toast(`Dokumen ${docCode} di-restore.`);
      await load(true);
    },
  });
}

function renderNewDocs() {
  const box = document.getElementById("newDocQueue");
  const count = document.getElementById("newDocCount");
  if (!box) return;
  if (count) count.textContent = D.newDocs.length ? (D.newDocs.length + " menunggu") : "";
  if (!D.newDocs.length) {
    box.innerHTML = '<div class="empty"><strong>Tidak ada permintaan dokumen baru</strong></div>';
    return;
  }
  box.innerHTML = D.newDocs.map((r) => `
    <article class="queue-item">
      <div class="queue-body">
        <div class="row-between">
          <strong class="mono">${esc(r.original_filename)}</strong>
          <span class="badge s-PENDING"><i></i>PENDING</span>
        </div>
        <div class="cell-meta">${esc(r.title)} · ${esc(personLabel(r))} · tipe: ${r.doc_type ? esc(r.doc_type.code) : "—"}</div>
        <div class="cell-meta">${esc(scanLabel(r.scan))}</div>
        ${r.reason ? `<p class="queue-reason">“${esc(r.reason)}”</p>` : ""}
        <div class="row" style="margin-top:8px;gap:6px">
          <button class="btn sm" type="button" data-preview-upload="${r.id}">Pratinjau</button>
          <button class="btn primary sm" type="button" data-approve-new="${r.id}">Setujui</button>
          <button class="btn danger sm" type="button" data-reject-new="${r.id}">Tolak</button>
        </div>
      </div>
    </article>`).join("");
}

function renderUnusedTokens() {
  const tbody = document.getElementById("unusedTokenRows");
  if (!tbody) return;
  const count = document.getElementById("unusedTokenCount");
  if (count) count.textContent = D.tokens.length ? (D.tokens.length + " token") : "";
  if (!D.tokens.length) {
    tbody.innerHTML = '<tr><td colspan="6"><div class="empty">Tidak ada token yang disetujui tapi belum digunakan.</div></td></tr>';
    return;
  }
  tbody.innerHTML = D.tokens.map((t) => `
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

function renderTree() {
  const box = document.getElementById("docTree");
  if (!box) return;
  if (!D.tree) { box.innerHTML = '<div class="empty">Memuat...</div>'; return; }
  box.innerHTML = renderTreeNode(D.tree, "");
}

function renderTreeNode(node, path) {
  if (node.type === "file") {
    const meta = node.doc_code
      ? `<span class="ft-meta">${esc(node.doc_code)} · ${esc(node.status || "")} · ${fmtSize(node.size)}</span>`
      : `<span class="ft-meta">${fmtSize(node.size)}</span>`;
    const actions = `<span class="ft-actions">` +
      `<button class="btn link" type="button" data-preview-path="${esc(node.path)}">Pratinjau</button>` +
      `<button class="btn link" type="button" data-open-file="${esc(node.path)}">Buka</button>` +
      `<button class="btn link" type="button" data-file-rename="${esc(node.path)}">Ganti nama</button>` +
      `<button class="btn link" type="button" data-file-move="${esc(node.path)}">Pindah</button>` +
      `</span>`;
    const fileIcon = `<span class="ft-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"></path><path d="M14 3v5h5"></path></svg></span>`;
    return `<div class="ft-file"><div class="ft-row">${fileIcon}<span>${esc(node.name)}</span>${recencyBadge(node)}${meta}${actions}</div></div>`;
  }
  // folder
  const isRoot = path === "";
  const expanded = D.expanded.has(path);
  const childrenHtml = (node.children || []).map((c) =>
    renderTreeNode(c, path ? path + "/" + c.name : c.name)).join("");
  const toggle = isRoot ? "" :
    `<span class="ft-toggle"><svg class="${expanded ? "is-open" : ""}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 6 6 6-6 6"></path></svg></span>`;
  const icon = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 8a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path></svg>`;
  const children = (expanded || isRoot)
    ? `<div class="ft-children">${childrenHtml || '<div class="muted small">kosong</div>'}</div>`
    : "";
  const actions = isRoot ? "" :
    `<span class="ft-actions"><button class="btn link" type="button" data-folder-rename="${esc(path)}">Ganti nama</button></span>`;
  const header = isRoot
    ? `<div class="ft-folder ft-row"><span class="ft-icon">${icon}</span><span>${esc(node.name)}</span></div>`
    : `<div class="ft-folder ft-row" data-toggle="${esc(path)}">${toggle}<span class="ft-icon">${icon}</span><span>${esc(node.name)}</span><span class="ft-meta">${(node.children||[]).length} item</span>${actions}</div>`;
  return `<div class="ft-node" data-path="${esc(path)}">${header}${children}</div>`;
}

async function openDocFile(path) {
  const fileName = path.split("/").pop();
  // Tab dibuka sinkron supaya tidak diblokir popup blocker; isinya diisi
  // setelah file selesai diambil dengan header Authorization.
  const popup = window.open("", "_blank");
  try {
    const headers = {};
    if (App.token) headers.Authorization = "Bearer " + App.token;
    if (App.actor) headers["X-Actor"] = App.actor;
    const response = await fetch("api/doc-file?path=" + encodeURIComponent(path), {
      headers: headers,
      cache: "no-store",
    });
    if (!response.ok) {
      let message = "HTTP " + response.status;
      try {
        const data = await response.json();
        message = data.message || message;
      } catch (err) { /* bukan JSON */ }
      throw new Error(message);
    }
    const blob = await response.blob();
    const type = response.headers.get("Content-Type") || "";
    const inline = type === "application/pdf"
      || type.startsWith("image/") || type.startsWith("text/");
    const url = URL.createObjectURL(blob);
    if (inline && popup) {
      popup.location = url;
    } else {
      if (popup) popup.close();
      const link = document.createElement("a");
      link.href = url;
      link.download = fileName;
      document.body.appendChild(link);
      link.click();
      link.remove();
    }
    setTimeout(() => URL.revokeObjectURL(url), 120000);
  } catch (err) {
    if (popup) popup.close();
    toast("Gagal membuka file: " + (err.message || err), "err");
  }
}

function folderOptions(tree) {
  const options = [{ value: "", label: "/ (root DOC-CONTROL)" }];
  (function walk(node, depth) {
    (node.children || []).forEach((child) => {
      if (child.type !== "folder") return;
      options.push({
        value: child.path,
        label: "— ".repeat(depth) + child.name,
      });
      walk(child, depth + 1);
    });
  })(tree, 1);
  return options;
}

function newFolder() {
  openDialog({
    title: "Folder baru",
    desc: "Folder dibuat di dalam DOC-CONTROL dan langsung muncul di penjelajah.",
    fields: [
      { name: "parent", label: "Di dalam folder", type: "select", required: true,
        options: folderOptions(D.tree || { children: [] }) },
      { name: "name", label: "Nama folder", required: true,
        placeholder: "arsip-2026" },
    ],
    confirm: "Buat folder",
    onSubmit: async (values) => {
      const name = (values.name || "").trim();
      if (!name) { toast("Nama folder wajib diisi.", "err"); return; }
      const path = values.parent ? `${values.parent}/${name}` : name;
      try {
        await api("api/doc-folders", { method: "POST", body: { path } });
        D.expanded.add(values.parent || "");
        toast("Folder dibuat.", "ok");
        await load(true);
      } catch (err) {
        toast(err.message || "Gagal membuat folder.", "err");
        throw err;
      }
    },
  });
}

function renameFolder(path) {
  openDialog({
    title: "Ganti nama folder",
    desc: `Folder <span class="mono">${esc(path)}</span>`,
    fields: [{ name: "new_name", label: "Nama baru", required: true,
      value: path.split("/").pop() }],
    confirm: "Simpan",
    onSubmit: async (values) => {
      try {
        const result = await api("api/doc-folders/rename", {
          method: "POST", body: { path, new_name: values.new_name },
        });
        D.expanded.add(result.path);
        toast("Folder diganti namanya.", "ok");
        await load(true);
      } catch (err) {
        toast(err.message || "Gagal mengganti nama folder.", "err");
        throw err;
      }
    },
  });
}

function renameFile(path) {
  openDialog({
    title: "Ganti nama file",
    desc: `File <span class="mono">${esc(path)}</span>`,
    fields: [{ name: "new_name", label: "Nama file baru", required: true,
      value: path.split("/").pop() }],
    confirm: "Simpan",
    onSubmit: async (values) => {
      try {
        await api("api/doc-files/rename", {
          method: "POST", body: { path, new_name: values.new_name },
        });
        toast("Nama file diubah.", "ok");
        await load(true);
      } catch (err) {
        toast(err.message || "Gagal mengganti nama file.", "err");
        throw err;
      }
    },
  });
}

function moveFile(path) {
  const current = path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
  const options = folderOptions(D.tree || { children: [] })
    .filter((option) => option.value !== current);
  if (!options.length) {
    toast("Belum ada folder lain. Buat folder baru dulu.", "err");
    return;
  }
  openDialog({
    title: "Pindah file",
    desc: `<span class="mono">${esc(path)}</span>`,
    fields: [{ name: "target_folder", label: "Folder tujuan", type: "select",
      required: true, options }],
    confirm: "Pindah",
    onSubmit: async (values) => {
      try {
        await api("api/doc-files/move", {
          method: "POST",
          body: { path, target_folder: values.target_folder },
        });
        D.expanded.add(values.target_folder || "");
        toast("File dipindahkan.", "ok");
        await load(true);
      } catch (err) {
        toast(err.message || "Gagal memindahkan file.", "err");
        throw err;
      }
    },
  });
}

function fmtSize(bytes) {
  if (bytes === undefined || bytes === null) return "";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(1) + " MB";
}

function renderTokenPanel() {
  const panel = document.getElementById("tokenPanel");
  if (!panel) return;
  panel.classList.toggle("hide", !D.token);
  if (!D.token) return;
  document.getElementById("tokenValue").textContent = D.token.value;
  document.getElementById("tokenMeta").innerHTML =
    `<strong class="mono">${esc(D.token.doc_code)}</strong> untuk ` +
    `<strong>${esc(personLabel(D.token))}</strong>` +
    (D.token.duration_hours ? ` · sesi ${esc(D.token.duration_hours)} jam` : "");
  const expiry = document.getElementById("tokenExpiry");
  expiry.setAttribute("data-expires", D.token.expires_at || "");
  document.getElementById("copyTokenBtn").setAttribute("data-copy", D.token.value);
}

/* --------------------------------------------------------------- monitors */
function renderActive() {
  const tbody = document.getElementById("activeRows");
  if (!D.active.length) {
    tbody.innerHTML = '<tr><td colspan="3"><div class="empty">Tidak ada sesi edit berjalan.</div></td></tr>';
    return;
  }
  tbody.innerHTML = D.active.map((item) => `
    <tr>
      <td>
        <div class="cell-title">${esc(personName(item))}</div>
        ${personDepartment(item) ? `<div class="cell-meta">${esc(personDepartment(item))}</div>` : ""}
        <div class="cell-meta"><span class="mono">${esc(item.doc_code)}</span> · ${esc(item.title)}</div>
        <div class="cell-meta mono">${esc(item.work_path)}</div>
      </td>
      <td>
        <span class="countdown" data-expires="${esc(item.expires_at)}">—</span>
        <div class="cell-meta">s/d ${esc(fmtDate(item.expires_at))}</div>
      </td>
      <td class="right">
        <button class="btn danger sm" type="button" data-revoke="${item.id}">Cabut</button>
      </td>
    </tr>`).join("");
}

function revokeCheckout(id) {
  const item = D.active.find((row) => row.id === id) || { username: "—", doc_code: "#" + id };
  openDialog({
    title: "Cabut sesi edit?",
    desc: `Sesi <span class="mono">${esc(item.doc_code)}</span> milik <strong>${esc(personLabel(item))}</strong> ` +
      "akan ditutup, file kerjanya diarsipkan, dan dokumen kembali tersedia.",
    fields: [
      {
        name: "note",
        label: "Alasan pencabutan (opsional)",
        type: "textarea",
        rows: 2,
        placeholder: "Contoh: permintaan revisi dihentikan sementara",
      },
    ],
    confirm: "Cabut sesi",
    danger: true,
    onSubmit: async (values) => {
      await api(`api/checkouts/${id}/revoke`, {
        method: "POST",
        body: { note: values.note },
      });
      toast("Sesi edit #" + id + " dicabut.");
      await load(true);
    },
  });
}

/* ---------------------------------------------------------------- history */
function renderHistory() {
  const query = D.historyQuery.toLowerCase();
  const rows = D.all.filter((req) => {
    if (D.historyStatus === "UPLOAD") {
      if (req.kind !== "upload") return false;
    } else if (D.historyStatus !== "ALL" && req.status !== D.historyStatus) return false;
    if (!query) return true;
    return [req.doc_code, req.title, req.filename, req.requester, req.requester_name,
      req.requester_department, req.reason]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(query));
  });

  const tbody = document.getElementById("historyRows");
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="7"><div class="empty">Belum ada permintaan yang cocok.</div></td></tr>';
    return;
  }
  tbody.innerHTML = rows.map((req) => {
    if (req.kind === "upload") {
      const result = req.status === "APPROVED"
        ? `${esc(req.doc_code)} <span class="muted small">(${esc(req.requester_department || "—")})</span>`
        : (req.status === "REJECTED" ? esc(req.reviewer_note || "ditolak") : "menunggu tinjauan");
      return `
    <tr>
      <td class="mono">U#${req.id}</td>
      <td>
        <div class="cell-title">${esc(req.title)} ${recencyBadge(req)}</div>
        <div class="cell-meta">${esc(req.filename || "")} · dokumen baru</div>
      </td>
      <td>${personCell(req)}</td>
      <td class="nowrap">—</td>
      <td>${badge(req.status)}</td>
      <td class="cell-meta nowrap">${esc(fmtDate(req.created_at))}</td>
      <td class="cell-meta prewrap">${result}</td>
    </tr>`;
    }
    return `
    <tr>
      <td class="mono">#${req.id}</td>
      <td>
        <div class="cell-title mono">${esc(req.doc_code)}</div>
        <div class="cell-meta">${esc(req.title)}</div>
      </td>
      <td>${personCell(req)}</td>
      <td class="nowrap">${esc(req.duration_hours)} jam</td>
      <td>${badge(req.status)}</td>
      <td class="cell-meta nowrap">${esc(fmtDate(req.created_at))}</td>
      <td class="cell-meta prewrap">${req.reviewer_note ? esc(req.reviewer_note) : "—"}</td>
    </tr>`;
  }).join("");
}

/* ------------------------------------------------------------------ audit */
function renderAuditActions() {
  const select = document.getElementById("auditAction");
  const actions = Array.from(new Set(D.audit.map((row) => row.action))).sort();
  if (select.options.length - 1 === actions.length) return;
  select.innerHTML = '<option value="ALL">Semua aksi</option>' +
    actions.map((action) => `<option value="${esc(action)}">${esc(action)}</option>`).join("");
  select.value = D.auditAction;
}

function renderAudit() {
  renderAuditActions();
  const rows = D.audit.filter((row) =>
    D.auditAction === "ALL" || row.action === D.auditAction);
  const tbody = document.getElementById("auditRows");
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="5"><div class="empty">Belum ada entri audit.</div></td></tr>';
    return;
  }
  tbody.innerHTML = rows.map((row) => {
    const meta = JSON.stringify(row.meta || {});
    return `<tr>
      <td class="cell-meta nowrap">${esc(fmtDate(row.created_at))}</td>
      <td>${esc(row.actor)}</td>
      <td class="mono nowrap">${esc(row.action)}</td>
      <td class="mono nowrap">${esc(row.entity)}#${esc(row.entity_id)}</td>
      <td class="mono cell-meta truncate" style="max-width:320px" title="${esc(meta)}">${esc(meta)}</td>
    </tr>`;
  }).join("");
}

/* ------------------------------------------------------------------ wiring */
document.addEventListener("click", (event) => {
  const abolishApprove = event.target.closest("button[data-approve-abolish]");
  if (abolishApprove) { approveAbolish(Number(abolishApprove.getAttribute("data-approve-abolish"))); return; }
  const abolishReject = event.target.closest("button[data-reject-abolish]");
  if (abolishReject) { rejectAbolish(Number(abolishReject.getAttribute("data-reject-abolish"))); return; }
  const restoreBtn = event.target.closest("button[data-restore]");
  if (restoreBtn) { restoreDocument(restoreBtn.getAttribute("data-restore")); return; }
  const abolishPreview = event.target.closest("button[data-preview-doc]");
  if (abolishPreview && event.target.closest("#abolishQueue")) {
    const code = abolishPreview.getAttribute("data-preview-doc");
    openPreviewFromUrl("api/documents/" + encodeURIComponent(code) + "/preview", code);
  }
});

document.getElementById("queue").addEventListener("click", (event) => {
  const previewBtn = event.target.closest("button[data-preview-doc]");
  if (previewBtn) {
    const code = previewBtn.getAttribute("data-preview-doc");
    const label = previewBtn.getAttribute("data-preview-label") || code;
    openPreviewFromUrl(
      "api/documents/" + encodeURIComponent(code) + "/preview", label);
    return;
  }
  const approveBtn = event.target.closest("button[data-approve]");
  if (approveBtn) {
    approveRequest(Number(approveBtn.getAttribute("data-approve")));
    return;
  }
  const rejectBtn = event.target.closest("button[data-reject]");
  if (rejectBtn) rejectRequest(Number(rejectBtn.getAttribute("data-reject")));
});

document.getElementById("activeRows").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-revoke]");
  if (button) revokeCheckout(Number(button.getAttribute("data-revoke")));
});

document.getElementById("historyStatus").addEventListener("change", (event) => {
  D.historyStatus = event.target.value;
  renderHistory();
});

document.getElementById("historySearch").addEventListener("input", (event) => {
  D.historyQuery = event.target.value.trim();
  renderHistory();
});

document.getElementById("auditAction").addEventListener("change", (event) => {
  D.auditAction = event.target.value;
  renderAudit();
});

document.getElementById("hideTokenBtn").addEventListener("click", () => {
  D.token = null;
  renderTokenPanel();
  toast("Token disembunyikan. Nilainya tidak bisa ditampilkan lagi.", "info");
});

initRolePage("DOC_CONTROL", load);


document.getElementById("newDocQueue").addEventListener("click", async (event) => {
  const previewBtn = event.target.closest("[data-preview-upload]");
  if (previewBtn) {
    const id = previewBtn.getAttribute("data-preview-upload");
    const item = D.newDocs.find((r) => String(r.id) === id) || {};
    openPreviewFromUrl(
      "api/new-documents/" + encodeURIComponent(id) + "/preview",
      item.original_filename || item.title || "Unggahan #" + id);
    return;
  }
  const approveBtn = event.target.closest("[data-approve-new]");
  const rejectBtn = event.target.closest("[data-reject-new]");
  if (approveBtn) {
    const id = Number(approveBtn.getAttribute("data-approve-new"));
    openDialog({
      title: "Setujui dokumen baru",
      desc: "Tentukan departemen tujuan. File disimpan di &lt;folder departemen&gt;/&lt;jenis dokumen&gt;/ sesuai struktur di NAS.",
      fields: [
        { name: "department", label: "Departemen tujuan", type: "select", required: true,
          options: [{ value: "", label: D.departments.length
            ? "Pilih departemen…"
            : "— belum ada departemen —" }].concat(
            D.departments.map((d) => ({
              value: d.code, label: `${d.code} — ${d.name}`,
            }))),
          validate: (value) => (value ? "" : (D.departments.length
            ? "Pilih departemen tujuan."
            : "Belum ada departemen. Tambahkan dulu di halaman Administrator.")) },
        { name: "doc_code", label: "Kode dokumen (opsional)", placeholder: "DC-OPS-XXXX",
          uppercase: true,
          autoFrom: { field: "department", derive: (code) => (code ? "DC-" + code + "-" : "") },
          hint: "Awalan terisi dari departemen; tinggal lengkapi nomornya." },
      ],
      confirm: "Setujui",
      onSubmit: async (values) => {
        const department = values.department;
        if (!department) { toast("Departemen tujuan wajib dipilih.", "err"); return; }
        await api(`api/new-documents/${id}/approve`, {
          method: "POST",
          body: { department: department, doc_code: values.doc_code || undefined },
        });
        toast("Dokumen baru disetujui.", "ok");
        await load(true);
      },
    });
    return;
  }
  if (rejectBtn) {
    const id = Number(rejectBtn.getAttribute("data-reject-new"));
    openDialog({
      title: "Tolak dokumen baru",
      fields: [{ name: "note", label: "Catatan", type: "textarea", rows: 3 }],
      confirm: "Tolak",
      danger: true,
      onSubmit: async (values) => {
        await api(`api/new-documents/${id}/reject`, {
          method: "POST",
          body: { note: values.note },
        });
        toast("Dokumen baru ditolak.", "ok");
        await load(true);
      },
    });
  }
});


const docTreeEl = document.getElementById("docTree");
if (docTreeEl) {
  docTreeEl.addEventListener("click", (event) => {
    const previewFile = event.target.closest("[data-preview-path]");
    if (previewFile) {
      event.preventDefault();
      const path = previewFile.getAttribute("data-preview-path");
      openPreviewFromUrl(
        "api/doc-preview?path=" + encodeURIComponent(path),
        path.split("/").pop());
      return;
    }
    const openFile = event.target.closest("[data-open-file]");
    if (openFile) {
      event.preventDefault();
      openDocFile(openFile.getAttribute("data-open-file"));
      return;
    }
    const folderRename = event.target.closest("[data-folder-rename]");
    if (folderRename) {
      event.preventDefault();
      renameFolder(folderRename.getAttribute("data-folder-rename"));
      return;
    }
    const fileRename = event.target.closest("[data-file-rename]");
    if (fileRename) {
      event.preventDefault();
      renameFile(fileRename.getAttribute("data-file-rename"));
      return;
    }
    const fileMove = event.target.closest("[data-file-move]");
    if (fileMove) {
      event.preventDefault();
      moveFile(fileMove.getAttribute("data-file-move"));
      return;
    }
    const folder = event.target.closest("[data-toggle]");
    if (!folder) return;
    const path = folder.getAttribute("data-toggle");
    if (D.expanded.has(path)) D.expanded.delete(path);
    else D.expanded.add(path);
    renderTree();
  });
}
const newFolderBtn = document.getElementById("newFolderBtn");
if (newFolderBtn) {
  newFolderBtn.addEventListener("click", newFolder);
}
const refreshTreeBtn = document.getElementById("refreshTreeBtn");
if (refreshTreeBtn) {
  refreshTreeBtn.addEventListener("click", async () => {
    try {
      const tree = await api("api/document-tree");
      D.tree = tree || null;
      renderTree();
      toast("Struktur dokumen dimuat ulang.", "ok");
    } catch (err) {
      toast(err.message || "Gagal memuat.", "err");
    }
  });
}
