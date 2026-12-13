"""
Database Lokal PostgreSQL (Mini PC Gerbang Keluar)

Seluruh operasi gerbang (verifikasi plat + RFID, log, login dashboard lokal) membaca
dan menulis ke database lokal ini terlebih dahulu, sehingga gerbang tetap berfungsi
walaupun internet terputus. Sinkronisasi ke Supabase dikerjakan sync_worker.py.

Tabel dibuat otomatis dari local_schema.sql saat pertama kali terhubung.
"""

import os
import uuid
import hmac
import secrets
import hashlib
from datetime import datetime, timedelta, timezone
import config

try:
    from psycopg import OperationalError
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool, PoolTimeout
    HAS_PSYCOPG = True
    CONNECTION_ERRORS = (OperationalError, PoolTimeout)
except ImportError:
    HAS_PSYCOPG = False
    CONNECTION_ERRORS = ()

SCHEMA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "local_schema.sql")
# Migrasi password lama (kolom password_hash PBKDF2) -> satu kolom `password` teks biasa.
# Selama masih ada akun tanpa password teks biasa: password_hash dipertahankan (boleh NULL) agar akun itu
# tetap bisa login (lalu otomatis dikonversi). Begitu semua akun punya password: password_hash di-DROP,
# password menjadi NOT NULL + tidak boleh kosong. Dijalankan saat start, setelah pull akun & konversi login.
PASSWORD_MIGRATION_SQL = """
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns
             WHERE table_schema = current_schema() AND table_name = 'users' AND column_name = 'password_hash') THEN
    IF EXISTS (SELECT 1 FROM users WHERE COALESCE(password, '') = '') THEN
      ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL;
      ALTER TABLE users DROP CONSTRAINT IF EXISTS users_password_check;
      ALTER TABLE users ADD CONSTRAINT users_password_check
        CHECK (COALESCE(password, '') <> '' OR COALESCE(password_hash, '') <> '');
      RETURN;
    END IF;
    ALTER TABLE users DROP COLUMN password_hash;
  END IF;
  ALTER TABLE users ALTER COLUMN password SET NOT NULL;
  ALTER TABLE users DROP CONSTRAINT IF EXISTS users_password_check;
  ALTER TABLE users ADD CONSTRAINT users_password_check CHECK (password <> '');
END $$;
"""
VEHICLE_FIELDS = ("plate", "owner", "category", "nim_nip", "rfid_uid")
LOG_FIELDS = ("plate", "name", "category", "nim_nip", "status", "method", "direction", "confidence", "region")
# Status log kejadian gagal sebelum verifikasi (bukan kendaraan keluar; tidak dihitung di Trendline)
GATE_EVENT_STATUSES = ("RFID TIMEOUT",)

