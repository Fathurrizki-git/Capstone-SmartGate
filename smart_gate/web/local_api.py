"""
API Dashboard Lokal (http://<IP-Mini-PC>:5050/api/...)

Dipakai index.html saat dashboard dibuka dari server Mini PC, sehingga login, log,
kendaraan, dan buka gerbang tetap berfungsi tanpa internet (data dari PostgreSQL lokal).

Endpoint (semua kecuali /api/login wajib header  Authorization: Bearer <token>):
  POST /api/login            {email, password}            -> {token, user}
  POST /api/logout
  GET  /api/me                                            -> {user}
  GET  /api/logs?limit=150                                -> {logs}
  GET  /api/logs/trend?since=<ISO>&until=<ISO>            -> {times} (created_at kendaraan OUT, untuk Trendline)
  GET  /api/vehicles                                      -> {vehicles}
  POST /api/vehicles         {id?, plate, owner, category, nim_nip, rfid_uid} -> {vehicle}
  POST /api/vehicles/delete  {id}
  POST /api/gate/open        {reason, plate}              -> palang dibuka langsung (tanpa internet)
  GET  /api/sync                                          -> status database lokal & sinkronisasi Supabase
  GET  /api/system/status                                 -> kondisi gerbang saat ini untuk halaman HMI
                                                             (sensor, palang, LCD, tahap proses, koneksi)
  GET  /api/system/logs?after=<id>                       -> {lines, last_id, reset, capacity}: output terminal main.py (ADMIN)
  GET  /api/system/history?date=YYYY-MM-DD               -> {date, today, dates, entries}: riwayat peringatan & error (ADMIN)
  POST /api/system/command   {command, reason?, plate?}   -> perintah HMI: OPEN_GATE / CAPTURE / BEEP / BUZZER_ON / BUZZER_OFF
  GET  /api/camera                                        -> {camera: {opened, name, autofocus, focus, min, max, step, supported}}
  POST /api/camera/focus     {autofocus, focus?}          -> ubah fokus (disimpan ke camera_settings.json)
  POST /api/camera/refresh                                -> lepas & buka ulang webcam
"""

import json
from decimal import Decimal
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, parse_qs
from smart_gate.database.local_db import LocalDBError
from smart_gate.system_status import HMI_COMMANDS
from smart_gate import system_log

WIB = timezone(timedelta(hours=7))

try:
    from psycopg import IntegrityError
except ImportError:
    IntegrityError = ()

MAX_BODY = 64 * 1024
VEHICLE_KEYS = ("id", "plate", "owner", "category", "nim_nip", "rfid_uid", "created_at", "updated_at")
LOG_KEYS = ("id", "created_at", "plate", "name", "category", "nim_nip", "status", "method",
            "direction", "confidence", "region", "client_uuid")


def _mode_block(db, command: str):
    """Alasan perintah ditolak karena posisi selektor fisik, atau None jika boleh dijalankan."""
    mode = (db.system_status() or {}).get("gate_mode", "AUTO")
    if command == "OPEN_GATE" and mode not in ("AUTO", "MANUAL"):
        return f"Selektor gerbang di posisi {mode}. Putar ke AUTO atau MANUAL untuk membuka palang."
    if command == "CAPTURE" and mode != "AUTO":
        return f"Selektor gerbang di posisi {mode}. Capture plat hanya tersedia di mode AUTO."
    return None


def _json_default(obj):
    if isinstance(obj, datetime):
        dt = obj.astimezone(WIB) if obj.tzinfo is not None else obj
        return dt.replace(microsecond=0).isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    return str(obj)


def send_json(handler, status: int, obj):
    data = json.dumps(obj, default=_json_default).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


def _read_json(handler) -> dict:
    length = int(handler.headers.get("Content-Length") or 0)
    if length > MAX_BODY:
        raise ValueError("Data yang dikirim terlalu besar.")
    raw = handler.rfile.read(length) if length else b""
    body = json.loads(raw or b"{}")
    if not isinstance(body, dict):
        raise ValueError("Format data tidak valid.")
    return body


def _parse_iso(value: str) -> datetime:
    """ISO 8601 dari JS (toISOString, akhiran 'Z') → datetime ber-zona waktu."""
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("zona waktu wajib")
    return dt


def _token(handler) -> str:
    auth = handler.headers.get("Authorization", "")
    return auth[7:].strip() if auth.startswith("Bearer ") else ""


def _vehicle_out(row):
    return {**{k: row[k] for k in VEHICLE_KEYS}, "synced": not row["dirty"]}


def _log_out(row):
    return {**{k: row[k] for k in LOG_KEYS}, "synced": row["synced"]}


