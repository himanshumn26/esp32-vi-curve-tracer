"""
ESP32 Automated Dual-Range V-I Curve Tracer (Host Script)
---------------------------------------------------------
Communicates with the ESP32 firmware over UART to perform 128-point DAC sweeps,
applies multimeter-derived linear ADC calibration, auto-switches between HIGH-R
and LOW-R shunts, classifies components, logs sweeps to Excel, and saves plots.

Usage:
    python curve_tracer.py        # Run a V-I sweep and log results
    python curve_tracer.py cal    # Run interactive 2-channel ADC calibration
"""

import json
import os
import re
import shutil
import sys
import time
from datetime import datetime

import matplotlib.pyplot as plt
import numpy as np
import openpyxl
import serial
from serial.tools import list_ports

# --- File Paths ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CALIB_FILE = os.path.join(BASE_DIR, "calib.json")
CALIB_OLD_FILE = os.path.join(BASE_DIR, "calib_old.json")
EXCEL_FILE = os.path.join(BASE_DIR, "curve_tracer.xlsx")
GRAPHS_DIR = os.path.join(BASE_DIR, "graphs")

# --- Serial Configuration ---
FALLBACK_PORT = "COM5"
BAUD = 115200

# --- Measured Hardware Constants ---
R_SHUNT_HIGH = 17790.0  # High-range shunt resistor (Ohms)
R_LOW_BRANCH = 1480.0   # Parallel low-range branch switched via GPIO26 + 2N2222A
R_SHUNT_LOW = (R_SHUNT_HIGH * R_LOW_BRANCH) / (R_SHUNT_HIGH + R_LOW_BRANCH)
DIV_RATIO = 3.9966      # Measured voltage divider ratio at GPIO34 (T1 node)

# --- Signal Processing & Classification Thresholds ---
I_REF_UA = 20.0         # Reference current (uA) for diode/LED/Zener knee extraction
SMOOTH_WIN = 3          # Moving-average window size (samples)
VALID_MIN_MV = 180.0    # Lower bound of ESP32 ADC linear operating region (mV)
VALID_MAX_MV = 2950.0   # Upper bound of ESP32 ADC linear operating region (mV)
PLOT_MIN_G34_MV = 160.0 # Minimum GPIO34 voltage to display on resistor plots (mV)
SKIP_FIRST = 5          # Ignore initial DAC steps near zero dead-zone
LOW_RANGE_BELOW_OHM = 8500.0  # Auto-switch to LOW-R shunt below this resistance
SWEEP_TIMEOUT_S = 40.0
CAL_DAC_POINTS = [60, 90, 120, 150, 180, 200, 220]

HEADERS = [
    "Sweep_No", "Timestamp", "Label", "Range", "Detected", "Key_Value",
    "Peak_V", "Peak_I_uA", "R_Ohm", "V_at_Ref_V", "True_R_Ohm", "Error_pct",
]


def find_port():
    """Auto-detect ESP32 USB-to-UART bridge (CP210x / CH340); fallback to COM5."""
    for p in list_ports.comports():
        d = (p.description or "").upper()
        if "CP210" in d or "SILICON LABS" in d or "USB SERIAL" in d or "CH340" in d:
            return p.device
    return FALLBACK_PORT


def open_serial():
    """Open UART connection and wait for ESP32 auto-reset boot delay."""
    port = find_port()
    print(f"Connecting to {port}...")
    ser = serial.Serial(port, BAUD, timeout=1)
    time.sleep(2.0)
    ser.reset_input_buffer()
    return ser


def send(ser, text):
    """Send a newline-terminated ASCII command to the ESP32."""
    ser.write((text + "\n").encode())


def set_range(ser, low):
    """Switch shunt range: 'L' enables parallel LOW-R branch, 'H' selects HIGH-R."""
    send(ser, "L" if low else "H")
    time.sleep(0.15)
    ser.reset_input_buffer()


