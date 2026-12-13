"""
Konfigurasi Sistem Smart Parking Gate FT UNTIRTA
Arsitektur: Mini PC (Pemrosesan Utama) + ESP32 (Kontrol I/O Gerbang) via USB Serial
Komponen:
  Terhubung ke Mini PC (USB):
    1. Mini PC (ALPR, Database Supabase, Web Stream, Logika Gerbang)
    2. Webcam USB
    3. RFID USB 13.56 MHz
    4. ESP32 DevKit (Kabel USB data — Serial 115200)
  Terhubung ke ESP32 (pin GPIO ESP32, lihat firmware/smart_gate_esp32/smart_gate_esp32.ino):
    5. Sensor IR 1 E18-D80NK Sebelum Palang (GPIO32)
    6. Sensor IR 2 E18-D80NK Setelah Palang (GPIO33)
    7. Push Button Manual (GPIO27)
    8. Motor Servo Palang (GPIO13)
    9. Buzzer Flash AD16-22SM 12V via Transistor NPN (GPIO26)
   10. LCD I2C 20x4 (SDA: GPIO4, SCL: GPIO22)
"""

import sys

# ── Mesin ALPR ──────────────────────────────────
# "LOCAL" = YOLOv8n + PaddleOCR (ONNX) di Mini PC, tetap jalan offline.
#           File model dari notebook alpr_model/new/train_yolo26n_roboflow.ipynb disalin ke ALPR_MODEL_DIR.
#           Jika model / onnxruntime belum ada, otomatis memakai Plate Recognizer (CLOUD).
# "CLOUD" = Plate Recognizer API (butuh internet, kuota 2.500/bulan).
ALPR_ENGINE = "LOCAL"
ALPR_MODEL_DIR = "alpr_model/weightsnew"       # Relatif ke root proyek: plate_det.onnx, plate_rec.onnx, plate_rec_dict.txt
ALPR_DET_FILE = "plate_det_416.onnx"         # File detektor YOLO di ALPR_MODEL_DIR: "plate_det.onnx" (640, paling akurat),
                                             # "plate_det_416.onnx" (~2x lebih cepat di Mini PC), "plate_det_320.onnx" (tercepat, banyak plat terlewat)
ALPR_DET_CONF = 0.5                         # Ambang keyakinan deteksi plat YOLO
ALPR_RUNTIME = "AUTO"                        # "AUTO" = OpenVINO bila terpasang (lebih cepat di CPU Intel), selain itu ONNX Runtime
                                             # "OPENVINO" / "ONNXRUNTIME" = paksa salah satu

# Mesin OCR (pembaca teks plat) untuk ALPR LOCAL. Detektor plat tetap YOLO (plate_det.onnx).
# "FASTPLATE" = fast-plate-ocr (model pretrained, pip install "fast-plate-ocr[onnx]"); plate_rec.onnx tidak wajib.
#               Jika pustaka tidak terpasang, otomatis jatuh ke PP-OCRv5 (bila plate_rec.onnx ada).
# "PADDLE"    = PaddleOCR PP-OCRv5 rec (plate_rec.onnx + plate_rec_dict.txt di ALPR_MODEL_DIR)
ALPR_OCR = "FASTPLATE"
FPO_MODEL = "cct-xs-v2-global-model"         # Model hub fast-plate-ocr (dipakai bila FPO_MODEL_DIR kosong; diunduh sekali ke ~/.cache/fast-plate-ocr)
FPO_MODEL_DIR = "alpr_model/fastplate"       # Mode offline: folder berisi file .onnx + plate_config.yaml (relatif ke root proyek).
                                             # Berisi cct-xs-v2-global (salinan hub). Kosong = pakai FPO_MODEL dari hub.
FPO_MAIN_LINE = False                        # True = buang baris tanggal (crop_main_line) sebelum OCR

# ── Plate Recognizer API ────────────────────────
API_TOKEN = "476ed9b4276c169486fc16e30891cc01f9f0e4f1"          # Token dari platerecognizer.com
API_URL = "https://api.platerecognizer.com/v1/plate-reader/"
API_REGIONS = ["id"]                       # Region Indonesia
API_TIMEOUT = 8                            # Timeout request (detik)

