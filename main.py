"""
Sistem Smart Parking Gate FT UNTIRTA (EXIT GATE — GERBANG KELUAR)
Platform: Mini PC (Pusat Pemrosesan) + ESP32 (Kontrol I/O Gerbang via USB Serial)

Sistem Verifikasi Ganda (Dual-Factor Authentication):
- KEDUA PARAMETER (PLAT NOMOR DAN KARTU RFID) HARUS COCOK dengan database!
- Jika plat cocok dan kartu RFID cocok milik kendaraan yang sama -> Palang KELUAR terbuka.
- Jika plat terdaftar tetapi kartu salah/berbeda -> Palang TETAP TERTUTUP (Alarm bunyi).
- Jika kendaraan belum terdaftar (Tamu) -> Petugas verifikasi manual lalu tekan Push Button.

Komponen Terintegrasi:
  Mini PC (USB):
  1. Mini PC (Pusat Kontrol: ALPR, Database, Web Stream)
  2. Webcam USB (Perekam Plat Keluar)
  3. RFID USB 13.56 MHz (Pembaca Kartu Civitas)
  4. ESP32 DevKit (USB Serial)
  ESP32 (GPIO):
  5. Buzzer Flash AD16-22SM 12V (GPIO26 via Transistor NPN)
  6. Motor Servo Palang (GPIO13)
  7. LCD I2C 20x4 (SDA: GPIO4, SCL: GPIO22)
  8. Push Button Manual (GPIO27)
  9. Dual Sensor Infrared E18-D80NK:
     - Sensor IR 1 (Sebelum Palang): GPIO32 (Deteksi Kedatangan / ALPR)
     - Sensor IR 2 (Setelah Palang): GPIO33 (Pemicu Penutup Palang)
"""

import os
import re
import sys
import time
import argparse

# Harus diset SEBELUM cv2 di-import: tanpa ini backend MSMF butuh ~30 detik untuk membuka webcam
os.environ.setdefault("OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS", "0")

import cv2

import config
from smart_gate.vision.camera import CameraStream
from smart_gate.hardware.hardware import HardwareManager
from smart_gate.vision.local_alpr import create_alpr, draw_results
from smart_gate.database.gate_database import GateDatabase
from smart_gate.database.local_db import normalize_plate
from smart_gate.web.stream_server import VideoStreamServer
from smart_gate.system_status import SystemStatus
from smart_gate import system_log
import threading


