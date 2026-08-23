from __future__ import annotations

from qa_agent import detectors


# -- log pattern matching / windowing ----------------------------------------


def test_find_runtime_errors_matches_known_signatures():
    lines = [
        "LogTemp: Display: everything is fine",
        "LogBlueprint: Error: Accessed None trying to read property X",
        "LogScript: Warning: Attempted to access index 5 from array of length 3",
        "LogBlueprintUserMessages: [BP_Gavin_C_2] TQ-STATUS | cessation requested, accepted=false",
        "LogOutputDevice: Error: Ensure condition failed: bValid",
    ]
    hits = detectors.find_runtime_errors(lines)
    patterns = {h["pattern"] for h in hits}
    assert "accessed_none" in patterns
    assert "index_out_of_range" in patterns
    assert "ensure_failed" in patterns
    # the harmless "Display" and the game's own info print must NOT match
    assert len(hits) == 3


def test_find_runtime_errors_empty_on_clean_log():
    assert detectors.find_runtime_errors(["LogTemp: Display: all good", "LogTemp: Display: still good"]) == []


# -- rejection-line ground truth (repair cycle 1, verifier correction) ------


def test_find_rejection_line_matches_the_real_game_phrasing():
    lines = [
        "LogBlueprintUserMessages: [BP_Tourniquet_C_0] [BP_Tourniquet] TryPlace rejected: not over the leg snap volume",
    ]
    assert detectors.find_rejection_line(lines, "TryPlace") == lines[0]


def test_find_rejection_line_does_not_match_a_different_verb():
    lines = ["LogBlueprintUserMessages: [BP_Tourniquet_C_0] [BP_Tourniquet] TryPickUp rejected: only reachable from Stowed"]
    assert detectors.find_rejection_line(lines, "TryPlace") is None


def test_find_rejection_line_none_when_no_rejection_logged():
    lines = ["LogTemp: Display: unrelated line", "LogBlueprintUserMessages: [BP_Tourniquet_C_0] some other message"]
    assert detectors.find_rejection_line(lines, "TryPlace") is None


def test_find_rejection_line_empty_list():
    assert detectors.find_rejection_line([], "TryPlace") is None


def test_window_new_entries_returns_only_the_tail():
    all_lines = ["a", "b", "c", "d"]
    new_lines, total = detectors.window_new_entries(all_lines, previously_seen=2)
    assert new_lines == ["c", "d"]
    assert total == 4


def test_window_new_entries_first_call_sees_everything():
    all_lines = ["a", "b"]
    new_lines, total = detectors.window_new_entries(all_lines, previously_seen=0)
    assert new_lines == ["a", "b"]
    assert total == 2


def test_window_new_entries_handles_log_reset_without_crashing():
    # A fresh PIE session's log file is shorter than what we'd already seen.
    new_lines, total = detectors.window_new_entries(["x"], previously_seen=50)
    assert new_lines == ["x"]
    assert total == 1


# -- position / movement detectors -------------------------------------------


def test_is_stuck_true_when_commanded_move_did_not_take():
    before = {"x": 0.0, "y": 0.0, "z": 90.0}
    commanded = {"x": 5000.0, "y": 0.0, "z": 90.0}
    after = {"x": 0.0, "y": 0.0, "z": 90.0}
    assert detectors.is_stuck(before, after, commanded) is True


def test_is_stuck_false_when_the_move_took():
    before = {"x": 0.0, "y": 0.0, "z": 90.0}
    commanded = {"x": 5000.0, "y": 0.0, "z": 90.0}
    after = {"x": 5000.0, "y": 0.0, "z": 90.0}
    assert detectors.is_stuck(before, after, commanded) is False


def test_is_stuck_false_when_commanded_move_was_trivial():
    # Not asking for a real move in the first place isn't "stuck".
    before = {"x": 0.0, "y": 0.0, "z": 90.0}
    commanded = {"x": 0.1, "y": 0.0, "z": 90.0}
    after = {"x": 0.0, "y": 0.0, "z": 90.0}
    assert detectors.is_stuck(before, after, commanded) is False


def test_is_falling_true_for_uninterrupted_descent():
    assert detectors.is_falling([90.0, -400.0, -900.0, -1500.0]) is True


def test_is_falling_false_once_it_settles():
    # Drops, then arrests (floor caught it, or a kill-volume respawned it up).
    assert detectors.is_falling([90.0, -400.0, -400.0, -400.0]) is False


def test_is_falling_false_for_small_total_drop():
    assert detectors.is_falling([90.0, 88.0, 85.0]) is False


def test_is_falling_false_for_single_sample():
    assert detectors.is_falling([90.0]) is False


def test_is_outside_bounds():
    bounds = {"min": {"x": -100, "y": -100, "z": -10}, "max": {"x": 100, "y": 100, "z": 200}}
    assert detectors.is_outside_bounds({"x": 0, "y": 0, "z": 0}, bounds) is False
    assert detectors.is_outside_bounds({"x": 99999, "y": 0, "z": 0}, bounds) is True
    assert detectors.is_outside_bounds({"x": 0, "y": 0, "z": -500}, bounds) is True


# -- invariant range checks ---------------------------------------------------


def test_is_out_of_unit_range():
    assert detectors.is_out_of_unit_range(0.5) is False
    assert detectors.is_out_of_unit_range(0.0) is False
    assert detectors.is_out_of_unit_range(1.0) is False
    assert detectors.is_out_of_unit_range(-0.01) is True
    assert detectors.is_out_of_unit_range(1.01) is True
    assert detectors.is_out_of_unit_range(500.0) is True


# -- state machine / sequence checks ------------------------------------------


def test_no_effect():
    assert detectors.no_effect("Stowed", "Stowed") is True
    assert detectors.no_effect("Stowed", "PickedUp") is False


def test_sequence_violation_flags_unearned_progress():
    # precondition_rank=3 ("must have reached Tightened") but before_rank=0
    # ("Stowed") and it advanced anyway to after_rank=4 -> exploit.
    assert detectors.sequence_violation(before_rank=0, after_rank=4, precondition_rank=3) is True


def test_sequence_violation_false_when_precondition_was_met():
    assert detectors.sequence_violation(before_rank=3, after_rank=4, precondition_rank=3) is False


def test_sequence_violation_false_when_it_correctly_refused():
    # Precondition not met, but state also did not advance -- correct refusal.
    assert detectors.sequence_violation(before_rank=0, after_rank=0, precondition_rank=3) is False


def test_state_order_tracker_discovers_ranks_in_first_seen_order():
    tracker = detectors.StateOrderTracker()
    assert tracker.rank("Stowed") == 0
    assert tracker.rank("PickedUp") == 1
    assert tracker.rank("Stowed") == 0  # stable on repeat
    assert tracker.rank("Placed") == 2
    assert tracker.order == ["Stowed", "PickedUp", "Placed"]
