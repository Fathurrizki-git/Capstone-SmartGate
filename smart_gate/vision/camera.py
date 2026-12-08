"""
Modul Kamera Webcam USB (Thread Capture Terpisah)

Webcam dibaca terus-menerus di thread background sehingga:
- Live stream Web Dashboard TIDAK membeku saat verifikasi ALPR, menunggu tap RFID,
  atau menunggu kendaraan melintas (loop utama boleh sibuk / sleep).
- Frame yang diambil untuk ALPR selalu frame terbaru (tidak ada frame basi di buffer webcam).
- Kamera otomatis dibuka ulang jika kabel webcam terlepas.

Pemilihan webcam berdasarkan NAMA (config.CAMERA_NAME), karena nomor index bisa
bergeser saat webcam dicabut/dipasang atau aplikasi kamera virtual (OBS, Cast) terpasang.

Deteksi webcam yang tersambung:
    python -m smart_gate.vision.camera
"""

import os
import sys
import time
import json
import threading
import subprocess

# Harus diset SEBELUM cv2 di-import: tanpa ini backend MSMF butuh ~30 detik untuk membuka webcam
os.environ.setdefault("OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS", "0")

import cv2
import config
from smart_gate import PROJECT_ROOT

try:
    from cv2_enumerate_cameras import enumerate_cameras
    HAS_ENUMERATE = True
except ImportError:
    HAS_ENUMERATE = False


def get_backend() -> int:
    """
    Backend OpenCV sesuai OS & config.CAMERA_BACKEND.
    Windows default MSMF: pada sebagian webcam (mis. NYK NEMESIS) DirectShow mengabaikan
    permintaan MJPG sehingga 1080p jatuh ke YUY2 ~1 fps.
    """
    if sys.platform.startswith('win'):
        if str(getattr(config, 'CAMERA_BACKEND', 'MSMF')).upper() == 'DSHOW':
            return cv2.CAP_DSHOW
        return cv2.CAP_MSMF
    if sys.platform.startswith('linux'):
        return cv2.CAP_V4L2
    return cv2.CAP_ANY


# Pengaturan fokus yang diubah dari dashboard (Security Notification) disimpan di sini agar
# bertahan saat restart; jika file tidak ada, nilai dari config.py yang dipakai.
FOCUS_SETTINGS_FILE = os.path.join(PROJECT_ROOT, "camera_settings.json")
FOCUS_RANGE_DEFAULT = (0, 1023, 1)   # Rentang fokus bila tidak bisa dibaca dari kamera (NYK NEMESIS: 0-1023)


def load_focus_settings() -> dict:
    """{autofocus, focus}: config.py, ditimpa camera_settings.json (hasil pengaturan dashboard)."""
    focus = getattr(config, 'CAMERA_FOCUS', None)
    settings = {
        "autofocus": bool(getattr(config, 'CAMERA_AUTOFOCUS', True)),
        "focus": int(focus) if focus is not None else None,
    }
    try:
        with open(FOCUS_SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved.get("autofocus"), bool):
            settings["autofocus"] = saved["autofocus"]
        if isinstance(saved.get("focus"), int):
            settings["focus"] = saved["focus"]
    except (OSError, ValueError, AttributeError):
        pass
    return settings


def save_focus_settings(settings: dict):
    tmp = FOCUS_SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"autofocus": settings["autofocus"], "focus": settings["focus"]}, f)
    os.replace(tmp, FOCUS_SETTINGS_FILE)


