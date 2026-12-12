"""
Uji perintah gerbang Mini PC -> ESP32 memakai FIRMWARE GERBANG & esp32_link.py yang sama dengan main.py.

Bedanya dengan sketch uji (uji_servo_relay.ino): di sini perintah dikirim lewat jalur program asli
(SERVO:, BEEP:, BUZZ:ON/OFF, ALERT:, LCD:), jadi bisa dipastikan apakah masalah ada di program
atau di perangkat/daya. Juga mendeteksi ESP32 yang ter-reset saat relay/servo bekerja
(tanda catu daya drop / noise relay), yang membuat buzzer langsung mati lagi.

Cara pakai (dari root proyek, service gerbang DIHENTIKAN dulu agar port serial tidak dipakai):
    sudo systemctl stop smartgate
    python uji_esp32_minipc/uji_gerbang.py            # semua uji
    python uji_esp32_minipc/uji_gerbang.py --buzzer   # buzzer/relay saja
    sudo systemctl start smartgate

!! Palang akan bergerak. Pastikan area lengan palang kosong. !!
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


def check_alive(link, label):
    alive = link.connected
    print(f"     {label}: ESP32 {'terhubung' if alive else 'TIDAK MERESPONS'} "
          f"(selektor: {link.mode or '-'}, reset selama uji: {len(resets)}x)")
    return alive


def test_buzzer(link):
    print("\n=== 1. BUZZER / RELAY (GPIO26) ===")
    send(link, "BEEP:500:2", "-> relay klik 2x, buzzer bunyi 2x")
    wait(2.0)
    check_alive(link, "setelah BEEP")
    send(link, "BUZZ:ON", "-> buzzer menyala TERUS 3 detik (seperti palang terbuka)")
    wait(3.0)
    check_alive(link, "selama BUZZ:ON")
    send(link, "BUZZ:OFF", "-> buzzer mati")
    wait(1.0)
    send(link, "ALERT:1500", "-> alarm panjang 1,5 detik (akses ditolak)")
    wait(2.0)
    check_alive(link, "setelah ALERT")


def test_servo(link):
    print("\n=== 2. SERVO PALANG (GPIO13) ===")
    send(link, f"SERVO:{int(config.SERVO_CLOSE_ANGLE)}", "-> palang TUTUP")
    wait(2.0)
    send(link, f"SERVO:{int(config.SERVO_OPEN_ANGLE)}", "-> palang BUKA")
    wait(2.0)
    send(link, f"SERVO:{int(config.SERVO_CLOSE_ANGLE)}", "-> palang TUTUP")
    wait(2.0)
    check_alive(link, "setelah servo")


def test_gate_cycle(link):
    print("\n=== 3. SIKLUS GERBANG (sama dengan open_gate / close_gate di hardware.py) ===")
    send(link, "BUZZ:ON", "-> open_gate(): buzzer ON")
    send(link, f"SERVO:{int(config.SERVO_OPEN_ANGLE)}", "-> open_gate(): palang BUKA")
    wait(3.0)
    check_alive(link, "palang terbuka")
    send(link, f"SERVO:{int(config.SERVO_CLOSE_ANGLE)}", "-> close_gate(): palang TUTUP")
    wait(0.5)
    send(link, "BUZZ:OFF", "-> close_gate(): buzzer OFF")
    wait(1.0)
    check_alive(link, "palang tertutup")


def test_lcd(link):
    print("\n=== 4. LCD I2C ===")
    send(link, "LCD:UJI GERBANG OK|DARI MINI PC|BUZZER SERVO LCD|" + time.strftime("%H:%M:%S"),
         "-> teks uji di 4 baris LCD")
    wait(1.0)


def main():
    ap = argparse.ArgumentParser(description="Uji perintah gerbang Mini PC -> ESP32 (firmware gerbang).")
    ap.add_argument("--buzzer", action="store_true", help="Uji buzzer/relay saja")
    ap.add_argument("--servo", action="store_true", help="Uji servo saja")
    ap.add_argument("--lcd", action="store_true", help="Uji LCD saja")
    args = ap.parse_args()
    run_all = not (args.buzzer or args.servo or args.lcd)

    print("=== UJI PERINTAH GERBANG (Mini PC -> ESP32) ===")
    print("Pastikan service 'smartgate' / main.py TIDAK berjalan (port serial harus bebas).")
    link = link_mod.ESP32Link()
    patch_link_logging(link)

    deadline = time.time() + 10
    while not link.connected and time.time() < deadline:
        time.sleep(0.2)
    if not link.connected:
        print("[GAGAL] ESP32 tidak terhubung. Cek kabel USB, `ls /dev/ttyUSB*`, dan pastikan main.py "
              "tidak sedang memakai port.")
        return 1
    print(f"[OK] Firmware: {link.firmware}  |  port {link.port}  |  selektor: {link.mode or '-'}")
    wait(1.5)            # Beri waktu ESP32 selesai boot (membuka port memicu reset)
    resets.clear()       # Reset karena membuka port tidak dihitung

    # Uji jalur Mini PC -> ESP32: esp32_link mengirim PING tiap 1 dtk, firmware wajib membalas PONG.
    # "Terhubung" saja belum cukup (bisa hanya karena ESP32 mengirim ST:), jadi PONG dicek terpisah.
    pongs.clear()
    print("\n=== 0. JALUR PERINTAH Mini PC -> ESP32 (PING/PONG) ===")
    wait(3.5)
    if pongs:
        print(f"  [OK] ESP32 membalas PONG {len(pongs)}x: perintah dari Mini PC DITERIMA.")
    else:
        print("  [MASALAH] ESP32 mengirim status (ST:) tetapi TIDAK membalas PING.")
        print("            Artinya ESP32 TIDAK MENERIMA perintah: SERVO/BEEP/BUZZ/LCD pasti tidak jalan.")
        print("            Penyebab umum: kabel/helai menyentuh pin RX0 (GPIO3, di antara GPIO22 dan GPIO21)")
        print("            atau ada perangkat tersambung ke RX0/TX0. Cabut kabel di sekitar RX0 lalu uji lagi.")

    try:
        if run_all or args.buzzer:
            test_buzzer(link)
        if run_all or args.servo:
            test_servo(link)
        if run_all:
            test_gate_cycle(link)
        if run_all or args.lcd:
            test_lcd(link)
    finally:
        link.send("BUZZ:OFF")
        time.sleep(0.2)
        link.close()

    print("\n=== KESIMPULAN ===")
    if not pongs:
        print("[MASALAH] Jalur perintah Mini PC -> ESP32 (RX ESP32) mati: ESP32 tidak membalas PING.")
    if resets:
        print(f"[MASALAH] ESP32 ter-reset {len(resets)}x saat uji. Relay/servo membuat catu daya ESP32 drop atau")
        print("          noise dari relay/buzzer 12V. Akibatnya buzzer langsung mati lagi (firmware boot = relay OFF).")
        print("          Solusi: ambil 5V relay/servo/LCD dari buck converter (GND disatukan), jangan dari VIN ESP32;")
        print("          pasang dioda flyback / modul relay ber-optocoupler; jauhkan kabel 12V buzzer dari ESP32.")
    else:
        print("[OK] ESP32 tidak reset selama uji.")
    if warnings:
        print(f"[INFO] Pesan ERR dari ESP32: {', '.join(sorted(set(warnings)))}")
    print("Jika relay/buzzer bekerja di sini tetapi tidak saat main.py berjalan: cek posisi selektor (AUTO/MAN),")
    print("hasil verifikasi (palang tidak dibuka bila ditolak), dan log `[BUZZER] -> ESP32 (BUZZ:ON)` di journalctl.")
    print("Jika relay/buzzer TIDAK bekerja di sini tetapi bekerja di uji_servo_relay.ino: firmware gerbang yang")
    print("ter-upload kemungkinan versi lama / upload sebelumnya gagal. Upload ulang smart_gate_esp32.ino.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
