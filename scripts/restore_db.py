"""
Restore Database Lokal PostgreSQL dari backup pg_dump (hasil scripts/backup_db.py)

    sudo systemctl stop smartgate                        # WAJIB: hentikan gerbang dulu
    python scripts/restore_db.py --list                  # lihat backup yang tersedia
    python scripts/restore_db.py latest                  # pulihkan backup terbaru (minta konfirmasi)
    python scripts/restore_db.py backups/db/smart_gate_20261213_020000.dump --yes
    sudo systemctl start smartgate

Langkah:
1. Periksa file backup (pg_restore --list).
2. Tolak jika masih ada koneksi lain ke database (main.py/pgAdmin), kecuali --force.
3. Backup pengaman isi database SEKARANG (smart_gate_pre_restore_*.dump), kecuali --no-safety-backup,
   supaya restore yang salah pilih file masih bisa dibatalkan.
4. pg_restore --clean --if-exists --single-transaction: tabel diganti isi backup dalam SATU transaksi;
   jika ada error di tengah jalan, semua dibatalkan dan database tetap seperti sebelum restore.

Data yang dibuat setelah waktu backup (log, kendaraan baru) akan HILANG dari database lokal.
"""

import os
import sys
import argparse
import subprocess

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg
import config
from scripts.backup_db import (backup_dir, create_backup, find_pg_tool, list_backups,
                               pg_env, print_list, verify_dump)


def resolve_file(arg: str, directory: str) -> str:
    if arg == "latest":
        backups = [b for b in list_backups(directory) if "_pre_restore_" not in b[1]]
        if not backups:
            print(f"[ERROR] Tidak ada backup di {directory}")
            sys.exit(1)
        return backups[-1][1]
    for cand in (arg, os.path.join(directory, arg)):
        if os.path.isfile(cand):
            return os.path.abspath(cand)
    print(f"[ERROR] File backup tidak ditemukan: {arg}")
    sys.exit(1)


def other_connections(db_url: str) -> list:
    """Koneksi lain ke database yang sama (main.py, pgAdmin, psql) selain skrip ini."""
    with psycopg.connect(db_url, connect_timeout=10) as conn:
        return conn.execute(
            "SELECT pid, usename, COALESCE(NULLIF(application_name, ''), '-'), "
            "       COALESCE(client_addr::text, 'lokal'), state "
            "FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"
        ).fetchall()


def table_counts(db_url: str) -> dict:
    out = {}
    with psycopg.connect(db_url, connect_timeout=10) as conn:
        for t in ("registered_vehicles", "vehicle_logs", "users", "security_alerts"):
            try:
                out[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except psycopg.Error:
                conn.rollback()
                out[t] = "-"
    return out


def main():
    parser = argparse.ArgumentParser(description="Restore database lokal dari backup pg_dump")
    parser.add_argument("file", nargs="?", help="Path file .dump, nama file di folder backup, atau 'latest'")
    parser.add_argument("--dir", help="Folder backup (default config.BACKUP_DIR)")
    parser.add_argument("--db-url", default=config.LOCAL_DB_URL, help="Database tujuan (default config.LOCAL_DB_URL)")
    parser.add_argument("--list", action="store_true", help="Tampilkan daftar backup saja")
    parser.add_argument("--yes", action="store_true", help="Tanpa konfirmasi")
    parser.add_argument("--force", action="store_true", help="Tetap restore walau ada koneksi lain ke database")
    parser.add_argument("--no-safety-backup", action="store_true", help="Lewati backup pengaman sebelum restore")
    args = parser.parse_args()

    directory = backup_dir(args.dir)
    if args.list or not args.file:
        print_list(directory)
        if not args.file and not args.list:
            print("\nPakai: python scripts/restore_db.py <file|latest>")
        return

    path = resolve_file(args.file, directory)
    env = pg_env(args.db_url)
    target = f"'{env['PGDATABASE']}' di {env['PGHOST']}:{env['PGPORT']}"
    print(f"[RESTORE] File  : {path}")
    print(f"[RESTORE] Tujuan: database {target}")

    if not verify_dump(path):
        sys.exit(1)

    try:
        conns = other_connections(args.db_url)
        before = table_counts(args.db_url)
    except psycopg.OperationalError as e:
        print(f"[ERROR] Tidak bisa terhubung ke database tujuan: {str(e).strip()}")
        sys.exit(1)

    if conns:
        print(f"[WARN] Ada {len(conns)} koneksi lain ke database:")
        for pid, user, app, addr, state in conns:
            print(f"         pid {pid}  user={user}  aplikasi={app}  dari={addr}  status={state}")
        if not args.force:
            print("[ERROR] Hentikan dulu gerbang (sudo systemctl stop smartgate) dan putuskan pgAdmin,")
            print("        atau jalankan ulang dengan --force.")
            sys.exit(1)

    print(f"[INFO] Isi sekarang: " + ", ".join(f"{k}={v}" for k, v in before.items()))
    if not args.yes:
        ans = input("Isi database tujuan akan DIGANTI isi backup. Lanjut? ketik 'ya': ").strip().lower()
        if ans != "ya":
            print("[BATAL] Restore dibatalkan.")
            return

    if not args.no_safety_backup:
        safety = create_backup(db_url=args.db_url, directory=directory, tag="pre_restore")
        if not safety:
            print("[ERROR] Backup pengaman gagal -> restore dibatalkan (pakai --no-safety-backup untuk melewati).")
            sys.exit(1)

    print("[RESTORE] Menjalankan pg_restore (satu transaksi) ...")
    res = subprocess.run(
        [find_pg_tool("pg_restore"), "--clean", "--if-exists", "--no-owner", "--no-privileges",
         "--single-transaction", "--exit-on-error", "--no-password",
         "--dbname", env["PGDATABASE"], path],
        env=env, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"[ERROR] pg_restore gagal (kode {res.returncode}), database TIDAK berubah:")
        print("        " + res.stderr.strip().replace("\n", "\n        "))
        sys.exit(1)

    after = table_counts(args.db_url)
    print(f"[OK] Restore selesai. Isi sekarang: " + ", ".join(f"{k}={v}" for k, v in after.items()))
    print("[INFO] Jalankan lagi gerbang: sudo systemctl start smartgate")


if __name__ == "__main__":
    main()