# Catat Security Notification dari vehicle_logs (aturan sama dengan alertFromLog() di web_dashboard/index.html).
# Tanpa karakter persen literal (chr(37)) karena dipakai juga dengan parameter psycopg.
SECURITY_ALERTS_FROM_LOGS_SQL = """
INSERT INTO security_alerts (log_uuid, created_at, alert_type, severity, title, description, plate, rfid_uid, confidence)
SELECT l.client_uuid, l.created_at, x.t,
  CASE x.t WHEN 'RFID_MISMATCH' THEN 'danger' WHEN 'MANUAL_OPEN' THEN 'info' ELSE 'warning' END,
  CASE x.t
    WHEN 'MANUAL_OPEN' THEN CASE WHEN l.method = 'WEB_MANUAL' THEN 'Palang Gerbang Dibuka Manual via Website'
                                 ELSE 'Palang Dibuka Manual (Push Button)' END
    WHEN 'RFID_MISMATCH' THEN 'Kartu RFID Tidak Sesuai (Beda Pemilik)'
    WHEN 'UNREGISTERED' THEN 'Kendaraan Belum Terdaftar'
    WHEN 'RFID_TIMEOUT' THEN 'Kartu RFID Tidak Di-tap'
    ELSE 'Plat Nomor Tidak Terbaca Jelas' END,
  CASE x.t
    WHEN 'MANUAL_OPEN' THEN 'Palang keluar dibuka manual oleh petugas. Plat: ' || l.plate || '.'
    WHEN 'RFID_MISMATCH' THEN 'Plat ' || l.plate || ' terdeteksi, namun kartu RFID bukan milik pemilik terdaftar. Palang ditahan tertutup.'
    WHEN 'UNREGISTERED' THEN 'Plat ' || l.plate || COALESCE(' (Tap RFID: ' || r.uid || ')', '') || ' belum terdaftar.'
    WHEN 'RFID_TIMEOUT' THEN 'Plat ' || l.plate || ' terdeteksi, namun kartu RFID tidak di-tap sampai batas waktu. Palang tetap tertutup.'
    ELSE 'Plat ' || l.plate || ' terbaca dengan confidence rendah (' || ROUND(l.confidence) || chr(37) || ').' END,
  l.plate, r.uid, l.confidence
FROM vehicle_logs l
CROSS JOIN LATERAL (SELECT CASE
    WHEN l.method IN ('WEB_MANUAL', 'MANUAL') THEN 'MANUAL_OPEN'
    WHEN l.status = 'TIDAK COCOK' THEN 'RFID_MISMATCH'
    WHEN l.status = 'TIDAK TERDAFTAR' THEN 'UNREGISTERED'
    WHEN l.status = 'RFID TIMEOUT' THEN 'RFID_TIMEOUT'
    WHEN ROUND(l.confidence) < 80 THEN 'OCR_LOW'
  END AS t) x
CROSS JOIN LATERAL (SELECT NULLIF(TRIM(CASE
    WHEN LEFT(l.nim_nip, 5) = 'RFID:' THEN SUBSTRING(l.nim_nip FROM 6)
    WHEN LEFT(l.plate, 5) = 'RFID-' THEN SUBSTRING(l.plate FROM 6)
  END), '') AS uid) r
WHERE x.t IS NOT NULL {extra}
ON CONFLICT (log_uuid) DO NOTHING
"""


class LocalDBError(Exception):
    """Database lokal tidak dapat diakses (service PostgreSQL mati / belum dikonfigurasi)."""


def normalize_role(role) -> str:
    """Hanya dua role akun dashboard: ADMIN dan GUEST (nilai lain, mis. USER/SATPAM lama, dianggap GUEST).
    Supabase masih memakai USER (CHECK di sana) -> diterjemahkan GUEST saat ditarik."""
    return "ADMIN" if str(role or "").strip().upper() == "ADMIN" else "GUEST"


def normalize_plate(plate: str) -> str:
    """Normalisasi plat nomor: hilangkan spasi/simbol dan jadikan huruf kapital."""
    if not plate:
        return ""
    return "".join(c for c in plate if c.isalnum()).upper()


def clean_rfid(val) -> str:
    """Bersihkan nilai rfid_uid; kembalikan string kosong jika NULL / belum di-bind."""
    if val is None:
        return ""
    s = str(val).strip().upper()
    if s in ("", "NONE", "NULL", "PENDING", "-", "WAITING"):
        return ""
    return s


def password_matches(password: str, user: dict) -> bool:
    """Cocokkan password yang diketik dengan baris users: kolom `password` (teks biasa) jika terisi,
    selain itu `password_hash` format lama PBKDF2 (masa transisi)."""
    password = password or ""
    stored = user.get("password") or ""
    if stored:
        return hmac.compare_digest(password.encode(), stored.encode())
    return verify_password(password, user.get("password_hash") or "")


def verify_password(password: str, stored: str) -> bool:
    """Hash lama pbkdf2_sha256$iterasi$salt$digest (sebelum password disimpan teks biasa)."""
    try:
        _, iterations, salt, digest = stored.split("$")
        check = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations)).hex()
        return hmac.compare_digest(check, digest)
    except (ValueError, AttributeError):
        return False