# Cek webcam yang tersambung beserta nama, resolusi & fps: python -m smart_gate.vision.camera
CAMERA_NAME = "NYK NEMESIS"                 # Nama webcam yang dipakai (sebagian nama cukup). "" = webcam fisik pertama
CAMERA_INDEX = 2                            # Cadangan jika paket cv2-enumerate-cameras tidak terpasang
CAMERA_BACKEND = "MSMF"                     # Windows: "MSMF" (disarankan, 1080p MJPG 30fps) atau "DSHOW". Linux otomatis V4L2
CAMERA_WIDTH = 1920                         # Resolusi capture webcam (1080p). Jika kamera tidak mendukung,
CAMERA_HEIGHT = 1080                        # otomatis memakai resolusi maksimal kamera
CAMERA_FPS = 30
CAMERA_MJPG = True                          # Format MJPG wajib untuk 1080p @30fps (YUY2 hanya ~5 fps)
# Fokus & anti-flicker (diterapkan setiap kamera dibuka; Linux via v4l2-ctl, Windows via OpenCV = fokus saja)
CAMERA_AUTOFOCUS = True                     # True = autofocus kontinu; False = fokus manual terkunci di CAMERA_FOCUS
CAMERA_FOCUS = 523                          # Fokus manual (NYK NEMESIS di Linux: 0-1023). Cari nilai tertajam dengan DUA perintah
                                            # terpisah (satu perintah gabungan ditolak "Permission denied"):
                                            #   v4l2-ctl -d /dev/video0 -c focus_automatic_continuous=0
                                            #   v4l2-ctl -d /dev/video0 -c focus_absolute=<nilai>
CAMERA_POWER_LINE_HZ = 50                   # Anti-flicker lampu: 50 (listrik Indonesia), 60, 0 = mati, None = bawaan kamera
PREVIEW_WIDTH = 960                         # Lebar jendela preview desktop (frame diperkecil agar muat di layar)
MAX_IMAGE_SIZE = (1920, 1080)               # Batas maksimal dimensi citra sebelum dikirim ke API
JPEG_QUALITY = 85                           # Kualitas kompresi upload citra

# ── Mikrokontroler ESP32 (Sensor IR, Servo, Buzzer, LCD, Push Button) ─
# Pemetaan pin GPIO kini berada di firmware ESP32 (firmware/smart_gate_esp32/).
ESP32_PORT = "AUTO"          # "AUTO" = deteksi otomatis, atau isi manual: "COM5" (Windows) / "/dev/ttyUSB0" (Linux)
ESP32_BAUD = 115200          # Harus sama dengan SERIAL_BAUD di firmware ESP32
ESP32_HEARTBEAT_TIMEOUT = 2.0  # ESP32 dianggap terputus jika tidak ada data selama N detik

# ── Selektor Mode MAN-OFF-AUTO (kontak ke GPIO18 = AUTO, GPIO23 = MANUAL di ESP32) ─
#   AUTO   : IR 1 + ALPR + RFID, push button, dan buka dari dashboard aktif
#   MANUAL : hanya push button & buka dari dashboard
#   OFF    : semua pemicu buka diabaikan (palang yang sedang terbuka tetap ditutup lewat proteksi IR 2)
SELECTOR_ENABLED = True      # False = abaikan selektor (selalu AUTO), mis. jika selektor dilepas

# ── RFID USB 13.56 MHz (Mode Keyboard / HID) ─────
RFID_MIN_LENGTH = 4          # Panjang minimal UID agar ketikan dianggap kartu RFID
RFID_DEVICE_KEYWORDS = ["rfid", "reader", "card", "hid"]  # Kata kunci nama perangkat (Linux / evdev)

# ── LCD I2C 20x4 (Terpasang di ESP32) ────────────
# Harus sama dengan LCD_COLS / LCD_ROWS di firmware/smart_gate_esp32/smart_gate_esp32.ino
LCD_COLS = 20
LCD_ROWS = 4

# ── Parameter Palang Gerbang Keluar & Timing ─────
GATE_DIRECTION = "OUT"       # Default arah log kendaraan: OUT (Keluar)
SERVO_OPEN_ANGLE = 180         # Sudut servo saat palang terbuka (derajat, hanya di kode)
SERVO_CLOSE_ANGLE = 96       # Sudut servo saat palang tertutup (derajat, hanya di kode)
RFID_WAIT_TIMEOUT = 12.0     # Batas waktu tunggu tap RFID setelah plat terbaca (detik)
GATE_CLOSE_DELAY = 2.0       # Timer jeda setelah Sensor IR 2 bebas sebelum palang menutup (detik)
GATE_MAX_WAIT = 25.0         # Batas waktu maksimal tunggu kendaraan melintas sebelum fail-safe (detik)

