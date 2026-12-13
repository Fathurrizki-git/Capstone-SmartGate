"""
Backup Database Lokal PostgreSQL (pg_dump) + rotasi N hari

    python scripts/backup_db.py              # buat backup baru, hapus backup lebih lama dari BACKUP_KEEP_DAYS
    python scripts/backup_db.py --list       # tampilkan daftar backup yang ada
    python scripts/backup_db.py --keep-days 30 --dir /media/usb/smartgate

Dijalankan otomatis tiap hari oleh systemd timer di Mini PC (scripts/systemd/smartgate-backup.timer).
Format: pg_dump custom (-Fc, terkompresi) -> dipulihkan dengan scripts/restore_db.py atau pgAdmin (Restore...).

Nama file: smart_gate_YYYYMMDD_HHMMSS.dump di config.BACKUP_DIR (default backups/db, relatif ke folder proyek).
Backup ditulis ke .tmp lalu diganti nama setelah lolos pemeriksaan (pg_restore --list), jadi file .dump
yang ada selalu utuh. Rotasi hanya dijalankan setelah backup baru berhasil, dan backup terbaru tidak pernah dihapus.
Password database dikirim lewat variabel lingkungan PGPASSWORD (tidak terlihat di daftar proses).

Kode keluar: 0 = berhasil, 1 = gagal (systemd menandai service failed -> terlihat di `systemctl status`).
"""

import os
import re
import sys
import shutil
import argparse
import subprocess
from datetime import datetime, timedelta
from urllib.parse import urlparse, unquote

# Folder utama proyek ke path agar config & smart_gate dapat di-import
# (bisa dijalankan: python scripts/<nama>.py  atau  python -m scripts.<nama>)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from smart_gate import PROJECT_ROOT

BACKUP_PREFIX = "smart_gate_"
BACKUP_EXT = ".dump"
# smart_gate_20261213_020000.dump  /  smart_gate_pre_restore_20261213_101500.dump
NAME_RE = re.compile(r"^smart_gate_(?:(?P<tag>[a-z_]+)_)?(?P<ts>\d{8}_\d{6})\.dump$")


def backup_dir(override: str = None) -> str:
    path = override or getattr(config, "BACKUP_DIR", "backups/db")
    return os.path.normpath(path if os.path.isabs(path) else os.path.join(PROJECT_ROOT, path))


def find_pg_tool(name: str) -> str:
    """Cari pg_dump/pg_restore: config.PG_BIN_DIR (jika diisi) lalu PATH."""
    bin_dir = getattr(config, "PG_BIN_DIR", "") or ""
    if bin_dir:
        for cand in (name, name + ".exe"):
            full = os.path.join(bin_dir, cand)
            if os.path.isfile(full):
                return full
    found = shutil.which(name)
    if not found:
        print(f"[ERROR] '{name}' tidak ditemukan. Ubuntu: sudo apt install postgresql-client "
              f"(versinya harus >= versi server), atau isi config.PG_BIN_DIR.")
        sys.exit(1)
    return found


def pg_env(db_url: str) -> dict:
    """Variabel lingkungan libpq dari URL koneksi (password tidak masuk argumen perintah)."""
    url = urlparse(db_url)
    env = os.environ.copy()
    env.update({
        "PGHOST": url.hostname or "localhost",
        "PGPORT": str(url.port or 5432),
        "PGUSER": unquote(url.username or ""),
        "PGPASSWORD": unquote(url.password or ""),
        "PGDATABASE": url.path.lstrip("/"),
        "PGCONNECT_TIMEOUT": "10",
    })
    return env


def list_backups(directory: str) -> list:
    """[(datetime, path)] backup yang valid namanya, terlama -> terbaru."""
    if not os.path.isdir(directory):
        return []
    items = []
    for name in os.listdir(directory):
        m = NAME_RE.match(name)
        if m:
            ts = datetime.strptime(m.group("ts"), "%Y%m%d_%H%M%S")
            items.append((ts, os.path.join(directory, name)))
    return sorted(items)


