/*
 * ============================================================
 * Firmware ESP32 — Smart Parking Exit Gate FT UNTIRTA
 * Kontroler I/O gerbang yang dikendalikan Mini PC via USB Serial.
 * ============================================================
 *
 * Board   : ESP32 Dev Module (ESP32-WROOM-32 DevKit V1)
 * Library : - ESP32Servo         (Kevin Harrington / madhephaestus)
 *           - LiquidCrystal_I2C  (Frank de Brabander)
 *
 * Komponen yang terhubung ke ESP32:
 *   Sensor IR 1 E18-D80NK (Sebelum Palang) -> GPIO32 (Active LOW, INPUT_PULLUP)
 *   Sensor IR 2 E18-D80NK (Setelah Palang) -> GPIO33 (Active LOW, INPUT_PULLUP)
 *   Push Button Manual (Kontak NO)         -> GPIO27 (Active LOW, INPUT_PULLUP)
 *       Wiring: terminal NO 1 -> GPIO27, terminal NO 2 -> GND.
 *       Dilepas = HIGH (kontak terbuka, ditarik pull-up), ditekan = LOW.
 *       Protokol: 1 = ditekan. (Tombol NC: ubah BUTTON_IS_NC = true.)
 *       Tombol nyangkut / kabel korsleting ke GND terbaca "ditekan" terus:
 *       jika ditekan lebih dari BUTTON_FAULT_MS, firmware mengirim
 *       ERR:BTN_FAULT sekali dan menahan EVT:BTN:1 sampai tombol terbaca
 *       lepas lagi (lalu kirim EVT:BTN_OK). Catatan: pada kontak NO, kabel
 *       putus TIDAK terdeteksi (terbaca "dilepas" seperti normal).
 *       Jika saat boot sudah terbaca ditekan, tekanan itu diabaikan.
 *   Selektor Mode MAN-OFF-AUTO (kontak ke GND, Active LOW, INPUT_PULLUP):
 *       Kontak AUTO   -> GPIO18 (sisi lampu hijau)
 *       Kontak MANUAL -> GPIO23 (sisi lampu merah)
 *       Kabel panjang: tambah pull-up eksternal 3,9-4,7 kOhm ke 3V3 di tiap pin (pull-up
 *       internal ~45 kOhm terlalu lemah) dan pasang ferrule/solder di ujung kabel serabut.
 *       Keduanya terbuka = OFF (juga jika kabel putus), keduanya tertutup = ERROR.
 *       Lampu pilot 12V memakai kontak selektor yang TERPISAH, tidak lewat ESP32.
 *   Motor Servo Palang (Signal)            -> GPIO13 (PWM 50Hz)
 *       Kecepatan buka/tutup diatur SERVO_SPEED_BUKA_DPS / SERVO_SPEED_TUTUP_DPS (gerak bertahap).
 *       Posisi terakhir disimpan di flash (SERVO_INGAT_POSISI) agar gerak pertama setelah boot
 *       juga bertahap. Hanya jika belum ada data tersimpan, gerak pertama langsung ke tujuan.
 *   Relay Buzzer Flash 12V (Kontak NO)     -> GPIO26 (Active LOW)
 *   LCD I2C 20x4                           -> SDA GPIO4, SCL GPIO22 (SDA dipindah dari GPIO21)
 *
 * Protokol (teks per baris, 115200 baud) — lihat juga esp32_link.py:
 *   Mini PC -> ESP32 : PING | SERVO:<deg> | BEEP:<ms>:<n> | ALERT:<ms> | BUZZ:ON | BUZZ:OFF
 *                      LCD:<b1>|<b2>|<b3>|<b4> | LCDCLR
 *   ESP32 -> Mini PC : READY:<nama> | PONG | ST:<ir1>:<ir2>:<btn>:<mode>
 *                      EVT:MODE:<mode> (0 = OFF, 1 = AUTO, 2 = MANUAL, 3 = ERROR)
 *                      EVT:IR1:<0|1> | EVT:IR2:<0|1> | EVT:BTN:<0|1> | ERR:<pesan>
 *                      ERR:BTN_FAULT (tombol ditekan > BUTTON_FAULT_MS / nyangkut / korsleting)
 *                      EVT:BTN_OK    (tombol kembali normal setelah BTN_FAULT)
 *                      LOG,<nama>,<nilai> (data pengukuran skripsi, hanya jika LOG_AKTIF 1; tidak memengaruhi gerbang)
 */

