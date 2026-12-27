"""
Script CLI untuk mengelola Kendaraan Terdaftar (Registered Vehicles) & Log Deteksi
di database lokal PostgreSQL Mini PC (config.LOCAL_DB_URL). Validasi sama dengan dashboard
(kategori, plat, kartu RFID tidak boleh dipakai kendaraan lain).

Penggunaan:
    # Melihat daftar kendaraan & kartu civitas yang terdaftar:
    python scripts/manage_vehicles.py --list

    # Menambah kendaraan secara interaktif:
    python scripts/manage_vehicles.py --add

    # Menambah kendaraan via argumen (plat yang sudah ada akan diperbarui):
    python scripts/manage_vehicles.py --add --plate "A 1234 BC" --name "Ahmad Zaki" --category "STUDENT" --nim "3332210001" --rfid "0001234567"

    # Menghapus kendaraan terdaftar:
    python scripts/manage_vehicles.py --delete "A 1234 BC"

    # Melihat riwayat log deteksi gerbang terbaru:
    python scripts/manage_vehicles.py --logs
"""

import os
import sys
import argparse
# Folder utama proyek ke path agar config & smart_gate dapat di-import
# (bisa dijalankan: python scripts/<nama>.py  atau  python -m scripts.<nama>)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smart_gate.database.gate_database import GateDatabase, VALID_CATEGORIES, VALID_VEHICLE_TYPES
from smart_gate.database.local_db import LocalDBError

try:
    from psycopg import IntegrityError
except ImportError:
    IntegrityError = ()


def _db() -> GateDatabase:
    db = GateDatabase()
    if not db.local.available:
        print("[ERROR] Database lokal tidak dapat diakses. Periksa service PostgreSQL & LOCAL_DB_URL di config.py.")
        sys.exit(1)
    return db


def list_vehicles():
    vehicles = _db().list_vehicles()
    if not vehicles:
        print("\n[INFO] Belum ada kendaraan terdaftar.")
        return
    print("\n" + "=" * 98)
    print(f"  DAFTAR KENDARAAN & RFID TERDAFTAR (CIVITAS AKADEMIKA) — Total: {len(vehicles)}")
    print("=" * 98)
    print(f"{'ID':<4} | {'PLAT NOMOR':<13} | {'NAMA PEMILIK':<22} | {'KATEGORI':<18} | {'NIM / NIP':<15} | {'RFID UID':<15}")
    print("-" * 98)
    for v in sorted(vehicles, key=lambda r: r["id"]):
        rfid_val = v["rfid_uid"] or "AUTO-BIND (NULL)"
        print(f"{v['id']:<4} | {v['plate']:<13} | {v['owner'][:22]:<22} | {v['category']:<18} | "
              f"{(v['nim_nip'] or '-'):<15} | {rfid_val:<15}")
    print("=" * 98 + "\n")


def add_vehicle(plate=None, name=None, category=None, nim_nip=None, rfid=None, vehicle_type=None):
    # Mode interaktif jika argumen belum lengkap
    if not plate:
        print("\n=== REGISTRASI KENDARAAN CIVITAS BARU ===")
        plate = input("Plat Nomor (contoh: B 1234 ABC): ").strip()
    if not name:
        name = input("Nama Pemilik: ").strip()
    if not category:
        print("Pilihan Kategori: [1] STUDENT  [2] LECTURER  [3] ACADEMIC COMMUNITY  [4] OTHERS")
        pilihan = input("Pilih Kategori (1/2/3/4, default 1): ").strip()
        category = {"2": "LECTURER", "3": "ACADEMIC COMMUNITY", "4": "OTHERS"}.get(pilihan, "STUDENT")
    elif category.strip().upper() not in VALID_CATEGORIES:
        print(f"[ERROR] Kategori harus salah satu dari: {', '.join(VALID_CATEGORIES)}")
        return
    if nim_nip is None:
        nim_nip = input("NIM / NIP (opsional, tekan enter jika kosong): ").strip()
    if rfid is None:
        rfid = input("UID Kartu RFID USB (kosongkan untuk Auto-Bind saat tap pertama di gerbang): ").strip()

    try:
        row = _db().save_vehicle({"plate": plate, "owner": name, "category": category,
                                  "nim_nip": nim_nip, "rfid_uid": rfid,
                                  "vehicle_type": vehicle_type})
    except ValueError as e:
        print(f"\n[GAGAL] {e}")
        return
    except IntegrityError:
        print(f"\n[GAGAL] Plat '{plate}' atau UID RFID sudah dipakai kendaraan lain.")
        return
    except LocalDBError as e:
        print(f"\n[ERROR] Database lokal tidak dapat diakses: {e}")
        return
    mode_str = f"RFID: {row['rfid_uid']}" if row["rfid_uid"] else "Mode: AUTO-BIND saat tap pertama di gerbang"
    print(f"\n[SUKSES] Plat '{row['plate']}' atas nama '{row['owner']}' ({row['category']} | {mode_str}) tersimpan!")


