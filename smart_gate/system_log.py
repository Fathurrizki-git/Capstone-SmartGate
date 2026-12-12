"""
Log Sistem untuk Dashboard (halaman System Log, khusus ADMIN)

Menyalin semua yang dicetak main.py (print ke stdout/stderr, termasuk traceback thread):
  1. Log langsung : buffer memori berisi LOG_BUFFER_LINES baris terakhir (hilang saat main.py restart).
  2. Riwayat      : hanya peringatan & error, disimpan permanen ke file per hari
                    LOG_HISTORY_DIR/YYYY-MM-DD.jsonl (tanggal Mini PC), dihapus setelah LOG_HISTORY_DAYS hari.
                    Satu traceback Python disimpan sebagai satu entri.
Output terminal / journalctl tetap sama seperti biasa.

Level baris (sama dengan yang ditampilkan dashboard):
  err  : [ERROR], [API ERROR], [GAGAL], traceback Python
  warn : [WARN], [SYNC WARN], [WARNING], [FAIL-SAFE], [RE-TRIGGER], [TIMEOUT], pesan lain di stderr

Pesan dari library C/C++ yang menulis langsung ke file descriptor (mis. "[ WARN:0@3.0] ...
cap_v4l.cpp" dari OpenCV) tidak lewat sys.stdout, jadi hanya terlihat di journalctl.

Dibaca oleh:
  - GET /api/system/logs?after=<id>   (web/local_api.py)  -> log langsung
  - GET /api/system/history?date=...  (web/local_api.py)  -> riwayat peringatan & error
"""

import os
import re
import sys
import json
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
import config
from smart_gate import PROJECT_ROOT

MAX_LINE = 2000      # Baris yang lebih panjang dipotong
MAX_BLOCK = 8000     # Batas panjang satu entri traceback di riwayat

ERR_RE = re.compile(r"\[[A-Z ]*ERROR\b|\[GAGAL\b|^Traceback \(most recent call last\)|^Exception in thread|^\S*(?:Error|Exception)\b")
WARN_RE = re.compile(r"\[\s*(?:[A-Z ]*WARN(?:ING)?|FAIL-SAFE|RE-TRIGGER|TIMEOUT)\b")
TB_START_RE = re.compile(r"^(?:Traceback \(most recent call last\)|Exception in thread)")
TB_CONT_RE = re.compile(r"^(?:\s|Traceback \(most|During handling of the above|The above exception)")


def classify(text: str, stream: str = "out") -> str:
    """Level satu baris: 'err', 'warn', atau '' (info)."""
    if ERR_RE.search(text):
        return "err"
    if WARN_RE.search(text) or stream == "err":
        return "warn"
    return ""


class LogBuffer:
    """Log langsung: baris terakhir di memori."""

    def __init__(self, size: int):
        self._lines = deque(maxlen=size)
        self._lock = threading.Lock()
        self._next_id = 1

    def add(self, text: str, stream: str, level: str):
        with self._lock:
            self._lines.append({
                "id": self._next_id,
                "time": datetime.now(timezone.utc).isoformat(),
                "stream": stream,
                "level": level,
                "text": text[:MAX_LINE],
            })
            self._next_id += 1

    def since(self, after: int = 0) -> dict:
        """Baris dengan id > after. reset=True jika sebagian baris itu sudah terbuang dari buffer."""
        with self._lock:
            lines = [l for l in self._lines if l["id"] > after]
            oldest = self._lines[0]["id"] if self._lines else self._next_id
            return {"lines": lines, "last_id": self._next_id - 1, "reset": after + 1 < oldest,
                    "capacity": self._lines.maxlen}


