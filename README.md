# Document Control Gateway (POC)

Sistem kecil untuk menggantikan alur "dokumen control minta IT buka read-only".
NAS tetap **read-only untuk semua user**; yang bergerak adalah *sesi edit*:
user mengajukan permintaan, dokumen control menyetujui dan menerbitkan token
sekali pakai, user menukar token untuk men-checkout file ke area kerjanya,
lalu submit untuk ditulis balik oleh service account.

Tidak ada ACL yang diubah, dan dokumen control tidak pernah membuka DSM.

## Apa yang sudah jadi

- Permintaan edit → approve/reject oleh `DOC_CONTROL` (alasan wajib saat reject).
- Token `DC-XXXX-XXXX-XXXX`: acak, disimpan sebagai hash, **sekali pakai**,
  ditampilkan sekali saat disetujui (tidak bisa dilihat ulang), terikat ke
  pemohon, dan bisa dicabut. Masa sesi dihitung sejak token
  di-redeem memakai durasi yang diajukan pegawai, jadi token tidak kedaluwarsa
  sebelum sempat dipakai dan Dokumen Control tidak perlu memilih waktu lagi.
- Notifikasi email (SMTP) yang bisa diatur IT: pengajuan baru masuk ke email
  akun Dokumen Control, dan token dikirim ke email pegawai saat disetujui.
- Notifikasi dalam aplikasi lewat lonceng di halaman Dokumen Control (pengajuan
  baru) dan halaman pegawai (permintaan disetujui), lengkap dengan penanda
  belum dibaca dan tombol tandai semua dibaca.
- Backup dan restore database dari halaman IT. Backup memakai API backup
  SQLite (konsisten tanpa menghentikan gateway); restore memvalidasi file,
  menolak database yang bukan milik gateway, dan membuat snapshot pengaman
  di folder `backups` sebelum menimpa data.
- Query SQL penuh dari halaman IT: SELECT/PRAGMA/WITH untuk membaca, serta
  INSERT/UPDATE/DELETE untuk CRUD data (satu statement per eksekusi).
- Tema terang/gelap di semua halaman (login, setup, pegawai, Dokumen Control,
  dan IT). Pilihan disimpan di browser; bila belum memilih, mengikuti tema sistem.
  Tombol backup database juga tersedia langsung di kepala halaman IT.
- Checkout: file otoritatif disalin ke `WORK-AREA/<user>/<ticket>/` + hash dasar.
- Anti double-checkout: partial unique index di DB
  (`UNIQUE(document_id) WHERE status='ACTIVE'`) — bukan cek-if di aplikasi.
- Submit: deteksi konflik (dokumen berubah saat sesi berjalan), snapshot versi
  lama, tulis balik atomik (`copy` + `rename`), bersihkan work area.
- Expiry: worker menutup sesi lewat masa berlaku, work area diarsipkan.
- Audit trail append-only: siapa, kapan, aksi apa, hash sebelum/sesudah.
  Token mentah **tidak** pernah masuk log.
- UI terpisah per peran: halaman pemilih + 3 dashboard (pegawai, dokumen
  control, administrator) tanpa build step, lengkap dengan countdown sesi,
  antrean persetujuan, monitor checkout, audit, dan ekspor CSV.
- Buka file kerja **sekali klik** lewat protocol handler `editgw://`: UI
  menampilkan path SMB lengkap dan tombol **Buka file** yang langsung membuka
  Word/Excel dari share (dipasang sekali per PC, tanpa admin).
- Isolasi departemen: pegawai hanya melihat dan bisa mengajukan edit untuk
  dokumen departemennya sendiri; Dokumen Control dan IT lintas departemen.
- Kelola departemen dari halaman IT: buat, ubah nama/kode/folder NAS,
  aktif/nonaktif.
  Mengganti kode otomatis memperbarui referensi pengguna, dokumen, dan riwayat
  upload.
- Ganti password sendiri dari halaman pegawai; admin wajib mengisi password
  dan departemen saat menambah pengguna.
- Impor pengguna massal dari halaman IT: unduh template CSV, isi datanya, lalu
  unggah kembali. Baris contoh (`contoh.user`) dilewati otomatis, username yang
  sudah ada tidak ditimpa, dan hasil per baris dilaporkan (dibuat/dilewati/gagal).
- Penjelajah dokumen untuk Dokumen Control: buka file (PDF/gambar/Office
  tampil di tab), buat folder, ganti nama folder/file, dan pindah file antar
  folder. Path dokumen di database ikut diperbarui.
- **Tampilan folder untuk pegawai**: di halaman Dokumen ada pilihan
  **Daftar / Folder**. Tampilan Folder mengikuti susunan folder DOC-CONTROL di
  NAS: rantai folder `DOC-CONTROL/.../folder departemen` ikut tampil (folder
  departemen langsung terbuka, subfolder bisa diklik), dan server hanya
  mengirim cabang departemen pegawai itu sendiri — file di luar departemennya
  tidak terlihat.
- **Pratinjau dokumen di browser** tanpa unduh: PDF, gambar (PNG/JPG/GIF/WebP),
  teks (TXT/CSV), serta Word (DOCX) dan Excel (XLSX/XLS) terbuka di modal di
  halaman pegawai (daftar dokumen + unggahan), Dokumen Control (antrean,
  dokumen baru, penjelajah), dan IT. DOCX dirender oleh mammoth.js dan
  XLSX/XLS oleh SheetJS yang di-vendor lokal di `assets/vendor/`.
  Format lama seperti DOC/PPTX tetap menampilkan fallback “gunakan Buka/unduh”.
- **Pemindaian antivirus (ClamAV)** sebelum dokumen baru masuk antrean: file
  terinfeksi langsung dibuang dari staging, ditolak `422 virus_detected`, dan
  dicatat di audit. Hasil pindai (bersih/skipped/tidak tersedia) tampil di UI.
  Bisa lewat daemon `clamd` (cepat) atau binary `clamscan`.
- **Wizard penyiapan awal** di `/setup`: 3 langkah (akun administrator →
  path jaringan → ringkasan) dengan pemeriksaan database, folder, dan antivirus.
  Muncul otomatis pada instalasi baru, terkunci setelah selesai, dan pengaturan
  lanjutan tetap di halaman Administrator.
