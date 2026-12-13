# 🚗 Smart Parking Exit Gate FT UNTIRTA (ALPR + RFID) — Capstone A7

Sistem pemantauan dan pengendalian **Gerbang Keluar Parkir Pintar (*Exit Gate Only*)** berbasis verifikasi ganda (**Dual-Factor Authentication / 2FA**) menggunakan **Automatic License Plate Recognition (ALPR)** dan **Kartu RFID 13.56 MHz**, dirancang khusus untuk lingkungan Fakultas Teknik Universitas Sultan Ageng Tirtayasa (**FT UNTIRTA**).

Sistem ini menggabungkan **Mini PC** sebagai pusat pemrosesan (*vision* AI, logika keputusan gerbang, server *web dashboard* & *live stream*, serta database lokal) dan mikrokontroler **ESP32** sebagai pengendali I/O perangkat keras gerbang (sensor *infrared* ganda, *push button*, *relay buzzer strobo*, motor servo palang, dan layar LCD I2C) melalui komunikasi **USB Serial 115200 baud**. Seluruh perangkat dirancang agar sanggup beroperasi secara mandiri menggunakan catu daya tenaga surya (**PLTS + Baterai 12V**) serta memiliki arsitektur **100% Offline-First** yang tetap berfungsi penuh meskipun koneksi internet terputus.

Di Mini PC produksi (Ubuntu), program gerbang berjalan sebagai service **systemd `smartgate`**, dan dashboard dapat diakses dari internet melalui **Cloudflare Tunnel → nginx → `main.py`**. **PostgreSQL lokal** adalah sumber data utama, sedangkan **Supabase** hanya berperan sebagai salinan cloud dan tempat penyimpanan pendaftaran portal `/register`.

---

## 📑 Daftar Isi

