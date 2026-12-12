"""
Uji SELURUH komponen gerbang Mini PC <-> ESP32 memakai FIRMWARE GERBANG & esp32_link.py yang sama dengan main.py.

Komponen yang diuji (berurutan), lalu dicetak laporan LULUS / GAGAL per komponen:
  0. Jalur perintah Mini PC -> ESP32 (PING/PONG)   - otomatis
  1. Selektor MAN-OFF-AUTO                          - putar knop sesuai instruksi (terdeteksi otomatis)
  2. Sensor Infrared 1 (sebelum palang)             - halangi lalu bebaskan sensor (terdeteksi otomatis)
  3. Sensor Infrared 2 (setelah palang)             - halangi lalu bebaskan sensor (terdeteksi otomatis)
  4. Push button manual                             - tekan tombol (terdeteksi otomatis)
  5. Buzzer / relay                                 - dengarkan, jawab y/n
  6. Servo palang                                   - amati palang, jawab y/n
  7. LCD I2C                                        - baca layar, jawab y/n
Selama uji, ESP32 yang ter-reset (catu daya drop / noise relay) juga dicatat.
Pembaca RFID USB tidak lewat ESP32 sehingga tidak diuji di sini.

Cara pakai (dari root proyek, service gerbang DIHENTIKAN dulu agar port serial tidak dipakai):
    sudo systemctl stop smartgate
    venv/bin/python uji_esp32_minipc/uji_gerbang.py              # semua komponen
    venv/bin/python uji_esp32_minipc/uji_gerbang.py --input      # selektor, IR1, IR2, push button saja
    venv/bin/python uji_esp32_minipc/uji_gerbang.py --ping       # jalur perintah saja (cepat, untuk mencari
                                                                 # kabel yang mengganggu RX0: pasang satu per satu)
    venv/bin/python uji_esp32_minipc/uji_gerbang.py --buzzer     # buzzer/relay saja (juga --servo, --lcd)
    sudo systemctl start smartgate
Tiap langkah input menunggu maks --timeout detik (default 20); tekan Ctrl+C untuk berhenti.

!! Palang akan bergerak saat uji servo. Pastikan area lengan palang kosong. !!
"""

import os
import sys
import time
import argparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from smart_gate.hardware import esp32_link as link_mod

resets = []      # Waktu ESP32 mengirim READY (boot) selama uji
warnings = []    # Pesan ERR:... dari ESP32
pongs = []       # Balasan PONG = bukti ESP32 MENERIMA perintah dari Mini PC (jalur RX ESP32)
results = []     # (komponen, status "LULUS"/"GAGAL"/"DILEWATI", keterangan)

TIMEOUT = 20.0


def record(name, status, note=""):
    results.append((name, status, note))
    mark = {"LULUS": "[OK]", "GAGAL": "[GAGAL]", "DILEWATI": "[LEWAT]"}[status]
    print(f"  {mark} {name}: {status}{(' - ' + note) if note else ''}")


def patch_link_logging(link):
    """Catat READY (reset), PONG & ERR dari ESP32 tanpa mengubah perilaku esp32_link."""
    original = link._handle_line

    def handle(line):
        if line == "PONG":
            pongs.append(time.time())
        elif line.startswith("READY:") and not line.startswith("READY:LCD_OK"):
            resets.append(time.time())
            print(f"    [ESP32] {line}  <-- ESP32 BOOT / RESET")
        elif line.startswith("READY:LCD_OK"):
            print(f"    [ESP32] {line}")
        elif line.startswith("ERR"):
            warnings.append(line)
            print(f"    [ESP32] {line}")
        original(line)

    link._handle_line = handle


def send(link, cmd, note=""):
    ok = link.send(cmd)
    print(f"  -> {cmd:<28} {'terkirim' if ok else 'GAGAL TERKIRIM'}  {note}")
    return ok


def wait(sec):
    end = time.time() + sec
    while time.time() < end:
        time.sleep(0.05)


def wait_until(cond, timeout):
    """Tunggu sampai cond() True; kembalikan True jika tercapai sebelum timeout."""
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def ask(question):
    """Tanya y/n ke penguji. Enter kosong = dilewati."""
    while True:
        try:
            ans = input(f"  ?? {question} [y/n, Enter = lewati]: ").strip().lower()
        except EOFError:
            return None
        if ans in ("y", "ya"):
            return True
        if ans in ("n", "tidak", "t"):
            return False
        if ans == "":
            return None


def record_answer(name, answer, fail_hint):
    if answer is None:
        record(name, "DILEWATI")
    elif answer:
        record(name, "LULUS")
    else:
        record(name, "GAGAL", fail_hint)


# ── 0. Jalur perintah ────────────────────────────
def test_link(link):
    print("\n=== 0. JALUR PERINTAH Mini PC -> ESP32 (PING/PONG) ===")
    pongs.clear()
    wait(3.5)
    if pongs:
        record("Jalur perintah (PING/PONG)", "LULUS", f"PONG {len(pongs)}x, perintah dari Mini PC diterima")
        return True
    record("Jalur perintah (PING/PONG)", "GAGAL",
           "ESP32 mengirim status tetapi tidak membalas PING: servo/buzzer/LCD tidak akan jalan. "
           "Cek kabel yang menyentuh pin RX0/TX0.")
    return False


