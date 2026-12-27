"""
API publik portal registrasi mandiri (/register) — TANPA login, terbuka ke internet lewat Cloudflare Tunnel.

  POST /api/public/register  {plate, owner, category, vehicle_type, nim_nip}  -> 201 {vehicle}   (409 jika plat sudah terdaftar)
  POST /api/public/lookup    {q}  (plat atau NIM/NIP)            -> 200 {vehicle}   (404 jika tidak ada)
       Tanpa token ADMIN: nama & NIM/NIP disamarkan, tanpa id/UID kartu.
       Dengan header Authorization: Bearer <token ADMIN>: data lengkap (dipakai fitur Ganti Plat).

Pengamanan karena terbuka ke internet:
- Validasi & normalisasi semua input di server (plat format Indonesia, nama, NIM/NIP, kategori), body maks 4 KB.
- Pembatasan percobaan per IP pengunjung (RateLimiter, di memori) + batas total pendaftaran per jam.
  Login dashboard (/api/login) ikut dibatasi: hanya percobaan GAGAL yang dihitung.
- Plat yang sudah terdaftar tidak bisa ditimpa dari portal (dulu PATCH data pemilik siapa pun); ubah lewat dashboard ADMIN.
- Pencarian hanya mengembalikan SATU kendaraan yang cocok persis (dulu seluruh tabel dikirim ke browser).
"""

import re
import time
import threading
from collections import deque

from smart_gate.database.gate_database import VALID_CATEGORIES, VALID_VEHICLE_TYPES

# (jumlah, jendela detik)
REGISTER_PER_IP = (5, 10 * 60)       # 5 pendaftaran / 10 menit / IP
REGISTER_GLOBAL = (60, 60 * 60)      # 60 pendaftaran / jam untuk semua pengunjung (anti-banjir spam)
LOOKUP_PER_IP = (30, 5 * 60)         # 30 pencarian / 5 menit / IP
LOGIN_FAIL_PER_IP = (10, 15 * 60)    # 10 login gagal / 15 menit / IP
MAX_PUBLIC_BODY = 4 * 1024

PLATE_RE = re.compile(r"^([A-Z]{1,2})(\d{1,4})([A-Z]{0,3})$")
NIM_RE = re.compile(r"^[0-9A-Za-z.\-]{3,30}$")
LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")