#include <Arduino.h>
#include <Wire.h>
#include <ESP32Servo.h>
#include <LiquidCrystal_I2C.h>
#include <Preferences.h>

// ── Pemetaan Pin ─────────────────────────────────
#define PIN_IR_BEFORE   32
#define PIN_IR_AFTER    33
#define PIN_BUTTON      27
#define PIN_MODE_AUTO   18
#define PIN_MODE_MANUAL 23
#define PIN_SERVO       13
#define PIN_RELAY       26
#define PIN_SDA         4
#define PIN_SCL         22

// ── Parameter ────────────────────────────────────
const uint32_t SERIAL_BAUD        = 115200;  // Harus sama dengan ESP32_BAUD di config.py
const uint8_t  LCD_COLS           = 20;      // Harus sama dengan LCD_COLS / LCD_ROWS di config.py
const uint8_t  LCD_ROWS           = 4;
const uint16_t SERVO_MIN_US       = 500;     // Pulsa 0 derajat  (2.5% duty @50Hz)
const uint16_t SERVO_MAX_US       = 2500;    // Pulsa 180 derajat (12.5% duty @50Hz)
const uint32_t SERVO_SETTLE_MS    = 1500;    // Waktu servo mencapai posisi sebelum sinyal dilepas (jika DETACH_IDLE)
// false = sinyal PWM dipertahankan setelah perintah pertama (sama dengan uji_servo_relay.ino yang terbukti
// jalan; servo menahan palang). true = sinyal dilepas setelah SERVO_SETTLE_MS: pada ESP32Servo + core 3.x
// siklus attach/detach berulang bisa membuat servo tidak merespons perintah berikutnya.
const bool     SERVO_DETACH_IDLE  = false;
// Kecepatan gerak palang (derajat per detik). Waktu gerak ~ 79 derajat / kecepatan.
// 40 -> ~2,0 dtk, 30 -> ~2,6 dtk, 20 -> ~4 dtk. >= 300 sama dengan kecepatan penuh servo.
const float    SERVO_SPEED_BUKA_DPS  = 60.0f;  // Membuka (sudut naik)
const float    SERVO_SPEED_TUTUP_DPS = 50.0f;  // Menutup (sudut turun)
const uint16_t SERVO_STEP_MS         = 20;     // Interval satu langkah (= periode PWM 50 Hz)
// true = posisi palang terakhir disimpan di flash (NVS) setiap kali palang selesai bergerak, sehingga
// gerak pertama setelah boot juga memakai kecepatan di atas. false = gerak pertama langsung ke tujuan.
const bool     SERVO_INGAT_POSISI    = true;
const uint32_t IR_DEBOUNCE_MS     = 30;
const uint32_t BUTTON_DEBOUNCE_MS = 50;
const uint32_t MODE_DEBOUNCE_MS   = 100;     // Selektor mode MAN-OFF-AUTO
const bool     BUTTON_IS_NC       = false;   // false = push button NO (dipakai sekarang), true = NC
const uint32_t BUTTON_FAULT_MS    = 5000;    // Ditekan terus lebih dari ini = tombol nyangkut / korsleting
const uint32_t HEARTBEAT_MS       = 250;     // Interval kirim status ST:...
const uint32_t PC_TIMEOUT_MS      = 5000;    // Tampilkan peringatan LCD jika Mini PC diam selama ini
const uint16_t BEEP_GAP_MS        = 80;
const bool     RELAY_ACTIVE_LOW   = true;    // true = modul relay Active LOW (HIGH = idle/mati, LOW = kontak/nyala)
const uint8_t  RELAY_ON           = RELAY_ACTIVE_LOW ? LOW  : HIGH;
const uint8_t  RELAY_OFF          = RELAY_ACTIVE_LOW ? HIGH : LOW;

