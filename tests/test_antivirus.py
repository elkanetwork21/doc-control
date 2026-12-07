"""Unit test modul pemindai virus (tanpa ClamAV terpasang)."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway.antivirus import (  # noqa: E402
    STATUS_CLEAN, STATUS_INFECTED, STATUS_SKIPPED, STATUS_UNAVAILABLE,
    AntivirusScanner, parse_clamd_response)


class ClamdResponseTest(unittest.TestCase):
    def test_bersih(self):
        result = parse_clamd_response(b"stream: OK\0")
        self.assertEqual(result.status, STATUS_CLEAN)
        self.assertEqual(result.engine, "clamd")

    def test_terinfeksi(self):
        result = parse_clamd_response(b"stream: Eicar-Test-Signature FOUND\0")
        self.assertEqual(result.status, STATUS_INFECTED)
        self.assertIn("Eicar", result.detail)

    def test_balasan_tak_dikenal(self):
        self.assertEqual(parse_clamd_response(b"ERROR: lxr\n").status,
                         STATUS_UNAVAILABLE)
        self.assertEqual(parse_clamd_response(b"").status, STATUS_UNAVAILABLE)


class ScannerModeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="editgw-av-"))
        self.sample = self.tmp / "contoh.txt"
        self.sample.write_bytes(b"isi file")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake_binary(self, exit_code, text):
        script = self.tmp / f"clamscan-{exit_code}.sh"
        script.write_text("#!/bin/sh\necho \"$1: %s\"\nexit %d\n" % (text, exit_code))
        script.chmod(0o755)
        return str(script)

    def test_mode_off_melewati_pemindaian(self):
        scanner = AntivirusScanner(mode="off")
        result = scanner.scan(self.sample)
        self.assertEqual(result.status, STATUS_SKIPPED)
        self.assertEqual(scanner.describe(), {"mode": "off", "engine": "off",
                                              "required": True})

    def test_clamscan_bersih_dan_terinfeksi(self):
        clean = AntivirusScanner(
            mode="clamscan", binary=self.fake_binary(0, "OK"))
        self.assertEqual(clean.scan(self.sample).status, STATUS_CLEAN)

        infected = AntivirusScanner(
            mode="clamscan", binary=self.fake_binary(1, "Eicar-Test-Signature FOUND"))
        result = infected.scan(self.sample)
        self.assertEqual(result.status, STATUS_INFECTED)
        self.assertIn("Eicar", result.detail)

    def test_clamscan_error_jadi_unavailable(self):
        scanner = AntivirusScanner(
            mode="clamscan", binary=self.fake_binary(2, "gagal membaca basis data"))
        result = scanner.scan(self.sample)
        self.assertEqual(result.status, STATUS_UNAVAILABLE)
        self.assertIn("gagal", result.detail)

    def test_auto_jatuh_ke_clamscan_tanpa_clamd(self):
        scanner = AntivirusScanner(
            mode="auto", host="127.0.0.1", port=1, timeout=1,
            binary=self.fake_binary(0, "OK"))
        self.assertEqual(scanner.engine(), "clamscan")
        self.assertEqual(scanner.scan(self.sample).status, STATUS_CLEAN)

    def test_auto_tanpa_clamav_jadi_unavailable(self):
        scanner = AntivirusScanner(
            mode="auto", host="127.0.0.1", port=1, timeout=1,
            binary=str(self.tmp / "tidak-ada"))
        result = scanner.scan(self.sample)
        self.assertEqual(result.status, STATUS_UNAVAILABLE)
        self.assertEqual(scanner.engine(), "unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=2)