def load_cal():
    """Load linear ADC calibration coefficients (gain, offset) from calib.json."""
    if os.path.exists(CALIB_FILE):
        try:
            with open(CALIB_FILE, encoding="utf-8") as f:
                d = json.load(f)
            return {"v34": d["v34"], "v35": d["v35"]}
        except Exception:
            print("WARNING: calib.json unreadable, using identity calibration.")
    else:
        print("NOTE: no calib.json found -> using identity calibration. Run: python curve_tracer.py cal")
    return {"v34": [1.0, 0.0], "v35": [1.0, 0.0]}


def apply_cal_mv(raw_mv, coeff):
    """Apply linear calibration: true_mV = gain * raw_mV + offset_mV."""
    return coeff[0] * np.asarray(raw_mv, dtype=float) + coeff[1]


def read_cal_point(ser, dac):
    """Hold a fixed DAC output and read averaged GPIO34/GPIO35 mV from ESP32."""
    for _ in range(3):
        ser.reset_input_buffer()
        send(ser, f"C{dac}")
        deadline = time.time() + 4
        while time.time() < deadline:
            line = ser.readline().decode("utf-8", errors="ignore").strip()
            if line.startswith("CAL,"):
                p = line.split(",")
                return float(p[2]), float(p[3])
    return None


def calibrate():
    """Interactive 7-point linear ADC calibration against a reference multimeter."""
    print("CALIBRATION")
    print("1. Connect a known resistor (10k to 47k) between T1 and T3.")
    print("2. Set multimeter to DC voltage (mV/V range) with black probe on GND.")
    print("3. Enter multimeter readings in VOLTS (e.g. 1.250).\n")
    ser = open_serial()
    set_range(ser, False)
    raw34, raw35, tru34, tru35 = [], [], [], []
    for dac in CAL_DAC_POINTS:
        pt = read_cal_point(ser, dac)
        if pt is None:
            print(f"DAC={dac}: no reply, skipped.")
            continue
        print(f"\nDAC={dac}: ESP32 reads GPIO34={pt[0]:.1f} mV, GPIO35={pt[1]:.1f} mV")
        try:
            m34 = float(input("  Multimeter at GPIO34 (V): "))
            m35 = float(input("  Multimeter at GPIO35 (V): "))
        except ValueError:
            print("  Invalid number, skipped.")
            continue
        raw34.append(pt[0])
        raw35.append(pt[1])
        tru34.append(m34 * 1000.0)
        tru35.append(m35 * 1000.0)
    send(ser, "C0")
    ser.close()

    if len(raw34) < 4:
        print("Need at least 4 points. Nothing saved.")
        return

    # Fit first-order linear regression for both ADC channels
    a34, b34 = np.polyfit(raw34, tru34, 1)
    a35, b35 = np.polyfit(raw35, tru35, 1)
    e34 = np.max(np.abs(np.array(tru34) - (a34 * np.array(raw34) + b34)))
    e35 = np.max(np.abs(np.array(tru35) - (a35 * np.array(raw35) + b35)))
    print(f"\nGPIO34: true = {a34:.4f} * adc + {b34:.1f} mV  (max error {e34:.1f} mV)")
    print(f"GPIO35: true = {a35:.4f} * adc + {b35:.1f} mV  (max error {e35:.1f} mV)")
    if max(e34, e35) > 15:
        print("WARNING: error > 15 mV - check readings and run cal again.")
    if os.path.exists(CALIB_FILE):
        shutil.copy(CALIB_FILE, CALIB_OLD_FILE)
    with open(CALIB_FILE, "w", encoding="utf-8") as f:
        json.dump({"v34": [a34, b34], "v35": [a35, b35]}, f, indent=2)
    print(f"Saved to {CALIB_FILE}")


def smooth(arr, win):
    """Edge-padded moving average filter to reduce minor ADC quantization jitter."""
    arr = np.asarray(arr, dtype=float)
    if win <= 1 or len(arr) < win:
        return arr.copy()
    pad_l = win // 2
    pad_r = win - 1 - pad_l
    padded = np.pad(arr, (pad_l, pad_r), mode="edge")
    return np.convolve(padded, np.ones(win) / win, mode="valid")


