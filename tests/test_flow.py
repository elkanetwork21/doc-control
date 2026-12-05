"""Test end-to-end lewat HTTP (tanpa dependency eksternal).

Jalankan: python3 -m unittest discover -s tests -v
"""
import base64
import io
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway import clock, seed as seed_module  # noqa: E402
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

        self.server = create_server(self.gw, "127.0.0.1", 0)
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

    def ask_and_approve(self, actor, doc_code="DC-OPS-001", hours=4, ttl=24):
        request = self.call("POST", "/api/requests", actor, {
            "doc_code": doc_code, "reason": "Revisi POC", "duration_hours": hours})
        approved = self.call("POST", f"/api/requests/{request['id']}/approve",
                             "dewi", {"token_ttl_hours": ttl})
        return request, approved

    def checkout(self, actor, doc_code="DC-OPS-001", hours=4):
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

    def backdate(self, checkout_id, hours=1):
        conn = sqlite3.connect(self.db_path)
        try:
            past = clock.iso(clock.utcnow() - timedelta(hours=hours))
            conn.execute("UPDATE checkouts SET expires_at = ? WHERE id = ?",
                         (past, checkout_id))
            conn.commit()
        finally:
            conn.close()

    # --------------------------------------------------------------- tests
    def test_01_health_and_seed(self):
        self.assertEqual(self.call("GET", "/api/health"), {"ok": True})
        docs = self.call("GET", "/api/documents", "budi")["documents"]
        self.assertEqual(len(docs), 4)
        self.assertTrue(all(doc["status"] == "AVAILABLE" for doc in docs))

    def test_02_full_flow(self):
        before_hash = self.doc("DC-OPS-001")["hash"]
        request = self.call("POST", "/api/requests", "budi", {
            "doc_code": "DC-OPS-001", "reason": "Update prosedur", "duration_hours": 4})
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
                         self.source("sop/sop-operasional-gudang.docx").read_bytes())

        # user mengedit file di work area, bukan di DOC-CONTROL
        work_file.write_bytes(work_file.read_bytes() + b"\nRevisi POC.\n")

        submitted = self.call("POST", f"/api/checkouts/{checkout['id']}/submit",
                              "budi", {"note": "selesai"})
        self.assertEqual(submitted["status"], "SUBMITTED")
        self.assertIn(b"Revisi POC.",
                      self.source("sop/sop-operasional-gudang.docx").read_bytes())
        self.assertFalse(work_file.exists(), "work area harus dibersihkan setelah submit")

        doc = self.doc("DC-OPS-001")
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
        body = {"doc_code": "DC-HR-003", "reason": "Revisi", "duration_hours": 2}
        self.call("POST", "/api/requests", "budi", body)
        dupe = self.call("POST", "/api/requests", "budi", body, expect=409)
        self.assertEqual(dupe["error"], "duplicate_request")

    def test_07_only_one_checkout_per_document(self):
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
        self.source("sop/sop-operasional-gudang.docx").write_text(
            "Versi baru dari doc control\n", encoding="utf-8")
        self.work(checkout["work_path"]).write_text("Hasil edit user\n", encoding="utf-8")

        conflict = self.call("POST", f"/api/checkouts/{checkout['id']}/submit",
                             "budi", {}, expect=409)
        self.assertEqual(conflict["error"], "conflict")
        self.assertTrue(Path(conflict["conflict_copy"]).is_file())
        self.assertEqual(self.source("sop/sop-operasional-gudang.docx")
                         .read_text(encoding="utf-8"), "Versi baru dari doc control\n")
        self.assertEqual(self.doc("DC-OPS-001")["status"], "AVAILABLE")

    def test_09_submit_after_expiry_rejected(self):
        checkout = self.checkout("budi")
        self.backdate(checkout["id"])
        self.work(checkout["work_path"]).write_text("edit terlambat\n", encoding="utf-8")

        expired = self.call("POST", f"/api/checkouts/{checkout['id']}/submit",
                            "budi", {}, expect=410)
        self.assertEqual(expired["error"], "checkout_expired")
        self.assertNotIn(b"edit terlambat",
                         self.source("sop/sop-operasional-gudang.docx").read_bytes())
        self.assertEqual(self.doc("DC-OPS-001")["status"], "AVAILABLE")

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
        self.assertEqual(self.doc("DC-OPS-001")["status"], "AVAILABLE")

    def test_11_concurrent_redeem_has_one_winner(self):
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

        status, content_type, body = self.page("/assets/app.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", content_type)
        self.assertIn(".badge", body)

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
        url = f"http://127.0.0.1:{self.port}/api/client/package"
        with urllib.request.urlopen(url, timeout=15) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "application/zip")
            self.assertIn("attachment",
                          response.headers.get("Content-Disposition", ""))
            data = response.read()

        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            self.assertIn("install-editgw.ps1", names)
            self.assertIn("open-editgw.ps1", names)
            self.assertIn("BACA-SAYA.txt", names)
            guide = archive.read("BACA-SAYA.txt").decode("utf-8")
            self.assertIn("-WorkArea", guide)

    def test_18_installer_satu_file(self):
        url = f"http://127.0.0.1:{self.port}/api/client/setup.cmd"
        with urllib.request.urlopen(url, timeout=15) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(),
                             "application/octet-stream")
            self.assertIn("Pasang-EditGateway.cmd",
                          response.headers.get("Content-Disposition", ""))
            data = response.read()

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

        url = f"http://127.0.0.1:{self.port}/api/client/setup.cmd"
        with urllib.request.urlopen(url, timeout=15) as response:
            text = response.read().decode("ascii")
        self.assertIn('set "EDITGW_WORK=\\\\NAS\\WORK-AREA"', text)  # path tertanam

        # Dikosongkan -> kembali menanyakan path, config jadi null.
        self.call("POST", "/api/settings", "it", {"work_smb_base": ""})
        self.assertIsNone(self.call("GET", "/api/config", "budi")["work_smb_base"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
