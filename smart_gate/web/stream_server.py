"""
MJPEG HTTP Streaming Server & Local Web Dashboard untuk Kamera ALPR Smart Parking Gate FT Untirta.
Menyiarkan live feed webcam langsung ke Web Dashboard secara real-time via Localhost (0 Delay) & jaringan lokal (LAN/WiFi).
"""

import os
import json
import time
import socket
import mimetypes
import threading
from urllib.parse import unquote
from socketserver import ThreadingMixIn
from http.server import HTTPServer, BaseHTTPRequestHandler
import cv2
import numpy as np
import config
from smart_gate import PROJECT_ROOT
from smart_gate.web import local_api

WEB_DASHBOARD_DIR = os.path.join(PROJECT_ROOT, "web_dashboard")

# Kamera dianggap tidak terdeteksi jika tidak ada frame baru selama ini (detik):
# webcam belum terbuka, dipakai aplikasi lain, atau kabel USB tercabut saat berjalan.
CAMERA_STALE_SECONDS = 3.0


def _capture_paths():
    """Lokasi file snapshot terakhir (citra + metadata) agar tetap tampil setelah main.py restart."""
    out = config.OUTPUT_DIR if os.path.isabs(config.OUTPUT_DIR) else os.path.join(PROJECT_ROOT, config.OUTPUT_DIR)
    return os.path.join(out, "last_capture.jpg"), os.path.join(out, "last_capture.json")