def run_sweep(ser):
    """Trigger a full 128-point DAC sweep ('S') and parse START..END CSV stream."""
    ser.reset_input_buffer()
    send(ser, "S")
    rows = []
    recording = False
    deadline = time.time() + SWEEP_TIMEOUT_S
    while time.time() < deadline:
        line = ser.readline().decode("utf-8", errors="ignore").strip()
        if line == "START":
            recording = True
        elif line == "END":
            break
        elif recording and line.count(",") == 2:
            try:
                d, a, b = line.split(",")
                rows.append((float(d), float(a), float(b)))
            except ValueError:
                pass
    if len(rows) < 20:
        return None
    arr = np.array(rows)
    return arr[:, 1], arr[:, 2]


def convert(mv34, mv35, cal, r_shunt):
    """Convert raw ADC mV readings into calibrated V_DUT (V) and I_DUT (uA)."""
    g34_cal = apply_cal_mv(mv34, cal["v34"])
    t3_cal = apply_cal_mv(mv35, cal["v35"])
    t1 = g34_cal / 1000.0 * DIV_RATIO  # Reconstruct pre-divider source voltage
    t3 = t3_cal / 1000.0               # Voltage across sense shunt
    v_dut = smooth(t1 - t3, SMOOTH_WIN)
    i_ua = smooth(t3 / r_shunt * 1e6, SMOOTH_WIN)
    t3_mv = smooth(t3_cal, SMOOTH_WIN)
    g34_mv = smooth(g34_cal, SMOOTH_WIN)
    return v_dut, i_ua, t3_mv, g34_mv


def value_at_current(v, i, target, skip):
    """Linearly interpolate V_DUT where current first crosses target (I_REF_UA)."""
    idx = np.where((i >= target) & (np.arange(len(i)) >= skip))[0]
    if len(idx) == 0:
        return None
    k = idx[0]
    if k == 0:
        return float(v[0])
    i0, i1, v0, v1 = i[k - 1], i[k], v[k - 1], v[k]
    if i1 == i0:
        return float(v1)
    return float(v0 + (target - i0) * (v1 - v0) / (i1 - i0))


def classify(v, i, t3_mv, g34_mv, is_low_range):
    """Classify DUT as resistor, open, short, diode, LED, or Zener breakdown."""
    out = {
        "kind": "",
        "detail": "",
        "peak_v": float(v[int(np.argmax(i))]),
        "peak_i": float(np.max(i)),
        "r_ohm": None,
        "v_ref": None,
    }
    max_i = float(np.max(i))
    max_v = float(np.max(v))

    # Restrict linearity check to ESP32 ADC's linear operating window
    valid = (
        (t3_mv >= VALID_MIN_MV)
        & (t3_mv <= VALID_MAX_MV)
        & (g34_mv >= VALID_MIN_MV)
        & (g34_mv <= VALID_MAX_MV)
    )
    valid[:SKIP_FIRST] = False

    # 1. Check for ohmic (linear) behavior via slope fit and static-R spread
    if valid.sum() >= 8:
        vv, ii = v[valid], i[valid]
        span_v = float(vv.max() - vv.min())
        if float(ii.max() - ii.min()) > 5.0 and span_v > 0.03:
            slope, icpt = np.polyfit(ii * 1e-6, vv, 1)
            resid = float(np.max(np.abs(vv - (slope * ii * 1e-6 + icpt))))
            r_static = vv / np.maximum(ii * 1e-6, 1e-12)
            ratio = np.percentile(r_static, 90) / max(np.percentile(r_static, 10), 1e-9)
            linear = slope > 0 and resid <= max(0.03 * span_v, 0.02) and ratio <= 1.5
            if linear:
                r = float(slope)
                out["r_ohm"] = r
                if r < 150.0:
                    out["kind"] = "Short / very low resistance"
                    out["detail"] = f"R < ~{max(r, 150):.0f} Ohm (below usable range)"
                else:
                    out["kind"] = "Resistor"
                    out["detail"] = f"R = {r / 1000.0:.3f} kOhm"
                return out

    # 2. Check for open circuit / reverse-biased diode / very high resistance
    if valid.sum() < 2 or max_i < I_REF_UA:
        out["kind"] = f"Non-conducting at {I_REF_UA:.0f} uA within sweep"
        out["detail"] = f"I max = {max_i:.1f} uA at {max_v:.1f} V (open, or very high R)"
        out["peak_v"], out["peak_i"] = max_v, max_i
        return out

    if is_low_range:
        out["kind"] = "Non-linear (not a resistor)"
        out["detail"] = "use the HIGH-range result"
        return out

    # 3. Classify non-linear semiconductors by knee voltage at I_REF_UA (20 uA)
    v_ref = value_at_current(v, i, I_REF_UA, SKIP_FIRST)
    if v_ref is None:
        out["kind"] = f"Non-conducting at {I_REF_UA:.0f} uA within sweep"
        out["detail"] = f"I max = {max_i:.1f} uA at {max_v:.1f} V"
        return out

    out["v_ref"] = v_ref
    tag = f"V@{I_REF_UA:.0f}uA = {v_ref:.2f} V"
    if v_ref < 0.15:
        out["kind"] = "Short / very low resistance"
        out["detail"] = "R below ~500 Ohm (below usable range)"
        out["v_ref"] = None
    elif v_ref < 0.40:
        out["kind"] = "Schottky / Germanium diode"
    elif v_ref < 0.90:
        out["kind"] = "Silicon diode"
    elif v_ref < 1.95:
        out["kind"] = "LED (Red / Amber / Yellow, rough)"
    elif v_ref < 2.35:
        out["kind"] = "LED (Green, rough)"
    elif v_ref < 3.10:
        out["kind"] = "LED (Blue / White) or Low-V Zener"
    else:
        out["kind"] = "Zener diode (reverse breakdown)"

    if not out["detail"]:
        out["detail"] = tag
    return out


