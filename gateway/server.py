"""HTTP API (stdlib, tanpa dependency).

Autentikasi di POC ini memakai header `X-Actor`. Di produksi, ganti dengan
sesi DSM/LDAP: user tetap dari `users.username`, hanya sumber identitasnya
yang berubah.
"""
import base64
import io
import json
import mimetypes
import re
import sys
import threading
import traceback
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from . import seed as setup_seed
from .errors import ApiError

ROUTES = []
STATIC_DIR = Path(__file__).with_name("static")
CLIENT_DIR = Path(__file__).resolve().parents[1] / "client"

# Batas body HTTP: unggahan 20 MB menjadi ~27 MB setelah base64 + JSON.
MAX_BODY_BYTES = 32 * 1024 * 1024

# Header keamanan untuk semua respons. Halaman memakai script inline kecil
# (bootstrap/base href), jadi 'unsafe-inline' khusus script/style tetap perlu.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "frame-src 'self' blob:; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; "
    "frame-ancestors 'self'"
)

# Tiga tampilan terpisah per peran + halaman pemilih peran di "/".
PAGES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/login": "login.html",
    "/login/": "login.html",
    "/setup": "setup.html",
    "/setup/": "setup.html",
    "/user": "user.html",
    "/user/": "user.html",
    "/doc-control": "doc-control.html",
    "/doc-control/": "doc-control.html",
    "/administrator": "administrator.html",
    "/administrator/": "administrator.html",
}

# Tipe yang aman ditampilkan inline di browser. SVG/HTML sengaja tidak masuk
# daftar: keduanya bisa menjalankan script kalau dibuka sebagai dokumen.
PREVIEW_TYPES = {
    "application/pdf",
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp",
    "text/plain", "text/csv",
}

# File Office dikirim apa adanya (inline) lalu dirender di browser oleh
# mammoth.js (DOCX) dan SheetJS (XLSX/XLS). Isinya tidak dieksekusi browser.
OFFICE_PREVIEW_TYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel",
}

# Tipe ditentukan dari ekstensi lebih dulu, baru dari mimetypes. Di sebagian
# sistem (dan NAS tertentu) database mimetypes tidak mengenal DOCX/XLSX,
# sehingga tanpa pemetaan ini file valid ditolak sebagai format tak didukung.
PREVIEW_EXTENSION_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
}


def content_disposition(disposition, filename):
    """Header filename yang aman untuk nama file non-ASCII.

    ``http.server`` mengirim header sebagai Latin-1, jadi nama seperti
    "Rekap — Q1.xlsx" dulu membuat respons gagal total. Fallback ASCII dipakai
    untuk klien lama, sedangkan nama aslinya dikirim lewat ``filename*``
    (RFC 5987) yang sudah dipahami parser di UI.
    """
    name = re.sub(r'[\r\n"\\]', "_", filename or "file") or "file"
    try:
        name.encode("ascii")
        return f'{disposition}; filename="{name}"'
    except UnicodeEncodeError:
        fallback = name.encode("ascii", "replace").decode("ascii").replace("?", "_")
        return (f'{disposition}; filename="{fallback}"; '
                f"filename*=UTF-8''{quote(name, safe='')}")

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


class DownloadResponse:
    """Hasil handler yang dikirim sebagai file biner."""

    def __init__(self, filename, data, content_type="application/octet-stream",
                 disposition="attachment"):
        self.filename = filename
        self.data = bytes(data)
        self.content_type = content_type
        self.disposition = disposition


