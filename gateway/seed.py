"""Data demo + inisialisasi instalasi produksi."""
import os
import re
from pathlib import Path

from . import clock
from .demo_docs import write_docx, write_pdf, write_text, write_xlsx
from .errors import ApiError
from .service import (
    MIN_PASSWORD_LEN, _check_password, _hash_password, normalize_smb_base)

# Departemen bisa dikelola IT dari UI; kode ini juga dipakai sebagai folder
# default saat dokumen baru disetujui.
DEPARTMENTS = [
    ("FIN", "Finance"),
    ("OPS", "Operasional"),
    ("HR", "Human Resources"),
]

# Pegawai hanya melihat dokumen departemennya sendiri (FIN/OPS/HR);
# Dokumen Control dan IT melihat semua departemen.
USERS = [
    ("budi", "Budi Santoso", "budi@example.local", "USER", "FIN"),
    ("sari", "Sari Wulandari", "sari@example.local", "USER", "OPS"),
    ("dewi", "Dewi (Dokumen Control)", "dewi@example.local", "DOC_CONTROL", ""),
    ("it", "IT Administrator", "it@example.local", "ADMIN", ""),
]

# Tipe dokumen awal; IT bisa menambah/mengubah dari halaman Administrator.
DOCUMENT_TYPES = [
    ("SOP", "SOP / Prosedur", "Standar operasional prosedur"),
    ("LAP", "Laporan", "Laporan periodik"),
    ("FRM", "Formulir", "Formulir pengajuan"),
    ("NTL", "Notulen", "Catatan rapat / notulen"),
    ("LAIN", "Lain-lain", "Dokumen lainnya"),
]

INIT_ADMIN_USERNAME = "admin"
SETUP_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")


def is_initialized(gateway):
    """Instalasi dianggap siap bila wizard/--init pernah selesai.

    Database demo lama (mis. hasil --seed) sudah punya akun ADMIN walau belum
    punya penanda initialized_at; instalasi seperti itu tidak boleh dipaksa
    melewati wizard lagi.
    """
    conn = gateway.db.conn()
    if conn.execute(
            "SELECT 1 FROM settings WHERE key = 'initialized_at'").fetchone():
        return True
    return conn.execute(
        "SELECT 1 FROM users WHERE role = 'ADMIN' AND active = 1").fetchone() is not None


def setup_status(gateway):
    """Status publik untuk halaman wizard (tanpa data sensitif)."""
    checks = []
    try:
        gateway.db.conn().execute("SELECT 1").fetchone()
        checks.append({"key": "database", "label": "Database",
                       "status": "ok", "detail": "SQLite siap"})
    except Exception:
        checks.append({"key": "database", "label": "Database",
                       "status": "error", "detail": "Tidak bisa diakses"})

    for key, label, root in (
            ("doc_root", "Folder DOC-CONTROL", gateway.storage.doc_root),
            ("work_root", "Folder WORK-AREA", gateway.storage.work_root)):
        path = Path(root)
        writable = path.is_dir() and os.access(path, os.W_OK)
        checks.append({
            "key": key, "label": label,
            "status": "ok" if writable else "error",
            "detail": "Siap ditulis" if writable else "Tidak bisa ditulis",
        })

    antivirus = gateway.scanner.describe() or {}
    mode = antivirus.get("mode") or "off"
    if mode in ("off", "unavailable"):
        checks.append({"key": "antivirus", "label": "Antivirus",
                       "status": "warn",
                       "detail": "Belum aktif — unggahan tidak dipindai"})
    else:
        checks.append({"key": "antivirus", "label": "Antivirus",
                       "status": "ok",
                       "detail": "ClamAV (%s)" % mode})

    return {
        "initialized": is_initialized(gateway),
        "suggested_username": INIT_ADMIN_USERNAME,
        "min_password_length": MIN_PASSWORD_LEN,
        "checks": checks,
    }