# ── 1-4. Input ───────────────────────────────────
def test_selector(link):
    print("\n=== 1. SELEKTOR MAN-OFF-AUTO ===")
    print(f"  Posisi terbaca sekarang: {link.mode or '- (firmware tidak melaporkan selektor)'}")
    if link.mode is None:
        record("Selektor", "GAGAL", "firmware tidak mengirim mode; upload firmware gerbang terbaru")
        return
    ok = True
    for target, hint in (("AUTO", "lampu hijau"), ("OFF", "lampu mati"), ("MANUAL", "lampu merah")):
        print(f"  Putar knop ke {target} ({hint})... (maks {TIMEOUT:.0f} dtk)")
        if wait_until(lambda: link.mode == target, TIMEOUT):
            print(f"     terbaca {target}")
        else:
            print(f"     TIDAK terbaca {target} (terbaca: {link.mode})")
            ok = False
        if link.mode == "ERROR":
            ok = False
    record("Selektor", "LULUS" if ok else "GAGAL",
           "" if ok else "cek kabel GPIO18 (AUTO) / GPIO23 (MANUAL), pull-up, dan terminal 5-8 selektor")
    print("  Kembalikan knop ke AUTO untuk uji berikutnya.")


def test_sensor(link, no, name, attr):
    print(f"\n=== {no}. {name.upper()} ===")
    if getattr(link, attr):
        print("  Sensor sedang terhalang. Bebaskan dulu...")
        if not wait_until(lambda: not getattr(link, attr), TIMEOUT):
            record(name, "GAGAL", "terbaca terhalang terus: sensor tertutup benda, jarak deteksi terlalu jauh, "
                                  "atau kabel OUT short ke GND")
            return
    print(f"  Halangi {name} dengan tangan/benda... (maks {TIMEOUT:.0f} dtk)")
    if not wait_until(lambda: getattr(link, attr), TIMEOUT):
        record(name, "GAGAL", "tidak mendeteksi: cek daya sensor (coklat 5V, biru GND), LED indikator, "
                              "kabel OUT (hitam), dan trimpot jarak")
        return
    print("     terdeteksi TERHALANG. Sekarang bebaskan sensor...")
    if not wait_until(lambda: not getattr(link, attr), TIMEOUT):
        record(name, "GAGAL", "tidak kembali bebas setelah dihalangi")
        return
    record(name, "LULUS", "terhalang & bebas terbaca")


def test_button(link):
    print("\n=== 4. PUSH BUTTON MANUAL ===")
    link.pop_button_press()          # Buang tekanan lama
    print(f"  Tekan lalu lepas push button... (maks {TIMEOUT:.0f} dtk)")
    if wait_until(link.pop_button_press, TIMEOUT):
        record("Push button", "LULUS", "tekanan terbaca")
    elif any("BTN_FAULT" in w for w in warnings):
        record("Push button", "GAGAL", "BTN_FAULT: tombol terbaca ditekan terus (nyangkut / short ke GND)")
    else:
        record("Push button", "GAGAL", "tekanan tidak terbaca: cek kabel GPIO27 & GND, kontak NO tombol")


# ── 5-7. Output ──────────────────────────────────
def test_buzzer(link):
    print("\n=== 5. BUZZER / RELAY ===")
    n_reset = len(resets)
    send(link, "BEEP:500:2", "-> relay klik 2x, buzzer bunyi 2x")
    wait(2.0)
    send(link, "BUZZ:ON", "-> buzzer menyala TERUS 3 detik (seperti palang terbuka)")
    wait(3.0)
    send(link, "BUZZ:OFF", "-> buzzer mati")
    wait(1.0)
    send(link, "ALERT:1500", "-> alarm panjang 1,5 detik (akses ditolak)")
    wait(2.0)
    if len(resets) > n_reset:
        record("Buzzer / relay", "GAGAL", "ESP32 ter-reset saat relay bekerja: catu daya drop / noise relay 12V")
        return
    record_answer("Buzzer / relay", ask("Buzzer bunyi 2x, lalu terus 3 detik, lalu alarm panjang?"),
                  "relay klik tapi buzzer diam = jalur 12V (COM/NO, fuse); relay tidak klik = VCC/IN relay GPIO26")