def verify_dump(path: str) -> bool:
    """File dump terbaca utuh oleh pg_restore (daftar isi bisa dibaca + ada tabel inti)."""
    res = subprocess.run([find_pg_tool("pg_restore"), "--list", path],
                         capture_output=True, text=True)
    if res.returncode != 0:
        print(f"[ERROR] File backup tidak bisa dibaca pg_restore: {res.stderr.strip()}")
        return False
    missing = [t for t in ("registered_vehicles", "vehicle_logs", "users")
               if f"TABLE DATA public {t} " not in res.stdout]
    if missing:
        print(f"[ERROR] Isi tabel tidak ada di backup: {', '.join(missing)}")
        return False
    return True


def create_backup(db_url: str = None, directory: str = None, tag: str = "") -> str:
    """Jalankan pg_dump. Mengembalikan path file .dump, atau None jika gagal."""
    db_url = db_url or config.LOCAL_DB_URL
    directory = backup_dir(directory)
    os.makedirs(directory, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = f"{BACKUP_PREFIX}{tag + '_' if tag else ''}{stamp}{BACKUP_EXT}"
    final_path = os.path.join(directory, name)
    tmp_path = final_path + ".tmp"
    env = pg_env(db_url)

    print(f"[BACKUP] pg_dump database '{env['PGDATABASE']}' di {env['PGHOST']}:{env['PGPORT']} ...")
    res = subprocess.run(
        [find_pg_tool("pg_dump"), "--format=custom", "--compress=6", "--no-password",
         "--file", tmp_path],
        env=env, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"[ERROR] pg_dump gagal (kode {res.returncode}): {res.stderr.strip()}")
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        return None

    if not verify_dump(tmp_path):
        os.remove(tmp_path)
        return None

    os.replace(tmp_path, final_path)
    size_kb = os.path.getsize(final_path) / 1024
    print(f"[OK] Backup tersimpan: {final_path} ({size_kb:.1f} KB)")
    return final_path


def rotate(directory: str, keep_days: int):
    """Hapus backup lebih lama dari keep_days. Backup terbaru selalu disimpan. 0 = simpan selamanya."""
    if keep_days <= 0:
        return
    backups = list_backups(directory)
    cutoff = datetime.now() - timedelta(days=keep_days)
    for ts, path in backups[:-1]:          # [-1] = terbaru, tidak pernah dihapus
        if ts < cutoff:
            try:
                os.remove(path)
                print(f"[ROTASI] Dihapus (> {keep_days} hari): {os.path.basename(path)}")
            except OSError as e:
                print(f"[WARN] Gagal menghapus {path}: {e}")
    # Sisa file .tmp dari backup yang terputus (mis. listrik padam)
    for name in os.listdir(directory):
        if name.endswith(BACKUP_EXT + ".tmp"):
            full = os.path.join(directory, name)
            if datetime.fromtimestamp(os.path.getmtime(full)) < datetime.now() - timedelta(hours=1):
                os.remove(full)
                print(f"[ROTASI] Dihapus file sementara sisa: {name}")


def print_list(directory: str):
    backups = list_backups(directory)
    if not backups:
        print(f"[INFO] Belum ada backup di {directory}")
        return
    print(f"Backup di {directory}:")
    for ts, path in backups:
        print(f"  {ts:%Y-%m-%d %H:%M:%S}  {os.path.getsize(path) / 1024:9.1f} KB  {os.path.basename(path)}")


def main():
    parser = argparse.ArgumentParser(description="Backup database lokal PostgreSQL (pg_dump) + rotasi")
    parser.add_argument("--dir", help="Folder backup (default config.BACKUP_DIR)")
    parser.add_argument("--keep-days", type=int, default=getattr(config, "BACKUP_KEEP_DAYS", 14),
                        help="Simpan backup N hari terakhir (0 = simpan selamanya)")
    parser.add_argument("--list", action="store_true", help="Tampilkan daftar backup saja")
    args = parser.parse_args()

    directory = backup_dir(args.dir)
    if args.list:
        print_list(directory)
        return

    path = create_backup(directory=directory)
    if not path:
        sys.exit(1)
    rotate(directory, args.keep_days)


if __name__ == "__main__":
    main()