def complete_setup(gateway, username, display_name, password,
                   work_smb_base="", doc_smb_base=""):
    """Buat akun ADMIN pertama + setelan awal dari wizard, sekali saja."""
    if is_initialized(gateway):
        raise ApiError(403, "setup_locked",
                       "Penyiapan awal sudah selesai. Silakan masuk.")

    username = (username or "").strip().lower()
    display_name = (display_name or "").strip()
    if not SETUP_USERNAME_RE.match(username):
        raise ApiError(
            400, "invalid_username",
            "Username 3-32 karakter: huruf kecil, angka, titik, garis bawah, atau strip.")
    if not display_name:
        raise ApiError(400, "invalid_input", "Nama administrator wajib diisi.")
    if len(display_name) > 80:
        raise ApiError(400, "invalid_input", "Nama maksimal 80 karakter.")
    _check_password(password)
    work = normalize_smb_base(work_smb_base)
    doc = normalize_smb_base(doc_smb_base)

    now_iso = clock.iso(gateway.now())
    with gateway.db.write() as conn:
        # Cek ulang di dalam transaksi: dua wizard tidak boleh sama-sama menang.
        if conn.execute(
                "SELECT 1 FROM settings WHERE key = 'initialized_at'").fetchone() \
                or conn.execute(
                    "SELECT 1 FROM users WHERE role = 'ADMIN' AND active = 1"
                ).fetchone():
            raise ApiError(409, "setup_locked",
                           "Penyiapan awal sudah selesai. Silakan masuk.")

        if conn.execute("SELECT 1 FROM users WHERE username = ?",
                        (username,)).fetchone():
            raise ApiError(409, "duplicate_user",
                           "Username sudah dipakai. Pilih username lain.")
        conn.execute(
            "INSERT INTO users (username, display_name, email, role,"
            " department, active, password_hash, created_at)"
            " VALUES (?, ?, '', 'ADMIN', '', 1, ?, ?)",
            (username, display_name, _hash_password(password), now_iso))
        for code, name in DEPARTMENTS:
            conn.execute(
                "INSERT OR IGNORE INTO departments (code, name, active, created_at)"
                " VALUES (?, ?, 1, ?)", (code, name, now_iso))
        if conn.execute("SELECT COUNT(*) FROM document_types").fetchone()[0] == 0:
            for code, name, desc in DOCUMENT_TYPES:
                conn.execute(
                    "INSERT INTO document_types (code, name, description, active,"
                    " created_at) VALUES (?, ?, ?, 1, ?)",
                    (code, name, desc, now_iso))
        for key, value in (("work_smb_base", work), ("doc_smb_base", doc)):
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value, updated_at)"
                " VALUES (?, ?, ?)", (key, value, now_iso))
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at)"
            " VALUES ('initialized_at', ?, ?)", (now_iso, now_iso))
        gateway._audit(conn, username, "setup.completed", "settings", "first_run",
                       {"work_smb_base": work, "doc_smb_base": doc})

    return gateway.login(username, password)


