"""Test fitur abolish dokumen (soft delete): pengajuan -> persetujuan -> arsip -> restore.

Jalankan: python3 -m unittest tests.test_abolish -v
"""
import json
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway import seed as seed_module  # noqa: E402
from gateway.db import Database  # noqa: E402
from gateway.server import create_server  # noqa: E402
from gateway.service import Gateway  # noqa: E402
from gateway.storage import Storage  # noqa: E402


class GatewayCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="editgw-abolish-"))
        self.db_path = self.tmp / "gateway.db"
        db = Database(self.db_path)
        self.storage = Storage(
            doc_root=self.tmp / "shares" / "DOC-CONTROL",
            work_root=self.tmp / "shares" / "WORK-AREA",
            versions_root=self.tmp / "internal" / "versions",
            conflicts_root=self.tmp / "internal" / "conflicts",
            archive_root=self.tmp / "internal" / "archive",
        )
        self.gw = Gateway(db, self.storage, token_ttl_hours=24)
        seed_module.seed(self.gw)
        self.server = create_server(self.gw, "127.0.0.1", 0,
                                    trust_actor_header=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def http(self, method, path, actor=None, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if actor:
            request.add_header("X-Actor", actor)
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def call(self, method, path, actor=None, body=None, expect=200):
        status, payload = self.http(method, path, actor, body)
        self.assertEqual(status, expect,
                         f"{method} {path} -> {status}: {payload}")
        return payload

    def ask_abolish(self, actor="budi", doc_code="DC-FIN-002",
                    reason="Dokumen sudah tidak berlaku"):
        return self.call("POST", "/api/abolish-requests", actor,
                         {"doc_code": doc_code, "reason": reason})

    def source(self, nas_path):
        return self.storage.doc_root / nas_path

    def doc_row(self, doc_code):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.row_factory = sqlite3.Row
            return conn.execute(
                "SELECT * FROM documents WHERE doc_code = ?",
                (doc_code,)).fetchone()
        finally:
            conn.close()

    # --------------------------------------------------------------- tests
    def test_happy_path_approve_moves_file_to_archive_and_restore(self):
        doc = self.doc_row("DC-FIN-002")
        nas_path = doc["nas_path"]
        original = self.source(nas_path).read_bytes()

        created = self.ask_abolish()
        self.assertEqual(created["status"], "PENDING")
        self.assertEqual(created["doc_code"], "DC-FIN-002")
        # Belum disetujui: file masih di tempat asal.
        self.assertTrue(self.source(nas_path).exists())

        approved = self.call("POST", f"/api/abolish-requests/{created['id']}/approve",
                             "dewi", {"note": "Setuju, arsipkan"})
        self.assertEqual(approved["status"], "APPROVED")
        self.assertTrue(approved["abolished_path"])

        # Soft delete: file hilang dari DOC-CONTROL, ada di arsip.
        self.assertFalse(self.source(nas_path).exists())
        archived = self.storage.abolish_path(approved["abolished_path"])
        self.assertTrue(archived.is_file())
        self.assertEqual(archived.read_bytes(), original)

        # Dokumen tidak lagi muncul di daftar utama ...
        docs = self.call("GET", "/api/documents", "dewi")["documents"]
        self.assertNotIn("DC-FIN-002", [d["doc_code"] for d in docs])
        # ... tetapi muncul di daftar arsip.
        abolished = self.call("GET", "/api/documents/abolished", "dewi")["documents"]
        self.assertIn("DC-FIN-002", [d["doc_code"] for d in abolished])

        # Restore: file kembali, dokumen tampil lagi.
        restored = self.call(
            "POST", "/api/documents/DC-FIN-002/restore", "dewi", {})
        self.assertFalse(restored["abolished"])
        self.assertTrue(self.source(nas_path).exists())
        self.assertEqual(self.source(nas_path).read_bytes(), original)

        docs = self.call("GET", "/api/documents", "dewi")["documents"]
        self.assertIn("DC-FIN-002", [d["doc_code"] for d in docs])
        abolished = self.call("GET", "/api/documents/abolished", "dewi")["documents"]
        self.assertNotIn("DC-FIN-002", [d["doc_code"] for d in abolished])

        # Permintaan tercatat sudah direstore.
        reqs = self.call("GET", "/api/abolish-requests?scope=all", "dewi")["requests"]
        item = next(r for r in reqs if r["id"] == created["id"])
        self.assertTrue(item["restored_at"])

        # Setelah direstore, edit bisa diajukan lagi.
        req = self.call("POST", "/api/requests", "budi", {
            "doc_code": "DC-FIN-002", "reason": "Re-enable",
            "duration_hours": 2})
        self.assertEqual(req["status"], "PENDING")

    def test_reject_keeps_document(self):
        created = self.ask_abolish()
        self.call("POST", f"/api/abolish-requests/{created['id']}/reject",
                  "dewi", {"note": "Dokumen masih berlaku"})
        self.assertTrue(self.source("finance/laporan-bulanan.xlsx").exists())
        docs = self.call("GET", "/api/documents", "dewi")["documents"]
        self.assertIn("DC-FIN-002", [d["doc_code"] for d in docs])

    def test_reason_required_and_duplicate_blocked(self):
        status, _payload = self.http(
            "POST", "/api/abolish-requests", "budi",
            {"doc_code": "DC-FIN-002", "reason": "  "})
        self.assertEqual(status, 400)

        self.ask_abolish()
        status, _payload = self.http(
            "POST", "/api/abolish-requests", "budi",
            {"doc_code": "DC-FIN-002", "reason": "lagi"})
        self.assertEqual(status, 409)

    def test_other_department_and_user_cannot(self):
        # budi (FIN) tidak bisa mengajukan abolish dokumen HR.
        status, _payload = self.http(
            "POST", "/api/abolish-requests", "budi",
            {"doc_code": "DC-HR-003", "reason": "coba"})
        self.assertEqual(status, 403)

        created = self.ask_abolish()
        # Pegawai biasa tidak bisa approve/reject.
        status, _payload = self.http(
            "POST", f"/api/abolish-requests/{created['id']}/approve", "budi", {})
        self.assertEqual(status, 403)
        # Daftar arsip hanya untuk DC/ADMIN.
        status, _payload = self.http(
            "GET", "/api/documents/abolished", "budi")
        self.assertEqual(status, 403)

    def test_abolished_document_cannot_be_edited_or_previewed(self):
        created = self.ask_abolish()
        self.call("POST", f"/api/abolish-requests/{created['id']}/approve",
                  "dewi", {})

        # Tidak bisa diajukan edit lagi.
        status, _payload = self.http(
            "POST", "/api/requests", "budi",
            {"doc_code": "DC-FIN-002", "reason": "edit lagi",
             "duration_hours": 2})
        self.assertEqual(status, 409)

        # Tidak bisa di-preview.
        status, _payload = self.http(
            "GET", "/api/documents/DC-FIN-002/preview", "dewi")
        self.assertEqual(status, 404)

        # Tidak bisa diajukan abolish kedua kali.
        status, _payload = self.http(
            "POST", "/api/abolish-requests", "budi",
            {"doc_code": "DC-FIN-002", "reason": "sekali lagi"})
        self.assertEqual(status, 409)

    def test_checked_out_document_cannot_be_abolished(self):
        # Buat sesi edit aktif untuk DC-FIN-002.
        req = self.call("POST", "/api/requests", "budi", {
            "doc_code": "DC-FIN-002", "reason": "Revisi POC",
            "duration_hours": 4})
        approved = self.call("POST", f"/api/requests/{req['id']}/approve",
                             "dewi", {})
        self.call("POST", "/api/tokens/redeem", "budi",
                  {"token": approved["token"]})

        # Pengajuan abolish saat dokumen di-checkout ditolak.
        status, _payload = self.http(
            "POST", "/api/abolish-requests", "budi",
            {"doc_code": "DC-FIN-002", "reason": "hapus saja"})
        self.assertEqual(status, 409)

    def test_approve_after_checkout_started_is_blocked(self):
        # Ajukan abolish sebelum checkout berjalan.
        created = self.ask_abolish()
        req = self.call("POST", "/api/requests", "budi", {
            "doc_code": "DC-FIN-002", "reason": "Revisi POC",
            "duration_hours": 4})
        approved = self.call("POST", f"/api/requests/{req['id']}/approve",
                             "dewi", {})
        self.call("POST", "/api/tokens/redeem", "budi",
                  {"token": approved["token"]})

        # Approve abolish saat dokumen sedang diedit harus ditolak,
        # dokumen tidak ikut hilang.
        status, _payload = self.http(
            "POST", f"/api/abolish-requests/{created['id']}/approve", "dewi", {})
        self.assertEqual(status, 409)
        self.assertTrue(self.source("finance/laporan-bulanan.xlsx").exists())

    def test_restore_requires_abolished_state(self):
        status, _payload = self.http(
            "POST", "/api/documents/DC-FIN-002/restore", "dewi", {})
        self.assertEqual(status, 409)


if __name__ == "__main__":
    unittest.main()
