# Instalasi Document Control Gateway di NAS

Panduan ini memasang gateway di NAS dengan Docker (Synology **Container
Manager** atau QNAP **Container Station**), termasuk ClamAV sebagai pemindai
virus untuk unggahan dokumen baru.

Yang dihasilkan:

- Web gateway di `http://<IP-NAS>:8080` (sebaiknya di belakang HTTPS).
- Dua share SMB: `DOC-CONTROL` (dokumen otoritatif, read-only untuk user) dan
  `WORK-AREA` (salinan kerja yang boleh diedit user).
- Database + versi/konflik/arsip di folder data aplikasi.
- ClamAV (`clamav/clamav`) sebagai sidecar; unggahan dipindai via TCP `clamd`
  port 3310 sebelum masuk antrean Dokumen Control.

Ringkasan waktu: **30-45 menit**, ditambah 2-5 menit start pertama ClamAV
(mengunduh basis signature).

---

## 1. Yang perlu disiapkan

| Kebutuhan | Keterangan |
|---|---|
| NAS dengan Docker | Synology DSM 7.2+ (Container Manager) atau QNAP (Container Station) |
| CPU / RAM | 2 core, **minimum 4 GB RAM** (ClamAV butuh ±1 GB; gateway ±100 MB) |
| Disk | 10 GB kosong + ruang untuk share dokumen dan snapshot versi |
| Akses admin | Akun admin DSM/QNAP + SSH aktif |
| Jaringan | NAS bisa internet untuk pull image dan update signature ClamAV |
| Port | `8080` (LAN), `443`/`80` bila memakai reverse proxy HTTPS |
| Akun layanan | User lokal NAS untuk menjalankan container, mis. `svc-editgw` |
| Share | `DOC-CONTROL` dan `WORK-AREA` |
| Untuk user | Windows + akses SMB ke `WORK-AREA` (helper `editgw://` dibahas di README) |

Yang **tidak** dibutuhkan: Python/Node di NAS, database server terpisah
(SQLite sudah cukup untuk satu NAS), atau domain publik.

---

## 2. Siapkan share dan izin (Synology)

Contoh memakai volume `volume1`. Sesuaikan bila volume Anda berbeda.

### 2.1 Buat shared folder

Control Panel → **Shared Folder** → **Create**:

1. `DOC-CONTROL`
   - Lokasi: `volume1`
   - **Jangan** aktifkan "Hide this shared folder in My Network Places" bila
     Dokumen Control perlu membukanya dari Windows.
   - Enkripsi opsional.
2. `WORK-AREA`

Lalu buat folder data aplikasi (bukan shared folder):

```bash
sudo mkdir -p /volume1/docker/edit-gateway/data
```

### 2.2 Buat akun layanan

Control Panel → **User & Group** → **Create** → user `svc-editgw`.

- Beri password kuat; login DSM tidak perlu untuk akun ini (bisa dinonaktifkan
  setelah instalasi).
- Catat UID/GID-nya lewat SSH:

```bash
id svc-editgw
# contoh: uid=1026(svc-editgw) gid=100(users) groups=100(users),...
```

Simpan angka `uid` dan `gid`; dipakai di `docker-compose.yml` (`user:`).

### 2.3 Atur izin share

Control Panel → **Shared Folder** → pilih folder → **Edit** → **Permissions**:

| Share | Siapa | Izin |
|---|---|---|
| `DOC-CONTROL` | `svc-editgw` | **Read/Write** |
| `DOC-CONTROL` | group user pegawai | **Read-only** |
| `DOC-CONTROL` | user lain | No access |
| `WORK-AREA` | `svc-editgw` | **Read/Write** (seluruh share) |
| `WORK-AREA` | tiap pegawai | Read/Write **hanya di subfoldernya** |
| `/volume1/docker/edit-gateway` | `svc-editgw` | **Read/Write** |

Untuk `WORK-AREA`, buat dulu subfolder per user (mis. `WORK-AREA/budi`) lewat
File Station, lalu atur izin per folder (File Station → klik kanan folder →
**Properties** → **Permission**): user yang bersangkutan Read/Write, user lain
No access. Gateway tetap bisa menulis ke semua folder karena `svc-editgw` punya
akses ke seluruh share.

> Inti keamanannya: user **tidak pernah** membuka `DOC-CONTROL` langsung dan
> tidak bisa membaca folder kerja user lain.

---

## 3. Ambil kode aplikasi

Lewat SSH di NAS:

```bash
cd /volume1/docker
sudo git clone https://github.com/elkanetwork21/doc-control.git edit-gateway
sudo chown -R svc-editgw:users /volume1/docker/edit-gateway
cd edit-gateway
```

Alternatif tanpa Git: unduh ZIP repo, upload lewat File Station, ekstrak ke
`/volume1/docker/edit-gateway` (harus berisi `Dockerfile`, `run.py`,
`gateway/`, `docker-compose.yml`).

Aktifkan SSH sementara: Control Panel → **Terminal & SNMP** → Enable SSH
service. Matikan lagi setelah selesai.

---

## 4. Konfigurasi compose untuk NAS

Ganti isi `docker-compose.yml` dengan versi produksi berikut. Perubahan dari
versi POC: mount volume NAS, `user:` sesuai `svc-editgw`, wizard penyiapan awal
untuk membuat akun admin, dan ClamAV sidecar. Folder dokumen **tidak** di-mount
satu per satu: cukup induk volumenya sekali, lalu IT memilih foldernya dari
halaman `/administrator`.

```yaml
services:
  gateway:
    build: .
    container_name: edit-gateway
    restart: unless-stopped
    # UID:GID dari `id svc-editgw` — supaya file di share dimiliki akun layanan.
    user: "1026:100"
    depends_on:
      clamav:
        condition: service_healthy
    ports:
      - "8080:8080"          # batasi ke LAN lewat firewall DSM
    environment:
      TZ: Asia/Jakarta
      DOCGW_AV_MODE: clamd
      DOCGW_AV_HOST: clamav
      DOCGW_AV_PORT: "3310"
      DOCGW_AV_REQUIRED: "1"
      # Path SMB yang tampil di UI & dikirim ke helper Windows:
      WORK_AREA_SMB: '\\NAS\WORK-AREA'
    volumes:
      # Induk volume di-mount sekali. Setelah ini, folder DOC-CONTROL/WORK-AREA
      # (atau folder lain di volume1) dipilih IT dari halaman IT lewat pemilih
      # folder — tidak perlu mengedit compose atau restart container lagi.
      - /volume1:/nas
      - /volume1/docker/edit-gateway/data:/data
    command: ["python3", "run.py", "--data-dir", "/data",
              "--host", "0.0.0.0", "--port", "8080"]
    healthcheck:
      test: ["CMD", "python3", "-c",
             "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)"]
      interval: 30s
      timeout: 5s
      retries: 3

  clamav:
    image: clamav/clamav:stable
    container_name: edit-gateway-clamav
    restart: unless-stopped
    environment:
      # clamd harus listen di semua interface container agar bisa diakses
      # gateway lewat hostname service "clamav".
      CLAMD_CONF_TCPAddr: "0.0.0.0"
    volumes:
      - clamav-db:/var/lib/clamav
    healthcheck:
      test: ["CMD", "clamdcheck.sh"]
      interval: 30s
      timeout: 10s
      retries: 10
      start_period: 360s

volumes:
  clamav-db:
```

Catatan konfigurasi:

- Start pertama membuka **wizard penyiapan awal** di `/setup`: akun
  administrator, path jaringan, lalu ringkasan. Wizard hanya membuat satu akun
  ADMIN — tidak ada departemen, tipe dokumen, atau file demo. Setelah login,
  isi departemen dan tipe dokumen dari halaman Administrator. Setelah selesai
  wizard terkunci (penanda `initialized_at`), jadi user yang dihapus tidak
  muncul kembali saat restart.
- Image default **tidak** menjalankan `--seed`, jadi instalasi baru tidak punya
  akun (`budi`, `sari`, `dewi`, `it`) maupun dokumen demo. `--seed` hanya untuk
  pengembangan lokal.
- Untuk instalasi otomatis/headless, `--init` + env `DOCGW_ADMIN_PASSWORD`
  masih tersedia: tambahkan `--init` ke `command` dan password ke `.env`,
  lalu hapus keduanya setelah start pertama berhasil.
- `user: "1026:100"` harus cocok dengan `id svc-editgw`; kalau tidak, container
  tidak bisa menulis ke share (`Permission denied`).
- `WORK_AREA_SMB` hanya untuk tampilan/helper Windows; tidak mengubah ACL.
- Folder apa pun di bawah `/volume1` terlihat di pemilih folder halaman IT
  sebagai `/nas/...` — pilih langsung dari UI, mis. `/nas/PR-DATA/PUBLIC/11.
  SISTEM/DOKUMEN`. Tidak ada bind mount tambahan per folder.
  `WORK-AREA` harus folder lain yang terpisah (tidak di dalam DOC-CONTROL),
  mis. `/nas/WORK-AREA` atau `/nas/PR-DATA/PUBLIC/11. SISTEM/WORK-AREA`.