// ── Log Pengukuran Skripsi ───────────────────────
// 1 = kirim baris "LOG,<nama>,<nilai>", 0 = semua log tidak ikut dikompilasi.
// Waktu akhir selalu disimpan dulu, Serial.printf baru dijalankan setelahnya.
#define LOG_AKTIF 1

#if LOG_AKTIF
const uint32_t log_BATAS_MANUAL_MS = 3000;  // Perintah buka <= 3 dtk setelah tombol ditekan = buka manual
uint32_t log_tPerintah    = 0;      // micros() saat satu baris perintah selesai dibaca
uint32_t log_tIr1         = 0;      // micros() saat pin IR 1 mulai terbaca LOW
uint32_t log_tIr2         = 0;      // micros() saat pin IR 2 mulai terbaca LOW
uint32_t log_tTolak       = 0;      // micros() saat perintah ALERT selesai dibaca
uint32_t log_tIr2Bebas    = 0;      // millis() saat pin IR 2 kembali bebas
uint32_t log_tTombol      = 0;      // millis() saat EVT:BTN:1 dikirim
bool     log_tungguTolak  = false;  // ALERT diterima, relay belum aktif
bool     log_adaIr2Bebas  = false;  // IR 2 sudah bebas kembali sejak palang dibuka
bool     log_tombolBaru   = false;  // Tombol ditekan saat palang tertutup, belum ada perintah buka
bool     log_palangBuka   = false;  // Perintah servo terakhir > 0 derajat
bool     log_ir1Lalu      = false;
bool     log_ir2Lalu      = false;
#endif

// ── Input dengan Debounce ────────────────────────
struct DebouncedInput {
  uint8_t  pin;
  uint32_t debounceMs;
  bool     inverted;   // false = aktif saat LOW (NO / sensor IR), true = aktif saat HIGH (NC)
  bool     stable;     // true = aktif (terhalang / ditekan)
  bool     lastRaw;
  uint32_t changedAt;
};

DebouncedInput irBefore = {PIN_IR_BEFORE, IR_DEBOUNCE_MS,     false,        false, false, 0};
DebouncedInput irAfter  = {PIN_IR_AFTER,  IR_DEBOUNCE_MS,     false,        false, false, 0};
DebouncedInput button   = {PIN_BUTTON,    BUTTON_DEBOUNCE_MS, BUTTON_IS_NC, false, false, 0};

// Baca level pin dan terjemahkan ke "aktif" sesuai jenis kontak
bool readActive(const DebouncedInput &in) {
  return (digitalRead(in.pin) == LOW) != in.inverted;
}

// Return true jika status stabil berubah
bool updateInput(DebouncedInput &in) {
  bool raw = readActive(in);
  uint32_t now = millis();
  if (raw != in.lastRaw) {
    in.lastRaw = raw;
    in.changedAt = now;
#if LOG_AKTIF
    if (raw && &in == &irBefore) log_tIr1 = micros();
    if (raw && &in == &irAfter)  log_tIr2 = micros();
#endif
  }
  if (raw != in.stable && now - in.changedAt >= in.debounceMs) {
    in.stable = raw;
    return true;
  }
  return false;
}

// ── Proteksi Push Button (tombol nyangkut / korsleting; kabel putus jika NC) ──
bool     buttonFault     = false;  // true = ditekan terus > BUTTON_FAULT_MS, EVT:BTN:1 ditahan
uint32_t buttonPressedAt = 0;      // Waktu tombol mulai terbaca ditekan (stabil)

void updateButton() {
  if (updateInput(button)) {
    if (button.stable) {
      buttonPressedAt = millis();
      // Tekanan normal dikirim seketika setelah debounce, tidak menunggu BUTTON_FAULT_MS
      if (!buttonFault) Serial.println("EVT:BTN:1");
#if LOG_AKTIF
      if (!buttonFault && !log_palangBuka) {
        log_tombolBaru = true;
        log_tTombol = millis();
      }
#endif
    } else if (buttonFault) {
      buttonFault = false;
      Serial.println("EVT:BTN_OK");
    } else {
      Serial.println("EVT:BTN:0");
    }
  }

  if (button.stable && !buttonFault && millis() - buttonPressedAt >= BUTTON_FAULT_MS) {
    buttonFault = true;
    Serial.println("ERR:BTN_FAULT");
  }
}

