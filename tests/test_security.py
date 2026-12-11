"""Test hardening produksi: login, hash password/sesi, throttle, token.

Server di sini dijalankan tanpa ``trust_actor_header`` — seperti produksi —
jadi header X-Actor tidak boleh lagi dianggap identitas.
"""
import http.client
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

from gateway.db import Database  # noqa: E402
from gateway import seed as seed_module  # noqa: E402
from gateway.server import create_server  # noqa: E402
from gateway.service import Gateway, MIN_PASSWORD_LEN  # noqa: E402
from gateway.storage import Storage  # noqa: E402


class SecurityCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="editgw-sec-"))
        self.db_path = self.tmp / "gateway.db"
        self.gw = Gateway(Database(self.db_path), Storage(
            doc_root=self.tmp / "shares" / "DOC-CONTROL",
            work_root=self.tmp / "shares" / "WORK-AREA",
            versions_root=self.tmp / "internal" / "versions",
            conflicts_root=self.tmp / "internal" / "conflicts",
            archive_root=self.tmp / "internal" / "archive",
        ), token_ttl_hours=24)
        seed_module.seed(self.gw)
        self.server = create_server(self.gw, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------- helpers
    def request(self, method, path, actor=None, token=None, body=None,
                headers=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if actor:
            req.add_header("X-Actor", actor)
        if token:
            req.add_header("Authorization", "Bearer " + token)
        for name, value in (headers or {}).items():
            req.add_header(name, value)
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                return response.status, response.headers, json.loads(
                    response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, json.loads(exc.read() or b"{}")

    def login(self, username="budi", password="password123"):
        status, _, payload = self.request(
            "POST", "/api/login", body={"username": username,
                                        "password": password})
        self.assertEqual(status, 200, payload)
        return payload["token"]

    def db(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # --------------------------------------------------------------- tests
    def test_x_actor_tidak_lagi_memberi_akses(self):
        status, _, payload = self.request("GET", "/api/documents", actor="it")
        self.assertEqual(status, 401, payload)
        status, _, _ = self.request("GET", "/api/users")
        self.assertEqual(status, 401)
        status, _, _ = self.request("GET", "/api/client/setup.cmd")
        self.assertEqual(status, 401)

    def test_login_memberi_token_sesi_dan_me(self):
        token = self.login()
        status, _, payload = self.request("GET", "/api/me", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(payload["user"]["username"], "budi")

    def test_token_sesi_dan_dokumen_disimpan_sebagai_hash(self):
        token = self.login()
        conn = self.db()
        try:
            rows = [row["token"] for row in conn.execute("SELECT token FROM sessions")]
        finally:
            conn.close()
        self.assertNotIn(token, rows)
        self.assertTrue(all(len(row) == 64 for row in rows))

        # Setujui satu permintaan: token DC-... tidak boleh tersimpan mentah.
        _, _, req = self.request("POST", "/api/requests", token=token,
                                 body={"doc_code": "DC-FIN-002",
                                       "reason": "uji", "duration_hours": 2})
        _, _, approved = self.request(
            "POST", f"/api/requests/{req['id']}/approve",
            token=self.login("dewi"), body={})
        conn = self.db()
        try:
            row = conn.execute(
                "SELECT token_hash, token_plain FROM tokens ORDER BY id DESC"
            ).fetchone()
        finally:
            conn.close()
        self.assertIsNone(row["token_plain"])
        self.assertNotIn(approved["token"], row["token_hash"])

    def test_password_disimpan_pbkdf2_dan_sesi_dicabut(self):
        token = self.login()
        conn = self.db()
        try:
            stored = conn.execute(
                "SELECT password_hash FROM users WHERE username = 'budi'"
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertTrue(stored.startswith("pbkdf2_sha256$"))

        status, _, _ = self.request(
            "POST", "/api/me/password", token=token,
            body={"current_password": "password123", "new_password": "rahasia123"})
        self.assertEqual(status, 200)
        # Sesi lama harus mati setelah password diganti.
        status, _, _ = self.request("GET", "/api/me", token=token)
        self.assertEqual(status, 401)
        # Password baru berlaku, password lama tidak.
        status, _, _ = self.request(
            "POST", "/api/login",
            body={"username": "budi", "password": "password123"})
        self.assertEqual(status, 401)
        self.login("budi", "rahasia123")

    def test_login_hanya_satu_perangkat_per_akun(self):
        token = self.login()
        status, _, payload = self.request(
            "POST", "/api/login",
            body={"username": "budi", "password": "password123"})
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["error"], "session_active")
        self.assertTrue(payload.get("expires_at"))

        # Sesi di perangkat pertama tidak ikut terhapus oleh percobaan kedua.
        status, _, _ = self.request("GET", "/api/me", token=token)
        self.assertEqual(status, 200)

        # Logout di perangkat pertama membuka kesempatan login di perangkat lain.
        status, _, _ = self.request(
            "POST", "/api/logout", body={"token": token})
        self.assertEqual(status, 200)
        new_token = self.login()
        self.assertNotEqual(new_token, token)

    def test_monitoring_sesi_dan_cabut_dari_halaman_it(self):
        budi = self.login()
        admin = self.login("it", "password123")

        status, _, payload = self.request("GET", "/api/sessions", token=admin)
        self.assertEqual(status, 200, payload)
        sessions = {row["username"]: row for row in payload["sessions"]}
        self.assertIn("budi", sessions)
        self.assertIn("it", sessions)
        self.assertEqual(sessions["budi"]["ip"], "127.0.0.1")
        self.assertTrue(sessions["budi"]["device"])
        self.assertTrue(sessions["budi"]["created_at"])
        self.assertTrue(sessions["budi"]["last_seen_at"])
        self.assertNotIn("token", sessions["budi"])

        # Endpoint monitoring hanya untuk ADMIN.
        status, _, _ = self.request("GET", "/api/sessions", token=budi)
        self.assertEqual(status, 403)

        status, _, payload = self.request(
            "POST", "/api/users/budi/sessions/revoke", token=admin, body={})
        self.assertEqual(status, 200, payload)
        status, _, _ = self.request("GET", "/api/me", token=budi)
        self.assertEqual(status, 401)
        status, _, payload = self.request(
            "POST", "/api/users/budi/sessions/revoke", token=admin, body={})
        self.assertEqual(status, 404, payload)

        # Sesi dicabut: pengguna bisa login lagi dari perangkat itu.
        self.login("budi")

    def test_sesi_kedaluwarsa_tidak_menghalangi_login(self):
        token = self.login()
        conn = self.db()
        try:
            conn.execute("UPDATE sessions SET expires_at = ?",
                         ("2000-01-01T00:00:00.000000Z",))
            conn.commit()
        finally:
            conn.close()
        # Sesi lama tidak dianggap aktif, jadi login berikutnya boleh.
        new_token = self.login()
        self.assertNotEqual(new_token, token)
        status, _, _ = self.request("GET", "/api/me", token=token)
        self.assertEqual(status, 401)

    def test_login_dibatasi_setelah_percobaan_gagal(self):
        for _ in range(5):
            status, _, _ = self.request(
                "POST", "/api/login",
                body={"username": "sari", "password": "salah-terus"})
            self.assertEqual(status, 401)
        status, headers, payload = self.request(
            "POST", "/api/login",
            body={"username": "sari", "password": "salah-terus"})
        self.assertEqual(status, 429, payload)
        self.assertEqual(payload["error"], "too_many_attempts")

    def test_password_pendek_ditolak(self):
        self.assertGreaterEqual(MIN_PASSWORD_LEN, 8)
        status, _, payload = self.request(
            "POST", "/api/login", body={"username": "budi", "password": "x" * 8})
        # Login tetap 401; aturan panjang berlaku saat membuat password baru.
        self.assertEqual(status, 401)
        token = self.login()
        status, _, payload = self.request(
            "POST", "/api/me/password", token=token,
            body={"current_password": "password123", "new_password": "pendek"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_password")

    def test_header_keamanan_pada_halaman_dan_api(self):
        status, headers, _ = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "SAMEORIGIN")

    def test_body_terlalu_besar_ditolak(self):
        # Kirim Content-Length besar lewat koneksi mentah (tanpa body).
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.putrequest("POST", "/api/login")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(64 * 1024 * 1024))
            conn.endheaders()
            self.assertEqual(conn.getresponse().status, 413)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
