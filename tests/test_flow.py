"""Test end-to-end lewat HTTP (tanpa dependency eksternal).

Jalankan: python3 -m unittest discover -s tests -v
"""
import base64
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway import clock, seed as seed_module  # noqa: E402
from gateway.antivirus import AntivirusScanner  # noqa: E402
from gateway.db import Database  # noqa: E402
from gateway.server import create_server  # noqa: E402
from gateway.service import Gateway  # noqa: E402
from gateway.storage import Storage  # noqa: E402

TOKEN_RE = re.compile(r"^DC-[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$")


class GatewayCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="editgw-"))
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

        # Test memakai header X-Actor untuk menyederhanakan pemanggilan;
        # produksi butuh login Bearer (lihat tests/test_security.py).
        self.server = create_server(self.gw, "127.0.0.1", 0,
                                    trust_actor_header=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------- helpers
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
        self.assertEqual(status, expect, f"{method} {path} -> {status}: {payload}")
        return payload

    def ask_and_approve(self, actor, doc_code="DC-FIN-002", hours=4, ttl=24):
        request = self.call("POST", "/api/requests", actor, {
            "doc_code": doc_code, "reason": "Revisi POC", "duration_hours": hours})
        approved = self.call("POST", f"/api/requests/{request['id']}/approve",
                             "dewi", {"token_ttl_hours": ttl})
        return request, approved

    def checkout(self, actor, doc_code="DC-FIN-002", hours=4):
        _, approved = self.ask_and_approve(actor, doc_code, hours)
        return self.call("POST", "/api/tokens/redeem", actor,
                         {"token": approved["token"]})

    def page(self, path):
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}{path}", timeout=15) as response:
            return (response.status, response.headers.get("Content-Type") or "",
                    response.read().decode("utf-8"))

    def source(self, nas_path):
        return self.storage.doc_root / nas_path

    def work(self, work_path):
        return self.storage.work_root / work_path

    def doc(self, code, actor="dewi"):
        docs = self.call("GET", "/api/documents", actor)["documents"]
        return next(item for item in docs if item["doc_code"] == code)

    def raw(self, path, actor=None):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}")
        if actor:
            request.add_header("X-Actor", actor)
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, response.headers, response.read()

    def set_department(self, username, department):
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("UPDATE users SET department = ? WHERE username = ?",
                         (department, username))
            conn.commit()
        finally:
            conn.close()

    def backdate(self, checkout_id, hours=1):
        conn = sqlite3.connect(self.db_path)
        try:
            past = clock.iso(clock.utcnow() - timedelta(hours=hours))
            conn.execute("UPDATE checkouts SET expires_at = ? WHERE id = ?",
                         (past, checkout_id))
            conn.commit()
        finally:
            conn.close()

    def use_fake_scanner(self, exit_code, text="OK", required=True):
        """Ganti ClamAV dengan script clamscan palsu (deterministik, tanpa ClamAV)."""
        script = self.tmp / f"fake-clamscan-{exit_code}-{text.split()[0]}.sh"
        script.write_text("#!/bin/sh\necho \"$1: %s\"\nexit %d\n" % (text, exit_code))
        script.chmod(0o755)
        self.gw.scanner = AntivirusScanner(
            mode="clamscan", binary=str(script), required=required)
        return self.gw.scanner

    def upload_document(self, actor="budi", filename="sop-baru.txt",
                        content=b"isi dokumen baru", expect=200):
        doc_type = self.call("GET", "/api/document-types", actor)["document_types"][0]
        return self.call("POST", "/api/documents/upload", actor, {
            "filename": filename,
            "content_base64": base64.b64encode(content).decode("ascii"),
            "doc_type_id": doc_type["id"],
            "title": "SOP baru",
            "reason": "dokumen baru",
        }, expect=expect)

    def audit_actions(self):
        conn = sqlite3.connect(self.db_path)
        try:
            return [row[0] for row in conn.execute(
                "SELECT action FROM audit_logs ORDER BY id").fetchall()]
        finally:
            conn.close()

    # --------------------------------------------------------------- tests
    def test_01_health_and_seed(self):
        health = self.call("GET", "/api/health")
        self.assertTrue(health["ok"])
        self.assertIn("antivirus", health)
        self.assertIn(health["antivirus"]["mode"],
                      ("auto", "clamd", "clamscan", "off"))
        docs = self.call("GET", "/api/documents", "budi")["documents"]
        # budi (FIN) hanya melihat dokumen departemennya sendiri.
        self.assertEqual({doc["doc_code"] for doc in docs}, {"DC-FIN-002"})
        self.assertTrue(all(doc["status"] == "AVAILABLE" for doc in docs))
        # Dokumen Control dan IT tetap melihat semua departemen.
        for actor in ("dewi", "it"):
            self.assertEqual(len(self.call("GET", "/api/documents", actor)["documents"]), 4)

    def test_02_full_flow(self):
        before_hash = self.doc("DC-FIN-002")["hash"]
        request = self.call("POST", "/api/requests", "budi", {
            "doc_code": "DC-FIN-002", "reason": "Update prosedur", "duration_hours": 4})
        self.assertEqual(request["status"], "PENDING")

        approved = self.call("POST", f"/api/requests/{request['id']}/approve",
                             "dewi", {"token_ttl_hours": 24})
        self.assertRegex(approved["token"], TOKEN_RE)

        checkout = self.call("POST", "/api/tokens/redeem", "budi",
                             {"token": approved["token"]})
        self.assertEqual(checkout["status"], "ACTIVE")
        work_file = self.work(checkout["work_path"])
        self.assertTrue(work_file.is_file())
        self.assertEqual(work_file.read_bytes(),
                         self.source("finance/laporan-bulanan.xlsx").read_bytes())

        # user mengedit file di work area, bukan di DOC-CONTROL
        work_file.write_bytes(work_file.read_bytes() + b"\nRevisi POC.\n")

        submitted = self.call("POST", f"/api/checkouts/{checkout['id']}/submit",
                              "budi", {"note": "selesai"})
        self.assertEqual(submitted["status"], "SUBMITTED")
        self.assertIn(b"Revisi POC.",
                      self.source("finance/laporan-bulanan.xlsx").read_bytes())
        self.assertFalse(work_file.exists(), "work area harus dibersihkan setelah submit")

        doc = self.doc("DC-FIN-002")
        self.assertEqual(doc["status"], "AVAILABLE")
        self.assertNotEqual(doc["hash"], before_hash)

        mine = self.call("GET", "/api/requests?scope=mine", "budi")["requests"]
        self.assertEqual(mine[0]["status"], "CHECKED_IN")

        snapshots = list((self.tmp / "internal" / "versions").rglob("*"))
        self.assertTrue(any(path.is_file() for path in snapshots),
                        "snapshot versi lama harus dibuat sebelum menimpa")

        audit = self.call("GET", "/api/audit?limit=50", "dewi")["audit"]
        actions = {row["action"] for row in audit}
        self.assertTrue({"request.created", "request.approved",
                         "checkout.redeemed", "checkout.submitted"} <= actions)
        blob = json.dumps([row["meta"] for row in audit], ensure_ascii=False)
        self.assertNotIn(approved["token"], blob, "token mentah tidak boleh masuk audit")

    def test_03_token_is_single_use(self):
        _, approved = self.ask_and_approve("budi")
        self.call("POST", "/api/tokens/redeem", "budi", {"token": approved["token"]})
        again = self.call("POST", "/api/tokens/redeem", "budi",
                          {"token": approved["token"]}, expect=410)
        self.assertEqual(again["error"], "token_used")

    def test_04_token_bound_to_requester(self):
        _, approved = self.ask_and_approve("budi")
        denied = self.call("POST", "/api/tokens/redeem", "sari",
                           {"token": approved["token"]}, expect=403)
        self.assertEqual(denied["error"], "forbidden")

    def test_05_only_doc_control_approves(self):
        request = self.call("POST", "/api/requests", "budi", {
            "doc_code": "DC-FIN-002", "reason": "Revisi", "duration_hours": 2})
        denied = self.call("POST", f"/api/requests/{request['id']}/approve",
                           "budi", {}, expect=403)
        self.assertEqual(denied["error"], "forbidden")
        rejected = self.call("POST", f"/api/requests/{request['id']}/reject",
                             "dewi", {"note": "pakai template baru"})
        self.assertEqual(rejected["status"], "REJECTED")

    def test_06_duplicate_request_blocked(self):
        body = {"doc_code": "DC-FIN-002", "reason": "Revisi", "duration_hours": 2}
        self.call("POST", "/api/requests", "budi", body)
        dupe = self.call("POST", "/api/requests", "budi", body, expect=409)
        self.assertEqual(dupe["error"], "duplicate_request")

    def test_07_only_one_checkout_per_document(self):
        self.set_department("sari", "FIN")  # satu dokumen, dua pegawai
        _, budi = self.ask_and_approve("budi")
        _, sari = self.ask_and_approve("sari")
        self.call("POST", "/api/tokens/redeem", "budi", {"token": budi["token"]})

        locked = self.call("POST", "/api/tokens/redeem", "sari",
                           {"token": sari["token"]}, expect=409)
        self.assertEqual(locked["error"], "document_locked")

        # redeem yang gagal tidak menghanguskan token
        checkout = self.call("POST", "/api/tokens/redeem", "budi",
                             {"token": budi["token"]}, expect=410)  # token budi sudah dipakai
        self.assertEqual(checkout["error"], "token_used")
        submit = self.call("GET", "/api/checkouts?scope=mine", "budi")
        self.call("POST", f"/api/checkouts/{submit['checkouts'][0]['id']}/submit", "budi")
        retry = self.call("POST", "/api/tokens/redeem", "sari",
                          {"token": sari["token"]})
        self.assertEqual(retry["status"], "ACTIVE")

    def test_08_conflict_when_source_changed(self):
        checkout = self.checkout("budi")
        # simulasikan doc control mengubah file otoritatif saat sesi berjalan
        self.source("finance/laporan-bulanan.xlsx").write_text(
            "Versi baru dari doc control\n", encoding="utf-8")
        self.work(checkout["work_path"]).write_text("Hasil edit user\n", encoding="utf-8")

        conflict = self.call("POST", f"/api/checkouts/{checkout['id']}/submit",
                             "budi", {}, expect=409)
        self.assertEqual(conflict["error"], "conflict")
        self.assertTrue(Path(conflict["conflict_copy"]).is_file())
        self.assertEqual(self.source("finance/laporan-bulanan.xlsx")
                         .read_text(encoding="utf-8"), "Versi baru dari doc control\n")
        self.assertEqual(self.doc("DC-FIN-002")["status"], "AVAILABLE")

    def test_09_submit_after_expiry_rejected(self):
        checkout = self.checkout("budi")
        self.backdate(checkout["id"])
        self.work(checkout["work_path"]).write_text("edit terlambat\n", encoding="utf-8")

        expired = self.call("POST", f"/api/checkouts/{checkout['id']}/submit",
                            "budi", {}, expect=410)
        self.assertEqual(expired["error"], "checkout_expired")
        self.assertNotIn(b"edit terlambat",
                         self.source("finance/laporan-bulanan.xlsx").read_bytes())
        self.assertEqual(self.doc("DC-FIN-002")["status"], "AVAILABLE")

        # permintaan baru tetap bisa jalan
        again = self.checkout("budi")
        self.assertEqual(again["status"], "ACTIVE")

    def test_10_expire_endpoint(self):
        checkout = self.checkout("budi")
        self.backdate(checkout["id"])
        denied = self.call("POST", "/api/maintenance/expire", "dewi", {}, expect=403)
        self.assertEqual(denied["error"], "forbidden")
        result = self.call("POST", "/api/maintenance/expire", "it", {})
        self.assertEqual(len(result["expired"]), 1)
        self.assertEqual(self.doc("DC-FIN-002")["status"], "AVAILABLE")

    def test_11_concurrent_redeem_has_one_winner(self):
        self.set_department("sari", "FIN")  # satu dokumen, dua pegawai
        _, budi = self.ask_and_approve("budi")
        _, sari = self.ask_and_approve("sari")
        results = {}
        barrier = threading.Barrier(2)

        def worker(name, token):
            barrier.wait()
            results[name] = self.http("POST", "/api/tokens/redeem", name,
                                      {"token": token})

        threads = [threading.Thread(target=worker, args=("budi", budi["token"])),
                   threading.Thread(target=worker, args=("sari", sari["token"]))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        statuses = sorted(status for status, _ in results.values())
        self.assertEqual(statuses, [200, 409], results)
        loser = next(payload for status, payload in results.values() if status == 409)
        self.assertEqual(loser["error"], "document_locked")
        checkouts = self.call("GET", "/api/checkouts?scope=active", "dewi")["checkouts"]
        self.assertEqual(len(checkouts), 1)

    def test_12_owner_only(self):
        checkout = self.checkout("budi")
        denied = self.call("POST", f"/api/checkouts/{checkout['id']}/submit",
                           "sari", {}, expect=403)
        self.assertEqual(denied["error"], "forbidden")

    def test_13_unknown_actor(self):
        denied = self.call("GET", "/api/documents", expect=401)
        self.assertEqual(denied["error"], "unauthenticated")
        denied = self.call("GET", "/api/documents", "pengguna_asing", expect=401)
        self.assertEqual(denied["error"], "unauthenticated")

    def test_14_ui_per_peran_dan_aset(self):
        pages = [
            ("/", "Mengalihkan"),
            ("/user", "Ruang pegawai"),
            ("/user/", "Ruang pegawai"),
            ("/doc-control", "Meja Dokumen Control"),
            ("/administrator", "Administrator (IT)"),
        ]
        for path, marker in pages:
            status, content_type, body = self.page(path)
            self.assertEqual(status, 200, path)
            self.assertIn("text/html", content_type, path)
            self.assertIn(marker, body, path)

        status, _, admin = self.page("/administrator")
        self.assertIn("data-db-backup", admin)
        self.assertIn("assets/theme.js?v=27", admin)

        status, content_type, body = self.page("/assets/app.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", content_type)
        self.assertIn(".badge", body)
        # Minifier Tailwind boleh membuang tanda kutip pada nilai atribut.
        self.assertTrue('html[data-theme=dark]' in body
                        or 'html[data-theme="dark"]' in body)

        status, content_type, _ = self.page("/assets/theme.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", content_type)

        status, content_type, _ = self.page("/assets/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", content_type)

        status, body = self.http("GET", "/assets/tidak-ada.css")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")

        status, _ = self.http("GET", "/assets/%2e%2e/index.html")
        self.assertEqual(status, 404)

    def test_15_endpoint_unduh_unggah_dihapus(self):
        checkout = self.checkout("budi")
        path = f"/api/checkouts/{checkout['id']}/file"

        status, body = self.http("GET", path, "budi")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")

        status, body = self.http("POST", path, "budi", {})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")

        # File kerja tetap ada di work area dan submit tetap berjalan.
        self.assertTrue(self.work(checkout["work_path"]).is_file())
        result = self.call("POST", f"/api/checkouts/{checkout['id']}/submit",
                           "budi", {})
        self.assertEqual(result["status"], "SUBMITTED")

    def test_16_config_work_area_smb(self):
        config = self.call("GET", "/api/config", "budi")
        self.assertIn("work_smb_base", config)
        self.assertIsNone(config["work_smb_base"])

        status, _ = self.http("GET", "/api/config")
        self.assertEqual(status, 401)

    def test_17_paket_helper_bisa_diunduh(self):
        # Installer hanya untuk pengguna yang sudah login.
        status, _ = self.http("GET", "/api/client/package")
        self.assertEqual(status, 401)
        status, headers, data = self.raw("/api/client/package", "it")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "application/zip")
        self.assertIn("attachment", headers.get("Content-Disposition", ""))

        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            self.assertIn("install-editgw.ps1", names)
            self.assertIn("open-editgw.ps1", names)
            self.assertIn("BACA-SAYA.txt", names)
            guide = archive.read("BACA-SAYA.txt").decode("utf-8")
            self.assertIn("-WorkArea", guide)

    def test_18_installer_satu_file(self):
        status, headers, data = self.raw("/api/client/setup.cmd", "it")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "application/octet-stream")
        self.assertIn("Pasang-EditGateway.cmd",
                      headers.get("Content-Disposition", ""))

        text = data.decode("ascii")
        self.assertTrue(text.startswith("@echo off"))
        self.assertIn("\r\n", text)
        # Server test tidak menyetel --smb-base, jadi installer menanyakannya.
        self.assertIn('set "EDITGW_WORK="', text)
        self.assertIn("set /p", text)

        # Payload base64 di dalam .cmd harus sama persis dengan zip helper.
        body = text.split('> "%EDITGW_B64%" (')[1].split("\r\n)")[0]
        decoded = base64.b64decode("".join(line[5:] for line in body.split("\r\n")))
        with zipfile.ZipFile(io.BytesIO(decoded)) as archive:
            self.assertIn("install-editgw.ps1", archive.namelist())
            self.assertIn("open-editgw.ps1", archive.namelist())

    def test_19_path_share_diatur_dari_halaman_it(self):
        # Hanya ADMIN/IT yang boleh mengubah path share.
        status, _ = self.http("POST", "/api/settings", "dewi",
                              {"work_smb_base": "\\\\NAS\\WORK-AREA"})
        self.assertEqual(status, 403)

        # Bukan UNC dan bukan drive -> ditolak, bukan disimpan diam-diam.
        status, payload = self.http("POST", "/api/settings", "it",
                                    {"work_smb_base": "/mnt/work"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_path")

        # Trailing backslash dirapikan; dua path sekaligus tersimpan.
        saved = self.call("POST", "/api/settings", "it", {
            "doc_smb_base": "\\\\NAS\\DOC-CONTROL",
            "work_smb_base": "\\\\NAS\\WORK-AREA\\",
        })
        self.assertEqual(saved["settings"]["doc_smb_base"], "\\\\NAS\\DOC-CONTROL")
        self.assertEqual(saved["settings"]["work_smb_base"], "\\\\NAS\\WORK-AREA")

        # Path baru langsung dipakai UI pegawai dan installer.
        config = self.call("GET", "/api/config", "budi")
        self.assertEqual(config["doc_smb_base"], "\\\\NAS\\DOC-CONTROL")
        self.assertEqual(config["work_smb_base"], "\\\\NAS\\WORK-AREA")

        _, _, installer = self.raw("/api/client/setup.cmd", "it")
        text = installer.decode("ascii")
        self.assertIn('set "EDITGW_WORK=\\\\NAS\\WORK-AREA"', text)  # path tertanam

        # Dikosongkan -> kembali menanyakan path, config jadi null.
        self.call("POST", "/api/settings", "it", {"work_smb_base": ""})
        self.assertIsNone(self.call("GET", "/api/config", "budi")["work_smb_base"])


    def test_19b_folder_server_diatur_dari_halaman_it(self):
        # Hanya ADMIN/IT yang boleh melihat & mengubah folder fisik server.
        status, _ = self.http("GET", "/api/settings", "budi")
        self.assertEqual(status, 403)
        status, _ = self.http("POST", "/api/settings", "dewi",
                              {"doc_root": str(self.tmp)})
        self.assertEqual(status, 403)

        # Path relatif dan folder yang belum ada ditolak, bukan dibuat diam-diam.
        status, payload = self.http("POST", "/api/settings", "it",
                                    {"doc_root": "shares/DOC-CONTROL"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_path")
        status, payload = self.http("POST", "/api/settings", "it",
                                    {"doc_root": str(self.tmp / "tidak-ada")})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "path_not_found")

        # Folder baru (mis. mount NAS produksi) langsung dipakai tanpa restart.
        new_doc = self.tmp / "nas" / "DOC-CONTROL"
        new_work = self.tmp / "nas" / "WORK-AREA"
        new_doc.mkdir(parents=True)
        new_work.mkdir(parents=True)
        saved = self.call("POST", "/api/settings", "it", {
            "doc_root": str(new_doc),
            "work_root": str(new_work),
        })
        self.assertEqual(saved["paths"]["doc_root"], str(new_doc.resolve()))
        self.assertEqual(saved["paths"]["work_root"], str(new_work.resolve()))
        self.assertEqual(self.gw.storage.doc_root, new_doc.resolve())
        self.assertEqual(self.gw.storage.work_root, new_work.resolve())

        current = self.call("GET", "/api/settings", "it")
        self.assertEqual(current["settings"]["doc_root"], str(new_doc.resolve()))
        self.assertEqual(current["paths"]["work_root"], str(new_work.resolve()))

        # Folder kerja di dalam folder dokumen akan bercampur -> ditolak.
        nested = new_doc / "WORK-AREA"
        nested.mkdir()
        status, payload = self.http("POST", "/api/settings", "it",
                                    {"work_root": str(nested)})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_path")

        # Saat gateway dijalankan ulang, folder tersimpan dipakai lagi.
        restarted = Gateway(
            Database(self.db_path),
            Storage(
                doc_root=self.tmp / "shares" / "DOC-CONTROL",
                work_root=self.tmp / "shares" / "WORK-AREA",
                versions_root=self.tmp / "internal" / "versions",
                conflicts_root=self.tmp / "internal" / "conflicts",
                archive_root=self.tmp / "internal" / "archive",
            ),
            token_ttl_hours=24,
        )
        applied, missing = restarted.apply_saved_roots()
        self.assertEqual(applied["doc_root"], str(new_doc.resolve()))
        self.assertEqual(missing, [])
        self.assertEqual(restarted.storage.work_root, new_work.resolve())

    def test_19c_pemilih_folder_server(self):
        # Isi filesystem server hanya boleh dilihat ADMIN.
        status, _ = self.http("GET", "/api/settings/browse", "budi")
        self.assertEqual(status, 403)
        status, _ = self.http("GET", "/api/settings/browse", "dewi")
        self.assertEqual(status, 403)

        # Path relatif dan folder yang tidak ada ditolak dengan pesan jelas.
        status, payload = self.http("GET", "/api/settings/browse?path=volume1", "it")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_path")
        missing = urllib.parse.quote(str(self.tmp / "tidak-ada"))
        status, payload = self.http(
            "GET", f"/api/settings/browse?path={missing}", "it")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "path_not_found")

        # Hanya folder yang tampil (tanpa file dan folder tersembunyi), urut nama.
        base = self.tmp / "pilih"
        (base / "WORK-AREA").mkdir(parents=True)
        (base / "DOC-CONTROL").mkdir()
        (base / ".cache").mkdir()
        (base / "catatan.txt").write_text("x", encoding="utf-8")
        listed = self.call(
            "GET", f"/api/settings/browse?path={urllib.parse.quote(str(base))}", "it")
        self.assertEqual(listed["path"], str(base.resolve()))
        self.assertEqual(listed["parent"], str(base.resolve().parent))
        self.assertTrue(listed["writable"])
        self.assertTrue(listed["readable"])
        self.assertFalse(listed["truncated"])
        self.assertEqual([item["name"] for item in listed["entries"]],
                         ["DOC-CONTROL", "WORK-AREA"])
        self.assertEqual(listed["entries"][0]["path"],
                         str((base / "DOC-CONTROL").resolve()))
        self.assertTrue(listed["entries"][0]["writable"])
        self.assertTrue(listed["shortcuts"])

        # Tanpa parameter, pemilih mulai dari root server dan bisa dinavigasi.
        root_listed = self.call("GET", "/api/settings/browse", "it")
        self.assertTrue(Path(root_listed["path"]).is_absolute())
        self.assertIsNone(root_listed["parent"])
        self.assertIn("entries", root_listed)

    def test_20_dokumen_terbatas_per_departemen(self):
        budi_docs = self.call("GET", "/api/documents", "budi")["documents"]
        self.assertTrue(budi_docs)
        self.assertTrue(all(doc["department"] == "FIN" for doc in budi_docs))

        sari_docs = self.call("GET", "/api/documents", "sari")["documents"]
        self.assertTrue(sari_docs)
        self.assertTrue(all(doc["department"] == "OPS" for doc in sari_docs))

        # Dokumen departemen lain tidak bisa diajukan walau kode dokumennya diketahui.
        denied = self.call("POST", "/api/requests", "budi", {
            "doc_code": "DC-OPS-001", "reason": "coba lintas departemen",
            "duration_hours": 2}, expect=403)
        self.assertEqual(denied["error"], "forbidden")
        denied = self.call("POST", "/api/requests", "sari", {
            "doc_code": "DC-FIN-002", "reason": "coba lintas departemen",
            "duration_hours": 2}, expect=403)
        self.assertEqual(denied["error"], "forbidden")

        # Dokumen Control tetap bisa approve lintas departemen (bukan filter tampilan saja).
        request = self.call("POST", "/api/requests", "sari", {
            "doc_code": "DC-OPS-001", "reason": "revisi SOP", "duration_hours": 2})
        self.call("POST", f"/api/requests/{request['id']}/approve", "dewi", {})

        # Sesi yang masih berjalan juga ditutup untuk departemen baru:
        # pindahkan budi ke HR, submit ke dokumen FIN harus ditolak.
        checkout = self.checkout("budi")
        self.set_department("budi", "HR")
        blocked = self.call("POST", f"/api/checkouts/{checkout['id']}/submit",
                            "budi", {}, expect=403)
        self.assertEqual(blocked["error"], "forbidden")

    def test_21_ganti_password_sendiri(self):
        wrong = self.call("POST", "/api/me/password", "budi", {
            "current_password": "salah", "new_password": "rahasia123"}, expect=401)
        self.assertEqual(wrong["error"], "invalid_credentials")

        short = self.call("POST", "/api/me/password", "budi", {
            "current_password": "password123", "new_password": "123"}, expect=400)
        self.assertEqual(short["error"], "invalid_password")

        same = self.call("POST", "/api/me/password", "budi", {
            "current_password": "password123", "new_password": "password123"}, expect=400)
        self.assertEqual(same["error"], "invalid_password")

        ok = self.call("POST", "/api/me/password", "budi", {
            "current_password": "password123", "new_password": "rahasia123"})
        self.assertTrue(ok["ok"])

        self.call("POST", "/api/login", None, {
            "username": "budi", "password": "password123"}, expect=401)
        login = self.call("POST", "/api/login", None, {
            "username": "budi", "password": "rahasia123"})
        self.assertTrue(login["token"])

        audit = self.call("GET", "/api/audit?limit=20", "dewi")["audit"]
        self.assertIn("user.password_changed", {row["action"] for row in audit})

    def test_22_admin_membuat_user_dengan_password_dan_departemen(self):
        # Password wajib: tidak ada lagi diam-diam memakai password default.
        missing_password = self.call("POST", "/api/users", "it", {
            "username": "rudi", "display_name": "Rudi", "role": "USER",
            "department": "HR"}, expect=400)
        self.assertEqual(missing_password["error"], "invalid_password")

        # USER wajib punya departemen supaya akses dokumennya jelas.
        missing_dept = self.call("POST", "/api/users", "it", {
            "username": "rudi", "display_name": "Rudi", "role": "USER",
            "password": "rahasia123"}, expect=400)
        self.assertEqual(missing_dept["error"], "invalid_department")

        created = self.call("POST", "/api/users", "it", {
            "username": "rudi", "display_name": "Rudi", "role": "USER",
            "department": "hr", "password": "rahasia123"})
        self.assertEqual(created["department"], "HR")
        self.assertNotIn("password_hash", created)

        docs = self.call("GET", "/api/documents", "rudi")["documents"]
        self.assertTrue(docs)
        self.assertTrue(all(doc["department"] == "HR" for doc in docs))

        login = self.call("POST", "/api/login", None, {
            "username": "rudi", "password": "rahasia123"})
        self.assertTrue(login["token"])

        # Dokumen Control/IT tidak terikat departemen.
        dc = self.call("POST", "/api/users", "it", {
            "username": "dc2", "display_name": "DC Dua", "role": "DOC_CONTROL",
            "password": "rahasia123"})
        self.assertEqual(dc["department"], "")


    def test_23_kelola_departemen(self):
        depts = self.call("GET", "/api/departments?include_inactive=1", "it")["departments"]
        self.assertTrue({"FIN", "OPS", "HR"} <= {d["code"] for d in depts})

        self.call("POST", "/api/departments", "dewi",
                  {"code": "LEG", "name": "Legal"}, expect=403)

        created = self.call("POST", "/api/departments", "it",
                            {"code": "leg", "name": "Legal"})
        self.assertEqual(created["code"], "LEG")

        duplicate = self.call("POST", "/api/departments", "it",
                              {"code": "LEG", "name": "Legal 2"}, expect=409)
        self.assertEqual(duplicate["error"], "duplicate_department")

        self.call("POST", "/api/users", "it", {
            "username": "legal1", "display_name": "Legal Satu", "role": "USER",
            "department": "LEG", "password": "rahasia123"})

        # Ganti kode departemen -> referensi pengguna ikut berubah.
        updated = self.call(
            "POST", f"/api/departments/{created['id']}/update", "it",
            {"code": "LAW", "name": "Legal & Compliance"})
        self.assertEqual(updated["code"], "LAW")
        users = self.call("GET", "/api/users", "it")["users"]
        legal = next(user for user in users if user["username"] == "legal1")
        self.assertEqual(legal["department"], "LAW")

        # Tidak bisa dinonaktifkan selama masih dipakai.
        in_use = self.call(
            "POST", f"/api/departments/{created['id']}/update", "it",
            {"active": False}, expect=409)
        self.assertEqual(in_use["error"], "department_in_use")

        unknown = self.call("POST", "/api/users", "it", {
            "username": "tanpa_dept", "display_name": "Tanpa Dept",
            "role": "USER", "department": "ZZZ", "password": "rahasia123"},
            expect=400)
        self.assertEqual(unknown["error"], "invalid_department")

    def test_24_kelola_file_penjelajah(self):
        root = self.storage.doc_root

        created = self.call("POST", "/api/doc-folders", "dewi", {"path": "arsip"})
        self.assertEqual(created["path"], "arsip")
        self.assertTrue((root / "arsip").is_dir())
        self.call("POST", "/api/doc-folders", "dewi", {"path": "arsip"}, expect=409)
        self.call("POST", "/api/doc-folders", "dewi", {"path": "../evil"}, expect=400)

        # Pindah file -> path di database ikut berubah.
        moved = self.call("POST", "/api/doc-files/move", "dewi", {
            "path": "finance/laporan-bulanan.xlsx", "target_folder": "arsip"})
        self.assertEqual(moved["path"], "arsip/laporan-bulanan.xlsx")
        self.assertTrue((root / "arsip/laporan-bulanan.xlsx").is_file())

        conn = sqlite3.connect(self.db_path)
        try:
            nas_path = conn.execute(
                "SELECT nas_path FROM documents WHERE doc_code = 'DC-FIN-002'"
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(nas_path, "arsip/laporan-bulanan.xlsx")

        renamed = self.call("POST", "/api/doc-files/rename", "dewi", {
            "path": "arsip/laporan-bulanan.xlsx", "new_name": "laporan-2026.xlsx"})
        self.assertEqual(renamed["path"], "arsip/laporan-2026.xlsx")

        folder = self.call("POST", "/api/doc-folders/rename", "dewi", {
            "path": "arsip", "new_name": "arsip-lama"})
        self.assertEqual(folder["path"], "arsip-lama")
        self.assertTrue((root / "arsip-lama/laporan-2026.xlsx").is_file())

        conn = sqlite3.connect(self.db_path)
        try:
            nas_path = conn.execute(
                "SELECT nas_path FROM documents WHERE doc_code = 'DC-FIN-002'"
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(nas_path, "arsip-lama/laporan-2026.xlsx")

        # Dokumen tetap muncul untuk pegawai FIN walau path berubah.
        docs = self.call("GET", "/api/documents", "budi")["documents"]
        self.assertIn("DC-FIN-002", {doc["doc_code"] for doc in docs})

        # Dokumen yang sedang diedit tidak boleh dipindah.
        self.checkout("budi")
        locked = self.call("POST", "/api/doc-files/move", "dewi", {
            "path": "arsip-lama/laporan-2026.xlsx", "target_folder": ""}, expect=409)
        self.assertEqual(locked["error"], "document_locked")

        # Buka file: hanya Dokumen Control/IT, dan path traversal ditolak.
        status, headers, body = self.raw(
            "/api/doc-file?path=" + urllib.parse.quote("arsip-lama/laporan-2026.xlsx"),
            "dewi")
        self.assertEqual(status, 200)
        self.assertEqual(body, (root / "arsip-lama/laporan-2026.xlsx").read_bytes())
        self.assertIn("attachment", headers.get("Content-Disposition", ""))

        status, headers, _ = self.raw(
            "/api/doc-file?path=" + urllib.parse.quote("hr/form-pengajuan-cuti.pdf"),
            "it")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "application/pdf")
        self.assertIn("inline", headers.get("Content-Disposition", ""))

        self.call("GET", "/api/doc-file?path=hr/form-pengajuan-cuti.pdf",
                  "budi", expect=403)
        self.call("GET", "/api/doc-file?path=../gateway.db", "dewi", expect=400)

    def test_25_upload_dipindai_bersih(self):
        self.use_fake_scanner(0, "OK")
        created = self.upload_document()
        self.assertEqual(created["scan"]["status"], "CLEAN")
        self.assertEqual(created["scan"]["engine"], "clamscan")
        self.assertTrue(created["scan"]["scanned_at"])

        pending = self.call("GET", "/api/new-documents?scope=pending", "dewi")["requests"]
        self.assertEqual(pending[0]["scan"]["status"], "CLEAN")

        # Dokumen baru tetap bisa disetujui setelah lolos pemindaian.
        approved = self.call(
            "POST", f"/api/new-documents/{created['id']}/approve", "dewi",
            {"department": "FIN"})
        self.assertEqual(approved["status"], "APPROVED")
        self.assertTrue((self.storage.doc_root / approved["nas_path"]).is_file())

    def test_30_sync_membuat_departemen_dari_folder_nas(self):
        # Struktur asli NAS: <DEPARTEMEN>/<JENIS DOKUMEN>/file.
        target = self.storage.doc_root / "PRODUKSI" / "2. LAPORAN"
        target.mkdir(parents=True)
        (target / "berita-acara.docx").write_bytes(b"isi berita acara")
        (target / "~$draf.docx").write_bytes(b"file kunci office")

        result = self.call("POST", "/api/documents/sync", "dewi")
        self.assertIn("PRODUKSI", [d["code"] for d in result["departments"]])

        depts = {d["code"]: d for d in self.call(
            "GET", "/api/departments?include_inactive=1", "it")["departments"]}
        self.assertEqual(depts["PRODUKSI"]["name"], "PRODUKSI")
        self.assertEqual(depts["PRODUKSI"]["folder"], "PRODUKSI")

        docs = self.call("GET", "/api/documents", "dewi")["documents"]
        synced = [d for d in docs if d["title"] == "berita-acara"]
        self.assertEqual(len(synced), 1)
        self.assertEqual(synced[0]["department"], "PRODUKSI")
        self.assertNotIn("draf", [d["title"] for d in docs])

        # Pegawai departemen lain tidak ikut melihat dokumen itu.
        others = [d["doc_code"] for d in
                  self.call("GET", "/api/documents", "budi")["documents"]]
        self.assertNotIn(synced[0]["doc_code"], others)

        # Sinkron kedua tidak mendaftarkan ulang file yang sama.
        again = self.call("POST", "/api/documents/sync", "dewi")
        self.assertEqual(again["added"], 0)

    def test_33_pratinjau_nama_file_non_ascii(self):
        # Nama dokumen asli sering memakai karakter di luar Latin-1 (mis. “–”).
        # Header Content-Disposition dulu gagal dikirim untuk nama seperti ini,
        # sehingga pratinjau DOCX/XLSX berakhir 500 walau PDF (nama ASCII) jalan.
        cases = [
            ("sop/sop-operasional-gudang.docx", "SOP – Gudang (revisi).docx",
             "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ("finance/laporan-bulanan.xlsx", "Rekap — Q1.xlsx",
             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        ]
        for origin, name, content_type in cases:
            target = self.storage.doc_root / "sop" / name if origin.startswith("sop/")\
                else self.storage.doc_root / "finance" / name
            target.write_bytes((self.storage.doc_root / origin).read_bytes())
            synced = self.call("POST", "/api/documents/sync", "dewi")
            code = next(item["doc_code"] for item in synced["documents"]
                        if item["nas_path"].endswith(name))

            status, headers, body = self.raw(
                f"/api/documents/{code}/preview", "dewi")
            self.assertEqual(status, 200, name)
            self.assertEqual(headers.get_content_type(), content_type, name)
            disposition = headers.get("Content-Disposition", "")
            self.assertIn("filename*=UTF-8''", disposition, name)
            self.assertEqual(body, target.read_bytes(), name)

            # Tombol Buka (attachment) memakai header yang sama, jadi ikut aman.
            status, headers, body = self.raw(
                "/api/doc-file?path=" + urllib.parse.quote(
                    str(target.relative_to(self.storage.doc_root))), "dewi")
            self.assertEqual(status, 200, name)
            self.assertEqual(body, target.read_bytes(), name)

    def test_32_tree_folder_mengikuti_struktur_nas(self):
        # Folder jenis dokumen dan file yang belum terdaftar, seperti di NAS.
        target = self.storage.doc_root / "finance" / "2. LAPORAN"
        target.mkdir(parents=True, exist_ok=True)
        (target / "rekap-baru.xlsx").write_bytes(b"isi")
        (target / "~$rekap-baru.xlsx").write_bytes(b"file kunci office")
        (self.storage.doc_root / "finance" / ".hidden").write_bytes(b"x")

        # Pegawai: rantai folder DOC-CONTROL -> folder departemen -> subfolder,
        # jadi namanya folder tetap tampil walau isinya langsung file.
        employee = self.call("GET", "/api/document-tree", "budi")
        self.assertEqual(employee["department"], "FIN")
        self.assertEqual(employee["name"], "DOC-CONTROL")
        self.assertEqual([item["name"] for item in employee["children"]],
                         ["finance"])
        self.assertEqual(employee["children"][0]["path"], "finance")

        names = [item["name"] for item in employee["children"][0]["children"]]
        self.assertIn("2. LAPORAN", names)
        self.assertNotIn(".hidden", names)

        folder = next(item for item in employee["children"][0]["children"]
                      if item["type"] == "folder")
        files = {item["name"]: item for item in folder["children"]}
        self.assertIn("rekap-baru.xlsx", files)
        self.assertNotIn("~$rekap-baru.xlsx", files)
        self.assertNotIn("doc_code", files["rekap-baru.xlsx"])

        # Dokumen terdaftar tetap membawa kode + status untuk tombol aksi.
        self.assertTrue(any(item.get("doc_code") == "DC-FIN-002"
                            for item in employee["children"][0]["children"]))
        self.assertNotIn("form-pengajuan-cuti", json.dumps(employee))

        # Dokumen Control melihat seluruh root, termasuk departemen lain.
        full = self.call("GET", "/api/document-tree", "dewi")
        self.assertIn("hr", [item["name"] for item in full["children"]])

    def test_34_file_metadata_synology_tidak_jadi_dokumen(self):
        # Synology menyimpan metadata sebagai alternate data stream, dan saat
        # share dibaca lewat SMB stream itu muncul sebagai file terpisah
        # ("laporan.xlsx@SynoEAStream") di samping file aslinya. Folder
        # "@eaDir" berisi thumbnail. Dulu keduanya ikut tersinkron, sehingga
        # sesi edit menyalin file metadata dan "Buka file" di Word/Excel gagal.
        target = self.storage.doc_root / "finance" / "2. LAPORAN"
        target.mkdir(parents=True, exist_ok=True)
        name = "FR-FIN-007 Form Pengajuan Budget.xlsx"
        relative = "finance/2. LAPORAN/" + name
        (target / (name + "@SynoEAStream")).write_bytes(b"metadata nas")
        thumbs = target / "@eaDir"
        thumbs.mkdir()
        (thumbs / "SYNOPHOTO_THUMB.jpg").write_bytes(b"thumb")

        # Baris lama yang terlanjur terdaftar dari file metadata.
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO documents (doc_code, title, department, nas_path,"
                " current_hash, status, created_at)"
                " VALUES ('DC-FIN-777', ?, 'FIN', ?, 'hash-lama',"
                " 'AVAILABLE', ?)",
                (Path(name).stem, relative + "@SynoEAStream",
                 clock.iso(self.gw.now())))

        # Tanpa file aslinya, stream tidak didaftarkan sebagai dokumen baru.
        synced = self.call("POST", "/api/documents/sync", "dewi")
        self.assertFalse(any("@SynoEAStream" in d["nas_path"]
                             for d in synced["documents"]))
        self.assertFalse(any("@eaDir" in d["nas_path"]
                             for d in synced["documents"]))

        # Begitu file aslinya ada, daftar dokumen langsung memindahkan baris
        # lama ke file itu; admin tidak perlu menekan Sinkronkan lagi.
        (target / name).write_bytes(b"isi workbook asli")
        docs = [d for d in self.call("GET", "/api/documents", "dewi")["documents"]
                if d["title"] == Path(name).stem]
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["doc_code"], "DC-FIN-777")
        with sqlite3.connect(self.db_path) as conn:
            repaired = conn.execute(
                "SELECT nas_path FROM documents WHERE doc_code = 'DC-FIN-777'"
            ).fetchone()[0]
        self.assertEqual(repaired, relative)

        # Path yang dipakai sesi edit dan tampilan folder bersih dari stream,
        # termasuk bila path lama (berakhiran stream) masih dipakai pemanggil.
        status, _, body = self.raw(
            "/api/doc-file?path=" + urllib.parse.quote(relative), "dewi")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"isi workbook asli")
        status, _, body = self.raw(
            "/api/doc-file?path=" + urllib.parse.quote(
                relative + "@SynoEAStream"), "dewi")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"isi workbook asli")

        # Sesi edit tidak boleh menyalin file metadata: nama di work area bersih.
        checkout = self.checkout("budi", "DC-FIN-777", hours=2)
        self.assertFalse(checkout["work_path"].endswith("@SynoEAStream"))
        self.assertTrue(checkout["work_path"].endswith(name))
        tree = json.dumps(self.call("GET", "/api/document-tree", "dewi"))
        self.assertNotIn("@SynoEAStream", tree)
        self.assertNotIn("@eaDir", tree)

    def test_35_tree_tetap_tampil_saat_folder_departemen_basi(self):
        # Kolom folder departemen bisa menunjuk nama lama setelah folder di NAS
        # diganti namanya. Tampilan folder tetap harus menampilkan struktur
        # departemen (folder), bukan kosong atau langsung menumpuk file.
        target = self.storage.doc_root / "finance" / "2. LAPORAN"
        target.mkdir(parents=True, exist_ok=True)
        (target / "rekap.xlsx").write_bytes(b"isi")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE departments SET folder = 'FINANCE-LAMA'"
                         " WHERE code = 'FIN'")

        tree = self.call("GET", "/api/document-tree", "budi")
        self.assertEqual([item["name"] for item in tree["children"]],
                         ["finance"])
        self.assertIn("2. LAPORAN",
                      [item["name"] for item in tree["children"][0]["children"]])

    def test_36_variasi_nama_metadata_synology_tetap_disembunyikan(self):
        # Nama stream tidak selalu rapi: klien SMB bisa menambah "@" kedua,
        # spasi di ujung, atau menampilkan file metadata tanpa nama asli. Semua
        # variasi itu tetap bukan dokumen dan tidak boleh tampil di folder.
        folder = self.storage.doc_root / "finance" / "2. LAPORAN"
        folder.mkdir(parents=True, exist_ok=True)
        real_name = "Rekap Budget.xlsx"
        (folder / real_name).write_bytes(b"isi workbook")
        for variant in (real_name + "@@SynoEAStream",
                        real_name + "@SynoEAStream ",
                        "@SynoEAStream",
                        "@Recycle",
                        "desktop.ini"):
            (folder / variant).write_bytes(b"metadata")
        (self.storage.doc_root / "#recycle").mkdir(exist_ok=True)

        tree = json.dumps(self.call("GET", "/api/document-tree", "dewi"))
        self.assertNotIn("SynoEAStream", tree)
        self.assertNotIn("@Recycle", tree)
        self.assertNotIn("#recycle", tree)
        self.assertNotIn("desktop.ini", tree)
        self.assertIn(real_name, tree)

        folders = self.call("GET", "/api/document-folders", "dewi")["folders"]
        self.assertIn("finance", folders)
        self.assertNotIn("#recycle", folders)

        # Baris lama yang judulnya masih memuat akhiran stream ikut dibersihkan
        # tanpa menunggu Sinkronkan.
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO documents (doc_code, title, department, nas_path,"
                " current_hash, status, created_at)"
                " VALUES ('DC-FIN-778', 'Rekap Budget@@SynoEAStream', 'FIN',"
                " ?, 'hash-lama', 'AVAILABLE', ?)",
                ("finance/2. LAPORAN/" + real_name, clock.iso(self.gw.now())))
        docs = self.call("GET", "/api/documents", "dewi")["documents"]
        row = next(d for d in docs if d["doc_code"] == "DC-FIN-778")
        self.assertEqual(row["title"], "Rekap Budget")

    def test_31_upload_masuk_folder_departemen_dan_jenis(self):
        self.use_fake_scanner(0)
        created = self.upload_document()
        approved = self.call(
            "POST", f"/api/new-documents/{created['id']}/approve", "dewi",
            {"department": "FIN"})
        # Folder departemen "finance" sudah ada di DOC-CONTROL (dicocokkan ke
        # nama departemen Finance) dan diberi subfolder jenis dokumen.
        self.assertTrue(approved["nas_path"].startswith("finance/"))
        self.assertEqual(approved["nas_path"].count("/"), 2)
        self.assertTrue((self.storage.doc_root / approved["nas_path"]).is_file())

        dept = next(d for d in self.call(
            "GET", "/api/departments?include_inactive=1", "it")["departments"]
            if d["code"] == "FIN")
        self.assertEqual(dept["folder"], "finance")

        # Unggahan berikutnya memakai folder jenis dokumen yang sama dan tidak
        # menimpa file dengan nama yang sama.
        second = self.upload_document()
        again = self.call(
            "POST", f"/api/new-documents/{second['id']}/approve", "dewi",
            {"department": "FIN"})
        self.assertNotEqual(again["nas_path"], approved["nas_path"])
        self.assertEqual(again["nas_path"].rsplit("/", 1)[0],
                         approved["nas_path"].rsplit("/", 1)[0])
        self.assertTrue((self.storage.doc_root / again["nas_path"]).is_file())

    def test_36_badge_dan_riwayat_upload(self):
        """Upload baru masuk riwayat + badge Baru/Diedit hilang setelah 1 hari."""
        self.use_fake_scanner(0)
        created = self.upload_document()

        # Riwayat pegawai: upload PENDING langsung terlihat (kind=upload).
        mine = self.call("GET", "/api/requests?scope=mine", "budi")["requests"]
        up = next(r for r in mine if r.get("kind") == "upload"
                  and r["id"] == created["id"])
        self.assertEqual(up["status"], "PENDING")
        self.assertEqual(up["filename"], "sop-baru.txt")
        self.assertTrue(up["is_new"])

        # Riwayat DC (scope=all) juga memuat upload yang sama.
        all_rows = self.call("GET", "/api/requests?scope=all", "dewi")["requests"]
        self.assertTrue(any(r.get("kind") == "upload" and r["id"] == created["id"]
                            for r in all_rows))
        # scope=pending (antrean edit) tidak ikut berubah.
        pend = self.call("GET", "/api/requests?scope=pending", "dewi")["requests"]
        self.assertTrue(all(r.get("kind") != "upload" for r in pend))

        approved = self.call(
            "POST", f"/api/new-documents/{created['id']}/approve", "dewi",
            {"department": "FIN"})
        doc_code = approved["doc_code"]
        doc = self.doc(doc_code, "budi")
        self.assertTrue(doc["is_new"], doc)
        self.assertFalse(doc["is_recently_edited"], doc)
        self.assertEqual(doc["created_at"], doc["updated_at"])

        # Dokumen lama (seed) yang dibuat > 24 jam tidak berbadge.
        old = self.doc("DC-FIN-002", "budi")
        conn = sqlite3.connect(self.db_path)
        try:
            past = clock.iso(clock.utcnow() - timedelta(days=3))
            conn.execute("UPDATE documents SET created_at = ?, updated_at = ?"
                         " WHERE doc_code = 'DC-FIN-002'", (past, past))
            conn.commit()
        finally:
            conn.close()
        old = self.doc("DC-FIN-002", "budi")
        self.assertFalse(old["is_new"])
        self.assertFalse(old["is_recently_edited"])

        # Edit + submit: badge Diedit muncul, bukan Baru.
        checkout = self.checkout("budi", "DC-FIN-002")
        (self.work(checkout["work_path"])).write_bytes(b"isi revisi badge")
        self.call("POST", f"/api/checkouts/{checkout['id']}/submit", "budi",
                  {"note": "revisi"})
        edited = self.doc("DC-FIN-002", "budi")
        self.assertFalse(edited["is_new"], edited)
        self.assertTrue(edited["is_recently_edited"], edited)

        # Document tree membawa flag yang sama untuk tampilan folder.
        tree = self.call("GET", "/api/document-tree", "budi")
        blob = json.dumps(tree)
        self.assertIn('"is_recently_edited": true', blob)
        self.assertIn('"is_new": true', blob)

        # Setelah 1 hari badge Diedit hilang; yang Baru dari upload juga hilang.
        past = clock.iso(clock.utcnow() - timedelta(hours=25))
        new_past = clock.iso(clock.utcnow() - timedelta(days=2))
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("UPDATE documents SET updated_at = ?"
                         " WHERE doc_code = 'DC-FIN-002'", (past,))
            conn.execute("UPDATE documents SET created_at = ?, updated_at = ?"
                         " WHERE doc_code = ?", (new_past, new_past, doc_code))
            conn.commit()
        finally:
            conn.close()
        self.assertFalse(self.doc("DC-FIN-002", "budi")["is_recently_edited"])
        self.assertFalse(self.doc(doc_code, "budi")["is_new"])

    def test_26_upload_terinfeksi_ditolak(self):
        self.use_fake_scanner(1, "Eicar-Test-Signature FOUND")
        blocked = self.upload_document(expect=422)
        self.assertEqual(blocked["error"], "virus_detected")
        self.assertEqual(blocked["scan"]["status"], "INFECTED")
        self.assertIn("Eicar", blocked["scan"]["detail"])

        # File terinfeksi dibuang dari staging dan tidak masuk antrean.
        self.assertEqual(list(self.storage.staging_root.iterdir()), [])
        pending = self.call("GET", "/api/new-documents?scope=pending", "dewi")["requests"]
        self.assertEqual(pending, [])
        self.assertIn("uploaddoc.blocked", self.audit_actions())

    def test_27_pemindai_tidak_tersedia(self):
        self.gw.scanner = AntivirusScanner(
            mode="clamscan", binary=str(self.tmp / "clamscan-tidak-ada"),
            required=True)
        down = self.upload_document(expect=503)
        self.assertEqual(down["error"], "antivirus_unavailable")
        self.assertEqual(down["scan"]["status"], "UNAVAILABLE")
        self.assertEqual(list(self.storage.staging_root.iterdir()), [])

        # Kalau IT mematikan mode wajib, unggahan tetap diterima tapi ditandai
        # belum terpindai supaya kelihatan di UI.
        self.gw.scanner.required = False
        created = self.upload_document()
        self.assertEqual(created["scan"]["status"], "UNAVAILABLE")

    def test_29_pratinjau_dokumen(self):
        # DC/IT: PDF tampil inline, isi persis file di DOC-CONTROL.
        status, headers, body = self.raw(
            "/api/documents/DC-HR-003/preview", "dewi")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "application/pdf")
        self.assertIn("inline", headers.get("Content-Disposition", ""))
        self.assertEqual(
            body, (self.storage.doc_root / "hr/form-pengajuan-cuti.pdf").read_bytes())

        # Format Office dikirim apa adanya (inline) untuk dirender browser
        # oleh mammoth.js (DOCX) dan SheetJS (XLSX/XLS).
        status, headers, body = self.raw(
            "/api/documents/DC-FIN-002/preview", "budi")
        self.assertEqual(status, 200)
        self.assertEqual(
            headers.get_content_type(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertIn("inline", headers.get("Content-Disposition", ""))
        self.assertEqual(
            body, (self.storage.doc_root / "finance/laporan-bulanan.xlsx").read_bytes())

        status, headers, _ = self.raw(
            "/api/documents/DC-OPS-001/preview", "dewi")
        self.assertEqual(status, 200)
        self.assertEqual(
            headers.get_content_type(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

        # Format lama (.doc) tetap ditolak sebagai 415, bukan dikirim mentah.
        legacy = self.storage.doc_root / "sop" / "format-lama.doc"
        legacy.write_bytes(b"\xd0\xcf\x11\xe0 format lama")
        unsupported = self.call(
            "GET", "/api/doc-preview?path=" + urllib.parse.quote("sop/format-lama.doc"),
            "dewi", expect=415)
        self.assertEqual(unsupported["error"], "preview_unsupported")

        # Pegawai: hanya dokumen departemennya sendiri.
        self.call("GET", "/api/documents/DC-OPS-001/preview", "budi", expect=403)
        self.call("GET", "/api/documents/DC-TIDAK-ADA/preview", "dewi", expect=404)

        # Penjelajah DC/IT bisa pratinjau file yang belum terdaftar di DB.
        status, headers, _ = self.raw(
            "/api/doc-preview?path=" + urllib.parse.quote("sop/catatan-rapat-mingguan.txt"),
            "dewi")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "text/plain")
        self.call("GET", "/api/doc-preview?path=sop/catatan-rapat-mingguan.txt",
                  "budi", expect=403)
        self.call("GET", "/api/doc-preview?path=../gateway.db", "dewi", expect=400)

        # Pratinjau unggahan baru: pemilik dan DC boleh, pegawai lain tidak.
        self.gw.scanner = AntivirusScanner(mode="off")
        created = self.upload_document(content=b"catatan rapat baru")
        status, headers, body = self.raw(
            f"/api/new-documents/{created['id']}/preview", "budi")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "text/plain")
        self.assertEqual(body, b"catatan rapat baru")
        self.call("GET", f"/api/new-documents/{created['id']}/preview",
                  "sari", expect=403)
        status, _, _ = self.raw(
            f"/api/new-documents/{created['id']}/preview", "dewi")
        self.assertEqual(status, 200)

        # Setelah disetujui, file staging pindah; pratinjau unggahan 404,
        # tetapi pratinjau dokumen resmi tetap jalan.
        approved = self.call(
            "POST", f"/api/new-documents/{created['id']}/approve", "dewi",
            {"department": "FIN"})
        self.call("GET", f"/api/new-documents/{created['id']}/preview",
                  "budi", expect=404)
        status, _, body = self.raw(
            f"/api/documents/{approved['doc_code']}/preview", "budi")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"catatan rapat baru")

    def test_28_init_instalasi_produksi(self):
        tmp = Path(tempfile.mkdtemp(prefix="editgw-init-"))
        try:
            db = Database(tmp / "gateway.db")
            storage = Storage(
                doc_root=tmp / "shares" / "DOC-CONTROL",
                work_root=tmp / "shares" / "WORK-AREA",
                versions_root=tmp / "internal" / "versions",
                conflicts_root=tmp / "internal" / "conflicts",
                archive_root=tmp / "internal" / "archive",
            )
            gateway = Gateway(db, storage, scanner=AntivirusScanner(mode="off"))
            os.environ["DOCGW_ADMIN_PASSWORD"] = "rahasia123"
            try:
                self.assertTrue(seed_module.initialize(gateway))
                # Penanda initialized_at: tidak membuat ulang akun yang dihapus.
                self.assertFalse(seed_module.initialize(gateway))
            finally:
                os.environ.pop("DOCGW_ADMIN_PASSWORD", None)

            self.assertEqual(gateway.list_documents("admin"), [])
            login = gateway.login("admin", "rahasia123")
            self.assertEqual(login["user"]["role"], "ADMIN")
            self.assertTrue(login["token"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


    # ------------------------------------------------- notifikasi & database
    def test_37_notifikasi_dalam_aplikasi(self):
        request = self.call("POST", "/api/requests", "budi", {
            "doc_code": "DC-FIN-002", "reason": "Revisi notifikasi",
            "duration_hours": 4})

        dewi = self.call("GET", "/api/notifications", "dewi")
        self.assertEqual(dewi["unread"], 1)
        self.assertIn("Pengajuan edit baru", dewi["notifications"][0]["title"])
        self.assertIn("Budi Santoso (FIN)", dewi["notifications"][0]["body"])

        # Pegawai belum menerima notifikasi sebelum disetujui.
        self.assertEqual(self.call("GET", "/api/notifications", "budi")["unread"], 0)
        self.call("POST", f"/api/requests/{request['id']}/approve", "dewi", {})

        budi = self.call("GET", "/api/notifications", "budi")
        self.assertEqual(budi["unread"], 1)
        self.assertIn("disetujui", budi["notifications"][0]["title"])
        notification_id = budi["notifications"][0]["id"]

        marked = self.call("POST", "/api/notifications/read", "budi",
                           {"ids": [notification_id]})
        self.assertEqual(marked["unread"], 0)
        self.assertIsNotNone(
            self.call("GET", "/api/notifications", "budi")["notifications"][0]["read_at"])

    def test_38_backup_dan_restore_database(self):
        self.call("POST", "/api/requests", "budi", {
            "doc_code": "DC-FIN-002", "reason": "Sebelum backup",
            "duration_hours": 4})
        status, headers, backup = self.raw("/api/db/backup", "it")
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        self.assertTrue(backup.startswith(b"SQLite format 3\x00"))

        # Ubah data setelah backup, lalu pulihkan snapshot tadi.
        self.call("POST", "/api/db/query", "it", {
            "sql": "UPDATE users SET display_name = 'Budi Setelah Backup'"
                   " WHERE username = 'budi'"})
        self.assertEqual(
            self.call("GET", "/api/me", "budi")["user"]["display_name"],
            "Budi Setelah Backup")

        restored = self.call("POST", "/api/db/restore", "it", {
            "filename": "cadangan.db",
            "content_base64": base64.b64encode(backup).decode("ascii"),
        })
        self.assertTrue(restored["ok"])
        self.assertTrue((self.tmp / "backups" / restored["safety_backup"]).is_file())
        self.assertEqual(
            self.call("GET", "/api/me", "budi")["user"]["display_name"],
            "Budi Santoso")
        self.assertIn("db.restore", self.audit_actions())

        invalid = self.call("POST", "/api/db/restore", "it", {
            "filename": "bukan.db",
            "content_base64": base64.b64encode(b"bukan sqlite").decode("ascii"),
        }, expect=400)
        self.assertEqual(invalid["error"], "invalid_backup")

    def test_39_query_crud_di_halaman_it(self):
        created = self.call("POST", "/api/db/query", "it", {
            "sql": "INSERT INTO settings (key, value, updated_at)"
                   " VALUES ('uji_crud', 'awal', '2026-01-01T00:00:00Z')"})
        self.assertEqual(created["affected"], 1)
        self.assertTrue(created["write"])

        read = self.call("POST", "/api/db/query", "it", {
            "sql": "SELECT value FROM settings WHERE key = 'uji_crud'"})
        self.assertEqual(read["rows"][0]["value"], "awal")

        updated = self.call("POST", "/api/db/query", "it", {
            "sql": "UPDATE settings SET value = 'baru' WHERE key = 'uji_crud'"})
        self.assertEqual(updated["affected"], 1)
        deleted = self.call("POST", "/api/db/query", "it", {
            "sql": "DELETE FROM settings WHERE key = 'uji_crud'"})
        self.assertEqual(deleted["affected"], 1)

        forbidden = self.call("POST", "/api/db/query", "it", {
            "sql": "DROP TABLE users"}, expect=400)
        self.assertEqual(forbidden["error"], "forbidden_query")

    def test_40_template_dan_impor_pengguna(self):
        status, headers, template = self.raw("/api/users/template", "it")
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        text = template.decode("utf-8-sig")
        self.assertTrue(text.startswith(
            "username,display_name,email,role,department,password"))
        self.assertIn("contoh.user", text)

        csv_text = (
            "username,display_name,email,role,department,password\n"
            "rina,Rina Marlina,rina@contoh.local,USER,FIN,rahasia123\n"
            "contoh.user,Contoh Pengguna,contoh@contoh.local,USER,FIN,password123\n"
            "budi,Budi Duplikat,budi@contoh.local,USER,FIN,rahasia123\n"
            "tono,Tono Salah,tono@contoh.local,USER,XX,rahasia123\n")
        result = self.call("POST", "/api/users/import", "it", {
            "content_base64": base64.b64encode(csv_text.encode("utf-8")).decode("ascii")})
        self.assertEqual([item["username"] for item in result["created"]], ["rina"])
        self.assertEqual([item["username"] for item in result["skipped"]],
                         ["contoh.user", "budi"])
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["username"], "tono")

        # Password dan departemen dari template langsung bisa dipakai login.
        login = self.call("POST", "/api/login", None,
                          {"username": "rina", "password": "rahasia123"})
        self.assertEqual(login["user"]["department"], "FIN")
        self.assertIn("USER_IMPORT", self.audit_actions())

        status, _, admin = self.page("/administrator")
        self.assertEqual(status, 200)
        self.assertIn("userTemplateBtn", admin)
        self.assertIn("userImportBtn", admin)

        invalid = self.call("POST", "/api/users/import", "budi", {
            "content_base64": base64.b64encode(csv_text.encode("utf-8")).decode("ascii")},
            expect=403)
        self.assertEqual(invalid["error"], "forbidden")


if __name__ == "__main__":
    unittest.main(verbosity=2)