// ── Selektor Mode MAN-OFF-AUTO ───────────────────
// Kode mode harus sama dengan GATE_MODES di esp32_link.py
const uint8_t GATE_MODE_OFF = 0, GATE_MODE_AUTO = 1, GATE_MODE_MANUAL = 2, GATE_MODE_ERROR = 3;
uint8_t  gateMode      = GATE_MODE_OFF;
uint8_t  modeLastRaw   = GATE_MODE_OFF;
uint32_t modeChangedAt = 0;

uint8_t readMode() {
  bool autoOn   = digitalRead(PIN_MODE_AUTO) == LOW;
  bool manualOn = digitalRead(PIN_MODE_MANUAL) == LOW;
  if (autoOn && manualOn) return GATE_MODE_ERROR;
  if (autoOn) return GATE_MODE_AUTO;
  if (manualOn) return GATE_MODE_MANUAL;
  return GATE_MODE_OFF;
}

void updateMode() {
  uint8_t raw = readMode();
  uint32_t now = millis();
  if (raw != modeLastRaw) {
    modeLastRaw = raw;
    modeChangedAt = now;
  }
  if (raw != gateMode && now - modeChangedAt >= MODE_DEBOUNCE_MS) {
    gateMode = raw;
    Serial.printf("EVT:MODE:%d\n", gateMode);
  }
}

// ── Buzzer Non-Blocking ──────────────────────────
struct BuzzerPattern {
  uint16_t onMs;
  uint16_t offMs;
  uint8_t  remaining;
  bool     on;
  uint32_t nextAt;
} buzzer = {0, 0, 0, false, 0};

void setBuzzerContinuous(bool on) {
  buzzer = {0, 0, 0, false, 0};
  digitalWrite(PIN_RELAY, on ? RELAY_ON : RELAY_OFF);
#if LOG_AKTIF
  log_tungguTolak = false;  // Alarm tolak digantikan perintah lain sebelum relay sempat aktif
#endif
}

void startBuzzer(uint16_t onMs, uint16_t offMs, uint8_t count) {
  digitalWrite(PIN_RELAY, RELAY_OFF);
  buzzer = {onMs, offMs, count, false, millis()};
#if LOG_AKTIF
  log_tungguTolak = false;
#endif
}

void updateBuzzer() {
  if (!buzzer.on && buzzer.remaining == 0) return;
  uint32_t now = millis();
  if ((int32_t)(now - buzzer.nextAt) < 0) return;

  if (buzzer.on) {
    digitalWrite(PIN_RELAY, RELAY_OFF);
    buzzer.on = false;
    buzzer.remaining--;
    buzzer.nextAt = now + buzzer.offMs;
  } else if (buzzer.remaining > 0) {
    digitalWrite(PIN_RELAY, RELAY_ON);
    buzzer.on = true;
    buzzer.nextAt = now + buzzer.onMs;
#if LOG_AKTIF
    if (log_tungguTolak) {
      uint32_t log_tAkhir = micros();
      log_tungguTolak = false;
      Serial.printf("LOG,TOLAK,%lu\n", (unsigned long)(log_tAkhir - log_tTolak));
    }
#endif
  }
}

// ── Servo (gerak bertahap, non-blocking) ─────────
// Sudut tidak langsung ditulis ke tujuan, tetapi dinaikkan/diturunkan sedikit setiap SERVO_STEP_MS
// di updateServo(), sehingga kecepatan buka/tutup bisa diatur. loop() tetap berjalan selama palang
// bergerak, dan perintah SERVO: baru (misal buka lagi saat IR 2 terhalang) langsung membalik arah
// dari posisi saat itu. Buka = sudut naik (SERVO_CLOSE_ANGLE 0 -> SERVO_OPEN_ANGLE 79 di config.py).
Servo gateServo;
bool     servoAttached = false;
uint32_t servoDetachAt = 0;
float    servoPos      = -1.0f;  // Posisi yang terakhir ditulis (derajat); -1 = belum diketahui sejak boot
int      servoTarget   = 0;      // Sudut tujuan dari perintah SERVO: terakhir
uint32_t servoLastStep = 0;
Preferences servoPrefs;          // Penyimpanan posisi di flash (NVS), namespace "smartgate"
float    servoSaved    = -1.0f;  // Posisi yang terakhir disimpan ke flash

