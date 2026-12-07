"""Pemindaian antivirus (ClamAV) untuk file yang diunggah.

Dipanggil sebelum file unggahan masuk antrean dokumen baru, jadi file
terinfeksi tidak pernah tersimpan di area staging/DOC-CONTROL.

Mode (env ``DOCGW_AV_MODE``):

  auto      coba daemon clamd dulu, lalu binary clamscan (default)
  clamd     daemon ClamAV lewat TCP, protokol INSTREAM (cepat, tanpa proses baru)
  clamscan  jalankan ``clamscan`` per file (tanpa daemon, lebih lambat)
  off       tidak memindai (hanya untuk demo/pengembangan)

Env lain: ``DOCGW_AV_HOST`` (default 127.0.0.1), ``DOCGW_AV_PORT`` (3310),
``DOCGW_AV_TIMEOUT`` (30 detik), ``DOCGW_AV_BINARY`` (clamscan),
``DOCGW_AV_REQUIRED`` (1 = tolak unggahan kalau pemindai tidak bisa dipakai).

Hasil scan tidak pernah melempar exception: selalu berupa ScanResult dengan
status CLEAN / INFECTED / UNAVAILABLE / SKIPPED, supaya service bisa memutuskan
menerima, menolak, atau menandai bahwa file belum terpindai.
"""
import os
import shutil
import socket
import struct
import subprocess
from pathlib import Path

CHUNK = 1024 * 1024

MODE_AUTO = "auto"
MODE_CLAMD = "clamd"
MODE_CLAMSCAN = "clamscan"
MODE_OFF = "off"
MODES = (MODE_AUTO, MODE_CLAMD, MODE_CLAMSCAN, MODE_OFF)

STATUS_CLEAN = "CLEAN"
STATUS_INFECTED = "INFECTED"
STATUS_UNAVAILABLE = "UNAVAILABLE"
STATUS_SKIPPED = "SKIPPED"


class ScanResult:
    """Hasil satu kali pemindaian (immutable supaya aman dipakai di payload)."""

    __slots__ = ("status", "engine", "detail")

    def __init__(self, status, engine, detail=""):
        self.status = status
        self.engine = engine
        self.detail = detail or ""

    def as_dict(self):
        return {"status": self.status, "engine": self.engine,
                "detail": self.detail}

    def __repr__(self):
        return f"ScanResult({self.status!r}, {self.engine!r}, {self.detail!r})"


def _env_flag(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "no", "off", "")


def parse_clamd_response(raw):
    """Terjemahkan balasan clamd ('stream: OK', 'stream: X FOUND') ke ScanResult."""
    text = raw.decode("utf-8", "replace").replace("\x00", " ").strip() \
        if isinstance(raw, bytes) else str(raw or "").strip()
    upper = text.upper()
    if upper.endswith("FOUND"):
        return ScanResult(STATUS_INFECTED, MODE_CLAMD, text)
    if upper.endswith("OK"):
        return ScanResult(STATUS_CLEAN, MODE_CLAMD, text)
    return ScanResult(STATUS_UNAVAILABLE, MODE_CLAMD,
                      text or "clamd memberi balasan kosong")