INSTALL_GUIDE = r"""Gateway Edit Dokumen - helper buka file (editgw://)

CARA TERCEPAT (satu file):

  Unduh "Pasang-EditGateway.cmd" dari halaman /administrator, lalu dobel klik.
  Path WORK-AREA sudah ada di dalam file itu, jadi tidak ada yang perlu
  diketik. Helper terpasang untuk user Windows yang sedang login (tanpa admin).

  Kalau Windows menampilkan peringatan "Windows protected your PC", klik
  "More info" lalu "Run anyway". Bisa juga: klik kanan file > Properties >
  centang "Unblock" > OK, baru dobel klik.

CARA MANUAL (zip):

Isi zip:
  install-editgw.ps1  pasang protocol handler editgw:// untuk user Windows
  open-editgw.ps1     script yang dipanggil tombol "Buka file"

CARA PASANG (sekali per PC, tanpa admin):

1. Ekstrak zip ini, misalnya ke C:\Temp\editgw
   (kedua file harus satu folder).

2. Buka PowerShell, lalu jalankan:

   cd C:\Temp\editgw
   Unblock-File .\*.ps1
   powershell -ExecutionPolicy Bypass -File .\install-editgw.ps1 -WorkArea '\\NAS\WORK-AREA'

   Ganti WorkArea dengan share WORK-AREA Anda. Nilainya harus sama dengan
   --smb-base di server gateway.

3. Buka halaman pegawai, klik "Buka file". Browser mungkin minta konfirmasi
   sekali (Open EditGateway).

Jika share/IP berubah, jalankan installer lagi dengan WorkArea baru.

KALAU TOMBOL "BUKA FILE" TIDAK BEREAKSI:

1. Buka halaman pegawai di tab sendiri, bukan di dalam iframe/panel.
   Browser menolak link editgw:// dari dalam iframe.
2. Klik pertama biasanya memunculkan konfirmasi "Open EditGateway?".
   Pilih Open / centang "Always allow".
3. Setiap kegagalan helper menampilkan popup Windows dan dicatat di:
   %LOCALAPPDATA%\EditGateway\open-editgw.log
4. Cek registry:  reg query "HKCU\Software\Classes\editgw\shell\open\command"
   Harus menunjuk ke %LOCALAPPDATA%\EditGateway\open-editgw.ps1.

UNINSTALL:

   Remove-Item 'HKCU:\Software\Classes\editgw' -Recurse
   Remove-Item "$env:LOCALAPPDATA\EditGateway" -Recurse
"""


def client_package():
    """Zip kedua script + petunjuk, dibuat saat diminta."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("open-editgw.ps1", "install-editgw.ps1"):
            path = CLIENT_DIR / name
            if not path.is_file():
                raise ApiError(500, "package_missing",
                               f"File helper {name} tidak ada di server.")
            archive.write(path, name)
        archive.writestr("BACA-SAYA.txt", "\ufeff" + INSTALL_GUIDE)
    return buffer.getvalue()


# Kerangka installer sekali-klik. Diisi oleh client_installer().
INSTALLER_TEMPLATE = r"""@echo off
setlocal
title Pasang EditGateway
echo.
echo  ==================================================
echo   Pasang helper "Buka file" - EditGateway (editgw)
echo   Tanpa admin. Cukup dobel klik file ini sekali.
echo  ==================================================
echo.

set "EDITGW_B64=%TEMP%\editgw-client.b64"
set "EDITGW_ZIP=%TEMP%\editgw-client.zip"
set "EDITGW_WORK=__WORK__"

if not defined EDITGW_WORK set /p "EDITGW_WORK=Path WORK-AREA (contoh \\NAS\WORK-AREA): "
echo  Work area: %EDITGW_WORK%

