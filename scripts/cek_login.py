"""
Diagnosa login dashboard: bandingkan akun di Supabase dengan akun di PostgreSQL lokal Mini PC.
Hanya membaca (tidak mengubah Supabase maupun database lokal). Password tidak ditampilkan
(password lokal disimpan teks biasa: lihat langsung kolom users.password di pgAdmin).

Penggunaan (dari root proyek, di Mini PC):
    python scripts/cek_login.py                                  # daftar akun Supabase vs lokal
    python scripts/cek_login.py --email guest@untirta.ac.id --password guest123
"""

import os
import sys
import argparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import config
from smart_gate.database.local_db import LocalDB, LocalDBError, password_matches


def main():
    ap = argparse.ArgumentParser(description="Diagnosa login dashboard (Supabase vs lokal)")
    ap.add_argument("--email")
    ap.add_argument("--password")
    args = ap.parse_args()
    email = (args.email or "").strip().lower()

    print(f"Supabase : {config.SUPABASE_URL}")
    print(f"Lokal    : {config.LOCAL_DB_URL.split('@')[-1]}")

    # ── 1. Supabase ──
    remote = None
    try:
        h = {"apikey": config.SUPABASE_KEY, "Authorization": f"Bearer {config.SUPABASE_KEY}"}
        res = requests.get(f"{config.SUPABASE_URL}/rest/v1/users?select=id,name,email,password,role",
                           headers=h, timeout=10)
        print(f"\n[1] Supabase GET users -> HTTP {res.status_code}")
        if res.status_code == 200:
            remote = res.json()
            print(f"    {len(remote)} akun terbaca")
            for u in remote:
                print(f"    - {u.get('email')!r:40} role={u.get('role')}")
            if not remote:
                print("    [WARN] 0 akun: policy SELECT tabel users di Supabase memblokir anon key.")
        else:
            print(f"    [ERROR] {res.text[:200]}")
    except requests.RequestException as e:
        print(f"\n[1] [ERROR] Supabase tidak terjangkau: {e}")

    # ── 2. Lokal ──
    local = None
    try:
        db = LocalDB()
        local = db._query("SELECT * FROM users ORDER BY email")   # password_hash hanya ada di database lama
        print(f"\n[2] PostgreSQL lokal: {len(local)} akun")
        for u in local:
            fmt = "teks biasa" if u["password"] else "HASH LAMA (jadi teks biasa saat login berhasil)"
            src = "lokal" if u["local_only"] else "Supabase"
            print(f"    - {u['email']!r:40} role={u['role']}  sumber={src}  password={fmt}  diperbarui {u['updated_at']}")
    except LocalDBError as e:
        print(f"\n[2] [ERROR] Database lokal tidak bisa diakses: {e}")

    # ── 3. Cek email + password ──
    if email:
        print(f"\n[3] Cek login {email!r}")
        if remote is not None:
            ru = next((u for u in remote if (u.get("email") or "").strip().lower() == email), None)
            if not ru:
                print("    Supabase : email TIDAK ditemukan")
            else:
                raw = ru.get("email") or ""
                if raw != raw.strip():
                    print("    [WARN] email di Supabase mengandung spasi di awal/akhir")
                pw = ru.get("password") or ""
                if args.password is not None:
                    if pw == args.password:
                        print("    Supabase : password COCOK")
                    elif pw.strip() == args.password:
                        print("    Supabase : password cocok TETAPI ada spasi/enter di awal/akhir password Supabase")
                    else:
                        print(f"    Supabase : password TIDAK cocok (panjang di Supabase {len(pw)}, diketik {len(args.password)})")
        if local is not None:
            lu = next((u for u in local if u["email"].strip().lower() == email), None)
            if not lu:
                print("    Lokal    : email TIDAK ada -> akun belum tersinkron ke Mini PC / belum dibuat di pgAdmin")
            elif args.password is not None:
                if password_matches(args.password, lu):
                    print("    Lokal    : password COCOK -> login seharusnya berhasil")
                elif lu["password"] and lu["password"].strip() == args.password:
                    print("    Lokal    : password cocok TETAPI ada spasi/enter di awal/akhir kolom password (perbaiki di pgAdmin)")
                elif lu["password"]:
                    print(f"    Lokal    : password TIDAK cocok (panjang di database {len(lu['password'])}, diketik {len(args.password)})")
                else:
                    print("    Lokal    : password TIDAK cocok dengan hash lama -> isi kolom password di pgAdmin")


if __name__ == "__main__":
    main()
