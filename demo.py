#!/usr/bin/env python3
"""Demo alur penuh lewat API (butuh server sudah jalan).

    python3 run.py --data-dir ./data --port 8080 --seed
    python3 demo.py --base-url http://127.0.0.1:8080 --work-root ./data/shares/WORK-AREA
"""
import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path


# Demo memakai akun seed (password default "password123") dan login sungguhan;
# gateway produksi tidak lagi menerima header X-Actor tanpa sesi.
DEMO_PASSWORDS = {}
TOKENS = {}


def _send(base_url, method, path, token=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base_url + path, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def login(base_url, username, password):
    status, payload = _send(base_url, "POST", "/api/login",
                            body={"username": username, "password": password})
    if status != 200:
        raise SystemExit(f"Login {username} gagal: {payload.get('message', status)}")
    TOKENS[username] = payload["token"]
    return payload["token"]


def call(base_url, method, path, actor=None, body=None):
    token = None
    if actor:
        token = TOKENS.get(actor) or login(base_url, actor,
                                          DEMO_PASSWORDS.get(actor, "password123"))
    return _send(base_url, method, path, token=token, body=body)


def step(title):
    print(f"\n=== {title} " + "=" * max(0, 56 - len(title)))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--work-root", default="./data/shares/WORK-AREA")
    parser.add_argument("--doc", default="DC-FIN-002")
    args = parser.parse_args()
    base, work_root = args.base_url.rstrip("/"), Path(args.work_root)

    step("1. Daftar dokumen (read-only)")
    status, payload = call(base, "GET", "/api/documents", "budi")
    if status != 200:
        print("Gagal:", payload)
        return 1
    for doc in payload["documents"]:
        print(f"  {doc['doc_code']:<12} {doc['status']:<12} {doc['hash'][:12]}  {doc['title']}")
    before = next(d for d in payload["documents"] if d["doc_code"] == args.doc)

    step("2. budi mengajukan permintaan edit")
    status, request = call(base, "POST", "/api/requests", "budi", {
        "doc_code": args.doc, "reason": "Update angka realisasi bulan ini",
        "duration_hours": 4})
    print(f"  HTTP {status}  request #{request['id']} status={request['status']}")
    if status != 200:
        return 1

    step("3. dewi (dokumen control) menyetujui -> token terbit")
    status, approved = call(base, "POST",
                            f"/api/requests/{request['id']}/approve", "dewi", {})
    print(f"  HTTP {status}  token={approved['token']}")
    print(f"  berlaku sampai {approved['token_expires_at']} (sekali pakai)")

    step("4. budi menukar token -> file disalin ke WORK-AREA")
    status, checkout = call(base, "POST", "/api/tokens/redeem", "budi",
                            {"token": approved["token"]})
    print(f"  HTTP {status}  checkout #{checkout['id']} status={checkout['status']}")
    print(f"  work_path = {checkout['work_path']}")
    if status != 200:
        return 1

    step("5. budi mengedit file di work area (bukan di DOC-CONTROL)")
    work_file = work_root / checkout["work_path"]
    # Dokumen demo bisa berupa biner (xlsx/docx/pdf), jadi edit dilakukan
    # di level byte — sama seperti aplikasi desktop yang menyimpan filenya.
    added = b"\n[revisi dari budi]\n"
    work_file.write_bytes(work_file.read_bytes() + added)
    print(f"  {work_file}  (+{len(added)} byte)")

    step("6. budi submit -> ditulis balik + snapshot versi lama")
    status, submitted = call(base, "POST",
                             f"/api/checkouts/{checkout['id']}/submit", "budi",
                             {"note": "selesai"})
    print(f"  HTTP {status}  status={submitted.get('status')}  {submitted.get('message', '')}")
    if status != 200:
        return 1

    step("7. Verifikasi hash dokumen berubah & status kembali AVAILABLE")
    status, payload = call(base, "GET", "/api/documents", "budi")
    after = next(d for d in payload["documents"] if d["doc_code"] == args.doc)
    print(f"  hash sebelum : {before['hash'][:16]}")
    print(f"  hash sesudah : {after['hash'][:16]}")
    print(f"  status       : {after['status']}")

    step("8. Audit trail (dokumen control)")
    status, payload = call(base, "GET", "/api/audit?limit=10", "dewi")
    for row in payload["audit"]:
        print(f"  {row['created_at']}  {row['actor']:<5} {row['action']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
