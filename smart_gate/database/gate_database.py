"""
Database Gerbang Keluar (PostgreSQL lokal Mini PC saja)

Alur data:
1. Verifikasi plat + RFID membaca database lokal PostgreSQL (instan, tetap jalan tanpa internet).
2. Log kendaraan disimpan ke database lokal. Jika PostgreSQL mati, log ditulis ke FALLBACK_LOG_FILE
   (JSON per baris) agar tidak hilang.
3. Pendaftaran portal /register & dashboard langsung masuk database lokal (langsung terbaca gerbang).
4. Perintah buka gerbang / HMI dari dashboard (API lokal) masuk ke satu antrean untuk main.py.
"""

import os
import json
import time
import queue
from datetime import datetime
import config
from smart_gate import PROJECT_ROOT
from smart_gate.database.local_db import LocalDB, LocalDBError, normalize_plate, clean_rfid

# Cadangan log saat PostgreSQL tidak dapat diakses (masukkan manual lewat pgAdmin bila perlu)
FALLBACK_LOG_FILE = os.path.join(PROJECT_ROOT, "logs", "log_gagal_db.jsonl")

VALID_CATEGORIES = ("STUDENT", "LECTURER", "ACADEMIC COMMUNITY", "OTHERS")
# Jenis kendaraan (kolom vehicle_type). Pilihan yang sama ada di index.html (#qreg-type) & register.html
VALID_VEHICLE_TYPES = ("Motor", "Mobil")


def normalize_vehicle_type(raw) -> str:
    """'MOTOR' / ' motor ' -> 'Motor' (penulisan sama dengan database). Nilai lain dikembalikan apa adanya."""
    text = str(raw or "").strip()
    return next((t for t in VALID_VEHICLE_TYPES if t.lower() == text.lower()), text)


def _nim_key(nim_nip) -> str:
    """Kunci pembanding pemilik kartu: NIM/NIP tanpa beda huruf besar/kecil & spasi ('' / '-' = tidak ada)."""
    key = str(nim_nip or "").strip().lower()
    return "" if key == "-" else key


def _unregistered(plate_text: str, rfid_uid: str = "", reason: str = "UNREGISTERED") -> dict:
    return {
        "verified": False,
        "matched": False,
        "auto_bound": False,
        "plate": (plate_text or "UNKNOWN").strip().upper(),
        "owner_name": "Tamu / Belum Terdaftar",
        "category": "ACADEMIC COMMUNITY",
        "nim_nip": "-",
        "rfid_uid": rfid_uid or "",
        "scanned_rfid": clean_rfid(rfid_uid),  # UID yang di-tap di gerbang (disimpan ke vehicle_logs.rfid_uid)
        "needs_rfid_bind": False,
        "status": "TIDAK TERDAFTAR",
        "reason": reason,
    }


def _vehicle_info(row: dict) -> dict:
    rfid = clean_rfid(row.get("rfid_uid"))
    return {
        "matched": True,
        "id": row["id"],
        "plate": row["plate"],
        "owner_name": row.get("owner") or "Civitas Untirta",
        "category": row.get("category") or "STUDENT",
        "nim_nip": row.get("nim_nip") or "-",
        "rfid_uid": rfid,
        "needs_rfid_bind": not rfid,
        "status": "TERDAFTAR",
    }


# Batas baris mode "Semua" Vehicle Log (sama dengan VL_ALL_LIMIT di index.html)
MAX_LOG_ROWS = 20000


