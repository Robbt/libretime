"""Audio truth: measure what LISTENERS actually receive.

Every tier so far asserts the CONTROL plane — commands answered,
notifies fired. This tier taps the bytes the relay receives, decodes
them with the engine itself, and measures dBFS: the fade a producer
scheduled, the replay gain that must not blast a listener's ears, the
cue point that must skip the dead air at the head. If a liquidsoap
release ever accepts all commands but changes what they DO to audio,
the control plane stays green and this tier is what catches it.

The measurement is deliberately relative (track-vs-track, ramp-vs-
plateau), because encoder warm-up and network jitter are real and
absolute dBFS claims would flake; the physics being asserted is
impossible to satisfy by accident.
"""

import time
from pathlib import Path

import pytest

from libretime_playout.player import events as events_module

from .harness import decode_to_wav, loud_span_dbfs, make_wav, rms_dbfs, transcript

_CAP_N = [0]


def _ask(radio, cmd: str) -> str:
    with radio.conn:
        radio.conn.write(cmd)
        return radio.conn.read().strip()


def _capture_broadcast(radio, media_id: int, annotations: str,
                       trailing: float = 4.0) -> Path:
    """Capture the relay stream across one full 8 s tone track plus
    trailing silence, decode with the engine, return the wav path."""
    wav_src = events_module.CACHE_DIR / f"{media_id}.wav"
    make_wav(wav_src, seconds=8.0)

    entry = (
        f'annotate:media_id="{media_id}",schedule_table_id="{media_id}"'
        f'{annotations}:{wav_src}'
    )
    _ask(radio, "sources.start_schedule")
    with radio.conn:
        radio.conn.write(f"s0.push {entry}")
        radio.conn.read()

    # Push first, tap LAST: other tiers leave backlog queued, and a
    # listener (us) receives it all — capturing from push time would
    # record minutes of foreign audio and then decode it in real time.
    # Drain until the queue holds (almost) only our track: skip while
    # our request is still LISTED (= not yet playing), marker-free.
    our_marker = f"media '{media_id}'"
    deadline = time.monotonic() + 120
    while not transcript(radio, our_marker):
        with radio.conn:
            radio.conn.write("request.list")
            listed = radio.conn.read()
        if f"{media_id}.wav" not in listed:
            break  # ours is current or already started: capture window now
        _ask(radio, "queues.s0_skip")
        time.sleep(1.0)
        if time.monotonic() > deadline:
            break

    _CAP_N[0] += 1
    cap = radio.radio_log.parent / f"cap{_CAP_N[0]}.mp3"
    decoded = radio.radio_log.parent / f"cap{_CAP_N[0]}.wav"

    radio.icecast.start_capture(cap)
    try:
        if not transcript(radio, our_marker):
            # ours still listed: one final skip advances straight into it
            _ask(radio, "queues.s0_skip")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if transcript(radio, our_marker):
                break
            time.sleep(0.25)
        else:
            pytest.fail(f"track {media_id} never reached air during capture")
        time.sleep(8.0 + trailing)
    finally:
        radio.icecast.stop_capture()

    assert cap.exists() and cap.stat().st_size > 10_000, (
        f"relay captured only {cap.stat().st_size if cap.exists() else 0} "
        "bytes — nothing was streamed to measure"
    )
    # Decode is real-time paced and output.file happily writes silence
    # forever once single() runs dry (measured: 240 s of wav from a 12 s
    # capture). Bound the decoder by the audio the capture CAN hold —
    # 128 kbps = 16 KB/s — plus grace, then SIGTERM finalizes the wav.
    decode_to_wav(cap, decoded, timeout=cap.stat().st_size / 16_000 + 20)
    return decoded


def _loud_start(path: Path) -> float:
    """Seconds until the first loud window (track start on the tape)."""
    peak = rms_dbfs(path)
    t = 0.0
    while t < 20.0:
        if rms_dbfs(path, t, t + 0.2) >= peak - 20.0:
            return t
        t += 0.1
    return 0.0


def test_replay_gain_actually_moves_the_stream(radio):
    """replay_gain '0 dB' vs '-20 dB' on the same generated tone must
    land ~20 dB apart at the listener. This is the one annotation whose
    whole job is decibels — if gain application ever breaks (missing
    normalize stage, sign flip, 2.x amplify semantics), control-plane
    tests will all pass while the station is audibly wrong."""
    flat = _capture_broadcast(radio, 120, ',replay_gain="0.0 dB"')
    quiet = _capture_broadcast(radio, 121, ',replay_gain="-20.0 dB"')

    loud_db = max(rms_dbfs(flat, _loud_start(flat) + 1, None), -90)
    quiet_db = max(rms_dbfs(quiet, _loud_start(quiet) + 1, None), -90)
    delta = loud_db - quiet_db
    assert 13.0 < delta < 27.0, (
        f"replay gain -20 dB measured {delta:.1f} dB at the relay — "
        "gain application drifted from the contract"
    )


def test_fade_in_ramps_instead_of_slapping(radio):
    """liq_fade_in="4.0": the first half-second of the track must sit
    far below its own plateau. A release that silently drops fade
    callbacks is inaudible in transcripts and deafening on air."""
    track = _capture_broadcast(radio, 122, ',liq_fade_in="4.0"')
    start = _loud_start(track)
    head = rms_dbfs(track, start, start + 0.5)
    plateau = rms_dbfs(track, start + 4.5, start + 7.5)
    assert plateau - head > 8.0, (
        f"fade-in head {head:.1f} dBFS vs plateau {plateau:.1f} dBFS — "
        "no ramp measured (fade callback regression?)"
    )


def test_cue_in_skips_head_audio(radio):
    """liq_cue_in="2.0" on an 8 s tone must shorten audible content by
    about two seconds versus the same tone un-cued — measured as loud
    span, not as any request bookkeeping."""
    plain = _capture_broadcast(radio, 123, "")
    plain_loud, _ = loud_span_dbfs(plain)

    cued = _capture_broadcast(radio, 124, ',liq_cue_in="2.0"')
    cued_loud, _ = loud_span_dbfs(cued)

    assert plain_loud - cued_loud >= 1.0, (
        f"cue_in=2.0 shortened the stream by only "
        f"{plain_loud - cued_loud:.1f}s (plain {plain_loud:.1f}s, "
        f"cued {cued_loud:.1f}s) — cue application drifted"
    )