def handle(handler, method: str, path: str, db):
    if db is None:
        return send_json(handler, 503, {"error": "API lokal tidak aktif."})
    query = parse_qs(urlparse(handler.path).query)

    try:
        if method == "POST" and path == "/api/login":
            body = _read_json(handler)
            result = db.login(body.get("email", ""), body.get("password", ""))
            if result:
                return send_json(handler, 200, result)
            if db.local.count_users() == 0:
                msg = "Belum ada akun di database lokal. Sambungkan internet sekali agar akun tersinkron dari Supabase."
            else:
                msg = "Email atau password salah."
            return send_json(handler, 401, {"error": msg})

        token = _token(handler)
        user = db.session_user(token)
        if not user:
            return send_json(handler, 401, {"error": "Sesi login berakhir, silakan login kembali."})

        if method == "GET" and path == "/api/me":
            return send_json(handler, 200, {"user": user})
        if method == "POST" and path == "/api/logout":
            db.logout(token)
            return send_json(handler, 200, {"ok": True})
        if method == "GET" and path == "/api/logs":
            limit = int(query.get("limit", ["150"])[0])
            return send_json(handler, 200, {"logs": [_log_out(r) for r in db.list_logs(limit)]})
        if method == "GET" and path == "/api/logs/trend":
            try:
                since = _parse_iso(query.get("since", [""])[0])
                until = _parse_iso(query.get("until", [""])[0])
            except ValueError:
                return send_json(handler, 400, {"error": "Parameter since/until harus format ISO 8601."})
            if until <= since or (until - since).days > 62:
                return send_json(handler, 400, {"error": "Rentang waktu tidak valid (maksimal 62 hari)."})
            return send_json(handler, 200, {"times": db.list_out_times(since, until)})
        if method == "GET" and path == "/api/vehicles":
            return send_json(handler, 200, {"vehicles": [_vehicle_out(r) for r in db.list_vehicles()]})
        # Role GUEST hanya monitoring: ubah/hapus kendaraan, buka palang & perintah HMI khusus ADMIN
        if method == "POST" and path in ("/api/vehicles", "/api/vehicles/delete", "/api/gate/open", "/api/system/command",
                                         "/api/camera/focus", "/api/camera/refresh") \
                and str(user.get("role") or "").upper() != "ADMIN":
            return send_json(handler, 403, {"error": "Akses ditolak: fitur ini hanya untuk akun ADMIN."})
        if method == "GET" and path in ("/api/system/logs", "/api/system/history") \
                and str(user.get("role") or "").upper() != "ADMIN":
            return send_json(handler, 403, {"error": "Akses ditolak: fitur ini hanya untuk akun ADMIN."})
        if method == "GET" and path == "/api/system/history":
            today = datetime.now().strftime("%Y-%m-%d")   # Tanggal lokal Mini PC (sama dengan nama file riwayat)
            day = query.get("date", [today])[0] or today
            return send_json(handler, 200, {"date": day, "today": today, "dates": system_log.history.dates(),
                                            "entries": system_log.history.read(day)})
        if method == "GET" and path == "/api/system/logs":
            try:
                after = max(0, int(query.get("after", ["0"])[0]))
            except ValueError:
                after = 0
            return send_json(handler, 200, system_log.buffer.since(after))
        if method == "POST" and path == "/api/vehicles":
            body = _read_json(handler)
            row = db.save_vehicle(body, vehicle_id=body.get("id") or None)
            return send_json(handler, 200, {"vehicle": _vehicle_out(row)})
        if method == "POST" and path == "/api/vehicles/delete":
            body = _read_json(handler)
            if not db.delete_vehicle(body.get("id")):
                return send_json(handler, 404, {"error": "Kendaraan tidak ditemukan."})
            return send_json(handler, 200, {"ok": True})
        if method == "POST" and path == "/api/gate/open":
            body = _read_json(handler)
            blocked = _mode_block(db, "OPEN_GATE")
            if blocked:
                return send_json(handler, 409, {"error": blocked})
            db.open_gate(user["name"], body.get("reason", ""), body.get("plate", ""))
            return send_json(handler, 200, {"ok": True})
        if method == "GET" and path == "/api/sync":
            return send_json(handler, 200, db.status())
        if method == "GET" and path == "/api/system/status":
            snap = db.system_status()
            if snap is None:
                return send_json(handler, 503, {"error": "Program gerbang (main.py) belum siap."})
            return send_json(handler, 200, snap)
        if method == "POST" and path == "/api/system/command":
            body = _read_json(handler)
            command = str(body.get("command") or "").strip().upper()
            if command not in HMI_COMMANDS:
                return send_json(handler, 400, {"error": f"Perintah tidak dikenal: {command or '-'}"})
            blocked = _mode_block(db, command)
            if blocked:
                return send_json(handler, 409, {"error": blocked})
            if command == "OPEN_GATE":
                db.open_gate(user["name"], body.get("reason", "") or "Buka palang via HMI", body.get("plate", ""))
            else:
                db.send_command(command, user["name"])
            return send_json(handler, 200, {"ok": True, "command": command})

        if path.startswith("/api/camera"):
            camera = getattr(db, "camera", None)
            if camera is None:
                return send_json(handler, 503, {"error": "Kamera belum siap (main.py belum selesai dimulai)."})
            if method == "GET" and path == "/api/camera":
                return send_json(handler, 200, {"camera": camera.focus_info()})
            if method == "POST" and path == "/api/camera/focus":
                body = _read_json(handler)
                autofocus = body.get("autofocus")
                if not isinstance(autofocus, bool):
                    raise ValueError("autofocus harus true/false.")
                focus = body.get("focus")
                if focus is not None and (isinstance(focus, bool) or not isinstance(focus, (int, float))):
                    raise ValueError("focus harus berupa angka.")
                info = camera.set_focus(autofocus, focus)
                mode = "autofocus" if autofocus else f"fokus manual {info['focus']}"
                print(f"  [KAMERA] {user['name']} mengubah fokus kamera: {mode}.")
                return send_json(handler, 200, {"camera": info})
            if method == "POST" and path == "/api/camera/refresh":
                camera.request_reopen()
                print(f"  [KAMERA] {user['name']} memuat ulang kamera dari dashboard.")
                return send_json(handler, 200, {"ok": True})

        return send_json(handler, 404, {"error": "Endpoint tidak ditemukan."})

    except ValueError as e:
        return send_json(handler, 400, {"error": str(e)})
    except LocalDBError as e:
        return send_json(handler, 503, {"error": f"Database lokal tidak dapat diakses: {e}"})
    except IntegrityError as e:
        return send_json(handler, 409, {"error": "Data bentrok dengan data yang sudah ada (plat / RFID sudah terdaftar).",
                                        "detail": str(e).splitlines()[0]})