void servoSavePos() {
  // Disimpan hanya saat palang berhenti dan posisinya berubah (2 kali per siklus buka-tutup),
  // jadi penulisan flash tetap sedikit
  if (!SERVO_INGAT_POSISI || fabsf(servoPos - servoSaved) < 0.5f) return;
  servoPrefs.putFloat("servo_pos", servoPos);
  servoSaved = servoPos;
}

void servoLoadPos() {
  if (!SERVO_INGAT_POSISI) return;
  servoPrefs.begin("smartgate", false);
  float p = servoPrefs.getFloat("servo_pos", -1.0f);
  if (p >= 0.0f && p <= 180.0f) servoPos = servoSaved = p;
}

void servoWriteDeg(float deg) {
  // writeMicroseconds memberi resolusi lebih halus daripada write() yang per 1 derajat
  uint16_t us = SERVO_MIN_US + (uint16_t)((SERVO_MAX_US - SERVO_MIN_US) * deg / 180.0f + 0.5f);
  gateServo.writeMicroseconds(us);
}

void moveServo(int angle) {
  angle = constrain(angle, 0, 180);
  if (!servoAttached) {
    gateServo.attach(PIN_SERVO, SERVO_MIN_US, SERVO_MAX_US);
    servoAttached = true;
    // Posisi tersimpan diketahui: tahan palang di posisi itu dulu, lalu bergerak bertahap ke tujuan
    if (servoPos >= 0) servoWriteDeg(servoPos);
  }
  servoTarget = angle;
  if (servoPos < 0) {
    // Posisi palang belum diketahui (belum ada data tersimpan): langsung ke tujuan agar palang
    // tidak lebih dulu ditarik ke posisi tebakan (misal turun ke 0 saat sebenarnya terbuka).
    servoPos = angle;
    servoWriteDeg(servoPos);
    servoDetachAt = millis() + SERVO_SETTLE_MS;
    servoSavePos();
  }
  servoLastStep = millis();
}

void updateServo() {
  uint32_t now = millis();

  if (servoAttached && servoPos >= 0 && servoPos != servoTarget &&
      now - servoLastStep >= SERVO_STEP_MS) {
    float dt = (now - servoLastStep) / 1000.0f;
    servoLastStep = now;
    float speed = (servoTarget > servoPos) ? SERVO_SPEED_BUKA_DPS : SERVO_SPEED_TUTUP_DPS;
    float step  = speed * dt;
    float sisa  = servoTarget - servoPos;
    if (fabsf(sisa) <= step) servoPos = servoTarget;
    else                     servoPos += (sisa > 0 ? step : -step);
    servoWriteDeg(servoPos);
    if (servoPos == servoTarget) {
      servoDetachAt = now + SERVO_SETTLE_MS;
      servoSavePos();
    }
  }

  if (SERVO_DETACH_IDLE && servoAttached && servoPos == servoTarget &&
      (int32_t)(now - servoDetachAt) >= 0) {
    gateServo.detach();
    servoAttached = false;
  }
}

// ── LCD ──────────────────────────────────────────
LiquidCrystal_I2C *lcd = nullptr;
String   lcdLines[LCD_ROWS];   // Isi terakhir yang diminta Mini PC
bool     lcdOverlay = false;   // true saat layar menampilkan peringatan "Mini PC offline"
uint32_t lastLcdRetryMs = 0;
const uint32_t LCD_RETRY_MS = 10000;

uint8_t scanI2cLcdAddress(bool fullScan) {
  // Prioritaskan alamat umum PCF8574 (0x27) & PCF8574A (0x3F)
  const uint8_t common[] = {0x27, 0x3F};
  const uint8_t all[] = {
    0x27, 0x3F,
    0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26,
    0x38, 0x39, 0x3A, 0x3B, 0x3C, 0x3D, 0x3E
  };
  if (!fullScan) {
    for (uint8_t addr : common) {
      Wire.beginTransmission(addr);
      if (Wire.endTransmission() == 0) return addr;
    }
    return 0;
  }
  for (uint8_t addr : all) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) return addr;
  }
  return 0;
}

