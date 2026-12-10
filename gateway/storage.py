"""Lapisan penyimpanan.

Meniru dua share NAS:
  doc_root       -> DOC-CONTROL : file otoritatif (user: read-only, service: RW)
  work_root      -> WORK-AREA   : <user>/<ticket>/<file> (user: RW)

Plus tiga area internal milik service account:
  versions_root  -> snapshot sebelum file otoritatif ditimpa
  conflicts_root -> file user yang tidak bisa ditulis balik karena konflik
  abolished_root -> file dokumen yang di-abolish (soft delete), bisa di-restore

Di server asli, class ini cukup diarahkan ke mount point SMB/bind-mount;
tidak ada perubahan logika.
"""
import hashlib
import os
import shutil
from pathlib import Path

from .errors import StorageError

CHUNK = 1024 * 1024


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


# Synology menyimpan metadata file sebagai alternate data stream. Saat share
# dibaca lewat SMB, stream itu muncul sebagai file terpisah di samping file
# aslinya ("laporan.xlsx@SynoEAStream"), dan folder "@eaDir" berisi thumbnail.
# Keduanya bukan dokumen, jadi tidak boleh ikut terdaftar/disalin. Tanda stream
# bisa datang dengan variasi dari klien SMB ("...@@SynoEAStream", spasi di
# belakang, huruf besar/kecil), jadi dicocokkan sebagai bagian nama, bukan
# hanya akhiran persis.
NAS_STREAM_MARKERS = ("@synoeastream", "@synoresource", "@synoeahistory")
# File/folder internal Synology selalu diawali "@" (mis. @eaDir, @Recycle,
# @SynologyDrive); nama metadata lain yang sering ikut terbaca dari share.
NAS_METADATA_NAMES = {"desktop.ini", "thumbs.db"}


def _stream_index(lowered):
    """Posisi tanda stream metadata pada nama (lowercase), -1 bila tidak ada."""
    positions = [lowered.find(marker) for marker in NAS_STREAM_MARKERS]
    positions = [pos for pos in positions if pos >= 0]
    return min(positions) if positions else -1


def strip_nas_stream(name):
    """Nama tanpa akhiran stream metadata Synology; kosong bila bukan stream."""
    text = str(name or "")
    index = _stream_index(text.lower())
    if index < 0:
        return ""
    # "@@SynoEAStream" bisa muncul kalau stream sudah pernah tersalin; buang
    # juga "@" sisa dan spasi di ujung supaya nama file aslinya tetap cocok.
    return text[:index].rstrip("@").strip()


def is_nas_metadata(name):
    """True untuk file/folder metadata NAS (stream Synology, @eaDir, #recycle)."""
    text = str(name or "").strip()
    if not text:
        return False
    lowered = text.lower()
    if _stream_index(lowered) >= 0:
        return True
    if lowered.startswith("@") or lowered.startswith("#recycle"):
        return True
    return lowered in NAS_METADATA_NAMES


def _safe_join(root, relative):
    """Cegah path traversal: hasil resolve harus tetap di dalam root."""
    root = Path(root).resolve()
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        raise StorageError(f"Path di luar area yang diizinkan: {relative}")
    return candidate


def _ticket(name):
    return name.replace("/", "_").replace("\\", "_")


