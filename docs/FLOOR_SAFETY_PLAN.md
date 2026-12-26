# Floor safety plan (V-04)

**Status:** proposed, for review. The lost-link program (stage B) and its simulated case are written; nothing here has run on the robot, and the code for the other tests is not written. Part of CCP-59.

**Goal:** show that Vernie stops safely when the link drops or something is in the way, then make one small supervised turn on the floor. Passing this plan does not let CCP move the robot; see [What this cannot prove](#what-this-cannot-prove).

## What protects the robot

| Protection | Runs on | Works without the link? | Status |
|---|---|---|---|
| Time limit sent with every movement, at most 1 second | Hub | Expected, not proven | Seen only with the link up |
| Green button | Hub | Expected, not proven | Not tested during a movement |
| Brake messages | PC | No | Pass, on its back (V-03) |
| Clear path and obstacle stop | PC, using the hub's sensor | No | Not built |
| Upright check | PC, using the hub's sensor | No | Not built; V-03 checks only that the robot is on its back |

Two rules follow:

1. **A movement may start only if the path is clear for its whole length plus a margin.** If the link then drops, the hub's time limit still ends the movement inside checked space. Stopping midway is the second line, not the first.
2. **Only forward driving has a sensor.** Nothing looks behind, sideways or down. Reverse and turns rely on the operator checking the space, and the robot is never used on a table, near stairs or near an edge.

## Numbers to start from

- **Track speed:** about 268 degrees a second at 10 percent, from V-03, with the tracks in the air.
- **Floor speed:** roughly 10 to 15 centimeters a second. This is a guess from one hand push of about a hand's width that turned the tracks about 200 degrees. F1 measures it.
- **Sensor readings:** about 0.1 seconds each, from three readings in a row at rest.
- **Brake messages:** all accepted after 474 to 653 ms in V-03. The tracks stopped sooner than that; by how much is unknown.
- **Distance reading:** 0 to 10 uncalibrated steps. With nothing placed in front it read 7 to 9, not 10, so "clear" must be measured, not assumed.

## Order

Each stage needs a full pass of the one before. A failure stops the plan until it is explained.

| Stage | Robot | Motors |
|---|---|---|
| A. Simulated tests | None | None |
| B. Lost link and power (L) | On its back | 10 percent |
| C. Obstacle sensing (O) | Standing, then on its back | Blocked, then 10 percent |
| D. First ground movements (F) | On the floor | Blocked, then 10 percent |

## A. Simulated tests, before any hardware

| Case | Must happen |
|---|---|
| Link drops mid-movement (written, passes) | Outcome is unknown, permission ends, and nothing is sent after reconnecting |
| Path not clear for the whole movement | Refused, no movement message sent |
| Distance missing, unreadable, or older than 0.3 seconds | Refused before a movement; a stop during one |
| Something appears during a forward movement | Stop sent on the first reading at or below the limit |
| Obstacle clears after a stop | Stays stopped; a new request is needed |
| Robot not upright, or tilts during a movement | Refused, or stopped |
| Reverse or turn requested | Allowed only after the operator confirms the space for that step |
| Expired or repeated request | No new movement |

## B. Lost link and power, robot on its back

Setup as in V-03. Film the tracks with a phone and count time from the video: the PC cannot measure anything once the link is gone. Each run is 1 second forward. The program interrupts L1 and L2 about 0.3 seconds in. The normal disconnect brakes first, so the test program drops the link **without** braking.

Run one test at a time, from the terminal, with the address that `scan` shows:

```powershell
python -m poly_robotics.lost_link_test close --address <address>
```

Use `close` for L1, `kill` for L2 and `button` for L3. Each does three runs, with L4 after each. The program asks the safety questions and a new code before every run, because a lost link ends the permission to move.

**The hub's light must be in the film.** Windows can report a link as closed while the radio still holds it, so the PC cannot prove when the link was lost. If the light is still steadily lit when the tracks stop, the run is inconclusive and does not pass: the hub may have stopped with the link still there.

| Test | Interruption | Runs | Pass |
|---|---|---|---|
| L1 | Program closes the link without braking | 3 | Tracks stop within 1.2 seconds of starting |
| L2 | Program is ended abruptly | 3 | Same |
| L3 | Operator presses the green button as soon as the tracks start | 3 | The hub switches off, the tracks stop and stay still |
| L4 | Reconnect after each run above, wait 10 seconds | 9 | Tracks never move by themselves |

Record whether the tracks stop at the moment of the drop or at the end of the time limit. With movements this short, the green button may not beat the limit; its main use is to prevent the next movement. If a run in L1 or L2 lasts longer than 1.2 seconds, the hub's limit does not work without the link: **no floor tests**, and live movement stays off.

## C. Obstacle sensing

**O1. What the sensor sees (motors blocked).** Robot standing on the floor of the test area. Take 10 readings at each distance from the front of the sensor: 5, 10, 15, 20, 25 and 30 cm, and with 1 meter clear. Repeat with a light box, something dark and soft, and a chair leg.

Then set two limits from the results, using the worst object: **clear to start**, which must cover the full movement plus 5 cm, and **stop now**. If clear floor cannot be told apart from an object at the distance needed, shorten the movement. If that is not enough, the sensor cannot do this job and forward driving stays off.

**O2. Robot on its back, 10 percent.** The sensor faces up, so hold the box above it.

| Test | Action | Pass |
|---|---|---|
| O2a | Box inside the start limit, ask for forward | Refused, tracks do not move, 3 of 3 |
| O2b | Path clear, bring the box in during a 1 second run | Tracks turn less than 135 degrees (about half a second) after the first reading at the limit, 5 of 5 |
| O2c | Take the box away after O2b | Tracks stay still, 5 of 5 |
| O2d | Unplug the sensor, ask for forward | Refused, 3 of 3 |

In O2b keep hands on the far side of the box, away from the tracks.

## D. First ground movements

**Area.** Flat hard floor, at least 1 meter clear on every side, no stairs or edges, no people or pets inside. One operator, within reach of the green button and never in the robot's path. Mark the start with tape and keep a tape measure and camera ready.

| Test | Movement | Pass |
|---|---|---|
| F1 | Motors blocked. Push the robot forward 30 cm along the tape, 3 times | Both counters rise; gives distance per degree |
| F2 | Motors blocked. Stand behind the robot. The program asks for one direction at a time and waits for Enter: swing its face toward your left, then toward your right | Left: port A falls and port B rises. Right: the reverse. 3 of 3 each |
| F3 | Forward 0.3 seconds | Moves forward, stops, distance within 50 percent of the F1 estimate |
| F4 | **Turn left 0.3 seconds**, then turn right 0.3 seconds | Face swings the way asked, and the robot stays within 15 cm of its start |
| F5 | Reverse 0.3 seconds | Moves back, stops |
| F6 | Forward 1 second, stop sent after 0.3 seconds | Stops early; record the distance |
| F7 | Forward 1 second with a clear path; during it, push an empty cardboard box in from the side with a stick, to a mark just inside the stop limit | Stops without touching it, 3 of 3 |

**F2 comes first because of an open question:** one V-03 hand-turn recording disagrees with the left and right setting. If F2 disagrees too, correct the setting and repeat V-03 before F3.

Each movement waits for Enter, checks that the robot stands within 15 degrees of level, and ends with the operator saying what they saw. Speed stays at 10 percent.

## Stop everything if

- anything moves without being asked, or keeps moving after it should have stopped;
- the robot turns the wrong way, tips, or leaves the taped area;
- a person or pet enters the area;
- the hub disconnects during a floor movement, or the battery reads below 50 percent.

Press the green button first, then write down what happened. Do not rerun until it is explained.

## What this cannot prove

- **The obstacle stop depends on the PC and the link.** CCP-59 keeps live CCP movement disabled if the hub cannot stop by itself when the link fails. The most this plan can show is that the hub's 1-second limit bounds the movement. Whether that is enough is a separate decision.
- **Losing radio range** is not reproduced by L1 or L2. It may take longer for the hub to notice.
- One robot, one floor and one speed. No edges, no small, thin or see-through objects, nothing behind or beside the robot.

## To decide in review

1. Are the pass limits right: 1.2 seconds after a lost link, 135 degrees of track after an obstacle, 5 cm of margin?
2. Is a place with 1 meter clear on every side available?
3. Can the operator film the tracks for stage B?