1. [Fitur Unggulan Sistem](#-fitur-unggulan-sistem)
2. [Arsitektur Sistem Menyeluruh](#-arsitektur-sistem-menyeluruh)
3. [Spesifikasi Perangkat Keras, Pinout & Catu Daya](#-spesifikasi-perangkat-keras-pinout--catu-daya)
4. [Protokol Komunikasi Serial Mini PC ↔ ESP32](#-protokol-komunikasi-serial-mini-pc--esp32)
5. [Pipeline Visi Komputer & Mesin ALPR](#-pipeline-visi-komputer--mesin-alpr)
6. [Alur Logika Verifikasi Ganda & Keselamatan Palang](#-alur-logika-verifikasi-ganda--keselamatan-palang)
7. [Arsitektur Database Lokal-First & Sinkronisasi Cloud](#-arsitektur-database-lokal-first--sinkronisasi-cloud)
8. [Web Dashboard Petugas, Portal Civitas & REST API Lokal](#-web-dashboard-petugas-portal-civitas--rest-api-lokal)
9. [Struktur Direktori Proyek](#-struktur-direktori-proyek)
10. [Referensi Parameter Konfigurasi (`config.py`)](#-referensi-parameter-konfigurasi-configpy)
11. [Panduan Instalasi & Menjalankan Sistem](#-panduan-instalasi--menjalankan-sistem)
12. [Utilitas Administrasi & Pengujian](#-utilitas-administrasi--pengujian)
13. [Cek Kondisi Sistem (Mini PC Ubuntu)](#-cek-kondisi-sistem-mini-pc-ubuntu)
14. [Pemecahan Masalah (Troubleshooting)](#-pemecahan-masalah-troubleshooting)
15. [Pengembang](#-pengembang)

---

## ✨ Fitur Unggulan Sistem

- **Verifikasi Ganda (*Dual-Factor Authentication*) + *Auto-Bind* Tap Pertama:**
  Palang gerbang keluar hanya terbuka otomatis apabila **plat nomor hasil kamera ALPR** dan **UID kartu RFID yang di-tap** cocok pada baris data pemilik yang sama di tabel `registered_vehicles`. Bagi civitas yang baru mendaftar mandiri melalui portal web (`/register`) tanpa mengisi kode kartu, sistem otomatis mengikat kartu RFID kosong yang pertama kali di-tap ke plat kendaraan tersebut (**Auto-Bind**).
- **Mesin ALPR Lokal Offline Berkecepatan Tinggi (ONNX / OpenVINO):**
  Berjalan langsung di CPU Mini PC tanpa memerlukan PyTorch atau PaddlePaddle. Menggunakan detektor plat **YOLOv8n / YOLO26n** (`plate_det_416.onnx` / `plate_det.onnx`) yang dipadukan dengan mesin OCR **`fast-plate-ocr`** (`cct-xs-v2-global` offline) atau **PaddleOCR PP-OCRv5**, diakselerasi secara otomatis menggunakan **Intel OpenVINO** (atau **ONNX Runtime**), dilengkapi koreksi heuristik format TNKB Indonesia (`fix_plate`). Memiliki *automatic fallback* ke **Plate Recognizer Cloud API** jika model lokal tidak tersedia.
- **Konfirmasi Multi-Pindaian Anti-Salah-Baca OCR (`UNREG_CONFIRM_SCANS`):**
  Jika plat terbaca belum terdaftar, sistem tidak langsung membunyikan alarm. Selama kendaraan masih berada di depan Sensor IR 1, sistem melakukan pemindaian ulang otomatis hingga plat yang sama terbaca **3 kali** (atau mencapai batas maksimal **5 pindaian** dengan suara terbanyak). Setelah dipastikan tidak terdaftar, barulah akses ditolak dan Sensor IR 1 dikunci sementara hingga kendaraan meninggalkan sensor agar tidak memicu alarm berulang.
- **Sistem Keselamatan Palang Ganda (*Dual IR Sensor + Re-Trigger Protection*):**
  Sensor IR 1 (sebelum palang) mendeteksi kedatangan kendaraan sehingga kamera tidak memproses OCR terus-menerus saat area kosong. Setelah palang terbuka, Sensor IR 2 (setelah palang) memantau kendaraan melintas, menunggu seluruh bodi kendaraan bebas dari sensor, lalu menjalankan *Safety Countdown Timer* (`2.0 detik`). Jika Sensor IR 2 kembali terhalang selama hitung mundur, timer langsung **direset penuh** sehingga palang tidak pernah menimpa kendaraan.
- **Arsitektur Database *Local-First* + Salinan Cloud Supabase:**
  **PostgreSQL lokal** di Mini PC adalah sumber data utama (verifikasi instan & tahan gangguan internet). *Background worker* `SyncWorker` mengirim salinan log kendaraan, perubahan kendaraan, dan dokumentasi peringatan keamanan (`security_alerts`) ke **Supabase** saat online, serta menarik pendaftaran baru dari portal `/register` dan akun petugas (disimpan lokal sebagai teks biasa di kolom `users.password` agar bisa dikelola langsung lewat pgAdmin). Dashboard petugas tidak pernah membaca Supabase langsung.
- **Web Dashboard SPA, HMI Real-Time & Live Kamera MJPEG *Zero-Delay*:**
  Aplikasi web (`web_dashboard/index.html`) selalu disajikan oleh Mini PC: di jaringan lokal (`http://<IP-Mini-PC>:5050`) maupun dari internet lewat **Cloudflare Tunnel** (domain → nginx Mini PC → `:5050`). Seluruh data, perintah HMI, dan aksi buka palang berjalan ke API lokal Mini PC (same-origin), disertai **Live Stream Kamera MJPEG** berlatensi rendah, halaman **HMI** (status sensor, palang, LCD, RFID tiap 0,5 detik), dan panel **Hasil Snapshot Sistem** beranotasi kotak plat.
- **Ketahanan Perangkat Keras (*Hardware Fault-Tolerance & Simulation Mode*):**
  Mendukung deteksi webcam berdasarkan nama perangkat (melewati kamera virtual OBS/Cast), deteksi tombol nyangkut/korsleting pada *push button* NO (`ERR:BTN_FAULT`), pemulihan bus I2C LCD otomatis, *auto-reconnect* USB Serial ESP32 & kamera USB bila kabel sempat terlepas, serta **Mode Simulasi penuh** saat dijalankan di laptop tanpa perangkat keras fisik.

---

## 🧭 Arsitektur Sistem Menyeluruh

```text
                      ┌─────────────────────────────────── MINI PC (Pusat Kontrol Python) ───────────────────────────────────┐
                      │                                                                                                      │
 Webcam USB  ──USB──► │ CameraStream (Thread Capture 1080p MJPG) ──┬─► LocalALPR (YOLO + FastPlateOCR / PP-OCRv5 ONNX)       │
                      │                                            │     └─ Fallback: PlateRecognizerAPI (Cloud)             │
 RFID 13.56  ──USB──► │ HardwareManager (evdev Linux / HID Win)    └─► StreamHub (Thread Encoder JPEG Non-Blocking)          │
                      │                                                  │                                                   │
                      │ main.py (SmartParkingExitGate)                   ▼                                                   │
                      │  ├─ Orkestrasi Dual-Auth & Auto-Bind       VideoStreamServer (:5050) + local_api.py (/api/*)         │
                      │  ├─ Multi-Scan Konfirmasi Unregistered       ├─ Live MJPEG (/video_feed) & Snapshot (/capture)       │
                      │  └─ Logika Safety Gate IR 2 + Timer          └─ Serve SPA web_dashboard/ + /register                 │
                      │                                                                                                      │
                      │ GateDatabase ──► LocalDB (PostgreSQL Lokal :5432) ◄──► SyncWorker (Thread Sync tiap 10 dtk)          │
                      └──────────────────────────────┬──────────────────────────────────────────────────┬────────────────────┘
                                                     │ Kabel USB Data (Serial 115200 baud)              │ HTTPS REST (Saat Online)
                      ┌──────────────────────────────▼───────────────────────────────┐                  ▼
                      │ ESP32 DevKit V1 (firmware/smart_gate_esp32.ino)              │    ┌──────────────────────────────┐
                      │  • Debounce IR & Push Button NC + Deteksi Kabel Putus        │    │ SUPABASE (SALINAN CLOUD)     │
                      │  • Kontrol Servo PWM 50Hz (Sinyal Ditahan)                   │    │  • Backup Log & Security     │
                      │  • Pola Relay Buzzer Non-Blocking (BUZZ / BEEP / ALERT)      │    │  • Kendaraan & Akun Users    │
                      │  • Driver LCD I2C (Auto-Scan Alamat, Diff-Update, Watchdog)  │    │  • Data Portal /register     │
                      └──┬──────────┬───────────┬───────────┬────────────┬───────────┘    └──────────────────────────────┘
                         │          │           │           │            │
                       IR 1       IR 2     Push Button    Servo    Relay Buzzer    LCD I2C
                     (GPIO32)   (GPIO33)   NC (GPIO27)  (GPIO13)    (GPIO26)    (SDA4/SCL22)
```

### Jalur Akses & Aliran Data

```mermaid
flowchart LR
    LAN["💻 Petugas di LAN / WiFi Pos"]
    NET["🌐 Petugas dari Internet"]
    CIV["📱 Civitas (/register)"]
    EDGE["Cloudflare<br/>(domain HTTPS)"]

    subgraph MINIPC["Mini PC Ubuntu — /opt/smartgate"]
        CFD["cloudflared<br/>(service)"]
        NGX["nginx :80 (service)<br/>statis: web_dashboard/<br/>proxy: /api, /video_feed, /capture, /status"]
        APP["main.py :5050<br/>(service smartgate)"]
        PG[("PostgreSQL lokal :5432<br/>SUMBER DATA UTAMA")]
        SYNC["SyncWorker<br/>(thread di main.py, tiap 10 dtk)"]
    end

    ESP["ESP32<br/>IR 1/2, tombol, servo, buzzer, LCD"]
    SB[("Supabase<br/>SALINAN CLOUD")]

    LAN -->|"http://IP-Mini-PC:5050"| APP
    NET --> EDGE
    CIV --> EDGE
    EDGE -->|Tunnel| CFD --> NGX -->|"/api, stream"| APP
    APP <--> PG
    APP <-->|"USB Serial 115200"| ESP
    PG --- SYNC
    SYNC -->|"log, perubahan kendaraan, security_alerts"| SB
    SB -->|"akun users"| SYNC
    CIV -.->|"simpan pendaftaran (REST, anon key)"| SB
```

| Komponen | Peran |
|---|---|
| **`main.py`** (service `smartgate`) | Logika gerbang, ALPR, verifikasi, server `:5050` (dashboard, API `/api/*`, live kamera). Otomatis jalan saat boot & restart 5 detik setelah crash |
| **PostgreSQL lokal** | Sumber data utama: kendaraan, log, akun (password teks biasa), sesi login, security_alerts. Semua keputusan gerbang & dashboard membaca dari sini |
| **nginx** | Menyajikan `web_dashboard/` di port 80 dan meneruskan `/api/`, `/video_feed`, `/capture`, `/snapshot`, `/status` ke `127.0.0.1:5050` |
| **cloudflared** | Cloudflare Tunnel: domain HTTPS → nginx, tanpa membuka port router |
| **Supabase** | Salinan cloud (backup log, kendaraan, security_alerts) + sumber akun petugas. Tidak dipakai dashboard petugas. Jika offline / tidak dikonfigurasi, gerbang & dashboard tetap berjalan |

### Pembagian Tugas & Mekanisme *Fail-Safe*
1. **Mini PC (`main.py`)** memegang **100% logika keputusan**: pemotretan plat, inferensi ALPR, pencocokan database, aktivasi *Auto-Bind*, penentuan akses diterima/ditolak, hingga perhitungan *safety timer* penutupan palang.
2. **ESP32 (`smart_gate_esp32.ino`)** bertindak murni sebagai **eksekutor I/O deterministik**: membaca sensor dengan *debounce* perangkat lunak, menggerakkan PWM servo, menjalankan pola bunyi *relay buzzer* secara *non-blocking*, memperbarui karakter LCD, dan mengirimkan perubahan status seketika (`EVT:`) sekaligus *heartbeat* berkala setiap `250 ms` (`ST:`).
3. **Proteksi Saat Boot / Reset ESP32:** Saat baru menyala atau ter-reset, firmware ESP32 **sengaja tidak menggerakkan motor servo** dan mematikan relay terlebih dahulu (`RELAY_OFF` sebelum `pinMode`), sehingga palang tidak pernah tiba-tiba turun menimpa kendaraan di bawahnya sampai Mini PC mengirim perintah eksplisit.
4. **Watchdog Komunikasi Dua Arah:**
   - Jika Mini PC tidak menerima data dari ESP32 selama `> 2.0 detik` (`ESP32_HEARTBEAT_TIMEOUT`), sistem beralih sementara ke mode simulasi dan mencoba menyambung ulang port serial jika hening `> 5.0 detik`. Saat tersambung kembali, isi layar LCD otomatis ditulis ulang (`on_ready` → `lcd.redraw()`).
   - Jika ESP32 tidak menerima karakter apa pun dari Mini PC selama `> 5.0 detik` (`PC_TIMEOUT_MS`, sedangkan Mini PC normalnya mengirim `PING` tiap 1 detik), layar LCD otomatis menampilkan peringatan **`"MINI PC OFFLINE! / HUBUNGI PETUGAS"`** tanpa mengubah posisi palang terakhir, lalu memulihkan tampilan semula begitu Mini PC aktif kembali.

### Matriks Ketersediaan Fitur (Online vs Offline Internet)

| Fitur / Operasi | Sumber / Jalur Data | Saat Internet Terputus (Offline) |
|---|---|---|
| **Deteksi & Baca Plat (ALPR)** | `ALPR_ENGINE = "LOCAL"` (ONNX di Mini PC) | ✅ **Tetap Berjalan Penuh** (tanpa kuota & tanpa internet) |
| **Deteksi Plat via Cloud Fallback** | `ALPR_ENGINE = "CLOUD"` (Plate Recognizer) | ❌ Tidak tersedia (gunakan mode `LOCAL` atau buka manual) |
| **Verifikasi Ganda (Plat + RFID) & Auto-Bind** | PostgreSQL Lokal (`registered_vehicles`) | ✅ **Tetap Berjalan Instan** (termasuk *Auto-Bind* kartu baru) |
| **Pencatatan Log Kendaraan & Security Alert** | PostgreSQL Lokal → Antrean `SyncWorker` | ✅ **Tersimpan Aman di Lokal**, otomatis dikirim ke Supabase saat online dengan `created_at` asli |
| **Login, Monitoring & CRUD di Dashboard** | `http://<IP-Mini-PC>:5050` / domain Cloudflare Tunnel (`/api/*`) | ✅ **Tetap Berfungsi Penuh** dari jaringan lokal (akun disimpan di database lokal); akses lewat domain butuh internet di Mini PC |
| **Live Stream Kamera & Hasil Snapshot** | `/video_feed`, `/capture` (lokal `:5050` / domain via nginx) | ✅ **Tetap Berjalan Real-Time** via WiFi/LAN lokal |
| **HMI & Perintah Gerbang (Buzzer, Capture)** | `GET /api/system/status`, `POST /api/system/command` | ✅ **Tetap Berjalan** via WiFi/LAN lokal |
| **Akses Dashboard dari Internet** | `https://<domain>` → Cloudflare Tunnel → nginx → `:5050` | ❌ Tidak tersedia saat internet Mini PC putus (gunakan alamat LAN) |
| **Buka Palang Manual (Push Button / Dashboard)** | GPIO27 ESP32 / `POST /api/gate/open` | ✅ **Langsung Terbuka Seketika** |
| **Registrasi Mandiri Civitas (`/register`)** | Halaman & API publik Mini PC (`/api/public/*`), data langsung ke PostgreSQL lokal | ✅ Dari LAN tetap berfungsi tanpa internet; dari luar butuh internet di Mini PC (Cloudflare Tunnel). Pendaftaran langsung terbaca gerbang |

---

## 📌 Spesifikasi Perangkat Keras, Pinout & Catu Daya

### Daftar Komponen Perangkat Keras

| No | Komponen | Antarmuka / Koneksi | Spesifikasi & Fungsi dalam Sistem |
|---:|---|---|---|
| 1 | **Mini PC** | Pusat Sistem | Menjalankan Python, model ALPR ONNX/OpenVINO, PostgreSQL lokal, `SyncWorker`, dan HTTP server `:5050` |
| 2 | **ESP32 DevKit V1 (ESP32-WROOM-32)** | USB Mini PC (`115200 baud`) | Mikrokontroler pengendali sensor, tombol, servo, relay buzzer, dan LCD I2C |
| 3 | **Webcam USB (mis. NYK NEMESIS)** | USB Mini PC | Perekam citra plat nomor resolusi `1920×1080` @ `30 fps` format `MJPG` |
| 4 | **RFID Reader USB 13.56 MHz** | USB Mini PC (HID Keyboard) | Pembaca UID kartu civitas / KTM (`evdev` eksklusif di Linux, tangkapan karakter cepat di Windows) |
| 5 | **Sensor Infrared 1 (E18-D80NK)** | ESP32 `GPIO32` | Dipasang **sebelum palang**; mendeteksi kedatangan kendaraan untuk memicu pemotretan ALPR |
| 6 | **Sensor Infrared 2 (E18-D80NK)** | ESP32 `GPIO33` | Dipasang **setelah palang**; mendeteksi kendaraan sedang/selesai melintas untuk penutupan palang otomatis |
| 7 | **Push Button Manual (Kontak NO)** | ESP32 `GPIO27` | Kontak **NO (*Normally Open*)** untuk *manual override* petugas keamanan bagi tamu / kondisi darurat |
| 8 | **Motor Servo Torsi Tinggi (25kg/Std)** | ESP32 `GPIO13` | Aktuator penggerak palang keluar (PWM `50 Hz`, pulsa `500–2500 µs`; `0°` terbuka, `90°` tertutup) |
| 9 | **Modul Relay + Buzzer Flash AD16-22SM 12V** | ESP32 `GPIO26` | Relay **Active-LOW** (kontak NO) memutus-sambung daya 12V ke indikator suara & lampu strobo |
| 10 | **Layar LCD I2C (`16×2` / mendukung `20×4`)** | ESP32 `GPIO4` (SDA) / `GPIO22` (SCL) | Modul backpack I2C PCF8574 (`0x27` / `0x3F`) untuk menampilkan instruksi pengendara & status gerbang |
| 11 | **Selektor MAN–OFF–AUTO + 2 Pilot Lamp 12V** | ESP32 `GPIO18` (AUTO) / `GPIO23` (MANUAL) | Memilih mode gerbang; lampu hijau/merah 12V memakai kontak selektor terpisah |

### Diagram Pinout & Pengkabelan (ESP32 DevKit V1)

Konfigurasi pin didefinisikan di dalam firmware [`firmware/smart_gate_esp32/smart_gate_esp32.ino`](firmware/smart_gate_esp32/smart_gate_esp32.ino):

```text
ESP32 DevKit V1 (ESP32-WROOM-32):
  VIN / 5V             ──────► VCC Modul LCD I2C & VCC Sensor IR 1 / IR 2 (E18-D80NK, 5V)
  GND                  ──────► Common GND (LCD, Sensor IR 1 & 2, Terminal 2 Push Button, Modul Relay, Buck Converter Servo)
  GPIO4 (SDA)          ──────► SDA LCD I2C (alamat dideteksi otomatis: 0x27 / 0x3F / 0x20..0x27 / 0x38..0x3F)
  GPIO22 (SCL)         ──────► SCL LCD I2C
  GPIO32               ──────► OUT Sensor IR 1 Sebelum Palang (NPN Open-Collector, Active LOW, INPUT_PULLUP)
  GPIO33               ──────► OUT Sensor IR 2 Setelah Palang (NPN Open-Collector, Active LOW, INPUT_PULLUP)
  GPIO27               ──────► Terminal 1 Push Button (Kontak NO ke GND, INPUT_PULLUP)
  GPIO18               ──────► Kontak AUTO Selektor ke GND (INPUT_PULLUP, Active LOW; sisi lampu hijau)
  GPIO23               ──────► Kontak MANUAL Selektor ke GND (INPUT_PULLUP, Active LOW; sisi lampu merah)
  GPIO13               ──────► Signal PWM Motor Servo Palang (50 Hz, 500–2500 µs, sinyal ditahan setelah perintah pertama)
  GPIO26               ──────► IN Modul Relay 1-Channel (Active LOW; Kontak NO menyuplai +12V ke Buzzer Flash AD16-22SM)
  Port USB (Data)      ──────► Port USB Mini PC (komunikasi Serial 115200 baud + suplai 5V ESP32)

Mini PC:
  Port USB 1           ──────► Webcam USB 1080p
  Port USB 2           ──────► RFID Reader USB 13.56 MHz
  Port USB 3           ──────► ESP32 DevKit V1 (wajib menggunakan kabel USB DATA, bukan kabel charge-only)
```

> [!WARNING]
> **Catatan Penting Tegangan Logika & Pengkabelan:**
> - **GPIO ESP32 bekerja pada level 3.3V dan TIDAK toleran terhadap tegangan 5V.**
> - **Sensor IR E18-D80NK:** Umumnya bertipe *NPN open-collector* sehingga aman ditarik ke 3.3V menggunakan `INPUT_PULLUP` internal ESP32. Namun, pastikan diukur terlebih dahulu dengan multimeter saat sensor bebas; jika modul memiliki *pull-up* bawaan ke VCC 5V, pasang pembagi tegangan (mis. `10 kΩ` / `20 kΩ`) atau *logic level shifter*.
> - **LCD I2C (PCF8574):** Disarankan menggunakan *bidirectional I2C logic level shifter* (3.3V ↔ 5V) pada jalur SDA/SCL karena modul backpack I2C umumnya memiliki resistor *pull-up* ke 5V. Ukuran default yang dikompilasi saat ini adalah **16×2** (`LCD_COLS = 16`, `LCD_ROWS = 2` di `.ino` dan `config.py`); ubah keduanya menjadi `20` dan `4` jika memasang layar 20×4.
> - **Push Button Kontak NO (`BUTTON_IS_NC = false`):** Saat tombol dilepas, kontak terbuka (`HIGH` karena `INPUT_PULLUP`). Saat ditekan, kontak tertutup ke `GND` (`LOW`). Jika tombol terbaca ditekan terus-menerus melebihi `5000 ms` (`BUTTON_FAULT_MS`) — tombol nyangkut atau kabel korsleting ke `GND` — firmware mengirim `ERR:BTN_FAULT` dan menahan pemicuan buka gerbang palsu hingga tombol kembali lepas (`EVT:BTN_OK`). Catatan: pada kontak NO, **kabel putus tidak terdeteksi** (terbaca sama seperti tombol dilepas). Jika kembali memakai tombol **NC**, ubah `BUTTON_IS_NC = true` pada `smart_gate_esp32.ino`.
> - **Selektor MAN–OFF–AUTO:** `AUTO` = semua fungsi aktif; `MANUAL` = hanya push button & buka dari dashboard; `OFF` = semua pemicu buka diabaikan (juga jika kabel selektor putus). Proteksi IR 2 tetap aktif di semua posisi. Kontak 12V untuk pilot lamp **tidak boleh** terhubung ke GPIO. Wiring selektor 8 terminal: 1-2 lampu hijau, 3-4 lampu merah, 5-6 `GPIO18`–GND (AUTO), 7-8 `GPIO23`–GND (MANUAL). Untuk kabel panjang pasang **pull-up eksternal 3,9–4,7 kΩ** dari 3V3 ke `GPIO18` dan `GPIO23` serta ferrule/solder di ujung kabel serabut (helai yang terurai bisa menyentuh pin GND di sebelahnya). Uji wiring dengan `uji_esp32_minipc/uji_selektor/uji_selektor.ino`. Jika selektor dilepas, set `SELECTOR_ENABLED = False` di `config.py`.
> - **Relay Active-LOW (`RELAY_ACTIVE_LOW = true`):** Jika Anda menggunakan driver transistor NPN (Active-HIGH) alih-alih modul relay Active-LOW, ubah `RELAY_ACTIVE_LOW = false` pada `smart_gate_esp32.ino`.

### ⚡ Arsitektur Catu Daya Mandiri (PLTS & Distribusi DC)
1. **Panel Surya (PLTS)** terhubung ke input PV pada **Solar Charge Controller (SCC MPPT 12V)**.
2. **Baterai 12V (VRLA / LiFePO4)** terhubung ke terminal baterai SCC MPPT sebagai penyimpan energi utama.
3. **Distribusi Jalur Beban (12V DC):**
   - **Mini PC:** Disuplai melalui konverter DC-DC sesuai spesifikasi tegangan input Mini PC (mis. 12V langsung terstabilisasi atau *step-up* 19V).
   - **ESP32 DevKit:** Memperoleh daya 5V langsung dari port USB Mini PC.
   - **Motor Servo Palang:** Wajib disuplai dari **Buck Converter (Step-Down 12V → 5V/6V arus tinggi, min. 3A–5A)** terpisah — **jangan** mengambil arus servo dari pin 5V/VIN ESP32 agar ESP32 tidak *brownout/reset* saat beban kejut palang bergerak. Hubungkan GND *buck converter* ke GND ESP32 (*Common Ground*).
   - **Buzzer Flash AD16-22SM 12V:** Mengambil jalur +12V yang dilewatkan melalui kontak **NO (*Normally Open*)** pada modul relay yang dikendalikan `GPIO26` ESP32.

---

## 📡 Protokol Komunikasi Serial Mini PC ↔ ESP32

Komunikasi antara [`smart_gate/hardware/esp32_link.py`](smart_gate/hardware/esp32_link.py) dan [`firmware/smart_gate_esp32/smart_gate_esp32.ino`](firmware/smart_gate_esp32/smart_gate_esp32.ino) menggunakan teks ASCII berbasis baris (diakhiri `\n`) pada kecepatan **115200 baud**.

Saat `ESP32_PORT = "AUTO"`, Mini PC memindai seluruh port serial dengan USB Vendor ID yang dikenal (`0x10C4` Silicon Labs CP210x, `0x1A86` QinHeng CH340/CH9102, `0x0403` FTDI, `0x303A` Espressif Native USB), menunggu proses *auto-reset* bootloader ESP32 (maksimal 4 detik), dan memverifikasi koneksi melalui *handshake* `PING` → `PONG` / `READY` / `ST:`.

### Perintah Mini PC → ESP32

| Format Perintah | Contoh | Fungsi & Perilaku di ESP32 |
|---|---|---|
| `PING` | `PING` | Pemeriksaan koneksi & *keepalive* (dikirim Mini PC tiap `1.0 detik`); dibalas `PONG` |
| `SERVO:<sudut>` | `SERVO:0` | Menggerakkan servo ke sudut `0–180°`, sinyal PWM dipertahankan agar servo menahan palang (`SERVO_DETACH_IDLE = false`; servo tidak digerakkan saat boot, baru aktif pada perintah `SERVO:` pertama) |
| `BUZZ:ON` | `BUZZ:ON` | Menyalakan relay buzzer secara kontinu (dipakai selama palang terbuka dari `open_gate()` hingga `close_gate()`) |
| `BUZZ:OFF` | `BUZZ:OFF` | Mematikan relay buzzer seketika |
| `BEEP:<durasi_ms>:<jml>` | `BEEP:100:1` | Membunyikan buzzer pendek sebanyak `<jml>` kali dengan jeda `80 ms` secara *non-blocking* |
| `ALERT:<durasi_ms>` | `ALERT:2500` | Membunyikan alarm strobo panjang selama `<durasi_ms>` milidetik saat verifikasi ditolak / timeout |
| `LCD:<b1>\|<b2>\|...` | `LCD:GERBANG KELUAR  \|SCAN PLAT / RFID` | Menulis teks ke baris LCD (dipisah karakter `\|`); hanya baris yang berubah yang dikirim via I2C (*diff-update* anti-kedip) |
| `LCDCLR` | `LCDCLR` | Mengosongkan layar LCD dan mereset memori baris |

### Pesan & Event ESP32 → Mini PC

| Format Pesan | Contoh | Arti & Penanganan di Mini PC |
|---|---|---|
| `READY:<firmware>` | `READY:SMART_GATE_ESP32_V1` | Dikirim saat ESP32 selesai booting; jika sebelumnya sudah berjalan, Mini PC otomatis menyinkronkan ulang teks LCD |
| `READY:LCD_OK_0x<addr>` | `READY:LCD_OK_0x27` | Modul LCD I2C berhasil diinisialisasi pada alamat heksadesimal terkait; memicu penulisan ulang teks LCD aktif |
| `PONG` | `PONG` | Balasan atas perintah `PING` (memperbarui `last_seen`) |
| `ST:<ir1>:<ir2>:<btn>` | `ST:1:0:0` | *Heartbeat* status stabil setiap `250 ms` (`1` = sensor terhalang / tombol ditekan, `0` = bebas / dilepas) |
| `EVT:IR1:<0\|1>` | `EVT:IR1:1` | Perubahan instan status Sensor IR 1 (sebelum palang) setelah lolos *debounce* `30 ms` |
| `EVT:IR2:<0\|1>` | `EVT:IR2:0` | Perubahan instan status Sensor IR 2 (setelah palang) setelah lolos *debounce* `30 ms` |
| `EVT:BTN:<0\|1>` | `EVT:BTN:1` | Perubahan instan Push Button setelah *debounce* `50 ms`; sisi Python mencatat setiap transisi `1` ke dalam antrean latch (`pop_button_press()`) |
| `ERR:BTN_FAULT` | `ERR:BTN_FAULT` | Push Button terbaca tertekan terus `≥ 5000 ms` (tombol nyangkut / korsleting ke GND); event tekan ditahan |
| `EVT:BTN_OK` | `EVT:BTN_OK` | Push Button kembali normal (lepas) setelah gangguan `BTN_FAULT` |
| `ERR:LCD_NOT_FOUND` | `ERR:LCD_NOT_FOUND` | LCD I2C belum ditemukan saat boot (firmware otomatis mencoba memindai ulang setiap `10 detik`) |

---

## 🧠 Pipeline Visi Komputer & Mesin ALPR

Modul visi komputer berada di [`smart_gate/vision/`](smart_gate/vision/) dan terdiri dari tiga komponen utama:

### 1. Akuisisi Kamera Non-Blocking (`camera.py` — `CameraStream`)
- **Thread Background Mandiri:** Kamera selalu dibaca di thread terpisah dengan `CAP_PROP_BUFFERSIZE = 1` sehingga *live stream* ke Web Dashboard tidak pernah membeku saat `main.py` sedang menjalankan OCR, menunggu tap RFID, atau menghitung timer penutupan palang.
- **Pemilihan Berdasarkan Nama Fisik (`CAMERA_NAME`):** Menggunakan `cv2-enumerate-cameras` untuk mencocokkan nama perangkat (mis. `"NYK NEMESIS"`) dan **melewati kamera virtual** yang tidak memiliki USB VID/PID (seperti OBS Virtual Camera). Urutan indeks port USB yang berubah-ubah tidak lagi menjadi masalah.
- **Optimasi Backend Windows MSMF:** Variabel lingkungan `OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS="0"` disetel sebelum `import cv2` (memangkas waktu buka kamera dari ~30 detik menjadi instan), dan `FOURCC = MJPG` disetel sebelum resolusi agar kamera 1080p berjalan mulus di `30 fps` (tidak jatuh ke mode YUY2 `~1–5 fps`).
- **Frame Segar untuk ALPR (`read_fresh()`):** Saat pemicu aktif, `capture_frame()` memanggil `read_fresh()` yang menunggu frame yang benar-benar ditangkap **setelah** waktu pemicu, menjamin gambar bebas dari *frame* lama di buffer. Jika pembacaan gagal 30 kali berturut-turut (kabel sempat goyang), kamera otomatis dibuka ulang.

### 2. Mesin ALPR Lokal Offline (`local_alpr.py` — `LocalALPR`)
Saat `ALPR_ENGINE = "LOCAL"` (default), pemrosesan plat dilakukan sepenuhnya di Mini PC melalui tahapan berikut:

1. **Deteksi Kotak Plat (`PlateDetector`):**
   - Melakukan *letterbox resize* (warna latar `114`) sesuai ukuran input yang tertanam di file `.onnx` (`640`, `416`, atau `320`).
   - Mengenali arsitektur model secara otomatis dari bentuk tensor output:
     - **YOLOv8n** (`[1, 5, N]` → saring `conf >= ALPR_DET_CONF` + *Non-Maximum Suppression* `iou = 0.45`).
     - **YOLO26n End-to-End** (`[1, 300, 6]` → koordinat kotak langsung tanpa NMS tambahan).
   - Memotong area plat dengan sedikit margin (`crop_plate`: `mx = 4%`, `my = 10%`).
2. **Pemotongan Baris Masa Berlaku (`crop_main_line`):**
   - Menggunakan proyeksi horizontal biner Otsu untuk memisahkan pita teks nomor utama dari baris bulan/tahun pajak (`MM.YY`) di bagian bawah plat apabila terpisah jelas (aktif otomatis pada mode `PADDLE`, atau opsional via `FPO_MAIN_LINE = True` pada `FASTPLATE`).
3. **Pembacaan Karakter OCR (`ALPR_OCR`):**
   - **Mode `"FASTPLATE"` (Default — `FastPlateReader`):** Memakai model pretrained `cct-xs-v2-global` (`128×64 RGB`, maks 10 slot karakter) yang sudah disertakan secara lokal di [`alpr_model/fastplate/`](alpr_model/fastplate/) sehingga **100% bebas internet**. Nilai *confidence* dihitung rata-rata hanya dari slot karakter aktual hasil baca (mengabaikan slot padding `_` agar akurasi tidak menggelembung palsu).
   - **Mode `"PADDLE"` (Cadangan Otomatis — `PlateReader`):** Jika `fast-plate-ocr` tidak terpasang atau gagal dimuat, sistem otomatis beralih ke **PaddleOCR PP-OCRv5 Mobile Rec** (`plate_rec.onnx` + `plate_rec_dict.txt`, input tinggi `48 px`, *CTC greedy decoding*).
4. **Akselerasi Runtime (`ALPR_RUNTIME = "AUTO"`):**
   - Jika pustaka `openvino` terpasang, model `.onnx` dikompilasi langsung untuk CPU Intel dengan `PERFORMANCE_HINT = LATENCY` melalui pembungkus `_OpenVINOSession`. Jika tidak, sistem menggunakan `onnxruntime` (`CPUExecutionProvider`). Pemanasan (*warm-up*) otomatis dijalankan saat inisialisasi agar pindaian kendaraan pertama tidak lambat.
5. **Koreksi Heuristik Plat Nomor Indonesia (`fix_plate` & `format_plate`):**
   - Membersihkan karakter (`Ø` → `O`, hanya `A–Z` dan `0–9`) serta membuang 4 digit ekor tanggal pajak jika terbaca menyatu (`len > 9`).
   - Mencari kombinasi pola TNKB standar **`[1–2 Huruf Wilayah] [1–4 Angka Nomor] [0–3 Huruf Seri]`** dengan jumlah koreksi karakter paling sedikit menggunakan kamus kemiripan visual:
     - Koreksi ke Huruf (`LETTER_FIX`): `0→O`, `1→I`, `2→Z`, `4→A`, `5→S`, `6→G`, `7→T`, `8→B`
     - Koreksi ke Angka (`DIGIT_FIX`): `O/D/Q/U→0`, `I/L/J→1`, `Z→2`, `A→4`, `S→5`, `G→6`, `T→7`, `B→8`
   - Memberikan penalti biaya pada awalan yang tidak termasuk dalam **53 kode wilayah TNKB resmi Indonesia** (`A`, `B`, `D`, `E`, `F`, ..., `PA`, `PB`), lalu memformat hasil menjadi spasi rapi (contoh: `"A1234BC"` → `"A 1234 BC"`). Hasil yang valid menurut pola TNKB diprioritaskan di urutan pertama.

#### Perbandingan Ukuran Detektor YOLO di Mini PC (Intel Celeron N3350 + OpenVINO, 91 Citra Uji)

| File Model (`ALPR_DET_FILE`) | Resolusi Input | Rata-rata Waktu Deteksi | Tingkat Deteksi Plat | Keterangan |
|---|---|---|---|---|
| `plate_det.onnx` | `640 × 640` | `~485 ms` | `90 / 91` (`98.9%`) | Paling akurat untuk jarak agak jauh |
| **`plate_det_416.onnx` (Default)** | `416 × 416` | **`~255 ms`** | **`88 / 91` (`96.7%`)** | Keseimbangan terbaik kecepatan & akurasi di Mini PC |
| `plate_det_320.onnx` | `320 × 320` | `~185 ms` | `80 / 91` (`87.9%`) | Paling ringan, cocok bila kamera sangat dekat ke plat |

### 3. Mesin ALPR Cloud Fallback (`plate_recognizer.py` — `PlateRecognizerAPI`)
Saat `ALPR_ENGINE = "CLOUD"` atau ketika inisialisasi `LocalALPR` gagal (misalnya file `.onnx` belum disalin), fungsi pabrik `create_alpr()` otomatis memakai layanan REST API `https://api.platerecognizer.com/v1/plate-reader/` (region `["id"]`, kompresi JPEG `JPEG_QUALITY = 85`, batas resolusi `MAX_IMAGE_SIZE = 1920×1080`) dengan struktur keluaran dictionary yang identik sehingga logika `main.py` tetap berjalan transparan.

---

## 🔄 Alur Logika Verifikasi Ganda & Keselamatan Palang

### Diagram Alir Eksekusi Gerbang Keluar (`main.py`)

```mermaid
flowchart TD
    A["🚗 Kendaraan Mendekati Gerbang Keluar"] --> B["🔴 Pemicu Aktif: Sensor IR 1 (GPIO32) / Tombol SPASI / Tap RFID Duluan"]
    B --> C["📸 Ambil Frame Segar (read_fresh) & Jalankan ALPR (Lokal ONNX / Cloud)"]

    C -->|Tidak Ada Plat / Error OCR| C1["⚠️ LCD: PLAT TIDAK TERBACA / GAGAL OCR → Kembali Standby"]
    C -->|Plat Terbaca| D["🔍 Cek Plat di PostgreSQL Lokal (lookup_vehicle) + Tarik Cepat Supabase Jika Online"]

    D -->|Plat BELUM Terdaftar & Belum Tap RFID| U1{"Konfirmasi Multi-Scan: count < 3 DAN total < 5?"}
    U1 -->|Ya & Kendaraan Masih di IR 1| U2["🔄 Pindai Ulang Otomatis (Jeda 0.3s, Tanpa Beep)"]
    U2 --> C
    U1 -->|Sudah Terkonfirmasi Tidak Terdaftar| U3["🔒 Kunci IR 1 Sampai Kendaraan Pergi — Log: TIDAK TERDAFTAR + Alarm 2.5s"]

    D -->|Plat TERDAFTAR| R1{"Sudah Tap Kartu RFID?"}
    R1 -->|Belum| R2["💳 Beep Pendek + Tunggu Tap RFID (Maks 12 Detik)"]
    R2 -->|Waktu Habis| R3["⏱️ Log: RFID TIMEOUT + Alarm 2.5s (Tidak Dihitung Kendaraan Keluar)"]
    R2 -->|Kartu Di-Tap| V["🔐 Verifikasi Dual-Auth (verify_dual_auth)"]
    R1 -->|Sudah Tap Duluan| V

    V -->|MATCH: Plat & UID Cocok| OK["✅ AKSES KELUAR DITERIMA"]
    V -->|AUTO_BOUND: Plat Mandiri + Kartu Baru| BIND["⚡ IKAT KARTU RFID OTOMATIS & AKSES DITERIMA"]
    V -->|RFID_MISMATCH: Kartu Beda Pemilik| FAIL["❌ Log: TIDAK COCOK + Alarm 2.5s + Palang Tertahan"]
    V -->|DB_OFFLINE: PostgreSQL Lokal Mati| DBERR["❌ LCD: DATABASE OFFLINE + Alarm 2.5s"]

    U3 & R3 & FAIL & DBERR --> M["👮 Override Petugas (Opsional): Push Button Fisik / Tombol M / Remote Web Dashboard"]
    M --> OPEN["🔓 Buka Palang (SERVO:0 + BUZZ:ON) & Simpan Log OUT"]
    OK & BIND --> OPEN

    OPEN --> S1["🚗 Tahap 1: Tunggu Kendaraan Menyentuh Sensor IR 2 (Fail-safe 25s)"]
    S1 -->|Timeout 25s Tanpa Melintas| CLOSE
    S1 -->|IR 2 Aktif (1)| S2["🟡 Tahap 2: Tunggu Seluruh Bodi Melewati Sensor IR 2 (IR 2 kembali 0)"]
    S2 --> S3["⏱️ Tahap 3: Safety Countdown Timer (2.0 Detik)"]
    S3 -->|IR 2 Terhalang Lagi!| S4["⚠️ RE-TRIGGER! Tahan Palang Terbuka & Reset Timer Penuh"]
    S4 --> S3
    S3 -->|Timer Selesai & Area Aman| CLOSE["🔒 Tahap 4: Tutup Palang (SERVO:90) + Matikan Buzzer (BUZZ:OFF) → Standby"]
```

### Tabel Keputusan Verifikasi (`verify_dual_auth`)

| Kode `reason` | Kondisi Data | Status Log | Tindakan Sistem Gerbang |
|---|---|---|---|
| **`MATCH`** | Plat terdaftar dan `rfid_uid` di database sama persis dengan kartu yang di-tap | `TERDAFTAR` | LCD sapa pemilik, palang dibuka, buzzer aktif selama melintas, log `ALPR+RFID` tercatat |
| **`AUTO_BOUND`** | Plat terdaftar mandiri (`rfid_uid` masih kosong/`NULL`) dan kartu yang di-tap belum terikat ke kendaraan lain | `TERDAFTAR` | Kartu langsung diikat permanen ke plat di DB lokal + disinkron ke Supabase, LCD tampilkan `*AKTIVASI KARTU OK!*`, palang dibuka |
| **`RFID_MISMATCH`** | Plat terdaftar tetapi kartu milik kendaraan lain, atau sedang menunggu *Auto-Bind* namun kartu yang di-tap sudah terdaftar di plat lain | `TIDAK COCOK` | Palang **tetap tertutup**, alarm strobo `2.5 detik`, muncul peringatan merah (`danger`) di *Security Notification* |
| **`UNREGISTERED`** | Plat nomor tidak ditemukan di database lokal maupun setelah penarikan instan pendaftaran terbaru dari Supabase (terkonfirmasi multi-scan) | `TIDAK TERDAFTAR` | Palang **tetap tertutup**, alarm strobo `2.5 detik`, muncul di *Security Notification* lengkap dengan tombol *Quick-Register* |
| **`RFID TIMEOUT`** | Plat terdaftar berhasil dibaca kamera, tetapi pengendara tidak men-tap kartu RFID hingga `RFID_WAIT_TIMEOUT` (`12 detik`) | `RFID TIMEOUT` | Palang **tetap tertutup**, alarm strobo `2.5 detik`, dicatat sebagai event keamanan (**tidak** menambah hitungan kendaraan keluar di grafik *Trendline*) |
| **`DB_OFFLINE`** | Service PostgreSQL lokal mati / gagal diakses | `TIDAK TERDAFTAR` | Palang **tetap tertutup**, LCD tampilkan `! DATABASE OFFLINE !`, log dicoba kirim langsung ke Supabase (`_post_log_direct`) agar jejak tidak hilang |

> [!TIP]
> **Penyimpanan UID Kartu Tamu untuk *Quick-Register*:** Apabila pengendara yang belum terdaftar sempat men-tap kartu RFID kosong, sistem menyisipkan UID tersebut pada kolom `nim_nip` log dengan format `RFID:<UID>`. Ketika petugas menekan tombol **⚡ Daftarkan & Buka Palang** pada kartu notifikasi di Web Dashboard, kolom **Plat Nomor** dan **UID Kartu RFID** langsung terisi otomatis!

---

## 🗄️ Arsitektur Database Lokal-First & Sinkronisasi Cloud

### Perbandingan Skema Tabel (PostgreSQL Lokal vs Supabase Cloud)

Skema lokal didefinisikan di [`smart_gate/database/local_schema.sql`](smart_gate/database/local_schema.sql) (dieksekusi otomatis saat aplikasi menyala), sedangkan skema cloud berada di [`supabase/schema.sql`](supabase/schema.sql) dan [`supabase/migration_sync.sql`](supabase/migration_sync.sql).

| Nama Tabel | Keberadaan | Fungsi Utama & Kolom Penting |
|---|---|---|
| **`registered_vehicles`** | Lokal & Supabase | Data kendaraan civitas (`plate`, `owner`, `category` ∈ `{STUDENT, LECTURER, ACADEMIC COMMUNITY, OTHERS}`, `nim_nip`, `rfid_uid` unik, `updated_at`). Di lokal dilengkapi kolom *generated* `plate_norm` (`UPPER` alfanumerik tanpa spasi, `UNIQUE`) untuk pencocokan cepat kebal format spasi, serta penanda `remote_id`, `dirty`, dan *soft-delete* `deleted`. |
| **`vehicle_logs`** | Lokal & Supabase | Riwayat aktivitas gerbang (`plate`, `name`, `category`, `nim_nip`, `status`, `method` ∈ `{ALPR+RFID, ALPR, MANUAL, WEB_MANUAL}`, `direction = 'OUT'`, `confidence`, `region`, `client_uuid` unik anti-duplikat). Di lokal memiliki penanda antrean `synced` (`FALSE` = belum terkirim). |
| **`security_alerts`** | Lokal & Supabase | Dokumentasi peringatan keamanan (`log_uuid` PK mengacu pada `vehicle_logs.client_uuid`, `alert_type` ∈ `{UNREGISTERED, RFID_MISMATCH, RFID_TIMEOUT, MANUAL_OPEN, OCR_LOW}`, `severity`, `title`, `description`, `plate`, `rfid_uid`, `confidence`). Dibangkitkan otomatis secara idempoten oleh query SQL `SECURITY_ALERTS_FROM_LOGS_SQL` di `local_db.py` setiap kali log baru masuk. |
| **`users`** | Lokal & Supabase | Akun operator dashboard (`name`, `email` unik, lokal: `role` ∈ `{ADMIN, GUEST}`; ADMIN = semua halaman, GUEST = Dashboard, Trendline, Vehicle Log, HMI; Supabase masih memakai nama `USER` yang otomatis menjadi `GUEST` saat ditarik). Password disimpan **teks biasa** dalam satu kolom `password` (Supabase maupun lokal; keputusan sadar agar akun bisa dilihat/diubah langsung di pgAdmin — lindungi akses database & file backup). Database lama dengan kolom hash PBKDF2 `password_hash` dimigrasi otomatis: akun berhash tetap bisa login lalu dikonversi, dan kolom `password_hash` dihapus begitu semua akun punya password teks biasa. Akun baru bisa dibuat di pgAdmin: `INSERT INTO users (name, email, password) VALUES ('Petugas', 'petugas@untirta.ac.id', 'rahasia123');` (`role` default `GUEST`, otomatis `local_only` sehingga tidak dihapus sinkronisasi; email dicocokkan tanpa beda huruf besar/kecil). |
| **`sessions`** | Khusus Lokal | Token sesi login dashboard lokal (`token` 64 karakter hex, `user_email`, `expires_at` 12 jam) agar petugas tidak ter-logout meskipun `main.py` di-restart. |

### Siklus Kerja `SyncWorker` (`sync_worker.py`)
`SyncWorker` menjalankan **satu thread daemon** di latar belakang:
1. **Thread Sinkronisasi Data (`_sync_loop`)** — berjalan setiap `SYNC_INTERVAL` (`10 detik`) atau bangun seketika (`request_sync()`) begitu ada log/perubahan kendaraan baru:
   - **Deteksi Kapabilitas Skema:** Memeriksa ketersediaan kolom `client_uuid`, `updated_at`, dan tabel `security_alerts` di Supabase agar tetap kompatibel baik sebelum maupun sesudah migrasi.
   - **Push Log Kendaraan (`_push_logs`):** Mengirim batch hingga 100 log `synced = FALSE` menggunakan `POST /rest/v1/vehicle_logs?on_conflict=client_uuid` (`resolution=ignore-duplicates`) dengan mempertahankan waktu kejadian asli (`created_at`). Jika satu batch ditolak karena validasi data (`400`/`409`), sistem mengirim ulang satu per satu agar satu baris bermasalah tidak menyumbat antrean.
   - **Push Perubahan Kendaraan Lokal (`_push_vehicles`):** Mengirim kendaraan berstatus `dirty = TRUE` (hapus permanen via `DELETE` untuk baris `deleted = TRUE`, perbarui via `PATCH` jika punya `remote_id`, atau *upsert* `on_conflict=plate` untuk kendaraan baru / hasil *Auto-Bind*).
   - **Pull Daftar Kendaraan (`_pull_vehicles`):** Menarik seluruh kendaraan dari Supabase (`apply_remote_vehicles`). Perubahan lokal (`dirty`) dilindungi agar tidak tertimpa kecuali `updated_at` di Supabase lebih baru; baris yang dihapus di cloud ikut dibersihkan di lokal.
   - **Push Security Notification (`_push_security_alerts`):** Mengunggah baris `security_alerts` baru ke Supabase (`ignore-duplicates`).
   - **Pull Akun Petugas (`_pull_users`):** Setiap `60 detik`, menyelaraskan daftar akun dari Supabase ke PostgreSQL lokal dan menulis ulang baris hanya jika nama/role/password berubah. Akun yang berasal dari Supabase akan ditimpa versi Supabase pada pull berikutnya — ubah akun seperti itu di Supabase, atau buat akun lokal sendiri.

Perintah buka palang & HMI dari dashboard tidak lewat Supabase: langsung ke API lokal (`/api/gate/open`, `/api/system/command`).

---

## 💻 Web Dashboard Petugas, Portal Civitas & REST API Lokal

### 1. Web Dashboard Petugas (`web_dashboard/index.html`)
Aplikasi Single-Page Application (SPA) mandiri tanpa *build step* dengan navigasi bersih (`/dashboard`, `/trendline`, `/vehicle-log`, `/vehicles`, `/security`, `/hmi`, `/login`). Halaman selalu disajikan oleh Mini PC, dan semua data diambil dari API lokal (`/api/*`, PostgreSQL Mini PC) dengan pembaruan *live* otomatis setiap 3 detik. Role `ADMIN` mengakses semua halaman; role `USER` hanya Dashboard, Trendline, Vehicle Log, dan HMI (monitoring):

- **Dashboard (`/dashboard`):** Ringkasan total kendaraan keluar hari ini, total deteksi hari ini, indikator jumlah peringatan keamanan aktif, grafik garis arus kendaraan keluar per jam hari ini, persentase distribusi per kategori civitas, rata-rata *confidence* ALPR harian, serta 6 log kendaraan terbaru.
- **Trendline (`/trendline`):** Visualisasi grafik interaktif arus kendaraan keluar dengan 3 mode rentang waktu:
  - **1 Jam (`1h`):** Interval per 5 menit (60 menit terakhir atau jam spesifik yang dipilih).
  - **1 Hari (`1d`):** Interval per jam (`00:00` – `23:59` pada tanggal yang dipilih).
  - **1 Bulan (`1m`):** Interval per hari dalam satu bulan penuh.
  Dilengkapi tombol geser periode lampau (`‹` / `›`), pemilih tanggal/jam/bulan, tombol kembali ke mode *Live*, metrik total keluar, waktu puncak (*peak hour*), rata-rata arus, serta pemuatan data historis penuh via `/api/logs/trend`.
- **Vehicle Log (`/vehicle-log`):** Tabel riwayat lengkap dengan pencarian *real-time* (plat nomor, nama, atau UID RFID), filter kategori, pengurutan naik/turun pada setiap kolom, pilihan jumlah baris per halaman, modal rincian aktivitas kendaraan, serta fitur **Export CSV** (berformat UTF-8 BOM yang langsung rapi dibuka di Microsoft Excel).
- **Registered Vehicles (`/vehicles`):** Manajemen penuh (Tambah, Edit, Hapus dengan modal konfirmasi) kendaraan terdaftar, kartu metrik jumlah kartu aktif vs menunggu *Auto-Bind*, rincian jumlah per kategori (`STUDENT / LECTURER / ACADEMIC COMMUNITY / OTHERS`), serta filter pencarian dan status kartu.
- **Security Notification (`/security`):**
  - **Kontrol Kamera (di bawah status `Aktif` / `Tidak Aktif`):** tombol **Refresh Kamera** (melepas & membuka ulang webcam di Mini PC), pilihan **Auto Fokus / Manual Fokus**, dan **slider fokus manual** yang langsung terlihat efeknya di live kamera. Pengaturan disimpan Mini PC di `camera_settings.json` sehingga bertahan saat restart (menimpa `CAMERA_AUTOFOCUS` / `CAMERA_FOCUS` di `config.py`).
  - **Panel Live Kamera ALPR:** Memutar video langsung via **MJPEG push** (`/video_feed`) dengan *watchdog* koneksi 5 detik dan *automatic fallback* ke loop `/snapshot`, dilengkapi tombol **Snapshot** untuk mengunduh tangkapan layar PNG ber-stempel tanggal & waktu.
  - **Panel Hasil Snapshot Sistem:** Menampilkan tangkapan citra terakhir saat pemicu gerbang bekerja (`/capture` & `/capture/info`) lengkap dengan kotak *bounding box* hijau pada plat nomor, lencana status verifikasi real-time (`PLAT TERDETEKSI`, `MENUNGGU RFID`, `PINDAI ULANG`, `AKSES DITERIMA`, `RFID TIDAK COCOK`, `TIDAK TERDAFTAR`, `RFID TIMEOUT`, dll.), akurasi OCR, nama pemilik, dan waktu deteksi.
  - **Daftar Peringatan Keamanan & Aksi Cepat:** Menampilkan kartu peringatan (`RFID MISMATCH`, `UNREGISTERED`, `RFID TIMEOUT`, `OCR FAILED`, `MANUAL OPEN`) dengan filter *All / Unread*, tombol **⚡ Daftarkan & Buka Palang** (*On-The-Spot Quick Register* dalam satu langkah), serta tombol **Buka Palang Manual** dengan dialog konfirmasi keamanan beridentitas operator.

### 2. Portal Registrasi Mandiri Civitas (`web_dashboard/register.html`)
Dapat diakses publik melalui rute `/register` atau `/daftar` (di server lokal `:5050` maupun lewat domain Cloudflare Tunnel). Halaman dan datanya sama-sama dilayani Mini PC: pendaftaran disimpan **langsung ke PostgreSQL lokal** lewat API publik [`smart_gate/web/public_api.py`](smart_gate/web/public_api.py) (tanpa login), lalu ikut disalin ke Supabase oleh `SyncWorker` selama sinkronisasi masih aktif. Karena terbuka ke internet, server memvalidasi semua input (format plat Indonesia, nama, NIM/NIP, kategori; body maks 4 KB), **menolak plat yang sudah terdaftar** (data hanya bisa diubah Admin), hanya mengembalikan **satu** hasil pencarian yang cocok persis dengan nama & NIM/NIP disamarkan untuk tamu, dan membatasi percobaan per IP pengunjung (IP asli dibaca dari header `CF-Connecting-IP`/`X-Forwarded-For` hanya bila koneksi datang dari nginx/cloudflared di Mini PC): daftar 5×/10 menit (+ total 60/jam), cek status 30×/5 menit, login gagal 10×/15 menit (juga berlaku untuk login dashboard). Login admin portal memakai `/api/login` yang sama dengan dashboard:
- **Tab 📝 Daftar Baru:** Menampilkan ilustrasi *live preview* plat nomor Indonesia, 3 kotak input plat pintar (*auto-advance* saat mengetik angka/huruf & mendukung *paste* plat utuh), pilihan 4 kategori civitas, input Nama & NIM/NIP, serta mode default **Auto-Bind Kartu RFID** (atau input UID manual jika memiliki USB reader). Menghasilkan kartu bukti registrasi beserta panduan 4 langkah aktivasi di gerbang keluar.
- **Tab 🔄 Cek / Ganti Plat:** Memungkinkan civitas (mode *Guest*) mengecek status keterikatan kartu RFID menggunakan NIM/NIP atau Plat Nomor (nama & NIM/NIP disamarkan). Fitur perubahan nomor plat kendaraan (dengan mempertahankan UID kartu RFID yang sama) dikunci khusus dan hanya terbuka setelah **Login Admin** (`role = ADMIN`); penyimpanannya lewat `POST /api/vehicles` dengan token Admin (dicek server).

### 3. Spesifikasi Endpoint Server Lokal (`http://<IP-Mini-PC>:5050` atau `https://<domain>` via nginx)

Disediakan oleh [`smart_gate/web/stream_server.py`](smart_gate/web/stream_server.py) dan [`smart_gate/web/local_api.py`](smart_gate/web/local_api.py):

#### Endpoint Streaming, Snapshot & Halaman Statis
| Metode | Path | Deskripsi |
|---|---|---|
| `GET` | `/video_feed` | Stream video `multipart/x-mixed-replace` (MJPEG push *zero-delay* dengan `TCP_NODELAY`) |
| `GET` | `/snapshot` (atau `/frame`) | Satu frame JPEG kamera terbaru (atau gambar *standby* jika kamera belum siap) |
| `GET` | `/capture` (atau `/capture.jpg`) | Citra JPEG hasil pemotretan ALPR terakhir yang sudah digambari kotak deteksi plat (`404` jika belum ada) |
| `GET` | `/capture/info` | Metadata JSON hasil pemotretan terakhir (`id`, `ts`, `available`, `status`, `message`, `plate`, `confidence`, `owner`) |
| `GET` | `/status` (atau `/health`) | Pemeriksaan kesehatan server kamera (`{"status":"ok","camera":"active"}`) |
| `GET` | `/register`, `/daftar` | Melayani halaman portal mandiri `web_dashboard/register.html` |
| `GET` | `/`, `/dashboard`, `/trendline`, ... | Melayani aset statis dan rute SPA `web_dashboard/index.html` |

#### Endpoint REST API Dashboard Lokal (`/api/*`)
> Semua endpoint di bawah ini (kecuali `/api/login` dan `/api/public/*`) mewajibkan header `Authorization: Bearer <token>`. `POST /api/vehicles`, `/api/vehicles/delete`, `/api/gate/open`, `/api/system/command`, `/api/camera/focus`, dan `/api/camera/refresh` khusus role `ADMIN` (role lain mendapat `403`). Tanpa CORS (same-origin).

| Metode | Endpoint | Payload / Query | Respons & Fungsi |
|---|---|---|---|
| `POST` | `/api/login` | `{email, password}` | Memverifikasi password terhadap tabel `users` lokal (password teks biasa) & mengembalikan `{token, user}` (berlaku 12 jam) |
| `POST` | `/api/public/register` | `{plate, owner, category, nim_nip}` | **Publik (portal `/register`)**: daftar kendaraan baru (`rfid_uid` kosong → Auto-Bind di gerbang). `201`, `409` jika plat sudah terdaftar, `400` input tidak valid, `429` terlalu banyak percobaan |
| `POST` | `/api/public/lookup` | `{q}` (plat / NIM-NIP) | **Publik**: satu kendaraan yang cocok persis; tanpa token Admin nama & NIM/NIP disamarkan dan tanpa id/UID kartu. `404` jika tidak ada, `429` terlalu banyak percobaan |
| `POST` | `/api/logout` | — | Menghapus token sesi aktif dari tabel `sessions` |
| `GET` | `/api/me` | — | Mengembalikan profil `{user: {name, email, role}}` pemilik sesi |
| `GET` | `/api/logs` | `?limit=150` (maks `1000`) | Daftar log kendaraan terbaru dari PostgreSQL lokal beserta flag `synced` |
| `GET` | `/api/logs/trend` | `?since=<ISO>&until=<ISO>` | Daftar timestamp `created_at` kendaraan keluar (rentang maks 62 hari, mengecualikan `RFID TIMEOUT`) |
| `GET` | `/api/vehicles` | — | Daftar seluruh kendaraan civitas aktif dari PostgreSQL lokal |
| `POST` | `/api/vehicles` | `{id?, plate, owner, category, nim_nip, rfid_uid}` | Menambah atau mengedit kendaraan lokal (validasi duplikat plat/RFID, tandai `dirty = TRUE`, picu sinkronisasi) |
| `POST` | `/api/vehicles/delete` | `{id}` | *Soft-delete* kendaraan lokal (`deleted = TRUE`, melepas `rfid_uid` agar kartu langsung bebas dipakai lagi) |
| `POST` | `/api/gate/open` | `{reason, plate}` | Memasukkan perintah buka palang langsung ke antrean memori `main.py` (tanpa internet); log `WEB_MANUAL` dicatat `main.py` saat palang benar-benar terbuka |
| `GET` | `/api/sync` | — | Status kesehatan database lokal, koneksi Supabase, waktu sinkronisasi terakhir, dan jumlah log tertunda |
| `GET` | `/api/system/status` | — | Snapshot kondisi gerbang untuk HMI: ESP32, sensor IR 1/2, tombol, sudut palang, teks LCD, RFID terakhir, tahap proses, hasil deteksi terakhir, buzzer (`503` jika `main.py` belum siap) |
| `POST` | `/api/system/command` | `{command, reason?, plate?}` | Perintah HMI: `OPEN_GATE`, `CAPTURE`, `BEEP`, `BUZZER_ON`, `BUZZER_OFF` (latch) |
| `GET` | `/api/camera` | — | Kondisi kamera & fokus: `{opened, name, autofocus, focus, min, max, step, supported}` |
| `POST` | `/api/camera/focus` | `{autofocus, focus?}` | Ubah mode/nilai fokus (khusus `ADMIN`), disimpan ke `camera_settings.json` & langsung diterapkan |
| `POST` | `/api/camera/refresh` | — | Lepas & buka ulang webcam (khusus `ADMIN`) |

---

## 📂 Struktur Direktori Proyek

```text
main/
├── main.py                           # Program utama gerbang keluar (SmartParkingExitGate) & CLI entry point
├── config.py                         # Pusat konfigurasi ALPR, kamera, ESP32, RFID, timing, DB lokal & salinan Supabase
├── requirements.txt                  # Daftar paket dependensi Python untuk Mini PC / Laptop
├── README.md                         # Dokumentasi teknis proyek
│
├── smart_gate/                       # PAKET INTI PYTHON SISTEM GERBANG
│   ├── __init__.py                   #   Definisi konstanta absolut PROJECT_ROOT
│   ├── hardware/                     #   Abstraksi perangkat keras & protokol mikrokontroler
│   │   ├── hardware.py               #     HardwareManager (Servo, Buzzer, IR, Button, RFID USB) & LCDController
│   │   └── esp32_link.py             #     ESP32Link (Auto-detect USB VID, serial reader thread, PING/PONG, reconnect)
│   ├── vision/                       #   Akuisisi citra & mesin pengenalan plat nomor
│   │   ├── camera.py                 #     CameraStream (Thread capture 1080p MJPG) & CLI pendeteksi webcam
│   │   ├── local_alpr.py             #     ALPR Offline ONNX/OpenVINO (YOLOv8/26 + FastPlateOCR/PP-OCRv5 + fix_plate)
│   │   └── plate_recognizer.py       #     Klien REST Plate Recognizer Cloud API & fungsi anotasi draw_results()
│   ├── database/                     #   Penyimpanan lokal-first & salinan cloud Supabase
│   │   ├── gate_database.py          #     Fasad GateDatabase (lookup, verify_dual_auth, auto-bind, log, antrean gate)
│   │   ├── local_db.py               #     LocalDB (psycopg3 ConnectionPool, PBKDF2 auth, sesi, auto security_alerts)
│   │   ├── local_schema.sql          #     Skema PostgreSQL lokal (dibuat & dimigrasi otomatis saat start)
│   │   └── sync_worker.py            #     SyncWorker (sinkronisasi dua arah lokal <-> Supabase)
│   └── web/                          #   Server HTTP lokal
│       ├── stream_server.py          #     VideoStreamServer & StreamHub (MJPEG push :5050, /capture, static SPA)
│       └── local_api.py              #     Handler REST API dashboard lokal (/api/login, logs, vehicles, gate/open)
│
├── alpr_model/                       # BOBOT MODEL AI & NOTEBOOK PELATIHAN ALPR LOKAL
│   ├── fastplate/                    #   Model OCR offline default (cct_xs_v2_global.onnx + plate_config.yaml)
│   ├── weightsnew/                   #   Folder model aktif default (plate_det.onnx, _416, _320, plate_rec.onnx, dict)
│   └── new/                          #   Notebook Google Colab pelatihan & ekspor model (train_yolo26n_roboflow.ipynb)
│
├── firmware/                         # FIRMWARE MIKROKONTROLER UTAMA (Arduino IDE)
│   └── smart_gate_esp32/
│       └── smart_gate_esp32.ino      #   Firmware produksi ESP32 (IR1/2, Button NC, Servo, Relay Buzzer, LCD I2C)
│
├── web_dashboard/                    # ANTARMUKA WEB PETUGAS & PORTAL CIVITAS
│   ├── index.html                    #   SPA Dashboard Petugas (Dashboard, Trendline, Logs, Vehicles, Security)
│   ├── register.html                 #   Portal Registrasi Mandiri & Cek/Ganti Plat Civitas (/register, /daftar)
│   ├── supabase_config.js            #   Konfigurasi URL & Anon Key Supabase (sudah tidak dipakai halaman mana pun)
│   ├── img/                          #   Aset visual, ikon, dan logo Untirta
│   └── archive figma/                #   Arsip referensi desain awal (tidak dipakai saat runtime)
│
├── supabase/                         # SKRIP SQL CLOUD DATABASE (dijalankan di Supabase SQL Editor)
│   ├── schema.sql                    #   Skema lengkap pembuatan tabel baru, RLS policy, realtime, & seed data
│   └── migration_sync.sql            #   Skrip migrasi aman untuk menambahkan kolom sinkronisasi & security_alerts
│
├── scripts/                          # SKRIP ADMINISTRASI CLI
│   ├── setup_local_db.py             #   Inisialisasi sekali jalan user/database PostgreSQL lokal + tarik data awal
│   ├── manage_vehicles.py            #   CLI CRUD kendaraan terdaftar & penampil log langsung ke Supabase
│   └── manage_users.py               #   CLI CRUD akun pengguna/petugas langsung ke Supabase
│
├── live_alpr/                        # ALAT UJI & MONITOR PERFORMA ALPR KONTINU
│   ├── live_alpr.py                  #   Server HTTP mandiri (:5051) penguji FPS, stabilitas bacaan, & latensi ALPR
│   └── live_alpr.html                #   Antarmuka web pemantau Live ALPR
│
├── uji_esp32_minipc/                 # ALAT DIAGNOSTIK KOMUNIKASI SERIAL & LCD ESP32
│   ├── README.md                     #   Panduan khusus pengujian jalur serial & LCD 16x2 / 20x4
│   ├── uji_lcd.py                    #   Skrip penguji otomatis handshake, latensi PING, karakter ASCII, & watchdog
│   └── uji_lcd_esp32/
│       └── uji_lcd_esp32.ino         #   Firmware khusus diagnostik LCD dengan balasan konfirmasi waktu tulis
│
├── uji_alpr/                         # Contoh sampel citra kendaraan untuk pengujian CLI (--image)
└── output/                           # Direktori penyimpanan otomatis tangkapan kamera (latest_capture.jpg & exit_*.jpg)
```

---

## ⚙️ Referensi Parameter Konfigurasi (`config.py`)

Seluruh perilaku perangkat lunak dapat disesuaikan melalui [`config.py`](config.py) di akar proyek tanpa perlu mengubah kode modul:

### 1. Mesin ALPR & Pembaca Teks OCR
| Parameter | Nilai Default | Penjelasan |
|---|---|---|
| `ALPR_ENGINE` | `"LOCAL"` | `"LOCAL"` = inferensi ONNX offline di Mini PC; `"CLOUD"` = Plate Recognizer REST API (otomatis menjadi cadangan jika `LOCAL` gagal dimuat) |
| `ALPR_MODEL_DIR` | `"alpr_model/weightsnew"` | Direktori tempat menyimpan model detektor YOLO dan/atau PP-OCRv5 (relatif ke root proyek) |
| `ALPR_DET_FILE` | `"plate_det_416.onnx"` | Nama file model detektor plat YOLO (`"plate_det.onnx"` 640px, `"plate_det_416.onnx"` 416px, atau `"plate_det_320.onnx"` 320px) |
| `ALPR_DET_CONF` | `0.5` | Ambang batas *confidence* minimum deteksi kotak plat nomor (`0.0` – `1.0`) |
| `ALPR_RUNTIME` | `"AUTO"` | `"AUTO"` = utamakan OpenVINO bila terpasang, selain itu ONNX Runtime; dapat dipaksa `"OPENVINO"` atau `"ONNXRUNTIME"` |
| `ALPR_OCR` | `"FASTPLATE"` | `"FASTPLATE"` = `fast-plate-ocr` (cadangan otomatis ke PP-OCRv5 jika gagal); `"PADDLE"` = PaddleOCR PP-OCRv5 (`plate_rec.onnx`) |
| `FPO_MODEL` | `"cct-xs-v2-global-model"` | Nama model hub `fast-plate-ocr` yang dipakai apabila `FPO_MODEL_DIR` dikosongkan |
| `FPO_MODEL_DIR` | `"alpr_model/fastplate"` | Direktori lokal berisi tepat satu `.onnx` + `plate_config.yaml` agar `fast-plate-ocr` berjalan 100% offline |
| `FPO_MAIN_LINE` | `False` | Jika `True`, jalankan pemotong baris tanggal pajak (`crop_main_line`) sebelum masuk ke `fast-plate-ocr` |
| `API_TOKEN` | `"YOUR_API_TOKEN"` | Token autentikasi Plate Recognizer Cloud API (hanya terpakai jika `ALPR_ENGINE = "CLOUD"` atau fallback) |
| `API_URL` / `API_REGIONS` / `API_TIMEOUT` | Endpoint standar / `["id"]` / `8` | URL endpoint, filter kode negara Indonesia, dan batas *timeout* HTTP request API cloud (detik) |

### 2. Kamera Webcam, Preview Desktop & Live Stream
| Parameter | Nilai Default | Penjelasan |
|---|---|---|
| `CAMERA_NAME` | `"NYK NEMESIS"` | Potongan nama webcam fisik yang dicari (case-insensitive). Isi `""` untuk memilih webcam fisik pertama yang ditemukan |
| `CAMERA_INDEX` | `2` | Nomor indeks cadangan jika pustaka `cv2-enumerate-cameras` belum terpasang |
| `CAMERA_BACKEND` | `"MSMF"` | Backend kamera di Windows: `"MSMF"` (disarankan untuk 1080p MJPG 30fps) atau `"DSHOW"`. Di Linux otomatis memakai `V4L2` |
| `CAMERA_WIDTH` / `CAMERA_HEIGHT` | `1920` / `1080` | Resolusi tangkapan kamera (otomatis turun ke resolusi maksimal kamera bila tidak didukung) |
| `CAMERA_FPS` / `CAMERA_MJPG` | `30` / `True` | Target frame rate dan aktivasi kompresi perangkat keras `MJPG` pada webcam USB |
| `CAMERA_AUTOFOCUS` / `CAMERA_FOCUS` | `True` / `523` | `True` = autofocus kontinu; `False` = fokus manual dikunci di `CAMERA_FOCUS` (NYK NEMESIS di Linux: `0`–`1023`). Fokus manual disarankan untuk ALPR agar kamera tidak "mencari fokus" saat mobil datang. Diterapkan setiap kamera dibuka (Linux via `v4l2-ctl`, Windows via OpenCV) |
| `CAMERA_POWER_LINE_HZ` | `50` | Anti-flicker lampu sesuai frekuensi listrik (Indonesia `50`; `60`, `0` = mati, `None` = bawaan kamera). Khusus Linux (`v4l2-ctl`, paket `v4l-utils`) |
| `PREVIEW_WIDTH` | `960` | Lebar jendela *preview* OpenCV di layar desktop (agar citra 1080p muat di monitor) |
| `SHOW_PREVIEW` | `sys.platform.startswith('win')` | Tampilkan jendela GUI kamera OpenCV (otomatis `True` di Windows, `False` di Mini PC Linux *headless*) |
| `SAVE_RESULTS` / `OUTPUT_DIR` | `True` / `"output/"` | Simpan tangkapan mentah (`latest_capture.jpg`) dan hasil anotasi (`exit_<ts>.jpg`) ke disk |
| `STREAM_ENABLED` / `STREAM_PORT` | `True` / `5050` | Aktifkan server HTTP Dashboard Lokal & Live MJPEG pada port yang ditentukan |
| `STREAM_WIDTH` | `960` | Lebar resolusi frame untuk siaran web MJPEG (turunkan ke `640` jika sinyal WiFi pos lemah) |
| `STREAM_JPEG_QUALITY` / `STREAM_MAX_FPS` | `70` / `30` | Kualitas kompresi JPEG stream (`50–80`) dan batas maksimal FPS stream (`0` = ikuti FPS asli kamera) |

### 3. Mikrokontroler ESP32, RFID, Timing Gerbang & Database
| Parameter | Nilai Default | Penjelasan |
|---|---|---|
| `ESP32_PORT` / `ESP32_BAUD` | `"AUTO"` / `115200` | Port serial ESP32 (`"AUTO"`, `"COM5"`, `"/dev/ttyUSB0"`) dan kecepatan baud (wajib sama dengan firmware) |
| `ESP32_HEARTBEAT_TIMEOUT` | `2.0` | Batas waktu tanpa data serial sebelum ESP32 dianggap terputus sementara (detik) |
| `LCD_COLS` / `LCD_ROWS` | `16` / `2` | Dimensi karakter LCD pada ESP32 (harus selaras dengan `LCD_COLS` & `LCD_ROWS` di `smart_gate_esp32.ino`) |
| `RFID_MIN_LENGTH` | `4` | Panjang karakter heksadesimal minimum agar ketikan cepat dianggap sebagai UID kartu RFID |
| `RFID_DEVICE_KEYWORDS` | `["rfid", "reader", "card", "hid"]` | Kata kunci pencocokan nama perangkat input `/dev/input/event*` pada Linux `evdev` |
| `GATE_DIRECTION` | `"OUT"` | Label arah arus kendaraan standar pada log (`OUT` = Gerbang Keluar) |
| `SERVO_OPEN_ANGLE` / `SERVO_CLOSE_ANGLE` | `0` / `90` | Sudut derajat motor servo saat palang terbuka dan tertutup |
| `RFID_WAIT_TIMEOUT` | `12.0` | Batas waktu tunggu pengendara men-tap kartu RFID setelah plat terdaftar terdeteksi (detik) |
| `GATE_CLOSE_DELAY` | `2.0` | Durasi *Safety Countdown Timer* setelah Sensor IR 2 bebas sebelum palang ditutup kembali (detik) |
| `GATE_MAX_WAIT` | `25.0` | Batas tunggu *fail-safe* jika kendaraan batal maju menyentuh Sensor IR 2 setelah palang terbuka (detik) |
| `UNREG_CONFIRM_SCANS` | `3` | Jumlah bacaan plat tidak terdaftar yang identik sebelum akses resmi ditolak & IR 1 dikunci |
| `UNREG_MAX_SCANS` | `5` | Batas total pindaian konfirmasi per kendaraan jika hasil OCR berubah-ubah (diambil suara terbanyak) |
| `UNREG_RESCAN_DELAY` / `UNREG_SESSION_TIMEOUT` | `0.3` / `30.0` | Jeda antar pindaian konfirmasi (detik) dan waktu kedaluwarsa sesi hitung konfirmasi (detik) |
| `LOCAL_DB_URL` | `"postgresql://smart_gate:...@localhost:5432/smart_gate"` | Connection URI database PostgreSQL lokal di Mini PC |
| `SYNC_INTERVAL` | `10` | Interval siklus sinkronisasi latar belakang PostgreSQL lokal ↔ Supabase (detik) |
| `SUPABASE_URL` / `SUPABASE_KEY` | URL & Anon Key Project | Kredensial project Supabase untuk sinkronisasi cloud (kosongkan/placeholder untuk operasi murni lokal) |

---

## 🚀 Panduan Instalasi & Menjalankan Sistem

> Semua perintah terminal di bawah ini dijalankan dari **folder akar proyek** (direktori tempat `main.py` berada).

### Tahap 1: Flash Firmware ke ESP32 (Arduino IDE)
1. Buka **Arduino IDE**, masuk ke *File → Preferences → Additional Boards Manager URLs*, tambahkan:
   ```text
   https://espressif.github.io/arduino-esp32/package_esp32_index.json
   ```
   Lalu buka *Tools → Board → Boards Manager* dan instal **esp32 by Espressif Systems**.
2. Buka *Tools → Manage Libraries* dan instal dua pustaka berikut:
   - **ESP32Servo** (oleh Kevin Harrington / madhephaestus)
   - **LiquidCrystal I2C** (oleh Frank de Brabander)
3. Buka file [`firmware/smart_gate_esp32/smart_gate_esp32.ino`](firmware/smart_gate_esp32/smart_gate_esp32.ino).
   - Pastikan `LCD_COLS` dan `LCD_ROWS` sesuai ukuran fisik LCD yang dipasang (`16×2` atau `20×4`), serta `BUTTON_IS_NC` dan `RELAY_ACTIVE_LOW` sesuai komponen Anda.
4. Pilih board **ESP32 Dev Module** dan port serial ESP32, lalu klik **Upload**.
5. Uji singkat melalui *Serial Monitor* (`115200 baud`, akhiran baris *Newline*): ketik `PING` lalu Enter → ESP32 harus membalas `PONG`, serta mencetak `ST:0:0:0` setiap `250 ms`.
6. **Tutup jendela Serial Monitor** sebelum menjalankan `main.py` agar port serial tidak terkunci.

### Tahap 2: Instalasi Lingkungan Python di Mini PC / Laptop
1. Buat dan aktifkan *virtual environment* (disarankan memakai `.venv`):
   ```bash
   # Windows (PowerShell)
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1

   # Linux (Mini PC)
   python3 -m venv .venv
   source .venv/bin/activate
   ```
2. Instal seluruh paket dependensi:
   ```bash
   pip install -r requirements.txt
   ```
3. **Wajib di Windows / Mode Desktop ber-GUI:** Pustaka `fast-plate-ocr` secara otomatis ikut menarik `opencv-python-headless` yang menimpa modul GUI OpenCV (`cv2.imshow` akan error). Timpa kembali binari GUI OpenCV tanpa menghapus paket lain dengan menjalankan perintah ini **sekali**:
   ```bash
   pip install --force-reinstall --no-deps opencv-python
   ```
   *(Jangan menjalankan `pip uninstall opencv-python-headless` karena akan ikut menghapus isi folder `cv2`).*
4. **(Opsional — Sangat Disarankan untuk Mini PC ber-CPU Intel):** Instal runtime OpenVINO untuk mempercepat inferensi YOLO hingga ~2× lebih cepat:
   ```bash
   pip install openvino
   ```
5. **Khusus Mini PC Linux:** Tambahkan akun pengguna ke grup `dialout` (akses port USB Serial ESP32) dan `input` (akses pembaca RFID USB `evdev`) agar tidak memerlukan `sudo`:
   ```bash
   sudo usermod -aG dialout,input $USER
   # Logout lalu login kembali agar hak akses grup aktif
   ```

### Tahap 3: Deteksi Webcam & Penyesuaian Konfigurasi
1. Colokkan Webcam USB, lalu jalankan pendeteksi kamera untuk melihat nama perangkat, resolusi, dan FPS aktual:
   ```bash
   python -m smart_gate.vision.camera
   ```
2. Salin nama kamera yang direkomendasikan ke `CAMERA_NAME` di [`config.py`](config.py).
3. Atur kredensial Supabase: `SUPABASE_URL` dan `SUPABASE_KEY` pada [`config.py`](config.py) (dipakai `SyncWorker`), (`web_dashboard/supabase_config.js` sudah tidak dipakai dashboard maupun portal `/register`):
   ```javascript
   // web_dashboard/supabase_config.js
   window.SUPABASE_CONFIG = {
     url: "https://YOUR_PROJECT_ID.supabase.co",
     anonKey: "YOUR_SUPABASE_ANON_KEY"
   };
   ```

### Tahap 4: Inisialisasi Salinan Cloud (Supabase)
1. Buka proyek Anda di **Supabase Dashboard → SQL Editor**.
2. Pilih skrip sesuai kondisi proyek:
   - **Proyek Supabase baru:** Salin seluruh isi [`supabase/schema.sql`](supabase/schema.sql) dan klik **Run** (membuat tabel `users`, `registered_vehicles`, `vehicle_logs`, `security_alerts`, kebijakan RLS, publikasi Realtime, serta akun awal).
   - **Proyek Supabase lama yang sudah berisi data:** Jalankan [`supabase/migration_sync.sql`](supabase/migration_sync.sql) sekali untuk menambahkan kolom sinkronisasi. Data kendaraan, log, dan akun tidak terhapus, tetapi **bagian 9** menghapus tabel lama `gate_commands` & `system_status` (peninggalan dashboard Netlify yang sudah tidak dipakai).
3. Supabase bersifat opsional: jika `SUPABASE_URL` dibiarkan placeholder, sistem berjalan 100% lokal tanpa salinan cloud (portal `/register` tetap berfungsi karena menyimpan ke database lokal).

### Tahap 5: Inisialisasi Database Lokal PostgreSQL (Mini PC)
1. Instal **PostgreSQL (versi 16+)** di Mini PC:
   ```bash
   # Windows via winget:
   winget install PostgreSQL.PostgreSQL.18

   # Ubuntu / Debian Linux:
   sudo apt update && sudo apt install -y postgresql
   ```
   Catat *password superuser* `postgres` yang Anda buat saat instalasi.
2. Pastikan internet tersambung, lalu jalankan skrip inisialisasi **sekali saja**:
   ```bash
   python scripts/setup_local_db.py
   # Atau non-interaktif:
   python scripts/setup_local_db.py --admin-user postgres --admin-password "PASSWORD_POSTGRES_ANDA"
   ```
   Skrip ini otomatis membuat role & database sesuai `LOCAL_DB_URL`, mengeksekusi `local_schema.sql`, serta menarik daftar akun petugas dan kendaraan terdaftar dari Supabase sehingga sistem langsung siap beroperasi secara *offline* sesudahnya.

### Tahap 6: Menjalankan Sistem Gerbang Keluar
```bash
# Menjalankan operasi penuh gerbang keluar:
python main.py

# Mode uji preview kamera USB saja (tekan 'q' untuk keluar):
python main.py --test-cam

# Mode uji deteksi ALPR + verifikasi Dual-Auth pada satu file gambar:
python main.py --image uji_alpr/uji1.jpg
```

#### Pintasan Keyboard Saat `main.py` Berjalan (Jendela Kamera / Terminal / Sesi SSH)
| Tombol | Fungsi |
|---|---|
| **`SPASI`** atau **`ENTER`** | Memicu pemotretan plat nomor secara manual (menggantikan Sensor IR 1), atau menyimulasikan Tap Kartu RFID saat sistem sedang dalam tahap menunggu tap di mode simulasi |
| **`M`** | Membuka palang gerbang keluar secara manual (*Manual Override* petugas, sama seperti menekan Push Button fisik) |
| **`Q`** atau **`ESC`** | Menghentikan program dengan aman (`cleanup()`: mematikan buzzer, membersihkan LCD, menutup kamera, server stream, dan pool DB) |

### Tahap 7: Mengakses Web Dashboard
- **Jaringan Lokal Pos Keamanan (Direkomendasikan — dengan Live Kamera & Offline Mode):**
  Saat `main.py` berjalan, buka browser dari PC/Tablet/HP di jaringan WiFi/LAN yang sama ke alamat yang tercetak di terminal:
  - Dashboard Petugas: `http://<IP-Mini-PC>:5050`
  - Portal Mandiri Civitas: `http://<IP-Mini-PC>:5050/register`
  - *Akun Demo Awal (dari `schema.sql`):* `admin@untirta.ac.id` / `admin123` (Role: `ADMIN`) atau `petugas@untirta.ac.id` / `petugas123` (Role: `GUEST`; di Supabase tertulis `USER`).
- **Mode Pengembangan UI Saja (Tanpa `main.py`):**
  ```bash
  cd web_dashboard
  python -m http.server 8080
  # Buka http://localhost:8080 — hanya tampilan; login & data butuh API Mini PC (main.py)
  ```
- **Dari Internet (Cloudflare Tunnel):** buka `https://<domain>` dan `https://<domain>/register`. Fiturnya sama dengan akses LAN (termasuk live kamera & HMI), selama `main.py` dan internet Mini PC menyala. Cara memasangnya ada di Tahap 8.

### Tahap 8: Deploy Produksi di Mini PC Ubuntu (systemd + nginx + Cloudflare Tunnel)
1. **Salin kode ke `/opt/smartgate`** dan buat *virtual environment* `venv` di dalamnya (`python3 -m venv venv && venv/bin/pip install -r requirements.txt`), lalu jalankan Tahap 5.
2. **Service gerbang** `/etc/systemd/system/smartgate.service`:
   ```ini
   [Unit]
   Description=Smart Parking Exit Gate FT UNTIRTA (main.py)
   After=network-online.target postgresql.service
   Wants=network-online.target postgresql.service

   [Service]
   Type=simple
   User=capstone7
   Group=capstone7
   SupplementaryGroups=dialout input video
   WorkingDirectory=/opt/smartgate
   Environment=PYTHONUNBUFFERED=1
   ExecStart=/opt/smartgate/venv/bin/python main.py
   # SIGINT = KeyboardInterrupt di main.py -> cleanup() (palang, LCD, sinkronisasi) berjalan normal
   KillSignal=SIGINT
   TimeoutStopSec=20
   Restart=always
   RestartSec=5

   [Install]
   WantedBy=multi-user.target
   ```
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now smartgate
   ```
3. **nginx** (`sudo apt install -y nginx`) `/etc/nginx/sites-available/smartgate` (aktifkan dengan symlink ke `sites-enabled/`):
   ```nginx
   server {
       listen 80 default_server;
       server_name _;
       root /opt/smartgate/web_dashboard;
       index index.html;

       location = /register { try_files /register.html =404; }
       location = /daftar   { try_files /register.html =404; }

       location /video_feed {                       # MJPEG: jangan di-buffer
           proxy_pass http://127.0.0.1:5050;
           proxy_http_version 1.1;
           proxy_buffering off;
           proxy_read_timeout 3600s;
       }
       location /api/ {
           proxy_pass http://127.0.0.1:5050;
           proxy_http_version 1.1;
           proxy_set_header Host $host;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_buffering off;
           proxy_read_timeout 60s;
       }
       location ~ ^/(snapshot|frame|status|health|capture|capture_info|capture\.jpg)(/|$) {
           proxy_pass http://127.0.0.1:5050;
           proxy_http_version 1.1;
           proxy_buffering off;
       }
       location / { try_files $uri $uri/ /index.html; }
   }
   ```
   ```bash
   sudo nginx -t && sudo systemctl reload nginx
   ```
   Aturan rute `/register` & `/daftar` di nginx harus sama dengan `_serve_dashboard_file()` di `smart_gate/web/stream_server.py`.
4. **Cloudflare Tunnel:** pasang `cloudflared`, lalu `cloudflared tunnel login` → `cloudflared tunnel create smartgate-tunnel` → `cloudflared tunnel route dns smartgate-tunnel <domain>`. Isi `/etc/cloudflared/config.yml`:
   ```yaml
   tunnel: <UUID-tunnel>
   credentials-file: /etc/cloudflared/<UUID-tunnel>.json
   ingress:
     - hostname: <domain>
       service: http://localhost:80
     - service: http_status:404
   ```
   ```bash
   sudo cloudflared service install
   sudo systemctl enable --now cloudflared
   ```
5. **Disarankan:** `sudo systemctl disable --now ModemManager` (dapat mengganggu port serial ESP32). Pemeriksaan sehari-hari ada di bagian [Cek Kondisi Sistem](#-cek-kondisi-sistem-mini-pc-ubuntu).
6. **Backup harian database lokal** (`pg_dump` format custom, disimpan `BACKUP_KEEP_DAYS` hari di `BACKUP_DIR`, default `/opt/smartgate/backups/db`):
   ```bash
   sudo cp /opt/smartgate/scripts/systemd/smartgate-backup.* /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now smartgate-backup.timer   # tiap hari 02:00 (menyusul saat menyala jika Mini PC mati)
   sudo systemctl start smartgate-backup                # uji sekarang
   journalctl -u smartgate-backup -n 20                 # hasil: [OK] Backup tersimpan: ...
   systemctl list-timers smartgate-backup               # jadwal berikutnya
   ```
   Backup manual / daftar backup: `venv/bin/python scripts/backup_db.py` / `--list`.
   **Restore** (isi database diganti isi backup; data setelah waktu backup hilang):
   ```bash
   sudo systemctl stop smartgate                        # wajib, dan putuskan koneksi pgAdmin
   venv/bin/python scripts/restore_db.py --list
   venv/bin/python scripts/restore_db.py latest         # atau nama file smart_gate_YYYYMMDD_HHMMSS.dump
   sudo systemctl start smartgate
   ```
   Sebelum mengganti isi, `restore_db.py` otomatis membuat backup pengaman `smart_gate_pre_restore_*.dump` (restore salah file masih bisa dibatalkan), dan `pg_restore` berjalan dalam satu transaksi (gagal = database tidak berubah). File `.dump` juga bisa dipulihkan lewat pgAdmin (klik kanan database → *Restore...*, format *Custom or tar*). Backup ada di disk yang sama dengan database: untuk perlindungan dari kerusakan disk, salin berkala ke flashdisk/PC lain (mis. `scp capstone7@192.168.2.2:/opt/smartgate/backups/db/*.dump .`) atau arahkan `BACKUP_DIR` ke disk lain.

---

## 🛠️ Utilitas Administrasi & Pengujian

### 1. CLI Pengelola Kendaraan & Log (`scripts/manage_vehicles.py`)
Berinteraksi langsung dengan tabel Supabase (perubahan otomatis ditarik ke Mini PC oleh `SyncWorker`):
```bash
# Melihat daftar seluruh kendaraan & status RFID terdaftar:
python scripts/manage_vehicles.py --list

# Menambah kendaraan baru lengkap dengan UID RFID:
python scripts/manage_vehicles.py --add --plate "A 1234 BC" --name "Ahmad Zaki" --category "STUDENT" --nim "3332210001" --rfid "0001234567"

# Menambah kendaraan mode Auto-Bind (tanpa mengisi --rfid):
python scripts/manage_vehicles.py --add --plate "B 4567 XYZ" --name "Dr. Budi" --category "LECTURER" --nim "198501012010121001"

# Menghapus kendaraan berdasarkan nomor plat:
python scripts/manage_vehicles.py --delete "A 1234 BC"

# Melihat 15 riwayat log deteksi gerbang terbaru di Supabase:
python scripts/manage_vehicles.py --logs
```
*(Jalankan `python scripts/manage_vehicles.py` tanpa argumen untuk membuka menu interaktif).*

### 2. CLI Pengelola Akun Pengguna (`scripts/manage_users.py`)
Mengelola akun login petugas/admin di Supabase:
```bash
# Menampilkan semua user terdaftar:
python scripts/manage_users.py --list

# Menambahkan akun baru:
python scripts/manage_users.py --add --name "Petugas Shift Pagi" --email "pagi@untirta.ac.id" --password "rahasia123" --role GUEST

# Menghapus akun berdasarkan email:
python scripts/manage_users.py --delete pagi@untirta.ac.id
```

### 3. Monitor Performa Live ALPR Mandiri (`live_alpr/live_alpr.py`)
Alat bantu berbasis web untuk menguji sudut pemasangan kamera, pencahayaan, kecepatan inferensi (`FPS` & `ms/frame`), serta kestabilan pembacaan model ALPR lokal secara kontinu tanpa menjalankan logika palang *(pastikan `main.py` dihentikan lebih dulu agar kamera tidak berebut)*:
```bash
python live_alpr/live_alpr.py                          # Default port :5051, lebar 960px, stabil 3/5 bacaan
python live_alpr/live_alpr.py --port 5052 --width 1280 --stable 3
```
Buka `http://<IP-Mini-PC>:5051` di browser: kotak hijau menandakan plat sesuai pola TNKB Indonesia, sedangkan kotak merah menandakan teks belum memenuhi pola standar.

### 4. Alat Uji Diagnostik Serial & LCD ESP32 (`uji_esp32_minipc/`)
Digunakan untuk menguji kesehatan kabel USB Serial, *round-trip latency* `PING → PONG`, keterbacaan seluruh karakter ASCII pada layar LCD `16×2` maupun `20×4`, serta fungsi *watchdog* `"MINI PC OFFLINE!"`. Panduan lengkap tersedia di [`uji_esp32_minipc/README.md`](uji_esp32_minipc/README.md):
```bash
python uji_esp32_minipc/uji_lcd.py --mode 16x2
python uji_esp32_minipc/uji_lcd.py --mode 20x4 --port COM5
```

---

## 🩺 Cek Kondisi Sistem (Mini PC Ubuntu)

Perintah di bawah dijalankan di Mini PC (langsung atau lewat `ssh capstone7@<IP-Mini-PC>`). Kode ada di `/opt/smartgate`, `main.py` berjalan sebagai service systemd **`smartgate`**, dan dashboard diakses dari internet lewat **Cloudflare Tunnel → nginx (port 80) → `127.0.0.1:5050`**.

### 1. Cek Cepat (Semua Komponen Sekaligus)
```bash
systemctl is-active smartgate nginx cloudflared postgresql   # Harus 4x "active"
curl -s http://localhost:5050/status; echo                     # {"status":"ok","camera":"active"}
curl -s -o /dev/null -w '%{http_code}\n' https://<domain-anda>/api/me   # 401 = API jalan lewat domain (belum login)
```

| Hasil | Arti |
|---|---|
| `smartgate` bukan `active` | Program gerbang mati → lihat bagian 2 |
| `/status` gagal tetapi `smartgate` aktif | `main.py` masih memuat model / kamera (tunggu ±30 detik) |
| Domain `502` | nginx & tunnel jalan, tetapi `main.py` (`:5050`) tidak menjawab |
| Domain tidak bisa dibuka sama sekali | Tunnel atau internet Mini PC bermasalah → lihat bagian 4 |

### 2. Service Gerbang (`smartgate` / `main.py`)
```bash
systemctl status smartgate --no-pager          # Status, PID, waktu mulai, cuplikan log terakhir
journalctl -u smartgate -f                     # Log langsung (Ctrl+C untuk keluar)
journalctl -u smartgate -b --no-pager | tail -50                    # Log sejak Mini PC terakhir menyala
journalctl -u smartgate --since "1 hour ago" | grep -E "WARN|ERROR|Traceback"   # Hanya peringatan & error
systemctl show smartgate -p NRestarts -p ActiveEnterTimestamp       # Berapa kali crash & restart otomatis

sudo systemctl restart smartgate               # Restart (mis. setelah git pull / ubah config.py)
sudo systemctl stop smartgate                  # Hentikan (mis. sebelum uji manual / uji_esp32_minipc)
sudo systemctl start smartgate                 # Jalankan lagi
systemctl is-enabled smartgate                 # "enabled" = otomatis jalan saat boot
```
Baris log penting saat start: `[OK] Database lokal PostgreSQL terhubung.`, `[OK] ALPR lokal siap`, `[OK] Webcam aktif`, `[OK] Gerbang keluar siap beroperasi`. `[WARN] ESP32 belum terdeteksi` berarti gerbang berjalan dalam mode simulasi.

> Menjalankan `main.py` manual (`venv/bin/python main.py`) hanya boleh setelah `sudo systemctl stop smartgate`, karena kamera, port serial ESP32, dan port `5050` tidak bisa dipakai dua program sekaligus.

### 3. Endpoint Web (Lokal & Domain)
```bash
curl -s http://localhost:5050/status; echo                        # Server Python
curl -s http://localhost:5050/capture/info | head -c 300; echo    # Hasil capture terakhir
curl -s -o /dev/null -w '%{http_code}\n' http://localhost/        # nginx menyajikan dashboard (200)
curl -s -o /dev/null -w '%{http_code}\n' http://localhost/api/me  # nginx -> API lokal (401 = normal)
curl -s -m 4 -o /dev/null -w '%{http_code} %{size_download} byte\n' http://localhost:5050/video_feed   # Stream kamera (200, byte > 0)
```

### 4. Cloudflare Tunnel & nginx
```bash
systemctl status cloudflared --no-pager
cloudflared tunnel list                        # Kolom CONNECTIONS harus terisi (mis. 1xsin12, 1xsin19, ...)
cloudflared tunnel info smartgate-tunnel
journalctl -u cloudflared -n 50 --no-pager | grep -E "ERR|Registered"
cat /etc/cloudflared/config.yml                # Domain -> http://localhost:80

sudo nginx -t                                  # Cek sintaks konfigurasi
sudo systemctl reload nginx                    # Terapkan konfigurasi baru
cat /etc/nginx/sites-available/smartgate       # Aturan proxy /api, /video_feed, /capture, /status
sudo tail -n 30 /var/log/nginx/error.log       # Error proxy (mis. "connect() failed" = main.py mati)
```

### 5. Perangkat Keras (ESP32, RFID, Kamera)
```bash
ls -l /dev/ttyUSB* /dev/ttyACM*                # ESP32 terhubung? (tidak ada = kabel/driver)
sudo dmesg | tail -20                          # Apa yang terjadi saat USB dicolok / dicabut
lsusb                                          # Daftar perangkat USB (kamera NYK NEMESIS, ESP32, reader RFID)
ls /dev/input/by-id/                           # Reader RFID USB (muncul sebagai *-event-kbd)
ls /dev/video*                                 # Webcam
groups                                         # User wajib di grup dialout (ESP32), input (RFID), video (kamera)
systemctl is-active ModemManager               # Sebaiknya "inactive": ModemManager bisa mengganggu port ESP32
```
Uji LCD/serial ESP32 tanpa program gerbang: `sudo systemctl stop smartgate`, lalu `venv/bin/python uji_esp32_minipc/uji_lcd.py --mode 20x4 --port /dev/ttyUSB0`, dan `sudo systemctl start smartgate` setelah selesai.

### 6. Database PostgreSQL Lokal & Salinan Supabase
```bash
systemctl status postgresql --no-pager
psql "postgresql://smart_gate@localhost/smart_gate"     # Masuk ke database (password = LOCAL_DB_URL di config.py)
```
Query yang berguna di dalam `psql`:
```sql
SELECT COUNT(*) AS log_belum_terkirim FROM vehicle_logs WHERE NOT synced;     -- antrean ke Supabase (0 = tersinkron)
SELECT created_at, plate, status, method FROM vehicle_logs ORDER BY created_at DESC LIMIT 10;  -- 10 log terakhir
SELECT plate, owner, rfid_uid FROM registered_vehicles WHERE NOT deleted ORDER BY plate;         -- kendaraan terdaftar
SELECT plate, deleted FROM registered_vehicles WHERE dirty;                   -- perubahan kendaraan yang belum terkirim
SELECT COUNT(*) FROM security_alerts WHERE NOT synced;                         -- notifikasi keamanan yang belum terkirim
```
Keluar dari `psql` dengan `\q`. Log sinkronisasi juga terlihat di `journalctl -u smartgate | grep SYNC`.

### 7. Sumber Daya & Jaringan Mini PC
```bash
uptime                                         # Lama menyala & beban CPU (load average)
free -h                                        # Pemakaian RAM
df -h /                                        # Sisa disk (folder output/ bertambah tiap capture)
du -sh /opt/smartgate/output                   # Ukuran hasil capture
top -o %CPU                                    # Proses paling berat (q untuk keluar)
ip -br addr                                    # Alamat IP Mini PC
ss -ltnp                                       # Port yang terbuka: 22 (SSH), 80 (nginx), 5050 (main.py), 5432 (PostgreSQL, lokal saja)
ping -c 3 1.1.1.1                              # Koneksi internet
```

### 8. Memperbarui Kode
```bash
cd /opt/smartgate
git status                                     # Harus bersih sebelum pull
git pull
sudo systemctl restart smartgate
journalctl -u smartgate -f                     # Pastikan muncul "[OK] Gerbang keluar siap beroperasi"
```

---

## 🔧 Pemecahan Masalah (Troubleshooting)

| Gejala / Kendala | Penyebab Umum | Solusi |
|---|---|---|
| Error `cv2.imshow` / `The function is not implemented` saat start | `fast-plate-ocr` memasang `opencv-python-headless` yang menimpa GUI OpenCV | Jalankan `pip install --force-reinstall --no-deps opencv-python` di dalam `.venv` aktif (atau set `SHOW_PREVIEW = False` pada server tanpa monitor). |
| Gambar plat blur saat mobil datang / gambar berkedip-bergaris di bawah lampu | Autofocus masih mencari fokus, atau anti-flicker kamera tidak sesuai listrik 50 Hz | Matikan autofocus dulu (`v4l2-ctl -d /dev/video0 -c focus_automatic_continuous=0`), lalu cari fokus tertajam dengan perintah **terpisah** `v4l2-ctl -d /dev/video0 -c focus_absolute=<nilai>` saat mobil di titik Sensor IR 1 (digabung dalam satu perintah akan ditolak `Permission denied`), lalu isi `CAMERA_AUTOFOCUS = False` & `CAMERA_FOCUS = <nilai>`; pastikan `CAMERA_POWER_LINE_HZ = 50`. Restart `smartgate`. |
| Kamera 1080p patah-patah (`~1–5 fps`) atau lama saat dibuka di Windows | Backend DirectShow mengabaikan format MJPG pada sebagian webcam | Pastikan `CAMERA_BACKEND = "MSMF"` dan `CAMERA_MJPG = True` di `config.py`. |
| ESP32 selalu dalam `[SIMULASI]` / tidak terdeteksi | Kabel hanya kabel *charge* (tanpa jalur data), driver USB-Serial belum ada, atau port dipakai aplikasi lain | Gunakan kabel USB data, instal driver **CP210x** / **CH340**, tutup *Arduino Serial Monitor*, atau isi `ESP32_PORT` manual (`"COM5"` / `"/dev/ttyUSB0"`). |
| Muncul `[WARN] Push button ditekan terus > 5 dtk` (`ERR:BTN_FAULT`) | Tombol NO nyangkut, kabel `GPIO27` korsleting ke `GND`, terminal yang dipakai NC (bukan NO), atau firmware masih `BUTTON_IS_NC = true` | Pastikan kabel terpasang di terminal **NO** (saat tombol bebas `GPIO27`–`GND` harus terbuka/tidak tersambung), cek isolasi kabel, dan pastikan `BUTTON_IS_NC = false` di `smart_gate_esp32.ino` lalu upload ulang. |
| Layar LCD menyala tetapi kosong / kotak-kotak putih | Kontras potensiometer belum pas, kabel SDA/SCL tertukar, atau ukuran `16×2` vs `20×4` belum sesuai | Putar trimpot biru di belakang modul I2C LCD dengan obeng kecil; pastikan `SDA → GPIO4` dan `SCL → GPIO22`. |
| Kartu RFID di-tap tetapi tidak terbaca di Windows | Jendela terminal maupun jendela kamera OpenCV sedang tidak fokus (tertutup aplikasi lain) | Di Windows, reader RFID bekerja sebagai *keyboard HID*; klik jendela kamera OpenCV atau terminal `main.py` agar tetap aktif. Untuk produksi tanpa fokus jendela, gunakan Mini PC Linux (`evdev`). |
| LCD menampilkan `! DATABASE OFFLINE !` | Service PostgreSQL lokal di Mini PC belum menyala atau kredensial `LOCAL_DB_URL` salah | Pastikan service PostgreSQL aktif (`services.msc` di Windows / `sudo systemctl status postgresql` di Linux) dan jalankan `python scripts/setup_local_db.py`. |
| Dashboard lewat domain menampilkan error `502` / tidak bisa login | `main.py` di Mini PC tidak berjalan (nginx tidak bisa meneruskan ke `:5050`) | Cek `sudo systemctl status smartgate` dan log `journalctl -u smartgate -f` di Mini PC. |

---

## 👥 Pengembang

- **Tim Capstone Design A7** — Jurusan Teknik Elektro, Fakultas Teknik, Universitas Sultan Ageng Tirtayasa (**UNTIRTA**).