- Skrip demo + 62 test (end-to-end + unit pemindai virus + setup wizard +
  regresi keamanan: login, hash PBKDF2, throttle, token sesi/dokumen).

## Coba cepat

```bash
cd doc-control
python3 run.py --data-dir ./data --port 8099 --host 0.0.0.0 --seed \
  --smb-base '\\172.16.100.17\WORK-AREA'
# buka http://localhost:8099
# --smb-base opsional: path SMB (atau drive W:) yang ditampilkan di kartu sesi
```

Unggah dokumen baru dipindai ClamAV lebih dulu. Kalau ClamAV belum dipasang di
mesin itu, jalankan dengan `DOCGW_AV_MODE=off` (pemindaian dilewati dan UI
menandai “belum dipindai”) atau pasang ClamAV lalu pakai `DOCGW_AV_MODE=clamd`.
Untuk produksi lihat **[docs/INSTALL-NAS.md](docs/INSTALL-NAS.md)**.

`--seed` sudah membuat akun ADMIN demo (`it`), jadi wizard dilewati. Untuk
instalasi baru tanpa data demo, wizard muncul otomatis saat halaman pertama
dibuka:

1. **Akun administrator** — username (default `admin`), nama, dan password.
2. **Path jaringan** — Root dokumen `\\NAS\DOC-CONTROL` dan Workspace
   `\\NAS\WORK-AREA` (opsional, bisa diubah kapan saja).
3. **Ringkasan** — periksa, lalu **Selesaikan penyiapan**. Akun langsung masuk
   ke halaman Administrator.

Wizard hanya berjalan sekali. Setelah selesai, `/setup` dialihkan ke login dan
API setup menolak permintaan baru (`403 setup_locked`). Untuk instalasi otomatis
atau headless, `python3 run.py ... --init` tetap tersedia (password dari env
`DOCGW_ADMIN_PASSWORD`).

Halaman:

| URL | Peran | Isi |
|---|---|---|
| `/` | semua | pemilih peran + status gateway (instalasi baru diarahkan ke wizard) |
| `/setup` | semua (sekali) | wizard penyiapan awal: admin, path jaringan, ringkasan |
| `/user` | USER | dokumen, minta edit, redeem token, sesi aktif, riwayat |
| `/doc-control` | DOC_CONTROL | antrean approve/reject, token, monitor sesi, penjelajah + kelola file, audit |
| `/administrator` | ADMIN | health, pengguna, semua transaksi, audit + ekspor CSV |

Catatan akses:

- `--host 127.0.0.1` (default) hanya bisa dibuka dari mesin yang sama. Kalau
  server jalan di sandbox/VM dan browser ada di komputer lain, pakai
  `--host 0.0.0.0` + port forwarding, atau akses lewat reverse proxy.
- Port 8080 sering sudah dipakai layanan lain (mis. code-server / VS Code
  Server). Kalau begitu, pakai port lain seperti 8099.
- Halaman UI memakai path API relatif, jadi tetap jalan di belakang proxy
  ber-prefix, misalnya `https://<host>/proxy/8099/`.

Aktor demo (dropdown di kanan atas, hanya berisi user dengan role halaman itu):

| username | role | halaman | bisa apa |
|---|---|---|---|
| `budi` (FIN), `sari` (OPS) | USER | `/user` | minta akses, redeem, submit/cancel — hanya dokumen departemennya |
| `dewi` | DOC_CONTROL | `/doc-control` | approve/reject, cabut sesi, audit |
| `it` | ADMIN | `/administrator` | health, semua transaksi, expire sweep, ekspor audit |

Alur review lintas peran (token disalin manual, seperti di produksi):

1. `/user` sebagai `budi` → pilih dokumen → **Minta edit** (alasan + durasi).
2. `/doc-control` sebagai `dewi` → **Setujui** → token tampil sekali → **Salin token**.
3. `/user` sebagai `budi` → tempel token → **Redeem token** → sesi muncul dengan countdown.
4. Di kartu sesi klik **Buka file** → edit di Word/Excel → **Ctrl+S** → **Submit**.
   Sekali klik itu butuh helper `editgw://` terpasang (lihat “Buka langsung”).
5. `/administrator` sebagai `it` → cek audit, sesi, dan hash dokumen berubah.

Pemisahan halaman hanya soal tampilan; otorisasi tetap diperiksa server
(mis. approve oleh USER tetap ditolak 403 walaupun memanggil API langsung).

Demo lewat CLI (tanpa browser):

```bash
python3 demo.py --base-url http://127.0.0.1:8099 --work-root ./data/shares/WORK-AREA
```

Kembalikan isi file demo ke versi awal:

```bash
python3 run.py --data-dir ./data --port 8080 --reset-demo
```

## Test

```bash
python3 -m unittest discover -s tests -v
```

Yang diuji: happy path, token sekali pakai, token bukan milik pemohon,
approve hanya oleh doc control, permintaan duplikat, satu checkout per dokumen,
konflik saat dokumen berubah di sisi NAS, submit setelah kedaluwarsa,
expiry manual, **redeem bersamaan (harus tepat satu pemenang)**, submit oleh
bukan pemilik, aktor tak dikenal, **isolasi dokumen per departemen** (termasuk
submit sesi lama setelah departemen berubah), **ganti password sendiri**, serta
pembuatan pengguna oleh admin (password & departemen wajib), **CRUD departemen
+ cascade kode**, **operasi penjelajah file** (buat/rename folder, pindah/rename
file, sinkronisasi path DB, blokir dokumen yang sedang diedit, buka file dengan
role check dan penolakan traversal), halaman per peran, dan aset statis.

## Alur state

```
request:  PENDING ──approve──▶ APPROVED ──redeem──▶ REDEEMED ──submit──▶ CHECKED_IN
             │                    │                                  └─conflict─▶ CONFLICT
             └──reject──▶ REJECTED└──revoked / token lama kedaluwarsa──▶ EXPIRED

Masa sesi checkout = waktu redeem + `duration_hours` pengajuan (bukan dari
persetujuan). Token baru tidak punya batas sebelum di-redeem; token lama yang
sudah kedaluwarsa saat belum dipakai ditutup sebagai `EXPIRED` agar dokumen
bisa diajukan kembali.

checkout: ACTIVE ──submit──▶ SUBMITTED
             ├──conflict──▶ CONFLICT
             ├──expiry────▶ EXPIRED
             ├──cancel────▶ CANCELLED
             └──revoke────▶ REVOKED
```

