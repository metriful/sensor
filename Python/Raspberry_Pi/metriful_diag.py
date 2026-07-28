#!/usr/bin/env python3
"""
Metriful MS430 Full Diagnostic Suite
--------------------------------------------------
Tests Pi <-> Metriful MS430 GPIO status & I2C reachability,
WITHOUT touching the I2C pin function (ALT0) of GPIO2/GPIO3.

- Added bus.close() at the end.
- After the reset command, the script now polls READY_PIN instead of
  using a fixed delay (Metriful pulls READY LOW when ready).
"""

import sys
import time
import shutil
import subprocess
import RPi.GPIO as GPIO
import smbus

# Metriful pinout & configuration (BCM numbering)
LIGHT_INT_PIN = 4    # BOARD Pin 7
SOUND_INT_PIN = 14   # BOARD Pin 8
READY_PIN = 17        # BOARD Pin 11
SDA_PIN = 2           # BOARD Pin 3  (info only, NOT touched via GPIO)
SCL_PIN = 3           # BOARD Pin 5  (info only, NOT touched via GPIO)

METRIFUL_I2C_ADDR = 0x71
RESET_CMD = 0xDA
PARTICLE_SENSOR_SELECT_REG = 0x07
PARTICLE_SENSOR_OFF = 0x00

READY_TIMEOUT_S = 1.0  # max. wait time for READY after reset

GPIO.setwarnings(False)
GPIO.setmode(GPIO.BCM)


def print_header(title):
    print("\n" + "=" * 50)
    print(f"  {title}")
    print("=" * 50)


print_header("METRIFUL MS430 FULL DIAGNOSTIC SUITE")

# Tracks the outcome of each check for the final summary.
# Value is True (pass), False (fail), or None (skipped / not applicable).
results = {
    "sda_scl_pins": None,
    "ready_pin_idle": None,
    "i2c_reachable": None,
    "reset_write": None,
    "ready_after_reset": None,
    "particle_select_write": None,
}

# -------------------------------------------------------------
# 1. TEST: SDA/SCL pin function & level (read-only, no GPIO.setup!)
# -------------------------------------------------------------
print("\n[1/4] Checking SDA/SCL pin function & level (non-invasive)...")

if shutil.which("raspi-gpio") is None:
    print("    [INFO] 'raspi-gpio' not found (apt install raspi-gpio).")
    print("    -> Test 1 skipped to avoid risking the I2C bus.")
else:
    try:
        out = subprocess.run(
            ["raspi-gpio", "get", "2,3"],
            capture_output=True, text=True, check=True
        )
        print(f" {out.stdout.strip()}")

        # raspi-gpio reports the I2C function as "func=SDA1"/"func=SCL1"
        # (ALT0 is just the internal name, see "alt=0" in the output),
        # NOT as "func=ALT0" -> the previous check was a false positive.
        line0, line1 = out.stdout.splitlines()[0], out.stdout.splitlines()[1]
        sda_ok = "func=SDA1" in line0 and "level=1" in line0
        scl_ok = "func=SCL1" in line1 and "level=1" in line1

        if sda_ok and scl_ok:
            print("    [OK] SDA/SCL on I2C function (SDA1/SCL1) with HIGH level -> VPU/pull-ups active.")
            results["sda_scl_pins"] = True
        else:
            print("    [WARNING] SDA/SCL not on I2C function or level LOW -> check VPU/pull-ups!")
            results["sda_scl_pins"] = False
    except subprocess.CalledProcessError as e:
        print(f"    [ERROR] raspi-gpio failed to read pins: {e}")
        results["sda_scl_pins"] = False

# -------------------------------------------------------------
# 2. TEST: GPIO interrupt & READY pins
# -------------------------------------------------------------
print("\n[2/4] Checking status pins (LIT, SIT, RDY)...")
GPIO.setup(LIGHT_INT_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)
GPIO.setup(SOUND_INT_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)
GPIO.setup(READY_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)

rdy_state = GPIO.input(READY_PIN)
lit_state = GPIO.input(LIGHT_INT_PIN)
sit_state = GPIO.input(SOUND_INT_PIN)

print(f" -> READY (GPIO 17 / Pin 11): {rdy_state}")
print(f" -> LIT   (GPIO 4  / Pin 7) : {lit_state}")
print(f" -> SIT   (GPIO 14 / Pin 8) : {sit_state}")

