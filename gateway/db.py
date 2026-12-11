"""Skema dan koneksi SQLite.

Kenapa SQLite: POC ini harus bisa jalan tanpa service tambahan. Skema di bawah
kompatibel dengan Postgres (tipe, constraint, partial unique index) sehingga
migrasi nanti hanya soal driver dan tipe AUTOINCREMENT.
"""
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username      TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL,
    email         TEXT,
    role          TEXT NOT NULL CHECK (role IN ('USER', 'DOC_CONTROL', 'ADMIN')),
    department    TEXT NOT NULL DEFAULT '',
    active        INTEGER NOT NULL DEFAULT 1,
    password_hash TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,
    username    TEXT NOT NULL REFERENCES users(username),
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    -- Info perangkat untuk monitoring sesi di halaman IT.
    ip           TEXT NOT NULL DEFAULT '',
    user_agent   TEXT NOT NULL DEFAULT '',
    last_seen_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS sessions_by_user ON sessions(username);

CREATE TABLE IF NOT EXISTS documents (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_code     TEXT NOT NULL UNIQUE,
    title        TEXT NOT NULL,
    department   TEXT NOT NULL DEFAULT '',
    nas_path     TEXT NOT NULL,            -- relatif terhadap root DOC-CONTROL
    current_hash TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'AVAILABLE'
                 CHECK (status IN ('AVAILABLE', 'CHECKED_OUT')),
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL DEFAULT '',
    -- Soft delete (abolish): abolished_at terisi = dokumen diarsipkan dan
    -- disembunyikan dari daftar, abolished_path menunjuk file di arsip
    -- internal supaya bisa di-restore. Status sengaja tidak berubah supaya
    -- DB lama (CHECK constraint status) tetap kompatibel tanpa rebuild.
    abolished_at TEXT,
    abolished_path TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS requests (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id    INTEGER NOT NULL REFERENCES documents(id),
    requester      TEXT NOT NULL REFERENCES users(username),
    reason         TEXT NOT NULL,
    duration_hours REAL NOT NULL,
    status         TEXT NOT NULL DEFAULT 'PENDING'
                   CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'REDEEMED',
                                     'CHECKED_IN', 'CONFLICT', 'EXPIRED', 'CANCELLED')),
    reviewed_by    TEXT REFERENCES users(username),
    reviewed_at    TEXT,
    reviewer_note  TEXT,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS requests_by_doc ON requests(document_id, status);

CREATE TABLE IF NOT EXISTS tokens (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  INTEGER NOT NULL REFERENCES requests(id),
    token_hash  TEXT NOT NULL UNIQUE,
    token_plain TEXT,
    expires_at TEXT NOT NULL,
    max_uses   INTEGER NOT NULL DEFAULT 1,
    uses       INTEGER NOT NULL DEFAULT 0,
    used_at    TEXT,
    revoked_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tokens_by_request ON tokens(request_id);

CREATE TABLE IF NOT EXISTS checkouts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id      INTEGER NOT NULL UNIQUE REFERENCES requests(id),
    document_id     INTEGER NOT NULL REFERENCES documents(id),
    username        TEXT NOT NULL REFERENCES users(username),
    work_path       TEXT NOT NULL,
    base_hash       TEXT NOT NULL,
    checked_out_at  TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    status          TEXT NOT NULL
                    CHECK (status IN ('ACTIVE', 'SUBMITTED', 'CONFLICT',
                                      'EXPIRED', 'REVOKED', 'CANCELLED')),
    closed_at       TEXT
);
-- Kunci utama anti double-checkout: hanya boleh satu checkout ACTIVE per dokumen.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_checkout
    ON checkouts(document_id) WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS audit_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    entity     TEXT NOT NULL,
    entity_id  TEXT,
    meta       TEXT NOT NULL DEFAULT '{}',
    ip         TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_by_entity ON audit_logs(entity, entity_id);