def get_local_ip():
    """Mendeteksi alamat IP lokal (WiFi/LAN) perangkat secara otomatis."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


class StreamHub:
    """Hub penyimpanan frame terbaru dalam bentuk JPEG bytes untuk disiarkan ke client."""
    def __init__(self):
        self.cond = threading.Condition()
        self.latest_jpeg = None
        self.last_update = 0.0
        self.frame_id = 0
        self._placeholder_jpeg = None
        self.width = 640
        self.quality = 60
        self.min_interval = 0.0
        self._raw_cond = threading.Condition()
        self._raw_frame = None
        self._encoder_thread = None
        # Hasil snapshot sistem (citra saat capture + anotasi deteksi plat) untuk halaman Security Notification
        self._capture_lock = threading.Lock()
        self.capture_jpeg = None
        self.capture_info = {"id": 0}

    def set_capture(self, frame_bgr, width=1280, quality=85, **info):
        """
        Simpan citra hasil penangkapan sistem (sudah dianotasi kotak plat bila terdeteksi) beserta metadata.
        frame_bgr=None hanya memperbarui metadata (mis. hasil verifikasi menyusul setelah tap RFID).
        """
        jpeg = None
        if frame_bgr is not None:
            try:
                h, w = frame_bgr.shape[:2]
                img = cv2.resize(frame_bgr, (width, int(h * width / w)), interpolation=cv2.INTER_AREA) if w > width else frame_bgr
                ret, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
                jpeg = buf.tobytes() if ret else None
            except Exception:
                jpeg = None
        with self._capture_lock:
            if jpeg is not None:
                self.capture_jpeg = jpeg
                self.capture_info = {"id": self.capture_info.get("id", 0) + 1, "ts": time.time(), **info}
            elif self.capture_jpeg is not None:
                self.capture_info = {**self.capture_info, **info}
            else:
                return
            saved_info = dict(self.capture_info)
        self._save_capture(jpeg, saved_info)

    def _save_capture(self, jpeg, info):
        """Simpan snapshot terakhir ke disk (jpeg=None = hanya metadata). Tulis ke file sementara lalu
        os.replace agar file tidak setengah jadi bila listrik padam saat menulis."""
        try:
            jpg_path, info_path = _capture_paths()
            os.makedirs(os.path.dirname(jpg_path), exist_ok=True)
            if jpeg is not None:
                with open(jpg_path + ".tmp", "wb") as f:
                    f.write(jpeg)
                os.replace(jpg_path + ".tmp", jpg_path)
            with open(info_path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(info, f, default=str)
            os.replace(info_path + ".tmp", info_path)
        except Exception as e:
            print(f"[WARN] Gagal menyimpan snapshot terakhir ke disk: {e}")

    def load_capture(self):
        """Muat snapshot terakhir dari disk saat server mulai (citra + data deteksi sebelum restart)."""
        try:
            jpg_path, info_path = _capture_paths()
            if not os.path.exists(jpg_path):
                return
            with open(jpg_path, "rb") as f:
                jpeg = f.read()
            info = {}
            if os.path.exists(info_path):
                with open(info_path, encoding="utf-8") as f:
                    info = json.load(f)
            if not jpeg or not isinstance(info, dict):
                return
            info.setdefault("ts", os.path.getmtime(jpg_path))
            with self._capture_lock:
                if self.capture_jpeg is None:
                    self.capture_jpeg = jpeg
                    self.capture_info = {**info, "id": int(info.get("id") or 1)}
        except Exception as e:
            print(f"[WARN] Gagal memuat snapshot terakhir: {e}")

    def get_capture(self):
        with self._capture_lock:
            return self.capture_jpeg, dict(self.capture_info)

    def configure(self, width=640, quality=60, max_fps=0):
        """Atur lebar, kualitas JPEG, dan batas fps stream (0 = ikuti fps kamera)."""
        self.width = int(width)
        self.quality = int(quality)
        self.min_interval = 1.0 / max_fps if max_fps else 0.0

    def update_frame(self, frame_bgr):
        """
        Terima frame dari thread kamera tanpa memprosesnya (non-blocking).
        Resize + encode JPEG dikerjakan thread encoder agar pembacaan kamera tidak melambat.
        """
        if frame_bgr is None:
            return
        with self._raw_cond:
            self._raw_frame = frame_bgr
            if self._encoder_thread is None:
                self._encoder_thread = threading.Thread(target=self._encode_loop, daemon=True)
                self._encoder_thread.start()
            self._raw_cond.notify()

    def _encode_loop(self):
        while True:
            with self._raw_cond:
                self._raw_cond.wait_for(lambda: self._raw_frame is not None)
                frame_bgr, self._raw_frame = self._raw_frame, None  # Selalu ambil frame paling baru

            wait = self.min_interval - (time.time() - self.last_update)
            if wait > 0:
                time.sleep(wait)
            try:
                # Optimasi Latensi: perkecil frame (misal 1080p -> 960px) agar ukuran JPEG kecil & cepat dikirim
                h, w = frame_bgr.shape[:2]
                if w > self.width:
                    stream_frame = cv2.resize(frame_bgr, (self.width, int(h * self.width / w)), interpolation=cv2.INTER_LINEAR)
                else:
                    stream_frame = frame_bgr

                ret, buf = cv2.imencode(".jpg", stream_frame, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
                if ret:
                    with self.cond:
                        self.latest_jpeg = buf.tobytes()
                        self.last_update = time.time()
                        self.frame_id += 1
                        self.cond.notify_all()  # Bangunkan semua client MJPEG: frame langsung dikirim tanpa polling
            except Exception:
                pass

    def camera_active(self) -> bool:
        """True jika kamera mengirim frame dalam CAMERA_STALE_SECONDS terakhir."""
        with self.cond:
            return self.latest_jpeg is not None and time.time() - self.last_update < CAMERA_STALE_SECONDS

    def get_jpeg(self):
        """Frame terbaru, atau None jika kamera tidak terdeteksi (frame lama tidak ditampilkan membeku)."""
        with self.cond:
            if self.latest_jpeg is None or time.time() - self.last_update >= CAMERA_STALE_SECONDS:
                return None
            return self.latest_jpeg

    def wait_next(self, last_id, timeout=1.0):
        """Tunggu frame yang lebih baru dari last_id. Return (frame_id, jpeg)."""
        with self.cond:
            self.cond.wait_for(lambda: self.frame_id != last_id, timeout=timeout)
            return self.frame_id, self.latest_jpeg

    def get_standby_placeholder(self):
        """Gambar pengganti JPEG saat kamera tidak terdeteksi (tidak ada frame baru)."""
        if self._placeholder_jpeg is None:
            h, w = 480, 640
            img = np.zeros((h, w, 3), dtype=np.uint8)
            img[:] = (18, 12, 6)
            cv2.rectangle(img, (20, 20), (w - 20, h - 20), (55, 31, 26), 2)
            cv2.putText(img, "SMART PARKING GATE FT UNTIRTA", (70, 210), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
            cv2.putText(img, "CAMERA NOT DETECTED", (192, 262), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (71, 181, 255), 2)
            ret, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
            self._placeholder_jpeg = buf.tobytes() if ret else b''
        return self._placeholder_jpeg


GLOBAL_HUB = StreamHub()


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """Server HTTP multi-thread agar setiap koneksi berjalan paralel tanpa saling memblokir."""
    daemon_threads = True
    allow_reuse_address = True


class MJPEGHandler(BaseHTTPRequestHandler):
    """Handler HTTP untuk menyiarkan Web Dashboard Lokal, snapshot JPEG, multipart MJPEG stream, status, dan API lokal."""
    db = None  # GateDatabase untuk API dashboard lokal (/api/...), diset oleh VideoStreamServer

    def do_POST(self):
        clean_path = unquote(self.path.split('?')[0])
        if clean_path.startswith('/api/'):
            local_api.handle(self, 'POST', clean_path, self.db)
        else:
            self.send_error(404)

    def do_OPTIONS(self):
        """Preflight CORS response untuk fetch browser dari origin lain (mis. dashboard di port 8080)."""
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', '*')
        self.end_headers()

    def do_GET(self):
        clean_path = unquote(self.path.split('?')[0])

        # 0. API Dashboard Lokal (login, log, kendaraan, buka gerbang) dari database PostgreSQL lokal
        if clean_path.startswith('/api/'):
            local_api.handle(self, 'GET', clean_path, self.db)
            return

        # 1. Endpoint Status / Health Check
        if clean_path in ('/status', '/health'):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', '*')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.end_headers()
            # camera: "active" = frame kamera mengalir, "not_detected" = dashboard menampilkan NOT DETECTED
            cam = "active" if GLOBAL_HUB.camera_active() else "not_detected"
            self.wfile.write(json.dumps({"status": "ok", "camera": cam}).encode('utf-8'))
            return

        # 1b. Hasil snapshot sistem (capture + deteksi plat terakhir): /capture/info (JSON) & /capture (JPEG)
        if clean_path in ('/capture/info', '/capture_info'):
            jpeg, info = GLOBAL_HUB.get_capture()
            body = json.dumps({**info, "available": jpeg is not None}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.end_headers()
            self.wfile.write(body)
            return
        if clean_path in ('/capture', '/capture.jpg'):
            jpeg, _ = GLOBAL_HUB.get_capture()
            if not jpeg:
                self.send_response(404)
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Content-Length', str(len(jpeg)))
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate, max-age=0')
            self.end_headers()
            self.wfile.write(jpeg)
            return

        # 2. Endpoint Snapshot JPEG (Single Frame) — fallback jika MJPEG gagal dimuat browser
        if clean_path.startswith('/snapshot') or clean_path.startswith('/frame'):
            jpeg = GLOBAL_HUB.get_jpeg()
            if not jpeg:
                jpeg = GLOBAL_HUB.get_standby_placeholder()
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Content-Length', str(len(jpeg)))
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', '*')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate, max-age=0')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Expires', '0')
            self.end_headers()
            self.wfile.write(jpeg)
            return

        # 3. Endpoint Multipart MJPEG Video Feed Stream
        if clean_path.startswith('/video_feed'):
            self.send_response(200)
            self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', '*')
            self.send_header('Cache-Control', 'no-cache, private, no-store, must-revalidate')
            self.send_header('Pragma', 'no-cache')
            self.end_headers()

            try:
                # Kirim setiap frame segera (tanpa menunggu buffer Nagle TCP)
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                last_id = -1
                while True:
                    # Tunggu frame baru dari kamera (push instan); timeout 1 dtk agar gambar
                    # "CAMERA NOT DETECTED" tetap terkirim tiap detik saat kamera tidak mengirim frame
                    frame_id, jpeg = GLOBAL_HUB.wait_next(last_id, timeout=1.0)
                    if frame_id == last_id:
                        if GLOBAL_HUB.camera_active():
                            continue
                        jpeg = None
                    last_id = frame_id
                    if not jpeg:
                        jpeg = GLOBAL_HUB.get_standby_placeholder()
                    self.wfile.write(
                        b'--frame\r\nContent-Type: image/jpeg\r\n'
                        + f'Content-Length: {len(jpeg)}\r\n\r\n'.encode('utf-8')
                        + jpeg + b'\r\n'
                    )
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                pass
            return

        # 4. Layani Web Dashboard Lokal (index.html, gambar, js) langsung dari folder web_dashboard/
        self._serve_dashboard_file(clean_path)

    def _serve_dashboard_file(self, clean_path):
        """Melayani file statis Web Dashboard, Portal Registrasi Civitas (/register), & SPA routing."""
        rel_path = clean_path.lstrip('/')
        if rel_path in ('register', 'register/', 'daftar', 'daftar/'):
            rel_path = 'register.html'
        elif not rel_path or rel_path in ('dashboard', 'trendline', 'vehicle-log', 'security', 'vehicles', 'hmi', 'login'):
            rel_path = 'index.html'

        full_path = os.path.normpath(os.path.join(WEB_DASHBOARD_DIR, rel_path))
        if not full_path.startswith(os.path.normpath(WEB_DASHBOARD_DIR)) or not os.path.isfile(full_path):
            # Fallback SPA ke index.html
            full_path = os.path.join(WEB_DASHBOARD_DIR, 'index.html')

        if not os.path.isfile(full_path):
            self.send_response(404)
            self.end_headers()
            return

        mime_type, _ = mimetypes.guess_type(full_path)
        if not mime_type:
            mime_type = 'application/octet-stream'

        try:
            with open(full_path, 'rb') as f:
                data = f.read()
            self.send_response(200)
            self.send_header('Content-Type', mime_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-cache')
            self.end_headers()
            self.wfile.write(data)
        except Exception:
            pass

    def log_message(self, format, *args):
        return


class VideoStreamServer:
    """Server Web Dashboard Lokal + Kamera Streaming HTTP multi-thread (jaringan lokal saja)."""
    def __init__(self, host='0.0.0.0', port=5050, width=640, quality=60, max_fps=0, db=None):
        self.host = host
        self.port = port
        GLOBAL_HUB.configure(width=width, quality=quality, max_fps=max_fps)
        MJPEGHandler.db = db
        self.server = None
        self.server_thread = None

    def start(self):
        GLOBAL_HUB.load_capture()
        try:
            self.server = ThreadedHTTPServer((self.host, self.port), MJPEGHandler)
            self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.server_thread.start()
            local_ip = get_local_ip()
            print("\n" + "=" * 70)
            print("  [WEB DASHBOARD LOKAL & KAMERA LIVE (0 DELAY) SIAP DIGUNAKAN]")
            print(f"  1. Buka di Perangkat Ini      : http://localhost:{self.port}")
            print(f"  2. Buka dari Laptop/HP Lain   : http://{local_ip}:{self.port}  (1 WiFi)")
            print("=" * 70)
        except Exception as e:
            print(f"[WARN] Gagal menyalakan Web Stream Server pada port {self.port}: {e}")

    def update_frame(self, frame):
        GLOBAL_HUB.update_frame(frame)

    def set_capture(self, frame, **info):
        """Publikasikan hasil snapshot sistem (citra + deteksi plat) ke dashboard (/capture)."""
        GLOBAL_HUB.set_capture(frame, **info)

    def stop(self):
        if self.server:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:
                pass