> "%EDITGW_B64%" (
__PAYLOAD__
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $z=$env:EDITGW_ZIP; $b=[Convert]::FromBase64String((Get-Content -LiteralPath $env:EDITGW_B64 -Raw)); [IO.File]::WriteAllBytes($z,$b); $d=Join-Path $env:TEMP 'editgw-install'; if (Test-Path -LiteralPath $d) { Remove-Item -LiteralPath $d -Recurse -Force }; Expand-Archive -LiteralPath $z -DestinationPath $d -Force; & (Join-Path $d 'install-editgw.ps1') -WorkArea $env:EDITGW_WORK"

if errorlevel 1 goto gagal

del /q "%EDITGW_B64%" "%EDITGW_ZIP%" >nul 2>&1
if exist "%TEMP%\editgw-install" rd /s /q "%TEMP%\editgw-install"

echo.
echo  Selesai! Helper editgw:// sudah terpasang untuk user %USERNAME%.
echo  Tutup jendela ini, lalu klik tombol "Buka file" di halaman pegawai.
echo.
pause
exit /b 0

:gagal
echo.
echo  GAGAL memasang helper. Baca pesan error di atas.
echo  Jika file ini diblokir: klik kanan > Properties > Unblock, lalu ulangi.
echo.
pause
exit /b 1
"""

# Nilai --smb-base ditulis ke dalam .cmd, jadi batasi karakternya.
WORK_BASE_RE = re.compile(r"^[A-Za-z0-9 ._:\\/$-]+$")


def client_installer(work_smb_base=None):
    """Satu file .cmd: dobel klik -> helper editgw:// terpasang.

    Isi zip helper ditanam sebagai base64, path WORK-AREA ikut ditanam supaya
    pegawai tidak perlu mengetik apa pun.
    """
    encoded = base64.b64encode(client_package()).decode("ascii")
    payload = "\n".join("echo " + encoded[i:i + 76]
                        for i in range(0, len(encoded), 76))
    work = (work_smb_base or "").strip()
    if work and not WORK_BASE_RE.match(work):
        work = ""  # biarkan installer menanyakan path-nya.
    text = (INSTALLER_TEMPLATE
            .replace("__WORK__", work)
            .replace("__PAYLOAD__", payload))
    return text.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii")


def route(method, pattern):
    compiled = re.compile(pattern)

    def decorator(fn):
        ROUTES.append((method, compiled, fn.__name__))
        return fn

    return decorator


class Api:
    def __init__(self, gateway, work_smb_base=None, trust_actor_header=False):
        self.gateway = gateway
        self.work_smb_base = work_smb_base
        # Hanya untuk demo/uji: percaya header X-Actor tanpa login. Di produksi
        # ini harus mati, kalau tidak siapa pun bisa mengaku sebagai ADMIN.
        self.trust_actor_header = bool(trust_actor_header)
        self._local = threading.local()  # IP klien per request (thread pool)

    @route("GET", r"^/api/health$")
    def health(self, actor, body, params):
        return {"ok": True, "antivirus": self.gateway.scanner.describe()}

    @route("GET", r"^/api/setup/status$")
    def setup_status(self, actor, body, params):
        return setup_seed.setup_status(self.gateway)

    @route("POST", r"^/api/setup$")
    def setup(self, actor, body, params):
        return setup_seed.complete_setup(
            self.gateway, body.get("username"), body.get("display_name"),
            body.get("password"), body.get("work_smb_base"),
            body.get("doc_smb_base"))

    def work_base(self):
        """Path dari UI IT menang atas --smb-base saat server dijalankan."""
        return self.gateway.setting("work_smb_base") or self.work_smb_base or None

    @route("GET", r"^/api/config$")
    def config(self, actor, body, params):
        self.gateway._actor(actor)
        settings = self.gateway.get_settings()
        return {
            "work_smb_base": settings["work_smb_base"] or self.work_smb_base or None,
            "doc_smb_base": settings["doc_smb_base"] or None,
        }

    @route("GET", r"^/api/settings$")
    def get_settings(self, actor, body, params):
        user = self.gateway._actor(actor)
        self.gateway._need(user, "ADMIN")
        return self.gateway.settings_payload()

    @route("POST", r"^/api/settings$")
    def save_settings(self, actor, body, params):
        return self.gateway.save_settings(actor, body)

    @route("POST", r"^/api/settings/email/test$")
    def test_email(self, actor, body, params):
        return self.gateway.send_test_email(actor, (body or {}).get("to"))

    @route("GET", r"^/api/settings/browse$")
    def browse_folders(self, actor, body, params):
        path = (params.get("path") or [""])[0]
        return self.gateway.browse_folders(actor, path)

    @route("GET", r"^/api/client/package$")
    def client_package(self, actor, body, params):
        self.gateway._actor(actor)  # installer memuat path share internal
        return DownloadResponse("editgw-client.zip", client_package(),
                                "application/zip")

    @route("GET", r"^/api/client/setup\.cmd$")
    def client_setup(self, actor, body, params):
        self.gateway._actor(actor)
        return DownloadResponse("Pasang-EditGateway.cmd",
                                client_installer(self.work_base()),
                                "application/octet-stream")

    @route("GET", r"^/api/users$")
    def users(self, actor, body, params):
        return {"users": self.gateway.list_users(actor)}

    @route("GET", r"^/api/users/template$")
    def user_template(self, actor, body, params):
        result = self.gateway.user_template_csv(actor)
        return DownloadResponse(result["filename"], result["data"],
                                "text/csv; charset=utf-8")

    @route("POST", r"^/api/users/import$")
    def import_users(self, actor, body, params):
        return self.gateway.import_users(
            actor, (body or {}).get("content_base64"))

    @route("POST", r"^/api/users$")
    def create_user(self, actor, body, params):
        return self.gateway.create_user(
            actor, body.get("username"), body.get("display_name"),
            body.get("email"), body.get("role", "USER"), body.get("password"),
            body.get("department"))

    @route("POST", r"^/api/login$")
    def login(self, actor, body, params):
        return self.gateway.login(
            body.get("username"), body.get("password"),
            ip=getattr(self._local, "ip", None),
            user_agent=getattr(self._local, "user_agent", None))

    @route("GET", r"^/api/sessions$")
    def sessions(self, actor, body, params):
        return {"sessions": self.gateway.list_sessions(actor)}

    @route("POST", r"^/api/users/(?P<username>[^/]+)/sessions/revoke$")
    def revoke_session(self, actor, body, params, username):
        return self.gateway.revoke_session(actor, username)

    @route("POST", r"^/api/logout$")
    def logout(self, actor, body, params):
        return self.gateway.logout((body or {}).get("token"))

    @route("POST", r"^/api/me/password$")
    def change_password(self, actor, body, params):
        return self.gateway.change_password(
            actor, body.get("current_password"), body.get("new_password"))

    @route("GET", r"^/api/me$")
    def me(self, actor, body, params):
        self.gateway._actor(actor)  # 401 bila sesi tidak valid
        # _user_payload tidak menyertakan password_hash.
        return {"user": self.gateway._user_payload(actor) or {}}

    @route("POST", r"^/api/users/(?P<username>[^/]+)/update$")
    def update_user(self, actor, body, params, username):
        return self.gateway.update_user(
            actor, username, body.get("display_name"),
            body.get("email"), body.get("role"), body.get("active"),
            body.get("password"), body.get("department"))

    @route("GET", r"^/api/db/tables$")
    def db_tables(self, actor, body, params):
        return {"tables": self.gateway.db_tables(actor)}

    @route("GET", r"^/api/db/tables/(?P<table>[^/]+)$")
    def db_table(self, actor, body, params, table):
        limit = (params.get("limit") or ["50"])[0]
        return self.gateway.db_table_rows(actor, table, limit)

    @route("POST", r"^/api/db/query$")
    def db_query(self, actor, body, params):
        return self.gateway.db_query(actor, (body or {}).get("sql"))

    @route("GET", r"^/api/db/backup$")
    def db_backup(self, actor, body, params):
        result = self.gateway.backup_database(actor)
        return DownloadResponse(result["filename"], result["data"],
                                "application/x-sqlite3")

    @route("POST", r"^/api/db/restore$")
    def db_restore(self, actor, body, params):
        return self.gateway.restore_database(
            actor, (body or {}).get("filename"),
            (body or {}).get("content_base64"))

    @route("GET", r"^/api/notifications$")
    def notifications(self, actor, body, params):
        limit = (params.get("limit") or ["30"])[0]
        offset = (params.get("offset") or ["0"])[0]
        status = (params.get("status") or [""])[0]
        q = (params.get("q") or [""])[0]
        return self.gateway.list_notifications(actor, limit, offset, status, q)

    @route("POST", r"^/api/notifications/read$")
    def notifications_read(self, actor, body, params):
        return self.gateway.mark_notifications_read(
            actor, (body or {}).get("ids"))

    @route("POST", r"^/api/users/(?P<username>[^/]+)/delete$")
    def delete_user(self, actor, body, params, username):
        return self.gateway.delete_user(actor, username)

    @route("GET", r"^/api/documents$")
    def documents(self, actor, body, params):
        query = (params.get("q") or [""])[0]
        return {"documents": self.gateway.list_documents(actor, query)}

    @route("POST", r"^/api/documents/sync$")
    def sync_documents(self, actor, body, params):
        return self.gateway.sync_documents(actor)

    @route("GET", r"^/api/requests$")
    def requests(self, actor, body, params):
        scope = (params.get("scope") or ["mine"])[0]
        return {"requests": self.gateway.list_requests(actor, scope)}

    @route("POST", r"^/api/requests$")
    def create_request(self, actor, body, params):
        return self.gateway.create_request(
            actor, body.get("doc_code"), body.get("reason"),
            body.get("duration_hours"))

    @route("POST", r"^/api/requests/(?P<request_id>\d+)/approve$")
    def approve_request(self, actor, body, params, request_id):
        return self.gateway.approve_request(
            actor, int(request_id), body.get("token_ttl_hours"),
            body.get("note"))

    @route("POST", r"^/api/requests/(?P<request_id>\d+)/reject$")
    def reject_request(self, actor, body, params, request_id):
        return self.gateway.reject_request(actor, int(request_id),
                                           body.get("note"))

    @route("POST", r"^/api/tokens/redeem$")
    def redeem(self, actor, body, params):
        return self.gateway.redeem(actor, body.get("token"))

    @route("GET", r"^/api/tokens$")
    def tokens(self, actor, body, params):
        scope = (params.get("scope") or ["unused"])[0]
        return {"tokens": self.gateway.list_tokens(actor, scope)}

    @route("GET", r"^/api/checkouts$")
    def checkouts(self, actor, body, params):
        scope = (params.get("scope") or ["mine"])[0]
        return {"checkouts": self.gateway.list_checkouts(actor, scope)}

    @route("POST", r"^/api/checkouts/(?P<checkout_id>\d+)/submit$")
    def submit(self, actor, body, params, checkout_id):
        return self.gateway.submit(actor, int(checkout_id), body.get("note"))

    @route("POST", r"^/api/checkouts/(?P<checkout_id>\d+)/cancel$")
    def cancel(self, actor, body, params, checkout_id):
        return self.gateway.cancel(actor, int(checkout_id))

    @route("POST", r"^/api/checkouts/(?P<checkout_id>\d+)/revoke$")
    def revoke(self, actor, body, params, checkout_id):
        return self.gateway.revoke(actor, int(checkout_id), body.get("note"))

    @route("POST", r"^/api/maintenance/expire$")
    def expire(self, actor, body, params):
        user = self.gateway._actor(actor)
        self.gateway._need(user, "ADMIN")
        return {"expired": self.gateway.expire_due()}

    @route("GET", r"^/api/document-types$")
    def document_types(self, actor, body, params):
        include = (params.get("include_inactive") or ["0"])[0] == "1"
        return {"document_types": self.gateway.list_document_types(actor, include)}

    @route("GET", r"^/api/document-types/template$")
    def document_type_template(self, actor, body, params):
        result = self.gateway.document_type_template_csv(actor)
        return DownloadResponse(result["filename"], result["data"],
                                "text/csv; charset=utf-8")

    @route("POST", r"^/api/document-types/import$")
    def import_document_types(self, actor, body, params):
        return self.gateway.import_document_types(
            actor, (body or {}).get("content_base64"))

    @route("POST", r"^/api/document-types$")
    def create_document_type(self, actor, body, params):
        return self.gateway.create_document_type(
            actor, body.get("code"), body.get("name"),
            body.get("description", ""))

    @route("POST", r"^/api/document-types/(?P<type_id>\d+)/update$")
    def update_document_type(self, actor, body, params, type_id):
        return self.gateway.update_document_type(
            actor, int(type_id), body.get("code"), body.get("name"),
            body.get("description"), body.get("active"))

    @route("POST", r"^/api/document-types/(?P<type_id>\d+)/delete$")
    def delete_document_type(self, actor, body, params, type_id):
        return self.gateway.delete_document_type(actor, int(type_id))

    @route("POST", r"^/api/documents/upload$")
    def upload_document(self, actor, body, params):
        return self.gateway.upload_new_document(
            actor, body.get("filename"), body.get("content_base64"),
            body.get("doc_type_id"), body.get("title"), body.get("reason", ""))

    @route("GET", r"^/api/new-documents$")
    def new_documents(self, actor, body, params):
        scope = (params.get("scope") or ["pending"])[0]
        return {"requests": self.gateway.list_new_document_requests(actor, scope)}

    @route("POST", r"^/api/new-documents/(?P<request_id>\d+)/approve$")
    def approve_new_document(self, actor, body, params, request_id):
        return self.gateway.approve_new_document(
            actor, int(request_id), body.get("department"),
            body.get("doc_code"))

    @route("POST", r"^/api/new-documents/(?P<request_id>\d+)/reject$")
    def reject_new_document(self, actor, body, params, request_id):
        return self.gateway.reject_new_document(
            actor, int(request_id), body.get("note", ""))

    # ----- ABOLISH (SOFT DELETE) ------------------------------------
    @route("POST", r"^/api/abolish-requests$")
    def create_abolish(self, actor, body, params):
        return self.gateway.create_abolish_request(
            actor, body.get("doc_code"), body.get("reason"))

    @route("GET", r"^/api/abolish-requests$")
    def abolish_requests_list(self, actor, body, params):
        scope = (params.get("scope") or ["pending"])[0]
        return {"requests": self.gateway.list_abolish_requests(actor, scope)}

    @route("POST", r"^/api/abolish-requests/(?P<request_id>\d+)/approve$")
    def approve_abolish(self, actor, body, params, request_id):
        return self.gateway.approve_abolish(
            actor, int(request_id), body.get("note"))

    @route("POST", r"^/api/abolish-requests/(?P<request_id>\d+)/reject$")
    def reject_abolish(self, actor, body, params, request_id):
        return self.gateway.reject_abolish(
            actor, int(request_id), body.get("note"))

    @route("GET", r"^/api/documents/abolished$")
    def abolished_documents(self, actor, body, params):
        return {"documents": self.gateway.list_abolished_documents(actor)}

    @route("POST", r"^/api/documents/(?P<doc_code>[A-Za-z0-9_-]+)/restore$")
    def restore_document(self, actor, body, params, doc_code):
        return self.gateway.restore_document(actor, doc_code)

    @route("GET", r"^/api/document-folders$")
    def document_folders(self, actor, body, params):
        return {"folders": self.gateway.list_doc_folders(actor)}

    @route("GET", r"^/api/doc-file$")
    def doc_file(self, actor, body, params):
        path = (params.get("path") or [""])[0]
        absolute = self.gateway.doc_file(actor, path)
        content_type = (PREVIEW_EXTENSION_TYPES.get(absolute.suffix.lower())
                        or mimetypes.guess_type(absolute.name)[0]
                        or "application/octet-stream")
        inline = (content_type == "application/pdf"
                  or content_type.startswith("image/")
                  or content_type.startswith("text/"))
        try:
            data = absolute.read_bytes()
        except OSError:
            raise ApiError(404, "not_found", "File tidak bisa dibaca.")
        return DownloadResponse(absolute.name, data, content_type,
                                "inline" if inline else "attachment")

    def _preview_response(self, absolute):
        """Kirim file sebagai pratinjau inline; tolak format yang tidak aman."""
        content_type = (PREVIEW_EXTENSION_TYPES.get(absolute.suffix.lower())
                        or mimetypes.guess_type(absolute.name)[0]
                        or "application/octet-stream")
        if content_type in OFFICE_PREVIEW_TYPES:
            try:
                data = absolute.read_bytes()
            except OSError:
                raise ApiError(404, "not_found", "File tidak bisa dibaca.")
            return DownloadResponse(absolute.name, data, content_type, "inline")
        if content_type not in PREVIEW_TYPES:
            raise ApiError(
                415, "preview_unsupported",
                "Format file ini tidak bisa dipratinjau di browser. "
                "Buka dengan aplikasi aslinya (Word/Excel) atau unduh filenya.")
        if content_type.startswith("text/"):
            content_type += "; charset=utf-8"
        try:
            data = absolute.read_bytes()
        except OSError:
            raise ApiError(404, "not_found", "File tidak bisa dibaca.")
        return DownloadResponse(absolute.name, data, content_type, "inline")

    @route("GET", r"^/api/documents/(?P<doc_code>[A-Za-z0-9_-]+)/preview$")
    def preview_document(self, actor, body, params, doc_code):
        return self._preview_response(
            self.gateway.preview_document(actor, doc_code))

    @route("GET", r"^/api/doc-preview$")
    def preview_doc_path(self, actor, body, params):
        path = (params.get("path") or [""])[0]
        return self._preview_response(self.gateway.doc_file(actor, path))

    @route("GET", r"^/api/new-documents/(?P<request_id>\d+)/preview$")
    def preview_new_document(self, actor, body, params, request_id):
        return self._preview_response(
            self.gateway.preview_new_document(actor, int(request_id)))

    @route("POST", r"^/api/doc-folders$")
    def create_doc_folder(self, actor, body, params):
        return self.gateway.create_doc_folder(actor, body.get("path"))

    @route("POST", r"^/api/doc-folders/rename$")
    def rename_doc_folder(self, actor, body, params):
        return self.gateway.rename_doc_folder(
            actor, body.get("path"), body.get("new_name"))

    @route("POST", r"^/api/doc-files/move$")
    def move_doc_file(self, actor, body, params):
        return self.gateway.move_doc_file(
            actor, body.get("path"), body.get("target_folder"))

    @route("POST", r"^/api/doc-files/rename$")
    def rename_doc_file(self, actor, body, params):
        return self.gateway.rename_doc_file(
            actor, body.get("path"), body.get("new_name"))

    @route("GET", r"^/api/departments$")
    def departments(self, actor, body, params):
        include = (params.get("include_inactive") or ["0"])[0] == "1"
        return {"departments": self.gateway.list_departments(actor, include)}

    @route("POST", r"^/api/departments$")
    def create_department(self, actor, body, params):
        return self.gateway.create_department(
            actor, body.get("code"), body.get("name"), body.get("folder"))

    @route("POST", r"^/api/departments/(?P<dept_id>\d+)/update$")
    def update_department(self, actor, body, params, dept_id):
        return self.gateway.update_department(
            actor, int(dept_id), body.get("code"), body.get("name"),
            body.get("active"), body.get("folder"))

    @route("GET", r"^/api/document-tree$")
    def document_tree(self, actor, body, params):
        return self.gateway.list_doc_tree(actor)

    @route("GET", r"^/api/audit$")
    def audit(self, actor, body, params):
        entity_id = (params.get("entity_id") or [None])[0]
        limit = (params.get("limit") or ["50"])[0]
        return {"audit": self.gateway.list_audit(actor, entity_id, limit)}


def make_handler(api):
    assets_root = (STATIC_DIR / "assets").resolve()

    class Handler(BaseHTTPRequestHandler):
        # Jangan bocorkan versi Python/server ke klien.
        server_version = "EditGateway"
        sys_version = ""

        def version_string(self):
            return "EditGateway"

        def log_message(self, fmt, *args):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

        # ---------------------------------------------------------- helpers
        def _security_headers(self, page=False):
            for name, value in SECURITY_HEADERS.items():
                self.send_header(name, value)
            if page:
                self.send_header("Content-Security-Policy", CSP)

        def _json(self, status, payload):
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            self.end_headers()
            self.wfile.write(data)

        def _file(self, path: Path, content_type: str, page=False):
            try:
                data = path.read_bytes()
            except OSError:
                raise ApiError(404, "not_found", "File tidak ada.")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self._security_headers(page=page)
            self.end_headers()
            self.wfile.write(data)

        def _page(self, name: str):
            self._file(STATIC_DIR / name, CONTENT_TYPES[".html"], page=True)

        def _asset(self, path: str):
            rel = path[len("/assets/"):]
            if (not rel or "\\" in rel or rel.startswith(".")
                    or any(part.startswith(".") for part in rel.split("/"))):
                raise ApiError(404, "not_found", "Aset tidak ada.")
            candidate = (assets_root / rel).resolve()
            if assets_root not in candidate.parents or not candidate.is_file():
                raise ApiError(404, "not_found", "Aset tidak ada.")
            content_type = CONTENT_TYPES.get(candidate.suffix.lower(),
                                             "application/octet-stream")
            self._file(candidate, content_type)

        def _body(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "invalid_length", "Content-Length tidak valid.")
            if length < 0:
                raise ApiError(400, "invalid_length", "Content-Length tidak valid.")
            if length > MAX_BODY_BYTES:
                raise ApiError(
                    413, "body_too_large",
                    f"Ukuran permintaan melebihi batas {MAX_BODY_BYTES // (1024 * 1024)} MB.")
            if not length:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                raise ApiError(400, "invalid_json", "Body harus JSON yang valid.")
            if not isinstance(parsed, dict):
                raise ApiError(400, "invalid_json", "Body harus objek JSON.")
            return parsed

        def _send_download(self, payload: DownloadResponse):
            self.send_response(200)
            self.send_header("Content-Type", payload.content_type)
            self.send_header("Content-Length", str(len(payload.data)))
            self.send_header("Content-Disposition",
                             content_disposition(payload.disposition,
                                                 payload.filename))
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            self.end_headers()
            self.wfile.write(payload.data)

        def _dispatch(self, method):
            parsed = urlparse(self.path)
            path = parsed.path
            params = parse_qs(parsed.query)
            actor = None
            auth_header = (self.headers.get("Authorization") or "").strip()
            if auth_header.lower().startswith("bearer "):
                token = auth_header[7:].strip()
                actor = api.gateway.session_user(token)  # None bila tidak valid
            elif api.trust_actor_header:
                # Mode demo/uji saja (DOCGW_ALLOW_ACTOR_HEADER=1): tanpa ini
                # siapa pun yang bisa menjangkau port bisa mengaku ADMIN.
                actor = (self.headers.get("X-Actor") or "").strip() or None
            allowed_methods = []
            try:
                if method == "GET":
                    page_name = PAGES.get(path)
                    if page_name:
                        return self._page(page_name)
                    if path.startswith("/assets/"):
                        return self._asset(path)
                    # File statis di root (manifest, service worker, ikon, favicon).
                    if not path.startswith("/api/"):
                        rel = path.lstrip("/")
                        if rel and "/" not in rel and "\\" not in rel and not rel.startswith("."):
                            candidate = (STATIC_DIR / rel).resolve()
                            if (STATIC_DIR in candidate.parents or candidate == STATIC_DIR) and candidate.is_file():
                                content_type = CONTENT_TYPES.get(
                                    candidate.suffix.lower(), "application/octet-stream")
                                return self._file(candidate, content_type)
                if not path.startswith("/api/"):
                    raise ApiError(404, "not_found", "Endpoint tidak ada.")

                body = {}
                if method == "POST":
                    content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    if content_type not in ("application/json", ""):
                        raise ApiError(415, "unsupported_media_type",
                                       "Gunakan Content-Type: application/json.")
                    body = self._body()
                for route_method, pattern, name in ROUTES:
                    match = pattern.match(path)
                    if not match:
                        continue
                    allowed_methods.append(route_method)
                    if route_method != method:
                        continue
                    handler = getattr(api, name)
                    api._local.ip = self.client_address[0]
                    api._local.user_agent = (self.headers.get("User-Agent") or "")[:300]
                    result = handler(actor, body, params, **match.groupdict())
                    if isinstance(result, DownloadResponse):
                        return self._send_download(result)
                    return self._json(200, result)
                if allowed_methods:
                    raise ApiError(405, "method_not_allowed",
                                   f"Gunakan {', '.join(sorted(set(allowed_methods)))}.")
                raise ApiError(404, "not_found", "Endpoint tidak ada.")
            except ApiError as exc:
                self._json(exc.status, exc.to_dict())
            except Exception:
                traceback.print_exc()
                self._json(500, {"error": "internal_error",
                                 "message": "Terjadi kesalahan di server."})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


def create_server(gateway, host="127.0.0.1", port=8080, work_smb_base=None,
                  trust_actor_header=False):
    api = Api(gateway, work_smb_base, trust_actor_header=trust_actor_header)
    server = ThreadingHTTPServer((host, port), make_handler(api))
    server.daemon_threads = True
    return server