Token yang redeem-nya gagal (mis. dokumen sedang di-checkout) **tidak hangus** —
transaksi DB di-rollback, jadi user bisa mencoba lagi selama token berlaku.

## API

Semua butuh sesi login: `Authorization: Bearer <token>` dari `POST /api/login`
(kecuali `/api/health`, `/api/setup`, `/api/setup/status`, dan `/api/login`).
Endpoint `/api/users` dan helper `/api/client/*` juga wajib login. Header
`X-Actor` **tidak** diterima secara default; hanya bila gateway dijalankan
dengan `DOCGW_ALLOW_ACTOR_HEADER=1` untuk demo/uji.

`/api/documents` otomatis difilter per departemen: role `USER` hanya melihat
dokumen dengan `department` miliknya, sedangkan `DOC_CONTROL` dan `ADMIN`
melihat semua. Pembatasan yang sama diperiksa saat membuat permintaan, redeem
token, dan submit — jadi bukan hanya filter tampilan.

| Method | Path | Role | Fungsi |
|---|---|---|---|
| GET | `/api/health` | - | health check + status pemindai (`antivirus`: mode, engine, required) |
| GET | `/api/setup/status` | - | status wizard + pemeriksaan database/folder/antivirus (publik) |
| POST | `/api/setup` | - | `{username, display_name, password, work_smb_base?, doc_smb_base?}` — buat ADMIN pertama; `403 setup_locked` setelah selesai |
| GET | `/api/config` | user | `work_smb_base` + `doc_smb_base` untuk path SMB di UI |
| GET | `/api/settings` | ADMIN | setelan path + folder fisik yang sedang aktif |
| GET | `/api/settings/browse?path=` | ADMIN | daftar sub-folder server untuk pemilih folder (default: root) |
| POST | `/api/settings` | ADMIN | `{doc_smb_base?, work_smb_base?, doc_root?, work_root?, smtp_*}` — path share, folder server, dan konfigurasi email; mengisi `doc_root` ikut mendaftarkan file yang sudah ada (`sync`) |
| POST | `/api/settings/email/test` | ADMIN | `{to?}` — kirim email uji dengan konfigurasi SMTP tersimpan |
| GET | `/api/client/setup.cmd` | user | installer 1 file (`Pasang-EditGateway.cmd`), path WORK-AREA sudah di dalamnya |
| GET | `/api/client/package` | user | zip helper `editgw://` (+ petunjuk pasang), versi manual |
| GET | `/api/users` | user | daftar pengguna (ADMIN melihat email & status) |
| POST | `/api/me/password` | user | `{current_password, new_password}` — ganti password sendiri |
| GET | `/api/documents?q=` | user | daftar dokumen + status + hash (difilter per departemen untuk USER) |
| GET | `/api/document-tree` | user | hirarki folder DOC-CONTROL beserta file (folder ikut tampil); USER hanya folder departemennya |
| POST | `/api/documents/sync` | DC/ADMIN | daftarkan file di folder DOC-CONTROL yang belum terdaftar sebagai dokumen |
| GET | `/api/departments?include_inactive=1` | user | daftar departemen |
| POST | `/api/departments` | ADMIN | `{code, name, folder?}` — `folder` relatif di DOC-CONTROL (mis. `FINANCE`) |
| POST | `/api/departments/:id/update` | ADMIN | `{code?, name?, folder?, active?}` — ganti kode ikut cascade |
| POST | `/api/documents/upload` | user | `{filename, content_base64, doc_type_id, title?, reason?}` — dipindai virus dulu; `422 virus_detected` / `503 antivirus_unavailable` |
| GET | `/api/documents/:doc_code/preview` | user/DC/ADMIN | pratinjau inline (PDF/gambar/teks/DOCX/XLSX/XLS); USER hanya dokumen departemennya; `415 preview_unsupported` untuk format lain |
| GET | `/api/new-documents/:id/preview` | pemilik/DC/ADMIN | pratinjau file unggahan yang masih menunggu tinjauan |
| GET | `/api/doc-preview?path=` | DC/ADMIN | pratinjau file di penjelajah (termasuk file belum terdaftar) |
| GET | `/api/new-documents?scope=mine\|pending\|all` | user / DC | antrean dokumen baru + hasil pindai |
| POST | `/api/new-documents/:id/approve` | DC/ADMIN | `{department, doc_code?}` — pindahkan file ke `<folder departemen>/<jenis dokumen>/` |
| POST | `/api/new-documents/:id/reject` | DC/ADMIN | `{note}` |
| GET | `/api/doc-file?path=` | DC/ADMIN | buka/unduh file otoritatif di DOC-CONTROL |
| POST | `/api/doc-folders` | DC/ADMIN | `{path}` — buat folder |
| POST | `/api/doc-folders/rename` | DC/ADMIN | `{path, new_name}` |
| POST | `/api/doc-files/move` | DC/ADMIN | `{path, target_folder}` |
| POST | `/api/doc-files/rename` | DC/ADMIN | `{path, new_name}` |
| POST | `/api/requests` | user | `{doc_code, reason, duration_hours}` |
| GET | `/api/requests?scope=mine\|pending\|all` | user / DC | daftar permintaan |
| POST | `/api/requests/:id/approve` | DC/ADMIN | `{note?}` → token plaintext; masa sesi dihitung saat redeem sesuai `duration_hours` pengajuan |
| POST | `/api/requests/:id/reject` | DC/ADMIN | `{note}` wajib |
| POST | `/api/abolish-requests` | user | `{doc_code, reason}` — ajukan abolish (soft delete); alasan wajib, satu pengajuan aktif per dokumen+pengaju |
| GET | `/api/abolish-requests?scope=mine\|pending\|all` | user / DC | daftar pengajuan abolish |
| POST | `/api/abolish-requests/:id/approve` | DC/ADMIN | `{note?}` — file dipindah ke arsip internal `abolished/`, dokumen disembunyikan dari daftar |
| POST | `/api/abolish-requests/:id/reject` | DC/ADMIN | `{note}` wajib — dokumen tetap utuh |
| GET | `/api/documents/abolished` | DC/ADMIN | arsip dokumen yang diabolish (soft delete) |
| POST | `/api/documents/:doc_code/restore` | DC/ADMIN | kembalikan file dari arsip ke DOC-CONTROL |
| POST | `/api/tokens/redeem` | user | `{token}` → checkout + work_path |
| GET | `/api/checkouts?scope=mine\|active\|all` | user / DC | sesi edit |
| POST | `/api/checkouts/:id/submit` | pemilik | `{note?}` |
| POST | `/api/checkouts/:id/cancel` | pemilik | batal, work area diarsipkan |
| POST | `/api/checkouts/:id/revoke` | DC/ADMIN | cabut paksa |
| POST | `/api/maintenance/expire` | ADMIN | tutup sesi kedaluwarsa |
| GET | `/api/audit?entity_id=&limit=` | DC/ADMIN | audit trail |
| GET | `/api/notifications?limit=` | user | notifikasi dalam aplikasi + jumlah belum dibaca |
| POST | `/api/notifications/read` | user | `{ids?}` — tandai notifikasi dibaca (tanpa `ids` = semua) |
| GET | `/api/db/tables` | ADMIN | daftar tabel + jumlah baris |
| GET | `/api/db/tables/:table?limit=` | ADMIN | isi tabel untuk penjelajah database |
| POST | `/api/db/query` | ADMIN | `{sql}` — SELECT/PRAGMA/WITH atau INSERT/UPDATE/DELETE |
| GET | `/api/db/backup` | ADMIN | unduh snapshot database `.db` |
| POST | `/api/db/restore` | ADMIN | `{filename, content_base64}` — restore + snapshot pengaman otomatis |
| GET | `/api/users/template` | ADMIN | unduh template CSV impor pengguna (header + baris contoh) |
| POST | `/api/users/import` | ADMIN | `{content_base64}` — buat pengguna dari CSV; lewati username yang sudah ada |