def delete_vehicle(plate):
    if not plate:
        plate = input("Masukkan plat nomor kendaraan yang ingin dihapus: ").strip()
    db = _db()
    row = db.local.find_vehicle_by_plate(plate)
    if not row:
        print(f"\n[GAGAL] Plat '{plate}' tidak terdaftar.")
        return
    confirm = input(f"Yakin ingin menghapus kendaraan plat '{row['plate']}' ({row['owner']})? (y/N): ").strip().lower()
    if confirm != 'y':
        print("Penghapusan dibatalkan.")
        return
    if db.delete_vehicle(row["id"]):
        print(f"\n[SUKSES] Kendaraan dengan plat '{row['plate']}' berhasil dihapus.")


def show_logs(limit=15):
    logs = _db().list_logs(limit)
    if not logs:
        print("\n[INFO] Belum ada log deteksi gerbang.")
        return
    print("\n" + "=" * 105)
    print(f"  RIWAYAT DETEKSI GERBANG TERBARU (VEHICLE LOGS) — Terakhir {len(logs)} Kejadian")
    print("=" * 105)
    print(f"{'WAKTU':<19} | {'METODE':<7} | {'PLAT / UID':<14} | {'NAMA PEMILIK':<22} | {'KATEGORI':<18} | {'STATUS':<15}")
    print("-" * 105)
    for l in logs:
        waktu = l["created_at"].strftime("%Y-%m-%d %H:%M:%S") if l["created_at"] else ""
        print(f"{waktu:<19} | {(l['method'] or 'ALPR'):<7} | {l['plate']:<14} | {(l['name'] or '')[:22]:<22} | "
              f"{(l['category'] or ''):<18} | {l['status']:<15}")
    print("=" * 105 + "\n")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Pengelola Kendaraan & RFID Terdaftar ALPR FT Untirta (database lokal)")
    parser.add_argument('--list', action='store_true', help="Tampilkan daftar kendaraan terdaftar")
    parser.add_argument('--add', action='store_true', help="Tambah / perbarui kendaraan terdaftar")
    parser.add_argument('--delete', type=str, nargs='?', const='', help="Hapus kendaraan berdasarkan plat")
    parser.add_argument('--logs', action='store_true', help="Tampilkan log deteksi gerbang terbaru")
    parser.add_argument('--plate', type=str, help="Plat nomor kendaraan (contoh: B 1234 ABC)")
    parser.add_argument('--name', type=str, help="Nama pemilik kendaraan")
    parser.add_argument('--category', type=str, help="Kategori (STUDENT / LECTURER / ACADEMIC COMMUNITY / OTHERS)")
    parser.add_argument('--type', type=str.capitalize, choices=VALID_VEHICLE_TYPES, help="Jenis kendaraan")
    parser.add_argument('--nim', type=str, help="NIM atau NIP pemilik")
    parser.add_argument('--rfid', type=str, help="UID Kartu RFID USB (contoh: 0001234567)")

    args = parser.parse_args()

    if args.list:
        list_vehicles()
    elif args.add:
        add_vehicle(args.plate, args.name, args.category, args.nim, args.rfid, args.type)
    elif args.delete is not None:
        delete_vehicle(args.delete)
    elif args.logs:
        show_logs()
    else:
        print("\n=== PENGELOLA KENDARAAN TERDAFTAR (DATABASE LOKAL) ===")
        print("1. Lihat Daftar Kendaraan & RFID (--list)")
        print("2. Tambah Kendaraan Baru (--add)")
        print("3. Hapus Kendaraan Terdaftar (--delete)")
        print("4. Lihat Log Deteksi Gerbang Terbaru (--logs)")
        p = input("Pilih menu (1/2/3/4): ").strip()
        if p == '1':
            list_vehicles()
        elif p == '2':
            add_vehicle()
        elif p == '3':
            delete_vehicle('')
        elif p == '4':
            show_logs()
        else:
            parser.print_help()