# Konfirmasi plat tidak terdaftar (mengurangi salah baca OCR): plat yang tidak terdaftar dipindai ulang
# selama kendaraan masih di Sensor IR 1. Baru ditolak (log + alarm + Security Notification) setelah plat
# yang SAMA terbaca tidak terdaftar sebanyak UNREG_CONFIRM_SCANS kali, lalu IR 1 dikunci (tidak memindai
# lagi) sampai kendaraan meninggalkan sensor. Setiap pindaian memakai 1 kuota Plate Recognizer.
UNREG_CONFIRM_SCANS = 3      # Jumlah bacaan plat sama untuk memastikan tidak terdaftar
UNREG_MAX_SCANS = 5          # Batas total pindaian per kendaraan (hasil berbeda-beda -> ambil plat terbanyak)
UNREG_RESCAN_DELAY = 0.3     # Jeda sebelum pindai ulang otomatis (detik)
UNREG_SESSION_TIMEOUT = 30.0 # Hitungan direset jika tidak ada pindaian selama ini (detik; mode tanpa IR)

# ── Database Lokal (PostgreSQL di Mini PC) ─────────
# Sumber data utama gerbang: tetap berfungsi tanpa internet. Buat database & user-nya: python scripts/setup_local_db.py
LOCAL_DB_URL = "postgresql://smart_gate:smartgate123@localhost:5432/smart_gate"
SYNC_INTERVAL = 10           # Interval sinkronisasi database lokal <-> Supabase (detik)
BACKUP_DIR = "backups/db"    # Folder backup pg_dump harian (scripts/backup_db.py; relatif ke folder proyek atau path absolut)
BACKUP_KEEP_DAYS = 14        # Backup lebih lama dari ini dihapus saat backup baru berhasil (0 = simpan selamanya)
PG_BIN_DIR = ""              # Folder pg_dump/pg_restore jika tidak ada di PATH (kosong = cari di PATH)

# ── Halaman HMI (status gerbang real-time) ─────────
# Dibaca dashboard lewat GET /api/system/status (API lokal Mini PC)
LOG_BUFFER_LINES = 1000      # Jumlah baris output main.py terakhir yang ditampilkan halaman System Log (disimpan di memori)
LOG_HISTORY_DIR = "logs/system"  # Riwayat peringatan & error System Log (1 file per hari, relatif ke folder proyek)
LOG_HISTORY_DAYS = 90        # Riwayat lebih lama dari ini dihapus otomatis saat main.py dimulai (0 = simpan selamanya)
GATE_ID = "EXIT-1"           # ID gerbang di snapshot status (nanti gerbang masuk memakai ID lain)

# ── Database Cloud (Supabase) — Salinan Cloud & Registrasi Mandiri (/register) ──
# Dapatkan dari: Supabase Dashboard -> Project Settings -> API
SUPABASE_URL = "https://endnfikkzdixablcpamy.supabase.co"
SUPABASE_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImVuZG5maWtremRpeGFibGNwYW15Iiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTE5ODMzNzMsImV4cCI6MjEwNzU1OTM3M30.4AcnOGYLdHVIPDsQlt2bILxOJ2nswr8OPpgfnDCFqN0"

# ── Penyimpanan & Debug ──────────────────────────
SAVE_RESULTS = True                         # Simpan foto hasil deteksi ke folder output/
OUTPUT_DIR = "output/"                      # Folder penyimpanan citra
SHOW_PREVIEW = sys.platform.startswith('win')  # Jendela live kamera desktop: otomatis aktif di Windows, mati di Mini PC headless
STREAM_ENABLED = True                       # Siarkan live video ke Web Dashboard via HTTP MJPEG
STREAM_PORT = 5050                          # Port dashboard lokal + kamera (http://<IP-Mini-PC>:5050)

# ── Live Stream Dashboard Lokal (Latensi Rendah) ──
# Di jaringan lokal dashboard memakai MJPEG push (/video_feed): setiap frame langsung dikirim saat tersedia.
STREAM_WIDTH = 960                          # Lebar frame stream (1080p diperkecil). Lebih kecil = lebih ringan & cepat
STREAM_JPEG_QUALITY = 70                    # Kualitas JPEG stream (50-80). Lebih rendah = ukuran kecil, latensi turun
STREAM_MAX_FPS = 30                         # Batas fps stream (0 = ikuti fps kamera)