Contoh:

```bash
TOKEN=$(curl -s -X POST localhost:8080/api/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"budi","password":"password123"}' | \
  python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')

curl -s -X POST localhost:8080/api/requests \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"doc_code":"DC-OPS-001","reason":"update SOP","duration_hours":4}'

# Setujui sebagai Dokumen Control: login akun dewi dulu, lalu pakai tokennya.
curl -s -X POST localhost:8080/api/requests/1/approve \
  -H "Authorization: Bearer $DEWI_TOKEN" \
  -H 'Content-Type: application/json' -d '{}'
```

## Di mana file kerja berada?

Setelah token di-redeem, gateway menyalin dokumen otoritatif ke work area:

| Lingkungan | Path fisik | Akses user |
|---|---|---|
| POC ini | `doc-control/data/shares/WORK-AREA/<user>/TK-XXXXXXXX/<nama file>` | tombol **Buka file** lewat `\\172.16.100.17\WORK-AREA\...` |
| NAS produksi | `/volume1/WORK-AREA/<user>/TK-XXXXXXXX/<nama file>` | SMB `\\NAS\WORK-AREA\<user>\TK-XXXXXXXX\` |

Path relatif dan path SMB lengkap (kalau `--smb-base` diisi) tampil di kartu
**Sesi edit saya**, lengkap dengan tombol **Buka file** dan **salin path**.
Dokumen asli di `DOC-CONTROL` tidak pernah dibuka langsung oleh user; file di
work area inilah salinan yang boleh diedit.

Alur edit (opsi A):

1. Klik **Buka file** di kartu sesi → file terbuka di Word/Excel langsung dari
   share SMB.
2. Edit, lalu **Ctrl+S** (tersimpan ke salinan work area, bukan DOC-CONTROL).
3. Klik **Submit** di UI; gateway menulis balik lewat service account.

Kalau tombol belum bereaksi, helper `editgw://` belum aktif di PC itu. Urutan
pengecekannya:

1. Halaman dibuka di **tab sendiri** — browser menolak `editgw://` dari iframe
   (misal panel proxy code-server). UI menampilkan peringatan bila mendeteksi iframe.
2. Klik pertama memunculkan izin *Open EditGateway?* → pilih **Open**.
3. Helper menulis `%LOCALAPPDATA%\EditGateway\open-editgw.log` dan menampilkan
   popup Windows berisi alasan bila gagal (path di luar WORK-AREA, share tidak
   bisa diakses, tidak ada aplikasi default, dsb.).
4. `reg query "HKCU\Software\Classes\editgw\shell\open\command"` harus menunjuk
   ke `%LOCALAPPDATA%\EditGateway\open-editgw.ps1`; kalau kosong, jalankan ulang
   `Pasang-EditGateway.cmd` sebagai user yang sama dengan pemilik browser.

**Salin path** tetap tersedia sebagai fallback manual.

Di produksi, siapkan share `WORK-AREA` di NAS:

1. Control Panel → Shared Folder → buat/aktifkan `WORK-AREA`, aktifkan SMB.
2. Permission: tiap user **RW hanya di subfoldernya** (`WORK-AREA/<user>`),
   service account gateway **RW di seluruh share**, user lain **No access**.
   `DOC-CONTROL` tetap read-only untuk semua user.
3. Di Windows, map drive ke `\\NAS\WORK-AREA` (atau pakai UNC langsung), lalu
   isi path-nya di halaman `/administrator` (tombol **Simpan path**) atau
   jalankan gateway dengan `--smb-base '\\NAS\WORK-AREA'` sebagai default.
4. Jangan mengganti nama file kerja — submit memakai path yang tercatat.

### Share SMB di server POC ini

Folder `data/shares` di server ini sudah dibagikan lewat Samba, jadi bisa
dibuka dari Windows tanpa perlu menyiapkan NAS dulu:

| Share | Path di server | Akses |
|---|---|---|
| `\\172.16.100.17\DOC-CONTROL` | `data/shares/DOC-CONTROL` | read-only |
| `\\172.16.100.17\WORK-AREA` | `data/shares/WORK-AREA` | read-write |

Login: user `editgw`, password `EditGw2026!`. Sekali saja di cmd Windows
(supaya Windows tidak menanyakan password terus):

```bat
net use \\172.16.100.17\WORK-AREA /user:editgw EditGw2026! /persistent:yes
```

