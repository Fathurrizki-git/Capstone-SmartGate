/*
 * ============================================================
 *  UJI SELEKTOR MAN-OFF-AUTO (ESP32) - Smart Parking Gate FT UNTIRTA
 * ============================================================
 *  Sketch uji terpisah: hanya membaca selektor dan mencetak mode ke Serial Monitor (115200).
 *  Setelah lulus uji, upload kembali firmware gerbang firmware/smart_gate_esp32/smart_gate_esp32.ino
 *  (logika selektor yang sama sudah ada di sana: readMode() / updateMode()).
 *
 *  Wiring selektor 8 terminal:
 *    Terminal 1 -> 2 : +12V (fuse 1A) -> lampu HIJAU  (AUTO)
 *    Terminal 3 -> 4 : +12V (fuse 1A) -> lampu MERAH  (MANUAL)
 *    Terminal 5 -> 6 : GPIO18 -> GND ESP32            (AUTO,   menutup bersama 1-2)
 *    Terminal 7 -> 8 : GPIO23 -> GND ESP32            (MANUAL, menutup bersama 3-4)
 *  Jangan sambungkan terminal 1-4 (12V) ke terminal 5-8 (ESP32, maks 3,3V).
 *
 *  Pull-up eksternal 3,9-4,7 kOhm dari 3V3 ke GPIO18 dan GPIO23 (wajib untuk kabel panjang).
 *  Pembacaan: INPUT_PULLUP, aktif LOW (kontak tertutup = LOW).
 *    GPIO18 LOW            -> AUTO   (lampu hijau harus menyala)
 *    GPIO23 LOW            -> MANUAL (lampu merah harus menyala)
 *    keduanya HIGH         -> OFF
 *    keduanya LOW          -> ERROR  (kabel tertukar / korsleting)
 *  Jika lampu dan mode di Serial Monitor tidak sama, tukar kabel terminal 5 <-> 7.
 * ============================================================
 */

#define PIN_MODE_AUTO   18
#define PIN_MODE_MANUAL 23

const uint32_t DEBOUNCE_MS = 100;   // Sama dengan MODE_DEBOUNCE_MS di firmware gerbang
const uint32_t REPORT_MS   = 1000;  // Cetak ulang kondisi tiap 1 dtk

enum Mode : uint8_t { MODE_OFF = 0, MODE_AUTO = 1, MODE_MANUAL = 2, MODE_ERROR = 3 };
const char *MODE_NAME[] = { "OFF", "AUTO", "MANUAL", "ERROR" };
const char *MODE_LAMP[] = { "lampu mati", "lampu HIJAU", "lampu MERAH", "PERIKSA KABEL!" };

Mode     mode       = MODE_OFF;
Mode     lastRaw    = MODE_OFF;
uint32_t changedAt  = 0;
uint32_t reportedAt = 0;

Mode readMode() {
  bool autoOn   = digitalRead(PIN_MODE_AUTO) == LOW;
  bool manualOn = digitalRead(PIN_MODE_MANUAL) == LOW;
  if (autoOn && manualOn) return MODE_ERROR;
  if (autoOn) return MODE_AUTO;
  if (manualOn) return MODE_MANUAL;
  return MODE_OFF;
}

void printMode(const char *prefix) {
  Serial.printf("%s GPIO18=%s GPIO23=%s -> %-6s (%s)\n", prefix,
                digitalRead(PIN_MODE_AUTO) == LOW ? "LOW " : "HIGH",
                digitalRead(PIN_MODE_MANUAL) == LOW ? "LOW " : "HIGH",
                MODE_NAME[mode], MODE_LAMP[mode]);
}

void setup() {
  Serial.begin(115200);
  delay(300);
  pinMode(PIN_MODE_AUTO, INPUT_PULLUP);
  pinMode(PIN_MODE_MANUAL, INPUT_PULLUP);
  mode = lastRaw = readMode();
  Serial.println();
  Serial.println("=== UJI SELEKTOR MAN-OFF-AUTO ===");
  Serial.println("Putar knop: MAN -> OFF -> AUTO. Mode harus sesuai lampu yang menyala.");
  printMode("[AWAL]   ");
}

void loop() {
  uint32_t now = millis();
  Mode raw = readMode();

  // Debounce: posisi baru harus stabil DEBOUNCE_MS sebelum dianggap berubah
  if (raw != lastRaw) {
    lastRaw = raw;
    changedAt = now;
  }
  if (raw != mode && now - changedAt >= DEBOUNCE_MS) {
    mode = raw;
    printMode("[BERUBAH]");
    reportedAt = now;
  }

  if (now - reportedAt >= REPORT_MS) {
    printMode("[STATUS] ");
    reportedAt = now;
  }
}
