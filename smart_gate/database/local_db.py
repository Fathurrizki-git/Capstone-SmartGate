"""
Database Lokal PostgreSQL (Mini PC Gerbang Keluar)

Satu-satunya database sistem: verifikasi plat + RFID, log, akun & sesi dashboard, portal /register.
Gerbang tetap berfungsi tanpa internet. Dikelola langsung lewat pgAdmin, dibackup harian
oleh scripts/backup_db.py.

Tabel dibuat otomatis dari local_schema.sql saat pertama kali terhubung.
"""

import os
import uuid
import hmac
import secrets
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
VEHICLE_FIELDS = ("plate", "owner", "category", "vehicle_type", "nim_nip", "rfid_uid")
LOG_FIELDS = ("plate", "name", "category", "nim_nip", "status", "method", "direction", "confidence", "region", "rfid_uid")
# Status log yang dihitung kendaraan keluar di Trendline: hanya palang yang benar-benar terbuka
# (TERDAFTAR = plat + RFID cocok, MANUAL = buka manual). TIDAK COCOK / TIDAK TERDAFTAR / RFID TIMEOUT tidak dihitung.
OUT_STATUSES = ("TERDAFTAR", "MANUAL")
# Metode log buka palang manual (push button & dashboard) — halaman Manual Open Log
MANUAL_METHODS = ("MANUAL", "WEB_MANUAL")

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
    """Hanya dua role akun dashboard: ADMIN dan GUEST (nilai lain, mis. USER/SATPAM lama, dianggap GUEST)."""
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
    """Password diketik == kolom users.password (teks biasa), dibandingkan waktu-konstan."""
    return hmac.compare_digest((password or "").encode(), (user.get("password") or "").encode())