void recoverI2cBus() {
  // Jika LCD ditenagai PSU eksternal & ESP32 reset di tengah transaksi I2C,
  // slave PCF8574 bisa menahan SDA LOW. Kirim 9 pulsa clock SCL untuk melepaskannya.
  pinMode(PIN_SDA, INPUT_PULLUP);
  pinMode(PIN_SCL, OUTPUT);
  for (uint8_t i = 0; i < 9; i++) {
    digitalWrite(PIN_SCL, LOW);
    delayMicroseconds(10);
    digitalWrite(PIN_SCL, HIGH);
    delayMicroseconds(10);
  }
  pinMode(PIN_SDA, OUTPUT);
  digitalWrite(PIN_SDA, LOW);
  delayMicroseconds(10);
  digitalWrite(PIN_SDA, HIGH);
  delayMicroseconds(10);
}

void lcdRedrawAll();

bool tryInitLcd(bool fullScan = false) {
  if (lcd) return true;
  uint8_t lcdAddr = scanI2cLcdAddress(fullScan);
  if (!lcdAddr) return false;

  lcd = new LiquidCrystal_I2C(lcdAddr, LCD_COLS, LCD_ROWS);
  lcd->begin();
  Wire.setTimeOut(20);
  lcd->backlight();
  lcdRedrawAll();
  Serial.printf("READY:LCD_OK_0x%02X\n", lcdAddr);
  return true;
}

String padLine(const String &s) {
  String out = s.substring(0, LCD_COLS);
  while (out.length() < LCD_COLS) out += ' ';
  return out;
}

void lcdWriteRow(uint8_t row, const String &text) {
  if (!lcd || row >= LCD_ROWS) return;
  lcd->setCursor(0, row);
  lcd->print(padLine(text));
}

void lcdRedrawAll() {
  for (uint8_t r = 0; r < LCD_ROWS; r++) lcdWriteRow(r, lcdLines[r]);
}

void reinitLcd() {
  // Inisialisasi ulang controller HD44780. Saat ESP32 & LCD menyala bersamaan (Mini PC boot /
  // USB baru dicolok), tegangan 5V LCD bisa belum stabil ketika setup() memanggil begin():
  // modul I2C sudah membalas tetapi layar kosong/kotak hitam sampai ESP32 di-reset.
  if (!lcd) return;
  lcd->begin();
  lcd->backlight();
  lcdRedrawAll();
}

void lcdSetLines(const String &payload) {
  int start = 0;
  for (uint8_t r = 0; r < LCD_ROWS; r++) {
    int sep = payload.indexOf('|', start);
    String part = (sep < 0) ? payload.substring(start) : payload.substring(start, sep);
    start = (sep < 0) ? payload.length() : sep + 1;
    part = padLine(part);
    // Tulis hanya baris yang berubah agar LCD tidak berkedip
    if (part != lcdLines[r] || lcdOverlay) {
      lcdLines[r] = part;
      lcdWriteRow(r, part);
    }
  }
  lcdOverlay = false;
}

// ── Komunikasi Mini PC ───────────────────────────
String   rxBuffer;
uint32_t lastPcMs = 0;
bool     pcOnline = false;
uint32_t lastHeartbeat = 0;

void sendStatus() {
  Serial.printf("ST:%d:%d:%d:%d\n", irBefore.stable, irAfter.stable, button.stable, gateMode);
}

#if LOG_AKTIF
// Dipanggil setelah servo diperintah; waktu akhir sudah disimpan pemanggil
void log_servo(int log_sudut, uint32_t log_akhirUs, uint32_t log_akhirMs) {
  if (log_sudut > 0) {
    Serial.printf("LOG,RESP_BUKA,%lu\n", (unsigned long)(log_akhirUs - log_tPerintah));
    if (log_tombolBaru && log_akhirMs - log_tTombol <= log_BATAS_MANUAL_MS) Serial.println("LOG,MANUAL,1");
    log_tombolBaru = false;
    if (!log_palangBuka) log_adaIr2Bebas = false;
    log_palangBuka = true;
  } else {
    if (log_palangBuka && log_adaIr2Bebas) {
      Serial.printf("LOG,JEDA_TUTUP,%lu\n", (unsigned long)(log_akhirMs - log_tIr2Bebas));
    }
    log_adaIr2Bebas = false;
    log_palangBuka = false;
  }
}

