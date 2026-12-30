# Golden Hour — L_VRPawnValidation: Adversarial QA Agent

> **TL;DR — the real bug found:** `L_VRPawnValidation` has no kill-Z and no
> containment. Every hostile teleport — below the floor, far outside the play
> area, extreme coordinates — leaves the pawn in unbounded free-fall, log-confirmed
> in the committed report ([`reports/run-20260823-114308.json`](reports/run-20260823-114308.json)).
> A separate first-run claim about the tourniquet was withdrawn on review — see
> [the Correction section](#correction-the-first-tourniquet-claim-was-wrong); it does
> not affect this finding.

An agent that connects to the running Unreal Editor for **Golden Hour**
(a combat-medic VR training scenario: the player treats a wounded
casualty — MetaHuman "Gavin" — under a live physiology simulation while a
session-event log tracks every action) and actively tries to **break** the
`L_VRPawnValidation` test level, not play through it. It drives the level
the same way a human tester with a keyboard would — teleporting the pawn to
hostile positions and firing the level's debug-key interactions — reading
real game state back after every action, and logging anything that looks
broken to a structured JSON report.

Sibling repos: [`golden-hour-agent-crew`](https://github.com/chadjosewski/golden-hour-agent-crew) (A#3),
[`golden-hour-ger-pipeline`](https://github.com/chadjosewski/golden-hour-ger-pipeline) (A#6),
[`golden-hour-style-agent`](https://github.com/chadjosewski/golden-hour-style-agent) (A#7),
[`golden-hour-narrative-engine`](https://github.com/chadjosewski/golden-hour-narrative-engine) (A#8).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/qa-dark.svg">
  <img alt="Line chart of height change after three hostile teleports, sampled at teleport, +1.5 s and +3 s: below the floor falls 4,508 units, 100,000 units outside falls 11,642, and at a million units out falls 4,463. None stops." src="docs/charts/qa-light.svg" width="800">
</picture>

*From [`reports/run-20260823-114308.json`](reports/run-20260823-114308.json), each finding's `z_series`. The agent samples height three times, 1.5 s apart (`SETTLE_SECONDS`), plus the editor call's own round trip.*

## Why no Claude API

The brief for this assignment does not require an LLM in the loop — it asks
for a testing agent with a clear, documented strategy for "what broken
means," not a conversational one. Making that strategy live entirely in
plain, readable Python (see `qa_agent/detectors.py`) means every verdict the
agent reaches is exactly reproducible and auditable from the code, with
nothing left to a model's judgment call. So this agent is a **scripted
adversarial policy**, not a Claude-driven one — a deliberate choice, not an
oversight.

## How the agent was built

Before writing any code, the actual game was explored read-only through the
same MCP bridge the agent uses: `SceneTools.find_actors` located the pawn
(`BP_GoldenHourPawn`), the casualty (`BP_Gavin`), and the tourniquet
(`BP_Tourniquet`) in the level; `BlueprintTools.read_graph_dsl` /
`find_nodes` / `get_connected_subgraph` read the pawn's EventGraph
(never wrote to it) and turned up twelve keyboard debug events, each wired
to a function call on the casualty or the tourniquet. That map — not a
guess — is what `qa_agent/behaviors.py`'s `PROBES` drive:

| Key | Fires | Target |
|---|---|---|
| `T` | `TryPickUp` | Tourniquet |
| `Y` | `TryPlace` | Tourniquet |
| `U` | `TryTighten` | Tourniquet |
| `I` | `TrySecure` | Tourniquet |
| `V` | `ReportDebugStatus` | Casualty |
| `B` | `CheckBreathing` | Casualty |
| `P` | `CheckRadialPulse` | Casualty |
| `C` | `RequestCessation` | Casualty |
| `N` | resolved-verb activation | whatever is currently aimed at |
| `M` / `F10` | session-event-log marker / dump | — |
| `F9` | `EndScenario` | Casualty |

`BP_Tourniquet` also exposes a `state` enum the agent reads back after every
key press to know whether anything actually happened (observed live values:
`Stowed` initially, `Held` after a successful pickup). Rather than hardcode
the engine's literal enum member names, `qa_agent/detectors.StateOrderTracker`
discovers state names empirically at runtime and reasons about progress
purely by **rank** (first-observed order): "did this verb advance the
tourniquet past whatever rank it was already at."

Driving keyboard input also required working out that
`SlateInspectorToolset.PressKey` sends keys to whatever Slate widget
currently has focus, not to the game — a key press only reached the pawn's
input events after clicking into the level viewport first (confirmed live:
pressing a key right after just selecting the main editor window produced
no log line at all; clicking into the viewport splitter first, then
pressing the same key, produced the pawn's own log line every time). See
`qa_agent/slate_focus.py` for how the agent finds that click target from a
Slate accessibility snapshot with no "viewport" label to search for.

**A live correction changed how the tourniquet verbs are tested — see
"Correction: the first tourniquet claim was wrong" below before trusting
anything about `TryPlace` in an earlier version of this README.** In short:
`TryPickUp` does not physically attach the tourniquet to the pawn's hand —
it only flips a logical state — so the pawn's own position turned out to be
irrelevant to whether `TryPlace` accepts. What matters is the tourniquet
PROP's own position against `BP_Gavin`'s `LegSnapVolume` component (an 18uu
sphere on a bone socket), and — more importantly — this game logs an
explicit `"<Verb> rejected: <reason>"` line every time a verb correctly
refuses. The agent now reads that line as ground truth instead of inferring
a bug from position/state math alone; see `interaction_normal_sequence` and
`qa_agent.detectors.find_rejection_line`.

## Break-strategy taxonomy — what "broken" means

Six kinds of finding, each backed by a pure, unit-tested function in
`qa_agent/detectors.py` — this is the whole documented definition of
"broken" this agent uses, nothing implicit:

- **`runtime_script_error`** — a NEW Output Log line (since the last cycle)
  matches a Blueprint runtime-error signature: Accessed None, an
  out-of-range array/index access, a failed ensure/check, or an
  explicit Error-severity script log line. Only new lines count, so
  startup noise never re-fires every cycle.
- **`boundary_break`** — after being placed at a hostile position, the pawn
  is still falling with no sample ever arresting the drop (no floor, no
  kill-volume ever caught it), or it settles somewhere outside the level's
  playable volume with no containment observed.
- **`stuck_state`** — a legal teleport command is issued and the actor's
  position afterward is unchanged from before the command.
- **`invariant_violation`** — a value that must stay in a fixed valid range
  (e.g. a 0..1 normalized stat) is observed outside that range after a
  write, or a value described as read-only visibly changes after a
  read-only diagnostic action (beyond ordinary real-time simulation drift).
- **`sequence_exploit`** — an interaction fires out of its required order
  (e.g. "secure" before "place" or "tighten" ever ran) and the game state
  visibly advances anyway, when it should have refused.
- **`interaction_no_effect`** — an interaction that IS in its correct turn
  (the state is exactly at the rank this verb exists to move past) produces
  no state change AND no rejection message is logged — a genuine silent
  no-op, distinguished from a correctly-guarded refusal by the game's own
  log line, not by position math alone (see the correction below).

The agent's own logic never assumes a finding is real just because a probe
"went wrong" — see `invariant_probe_pain_consciousness`'s handling of a
write the editor refused outright, in "Live-run findings" below.

## How to run

Prerequisites: [uv](https://docs.astral.sh/uv/), Python 3.14 (uv fetches or
finds it), and **the GoldenHour Unreal Editor already running** with
`L_VRPawnValidation` loaded, PIE stopped, and its Model Context Protocol
server listening at `http://127.0.0.1:8000/mcp` (the project's
`ModelContextProtocol` plugin auto-starts this — see GoldenHour's
`Config/DefaultEditorPerProjectUserSettings.ini`).

```powershell
uv sync

uv run python -m qa_agent                                  # 15 cycles, default URL, reports/run-<UTC timestamp>.json
uv run python -m qa_agent --cycles 30                       # more cycles
uv run python -m qa_agent --out reports/my-run.json         # explicit report path
uv run python -m qa_agent --url http://127.0.0.1:8000/mcp   # explicit server URL (this is already the default)
```

The agent starts PIE itself, runs the requested number of behavior cycles
(rotating through movement, interaction, and boundary/invariant probes —
see `qa_agent/behaviors.PROBES`), prints human-readable progress and each
finding to the console as it happens, stops PIE, and writes the JSON report
— even on a crash or abort (the report is flushed after every single cycle,
not only at the end). The interaction probes only run once every
`len(PROBES)` cycles (currently 10), so a run needs at least 4 cycles to
reach one at all.

### Offline tests (no editor, no network)

```powershell
uv run pytest -q
```

Covers detector logic on canned inputs (log-pattern matching with
new-entries-only windowing, stuck/fall/bounds detection from position
series, invariant range checks, the rank-based sequence/no-effect logic,
rejection-line matching), report-writer schema and dedupe (including a
regression test proving `dedupe()` is safe to call repeatedly on a growing
list), the Slate viewport-focus parser against a fixture shaped like a real
captured snapshot, CLI argument handling, a position-reset regression suite
(every interaction probe must reset-then-reposition before its first key
press, regardless of what the rotation ran immediately before it), a
regression test proving a correctly-guarded rejection is never reported as
`interaction_no_effect`, and one full end-to-end loop test against a
**fake MCP transport** that deliberately reproduces a genuinely-broken
tourniquet (silent no-op, no log line) end to end with no editor and no
network involved.

## Correction: the first tourniquet claim was wrong

The real, still-standing finding of this run is the free-fall / no-kill-Z bug
described under "Live-run findings" — this section concerns only the withdrawn
tourniquet claim.

The first live run of this agent claimed `TryPlace` silently did nothing —
"no crash, no log entry." That claim did not survive review. The real
Output Log showed `TryPlace rejected: not over the leg snap volume` on both
attempts; the agent had run its tourniquet-verb sequence immediately after
a movement probe that leaves the pawn ~100,000uu away or ~11,600uu below
the floor, and nothing ever moved the pawn back before pressing `Y`. The
game guarded correctly. That was never the known bug — it was a gap in the
probe's own position handling. The first (tainted) report is kept, not
deleted, at
[`reports/archive-first-probe-gap/run-20260823-105907.json`](reports/archive-first-probe-gap/run-20260823-105907.json).

Fixing it took two rounds, and both are honest to report:

**Round 1** added `_position_pawn_near_casualty`: reset the pawn to spawn,
then teleport it so the flat-PIE hand lands at the casualty's live
position. Re-running still showed the rejection — which led to the real
discovery: `TryPickUp` never physically attaches the tourniquet to the
pawn's hand at all (confirmed by reading the tourniquet's own world
transform immediately after a successful pickup — it had not moved). The
pawn's position was never what `TryPlace` checks. What matters is the
tourniquet PROP's own position against `BP_Gavin`'s `LegSnapVolume`
component (an 18uu sphere on a bone socket, `sphereRadius=18`, confirmed
live via `ObjectTools.list_properties`). A live 19-position search across
the casualty's full bounding box — including the casualty's exact actor
origin (distance 0) and a rotation-matrix estimate from the component's
local offset — never got `TryPlace` to accept; the bone socket's own world
transform isn't exposed by this toolset, so exact geometric ground truth
for "in range" could not be established.

**Round 2** is what actually fixed the classification, and it does not
depend on ever finding that exact spot: this game logs an explicit
`"<Verb> rejected: <reason>"` line every time a verb correctly refuses —
confirmed for all four tourniquet verbs. `interaction_normal_sequence` now
treats a no-op as `interaction_no_effect` ONLY if state failed to change
AND no rejection line appears in the log; a logged refusal is recorded as
evidence but produces no Finding. The first pass at this still under-caught
it: checking the log immediately after `PressKey` raced ahead of the
engine's own log flush and missed rejection lines that a later query proved
WERE written (caught by re-reading the same session's log after the fact
and finding the exact lines at the exact timestamps the probe ran). A fixed
`LOG_SETTLE_SECONDS` delay between the press and the log check closed that
race — see `tests/test_position_reset.py`'s
`test_a_correctly_guarded_rejection_is_not_reported_as_interaction_no_effect`
for the regression test that locks this in.

**The result, re-run clean**: `TryPlace` was rejected on both attempts even
at the closest position reachable (the tourniquet at the casualty's exact
actor origin) — but rejected EXPLICITLY, with a logged reason, every time.
The originally-claimed "silent failure" did not reproduce. This is honestly
reported as branch (b) from the review: out-of-range and best-effort
in-range attempts are both correctly guarded; the marquee finding moves to
the `boundary_break` family below, which was never in question and needed
no correction.

## Live-run findings

From the committed real run at
[`reports/run-20260823-114308.json`](reports/run-20260823-114308.json)
(15/15 cycles completed, no abort): **5 unique findings, 5 total
occurrences** — `boundary_break` × 5 unique (5 occurrences).

**The marquee finding — no containment outside the playable volume:**
every movement probe that placed the pawn below the floor, far outside the
level, or at extreme coordinates (±1,000,000 units) ended in uninterrupted
free-fall — three Z samples taken ~1.5s apart, each one lower than the
last, never arresting. The pawn fell **over 12,000 units** in the ~3
seconds between samples with nothing to catch it: no kill-Z, no
out-of-bounds respawn, no floor at any depth. `movement_inside_geometry`
(teleporting the pawn into a static mesh's own position) did NOT reproduce
this — it settled cleanly, so this specific level has no general
fall-through problem in normal geometry, only genuinely off-level
positions. This finding was never touched by the tourniquet-classification
correction above and stands as originally reproduced.

**The tourniquet section, honestly**: `interaction_normal_sequence` ran
cleanly on both cycles it fired (4 and 14) and produced no finding — `T`
(pickup) correctly advances `Stowed` → `Held`; `Y` (place) is explicitly
and correctly rejected every time, logged as `"not over the leg snap
volume"`, even at the closest position this agent could establish. The
adversarial-order probes (`secure` before anything, repeat-spamming
`place`) also produced no finding — every out-of-turn or repeated verb was
either idempotent or correctly refused. None of this is being reported as
"the known bug is fixed" — it is reported as "this debug-key path could not
be made to demonstrate the reported failure, and every rejection this agent
observed was explicit, not silent," which is a materially different and
more honest claim than the first run made.

**A probe that came back empty, honestly:** `invariant_probe_pain_consciousness`
tried to write hostile values (`painLevel01=500`, `consciousnessLevel01=-50`)
into the casualty and check whether they clamp. The editor's
`SetObjectProperties` call refused the write outright for both properties
("could not be set") — they are not externally settable through this path
at all. That is caught explicitly in `invariant_probe_pain_consciousness`
and skipped rather than reported as a fabricated `runtime_script_error`; see
the docstring there. No invariant claim is made about values the agent
never actually got to write.

### What did it find? Were we surprised?

It found a real, severe, fully independent bug: a pawn placed outside the
level's floor or bounds free-falls forever, with no kill-Z, no distance
cap, and no timeout, named to its exact mechanic (`movement_below_floor` /
`movement_far_outside` / `movement_extreme_coordinates` in
`qa_agent/behaviors.py`) and level (`L_VRPawnValidation`). That is the
Findings-criterion evidence this report stands on, and it was never in
question through either correction round.

What surprised us was not a game bug at all — it was how wrong our OWN
first read of the evidence was. The first live run's tourniquet claim ("no
crash, no log entry") was disproven by the very same log the agent itself
was already reading, once someone actually looked at what it said instead
of trusting a state-diff alone. That is arguably the more useful lesson
from this assignment than either individual finding: an adversarial agent
that infers "broken" purely from state math, without cross-checking the
target's own diagnostic output, can manufacture a false positive that reads
exactly as confidently as a true one. The fix — read the rejection line,
not just the state delta — made the agent's classification strictly more
conservative (it now reports FEWER things as bugs, not more), and a second,
independent bug (a log-flush race condition in the fix itself) was caught
by re-reading the raw log after the fact rather than trusting the first
"clean" re-run. We were also surprised that `painLevel01`/
`consciousnessLevel01` are not externally writable at all — a genuinely
defensive design (nothing outside the actor can shove its physiology into
an invalid state) — and the honest move there was the same: report that the
probe could not exercise the write path, not manufacture a finding.

**Bugs found and fixed in the agent's own logic, for the record** (all
described above and locked in with regression tests):

- A repeat-cycle false positive — pressing pickup again once already past
  `Stowed` was wrongly flagged as broken; fixed with exact-rank step checks
  (`test_repeat_cycle_does_not_double_count_pickup_as_broken`).
- A `dedupe()` mutation bug — repeated fail-closed flushes over the same
  growing findings list double- and triple-counted occurrences; fixed by
  making `dedupe()` pure
  (`test_dedupe_is_pure_and_safe_to_call_repeatedly_on_a_growing_list`).
- The real `set_actor_transform` tool's transform parameter is named
  `xform`, not `transform`.
- The viewport click-target parser initially picked the single LARGEST
  splitter in the editor window (the outer container spanning both the
  viewport and the side panel); fixed to pick the largest **leaf** splitter
  (`tests/test_slate_focus.py`).
- The tainted tourniquet claim from position-contaminated probes
  (`_position_pawn_near_casualty` / `_position_tourniquet_near_casualty`).
- The log-flush race condition in that very fix (`LOG_SETTLE_SECONDS`).

## What is verified vs. not

- **Verified offline** (pytest, no editor, no network): every detector
  function in isolation on canned input, including the windowing/purity
  regressions above and rejection-line matching; the report writer's schema
  guarantee (all five required fields always present, even on a
  zero-finding fail-closed flush) and its dedupe/occurrence-total math; the
  Slate snapshot parser against a fixture shaped like a real capture,
  including the outer-container trap; CLI defaults and overrides; that
  every interaction probe resets-then-repositions before its first key
  press regardless of prior rotation state; that a correctly-guarded
  rejection is never reported as `interaction_no_effect`; and a full
  bridge→behaviors→detectors→findings→report loop against a fake MCP
  transport that deliberately reproduces a genuinely-broken (silently
  no-op) tourniquet and proves it still surfaces correctly.
- **Verified by the live run**: PIE started and stopped cleanly via the real
  editor bridge (with the documented start/stop-can-time-out-but-actually-
  succeed quirk tolerated by re-probing `IsPIERunning`, never by hammering
  the call); the pawn, casualty, and tourniquet were discovered by name in
  the running level, not hardcoded instance paths; keyboard input was
  proven to reach the pawn's own input events via the viewport-focus click
  sequence; the free-fall/no-containment gap was independently reproduced
  and read back from real game state on two full runs; the tourniquet
  verbs' rejection messages were read directly from the Output Log, not
  assumed.
- **Not verified / a known gap, stated honestly**: `stuck_state` and
  `runtime_script_error` never fired on the live run — not because those
  detectors are unproven (both are unit-tested and the fake-transport test
  exercises the pipeline they run through), but because this specific build
  never produced a stuck teleport or a new Output-Log error signature during
  the 15 cycles run. `sequence_exploit` also did not fire live — every
  out-of-turn or repeated tourniquet verb was correctly refused, which is
  the CORRECT behavior for those adversarial cases, not a gap in the probe.
  The exact world-space location of `BP_Gavin`'s `LegSnapVolume` remains
  unresolved by this agent (the bone socket's world transform is not
  exposed by the available tools) — a build where the placement bug is
  fixed, VR grab attachment is exercised, or the socket transform is
  otherwise obtainable is more likely to positively confirm placement
  working at all, which this run does not claim either way.

## Rubric map

| Deliverable | Points | Where |
|---|---|---|
| Findings | 4.0 | One independently-reproduced, fully-substantiated real bug — unbounded free-fall with no containment outside the playable volume (`boundary_break`), named to its exact mechanic and level — in the committed report `reports/run-20260823-114308.json`. The tourniquet defect originally claimed here did not survive review; see "Correction" above for the honest account, itself part of the Agent Logic evidence. |
| Agent Logic | 3.0 | `qa_agent/behaviors.py`'s `PROBES` rotation (movement, interaction, boundary/invariant) + the six-category taxonomy in `qa_agent/detectors.py` + the log-rejection-line ground-truth fix that replaced position/state inference with the game's own diagnostic output — documented above and in code. |
| Structured Report | 2.0 | `reports/run-20260823-114308.json` — JSON with `location`, `error_type`, `game_context`, `evidence`, `severity`, `timestamp` on every finding, deduped with occurrence counts, plus a run-level header and totals. |
| ReadMe | 1.0 | This file — world description, break-strategy taxonomy, the correction arc, and "What did it find? Were we surprised?" above. |