- Karena seluruh volume terlihat container, pastikan ACL akun `svc-editgw`
  hanya memberi akses ke share yang memang dibutuhkan (Control Panel →
  Shared Folder → Permissions). Kalau kebijakan mengharuskan mount per share,
  bind mount kedua share saja seperti versi sebelumnya — pilihan folder di
  halaman IT tetap berjalan untuk path yang terlihat.
- Ukuran unggahan dibatasi 20 MB di aplikasi; default `StreamMaxLength` clamd
  (25 MB) sudah mencukupi.
- Jangan jalankan dua container gateway dengan folder `data` yang sama
  (SQLite single-writer).

---

## 5. Build dan jalankan

```bash
cd /volume1/docker/edit-gateway
sudo docker compose up -d --build
```

Di Synology, perintah yang sama bisa dijalankan lewat **Container Manager →
Project → Create** dengan path `/volume1/docker/edit-gateway` (pilih
`docker-compose.yml`); project akan otomatis build dan start.

Pantau start pertama (ClamAV mengunduh signature ±300 MB). Image resmi sudah
memasang healthcheck `clamdcheck.sh`; compose hanya memperpanjang masa tunggunya:

```bash
sudo docker compose ps
sudo docker compose logs -f clamav     # tunggu "clamd is ready"/healthcheck
sudo docker compose logs --tail=50 gateway
```

`gateway` sengaja menunggu `clamav` sehat (`depends_on: service_healthy`),
supaya tidak ada jendela waktu unggahan diterima tanpa pemindai. Start pertama
bisa 2-5 menit; setelah signature tersimpan di volume `clamav-db`, restart
berikutnya cepat.

Cek health dari NAS:

```bash
curl -s http://127.0.0.1:8080/api/health
# {"ok": true, "antivirus": {"mode": "clamd", "engine": "clamd", "required": true}}
```

Kalau `engine` bukan `clamd`, jangan lanjut: lihat bagian Troubleshooting.

---

## 6. Penyiapan awal lewat wizard

1. Buka `http://<IP-NAS>:8080` → otomatis diarahkan ke `/setup`.
2. **Akun administrator**: username (default `admin`), nama, dan password kuat.
3. **Path jaringan**: isi Root dokumen `\\NAS\DOC-CONTROL` dan Workspace
   `\\NAS\WORK-AREA` (boleh dikosongkan dan diatur nanti).
4. **Ringkasan** → **Selesaikan penyiapan**. Akun langsung masuk ke halaman
   Administrator.
5. Di `/administrator`, buat user pegawai (role USER + departemen) dan user
   Dokumen Control. Sesuaikan departemen/tipe dokumen bila perlu; path share
   masih bisa diubah di kartu **Path dokumen & workspace**, dan folder fisik di
   kartu **Folder di server** → **Pilih…** (isi `/nas/DOC-CONTROL` dan
   `/nas/WORK-AREA`).
6. Buka `/doc-control` sebagai user Dokumen Control: pastikan antrean kosong
   dan penjelajah dokumen menampilkan isi `DOC-CONTROL`.
7. Buka `/user` sebagai pegawai: unggah satu dokumen uji, setujui di
   `/doc-control`, lalu coba alur minta edit → token → redeem → buka file →
   submit.
8. Pasang helper `editgw://` di PC Windows (unduh installer dari
   `/administrator`). Detailnya ada di README bagian **Buka langsung sekali
   klik**.

---

## 7. Uji pemindaian virus

Gunakan file uji EICAR (bukan virus sungguhan) dari PC:

```bash
# Git Bash / WSL
printf '%s' 'X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*' > eicar.com
```

Unggah `eicar.com` lewat `/user` → **Unggah dokumen baru**. Hasil yang benar:

- Muncul pesan **"File ditolak: pemindai virus menemukan malware…"**.
- Antrean Dokumen Control tetap kosong.
- File tidak tersisa di staging (`/volume1/docker/edit-gateway/data/shares/internal/uploads`).
- Audit (`/doc-control` atau `/administrator`) mencatat `uploaddoc.blocked`
  beserta nama signature.

Unggah file normal (mis. PDF/DOCX) → harus masuk antrean dengan keterangan
**"Pemindaian clamd: bersih"**.

> Catatan: antivirus di PC bisa menghapus `eicar.com` lebih dulu. Kalau file
> langsung hilang, matikan real-time scan sementara atau jalankan uji ini dari
> folder yang dikecualikan.

