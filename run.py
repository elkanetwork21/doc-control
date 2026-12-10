#!/usr/bin/env python3
"""Entry point POC gateway edit dokumen.

Contoh:
    python3 run.py --data-dir ./data --port 8080 --seed
"""
import argparse
import os
from pathlib import Path

from gateway import seed as seed_module
from gateway.db import Database
from gateway.server import create_server
from gateway.service import Gateway
from gateway.storage import Storage
from gateway.worker import ExpiryWorker


def build_gateway(data_dir, token_ttl_hours=24.0):
    data_dir = Path(data_dir).resolve()
    db = Database(data_dir / "gateway.db")
    storage = Storage(
        doc_root=data_dir / "shares" / "DOC-CONTROL",
        work_root=data_dir / "shares" / "WORK-AREA",
        versions_root=data_dir / "internal" / "versions",
        conflicts_root=data_dir / "internal" / "conflicts",
        archive_root=data_dir / "internal" / "archive",
    )
    return Gateway(db, storage, token_ttl_hours=token_ttl_hours)


def main():
    parser = argparse.ArgumentParser(description="Gateway edit dokumen (POC)")
    parser.add_argument("--data-dir", default="./data")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--token-ttl-hours", type=float, default=24.0)
    parser.add_argument("--expiry-interval", type=int, default=60)
    parser.add_argument("--seed", action="store_true",
                        help="isi user + dokumen demo (idempoten)")
    parser.add_argument(
        "--init", action="store_true",
        help="siapkan akun ADMIN pertama (username 'admin', password dari env "
             "DOCGW_ADMIN_PASSWORD) + departemen/tipe awal, tanpa data demo; "
             "hanya berjalan sekali")
    parser.add_argument("--reset-demo", action="store_true",
                        help="kembalikan isi file demo ke versi awal")
    parser.add_argument("--no-worker", action="store_true",
                        help="jangan jalankan worker expiry")
    parser.add_argument(
        "--smb-base", default=os.environ.get("WORK_AREA_SMB", ""),
        help=r"path SMB folder kerja, mis. \\NAS\WORK-AREA atau drive W: "
             "(default; bisa juga diubah IT dari halaman /administrator)")
    args = parser.parse_args()

    gateway = build_gateway(args.data_dir, args.token_ttl_hours)
    # Folder yang pernah diubah IT dari halaman /administrator menang atas
    # default --data-dir, supaya pindah ke NAS cukup dari UI lalu restart.
    _applied_roots, missing_roots = gateway.apply_saved_roots()
    if args.init:
        try:
            created = seed_module.initialize(gateway)
        except ValueError as exc:
            raise SystemExit(f"--init gagal: {exc}")
        if created:
            print("Inisialisasi selesai: akun ADMIN 'admin' dibuat."
                  " Login lalu ganti password dari halaman Akun.")
        else:
            print("Inisialisasi sudah pernah dijalankan; tidak ada yang diubah.")
    if args.seed:
        seed_module.seed(gateway)
    if args.reset_demo:
        seed_module.reset_demo_files(gateway)

    # Mode "POC/demo" yang lama (header X-Actor tanpa login) hanya aktif bila
    # diminta eksplisit; default produksi selalu butuh login.
    trust_actor_header = os.environ.get("DOCGW_ALLOW_ACTOR_HEADER") == "1"
    server = create_server(gateway, args.host, args.port,
                           work_smb_base=args.smb_base or None,
                           trust_actor_header=trust_actor_header)
    host, port = server.server_address
    print(f"Gateway jalan di http://{host}:{port}")
    print(f"Data dir     : {Path(args.data_dir).resolve()}")
    print(f"DOC-CONTROL  : {gateway.storage.doc_root}")
    print(f"WORK-AREA    : {gateway.storage.work_root}")
    for path in missing_roots:
        print(f"PERINGATAN   : folder dari setelan IT tidak ditemukan: {path}")
    print(f"Work area SMB: {args.smb_base or '(belum diatur, lihat --smb-base)'}")
    print("Akun demo    : budi / sari (USER), dewi (DOC_CONTROL), it (ADMIN)")
    if trust_actor_header:
        print("PERINGATAN   : DOCGW_ALLOW_ACTOR_HEADER=1 — header X-Actor dipercaya "
              "tanpa login. Hanya untuk demo, JANGAN dipakai di produksi.")
    else:
        print("Autentikasi  : login username+password (sesi Bearer), throttle aktif.")

    worker = None
    if not args.no_worker:
        worker = ExpiryWorker(gateway, args.expiry_interval)
        worker.start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBerhenti.")
    finally:
        if worker:
            worker.stop()
        server.server_close()


if __name__ == "__main__":
    main()
