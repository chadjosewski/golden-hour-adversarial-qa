r"""Repair cycle 1 regression test (verifier correction, 2026-08-23).

The first live run's marquee finding was tainted: interaction_normal_sequence
ran right after movement probes that leave the pawn wherever they last
teleported it, and nothing ever put the pawn back before pressing the
tourniquet verbs. This asserts, against a fake transport, that every
interaction probe now unconditionally resets the pawn to spawn and then
repositions it next to the casualty BEFORE it presses any key -- regardless
of where an earlier probe in the rotation left the pawn.
"""

from __future__ import annotations

import asyncio

import qa_agent.behaviors as behaviors
from qa_agent.behaviors import GameContext
from qa_agent.bridge import EditorBridge
from tests.test_loop_fake_transport import FakeMCPCaller

SPAWN_LOCATION = {"x": 0.0, "y": 0.0, "z": 90.0}
# FakeMCPCaller.get_actor_transform returns this fixed point for any
# non-pawn ref, including the casualty's.
FAKE_CASUALTY_LOCATION = {"x": 800.0, "y": 0.0, "z": 90.0}
# A position far away, standing in for wherever a preceding movement probe
# (below-floor / far-outside / extreme-coordinates) would have left the pawn.
FAR_AWAY_LOCATION = {"x": 99930.0, "y": 0.0, "z": 90.0}

INTERACTION_PROBES_THAT_MUST_REPOSITION = [
    behaviors.interaction_normal_sequence,
    behaviors.interaction_adversarial_secure_first,
    behaviors.interaction_repeat_spam_place,
]


def _make_ctx() -> GameContext:
    return GameContext(
        level="/Fake/Levels/L_Fake.L_Fake",
        pawn_ref="/Fake/Levels/L_Fake.L_Fake:PersistentLevel.BP_FakePawn_C_0",
        gavin_ref="/Fake/Levels/L_Fake.L_Fake:PersistentLevel.BP_Gavin_C_0",
        tourniquet_ref="/Fake/Levels/L_Fake.L_Fake:PersistentLevel.BP_Tourniquet_C_0",
        spawn_location=dict(SPAWN_LOCATION),
    )


def _xform_calls_before_first_press(call_log: list[dict]) -> list[dict]:
    first_press_index = next(i for i, c in enumerate(call_log) if c["tool"] == "PressKey")
    return [c for c in call_log[:first_press_index] if c["tool"] == "set_actor_transform"]


def test_each_interaction_probe_resets_to_spawn_then_moves_near_casualty_before_any_key_press(monkeypatch):
    monkeypatch.setattr(behaviors, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(behaviors, "LOG_SETTLE_SECONDS", 0)

    for probe in INTERACTION_PROBES_THAT_MUST_REPOSITION:
        caller = FakeMCPCaller()
        # Simulate a preceding movement probe having left the pawn far away
        # -- exactly the taint the verifier caught. If the probe under test
        # does not reset position itself, the assertions below will catch it.
        caller.game.pawn_location = dict(FAR_AWAY_LOCATION)
        bridge = EditorBridge(caller)
        ctx = _make_ctx()

        asyncio.run(probe(bridge, ctx, cycle=0))

        xform_calls = _xform_calls_before_first_press(caller.call_log)
        assert len(xform_calls) >= 2, (
            f"{probe.__name__} must issue a reset-to-spawn AND a move-near-casualty "
            f"set_actor_transform call before its first PressKey; got {xform_calls}"
        )
        reset_call, near_casualty_call = xform_calls[0], xform_calls[1]
        assert reset_call["args"]["xform"]["location"] == SPAWN_LOCATION, (
            f"{probe.__name__}'s first transform call must reset the pawn to spawn"
        )
        expected_near = {
            "x": FAKE_CASUALTY_LOCATION["x"],
            "y": FAKE_CASUALTY_LOCATION["y"],
            "z": FAKE_CASUALTY_LOCATION["z"] + behaviors.HAND_Z_OFFSET_BELOW_PAWN_ORIGIN,
        }
        assert near_casualty_call["args"]["xform"]["location"] == expected_near, (
            f"{probe.__name__}'s second transform call must place the pawn so the flat-PIE hand "
            f"lands at the casualty's live position, accounting for the {behaviors.HAND_Z_OFFSET_BELOW_PAWN_ORIGIN}uu "
            "hand offset"
        )


def test_repositioning_lands_within_the_leg_snap_volume_radius():
    proximity = asyncio.run(
        behaviors._position_pawn_near_casualty(EditorBridge(FakeMCPCaller()), _make_ctx())
    )
    assert proximity["distance_hand_to_casualty"] <= behaviors.LEG_SNAP_VOLUME_RADIUS
    assert proximity["in_range_of_leg_snap_volume"] is True


def test_interaction_out_of_range_deliberately_does_not_use_the_near_casualty_reset():
    """The one interaction probe that is SUPPOSED to be out of range must
    not be pulled into the same reposition-near-casualty fix -- that would
    defeat its purpose. It manages its own (far) position explicitly."""
    caller = FakeMCPCaller()
    bridge = EditorBridge(caller)
    ctx = _make_ctx()

    asyncio.run(behaviors.interaction_out_of_range(bridge, ctx, cycle=0))

    xform_calls = _xform_calls_before_first_press(caller.call_log)
    near_casualty_target = {
        "x": FAKE_CASUALTY_LOCATION["x"],
        "y": FAKE_CASUALTY_LOCATION["y"],
        "z": FAKE_CASUALTY_LOCATION["z"] + behaviors.HAND_Z_OFFSET_BELOW_PAWN_ORIGIN,
    }
    assert all(c["args"]["xform"]["location"] != near_casualty_target for c in xform_calls)


class _CorrectlyGuardedCaller(FakeMCPCaller):
    """Models what the REAL game actually does (discovered live, 2026-08-23):
    TryPlace explicitly logs "TryPlace rejected: ..." and leaves `state`
    unchanged, rather than silently doing nothing. The parent FakeMCPCaller
    models the OPPOSITE, genuinely-broken case (silent no-op, no log line)
    so both classification paths have offline coverage."""

    def _apply_key(self, key: str) -> None:
        if key == "Y":
            self.game.logs.append(
                "LogBlueprintUserMessages: [BP_Tourniquet_C_0] [BP_Tourniquet] TryPlace rejected: not over the leg snap volume"
            )
            return
        super()._apply_key(key)


def test_a_correctly_guarded_rejection_is_not_reported_as_interaction_no_effect(monkeypatch):
    """Regression test for the verifier's exact catch: if the game logs an
    explicit rejection line for a verb, a resulting no-op must NOT be
    reported as interaction_no_effect, no matter what the position math
    says. This is the fix that would have caught the first live run's
    tainted marquee finding before it shipped."""
    monkeypatch.setattr(behaviors, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(behaviors, "LOG_SETTLE_SECONDS", 0)
    caller = _CorrectlyGuardedCaller()
    bridge = EditorBridge(caller)
    ctx = _make_ctx()

    findings = asyncio.run(behaviors.interaction_normal_sequence(bridge, ctx, cycle=0))

    place_findings = [f for f in findings if f.game_context.get("step") == "place"]
    assert place_findings == [], (
        "a verb that explicitly logged its own rejection must never be reported as interaction_no_effect"
    )