def needs_low_range(res):
    """Return True if DUT resistance is low enough to benefit from LOW-R shunt."""
    if res["kind"] == "Resistor" and res["r_ohm"] is not None and res["r_ohm"] < LOW_RANGE_BELOW_OHM:
        return True
    return res["kind"].startswith("Short")


def log_excel(label, mode, res, true_r, err, v, i):
    """Append sweep summary to Summary_Log and raw V-I points to Sweep_<N>."""
    if os.path.exists(EXCEL_FILE):
        wb = openpyxl.load_workbook(EXCEL_FILE)
        ws = wb["Summary_Log"]
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Summary_Log"
        ws.append(HEADERS)
    n = ws.max_row
    ws.append([
        n,
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        label,
        mode,
        res["kind"],
        res["detail"],
        round(res["peak_v"], 4),
        round(res["peak_i"], 3),
        round(res["r_ohm"], 1) if res["r_ohm"] is not None else None,
        round(res["v_ref"], 4) if res["v_ref"] is not None else None,
        true_r,
        round(err, 2) if err is not None else None,
    ])
    sw = wb.create_sheet(f"Sweep_{n}")
    sw.append(["V_DUT_V", "I_DUT_uA"])
    for a, b in zip(v, i):
        sw.append([round(float(a), 5), round(float(b), 4)])
    try:
        wb.save(EXCEL_FILE)
    except PermissionError:
        print(f"Close {EXCEL_FILE} in Excel and run again - could not save.")
    return n


def get_graph_path(n, label):
    """Generate a filesystem-safe, non-overwriting PNG path inside graphs/."""
    os.makedirs(GRAPHS_DIR, exist_ok=True)
    safe = re.sub(r'[<>:"/\\|?*]+', "_", label).strip().strip(".")
    base = safe if safe else f"sweep_{n}"
    path = os.path.join(GRAPHS_DIR, f"{base}.png")
    if os.path.exists(path):
        k = 2
        while os.path.exists(os.path.join(GRAPHS_DIR, f"{base}_{k}.png")):
            k += 1
        path = os.path.join(GRAPHS_DIR, f"{base}_{k}.png")
    return path