// Dipanggil di loop() tepat setelah EVT:IR1 / EVT:IR2 dikirim
void log_sensor() {
  uint32_t log_tAkhir = micros();
  if (irBefore.stable != log_ir1Lalu) {
    log_ir1Lalu = irBefore.stable;
    Serial.printf("LOG,IR1,%d\n", log_ir1Lalu);
    if (log_ir1Lalu) Serial.printf("LOG,RESP_DETEKSI,%lu\n", (unsigned long)(log_tAkhir - log_tIr1));
  }
  if (irAfter.stable != log_ir2Lalu) {
    log_ir2Lalu = irAfter.stable;
    log_adaIr2Bebas = log_palangBuka && !log_ir2Lalu;
    if (log_adaIr2Bebas) log_tIr2Bebas = irAfter.changedAt;
    Serial.printf("LOG,IR2,%d\n", log_ir2Lalu);
    // Keputusan menahan palang ada di Mini PC: yang diukur sampai EVT:IR2:1 selesai dikirim
    if (log_ir2Lalu && log_palangBuka) Serial.printf("LOG,RESP_AMAN,%lu\n", (unsigned long)(log_tAkhir - log_tIr2));
  }
}
#endif

void handleCommand(String cmd) {
  cmd.trim();
  if (cmd.length() == 0) return;

  if (cmd == "PING") {
    Serial.println("PONG");
  } else if (cmd.startsWith("SERVO:")) {
    moveServo(cmd.substring(6).toInt());
#if LOG_AKTIF
    uint32_t log_akhirUs = micros();
    uint32_t log_akhirMs = millis();
    log_servo(cmd.substring(6).toInt(), log_akhirUs, log_akhirMs);
#endif
  } else if (cmd.startsWith("BEEP:")) {
    int sep = cmd.indexOf(':', 5);
    uint16_t onMs = cmd.substring(5, sep < 0 ? cmd.length() : sep).toInt();
    uint8_t count = sep < 0 ? 1 : cmd.substring(sep + 1).toInt();
    startBuzzer(onMs, BEEP_GAP_MS, count < 1 ? 1 : count);
  } else if (cmd.startsWith("ALERT:")) {
    startBuzzer(cmd.substring(6).toInt(), 0, 1);
#if LOG_AKTIF
    log_tTolak = log_tPerintah;
    log_tungguTolak = true;
#endif
  } else if (cmd == "BUZZ:ON") {
    setBuzzerContinuous(true);
  } else if (cmd == "BUZZ:OFF") {
    setBuzzerContinuous(false);
  } else if (cmd.startsWith("LCD:")) {
    lcdSetLines(cmd.substring(4));
  } else if (cmd == "LCDCLR") {
    for (uint8_t r = 0; r < LCD_ROWS; r++) lcdLines[r] = padLine("");
    if (lcd) lcd->clear();
    lcdOverlay = false;
  }
  // Perintah lain diabaikan tanpa balasan: hanya protokol Mini PC (esp32_link.py) yang dilayani
}

void readSerial() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    lastPcMs = millis();
    if (!pcOnline) {
      pcOnline = true;
      lcdOverlay = false;
      // Mini PC (baru) tersambung: init ulang LCD agar layar pasti siap tanpa menekan tombol
      // reset, lalu kembalikan tampilan terakhir dari Mini PC
      reinitLcd();
    }
    if (c == '\n') {
#if LOG_AKTIF
      log_tPerintah = micros();
#endif
      handleCommand(rxBuffer);
      rxBuffer = "";
    } else if (c != '\r') {
      if (rxBuffer.length() < 160) rxBuffer += c;
    }
  }
}

