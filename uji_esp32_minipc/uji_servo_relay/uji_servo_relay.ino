/*
 * ============================================================
 *  UJI SERVO PALANG + RELAY BUZZER (ESP32) - Smart Parking Gate FT UNTIRTA
 * ============================================================
 *  Sketch uji terpisah, berjalan OTOMATIS tanpa perintah dari Serial Monitor / Mini PC
 *  (berguna bila jalur RX serial dicurigai bermasalah). Hasil tiap langkah dicetak ke
 *  Serial Monitor (115200). Setelah lulus, upload kembali firmware gerbang
 *  firmware/smart_gate_esp32/smart_gate_esp32.ino.
 *
 *  Library: ESP32Servo (Kevin Harrington / madhephaestus) - sama dengan firmware gerbang.
 *
 *  Wiring:
 *    Servo  : sinyal (oranye/kuning) -> GPIO13
 *             V+ (merah)  -> output buck converter 5-6V (JANGAN dari pin 3V3/VIN ESP32)
 *             GND (coklat) -> GND buck converter, DISATUKAN dengan GND ESP32
 *    Relay  : IN -> GPIO26, VCC -> 5V (VIN), GND -> GND ESP32 (modul Active LOW)
 *             Kontak COM/NO relay -> jalur +12V buzzer flash (lewat fuse)
 *
 *  Siklus uji (berulang):
 *    1. Relay ON 0,5 dtk x2   -> relay harus klik 2x, buzzer bunyi 2x
 *    2. Servo ke sudut TUTUP  -> palang turun
 *    3. Servo ke sudut BUKA   -> palang naik (relay ON selama palang terbuka, seperti gerbang asli)
 *    4. Servo ke sudut TUTUP  -> palang turun, relay OFF
 *
 *  !! PERINGATAN: palang akan bergerak sendiri. Pastikan area lengan palang kosong. !!
 *
 *  Cek dengan multimeter (DC V ke GND):
 *    GPIO26 : ~3,3 V saat relay OFF, ~0 V saat relay ON (Active LOW)
 *    VCC relay : ~5 V      V+ servo : ~5-6 V
 * ============================================================
 */

#include <ESP32Servo.h>

#define PIN_SERVO 13
#define PIN_RELAY 26

const int      SERVO_CLOSE_ANGLE = 96;    // Sama dengan SERVO_CLOSE_ANGLE di config.py
const int      SERVO_OPEN_ANGLE  = 180;   // Sama dengan SERVO_OPEN_ANGLE di config.py
const uint16_t SERVO_MIN_US      = 500;   // Sama dengan firmware gerbang
const uint16_t SERVO_MAX_US      = 2500;

const bool    RELAY_ACTIVE_LOW = true;    // Sama dengan firmware gerbang (modul relay Active LOW)
const uint8_t RELAY_ON  = RELAY_ACTIVE_LOW ? LOW  : HIGH;
const uint8_t RELAY_OFF = RELAY_ACTIVE_LOW ? HIGH : LOW;

const uint32_t HOLD_MS = 3000;            // Lama menahan tiap posisi palang

Servo gateServo;
uint32_t cycle = 0;

void relay(bool on) {
  digitalWrite(PIN_RELAY, on ? RELAY_ON : RELAY_OFF);
  Serial.printf("  [RELAY] %s  (GPIO26 = %s)\n", on ? "ON " : "OFF",
                digitalRead(PIN_RELAY) == LOW ? "LOW / ~0 V" : "HIGH / ~3,3 V");
}

void servoTo(int angle, const char *label) {
  gateServo.write(angle);
  Serial.printf("  [SERVO] %s -> %d derajat\n", label, angle);
}

void setup() {
  Serial.begin(115200);
  // Relay OFF dulu sebelum pin jadi OUTPUT agar tidak sempat klik saat boot
  digitalWrite(PIN_RELAY, RELAY_OFF);
  pinMode(PIN_RELAY, OUTPUT);
  digitalWrite(PIN_RELAY, RELAY_OFF);

  gateServo.setPeriodHertz(50);
  gateServo.attach(PIN_SERVO, SERVO_MIN_US, SERVO_MAX_US);

  delay(500);
  Serial.println();
  Serial.println("=== UJI SERVO PALANG + RELAY BUZZER ===");
  Serial.println("Palang akan bergerak dalam 3 detik. Pastikan area palang kosong!");
  delay(3000);
}

void loop() {
  cycle++;
  Serial.printf("\n--- Siklus %lu ---\n", (unsigned long)cycle);

  Serial.println("1) Relay klik 2x (buzzer bunyi 2x)");
  for (int i = 0; i < 2; i++) {
    relay(true);  delay(500);
    relay(false); delay(400);
  }

  Serial.println("2) Palang TUTUP");
  servoTo(SERVO_CLOSE_ANGLE, "TUTUP");
  delay(HOLD_MS);

  Serial.println("3) Palang BUKA + relay ON");
  servoTo(SERVO_OPEN_ANGLE, "BUKA ");
  relay(true);
  delay(HOLD_MS);

  Serial.println("4) Palang TUTUP + relay OFF");
  relay(false);
  servoTo(SERVO_CLOSE_ANGLE, "TUTUP");
  delay(HOLD_MS);
}
