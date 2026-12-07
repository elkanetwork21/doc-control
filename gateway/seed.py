"""Data demo + inisialisasi instalasi produksi."""
from pathlib import Path

from . import clock
from .demo_docs import write_docx, write_pdf, write_text, write_xlsx
from .service import _hash_password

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
