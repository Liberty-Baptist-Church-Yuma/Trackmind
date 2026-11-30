"""
Motion smoothing (manual mode): the SpeedShaper that decides which whole speed
the camera is really sent.

Field report: Motion smoothing at 10 made the camera's motion the worst, not the
smoothest. The old setting was a software ramp, a staircase of 1-step speed
changes every 0.1 s: more commands the higher it went, each one making the
camera plan its move again, and a later start on top of the video delay. The
shaper sends few, clean changes and never delays a start.
"""

import pytest

import autotrack
from autotrack import SpeedShaper
from camsim import Camera, pacing, quick_exit, simulate, walk_then_stop
from conftest import FakeVisca


def feed(sh, wants, strength, dt=0.075, t0=100.0):
    """Run the shaper over a list of wanted speeds, one per frame; returns the speed after each."""
    out, t = [], t0
    for w in wants:
        out.append(sh.step(w, t, strength))
        t += dt
    return out


def changes(speeds):
    return sum(1 for a, b in zip(speeds, speeds[1:]) if a != b)


# ── The pieces ─────────────────────────────────────────────────

@pytest.mark.parametrize("strength", [1, 5, 10])
def test_a_move_starts_on_the_very_frame_it_is_wanted(strength):
    """Smoothing never delays a start: that was the old ramp's cost."""
    sh = SpeedShaper()
    assert feed(sh, [0.0, 0.0, 2.2], strength) == [0, 0, 2]
    sh = SpeedShaper()
    assert feed(sh, [-2.0], strength) == [-2]


def test_a_very_fast_start_is_eased_in_over_a_second_step():
    sh = SpeedShaper()
    out = feed(sh, [12.0] * 12, 5)
    assert out[0] < 12 and out[-1] == 12 and changes(out) <= 3


@pytest.mark.parametrize("strength", [1, 5, 10])
def test_a_wobbling_target_does_not_flicker_between_neighbouring_speeds(strength):
    sh = SpeedShaper()
    wants = [2.0, 2.0] + [2.5 + (0.3 if i % 2 else -0.3) for i in range(40)]   # 2.2 / 2.8 alternating
    out = feed(sh, wants, strength)
    assert changes(out) <= 2, out


def test_it_settles_on_the_average_speed_not_the_latest():
    sh = SpeedShaper()
    wants = [2.0] + [2.0, 4.0] * 20               # averages 3: no pulsing between 2 and 4
    out = feed(sh, wants, 5)[8:]
    assert changes(out) <= 1 and set(out) <= {2, 3, 4}


@pytest.mark.parametrize("strength", [1, 5, 10])
def test_one_missed_frame_does_not_stop_the_camera(strength):
    sh = SpeedShaper()
    out = feed(sh, [3.0] * 6 + [0.0] + [3.0] * 6, strength)
    assert 0 not in out[1:]


def test_a_stop_that_lasts_does_stop_and_in_steps_from_speed():
    sh = SpeedShaper()
    out = feed(sh, [8.0] * 12 + [0.0] * 20, 5)
    tail = [v for v in dict.fromkeys(out[12:])]    # distinct values in order
    assert tail[-1] == 0
    assert all(abs(a) > abs(b) for a, b in zip(tail, tail[1:]))
    assert len(tail) >= 3                           # 8 → 4 → 2 → 0, never 8 → 0


def test_a_slow_move_stops_straight_away_once_it_is_over():
    sh = SpeedShaper()
    out = feed(sh, [2.0] * 8 + [0.0] * 10, 5)
    assert out[-1] == 0 and 1 not in out[8:]        # no crawl on the way down


@pytest.mark.parametrize("strength", [1, 10])
def test_it_never_turns_round_without_stopping(strength):
    sh = SpeedShaper()
    out = feed(sh, [4.0] * 8 + [-4.0] * 20, strength)
    assert all(not (a > 0 > b) and not (a < 0 < b) for a, b in zip(out, out[1:]))
    assert out[-1] < 0


@pytest.mark.parametrize("strength", [1, 5, 10])
def test_a_big_gap_is_caught_up_at_once_not_after_the_hold_or_the_average(strength):
    sh = SpeedShaper()
    out = feed(sh, [2.0] * 6 + [9.0] * 12, strength, dt=0.04)
    assert out[6] > 2, out                        # the very frame the speaker gets away: no waiting for the hold
    assert out[-1] >= 6, out                      # and in a few steps, not one lurch, it is up to speed
    assert changes(out) <= 4


