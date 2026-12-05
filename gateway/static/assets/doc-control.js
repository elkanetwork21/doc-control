/* Halaman Dokumen Control: antrean, token, monitor sesi, riwayat, audit. */

"use strict";

const D = {
  pending: [],
  active: [],
  all: [],
  audit: [],
  newDocs: [],
  tokens: [],
  folders: [],
  tree: null,
  expanded: new Set([""]),
  token: null,
  historyStatus: "ALL",
  historyQuery: "",
  auditAction: "ALL",
};

async function load(quiet) {
  try {
    const [pending, active, all, audit, newDocs, tokens, folders, tree] = await Promise.all([
      api("api/requests?scope=pending"),
      api("api/checkouts?scope=active"),
      api("api/requests?scope=all"),
      api("api/audit?limit=100"),
      api("api/new-documents?scope=pending"),
      api("api/tokens?scope=unused"),
      api("api/document-folders"),
      api("api/document-tree"),
    ]);
    D.pending = pending.requests || [];
    D.active = active.checkouts || [];
    D.all = all.requests || [];
    D.audit = audit.audit || [];
    D.newDocs = newDocs.requests || [];
    D.tokens = tokens.tokens || [];
    D.folders = folders.folders || [];
    D.tree = tree || null;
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
      <div class="avatar">${esc(initials(req.requester))}</div>
      <div class="queue-body">
        <div class="row-between">
          <div>
            <strong class="mono">${esc(req.doc_code)}</strong>
            <span class="cell-meta">${esc(req.title)}</span>
          </div>
          ${badge(req.status)}
        </div>
        <div class="cell-meta">
          #${req.id} · ${esc(req.requester)} · ${esc(fmtDate(req.created_at))} · minta ${esc(req.duration_hours)} jam
        </div>
        <p class="queue-reason">“${esc(req.reason)}”</p>
      </div>
      <div class="queue-actions">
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
    desc: `<strong class="mono">${esc(req.doc_code)}</strong> untuk <strong>${esc(req.requester)}</strong><br>` +
      `<span class="muted">${esc(req.title || "")} · sesi ${esc(req.duration_hours)} jam</span>`,
    fields: [
      {
        name: "token_ttl_hours",
        label: "Token berlaku (harus di-redeem sebelum)",
        type: "select",
        value: "24",
        options: [
          { value: 1, label: "1 jam" },
          { value: 4, label: "4 jam" },
          { value: 24, label: "24 jam" },
          { value: 72, label: "3 hari" },
        ],
      },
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
        body: {
          token_ttl_hours: Number(values.token_ttl_hours),
          note: values.note,
        },
      });
      D.token = {
        value: result.token,
        expires_at: result.token_expires_at,
        doc_code: result.doc_code,
        requester: result.requester,
      };
      toast("Permintaan #" + id + " disetujui. Token siap diberikan ke " + result.requester + ".");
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
    desc: `<strong class="mono">${esc(req.doc_code)}</strong> dari <strong>${esc(req.requester)}</strong>`,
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
        <div class="cell-meta">${esc(r.title)} · ${esc(r.requester)} · tipe: ${r.doc_type ? esc(r.doc_type.code) : "—"}</div>
        ${r.reason ? `<p class="queue-reason">“${esc(r.reason)}”</p>` : ""}
        <div class="row" style="margin-top:8px;gap:6px">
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
      <td>${esc(t.requester)}</td>
      <td class="mono" style="word-break:break-all">${t.token ? esc(t.token) : '<span class="muted">—</span>'}</td>
      <td class="nowrap">
        <span class="countdown" data-expires="${esc(t.token_expires_at || "")}">—</span>
        <div class="cell-meta">${esc(fmtDate(t.token_expires_at))}</div>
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
    return `<div class="ft-file"><div class="ft-row"><span class="ft-icon">📄</span><span>${esc(node.name)}</span>${meta}</div></div>`;
  }
  // folder
  const isRoot = path === "";
  const expanded = D.expanded.has(path);
  const childrenHtml = (node.children || []).map((c) =>
    renderTreeNode(c, path ? path + "/" + c.name : c.name)).join("");
  const toggle = isRoot ? "" : `<span class="ft-toggle">${expanded ? "▾" : "▸"}</span>`;
  const icon = expanded || isRoot ? "📂" : "📁";
  const children = (expanded || isRoot)
    ? `<div class="ft-children">${childrenHtml || '<div class="muted small">kosong</div>'}</div>`
    : "";
  const header = isRoot
    ? `<div class="ft-folder ft-row"><span class="ft-icon">${icon}</span><span>${esc(node.name)}</span></div>`
    : `<div class="ft-folder ft-row" data-toggle="${esc(path)}">${toggle}<span class="ft-icon">${icon}</span><span>${esc(node.name)}</span><span class="ft-meta">${(node.children||[]).length} item</span></div>`;
  return `<div class="ft-node" data-path="${esc(path)}">${header}${children}</div>`;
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
    `<strong>${esc(D.token.requester)}</strong>`;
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
        <div class="cell-title">${esc(item.username)}</div>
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
    desc: `Sesi <span class="mono">${esc(item.doc_code)}</span> milik <strong>${esc(item.username)}</strong> ` +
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
    if (D.historyStatus !== "ALL" && req.status !== D.historyStatus) return false;
    if (!query) return true;
    return [req.doc_code, req.title, req.requester, req.reason]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(query));
  });

  const tbody = document.getElementById("historyRows");
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="7"><div class="empty">Belum ada permintaan yang cocok.</div></td></tr>';
    return;
  }
  tbody.innerHTML = rows.map((req) => `
    <tr>
      <td class="mono">#${req.id}</td>
      <td>
        <div class="cell-title mono">${esc(req.doc_code)}</div>
        <div class="cell-meta">${esc(req.title)}</div>
      </td>
      <td>${esc(req.requester)}</td>
      <td class="nowrap">${esc(req.duration_hours)} jam</td>
      <td>${badge(req.status)}</td>
      <td class="cell-meta nowrap">${esc(fmtDate(req.created_at))}</td>
      <td class="cell-meta prewrap">${req.reviewer_note ? esc(req.reviewer_note) : "—"}</td>
    </tr>`).join("");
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
document.getElementById("queue").addEventListener("click", (event) => {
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
  const approveBtn = event.target.closest("[data-approve-new]");
  const rejectBtn = event.target.closest("[data-reject-new]");
  if (approveBtn) {
    const id = Number(approveBtn.getAttribute("data-approve-new"));
    openDialog({
      title: "Setujui dokumen baru",
      desc: "Tentukan departemen tujuan. Kode dokumen akan dibuat otomatis.",
      fields: [
        { name: "folder", label: "Folder/departemen (pilih)", type: "select", required: true,
          options: D.folders.map((f) => ({ value: f, label: f }))
            .concat([{ value: "__new__", label: "Buat folder baru..." }]) },
        { name: "new_folder", label: "Nama folder baru (jika buat baru)", placeholder: "OPS" },
        { name: "doc_code", label: "Kode dokumen (opsional)", placeholder: "DC-OPS-XXXX" },
      ],
      confirm: "Setujui",
      onSubmit: async (values) => {
        const department = (values.new_folder && values.new_folder.trim())
          ? values.new_folder.trim()
          : (values.folder === "__new__" ? "" : values.folder);
        if (!department) { toast("Nama folder/departemen wajib diisi.", "err"); return; }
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
    const folder = event.target.closest("[data-toggle]");
    if (!folder) return;
    const path = folder.getAttribute("data-toggle");
    if (D.expanded.has(path)) D.expanded.delete(path);
    else D.expanded.add(path);
    renderTree();
  });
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