CREATE TABLE IF NOT EXISTS departments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    code       TEXT NOT NULL UNIQUE,
    name       TEXT NOT NULL,
    folder     TEXT NOT NULL DEFAULT '',  -- folder di DOC-CONTROL (relatif)
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_types (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS new_document_requests (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    requester        TEXT NOT NULL REFERENCES users(username),
    original_filename TEXT NOT NULL,
    stored_path      TEXT NOT NULL,
    doc_type_id      INTEGER REFERENCES document_types(id),
    title            TEXT NOT NULL,
    reason           TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'PENDING'
                     CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
    reviewed_by      TEXT REFERENCES users(username),
    reviewed_at      TEXT,
    reviewer_note    TEXT,
    department       TEXT,
    doc_code         TEXT,
    scan_status      TEXT NOT NULL DEFAULT 'NOT_SCANNED',
    scan_engine      TEXT NOT NULL DEFAULT '',
    scan_detail      TEXT NOT NULL DEFAULT '',
    scanned_at       TEXT,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ndr_by_status ON new_document_requests(status);

-- Permintaan abolish (soft delete) dokumen yang sudah terdaftar. File tidak
-- dihapus: saat disetujui, file dipindah ke arsip internal dan baris dokumen
-- ditandai ABOLISHED supaya bisa di-restore.
CREATE TABLE IF NOT EXISTS abolish_requests (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id    INTEGER NOT NULL REFERENCES documents(id),
    requester      TEXT NOT NULL REFERENCES users(username),
    reason         TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'PENDING'
                   CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'CANCELLED')),
    reviewed_by    TEXT REFERENCES users(username),
    reviewed_at    TEXT,
    reviewer_note  TEXT,
    restored_by    TEXT REFERENCES users(username),
    restored_at    TEXT,
    original_path  TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS abolish_by_doc ON abolish_requests(document_id, status);

-- Notifikasi di dalam aplikasi untuk Dokumen Control dan pegawai.
CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    username   TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    title      TEXT NOT NULL,
    body       TEXT NOT NULL DEFAULT '',
    link       TEXT NOT NULL DEFAULT '',
    read_at    TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS notifications_by_user ON notifications(username, id);

-- Path share yang bisa diubah IT dari UI (mengalahkan --smb-base di CLI).
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""


def _connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    # Timpa isi halaman yang dihapus (mis. token/sesi lama) di file database.
    conn.execute("PRAGMA secure_delete=ON")
    return conn


@contextmanager
def _immediate(conn):
    """BEGIN IMMEDIATE = kunci tulis diambil di awal, bukan saat COMMIT."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


class Database:
    """Satu koneksi per thread; tulisan diserialisasi oleh SQLite."""

    def __init__(self, path):
        self.path = str(path)
        conn = _connect(self.path)
        try:
            conn.executescript(SCHEMA)
            # Migrasi DB lama: tambah kolom password_hash & tabel sessions.
            try:
                conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")
            except sqlite3.OperationalError:
                pass
            # Migrasi DB lama: info perangkat pada sesi login.
            for column, ddl in (
                    ("ip", "TEXT NOT NULL DEFAULT ''"),
                    ("user_agent", "TEXT NOT NULL DEFAULT ''"),
                    ("last_seen_at", "TEXT NOT NULL DEFAULT ''")):
                try:
                    conn.execute(f"ALTER TABLE sessions ADD COLUMN {column} {ddl}")
                except sqlite3.OperationalError:
                    pass
            # Sesi lama belum punya last_seen_at; samakan dengan waktu login.
            conn.execute(
                "UPDATE sessions SET last_seen_at = created_at"
                " WHERE last_seen_at IS NULL OR last_seen_at = ''")
            try:
                conn.execute("ALTER TABLE tokens ADD COLUMN token_plain TEXT")
            except sqlite3.OperationalError:
                pass
            # Token dokumen tidak lagi disimpan mentah (hanya hash). Bersihkan
            # sisa plaintext dari database versi lama.
            try:
                conn.execute(
                    "UPDATE tokens SET token_plain = NULL WHERE token_plain IS NOT NULL")
            except sqlite3.OperationalError:
                pass
            # Migrasi DB lama: updated_at dokumen (badge Baru/Diedit < 24 jam).
            # Baris lama diisi dari created_at supaya tidak tiba-tiba "baru".
            try:
                conn.execute(
                    "ALTER TABLE documents ADD COLUMN updated_at"
                    " TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            conn.execute(
                "UPDATE documents SET updated_at = created_at"
                " WHERE updated_at IS NULL OR updated_at = ''")
            # Migrasi DB lama: user punya departemen untuk membatasi dokumen.
            try:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN department TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            # Migrasi DB lama: folder NAS milik departemen (hirarki DOC-CONTROL).
            try:
                conn.execute(
                    "ALTER TABLE departments ADD COLUMN folder TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            # Migrasi DB lama: hasil pemindaian virus pada unggahan dokumen baru.
            for column, ddl in (
                    ("scan_status", "TEXT NOT NULL DEFAULT 'NOT_SCANNED'"),
                    ("scan_engine", "TEXT NOT NULL DEFAULT ''"),
                    ("scan_detail", "TEXT NOT NULL DEFAULT ''"),
                    ("scanned_at", "TEXT")):
                try:
                    conn.execute(
                        f"ALTER TABLE new_document_requests ADD COLUMN {column} {ddl}")
                except sqlite3.OperationalError:
                    pass
            # Migrasi DB lama: kolom soft-delete abolish pada dokumen.
            # Penanda abolish adalah abolished_at (bukan status baru), jadi
            # CHECK constraint status di DB lama tidak perlu diubah.
            try:
                conn.execute(
                    "ALTER TABLE documents ADD COLUMN abolished_at TEXT")
            except sqlite3.OperationalError:
                pass
            try:
                conn.execute(
                    "ALTER TABLE documents ADD COLUMN abolished_path"
                    " TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            try:
                conn.execute("""CREATE TABLE IF NOT EXISTS abolish_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL REFERENCES documents(id),
                    requester TEXT NOT NULL REFERENCES users(username),
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (status IN ('PENDING','APPROVED','REJECTED','CANCELLED')),
                    reviewed_by TEXT REFERENCES users(username),
                    reviewed_at TEXT,
                    reviewer_note TEXT,
                    restored_by TEXT REFERENCES users(username),
                    restored_at TEXT,
                    original_path TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL)""")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS abolish_by_doc"
                    " ON abolish_requests(document_id, status)")
            except sqlite3.OperationalError:
                pass
            conn.execute("""CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                username TEXT NOT NULL REFERENCES users(username),
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                ip TEXT NOT NULL DEFAULT '',
                user_agent TEXT NOT NULL DEFAULT '',
                last_seen_at TEXT NOT NULL DEFAULT ''
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS sessions_by_user ON sessions(username)")
            conn.commit()
        finally:
            conn.close()
        self._local = threading.local()

    def conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = _connect(self.path)
            self._local.conn = conn
        return conn

    @contextmanager
    def write(self):
        with _immediate(self.conn()) as conn:
            yield conn
