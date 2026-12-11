"""Aturan bisnis gateway edit dokumen.

Alur: request -> approve (token) -> redeem (checkout) -> submit (check-in).
Semua perubahan state yang menyentuh file dilakukan dalam satu transaksi DB
(BEGIN IMMEDIATE), sehingga dua permintaan bersamaan tidak bisa sama-sama
menang.
"""
import base64
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

from . import clock
from .db import SCHEMA
from .antivirus import (
    STATUS_INFECTED, STATUS_UNAVAILABLE, AntivirusScanner)
from . import mailer
from .errors import ApiError, StorageError
from .storage import is_nas_metadata, strip_nas_stream

TOKEN_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # tanpa I, O, 0, 1
MAX_DURATION_HOURS = 168.0
MAX_REASON_LEN = 500
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 256
# Sesi login: token acak disimpan sebagai hash, masa berlaku bisa diatur IT.
SESSION_HOURS = max(1.0, float(os.environ.get("DOCGW_SESSION_HOURS", "12")))
# last_seen_at cukup diperbarui sekali per menit, bukan di setiap request.
SESSION_TOUCH_SECONDS = 60
# Batas percobaan login (per akun+IP dan per IP) untuk menahan brute force.
LOGIN_MAX_FAILURES = 5
LOGIN_IP_MAX_FAILURES = 20
LOGIN_WINDOW_SECONDS = 15 * 60
# Kolom template impor pengguna, urutannya dipakai juga oleh file CSV.
USER_TEMPLATE_COLUMNS = ("username", "display_name", "email", "role",
                         "department", "password")
# Baris contoh di template; username berawalan "contoh." dilewati saat impor.
USER_TEMPLATE_SAMPLE = ("contoh.user", "Contoh Pengguna",
                        "contoh@perusahaan.local", "USER", "FIN",
                        "password123")
MAX_IMPORT_USERS = 500
# Kolom template impor tipe dokumen, urutannya dipakai juga oleh file CSV.
DOCTYPE_TEMPLATE_COLUMNS = ("code", "name", "description", "active")
# Baris contoh di template; kode berawalan "CONTOH." dilewati saat impor.
DOCTYPE_TEMPLATE_SAMPLE = ("CONTOH.TIPE", "Contoh Tipe Dokumen",
                           "Baris contoh; dilewati otomatis saat impor", "1")
MAX_IMPORT_DOC_TYPES = 500
DEPARTMENT_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,19}$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,31}$")
DOC_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}$")

# Path share NAS: UNC \\NAS\SHARE[\sub] atau drive W:[\sub].
SETTINGS_KEYS = ("doc_smb_base", "work_smb_base")
# Folder fisik di server/mount NAS (bisa diubah IT, berlaku tanpa restart).
ROOT_SETTINGS_KEYS = ("doc_root", "work_root")
# Notifikasi email (SMTP) yang diatur dari halaman IT.
EMAIL_SETTINGS_KEYS = (
    "smtp_host", "smtp_port", "smtp_username", "smtp_password",
    "smtp_from", "smtp_security")
ALL_SETTINGS_KEYS = SETTINGS_KEYS + ROOT_SETTINGS_KEYS + EMAIL_SETTINGS_KEYS
# Batas daftar folder pada pemilih folder halaman IT (sisanya ketik manual).
BROWSE_MAX_ENTRIES = 300
SMB_PATH_RE = re.compile(
    r'^(\\\\[^\\\s]+\\[^\\\s]+(\\[^\\/:*?"<>|]+)*'
    r'|[A-Za-z]:(\\[^\\/:*?"<>|]+)*)$')


def device_label(user_agent):
    """Ringkasan perangkat dari User-Agent untuk monitoring sesi IT."""
    ua = str(user_agent or "").strip()
    if not ua:
        return "Tidak dikenal"
    low = ua.lower()
    if "edg/" in low or "edge/" in low:
        browser = "Edge"
    elif "opr/" in low or "opera" in low:
        browser = "Opera"
    elif "firefox/" in low:
        browser = "Firefox"
    elif "chrome/" in low or "crios/" in low:
        browser = "Chrome"
    elif "safari/" in low and "version/" in low:
        browser = "Safari"
    elif "python" in low or "curl/" in low or "wget/" in low:
        browser = "Klien API"
    else:
        browser = "Browser"
    if "windows" in low:
        system = "Windows"
    elif "android" in low:
        system = "Android"
    elif "iphone" in low or "ipad" in low or "ios" in low:
        system = "iOS"
    elif "mac os" in low or "macintosh" in low:
        system = "macOS"
    elif "linux" in low:
        system = "Linux"
    else:
        system = ""
    return f"{browser} · {system}" if system else browser


def _person_label(name, department):
    """Nama pemohon + departemen untuk email, mis. "Budi (FR)"."""
    name = (name or "").strip() or "-"
    department = (department or "").strip()
    return f"{name} ({department})" if department else name


def normalize_smb_base(value):
    """Rapikan path share dari UI; kosong berarti belum diatur."""
    text = (value or "").strip().replace("/", "\\").rstrip("\\")
    if not text:
        return ""
    if not SMB_PATH_RE.match(text):
        raise ApiError(
            400, "invalid_path",
            r'Path harus UNC (\\NAS\SHARE) atau drive (W:). Contoh: \\NAS\WORK-AREA')
    return text


def container_mount_hint():
    """Ingatkan soal bind mount saat gateway jalan di Docker.

    Container hanya melihat folder yang di-mount, jadi path NAS di host
    (mis. /volume1/PR-DATA/...) tidak akan ditemukan sebelum di-mount.
    """
    if not Path("/.dockerenv").exists():
        return ""
    return (" Gateway berjalan di Docker dan hanya melihat folder yang di-mount: "
            "tambahkan bind mount di docker-compose.yml (mis. "
            "/volume1/PR-DATA:/nas/PR-DATA), jalankan ulang container, lalu "
            "pilih path di dalam container (/nas/PR-DATA/...).")


def normalize_root_path(value):
    """Folder fisik di server: harus absolut, sudah ada, dan bisa ditulis.

    Sengaja tidak membuat folder baru: kalau mount NAS belum terpasang,
    mkdir diam-diam akan membuat folder lokal yang salah.
    """
    text = (value or "").strip()
    if not text:
        return ""
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise ApiError(
            400, "invalid_path",
            "Folder di server harus path absolut, mis. /volume1/DOC-CONTROL.")
    try:
        resolved = path.resolve()
    except OSError:
        raise ApiError(400, "invalid_path", f"Path tidak valid: {text}")
    if not resolved.is_dir():
        raise ApiError(
            400, "path_not_found",
            f"Folder tidak ditemukan di server: {resolved}. "
            "Pastikan mount NAS sudah terpasang." + container_mount_hint())
    if not os.access(resolved, os.W_OK):
        raise ApiError(
            400, "path_not_writable",
            f"Folder tidak bisa ditulis proses gateway: {resolved}.")
    return str(resolved)


def new_token_plain():
    raw = "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(12))
    return "DC-" + "-".join(raw[i:i + 4] for i in range(0, 12, 4))


def hash_token(plain):
    return hashlib.sha256(plain.strip().upper().encode()).hexdigest()


# Format: pbkdf2_sha256$<iterations>$<salt hex>$<hash hex>. PBKDF2 lambat
# dengan sengaja supaya hash bocor tidak bisa di-brute force secepat SHA-256.
PBKDF2_ITERATIONS = 260000
PBKDF2_PREFIX = "pbkdf2_sha256"


def _hash_password(password, iterations=PBKDF2_ITERATIONS):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", str(password or "").encode("utf-8"),
        bytes.fromhex(salt), iterations)
    return f"{PBKDF2_PREFIX}${iterations}${salt}${digest.hex()}"


def _password_needs_rehash(stored):
    if not stored:
        return True
    if not stored.startswith(PBKDF2_PREFIX + "$"):
        return True  # hash lama (SHA-256 cepat) atau kosong
    try:
        iterations = int(stored.split("$", 3)[1])
    except (IndexError, ValueError):
        return True
    return iterations < PBKDF2_ITERATIONS


def _verify_password(password, stored):
    """Bandingkan password dengan hash lama (sha256 salt:hash) maupun PBKDF2."""
    if not stored:
        return False
    if stored.startswith(PBKDF2_PREFIX + "$"):
        try:
            _prefix, iterations, salt, expected = stored.split("$", 3)
            digest = hashlib.pbkdf2_hmac(
                "sha256", str(password or "").encode("utf-8"),
                bytes.fromhex(salt), int(iterations))
        except (ValueError, IndexError):
            return False
        return hmac.compare_digest(digest.hex(), expected)
    if ":" not in stored:
        return False
    salt, expected = stored.split(":", 1)
    digest = hashlib.sha256((salt + ":" + (password or "")).encode()).hexdigest()
    return hmac.compare_digest(digest, expected)


def _check_password(password, username=None):
    text = str(password or "")
    if not text or len(text) < MIN_PASSWORD_LEN:
        raise ApiError(400, "invalid_password",
                       f"Password minimal {MIN_PASSWORD_LEN} karakter.")
    if len(text) > MAX_PASSWORD_LEN:
        raise ApiError(400, "invalid_password",
                       f"Password maksimal {MAX_PASSWORD_LEN} karakter.")
    if username and text.strip().lower() == str(username).strip().lower():
        raise ApiError(400, "invalid_password",
                       "Password tidak boleh sama dengan username.")


def session_key(token):
    """Token sesi disimpan sebagai hash: bocornya database bukan sesi hidup."""
    return hashlib.sha256(("editgw-session:" + str(token or "")).encode()).hexdigest()


# Hash tiruan untuk menyamakan waktu respons saat username tidak dikenal.
_DUMMY_PASSWORD_HASH = _hash_password(secrets.token_hex(16))