def plot_curve(n, label, mode, res, v, i, g34, img_path):
    """Plot V-I curve with optional V@20uA knee marker and save at 200 DPI."""
    plt.close("all")
    plt.figure(figsize=(8.5, 5.2), dpi=120)

    # Trim low-end ADC dead-zone points for cleaner linear resistor plots
    v_plot, i_plot = v, i
    if res["kind"] == "Resistor" or mode == "LOW":
        mask = (g34 >= PLOT_MIN_G34_MV) & (np.arange(len(v)) >= SKIP_FIRST)
        if mask.sum() >= 5:
            v_plot, i_plot = v[mask], i[mask]

    plt.plot(v_plot, i_plot, "o-", markersize=2.5, linewidth=1.5)
    if res["v_ref"] is not None:
        plt.axvline(res["v_ref"], color="gray", linestyle="--", linewidth=1.1)
        plt.scatter([res["v_ref"]], [I_REF_UA], color="red", zorder=5)

    plt.title(
        f"V-I Characteristic #{n} {label} [{mode}]\n{res['kind']} | {res['detail']}",
        fontweight="bold",
        fontsize=11,
    )
    plt.xlabel("Component voltage V_DUT (V)")
    plt.ylabel("Current I_DUT (uA)")
    plt.grid(True, linestyle="--", alpha=0.5)
    plt.tight_layout()
    plt.savefig(img_path, dpi=200)
    plt.show(block=True)


def parse_ohms(text):
    """Parse user-entered resistance strings like '10k', '470', or '1M'."""
    s = text.strip().lower().replace("ohms", "").replace("ohm", "").replace("ω", "").replace(" ", "")
    if not s:
        return None
    mult = 1.0
    if s.endswith("k"):
        mult, s = 1e3, s[:-1]
    elif s.endswith("m"):
        mult, s = 1e6, s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        return None


def main():
    cal = load_cal()
    label = input("Component label (e.g. 1N4148, 10k_Resistor, or press Enter): ").strip()
    true_r = parse_ohms(input("Reference resistance from multimeter (e.g. 10k, 4.7k; Enter to skip): "))

    # Always start in HIGH-R range for safe current limiting
    ser = open_serial()
    set_range(ser, False)
    print("Sweeping (HIGH-R range)...")
    data = run_sweep(ser)
    if data is None:
        print("No valid sweep data. Close Serial Monitor / check port and firmware.")
        ser.close()
        return
    v, i, t3, g34 = convert(data[0], data[1], cal, R_SHUNT_HIGH)
    res = classify(v, i, t3, g34, False)
    mode = "HIGH"

    # Auto-range to LOW-R shunt if a low-value resistor or short is detected
    if needs_low_range(res):
        print("Low-value resistor -> switching to LOW-R shunt (GPIO26 + 2N2222A)...")
        set_range(ser, True)
        data_l = run_sweep(ser)
        if data_l is not None:
            v_l, i_l, t3_l, g34_l = convert(data_l[0], data_l[1], cal, R_SHUNT_LOW)
            res_l = classify(v_l, i_l, t3_l, g34_l, True)
            if res_l["kind"] in ("Resistor", "Short / very low resistance"):
                v, i, g34, res, mode = v_l, i_l, g34_l, res_l, "LOW"
        set_range(ser, False)

    # Reset DAC to 0 V before closing serial port
    send(ser, "C0")
    ser.close()

    err = None
    if true_r and res["kind"] == "Resistor" and res["r_ohm"]:
        err = (res["r_ohm"] - true_r) / true_r * 100.0

    n = log_excel(label, mode, res, true_r, err, v, i)
    img_path = get_graph_path(n, label)
    print(f"\n[#{n}] {label or '(no label)'} ({mode} range)")
    print(f"Detected : {res['kind']}")
    print(f"Value    : {res['detail']}")
    print(f"Peak     : {res['peak_v']:.2f} V, {res['peak_i']:.1f} uA")
    if err is not None:
        print(f"Error    : {err:+.1f} %  (true {true_r:.0f} Ohm)")
    print(f"Logged to {EXCEL_FILE}")
    print(f"Graph saved as {img_path}")
    plot_curve(n, label, mode, res, v, i, g34, img_path)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].lower() == "cal":
        calibrate()
    else:
        main()