Isi contohnya: `DOC-CONTROL\sop\sop-operasional-gudang.docx` (Word),
`finance\laporan-bulanan.xlsx` (Excel), `hr\form-pengajuan-cuti.pdf`, dan
`sop\catatan-rapat-mingguan.txt`. Untuk mencoba simpan tanpa lewat tiket,
`WORK-AREA\LATIHAN\contoh-edit-langsung.docx` boleh diedit langsung.

File dummy dibuat oleh `gateway/demo_docs.py` (docx/xlsx/pdf valid, tanpa
dependensi tambahan) dan ditulis ulang oleh `seed.py` / `reset_demo_files()`.
Kalau Samba mati (sandbox tanpa systemd), jalankan `smbd -D`; konfigurasinya
`/etc/samba/smb.conf`.

## Pratinjau dokumen di browser

Tombol **Pratinjau** membuka modal yang merender file langsung di browser tanpa
mengunduh: PDF lewat penampil PDF bawaan, gambar raster, teks/CSV (512 KB
pertama), Word (DOCX), dan Excel (XLSX/XLS). DOCX diubah ke HTML oleh
mammoth.js; XLSX/XLS dirender per sheet oleh SheetJS. Kedua library di-vendor
lokal (`assets/vendor/mammoth.browser.min.js` dan
`assets/vendor/xlsx.full.min.js`) supaya tetap jalan tanpa internet di NAS.
Tombol **Buka di tab baru** tersedia dari modal.

- **Abolish dokumen (soft delete)**: pegawai mengajukan abolish dari daftar
  dokumen (tombol **Ajukan abolish**, alasan wajib) — alurnya sama seperti
  permintaan edit. Dokumen Control meninjau di antrean **Pengajuan abolish**:
  bila disetujui, file **dipindah** ke arsip internal `abolished/` (tidak
  dihapus permanen) dan dokumen disembunyikan dari daftar utama; bila ditolak,
  dokumen tetap utuh. Semua abolish tercatat di **Arsip abolished** dan bisa
  di-**restore** kapan saja oleh Dokumen Control (file kembali ke posisi
  asalnya). Dokumen yang sedang di-checkout tidak bisa diajukan/disetujui
  abolish-nya, dan dokumen yang sudah diabolish tidak bisa diajukan edit,
  dipratinjau, atau di-redeem tokennya.
- Halaman pegawai: kolom **Pratinjau** di daftar dokumen, di daftar unggahan
  (pending memakai file staging, approved memakai dokumen resmi), dan pratinjau
  file yang baru dipilih sebelum diunggah (lokal, tanpa request ke server).
- Dokumen Control: antrean permintaan edit, antrean dokumen baru, dan setiap
  file di penjelajah (`Pratinjau` di samping `Buka`).
- IT: kolom aksi di tabel **Dokumen otoritatif**.
- Otorisasi tetap di server: pegawai hanya bisa mempratinjau dokumen
  departemennya sendiri (`403`), pemilik unggahan/DC/IT untuk file staging, dan
  penjelajah hanya untuk DC/IT. File di `/api/doc-file` dan pratinjau dikirim
  dengan `X-Content-Type-Options: nosniff`.
- DOCX/XLSX/XLS dikirim inline apa adanya lalu dirender di sisi klien; tidak
  pernah dimasukkan sebagai HTML ke origin aplikasi. Format lain yang tidak
  didukung (DOC/PPTX, HTML, SVG) dibalas `415 preview_unsupported` dan UI
  menampilkan fallback agar tidak ada konten aktif yang jalan di origin
  aplikasi.

## Pemindaian antivirus (ClamAV)

Semua file yang diunggah lewat **Unggah dokumen baru** dipindai sebelum
dicatat sebagai permintaan. Kalau terinfeksi, file dihapus dari staging, tidak
ada baris `new_document_requests` yang dibuat, dan audit mencatat
`uploaddoc.blocked`. Dokumen yang lolos pindai menyimpan hasilnya di kolom
`scan_status`/`scan_engine`/`scan_detail`/`scanned_at` dan tampil di antrean
Dokumen Control.

Konfigurasi lewat environment (semua opsional):

| Variabel | Default | Arti |
|---|---|---|
| `DOCGW_AV_MODE` | `auto` | `auto` (coba clamd lalu clamscan), `clamd`, `clamscan`, `off` |
| `DOCGW_AV_HOST` | `127.0.0.1` | host daemon clamd |
| `DOCGW_AV_PORT` | `3310` | port clamd |
| `DOCGW_AV_TIMEOUT` | `30` | detik; batas baca/streaming dan `clamscan` |
| `DOCGW_AV_BINARY` | `clamscan` | path/nama binary untuk mode clamscan |
| `DOCGW_AV_REQUIRED` | `1` | `1` = tolak unggahan (`503`) bila pemindai tidak bisa dipakai; `0` = terima tapi tandai `UNAVAILABLE` |

Catatan:

- Mode `clamd` memakai TCP `INSTREAM`, jadi container gateway dan clamd tidak
  perlu berbagi volume. Ukuran stream default clamd (25 MB) sudah di atas batas
  unggah 20 MB.
- `clamscan` menjalankan proses baru per file: sederhana, tapi lebih lambat.
  Cocok untuk NAS yang tidak boleh menjalankan daemon tambahan.
- Mode `off` hanya untuk demo: UI menampilkan “Pemindaian: dilewati”.
- Yang dipindai adalah **unggahan dokumen baru**. File hasil edit (submit sesi)
  belum dipindai balik — lihat bagian keterbatasan di bawah.

Langkah instalasi ClamAV + seluruh stack di NAS ada di
**[docs/INSTALL-NAS.md](docs/INSTALL-NAS.md)**.

## Buka langsung sekali klik (`editgw://`)

Browser tidak mengizinkan halaman http membuka `file://`/UNC secara langsung,
dan skema `ms-word:` tidak menerima path file. Karena itu tombol **Buka file**
memakai protocol handler kecil milik sendiri.

### Cara tercepat: satu file, dobel klik

Dari `/administrator` klik **Unduh installer (1 file)** (`GET /api/client/setup.cmd`).
Yang terunduh adalah `Pasang-EditGateway.cmd` (±5 KB) yang sudah membawa:

- kedua script helper (ditanam sebagai base64 di dalam file), dan
- path WORK-AREA dari setelan di halaman IT (atau `--smb-base` server).

