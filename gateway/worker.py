"""Worker sederhana: tutup checkout yang lewat masa berlaku.

Di produksi jalankan sebagai proses/container terpisah, atau ganti dengan
cron DSM yang memanggil POST /api/maintenance/expire.
"""
import threading
import traceback


class ExpiryWorker(threading.Thread):
    def __init__(self, gateway, interval_seconds=60, logger=print):
        super().__init__(name="expiry-worker", daemon=True)
        self.gateway = gateway
        self.interval = max(1, int(interval_seconds))
        self.logger = logger
        self._stop = threading.Event()

    def run(self):
        while not self._stop.wait(self.interval):
            try:
                expired = self.gateway.expire_due()
                if expired:
                    self.logger(
                        f"[worker] {len(expired)} checkout kedaluwarsa: "
                        + ", ".join(f"#{item['checkout_id']}({item['doc_code']})"
                                    for item in expired))
            except Exception:
                traceback.print_exc()

    def stop(self):
        self._stop.set()
