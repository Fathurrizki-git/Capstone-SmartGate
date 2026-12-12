/*
 * ============================================================
 *  UJI LCD I2C 20x4 MANDIRI (ESP32) - Smart Parking Gate FT UNTIRTA
 * ============================================================
 *  Sketch uji terpisah, berjalan OTOMATIS tanpa Mini PC / perintah serial.
 *  (Berbeda dengan uji_lcd_esp32/ yang menunggu perintah dari uji_lcd.py di Mini PC.)
 *  Hasil dicetak ke Serial Monitor (115200). Setelah lulus, upload kembali firmware gerbang
 *  firmware/smart_gate_esp32/smart_gate_esp32.ino.
 *
 *  Library: LiquidCrystal_I2C (Frank de Brabander) - sama dengan firmware gerbang.
 *
 *  Wiring:
 *    LCD VCC -> VIN / 5V ESP32      LCD GND -> GND ESP32
 *    LCD SDA -> GPIO4               LCD SCL -> GPIO22
 *    Jumper "LED" di modul I2C harus terpasang (lampu latar).
 *    Pin TX0 / RX0 (di sebelah GPIO22) tidak boleh tersentuh kabel.
 *
 *  Langkah uji (diulang tiap 5 dtk sampai LCD ditemukan):
 *    1. Cek level SDA/SCL saat diam  -> harus HIGH (LOW = short ke GND / LCD tanpa daya)
 *    2. Scan seluruh alamat I2C      -> LCD umumnya 0x27 atau 0x3F
 *    3. Tampilkan teks uji + penghitung detik di 4 baris
 *  Jika teks tidak terlihat padahal lampu latar menyala & alamat ditemukan:
 *  putar potensiometer kontras (biru) di belakang modul I2C.
 * ============================================================
 */

#include <Wire.h>
#include <LiquidCrystal_I2C.h>

#define PIN_SDA 4
#define PIN_SCL 22

const uint8_t LCD_COLS = 20;     // Sama dengan firmware gerbang & config.py
const uint8_t LCD_ROWS = 4;

LiquidCrystal_I2C *lcd = nullptr;
uint32_t lastTry = 0, lastTick = 0;

void recoverI2cBus() {
  // Lepaskan PCF8574 yang menahan SDA LOW (9 pulsa clock SCL) - sama dengan firmware gerbang
  pinMode(PIN_SDA, INPUT_PULLUP);
  pinMode(PIN_SCL, OUTPUT);
  for (uint8_t i = 0; i < 9; i++) {
    digitalWrite(PIN_SCL, LOW);  delayMicroseconds(10);
    digitalWrite(PIN_SCL, HIGH); delayMicroseconds(10);
  }
  pinMode(PIN_SDA, OUTPUT);
  digitalWrite(PIN_SDA, LOW);  delayMicroseconds(10);
  digitalWrite(PIN_SDA, HIGH); delayMicroseconds(10);
}

void checkLines() {
  Wire.end();
  pinMode(PIN_SDA, INPUT_PULLUP);
  pinMode(PIN_SCL, INPUT_PULLUP);
  delay(5);
  bool sda = digitalRead(PIN_SDA), scl = digitalRead(PIN_SCL);
  Serial.printf("1) Level saat diam: SDA(GPIO4)=%s  SCL(GPIO22)=%s\n",
                sda ? "HIGH (OK)" : "LOW  (MASALAH)", scl ? "HIGH (OK)" : "LOW  (MASALAH)");
  if (!sda || !scl) {
    Serial.println("   -> Jalur ditahan ke GND: cek daya 5V LCD, kabel short ke GND/pin sebelah,");
    Serial.println("      atau SDA/SCL masuk ke pin yang salah. Mencoba pemulihan bus I2C...");
    recoverI2cBus();
  }
}

uint8_t scanBus() {
  Wire.begin(PIN_SDA, PIN_SCL);
  Wire.setTimeOut(20);
  uint8_t found = 0, lcdAddr = 0;
  Serial.print("2) Scan I2C: ");
  for (uint8_t a = 1; a < 127; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) {
      Serial.printf("0x%02X ", a);
      found++;
      bool isLcd = (a >= 0x20 && a <= 0x27) || (a >= 0x38 && a <= 0x3F);
      if (isLcd && (!lcdAddr || a == 0x27 || a == 0x3F)) lcdAddr = a;
    }
  }
  if (!found) Serial.print("tidak ada perangkat");
  Serial.println();
  if (found && !lcdAddr) Serial.println("   -> Ada perangkat I2C, tetapi bukan alamat modul LCD PCF8574.");
  return lcdAddr;
}

bool tryLcd() {
  Serial.println("\n=== Mencari LCD ===");
  checkLines();
  uint8_t addr = scanBus();
  if (!addr) {
    Serial.println("   -> LCD TIDAK DITEMUKAN. Cek VCC 5V, GND, SDA=GPIO4, SCL=GPIO22. Coba lagi 5 dtk.");
    return false;
  }
  Serial.printf("3) LCD ditemukan di 0x%02X, menampilkan teks uji...\n", addr);
  lcd = new LiquidCrystal_I2C(addr, LCD_COLS, LCD_ROWS);
  lcd->begin();
  lcd->backlight();
  lcd->clear();
  lcd->setCursor(0, 0); lcd->print("UJI LCD 20x4 OK     ");
  lcd->setCursor(0, 1); lcd->print("SMART GATE UNTIRTA  ");
  char buf[21];
  snprintf(buf, sizeof(buf), "ALAMAT I2C: 0x%02X    ", addr);
  lcd->setCursor(0, 2); lcd->print(buf);
  Serial.println("   -> Jika layar kosong tetapi lampu latar menyala: putar potensiometer kontras.");
  return true;
}

void setup() {
  Serial.begin(115200);
  delay(500);   // Beri waktu catu 5V LCD stabil
  Serial.println("\n=== UJI LCD I2C 20x4 MANDIRI ===");
  tryLcd();
  lastTry = millis();
}

void loop() {
  if (!lcd) {
    if (millis() - lastTry >= 5000) {
      lastTry = millis();
      tryLcd();
    }
    return;
  }
  // Baris 4: penghitung detik (tanda LCD terus menerima data)
  if (millis() - lastTick >= 1000) {
    lastTick = millis();
    char buf[21];
    snprintf(buf, sizeof(buf), "DETIK: %-13lu", (unsigned long)(millis() / 1000));
    lcd->setCursor(0, 3);
    lcd->print(buf);
  }
}