def test_servo(link):
    print("\n=== 6. SERVO PALANG ===")
    n_reset = len(resets)
    send(link, f"SERVO:{int(config.SERVO_CLOSE_ANGLE)}", "-> palang TUTUP")
    wait(2.0)
    send(link, f"SERVO:{int(config.SERVO_OPEN_ANGLE)}", "-> palang BUKA")
    wait(2.5)
    send(link, f"SERVO:{int(config.SERVO_CLOSE_ANGLE)}", "-> palang TUTUP")
    wait(2.5)
    if len(resets) > n_reset:
        record("Servo palang", "GAGAL", "ESP32 ter-reset saat servo bergerak: daya servo harus dari buck converter")
        return
    record_answer("Servo palang", ask("Palang bergerak TUTUP -> BUKA -> TUTUP dengan halus (tidak liar)?"),
                  "cek konektor daya servo (5-6V), GND bersama, kabel sinyal di pin servo firmware, "
                  "resistor 10k sinyal->GND bila servo liar")


def test_lcd(link):
    print("\n=== 7. LCD I2C ===")
    stamp = time.strftime("%H:%M:%S")
    send(link, f"LCD:UJI GERBANG OK|DARI MINI PC|SEMUA KOMPONEN|JAM {stamp}", "-> teks uji di 4 baris LCD")
    wait(1.0)
    lcd_missing = any("LCD_NOT_FOUND" in w for w in warnings)
    answer = ask(f"LCD menampilkan 'UJI GERBANG OK' dan 'JAM {stamp}'?")
    record_answer("LCD I2C", answer,
                  ("ESP32 melaporkan LCD_NOT_FOUND: " if lcd_missing else "") +
                  "cek VCC 5V, GND, SDA GPIO4, SCL GPIO22, jumper LED, potensio kontras")


def main():
    global TIMEOUT
    ap = argparse.ArgumentParser(description="Uji seluruh komponen gerbang Mini PC <-> ESP32 (firmware gerbang).")
    ap.add_argument("--ping", action="store_true", help="Uji jalur perintah PING/PONG saja (cepat)")
    ap.add_argument("--input", action="store_true", help="Uji input saja: selektor, IR1, IR2, push button")
    ap.add_argument("--buzzer", action="store_true", help="Uji buzzer/relay saja")
    ap.add_argument("--servo", action="store_true", help="Uji servo saja")
    ap.add_argument("--lcd", action="store_true", help="Uji LCD saja")
    ap.add_argument("--timeout", type=float, default=20.0, help="Batas tunggu tiap langkah input (detik)")
    args = ap.parse_args()
    TIMEOUT = args.timeout
    run_all = not (args.ping or args.input or args.buzzer or args.servo or args.lcd)

    print("=== UJI SELURUH KOMPONEN GERBANG (Mini PC <-> ESP32) ===")
    print("Pastikan service 'smartgate' / main.py TIDAK berjalan (port serial harus bebas).")
    link = link_mod.ESP32Link()
    patch_link_logging(link)

    if not wait_until(lambda: link.connected, 10):
        print("[GAGAL] ESP32 tidak terhubung. Cek kabel USB, `ls /dev/ttyUSB*`, firmware gerbang sudah di-upload, "
              "dan pastikan main.py tidak sedang memakai port.")
        return 1
    print(f"[OK] ESP32 terhubung  |  port {link.port}  |  selektor: {link.mode or '-'}")
    wait(1.5)            # Beri waktu ESP32 selesai boot (membuka port memicu reset)
    resets.clear()       # Reset karena membuka port tidak dihitung

    try:
        link_ok = test_link(link)
        if run_all or args.input:
            test_selector(link)
            test_sensor(link, 2, "Infrared 1", "ir_before")
            test_sensor(link, 3, "Infrared 2", "ir_after")
            test_button(link)
        if not link_ok and (run_all or args.buzzer or args.servo or args.lcd):
            print("\n[LEWAT] Uji buzzer/servo/LCD dilewati karena ESP32 tidak menerima perintah (PING gagal).")
            for name in ("Buzzer / relay", "Servo palang", "LCD I2C"):
                record(name, "DILEWATI", "jalur perintah gagal")
        else:
            if run_all or args.buzzer:
                test_buzzer(link)
            if run_all or args.servo:
                test_servo(link)
            if run_all or args.lcd:
                test_lcd(link)
    except KeyboardInterrupt:
        print("\n[INFO] Uji dihentikan pengguna.")
    finally:
        link.send("BUZZ:OFF")
        time.sleep(0.2)
        link.close()

    print("\n" + "=" * 70)
    print("  LAPORAN UJI KOMPONEN")
    print("=" * 70)
    for name, status, note in results:
        print(f"  {name:<28} {status:<9} {note}")
    print("-" * 70)
    print(f"  ESP32 reset selama uji : {len(resets)}x" + ("  <-- MASALAH DAYA / NOISE" if resets else ""))
    if warnings:
        print(f"  Pesan ERR dari ESP32   : {', '.join(sorted(set(warnings)))}")
    failed = [r for r in results if r[1] == "GAGAL"]
    print(f"  Hasil                  : {sum(r[1] == 'LULUS' for r in results)} lulus, {len(failed)} gagal, "
          f"{sum(r[1] == 'DILEWATI' for r in results)} dilewati")
    print("=" * 70)
    return 1 if failed or resets else 0


if __name__ == "__main__":
    sys.exit(main())
