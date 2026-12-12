/*
 * ============================================================
 *  UJI SERVO TANPA LIBRARY (LEDC bawaan ESP32) - Smart Parking Gate FT UNTIRTA
 * ============================================================
 *  Membuat sinyal servo 50 Hz langsung dengan periferal LEDC (API board package ESP32 3.x:
 *  ledcAttach / ledcWrite), TANPA library ESP32Servo. Dipakai untuk memastikan apakah servo
 *  diam karena library ESP32Servo tidak cocok dengan board package, atau karena servo / pin / kabel.
 *  Berjalan otomatis, hasil di Serial Monitor (115200).
 *
 *  Wiring: sinyal servo -> PIN_SERVO (default GPIO13), V+ 5-6V dari buck converter,
 *          GND buck DISATUKAN dengan GND ESP32.
 *
 *  Tegangan rata-rata pin sinyal (multimeter DC V ke GND) seharusnya:
 *    0 derajat (0,5 ms) ~0,08 V | 96 derajat (~1,57 ms) ~0,26 V | 180 derajat (2,5 ms) ~0,41 V
 *  Jika di sketch ini tegangan sesuai & servo bergerak, sedangkan dengan ESP32Servo tidak:
 *  masalah ada di library -> firmware gerbang diubah memakai LEDC langsung.
 *
 *  !! Palang akan bergerak. Pastikan area lengan palang kosong. !!
 * ============================================================
 */

#define PIN_SERVO 13          // Ganti ke 25 bila menguji pin lain

const uint32_t SERVO_FREQ_HZ  = 50;     // Periode 20 ms
const uint8_t  SERVO_RES_BITS = 14;     // Resolusi duty 0..16383
const uint16_t SERVO_MIN_US   = 500;    // 0 derajat   (sama dengan firmware gerbang)
const uint16_t SERVO_MAX_US   = 2500;   // 180 derajat
const int      SERVO_CLOSE_ANGLE = 96;  // Sama dengan config.py
const int      SERVO_OPEN_ANGLE  = 180;

uint32_t angleToDuty(int angle) {
  angle = constrain(angle, 0, 180);
  uint32_t us = SERVO_MIN_US + (uint32_t)(SERVO_MAX_US - SERVO_MIN_US) * angle / 180;
  uint32_t maxDuty = (1UL << SERVO_RES_BITS) - 1;
  return us * maxDuty / (1000000UL / SERVO_FREQ_HZ);   // lebar pulsa / periode 20000 us
}

void servoTo(int angle, const char *label) {
  uint32_t duty = angleToDuty(angle);
  ledcWrite(PIN_SERVO, duty);
  uint32_t us = SERVO_MIN_US + (uint32_t)(SERVO_MAX_US - SERVO_MIN_US) * constrain(angle, 0, 180) / 180;
  Serial.printf("[SERVO] %-5s %3d derajat | pulsa %4lu us | duty %5lu | tegangan rata-rata ~%.2f V\n",
                label, angle, (unsigned long)us, (unsigned long)duty, 3.3f * us / 20000.0f);
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("\n=== UJI SERVO TANPA LIBRARY (LEDC) ===");
  if (!ledcAttach(PIN_SERVO, SERVO_FREQ_HZ, SERVO_RES_BITS)) {
    Serial.printf("[GAGAL] ledcAttach GPIO%d gagal (pin tidak mendukung PWM / sudah dipakai).\n", PIN_SERVO);
    while (true) delay(1000);
  }
  Serial.printf("[OK] Sinyal servo 50 Hz aktif di GPIO%d. Palang bergerak dalam 3 detik...\n", PIN_SERVO);
  delay(3000);
}

void loop() {
  servoTo(SERVO_CLOSE_ANGLE, "TUTUP");
  delay(4000);
  servoTo(SERVO_OPEN_ANGLE, "BUKA");
  delay(4000);
  servoTo(90, "TENGAH");
  delay(4000);
}
