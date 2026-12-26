# Vernie communication and governed robotics testing plan

**Status:** in progress; see [Results](#results). Motors have run only in the supervised V-03 test, with the robot on its back.

Goal: use an assembled LEGO BOOST Vernie as the first reference testbed for a modular, independent physical embodiment adapter. StackChan is a later interchangeable device; there is no dependency on its arrival for the initial BLE tests.

## Test sequence

| Test | Objective | Pass evidence |
|---|---|---|
| V-01 | Read-only BLE discovery, connect, enumerate GATT services, disconnect and repeat | One explicitly identified hub; LEGO service present; reproducible successful disconnection; no characteristic writes. |
| V-02 | Discover installed peripherals and read supported distance/color, tilt, encoder and battery data using a verified LEGO-aware library | Timestamped local readings with units, range/limitations and explicit unavailable states; no implicit motor actions. |
| V-03 | Supervised, bounded manual motion on supported, secured hardware | Correct direction, measured duration/stop, encoder result and no unexpected movement. Do not proceed to unrestricted motion. |
| V-04 | Local physical safety qualification | Tested manual stop, obstacle interlock, timeout, link-loss/reconnect, stale/duplicate command rejection and no automatic motion; keep live actuation disabled if fail-safe behavior cannot be verified. Proposed steps: [floor safety plan](FLOOR_SAFETY_PLAN.md). |
| V-05 | Synthetic connector and capability reference | Mock registration, scoped capability declaration, correlated simulated outcomes and denial without real data or hardware side effects. |
| V-06 | Governed read-only real observation | Scoped authenticated non-mock runtime, fresh observation with provenance, authorized subscription if supported and no physical effects. |
| V-07 | Bounded governed movement | Independently validated local safety, synthetic validation, explicit bounded human approval, authority/policy/trust/confidence recheck, one permitted effect and traceable outcome. Rejected or stale requests cause zero new movement. |

## First session (V-01)

1. Confirm the intended BOOST Move Hub is powered on with healthy batteries. Close other controlling applications and enable the computer's BLE radio.
2. Run the README scan command. If multiple candidates appear, identify the intended hub by observation (turning it off and on as needed). Never select a neighbor's device.
3. Run the probe against only the intended hub. Confirm its LEGO GATT service and clean disconnect.
4. Repeat with the same device, then with the hub off or another session occupying it. Record failure honestly; reconnect must not cause motion. These tests do not write motor controls or change firmware.
5. If unable to discover or connect, troubleshoot power, distance, permissions, competing BLE connections and the official Powered Up app without modifying firmware unnecessarily.

V-02 is subsequent work: evaluate a supported version of pylgbst and confirm sensor/firmware compatibility. Prioritize actual measured telemetry over assumptions. Do not infer a calibrated distance from an uncalibrated relative sensor.

## Motor test (V-03)

The robot lies on its back, so its tracks turn in the air and it cannot drive off. One person does this beside the robot; nobody else should be handling it.

**Set up**
1. Lay the robot on its back in the middle of a table or on the floor. Both tracks must turn freely: if one touches the surface, prop the body up.
2. Keep fingers, hair, sleeves and cables away from the tracks and gears.
3. Keep a hand near the green button. Switching the hub off is the last resort if anything looks wrong.

**Run** `python -m poly_robotics.motor_bench`. It asks three safety questions and for a typed phrase with a code that changes every run, then connects. It needs a real terminal, so do not pipe or redirect it; copy the report from the screen. Each step waits for Enter, and keys pressed earlier are ignored:

| Step | Movement | Passes when |
|---|---|---|
| 1 to 4 | Forward, reverse, then the tracks opposite ways as in a left and a right turn: 10 percent for 0.5 seconds each | The hub reports completion, both counters moved at least 10 degrees the right way and then stayed still, and the operator, standing at its head, saw the tracks move the same way. This shows how the tracks run, not that the robot turns |
| 5 | Forward for 1 second, with a stop sent after 0.3 seconds | The run is reported as stopped, both tracks turned less than 80 percent of the full distance, and the operator saw them stop early |

**Limits in force.** At each step the tilt reading must show the robot on its back. Movement permission lasts five minutes and ends on any disconnection. The driver refuses more than 20 percent or 1 second. The hub times each movement itself. The test ends at the first step that does not pass, and brakes before disconnecting. Stopping sends three brake messages, each with its own time limit, so one that hangs does not hold back the others. If a movement message is still on its way, the brakes go out at once and again behind it, and the stop is not confirmed before that (all shown on simulated hubs only). If the link is lost it cannot brake; only the hub's own timer or its button can stop the motors.

**Not shown by this test:** driving on the floor, distance or speed, obstacle stops, or what the motors do if the link drops mid-movement. Those belong to V-04.

## Results

| Test | Date | Result | Not covered |
|---|---|---|---|
| V-01 | 2026-12-24 | Partial pass. Windows 11, Bleak 3.1.0, one Move Hub: 3 of 3 `probe` runs connected, found the LEGO service and disconnected, with no characteristic writes. One scan shortly before found no hub; cause not confirmed. | Hub switched off or in use by another session. |
| V-02 | 2026-12-24 | Pass, with limits (see the runs below). First run: three samples from one Move Hub at rest, motors blocked. All eight quantities were available. In the samples kept: distance 9 steps, color none, pitch 12 and roll 0 degrees, both motor counters -1 degree, battery 100 percent, 8.86 volts (nominal scaling). | Accuracy of any reading; readings while driving; a link lost during a reading on real hardware. |
| V-03 | 2026-12-26 | Pass, with limits (third and fourth runs, see below). One Vernie on its back, commits `a468c78` and `866ea23`, 10 percent speed: forward, reverse, tracks opposite ways as in each turn, and an early stop all did what was asked, by both the counters and the operator. | A turn or any driving on the ground; movement duration, which was not timed; other speeds; obstacle stops; a link lost while moving. |
| V-05 | 2026-12-24 | Partial pass, synthetic only. Against a CCP host in mock mode (`0e3e9df`, protocol 0.3), two simulated robots signed in with their own credentials and declared versioned capabilities. A separate client saw 10 with the first robot, 8 with its sensor unplugged, 10 again, 1 after the link was lost, 4 with the other body and 0 at the end. A drive request from a client not registered to invoke was refused as `outside_session_scope`; no simulated movement ran. A host in standard mode was refused before any credential was sent. | Requests and outcomes through CCP, which it does not support yet (see [findings](CCP_FINDINGS.md)); revoking a credential on a real host. |

**V-02 hands-on run (2026-12-24).** 46 seconds, about one sample a second, firmware 2.0.00.0017, motors blocked, link held throughout. A person moved things by hand; their actions were not logged against the clock.

- Parts reported: built-in motors on A and B, vision sensor on C, external motor on D, tilt and voltage sensors.
- Distance fell from 7 to 1 and rose again, twice. Color read red only at step 1; it read none at every greater distance.
- The port A counter ("left" by assumption) moved from -1 to 49 degrees. The port B counter did not change. The operator reported turning only the robot's own left track. A repeat on 2026-12-26 agreed that port A is the left track. Which way counts as forward is unverified.
- Pitch stayed between -84 and -90 degrees and roll between 0 and 3, unlike the 12 degrees in the earlier run, so the hub was in a different orientation. This reading stops at 90 degrees, so with the hub upright it is a poor measure of the robot leaning. The operator leaned the robot forward and to its own right, not left as first asked. Tilt axes remain unverified. Since this run, lean is computed from raw gravity readings and is unavailable until the `mounting` check has measured how the hub sits.

**Mounting check (2026-12-24).** One assembled Vernie, moved by hand, motors blocked.

- Raw gravity at rest (1, -63, 4), leaning forward (1, -58, -27), leaning to its left (29, -57, 4). So the hub's -y points up, +z forward and -x to the robot's left. These three are consistent with a right-handed sensor.
- Computed lean: rest -4 pitch and -1 roll; forward 25 pitch; left -27 roll. The poses were held at about 30 degrees by eye, so accuracy is not established.
- Turning the left track forward by hand changed only port A, by 32 degrees; the right track only port B, by 28. Both count up when turned forward. The sides agree with the 2026-12-26 check. That the motors drive forward at positive speed was confirmed later by V-03.

**Live lean and unplug check (2026-12-24).** Same robot, `vernie` mounting, moved by hand, motors blocked. Two recordings, 75 and 40 seconds; the link held in both.

- Upright read about -4 pitch and -1 roll. Leaning to its left read -30 to -32 roll, to its right 26 to 31.
- In the first recording the forward lean was not captured, probably because it came before recording began. In the second, with an upright pause between, forward read about 71 pitch and back about -75. The leans were not measured with an instrument.
- Beyond roughly 60 degrees of pitch, roll is reported as unknown, by design: too little gravity is left on that axis to tell. The reason given is `implausible_reading`, which does not say so clearly.
- Unplugging the vision sensor: one sample read unknown, then distance and color were unavailable (`not_attached`) while lean and battery kept reading. Both returned by themselves within one sample of plugging it back in.

**Motor test (2026-12-25).** One run of `motor_bench` at commit `d3eb978`, firmware 2.0.00.0017, robot on its back, 10 percent speed. Reported by the operator from their terminal. Counter changes are in degrees:

| Step | Port A | Port B | Outcome |
|---|---|---|---|
| Forward, 0.5 s | 130 | 132 | Completed, then still |
| Reverse, 0.5 s | -150 | -120 | Completed, then still |
| Asked for left, 0.5 s | -138 | 130 | Completed, then still |
| Asked for right, 0.5 s | 128 | -130 | Completed, then still |
| Forward, 1 s, stopped early | 78 | 72 | Stopped, then still |

- Positive speed drives both tracks forward.
- **What the operator saw did not settle the turns.** They answered yes to both turn questions, then reported that the robot seemed to turn the opposite way to the one asked for. See the second run and the check below.
- The early stop was sent 0.3 seconds after the movement was accepted. The tracks covered 30 and 27 percent of the distance estimated for the full second (twice the forward step), so they stopped well before the hub's own timer would have ended the run.
- All three brake messages were accepted 474 ms after the stop was asked for. The short travel suggests the first one took effect sooner, but the time to standstill was not measured.
- In reverse port A turned 25 percent further than port B. The second run did not repeat this.
- An earlier attempt the same day refused to start because the scan found more than one possible hub. It ran once the hub was named with `--address`. The other device was not identified.

**Second motor test (by 2026-12-26).** Commit `50aa870`, which had wrongly swapped the two ports. Same setup. Forward turned port A 134 and port B 136 degrees; reverse -130 on both. Asked for left, port A turned 130 and port B -138, the opposite of the first run. The operator again saw a right turn, answered no, and the test ended there as designed. Opposite track movements looked like the same turn, so turns cannot be judged with the robot on its back. The question now asks only which way each track moves.

**Third motor test (2026-12-26).** Commit `a468c78`, with port A as the left track again and questions that ask which way each track moves as seen from the robot's head. All five steps passed. Counter changes in degrees:

| Step | Left (port A) | Right (port B) |
|---|---|---|
| Forward, 0.5 s | 134 | 134 |
| Reverse, 0.5 s | -128 | -130 |
| As in a left turn, 0.5 s | -138 | 128 |
| As in a right turn, 0.5 s | 120 | -130 |
| Forward, 1 s, stopped early | 80 | 76 |

The operator confirmed that in the left-turn step the track on their left moved toward them and the other away, which supports port A being the left track. The early stop covered 30 and 28 percent of the estimated full distance; its brake messages were again accepted after 474 ms.

**Fourth motor test (2026-12-26).** Commit `866ea23`, after the stopping code changed: a time limit for each brake message, and a second braking behind a movement message that is still on its way. All five steps passed. Counter changes in degrees, left then right: forward 134 and 134, reverse -130 and -131, as in a left turn -136 and 133, as in a right turn 132 and -130, early stop 76 and 72.

The early stop covered 28 and 27 percent of the estimated full distance, about as in the earlier runs. Its brake messages were accepted after 653 ms, against 474 ms before; one run does not show why. No message was seen to hang, so the new handling of stuck messages is still shown on simulated hubs only.

**Left and right checks.** By hand, motors blocked, link held throughout.

- **2026-12-26, robot on its back** (raw gravity z about 63). The operator rolled only the track by their left hand, three times, and says the robot's head was closest to them, so their left was its left. Port A went from 185 to 609 degrees; port B did not change.
- **2026-12-25, robot on its tracks.** The operator was asked to turn it counterclockwise, then clockwise, then push it forward. Port A and B changed by 125 and -226, then -150 and 154, then 198 and 206. If the order was as asked, port A would be the right track. The order was never confirmed.

**Port A is taken as the left track:** all three checks that rolled single tracks agree. The one disagreeing recording is unexplained; turning the robot the other way first would account for it. The `vernie` settings are back to this. It still needs confirming with a turn on the ground.

**Dropped connections (2026-12-24).** Before the V-02 pass the hub ended each connection about 0.1 seconds after accepting it, at good signal strength. The batteries were replaced and the hub's Windows pairing was removed together, after which the connection held. Which of the two fixed it is not known. The hub also stopped being found soon after some sessions and needed its button pressed.

V-02 uses this project's own small message set (`src/poly_robotics/drivers/lwp.py`), written from the public protocol, in place of pylgbst, so that every message sent can be checked against a list.

## Not claimed about the hardware

- **Motors:** forward, reverse, opposite tracks and an early stop were shown at 10 percent, with the tracks off the ground. No turn has been seen on the ground. Driving under load, actual speed, stopping distance and behavior after a lost link are unproven.
- **Measurements:** no reading is calibrated. Distance is in coarse sensor steps, voltage uses nominal scaling, and motor counters are not a travelled distance.
- **Identity:** a LEGO service or a hub name does not prove the exact model.
- **Left and right:** roll and the track sides rest on a person naming the robot's left. One recording disagrees, so confirm them before driving on the floor.
- **Mounting:** the hub reports what is plugged in, not where it is mounted or what it turns.
- **Safety:** there is no obstacle stop, fall protection or qualified emergency stop.
- **Other devices:** no StackChan, M5Stack or other robot is supported. The second body is simulated.

## Local evidence

For each test, record the ID, date, software/firmware version when known, setup, expected and observed result, pass/fail/blocked, repeatable commands and limits. Keep raw logs local (for example `.local/`), redact Bluetooth addresses, private IDs and credentials before sharing summaries. CI is synthetic; do not describe CI as proving actual hardware behavior.

## References

- [Bleak](https://github.com/hbldh/bleak)
- [LEGO Wireless Protocol](https://lego.github.io/lego-ble-wireless-protocol-docs/)
- [pylgbst (candidate for sensor/actuator diagnostics)](https://github.com/undera/pylgbst)
- [LEGO BOOST 17101 instructions](https://www.lego.com/en-us/service/building-instructions/17101)
- [Pybricks (evaluate only if required)](https://pybricks.com/)