class LocalDB:
    """Akses database lokal PostgreSQL dengan connection pool (aman dipakai banyak thread)."""

    def __init__(self, conninfo: str = None):
        self.pool = None
        self._schema_ready = False
        self._password_hash_present = True   # diperiksa ulang oleh _finish_password_migration()

        if not HAS_PSYCOPG:
            print("[ERROR] Driver PostgreSQL belum terpasang (pip install -r requirements.txt).")
            return

        conninfo = conninfo or getattr(config, 'LOCAL_DB_URL', '')
        # Pool tetap mencoba menyambung di background bila PostgreSQL belum menyala
        # Zona waktu sesi diset Asia/Jakarta (+07) agar seragam dengan Supabase
        self.pool = ConnectionPool(
            conninfo,
            min_size=1,
            max_size=6,
            timeout=3,
            open=True,
            check=ConnectionPool.check_connection,
            kwargs={"row_factory": dict_row, "autocommit": True, "options": "-c TimeZone=Asia/Jakarta"},
        )
        try:
            self._ensure_schema()
            print("[OK] Database lokal PostgreSQL terhubung.")
        except LocalDBError as e:
            print(f"[WARN] Database lokal belum dapat diakses: {e}")

    # ── Koneksi ────────────────────────────────────
    def _ensure_schema(self):
        if self._schema_ready:
            return
        with open(SCHEMA_FILE, encoding="utf-8") as f:
            schema_sql = f.read()
        try:
            with self.pool.connection() as conn:
                conn.execute(schema_sql)
                self._finish_password_migration(conn=conn, startup=True)
                # Log lama yang memicu peringatan dicatat ke security_alerts (idempoten).
                # Gagal di sini tidak boleh membuat database dianggap offline (gerbang tetap jalan).
                try:
                    added = self.refresh_security_alerts(conn=conn)
                    if added:
                        print(f"[OK] {added} Security Notification dari log lama dicatat ke tabel security_alerts.")
                except Exception as e:
                    print(f"[WARN] Gagal mencatat Security Notification dari log lama: {_first_line(e)}")
        except Exception as e:
            raise LocalDBError(_first_line(e))
        self._schema_ready = True

    def _finish_password_migration(self, conn=None, startup=False):
        """Hapus kolom password_hash jika semua akun sudah punya password teks biasa (lihat PASSWORD_MIGRATION_SQL)."""
        if not self._password_hash_present:
            return
        def run(c):
            had_hash = c.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                "AND table_name = 'users' AND column_name = 'password_hash'").fetchone() is not None
            c.execute(PASSWORD_MIGRATION_SQL)
            pending = c.execute(
                "SELECT email FROM users WHERE COALESCE(password, '') = '' ORDER BY email").fetchall()
            self._password_hash_present = bool(pending)
            if pending and startup:
                print(f"[WARN] {len(pending)} akun belum punya password teks biasa (masih hash lama): "
                      f"{', '.join(r['email'] for r in pending)}. Akun ini otomatis dikonversi saat login "
                      f"berhasil, atau isi kolom password di pgAdmin. Kolom password_hash dihapus setelah semua terisi.")
            elif had_hash and not pending:
                print("[OK] Semua akun memakai password teks biasa: kolom users.password_hash dihapus.")
        if conn is not None:
            run(conn)
        else:
            with self.pool.connection() as c:
                run(c)

    def _query(self, sql, params=(), one=False):
        if self.pool is None:
            raise LocalDBError("driver PostgreSQL tidak tersedia")
        self._ensure_schema()
        try:
            with self.pool.connection() as conn:
                # Tanpa parameter: karakter '%' di SQL (misal LIKE 'a%') tidak dianggap placeholder
                cur = conn.execute(sql, params or None)
                if cur.description is None:
                    return None
                return cur.fetchone() if one else cur.fetchall()
        except CONNECTION_ERRORS as e:
            raise LocalDBError(_first_line(e))

    @property
    def available(self) -> bool:
        try:
            self._query("SELECT 1", one=True)
            return True
        except Exception:
            return False

    def close(self):
        if self.pool is not None:
            self.pool.close()

    # ── Kendaraan Terdaftar ────────────────────────
    def find_vehicle_by_plate(self, plate: str):
        return self._query(
            "SELECT * FROM registered_vehicles WHERE plate_norm = %s AND NOT deleted",
            (normalize_plate(plate),), one=True)

    def find_vehicle_by_rfid(self, rfid_uid: str):
        return self._query(
            "SELECT * FROM registered_vehicles WHERE rfid_uid = %s AND NOT deleted",
            (clean_rfid(rfid_uid),), one=True)

    def list_vehicles(self, include_deleted=False):
        where = "" if include_deleted else "WHERE NOT deleted"
        return self._query(f"SELECT * FROM registered_vehicles {where} ORDER BY id DESC")

    def save_vehicle(self, data: dict, vehicle_id=None) -> dict:
        """
        Tambah / ubah kendaraan dari gerbang atau dashboard lokal (ditandai dirty untuk dikirim ke Supabase).
        Plat yang pernah dihapus lokal (belum terkirim) dihidupkan kembali agar tidak bentrok UNIQUE.
        """
        values = {k: data.get(k) for k in VEHICLE_FIELDS}
        values["rfid_uid"] = clean_rfid(values["rfid_uid"]) or None
        values["nim_nip"] = values["nim_nip"] or None

        if vehicle_id is None:
            existing = self._query(
                "SELECT id FROM registered_vehicles WHERE plate_norm = %s",
                (normalize_plate(values["plate"]),), one=True)
            vehicle_id = existing["id"] if existing else None

        if vehicle_id is not None:
            row = self._query(
                """UPDATE registered_vehicles
                   SET plate = %(plate)s, owner = %(owner)s, category = %(category)s, nim_nip = %(nim_nip)s,
                       rfid_uid = %(rfid_uid)s, updated_at = NOW(), dirty = TRUE, deleted = FALSE
                   WHERE id = %(id)s RETURNING *""",
                {**values, "id": vehicle_id}, one=True)
            if row:
                return row
        return self._query(
            """INSERT INTO registered_vehicles (plate, owner, category, nim_nip, rfid_uid, dirty)
               VALUES (%(plate)s, %(owner)s, %(category)s, %(nim_nip)s, %(rfid_uid)s, TRUE) RETURNING *""",
            values, one=True)

    def register_vehicle(self, values: dict):
        """Pendaftaran portal publik /register: hanya plat BARU (atau yang sudah dihapus lokal).
        Atomik (ON CONFLICT), jadi dua pendaftaran plat sama bersamaan tidak saling menimpa.
        Mengembalikan baris baru, atau None jika plat sudah terdaftar."""
        return self._query(
            """INSERT INTO registered_vehicles (plate, owner, category, nim_nip, rfid_uid, dirty)
               VALUES (%(plate)s, %(owner)s, %(category)s, %(nim_nip)s, NULL, TRUE)
               ON CONFLICT (plate_norm) DO UPDATE
                   SET plate = EXCLUDED.plate, owner = EXCLUDED.owner, category = EXCLUDED.category,
                       nim_nip = EXCLUDED.nim_nip, rfid_uid = NULL, updated_at = NOW(), dirty = TRUE, deleted = FALSE
                   WHERE registered_vehicles.deleted
               RETURNING *""",
            values, one=True)

    def find_vehicle_by_nim(self, nim_nip: str):
        """Kendaraan terbaru milik NIM/NIP (tanpa beda huruf besar/kecil & spasi)."""
        return self._query(
            """SELECT * FROM registered_vehicles
               WHERE LOWER(TRIM(nim_nip)) = LOWER(TRIM(%s)) AND NOT deleted ORDER BY id DESC LIMIT 1""",
            (nim_nip,), one=True)

    def bind_rfid(self, vehicle_id, rfid_uid: str):
        return self._query(
            """UPDATE registered_vehicles SET rfid_uid = %s, updated_at = NOW(), dirty = TRUE
               WHERE id = %s RETURNING *""",
            (clean_rfid(rfid_uid), vehicle_id), one=True)

    def mark_vehicle_deleted(self, vehicle_id) -> bool:
        # rfid_uid dilepas agar kartu dapat langsung dipakai kendaraan lain
        row = self._query(
            """UPDATE registered_vehicles SET deleted = TRUE, dirty = TRUE, rfid_uid = NULL, updated_at = NOW()
               WHERE id = %s RETURNING id""",
            (vehicle_id,), one=True)
        return row is not None

    # ── Sinkronisasi Kendaraan (dipakai sync_worker.py) ──
    def dirty_vehicles(self):
        return self._query("SELECT * FROM registered_vehicles WHERE dirty ORDER BY id")

    def mark_vehicle_synced(self, vehicle_id, remote_id=None):
        self._query(
            "UPDATE registered_vehicles SET dirty = FALSE, remote_id = COALESCE(%s, remote_id) WHERE id = %s",
            (remote_id, vehicle_id))

    def purge_vehicle(self, vehicle_id):
        self._query("DELETE FROM registered_vehicles WHERE id = %s", (vehicle_id,))

    def apply_remote_vehicles(self, remote_rows: list) -> dict:
        """
        Samakan data lokal dengan daftar kendaraan Supabase.
        - Baris lokal yang belum terkirim (dirty) tidak ditimpa, kecuali versi Supabase lebih baru.
        - Baris yang sudah dihapus di Supabase ikut dihapus di lokal.
        """
        stats = {"inserted": 0, "updated": 0, "deleted": 0, "skipped": 0}
        local_rows = self.list_vehicles(include_deleted=True)
        by_remote = {r["remote_id"]: r for r in local_rows if r["remote_id"] is not None}
        by_plate = {r["plate_norm"]: r for r in local_rows}
        remote_ids = set()

        for rv in remote_rows:
            remote_ids.add(rv["id"])
            local = by_remote.get(rv["id"]) or by_plate.get(normalize_plate(rv.get("plate", "")))
            values = {k: rv.get(k) for k in VEHICLE_FIELDS}
            values["rfid_uid"] = clean_rfid(values["rfid_uid"]) or None
            remote_updated = _parse_ts(rv.get("updated_at")) or _parse_ts(rv.get("created_at"))

            try:
                if local is None:
                    self._query(
                        """INSERT INTO registered_vehicles
                           (remote_id, plate, owner, category, nim_nip, rfid_uid, created_at, updated_at)
                           VALUES (%(remote_id)s, %(plate)s, %(owner)s, %(category)s, %(nim_nip)s, %(rfid_uid)s,
                                   COALESCE(%(created_at)s, NOW()), COALESCE(%(updated_at)s, NOW()))""",
                        {**values, "remote_id": rv["id"], "created_at": _parse_ts(rv.get("created_at")),
                         "updated_at": remote_updated})
                    stats["inserted"] += 1
                    continue

                remote_is_newer = rv.get("updated_at") is not None and remote_updated and remote_updated > local["updated_at"]
                if local["dirty"] and not remote_is_newer:
                    stats["skipped"] += 1  # Perubahan lokal menang, akan dikirim pada putaran berikutnya
                    continue

                changed = any((local.get(k) or None) != (values[k] or None) for k in VEHICLE_FIELDS) \
                    or local["remote_id"] != rv["id"] or local["deleted"] or local["dirty"]
                if changed:
                    self._query(
                        """UPDATE registered_vehicles
                           SET remote_id = %(remote_id)s, plate = %(plate)s, owner = %(owner)s, category = %(category)s,
                               nim_nip = %(nim_nip)s, rfid_uid = %(rfid_uid)s, updated_at = COALESCE(%(updated_at)s, NOW()),
                               dirty = FALSE, deleted = FALSE
                           WHERE id = %(id)s""",
                        {**values, "remote_id": rv["id"], "updated_at": remote_updated, "id": local["id"]})
                    stats["updated"] += 1
            except Exception as e:
                if isinstance(e, LocalDBError):
                    raise
                stats["skipped"] += 1
                print(f"  [SYNC WARN] Kendaraan '{rv.get('plate')}' dari Supabase tidak dapat disimpan lokal: "
                      f"{_first_line(e)}")

        for local in local_rows:
            if local["remote_id"] is not None and local["remote_id"] not in remote_ids and not local["dirty"]:
                self.purge_vehicle(local["id"])
                stats["deleted"] += 1
        return stats

    # ── Log Kendaraan ──────────────────────────────
    def insert_log(self, payload: dict) -> dict:
        values = {k: payload.get(k) for k in LOG_FIELDS}
        values["region"] = values["region"] or "id"
        values["client_uuid"] = str(uuid.uuid4())
        row = self._query(
            """INSERT INTO vehicle_logs (client_uuid, plate, name, category, nim_nip, status, method, direction, confidence, region)
               VALUES (%(client_uuid)s, %(plate)s, %(name)s, %(category)s, %(nim_nip)s, %(status)s, %(method)s,
                       %(direction)s, %(confidence)s, %(region)s) RETURNING *""",
            values, one=True)
        if row:
            try:
                self.refresh_security_alerts(log_id=row["id"])  # dicatat ke security_alerts jika memicu peringatan
            except Exception as e:  # log kendaraan tetap tersimpan walau pencatatan notifikasi gagal
                print(f"[WARN] Gagal mencatat Security Notification untuk log #{row['id']}: {_first_line(e)}")
        return row

    def list_logs(self, limit=150):
        return self._query("SELECT * FROM vehicle_logs ORDER BY created_at DESC, id DESC LIMIT %s", (int(limit),))

    def list_out_times(self, since, until, limit=50000):
        """Waktu (created_at) semua kendaraan keluar dalam rentang [since, until) — untuk grafik Trendline."""
        rows = self._query(
            "SELECT created_at FROM vehicle_logs WHERE created_at >= %s AND created_at < %s "
            "AND direction <> 'IN' AND status <> ALL(%s) ORDER BY created_at LIMIT %s",
            (since, until, list(GATE_EVENT_STATUSES), int(limit)))
        return [r["created_at"] for r in rows]

    def pending_logs(self, limit=100):
        return self._query("SELECT * FROM vehicle_logs WHERE NOT synced ORDER BY id LIMIT %s", (int(limit),))

    def count_pending_logs(self) -> int:
        return self._query("SELECT COUNT(*) AS n FROM vehicle_logs WHERE NOT synced", one=True)["n"]

    # ── Security Notification (tabel security_alerts) ──
    # Isi notifikasi dibuat dari vehicle_logs (aturan sama dengan alertFromLog() di dashboard).
    def refresh_security_alerts(self, log_id=None, conn=None) -> int:
        """Catat notifikasi untuk log yang memicu peringatan (semua log, atau satu log_id). Idempoten."""
        sql = SECURITY_ALERTS_FROM_LOGS_SQL.format(extra="AND l.id = %s" if log_id is not None else "")
        params = (int(log_id),) if log_id is not None else None
        if conn is not None:
            return conn.execute(sql, params).rowcount
        self._query(sql, params)
        return 0

    def pending_security_alerts(self, limit=100):
        """Notifikasi yang belum terkirim ke Supabase."""
        return self._query("SELECT * FROM security_alerts WHERE NOT synced ORDER BY created_at LIMIT %s", (int(limit),))

    def mark_security_alerts_synced(self, log_uuids: list):
        if log_uuids:
            self._query("UPDATE security_alerts SET synced = TRUE WHERE log_uuid = ANY(%s::uuid[])",
                        ([str(u) for u in log_uuids],))

    def mark_logs_synced(self, log_ids: list):
        if log_ids:
            self._query("UPDATE vehicle_logs SET synced = TRUE WHERE id = ANY(%s)", (list(log_ids),))

    # ── Akun Petugas & Sesi Login ──────────────────
    def apply_remote_users(self, remote_users: list) -> int:
        """Salin akun dari Supabase (password teks biasa); baris hanya ditulis ulang jika ada yang berubah."""
        if not remote_users:
            # Daftar kosong biasanya karena RLS/policy SELECT tabel users di Supabase, bukan karena
            # semua akun dihapus: jangan kosongkan akun lokal (dashboard tidak bisa login sama sekali).
            print("  [SYNC WARN] Supabase mengembalikan 0 akun users (cek RLS policy SELECT). Akun lokal dipertahankan.")
            return 0
        local = {u["email"].strip().lower(): u for u in self._query("SELECT * FROM users")}
        seen = set()
        for ru in remote_users:
            email = (ru.get("email") or "").strip().lower()
            if not email or not ru.get("password"):
                continue
            seen.add(email)
            current = local.get(email)
            role = normalize_role(ru.get("role"))
            if (current is not None and current["password"] == ru["password"]
                    and current["name"] == ru.get("name") and current["role"] == role
                    and not current["local_only"]):
                continue
            self._query(
                """INSERT INTO users (remote_id, name, email, password, role, local_only, updated_at)
                   VALUES (%s, %s, %s, %s, %s, FALSE, NOW())
                   ON CONFLICT (email) DO UPDATE SET remote_id = EXCLUDED.remote_id, name = EXCLUDED.name,
                       password = EXCLUDED.password, role = EXCLUDED.role,
                       local_only = FALSE, updated_at = NOW()""",
                (ru.get("id"), ru.get("name") or email, email, ru["password"], role))
        for email in set(local) - seen:
            if not local[email]["local_only"]:   # akun lokal (--local) tidak ikut dihapus
                self._query("DELETE FROM users WHERE id = %s", (local[email]["id"],))
        self._finish_password_migration()
        return len(seen)

    # ── Akun lokal (dibuat langsung di Mini PC, tidak dari Supabase) ──
    def list_users(self):
        return self._query("SELECT id, name, email, role, local_only, updated_at FROM users ORDER BY id")

    def add_local_user(self, name: str, email: str, password: str, role: str) -> bool:
        """Tambah/ubah akun langsung di PostgreSQL lokal. False jika email milik akun dari Supabase."""
        email = (email or "").strip().lower()
        row = self._query(
            """INSERT INTO users (name, email, password, role, local_only, updated_at)
               VALUES (%s, %s, %s, %s, TRUE, NOW())
               ON CONFLICT (email) DO UPDATE SET name = EXCLUDED.name, password = EXCLUDED.password,
                   role = EXCLUDED.role, updated_at = NOW()
               WHERE users.local_only
               RETURNING id""",
            (name, email, password, normalize_role(role)), one=True)
        return row is not None

    def delete_local_user(self, email: str) -> bool:
        """Hapus akun lokal (beserta sesinya). Akun dari Supabase tidak bisa dihapus di sini."""
        row = self._query("DELETE FROM users WHERE email = %s AND local_only RETURNING id",
                          ((email or "").strip().lower(),), one=True)
        return row is not None

    def count_users(self) -> int:
        return self._query("SELECT COUNT(*) AS n FROM users", one=True)["n"]

    def authenticate(self, email: str, password: str):
        """Login dashboard. Email dicocokkan tanpa beda huruf besar/kecil & spasi (akun hasil INSERT pgAdmin);
        password harus sama persis. Hash lama yang cocok langsung diganti teks biasa."""
        email = (email or "").strip().lower()
        if not email or not password:
            return None
        user = self._query("SELECT * FROM users WHERE LOWER(TRIM(email)) = %s ORDER BY id LIMIT 1",
                           (email,), one=True)
        if not user or not password_matches(password, user):
            return None
        if not user["password"]:   # masih hash lama -> simpan sebagai teks biasa
            self._query("UPDATE users SET password = %s WHERE id = %s", (password, user["id"]))
            self._finish_password_migration()
        user["role"] = normalize_role(user["role"])
        return user

    def create_session(self, email: str, hours=12) -> str:
        token = secrets.token_hex(32)
        self._query("DELETE FROM sessions WHERE expires_at < NOW()")
        self._query("INSERT INTO sessions (token, user_email, expires_at) VALUES (%s, %s, %s)",
                    (token, email, datetime.now(timezone.utc) + timedelta(hours=hours)))
        return token

    def get_session_user(self, token: str):
        if not token:
            return None
        user = self._query(
            """SELECT u.name, u.email, u.role FROM sessions s JOIN users u ON u.email = s.user_email
               WHERE s.token = %s AND s.expires_at > NOW()""",
            (token,), one=True)
        if user:
            user["role"] = normalize_role(user["role"])   # role diketik manual di pgAdmin (mis. 'admin ')
        return user

    def delete_session(self, token: str):
        self._query("DELETE FROM sessions WHERE token = %s", (token,))


def _first_line(exc) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else exc.__class__.__name__


def _parse_ts(value):
    """Ubah timestamp ISO dari Supabase menjadi datetime (timezone-aware)."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