def initialize(gateway):
    """Siapkan instalasi produksi: satu akun ADMIN, tanpa file/data demo.

    Password admin dibaca dari env ``DOCGW_ADMIN_PASSWORD``. Departemen dan tipe
    dokumen default ikut dibuat (bisa diubah IT setelah login). Penanda
    ``initialized_at`` di tabel settings membuat proses ini tidak pernah
    mengulang pembuatan akun, jadi user yang sudah dihapus tidak muncul lagi
    saat container restart.

    Return True bila benar-benar melakukan inisialisasi.
    """
    import os

    conn = gateway.db.conn()
    marker = conn.execute(
        "SELECT value FROM settings WHERE key = 'initialized_at'").fetchone()
    if marker is not None:
        return False
    password = os.environ.get("DOCGW_ADMIN_PASSWORD") or ""
    if len(password) < 6:
        raise ValueError(
            "Set DOCGW_ADMIN_PASSWORD (minimal 6 karakter) sebelum --init.")

    now_iso = clock.iso(gateway.now())
    conn.execute(
        "INSERT OR IGNORE INTO users (username, display_name, email, role,"
        " department, active, password_hash, created_at)"
        " VALUES (?, ?, '', 'ADMIN', '', 1, ?, ?)",
        (INIT_ADMIN_USERNAME, "Administrator", _hash_password(password), now_iso))
    for code, name in DEPARTMENTS:
        conn.execute(
            "INSERT OR IGNORE INTO departments (code, name, active, created_at)"
            " VALUES (?, ?, 1, ?)", (code, name, now_iso))
    if conn.execute("SELECT COUNT(*) FROM document_types").fetchone()[0] == 0:
        for code, name, desc in DOCUMENT_TYPES:
            conn.execute(
                "INSERT INTO document_types (code, name, description, active, created_at)"
                " VALUES (?, ?, ?, 1, ?)", (code, name, desc, now_iso))
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
        ("initialized_at", now_iso, now_iso))
    conn.commit()
    return True


def _sop_gudang(path):
    return write_docx(path, [
        ("SOP Operasional Gudang", "Heading1"),
        ("Revisi 3 - dokumen contoh (dummy) untuk uji Edit Gateway.", None),
        ("", None),
        ("1. Penerimaan barang", "Heading2"),
        ("Cocokkan surat jalan dengan PO sebelum barang masuk rak.", None),
        ("2. Penyimpanan", "Heading2"),
        ("Gunakan FIFO/FEFO dan catat lokasi rak pada kartu stok.", None),
        ("3. Pengeluaran barang", "Heading2"),
        ("Barang keluar hanya dengan permintaan tertulis dari departemen.", None),
        ("", None),
        ("Catatan: ubah salah satu langkah di atas, simpan, lalu submit", None),
        ("untuk menguji alur tulis balik ke DOC-CONTROL.", None),
    ])


def _laporan_bulanan(path):
    return write_xlsx(path, "Realisasi", [
        ["Bulan", "Anggaran", "Realisasi", "Deviasi"],
        ["Januari", 120000000, 118000000, -2000000],
        ["Februari", 125000000, 131500000, 6500000],
        ["Maret", 130000000, 127250000, -2750000],
        ["April", 130000000, 130000000, 0],
        ["Total", 505000000, 506750000, 1750000],
    ], widths=[16, 16, 16, 14])


def _form_cuti(path):
    return write_pdf(path, [
        "FORM PENGAJUAN CUTI",
        "PT Contoh Nusantara",
        "",
        "Nama        : ______________________________",
        "NIK         : ______________________________",
        "Departemen  : ______________________________",
        "Tanggal     : ____ / ____ / ________",
        "Jenis cuti  : [ ] Tahunan  [ ] Sakit  [ ] Khusus",
        "",
        "Alasan:",
        "________________________________________________",
        "________________________________________________",
        "",
        "Disetujui atasan: ____________________",
    ], title="Form Pengajuan Cuti")


def _catatan_rapat(path):
    return write_text(path, (
        "CATATAN RAPAT MINGGUAN - DOKUMEN CONTOH\n"
        "=======================================\n\n"
        "Tanggal : 5 Desember 2026\n"
        "Peserta : Budi, Sari, Dewi\n\n"
        "Agenda:\n"
        "1. Evaluasi stok gudang\n"
        "2. Rencana revisi SOP\n\n"
        "Tindak lanjut:\n"
        "- Budi: rekap stok minggu ke-1\n"
        "- Sari: draft revisi SOP\n\n"
        "Silakan tambah catatan di sini, simpan, lalu submit.\n"
    ))