class AntivirusScanner:
    def __init__(self, mode=MODE_AUTO, host="127.0.0.1", port=3310,
                 timeout=30.0, binary="clamscan", required=True):
        mode = (mode or MODE_AUTO).strip().lower()
        self.mode = mode if mode in MODES else MODE_AUTO
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self.binary = binary or "clamscan"
        self.required = bool(required)
        # mode tetap langsung dipakai; mode auto dicari saat scan pertama.
        self._resolved = None if self.mode == MODE_AUTO else self.mode
        self._resolve_tried = self.mode != MODE_AUTO

    @classmethod
    def from_env(cls):
        try:
            port = int(os.environ.get("DOCGW_AV_PORT", "3310"))
        except ValueError:
            port = 3310
        try:
            timeout = float(os.environ.get("DOCGW_AV_TIMEOUT", "30"))
        except ValueError:
            timeout = 30.0
        return cls(
            mode=os.environ.get("DOCGW_AV_MODE", MODE_AUTO),
            host=os.environ.get("DOCGW_AV_HOST", "127.0.0.1"),
            port=port,
            timeout=timeout,
            binary=os.environ.get("DOCGW_AV_BINARY", "clamscan"),
            required=_env_flag("DOCGW_AV_REQUIRED", True),
        )

    # ------------------------------------------------------------ deteksi
    def _probe_timeout(self):
        return min(self.timeout, 3.0)

    def _clamd_ping(self):
        try:
            with socket.create_connection(
                    (self.host, self.port), timeout=self._probe_timeout()) as sock:
                sock.sendall(b"zPING\0")
                return b"PONG" in sock.recv(64)
        except OSError:
            return False

    def _resolve(self):
        """Tentukan engine yang benar-benar dipakai; None = tidak tersedia."""
        if not self._resolve_tried:
            if self._clamd_ping():
                self._resolved = MODE_CLAMD
            elif shutil.which(self.binary):
                self._resolved = MODE_CLAMSCAN
            else:
                self._resolved = None
            self._resolve_tried = True
        return self._resolved

    def engine(self):
        """Nama engine yang tersedia ('clamd', 'clamscan', atau 'unavailable')."""
        if self.mode == MODE_OFF:
            return "off"
        return self._resolve() or "unavailable"

    def describe(self):
        """Ringkasan untuk /api/health (tanpa membocorkan host/port)."""
        return {"mode": self.mode, "engine": self.engine(),
                "required": self.required}

    # -------------------------------------------------------------- scan
    def scan(self, path):
        path = Path(path)
        if self.mode == MODE_OFF:
            return ScanResult(STATUS_SKIPPED, "off",
                              "Pemindaian dimatikan (DOCGW_AV_MODE=off).")
        if not path.is_file():
            return ScanResult(STATUS_UNAVAILABLE, self.engine(),
                              "File untuk dipindai tidak ditemukan.")
        engine = self._resolve()
        if engine is None:
            return ScanResult(
                STATUS_UNAVAILABLE, "unavailable",
                "ClamAV tidak tersedia: clamd tidak merespons dan binary "
                f"'{self.binary}' tidak ditemukan.")
        try:
            if engine == MODE_CLAMD:
                return self._scan_clamd(path)
            return self._scan_clamscan(path)
        except (OSError, subprocess.SubprocessError, socket.timeout) as exc:
            return ScanResult(STATUS_UNAVAILABLE, engine, str(exc))
        except Exception as exc:  # pemindai tidak boleh menjatuhkan request
            return ScanResult(STATUS_UNAVAILABLE, engine,
                              f"{type(exc).__name__}: {exc}")

    def _scan_clamd(self, path):
        with socket.create_connection(
                (self.host, self.port), timeout=self.timeout) as sock:
            sock.settimeout(self.timeout)
            sock.sendall(b"zINSTREAM\0")
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(CHUNK), b""):
                    sock.sendall(struct.pack("!I", len(chunk)) + chunk)
            sock.sendall(struct.pack("!I", 0))
            response = b""
            while not response.endswith(b"\0"):
                data = sock.recv(4096)
                if not data:
                    break
                response += data
        return parse_clamd_response(response)

    def _scan_clamscan(self, path):
        binary = shutil.which(self.binary) or self.binary
        proc = subprocess.run(
            [binary, "--no-summary", "--stdout", str(path)],
            capture_output=True, text=True, timeout=self.timeout)
        output = (proc.stdout or "").strip() or (proc.stderr or "").strip()
        if proc.returncode == 0:
            return ScanResult(STATUS_CLEAN, MODE_CLAMSCAN,
                              output or "OK")
        if proc.returncode == 1:
            found = next(
                (line.strip() for line in output.splitlines()
                 if line.strip().upper().endswith("FOUND")),
                output or "FOUND")
            return ScanResult(STATUS_INFECTED, MODE_CLAMSCAN, found)
        return ScanResult(
            STATUS_UNAVAILABLE, MODE_CLAMSCAN,
            output or f"clamscan keluar dengan kode {proc.returncode}")