class SmartParkingExitGate:
    def __init__(self):
        print("=" * 65)
        print("  SMART PARKING GATE FT UNTIRTA — GERBANG KELUAR (EXIT ONLY)")
        print("  Sistem Verifikasi: DUAL AUTH (PLAT DAN RFID HARUS MATCH!)")
        print("  Bypass Tamu: Push Button Manual Petugas")
        print("  Database: POSTGRESQL LOKAL MINI PC (Arah: OUT / Keluar)")
        print("=" * 65)

        # 1. Inisialisasi Perangkat Keras
        self.hw = HardwareManager()

        # 2. Inisialisasi Database Lokal & ALPR
        self.db = GateDatabase()
        self.alpr = create_alpr()   # ALPR lokal (ONNX di Mini PC)

        # Status gerbang untuk halaman HMI (API lokal /api/system/status)
        self.status = SystemStatus(self.hw, self.db)
        self.db.status_provider = self.status.snapshot
        self.remote_trigger = None   # Nama operator jika capture dipicu dari HMI web

        # 3. Inisialisasi Live Web Stream Server (Port 5050)
        self.stream_server = None
        if getattr(config, 'STREAM_ENABLED', True):
            self.stream_server = VideoStreamServer(
                port=getattr(config, 'STREAM_PORT', 5050),
                width=getattr(config, 'STREAM_WIDTH', 640),
                quality=getattr(config, 'STREAM_JPEG_QUALITY', 60),
                max_fps=getattr(config, 'STREAM_MAX_FPS', 0),
                db=self.db
            )
            self.stream_server.start()

        # 4. Listener Tombol Terminal VSCode (Spasi, M, Q)
        self.terminal_trigger = False
        self.terminal_manual = False
        self.terminal_quit = False
        self.stop_terminal_listener = False
        self._start_terminal_listener()

        # Konfirmasi plat tidak terdaftar (pindai ulang s/d UNREG_CONFIRM_SCANS kali, lalu kunci IR 1)
        self._unreg_counts = {}      # plat (dinormalisasi) -> jumlah terbaca tidak terdaftar
        self._unreg_total = 0        # total pindaian tidak terdaftar untuk kendaraan saat ini
        self._unreg_last = 0.0
        self._ir1_locked = False     # True = IR 1 diabaikan sampai kendaraan meninggalkan sensor
        self._rescan_pending = False # True = pindai ulang otomatis di putaran berikutnya (tanpa perlu pemicu)

        self._mode = self.hw.mode    # Posisi selektor terakhir yang sudah diproses loop utama

        # 5. Inisialisasi Kamera USB (thread terpisah: live stream tetap berjalan saat verifikasi)
        self.camera = CameraStream(
            on_frame=self.stream_server.update_frame if self.stream_server else None
        )
        self.db.camera = self.camera   # API /api/camera (fokus & refresh kamera dari dashboard)

        if config.SAVE_RESULTS:
            os.makedirs(config.OUTPUT_DIR, exist_ok=True)

        # Standby gerbang keluar
        self.hw.lcd.display(
            " GERBANG KELUAR FT  ",
            "  UNTIRTA CILEGON   ",
            "SISTEM DUAL-AUTH OK ",
            "  PALANG TERTUTUP   "
        )
        self.hw.close_gate()
        time.sleep(1.5)
        self.hw.lcd.display_standby()

        print("[OK] Gerbang keluar siap beroperasi dengan verifikasi PLAT + RFID!\n")

    def _start_terminal_listener(self):
        """
        Membaca tombol keyboard (Spasi, M, Q) langsung di Terminal VSCode.
        Ketikan RFID USB (mode keyboard) yang masuk ke terminal diteruskan ke buffer RFID.
        Di Linux/macOS dialihkan ke _start_terminal_listener_posix() (terminal SSH).
        """
        if not sys.platform.startswith('win'):
            self._start_terminal_listener_posix()
            return

        def _terminal_loop():
            import msvcrt
            while not self.stop_terminal_listener:
                try:
                    if msvcrt.kbhit():
                        ch = msvcrt.getch()
                        if ch in (b'\x00', b'\xe0'):  # Tombol khusus (panah/F1..), abaikan kode keduanya
                            msvcrt.getch()
                            continue
                        if self.hw.feed_keyboard_char(ch.decode('latin-1')):
                            continue
                        if ch in (b' ', b'\r'):  # Tombol SPASI atau ENTER ditekan di terminal VSCode
                            self.terminal_trigger = True
                        elif ch in (b'm', b'M'):  # Tombol M (Buka Manual)
                            self.terminal_manual = True
                        elif ch in (b'q', b'Q', b'\x1b'):  # Tombol Q atau ESC
                            self.terminal_quit = True
                            break
                    time.sleep(0.04)
                except Exception:
                    break

        t = threading.Thread(target=_terminal_loop, daemon=True)
        t.start()

    def _start_terminal_listener_posix(self):
        """
        Versi Linux/macOS: membaca tombol SPASI/ENTER, M, Q dari terminal (mis. sesi SSH ke Mini PC).
        Hanya aktif jika stdin adalah TTY — saat berjalan sebagai service systemd langsung dilewati.
        Ketikan TIDAK diteruskan ke buffer RFID (di Linux RFID USB dibaca lewat evdev).
        """
        try:
            if sys.stdin is None or not sys.stdin.isatty():
                return
            import termios
            import tty
            import select
            import atexit
            fd = sys.stdin.fileno()
            old_settings = termios.tcgetattr(fd)
        except Exception:
            return

        def _restore_terminal():
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
            except Exception:
                pass

        self._restore_terminal = _restore_terminal
        atexit.register(_restore_terminal)

        try:
            tty.setcbreak(fd)  # Baca per karakter tanpa ENTER; ISIG tetap aktif sehingga Ctrl+C berfungsi
        except Exception as e:
            print(f"[WARN] Tidak dapat mengaktifkan input tombol terminal: {e}")
            return

        def _terminal_loop():
            while not self.stop_terminal_listener:
                try:
                    ready, _, _ = select.select([fd], [], [], 0.1)
                    if not ready:
                        continue
                    ch = os.read(fd, 1)
                    if not ch:  # EOF (terminal ditutup)
                        break
                    if ch in (b' ', b'\r', b'\n'):  # SPASI atau ENTER
                        self.terminal_trigger = True
                    elif ch in (b'm', b'M'):  # Buka Manual
                        self.terminal_manual = True
                    elif ch in (b'q', b'Q'):  # Keluar
                        self.terminal_quit = True
                        break
                except Exception:
                    break

        t = threading.Thread(target=_terminal_loop, daemon=True)
        t.start()

    def _wait_key(self, delay_ms: int) -> int:
        """cv2.waitKey yang meneruskan ketikan RFID USB (mode keyboard) ke buffer RFID."""
        key = cv2.waitKey(delay_ms) & 0xFF
        if key != 255 and self.hw.feed_keyboard_char(chr(key)):
            return 255
        return key

    def _show_for(self, seconds: float):
        """Tahan tampilan jendela kamera tanpa menghilangkan ketikan RFID yang masuk."""
        end = time.time() + seconds
        while time.time() < end and not self._manual_waiting():
            self._wait_key(20)

    def _manual_waiting(self) -> bool:
        """
        True jika petugas meminta buka palang (push button / tombol M / dashboard) dan belum diproses.
        Hanya mengintip: proses yang sedang berjalan berhenti, lalu loop utama yang membuka palang.
        """
        if self.hw.mode not in ("AUTO", "MANUAL"):
            return False
        return self.terminal_manual or self.hw.esp.has_button_press() or self.db.has_pending_open()

    def _hold(self, seconds: float):
        """Jeda (mis. menahan pesan LCD) yang langsung berakhir saat petugas meminta buka palang."""
        end = time.time() + seconds
        while time.time() < end and not self._manual_waiting():
            time.sleep(0.03)

    def _discard_extra_presses(self):
        """Buang tekanan tombol berlebih selama palang terbuka agar palang tidak terbuka lagi setelah menutup."""
        self.hw.esp.clear_button_presses()
        self.terminal_manual = False

    def _fit_preview(self, frame):
        """Salinan frame yang diperkecil untuk jendela preview (frame 1080p lebih besar dari layar)."""
        max_w = getattr(config, 'PREVIEW_WIDTH', 960)
        h, w = frame.shape[:2]
        if w <= max_w:
            return frame.copy()
        return cv2.resize(frame, (max_w, int(h * max_w / w)), interpolation=cv2.INTER_AREA)

    def capture_frame(self):
        """Ambil 1 frame citra terbaru dari webcam USB (diambil setelah fungsi dipanggil)."""
        return self.camera.read_fresh()

    def _publish_capture(self, image=None, status="", message="", plate=None, confidence=None, owner=None):
        """
        Kirim hasil snapshot sistem (citra capture + anotasi deteksi plat) ke halaman Security Notification.
        image=None hanya memperbarui status/pesan snapshot terakhir (mis. hasil verifikasi setelah tap RFID).
        """
        self.status.set_result(status=status, message=message, plate=plate, confidence=confidence, owner=owner)
        if not self.stream_server:
            return
        info = {"status": status, "message": message}
        if plate is not None:
            info["plate"] = plate
        if confidence is not None:
            info["confidence"] = round(float(confidence), 4)
        if owner is not None:
            info["owner"] = owner
        try:
            self.stream_server.set_capture(image, **info)
        except Exception as e:
            print(f"[WARN] Gagal memperbarui snapshot dashboard: {e}")

    def handle_exit_success(self, info: dict):
        """Aksi saat KEDUA PARAMETER (Plat + RFID) COCOK atau AUTO-BIND Berhasil."""
        plate = info.get("plate", "-")
        owner = info.get("owner_name", "Civitas")
        cat = info.get("category", "STUDENT")
        auto_bound = info.get("auto_bound", False)

        if auto_bound:
            print(f"\n>>> [AUTO-BIND RFID & AKSES KELUAR DITERIMA \u2705] Kartu '{info.get('rfid_uid')}' resmi terikat ke {owner} ({plate})!")
            self.hw.lcd.display(
                "*AKTIVASI KARTU OK!*",
                f"{plate} ({cat[:7]})",
                f"{owner[:20]}",
                "HATI-HATI DI JALAN:)"
            )
        else:
            print(f"\n>>> [AKSES KELUAR DITERIMA \u2705] PLAT & RFID COCOK: {owner} ({plate})")
            self.hw.lcd.display(
                "*** AKSES KELUAR ***",
                f"{plate} ({cat[:7]})",
                f"{owner[:20]}",
                "HATI-HATI DI JALAN:)"
            )

        # 2. Buka Palang Gerbang Keluar (config.SERVO_OPEN_ANGLE)
        self.hw.open_gate()

        # 4. Catat log keluar ke database lokal (vehicle_logs)
        self.db.log_vehicle(
            plate_text=plate,
            confidence=info.get("confidence", 95.0),
            direction="OUT",
            method="ALPR+RFID",
            custom_info=info
        )

        # 5. Keamanan & Penutup Palang Otomatis (Sensor IR 2 + Safety Timer)
        self.wait_and_close_gate()

    def handle_exit_failed(self, info: dict, reason: str = "TIDAK COCOK"):
        """Aksi saat verifikasi keluar gagal (Salah Kartu / Belum Terdaftar)."""
        plate = info.get("plate", "TIDAK DIKENAL")
        rfid = info.get("rfid_uid", "-")
        status = info.get("status", "TIDAK TERDAFTAR")
        self.status.set_stage("DENIED", reason)

        if reason == "RFID_MISMATCH":
            print(f"\n>>> [AKSES DITOLAK \u26a0\ufe0f] KARTU TIDAK SESUAI DENGAN PLAT: {plate} vs RFID {rfid}")
            self.hw.lcd.display(
                "! DATA TIDAK COCOK !",
                f"PLAT: {plate[:14]}",
                "KARTU BUKAN MILIKNYA",
                "MOHON LAPOR SATPAM  "
            )
        elif reason == "DB_OFFLINE":
            print(f"\n>>> [AKSES DITOLAK \u26a0\ufe0f] DATABASE LOKAL TIDAK DAPAT DIAKSES: {plate}")
            self.hw.lcd.display(
                "! DATABASE OFFLINE !",
                f"PLAT: {plate[:14]}",
                "VERIFIKASI GAGAL    ",
                "MOHON LAPOR PETUGAS "
            )
        else:
            print(f"\n>>> [AKSES DITOLAK \u26a0\ufe0f] BELUM TERDAFTAR: {plate}")
            self.hw.lcd.display(
                "** BELUM TERDAFTAR *",
                f"{plate[:20]}",
                "VERIFIKASI GAGAL    ",
                "MOHON LAPOR PETUGAS "
            )

        # Alarm Buzzer Strobo Panjang
        self.hw.buzzer_alert()

        # Palang TETAP TERTUTUP demi keamanan
        self.hw.close_gate()

        # Catat kegagalan ke database lokal
        self.db.log_vehicle(
            plate_text=plate,
            confidence=info.get("confidence", 80.0),
            direction="OUT",
            method="ALPR+RFID",
            custom_info=info
        )

        self._hold(3.0)
        self.hw.lcd.display_standby()
        self.status.set_stage("STANDBY")

    def handle_manual_override(self):
        """Buka gerbang keluar manual via Push Button oleh Petugas (Tamu/Belum Terdaftar)."""
        print("\n>>> [MANUAL KELUAR] Tombol ditekan oleh petugas! Membuka gerbang keluar...")
        self.hw.lcd.display(
            "** MANUAL KELUAR ** ",
            "PETUGAS BUKA GERBANG",
            "PALANG DIBUKA       ",
            "SILAKAN MELINTAS... "
        )
        self.hw.open_gate()

        # Catat log keluar manual ke database lokal
        manual_info = {
            "matched": True,
            "plate": "MANUAL-EXIT",
            "owner_name": "Tamu (Buka Manual)",
            "category": "ACADEMIC COMMUNITY",
            "nim_nip": "-",
            "status": "MANUAL",
            "confidence": 100.0
        }
        self.db.log_vehicle(
            plate_text="MANUAL-EXIT",
            confidence=100.0,
            direction="OUT",
            method="MANUAL",
            custom_info=manual_info
        )

        # Keamanan & Penutup Palang Otomatis (Sensor IR 2 + Safety Timer)
        self.wait_and_close_gate()

    def handle_web_remote_override(self, cmd_info: dict):
        """
        Buka gerbang keluar via Web Dashboard Petugas (API lokal: :5050 atau domain Cloudflare Tunnel).
        Log hanya dicatat di sini (saat palang benar-benar dibuka), bukan oleh dashboard.
        """
        operator = cmd_info.get("operator_name") or "Petugas Web"
        print(f"\n>>> [REMOTE WEB KELUAR] Perintah buka palang diterima dari DASHBOARD oleh: {operator}!")
        self.hw.lcd.display(
            "** REMOTE BUKA WEB *",
            f"PETUGAS: {operator[:11]}",
            "PALANG DIBUKA       ",
            "SILAKAN MELINTAS... "
        )
        self.hw.open_gate()

        # Plat target dari dashboard (field plate); kosong / MANUAL-WEB = tamu
        plate = (cmd_info.get("plate") or "").strip()
        vehicle = self.db.lookup_vehicle(plate) if plate and plate != "MANUAL-WEB" else {"matched": False}

        if vehicle.get("matched"):
            manual_info = {**vehicle, "status": "MANUAL", "confidence": 100.0}
        else:
            manual_info = {
                "matched": True,
                "plate": plate or "MANUAL-WEB",
                "owner_name": f"Tamu (Web: {operator})",
                "category": "ACADEMIC COMMUNITY",
                "nim_nip": "-",
                "status": "MANUAL",
                "confidence": 100.0
            }
        self.db.log_vehicle(
            plate_text=manual_info["plate"],
            confidence=100.0,
            direction="OUT",
            method="WEB_MANUAL",
            custom_info=manual_info
        )

        # Keamanan & Penutup Palang Otomatis (Sensor IR 2 + Safety Timer)
        self.wait_and_close_gate()

    def handle_remote_command(self, cmd: dict):
        """Perintah dari HMI / dashboard (API lokal): OPEN_GATE, CAPTURE, BEEP, BUZZER_ON, BUZZER_OFF."""
        command = (cmd.get("command") or "OPEN_GATE").upper()
        operator = cmd.get("operator_name") or "Petugas Web"
        mode = self.hw.mode
        if (command == "OPEN_GATE" and mode not in ("AUTO", "MANUAL")) or (command == "CAPTURE" and mode != "AUTO"):
            print(f"\n[MODE] Perintah {command} dari {operator} diabaikan: selektor di posisi {mode}.")
        elif command == "OPEN_GATE":
            self.handle_web_remote_override(cmd)
        elif command == "CAPTURE":
            # Diproses di putaran berikutnya seperti tombol SPASI (lewat alur verifikasi normal)
            self.remote_trigger = operator
        elif command == "BEEP":
            print(f"\n[HMI] Tes buzzer oleh {operator}.")
            self.hw.buzzer_beep(0.15, 2)
        elif command in ("BUZZER_ON", "BUZZER_OFF"):
            # Latch: buzzer menyala terus sampai dimatikan lagi dari HMI (tidak ikut mati saat palang menutup)
            on = command == "BUZZER_ON"
            print(f"\n[HMI] Buzzer {'DINYALAKAN (latch)' if on else 'DIMATIKAN'} oleh {operator}.")
            self.hw.buzzer_latch(on)

    def wait_and_close_gate(self):
        """
        Logika Penutup Palang Otomatis Berbasis 2 Sensor Infrared (Bebas Bug):
        - Sensor IR 1 (Sebelum Palang): Memastikan kendaraan mulai maju.
        - Sensor IR 2 (Setelah Palang): Mendeteksi kendaraan melintas melewati palang.

        Alur Eksekusi Tanpa Bug:
        1. Tunggu kendaraan bergerak maju & memicu Sensor IR 2 (ESP32 melaporkan IR2 = 1).
           Jika kendaraan mogok/batal melintas hingga GATE_MAX_WAIT detik, palang ditutup fail-safe.
        2. Tunggu kendaraan SELESAI melintasi Sensor IR 2 (ESP32 melaporkan IR2 = 0).
           Mencegah palang turun saat bodi kendaraan masih berada di bawah palang/sensor.
        3. Mulai timer jeda GATE_CLOSE_DELAY (misal 2.0 detik) sebelum palang menutup.
           PROTEKSI RE-TRIGGER: Jika Sensor IR 2 terhalang kembali selama countdown
           (misal kendaraan panjang / ada mobil lain menempel), timer otomatis DIRESET
           dan kembali menunggu sensor bebas agar palang tidak pernah menimpa kendaraan!
        4. Setelah timer selesai dan aman, buzzer berbunyi singkat & palang ditutup (config.SERVO_CLOSE_ANGLE).
        """
        self.status.set_stage("GATE_OPEN")
        if not self.hw.is_connected:
            # Mode Simulasi (ESP32 belum terhubung)
            print("  [SIMULASI] Menunggu kendaraan melaju menuju Sensor IR 2 (Setelah Palang)...")
            time.sleep(1.2)
            print("  [SIMULASI] Sensor IR 2 TERDETEKSI (Kendaraan sedang melintas di bawah palang).")
            self.status.set_stage("PASSING", "simulasi")
            time.sleep(1.2)
            print("  [SIMULASI] Sensor IR 2 BEBAS (Kendaraan telah melewati palang).")
            print(f"  [SIMULASI] Menjalankan safety timer {config.GATE_CLOSE_DELAY} detik sebelum menutup palang...")
            self.status.set_stage("CLOSING", "simulasi")
            time.sleep(config.GATE_CLOSE_DELAY)
            self._discard_extra_presses()
            self.hw.close_gate()
            print("  [GERBANG] Palang berhasil ditutup kembali.")
            self._hold(1.0)
            self.hw.lcd.display_standby()
            self.status.set_stage("STANDBY")
            return

        start_time = time.time()
        max_wait = getattr(config, 'GATE_MAX_WAIT', 25.0)
        close_delay = getattr(config, 'GATE_CLOSE_DELAY', 2.0)

        print("\n  [SAFETY GATE] Palang terbuka. Menunggu kendaraan menuju Sensor IR 2 (Setelah Palang)...")
        self.hw.lcd.display(
            "  SILAKAN MELINTAS  ",
            "   HATI-HATI JALAN  ",
            "MENUJU SENSOR 2...  ",
            "   PALANG TERBUKA   "
        )

        # -----------------------------------------------------------------
        # TAHAP 1: Tunggu kendaraan menyentuh/memicu Sensor IR 2
        # -----------------------------------------------------------------
        sensor2_triggered = False
        while time.time() - start_time < max_wait:
            if self.hw.is_vehicle_at_sensor2():
                sensor2_triggered = True
                print("  [IR 2 AKTIF \u2705] Kendaraan terdeteksi melintasi Sensor IR 2!")
                break
            time.sleep(0.05)

        # Kasus Fail-safe: Kendaraan tidak pernah mencapai Sensor 2 dalam GATE_MAX_WAIT detik
        if not sensor2_triggered:
            if not self.hw.is_vehicle_at_sensor1():
                print(f"  [FAIL-SAFE] Timeout {max_wait}s: Kendaraan batal melintas / sudah pergi. Menutup palang.")
            else:
                print(f"  [FAIL-SAFE] Timeout {max_wait}s: Menutup palang demi keamanan.")
            self._discard_extra_presses()
            self.hw.close_gate()
            self._hold(1.0)
            self.hw.lcd.display_standby()
            self.status.set_stage("STANDBY")
            return

        # -----------------------------------------------------------------
        # TAHAP 2: Tunggu kendaraan SELESAI melintasi Sensor IR 2
        # (Sensor 2 harus kembali HIGH / tidak terhalang)
        # -----------------------------------------------------------------
        self.status.set_stage("PASSING")
        print("  [IR 2 PROSES] Kendaraan sedang melintas. Menunggu seluruh bodi melewati Sensor 2...")
        self.hw.lcd.display(
            " KENDARAAN MELINTAS ",
            "   JANGAN BERHENTI  ",
            "MELEWATI SENSOR 2...",
            "   PALANG TERBUKA   "
        )

        stuck_timeout = 25.0
        stuck_start = time.time()
        while self.hw.is_vehicle_at_sensor2():
            if time.time() - stuck_start > stuck_timeout:
                print("  [WARN] Kendaraan terdiam di atas Sensor IR 2 lebih dari 25s!")
                break
            time.sleep(0.1)

        print("  [IR 2 CLEAR \u2705] Kendaraan telah selesai melewati Sensor IR 2.")

        # -----------------------------------------------------------------
        # TAHAP 3: Safety Countdown Timer sebelum palang menutup
        # Dengan re-trigger protection: jika Sensor 2 terhalang lagi, reset timer!
        # -----------------------------------------------------------------
        print(f"  [SAFETY TIMER] Memulai timer penutup {close_delay} detik...")
        self.status.set_stage("CLOSING")

        timer_remaining = close_delay
        interval = 0.1
        while timer_remaining > 0:
            # Re-trigger protection: Jika ada kendaraan susulan / objek terdeteksi lagi di IR 2
            if self.hw.is_vehicle_at_sensor2():
                print("  [RE-TRIGGER \u26a0\ufe0f] Sensor IR 2 kembali terhalang! Mereset safety timer...")
                self.status.set_stage("PASSING", "timer direset")
                self.hw.lcd.display(
                    "OBJEK TERDETEKSI IR2",
                    "MENUNGGU BEBAS...   ",
                    "TIMER DIRESET       ",
                    "PALANG TETAP TERBUKA"
                )
                while self.hw.is_vehicle_at_sensor2():
                    time.sleep(0.1)
                timer_remaining = close_delay # Reset timer penuh
                self.status.set_stage("CLOSING", "timer direset")
                continue

            self.hw.lcd.display(
                "  KENDARAAN LEWAT   ",
                " SENSOR 2 CLEAR OK  ",
                "PALANG AKAN MENUTUP ",
                f"WAKTU: {timer_remaining:.1f} DETIK"
            )
            time.sleep(interval)
            timer_remaining -= interval

        # -----------------------------------------------------------------
        # TAHAP 4: Tutup Palang (buzzer mati otomatis setelah palang tiba di posisi tertutup)
        # -----------------------------------------------------------------
        self._discard_extra_presses()
        self.hw.close_gate()
        print("  [GERBANG] Palang berhasil ditutup kembali.")

        self.hw.lcd.display(
            " GERBANG KELUAR FT  ",
            "  UNTIRTA CILEGON   ",
            "  PALANG TERTUTUP   ",
            "    TERIMA KASIH    "
        )
        self._hold(1.5)

        # Tunggu sampai Sensor 1 benar-benar bebas sebelum siap menerima kendaraan baru
        # (berhenti menunggu jika petugas meminta buka palang)
        debounce_start = time.time()
        while (self.hw.is_vehicle_at_sensor1() and time.time() - debounce_start < 4.0
               and not self._manual_waiting()):
            time.sleep(0.05)

        self.hw.lcd.display_standby()
        self.status.set_stage("STANDBY")

    def _update_mode(self) -> str:
        """Baca selektor MAN-OFF-AUTO; saat berubah, buang pemicu lama & perbarui LCD."""
        mode = self.hw.mode
        if mode != self._mode:
            print(f"\n[MODE] Selektor: {self._mode} -> {mode}")
            if mode == "ERROR":
                print("[WARN] Kontak AUTO & MANUAL tertutup bersamaan. Periksa kabel selektor (GPIO18 / GPIO23).")
            self._mode = mode
            self._rescan_pending = False
            self._reset_unreg_session()
            self.status.set_stage("STANDBY")
            self.status.end_sequence()
            self.hw.lcd.display_standby()
        return mode

    def _auto_cancelled(self) -> bool:
        """
        True jika verifikasi harus dibatalkan: petugas meminta buka palang (dibuka loop utama segera
        setelah ini) atau selektor dipindah dari AUTO.
        """
        if self._manual_waiting():
            print("  [MANUAL] Verifikasi dibatalkan: petugas meminta buka palang.")
            self._publish_capture(status="CANCELLED", message="Verifikasi dibatalkan, palang dibuka manual oleh petugas")
            return True
        mode = self.hw.mode
        if mode == "AUTO":
            return False
        print(f"  [MODE] Verifikasi dibatalkan: selektor dipindah ke {mode}.")
        self._publish_capture(status="CANCELLED", message=f"Verifikasi dibatalkan, selektor di posisi {mode}")
        self.hw.lcd.display_standby()
        return True

    def _reset_unreg_session(self):
        self._unreg_counts = {}
        self._unreg_total = 0
        self._unreg_last = 0.0

    def _record_unreg_scan(self, plate_text: str):
        """Catat satu bacaan plat tidak terdaftar. Return (jumlah plat ini, total pindaian, plat terbanyak)."""
        if time.time() - self._unreg_last > getattr(config, 'UNREG_SESSION_TIMEOUT', 30.0):
            self._reset_unreg_session()
        key = normalize_plate(plate_text) or plate_text
        self._unreg_counts[key] = self._unreg_counts.get(key, 0) + 1
        self._unreg_total += 1
        self._unreg_last = time.time()
        top = max(self._unreg_counts, key=self._unreg_counts.get)
        return self._unreg_counts[key], self._unreg_total, top

    def _log_gate_event(self, status: str, plate: str = "UNKNOWN", confidence: float = 0.0):
        """
        Catat kejadian gagal sebelum verifikasi ganda (plat terbaca tetapi RFID tidak di-tap)
        agar muncul di Vehicle Log & Security Notification. Tidak dihitung sebagai kendaraan keluar.
        """
        plate = (plate or "UNKNOWN").strip().upper() or "UNKNOWN"
        # Pemilik & kategori diambil dari kendaraan terdaftar; UID tidak dicatat karena kartu tidak di-tap
        vehicle = self.db.lookup_vehicle(plate)
        registered = vehicle.get("matched")
        info = {
            "matched": False,
            "plate": vehicle["plate"] if registered else plate,
            "owner_name": vehicle["owner_name"] if registered else "-",
            "category": vehicle["category"] if registered else "-",
            "nim_nip": vehicle["nim_nip"] if registered else "-",
            "rfid_uid": "",
            "status": status,
        }
        self.db.log_vehicle(plate_text=info["plate"], confidence=confidence, direction="OUT",
                            method="ALPR", custom_info=info)

    def process_dual_verification(self, initial_rfid: str = None, frame=None, rescan: bool = False):
        """Jalankan verifikasi ganda sambil memperbarui tahap proses untuk halaman HMI.
        Waktu keseluruhan dihitung dari sini sampai gerbang siaga lagi; pindai ulang melanjutkan hitungan yang sama."""
        if not rescan:
            self.status.start_sequence()
        self.status.set_stage("RESCAN" if rescan else "CAPTURE")
        try:
            self._process_dual_verification(initial_rfid=initial_rfid, frame=frame, rescan=rescan)
        finally:
            self.status.set_stage("RESCAN" if self._rescan_pending else "STANDBY")
            if not self._rescan_pending:
                self.status.end_sequence()

    def _process_dual_verification(self, initial_rfid: str = None, frame = None, rescan: bool = False):
        """
        Alur Verifikasi Ganda:
        1. Baca Plat Nomor dari Kamera USB.
        2. Minta Pengendara Tap Kartu RFID (atau gunakan initial_rfid jika tap duluan).
        3. Cocokkan: KEDUA parameter (Plat & RFID) HARUS sesuai dengan data yang sama di database.
        rescan=True: pindai ulang konfirmasi plat tidak terdaftar (tanpa beep, tahan preview singkat
        agar secepat mungkin).
        """
        if not rescan:
            print("\n[PROSES VERIFIKASI GANDA] Kendaraan terdeteksi di gerbang keluar...")
            self.hw.lcd.display(
                "KENDARAAN KELUAR... ",
                "MENGAMBIL FOTO PLAT ",
                "MEMBACA PLAT NOMOR..",
                "MOHON TUNGGU...     "
            )

        # 1. Ambil foto dan deteksi plat via Webcam USB
        if frame is None:
            frame = self.capture_frame()
        if frame is None:
            print("[ERROR] Gagal membaca webcam!")
            self.hw.lcd.display(
                "  GAGAL AMBIL FOTO  ",
                "PERIKSA WEBCAM USB  ",
                "TEKAN TOMBOL MANUAL ",
                "HUBUNGI PETUGAS     "
            )
            self._hold(2.0)
            self.hw.lcd.display_standby()
            return

        # Simpan snapshot mentah untuk memudahkan pengecekan hasil pemotretan
        if config.SAVE_RESULTS:
            cv2.imwrite(os.path.join(config.OUTPUT_DIR, "latest_capture.jpg"), frame)

        if self._auto_cancelled():
            return

        alpr_res = self.alpr.recognize(frame)
        usage = alpr_res.get("usage") or {}   # kosong bila gagal -> HMI menampilkan "-"
        self.status.set_detect_time(usage.get("local_ms"))
        if not alpr_res.get("success"):
            err_msg = alpr_res.get("error") or "ALPR lokal gagal"
            print(f"  [ERROR] {err_msg}")
            self._publish_capture(frame, status="OCR_ERROR", message=str(err_msg)[:160], plate="", confidence=0.0)
            self.hw.lcd.display(
                " GAGAL MEMBACA PLAT ",
                "SISTEM ALPR ERROR   ",
                "TEKAN TOMBOL MANUAL ",
                "HUBUNGI PETUGAS     "
            )
            self._hold(2.0)
            self.hw.lcd.display_standby()
            return

        if not alpr_res.get("results"):
            print("  [--] Tidak ada plat nomor terdeteksi pada citra. Pastikan plat menghadap kamera & pencahayaan cukup.")
            self._publish_capture(frame, status="NO_PLATE", message="Tidak ada plat nomor terdeteksi pada citra",
                                  plate="", confidence=0.0)
            self.hw.lcd.display(
                "PLAT TIDAK TERBACA  ",
                "DEKATKAN KENDARAAN  ",
                "ATAU TEKAN TOMBOL   ",
                "MANUAL OLEH PETUGAS "
            )
            self._hold(2.0)
            self.hw.lcd.display_standby()
            return

        best = alpr_res["results"][0]
        plate_text = best.get("plate_text", "")
        conf = best.get("confidence", 0.0)

        annotated = draw_results(frame.copy(), [best])
        if config.SAVE_RESULTS:
            # Nama = exit_<YYYYMMDD>_<HHMMSS>_<plat> waktu lokal (contoh: exit_20261217_175340_A2677DD.jpg)
            plate_name = "".join(c for c in plate_text.upper() if c.isalnum()) or "TANPA_PLAT"
            fname = os.path.join(config.OUTPUT_DIR, f"exit_{time.strftime('%Y%m%d_%H%M%S')}_{plate_name}.jpg")
            cv2.imwrite(fname, annotated)

        print(f"  [ALPR OK \u2705] Plat terdeteksi: {plate_text} (Akurasi: {conf:.0%})")
        self._publish_capture(annotated, status="DETECTED", message="Plat terdeteksi, memverifikasi data...",
                              plate=plate_text, confidence=conf)

        # Tampilkan visual deteksi plat pada jendela kamera
        if getattr(config, 'SHOW_PREVIEW', True):
            annotated_disp = self._fit_preview(annotated)
            cv2.imshow("Smart Parking Gate ALPR - FT Untirta", annotated_disp)
            self._show_for(0.15 if rescan else 0.8)

        if self._auto_cancelled():
            return

        # 2. Ambil Kartu RFID (Cek juga apakah plat sedang menunggu Auto-Bind kartu baru)
        veh_precheck = self.db.lookup_vehicle(plate_text)
        needs_bind = bool(veh_precheck.get("matched") and veh_precheck.get("needs_rfid_bind"))
        if needs_bind:
            print(f"  [AUTO-BIND SIAP \u26a1] Plat '{plate_text}' ({veh_precheck.get('owner_name')}) terdaftar mandiri & menunggu aktivasi kartu RFID pertama!")

        # Plat tidak terdaftar: tidak menunggu tap RFID (kartu apa pun tetap tidak lolos verifikasi).
        # Untuk menghindari salah baca OCR, plat dipindai ulang selama kendaraan masih di IR 1 dan baru
        # ditolak (log + alarm + Security Notification) setelah plat yang sama terbaca UNREG_CONFIRM_SCANS
        # kali. Setelah itu IR 1 dikunci agar tidak memindai lagi sampai kendaraan pergi.
        # Jika kartu sudah di-tap duluan (initial_rfid), tetap lewat verifikasi agar UID-nya tercatat.
        if not veh_precheck.get("matched") and not initial_rfid:
            if veh_precheck.get("reason") == "DB_OFFLINE":
                self._publish_capture(status="DB_OFFLINE", message="Database lokal offline, verifikasi ditolak")
                self.handle_exit_failed({**veh_precheck, "confidence": conf}, reason="DB_OFFLINE")
                return

            need = getattr(config, 'UNREG_CONFIRM_SCANS', 3)
            max_scans = getattr(config, 'UNREG_MAX_SCANS', 5)
            count, total, top_plate = self._record_unreg_scan(plate_text)
            if count < need and total < max_scans:
                print(f"  [PINDAI ULANG] Plat '{plate_text}' tidak terdaftar ({count}/{need}, pindaian {total}/{max_scans}). "
                      "Memastikan dengan pindaian berikutnya...")
                self._publish_capture(status="RESCAN", owner="Belum Terdaftar",
                                      message=f"Plat belum terdaftar, pindai ulang {count}/{need} (pindaian {total}/{max_scans})")
                self.hw.lcd.display(
                    "MEMASTIKAN PLAT...  ",
                    f"PLAT: {plate_text[:14]}",
                    f"PINDAI ULANG {count}/{need}",
                    "MOHON TETAP DITEMPAT"
                )
                self._hold(getattr(config, 'UNREG_RESCAN_DELAY', 0.3))
                if self._auto_cancelled():
                    return
                self._rescan_pending = True  # loop utama langsung memindai lagi tanpa menunggu pemicu
                return

            top_count = self._unreg_counts.get(top_plate, count)
            final_plate = plate_text if count >= need else top_plate
            print(f"  [DIPASTIKAN TIDAK TERDAFTAR] Plat '{final_plate}' ({max(count, top_count)}x dari {total} pindaian). "
                  "IR 1 dikunci sampai kendaraan meninggalkan sensor (SPASI / M tetap bisa dipakai petugas).")
            self._reset_unreg_session()
            self._ir1_locked = True
            info = {**veh_precheck, "confidence": conf}
            if final_plate != plate_text:
                info["plate"] = final_plate.strip().upper()
            self._publish_capture(status="UNREGISTERED", owner="Belum Terdaftar", plate=info.get("plate", final_plate),
                                  message=f"Plat tidak terdaftar ({max(count, top_count)}x dari {total} pindaian), akses ditolak")
            self.handle_exit_failed(info, reason="UNREGISTERED")
            return

        # Plat terdaftar terbaca: sesi konfirmasi plat tidak terdaftar selesai
        self._reset_unreg_session()

        rfid_uid = initial_rfid
        if not rfid_uid:
            # Pengendara belum tap kartu, minta tap sekarang
            timeout = getattr(config, 'RFID_WAIT_TIMEOUT', 12.0)
            self._publish_capture(status="WAIT_RFID", owner=veh_precheck.get("owner_name") or "-", message="Plat terdaftar, menunggu tap kartu RFID...")
            self.status.set_stage("WAIT_RFID", plate_text)
            start_wait = time.time()
            self.hw.buzzer_beep(0.1, 1)

            print(f"  [MENUNGGU RFID] Menunggu pengendara tap kartu (maks {timeout} detik)...")
            if not self.hw.is_connected:
                print("  [SIMULASI PC] Tekan [SPASI] di jendela kamera untuk simulasi Tap RFID.")

            while time.time() - start_wait < timeout:
                if self._auto_cancelled():
                    return
                remaining = int(timeout - (time.time() - start_wait))
                if needs_bind:
                    self.hw.lcd.display(
                        f"PLAT: {plate_text[:14]}",
                        "AKTIVASI KARTU BARU!",
                        "TAP RFID KOSONG ANDA",
                        f"WAKTU: {remaining} DETIK"
                    )
                else:
                    self.hw.lcd.display(
                        f"PLAT: {plate_text[:14]}",
                        "SILAKAN TAP KARTU...",
                        "RFID CIVITAS ANDA   ",
                        f"WAKTU: {remaining} DETIK"
                    )

                # Jika mode preview kamera aktif, tetap perbarui frame agar tidak macet
                rf_frame = self.camera.read() if getattr(config, 'SHOW_PREVIEW', True) else None
                if rf_frame is not None:
                    disp = self._fit_preview(rf_frame)
                    dh, dw = disp.shape[:2]
                    cv2.rectangle(disp, (0, 0), (dw, 55), (20, 20, 20), -1)
                    cv2.putText(disp, f"PLAT TERDETEKSI: {plate_text} ({int(conf*100)}%)", (15, 25),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 255, 0), 2)
                    sub_prompt = (
                        f"AKTIVASI AUTO-BIND: TAP RFID BARU ({remaining}s) | [SPASI]: SIMULASI"
                        if needs_bind else
                        f"SILAKAN TAP RFID (Sisa: {remaining}s) | TEKAN [SPASI] UNTUK SIMULASI TAP"
                    )
                    cv2.putText(disp, sub_prompt,
                                (15, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.43, (0, 255, 255), 1)
                    cv2.imshow("Smart Parking Gate ALPR - FT Untirta", disp)
                    k = self._wait_key(60)
                    if k == ord(' ') or k == 13 or self.terminal_trigger:
                        self.terminal_trigger = False
                        matched_veh = self.db.lookup_vehicle(plate_text)
                        if matched_veh.get("matched"):
                            existing_uid = matched_veh.get("rfid_uid")
                            if existing_uid:
                                rfid_uid = existing_uid
                            else:
                                # Simulasi kartu RFID kosong baru untuk Auto-Bind
                                rfid_uid = f"0009{int(time.time()) % 1000000:06d}"
                        else:
                            # Simulasi kartu RFID baru yang di-tap oleh pengendara belum terdaftar
                            rfid_uid = f"0008{int(time.time()) % 1000000:06d}"
                        print(f"  [SIMULASI PC \u2705] Tap RFID disimulasikan via Terminal/Kamera: {rfid_uid}")
                        self.status.mark_rfid(rfid_uid)
                        break
                    elif k == ord('m') or k == ord('M'):
                        self.terminal_manual = True  # Diproses _auto_cancelled() di awal putaran berikutnya
                        continue
                    elif k == ord('q') or k == ord('Q') or k == 27 or self.terminal_quit:
                        return

                # Cek jika ada trigger dari terminal VSCode saat preview tidak aktif
                if self.terminal_trigger:
                    self.terminal_trigger = False
                    matched_veh = self.db.lookup_vehicle(plate_text)
                    if matched_veh.get("matched") and matched_veh.get("rfid_uid"):
                        rfid_uid = matched_veh.get("rfid_uid")
                    elif matched_veh.get("matched"):
                        rfid_uid = f"0009{int(time.time()) % 1000000:06d}"
                    else:
                        rfid_uid = f"0008{int(time.time()) % 1000000:06d}"
                    print(f"  [SIMULASI PC \u2705] Tap RFID disimulasikan via Terminal VSCode: {rfid_uid}")
                    self.status.mark_rfid(rfid_uid)
                    break

                # Cek jika kartu RFID di-tap fisik
                rfid_uid = self.hw.get_scanned_rfid()
                if rfid_uid:
                    print(f"  [RFID OK] Kartu di-tap: UID {rfid_uid}")
                    self.status.mark_rfid(rfid_uid)
                    break

                if rf_frame is None:
                    self._hold(0.2)

        if not rfid_uid:
            print("  [TIMEOUT] Batas waktu tap RFID habis.")
            self._log_gate_event("RFID TIMEOUT", plate=plate_text, confidence=conf)
            self._publish_capture(status="RFID_TIMEOUT", message="Batas waktu tap RFID habis, verifikasi gagal")
            self.hw.lcd.display(
                "WAKTU TAP HABIS!    ",
                "KARTU BELUM DI-TAP  ",
                "VERIFIKASI GAGAL    ",
                "TEKAN TOMBOL MANUAL "
            )
            self.hw.buzzer_alert()
            self._hold(2.5)
            self.hw.lcd.display_standby()
            return

        # 3. VERIFIKASI GANDA (PLAT & RFID HARUS MATCH)
        self.status.set_stage("VERIFY", plate_text)
        self.hw.lcd.display(
            "MEMVERIFIKASI DATA..",
            f"PLAT: {plate_text[:14]}",
            f"RFID: {rfid_uid[:14]}",
            "MOHON TUNGGU..."
        )
        self._hold(0.5)
        if self._auto_cancelled():
            return

        auth_result = self.db.verify_dual_auth(plate_text, rfid_uid)
        auth_result["confidence"] = conf
        verdict = auth_result.get("reason") or ("MATCH" if auth_result["verified"] else "UNREGISTERED")
        verdict_msg = {
            "MATCH": "Plat & RFID cocok, akses keluar diterima",
            "AUTO_BOUND": "Kartu RFID baru diaktifkan, akses keluar diterima",
            "RFID_MISMATCH": "Kartu RFID tidak sesuai dengan plat, akses ditolak",
            "UNREGISTERED": "Plat tidak terdaftar, akses ditolak",
            "DB_OFFLINE": "Database lokal offline, verifikasi ditolak",
        }.get(verdict, "Verifikasi gagal, akses ditolak")
        owner = auth_result.get("owner_name")
        if auth_result["verified"] and owner:
            verdict_msg += f" ({owner})"
        self._publish_capture(status=verdict, message=verdict_msg,
                              owner=owner or ("Belum Terdaftar" if verdict == "UNREGISTERED" else None))

        if auth_result["verified"]:
            # SUKSES: Plat dan RFID cocok pada kendaraan yang sama
            self.handle_exit_success(auth_result)
        else:
            # GAGAL: Mismatch atau belum terdaftar
            self.handle_exit_failed(auth_result, reason=auth_result.get("reason", "UNREGISTERED"))

    def run(self):
        """Loop pemantauan gerbang keluar secara real-time dengan Live Camera Feed."""
        print("\n" + "=" * 65)
        print("  MEMULAI PEMANTAUAN GERBANG KELUAR (STANDBY DUAL-AUTH)")
        print("  Status Kamera: LIVE WEBCAM MENYALA TERUS MENERUS")
        print("  Pemicu Capture Plat:")
        print("    1. Sensor IR 1 (Sebelum Palang)")
        print("    2. Tekan tombol [SPASI]/[ENTER] di jendela kamera atau terminal (termasuk SSH Linux)")
        print("  Buka Manual: Tekan [M] (jendela kamera/terminal) atau Push Button (ESP32)")
        print(f"  Status ESP32: {'TERHUBUNG (' + str(self.hw.esp.port) + ')' if self.hw.is_connected else 'BELUM TERHUBUNG (MODE SIMULASI)'}")
        print(f"  Mode Selektor: {self.hw.mode}")
        print("  Keluar: Tekan [Q] atau Ctrl + C")
        print("=" * 65 + "\n")

        window_name = "Smart Parking Gate ALPR - FT Untirta"
        if getattr(config, 'SHOW_PREVIEW', True):
            try:
                cv2.namedWindow(window_name, cv2.WINDOW_AUTOSIZE)
            except Exception as e:
                print(f"[WARN] Tidak dapat membuka window GUI OpenCV: {e}")

        try:
            while True:
                # 1. Ambil frame terbaru dari thread kamera
                #    (thread kamera juga yang menyiarkan frame ke Web Dashboard / Live Stream Server)
                current_frame = self.camera.read()

                # 2. Tampilkan live feed pada jendela desktop jika preview aktif
                key = -1
                previewed = False
                if getattr(config, 'SHOW_PREVIEW', True) and current_frame is not None:
                    previewed = True
                    display_frame = self._fit_preview(current_frame)
                    h, w = display_frame.shape[:2]

                    # Overlay Header Bar
                    cv2.rectangle(display_frame, (0, 0), (w, 42), (25, 25, 25), -1)
                    cv2.putText(display_frame, "GERBANG KELUAR FT UNTIRTA [LIVE WEBCAM]", (15, 27),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
                    time_str = time.strftime("%H:%M:%S WIB")
                    cv2.putText(display_frame, time_str, (w - 140, 27),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)

                    # Panduan Area Plat di Tengah Layar (Guide Box)
                    box_w, box_h = int(w * 0.55), int(h * 0.35)
                    x1 = (w - box_w) // 2
                    y1 = (h - box_h) // 2
                    x2 = x1 + box_w
                    y2 = y1 + box_h
                    cv2.rectangle(display_frame, (x1, y1), (x2, y2), (0, 255, 255), 2)
                    cv2.putText(display_frame, "ARAHKAN PLAT NOMOR KE SINI", (x1 + 10, y1 - 8),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1)

                    # Overlay Footer Bar Instruksi
                    cv2.rectangle(display_frame, (0, h - 35), (w, h), (20, 20, 20), -1)
                    cv2.putText(display_frame, "TEKAN [SPASI] DI TERMINAL/KAMERA: CAPTURE | [M]: BUKA MANUAL | [Q]: KELUAR",
                                (15, h - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (200, 200, 200), 1)

                    cv2.imshow(window_name, display_frame)
                    key = self._wait_key(25)

                # Selektor MAN-OFF-AUTO: verifikasi plat + RFID hanya di AUTO, buka manual di AUTO & MANUAL
                mode = self._update_mode()
                auto_on = mode == "AUTO"
                manual_on = mode in ("AUTO", "MANUAL")

                # 3. Cek Pemicu: Spasi ditekan di Terminal VSCode / Jendela Kamera ATAU Sensor IR 1
                ir_raw = self.hw.is_vehicle_at_sensor1()
                if not ir_raw and self.hw.is_connected:
                    # Kendaraan meninggalkan IR 1: buka kunci & reset hitungan konfirmasi plat
                    if self._ir1_locked:
                        print("  [IR1] Kendaraan meninggalkan sensor. Pemindaian otomatis aktif kembali.")
                    self._ir1_locked = False
                    if self._unreg_total:
                        self._reset_unreg_session()
                ir_triggered = auto_on and ir_raw and not self._ir1_locked
                hmi_operator = self.remote_trigger
                space_triggered = (key == ord(' ') or key == 13 or self.terminal_trigger or bool(hmi_operator))
                if space_triggered and not auto_on:
                    print(f"[MODE] Capture plat diabaikan: selektor di posisi {mode}.")
                    self.terminal_trigger = False
                    self.remote_trigger = None
                    space_triggered = False

                # Pindai ulang otomatis (konfirmasi plat tidak terdaftar); batal jika kendaraan sudah pergi
                rescan = self._rescan_pending
                self._rescan_pending = False
                if rescan and self.hw.is_connected and not ir_raw:
                    print("  [PINDAI ULANG] Dibatalkan: kendaraan sudah meninggalkan Sensor IR 1.")
                    rescan = False
                    self.status.set_stage("STANDBY")
                    self.status.end_sequence()

                # Permintaan buka palang didahulukan: jangan mulai membaca plat, langsung ke langkah 4 / 7
                if self._manual_waiting():
                    ir_triggered = space_triggered = False
                    self.terminal_trigger = False
                    self.remote_trigger = None
                    if rescan:
                        rescan = False
                        self.status.set_stage("STANDBY")
                        self.status.end_sequence()

                if rescan and not space_triggered:
                    # Frame baru diambil di dalam proses (read_fresh) agar tidak memakai gambar yang sama
                    self.process_dual_verification(rescan=True)
                elif ir_triggered or space_triggered:
                    if ir_triggered:
                        trigger_src = "SENSOR INFRARED 1"
                    elif hmi_operator and not (key == ord(' ') or key == 13 or self.terminal_trigger):
                        trigger_src = f"HMI WEB (oleh {hmi_operator})"
                    else:
                        trigger_src = "TOMBOL [SPASI] (Terminal VSCode / Kamera)"
                    self.terminal_trigger = False
                    self.remote_trigger = None
                    print(f"\n[TRIGGER] Kendaraan terdeteksi via {trigger_src}!")

                    if getattr(config, 'SHOW_PREVIEW', True) and current_frame is not None:
                        feedback = self._fit_preview(current_frame)
                        fh, fw = feedback.shape[:2]
                        cv2.rectangle(feedback, (0, 0), (fw, fh), (0, 255, 0), 4)
                        cv2.putText(feedback, "MEMOTRET & MEMPROSES PLAT NOMOR...", (25, fh // 2),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
                        cv2.imshow(window_name, feedback)
                        self._show_for(0.15)

                    self.process_dual_verification(frame=current_frame)

                # 4. Cek Pemicu Tombol Keyboard [M] atau Tombol Push Button Fisik
                if (key == ord('m') or key == ord('M')) or self.terminal_manual or self.hw.is_button_pressed():
                    self.terminal_manual = False
                    if manual_on:
                        self.handle_manual_override()
                    else:
                        print(f"[MODE] Buka manual diabaikan: selektor di posisi {mode}.")

                # 5. Cek Tombol Keluar [Q] atau ESC
                if key == ord('q') or key == ord('Q') or key == 27 or self.terminal_quit:
                    print("\n[USER] Menutup aplikasi...")
                    break

                # 6. Pemicu Kartu: Jika pengendara men-tap RFID duluan sebelum IR
                scanned_rfid = self.hw.get_scanned_rfid()
                if scanned_rfid:
                    self.status.mark_rfid(scanned_rfid)
                    if auto_on:
                        self.process_dual_verification(initial_rfid=scanned_rfid, frame=current_frame)
                    else:
                        print(f"[MODE] Tap RFID {scanned_rfid} diabaikan: selektor di posisi {mode}.")

                # 7. Pemicu Remote Web: perintah HMI / buka palang dari dashboard (API lokal)
                #    (diisi thread HTTP API lokal, di sini hanya mengambil antrean tanpa menunggu)
                remote_cmd = self.db.get_pending_gate_command()
                if remote_cmd:
                    self.handle_remote_command(remote_cmd)

                if not previewed:
                    time.sleep(0.04)

        except KeyboardInterrupt:
            print("\n[STOP] Menghentikan sistem Gerbang Keluar...")
        finally:
            self.cleanup()

    def cleanup(self):
        """Lepaskan seluruh resource hardware, kamera, dan stream server."""
        # Kembalikan terminal Linux ke mode normal (jika listener POSIX sempat mengubahnya)
        try:
            restore = getattr(self, '_restore_terminal', None)
            if restore:
                restore()
        except Exception:
            pass
        self.stop_terminal_listener = True
        self.camera.stop()
        if self.stream_server:
            self.stream_server.stop()
        if getattr(config, 'SHOW_PREVIEW', True):
            try:
                cv2.destroyAllWindows()
            except Exception:
                pass
        self.hw.cleanup()
        self.db.close()
        print("[OK] Sistem gerbang keluar dinonaktifkan dengan aman.")


def main():
    parser = argparse.ArgumentParser(description="Smart Parking Exit Gate FT UNTIRTA (Dual-Auth)")
    parser.add_argument("--test-cam", action="store_true", help="Uji coba preview webcam USB")
    parser.add_argument("--image", type=str, help="Uji coba deteksi satu file gambar")
    args = parser.parse_args()

    system_log.install()   # Salin output terminal ke halaman System Log dashboard
    gate = SmartParkingExitGate()

    if args.test_cam:
        print("[TEST] Membuka window preview webcam. Tekan 'q' untuk keluar.")
        while True:
            frame = gate.capture_frame()
            if frame is not None:
                cv2.imshow("Webcam USB Test (Exit Gate Mini PC)", self._fit_preview(frame))
                if cv2.waitKey(1) & 0xFF == ord('q'):
                    break
        cv2.destroyAllWindows()
        gate.cleanup()
    elif args.image:
        print(f"[TEST] Menguji gambar: {args.image}")
        img = cv2.imread(args.image)
        if img is not None:
            res = gate.alpr.recognize(img)
            if res.get("results"):
                plate = res["results"][0]["plate_text"]
                print(f"Hasil: Plat={plate}")
                auth = gate.db.verify_dual_auth(plate, "0001234567")
                print(f"Dual Auth Test (dengan RFID 0001234567): Verified={auth['verified']}, Status={auth['status']}")
            else:
                print("Tidak ada plat terdeteksi.")
        gate.cleanup()
    else:
        gate.run()


if __name__ == "__main__":
    main()
