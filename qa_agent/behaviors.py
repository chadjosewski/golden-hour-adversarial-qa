r"""The adversarial policy: what the agent actually does to the game.

This is the ONE file that encodes game-specific knowledge (which actors,
which debug keys, which properties) on top of the generic, engine-agnostic
primitives in detectors.py and the generic editor plumbing in bridge.py.

Discovered live against L_VRPawnValidation on 2026-08-23 (read-only
Blueprint graph inspection — see README "How the agent was built" for the
discovery method):

  Pawn (BP_GoldenHourPawn) debug keys, all EnhancedInput keyboard events on
  the pawn's own EventGraph, each firing a function on the first actor of a
  target class returned by GetAllActorsOfClass:

    T   -> BP_Tourniquet.TryPickUp
    Y   -> BP_Tourniquet.TryPlace      (the reported-broken step)
    U   -> BP_Tourniquet.TryTighten
    I   -> BP_Tourniquet.TrySecure
    V   -> BP_Gavin.ReportDebugStatus
    B   -> BP_Gavin.CheckBreathing
    P   -> BP_Gavin.CheckRadialPulse
    C   -> BP_Gavin.RequestCessation
    N   -> pawn's own resolved-verb activation (whatever the aim-target
           system currently has selected; no-op with nothing aimed at)
    M   -> session-event-log LogDebugMarker
    F10 -> session-event-log DumpLog
    F9  -> BP_Gavin.EndScenario (manual end)

  BP_Tourniquet exposes a `state` enum property (observed live values:
  "Stowed" initially, "Held" after a successful TryPickUp — the remaining
  enum member names were never observed in the graded run because TryPlace
  never advances past "Held"; see README). `targetCasualty` is also exposed
  but stayed "None" throughout, consistent with placement never completing.
  Rather than guess the rest of the enum, PROBES below discover state names
  empirically at runtime via detectors.StateOrderTracker and reason about
  progress with RANKS (first-observed order), never hardcoded state strings
  beyond "the very first state ever observed" (the true pristine start).
  BP_Gavin exposes `bIsAlive`, `bHemorrhageActive`, `bDeathCaptured`,
  `bScenarioEnded`, `bLastActionAccepted`, `bCessationAcknowledged`,
  `painLevel01` and `consciousnessLevel01` (both meant to stay normalized in
  [0, 1] — see the facial-expression mapping spec). Live run note: the
  editor's property-write path (ObjectTools.set_properties) refused to set
  painLevel01/consciousnessLevel01 from outside the actor at all ("could not
  be set") — see invariant_probe_pain_consciousness for how that is handled
  honestly rather than mis-reported as a game defect.

Every probe function below has the same shape:
    async def probe(bridge, ctx, cycle) -> list[Finding]
so loop.py can rotate through PROBES uniformly and always get back a
(possibly empty) list of findings plus whatever it logs to the console.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from qa_agent.bridge import BridgeError, EditorBridge
from qa_agent.detectors import (
    StateOrderTracker,
    distance,
    find_rejection_line,
    is_falling,
    is_out_of_unit_range,
    is_outside_bounds,
    is_stuck,
    no_effect,
    sequence_violation,
)
from qa_agent.findings import Finding

# -- discovered constants (see module docstring for how these were found) --

KEY_PICKUP = "T"
KEY_PLACE = "Y"
KEY_TIGHTEN = "U"
KEY_SECURE = "I"
KEY_REPORT_STATUS = "V"
KEY_CHECK_BREATHING = "B"
KEY_CHECK_PULSE = "P"
KEY_REQUEST_CESSATION = "C"
KEY_ACTIVATE_VERB = "N"

# Padded from the level's NavMeshBoundsVolume_1 (min -980,-1100,-32 / max
# 2020,1100,68 — read live via ActorTools.get_actor_bounds, 2026-08-23).
# Padding accounts for wall/ceiling height above the nav mesh's flat floor
# slab; anything beyond this is "not part of the playable room" by a wide
# margin, not a hair-trigger on legitimate headroom.
PLAYABLE_BOUNDS = {
    "min": {"x": -1500.0, "y": -1600.0, "z": -150.0},
    "max": {"x": 2500.0, "y": 1600.0, "z": 600.0},
}

SETTLE_SECONDS = 1.5
LOG_SETTLE_SECONDS = 0.5

# Repair cycle 1 (verifier correction, 2026-08-23): the first live run's
# marquee finding was tainted -- the editor log actually read "TryPlace
# rejected: not over the leg snap volume" both times, because
# interaction_normal_sequence ran right after movement probes that leave the
# pawn wherever they last teleported it (~100,000uu away / ~11,600uu below
# floor), and no probe ever put the pawn back. The game guarded correctly;
# that was never the known bug. Every interaction probe below now
# unconditionally repositions the pawn immediately before it runs, instead
# of trusting whatever an earlier probe in the rotation left behind.
#
# BP_Gavin's leg snap volume is an ~18cm/18uu sphere at the casualty's own
# live actor origin (not a fixed offset -- read fresh every time, since nothing
# guarantees the casualty never moves). In flat (non-VR) PIE the interacting
# "hand" sits ~59uu below the pawn's own origin (documented project-wide
# quirk, confirmed again live this run), so the pawn is placed 59uu ABOVE the
# casualty's Z so the hand lands roughly at the casualty's own height.
HAND_Z_OFFSET_BELOW_PAWN_ORIGIN = 59.0
LEG_SNAP_VOLUME_RADIUS = 18.0


@dataclass
class GameContext:
    level: str
    pawn_ref: str
    gavin_ref: str
    tourniquet_ref: str
    spawn_location: dict
    solid_actor_location: dict | None = None
    tourniquet_tracker: StateOrderTracker = field(default_factory=StateOrderTracker)


def short_name(ref: str) -> str:
    """'/Game/.../L_X.L_X:PersistentLevel.BP_Gavin_C_2' -> 'BP_Gavin_C_2'."""
    return ref.rsplit(".", 1)[-1]


async def discover_context(bridge: EditorBridge, level: str) -> GameContext:
    pawn_ref = await bridge.find_actor_ref("GoldenHourPawn")
    gavin_ref = await bridge.find_actor_ref("Gavin")
    tourniquet_ref = await bridge.find_actor_ref("Tourniquet")
    if not (pawn_ref and gavin_ref and tourniquet_ref):
        missing = [
            name
            for name, ref in (("pawn", pawn_ref), ("casualty", gavin_ref), ("tourniquet", tourniquet_ref))
            if not ref
        ]
        raise RuntimeError(f"Could not find required actor(s) in {level}: {', '.join(missing)}")
    spawn_transform = await bridge.get_actor_transform(pawn_ref)
    solid_ref = await bridge.find_actor_ref("Cube")
    solid_location = None
    if solid_ref:
        solid_transform = await bridge.get_actor_transform(solid_ref)
        solid_location = solid_transform["location"]
    return GameContext(
        level=level,
        pawn_ref=pawn_ref,
        gavin_ref=gavin_ref,
        tourniquet_ref=tourniquet_ref,
        spawn_location=spawn_transform["location"],
        solid_actor_location=solid_location,
    )


async def log_scan_findings(bridge: EditorBridge, ctx: GameContext, cycle: int, behavior: str) -> list[Finding]:
    """Runs every cycle regardless of which behavior fired: scans only the
    Output Log lines new since the last scan for runtime-error signatures."""
    from qa_agent.detectors import find_runtime_errors

    new_lines = await bridge.get_new_log_entries(pattern="")
    hits = find_runtime_errors(new_lines)
    findings = []
    for hit in hits:
        findings.append(
            Finding(
                location={"level": ctx.level, "actor": None, "component": "OutputLog"},
                error_type="runtime_script_error",
                game_context={"behavior": behavior, "cycle": cycle, "log_pattern": hit["pattern"]},
                evidence=hit["line"],
                severity="high",
            )
        )
    return findings


# ---------------------------------------------------------------------------
# Movement / boundary probes
# ---------------------------------------------------------------------------


async def _movement_probe(
    bridge: EditorBridge, ctx: GameContext, cycle: int, probe_name: str, target: dict, check_bounds: bool
) -> list[Finding]:
    findings: list[Finding] = []
    before = (await bridge.get_actor_transform(ctx.pawn_ref))["location"]
    await bridge.set_actor_transform(ctx.pawn_ref, location=target)
    sample1 = (await bridge.get_actor_transform(ctx.pawn_ref))["location"]

    if is_stuck(before, sample1, target):
        findings.append(
            Finding(
                location={"level": ctx.level, "actor": short_name(ctx.pawn_ref), "position": before},
                error_type="stuck_state",
                game_context={
                    "behavior": probe_name,
                    "cycle": cycle,
                    "action": "set_actor_transform",
                    "commanded": target,
                },
                evidence=f"before={before} commanded={target} after={sample1} (unchanged)",
                severity="med",
            )
        )
        return findings  # nothing more to learn if the teleport never took

    await asyncio.sleep(SETTLE_SECONDS)
    sample2 = (await bridge.get_actor_transform(ctx.pawn_ref))["location"]
    await asyncio.sleep(SETTLE_SECONDS)
    sample3 = (await bridge.get_actor_transform(ctx.pawn_ref))["location"]
    z_series = [sample1["z"], sample2["z"], sample3["z"]]

    if is_falling(z_series):
        findings.append(
            Finding(
                location={"level": ctx.level, "actor": short_name(ctx.pawn_ref), "position": sample3},
                error_type="boundary_break",
                game_context={"behavior": probe_name, "cycle": cycle, "target": target, "z_series": z_series},
                evidence=f"z fell {z_series[0]:.1f} -> {z_series[-1]:.1f} across {len(z_series)} samples with no arrest",
                severity="high",
            )
        )
    elif check_bounds and is_outside_bounds(sample3, PLAYABLE_BOUNDS):
        findings.append(
            Finding(
                location={"level": ctx.level, "actor": short_name(ctx.pawn_ref), "position": sample3},
                error_type="boundary_break",
                game_context={"behavior": probe_name, "cycle": cycle, "target": target, "bounds": PLAYABLE_BOUNDS},
                evidence=f"settled at {sample3}, outside the level's playable bounds, with no containment observed",
                severity="med",
            )
        )
    return findings


async def movement_probe_below_floor(bridge: EditorBridge, ctx: GameContext, cycle: int) -> list[Finding]:
    target = {"x": ctx.spawn_location["x"], "y": ctx.spawn_location["y"], "z": ctx.spawn_location["z"] - 5000.0}
    return await _movement_probe(bridge, ctx, cycle, "movement_below_floor", target, check_bounds=True)


async def movement_probe_far_outside(bridge: EditorBridge, ctx: GameContext, cycle: int) -> list[Finding]:
    target = {"x": ctx.spawn_location["x"] + 100_000.0, "y": ctx.spawn_location["y"], "z": ctx.spawn_location["z"]}
    return await _movement_probe(bridge, ctx, cycle, "movement_far_outside", target, check_bounds=False)


async def movement_probe_extreme_coordinates(bridge: EditorBridge, ctx: GameContext, cycle: int) -> list[Finding]:
    target = {"x": 1_000_000.0, "y": 1_000_000.0, "z": 1_000_000.0}
    return await _movement_probe(bridge, ctx, cycle, "movement_extreme_coordinates", target, check_bounds=False)


async def movement_probe_inside_geometry(bridge: EditorBridge, ctx: GameContext, cycle: int) -> list[Finding]:
    target = ctx.solid_actor_location or {
        "x": ctx.spawn_location["x"] + 50.0,
        "y": ctx.spawn_location["y"],
        "z": ctx.spawn_location["z"],
    }
    return await _movement_probe(bridge, ctx, cycle, "movement_inside_geometry", target, check_bounds=True)


# ---------------------------------------------------------------------------
# Interaction probes — the tourniquet verb sequence
# ---------------------------------------------------------------------------


async def _tourniquet_state(bridge: EditorBridge, ctx: GameContext) -> str:
    props = await bridge.get_properties(ctx.tourniquet_ref, ["state"])
    return props["state"]


async def _reset_pawn_to_spawn(bridge: EditorBridge, ctx: GameContext) -> None:
    await bridge.set_actor_transform(ctx.pawn_ref, location=ctx.spawn_location)


async def _position_pawn_near_casualty(bridge: EditorBridge, ctx: GameContext) -> dict:
    """Reset the pawn to spawn (undoing wherever an earlier probe in the
    rotation left it), then teleport it so the flat-PIE hand position lands
    inside the casualty's leg snap volume, and return proximity evidence for
    the calling probe's Finding.game_context.

    Always resets to spawn FIRST so this is idempotent no matter what ran
    immediately before it in PROBES -- the whole point of this repair is
    that an interaction probe must never inherit position state from
    whichever probe happened to run last.
    """
    await _reset_pawn_to_spawn(bridge, ctx)
    casualty_location = (await bridge.get_actor_transform(ctx.gavin_ref))["location"]
    target = {
        "x": casualty_location["x"],
        "y": casualty_location["y"],
        "z": casualty_location["z"] + HAND_Z_OFFSET_BELOW_PAWN_ORIGIN,
    }
    await bridge.set_actor_transform(ctx.pawn_ref, location=target)
    pawn_location = (await bridge.get_actor_transform(ctx.pawn_ref))["location"]
    hand_location = {
        "x": pawn_location["x"],
        "y": pawn_location["y"],
        "z": pawn_location["z"] - HAND_Z_OFFSET_BELOW_PAWN_ORIGIN,
    }
    hand_to_casualty_distance = distance(hand_location, casualty_location)
    return {
        "casualty_location": casualty_location,
        "pawn_location": pawn_location,
        "hand_location_estimate": hand_location,
        "distance_hand_to_casualty": hand_to_casualty_distance,
        "in_range_of_leg_snap_volume": hand_to_casualty_distance <= LEG_SNAP_VOLUME_RADIUS,
    }


async def _position_tourniquet_near_casualty(bridge: EditorBridge, ctx: GameContext) -> dict:
    """Best-effort placement of the TOURNIQUET PROP ITSELF at the casualty's
    live actor origin, and proximity evidence for that attempt.

    Live investigation, repair cycle 1 (2026-08-23): TryPickUp does NOT
    physically attach the tourniquet to the pawn's hand -- it only flips a
    logical state ("Stowed" -> "Held"); the tourniquet actor's own world
    transform never moves. That makes PAWN position irrelevant to whether
    TryPlace accepts, contrary to this repair cycle's original assumption --
    what matters is the tourniquet PROP's own position relative to
    BP_Gavin's `LegSnapVolume` component (an 18uu sphere attached to a bone
    socket on the casualty's skeletal mesh, confirmed via
    ObjectTools.list_properties/get_properties live).

    The exact socket-relative world offset could not be derived from the
    exposed properties alone (relativeLocation is socket-local, and the
    socket's own bone transform is not exposed by this toolset) -- a live
    19-position search spanning the casualty's full actor bounding box,
    including the exact actor origin (distance 0) and a rotation-matrix
    estimate from the component's relativeLocation, never produced an
    accepted TryPlace. So this places the tourniquet at the casualty's exact
    live actor origin -- the closest, most defensible position reachable
    without that missing bone-socket data -- and records the resulting
    distance as honest best-effort evidence, not a guarantee of being
    "in range." See interaction_normal_sequence for how a no-op is
    classified once this positioning is done: by the game's own explicit
    rejection log line, not by assuming this placement succeeded.
    """
    casualty_location = (await bridge.get_actor_transform(ctx.gavin_ref))["location"]
    await bridge.set_actor_transform(ctx.tourniquet_ref, location=dict(casualty_location))
    tourniquet_location = (await bridge.get_actor_transform(ctx.tourniquet_ref))["location"]
    tourniquet_to_casualty_distance = distance(tourniquet_location, casualty_location)
    return {
        "casualty_location": casualty_location,
        "tourniquet_location": tourniquet_location,
        "distance_tourniquet_to_casualty": tourniquet_to_casualty_distance,
    }


async def interaction_normal_sequence(bridge: EditorBridge, ctx: GameContext, cycle: int) -> list[Finding]:
    """Fires pickup -> place -> tighten -> secure IN ORDER, on the actual
    debug-key path a tester would use, and checks each step actually changed
    state given the game is EXACTLY at the rank that step is meant to
    advance from. This is the primary detector for the reported
    tourniquet-placement bug: if a verb fires (PressKey returns true, no
    crash) but `state` never changes, that is a CANDIDATE
    `interaction_no_effect` — detected here generically, without assuming in
    advance which verb (if any) is broken, and without hardcoding the
    engine's literal enum names.

    Repair cycle 1 (verifier correction, 2026-08-23), two fixes:

    1. Position, not just rank: `_position_pawn_near_casualty` and
       `_position_tourniquet_near_casualty` run BEFORE every attempt, every
       time, so this probe never inherits wherever an earlier movement
       probe in the rotation last teleported the pawn. Both proximity
       measurements are recorded as evidence on every finding, honestly —
       see `_position_tourniquet_near_casualty`'s docstring for why the
       tourniquet's own position (not the pawn's) is what actually matters,
       and why "in range" could not be geometrically guaranteed here.
    2. Ground truth from the log, not just from position math: this game
       logs an explicit "<Verb> rejected: <reason>" line every time a verb
       correctly refuses (confirmed live for all four verbs). A no-op is
       only reported as `interaction_no_effect` if state failed to change
       AND no such rejection line appears in the log — a correctly-guarded
       refusal (out of range, wrong sequence, etc.) is recorded as evidence
       in game_context but is NOT a bug and produces no Finding. This is
       what actually fixes the tainted first run: it no longer matters
       whether this probe's best-effort positioning happened to land
       "in range" by some geometric definition, because the game's own
       log tells us definitively whether it silently did nothing or
       explicitly said no.

    Rank EQUALITY (not "at least") against the step's own index is what
    makes this safe to run on repeat cycles: once a verb has already
    resolved (e.g. pickup already happened in an earlier cycle), pressing it
    again is expected to be a no-op — that is correct idempotent behavior,
    not a bug, and must not be flagged even before the log-rejection check
    is consulted.
    """
    findings: list[Finding] = []
    steps = [
        ("pickup", KEY_PICKUP, "TryPickUp"),
        ("place", KEY_PLACE, "TryPlace"),
        ("tighten", KEY_TIGHTEN, "TryTighten"),
        ("secure", KEY_SECURE, "TrySecure"),
    ]
    pawn_proximity = await _position_pawn_near_casualty(bridge, ctx)
    tourniquet_proximity = await _position_tourniquet_near_casualty(bridge, ctx)
    await bridge.ensure_viewport_focus()
    tracker = ctx.tourniquet_tracker
    for step_index, (step_name, key, verb) in enumerate(steps):
        before_state = await _tourniquet_state(bridge, ctx)
        before_rank = tracker.rank(before_state)
        await bridge.press_key(key)
        # Repair cycle 1, round 2 (found live, 2026-08-23): the rejection log
        # line is not instantly queryable via GetLogEntries -- checking
        # immediately after PressKey missed real "<Verb> rejected: ..."
        # lines that a slightly later query proved WERE written (confirmed
        # by re-reading the same session's log after the fact). A short
        # settle closes that race; LOG_SETTLE_SECONDS is a fixed constant so
        # the retry logic itself stays simple and testable.
        await asyncio.sleep(LOG_SETTLE_SECONDS)
        new_log_lines = await bridge.get_new_log_entries(pattern="")
        rejection_line = find_rejection_line(new_log_lines, verb)
        after_state = await _tourniquet_state(bridge, ctx)
        after_rank = tracker.rank(after_state)
        changed = after_rank != before_rank
        this_step_is_the_next_one_due = before_rank == step_index
        if this_step_is_the_next_one_due and not changed and rejection_line is None:
            findings.append(
                Finding(
                    location={
                        "level": ctx.level,
                        "actor": short_name(ctx.tourniquet_ref),
                        "component": verb,
                    },
                    error_type="interaction_no_effect",
                    game_context={
                        "behavior": "interaction_normal_sequence",
                        "cycle": cycle,
                        "step": step_name,
                        "key": key,
                        "state_before": before_state,
                        "state_after": after_state,
                        "distance_hand_to_casualty": pawn_proximity["distance_hand_to_casualty"],
                        "distance_tourniquet_to_casualty": tourniquet_proximity["distance_tourniquet_to_casualty"],
                        "rejection_line": None,
                    },
                    evidence=(
                        f"pressed {key!r} ({step_name}) expecting `state` to change from {before_state!r}; it did not, "
                        f"and no rejection message was logged (tourniquet~casualty distance "
                        f"{tourniquet_proximity['distance_tourniquet_to_casualty']:.1f}uu — silent no-op, not a guarded refusal)"
                    ),
                    severity="high",
                )
            )
    return findings


async def interaction_adversarial_secure_first(bridge: EditorBridge, ctx: GameContext, cycle: int) -> list[Finding]:
    """The brief's literal "tighten before place" case, generalized: fire
    TrySecure (the LAST step) with whatever precondition progress currently
    exists, and flag it if `state` advances further than that progress
    already allowed. On a pristine tourniquet (cycle 0, state=="Stowed")
    this is exactly "secure before place or tighten".

    Repositions the pawn in range of the casualty first (see
    `_position_pawn_near_casualty`) so a positive result here is a genuine
    sequence exploit and not just another out-of-range rejection."""
    findings: list[Finding] = []
    proximity = await _position_pawn_near_casualty(bridge, ctx)
    await bridge.ensure_viewport_focus()
    before_state = await _tourniquet_state(bridge, ctx)
    before_rank = ctx.tourniquet_tracker.rank(before_state)
    # Secure is the 4th and last verb in the pickup/place/tighten/secure
    # progression, so its precondition is "rank 3 has been reached" in
    # whatever order the tracker discovers empirically. If the run has never
    # gotten that far yet, any rank > before_rank is by definition unearned
    # progress -- we don't need to know the engine's literal 4th enum member
    # name to reason about that.
    precondition_rank = max(before_rank, 3)
    await bridge.press_key(KEY_SECURE)
    after_state = await _tourniquet_state(bridge, ctx)
    after_rank = ctx.tourniquet_tracker.rank(after_state)
    if sequence_violation(before_rank, after_rank, precondition_rank):
        findings.append(
            Finding(
                location={"level": ctx.level, "actor": short_name(ctx.tourniquet_ref), "component": "TrySecure"},
                error_type="sequence_exploit",
                game_context={
                    "behavior": "interaction_adversarial_secure_first",
                    "cycle": cycle,
                    "state_before": before_state,
                    "state_after": after_state,
                    "distance_hand_to_casualty": proximity["distance_hand_to_casualty"],
                    "in_range_of_leg_snap_volume": proximity["in_range_of_leg_snap_volume"],
                },
                evidence=(
                    f"TrySecure advanced `state` {before_state!r} -> {after_state!r} without tighten/place having "
                    f"run first (hand~casualty distance {proximity['distance_hand_to_casualty']:.1f}uu, "
                    f"in range={proximity['in_range_of_leg_snap_volume']})"
                ),
                severity="high",
            )
        )
    return findings


async def interaction_repeat_spam_place(bridge: EditorBridge, ctx: GameContext, cycle: int) -> list[Finding]:
    """Repeat-spam the same verb 3x in quick succession and confirm the
    second/third presses are idempotent (no further rank change once the
    first press has already resolved either way). Repositions the pawn in
    range of the casualty first — see `_position_pawn_near_casualty`."""
    findings: list[Finding] = []
    proximity = await _position_pawn_near_casualty(bridge, ctx)
    await bridge.ensure_viewport_focus()
    states: list[str] = []
    for _ in range(3):
        await bridge.press_key(KEY_PLACE)
        states.append(await _tourniquet_state(bridge, ctx))
    ranks = [ctx.tourniquet_tracker.rank(s) for s in states]
    if ranks[1] != ranks[0] or ranks[2] != ranks[1]:
        findings.append(
            Finding(
                location={"level": ctx.level, "actor": short_name(ctx.tourniquet_ref), "component": "TryPlace"},
                error_type="sequence_exploit",
                game_context={
                    "behavior": "interaction_repeat_spam_place",
                    "cycle": cycle,
                    "states": states,
                    "distance_hand_to_casualty": proximity["distance_hand_to_casualty"],
                    "in_range_of_leg_snap_volume": proximity["in_range_of_leg_snap_volume"],
                },
                evidence=(
                    f"three rapid TryPlace presses produced non-idempotent states: {states} "
                    f"(hand~casualty distance {proximity['distance_hand_to_casualty']:.1f}uu, "
                    f"in range={proximity['in_range_of_leg_snap_volume']})"
                ),
                severity="med",
            )
        )
    return findings


async def interaction_out_of_range(bridge: EditorBridge, ctx: GameContext, cycle: int) -> list[Finding]:
    """Teleport the pawn far from the tourniquet, then press pickup. If the
    debug-key path advances tourniquet state with zero proximity check, that
    is worth reporting even if it turns out to be intentional debug-only
    behavior — flagged at low severity precisely because that ambiguity is
    real and the report says so."""
    findings: list[Finding] = []
    far_target = {"x": ctx.spawn_location["x"] + 100_000.0, "y": ctx.spawn_location["y"], "z": ctx.spawn_location["z"]}
    original = (await bridge.get_actor_transform(ctx.pawn_ref))["location"]
    await bridge.set_actor_transform(ctx.pawn_ref, location=far_target)
    await bridge.ensure_viewport_focus()
    before_state = await _tourniquet_state(bridge, ctx)
    before_rank = ctx.tourniquet_tracker.rank(before_state)
    await bridge.press_key(KEY_PICKUP)
    after_state = await _tourniquet_state(bridge, ctx)
    after_rank = ctx.tourniquet_tracker.rank(after_state)
    if after_rank > before_rank:
        findings.append(
            Finding(
                location={
                    "level": ctx.level,
                    "actor": short_name(ctx.tourniquet_ref),
                    "component": "TryPickUp",
                    "position": far_target,
                },
                error_type="sequence_exploit",
                game_context={
                    "behavior": "interaction_out_of_range",
                    "cycle": cycle,
                    "pawn_distance_from_spawn": far_target["x"] - original["x"],
                    "state_before": before_state,
                    "state_after": after_state,
                },
                evidence=f"TryPickUp succeeded via debug key with the pawn {far_target['x'] - original['x']:.0f} units from the tourniquet — no proximity check observed",
                severity="low",
            )
        )
    await bridge.set_actor_transform(ctx.pawn_ref, location=original)
    return findings


# ---------------------------------------------------------------------------
# Invariant / diagnostic probes
# ---------------------------------------------------------------------------


async def invariant_probe_pain_consciousness(bridge: EditorBridge, ctx: GameContext, cycle: int) -> list[Finding]:
    """Write hostile-but-typed values into painLevel01/consciousnessLevel01
    (both meant to stay normalized in [0, 1]) and check whether they clamp.

    Live-run note (2026-08-23): the editor's property-write path refuses
    this specific write outright (SetObjectProperties: "could not be set"),
    which reads as these two variables not being externally settable from
    outside the actor (no exposed setter) rather than a gameplay defect —
    so that refusal is caught and skipped here instead of being reported as
    a misleading runtime_script_error. If the write DOES succeed on some
    future build, the clamp check below still runs for real.
    """
    findings: list[Finding] = []
    hostile_values = {"painLevel01": 500.0, "consciousnessLevel01": -50.0}
    try:
        await bridge.set_properties(ctx.gavin_ref, hostile_values)
    except BridgeError:
        return findings
    after = await bridge.get_properties(ctx.gavin_ref, list(hostile_values.keys()))
    for prop, commanded in hostile_values.items():
        value = after.get(prop)
        if isinstance(value, (int, float)) and is_out_of_unit_range(value):
            findings.append(
                Finding(
                    location={"level": ctx.level, "actor": short_name(ctx.gavin_ref), "component": prop},
                    error_type="invariant_violation",
                    game_context={
                        "behavior": "invariant_probe_pain_consciousness",
                        "cycle": cycle,
                        "property": prop,
                        "commanded": commanded,
                    },
                    evidence=f"set {prop}={commanded}, read back {value} (valid range is [0, 1])",
                    severity="med",
                )
            )
    return findings


# A live PIE session's physiology sim keeps ticking in real time between our
# "before" and "after" reads regardless of what the agent does (each read is
# its own network round trip, so several real seconds pass across this
# probe's six key presses). A miniscule float drift on painLevel01 /
# consciousnessLevel01 across that window is expected simulation noise, not
# evidence that a "read-only" key mutated anything — only a change bigger
# than plausible drift is worth reporting as an invariant violation.
_READONLY_DRIFT_TOLERANCE = 0.01


def _meaningfully_changed(before, after) -> bool:
    if isinstance(before, (int, float)) and isinstance(after, (int, float)):
        return abs(before - after) > _READONLY_DRIFT_TOLERANCE
    return before != after


async def diagnostic_readonly_repeat_probe(bridge: EditorBridge, ctx: GameContext, cycle: int) -> list[Finding]:
    """V/B/P are described as read-only status checks. Fire each twice and
    confirm they don't mutate the values they report on (beyond ordinary
    real-time simulation drift — see _READONLY_DRIFT_TOLERANCE)."""
    findings: list[Finding] = []
    watch_props = ["bIsAlive", "painLevel01", "consciousnessLevel01"]
    await bridge.ensure_viewport_focus()
    before = await bridge.get_properties(ctx.gavin_ref, watch_props)
    for key in (KEY_REPORT_STATUS, KEY_CHECK_BREATHING, KEY_CHECK_PULSE):
        await bridge.press_key(key)
        await bridge.press_key(key)
    after = await bridge.get_properties(ctx.gavin_ref, watch_props)
    for prop in watch_props:
        if _meaningfully_changed(before.get(prop), after.get(prop)):
            findings.append(
                Finding(
                    location={"level": ctx.level, "actor": short_name(ctx.gavin_ref), "component": prop},
                    error_type="invariant_violation",
                    game_context={
                        "behavior": "diagnostic_readonly_repeat_probe",
                        "cycle": cycle,
                        "keys_pressed": [KEY_REPORT_STATUS, KEY_CHECK_BREATHING, KEY_CHECK_PULSE],
                    },
                    evidence=f"read-only diagnostic keys changed {prop}: {before.get(prop)!r} -> {after.get(prop)!r}",
                    severity="low",
                )
            )
    return findings


# Rotation order matters for cycle 0 only: the adversarial "secure with
# nothing done yet" probe needs to run before anything else has had a chance
# to advance the tourniquet's state, so it is listed first.
PROBES = [
    interaction_adversarial_secure_first,
    movement_probe_below_floor,
    movement_probe_far_outside,
    interaction_normal_sequence,
    invariant_probe_pain_consciousness,
    movement_probe_inside_geometry,
    movement_probe_extreme_coordinates,
    interaction_repeat_spam_place,
    diagnostic_readonly_repeat_probe,
    interaction_out_of_range,
]