void checkPcTimeout() {
  if (pcOnline && millis() - lastPcMs > PC_TIMEOUT_MS) {
    pcOnline = false;
    lcdOverlay = true;
    lcdWriteRow(0, "  MINI PC OFFLINE!  ");
    lcdWriteRow(1, "  HUBUNGI PETUGAS   ");
    if (LCD_ROWS >= 4) {
      lcdWriteRow(2, "PALANG TIDAK BERUBAH");
      lcdWriteRow(3, "       POSISI       ");
    }
  }
}

// ── Setup & Loop ─────────────────────────────────
void setup() {
  Serial.begin(SERIAL_BAUD);

  pinMode(PIN_IR_BEFORE, INPUT_PULLUP);
  pinMode(PIN_IR_AFTER, INPUT_PULLUP);
  pinMode(PIN_BUTTON, INPUT_PULLUP);
  pinMode(PIN_MODE_AUTO, INPUT_PULLUP);
  pinMode(PIN_MODE_MANUAL, INPUT_PULLUP);
  // Set RELAY_OFF sebelum pinMode OUTPUT agar relay tidak sempat berkontak saat boot
  digitalWrite(PIN_RELAY, RELAY_OFF);
  pinMode(PIN_RELAY, OUTPUT);
  digitalWrite(PIN_RELAY, RELAY_OFF);

  // Servo tidak digerakkan saat boot: jika ESP32 reset ketika kendaraan
  // berada di bawah palang, posisi palang dibiarkan hingga Mini PC memberi perintah.
  // Tanpa ESP32PWM::allocateTimer(): library memilih timer sendiri (sama dengan sketch uji servo).
  // attach() baru dipanggil saat perintah SERVO: pertama, jadi palang tetap diam saat boot.
  gateServo.setPeriodHertz(50);
  servoLoadPos();  // Baca posisi palang terakhir dari flash (palang tetap tidak digerakkan saat boot)

  lcdLines[0] = padLine(" GERBANG KELUAR FT  ");
  lcdLines[1] = padLine("  UNTIRTA CILEGON   ");
  if (LCD_ROWS >= 4) {
    lcdLines[2] = padLine("  MENUNGGU MINI PC  ");
    lcdLines[3] = padLine("   MOHON TUNGGU...  ");
  }

  delay(500);  // Beri waktu catu daya 5V modul I2C LCD stabil saat baru dicolok
  recoverI2cBus();
  Wire.begin(PIN_SDA, PIN_SCL);
  Wire.setTimeOut(20);
  tryInitLcd(true);
  lastLcdRetryMs = millis();

  irBefore.stable = irBefore.lastRaw = readActive(irBefore);
  irAfter.stable  = irAfter.lastRaw  = readActive(irAfter);
  button.stable   = button.lastRaw   = readActive(button);
  gateMode        = modeLastRaw      = readMode();
#if LOG_AKTIF
  log_ir1Lalu = irBefore.stable;
  log_ir2Lalu = irAfter.stable;
#endif
  // Tombol sudah terbaca ditekan saat boot: tidak dikirim sebagai EVT:BTN:1 (bukan transisi).
  // Jika terus ditekan, BTN_FAULT terpicu setelah BUTTON_FAULT_MS; tekanan pertama
  // baru diterima setelah tombol terbaca lepas.
  buttonPressedAt = millis();

  Serial.println("READY:SMART_GATE_ESP32_V1");
  if (!lcd) Serial.println("ERR:LCD_NOT_FOUND");
  sendStatus();
}

void loop() {
  readSerial();

  if (updateInput(irBefore)) Serial.printf("EVT:IR1:%d\n", irBefore.stable);
  if (updateInput(irAfter))  Serial.printf("EVT:IR2:%d\n", irAfter.stable);
#if LOG_AKTIF
  log_sensor();
#endif
  updateButton();
  updateMode();

  updateBuzzer();
  updateServo();
  checkPcTimeout();

  // Jika LCD belum terdeteksi saat boot (misal kabel jumper longgar), coba deteksi ulang tiap LCD_RETRY_MS (10 detik)
  if (!lcd && millis() - lastLcdRetryMs >= LCD_RETRY_MS) {
    lastLcdRetryMs = millis();
    tryInitLcd();
  }

  if (millis() - lastHeartbeat >= HEARTBEAT_MS) {
    lastHeartbeat = millis();
    sendStatus();
  }
}
