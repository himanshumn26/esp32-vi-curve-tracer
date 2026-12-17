# ESP32 Automated Dual-Range V-I Curve Tracer

An automated, low-cost benchtop V-I curve tracer built with an **ESP32**, an **LM358** analog front-end, and a **Python** host pipeline. It sweeps voltage across a Device Under Test (DUT), auto-switches shunt ranges for low-value resistors, classifies components automatically, and logs all curves to Excel and Matplotlib plots.

![Breadboard Hardware Setup](hardware/setup_top.jpg)

---

## Key Features
- **128-Point Automated Sweep:** Drives the ESP32's 8-bit DAC (`GPIO25`) through an LM358 amplifier stage to sweep the DUT voltage.
- **Dual-Range Auto-Switching:** Starts in a safe **HIGH-R** shunt (`17.79 kΩ`) and automatically engages a parallel **LOW-R** shunt branch (`1.48 kΩ` via `GPIO26` + `2N2222A`) when resistance drops below `8.5 kΩ`.
- **50 Hz Mains Hum Rejection:** Samples both 12-bit ADC channels over a `40 ms` averaging window (2 full 50 Hz AC cycles) per step.
- **Multimeter-Derived Calibration:** Interactive 7-point linear regression (`calib.json`) corrects ESP32 ADC gain and offset errors.
- **Automatic Component Classification:** Identifies resistors (via linear slope fit), silicon/Schottky diodes, LEDs (by bandgap knee voltage at `20 µA`), Zener reverse breakdown, and open/short circuits.
- **Automated Logging & Plotting:** Appends sweep summaries and raw `(V, I)` datasets to `curve_tracer.xlsx` and exports 200 DPI PNG plots.

---

## Hardware Architecture & Pinout

| ESP32 Pin | Function | Circuit Connection |
| :--- | :--- | :--- |
| `GPIO25` | 8-bit DAC Output (`DAC1`) | LM358 non-inverting input (sweep drive) |
| `GPIO34` | 12-bit ADC (`11 dB` atten.) | Source node `T1` via `~4x` voltage divider (`3.9966x` measured) |
| `GPIO35` | 12-bit ADC (`11 dB` atten.) | Shunt sense node `T3` (current measurement) |
| `GPIO26` | Digital Output | `2N2222A` NPN base to toggle parallel `1.48 kΩ` LOW-R shunt |
| `GPIO2` | Status LED | On-board LED indicator during active sweep |

| Angled View (Left) | Angled View (Right) |
| :---: | :---: |
| ![Left View](hardware/setup_left.jpg) | ![Right View](hardware/setup_right.jpg) |

---

## Validation Summary (23 Sweeps)
- **Resistors:** Verified across both HIGH-R and LOW-R ranges with an average resistance error of **~2.18%** against a reference multimeter.
- **Semiconductors:** Accurately captured forward knee voltages (`V@20µA`) for silicon/Schottky diodes, 5-color LED bandgap progression, and Zener reverse breakdown curves.
- Full raw data and plots are available in [`results/curve_tracer.xlsx`](results/curve_tracer.xlsx) and [`results/Curve_Tracer_Graphs.pdf`](results/Curve_Tracer_Graphs.pdf).

---

## Repository Structure

```text
esp32-vi-curve-tracer/
├── firmware/
│   └── curvetracer/
│       └── curvetracer.ino       # ESP32 Arduino firmware (UART command protocol)
├── software/
│   ├── curve_tracer.py           # Host script: calibration, sweep, classification, plotting
│   ├── calib.json                # Measured 2-channel linear ADC calibration coefficients
│   └── requirements.txt          # Python dependencies
├── hardware/                     # Breadboard setup photos (and KiCad files)
└── results/
    ├── curve_tracer.xlsx         # 23-sweep summary log and raw V-I data tabs
    ├── Curve_Tracer_Graphs.pdf   # Compiled PDF of all 23 V-I characteristic curves
    └── graphs/                   # Individual 200 DPI PNG plots
```

---

## Quick Start

### 1. Flash Firmware
Open `firmware/curvetracer/curvetracer.ino` in the Arduino IDE, select your ESP32 board, and upload at `115200` baud.

### 2. Install Python Dependencies
```bash
cd software
pip install -r requirements.txt
```

### 3. Calibrate ADC (First-Time Setup)
Connect a known resistor (`10 kΩ`–`47 kΩ`) between `T1` and `T3`, and run:
```bash
python curve_tracer.py cal
```
Follow the on-screen prompts to enter multimeter readings at `GPIO34` and `GPIO35`. Coefficients are saved to `calib.json`.

### 4. Run a V-I Sweep
```bash
python curve_tracer.py
```
Enter an optional component label and reference resistance. The script auto-ranges, classifies the DUT, logs the sweep to `curve_tracer.xlsx`, and saves the plot.

---

## License
This project is licensed under the [MIT License](LICENSE).