def _v4l2_ctl(*args, timeout=3.0):
    """Jalankan v4l2-ctl. Return stdout, atau None jika v4l2-ctl tidak ada / gagal."""
    try:
        res = subprocess.run(["v4l2-ctl", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.returncode == 0 else None


def _v4l2_controls(idx: int):
    """{nama_kontrol: {min, max, step, value, ...}} dari v4l2-ctl --list-ctrls, atau None jika gagal."""
    listing = _v4l2_ctl("-d", f"/dev/video{idx}", "--list-ctrls")
    if listing is None:
        return None
    ctrls = {}
    for line in listing.splitlines():
        if " 0x" not in line:
            continue
        name, _, rest = line.strip().partition(" ")
        fields = {}
        for part in rest.split(":", 1)[-1].split():
            key, eq, val = part.partition("=")
            if eq:
                try:
                    fields[key] = int(val)
                except ValueError:
                    fields[key] = val
        ctrls[name] = fields
    return ctrls


def _apply_controls_linux(idx: int, settings: dict, power_line: bool = True):
    """Fokus (& anti-flicker) lewat v4l2-ctl. Nama kontrol dibaca dari kamera (beda kernel beda nama)."""
    dev = f"/dev/video{idx}"
    names = _v4l2_controls(idx)
    if names is None:
        return None
    auto_name = next((n for n in ("focus_automatic_continuous", "focus_auto") if n in names), None)

    sets, info = [], []
    autofocus = settings["autofocus"]
    if auto_name:
        sets.append(f"{auto_name}={1 if autofocus else 0}")
        info.append("autofocus ON" if autofocus else "autofocus OFF")
    focus = settings["focus"]
    if not autofocus and focus is not None and "focus_absolute" in names:
        sets.append(f"focus_absolute={int(focus)}")   # Setelah autofocus mati, kalau tidak nilainya ditolak
        info.append(f"fokus manual {int(focus)}")
    hz = getattr(config, 'CAMERA_POWER_LINE_HZ', None)
    if power_line and hz is not None and "power_line_frequency" in names:
        menu = {0: 0, 50: 1, 60: 2}.get(int(hz))
        if menu is not None:
            sets.append(f"power_line_frequency={menu}")
            info.append(f"anti-flicker {int(hz)} Hz" if hz else "anti-flicker mati")

    # Satu kontrol per panggilan: satu perintah gabungan ditolak driver UVC ("Permission denied")
    # karena focus_absolute diperiksa sebelum autofocus sempat dimatikan.
    failed = [s for s in sets if _v4l2_ctl("-d", dev, "-c", s) is None]
    if failed:
        print(f"[WARN] Pengaturan kamera ditolak driver: {', '.join(failed)}")
    return [i for s, i in zip(sets, info) if s not in failed]


def _apply_controls_opencv(cap, settings: dict):
    """Windows / tanpa v4l2-ctl: fokus lewat OpenCV (anti-flicker tidak tersedia di OpenCV)."""
    info = []
    autofocus = settings["autofocus"]
    if cap.set(cv2.CAP_PROP_AUTOFOCUS, 1 if autofocus else 0):
        info.append("autofocus ON" if autofocus else "autofocus OFF")
    focus = settings["focus"]
    if not autofocus and focus is not None and cap.set(cv2.CAP_PROP_FOCUS, float(focus)):
        info.append(f"fokus manual {int(focus)}")
    return info


def apply_camera_controls(cap, idx: int, backend: int, settings: dict = None, power_line: bool = True,
                          quiet: bool = False):
    """Terapkan fokus (load_focus_settings) & CAMERA_POWER_LINE_HZ ke kamera. Return daftar keterangan."""
    settings = settings or load_focus_settings()
    info = None
    if backend == cv2.CAP_V4L2:
        info = _apply_controls_linux(idx, settings, power_line)
        if info is None and not quiet:
            print("[INFO] v4l2-ctl tidak ditemukan (sudo apt install v4l-utils): fokus diatur lewat OpenCV, "
                  "anti-flicker tidak diubah.")
    if info is None:
        try:
            info = _apply_controls_opencv(cap, settings)
        except cv2.error:
            info = []
    if info and not quiet:
        print(f"[OK] Pengaturan kamera: {', '.join(info)}.")
    return info


def list_cameras(backend=None):
    """
    Daftar webcam pada backend: [{"index", "name", "vid", "pid", "virtual"}].
    Kamera virtual (OBS, Cast, dsb.) tidak memiliki VID/PID USB.
    """
    if not HAS_ENUMERATE:
        return []
    try:
        cams = enumerate_cameras(backend if backend is not None else get_backend())
    except Exception:
        return []
    return [
        {"index": c.index, "name": c.name, "vid": c.vid, "pid": c.pid, "virtual": not c.vid}
        for c in cams
    ]


def _candidate_indices(backend=None, quiet=False, named_only=False):
    """Urutan index yang dicoba: webcam sesuai CAMERA_NAME -> webcam fisik lain -> CAMERA_INDEX.
    named_only=True: hanya webcam yang namanya cocok CAMERA_NAME (kosong jika tidak ada / CAMERA_NAME "")."""
    cams = list_cameras(backend)
    wanted = str(getattr(config, 'CAMERA_NAME', '') or '').strip().lower()
    candidates = []

    if named_only:
        if not cams or not wanted:
            return []
        return [(c["index"], c["name"]) for c in cams if wanted in c["name"].lower()]

    if cams:
        if wanted:
            matched = [c for c in cams if wanted in c["name"].lower()]
            if matched:
                candidates += [(c["index"], c["name"]) for c in matched]
            elif not quiet:
                names = ", ".join(c["name"] for c in cams)
                print(f"[WARN] Webcam '{config.CAMERA_NAME}' tidak ditemukan. Terdeteksi: {names}")
        candidates += [(c["index"], c["name"]) for c in cams if not c["virtual"]]
    else:
        # Tanpa cv2-enumerate-cameras: coba index manual (tidak dapat menyaring kamera virtual)
        candidates += [(i, None) for i in (config.CAMERA_INDEX, 0, 1, 2)]

    seen = set()
    return [c for c in candidates if not (c[0] in seen or seen.add(c[0]))]


def _open_capture(idx: int, backend: int, width=None, height=None):
    """Buka satu webcam dengan MJPG + resolusi dari config. Return VideoCapture atau None."""
    cap = cv2.VideoCapture(idx, backend)
    if not cap.isOpened():
        cap.release()
        return None
    # FOURCC harus diset sebelum resolusi: tanpa MJPG kebanyakan webcam hanya ~1-5 fps di 1080p
    if getattr(config, 'CAMERA_MJPG', True):
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width or config.CAMERA_WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height or config.CAMERA_HEIGHT)
    cap.set(cv2.CAP_PROP_FPS, getattr(config, 'CAMERA_FPS', 30))
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


class CameraStream:
    """Pembaca webcam USB di thread background dengan frame terbaru yang thread-safe."""

    def __init__(self, on_frame=None):
        self.on_frame = on_frame  # Callback tiap frame baru (misal: kirim ke live stream server)
        self.cap = None
        self.index = None
        self.name = None
        self.resolution = None
        self._frame = None
        self._frame_time = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._busy_warned = False  # Peringatan "webcam terdeteksi tapi sibuk" cukup dicetak sekali
        self.backend = None
        # Permintaan dari dashboard, dikerjakan di thread kamera (cap.set / release tidak aman lintas thread)
        self._reopen = threading.Event()
        self._ctrl_lock = threading.Lock()
        self._pending_ctrl = None  # (settings, threading.Event selesai, dict hasil)

        self._open()
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()

    @property
    def is_opened(self) -> bool:
        return self.cap is not None and self.cap.isOpened()

    def _open(self) -> bool:
        """Buka Webcam USB (dipilih berdasarkan nama), format MJPG, dan resolusi dari config."""
        primary = get_backend()
        # Coba kombinasi (backend, pakai_mjpg). Jika frame murni nol semua (max == 0, bug driver MSMF/MJPG),
        # otomatis lanjut mencoba DSHOW / YUY2 sampai mendapat gambar nyata.
        attempts = [(primary, getattr(config, 'CAMERA_MJPG', True))]
        if sys.platform.startswith('win'):
            other = cv2.CAP_DSHOW if primary == cv2.CAP_MSMF else cv2.CAP_MSMF
            attempts.append((other, getattr(config, 'CAMERA_MJPG', True)))
            if getattr(config, 'CAMERA_MJPG', True):
                attempts.append((primary, False))
                attempts.append((other, False))
        elif getattr(config, 'CAMERA_MJPG', True):
            attempts.append((primary, False))

        # Tahap 1: hanya webcam bernama CAMERA_NAME, dicoba di semua backend/format.
        # Jika webcam itu TERDETEKSI tetapi gagal dibuka (sedang dipakai aplikasi lain, atau hanya frame hitam
        # seperti NYK NEMESIS di DSHOW), JANGAN pindah diam-diam ke webcam lain: return False dan
        # _capture_loop mencoba lagi tiap 2 detik. Tahap 2 (webcam fisik lain) hanya bila CAMERA_NAME tidak ada.
        named_found = False
        for stage in ('named', 'any'):
            if stage == 'any' and named_found:
                if not self._busy_warned:
                    print(f"[WARN] Webcam '{config.CAMERA_NAME}' terdeteksi tetapi gagal dibuka / hanya frame hitam. "
                          f"Tutup aplikasi lain yang memakai kamera (main.py, live_alpr lain, Camera, OBS, Zoom, browser). "
                          f"Mencoba lagi tiap 2 detik...")
                    self._busy_warned = True
                return False
            result = self._try_attempts(attempts, primary, named_only=(stage == 'named'))
            if result is True:
                return True
            if stage == 'named' and result == 'found':
                named_found = True

        print("[WARN] Webcam USB belum terdeteksi. Silakan periksa koneksi webcam atau perizinan kamera.")
        return False

    def _try_attempts(self, attempts, primary, named_only):
        """Coba semua kombinasi (backend, mjpg) untuk kandidat webcam.
        Return True (kamera aktif), 'found' (ada kandidat tetapi gagal), atau False (tidak ada kandidat)."""
        any_candidate = False
        zero_fallback_cap = None
        for a_idx, (backend, use_mjpg) in enumerate(attempts):
            candidates = _candidate_indices(backend, quiet=(a_idx > 0 or self._busy_warned), named_only=named_only)
            any_candidate = any_candidate or bool(candidates)
            for idx, name in candidates:
                cap = cv2.VideoCapture(idx, backend)
                if not cap.isOpened():
                    cap.release()
                    continue
                if use_mjpg:
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, config.CAMERA_WIDTH)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, config.CAMERA_HEIGHT)
                cap.set(cv2.CAP_PROP_FPS, getattr(config, 'CAMERA_FPS', 30))
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

                # Buang beberapa frame awal agar sensor / decoder MJPG siap
                ret, test_frame = False, None
                for _ in range(8):
                    ret, test_frame = cap.read()
                    if ret and test_frame is not None and test_frame.max() > 0:
                        break
                    time.sleep(0.03)

                if not ret or test_frame is None:
                    cap.release()
                    continue

                if test_frame.max() == 0:
                    # Buffer murni 0x00 (sering terjadi di MSMF MJPG): simpan cadangan lalu coba backend lain
                    if zero_fallback_cap is None:
                        zero_fallback_cap = (cap, idx, name, test_frame)
                    else:
                        cap.release()
                    continue

                if zero_fallback_cap is not None:
                    zero_fallback_cap[0].release()
                    zero_fallback_cap = None

                return self._activate_cap(cap, idx, name, test_frame, backend)

        if zero_fallback_cap is not None:
            if named_only:
                # Webcam pilihan hanya memberi 0x00 (mis. MSMF sedang dipakai program lain, DSHOW hitam):
                # jangan dipakai, coba lagi nanti agar tidak terkunci ke stream hitam.
                zero_fallback_cap[0].release()
                return 'found'
            cap, idx, name, test_frame = zero_fallback_cap
            print("[WARN] Kamera hanya mengirim frame hitam (0x00). Periksa tutup lensa / aplikasi lain yang memakai kamera.")
            return self._activate_cap(cap, idx, name, test_frame, primary)

        return 'found' if any_candidate else False

    def _activate_cap(self, cap, idx, name, test_frame, backend) -> bool:
        self._busy_warned = False
        self.cap = cap
        self.index = idx
        self.name = name or f"index {idx}"
        self.backend = backend
        self.resolution = (test_frame.shape[1], test_frame.shape[0])
        with self._lock:
            self._frame = test_frame
            self._frame_time = time.time()
        bname = {cv2.CAP_MSMF: "MSMF", cv2.CAP_DSHOW: "DSHOW", cv2.CAP_V4L2: "V4L2"}.get(backend, "AUTO")
        print(f"[OK] Webcam aktif: {self.name} (index {idx}, {self.resolution[0]}x{self.resolution[1]}, {bname}).")
        if self.resolution != (config.CAMERA_WIDTH, config.CAMERA_HEIGHT):
            print(f"[WARN] Webcam tidak mendukung {config.CAMERA_WIDTH}x{config.CAMERA_HEIGHT}, "
                  f"memakai resolusi maksimal kamera {self.resolution[0]}x{self.resolution[1]}.")
        if float(test_frame.mean()) < 3.0:
            print("[WARN] Gambar webcam sangat gelap! Pastikan tutup lensa (privacy cover) NYK NEMESIS sudah dibuka.")
        apply_camera_controls(cap, idx, backend)
        return True

    def _capture_loop(self):
        failures = 0
        while not self._stop.is_set():
            if self._reopen.is_set():
                self._reopen.clear()
                print("[INFO] Kamera dimuat ulang dari dashboard...")
                if self.cap is not None:
                    self.cap.release()
                    self.cap = None
                failures = 0
                self._open()
                continue
            self._run_pending_ctrl()
            if not self.is_opened:
                time.sleep(2.0)
                if not self._stop.is_set():
                    self._open()
                continue

            ret, frame = self.cap.read()
            if not ret or frame is None:
                failures += 1
                if failures >= 30:
                    print("[WARN] Webcam berhenti mengirim gambar. Membuka ulang kamera...")
                    self.cap.release()
                    self.cap = None
                    failures = 0
                time.sleep(0.05)
                continue

            failures = 0
            with self._lock:
                self._frame = frame
                self._frame_time = time.time()
            if self.on_frame:
                self.on_frame(frame)

    def _run_pending_ctrl(self):
        with self._ctrl_lock:
            pending, self._pending_ctrl = self._pending_ctrl, None
        if pending is None:
            return
        settings, done, result = pending
        try:
            if self.is_opened:
                result["applied"] = apply_camera_controls(self.cap, self.index, self.backend, settings,
                                                          power_line=False, quiet=True)
        finally:
            done.set()

    def request_reopen(self):
        """Lepas & buka ulang webcam (tombol Refresh Kamera di dashboard)."""
        self._reopen.set()

    def set_focus(self, autofocus: bool, focus=None, timeout: float = 4.0) -> dict:
        """Ubah fokus dari dashboard: disimpan ke camera_settings.json lalu diterapkan ke kamera."""
        settings = load_focus_settings()
        settings["autofocus"] = bool(autofocus)
        if focus is not None:
            lo, hi, _ = self.focus_range()
            settings["focus"] = max(lo, min(hi, int(focus)))
        save_focus_settings(settings)
        done, result = threading.Event(), {}
        with self._ctrl_lock:
            self._pending_ctrl = (settings, done, result)
        done.wait(timeout)  # Kamera belum terbuka: pengaturan tetap tersimpan & diterapkan saat terbuka
        return self.focus_info()

    def focus_range(self):
        """(min, max, step) fokus manual dari kamera (Linux), atau FOCUS_RANGE_DEFAULT."""
        if self.backend == cv2.CAP_V4L2 and self.index is not None:
            f = (_v4l2_controls(self.index) or {}).get("focus_absolute")
            if f and "min" in f and "max" in f:
                return f["min"], f["max"], f.get("step", 1) or 1
        return FOCUS_RANGE_DEFAULT

    def focus_info(self) -> dict:
        """Kondisi kamera & fokus untuk dashboard (GET /api/camera)."""
        settings = load_focus_settings()
        info = {"opened": self.is_opened, "name": self.name, "autofocus": settings["autofocus"],
                "focus": settings["focus"], "supported": True}
        lo, hi, step = FOCUS_RANGE_DEFAULT
        if self.backend == cv2.CAP_V4L2 and self.index is not None:
            ctrls = _v4l2_controls(self.index)
            if ctrls is not None:
                f = ctrls.get("focus_absolute")
                info["supported"] = bool(f)
                if f:
                    lo, hi, step = f.get("min", lo), f.get("max", hi), f.get("step", step) or 1
                    if info["focus"] is None:
                        info["focus"] = f.get("value")
        info.update({"min": lo, "max": hi, "step": step})
        if info["focus"] is None:
            info["focus"] = (lo + hi) // 2
        return info

    def read(self):
        """Ambil frame terbaru (tanpa menunggu). Return None jika belum ada frame."""
        with self._lock:
            return self._frame

    def read_fresh(self, timeout: float = 1.0):
        """Tunggu frame yang diambil SETELAH fungsi ini dipanggil (untuk capture ALPR)."""
        requested_at = time.time()
        deadline = requested_at + timeout
        while time.time() < deadline:
            with self._lock:
                if self._frame is not None and self._frame_time > requested_at:
                    return self._frame
            time.sleep(0.01)
        return self.read()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=2.0)  # Tunggu read() terakhir selesai sebelum kamera dilepas
        if self.cap is not None:
            self.cap.release()
            self.cap = None


