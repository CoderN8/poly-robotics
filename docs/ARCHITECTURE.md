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

Only the first local, non-actuating BLE diagnostic exists at this milestone. The future connector, adapter, telemetry streaming, simulation, safety controller, StackChan and other drivers are not yet implemented. Avoid prematurely inventing canonical schemas; use CCP's published interfaces when they are available and reviewed.

A future adapter should declare independently authenticated device identity, versioned capabilities and current availability; distinguish observations from inferences and action requests; correlate actual outcomes; represent unavailable or unknown data honestly. Hardware-specific details remain external to CCP. Generic integration requirements discovered by this project can become separate, reviewed CCP proposals.

## Safety boundaries

Mock CCP must never connect to real hardware, use private data or cause physical effects. Live hardware diagnostics are local, explicit and supervised. Real actuator commands remain disabled in CCP until non-mock governance, approval and independent device-side safety are validated. Emergency stopping must not rely on the network or AI; device-side vetoes override movement authorization.

## Structure

- `src/poly_robotics/ble.py`: candidate discovery and GATT inspection; no motor writes.
- `src/poly_robotics/cli.py`: explicit local commands and JSON output.
- `tests/`: deterministic fake-device tests only.
- `docs/TEST_PLAN.md`: staged acceptance and evidence.
