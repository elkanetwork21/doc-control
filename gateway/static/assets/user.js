/* Halaman pegawai: dokumen, sesi edit, redeem token, riwayat permintaan. */

"use strict";

const U = {
  docs: [],
  requests: [],
  checkouts: [],
  filter: "ALL",
  query: "",
  types: [],
  uploads: [],
};

const ACTIVE_REQUEST_STATUS = ["PENDING", "APPROVED"];

async function load(quiet) {
  try {
    const [documents, requests, checkouts, types, uploads] = await Promise.all([
      api("api/documents"),
      api("api/requests?scope=mine"),
      api("api/checkouts?scope=mine"),
      api("api/document-types"),
      api("api/new-documents?scope=mine"),
    ]);
    U.docs = documents.documents || [];
    U.requests = requests.requests || [];
    U.checkouts = checkouts.checkouts || [];
    U.types = types.document_types || [];
    U.uploads = uploads.requests || [];
    render();
    renderUploads();
  } catch (err) {
    if (!quiet) toast("Gagal memuat data: " + err.message, "err");
  }
}

function render() {
  renderKpis();
  renderDocs();
  renderSessions();
  renderHistory();
  renderUploadForm();
  renderUploads();
  updateCountdowns();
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
    return [doc.doc_code, doc.title, doc.department]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(query));
  });

  const tbody = document.getElementById("docRows");
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="4"><div class="empty">Tidak ada dokumen yang cocok.</div></td></tr>';
    return;
  }

  tbody.innerHTML = rows.map((doc) => {
    const action = doc.status === "AVAILABLE"
      ? `<button class="btn sm" data-request="${esc(doc.doc_code)}">Minta edit</button>`
      : '<span class="muted small">menunggu selesai</span>';
    return "<tr>" +
      `<td><div class="cell-title mono">${esc(doc.doc_code)}</div>` +
      `<div class="cell-meta">${esc(doc.title)}</div></td>` +
      `<td>${esc(doc.department || "—")}</td>` +
      `<td>${badge(doc.status)}</td>` +
      `<td class="right">${action}</td>` +
      "</tr>";
  }).join("");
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
        placeholder: "Contoh: update prosedur penerimaan barang",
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

/* --------------------------------------------------------------- sessions */
function renderSessions() {
  const active = U.checkouts.filter((item) => item.status === "ACTIVE");
  const box = document.getElementById("sessions");
  if (!active.length) {
    box.innerHTML = `<div class="empty"><strong>Belum ada sesi edit</strong>` +
      "Setelah token di-redeem, file salinan muncul di sini beserta sisa waktunya.</div>";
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
document.getElementById("redeemForm").addEventListener("submit", async (event) => {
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
    toast(`Token diterima. Sesi ${checkout.doc_code} aktif sampai ${fmtDate(checkout.expires_at)}.`);
    await load(true);
  } catch (err) {
    toast("Redeem gagal: " + err.message, "err");
  }
});

/* ------------------------------------------------------------- uploads */
function renderUploadForm() {
  const sel = document.getElementById("uploadType");
  if (!sel) return;
  const current = sel.value;
  sel.innerHTML = U.types.map((t) =>
    `<option value="${esc(t.id)}">${esc(t.code)} - ${esc(t.name)}</option>`).join("");
  if (current) sel.value = current;
}

function renderUploads() {
  const box = document.getElementById("uploadList");
  if (!box) return;
  if (!U.uploads.length) {
    box.innerHTML = '<div class="empty">Belum ada unggahan.</div>';
    return;
  }
  box.innerHTML = '<div class="table-wrap"><table><thead><tr><th>File</th><th>Tipe</th><th>Status</th><th>Hasil</th></tr></thead><tbody>' +
    U.uploads.map((u) => {
      const type = u.doc_type ? esc(u.doc_type.code) : "—";
      const result = u.status === "APPROVED"
        ? `<span class="mono">${esc(u.doc_code)}</span> (${esc(u.department)})`
        : (u.status === "REJECTED" ? esc(u.reviewer_note || "ditolak") : "menunggu");
      return `<tr><td>${esc(u.original_filename)}<div class="cell-meta">${esc(u.title)}</div></td>` +
        `<td>${type}</td><td>${badge(u.status)}</td><td>${result}</td></tr>`;
    }).join("") + '</tbody></table></div>';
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
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const fileInput = document.getElementById("uploadFile");
    const file = fileInput.files && fileInput.files[0];
    if (!file) { toast("Pilih file dulu.", "err"); return; }
    try {
      const b64 = await fileToBase64(file);
      await api("api/documents/upload", {
        method: "POST",
        body: {
          filename: file.name,
          content_base64: b64,
          doc_type_id: Number(document.getElementById("uploadType").value),
          title: document.getElementById("uploadTitle").value.trim(),
          reason: document.getElementById("uploadReason").value.trim(),
        },
      });
      toast("Unggahan dikirim, menunggu persetujuan Dokumen Control.", "ok");
      form.reset();
      await load(true);
    } catch (err) {
      toast(err.message || "Gagal mengunggah.", "err");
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
  if (!U.requests.length) {
    box.innerHTML = `<div class="empty"><strong>Belum ada permintaan</strong>` +
      "Mulai dari tombol <em>Minta edit</em> pada daftar dokumen.</div>";
    return;
  }

  box.innerHTML = '<div class="timeline">' + U.requests.map((req) => `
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
    </div>`).join("") + "</div>";
}

/* ------------------------------------------------------------------ wiring */
document.getElementById("docFilters").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-filter]");
  if (!button) return;
  U.filter = button.getAttribute("data-filter");
  document.querySelectorAll("#docFilters button").forEach((btn) => {
    btn.classList.toggle("is-on", btn === button);
  });
  renderDocs();
});

document.getElementById("docSearch").addEventListener("input", (event) => {
  U.query = event.target.value.trim();
  renderDocs();
});

document.getElementById("docRows").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-request]");
  if (button) requestEdit(button.getAttribute("data-request"));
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

initRolePage("USER", load);
