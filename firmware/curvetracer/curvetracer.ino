/*
 * ESP32 Automated Dual-Range V-I Curve Tracer (Firmware)
 * ------------------------------------------------------
 * Drives an 8-bit DAC sweep (GPIO25) into an external LM358 amplifier stage,
 * samples voltage and shunt-current nodes via 12-bit calibrated ADC channels
 * (GPIO34, GPIO35), and switches between HIGH-R and LOW-R shunts (GPIO26).
 *
 * Serial Protocol (115200 baud, newline-terminated):
 *   S       -> Run 128-point DAC sweep (outputs START, dac,mv34,mv35, ..., END)
 *   H / L   -> Select HIGH-R or LOW-R shunt range (outputs RANGE,HIGH / RANGE,LOW)
 *   C<val>  -> Hold DAC at <val> (0-255) and report averaged mV (CAL,dac,mv34,mv35)
 */

#include <Arduino.h>

// --- Pin Assignments ---
const int PIN_DAC_OUT    = 25;  // 8-bit DAC1 output -> LM358 non-inverting input
const int PIN_ADC_V34    = 34;  // Voltage divider node (T1 / ~4x attenuation)
const int PIN_ADC_V35    = 35;  // Shunt sense node (T3)
const int PIN_LOW_RANGE  = 26;  // Drives 2N2222A base to engage parallel LOW-R shunt
const int PIN_STATUS_LED = 2;   // On-board LED indicator during active sweep

// --- Sweep & Sampling Parameters ---
const int DAC_STEP  = 2;   // Step size (0..254 -> 128 sweep points)
const int SETTLE_MS = 10;  // Op-amp & RC settling delay per DAC step
const int WINDOW_MS = 40;  // Averaging window (2 full 50 Hz mains cycles for hum rejection)

// Sample both ADC channels continuously over WINDOW_MS and compute mean mV
void readPairAvg(float &mv34, float &mv35) {
  uint32_t s34 = 0, s35 = 0, n = 0;
  uint32_t t0 = millis();
  while (millis() - t0 < (uint32_t)WINDOW_MS) {
    s34 += analogReadMilliVolts(PIN_ADC_V34);
    s35 += analogReadMilliVolts(PIN_ADC_V35);
    n++;
  }
  mv34 = (float)s34 / n;
  mv35 = (float)s35 / n;
}

// Execute a full 128-point V-I sweep and stream CSV rows over UART
void performSweep() {
  digitalWrite(PIN_STATUS_LED, HIGH);
  Serial.println("START");

  for (int dac = 0; dac <= 255; dac += DAC_STEP) {
    dacWrite(PIN_DAC_OUT, dac);
    delay(SETTLE_MS);
    float mv34, mv35;
    readPairAvg(mv34, mv35);

    Serial.print(dac);
    Serial.print(",");
    Serial.print(mv34, 1);
    Serial.print(",");
    Serial.println(mv35, 1);
  }

  // Return DAC to 0 V after sweep completes
  dacWrite(PIN_DAC_OUT, 0);
  digitalWrite(PIN_STATUS_LED, LOW);
  Serial.println("END");
}

// Hold a fixed DAC level for interactive multimeter calibration
void holdAndReport(int dac) {
  dac = constrain(dac, 0, 255);
  dacWrite(PIN_DAC_OUT, dac);
  delay(300);  // Extra settling time for stable multimeter readings

  float mv34, mv35;
  readPairAvg(mv34, mv35);

  Serial.print("CAL,");
  Serial.print(dac);
  Serial.print(",");
  Serial.print(mv34, 1);
  Serial.print(",");
  Serial.println(mv35, 1);
}

// Toggle parallel LOW-R shunt branch via NPN switch
void setLowRange(bool enable) {
  digitalWrite(PIN_LOW_RANGE, enable ? HIGH : LOW);
  delay(20);
  Serial.println(enable ? "RANGE,LOW" : "RANGE,HIGH");
}

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(200);
  delay(500);

  // Default to HIGH-R shunt for safe current limiting on boot
  pinMode(PIN_LOW_RANGE, OUTPUT);
  digitalWrite(PIN_LOW_RANGE, LOW);

  pinMode(PIN_STATUS_LED, OUTPUT);
  digitalWrite(PIN_STATUS_LED, LOW);

  // Configure 12-bit ADC with 11 dB attenuation (~0 to 3.3 V input range)
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_ADC_V34, ADC_11db);
  analogSetPinAttenuation(PIN_ADC_V35, ADC_11db);

  dacWrite(PIN_DAC_OUT, 0);
  Serial.println("READY");
}

void loop() {
  if (Serial.available() > 0) {
    String line = Serial.readStringUntil('\n');
    line.trim();
    if (line.length() == 0) return;

    char c = toupper(line[0]);
    if (line.length() == 1 && c == 'H') {
      setLowRange(false);
    } else if (line.length() == 1 && c == 'L') {
      setLowRange(true);
    } else if (line.length() == 1 && c == 'S') {
      performSweep();
    } else if (c == 'C') {
      holdAndReport(line.substring(1).toInt());
    }
  }
}