Dobel klik file itu di PC Windows → helper langsung terpasang untuk user yang
sedang login (`%LOCALAPPDATA%\EditGateway` + `HKCU\Software\Classes\editgw`),
tanpa admin, tanpa PowerShell, tanpa ekstrak. Kalau path belum diset,
installer menanyakan path share sekali saat dijalankan.

### Path share bisa diubah IT tanpa restart

Di kartu **Helper buka file** halaman `/administrator` ada dua kolom path:
**Root dokumen (DOC-CONTROL)** dan **Workspace (WORK-AREA)**, plus tombol
**Simpan path** (`POST /api/settings`). Hanya role ADMIN yang bisa menyimpannya
(user lain ditolak `403`); nilainya masuk tabel `settings` dan audit log.

- Beberapa saat setelah disimpan, `/api/config` mengembalikan path baru, jadi
  tombol **Buka file** dan **salin path** di halaman pegawai langsung memakai
  path tersebut — tidak perlu restart gateway.
- Installer yang diunduh setelah penyimpanan ikut membawa path baru; installer
  lama di PC tetap memakai path lamanya sampai dijalankan ulang.
- Path kosong = belum diatur (installer menanyakan, UI menampilkan path relatif).
- Format: UNC `\\NAS\SHARE[\sub]` atau drive `W:[\sub]`; selain itu ditolak
  `400 invalid_path`. Trailing backslash dirapikan otomatis.
- Path ini hanya dipakai untuk menampilkan/mengirim lokasi ke PC pegawai; tidak
  mengubah ACL share di NAS.

Selain path SMB, kartu **Folder di server (mount NAS)** mengatur folder fisik
`DOC-CONTROL` dan `WORK-AREA` yang dipakai gateway (`doc_root`/`work_root`).
Folder harus sudah ada dan bisa ditulis proses gateway; perubahan langsung
dipakai tanpa restart dan disimpan di database, jadi tetap berlaku saat gateway
dijalankan ulang. Tombol **Pilih…** di tiap kolom membuka penjelajah folder
server (`GET /api/settings/browse`) berisi sub-folder saja — file tidak
ditampilkan — dengan tombol pintas `volume1`, `nas`, `mnt`, `media`, dan folder
yang sedang aktif, jadi path tidak perlu diketik panjang. Pindah ke NAS produksi
cukup arahkan dua folder itu ke `/volume1/DOC-CONTROL` dan
`/volume1/WORK-AREA` dari halaman IT. Kalau folder tersimpan belum ada saat
start (mis. mount belum terpasang), gateway memakai folder default `--data-dir`
dan menulis peringatan di log.

Folder yang dipilih biasanya sudah berisi dokumen. Saat **Simpan folder**, isi
folder DOC-CONTROL langsung dipindai dan file yang belum terdaftar dibuatkan
baris dokumen (`documents`), jadi muncul di daftar dokumen tanpa perlu diunggah
ulang. Struktur asli di NAS dipakai apa adanya: folder level pertama dianggap
folder departemen dan subfoldernya jenis dokumen
(`1.1. DOKUMEN PRW/FINANCE/2. LAPORAN/laporan.xlsx`). Departemen yang belum ada
dibuat otomatis dengan nama = nama folder, jadi nama folder itu langsung menjadi
departemen pilihan akun pegawai; folder yang cocok dengan kode atau nama
departemen yang sudah ada (`FIN`, `Finance`, `FINANCE`) memakai departemen itu.
Folder departemen disimpan di kolom **folder** pada halaman IT dan bisa diubah
kapan saja. Dokumen lama yang belum punya departemen ikut dilengkapi saat
sinkron, dokumen yang sudah ada tidak diubah, file tersembunyi dan file kunci
Office (`~$...`) dilewati, begitu juga metadata Synology (`@eaDir`, folder
internal berawalan `@`/`#recycle`, dan stream `...@SynoEAStream` yang muncul
sebagai file terpisah saat share dibaca lewat SMB — isinya metadata, bukan
dokumen, sehingga Word/Excel tidak bisa membukanya; variasi nama seperti
`...@@SynoEAStream` atau spasi di ujung juga dikenali), dan satu kali pindai
dibatasi 2000 file. Dokumen yang terlanjur
terdaftar dari file stream otomatis dipindahkan ke file aslinya (path, hash,
dan judulnya dirapikan) setiap kali daftar dokumen/folder dibuka, jadi tidak
perlu menunggu sinkron; pratinjau yang masih memakai path `...@SynoEAStream`
juga diarahkan ke file aslinya, dan salinan sesi edit tidak lagi memakai nama
file metadata. Bila folder departemen di halaman IT sudah tidak cocok dengan
NAS (misalnya foldernya diganti nama), tampilan folder menebak foldernya dari
path dokumen departemen itu supaya struktur folder tetap tampil.
Untuk file
yang ditambahkan langsung di NAS setelahnya, klik **Daftarkan dokumen di folder**
(`POST /api/documents/sync`). Unggahan baru yang disetujui Dokumen Control
disimpan di `<folder departemen>/<jenis dokumen>/`; folder jenis dokumen yang
sudah ada dipakai ulang, termasuk bila namanya berpenomoran (`2. LAPORAN`).

Saat gateway jalan di Docker, container hanya melihat folder yang di-mount —
karena itu `docker-compose.yml` memount **induk volume sekali** (`/volume1:/nas`),
bukan tiap folder dokumen. Semua folder di bawah volume itu lalu muncul di
pemilih folder halaman IT sebagai `/nas/...` (mis.
`/nas/PR-DATA/PUBLIC/11. SISTEM/DOKUMEN`). IT cukup memilih foldernya di
halaman IT dan menekan **Simpan folder**; mengganti folder, pindah ke share
lain, atau menambah folder baru tidak perlu mengedit `docker-compose.yml`
maupun restart container. `DOC-CONTROL` dan `WORK-AREA` tetap harus dua folder
terpisah (tidak sama atau saling bersarang).

Kalau kebijakan keamanan mengharuskan mount per share, bind mount kedua share
saja; pemilih folder tetap dipakai untuk path yang terlihat container.

Kalau Windows menampilkan *Windows protected your PC*: **More info** →
**Run anyway**. Atau klik kanan file → Properties → centang **Unblock** → OK.

### Cara manual (zip)