# code, judul, departemen, path relatif, pembuat isi dummy
DOCUMENTS = [
    ("DC-OPS-001", "SOP Operasional Gudang", "OPS",
     "sop/sop-operasional-gudang.docx", _sop_gudang),
    ("DC-FIN-002", "Laporan Bulanan Finance", "FIN",
     "finance/laporan-bulanan.xlsx", _laporan_bulanan),
    ("DC-HR-003", "Form Pengajuan Cuti", "HR",
     "hr/form-pengajuan-cuti.pdf", _form_cuti),
    ("DC-OPS-004", "Catatan Rapat Mingguan", "OPS",
     "sop/catatan-rapat-mingguan.txt", _catatan_rapat),
]


def write_document_files(doc_root):
    """(Re)buat semua file dummy di DOC-CONTROL. Return daftar path."""
    doc_root = Path(doc_root)
    written = []
    for _code, _title, _dept, nas_path, build in DOCUMENTS:
        written.append(build(doc_root / nas_path))
    return written


def seed(gateway):
    conn = gateway.db.conn()
    now_iso = clock.iso(gateway.now())

    for username, display_name, email, role, department in USERS:
        conn.execute(
            "INSERT OR IGNORE INTO users (username, display_name, email, role,"
            " department, active, password_hash, created_at)"
            " VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
            (username, display_name, email, role, department,
             _hash_password("password123"), now_iso))
    # Pastikan user lama (tanpa password_hash) mendapat password default.
    for username, _dn, _em, _role, _dept in USERS:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE username = ? AND "
            "(password_hash IS NULL OR password_hash = '')",
            (_hash_password("password123"), username))
    # Backfill departemen untuk user demo lama yang belum punya departemen.
    for username, _dn, _em, _role, department in USERS:
        if department:
            conn.execute(
                "UPDATE users SET department = ? WHERE username = ? AND "
                "(department IS NULL OR department = '')",
                (department, username))

    # departemen default (IT bisa tambah/edit dari halaman Administrator)
    for code, name in DEPARTMENTS:
        conn.execute(
            "INSERT OR IGNORE INTO departments (code, name, active, created_at)"
            " VALUES (?, ?, 1, ?)", (code, name, now_iso))

    # tipe dokumen default (IT bisa tambah/edit)
    existing = conn.execute("SELECT COUNT(*) FROM document_types").fetchone()[0]
    if existing == 0:
        for code, name, desc in DOCUMENT_TYPES:
            conn.execute(
                "INSERT INTO document_types (code, name, description, active, created_at)"
                " VALUES (?, ?, ?, 1, ?)", (code, name, desc, now_iso))

    from .storage import sha256_file
    for doc_code, title, department, nas_path, build in DOCUMENTS:
        existing = conn.execute("SELECT id FROM documents WHERE doc_code = ?",
                                (doc_code,)).fetchone()
        target = gateway.storage.doc_root / nas_path
        if not target.exists():
            build(target)
        # sinkronkan hash dengan isi file di root (DOC-CONTROL) agar daftar
        # dokumen selalu sesuai dengan file yang benar-benar ada
        current_hash = sha256_file(target)
        if existing is None:
            conn.execute(
                "INSERT INTO documents (doc_code, title, department, nas_path,"
                " current_hash, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'AVAILABLE', ?)",
                (doc_code, title, department, nas_path, current_hash, now_iso))
        else:
            conn.execute(
                "UPDATE documents SET current_hash = ?, nas_path = ? WHERE id = ?",
                (current_hash, nas_path, existing["id"]))
    return True


def reset_demo_files(gateway):
    """Kembalikan isi file otoritatif ke versi awal (untuk demo ulang)."""
    for doc_code, title, department, nas_path, build in DOCUMENTS:
        target = build(gateway.storage.doc_root / nas_path)
        from .storage import sha256_file
        conn = gateway.db.conn()
        row = conn.execute("SELECT id FROM documents WHERE doc_code = ?",
                           (doc_code,)).fetchone()
        if row:
            conn.execute("UPDATE documents SET current_hash = ? WHERE id = ?",
                         (sha256_file(target), row["id"]))