class RateLimiter:
    """Jendela geser sederhana per kunci (IP). Aman dipakai banyak thread HTTP."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self._hits = {}
        self._lock = threading.Lock()

    def _recent(self, key, now):
        q = self._hits.get(key)
        while q and q[0] <= now - self.window:
            q.popleft()
        if q is not None and not q:
            del self._hits[key]
            return None
        return q

    def _retry(self, key, now) -> int:
        q = self._recent(key, now)
        if q is not None and len(q) >= self.limit:
            return int(q[0] + self.window - now) + 1
        return 0

    def retry_after(self, key) -> int:
        """Detik sampai boleh mencoba lagi; 0 = boleh sekarang (tidak mencatat percobaan)."""
        with self._lock:
            return self._retry(key, time.monotonic())

    def add(self, key):
        with self._lock:
            now = time.monotonic()
            if len(self._hits) > 5000:            # bersihkan kunci lama agar memori tidak tumbuh terus
                for k in list(self._hits):
                    self._recent(k, now)
            self._hits.setdefault(key, deque()).append(now)

    def hit(self, key) -> int:
        """Catat satu percobaan jika masih di bawah batas. Mengembalikan detik tunggu (0 = diizinkan)."""
        with self._lock:
            now = time.monotonic()
            retry = self._retry(key, now)
            if not retry:
                self._hits.setdefault(key, deque()).append(now)
            return retry


register_ip = RateLimiter(*REGISTER_PER_IP)
register_all = RateLimiter(*REGISTER_GLOBAL)
lookup_ip = RateLimiter(*LOOKUP_PER_IP)
login_fail_ip = RateLimiter(*LOGIN_FAIL_PER_IP)


def client_ip(handler) -> str:
    """IP asli pengunjung. Header proksi hanya dipercaya bila koneksi datang dari nginx/cloudflared di Mini PC
    sendiri (loopback): CF-Connecting-IP (diisi Cloudflare) lalu entri terakhir X-Forwarded-For (diisi nginx)."""
    peer = handler.client_address[0] if handler.client_address else "-"
    if peer not in LOOPBACK:
        return peer
    cf = (handler.headers.get("CF-Connecting-IP") or "").strip()
    if cf:
        return cf
    xff = [p.strip() for p in (handler.headers.get("X-Forwarded-For") or "").split(",") if p.strip()]
    for ip in reversed(xff):
        if ip not in LOOPBACK:
            return ip
    return peer


def wait_text(seconds: int) -> str:
    minutes = (seconds + 59) // 60
    return f"Terlalu banyak percobaan. Coba lagi dalam {minutes} menit." if minutes > 1 \
        else "Terlalu banyak percobaan. Coba lagi dalam 1 menit."


# ── Validasi input ─────────────────────────────────
def format_plate(raw) -> str:
    """'b1234xyz' / 'B 1234 XYZ' -> 'B 1234 XYZ'. ValueError jika bukan format plat Indonesia."""
    clean = re.sub(r"[^A-Z0-9]", "", str(raw or "").upper())
    m = PLATE_RE.match(clean)
    if not m:
        raise ValueError("Format plat nomor tidak valid (contoh: A 1234 BC).")
    return " ".join(p for p in m.groups() if p)


def clean_owner(raw) -> str:
    name = " ".join(str(raw or "").split())
    if not 3 <= len(name) <= 100:
        raise ValueError("Nama Lengkap wajib diisi (3-100 karakter).")
    if not all(ch.isalpha() or ch in " .'-," for ch in name):
        raise ValueError("Nama Lengkap hanya boleh berisi huruf, spasi, titik, koma, apostrof, atau tanda hubung.")
    return name


def clean_nim(raw) -> str:
    nim = str(raw or "").strip()
    if not NIM_RE.match(nim):
        raise ValueError("NIM / NIP wajib diisi (3-30 karakter: angka, huruf, titik, atau tanda hubung).")
    return nim


def clean_category(raw) -> str:
    cat = str(raw or "").strip().upper()
    if cat not in VALID_CATEGORIES:
        raise ValueError("Kategori tidak valid.")
    return cat


def clean_vehicle_type(raw) -> str:
    if raw not in VALID_VEHICLE_TYPES:          # persis "Motor" / "Mobil" (sama dengan CHECK di database)
        raise ValueError("Jenis kendaraan wajib dipilih (Motor atau Mobil).")
    return raw


def validate_registration(body: dict) -> dict:
    return {"plate": format_plate(body.get("plate")), "owner": clean_owner(body.get("owner")),
            "category": clean_category(body.get("category")),
            "vehicle_type": clean_vehicle_type(body.get("vehicle_type")), "nim_nip": clean_nim(body.get("nim_nip"))}


# ── Keluaran ───────────────────────────────────────
def _mask_word(word: str) -> str:
    return word[:2] + "*" * max(len(word) - 2, 0) if len(word) > 2 else word[:1] + "*" * (len(word) - 1)


def mask_name(name: str) -> str:
    """'Budi Santoso' -> 'Bu** Sa*****'"""
    return " ".join(_mask_word(w) for w in str(name or "").split()) or "-"


def mask_nim(nim: str) -> str:
    """'3332230107' -> '******0107'"""
    nim = str(nim or "")
    return ("*" * max(len(nim) - 4, 0) + nim[-4:]) if nim else "-"


def vehicle_public(row: dict) -> dict:
    return {"plate": row["plate"], "owner": mask_name(row["owner"]), "category": row["category"],
            "nim_nip": mask_nim(row["nim_nip"]), "rfid_active": bool(row["rfid_uid"]), "admin": False}


def vehicle_admin(row: dict) -> dict:
    return {"id": row["id"], "plate": row["plate"], "owner": row["owner"], "category": row["category"],
            "nim_nip": row["nim_nip"] or "", "rfid_uid": row["rfid_uid"] or "",
            "rfid_active": bool(row["rfid_uid"]), "admin": True}


def vehicle_registered(row: dict) -> dict:
    """Hasil pendaftaran untuk layar sukses (data yang baru saja diketik pendaftar sendiri)."""
    return {"plate": row["plate"], "owner": row["owner"], "category": row["category"],
            "vehicle_type": row["vehicle_type"] or "", "nim_nip": row["nim_nip"] or "", "rfid_active": bool(row["rfid_uid"])}