`GET /api/client/package` → `editgw-client.zip` (dua script + `BACA-SAYA.txt`).
Setelah diekstrak, pasang **sekali per PC/user** (tanpa admin, cukup user biasa):

```powershell
# dari folder hasil ekstrak di PC user
powershell -ExecutionPolicy Bypass -File .\install-editgw.ps1 -WorkArea '\\NAS\WORK-AREA'
```

Setelah itu `editgw://` terdaftar di `HKCU\Software\Classes` dan mengarah ke
`%LOCALAPPDATA%\EditGateway\open-editgw.ps1`. Script pembuka:

- hanya menerima path di bawah `-WorkArea` (whitelist) dan menolak `..`;
- mengecek file benar-benar ada;
- membuka file dengan aplikasi default (`Start-Process`), jadi Word/Excel
  langsung membuka file SMB-nya dan Ctrl+S menulis ke share.

Untuk banyak PC, deploy `install-editgw.ps1` lewat GPO/logon script dengan
`-WorkArea` share produksi. Sekali terpasang, pegawai cukup klik **Buka file**
(tanpa copy path).

## UI (Tailwind CSS)

Semua halaman memakai **Tailwind CSS** dengan design system kecil di
`src/app.css` (komponen `.card`, `.btn`, `.badge`, `.table-wrap`, dst. ditulis
pakai `@apply`). CSS hasil build **di-commit** sebagai
`gateway/static/assets/app.css`, jadi server tetap jalan tanpa Node/build step
saat runtime.

Setelah mengubah `src/app.css`, `tailwind.config.js`, atau markup di
`gateway/static/**`, bangun ulang CSS-nya:

```bash
npm install          # sekali saja (devDependency: tailwindcss)
npm run build:css    # tulis ulang gateway/static/assets/app.css (minified)
```

`node_modules/` tidak ikut di-commit maupun disalin ke image Docker — hanya file
CSS hasil build yang dipakai container.

### Cache aset & service worker

`gateway/static/sw.js` menyimpan shell dan aset untuk mode offline. Aset statis
memakai strategi **network-first** (cache hanya cadangan saat offline), jadi
perubahan UI langsung terlihat tanpa perlu menghapus cache browser. Jika daftar
file di `SHELL` berubah (file shell baru), naikkan `CACHE_NAME` di `sw.js`.
Setelah service worker baru mengambil alih, `pwa-install.js` memuat ulang tab
sekali secara otomatis. Bila browser masih memegang versi sangat lama, lakukan
hard refresh sekali (Ctrl+Shift+R).

Tombol **Pasang app** di header selalu tampil di halaman peran. Kalau browser
memberi prompt install resmi, klik tombol langsung memasang; kalau tidak (mis.
prompt sudah ditolak), dialog menampilkan langkah install sesuai platform
(Chrome/Edge desktop, Android, iOS) plus tombol **Salin alamat** untuk bookmark.
PWA hanya bisa dipasang lewat **HTTPS** atau `localhost` — batasan browser, bukan
aplikasi. Saat diakses lewat `http://<IP-NAS>`, dialog menjelaskan hal ini dan
menyarankan mengaktifkan reverse proxy HTTPS (lihat `docs/INSTALL-NAS.md`).

## Struktur

```
run.py                  entry point server
demo.py                 demo alur lewat API
gateway/db.py           skema SQLite + koneksi per-thread (BEGIN IMMEDIATE)
gateway/service.py      aturan: request, token, checkout, submit, expiry
gateway/antivirus.py    pemindaian ClamAV (clamd/clamscan) untuk unggahan
gateway/storage.py      operasi file: copy out/in, snapshot, konflik, arsip, abolish/restore
gateway/server.py       HTTP API + serve UI
gateway/worker.py       worker expiry
client/install-editgw.ps1  pasang protocol handler editgw:// (sekali per PC)
client/open-editgw.ps1     buka file SMB dari link editgw://
gateway/static/index.html          halaman pemilih peran
gateway/static/user.html           dashboard pegawai
gateway/static/doc-control.html    dashboard dokumen control
gateway/static/administrator.html  dashboard IT
src/app.css             sumber Tailwind (design system, @apply komponen)
tailwind.config.js      konfigurasi Tailwind (content + tema)
gateway/static/assets/app.css      hasil build Tailwind (di-commit)
gateway/static/assets/app.js       API client, dialog, toast, countdown
gateway/static/assets/*.js         logika per halaman
tests/test_flow.py      test end-to-end
tests/test_antivirus.py test unit pemindai virus (tanpa ClamAV)
docs/INSTALL-NAS.md     panduan instalasi di NAS (Docker + ClamAV)
Dockerfile, docker-compose.yml
```

## Peta ke NAS

POC memakai folder lokal, tapi strukturnya sama dengan rencana produksi:

| POC | Produksi |
|---|---|
| `data/shares/DOC-CONTROL` | `/volume1/DOC-CONTROL` (user: RO, `svc-editgw`: RW) |
| `data/shares/WORK-AREA` | `/volume1/WORK-AREA` (user: RW hanya subfoldernya) |
| `data/internal/versions` | folder versi milik service (tidak di-share ke user) |
| `data/internal/conflicts` | hasil edit yang bentrok, untuk diperiksa doc control |
| `data/gateway.db` | volume docker terpisah |

Docker (sudah diuji build + run, lihat catatan di bawah):

```bash
docker compose up -d --build     # http://127.0.0.1:8080
```

Compose ikut menjalankan **ClamAV** (`clamav/clamav:stable`) dan gateway
menunggu daemon itu sehat sebelum start, jadi unggahan selalu punya pemindai.
Start pertama mengunduh basis signature (~300 MB, 2-5 menit) ke volume
`clamav-db`. Container **tidak** membuat akun atau dokumen demo: database
kosong, lalu wizard `/setup` membuat akun ADMIN pertama (data demo hanya
muncul kalau `run.py` dijalankan manual dengan `--seed`). Tanpa Docker,
pasang ClamAV di host lalu jalankan gateway dengan `DOCGW_AV_MODE=clamd`;
untuk demo cepat boleh `DOCGW_AV_MODE=off`.

Di Container Manager, mount induk volume NAS (`/volume1:/nas`) dan folder data
sekali, jalankan proses sebagai UID yang punya ACL RW hanya di kedua share itu,
lalu pilih folder `DOC-CONTROL`/`WORK-AREA` dari halaman IT. Contoh compose
lengkapnya ada di **[docs/INSTALL-NAS.md](docs/INSTALL-NAS.md)**.