class _LoginThrottle:
    """Penghitung percobaan login gagal di memori proses.

    Cukup untuk satu gateway; bila nanti multi-node, pindahkan ke tabel DB
    atau Redis.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._hits = {}

    def remaining(self, keys):
        now = time.monotonic()
        with self._lock:
            self._purge(now)
            blocked = []
            for key, limit in keys:
                entry = self._hits.get(key)
                if entry and entry[0] >= limit:
                    blocked.append(
                        max(1, int(entry[1] + LOGIN_WINDOW_SECONDS - now)))
            return max(blocked) if blocked else 0

    def fail(self, keys):
        now = time.monotonic()
        with self._lock:
            self._purge(now)
            for key, _limit in keys:
                count, _started = self._hits.get(key, (0, now))
                self._hits[key] = (count + 1, now)

    def reset(self, keys):
        with self._lock:
            for key, _limit in keys:
                self._hits.pop(key, None)

    def _purge(self, now):
        stale = [key for key, (_count, started) in self._hits.items()
                 if now - started > LOGIN_WINDOW_SECONDS]
        for key in stale:
            self._hits.pop(key, None)


class Gateway:
    def __init__(self, db, storage, token_ttl_hours=24.0, now=None,
                 scanner=None):
        self.db = db
        self.storage = storage
        self.token_ttl_hours = float(token_ttl_hours)
        self.now = now or clock.utcnow
        # None = ikuti konfigurasi env (DOCGW_AV_*). Test boleh menyuntik
        # scanner palsu supaya hasilnya deterministik.
        self.scanner = scanner if scanner is not None else AntivirusScanner.from_env()
        self._login_throttle = _LoginThrottle()

    # ------------------------------------------------------------------ util
    def _actor(self, username):
        if not username:
            raise ApiError(401, "unauthenticated",
                           "Sesi tidak valid. Silakan masuk kembali.")
        row = self.db.conn().execute(
            "SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            raise ApiError(401, "unauthenticated",
                           "Sesi tidak valid. Silakan masuk kembali.")
        if not row["active"]:
            raise ApiError(403, "forbidden", f"User nonaktif: {username}")
        return row

    @staticmethod
    def _need(actor, *roles):
        if actor["role"] not in roles:
            raise ApiError(403, "forbidden",
                           f"Aksi ini hanya untuk role: {', '.join(roles)}.")

    @staticmethod
    def _department_of(row):
        return (row["department"] or "").strip().upper()

    @staticmethod
    def _department_payload(row):
        return {
            "id": row["id"],
            "code": row["code"],
            "name": row["name"],
            "folder": row["folder"] or "",
            "active": bool(row["active"]),
            "created_at": row["created_at"],
        }

    @staticmethod
    def _normalize_department_code(code):
        text = (code or "").strip().upper()
        if not DEPARTMENT_CODE_RE.match(text):
            raise ApiError(
                400, "invalid_department_code",
                "Kode departemen 2-20 karakter: huruf, angka, garis bawah, strip.")
        return text

    def _require_department(self, code):
        """Pastikan kode departemen ada dan aktif (dipakai user & dokumen)."""
        code = (code or "").strip().upper()
        if not code:
            raise ApiError(400, "invalid_department", "Departemen wajib diisi.")
        row = self.db.conn().execute(
            "SELECT * FROM departments WHERE code = ? AND active = 1", (code,)).fetchone()
        if row is None:
            raise ApiError(400, "invalid_department",
                           f"Departemen {code} tidak terdaftar atau nonaktif.")
        return row

    # ------------------------------------------------- hirarki folder NAS
    # Struktur folder asli: <DEPARTEMEN>/<JENIS DOKUMEN>/file. Nama folder
    # departemen dipakai sebagai identitas departemen, jadi pencocokan di bawah
    # ini sengaja longgar: penomoran di depan dan tanda baca diabaikan.
    @staticmethod
    def _name_key(text):
        """Kunci longgar: "1. FINANCE" dan "Finance" sama-sama jadi "finance"."""
        text = re.sub(r"^[0-9]+[.)\-_\s]*", "", (text or "").strip().casefold())
        return re.sub(r"[^0-9a-z]+", "", text)

    @classmethod
    def _folder_key(cls, path):
        parts = [part for part in (path or "").replace("\\", "/").split("/") if part]
        return "/".join(cls._name_key(part) for part in parts)

    @classmethod
    def _folder_part(cls, text):
        """Nama folder yang aman dibuat di NAS dari nama bebas."""
        cleaned = re.sub(r'[\\/:*?"<>|]+', " ", text or "")
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
        return cleaned[:80]

    @classmethod
    def _normalize_department_folder(cls, value):
        """Folder departemen disimpan relatif terhadap folder DOC-CONTROL."""
        raw = (value or "").strip().replace("\\", "/")
        if not raw:
            return ""
        if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
            raise ApiError(
                400, "invalid_path",
                "Folder departemen harus relatif terhadap folder DOC-CONTROL, "
                "mis. FINANCE atau 1.1. DOKUMEN PRW/FINANCE.")
        parts = [part for part in raw.strip("/").split("/") if part]
        if any(part in (".", "..") for part in parts):
            raise ApiError(400, "invalid_path", "Folder departemen tidak valid.")
        return "/".join(parts)

    @classmethod
    def _department_index(cls, rows):
        """Peta folder/nama -> kode departemen untuk membaca isi DOC-CONTROL."""
        by_path, by_name = {}, {}
        for row in rows:
            key = cls._name_key(row["code"])
            if key:
                by_name.setdefault(key, row["code"])
        for row in rows:
            folder = (row["folder"] or "").rstrip("/")
            for text in (row["name"], folder.rsplit("/", 1)[-1]):
                key = cls._name_key(text)
                if key:
                    by_name.setdefault(key, row["code"])
            if folder:
                by_path[cls._folder_key(folder)] = row["code"]
        return by_path, by_name

    @classmethod
    def _match_department(cls, relative_dir, by_path, by_name):
        """Cocokkan folder departemen terdekat dari root: (kode, path folder).

        Dicek dari yang paling dekat root supaya subfolder jenis dokumen yang
        kebetulan bernama sama dengan departemen lain tidak mengambil alih.
        """
        parts = [part for part in (relative_dir or "").replace("\\", "/").split("/")
                 if part]
        for size in range(1, len(parts) + 1):
            candidate = parts[:size]
            path = "/".join(candidate)
            code = by_path.get("/".join(cls._name_key(part) for part in candidate))
            if code:
                return code, path
            code = by_name.get(cls._name_key(candidate[-1]))
            if code:
                return code, path
        return "", ""

    @classmethod
    def _resolve_department(cls, relative_dir, by_path, by_name):
        return cls._match_department(relative_dir, by_path, by_name)[0]

    @classmethod
    def _new_department_code(cls, folder_name, taken):
        """Kode departemen dari nama folder; unik dan sesuai aturan kode."""
        base = re.sub(r"^[0-9]+[.)\-_\s]*", "", (folder_name or "").strip())
        base = re.sub(r"[^A-Za-z0-9]+", "_", base).strip("_").upper() or "DEP"
        if len(base) < 2:
            base = "DEP"
        base = base[:18]
        code = base
        counter = 2
        while code in taken:
            suffix = "_%d" % counter
            code = base[:20 - len(suffix)] + suffix
            counter += 1
        return code

    def _need_department(self, actor, doc):
        """Pegawai hanya boleh menyentuh dokumen departemennya sendiri.

        Dokumen Control dan IT sengaja tidak dibatasi supaya tetap bisa
        meninjau dan memantau semua departemen.
        """
        if actor["role"] != "USER":
            return
        own = self._department_of(actor)
        if not own or own != self._department_of(doc):
            raise ApiError(403, "forbidden",
                           "Dokumen ini bukan milik departemen Anda.")

    def _audit(self, conn, actor, action, entity, entity_id, meta=None):
        conn.execute(
            "INSERT INTO audit_logs (actor, action, entity, entity_id, meta, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (actor, action, entity, str(entity_id),
             json.dumps(meta or {}, ensure_ascii=False), clock.iso(self.now())))

    @staticmethod
    def _document(conn, doc_id=None, doc_code=None):
        if doc_id is not None:
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        else:
            row = conn.execute("SELECT * FROM documents WHERE doc_code = ?",
                               (doc_code,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Dokumen tidak ditemukan.")
        return row

    @staticmethod
    def _request(conn, request_id):
        row = conn.execute(
            "SELECT r.*, d.doc_code, d.title, d.nas_path, d.status AS doc_status,"
            " u.display_name AS requester_name, u.department AS requester_department,"
            " t.id AS token_id, t.expires_at AS token_expires_at, t.uses AS token_uses,"
            " t.used_at AS token_used_at, t.revoked_at AS token_revoked_at"
            " FROM requests r JOIN documents d ON d.id = r.document_id"
            " LEFT JOIN users u ON u.username = r.requester"
            " LEFT JOIN tokens t ON t.request_id = r.id"
            " WHERE r.id = ?", (request_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Permintaan tidak ditemukan.")
        return row

    @staticmethod
    def _checkout(conn, checkout_id):
        row = conn.execute(
            "SELECT c.*, d.doc_code, d.title, d.nas_path, d.status AS doc_status,"
            " d.current_hash AS doc_hash, d.department AS department,"
            " u.display_name AS display_name, u.department AS user_department"
            " FROM checkouts c JOIN documents d ON d.id = c.document_id"
            " LEFT JOIN users u ON u.username = c.username"
            " WHERE c.id = ?", (checkout_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Checkout tidak ditemukan.")
        return row

    @staticmethod
    def _document_type_from_path(nas_path):
        """Jenis dokumen = nama folder induk (mis. FR, PR, WI).

        Struktur DOC-CONTROL adalah <departemen>/<jenis dokumen>/<file>, jadi
        folder induk file adalah jenis dokumennya. File yang ditaruh langsung
        di folder departemen tidak punya jenis.
        """
        parts = [part for part in (nas_path or "").replace("\\", "/").split("/")
                 if part]
        return parts[-2] if len(parts) >= 3 else ""

    RECENT_HOURS = 24.0

    def _recency(self, row):
        """(is_new, is_recently_edited) dari created_at/updated_at.

        Baru = dokumen dibuat < 24 jam (upload disetujui / hasil sync).
        Diedit = konten terakhir diubah lewat submit < 24 jam dan dokumen
        tidak baru. Badge hilang sendiri setelah 1 hari.
        """
        try:
            created = clock.parse(row["created_at"]) if row["created_at"] else None
        except Exception:
            created = None
        try:
            updated = clock.parse(row["updated_at"]) if row["updated_at"] else None
        except Exception:
            updated = None
        now = self.now()
        age_h = lambda dt: (now - dt).total_seconds() / 3600 if dt else None
        created_age, updated_age = age_h(created), age_h(updated)
        is_new = created_age is not None and 0 <= created_age < self.RECENT_HOURS
        edited_age = updated_age
        if updated and created and updated <= created:
            edited_age = None
        is_edited = (not is_new and edited_age is not None
                     and 0 <= edited_age < self.RECENT_HOURS)
        return is_new, is_edited

    @staticmethod
    def _is_abolished(row):
        return bool(row["abolished_at"]) if "abolished_at" in row.keys() else False

    def _document_payload(self, row):
        is_new, is_edited = self._recency(row)
        abolished = self._is_abolished(row)
        return {
            "id": row["id"],
            "doc_code": row["doc_code"],
            "title": row["title"],
            "department": row["department"],
            "doc_type": self._document_type_from_path(row["nas_path"]),
            "status": row["status"],
            "hash": row["current_hash"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"] or "",
            "is_new": is_new,
            "is_recently_edited": is_edited,
            "abolished": abolished,
            "abolished_at": (row["abolished_at"] or "")
                if "abolished_at" in row.keys() else "",
        }

    @staticmethod
    def _request_payload(row):
        return {
            "id": row["id"],
            "document_id": row["document_id"],
            "doc_code": row["doc_code"],
            "title": row["title"],
            "requester": row["requester"],
            "requester_name": (row["requester_name"] if "requester_name" in row.keys()
                               and row["requester_name"] else row["requester"]),
            "requester_department": (row["requester_department"]
                                     if "requester_department" in row.keys() else ""),
            "reason": row["reason"],
            "duration_hours": row["duration_hours"],
            "status": row["status"],
            "reviewer_note": row["reviewer_note"],
            "created_at": row["created_at"],
            "token_id": (row["token_id"] if "token_id" in row.keys() else None),
            "token_expires_at": (row["token_expires_at"] if "token_expires_at" in row.keys() else None),
            "expires_at": (row["token_expires_at"] if "token_expires_at" in row.keys() else None),
            "token_uses": (row["token_uses"] if ("token_uses" in row.keys() and row["token_uses"] is not None) else 0),
            "token_used_at": (row["token_used_at"] if "token_used_at" in row.keys() else None),
            "token_used": bool(row["token_used_at"]) if ("token_used_at" in row.keys() and row["token_used_at"]) else False,
            "token_revoked_at": (row["token_revoked_at"] if "token_revoked_at" in row.keys() else None),
        }

    @staticmethod
    def _checkout_payload(row):
        return {
            "id": row["id"],
            "document_id": row["document_id"],
            "doc_code": row["doc_code"],
            "title": row["title"],
            "username": row["username"],
            "display_name": (row["display_name"] if "display_name" in row.keys()
                             and row["display_name"] else row["username"]),
            "department": (row["user_department"] if "user_department" in row.keys()
                           else ""),
            "status": row["status"],
            "work_path": row["work_path"],
            "base_hash": row["base_hash"],
            "checked_out_at": row["checked_out_at"],
            "expires_at": row["expires_at"],
        }

    # --------------------------------------------------------------- queries
    # ---------------------------------------------------------------- setelan
    def get_settings(self):
        data = {key: "" for key in ALL_SETTINGS_KEYS}
        for row in self.db.conn().execute("SELECT key, value FROM settings"):
            if row["key"] in data:
                data[row["key"]] = row["value"]
        return data

    def setting(self, key, default=""):
        return self.get_settings().get(key) or default

    def save_settings(self, actor_name, values):
        """Hanya ADMIN/IT yang boleh mengubah path share/folder server."""
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        clean = {}
        for key in SETTINGS_KEYS:
            if key in values:
                clean[key] = normalize_smb_base(values.get(key))
        for key in ROOT_SETTINGS_KEYS:
            if key in values:
                value = normalize_root_path(values.get(key))
                if not value:
                    raise ApiError(400, "invalid_path",
                                   f"Folder {key} wajib diisi.")
                clean[key] = value
        for key in EMAIL_SETTINGS_KEYS:
            if key not in values:
                continue
            raw = values.get(key)
            text = "" if raw is None else str(raw).strip()
            if key == "smtp_port" and text:
                try:
                    port = int(text)
                except (TypeError, ValueError):
                    raise ApiError(400, "invalid_port",
                                   "Port SMTP harus angka 1-65535.")
                if not 1 <= port <= 65535:
                    raise ApiError(400, "invalid_port",
                                   "Port SMTP harus antara 1 dan 65535.")
                text = str(port)
            elif key == "smtp_port":
                text = ""
            elif key == "smtp_security":
                text = (text or "starttls").lower()
                if text not in mailer.SECURITY_MODES:
                    raise ApiError(
                        400, "invalid_security",
                        "Keamanan SMTP harus starttls, ssl, atau none.")
            clean[key] = text
        if not clean:
            raise ApiError(400, "invalid_body",
                           "Kirim minimal satu dari: " + ", ".join(ALL_SETTINGS_KEYS) + ".")

        # DOC-CONTROL dan WORK-AREA harus terpisah: kalau salah satu berada di
        # dalam yang lain, file kerja bisa ikut terbaca sebagai dokumen resmi.
        doc = Path(clean.get("doc_root") or self.storage.doc_root).resolve()
        work = Path(clean.get("work_root") or self.storage.work_root).resolve()
        if doc == work or doc in work.parents or work in doc.parents:
            raise ApiError(
                400, "invalid_path",
                "Folder DOC-CONTROL dan WORK-AREA harus terpisah "
                "(tidak sama atau berada di dalam satu sama lain).")

        now = clock.iso(self.now())
        with self.db.write() as conn:
            for key, value in clean.items():
                conn.execute(
                    "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
                    " updated_at = excluded.updated_at", (key, value, now))
            audit_values = dict(clean)
            if "smtp_password" in audit_values:
                # Jangan pernah menulis password SMTP ke audit log.
                audit_values["smtp_password"] = "***" if audit_values["smtp_password"] else ""
            self._audit(conn, actor["username"], "settings.update", "settings",
                        "paths", audit_values)
        if any(key in clean for key in ROOT_SETTINGS_KEYS):
            self.storage.set_roots(doc_root=clean.get("doc_root"),
                                   work_root=clean.get("work_root"))
        payload = self.settings_payload()
        if "doc_root" in clean:
            # Folder NAS yang dipilih biasanya sudah berisi dokumen. Daftarkan
            # langsung supaya daftar dokumen tidak kosong sampai diunggah ulang.
            try:
                payload["sync"] = self.sync_documents(actor["username"])
            except Exception as exc:  # folder tidak terbaca, dsb.
                payload["sync"] = {"error": str(exc)}
        return payload

    def settings_payload(self):
        """Nilai setelan + folder fisik yang benar-benar dipakai saat ini.

        Password SMTP tidak pernah dikirim balik ke browser; UI hanya menerima
        penanda apakah password sudah tersimpan.
        """
        settings = self.get_settings()
        password_set = bool(settings.get("smtp_password"))
        settings["smtp_password"] = ""
        settings["smtp_password_set"] = password_set
        return {
            "settings": settings,
            "paths": {
                "doc_root": str(self.storage.doc_root),
                "work_root": str(self.storage.work_root),
            },
        }

    # ----- NOTIFIKASI EMAIL ------------------------------------------
    def _email_for(self, username):
        row = self.db.conn().execute(
            "SELECT email FROM users WHERE username = ?", (username,)).fetchone()
        return (row["email"] or "").strip() if row is not None else ""

    def _email_recipients(self, role):
        rows = self.db.conn().execute(
            "SELECT email FROM users WHERE role = ? AND active = 1"
            " AND email IS NOT NULL AND email <> ''", (role,)).fetchall()
        return [row["email"].strip() for row in rows if row["email"].strip()]

    def _notify(self, recipients, subject, body):
        """Kirim notifikasi best-effort; SMTP belum diatur = dilewati."""
        if not recipients:
            return
        settings = self.get_settings()
        if not mailer.is_configured(settings):
            return
        mailer.send_async(settings, recipients, subject, body)

    def _notify_new_request(self, request):
        recipients = self._email_recipients("DOC_CONTROL")
        subject = (f"[EditGateway] Permintaan edit baru #{request['id']} "
                   f"— {request['doc_code']}")
        body = (
            "Ada pengajuan edit dokumen yang menunggu persetujuan.\n\n"
            f"Permintaan : #{request['id']}\n"
            f"Dokumen    : {request['doc_code']} — {request['title']}\n"
            f"Pemohon    : {_person_label(request['requester_name'], request['requester_department'])}\n"
            f"Durasi     : {request['duration_hours']:g} jam (mulai dihitung "
            "saat token di-redeem)\n"
            f"Alasan     : {request['reason']}\n"
            f"Diajukan   : {request['created_at']}\n\n"
            "Buka halaman Dokumen Control untuk menyetujui atau menolak.\n")
        self._notify(recipients, subject, body)

    def _notify_approved(self, request, token_plain):
        email = self._email_for(request["requester"])
        if not email:
            return
        subject = f"[EditGateway] Token edit — {request['doc_code']}"
        body = (
            f"Halo {request['requester_name']} "
            f"({request['requester_department'] or '-'}),\n\n"
            f"Permintaan edit Anda untuk {request['doc_code']} — "
            f"{request['title']} telah disetujui.\n\n"
            f"Token       : {token_plain}\n"
            f"Durasi sesi : {request['duration_hours']:g} jam\n"
            "Masa sesi baru dihitung sejak token di-redeem, bukan sejak "
            "persetujuan. Token sekali pakai dan hanya berlaku untuk akun "
            f"{request['requester']}.\n\n"
            "Buka halaman pegawai, tempel token di panel Tukar token, lalu "
            "kerjakan salinan file di work area.\n")
        self._notify([email], subject, body)

    # ----- NOTIFIKASI DALAM APLIKASI ----------------------------------
    @staticmethod
    def _doc_control_usernames(conn):
        rows = conn.execute(
            "SELECT username FROM users WHERE role = 'DOC_CONTROL' AND active = 1"
        ).fetchall()
        return [row["username"] for row in rows]

    def _notify_inapp(self, conn, usernames, title, body, link=""):
        """Simpan notifikasi untuk tiap pengguna; dibaca lewat lonceng di UI."""
        now = clock.iso(self.now())
        for username in dict.fromkeys(usernames):
            if not username:
                continue
            conn.execute(
                "INSERT INTO notifications (username, title, body, link, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (username, title, body, link, now))

    def list_notifications(self, actor_name, limit=30, offset=0, status="", q=""):
        actor = self._actor(actor_name)
        try:
            limit = max(1, min(int(limit or 30), 200))
        except (TypeError, ValueError):
            limit = 30
        try:
            offset = max(0, int(offset or 0))
        except (TypeError, ValueError):
            offset = 0
        where = ["username = ?"]
        params = [actor["username"]]
        status = (status or "").strip().lower()
        if status == "unread":
            where.append("read_at IS NULL")
        elif status == "read":
            where.append("read_at IS NOT NULL")
        q = (q or "").strip()
        if q:
            # % dan _ di kata kunci dianggap teks biasa, bukan wildcard LIKE.
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\')")
            params.extend([like, like])
        clause = " AND ".join(where)
        rows = self.db.conn().execute(
            f"SELECT * FROM notifications WHERE {clause}"
            " ORDER BY id DESC LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
        total = self.db.conn().execute(
            f"SELECT COUNT(*) FROM notifications WHERE {clause}", params).fetchone()[0]
        unread = self.db.conn().execute(
            "SELECT COUNT(*) FROM notifications"
            " WHERE username = ? AND read_at IS NULL",
            (actor["username"],)).fetchone()[0]
        return {
            "notifications": [{
                "id": row["id"],
                "title": row["title"],
                "body": row["body"],
                "link": row["link"],
                "read_at": row["read_at"],
                "created_at": row["created_at"],
            } for row in rows],
            "unread": unread,
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    def mark_notifications_read(self, actor_name, ids=None):
        actor = self._actor(actor_name)
        now = clock.iso(self.now())
        with self.db.write() as conn:
            if ids:
                clean = []
                for value in ids:
                    try:
                        clean.append(int(value))
                    except (TypeError, ValueError):
                        continue
                marks = ",".join("?" for _ in clean)
                if clean:
                    conn.execute(
                        "UPDATE notifications SET read_at = ?"
                        f" WHERE username = ? AND read_at IS NULL AND id IN ({marks})",
                        [now, actor["username"], *clean])
            else:
                conn.execute(
                    "UPDATE notifications SET read_at = ?"
                    " WHERE username = ? AND read_at IS NULL",
                    (now, actor["username"]))
            unread = conn.execute(
                "SELECT COUNT(*) FROM notifications"
                " WHERE username = ? AND read_at IS NULL",
                (actor["username"],)).fetchone()[0]
        return {"ok": True, "unread": unread}

    def send_test_email(self, actor_name, to=None):
        """Kirim email uji dari halaman IT untuk memeriksa konfigurasi SMTP."""
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        settings = self.get_settings()
        if not mailer.is_configured(settings):
            raise ApiError(400, "email_not_configured",
                           "Server SMTP belum diisi. Lengkapi konfigurasi dulu.")
        address = (to or "").strip() or settings.get("smtp_from") \
            or settings.get("smtp_username") or (actor["email"] or "")
        if not address:
            raise ApiError(400, "invalid_email",
                           "Alamat tujuan email uji belum diisi.")
        try:
            mailer.send_email(
                settings, address, "[EditGateway] Tes konfigurasi email",
                "Konfigurasi SMTP gateway berhasil. Email notifikasi akan "
                "dikirim lewat server ini.\n")
        except Exception as exc:
            raise ApiError(502, "email_failed",
                           f"Gagal mengirim email: {exc}")
        return {"ok": True, "to": address}

    def _expire_stale_tokens(self, conn, document_id, requester):
        """Tutup token lama yang kedaluwarsa sebelum di-redeem.

        Dulu masa token dihitung dari persetujuan, sehingga permintaan bisa
        menggantung (APPROVED + token kedaluwarsa) dan pegawai tidak bisa
        mengajukan edit lagi. Permintaan seperti itu ditandai EXPIRED supaya
        pengajuan baru bisa masuk.
        """
        rows = conn.execute(
            "SELECT t.id AS token_id, r.id AS request_id, d.doc_code"
            " FROM tokens t JOIN requests r ON r.id = t.request_id"
            " JOIN documents d ON d.id = r.document_id"
            " WHERE r.document_id = ? AND r.requester = ?"
            " AND r.status = 'APPROVED' AND t.used_at IS NULL"
            " AND t.revoked_at IS NULL AND t.expires_at <> ''"
            " AND t.expires_at < ?",
            (document_id, requester, clock.iso(self.now()))).fetchall()
        for row in rows:
            conn.execute("UPDATE requests SET status = 'EXPIRED' WHERE id = ?",
                         (row["request_id"],))
            self._audit(conn, "system", "request.expired", "request",
                        row["request_id"], {"doc_code": row["doc_code"],
                                            "reason": "token tidak di-redeem"})

    # Batas file yang diperiksa sekali sinkron, supaya folder NAS yang sangat
    # besar tidak membuat request menggantung.
    SYNC_MAX_FILES = 2000

    def sync_documents(self, actor_name):
        """Daftarkan file yang sudah ada di folder DOC-CONTROL sebagai dokumen.

        Folder NAS sering sudah berisi dokumen sebelum gateway dipasang. Tanpa
        langkah ini file tersebut tidak muncul di daftar dokumen (tabel
        documents masih kosong) sampai diunggah ulang lewat "Unggah dokumen
        baru".

        Folder level pertama di bawah DOC-CONTROL dianggap folder departemen,
        mengikuti struktur asli <DEPARTEMEN>/<JENIS DOKUMEN>/file. Departemen
        yang belum terdaftar dibuat otomatis memakai nama folder itu,
        sehingga nama folder departemen langsung menjadi departemen pilihan akun
        pengguna. Folder yang namanya cocok dengan kode atau nama departemen yang
        sudah ada (FIN, Finance, FINANCE) memakai departemen tersebut, dan folder
        aslinya dicatat supaya unggahan berikutnya mendarat di lokasi yang sama.
        Departemen dan foldernya bisa diubah lagi dari halaman IT.
        """
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        from .storage import sha256_file

        # Baris lama yang masih menunjuk file metadata NAS dirapikan lebih dulu
        # supaya dokumen yang sudah ada ikut pindah ke file aslinya.
        self.repair_nas_documents()
        root = self.storage.doc_root
        known = {row["nas_path"]: row for row in
                 self.db.conn().execute("SELECT * FROM documents").fetchall()}

        # Dokumen lama bisa saja terdaftar dari file metadata Synology
        # ("laporan.xlsx@SynoEAStream"). Isinya metadata NAS, bukan workbook,
        # sehingga Word/Excel menolak membukanya. Arahkan kembali ke file
        # aslinya kalau ada; bila file aslinya sudah terdaftar, baris metadata
        # itu hanya duplikat.
        repaired = []
        duplicates = []
        for relative in list(known):
            real = strip_nas_stream(relative)
            if not real or real == relative:
                continue
            row = known.pop(relative)
            if real in known:
                duplicates.append(row)
                continue
            try:
                real_hash = (sha256_file(root / real)
                             if (root / real).is_file() else "")
            except OSError:
                real_hash = ""
            if not real_hash:
                known[relative] = row
                continue
            repaired.append((real, real_hash, row["id"]))
            known[real] = row
        departments = self.db.conn().execute(
            "SELECT * FROM departments").fetchall()
        by_path, by_name = self._department_index(departments)

        # Folder level pertama = folder departemen. Dibuat sekali di sini supaya
        # dokumen di bawahnya langsung punya departemen dan bisa dipilihkan ke
        # akun pegawai.
        planned = []
        taken = {row["code"] for row in departments}
        try:
            top_level = sorted((p for p in root.iterdir()
                                if p.is_dir() and not p.name.startswith(".")
                                and not is_nas_metadata(p.name)),
                               key=lambda p: p.name.casefold())
        except OSError as exc:
            raise ApiError(400, "path_not_found",
                           f"Folder DOC-CONTROL tidak bisa dibaca: {exc}")
        for folder in top_level:
            if self._resolve_department(folder.name, by_path, by_name):
                continue
            code = self._new_department_code(folder.name, taken)
            planned.append({"code": code, "name": folder.name[:80] or code,
                            "folder": folder.name})
            taken.add(code)
            by_path[self._folder_key(folder.name)] = code
            by_name.setdefault(self._name_key(folder.name), code)

        found = []
        truncated = False
        folder_updates = {}
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".")
                                 and not is_nas_metadata(d))
            relative_dir = Path(dirpath).relative_to(root).as_posix()
            if relative_dir == ".":
                relative_dir = ""
            department, dept_folder = self._match_department(
                relative_dir, by_path, by_name)
            known_folder = folder_updates.get(department)
            if department and dept_folder and \
                    (known_folder is None or len(dept_folder) < len(known_folder)):
                # Catat folder asli departemen supaya unggahan berikutnya mendarat
                # di lokasi yang sama (termasuk bila DOC-CONTROL berada di bawah
                # subfolder seperti 1.1. DOKUMEN PRW).
                folder_updates[department] = dept_folder
            for name in sorted(filenames):
                # Lewati file tersembunyi dan file kunci sementara Office
                # (~$laporan.docx) yang bukan dokumen sungguhan.
                if name.startswith(".") or name.startswith("~$"):
                    continue
                if is_nas_metadata(name):
                    continue
                path = Path(dirpath) / name
                try:
                    relative = path.relative_to(root).as_posix()
                except ValueError:
                    continue
                if relative in known:
                    continue
                if len(found) >= self.SYNC_MAX_FILES:
                    truncated = True
                    break
                try:
                    file_hash = sha256_file(path)
                except OSError:
                    continue
                found.append({
                    "nas_path": relative,
                    "department": department,
                    "title": Path(name).stem or name,
                    "hash": file_hash,
                })
            if truncated:
                break

        # Dokumen lama yang terdaftar sebelum folder departemen dikenali
        # dilengkapi departemennya, jadi tidak perlu didaftarkan ulang.
        updated = []
        for relative, row in known.items():
            if (row["department"] or "").strip():
                continue
            parent = relative.rsplit("/", 1)[0] if "/" in relative else ""
            department = self._resolve_department(parent, by_path, by_name)
            if department:
                updated.append((department, row["id"]))

        # Hanya departemen yang foldernya belum tercatat yang perlu diisi.
        missing_folders = {row["code"] for row in departments
                           if not (row["folder"] or "")}
        folder_updates = {code: path for code, path in folder_updates.items()
                          if code in missing_folders}

        if found or planned or updated or folder_updates or repaired or duplicates:
            now = clock.iso(self.now())
            with self.db.write() as conn:
                for department in planned:
                    conn.execute(
                        "INSERT INTO departments (code, name, folder, active,"
                        " created_at) VALUES (?, ?, ?, 1, ?)",
                        (department["code"], department["name"],
                         department["folder"], now))
                    self._audit(conn, actor["username"], "department.created",
                                "department", department["code"],
                                {"folder": department["folder"],
                                 "source": "sync"})
                for item in found:
                    item["doc_code"] = self._generate_doc_code(item["department"])
                    conn.execute(
                        "INSERT INTO documents (doc_code, title, department,"
                        " nas_path, current_hash, status, created_at, updated_at)"
                        " VALUES (?, ?, ?, ?, ?, 'AVAILABLE', ?, ?)",
                        (item["doc_code"], item["title"], item["department"],
                         item["nas_path"], item["hash"], now, now))
                for department, doc_id in updated:
                    conn.execute(
                        "UPDATE documents SET department = ? WHERE id = ?",
                        (department, doc_id))
                for code, folder in folder_updates.items():
                    conn.execute(
                        "UPDATE departments SET folder = ? WHERE code = ?"
                        " AND (folder IS NULL OR folder = '')", (folder, code))
                for relative, real_hash, doc_id in repaired:
                    conn.execute(
                        "UPDATE documents SET nas_path = ?, current_hash = ?"
                        " WHERE id = ?", (relative, real_hash, doc_id))
                    self._audit(conn, actor["username"], "document.stream_repaired",
                                "document", str(doc_id), {"nas_path": relative})
                for row in duplicates:
                    # Jangan hapus kalau masih dirujuk permintaan/checkout lama.
                    in_use = conn.execute(
                        "SELECT 1 FROM checkouts WHERE document_id = ?"
                        " UNION ALL SELECT 1 FROM requests WHERE document_id = ?"
                        " LIMIT 1", (row["id"], row["id"])).fetchone()
                    if in_use:
                        continue
                    conn.execute("DELETE FROM documents WHERE id = ?",
                                 (row["id"],))
                    self._audit(conn, actor["username"], "document.stream_removed",
                                "document", str(row["id"]),
                                {"nas_path": row["nas_path"]})
                self._audit(conn, actor["username"], "documents.synced",
                            "document", str(root),
                            {"root": str(root), "added": len(found),
                             "updated": len(updated),
                             "departments": [d["code"] for d in planned],
                             "truncated": truncated})

        return {
            "root": str(root),
            "added": len(found),
            "updated": len(updated),
            "truncated": truncated,
            "departments": planned,
            "repaired": len(repaired),
            "documents": [{"doc_code": item["doc_code"],
                           "nas_path": item["nas_path"],
                           "department": item["department"]}
                          for item in found],
        }

    def repair_nas_documents(self):
        """Rapikan dokumen & sesi edit yang masih menunjuk file metadata NAS.

        Baris dari sinkronisasi lama bisa menunjuk "laporan.xlsx@SynoEAStream"
        padahal isinya metadata NAS, bukan workbook. Perbaikan ini dijalankan
        setiap kali daftar dokumen/folder dibaca, jadi admin tidak perlu
        menekan "Sinkronkan" dulu supaya tampilan bersih.
        """
        from .storage import sha256_file

        root = self.storage.doc_root
        rows = self.db.conn().execute("SELECT * FROM documents").fetchall()
        needed = [row for row in rows
                  if is_nas_metadata(row["nas_path"] or "")
                  or is_nas_metadata((row["title"] or "").strip())]
        checkouts = self.db.conn().execute(
            "SELECT c.*, d.nas_path FROM checkouts c"
            " JOIN documents d ON d.id = c.document_id"
            " WHERE c.status = 'ACTIVE'").fetchall()
        stale_work = [row for row in checkouts
                      if is_nas_metadata(
                          (row["work_path"] or "").rsplit("/", 1)[-1])]
        if not needed and not stale_work:
            return {"repaired": 0, "removed": 0, "sessions": 0}

        by_path = {row["nas_path"]: row["id"] for row in rows}
        repaired = removed = sessions = 0
        with self.db.write() as conn:
            for row in needed:
                real = strip_nas_stream(row["nas_path"] or "")
                title = (row["title"] or "").strip()
                clean_title = (strip_nas_stream(title)
                               if is_nas_metadata(title) else title)
                if not real:
                    if clean_title != row["title"]:
                        conn.execute(
                            "UPDATE documents SET title = ? WHERE id = ?",
                            (clean_title, row["id"]))
                        repaired += 1
                    continue
                try:
                    real_hash = (sha256_file(root / real)
                                 if (root / real).is_file() else "")
                except OSError:
                    real_hash = ""
                if not real_hash:
                    # File aslinya belum ada; minimal judulnya dibersihkan.
                    if clean_title != row["title"]:
                        conn.execute(
                            "UPDATE documents SET title = ? WHERE id = ?",
                            (clean_title, row["id"]))
                        repaired += 1
                    continue
                other = by_path.get(real)
                if other is not None and other != row["id"]:
                    in_use = conn.execute(
                        "SELECT 1 FROM checkouts WHERE document_id = ?"
                        " UNION ALL SELECT 1 FROM requests WHERE document_id = ?"
                        " LIMIT 1", (row["id"], row["id"])).fetchone()
                    if not in_use:
                        conn.execute("DELETE FROM documents WHERE id = ?",
                                     (row["id"],))
                        self._audit(conn, "system", "document.stream_removed",
                                    "document", str(row["id"]),
                                    {"nas_path": row["nas_path"]})
                        removed += 1
                        continue
                conn.execute(
                    "UPDATE documents SET nas_path = ?, current_hash = ?,"
                    " title = ? WHERE id = ?",
                    (real, real_hash, clean_title, row["id"]))
                self._audit(conn, "system", "document.stream_repaired",
                            "document", str(row["id"]), {"nas_path": real})
                by_path[real] = row["id"]
                repaired += 1
            for row in stale_work:
                sessions += self._repair_work_copy(conn, row)
        return {"repaired": repaired, "removed": removed,
                "sessions": sessions}

    def _repair_work_copy(self, conn, checkout):
        """Ganti salinan sesi edit berisi metadata dengan file aslinya.

        Checkout lama bisa menyalin "...xlsx@SynoEAStream" ke work area,
        sehingga Word/Excel membuka metadata. Salinan itu diganti isi file
        aslinya dengan nama file yang bersih.
        """
        from .storage import sha256_file

        work_path = checkout["work_path"] or ""
        folder, _, name = work_path.rpartition("/")
        real_name = strip_nas_stream(name)
        if not real_name:
            return 0
        try:
            source = self.storage.source_path(checkout["nas_path"])
            new_relative = f"{folder}/{real_name}" if folder else real_name
            target = self.storage.work_file(new_relative)
            if target.exists():
                return 0
            shutil.copy2(source, target)
            old = self.storage.work_file(work_path)
            if old.is_file():
                old.unlink()
            new_hash = sha256_file(target)
        except (StorageError, OSError):
            return 0
        conn.execute(
            "UPDATE checkouts SET work_path = ?, base_hash = ? WHERE id = ?",
            (new_relative, new_hash, checkout["id"]))
        self._audit(conn, "system", "checkout.stream_repaired", "checkout",
                    str(checkout["id"]), {"work_path": new_relative})
        return 1

    def _find_department_folder(self, dept):
        """Folder departemen yang sudah ada di DOC-CONTROL (dicocokkan longgar)."""
        keys = {self._name_key(dept["code"]), self._name_key(dept["name"])}
        keys.discard("")
        try:
            entries = sorted(self.storage.doc_root.iterdir(),
                             key=lambda p: p.name.casefold())
        except OSError:
            return ""
        for entry in entries:
            if entry.is_dir() and not entry.name.startswith(".") \
                    and self._name_key(entry.name) in keys:
                return entry.name
        return ""

    def _department_folder_from_documents(self, code):
        """Folder departemen ditebak dari path dokumen yang sudah terdaftar.

        Dipakai kalau kolom `folder` departemen kosong atau sudah tidak cocok
        dengan NAS, supaya tampilan folder tetap menampilkan struktur dan tidak
        hanya menumpuk file dari root.
        """
        code = (code or "").strip().upper()
        if not code:
            return ""
        rows = self.db.conn().execute(
            "SELECT nas_path FROM documents WHERE department = ?", (code,)).fetchall()
        departments = self.db.conn().execute(
            "SELECT * FROM departments").fetchall()
        by_path, by_name = self._department_index(departments)
        best = ""
        for row in rows:
            parent = (row["nas_path"] or "").rpartition("/")[0]
            if not parent:
                continue
            if self._resolve_department(parent, by_path, by_name) != code:
                continue
            if not best or len(parent) < len(best):
                best = parent
        return best

    def _department_folder(self, dept, actor_name):
        """Folder NAS milik departemen; dicari dulu, dibuat bila belum ada."""
        relative = self._normalize_department_folder(dept["folder"])
        if not relative:
            relative = (self._find_department_folder(dept)
                        or self._folder_part(dept["name"]) or dept["code"])
        self.storage.ensure_doc_folder(relative)
        if not dept["folder"]:
            # Ingat folder yang dipakai supaya sinkronisasi & upload berikutnya
            # tetap konsisten dengan struktur di NAS.
            with self.db.write() as conn:
                conn.execute("UPDATE departments SET folder = ? WHERE id = ?",
                             (relative, dept["id"]))
            self._audit(self.db.conn(), actor_name, "department.updated",
                        "department", str(dept["id"]),
                        {"folder": relative, "source": "upload"})
        return relative

    def _type_folder(self, dept_folder, doc_type):
        """Subfolder jenis dokumen di dalam folder departemen.

        Folder yang sudah ada dipakai ulang (nama atau kode jenis dokumen),
        kalau belum ada dibuat dari nama jenis dokumen. Unggahan tanpa jenis
        dokumen ditaruh langsung di folder departemen.
        """
        if doc_type is None:
            return ""
        keys = {self._name_key(doc_type["code"]), self._name_key(doc_type["name"])}
        keys.discard("")
        try:
            folder = self.storage.doc_dir(dept_folder)
            entries = sorted(folder.iterdir(), key=lambda p: p.name.casefold())
        except (OSError, StorageError):
            entries = []
        for entry in entries:
            if entry.is_dir() and self._name_key(entry.name) in keys:
                return entry.name
        part = self._folder_part(doc_type["name"]) or doc_type["code"]
        self.storage.ensure_doc_folder(f"{dept_folder}/{part}")
        return part

    def _unique_doc_path(self, directory, filename):
        """Path tujuan unik supaya file yang namanya sama tidak tertimpa."""
        base = Path(filename)
        candidate = f"{directory}/{filename}"
        counter = 2
        while (self.storage.doc_root / candidate).exists():
            candidate = f"{directory}/{base.stem} ({counter}){base.suffix}"
            counter += 1
        return candidate


    def browse_folders(self, actor_name, path_text):
        """Daftar sub-folder untuk pemilih folder di halaman IT.

        Hanya folder (file tidak ditampilkan) supaya IT bisa menelusuri mount
        NAS tanpa mengetik path panjang. Hanya ADMIN yang boleh melihat isi
        filesystem server.
        """
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        text = (path_text or "").strip() or "/"
        target = Path(text).expanduser()
        if not target.is_absolute():
            raise ApiError(
                400, "invalid_path",
                "Path folder harus absolut, mis. /volume1.")
        try:
            current = target.resolve()
        except OSError:
            raise ApiError(400, "invalid_path", f"Path tidak valid: {text}")
        if not current.is_dir():
            raise ApiError(
                400, "path_not_found",
                f"Folder tidak ditemukan di server: {current}" +
                container_mount_hint())

        entries = []
        readable = True
        try:
            with os.scandir(current) as scan:
                for item in scan:
                    if item.name.startswith(".") or is_nas_metadata(item.name):
                        continue
                    try:
                        if not item.is_dir():
                            continue
                    except OSError:
                        continue
                    child = current / item.name
                    entries.append({
                        "name": item.name,
                        "path": str(child),
                        "writable": os.access(child, os.W_OK),
                    })
        except OSError:
            readable = False
        entries.sort(key=lambda entry: entry["name"].casefold())

        return {
            "path": str(current),
            "parent": (str(current.parent)
                       if current.parent != current else None),
            "writable": os.access(current, os.W_OK),
            "readable": readable,
            "truncated": len(entries) > BROWSE_MAX_ENTRIES,
            "entries": entries[:BROWSE_MAX_ENTRIES],
            "shortcuts": self._browse_shortcuts(),
        }

    def _browse_shortcuts(self):
        """Titik awal yang umum di NAS, supaya tidak perlu mengetik dari root."""
        candidates = [
            ("/", "Root server"),
            ("/volume1", "volume1"),
            ("/volume2", "volume2"),
            ("/nas", "nas (mount)"),
            ("/mnt", "mnt"),
            ("/media", "media"),
            ("/srv", "srv"),
        ]
        for key in ROOT_SETTINGS_KEYS:
            value = str(getattr(self.storage, key))
            candidates.append((value, value))
        items, seen = [], set()
        for raw, label in candidates:
            try:
                if not Path(raw).is_dir():
                    continue
                resolved = str(Path(raw).resolve())
            except OSError:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            items.append({"label": label, "path": resolved})
        return items

    def apply_saved_roots(self):
        """Pakai folder server yang disimpan IT saat gateway dijalankan ulang.

        Return (applied, missing): folder yang berhasil dipakai dan nilai
        setelan yang tidak ditemukan (mis. mount NAS belum terpasang).
        """
        settings = self.get_settings()
        applied, missing = {}, []
        for key in ROOT_SETTINGS_KEYS:
            value = (settings.get(key) or "").strip()
            if not value:
                continue
            if Path(value).is_dir():
                applied[key] = value
            else:
                missing.append(value)
        if applied:
            self.storage.set_roots(doc_root=applied.get("doc_root"),
                                   work_root=applied.get("work_root"))
        return applied, missing

    # ----- TIPE DOKUMEN (diatur IT) ----------------------------------
    def list_document_types(self, actor_name, include_inactive=False):
        self._actor(actor_name)
        sql = "SELECT * FROM document_types"
        if not include_inactive:
            sql += " WHERE active = 1"
        sql += " ORDER BY name"
        rows = self.db.conn().execute(sql).fetchall()
        return [self._document_type_payload(row) for row in rows]

    def create_document_type(self, actor_name, code, name, description=""):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        code = (code or "").strip().upper()
        name = (name or "").strip()
        if not code or not name:
            raise ApiError(400, "invalid_input",
                           "Kode dan nama tipe dokumen wajib diisi.")
        now = clock.iso(self.now())
        try:
            with self.db.write() as conn:
                conn.execute(
                    "INSERT INTO document_types (code, name, description, active, created_at)"
                    " VALUES (?, ?, ?, 1, ?)", (code, name, description or "", now))
        except sqlite3.IntegrityError:
            raise ApiError(409, "duplicate_type", "Kode tipe dokumen sudah ada.")
        import sqlite3
        row = self.db.conn().execute(
            "SELECT * FROM document_types WHERE code = ?", (code,)).fetchone()
        self._audit(self.db.conn(), actor["username"], "doctype.created",
                    "document_type", str(row["id"]), {"code": code})
        return self._document_type_payload(row)

    def update_document_type(self, actor_name, type_id, code=None, name=None,
                             description=None, active=None):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        row = self.db.conn().execute(
            "SELECT * FROM document_types WHERE id = ?", (type_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Tipe dokumen tidak ditemukan.")
        new_code = (code if code is not None else row["code"]).strip().upper()
        new_name = (name if name is not None else row["name"]).strip()
        new_desc = description if description is not None else row["description"]
        new_active = 1 if (active if active is not None else row["active"]) else 0
        if not new_code or not new_name:
            raise ApiError(400, "invalid_input",
                           "Kode dan nama tipe dokumen wajib diisi.")
        try:
            with self.db.write() as conn:
                conn.execute(
                    "UPDATE document_types SET code=?, name=?, description=?, active=?"
                    " WHERE id=?", (new_code, new_name, new_desc, new_active, type_id))
        except sqlite3.IntegrityError:
            raise ApiError(409, "duplicate_type", "Kode tipe dokumen sudah ada.")
        updated = self.db.conn().execute(
            "SELECT * FROM document_types WHERE id = ?", (type_id,)).fetchone()
        self._audit(self.db.conn(), actor["username"], "doctype.updated",
                    "document_type", str(type_id), {"code": new_code})
        return self._document_type_payload(updated)

    def delete_document_type(self, actor_name, type_id):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        row = self.db.conn().execute(
            "SELECT * FROM document_types WHERE id = ?", (type_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Tipe dokumen tidak ditemukan.")
        with self.db.write() as conn:
            conn.execute("UPDATE document_types SET active = 0 WHERE id = ?",
                         (type_id,))
        self._audit(self.db.conn(), actor["username"], "doctype.deleted",
                    "document_type", str(type_id), {})
        return {"ok": True}

    def document_type_template_csv(self, actor_name):
        """Template CSV berisi header + satu baris contoh untuk diisi IT."""
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow(DOCTYPE_TEMPLATE_COLUMNS)
        writer.writerow(DOCTYPE_TEMPLATE_SAMPLE)
        # BOM supaya Excel membaca UTF-8 dengan benar.
        return {"filename": "template-tipe-dokumen.csv",
                "data": b"\xef\xbb\xbf" + buffer.getvalue().encode("utf-8")}

    def import_document_types(self, actor_name, content_base64=None):
        """Buat tipe dokumen dari file CSV hasil template (sebagian boleh gagal)."""
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        if not content_base64:
            raise ApiError(400, "invalid_input", "File template belum dipilih.")
        try:
            raw = base64.b64decode(content_base64)
        except Exception:
            raise ApiError(400, "invalid_file", "Isi file bukan base64 yang valid.")
        if len(raw) > 2 * 1024 * 1024:
            raise ApiError(400, "invalid_file", "Ukuran file maksimal 2 MB.")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            # CSV dari Excel lama kadang masih Windows-1252.
            text = raw.decode("cp1252", "replace")

        reader = csv.DictReader(io.StringIO(text))
        headers = [(name or "").strip().lower()
                   for name in (reader.fieldnames or [])]
        missing = [name for name in ("code", "name") if name not in headers]
        if missing:
            raise ApiError(400, "invalid_template",
                           "Kolom wajib tidak ditemukan: " + ", ".join(missing))

        created, skipped, errors = [], [], []
        total = 0
        for index, row in enumerate(reader, start=2):
            values = {(key or "").strip().lower(): (value or "").strip()
                      for key, value in row.items() if isinstance(key, str)}
            code = values.get("code", "")
            if not any(values.values()):
                continue  # baris kosong
            total += 1
            if total > MAX_IMPORT_DOC_TYPES:
                errors.append({"row": index, "code": code,
                               "message": f"Maksimal {MAX_IMPORT_DOC_TYPES} baris "
                                          "sekali impor; sisanya belum diproses."})
                break
            if code.lower().startswith("contoh."):
                skipped.append({"row": index, "code": code,
                                "reason": "baris contoh template"})
                continue
            existing = self.db.conn().execute(
                "SELECT 1 FROM document_types WHERE code = ?",
                (code.upper(),)).fetchone()
            if existing:
                skipped.append({"row": index, "code": code,
                                "reason": "kode sudah ada"})
                continue
            try:
                doc_type = self.create_document_type(
                    actor["username"], code, values.get("name"),
                    values.get("description", ""))
                if values.get("active", "").lower() in (
                        "0", "false", "no", "nonaktif", "tidak"):
                    self.update_document_type(actor["username"],
                                              doc_type["id"], active=False)
                created.append({"row": index, "code": doc_type["code"]})
            except ApiError as exc:
                errors.append({"row": index, "code": code,
                               "message": exc.message})

        self._audit(self.db.conn(), actor["username"], "doctype.import",
                    "document_type", "template-tipe-dokumen.csv",
                    {"created": len(created), "skipped": len(skipped),
                     "errors": len(errors)})
        return {"created": created, "skipped": skipped, "errors": errors,
                "total": total}

    # ----- UNGGAH DOKUMEN BARU ---------------------------------------
    def upload_new_document(self, actor_name, filename, content_b64,
                            doc_type_id=None, title=None, reason=""):
        actor = self._actor(actor_name)
        if not filename:
            raise ApiError(400, "invalid_input", "Nama file wajib diisi.")
        try:
            content = base64.b64decode(content_b64, validate=True)
        except Exception:
            raise ApiError(400, "invalid_file", "Isi file tidak valid (base64).")
        if not content:
            raise ApiError(400, "invalid_file", "File kosong.")
        if len(content) > 20 * 1024 * 1024:
            raise ApiError(413, "file_too_large", "File maksimal 20 MB.")
        staging = self.storage.save_upload(filename, content)
        # Pindai SEBELUM masuk antrean: file terinfeksi langsung dibuang dari
        # staging dan tidak pernah tercatat sebagai permintaan dokumen baru.
        scan = self.scanner.scan(self.storage.staging_file(staging))
        if scan.status == STATUS_INFECTED:
            self.storage.drop_staging(staging)
            self._audit(self.db.conn(), actor["username"], "uploaddoc.blocked",
                        "new_document_request", "",
                        {"filename": filename, "scan": scan.as_dict()})
            raise ApiError(
                422, "virus_detected",
                "File ditolak: pemindai virus menemukan malware. "
                "Bersihkan file lalu unggah ulang.",
                extra={"scan": scan.as_dict()})
        if scan.status == STATUS_UNAVAILABLE and self.scanner.required:
            self.storage.drop_staging(staging)
            self._audit(self.db.conn(), actor["username"], "uploaddoc.scan_failed",
                        "new_document_request", "",
                        {"filename": filename, "scan": scan.as_dict()})
            raise ApiError(
                503, "antivirus_unavailable",
                "Pemindai virus tidak tersedia, unggahan ditolak sementara. "
                "Hubungi IT untuk memeriksa ClamAV.",
                extra={"scan": scan.as_dict()})
        title = (title or "").strip() or filename
        reason = (reason or "").strip()
        if len(title) > 200:
            self.storage.drop_staging(staging)
            raise ApiError(400, "invalid_input", "Judul maksimal 200 karakter.")
        if len(reason) > MAX_REASON_LEN:
            self.storage.drop_staging(staging)
            raise ApiError(400, "invalid_input",
                           f"Alasan maksimal {MAX_REASON_LEN} karakter.")
        now = clock.iso(self.now())
        doc_type = None
        if doc_type_id is not None:
            doc_type = self.db.conn().execute(
                "SELECT * FROM document_types WHERE id = ?", (doc_type_id,)).fetchone()
            if doc_type is None:
                self.storage.drop_staging(staging)
                raise ApiError(404, "not_found", "Tipe dokumen tidak ditemukan.")
        scanned_at = clock.iso(self.now())
        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO new_document_requests (requester, original_filename,"
                " stored_path, doc_type_id, title, reason, status, scan_status,"
                " scan_engine, scan_detail, scanned_at, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?)",
                (actor["username"], filename, staging, doc_type_id, title, reason,
                 scan.status, scan.engine, scan.detail, scanned_at, now))
            rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        self._audit(self.db.conn(), actor["username"], "uploaddoc.created",
                    "new_document_request", str(rid),
                    {"filename": filename, "doc_type_id": doc_type_id,
                     "scan": scan.as_dict()})
        return self._new_doc_request_payload(
            self.db.conn().execute(
                "SELECT * FROM new_document_requests WHERE id = ?", (rid,)).fetchone())

    def list_new_document_requests(self, actor_name, scope="pending"):
        actor = self._actor(actor_name)
        if scope == "mine":
            rows = self.db.conn().execute(
                "SELECT * FROM new_document_requests WHERE requester = ?"
                " ORDER BY id DESC", (actor["username"],)).fetchall()
        else:
            self._need(actor, "DOC_CONTROL", "ADMIN")
            if scope == "pending":
                rows = self.db.conn().execute(
                    "SELECT * FROM new_document_requests WHERE status = 'PENDING'"
                    " ORDER BY id DESC").fetchall()
            else:
                rows = self.db.conn().execute(
                    "SELECT * FROM new_document_requests ORDER BY id DESC").fetchall()
        return [self._new_doc_request_payload(r) for r in rows]

    def approve_new_document(self, actor_name, request_id, department,
                             doc_code=None):
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        row = self.db.conn().execute(
            "SELECT * FROM new_document_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Permintaan dokumen baru tidak ditemukan.")
        if row["status"] != "PENDING":
            raise ApiError(409, "invalid_state", "Permintaan sudah diproses.")
        dept = self._require_department(department)
        department = dept["code"]
        # generate doc_code
        if not doc_code:
            doc_code = self._generate_doc_code(department)
        # ensure unique
        existing = self.db.conn().execute(
            "SELECT id FROM documents WHERE doc_code = ?", (doc_code,)).fetchone()
        if existing is not None:
            raise ApiError(409, "duplicate_code", "Kode dokumen sudah ada.")
        # Simpan mengikuti struktur asli DOC-CONTROL:
        # <folder departemen>/<folder jenis dokumen>/<file>.
        from .storage import _sanitize_filename
        filename = _sanitize_filename(row["original_filename"])
        doc_type = None
        if row["doc_type_id"] is not None:
            doc_type = self.db.conn().execute(
                "SELECT * FROM document_types WHERE id = ?",
                (row["doc_type_id"],)).fetchone()
        dept_folder = self._department_folder(dept, actor["username"])
        type_folder = self._type_folder(dept_folder, doc_type)
        target_dir = f"{dept_folder}/{type_folder}" if type_folder else dept_folder
        nas_path = self._unique_doc_path(target_dir, filename)
        # move file
        self.storage.move_upload_to_doc(row["stored_path"], nas_path)
        from .storage import sha256_file
        file_hash = sha256_file(self.storage.source_path(nas_path))
        now = clock.iso(self.now())
        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO documents (doc_code, title, department, nas_path,"
                " current_hash, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'AVAILABLE', ?, ?)",
                (doc_code, row["title"], department, nas_path, file_hash,
                 now, now))
            doc_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "UPDATE new_document_requests SET status='APPROVED', reviewed_by=?,"
                " reviewed_at=?, department=?, doc_code=? WHERE id=?",
                (actor["username"], now, department, doc_code, request_id))
        self._audit(self.db.conn(), actor["username"], "uploaddoc.approved",
                    "new_document_request", str(request_id),
                    {"doc_code": doc_code, "department": department})
        return {
            "status": "APPROVED",
            "doc_code": doc_code,
            "document_id": doc_id,
            "department": department,
            "nas_path": nas_path,
        }

    def reject_new_document(self, actor_name, request_id, note=""):
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        row = self.db.conn().execute(
            "SELECT * FROM new_document_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Permintaan dokumen baru tidak ditemukan.")
        if row["status"] != "PENDING":
            raise ApiError(409, "invalid_state", "Permintaan sudah diproses.")
        now = clock.iso(self.now())
        with self.db.write() as conn:
            conn.execute(
                "UPDATE new_document_requests SET status='REJECTED', reviewed_by=?,"
                " reviewed_at=?, reviewer_note=? WHERE id=?",
                (actor["username"], now, note or "", request_id))
        self.storage.drop_staging(row["stored_path"])
        self._audit(self.db.conn(), actor["username"], "uploaddoc.rejected",
                    "new_document_request", str(request_id), {"note": note or ""})
        return {"status": "REJECTED"}

    def _generate_doc_code(self, department):
        import random, string
        prefix = "DC-" + (department[:3].upper() if department else "DOC")
        # ensure alphanumeric
        prefix = "".join(c for c in prefix if c.isalnum() or c == "-")
        for _ in range(10):
            code = "%s-%s" % (prefix, "".join(
                random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4)))
            exists = self.db.conn().execute(
                "SELECT 1 FROM documents WHERE doc_code = ?", (code,)).fetchone()
            if not exists:
                return code
        raise ApiError(500, "code_gen_failed", "Gagal membuat kode dokumen.")

    def _document_type_payload(self, row):
        return {
            "id": row["id"],
            "code": row["code"],
            "name": row["name"],
            "description": row["description"],
            "active": bool(row["active"]),
        }

    def _new_doc_request_payload(self, row):
        doc_type = None
        if row["doc_type_id"] is not None:
            dt = self.db.conn().execute(
                "SELECT * FROM document_types WHERE id = ?", (row["doc_type_id"],)).fetchone()
            if dt is not None:
                doc_type = self._document_type_payload(dt)
        requester = self.db.conn().execute(
            "SELECT display_name, department FROM users WHERE username = ?",
            (row["requester"],)).fetchone()
        return {
            "id": row["id"],
            "requester": row["requester"],
            "requester_name": ((requester["display_name"] or row["requester"])
                               if requester is not None else row["requester"]),
            "requester_department": ((requester["department"] or "")
                                     if requester is not None else ""),
            "original_filename": row["original_filename"],
            "doc_type": doc_type,
            "title": row["title"],
            "reason": row["reason"],
            "status": row["status"],
            "department": row["department"],
            "doc_code": row["doc_code"],
            "reviewed_by": row["reviewed_by"],
            "reviewer_note": row["reviewer_note"],
            "scan": {
                "status": row["scan_status"],
                "engine": row["scan_engine"],
                "detail": row["scan_detail"],
                "scanned_at": row["scanned_at"],
            },
            "created_at": row["created_at"],
        }

    # --------------------------------------------------------- akses database (IT)
    def db_tables(self, actor_name):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        rows = self.db.conn().execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table','view')"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
        out = []
        for r in rows:
            try:
                cnt = self.db.conn().execute(
                    f'SELECT COUNT(*) FROM "{r["name"]}"').fetchone()[0]
            except Exception:
                cnt = None
            out.append({"name": r["name"], "type": r["type"], "rows": cnt})
        return out

    def db_table_rows(self, actor_name, table, limit=50):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        table = (table or "").strip()
        if not table or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
            raise ApiError(400, "invalid_table", "Nama tabel tidak valid.")
        exists = self.db.conn().execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name = ?",
            (table,)).fetchone()
        if not exists:
            raise ApiError(404, "not_found", "Tabel tidak ditemukan.")
        limit = max(1, min(int(limit or 50), 500))
        cur = self.db.conn().execute(f'SELECT * FROM "{table}" LIMIT ?', (limit,))
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        return {"table": table, "columns": cols, "rows": rows, "limit": limit}

    def db_query(self, actor_name, sql):
        """Query SQL dari halaman IT: SELECT/PRAGMA/WITH dan CRUD data."""
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        sql = (sql or "").strip()
        if not sql:
            raise ApiError(400, "invalid_query", "Query wajib diisi.")
        lowered = sql.lower().lstrip()
        read_kind = (lowered.startswith("select") or lowered.startswith("pragma")
                     or lowered.startswith("with"))
        verb = lowered.split(None, 1)[0] if lowered else ""
        write_kind = verb in ("insert", "replace", "update", "delete")
        if not read_kind and not write_kind:
            raise ApiError(
                400, "forbidden_query",
                "Hanya SELECT/PRAGMA/WITH/INSERT/UPDATE/DELETE yang diizinkan.")
        # Blok multi-statement; satu query per eksekusi supaya aman.
        cleaned = sql.rstrip().rstrip(";").strip()
        if ";" in cleaned:
            raise ApiError(400, "forbidden_query", "Multi-statement tidak diizinkan.")

        if read_kind:
            cur = self.db.conn().execute(sql)
            affected = None
        else:
            with self.db.write() as conn:
                cur = conn.execute(sql)
                affected = cur.rowcount
        if cur.description is None:
            return {"columns": [], "rows": [], "affected": affected,
                    "write": write_kind}
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        return {"columns": cols, "rows": rows, "affected": affected,
                "write": write_kind}

    # ----- BACKUP & RESTORE DATABASE --------------------------------
    def _backup_to(self, target):
        """Salin database hidup ke file lain memakai API backup SQLite.

        API ini menghasilkan snapshot konsisten tanpa menghentikan gateway.
        """
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        dest = sqlite3.connect(str(target))
        try:
            self.db.conn().backup(dest)
            dest.commit()
        finally:
            dest.close()
        return target

    def backup_database(self, actor_name):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        filename = ("editgateway-backup-"
                    + self.now().strftime("%Y%m%d-%H%M%S") + ".db")
        with tempfile.TemporaryDirectory(prefix="editgw-backup-") as tmp:
            data = self._backup_to(Path(tmp) / filename).read_bytes()
        self._audit(self.db.conn(), actor["username"], "db.backup",
                    "database", "", {"filename": filename,
                                      "bytes": len(data)})
        return {"filename": filename, "data": data}

    def restore_database(self, actor_name, filename, content_base64):
        """Pulihkan database dari unggahan .db setelah validasi.

        Sebelum menimpa, snapshot database saat ini disimpan ke folder
        ``backups`` supaya restore yang salah masih bisa dibatalkan.
        """
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        if not content_base64:
            raise ApiError(400, "invalid_backup", "File backup wajib diunggah.")
        try:
            data = base64.b64decode(content_base64, validate=True)
        except (ValueError, TypeError):
            raise ApiError(400, "invalid_backup", "File backup bukan base64 valid.")
        if not data:
            raise ApiError(400, "invalid_backup", "File backup kosong.")
        if len(data) > 256 * 1024 * 1024:
            raise ApiError(400, "invalid_backup", "Ukuran backup maksimal 256 MB.")

        safe_name = Path(filename or "backup.db").name
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", safe_name)[:120] or "backup.db"
        required = {"users", "documents", "requests", "tokens",
                    "checkouts", "settings", "audit_logs"}
        with tempfile.TemporaryDirectory(prefix="editgw-restore-") as tmp:
            uploaded = Path(tmp) / "upload.db"
            uploaded.write_bytes(data)
            source = sqlite3.connect(str(uploaded))
            try:
                integrity = source.execute("PRAGMA integrity_check").fetchone()[0]
                tables = {row[0] for row in source.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'")}
            except sqlite3.DatabaseError:
                raise ApiError(400, "invalid_backup",
                               "File bukan database SQLite yang valid.")
            finally:
                source.close()
            if integrity != "ok":
                raise ApiError(400, "invalid_backup",
                               f"Integritas database gagal: {integrity}")
            missing = sorted(required - tables)
            if missing:
                raise ApiError(
                    400, "invalid_backup",
                    "Backup bukan database EditGateway (tabel hilang: "
                    + ", ".join(missing) + ").")

            # Snapshot pengaman sebelum menimpa database yang sedang dipakai.
            stamp = self.now().strftime("%Y%m%d-%H%M%S")
            safety = self._backup_to(
                Path(self.db.path).parent / "backups" /
                f"pre-restore-{stamp}.db")

            source = sqlite3.connect(str(uploaded))
            try:
                source.backup(self.db.conn())
            finally:
                source.close()

        conn = self.db.conn()
        # Pastikan tabel baru (mis. notifications) ada di database hasil restore.
        conn.executescript(SCHEMA)
        settings = self.get_settings()
        try:
            self.storage.set_roots(doc_root=settings.get("doc_root"),
                                   work_root=settings.get("work_root"))
        except Exception:
            pass
        self._audit(conn, actor["username"], "db.restore", "database", "",
                    {"filename": safe_name, "safety_backup": safety.name,
                     "bytes": len(data)})
        return {"ok": True, "restored": safe_name,
                "safety_backup": safety.name}

    def list_doc_folders(self, actor_name):
        self._actor(actor_name)
        root = self.storage.doc_root
        folders = []
        if root.is_dir():
            for p in sorted(root.iterdir()):
                if p.is_dir() and not is_nas_metadata(p.name):
                    folders.append(p.name)
        return folders

    def list_doc_tree(self, actor_name):
        """Hirarki folder DOC-CONTROL apa adanya, termasuk foldernya.

        Dokumen Control dan IT melihat seluruh root. Pegawai hanya melihat
        foldernya sendiri dan rantai folder dari DOC-CONTROL menuju folder itu
        (folder level pertama yang terdaftar di kolom `folder`), jadi struktur
        yang tampil sama dengan yang mereka lihat di NAS — termasuk nama
        foldernya — tanpa bisa membuka departemen lain.
        """
        actor = self._actor(actor_name)
        self._need(actor, "USER", "DOC_CONTROL", "ADMIN")
        self.repair_nas_documents()
        root = self.storage.doc_root
        department = None
        base = ""
        hidden = False
        if actor["role"] == "USER":
            own = self._department_of(actor)
            if not own:
                return {"name": "DOC-CONTROL", "type": "folder", "path": "",
                        "department": None, "children": []}
            department = self.db.conn().execute(
                "SELECT * FROM departments WHERE code = ?", (own,)).fetchone()
            if department is None:
                return {"name": "DOC-CONTROL", "type": "folder", "path": "",
                        "department": own, "children": []}
            try:
                recorded = self._normalize_department_folder(department["folder"])
            except ApiError:
                recorded = ""
            # Folder yang tercatat bisa saja sudah diubah namanya di NAS. Pakai
            # kandidat pertama yang benar-benar ada, termasuk folder yang
            # ditebak dari path dokumen departemen itu.
            candidates = [recorded, self._find_department_folder(department),
                          self._department_folder_from_documents(own),
                          self._folder_part(department["name"]), own]
            base = next((out for out in candidates
                         if out and (root / out).is_dir()), "")
            hidden = True
        start = (root / base) if base else root
        registered = {}
        for row in self.db.conn().execute("SELECT * FROM documents").fetchall():
            registered[row["nas_path"]] = row

        def scan(dirpath, rel):
            children = []
            try:
                entries = sorted(dirpath.iterdir(),
                                 key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                return children
            for p in entries:
                # File metadata Synology (@SynoEAStream, @eaDir) bukan dokumen,
                # jadi tidak ditampilkan walau tidak tersembunyi.
                if is_nas_metadata(p.name):
                    continue
                if hidden and (p.name.startswith(".") or
                               p.name.startswith("~$")):
                    continue
                r = (rel + "/" + p.name) if rel else p.name
                if p.is_dir():
                    children.append({
                        "name": p.name, "type": "folder", "path": r,
                        "children": scan(p, r),
                    })
                else:
                    try:
                        size = p.stat().st_size
                    except OSError:
                        size = None
                    info = {"name": p.name, "type": "file", "path": r,
                            "size": size}
                    d = registered.get(r)
                    if d is not None:
                        payload = self._document_payload(d)
                        info["doc_code"] = d["doc_code"]
                        info["status"] = d["status"]
                        info["is_new"] = payload["is_new"]
                        info["is_recently_edited"] = payload["is_recently_edited"]
                        info["created_at"] = payload["created_at"]
                        info["updated_at"] = payload["updated_at"]
                    children.append(info)
            return children

        department_code = department["code"] if department is not None else None
        if department is not None and not base:
            # Folder departemen belum diketahui, jadi jangan tampilkan root
            # (bisa membocorkan dokumen departemen lain).
            return {"name": root.name or "DOC-CONTROL", "type": "folder",
                    "path": "", "department": department_code,
                    "children": []}
        if not start.is_dir():
            return {"name": base.replace("/", " - ") or "DOC-CONTROL",
                    "type": "folder", "path": "",
                    "department": department_code, "children": []}

        children = scan(start, base)
        if department is not None and base:
            # Rantai folder DOC-CONTROL -> ... -> folder departemen tetap
            # tampil sebagai folder, supaya pegawai melihat struktur NAS utuh
            # dan bukan hanya tumpukan file dari folder terdalam.
            parts = [part for part in base.split("/") if part]
            for depth in range(len(parts)):
                node = {
                    "name": parts[depth], "type": "folder",
                    "path": "/".join(parts[:depth + 1]),
                    "children": children,
                }
                if depth == len(parts) - 1:
                    # Folder departemen dibuka langsung, jadi subfolder dan
                    # file-nya terlihat tanpa klik tambahan.
                    node["open"] = True
                children = [node]
        return {"name": root.name or "DOC-CONTROL", "type": "folder",
                "path": "", "department": department_code,
                "children": children}

    # ------------------------------------------------- penjelajah dokumen
    @staticmethod
    def _clean_doc_path(path):
        text = (path or "").strip().replace("\\", "/").strip("/")
        parts = [part for part in text.split("/") if part]
        if any(part in (".", "..") for part in parts):
            raise ApiError(400, "invalid_path", "Path tidak valid.")
        return "/".join(parts)

    @staticmethod
    def _doc_name(name, label="Nama"):
        text = (name or "").strip()
        if not DOC_NAME_RE.match(text):
            raise ApiError(
                400, "invalid_name",
                f"{label} hanya boleh huruf, angka, spasi, titik, garis bawah, "
                "strip (maksimal 80 karakter).")
        return text

    def _doc_actor(self, actor_name):
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        return actor

    def doc_file(self, actor_name, path):
        """File otoritatif untuk dibuka Dokumen Control di browser/Word."""
        self._doc_actor(actor_name)
        relative = self._clean_doc_path(path)
        if not relative:
            raise ApiError(400, "invalid_path", "Path file wajib diisi.")
        try:
            return self.storage.source_path(relative)
        except StorageError:
            raise ApiError(404, "not_found", "File tidak ditemukan di DOC-CONTROL.")

    def preview_document(self, actor_name, doc_code):
        """File otoritatif untuk pratinjau, dengan isolasi departemen.

        Pegawai hanya boleh mempratinjau dokumen departemennya sendiri;
        Dokumen Control dan IT boleh semua dokumen terdaftar. File yang tidak
        terdaftar di tabel documents tidak bisa dipratinjau lewat jalur ini.
        """
        actor = self._actor(actor_name)
        row = self.db.conn().execute(
            "SELECT * FROM documents WHERE doc_code = ?", (doc_code,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Dokumen tidak ditemukan.")
        if self._is_abolished(row):
            raise ApiError(404, "not_found",
                           "Dokumen tidak ditemukan (sudah diabolish).")
        if actor["role"] == "USER":
            own = self._department_of(actor)
            if not own or own != (row["department"] or "").strip().upper():
                raise ApiError(403, "forbidden",
                               "Dokumen ini bukan milik departemen Anda.")
        try:
            return self.storage.source_path(row["nas_path"])
        except StorageError:
            raise ApiError(404, "not_found",
                           "File dokumen tidak ditemukan di DOC-CONTROL.")

    def preview_new_document(self, actor_name, request_id):
        """Pratinjau file unggahan yang masih menunggu tinjauan."""
        actor = self._actor(actor_name)
        row = self.db.conn().execute(
            "SELECT * FROM new_document_requests WHERE id = ?",
            (request_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found",
                           "Permintaan dokumen baru tidak ditemukan.")
        if actor["role"] == "USER" and row["requester"] != actor["username"]:
            raise ApiError(403, "forbidden", "Ini bukan unggahan Anda.")
        try:
            path = self.storage.staging_file(row["stored_path"])
        except StorageError:
            raise ApiError(400, "invalid_path", "Path file unggahan tidak valid.")
        if not path.is_file():
            raise ApiError(404, "not_found",
                           "File unggahan sudah tidak tersedia (sudah diproses).")
        return path

    def create_doc_folder(self, actor_name, path):
        actor = self._doc_actor(actor_name)
        relative = self._clean_doc_path(path)
        if not relative:
            raise ApiError(400, "invalid_path", "Nama folder wajib diisi.")
        for part in relative.split("/"):
            self._doc_name(part, "Nama folder")
        try:
            self.storage.create_doc_folder(relative)
        except StorageError as exc:
            raise ApiError(409, "file_operation_failed", str(exc))
        self._audit(self.db.conn(), actor["username"], "docfolder.created",
                    "document_folder", relative, {"path": relative})
        return {"path": relative}

    def rename_doc_folder(self, actor_name, path, new_name):
        actor = self._doc_actor(actor_name)
        relative = self._clean_doc_path(path)
        if not relative:
            raise ApiError(400, "invalid_path", "Folder wajib dipilih.")
        clean_name = self._doc_name(new_name, "Nama folder baru")
        parent = relative.rsplit("/", 1)[0] if "/" in relative else ""
        new_relative = f"{parent}/{clean_name}" if parent else clean_name
        if new_relative == relative:
            raise ApiError(400, "invalid_name", "Nama folder tidak berubah.")

        rows = self.db.conn().execute(
            "SELECT id, status, nas_path FROM documents WHERE nas_path LIKE ?",
            (relative + "/%",)).fetchall()
        if any(row["status"] == "CHECKED_OUT" for row in rows):
            raise ApiError(409, "document_locked",
                           "Folder berisi dokumen yang sedang diedit.")
        try:
            self.storage.rename_doc_folder(relative, clean_name)
        except StorageError as exc:
            raise ApiError(409, "file_operation_failed", str(exc))

        with self.db.write() as conn:
            for row in rows:
                suffix = row["nas_path"][len(relative):]
                conn.execute("UPDATE documents SET nas_path = ? WHERE id = ?",
                             (new_relative + suffix, row["id"]))
            self._audit(conn, actor["username"], "docfolder.renamed",
                        "document_folder", relative,
                        {"from": relative, "to": new_relative,
                         "documents": len(rows)})
        return {"path": new_relative, "documents": len(rows)}

    def _tracked_document(self, relative, lock_check=True):
        row = self.db.conn().execute(
            "SELECT * FROM documents WHERE nas_path = ?", (relative,)).fetchone()
        if row is not None and lock_check and row["status"] == "CHECKED_OUT":
            raise ApiError(409, "document_locked",
                           "Dokumen sedang diedit. Tunggu submit atau cabut sesinya.")
        return row

    def move_doc_file(self, actor_name, path, target_folder):
        actor = self._doc_actor(actor_name)
        relative = self._clean_doc_path(path)
        if not relative:
            raise ApiError(400, "invalid_path", "File wajib dipilih.")
        folder = self._clean_doc_path(target_folder)
        for part in folder.split("/") if folder else []:
            self._doc_name(part, "Nama folder tujuan")
        document = self._tracked_document(relative)
        try:
            target = self.storage.move_doc_file(relative, folder)
        except StorageError as exc:
            raise ApiError(409, "file_operation_failed", str(exc))
        new_relative = target.relative_to(self.storage.doc_root).as_posix()
        if document is not None:
            self.db.conn().execute(
                "UPDATE documents SET nas_path = ? WHERE id = ?",
                (new_relative, document["id"]))
            self.db.conn().commit()
        self._audit(self.db.conn(), actor["username"], "docfile.moved",
                    "document_file", relative,
                    {"from": relative, "to": new_relative,
                     "doc_code": document["doc_code"] if document is not None else None})
        return {"path": new_relative}

    def rename_doc_file(self, actor_name, path, new_name):
        actor = self._doc_actor(actor_name)
        relative = self._clean_doc_path(path)
        if not relative:
            raise ApiError(400, "invalid_path", "File wajib dipilih.")
        clean_name = self._doc_name(new_name, "Nama file baru")
        document = self._tracked_document(relative)
        try:
            target = self.storage.rename_doc_file(relative, clean_name)
        except StorageError as exc:
            raise ApiError(409, "file_operation_failed", str(exc))
        new_relative = target.relative_to(self.storage.doc_root).as_posix()
        if document is not None:
            self.db.conn().execute(
                "UPDATE documents SET nas_path = ? WHERE id = ?",
                (new_relative, document["id"]))
            self.db.conn().commit()
        self._audit(self.db.conn(), actor["username"], "docfile.renamed",
                    "document_file", relative,
                    {"from": relative, "to": new_relative,
                     "doc_code": document["doc_code"] if document is not None else None})
        return {"path": new_relative}

    # --------------------------------------------------------------- auth
    @staticmethod
    def _revoke_sessions(conn, username, keep_key=None):
        """Hapus sesi login milik user (mis. setelah ganti/reset password)."""
        if keep_key:
            conn.execute("DELETE FROM sessions WHERE username = ? AND token != ?",
                         (username, keep_key))
        else:
            conn.execute("DELETE FROM sessions WHERE username = ?", (username,))

    def session_user(self, token):
        if not token:
            return None
        key = session_key(token)
        row = self.db.conn().execute(
            "SELECT username, expires_at, last_seen_at FROM sessions"
            " WHERE token = ?", (key,)).fetchone()
        if row is None:
            return None
        now = self.now()
        if row["expires_at"] < clock.iso(now):
            try:
                self.db.conn().execute("DELETE FROM sessions WHERE token = ?", (key,))
                self.db.conn().commit()
            except Exception:
                pass
            return None
        # Sesi milik akun yang sudah dinonaktifkan/dihapus langsung tidak berlaku.
        user = self.db.conn().execute(
            "SELECT active FROM users WHERE username = ?",
            (row["username"],)).fetchone()
        if user is None or not user["active"]:
            return None
        # Catat aktivitas terakhir untuk halaman monitoring IT (hemat: 1/menit).
        cutoff = clock.iso(clock.plus_hours(now, -SESSION_TOUCH_SECONDS / 3600.0))
        if not (row["last_seen_at"] or "") or row["last_seen_at"] < cutoff:
            try:
                self.db.conn().execute(
                    "UPDATE sessions SET last_seen_at = ? WHERE token = ?",
                    (clock.iso(now), key))
                self.db.conn().commit()
            except Exception:
                pass
        return row["username"]

    def _login_keys(self, ip, username):
        ip = (ip or "-").strip() or "-"
        return [(f"user:{ip}:{(username or '').strip().lower()}", LOGIN_MAX_FAILURES),
                (f"ip:{ip}", LOGIN_IP_MAX_FAILURES)]

    def _new_session(self, username, source="LOCAL", ip=None, user_agent=None):
        """Buat satu-satunya sesi aktif akun (login satu perangkat).

        Pengecekan dilakukan di dalam BEGIN IMMEDIATE, jadi dua login yang
        hampir bersamaan tidak bisa sama-sama membuat sesi. Sesi yang sudah
        kedaluwarsa dibuang dulu, sehingga akun tetap bisa masuk lagi tanpa
        menunggu admin.
        """
        token = secrets.token_urlsafe(32)
        key = session_key(token)
        now = clock.iso(self.now())
        expires = clock.iso(clock.plus_hours(self.now(), SESSION_HOURS))
        try:
            with self.db.write() as conn:
                conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
                active = conn.execute(
                    "SELECT expires_at FROM sessions WHERE username = ?"
                    " ORDER BY created_at DESC LIMIT 1", (username,)).fetchone()
                if active is not None:
                    raise ApiError(
                        409, "session_active",
                        "Akun ini masih login di perangkat lain. Logout dulu "
                        "di perangkat tersebut, atau tunggu sesinya berakhir "
                        "sebelum login di perangkat ini.",
                        extra={"expires_at": active["expires_at"]})
                conn.execute(
                    "INSERT INTO sessions (token, username, created_at, expires_at,"
                    " ip, user_agent, last_seen_at) VALUES (?,?,?,?,?,?,?)",
                    (key, username, now, expires,
                     (ip or "").strip()[:64],
                     (user_agent or "").strip()[:300], now))
                self._audit(conn, username, "auth.login", "session", key[:12],
                            {"source": source})
        except ApiError as exc:
            if exc.code == "session_active":
                self._audit(self.db.conn(), username, "auth.login_blocked",
                            "session", (ip or "")[:64],
                            {"reason": "session_active"})
            raise
        return {"token": token, "expires_at": expires,
                "user": self._user_payload(username)}

    def login(self, username, password, ip=None, user_agent=None):
        username = (username or "").strip()
        if not username or password is None:
            raise ApiError(400, "invalid_input", "Username dan password wajib diisi.")
        if len(username) > 64 or len(str(password)) > MAX_PASSWORD_LEN:
            raise ApiError(401, "invalid_credentials", "Username atau password salah.")
        keys = self._login_keys(ip, username)
        wait = self._login_throttle.remaining(keys)
        if wait:
            raise ApiError(
                429, "too_many_attempts",
                "Terlalu banyak percobaan login. Coba lagi dalam "
                f"{max(1, wait // 60)} menit.",
                extra={"retry_after": wait})

        row = self.db.conn().execute(
            "SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if row is None or not row["active"]:
            # Verifikasi tiruan supaya waktu respons tidak membocorkan apakah
            # username terdaftar, lalu catat percobaan gagal.
            _verify_password(password, _DUMMY_PASSWORD_HASH)
            self._login_throttle.fail(keys)
            self._audit(self.db.conn(), username or "-", "auth.login_failed",
                        "session", (ip or "")[:64], {"reason": "unknown_or_inactive"})
            raise ApiError(401, "invalid_credentials", "Username atau password salah.")
        if not _verify_password(password, row["password_hash"]):
            self._login_throttle.fail(keys)
            self._audit(self.db.conn(), username, "auth.login_failed",
                        "session", (ip or "")[:64], {"reason": "wrong_password"})
            raise ApiError(401, "invalid_credentials", "Username atau password salah.")

        self._login_throttle.reset(keys)
        # Password hash lama (SHA-256 cepat) di-upgrade diam-diam.
        if _password_needs_rehash(row["password_hash"]):
            self.db.conn().execute(
                "UPDATE users SET password_hash = ? WHERE username = ?",
                (_hash_password(password), username))
            self.db.conn().commit()
        return self._new_session(username, ip=ip, user_agent=user_agent)

    def list_sessions(self, actor_name):
        """Daftar sesi login yang masih aktif, khusus ADMIN (halaman IT)."""
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        rows = self.db.conn().execute(
            "SELECT s.username, s.created_at, s.expires_at, s.last_seen_at,"
            " s.ip, s.user_agent, u.display_name, u.role, u.department"
            " FROM sessions s LEFT JOIN users u ON u.username = s.username"
            " WHERE s.expires_at >= ? ORDER BY s.created_at DESC",
            (clock.iso(self.now()),)).fetchall()
        return [{
            "username": row["username"],
            "display_name": row["display_name"] or "",
            "role": row["role"] or "",
            "department": row["department"] or "",
            "ip": row["ip"] or "",
            "user_agent": row["user_agent"] or "",
            "device": device_label(row["user_agent"]),
            "created_at": row["created_at"],
            "last_seen_at": row["last_seen_at"] or row["created_at"],
            "expires_at": row["expires_at"],
        } for row in rows]

    def revoke_session(self, actor_name, username):
        """Cabut sesi login satu akun dari halaman IT."""
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        username = (username or "").strip()
        if not username:
            raise ApiError(400, "invalid_input", "Username wajib diisi.")
        row = self.db.conn().execute(
            "SELECT 1 FROM sessions WHERE username = ? AND expires_at >= ?",
            (username, clock.iso(self.now()))).fetchone()
        if row is None:
            raise ApiError(404, "not_found",
                           f"Tidak ada sesi aktif untuk {username}.")
        self.db.conn().execute("DELETE FROM sessions WHERE username = ?", (username,))
        self.db.conn().commit()
        self._audit(self.db.conn(), actor["username"], "auth.session_revoked",
                    "session", username, {"target": username})
        return {"username": username, "revoked": True}

    def logout(self, token):
        if token:
            key = session_key(token)
            self.db.conn().execute("DELETE FROM sessions WHERE token = ?", (key,))
            self.db.conn().commit()
        return {"ok": True}

    def list_users(self, actor_name=None):
        """Daftar pengguna; wajib login (bukan lagi endpoint publik)."""
        actor = self._actor(actor_name)
        if actor["role"] == "ADMIN":
            rows = self.db.conn().execute(
                "SELECT username, display_name, email, role, department, active, created_at"
                " FROM users ORDER BY username").fetchall()
            return [dict(row) for row in rows]
        rows = self.db.conn().execute(
            "SELECT username, display_name, role, department FROM users WHERE active = 1"
            " ORDER BY username").fetchall()
        return [dict(row) for row in rows]

    # ----------------------------------------------------------- departemen
    def list_departments(self, actor_name, include_inactive=False):
        self._actor(actor_name)
        sql = "SELECT * FROM departments"
        if not include_inactive:
            sql += " WHERE active = 1"
        sql += " ORDER BY code"
        return [self._department_payload(row)
                for row in self.db.conn().execute(sql).fetchall()]

    def create_department(self, actor_name, code, name, folder=""):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        code = self._normalize_department_code(code)
        name = (name or "").strip()
        folder = self._normalize_department_folder(folder)
        if not name:
            raise ApiError(400, "invalid_input", "Nama departemen wajib diisi.")
        if len(name) > 80:
            raise ApiError(400, "invalid_input", "Nama departemen maksimal 80 karakter.")
        if self.db.conn().execute(
                "SELECT 1 FROM departments WHERE code = ?", (code,)).fetchone():
            raise ApiError(409, "duplicate_department", "Kode departemen sudah ada.")
        now = clock.iso(self.now())
        cursor = self.db.conn().execute(
            "INSERT INTO departments (code, name, folder, active, created_at)"
            " VALUES (?, ?, ?, 1, ?)", (code, name, folder, now))
        self.db.conn().commit()
        dept_id = cursor.lastrowid
        self._audit(self.db.conn(), actor["username"], "department.created",
                    "department", str(dept_id),
                    {"code": code, "name": name, "folder": folder})
        row = self.db.conn().execute(
            "SELECT * FROM departments WHERE id = ?", (dept_id,)).fetchone()
        return self._department_payload(row)

    def update_department(self, actor_name, dept_id, code=None, name=None,
                          active=None, folder=None):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        row = self.db.conn().execute(
            "SELECT * FROM departments WHERE id = ?", (dept_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Departemen tidak ditemukan.")
        new_code = (self._normalize_department_code(code)
                    if code is not None else row["code"])
        new_name = ((name or "").strip() if name is not None else row["name"])
        new_folder = (self._normalize_department_folder(folder)
                      if folder is not None else (row["folder"] or ""))
        if not new_name:
            raise ApiError(400, "invalid_input", "Nama departemen wajib diisi.")
        new_active = 1 if (active if active is not None else row["active"]) else 0

        if new_code != row["code"]:
            duplicate = self.db.conn().execute(
                "SELECT 1 FROM departments WHERE code = ? AND id != ?",
                (new_code, dept_id)).fetchone()
            if duplicate:
                raise ApiError(409, "duplicate_department", "Kode departemen sudah ada.")

        if not new_active:
            in_use = self.db.conn().execute(
                "SELECT (SELECT COUNT(*) FROM users WHERE department = ?)"
                " + (SELECT COUNT(*) FROM documents WHERE department = ?) AS n",
                (row["code"], row["code"])).fetchone()["n"]
            if in_use:
                raise ApiError(
                    409, "department_in_use",
                    "Departemen masih dipakai pengguna atau dokumen. "
                    "Pindahkan dulu sebelum dinonaktifkan.")

        with self.db.write() as conn:
            conn.execute(
                "UPDATE departments SET code = ?, name = ?, folder = ?, active = ?"
                " WHERE id = ?",
                (new_code, new_name, new_folder, new_active, dept_id))
            if new_code != row["code"]:
                # Ganti kode = ganti referensi di pengguna, dokumen, dan riwayat upload.
                conn.execute("UPDATE users SET department = ? WHERE department = ?",
                             (new_code, row["code"]))
                conn.execute("UPDATE documents SET department = ? WHERE department = ?",
                             (new_code, row["code"]))
                conn.execute(
                    "UPDATE new_document_requests SET department = ? WHERE department = ?",
                    (new_code, row["code"]))
            self._audit(conn, actor["username"], "department.updated",
                        "department", str(dept_id),
                        {"code": new_code, "name": new_name,
                         "folder": new_folder,
                         "active": bool(new_active), "old_code": row["code"]})
        updated = self.db.conn().execute(
            "SELECT * FROM departments WHERE id = ?", (dept_id,)).fetchone()
        return self._department_payload(updated)

    def create_user(self, actor_name, username, display_name, email=None, role="USER",
                    password=None, department=None):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        username = (username or "").strip()
        display_name = (display_name or "").strip()
        if not username or not display_name:
            raise ApiError(400, "invalid_input", "Username dan nama wajib diisi.")
        if not USERNAME_RE.match(username):
            raise ApiError(
                400, "invalid_username",
                "Username 3-32 karakter: huruf, angka, titik, garis bawah, "
                "atau strip (tanpa spasi).")
        if len(display_name) > 80:
            raise ApiError(400, "invalid_input", "Nama maksimal 80 karakter.")
        if role not in ("USER", "DOC_CONTROL", "ADMIN"):
            raise ApiError(400, "invalid_role", "Peran tidak valid.")
        department = (department or "").strip().upper()
        if role == "USER":
            department = self._require_department(department)["code"]
        else:
            department = ""  # Dokumen Control/IT melihat semua departemen.
        if not password:
            raise ApiError(400, "invalid_password", "Password wajib diisi.")
        _check_password(password, username)
        if self.db.conn().execute(
                "SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            raise ApiError(409, "duplicate_user", "Username sudah dipakai.")
        now = clock.iso(self.now())
        pwd_hash = _hash_password(password)
        self.db.conn().execute(
            "INSERT INTO users (username, display_name, email, role, department,"
            " active, password_hash, created_at) VALUES (?,?,?,?,?,1,?,?)",
            (username, display_name, email, role, department, pwd_hash, now))
        self.db.conn().commit()
        self._audit(self.db.conn(), actor["username"], "USER_CREATE", "user", username,
                    {"role": role, "department": department})
        return self._user_payload(username)

    def update_user(self, actor_name, username, display_name=None, email=None,
                    role=None, active=None, password=None, department=None):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        row = self.db.conn().execute(
            "SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Pengguna tidak ditemukan.")
        if display_name is not None:
            display_name = display_name.strip()
            if not display_name:
                raise ApiError(400, "invalid_input", "Nama wajib diisi.")
        if role is not None and role not in ("USER", "DOC_CONTROL", "ADMIN"):
            raise ApiError(400, "invalid_role", "Peran tidak valid.")
        if password:
            _check_password(password, username)
        new_role = role if role is not None else row["role"]
        new_department = (department.strip().upper() if department is not None
                          else (row["department"] or ""))
        if new_role == "USER":
            new_department = self._require_department(new_department)["code"]
        else:
            new_department = ""
        fields = []
        args = []
        if display_name is not None:
            fields.append("display_name = ?"); args.append(display_name)
        if email is not None:
            fields.append("email = ?"); args.append(email)
        if role is not None:
            fields.append("role = ?"); args.append(role)
        if department is not None or new_department != (row["department"] or ""):
            fields.append("department = ?"); args.append(new_department)
        if active is not None:
            fields.append("active = ?"); args.append(1 if active else 0)
        if password:
            fields.append("password_hash = ?"); args.append(_hash_password(password))
        if not fields:
            return self._user_payload(username)
        args.append(username)
        self.db.conn().execute(
            "UPDATE users SET " + ", ".join(fields) + " WHERE username = ?",
            args)
        # Password direset, role diganti, atau akun dinonaktifkan: sesi lama
        # tidak boleh tetap hidup.
        if password or (role is not None and role != row["role"]) or new_active == 0:
            self._revoke_sessions(self.db.conn(), username)
        self.db.conn().commit()
        self._audit(self.db.conn(), actor["username"], "USER_UPDATE", "user", username,
                    {"role": role, "active": active,
                     "department": new_department,
                     "password_changed": bool(password)})
        return self._user_payload(username)

    def delete_user(self, actor_name, username):
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        if username == actor["username"]:
            raise ApiError(400, "invalid_input", "Tidak bisa menghapus akun sendiri.")
        row = self.db.conn().execute(
            "SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Pengguna tidak ditemukan.")
        try:
            self._revoke_sessions(self.db.conn(), username)
            self.db.conn().execute("DELETE FROM users WHERE username = ?", (username,))
            self.db.conn().commit()
        except Exception:
            raise ApiError(409, "user_in_use",
                           "Pengguna tidak bisa dihapus (masih dipakai di transaksi). "
                           "Nonaktifkan saja.")
        self._audit(self.db.conn(), actor["username"], "USER_DELETE", "user", username, {})
        return {"username": username, "deleted": True}

    # ------------------------------------------- template & impor pengguna
    def user_template_csv(self, actor_name):
        """Template CSV berisi header + satu baris contoh untuk diisi IT."""
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow(USER_TEMPLATE_COLUMNS)
        writer.writerow(USER_TEMPLATE_SAMPLE)
        # BOM supaya Excel membaca UTF-8 (nama beraksen) dengan benar.
        return {"filename": "template-pengguna.csv",
                "data": b"\xef\xbb\xbf" + buffer.getvalue().encode("utf-8")}

    def import_users(self, actor_name, content_base64=None):
        """Buat pengguna dari file CSV hasil template (sebagian boleh gagal)."""
        actor = self._actor(actor_name)
        self._need(actor, "ADMIN")
        if not content_base64:
            raise ApiError(400, "invalid_input", "File template belum dipilih.")
        try:
            raw = base64.b64decode(content_base64)
        except Exception:
            raise ApiError(400, "invalid_file", "Isi file bukan base64 yang valid.")
        if len(raw) > 2 * 1024 * 1024:
            raise ApiError(400, "invalid_file", "Ukuran file maksimal 2 MB.")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            # CSV dari Excel lama kadang masih Windows-1252.
            text = raw.decode("cp1252", "replace")

        reader = csv.DictReader(io.StringIO(text))
        headers = [(name or "").strip().lower()
                   for name in (reader.fieldnames or [])]
        missing = [name for name in USER_TEMPLATE_COLUMNS if name not in headers]
        if missing:
            raise ApiError(400, "invalid_template",
                           "Kolom wajib tidak ditemukan: " + ", ".join(missing))

        created, skipped, errors = [], [], []
        total = 0
        for index, row in enumerate(reader, start=2):
            values = {(key or "").strip().lower(): (value or "").strip()
                      for key, value in row.items() if isinstance(key, str)}
            username = values.get("username", "")
            if not any(values.values()):
                continue  # baris kosong
            total += 1
            if total > MAX_IMPORT_USERS:
                errors.append({"row": index, "username": username,
                               "message": f"Maksimal {MAX_IMPORT_USERS} baris "
                                          "sekali impor; sisanya belum diproses."})
                break
            if username.lower().startswith("contoh."):
                skipped.append({"row": index, "username": username,
                                "reason": "baris contoh template"})
                continue
            role = (values.get("role") or "USER").upper()
            existing = self.db.conn().execute(
                "SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
            if existing:
                skipped.append({"row": index, "username": username,
                                "reason": "username sudah ada"})
                continue
            try:
                user = self.create_user(
                    actor["username"], username, values.get("display_name"),
                    values.get("email") or None, role,
                    values.get("password"), values.get("department"))
                created.append({"row": index, "username": user["username"]})
            except ApiError as exc:
                errors.append({"row": index, "username": username,
                               "message": exc.message})

        self._audit(self.db.conn(), actor["username"], "USER_IMPORT", "user",
                    "template-pengguna.csv",
                    {"created": len(created), "skipped": len(skipped),
                     "errors": len(errors)})
        return {"created": created, "skipped": skipped, "errors": errors,
                "total": total}

    def change_password(self, actor_name, current_password, new_password):
        """Ganti password akun sendiri (tanpa perlu role ADMIN)."""
        actor = self._actor(actor_name)
        if not _verify_password(current_password, actor["password_hash"]):
            raise ApiError(401, "invalid_credentials", "Password saat ini salah.")
        if not new_password:
            raise ApiError(400, "invalid_password", "Password baru wajib diisi.")
        _check_password(new_password, actor["username"])
        if current_password == new_password:
            raise ApiError(400, "invalid_password",
                           "Password baru harus berbeda dari password lama.")
        self.db.conn().execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (_hash_password(new_password), actor["username"]))
        # Semua sesi lain milik akun ini dicabut; sesi yang sedang dipakai
        # untuk mengganti password tetap hidup supaya UI tidak terlempar.
        self._revoke_sessions(self.db.conn(), actor["username"])
        self.db.conn().commit()
        self._audit(self.db.conn(), actor["username"], "user.password_changed",
                    "user", actor["username"], {})
        return {"ok": True}

    def _user_payload(self, username):
        row = self.db.conn().execute(
            "SELECT username, display_name, email, role, department, active, created_at"
            " FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row is not None else None

    def list_documents(self, actor_name, query=None):
        actor = self._actor(actor_name)
        # Dokumen lama dari file metadata NAS diarahkan ke file aslinya dulu,
        # jadi daftar tidak pernah menampilkan akhiran @SynoEAStream.
        self.repair_nas_documents()
        conditions = []
        args = []
        # Dokumen yang di-abolish (soft delete) tidak tampil lagi di daftar
        # utama; hanya muncul di daftar arsip (list_abolished_documents).
        conditions.append("(abolished_at IS NULL OR abolished_at = '')")
        if actor["role"] == "USER":
            # Hanya dokumen departemennya sendiri; user tanpa departemen
            # tidak melihat dokumen apa pun (deny by default).
            own = self._department_of(actor)
            if not own:
                return []
            conditions.append("department = ?")
            args.append(own)
        if query:
            conditions.append("(doc_code LIKE ? OR title LIKE ? OR department LIKE ?)")
            like = f"%{query}%"
            args.extend([like, like, like])
        sql = "SELECT * FROM documents"
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY doc_code"
        rows = self.db.conn().execute(sql, args).fetchall()
        result = []
        for row in rows:
            # Hanya tampilkan dokumen yang file-nya benar-benar ada di root
            # DOC-CONTROL, supaya daftar selalu sesuai dengan kondisi root.
            try:
                self.storage.source_path(row["nas_path"])
            except Exception:
                continue
            result.append(self._document_payload(row))
        return result

    def list_requests(self, actor_name, scope="mine"):
        actor = self._actor(actor_name)
        sql = ("SELECT r.*, d.doc_code, d.title,"
               " u.display_name AS requester_name, u.department AS requester_department,"
               " t.id AS token_id, t.expires_at AS token_expires_at, t.uses AS token_uses,"
               " t.used_at AS token_used_at, t.revoked_at AS token_revoked_at"
               " FROM requests r JOIN documents d ON d.id = r.document_id"
               " LEFT JOIN users u ON u.username = r.requester"
               " LEFT JOIN tokens t ON t.request_id = r.id")
        args = []
        if scope == "mine":
            sql += " WHERE r.requester = ?"
            args = [actor["username"]]
        elif scope == "pending":
            self._need(actor, "DOC_CONTROL", "ADMIN")
            sql += " WHERE r.status = 'PENDING'"
        elif scope == "all":
            self._need(actor, "DOC_CONTROL", "ADMIN")
        else:
            raise ApiError(400, "invalid_input", "scope harus mine, pending, atau all.")
        sql += " ORDER BY r.id DESC"
        rows = self.db.conn().execute(sql, args).fetchall()
        result = [dict(self._request_payload(row),
                       kind="edit") for row in rows]
        # Unggahan dokumen baru ikut masuk riwayat yang sama, supaya pengunggah
        # (dan DC) bisa melihatnya tanpa membuka halaman antrean upload.
        if scope in ("mine", "all"):
            if scope == "mine":
                urows = self.db.conn().execute(
                    "SELECT n.*, u.display_name AS requester_name,"
                    " u.department AS requester_department"
                    " FROM new_document_requests n"
                    " LEFT JOIN users u ON u.username = n.requester"
                    " WHERE n.requester = ? ORDER BY n.id DESC",
                    (actor["username"],)).fetchall()
            else:
                urows = self.db.conn().execute(
                    "SELECT n.*, u.display_name AS requester_name,"
                    " u.department AS requester_department"
                    " FROM new_document_requests n"
                    " LEFT JOIN users u ON u.username = n.requester"
                    " ORDER BY n.id DESC").fetchall()
            for urow in urows:
                try:
                    uploaded_age_h = ((self.now() - clock.parse(urow["created_at"]))
                                      .total_seconds() / 3600)
                except Exception:
                    uploaded_age_h = None
                result.append({
                    "is_new": (uploaded_age_h is not None
                               and 0 <= uploaded_age_h < self.RECENT_HOURS),
                    "is_recently_edited": False,
                    "kind": "upload",
                    "id": urow["id"],
                    "document_id": None,
                    "doc_code": urow["doc_code"] or "—",
                    "title": urow["title"],
                    "filename": urow["original_filename"],
                    "requester": urow["requester"],
                    "requester_name": urow["requester_name"] or urow["requester"],
                    "requester_department": urow["requester_department"] or "",
                    "reason": urow["reason"],
                    "duration_hours": None,
                    "status": urow["status"],
                    "reviewer_note": urow["reviewer_note"] or "",
                    "created_at": urow["created_at"],
                    "token_id": None,
                    "token_expires_at": None,
                    "expires_at": None,
                    "token_uses": 0,
                    "token_used_at": None,
                    "token_used": False,
                    "token_revoked_at": None,
                })
            result.sort(key=lambda r: (r["created_at"] or ""), reverse=True)
        return result

    def list_checkouts(self, actor_name, scope="mine"):
        actor = self._actor(actor_name)
        sql = ("SELECT c.*, d.doc_code, d.title,"
               " u.display_name AS display_name, u.department AS user_department"
               " FROM checkouts c JOIN documents d ON d.id = c.document_id"
               " LEFT JOIN users u ON u.username = c.username")
        args = []
        if scope == "mine":
            sql += " WHERE c.username = ?"
            args = [actor["username"]]
        elif scope == "active":
            self._need(actor, "DOC_CONTROL", "ADMIN")
            sql += " WHERE c.status = 'ACTIVE'"
        elif scope == "all":
            self._need(actor, "DOC_CONTROL", "ADMIN")
        else:
            raise ApiError(400, "invalid_input", "scope harus mine, active, atau all.")
        sql += " ORDER BY c.id DESC"
        rows = self.db.conn().execute(sql, args).fetchall()
        return [self._checkout_payload(row) for row in rows]

    def list_tokens(self, actor_name, scope="unused"):
        actor = self._actor(actor_name)
        scope = (scope or "unused").lower()
        if scope in ("mine",):
            where = " WHERE r.requester = ?"
            args = [actor["username"]]
        else:
            self._need(actor, "DOC_CONTROL", "ADMIN")
            if scope in ("unused", "approved", "pending", "pending_redeem", "active"):
                where = " WHERE r.status = 'APPROVED' AND t.used_at IS NULL AND t.revoked_at IS NULL"
                args = []
            elif scope in ("used", "redeemed"):
                where = " WHERE t.used_at IS NOT NULL"
                args = []
            elif scope in ("expired",):
                where = (" WHERE r.status = 'APPROVED' AND t.used_at IS NULL"
                         " AND t.expires_at < ?")
                args = [clock.iso(self.now())]
            elif scope in ("revoked",):
                where = " WHERE t.revoked_at IS NOT NULL"
                args = []
            elif scope in ("all", "semua"):
                where = ""
                args = []
            else:
                where = " WHERE r.status = 'APPROVED' AND t.used_at IS NULL AND t.revoked_at IS NULL"
                args = []
        sql = ("SELECT t.id AS token_id, r.id AS request_id, r.document_id, d.doc_code, d.title,"
               " r.requester, u.display_name AS requester_name,"
               " u.department AS requester_department,"
               " r.reason, r.duration_hours, r.status AS request_status,"
               " t.expires_at AS token_expires_at, t.uses AS token_uses, t.max_uses AS token_max_uses,"
               " t.used_at AS token_used_at, t.revoked_at AS token_revoked_at, t.created_at AS token_created_at,"
               " r.created_at AS request_created_at"
               " FROM tokens t JOIN requests r ON r.id = t.request_id"
               " JOIN documents d ON d.id = r.document_id"
               " LEFT JOIN users u ON u.username = r.requester" + where +
               " ORDER BY t.id DESC")
        rows = self.db.conn().execute(sql, args).fetchall()
        result = []
        for row in rows:
            used = bool(row["token_used_at"])
            result.append({
                "id": row["token_id"],
                "token_id": row["token_id"],
                "request_id": row["request_id"],
                "document_id": row["document_id"],
                "doc_code": row["doc_code"],
                "title": row["title"],
                "requester": row["requester"],
                "requester_name": row["requester_name"] or row["requester"],
                "requester_department": row["requester_department"] or "",
                "reason": row["reason"],
                "duration_hours": row["duration_hours"],
                "status": row["request_status"],
                "request_status": row["request_status"],
                "token_expires_at": row["token_expires_at"],
                "expires_at": row["token_expires_at"],
                "token_used_at": row["token_used_at"],
                "used_at": row["token_used_at"],
                "token_revoked_at": row["token_revoked_at"],
                "revoked_at": row["token_revoked_at"],
                "token_uses": row["token_uses"],
                "uses": row["token_uses"],
                "max_uses": row["token_max_uses"],
                "used": used,
                "unused": (not used and not row["token_revoked_at"]),
                # Token mentah tidak bisa dilihat lagi setelah disetujui.
                "token": None,
                "created_at": row["token_created_at"],
                "request_created_at": row["request_created_at"],
            })
        return result

    def list_audit(self, actor_name, entity_id=None, limit=50):
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        limit = max(1, min(int(limit), 500))
        sql = "SELECT * FROM audit_logs"
        args = []
        if entity_id is not None:
            sql += " WHERE entity_id = ?"
            args = [str(entity_id)]
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        rows = self.db.conn().execute(sql, args).fetchall()
        return [{
            "id": row["id"],
            "actor": row["actor"],
            "action": row["action"],
            "entity": row["entity"],
            "entity_id": row["entity_id"],
            "meta": json.loads(row["meta"]),
            "created_at": row["created_at"],
        } for row in rows]

    # -------------------------------------------------------------- requests
    def create_request(self, actor_name, doc_code, reason, duration_hours):
        actor = self._actor(actor_name)
        reason = (reason or "").strip()
        if not reason:
            raise ApiError(400, "invalid_input", "Alasan permintaan wajib diisi.")
        if len(reason) > MAX_REASON_LEN:
            raise ApiError(400, "invalid_input",
                           f"Alasan maksimal {MAX_REASON_LEN} karakter.")
        try:
            duration = float(duration_hours)
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_input", "duration_hours harus angka.")
        if not 0 < duration <= MAX_DURATION_HOURS:
            raise ApiError(400, "invalid_input",
                           f"duration_hours harus antara 0 dan {MAX_DURATION_HOURS:g}.")

        now_iso = clock.iso(self.now())
        with self.db.write() as conn:
            doc = self._document(conn, doc_code=doc_code)
            self._need_department(actor, doc)
            if self._is_abolished(doc):
                raise ApiError(409, "invalid_state",
                               "Dokumen ini sudah diabolish dan tidak bisa "
                               "diajukan untuk diedit. Dokumen Control bisa "
                               "me-restore dari arsip bila dibutuhkan.")
            # Token lama yang sudah kedaluwarsa sebelum di-redeem tidak boleh
            # membuat permintaan menggantung; tutup dulu supaya bisa diajukan
            # ulang.
            self._expire_stale_tokens(conn, doc["id"], actor["username"])
            duplicate = conn.execute(
                "SELECT id FROM requests WHERE document_id = ? AND requester = ?"
                " AND status IN ('PENDING', 'APPROVED')",
                (doc["id"], actor["username"])).fetchone()
            if duplicate:
                raise ApiError(409, "duplicate_request",
                               f"Anda sudah punya permintaan aktif (#{duplicate['id']}).")
            cursor = conn.execute(
                "INSERT INTO requests (document_id, requester, reason, duration_hours,"
                " status, created_at) VALUES (?, ?, ?, ?, 'PENDING', ?)",
                (doc["id"], actor["username"], reason, duration, now_iso))
            request_id = cursor.lastrowid
            self._audit(conn, actor["username"], "request.created", "request", request_id,
                        {"doc_code": doc["doc_code"], "duration_hours": duration})
            self._notify_inapp(
                conn, self._doc_control_usernames(conn),
                f"Pengajuan edit baru #{request_id}",
                f"{_person_label(actor['display_name'], actor['department'])} "
                f"mengajukan edit {doc['doc_code']} — {doc['title']}.",
                "doc-control#permintaan")
            row = self._request(conn, request_id)
        payload = self._request_payload(row)
        self._notify_new_request(row)
        return payload

    # ----- ABOLISH DOKUMEN (SOFT DELETE) --------------------------------
    # Alurnya sama dengan permintaan edit: pegawai mengajukan dengan alasan,
    # Dokumen Control menyetujui/menolak. Bedanya persetujuan abolish langsung
    # memindahkan file ke arsip internal (tanpa token/checkout) dan dokumen
    # bisa di-restore kapan saja. Lihat create_abolish_request di bawah.

    @staticmethod
    def _abolish_payload(row):
        return {
            "id": row["id"],
            "document_id": row["document_id"],
            "requester": row["requester"],
            "reason": row["reason"],
            "status": row["status"],
            "reviewer_note": row["reviewer_note"] or "",
            "reviewed_by": row["reviewed_by"] or "",
            "reviewed_at": row["reviewed_at"] or "",
            "restored_by": row["restored_by"] or "",
            "restored_at": row["restored_at"] or "",
            "original_path": row["original_path"] or "",
            "created_at": row["created_at"],
        }

    def _abolish_request_row(self, conn, request_id):
        row = conn.execute(
            "SELECT a.*, d.doc_code, d.title, d.department, d.nas_path,"
            " u.display_name AS requester_name, u.department AS requester_department"
            " FROM abolish_requests a JOIN documents d ON d.id = a.document_id"
            " LEFT JOIN users u ON u.username = a.requester WHERE a.id = ?",
            (request_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Permintaan abolish tidak ditemukan.")
        return row

    def _abolish_payload_full(self, row):
        payload = self._abolish_payload(row)
        payload.update({
            "doc_code": row["doc_code"],
            "title": row["title"],
            "department": row["department"],
            "nas_path": row["nas_path"],
            "requester_name": row["requester_name"] or row["requester"],
            "requester_department": row["requester_department"] or "",
        })
        return payload

    def create_abolish_request(self, actor_name, doc_code, reason):
        """Pegawai mengajukan abolish (soft delete) untuk dokumen departemennya.

        Alasan wajib. Satu permintaan aktif per dokumen+pengaju; dokumen yang
        sedang di-checkout atau sudah diabolish ditolak.
        """
        actor = self._actor(actor_name)
        reason = (reason or "").strip()
        if not reason:
            raise ApiError(400, "invalid_input",
                           "Alasan pengajuan abolish wajib diisi.")
        if len(reason) > MAX_REASON_LEN:
            raise ApiError(400, "invalid_input",
                           f"Alasan maksimal {MAX_REASON_LEN} karakter.")
        now_iso = clock.iso(self.now())
        with self.db.write() as conn:
            doc = self._document(conn, doc_code=doc_code)
            self._need_department(actor, doc)
            if self._is_abolished(doc):
                raise ApiError(409, "invalid_state",
                               "Dokumen ini sudah diabolish.")
            if doc["status"] != "AVAILABLE":
                raise ApiError(409, "document_locked",
                               "Dokumen sedang di-checkout; abolish menunggu "
                               "sesi edit selesai.")
            duplicate = conn.execute(
                "SELECT id FROM abolish_requests WHERE document_id = ?"
                " AND requester = ? AND status = 'PENDING'",
                (doc["id"], actor["username"])).fetchone()
            if duplicate:
                raise ApiError(409, "duplicate_request",
                               f"Anda sudah punya pengajuan abolish aktif"
                               f" (#{duplicate['id']}).")
            cursor = conn.execute(
                "INSERT INTO abolish_requests (document_id, requester, reason,"
                " status, original_path, created_at)"
                " VALUES (?, ?, ?, 'PENDING', ?, ?)",
                (doc["id"], actor["username"], reason, doc["nas_path"], now_iso))
            request_id = cursor.lastrowid
            self._audit(conn, actor["username"], "abolish.created", "abolish_request",
                        request_id, {"doc_code": doc["doc_code"]})
            self._notify_inapp(
                conn, self._doc_control_usernames(conn),
                f"Pengajuan abolish baru #{request_id}",
                f"{_person_label(actor['display_name'], actor['department'])} "
                f"mengajukan abolish {doc['doc_code']} — {doc['title']}.",
                "doc-control#permintaan")
            row = self._abolish_request_row(conn, request_id)
        self._notify_abolish_new(row)
        return self._abolish_payload_full(row)

    def _notify_abolish_new(self, request):
        recipients = self._email_recipients("DOC_CONTROL")
        subject = (f"[EditGateway] Pengajuan abolish baru #{request['id']} "
                   f"— {request['doc_code']}")
        body = (
            "Ada pengajuan abolish (soft delete) dokumen.\n\n"
            f"Permintaan : #{request['id']}\n"
            f"Dokumen    : {request['doc_code']} — {request['title']}\n"
            f"Pemohon    : {_person_label(request['requester_name'], request['requester_department'])}\n"
            f"Alasan     : {request['reason']}\n"
            f"Diajukan   : {request['created_at']}\n\n"
            "Dokumen tidak dihapus permanen: bila disetujui file dipindah ke "
            "arsip dan bisa di-restore. Buka halaman Dokumen Control untuk "
            "menyetujui atau menolak.\n")
        self._notify(recipients, subject, body)

    def approve_abolish(self, actor_name, request_id, note=None):
        """Setujui abolish: pindahkan file ke arsip, tandai dokumen abolished.

        File tidak dihapus. Path arsip disimpan di documents.abolished_path
        dan path asal di abolish_requests.original_path untuk restore.
        """
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        now_iso = clock.iso(self.now())
        with self.db.write() as conn:
            request = self._abolish_request_row(conn, request_id)
            if request["status"] != "PENDING":
                raise ApiError(409, "invalid_state",
                               f"Permintaan berstatus {request['status']}, bukan PENDING.")
            doc = self._document(conn, doc_id=request["document_id"])
            if self._is_abolished(doc):
                raise ApiError(409, "invalid_state",
                               "Dokumen ini sudah diabolish.")
            if doc["status"] != "AVAILABLE":
                raise ApiError(409, "document_locked",
                               "Dokumen sedang di-checkout; abolish ditunda "
                               "sampai sesi edit selesai.")
            try:
                abolished_path = self.storage.abolish_file(doc["nas_path"])
            except StorageError as exc:
                raise ApiError(409, "storage_error", str(exc))
            conn.execute(
                "UPDATE documents SET abolished_at = ?, abolished_path = ?"
                " WHERE id = ?", (now_iso, abolished_path, doc["id"]))
            conn.execute(
                "UPDATE abolish_requests SET status = 'APPROVED', reviewed_by = ?,"
                " reviewed_at = ?, reviewer_note = ? WHERE id = ?",
                (actor["username"], now_iso, (note or "").strip() or None, request_id))
            self._audit(conn, actor["username"], "abolish.approved", "abolish_request",
                        request_id, {"doc_code": doc["doc_code"],
                                     "nas_path": doc["nas_path"],
                                     "abolished_path": abolished_path})
            self._notify_inapp(
                conn, [request["requester"]],
                f"Abolish disetujui — {doc['doc_code']}",
                f"Dokumen {doc['doc_code']} — {doc['title']} telah diabolish "
                "(soft delete). File disimpan di arsip dan dapat di-restore "
                "oleh Dokumen Control bila dibutuhkan kembali.",
                "user#dokumen")
            row = self._abolish_request_row(conn, request_id)
        payload = self._abolish_payload_full(row)
        payload["abolished_path"] = abolished_path
        self._notify_abolish_approved(row)
        return payload

    def _notify_abolish_approved(self, request):
        email = self._email_for(request["requester"])
        if not email:
            return
        subject = f"[EditGateway] Abolish disetujui — {request['doc_code']}"
        body = (
            f"Halo {request['requester_name']} "
            f"({request['requester_department'] or '-'}),\n\n"
            f"Pengajuan abolish Anda untuk {request['doc_code']} — "
            f"{request['title']} telah disetujui. Dokumen tidak lagi tampil "
            "di daftar, tetapi file-nya disimpan di arsip (soft delete) dan "
            "bisa di-restore oleh Dokumen Control bila dibutuhkan kembali.\n")
        self._notify([email], subject, body)

    def reject_abolish(self, actor_name, request_id, note=None):
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        note = (note or "").strip()
        if not note:
            raise ApiError(400, "invalid_input", "Alasan penolakan wajib diisi.")
        now_iso = clock.iso(self.now())
        with self.db.write() as conn:
            request = self._abolish_request_row(conn, request_id)
            if request["status"] != "PENDING":
                raise ApiError(409, "invalid_state",
                               f"Permintaan berstatus {request['status']}, bukan PENDING.")
            conn.execute(
                "UPDATE abolish_requests SET status = 'REJECTED', reviewed_by = ?,"
                " reviewed_at = ?, reviewer_note = ? WHERE id = ?",
                (actor["username"], now_iso, note, request_id))
            self._audit(conn, actor["username"], "abolish.rejected", "abolish_request",
                        request_id, {"note": note})
            self._notify_inapp(
                conn, [request["requester"]],
                f"Abolish ditolak — {request['doc_code']}",
                f"Pengajuan abolish {request['doc_code']} — {request['title']} "
                f"ditolak. Alasan: {note}",
                "user#dokumen")
            row = self._abolish_request_row(conn, request_id)
        return self._abolish_payload_full(row)

    def restore_document(self, actor_name, doc_code):
        """Kembalikan dokumen yang diabolish ke DOC-CONTROL (kebalikan approve).

        Dipanggil dari daftar arsip Dokumen Control. File diarsipkan dipindah
        kembali ke nas_path asal; kolom abolished_at/path dikosongkan.
        """
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        now_iso = clock.iso(self.now())
        with self.db.write() as conn:
            doc = self._document(conn, doc_code=doc_code)
            if not self._is_abolished(doc):
                raise ApiError(409, "invalid_state",
                               "Dokumen ini tidak sedang diabolish.")
            abolished_path = doc["abolished_path"] or ""
            if not abolished_path:
                raise ApiError(409, "storage_error",
                               "Path arsip abolished dokumen ini tidak tercatat; "
                               "restore tidak bisa dilakukan otomatis.")
            try:
                self.storage.restore_file(abolished_path, doc["nas_path"])
            except StorageError as exc:
                raise ApiError(409, "storage_error", str(exc))
            conn.execute(
                "UPDATE documents SET abolished_at = NULL, abolished_path = '',"
                " status = 'AVAILABLE', updated_at = ? WHERE id = ?",
                (now_iso, doc["id"]))
            conn.execute(
                "UPDATE abolish_requests SET restored_by = ?, restored_at = ?"
                " WHERE document_id = ? AND status = 'APPROVED' AND restored_at IS NULL",
                (actor["username"], now_iso, doc["id"]))
            self._audit(conn, actor["username"], "document.restored", "document",
                        doc["id"], {"doc_code": doc["doc_code"],
                                    "nas_path": doc["nas_path"],
                                    "from": abolished_path})
            requester = conn.execute(
                "SELECT requester FROM abolish_requests"
                " WHERE document_id = ? AND status = 'APPROVED'"
                " ORDER BY id DESC LIMIT 1", (doc["id"],)).fetchone()
            if requester is not None:
                self._notify_inapp(
                    conn, [requester["requester"]],
                    f"Dokumen di-restore — {doc['doc_code']}",
                    f"Dokumen {doc['doc_code']} — {doc['title']} yang "
                    "sempat diabolish telah dikembalikan oleh Dokumen "
                    "Control dan tersedia lagi di DOC-CONTROL.",
                    "user#dokumen")
            row = self._document(conn, doc_id=doc["id"])
        return self._document_payload(row)

    def list_abolished_documents(self, actor_name):
        """Daftar dokumen yang diabolish (soft delete), untuk halaman arsip DC."""
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        rows = self.db.conn().execute(
            "SELECT * FROM documents" 
            " WHERE abolished_at IS NOT NULL AND abolished_at <> '' ORDER BY abolished_at DESC")
        result = []
        for row in rows:
            item = self._document_payload(row)
            item["nas_path"] = row["nas_path"]
            latest = self.db.conn().execute(
                "SELECT requester, reason FROM abolish_requests"
                " WHERE document_id = ? ORDER BY id DESC LIMIT 1",
                (row["id"],)).fetchone()
            if latest is not None:
                item["abolish_requester"] = latest["requester"]
                item["abolish_reason"] = latest["reason"]
            result.append(item)
        return result

    def list_abolish_requests(self, actor_name, scope="pending"):
        actor = self._actor(actor_name)
        if scope == "mine":
            rows = self.db.conn().execute(
                "SELECT a.*, d.doc_code, d.title, d.nas_path, d.department,"
                " u.display_name AS requester_name, u.department AS requester_department"
                " FROM abolish_requests a JOIN documents d ON d.id = a.document_id"
                " LEFT JOIN users u ON u.username = a.requester"
                " WHERE a.requester = ? ORDER BY a.id DESC",
                (actor["username"],)).fetchall()
        else:
            self._need(actor, "DOC_CONTROL", "ADMIN")
            sql = ("SELECT a.*, d.doc_code, d.title, d.nas_path, d.department,"
                   " u.display_name AS requester_name, u.department AS requester_department"
                   " FROM abolish_requests a JOIN documents d ON d.id = a.document_id"
                   " LEFT JOIN users u ON u.username = a.requester")
            if scope == "pending":
                sql += " WHERE a.status = 'PENDING'"
            elif scope != "all":
                raise ApiError(400, "invalid_input",
                               "scope harus mine, pending, atau all.")
            rows = self.db.conn().execute(sql + " ORDER BY a.id DESC").fetchall()
        return [self._abolish_payload_full(row) for row in rows]

    def approve_request(self, actor_name, request_id, token_ttl_hours=None,
                        note=None):
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        # Durasi tidak lagi dipilih Dokumen Control: token berlaku sampai
        # di-redeem, lalu masa sesi dihitung dari durasi yang diajukan pegawai.
        # Parameter token_ttl_hours dipertahankan hanya untuk kompatibilitas API.
        now = self.now()
        plain = new_token_plain()
        expires_at = ""  # belum ada batas sebelum redeem
        with self.db.write() as conn:
            request = self._request(conn, request_id)
            if request["status"] != "PENDING":
                raise ApiError(409, "invalid_state",
                               f"Permintaan berstatus {request['status']}, bukan PENDING.")
            conn.execute(
                "UPDATE requests SET status = 'APPROVED', reviewed_by = ?,"
                " reviewed_at = ?, reviewer_note = ? WHERE id = ?",
                (actor["username"], clock.iso(now), (note or "").strip() or None,
                 request_id))
            # Token mentah hanya dikembalikan sekali di respons approve; yang
            # disimpan cuma hash-nya (token_plain dibiarkan NULL).
            conn.execute(
                "INSERT INTO tokens (request_id, token_hash, token_plain, expires_at, max_uses,"
                " created_at) VALUES (?, ?, NULL, ?, 1, ?)",
                (request_id, hash_token(plain), expires_at, clock.iso(now)))
            # Token mentah TIDAK pernah masuk audit log.
            self._audit(conn, actor["username"], "request.approved", "request", request_id,
                        {"token_expires_at": expires_at})
            self._notify_inapp(
                conn, [request["requester"]],
                f"Permintaan edit disetujui — {request['doc_code']}",
                f"Permintaan Anda untuk {request['doc_code']} — {request['title']} "
                f"telah disetujui. Token: {plain} ({request['duration_hours']:g} jam, "
                "dihitung sejak token di-redeem).",
                "user#sesi")
            row = self._request(conn, request_id)
        payload = self._request_payload(row)
        payload["token"] = plain
        payload["token_expires_at"] = expires_at
        self._notify_approved(row, plain)
        return payload

    def reject_request(self, actor_name, request_id, note=None):
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        note = (note or "").strip()
        if not note:
            raise ApiError(400, "invalid_input", "Alasan penolakan wajib diisi.")
        with self.db.write() as conn:
            request = self._request(conn, request_id)
            if request["status"] != "PENDING":
                raise ApiError(409, "invalid_state",
                               f"Permintaan berstatus {request['status']}, bukan PENDING.")
            conn.execute(
                "UPDATE requests SET status = 'REJECTED', reviewed_by = ?,"
                " reviewed_at = ?, reviewer_note = ? WHERE id = ?",
                (actor["username"], clock.iso(self.now()), note, request_id))
            self._audit(conn, actor["username"], "request.rejected", "request",
                        request_id, {"note": note})
            row = self._request(conn, request_id)
        return self._request_payload(row)

    # ----------------------------------------------------------------- token
    def redeem(self, actor_name, token_plain):
        """Tukar token jadi satu sesi checkout. Token langsung hangus."""
        actor = self._actor(actor_name)
        plain = (token_plain or "").strip().upper()
        if not plain:
            raise ApiError(400, "invalid_input", "Token wajib diisi.")
        token_hash = hash_token(plain)
        now = self.now()
        now_iso = clock.iso(now)
        work_path = None

        with self.db.write() as conn:
            token = conn.execute("SELECT * FROM tokens WHERE token_hash = ?",
                                 (token_hash,)).fetchone()
            if token is None:
                raise ApiError(404, "token_not_found", "Token tidak valid.")
            if token["revoked_at"]:
                raise ApiError(410, "token_revoked", "Token sudah dicabut.")
            if token["uses"] >= token["max_uses"] or token["used_at"]:
                raise ApiError(410, "token_used", "Token sudah pernah dipakai.")
            # Masa berlaku dihitung sejak redeem, bukan sejak persetujuan.
            # Token lama yang sempat kedaluwarsa sebelum di-redeem tetap bisa
            # dipakai selama belum pernah dipakai/dicabut.
            request = self._request(conn, token["request_id"])
            if request["requester"] != actor["username"]:
                raise ApiError(403, "forbidden", "Token ini bukan untuk Anda.")
            if request["status"] != "APPROVED":
                raise ApiError(409, "invalid_state",
                               f"Permintaan berstatus {request['status']}.")
            if request["doc_status"] != "AVAILABLE":
                raise ApiError(409, "document_locked",
                               "Dokumen sedang di-checkout oleh user lain.")

            doc = self._document(conn, doc_id=request["document_id"])
            self._need_department(actor, doc)
            if self._is_abolished(doc):
                raise ApiError(409, "invalid_state",
                               "Dokumen ini sudah diabolish; token tidak "
                               "bisa di-redeem.")
            session_expires = clock.iso(
                clock.plus_hours(now, request["duration_hours"]))
            ticket = "TK-" + secrets.token_hex(4).upper()
            try:
                work_path, base_hash = self.storage.copy_out(
                    doc["nas_path"], actor["username"], ticket)
                if base_hash != doc["current_hash"]:
                    raise ApiError(409, "document_changed",
                                   "Isi dokumen berubah saat checkout. Coba lagi.")
                cursor = conn.execute(
                    "INSERT INTO checkouts (request_id, document_id, username,"
                    " work_path, base_hash, checked_out_at, expires_at, status)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE')",
                    (request["id"], doc["id"], actor["username"], work_path,
                     base_hash, now_iso, session_expires))
            except sqlite3.IntegrityError:
                if work_path:
                    self.storage.drop_workdir(work_path)
                raise ApiError(409, "document_locked",
                               "Dokumen baru saja di-checkout user lain.")
            except BaseException:
                if work_path:
                    self.storage.drop_workdir(work_path)
                raise

            checkout_id = cursor.lastrowid
            conn.execute("UPDATE documents SET status = 'CHECKED_OUT' WHERE id = ?",
                         (doc["id"],))
            # Setelah redeem, batas token = batas sesi edit (mulai dari sini).
            conn.execute(
                "UPDATE tokens SET uses = uses + 1, used_at = ?, expires_at = ?"
                " WHERE id = ?", (now_iso, session_expires, token["id"]))
            conn.execute("UPDATE requests SET status = 'REDEEMED' WHERE id = ?",
                         (request["id"],))
            self._audit(conn, actor["username"], "checkout.redeemed", "checkout",
                        checkout_id, {"doc_code": doc["doc_code"],
                                      "work_path": work_path})
            row = self._checkout(conn, checkout_id)

        payload = self._checkout_payload(row)
        payload["message"] = "Edit file di work_path, lalu submit lewat API."
        return payload

    # -------------------------------------------------------------- checkout
    def submit(self, actor_name, checkout_id, note=None):
        """Tulis balik hasil edit. Menolak kalau dokumen berubah di sisi NAS."""
        actor = self._actor(actor_name)
        now = self.now()
        now_iso = clock.iso(now)
        conflict = None
        expired = None

        with self.db.write() as conn:
            checkout = self._checkout(conn, checkout_id)
            if checkout["username"] != actor["username"]:
                raise ApiError(403, "forbidden", "Checkout ini bukan milik Anda.")
            # Sesi lama tetap diperiksa: kalau departemen user sudah berubah,
            # hasil edit tidak boleh ditulis balik ke dokumen departemen lain.
            self._need_department(actor, checkout)
            if checkout["status"] != "ACTIVE":
                raise ApiError(409, "invalid_state",
                               f"Checkout berstatus {checkout['status']}.")
            if checkout["expires_at"] < now_iso:
                self._close(conn, checkout, "EXPIRED", "EXPIRED", now_iso, "system")
                expired = True
            else:
                try:
                    work_hash = self.storage.work_hash(checkout["work_path"])
                    source_hash = self.storage.source_hash(checkout["nas_path"])
                except StorageError as exc:
                    raise ApiError(409, "storage_error", str(exc))

                if source_hash != checkout["base_hash"]:
                    conflict_path = self.storage.archive_conflict(
                        checkout["work_path"], checkout["id"])
                    self.storage.drop_workdir(checkout["work_path"])
                    self._close(conn, checkout, "CONFLICT", "CONFLICT", now_iso,
                                actor["username"],
                                extra={"conflict_copy": conflict_path,
                                       "expected_hash": checkout["base_hash"],
                                       "actual_hash": source_hash})
                    conflict = {"conflict_copy": conflict_path,
                                "actual_hash": source_hash}
                else:
                    snapshot = self.storage.snapshot(
                        checkout["nas_path"], checkout["document_id"],
                        checkout["base_hash"], now_iso)
                    new_hash = self.storage.write_back(
                        checkout["work_path"], checkout["nas_path"])
                    self.storage.drop_workdir(checkout["work_path"])
                    conn.execute(
                        "UPDATE documents SET current_hash = ?, status = 'AVAILABLE',"
                        " updated_at = ? WHERE id = ?",
                        (new_hash, now_iso, checkout["document_id"]))
                    conn.execute(
                        "UPDATE checkouts SET status = 'SUBMITTED', closed_at = ?"
                        " WHERE id = ?", (now_iso, checkout_id))
                    conn.execute(
                        "UPDATE requests SET status = 'CHECKED_IN' WHERE id = ?",
                        (checkout["request_id"],))
                    self._audit(conn, actor["username"], "checkout.submitted",
                                "checkout", checkout_id,
                                {"doc_code": checkout["doc_code"],
                                 "work_hash": work_hash, "new_hash": new_hash,
                                 "snapshot": snapshot,
                                 "note": (note or "").strip() or None})
                    row = self._checkout(conn, checkout_id)

        if expired:
            raise ApiError(410, "checkout_expired",
                           "Sesi edit kedaluwarsa; hasil edit diarsipkan dan tidak"
                           " ditulis ke dokumen. Ajukan permintaan baru.")
        if conflict:
            raise ApiError(409, "conflict",
                           "Dokumen sudah diubah di DOC-CONTROL selama sesi edit."
                           " Submit dibatalkan; file Anda disimpan sebagai conflict"
                           " copy untuk diperiksa.",
                           {"conflict_copy": conflict["conflict_copy"]})
        payload = self._checkout_payload(row)
        payload["message"] = "Submit berhasil. Token sesi ini sudah tidak berlaku."
        return payload

    

    def cancel(self, actor_name, checkout_id):
        actor = self._actor(actor_name)
        now_iso = clock.iso(self.now())
        with self.db.write() as conn:
            checkout = self._checkout(conn, checkout_id)
            if checkout["username"] != actor["username"]:
                raise ApiError(403, "forbidden", "Checkout ini bukan milik Anda.")
            if checkout["status"] != "ACTIVE":
                raise ApiError(409, "invalid_state",
                               f"Checkout berstatus {checkout['status']}.")
            self._close(conn, checkout, "CANCELLED", "CANCELLED", now_iso,
                        actor["username"])
            row = self._checkout(conn, checkout_id)
        return self._checkout_payload(row)

    def revoke(self, actor_name, checkout_id, note=None):
        actor = self._actor(actor_name)
        self._need(actor, "DOC_CONTROL", "ADMIN")
        now_iso = clock.iso(self.now())
        with self.db.write() as conn:
            checkout = self._checkout(conn, checkout_id)
            if checkout["status"] != "ACTIVE":
                raise ApiError(409, "invalid_state",
                               f"Checkout berstatus {checkout['status']}.")
            self._close(conn, checkout, "REVOKED", "CANCELLED", now_iso,
                        actor["username"], extra={"revoked": True})
            row = self._checkout(conn, checkout_id)
        return self._checkout_payload(row)

    def _close(self, conn, checkout, status, request_status, now_iso, actor,
               extra=None):
        archived = self.storage.archive_workdir(checkout["work_path"],
                                                status.lower())
        conn.execute("UPDATE checkouts SET status = ?, closed_at = ? WHERE id = ?",
                     (status, now_iso, checkout["id"]))
        conn.execute("UPDATE documents SET status = 'AVAILABLE' WHERE id = ?",
                     (checkout["document_id"],))
        conn.execute("UPDATE requests SET status = ? WHERE id = ?",
                     (request_status, checkout["request_id"]))
        meta = {"doc_code": checkout["doc_code"], "archived_to": archived}
        meta.update(extra or {})
        self._audit(conn, actor, f"checkout.{status.lower()}", "checkout",
                    checkout["id"], meta)

    # ----------------------------------------------------------- maintenance
    def expire_due(self, now=None):
        """Dipanggil worker: tutup checkout yang lewat masa berlaku."""
        now = now or self.now()
        now_iso = clock.iso(now)
        expired = []
        with self.db.write() as conn:
            rows = conn.execute(
                "SELECT c.*, d.doc_code, d.title, d.nas_path, d.status AS doc_status,"
                " d.current_hash AS doc_hash FROM checkouts c"
                " JOIN documents d ON d.id = c.document_id"
                " WHERE c.status = 'ACTIVE' AND c.expires_at < ?",
                (now_iso,)).fetchall()
            for checkout in rows:
                self._close(conn, checkout, "EXPIRED", "EXPIRED", now_iso, "system")
                expired.append({"checkout_id": checkout["id"],
                                "doc_code": checkout["doc_code"],
                                "username": checkout["username"]})
            # Data lama: token yang kedaluwarsa sebelum pernah di-redeem dulu
            # membuat permintaan menggantung. Tutup supaya dokumen bisa
            # diajukan kembali.
            stale = conn.execute(
                "SELECT t.request_id, d.doc_code FROM tokens t"
                " JOIN requests r ON r.id = t.request_id"
                " JOIN documents d ON d.id = r.document_id"
                " WHERE r.status = 'APPROVED' AND t.used_at IS NULL"
                " AND t.revoked_at IS NULL AND t.expires_at <> ''"
                " AND t.expires_at < ?", (now_iso,)).fetchall()
            for row in stale:
                conn.execute(
                    "UPDATE requests SET status = 'EXPIRED' WHERE id = ?",
                    (row["request_id"],))
                self._audit(conn, "system", "request.expired", "request",
                            row["request_id"],
                            {"doc_code": row["doc_code"],
                             "reason": "token tidak di-redeem"})
        return expired
