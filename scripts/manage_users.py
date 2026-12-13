"""
Script CLI untuk mengelola akun dashboard (tabel users) di database lokal PostgreSQL Mini PC.
Password disimpan TEKS BIASA (sengaja, agar juga bisa dilihat/diubah langsung di pgAdmin).
Role: ADMIN (semua halaman) atau GUEST (Dashboard, Trendline, Vehicle Log, HMI). USER = nama lama GUEST.

Penggunaan:
    # Melihat daftar user:
    python scripts/manage_users.py --list

    # Menambah user secara interaktif:
    python scripts/manage_users.py --add

    # Menambah / mengubah user via argumen (email yang sudah ada: nama, password & role diperbarui):
    python scripts/manage_users.py --add --name "Ahmad" --email "ahmad@untirta.ac.id" --password "rahasia123" --role GUEST

    # Menghapus user berdasarkan email (sesi login-nya ikut terhapus):
    python scripts/manage_users.py --delete ahmad@untirta.ac.id

    # Sama saja lewat pgAdmin:
    #   INSERT INTO users (name, email, password) VALUES ('Petugas', 'petugas@untirta.ac.id', 'rahasia123');  -- role default GUEST

    # --local masih diterima (dulu = database lokal, bukan Supabase); sekarang tidak ada bedanya.
"""

import os
import sys
import argparse
# Folder utama proyek ke path agar config & smart_gate dapat di-import
# (bisa dijalankan: python scripts/<nama>.py  atau  python -m scripts.<nama>)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smart_gate.database.local_db import LocalDB

VALID_ROLES = ("ADMIN", "GUEST")   # USER (nama lama) diterima sebagai GUEST


def _role_input(role):
    role = str(role).strip().upper()
    return "GUEST" if role == "USER" else role


def _db() -> LocalDB:
    db = LocalDB()
    if not db.available:
        print("[ERROR] Database lokal tidak dapat diakses. Periksa service PostgreSQL & LOCAL_DB_URL di config.py.")
        sys.exit(1)
    return db


def list_users():
    users = _db().list_users()
    print("\n" + "=" * 70)
    print(f"  DAFTAR AKUN DASHBOARD ({len(users)} Akun)")
    print("=" * 70)
    print(f"{'ID':<5} | {'NAMA':<20} | {'EMAIL':<30} | ROLE")
    print("-" * 70)
    for u in users:
        print(f"{u['id']:<5} | {u['name'][:20]:<20} | {u['email'][:30]:<30} | {u['role']}")
    print("=" * 70 + "\n")


def add_user(name=None, email=None, password=None, role=None):
    if not name:
        print("\n=== TAMBAH AKUN DASHBOARD ===")
        name = input("Nama Lengkap: ").strip()
    if not email:
        email = input("Email: ").strip()
    if not password:
        password = input("Password: ").strip()
    if not role:
        print("Pilihan Role: [1] ADMIN (semua halaman)  [2] GUEST (Dashboard, Trendline, Vehicle Log, HMI)")
        pilihan = input("Pilih Role (1/2, default 2): ").strip()
        role = "ADMIN" if pilihan == "1" else "GUEST"
    role = _role_input(role)
    if role not in VALID_ROLES:
        print(f"[ERROR] Role harus salah satu dari: {', '.join(VALID_ROLES)}")
        return
    if not name or not email or not password:
        print("[ERROR] Nama, email, dan password wajib diisi!")
        return
    if _db().add_user(name, email, password, role):
        print(f"\n[SUKSES] Akun '{email.strip().lower()}' ({role}) tersimpan. Bisa langsung login.")


def delete_user(email):
    if not email:
        email = input("Email akun yang ingin dihapus: ").strip()
    if input(f"Yakin hapus akun '{email}'? (y/N): ").strip().lower() != 'y':
        print("Penghapusan dibatalkan.")
        return
    if _db().delete_user(email):
        print(f"\n[SUKSES] Akun '{email}' dihapus.")
    else:
        print(f"\n[GAGAL] Akun '{email}' tidak ditemukan.")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Pengelola Akun Dashboard ALPR FT Untirta (database lokal)")
    parser.add_argument('--list', action='store_true', help="Tampilkan daftar semua akun")
    parser.add_argument('--add', action='store_true', help="Tambah / ubah akun")
    parser.add_argument('--delete', type=str, nargs='?', const='', help="Hapus akun berdasarkan email")
    parser.add_argument('--name', type=str, help="Nama lengkap")
    parser.add_argument('--email', type=str, help="Email")
    parser.add_argument('--password', type=str, help="Password (disimpan teks biasa)")
    parser.add_argument('--role', type=str, help="Role: ADMIN atau GUEST (default GUEST)")
    parser.add_argument('--local', action='store_true', help=argparse.SUPPRESS)   # kompatibilitas perintah lama

    args = parser.parse_args()

    if args.list:
        list_users()
    elif args.add:
        add_user(args.name, args.email, args.password, args.role)
    elif args.delete is not None:
        delete_user(args.delete)
    else:
        print("\n=== PENGELOLA AKUN DASHBOARD — ALPR FT UNTIRTA ===")
        print("1. Lihat Daftar Akun (--list)")
        print("2. Tambah / Ubah Akun (--add)")
        print("3. Hapus Akun (--delete)")
        p = input("Pilih menu (1/2/3): ").strip()
        if p == '1':
            list_users()
        elif p == '2':
            add_user()
        elif p == '3':
            delete_user('')
        else:
            parser.print_help()