## Keamanan untuk produksi

Yang sudah diperkeras:

- **Login wajib** — bukan lagi header `X-Actor`. Sesi berupa Bearer token acak;
  di database hanya disimpan hash SHA-256-nya, kedaluwarsa mengikuti
  `DOCGW_SESSION_HOURS` (default 12 jam), dan semua sesi akun dicabut saat
  password direset/diganti, role berubah, atau akun dinonaktifkan.
- **Satu perangkat per akun**: akun hanya boleh punya satu sesi aktif. Login
  dari perangkat lain ditolak `409 session_active` selama sesi lama belum
  logout atau kedaluwarsa, sehingga akun tidak bisa dipakai bersamaan.
  ADMIN memantau sesi aktif (pengguna, perangkat, IP, waktu login, aktivitas
  terakhir, sisa waktu) dan mencabutnya dari **Administrator → Pengguna →
  Sesi login aktif**; percabutan dicatat di audit (`auth.session_revoked`).
- **Password** disimpan dengan PBKDF2-HMAC-SHA256 (260.000 iterasi, salt acak).
  Hash lama (SHA-256 cepat) otomatis di-upgrade saat login berikutnya.
  Minimal 8 karakter dan tidak boleh sama dengan username.
- **Throttle login**: 5 kegagalan per akun+IP atau 20 per IP dalam 15 menit
  → `429 too_many_attempts`; kegagalan dicatat di audit (`auth.login_failed`).
- **Token dokumen** hanya ditampilkan sekali saat disetujui; yang tersimpan di
  `tokens` cuma hash. Daftar token tidak bisa lagi membocorkan token mentah.
- **Paksaan input**: body HTTP dibatasi 32 MB, API POST wajib JSON, panjang
  judul/alasan unggahan dibatasi, dan nama file staging dirapikan/dipendekkan.
- **Header keamanan** di semua respons: `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: no-referrer`,
  `Permissions-Policy`, plus CSP ketat untuk halaman (script/style inline milik
  aplikasi sendiri diizinkan; tidak ada sumber eksternal).
- Endpoint `/api/users` dan installer `/api/client/*` tidak lagi publik.

Yang **masih** harus dilakukan IT sebelum produksi:

- **HTTPS**: terminasi TLS di reverse proxy NAS (DSM/nginx) dan arahkan ke
  gateway; jangan buka port plain HTTP ke LAN. Sesi di browser disimpan di
  `localStorage`, jadi XSS adalah risiko utama — CSP di atas membantu, tapi
  HTTPS wajib.
- **SSO/LDAP** bila perusahaan memintanya: alur `login`/`users`/`role` sudah
  terpusat di `Gateway`, tinggal mengganti sumber identitas.
- **Konsol SQL** (`/api/db/query`, backup/restore) sengaja hanya untuk ADMIN.
  Batasi akses halaman Administrator ke jaringan IT/VPN; konsol ini bisa
  mengubah seluruh data.
- **Password SMTP** tersimpan di tabel `settings` sebagai teks biasa (tidak
  pernah dikirim balik ke browser). Kalau backup database bocor, ganti
  kredensial SMTP.
- Untuk demo saja: `DOCGW_ALLOW_ACTOR_HEADER=1` mengaktifkan kembali header
  `X-Actor` tanpa login. Jangan pernah dipakai di produksi.
- **Notifikasi**: email SMTP dan lonceng dalam aplikasi sudah ada; belum ada
  pengingat H-1 expiry atau kanal WhatsApp.
- **Antivirus**: unggahan dokumen baru sudah dipindai ClamAV; file hasil edit
  yang ditulis balik lewat submit **belum** dipindai (rencana: pindai staging
  hasil edit sebelum `write_back`).
- **Editor in-browser**: tidak ada editor dokumen di browser. User membuka
  file kerja dari share SMB di aplikasi desktop (Word/Excel) lewat helper
  `editgw://`. "1x edit" berarti satu sesi checkout, bukan satu kali save.
- **SQLite single node**: cukup untuk POC dan satu NAS. Kalau nanti multi-node,
  pindah ke Postgres (constraint & partial index-nya sudah kompatibel).
- **Retensi versi**: snapshot dibuat, tapi belum ada kebijakan hapus otomatis.

## Catatan pengujian di mesin ini

- `python3 -m unittest discover -s tests -v` → **62 test lulus** (termasuk
  pemindaian upload: bersih, terinfeksi, pemindai tidak tersedia, inisialisasi
  akun admin produksi tanpa data demo, pratinjau: inline PDF, isolasi
  departemen, file staging, traversal, format yang ditolak, serta regresi
  keamanan di `tests/test_security.py`).
- Pemindaian `clamd` sungguhan tidak diuji di sandbox ini (tidak ada ClamAV);
  yang diuji adalah parsing balasan clamd dan jalur `clamscan` lewat binary
  palsu, plus perilaku gagal-tertutup saat pemindai tidak ada.
- `demo.py` dijalankan ke server `python3 run.py` (port 8099) dan ke container
  (port 8098): token terbit, copy-out, submit, hash berubah, audit tercatat.
- `docker build` sukses; container dijalankan dengan `--network host` karena
  sandbox ini menolak network namespace bridge (batasan host, bukan image).
  `docker compose up` dengan port mapping belum bisa diverifikasi di sini.
- Endpoint unduh/unggah sudah dihapus; test memastikan `GET/POST
  /api/checkouts/:id/file` mengembalikan 404 dan submit tetap berjalan.
- Helper `editgw://` belum diuji di Windows dari sandbox Linux ini (tidak ada
  PowerShell/Windows). Yang diuji di sini: server mengirim path SMB + link
  `editgw://` di halaman, dan sintaks JS lolos `node --check`. Uji klik
  sungguhan perlu dilakukan di PC Windows yang sudah memasang helper.
- Keempat halaman dirender di Chromium headless dengan aktor masing-masing:
  data dokumen, antrean, sesi, dan audit terisi tanpa error JavaScript, dan
  sintaks semua file JS lolos `node --check`. Klik-per-klik end-to-end di
  browser sungguhan belum diotomatiskan.