class LocalDB:
    """Akses database lokal PostgreSQL dengan connection pool (aman dipakai banyak thread)."""

    def __init__(self, conninfo: str = None):
        self.pool = None
        self._schema_ready = False

        if not HAS_PSYCOPG:
            print("[ERROR] Driver PostgreSQL belum terpasang (pip install -r requirements.txt).")
            return

        conninfo = conninfo or getattr(config, 'LOCAL_DB_URL', '')
        # Pool tetap mencoba menyambung di background bila PostgreSQL belum menyala
        # Zona waktu sesi diset Asia/Jakarta (+07): created_at tampil dalam WIB di pgAdmin & dashboard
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
                conn.execute(schema_sql)   # satu string = satu transaksi (gagal -> tidak ada yang berubah)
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
            "SELECT * FROM registered_vehicles WHERE plate_norm = %s",
            (normalize_plate(plate),), one=True)

    def list_vehicles_by_rfid(self, rfid_uid: str):
        """Semua kendaraan yang memakai kartu ini (satu kartu boleh untuk beberapa plat milik NIM/NIP yang sama)."""
        return self._query(
            "SELECT * FROM registered_vehicles WHERE rfid_uid = %s ORDER BY id",
            (clean_rfid(rfid_uid),))

    def list_vehicles(self):
        return self._query("SELECT * FROM registered_vehicles ORDER BY id DESC")

    def save_vehicle(self, data: dict, vehicle_id=None) -> dict:
        """
        Tambah / ubah kendaraan dari dashboard ADMIN atau Quick Registration.
        Tanpa vehicle_id: plat yang sudah ada diperbarui (bukan ditolak), plat baru ditambahkan.
        """
        values = {k: data.get(k) for k in VEHICLE_FIELDS}
        values["rfid_uid"] = clean_rfid(values["rfid_uid"]) or None
        values["nim_nip"] = values["nim_nip"] or None
        values["vehicle_type"] = values["vehicle_type"] or None   # None saat ubah data = jenis lama dipertahankan

        if vehicle_id is None:
            existing = self._query(
                "SELECT id FROM registered_vehicles WHERE plate_norm = %s",
                (normalize_plate(values["plate"]),), one=True)
            vehicle_id = existing["id"] if existing else None

        if vehicle_id is not None:
            row = self._query(
                """UPDATE registered_vehicles
                   SET plate = %(plate)s, owner = %(owner)s, category = %(category)s, nim_nip = %(nim_nip)s,
                       vehicle_type = COALESCE(%(vehicle_type)s, vehicle_type),
                       rfid_uid = %(rfid_uid)s, updated_at = NOW()
                   WHERE id = %(id)s RETURNING *""",
                {**values, "id": vehicle_id}, one=True)
            if row:
                return row
        return self._query(
            """INSERT INTO registered_vehicles (plate, owner, category, vehicle_type, nim_nip, rfid_uid)
               VALUES (%(plate)s, %(owner)s, %(category)s, %(vehicle_type)s, %(nim_nip)s, %(rfid_uid)s) RETURNING *""",
            values, one=True)

    def register_vehicle(self, values: dict):
        """Pendaftaran portal publik /register: hanya plat BARU.
        Atomik (ON CONFLICT DO NOTHING), jadi dua pendaftaran plat sama bersamaan tidak saling menimpa.
        Mengembalikan baris baru, atau None jika plat sudah terdaftar."""
        return self._query(
            """INSERT INTO registered_vehicles (plate, owner, category, vehicle_type, nim_nip, rfid_uid)
               VALUES (%(plate)s, %(owner)s, %(category)s, %(vehicle_type)s, %(nim_nip)s, NULL)
               ON CONFLICT (plate_norm) DO NOTHING
               RETURNING *""",
            values, one=True)

    def find_vehicle_by_nim(self, nim_nip: str):
        """Kendaraan terbaru milik NIM/NIP (tanpa beda huruf besar/kecil & spasi)."""
        return self._query(
            """SELECT * FROM registered_vehicles
               WHERE LOWER(TRIM(nim_nip)) = LOWER(TRIM(%s)) ORDER BY id DESC LIMIT 1""",
            (nim_nip,), one=True)

    def bind_rfid(self, vehicle_id, rfid_uid: str):
        return self._query(
            """UPDATE registered_vehicles SET rfid_uid = %s, updated_at = NOW()
               WHERE id = %s RETURNING *""",
            (clean_rfid(rfid_uid), vehicle_id), one=True)

    def delete_vehicle(self, vehicle_id) -> bool:
        """Hapus permanen (kartu RFID-nya otomatis bebas dipakai kendaraan lain)."""
        row = self._query("DELETE FROM registered_vehicles WHERE id = %s RETURNING id", (vehicle_id,), one=True)
        return row is not None

    # ── Log Kendaraan ──────────────────────────────
    def insert_log(self, payload: dict) -> dict:
        values = {k: payload.get(k) for k in LOG_FIELDS}
        values["region"] = values["region"] or "id"
        values["client_uuid"] = str(uuid.uuid4())
        row = self._query(
            """INSERT INTO vehicle_logs (client_uuid, plate, name, category, nim_nip, status, method, direction, confidence,
                                         region, rfid_uid)
               VALUES (%(client_uuid)s, %(plate)s, %(name)s, %(category)s, %(nim_nip)s, %(status)s, %(method)s,
                       %(direction)s, %(confidence)s, %(region)s, %(rfid_uid)s) RETURNING *""",
            values, one=True)
        if row:
            try:
                self.refresh_security_alerts(log_id=row["id"])  # dicatat ke security_alerts jika memicu peringatan
            except Exception as e:  # log kendaraan tetap tersimpan walau pencatatan notifikasi gagal
                print(f"[WARN] Gagal mencatat Security Notification untuk log #{row['id']}: {_first_line(e)}")
        return row

    def list_logs(self, limit=150):
        return self._query("SELECT * FROM vehicle_logs ORDER BY created_at DESC, id DESC LIMIT %s", (int(limit),))

    def list_logs_by_type(self, manual: bool, limit: int):
        """Log terbaru satu jenis: buka palang manual (MANUAL_METHODS) atau log kendaraan — untuk mode "Semua" Vehicle Log."""
        return self._query(
            "SELECT * FROM vehicle_logs WHERE (COALESCE(method, '') = ANY(%s)) = %s "
            "ORDER BY created_at DESC, id DESC LIMIT %s", (list(MANUAL_METHODS), bool(manual), int(limit)))

    def list_logs_range(self, since, until, limit=5000):
        """Semua log dalam rentang [since, until), terbaru dulu — untuk pemilih tanggal/jam Vehicle Log."""
        return self._query(
            "SELECT * FROM vehicle_logs WHERE created_at >= %s AND created_at < %s "
            "ORDER BY created_at DESC, id DESC LIMIT %s", (since, until, int(limit)))

    def list_out_times(self, since, until, limit=50000):
        """Waktu (created_at) kendaraan keluar (OUT_STATUSES) dalam rentang [since, until) — untuk grafik Trendline."""
        rows = self._query(
            "SELECT created_at FROM vehicle_logs WHERE created_at >= %s AND created_at < %s "
            "AND direction <> 'IN' AND status = ANY(%s) ORDER BY created_at LIMIT %s",
            (since, until, list(OUT_STATUSES), int(limit)))
        return [r["created_at"] for r in rows]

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

    # ── Akun Petugas & Sesi Login ──────────────────
    def list_users(self):
        return self._query("SELECT id, name, email, role, updated_at FROM users ORDER BY id")

    def add_user(self, name: str, email: str, password: str, role: str) -> bool:
        """Tambah akun, atau ubah nama/password/role jika email sudah ada. True = tersimpan."""
        email = (email or "").strip().lower()
        row = self._query(
            """INSERT INTO users (name, email, password, role, updated_at)
               VALUES (%s, %s, %s, %s, NOW())
               ON CONFLICT (email) DO UPDATE SET name = EXCLUDED.name, password = EXCLUDED.password,
                   role = EXCLUDED.role, updated_at = NOW()
               RETURNING id""",
            (name, email, password, normalize_role(role)), one=True)
        return row is not None

    def delete_user(self, email: str) -> bool:
        """Hapus akun (sesi login-nya ikut terhapus)."""
        row = self._query("DELETE FROM users WHERE LOWER(TRIM(email)) = %s RETURNING id",
                          ((email or "").strip().lower(),), one=True)
        return row is not None

    def count_users(self) -> int:
        return self._query("SELECT COUNT(*) AS n FROM users", one=True)["n"]

    def authenticate(self, email: str, password: str):
        """Login dashboard. Email dicocokkan tanpa beda huruf besar/kecil & spasi (akun hasil INSERT pgAdmin);
        password harus sama persis."""
        email = (email or "").strip().lower()
        if not email or not password:
            return None
        user = self._query("SELECT * FROM users WHERE LOWER(TRIM(email)) = %s ORDER BY id LIMIT 1",
                           (email,), one=True)
        if not user or not password_matches(password, user):
            return None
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