class GateDatabase:
    def __init__(self):
        self.local = LocalDB()
        self.commands = queue.Queue()
        self.status_provider = None  # SystemStatus.snapshot, diset main.py (halaman HMI)
        self.camera = None           # CameraStream, diset main.py (fokus & refresh kamera dari dashboard)
        self._last_db_warning = 0.0

    def _warn_db(self, err):
        if time.time() - self._last_db_warning > 30:
            print(f"[ERROR] Database lokal PostgreSQL tidak dapat diakses: {err}. "
                  "Pastikan service PostgreSQL berjalan. Gerbang hanya dapat dibuka manual.")
            self._last_db_warning = time.time()

    def _find_plate(self, plate_text: str):
        try:
            return self.local.find_vehicle_by_plate(plate_text)
        except LocalDBError as e:
            self._warn_db(e)
            raise

    # ── Verifikasi Gerbang (dipakai main.py) ───────
    def lookup_vehicle(self, plate_text: str) -> dict:
        """Cocokkan plat hasil OCR dengan kendaraan terdaftar (mengabaikan spasi & huruf besar/kecil)."""
        if not normalize_plate(plate_text):
            return _unregistered(plate_text)
        try:
            row = self._find_plate(plate_text)
        except LocalDBError:
            return _unregistered(plate_text, reason="DB_OFFLINE")
        return _vehicle_info(row) if row else _unregistered(plate_text)

    def verify_dual_auth(self, plate_text: str, rfid_uid: str) -> dict:
        """
        Verifikasi GANDA + Auto-Bind Tap Pertama:
        1. Plat terdaftar dan RFID cocok -> verified (reason = 'MATCH')
        2. Plat terdaftar via Portal Mandiri (rfid_uid masih kosong) dan kartu belum dipakai plat lain,
           atau hanya dipakai plat lain milik NIM/NIP yang sama -> RFID otomatis diikat ke plat tersebut (reason = 'AUTO_BOUND')
        3. Plat terdaftar tetapi RFID salah / milik orang lain -> ditolak ('RFID_MISMATCH')
        4. Plat belum terdaftar -> ditolak ('UNREGISTERED'); database lokal mati -> ('DB_OFFLINE')
        """
        target_rfid = clean_rfid(rfid_uid)
        if not normalize_plate(plate_text) or not target_rfid:
            return _unregistered(plate_text, target_rfid or "-", reason="PARAM_EMPTY")

        info = self.lookup_vehicle(plate_text)
        if not info["matched"]:
            info.update(rfid_uid=target_rfid, scanned_rfid=target_rfid)
            return info

        # scanned_rfid = kartu yang benar-benar di-tap; hanya ini yang dicatat sebagai UID di log
        result = {**info, "verified": False, "auto_bound": False, "rfid_uid": target_rfid, "scanned_rfid": target_rfid}

        # KASUS A: Kendaraan baru daftar mandiri (rfid_uid masih kosong) -> AUTO-BIND
        if not info["rfid_uid"]:
            try:
                conflict = self._card_conflict(target_rfid, info["nim_nip"], exclude_id=info["id"])
                if conflict:
                    print(f"  [WARN] Auto-Bind ditolak: {self._conflict_text(target_rfid, info['nim_nip'], conflict)}")
                    return {**result, "matched": False, "status": "TIDAK COCOK", "reason": "RFID_MISMATCH"}
                self.local.bind_rfid(info["id"], target_rfid)
            except LocalDBError as e:
                self._warn_db(e)
                return _unregistered(plate_text, target_rfid, reason="DB_OFFLINE")
            print(f"  [AUTO-BIND OK] Kartu RFID '{target_rfid}' resmi terikat ke plat '{info['plate']}'!")
            return {**result, "verified": True, "auto_bound": True, "reason": "AUTO_BOUND"}

        # KASUS B: Kendaraan sudah memiliki RFID -> harus sama persis
        if info["rfid_uid"] == target_rfid:
            return {**result, "verified": True, "reason": "MATCH"}
        return {**result, "matched": False, "status": "TIDAK COCOK", "reason": "RFID_MISMATCH"}

    def log_vehicle(self, plate_text: str, confidence: float = 100.0, region: str = "id", direction: str = None,
                    method: str = "ALPR", custom_info: dict = None) -> dict:
        """
        Simpan log kendaraan ke database lokal (cadangan file FALLBACK_LOG_FILE jika PostgreSQL mati).
        Jika kendaraan TIDAK TERDAFTAR tetapi sempat men-tap kartu RFID, UID disimpan pada nim_nip
        dengan format 'RFID:<UID>' agar Quick-Register di dashboard dapat mengisi Plat + RFID otomatis.
        """
        if direction is None:
            direction = getattr(config, 'GATE_DIRECTION', 'OUT')
        conf_val = round(confidence * 100 if confidence <= 1.0 else confidence, 2)
        info = custom_info or self.lookup_vehicle(plate_text)

        nim_val = info.get("nim_nip", "-") or "-"
        tapped_rfid = clean_rfid(info.get("rfid_uid"))
        if info.get("status") == "TIDAK TERDAFTAR" and nim_val == "-" and tapped_rfid:
            nim_val = f"RFID:{tapped_rfid}"

        payload = {
            "plate": info["plate"],
            "name": info["owner_name"],
            "category": info["category"],
            "nim_nip": nim_val,
            "status": info["status"],
            "method": method,
            "direction": direction,
            "confidence": conf_val,
            "region": region,
            # Hanya UID hasil tap (verify_dual_auth); buka manual / data kendaraan terdaftar tidak ikut tercatat
            "rfid_uid": clean_rfid(info.get("scanned_rfid")) or None,
        }

        if info.get("matched"):
            bind_tag = " [AUTO-BIND BARU]" if info.get("auto_bound") else ""
            print(f"  [MATCHED OK]{bind_tag} Terdaftar: {info['plate']} | {info['owner_name']} "
                  f"({info['category']} - NIM/NIP: {info['nim_nip']}) [{method}]")
        else:
            label = "[UNREGISTERED] Tidak Terdaftar" if info["status"] == "TIDAK TERDAFTAR" else f"[{info['status']}]"
            print(f"  {label}: {info['plate']} | Status: {info['status']} [{method}]")

        try:
            self.local.insert_log(payload)
            print("  [DB LOKAL OK] Log tersimpan.")
        except LocalDBError as e:
            self._warn_db(e)
            self._save_log_fallback(payload)
        return payload

    def _save_log_fallback(self, payload: dict):
        """PostgreSQL mati: simpan log ke file JSON per baris agar tidak hilang."""
        try:
            os.makedirs(os.path.dirname(FALLBACK_LOG_FILE), exist_ok=True)
            with open(FALLBACK_LOG_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps({**payload, "created_at": datetime.now().astimezone().isoformat(timespec="seconds")},
                                   ensure_ascii=False) + "\n")
            print(f"  [WARN] Log disimpan sementara ke {FALLBACK_LOG_FILE} (database lokal tidak tersedia).")
        except OSError as e:
            print(f"  [ERROR] Log tidak tersimpan: database lokal mati & file cadangan gagal ditulis ({e}).")

    def get_pending_gate_command(self):
        """Ambil 1 perintah buka gerbang / HMI (dashboard lokal) tanpa menunggu."""
        try:
            return self.commands.get_nowait()
        except queue.Empty:
            return None

    def has_pending_open(self) -> bool:
        """True jika ada perintah buka palang dari dashboard yang belum diproses (tidak mengambilnya)."""
        with self.commands.mutex:
            return any((c.get("command") or "OPEN_GATE").upper() == "OPEN_GATE" for c in self.commands.queue)

    # ── API Dashboard Lokal (dipakai stream_server.py) ──
    def login(self, email: str, password: str):
        user = self.local.authenticate(email, password)
        if not user:
            return None
        token = self.local.create_session(user["email"])
        return {"token": token, "user": {"name": user["name"], "email": user["email"], "role": user["role"]}}

    def session_user(self, token: str):
        return self.local.get_session_user(token)

    def logout(self, token: str):
        self.local.delete_session(token)

    def list_logs(self, limit=150):
        return self.local.list_logs(min(max(int(limit), 1), 1000))

    def list_logs_by_type(self, manual, limit=MAX_LOG_ROWS):
        return self.local.list_logs_by_type(manual, min(max(int(limit), 1), MAX_LOG_ROWS))

    def list_logs_range(self, since, until):
        return self.local.list_logs_range(since, until)

    def list_out_times(self, since, until):
        return self.local.list_out_times(since, until)

    def list_vehicles(self):
        return self.local.list_vehicles()

    def save_vehicle(self, data: dict, vehicle_id=None) -> dict:
        plate = (data.get("plate") or "").strip().upper()
        owner = (data.get("owner") or "").strip()
        category = (data.get("category") or "STUDENT").strip().upper()
        vehicle_type = normalize_vehicle_type(data.get("vehicle_type"))   # kosong = nilai lama dipertahankan
        rfid = clean_rfid(data.get("rfid_uid"))
        if len(vehicle_type) > 50:
            raise ValueError("Jenis kendaraan maksimal 50 karakter.")
        if len(normalize_plate(plate)) < 3:
            raise ValueError("Plat nomor kendaraan wajib diisi dengan benar.")
        if len(owner) < 2:
            raise ValueError("Nama pemilik wajib diisi.")
        if category not in VALID_CATEGORIES:
            raise ValueError("Kategori harus STUDENT, LECTURER, ACADEMIC COMMUNITY, atau OTHERS.")

        nim_nip = (data.get("nim_nip") or "").strip()
        if rfid:
            conflict = self._card_conflict(rfid, nim_nip, exclude_id=vehicle_id, exclude_plate=plate)
            if conflict:
                raise ValueError(self._conflict_text(rfid, nim_nip, conflict))

        row = self.local.save_vehicle(
            {"plate": plate, "owner": owner, "category": category, "vehicle_type": vehicle_type,
             "nim_nip": nim_nip, "rfid_uid": rfid},
            vehicle_id=vehicle_id)
        return row

    def _card_conflict(self, rfid, nim_nip, exclude_id=None, exclude_plate=None):
        """Kendaraan lain pemegang kartu `rfid` yang BUKAN milik NIM/NIP `nim_nip` (None = kartu boleh dipakai).
        Satu kartu boleh untuk beberapa plat asalkan NIM/NIP-nya sama; NIM/NIP kosong tidak bisa berbagi kartu."""
        key, skip_plate = _nim_key(nim_nip), normalize_plate(exclude_plate or "")
        for row in self.local.list_vehicles_by_rfid(rfid):
            if str(row["id"]) == str(exclude_id or "") or (skip_plate and row["plate_norm"] == skip_plate):
                continue                                   # baris kendaraan ini sendiri
            if not key or _nim_key(row["nim_nip"]) != key:
                return row
        return None

    @staticmethod
    def _conflict_text(rfid, nim_nip, row) -> str:
        why = ("Isi NIM/NIP yang sama pada kedua kendaraan agar kartu bisa dipakai bersama."
               if not _nim_key(nim_nip) or not _nim_key(row["nim_nip"])
               else "Satu kartu hanya boleh dipakai kendaraan dengan NIM/NIP yang sama.")
        return f"Kartu RFID {rfid} sudah terdaftar pada plat {row['plate']} ({row['owner']}). {why}"

    def register_public(self, values: dict):
        """Portal /register (sudah divalidasi public_api). None jika plat sudah terdaftar."""
        return self.local.register_vehicle(values)

    def lookup_public(self, q: str):
        """Cari satu kendaraan untuk portal /register: plat (dinormalisasi) lalu NIM/NIP persis."""
        q = (q or "").strip()
        if len(q) < 3 or len(q) > 30:
            return None
        row = self.local.find_vehicle_by_plate(q) if len(normalize_plate(q)) >= 3 else None
        return row or self.local.find_vehicle_by_nim(q)

    def delete_vehicle(self, vehicle_id) -> bool:
        return self.local.delete_vehicle(vehicle_id)

    def open_gate(self, operator_name: str, reason: str = "", plate: str = ""):
        """Perintah buka gerbang dari dashboard lokal: langsung masuk antrean (tanpa lewat internet)."""
        self.commands.put({"command": "OPEN_GATE", "operator_name": operator_name, "reason": reason,
                           "plate": plate, "source": "LOCAL"})

    def send_command(self, command: str, operator_name: str):
        """Perintah HMI lain dari dashboard lokal (CAPTURE / BEEP / BUZZER_ON / BUZZER_OFF), lewat antrean yang sama."""
        self.commands.put({"command": command, "operator_name": operator_name, "source": "LOCAL"})

    def system_status(self):
        """Snapshot SystemStatus (diisi main.py lewat status_provider). None jika main.py belum siap."""
        provider = getattr(self, "status_provider", None)
        return provider() if provider else None

    def close(self):
        self.local.close()
