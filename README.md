# Poly Robotics

An independent robotics adapter and reference integration for the Cognitive Control Plane (CCP). Poly Robotics develops interchangeable physical devices and validates the CCP connector boundary without introducing vendor-specific robotics code into CCP itself.

## Current milestone: Vernie BLE discovery
The first prototype is LEGO BOOST Vernie (Creative Toolbox 17101). The CLI discovers candidate hubs, verifies a Bluetooth LE connection and the LEGO GATT service, and reads attached parts and sensors. It does not move motors or flash firmware; a separate, supervised motor test does move them. Only simulated robots can be shown to CCP, and only to a host in mock mode.

### Windows setup (PowerShell)
Requires Python 3.11 or newer, Git and a BLE-capable computer.

```powershell
git clone git@github.com:CoderN8/poly-robotics.git
cd poly-robotics
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m poly_robotics scan
.\.venv\Scripts\python.exe -m poly_robotics probe
```

Use whichever Python 3.11+ interpreter you have installed when creating the virtual environment. On macOS/Linux, use `python3 -m venv .venv` and `.venv/bin/python` for the remaining commands.

Before scanning, close any phone/tablet app connected to the hub, enable Bluetooth on the computer, power Vernie on, and keep it nearby. If multiple possible hubs are found, identify your intended hub and run:

```powershell
.\.venv\Scripts\python.exe -m poly_robotics probe --address "HUB_ADDRESS_FROM_SCAN"
```

The scan output is local and may contain Bluetooth identifiers. Redact addresses before sharing. A successful probe verifies communication with a LEGO service, not the exact device model, sensor values or motor behavior.

### Read the sensors
```powershell
.\.venv\Scripts\python.exe -m poly_robotics sensors --build vernie --samples 3
```

This lists what is plugged into the hub and reads distance, color, tilt, motor rotation, battery and voltage. Unlike `scan` and `probe`, it writes to the hub: small requests for values. The driver sends only an exact list of such requests and refuses motor messages, because this command never arms supervised live mode. Readings are uncalibrated, and a missing sensor is reported as unavailable. The hub turns itself off when idle; press its green button if it is not found.

### Check how the hub is mounted
```powershell
.\.venv\Scripts\python.exe -m poly_robotics mounting
```

This asks you to lean the robot and turn its tracks by hand, and reports which hub axis points up, forward and left and which way each track counts. Lean (pitch and roll) needs this: `--build vernie` uses the values measured on our Vernie, and without a build it is unavailable. Check again after rebuilding. The robot does not move by itself.

### Supervised motor test
**This moves real motors.** Follow [V-03](docs/TEST_PLAN.md#motor-test-v-03) and run it yourself, beside the robot. Never leave it to an agent or a script: it refuses piped input, but it cannot tell who is typing.

```powershell
.\.venv\Scripts\python.exe -m poly_robotics.motor_bench
```

### Show simulated robots to CCP
Needs Node.js 22 or later and a current CCP checkout that speaks connector protocol 0.3. No robot or Bluetooth is used. The host registers clients only when it starts, so pass it this project's three registrations. In a first terminal, from this repository, with CCP in a neighboring folder:

```powershell
$r = .\.venv\Scripts\python.exe -m poly_robotics ccp-demo --show-registrations
npm --prefix ..\cognitive-control-plane ci
npm --prefix ..\cognitive-control-plane run build
node ..\cognitive-control-plane\dist\src\runtime\cli.js --mock --register $r[0] --register $r[1] --register $r[2]
```

In a second terminal:

```powershell
.\.venv\Scripts\python.exe -m poly_robotics ccp-demo --credentials ..\cognitive-control-plane\.ccp-local\clients
```

The report lists what CCP sees as a robot connects, loses its sensor, gets it back, drops out and is replaced by a different body. It also shows that a request to drive without permission is refused. The connector refuses real drivers, other computers and hosts that are not in mock mode. Stop the host with Ctrl+C, which also removes the credential files.

### Tests
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
Unit tests use fake Bluetooth devices; they require no robot and establish no live connections.

## Architecture
- Device diagnostics, vendor-specific drivers, physical safety and the eventual CCP-facing connector live **in this repository**, not in CCP core.
- CCP remains the authority for permissions, trust, confidence, decision lifecycle, scoped context and audit.
- A device's local safety rules can veto a command regardless of a CCP approval.
- Synthetic proof never implies live hardware qualification.

See [testing plan](docs/TEST_PLAN.md) for the staged roadmap and exit criteria. See [architecture](docs/ARCHITECTURE.md) for responsibilities and non-goals.

## License
Apache License 2.0; see [LICENSE](LICENSE). Third-party libraries, hardware names and any separately licensed materials retain their own terms. This project is independent and is not affiliated with or endorsed by LEGO, M5Stack or other vendors. No personal identity assets or private vault contents belong in the repository.