# READY is active-low on the Metriful MS430 (open-drain with pull-up):
# the board pulls the line LOW as soon as it is ready.
if rdy_state == 0:
    print("    [OK] READY is LOW (0) - board is ready.")
    results["ready_pin_idle"] = True
else:
    print("    [WARNING] READY is HIGH (1) - board is busy/blocked or in reset!")
    results["ready_pin_idle"] = False

# -------------------------------------------------------------
# 3. TEST: I2C reachability (ping address 0x71)
# -------------------------------------------------------------
print("\n[3/4] Checking I2C SMBus reachability (0x71)...")
i2c_ok = False
bus = None
try:
    bus = smbus.SMBus(1)
    bus.read_byte(METRIFUL_I2C_ADDR)
    print(f" -> [OK] SMBus 1 -> Metriful MS430 responds at address 0x{METRIFUL_I2C_ADDR:X}.")
    i2c_ok = True
    results["i2c_reachable"] = True
except Exception as e:
    print(f" -> [ERROR] I2C access failed: {e}")
    results["i2c_reachable"] = False

# -------------------------------------------------------------
# 4. TEST: Register write test (reset & particle select)
# -------------------------------------------------------------
if i2c_ok:
    print("\n[4/4] Checking register write access...")

    # Reset
    try:
        bus.write_byte(METRIFUL_I2C_ADDR, RESET_CMD)
        print(" -> Reset command (0xDA): [SUCCESS]")
        results["reset_write"] = True
    except Exception as e:
        print(f" -> Reset command (0xDA): [FAILED] -> {e}")
        results["reset_write"] = False

    # Instead of a fixed sleep(0.1): poll READY_PIN (board pulls READY
    # LOW again once it's ready after the reset)
    print("    Waiting for READY after reset...")
    t0 = time.monotonic()
    ready_after_reset = False
    while time.monotonic() - t0 < READY_TIMEOUT_S:
        if GPIO.input(READY_PIN) == 0:
            ready_after_reset = True
            break
        time.sleep(0.01)

    elapsed_ms = (time.monotonic() - t0) * 1000
    if ready_after_reset:
        print(f"    [OK] READY reached after {elapsed_ms:.0f} ms.")
        results["ready_after_reset"] = True
    else:
        print(f"    [WARNING] READY not reached within {READY_TIMEOUT_S*1000:.0f} ms "
              f"(last state after {elapsed_ms:.0f} ms).")
        results["ready_after_reset"] = False

    # Particle Select register via write_i2c_block_data (Metriful standard)
    try:
        bus.write_i2c_block_data(METRIFUL_I2C_ADDR, PARTICLE_SENSOR_SELECT_REG, [PARTICLE_SENSOR_OFF])
        print(" -> Particle Select (write_i2c_block_data): [SUCCESS]")
        results["particle_select_write"] = True
    except Exception as e:
        print(f" -> Particle Select (write_i2c_block_data): [FAILED] -> {e}")
        results["particle_select_write"] = False
else:
    # Test 4 could not run at all because I2C wasn't reachable in test 3.
    results["reset_write"] = False
    results["ready_after_reset"] = False
    results["particle_select_write"] = False

if bus is not None:
    bus.close()

GPIO.cleanup()

# -------------------------------------------------------------
# SUMMARY: GO / NOGO
# -------------------------------------------------------------
# None (skipped, e.g. raspi-gpio missing) does not count against the
# result since it doesn't say anything about the hardware itself.
failed_checks = [name for name, value in results.items() if value is False]
skipped_checks = [name for name, value in results.items() if value is None]
overall_ok = len(failed_checks) == 0

print("\n" + "=" * 50)
if overall_ok:
    print("  DIAGNOSTICS FINISHED: OK (GO)")
else:
    print("  DIAGNOSTICS FINISHED: NOT OK (NOGO)")
print("=" * 50)

if failed_checks:
    print("  Failed checks:")
    for name in failed_checks:
        print(f"    - {name}")
if skipped_checks:
    print("  Skipped checks (not counted):")
    for name in skipped_checks:
        print(f"    - {name}")

print("=" * 50 + "\n")

sys.exit(0 if overall_ok else 1)
