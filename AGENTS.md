# Repository operating guidelines

Poly Robotics is an independent reference integration for Cognitive Control Plane (CCP). It is not part of CCP core.

## Boundaries
- Keep physical adapters, driver code, robotic capability semantics, simulations, UI, safety controls and hardware tests here. Consume CCP through its documented versioned interfaces; never modify CCP or a private vault from this repository.
- If an integration reveals a generally applicable CCP gap, document it for separate review instead of adding device-specific concepts to canonical CCP schemas.
- Capability discovery is not authority. Do not enable external effects on the basis of registration, trust, inferred intent, or a model response.
- Mock integration and automated CI must be entirely synthetic. No actual hardware connections, private data, external actions, firmware changes or credentials in CI.
- Do not add motor writes to the discovery CLI. Real motion is a later, separately reviewed capability; use supervised tests, bounded motion and deterministic, locally enforced stopping. Do not assume disconnect stops a motor.
- Never capture or publish private vault contents, identity assets, secrets, Bluetooth addresses, private logs, raw recordings or unrelated personal information. Store local evidence in ignored directories, redact before sharing, and do not commit third-party assets without appropriate permissions.
- Preserve upstream licenses and attribution. The repository's original code is Apache-2.0.

## Workflow
- Read README and docs/TEST_PLAN.md before implementation. Work on a branch and link changes to test IDs. Report tests actually run; distinguish synthetic tests and real hardware validation.
- Keep changes small and add deterministic tests. Run python -m unittest discover -s tests -v after installing the package.
- No dependency on CCP runtime or live action execution until a separately reviewed non-mock integration is available.