def _measure_fps(cap, seconds=2.0) -> float:
    for _ in range(3):  # Lewati frame awal (auto-exposure menyesuaikan)
        cap.read()
    start, frames = time.time(), 0
    while time.time() - start < seconds:
        ok, _ = cap.read()
        frames += ok
    return frames / seconds


def detect_cameras():
    """Tampilkan seluruh webcam yang tersambung beserta resolusi & fps nyata (1080p MJPG)."""
    backend = get_backend()
    backend_name = {cv2.CAP_MSMF: "MSMF", cv2.CAP_DSHOW: "DSHOW", cv2.CAP_V4L2: "V4L2"}.get(backend, "ANY")
    print("=" * 72)
    print(f"  DETEKSI WEBCAM (backend {backend_name}, uji {config.CAMERA_WIDTH}x{config.CAMERA_HEIGHT} MJPG)")
    print("=" * 72)

    cams = list_cameras(backend)
    if not cams:
        if not HAS_ENUMERATE:
            print("[WARN] Paket cv2-enumerate-cameras belum terpasang (pip install -r requirements.txt).")
        cams = [{"index": i, "name": f"Kamera index {i}", "vid": None, "pid": None, "virtual": False} for i in range(4)]

    best = None
    for cam in cams:
        usb_id = f"USB {cam['vid']:04X}:{cam['pid']:04X}" if cam["vid"] else "VIRTUAL"
        label = f"[{cam['index']}] {cam['name']} ({usb_id})"
        if cam["virtual"]:
            print(f"  {label}\n      -> dilewati (kamera virtual, bukan webcam fisik)")
            continue

        cap = _open_capture(cam["index"], backend)
        ok, frame = cap.read() if cap is not None else (False, None)
        if not ok or frame is None:
            print(f"  {label}\n      -> tidak dapat dibuka (sedang dipakai aplikasi lain?)")
            if cap is not None:
                cap.release()
            continue
        fps = _measure_fps(cap)
        cap.release()
        w, h = frame.shape[1], frame.shape[0]
        print(f"  {label}\n      -> {w}x{h} @ {fps:.1f} fps")
        score = (w * h, fps)
        if best is None or score > best[0]:
            best = (score, cam["name"])

    print("-" * 72)
    current = getattr(config, 'CAMERA_NAME', '')
    print(f"  config.CAMERA_NAME saat ini : {current!r}")
    if best:
        print(f"  Rekomendasi (resolusi & fps tertinggi): CAMERA_NAME = \"{best[1]}\"")
    print("=" * 72)


if __name__ == "__main__":
    detect_cameras()
