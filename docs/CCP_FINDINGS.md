# What this integration found in CCP's connector interface

Notes for a separate, vendor-neutral review in the CCP repository. Nothing here changes CCP. Checked against CCP `0e3e9df` (2026-12-24), connector protocol 0.3, in mock mode.

1. **CCP cannot run an operation on a connected device.** CCP documents that a registered client's declared capabilities are claims and cannot yet be invoked through the host; mock mode runs only providers inside the host process. So V-05's correlated simulated outcomes cannot go through CCP yet, only through this project's adapter. Related: CCP-57.
2. **Availability can only be declared by opening a session.** When a sensor is unplugged, the connector must open a new session, which replaces the old one. There is no message to update a declaration.
3. **A declaration has no reason or time.** It carries a capability id and version. "Unavailable because it is unplugged" and "never had one" look the same: the capability is absent. CCP has a capability availability schema, but no connector message carries it.
4. **Discovery does not say which device offers a capability.** This is deliberate in CCP. With two robots connected, a client sees one merged list and cannot tell which robot has which part.