def test_slider_at_zero_is_the_old_instant_behaviour():
    from conftest import FakeVisca
    t = autotrack.AutoTracker(FakeVisca())
    autotrack.SETTINGS.motion_smooth = 0
    assert t._shaped(0, 3.4, 1.0) == 3.4 and t._shaped(0, 0.2, 1.1) == 0.2


# ── Closed loop: a speaker, a camera 0.65 s behind ─────────────

SCENES = {
    "pacing":    (lambda: pacing(amp=6, speed=3, pause=3), 28),
    "walk":      (lambda: walk_then_stop(dist=10, speed=4, start=2), 14),
    "quick_exit": (lambda: quick_exit(), 11),
}


def _run(settings, clock, smooth, scene, seed, fov=25):
    s = settings
    s.pan_dead = s.tilt_dead = 0.17
    s.pan_slow = s.tilt_slow = 2
    s.pan_fast = s.tilt_fast = 5
    s.motion_smooth, s.latency_comp, s.auto_mode = smooth, 0.4, False
    cam = Camera(fov=fov, video_latency=0.65, fps=13, miss_rate=0.04, pose_noise=0.012, ramp=0.4)
    script, secs = SCENES[scene]
    return simulate(autotrack, clock, FakeVisca(), script(), cam, seconds=secs, seed=seed)


def _commands(run, after=1.0):
    pan = [p for t, p in zip(run.t, run.pan) if t >= after]
    return sum(1 for a, b in zip(pan, pan[1:]) if a != b)


@pytest.mark.parametrize("scene", list(SCENES))
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_smoothing_means_fewer_commands_and_fewer_stop_starts(settings, clock, scene, seed):
    snap = _run(settings, clock, 0, scene, seed)
    for smooth in (5, 10):
        r = _run(settings, clock, smooth, scene, seed)
        assert _commands(r) <= 0.85 * _commands(snap) + 1, (smooth, _commands(r), _commands(snap))
        assert r.stop_starts(1.0) <= snap.stop_starts(1.0), smooth


@pytest.mark.parametrize("scene", list(SCENES))
def test_the_highest_setting_is_never_worse_than_the_middle_one(settings, clock, scene):
    """The field report: 10 was the worst. It must now be the calmest."""
    mid  = [_run(settings, clock, 5, scene, s) for s in (1, 2, 3)]
    high = [_run(settings, clock, 10, scene, s) for s in (1, 2, 3)]
    assert sum(_commands(r) for r in high) <= sum(_commands(r) for r in mid) + 2
    assert sum(r.stop_starts(1.0) for r in high) <= sum(r.stop_starts(1.0) for r in mid) + 1
    assert sum(r.lost_frames() for r in high) == 0


@pytest.mark.parametrize("fov", [25, 12])
@pytest.mark.parametrize("smooth", [5, 10])
def test_smoothing_does_not_cost_the_framing(settings, clock, fov, smooth):
    """
    Fewer, calmer moves put the speaker a little further from the middle on average (a camera
    that moves less sits less tightly on them), but never nearer the edge or out of the picture.
    """
    snap = [_run(settings, clock, 0, "pacing", s, fov) for s in (1, 2, 3)]
    r    = [_run(settings, clock, smooth, "pacing", s, fov) for s in (1, 2, 3)]
    mean = lambda runs: sum(x.mean_error(1.0) for x in runs) / len(runs)
    assert mean(r) <= 1.2 * mean(snap)
    assert sum(x.lost_frames() for x in r) <= sum(x.lost_frames() for x in snap)
    assert max(x.max_error(1.0) for x in r) <= max(x.max_error(1.0) for x in snap) + 0.05


@pytest.mark.parametrize("smooth", [1, 10])
def test_a_higher_setting_does_not_start_the_camera_later(settings, clock, smooth):
    def first_move(r):
        return next(t for t, p in zip(r.t, r.pan) if p != 0 and t > 1.0)
    base = first_move(_run(settings, clock, 1, "walk", 1))
    assert first_move(_run(settings, clock, smooth, "walk", 1)) <= base + 0.08