---

## 8. HTTPS lewat reverse proxy DSM (disarankan)

Gateway sendiri hanya HTTP. Supaya password dan file tidak lewat jaringan
terbuka:

1. Control Panel → **Login Portal** → **Advanced** → **Reverse Proxy** →
   **Create**.
2. Source: `HTTPS`, hostname `dokumen.perusahaan.local`, port `443`.
3. Destination: `HTTP`, hostname `localhost`, port `8080`.
4. Control Panel → **Security** → **Certificate** → tambahkan sertifikat
   (Let's Encrypt bila ada domain publik, atau sertifikat internal) dan pasang
   di reverse proxy tersebut.
5. Aktifkan **HSTS** di tab Custom Header bila sudah yakin HTTPS stabil.
6. Firewall DSM: izinkan `443` dari LAN, dan batasi `8080` hanya dari
   `localhost`/LAN (jangan diekspos ke internet).

Akses pegawai menjadi `https://dokumen.perusahaan.local/`.

Setelah HTTPS aktif, tiap pegawai bisa mengklik **Pasang app** di header untuk
memasang gateway sebagai PWA (ikon di desktop/layar utama), tanpa mengetik
alamat IP lagi. PWA **hanya bisa dipasang lewat HTTPS atau localhost** — kalau
gateway dibuka lewat `http://<IP-NAS>`, tombol tetap ada tetapi dialog akan
menjelaskan bahwa IT perlu mengaktifkan HTTPS lebih dulu.

---

## 9. Backup dan upgrade

### Backup

Yang harus dicadangkan:

| Path | Isi |
|---|---|
| `/volume1/docker/edit-gateway/data/gateway.db` | user, dokumen, token, audit |
| `/volume1/docker/edit-gateway/data/internal/` | snapshot versi, konflik, arsip, staging |
| `/volume1/DOC-CONTROL` | dokumen otoritatif (sudah jadi data utama perusahaan) |
| `/volume1/docker/edit-gateway/docker-compose.yml` | konfigurasi |

Cara aman:

- **Hyper Backup** harian untuk folder `edit-gateway` dan share dokumen, atau
  snapshot Btrfs/Volume harian.
- Backup DB saat container jalan (tanpa menghentikan layanan):

```bash
sudo docker compose exec gateway python3 -c \
 "import sqlite3; s=sqlite3.connect('/data/gateway.db'); d=sqlite3.connect('/data/gateway.db.bak'); s.backup(d); d.close()"
```

- Kalau menyalin manual saat container berhenti, ikutkan `gateway.db-wal` dan
  `gateway.db-shm` atau hentikan container dulu.

Uji restore minimal sekali: hentikan stack, kembalikan folder data + share,
start ulang, lalu cek dokumen dan audit masih muncul.

### Upgrade aplikasi

```bash
cd /volume1/docker/edit-gateway
sudo git pull
sudo docker compose up -d --build
```

- Migrasi database berjalan otomatis saat start (`ALTER TABLE` untuk kolom
  baru, aman untuk DB lama).
- Container ClamAV tidak ikut di-rebuild; signature tetap diperbarui freshclam.
- Lakukan di luar jam sibuk; sesi edit yang sedang aktif tetap valid karena
  tersimpan di DB, tetapi beri tahu user untuk menyelesaikan submit.

---

## 10. Troubleshooting

| Gejala | Penyebab / solusi |
|---|---|
| `/api/health` → `antivirus.engine = "unavailable"` | Container `clamav` belum siap atau host salah. `docker compose ps`, `docker compose logs clamav`, `docker compose exec clamav clamdcheck.sh`. Pastikan `DOCGW_AV_HOST: clamav` (nama service, bukan `localhost`). |
| Unggahan ditolak `503 antivirus_unavailable` | Mode `clamd` tidak bisa dihubungi. Perbaiki ClamAV; jangan set `DOCGW_AV_REQUIRED=0` di produksi. |
| Unggahan ditolak `422 virus_detected` | Memang terdeteksi. Lihat `scan_detail` di UI/audit untuk nama signature. Bersihkan file lalu unggah ulang. |
| Gateway tidak pernah start, log menunggu `clamav` sehat | Start pertama mengunduh signature; tunggu 2-5 menit. Bila NAS tanpa internet, lihat bagian ClamAV offline di bawah. |
| `Permission denied` saat menulis share | `user:` di compose tidak cocok dengan `id svc-editgw`, atau ACL share belum memberi Read/Write ke akun itu. Perbaiki ACL lalu `docker compose up -d`. |
| Pemilih folder tidak menampilkan volume NAS | Bind mount `/volume1:/nas` belum ada di `volumes:` compose. Tambahkan sekali, `docker compose up -d`, lalu pilih `/nas/DOC-CONTROL` dan `/nas/WORK-AREA` dari halaman IT. Path host `/volume1/...` tidak pernah terlihat langsung dari container. |
| `database is locked` | Ada dua container/instance memakai folder `data` yang sama. Hentikan salah satu. |
| Port 8080 dipakai aplikasi lain | Ganti `ports` (mis. `"8090:8080"`) dan sesuaikan reverse proxy. |
| Halaman terbuka tapi API error 401 | Sesi login kedaluwarsa; login ulang. Untuk uji API manual pakai header `Authorization: Bearer <token>` (bukan `X-Actor`). |
| File demo/uang hilang setelah `--seed` | `--seed` menulis file demo ke `DOC-CONTROL`. Jangan pakai `--seed` di produksi; gunakan wizard penyiapan awal (atau `--init`). |
| Jam audit tidak sesuai | Set `TZ: Asia/Jakarta` dan sinkronkan waktu NAS (Control Panel → Regional Options → NTP). |

### ClamAV tanpa internet

Signature tidak bisa diunduh berarti pemindaian tidak akan siap. Pilihan:

1. **Siapkan basis signature di mesin lain yang online**:
   jalankan `clamav/clamav:stable` di mesin itu dengan volume, tunggu sehat,
   lalu salin isi `/var/lib/clamav` ke NAS (mis. ke
   `/volume1/docker/edit-gateway/clamav-db`) dan mount folder itu ke
   `/var/lib/clamav`. Update berkala dengan cara yang sama.
2. **Matikan pemindaian dengan sadar risiko**: `DOCGW_AV_MODE: off` dan hapus
   `depends_on` ClamAV. UI akan menandai setiap unggahan “belum dipindai”.
   Hanya untuk lingkungan uji.

---

## 11. QNAP (Container Station)

Alurnya sama, beda path dan tool:

1. Buat shared folder `DOC-CONTROL` dan `WORK-AREA` (biasanya di
   `/share/DOC-CONTROL`, `/share/WORK-AREA`).
2. Buat user `svc-editgw`, catat `id svc-editgw` lewat SSH.
3. Upload/clone repo ke `/share/Container/edit-gateway`.
4. Sesuaikan `docker-compose.yml`:
   - `user: "<uid>:<gid>"`
   - volume: `/share/DOC-CONTROL:/data/shares/DOC-CONTROL`,
     `/share/WORK-AREA:/data/shares/WORK-AREA`,
     `/share/Container/edit-gateway/data:/data`
5. Container Station → **Applications** → **Create** → tempel isi compose
   (atau `docker compose up -d --build` lewat SSH).
6. Sisanya identik: health check, wizard penyiapan awal, login admin, ClamAV,
   backup, reverse proxy QNAP (Control Panel → Applications → Reverse Proxy).

---

## 12. Checklist keamanan sebelum go-live

- [ ] Password administrator kuat dan tersimpan di password manager (bukan default).
- [ ] Tidak ada user demo (`budi`, `sari`, `dewi`, `it`) di database produksi.
- [ ] `DOCGW_AV_REQUIRED=1` dan `/api/health` menunjukkan `engine: clamd`.
- [ ] Pahami aturan **satu sesi per akun**: login dari perangkat lain ditolak
      selama sesi lama aktif; logout dulu atau tunggu `DOCGW_SESSION_HOURS`.
      Jika perangkat hilang, ADMIN mencabut sesinya dari **Administrator →
      Pengguna → Sesi login aktif** (perangkat, IP, login, aktivitas terakhir,
      dan sisa waktu tampil di situ).
- [ ] `DOC-CONTROL` read-only untuk pegawai; `WORK-AREA` per-user.
- [ ] Port 8080 hanya dari LAN; akses user lewat HTTPS reverse proxy.
- [ ] Pegawai sudah mencoba **Pasang app** lewat alamat HTTPS (PWA terpasang).
- [ ] Firewall NAS aktif, SSH dimatikan setelah instalasi.
- [ ] Backup harian berjalan dan pernah diuji restore.
- [ ] Audit log diperiksa berkala (`/administrator`).
- [ ] Catat: autentikasi aplikasi masih lokal (bukan DSM/LDAP/SSO). Jangan
      ekspos gateway ke internet sebelum integrasi identitas perusahaan
      ditambahkan.
