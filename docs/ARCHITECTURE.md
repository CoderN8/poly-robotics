# Architecture

## Separation

CCP is the general-purpose control plane: it defines the authenticated/versioned connector boundary, authorization, policy, trust, confidence, governed context and audit. This project is an external client of that boundary, not a CCP internal module.

```text
future CCP host <-> Poly robotics connector (external)
                         |
                 device-neutral mobility adapter
                         |
                 replaceable physical driver
                         |
                 physical device and local safety
```

Local BLE diagnostics and sensor reading exist. The adapter is tested with simulated bases. The LEGO driver's movement and stop code is tested with a synthetic hub and has run on hardware only in the supervised V-03 test with the robot on its back. Only the supervised motor test arms it; nothing in the diagnostic CLI or the CCP connector can. The CCP connector declares a simulated robot's available capabilities to a mock host; CCP cannot send it commands yet (see [findings](CCP_FINDINGS.md)). Telemetry streaming, qualified safety controller, StackChan and other drivers are not yet implemented. Avoid prematurely inventing canonical schemas; use CCP's published interfaces when they are available and reviewed.

A future adapter should declare independently authenticated device identity, versioned capabilities and current availability; distinguish observations from inferences and action requests; correlate actual outcomes; represent unavailable or unknown data honestly. Hardware-specific details remain external to CCP. Generic integration requirements discovered by this project can become separate, reviewed CCP proposals.

## Safety boundaries

Mock CCP must never connect to real hardware, use private data or cause physical effects. Live hardware diagnostics are local, explicit and supervised. Real actuator commands remain disabled in CCP until non-mock governance, approval and independent device-side safety are validated. Emergency stopping must not rely on the network or AI; device-side vetoes override movement authorization.

## Structure

- `src/poly_robotics/ble.py`: candidate discovery and GATT inspection; no motor writes.
- `src/poly_robotics/telemetry.py`: reads parts and sensors; never arms movement.
- `src/poly_robotics/contract.py`, `mobility.py`, `adapter.py`: draft device-neutral boundary.
- `src/poly_robotics/drivers/`: LEGO messages and write filter, BLE link, LEGO driver, simulated bases.
- `src/poly_robotics/motor_bench.py`: supervised motor test, run on its own by the person beside the robot.
- `src/poly_robotics/lost_link_test.py`: supervised lost-link test, run the same way. It drops the link on purpose, without braking.
- `src/poly_robotics/ccp/`: connector protocol client, simulated-device connector and demo.
- `src/poly_robotics/cli.py`: explicit local commands and JSON output.
- `tests/`: deterministic fake-device tests only.
- `docs/TEST_PLAN.md`: staged acceptance and evidence.