class LogHistory:
    """Riwayat peringatan & error: satu file JSON Lines per hari."""

    def __init__(self, folder: str, keep_days: int):
        self.folder = folder if os.path.isabs(folder) else os.path.join(PROJECT_ROOT, folder)
        self.keep_days = keep_days
        self._lock = threading.Lock()
        self._failed = False

    def _path(self, day: str) -> str:
        return os.path.join(self.folder, f"{day}.jsonl")

    def add(self, level: str, text: str):
        now = datetime.now().astimezone()   # Waktu lokal Mini PC (WIB)
        row = json.dumps({"time": now.isoformat(timespec="seconds"), "level": level,
                          "text": text[:MAX_BLOCK]}, ensure_ascii=False)
        try:
            with self._lock:
                os.makedirs(self.folder, exist_ok=True)
                with open(self._path(now.strftime("%Y-%m-%d")), "a", encoding="utf-8") as f:
                    f.write(row + "\n")
            self._failed = False
        except Exception as e:
            if not self._failed:   # Laporkan sekali saja ke terminal asli (bukan lewat print: hindari rekursi)
                self._failed = True
                try:
                    sys.__stderr__.write(f"[WARN] Riwayat System Log gagal ditulis ke {self.folder}: {e}\n")
                except Exception:
                    pass

    def dates(self) -> list:
        """Tanggal yang memiliki riwayat (terbaru dulu)."""
        try:
            names = os.listdir(self.folder)
        except OSError:
            return []
        return sorted((n[:-6] for n in names if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.jsonl", n)), reverse=True)

    def read(self, day: str) -> list:
        """Entri satu tanggal (terbaru dulu). day = 'YYYY-MM-DD'."""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
            return []
        rows = []
        try:
            with self._lock, open(self._path(day), encoding="utf-8") as f:
                for line in f:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue   # Baris rusak (mis. listrik padam saat menulis) dilewati
        except OSError:
            return []
        rows.reverse()
        return rows

    def cleanup(self):
        """Hapus file riwayat yang lebih lama dari keep_days hari."""
        if self.keep_days <= 0:
            return
        limit = (datetime.now() - timedelta(days=self.keep_days)).strftime("%Y-%m-%d")
        for day in self.dates():
            if day < limit:
                try:
                    os.remove(self._path(day))
                except OSError:
                    pass


class _Tee:
    """Pengganti sys.stdout/stderr: tulis ke stream asli + salin per baris ke buffer & riwayat."""

    def __init__(self, original, stream: str):
        self._original = original
        self._stream = stream
        self._partial = ""
        self._block = None       # Baris traceback yang sedang dikumpulkan (khusus stderr)
        self._lock = threading.Lock()

    def write(self, data):
        n = self._original.write(data)
        try:
            with self._lock:
                self._partial += data.replace("\r\n", "\n").replace("\r", "\n")
                *done, self._partial = self._partial.split("\n")
                for line in done:
                    self._line(line.rstrip())
        except Exception:
            pass
        return n

    def _line(self, text: str):
        if not text.strip():
            return
        # Traceback di stderr: semua barisnya error, disimpan ke riwayat sebagai satu entri
        if self._stream == "err" and (self._block is not None or TB_START_RE.match(text)):
            buffer.add(text, self._stream, "err")
            if self._block is None:
                self._block = [text]
            else:
                self._block.append(text)
                if not TB_CONT_RE.match(text):   # Baris terakhir traceback, mis. "TypeError: ..."
                    history.add("err", "\n".join(self._block))
                    self._block = None
            return
        level = classify(text, self._stream)
        buffer.add(text, self._stream, level)
        if level:
            history.add(level, text.strip())

    def flush(self):
        self._original.flush()

    def __getattr__(self, name):
        return getattr(self._original, name)


buffer = LogBuffer(getattr(config, 'LOG_BUFFER_LINES', 1000))
history = LogHistory(getattr(config, 'LOG_HISTORY_DIR', 'logs/system'), getattr(config, 'LOG_HISTORY_DAYS', 90))
_installed = False


def install():
    """Mulai menyalin stdout & stderr ke log langsung & riwayat (dipanggil sekali di awal main.py)."""
    global _installed
    if _installed:
        return
    _installed = True
    history.cleanup()
    sys.stdout = _Tee(sys.stdout, "out")
    sys.stderr = _Tee(sys.stderr, "err")
