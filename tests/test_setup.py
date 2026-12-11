"""Test wizard penyiapan awal (instalasi pertama di NAS)."""
import json
import shutil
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


def _gateway(tmp, name="gateway.db"):
    db = Database(tmp / name)
    storage = Storage(
        doc_root=tmp / "shares" / "DOC-CONTROL",
        work_root=tmp / "shares" / "WORK-AREA",
        versions_root=tmp / "internal" / "versions",
        conflicts_root=tmp / "internal" / "conflicts",
        archive_root=tmp / "internal" / "archive",
    )
    return Gateway(db, storage, token_ttl_hours=24)


class SetupCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="editgw-setup-"))
        self.gw = _gateway(self.tmp)
        self.server = create_server(self.gw, "127.0.0.1", 0,
                                    trust_actor_header=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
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
        self.assertEqual(status, expect, f"{method} {path} -> {status}: {payload}")
        return payload

    def test_01_status_awal_dan_halaman_setup(self):
        status = self.call("GET", "/api/setup/status")
        self.assertFalse(status["initialized"])
        self.assertEqual(status["suggested_username"], "admin")
        self.assertGreaterEqual(status["min_password_length"], 6)
        keys = {check["key"] for check in status["checks"]}
        self.assertEqual(keys, {"database", "doc_root", "work_root", "antivirus"})
        self.assertEqual(
            next(c for c in status["checks"] if c["key"] == "database")["status"],
            "ok")

        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/setup", timeout=15) as response:
            self.assertEqual(response.status, 200)
            page = response.read().decode("utf-8")
        self.assertIn("Penyiapan awal", page)
        self.assertIn("setup.js", page)

    def test_02_validasi_input(self):
        base = {"username": "admin", "display_name": "Administrator",
                "password": "rahasia123"}
        status, payload = self.http("POST", "/api/setup", body={
            **base, "password": "123"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_password")

        status, payload = self.http("POST", "/api/setup", body={
            **base, "username": "Admin!"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_username")

        status, payload = self.http("POST", "/api/setup", body={
            **base, "work_smb_base": "/mnt/share"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_path")

        self.assertFalse(self.call("GET", "/api/setup/status")["initialized"])

    def test_03_setup_sekali_jalan_dan_setelan(self):
        created = self.call("POST", "/api/setup", body={
            "username": "admin",
            "display_name": "Administrator IT",
            "password": "rahasia123",
            "work_smb_base": "\\\\NAS\\WORK-AREA",
            "doc_smb_base": "\\\\NAS\\DOC-CONTROL",
        })
        self.assertTrue(created["token"])
        self.assertEqual(created["user"]["username"], "admin")
        self.assertEqual(created["user"]["role"], "ADMIN")

        self.assertTrue(self.call("GET", "/api/setup/status")["initialized"])
        locked = self.http("POST", "/api/setup", body={
            "username": "admin2", "display_name": "Admin Dua",
            "password": "rahasia456"})
        self.assertEqual(locked[0], 403)
        self.assertEqual(locked[1]["error"], "setup_locked")

        # Wizard sudah membuat sesi untuk akun ini; login dari perangkat lain
        # ditolak sampai sesi tersebut logout atau kedaluwarsa.
        blocked = self.http("POST", "/api/login", body={
            "username": "admin", "password": "rahasia123"})
        self.assertEqual(blocked[0], 409, blocked)
        self.assertEqual(blocked[1]["error"], "session_active")
        self.call("POST", "/api/logout", body={"token": created["token"]})
        login = self.call("POST", "/api/login", body={
            "username": "admin", "password": "rahasia123"})
        self.assertTrue(login["token"])

        config = self.call("GET", "/api/config", actor="admin")
        self.assertEqual(config["work_smb_base"], "\\\\NAS\\WORK-AREA")
        self.assertEqual(config["doc_smb_base"], "\\\\NAS\\DOC-CONTROL")

        # Instalasi baru harus benar-benar kosong: tanpa departemen/tipe default.
        departments = self.call("GET", "/api/departments", actor="admin")
        self.assertEqual(departments["departments"], [])
        types = self.call("GET", "/api/document-types", actor="admin")
        self.assertEqual(types["document_types"], [])

        audit = self.call("GET", "/api/audit?limit=50", actor="admin")
        actions = {entry["action"] for entry in audit["audit"]}
        self.assertIn("setup.completed", actions)

    def test_04_instalasi_seed_tidak_ikut_wizard(self):
        seeded = _gateway(self.tmp, "seeded.db")
        seed_module.seed(seeded)
        self.assertTrue(seed_module.is_initialized(seeded))
        self.assertTrue(seed_module.setup_status(seeded)["initialized"])


if __name__ == "__main__":
    unittest.main()