class Storage:
    def __init__(self, doc_root, work_root, versions_root, conflicts_root,
                 archive_root, staging_root=None, abolished_root=None):
        self.doc_root = Path(doc_root).resolve()
        self.work_root = Path(work_root).resolve()
        self.versions_root = Path(versions_root).resolve()
        self.conflicts_root = Path(conflicts_root).resolve()
        self.archive_root = Path(archive_root).resolve()
        if staging_root is None:
            staging_root = self.doc_root.parent / "internal" / "uploads"
        self.staging_root = Path(staging_root).resolve()
        if abolished_root is None:
            abolished_root = self.doc_root.parent / "internal" / "abolished"
        self.abolished_root = Path(abolished_root).resolve()
        for root in (self.doc_root, self.work_root, self.versions_root,
                     self.conflicts_root, self.archive_root, self.staging_root,
                     self.abolished_root):
            root.mkdir(parents=True, exist_ok=True)

    def set_roots(self, doc_root=None, work_root=None):
        """Ganti folder fisik saat gateway berjalan (disimpan dari halaman IT).

        Path internal (versi/konflik/arsip/upload) tidak ikut pindah: area itu
        tetap milik service di dekat database gateway.
        """
        changed = False
        for attr, value in (("doc_root", doc_root), ("work_root", work_root)):
            if not value:
                continue
            path = Path(value).resolve()
            path.mkdir(parents=True, exist_ok=True)
            if getattr(self, attr) != path:
                setattr(self, attr, path)
                changed = True
        return changed

    # ----- DOC-CONTROL -------------------------------------------------
    def source_path(self, nas_path):
        path = _safe_join(self.doc_root, nas_path)
        if path.is_file() and not is_nas_metadata(path.name):
            return path
        # Path bisa menunjuk file metadata Synology ("laporan.xlsx@SynoEAStream").
        # Isinya metadata NAS, bukan workbook, jadi pakai file aslinya di folder
        # yang sama supaya Word/Excel membuka dokumen yang benar.
        real = strip_nas_stream(path.name)
        if real:
            candidate = path.with_name(real)
            if candidate.is_file():
                return candidate
            raise StorageError(
                "Hanya metadata NAS yang tersedia, file aslinya belum ada: "
                + str(nas_path))
        if is_nas_metadata(path.name):
            raise StorageError(
                "File metadata NAS tidak bisa dibuka sebagai dokumen: "
                + str(nas_path))
        if not path.is_file():
            raise StorageError(f"File tidak ditemukan di DOC-CONTROL: {nas_path}")
        return path

    def source_hash(self, nas_path):
        return sha256_file(self.source_path(nas_path))

    # ----- BROWSER DOKUMEN (DOC-CONTROL) -------------------------------
    def doc_relative(self, relative):
        """Normalisasi path relatif; tolak traversal, bukan menebak-nebak."""
        text = (relative or "").strip().replace("\\", "/").strip("/")
        parts = [part for part in text.split("/") if part]
        if any(part in (".", "..") for part in parts):
            raise StorageError("Path tidak valid.")
        return "/".join(parts)

    def doc_dir(self, relative):
        path = _safe_join(self.doc_root, self.doc_relative(relative))
        if not path.is_dir():
            raise StorageError("Folder tidak ditemukan.")
        return path

    def create_doc_folder(self, relative):
        path = _safe_join(self.doc_root, self.doc_relative(relative))
        if path == self.doc_root:
            raise StorageError("Nama folder wajib diisi.")
        if path.exists():
            raise StorageError("Folder atau file dengan nama itu sudah ada.")
        path.mkdir(parents=True)
        return path

    def ensure_doc_folder(self, relative):
        """Buat folder (termasuk induknya) bila belum ada; return Path-nya."""
        path = _safe_join(self.doc_root, self.doc_relative(relative))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def rename_doc_folder(self, relative, new_name):
        source = self.doc_dir(relative)
        if source == self.doc_root:
            raise StorageError("Root dokumen tidak bisa diubah namanya.")
        target = source.parent / new_name
        if target.exists():
            raise StorageError("Folder atau file dengan nama itu sudah ada.")
        source.rename(target)
        return target

    def move_doc_file(self, relative, target_folder):
        source = self.source_path(self.doc_relative(relative))
        target_dir = self.doc_dir(target_folder)
        target = target_dir / source.name
        if target == source:
            raise StorageError("File sudah berada di folder itu.")
        if target.exists():
            raise StorageError("File dengan nama itu sudah ada di folder tujuan.")
        shutil.move(str(source), str(target))
        return target

    def rename_doc_file(self, relative, new_name):
        source = self.source_path(self.doc_relative(relative))
        target = source.parent / new_name
        if target == source:
            raise StorageError("Nama file tidak berubah.")
        if target.exists():
            raise StorageError("File dengan nama itu sudah ada.")
        source.rename(target)
        return target

    # ----- UPLOAD STAGING ---------------------------------------------
    def save_upload(self, filename, content):
        """Simpan file yang diunggah ke area staging. Return relative path."""
        import uuid
        safe = _sanitize_filename(filename)
        if not safe:
            raise StorageError("Nama file tidak valid.")
        staging_name = "%s__%s" % (uuid.uuid4().hex[:12], safe)
        target = _safe_join(self.staging_root, staging_name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return staging_name

    def staging_file(self, relative):
        return _safe_join(self.staging_root, relative)

    def move_upload_to_doc(self, staging_relative, nas_path):
        source = _safe_join(self.staging_root, staging_relative)
        if not source.is_file():
            raise StorageError("File staging tidak ditemukan.")
        target = _safe_join(self.doc_root, nas_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.move(str(source), str(target))
        return target

    def drop_staging(self, staging_relative):
        path = _safe_join(self.staging_root, staging_relative)
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass

    # ----- WORK-AREA ---------------------------------------------------
    def work_file(self, work_path):
        return _safe_join(self.work_root, work_path)

    def copy_out(self, nas_path, username, ticket):
        """Salin file otoritatif ke area kerja user. Return (work_path, hash)."""
        source = self.source_path(nas_path)
        target_dir = _safe_join(self.work_root, f"{username}/{_ticket(ticket)}")
        if target_dir.exists():
            raise StorageError(f"Folder kerja sudah ada: {work_path_str(username, ticket)}")
        target_dir.mkdir(parents=True)
        # Salinan di work area tidak boleh memakai akhiran metadata NAS, supaya
        # Word/Excel menerima nama file yang wajar dan menyimpannya sebagai
        # dokumen, bukan sebagai stream metadata.
        name = strip_nas_stream(source.name) or source.name
        target = target_dir / name
        shutil.copy2(source, target)
        return str(Path(username) / _ticket(ticket) / name), sha256_file(target)

    # ----- ABOLISH (SOFT DELETE) ---------------------------------------
    def abolish_path(self, relative):
        """Path file di arsip abolished untuk nas_path dokumen."""
        return _safe_join(self.abolished_root, self.doc_relative(relative))

    def abolish_file(self, nas_path):
        """Pindah file otoritatif ke arsip abolished. Return path relatifnya.

        File tidak dihapus: dipindah ke <abolished_root>/<nas_path> memakai
        shutil.move (rename bila satu filesystem), jadi restoretinggal
        memindahkannya kembali. Folder induk diabolished_root dibuat sesuai
        struktur asal supaya tidak ada tabrakan nama antar departemen.
        """
        relative = self.doc_relative(nas_path)
        source = self.source_path(relative)
        target = self.abolish_path(relative)
        if target.exists():
            # File dengan path sama sudah pernah diabolish; beri suffix nomor
            # supaya tidak menimpa arsip sebelumnya.
            counter = 2
            while True:
                candidate = target.with_name(
                    "%s.%s__%d" % (target.stem, target.suffix.lstrip("."), counter))
                if not candidate.exists():
                    target = candidate
                    break
                counter += 1
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
        return target.relative_to(self.abolished_root).as_posix()

    def restore_file(self, abolished_relative, nas_path):
        """Kembalikan file dari arsip abolished ke posisi asalnya di DOC-CONTROL.

        Folder induk dibuat ulang bila sudah tidak ada. Kalau file dengan nama
        itu sudah muncul lagi di DOC-CONTROL (mis. unggahan dengan nama sama),
        restore ditolak supaya tidak menimpa dokumen lain.
        """
        relative = self.doc_relative(abolished_relative)
        source = _safe_join(self.abolished_root, relative)
        if not source.is_file():
            raise StorageError("File arsip abolished tidak ditemukan.")
        target = _safe_join(self.doc_root, self.doc_relative(nas_path))
        if target.exists():
            raise StorageError(
                "File dengan nama itu sudah ada di DOC-CONTROL: "
                + str(nas_path))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
        return target

    def work_hash(self, work_path):
        path = self.work_file(work_path)
        if not path.is_file():
            raise StorageError("File kerja tidak ditemukan.")
        return sha256_file(path)

    # ----- VERSI & KONFLIK ---------------------------------------------
    def snapshot(self, nas_path, document_id, old_hash, now_iso):
        source = self.source_path(nas_path)
        target_dir = self.versions_root / str(document_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = now_iso.replace(":", "").replace("-", "").replace(".", "")
        target = target_dir / f"{stamp}_{old_hash[:12]}__{source.name}"
        shutil.copy2(source, target)
        return str(target)

    def archive_conflict(self, work_path, checkout_id):
        source = self.work_file(work_path)
        target_dir = self.conflicts_root / str(checkout_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / source.name
        shutil.copy2(source, target)
        return str(target)

    def write_back(self, work_path, nas_path):
        source = self.work_file(work_path)
        target = self.source_path(nas_path)
        # copy ke temporary lalu rename: file otoritatif tidak pernah setengah tertulis
        tmp = target.with_name(target.name + ".gw-tmp")
        shutil.copy2(source, tmp)
        os.replace(tmp, target)
        return sha256_file(target)

    def drop_workdir(self, work_path):
        path = self.work_file(work_path)
        shutil.rmtree(path.parent, ignore_errors=True)

    def archive_workdir(self, work_path, reason):
        path = self.work_file(work_path)
        if not path.parent.exists():
            return None
        target = self.archive_root / f"{reason}_{path.parent.name}"
        counter = 1
        while target.exists():
            counter += 1
            target = self.archive_root / f"{reason}_{path.parent.name}_{counter}"
        shutil.move(str(path.parent), str(target))
        return str(target)


def _sanitize_filename(name):
    name = (name or "").strip().replace("\\", "/").split("/")[-1]
    # buang karakter berbahaya
    import re as _re
    name = _re.sub(r"[^A-Za-z0-9._ -]", "_", name)
    name = name.strip(" .")
    if not name or name in (".", ".."):
        return ""
    # Batasi panjang (sisakan ruang untuk prefiks staging di filesystem).
    if len(name) > 150:
        stem, dot, ext = name.rpartition(".")
        if dot and len(ext) <= 10:
            name = stem[:150 - len(ext) - 1] + "." + ext
        else:
            name = name[:150]
    return name.strip(" .") or ""


def work_path_str(username, ticket):
    return str(Path(username) / _ticket(ticket))
