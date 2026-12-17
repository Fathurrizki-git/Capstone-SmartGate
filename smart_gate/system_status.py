"""
Status Sistem Gerbang untuk Halaman HMI (dashboard Mini PC: :5050 / domain Cloudflare Tunnel)

Menggabungkan kondisi saat ini menjadi satu dict (snapshot):
  - Perangkat keras dibaca langsung dari HardwareManager/ESP32Link (sensor IR 1/2, tombol, palang, LCD).
  - Tahap proses (STANDBY, CAPTURE, WAIT_RFID, ...) diatur main.py lewat set_stage().
  - Hasil deteksi terakhir diatur main.py lewat set_result() (sama dengan snapshot Security Notification).
  - Waktu deteksi plat (deteksi + OCR) diatur main.py lewat set_detect_time(); waktu keseluruhan sequence
    (pemicu -> gerbang kembali siaga) dihitung di sini lewat start_sequence() / end_sequence().
  - Tap kartu RFID dicatat main.py lewat mark_rfid(uid) -> animasi "UID terbaca" + UID tampil sebagai status RFID di HMI
  - Kondisi database lokal dibaca dari GateDatabase.

Snapshot dipakai oleh:
  - GET /api/system/status (web/local_api.py)  -> HMI dashboard (real-time, tanpa internet di jaringan lokal)
"""

import time
import threading
from datetime import datetime, timezone
import config

# Tahap proses gerbang (urutan sama dengan stepper di HMI index.html)
STAGES = {
    "STANDBY": "Siaga, menunggu kendaraan",
    "CAPTURE": "Mengambil foto & membaca plat",
    "RESCAN": "Memastikan plat (pindai ulang)",
    "WAIT_RFID": "Menunggu tap kartu RFID",
    "VERIFY": "Verifikasi plat + RFID",
    "GATE_OPEN": "Palang terbuka, menunggu Infrared 2",
    "PASSING": "Kendaraan melintas di Infrared 2",
    "CLOSING": "Timer penutup palang",
    "DENIED": "Akses ditolak",
}

# Lama animasi "UID terbaca" di HMI setelah kartu di-tap (detik)
RFID_FLASH_SECONDS = 2.5

# Perintah yang boleh dikirim dari HMI (POST /api/system/command)
HMI_COMMANDS = {
    "OPEN_GATE": "Buka palang",
    "CAPTURE": "Picu capture plat",
    "BEEP": "Tes buzzer",
    "BUZZER_ON": "Nyalakan buzzer (latch)",
    "BUZZER_OFF": "Matikan buzzer",
}


class SystemStatus:
    def __init__(self, hw, db, gate_id: str = None):
        self.hw = hw
        self.db = db
        self.gate_id = gate_id or getattr(config, 'GATE_ID', 'EXIT-1')
        self.started_at = datetime.now(timezone.utc)
        self._lock = threading.Lock()
        self._stage = "STANDBY"
        self._stage_detail = ""
        self._stage_since = time.time()
        self._result = {}
        self._det_ms = None
        self._seq_start = None      # perf_counter saat sequence dimulai; None = tidak ada yang berjalan
        self._seq_ms = None         # Lama sequence terakhir yang sudah selesai
        self._rfid_at = 0.0
        self._rfid_count = 0
        self._rfid_uid = None

    # ── Diatur main.py ─────────────────────────────
    def set_stage(self, stage: str, detail: str = ""):
        with self._lock:
            if stage != self._stage:
                self._stage_since = time.time()
            self._stage = stage
            self._stage_detail = detail or ""

    def set_result(self, **info):
        """Hasil capture/verifikasi terakhir (status, message, plate, confidence, owner)."""
        with self._lock:
            self._result = {**self._result, **{k: v for k, v in info.items() if v is not None},
                            "at": datetime.now(timezone.utc).isoformat()}

    def start_sequence(self):
        """Mulai menghitung waktu keseluruhan satu kendaraan (waktu kendaraan sebelumnya dikosongkan)."""
        with self._lock:
            self._seq_start = time.perf_counter()
            self._seq_ms = None
            self._det_ms = None

    def end_sequence(self):
        """Sequence selesai: waktu keseluruhan berhenti. Tidak berefek jika tidak ada yang berjalan."""
        with self._lock:
            if self._seq_start is not None:
                self._seq_ms = self._elapsed_ms()
                self._seq_start = None

    def _elapsed_ms(self) -> int:
        return int((time.perf_counter() - self._seq_start) * 1000)

    def set_detect_time(self, det_ms=None):
        """Waktu baca plat terakhir (ms). None = pembacaan gagal; nilai lama sengaja ikut dikosongkan."""
        with self._lock:
            self._det_ms = det_ms

    def mark_rfid(self, uid: str = None):
        """Kartu RFID terbaca (fisik maupun simulasi). count naik tiap tap agar HMI tidak melewatkannya."""
        with self._lock:
            self._rfid_at = time.time()
            self._rfid_count += 1
            self._rfid_uid = str(uid).strip() if uid else None

    # ── Dibaca API lokal (/api/system/status) ──────
    def snapshot(self) -> dict:
        hw, esp = self.hw, self.hw.esp
        connected = esp.connected
        with self._lock:
            stage, detail, since = self._stage, self._stage_detail, self._stage_since
            result = dict(self._result)
            # Selama sequence berjalan, total_ms = waktu yang sudah lewat (bertambah di HMI)
            timing = {"det_ms": self._det_ms,
                      "total_ms": self._elapsed_ms() if self._seq_start is not None else self._seq_ms,
                      "running": self._seq_start is not None}
            rfid_at, rfid_count, rfid_uid = self._rfid_at, self._rfid_count, self._rfid_uid

        return {
            "gate_id": self.gate_id,
            "gate_mode": hw.mode,   # Selektor fisik: AUTO / MANUAL / OFF / ERROR
            "stage": stage,
            "stage_label": STAGES.get(stage, stage),
            "stage_detail": detail,
            "stage_seconds": round(time.time() - since, 1),
            "esp32": {
                "connected": connected,
                "port": esp.port if connected else None,
                "firmware": esp.firmware if connected else None,
            },
            "sensors": {
                # Saat ESP32 terputus semua dianggap False (sama dengan HardwareManager)
                "ir1": bool(connected and esp.ir_before),
                "ir2": bool(connected and esp.ir_after),
                "button": bool(connected and esp.button_down),
            },
            "gate": {
                "open": bool(hw.gate_open),
                "angle": hw.servo_angle,
                "open_angle": config.SERVO_OPEN_ANGLE,
                "close_angle": config.SERVO_CLOSE_ANGLE,
            },
            "rfid": {
                "detected": bool(rfid_at and time.time() - rfid_at < RFID_FLASH_SECONDS),
                "count": rfid_count,
                "uid": rfid_uid,
                "at": datetime.fromtimestamp(rfid_at, timezone.utc).isoformat() if rfid_at else None,
            },
            "buzzer": {
                "on": bool(getattr(hw, "buzzer_on_now", False)),
                "latched": bool(getattr(hw, "buzzer_latched", False)),
            },
            "lcd": {"cols": hw.lcd.cols, "rows": hw.lcd.rows, "lines": list(hw.lcd.lines)},
            "last_result": result,
            "timing": timing,
            "local_db": bool(getattr(self.db.local, "available", False)),
            "commands": list(HMI_COMMANDS),
            "started_at": self.started_at.isoformat(),
            "time": datetime.now(timezone.utc).isoformat(),
        }
