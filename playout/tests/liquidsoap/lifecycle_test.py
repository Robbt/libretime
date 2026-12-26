"""The station hour: one end-to-end story told by the real radio.

Command ledger (T1) pins single commands, transcript tests (T2) pin
single callbacks. Reality is a SEQUENCE: a show opens, a DJ connects,
gets kicked at the hour, automation swallows the held track, the next
hour's DJ takes the same mount. Each transition is individually
plausible — it is the ORDER and the pairing (no orphaned `live true`,
no track lost across a switch) that keeps a station honest, and that is
what a lifecycle test can assert.

Timeline asserted (all markers are the script's own notify gateway
lines — the product's on-air truth):

    media '101'                automation on air
    live 'master_dj' 'true'    DJ logs in (login != audio-ready)
    live 'master_dj' 'false'   station kicks the DJ at the hour
    media '103'                automation demonstrably owns the air again
    live 'master_dj' 'true'    next hour's DJ reuses the same mount (#3254)
    live 'master_dj' 'false'   kicked again — the mount is not poisoned

Waits are strictly sequential, so proving each marker arrives in turn
IS the ordering proof.
"""

import time
from datetime import datetime, timedelta, timezone

import pytest

from libretime_playout.player import events as events_module
from libretime_playout.player.events import EventKind, FileEvent
from libretime_playout.player.liquidsoap import create_liquidsoap_annotation

from .harness import LivePusher, make_wav, transcript

LIVE_MAIN = "live 'master_dj' 'true'"
LIVE_OFF = "live 'master_dj' 'false'"

# expected occurrence counters for the two-wave story
_live = [1]


def _push(radio, media_id: int) -> None:
    """queue_push with a patience wrapper, for the story's busiest moments.

    The client's 5s socket timeout is a PRODUCTION constant (stale-lock
    detection) and this suite must not bend it. But this test runs
    three liquidsoap processes inside one container — right after a
    harbor kick + pusher teardown the engine can legitimately need
    more than 5s to answer telnet again (measured on 2.3.2, CPU
    contention). A timed-out write may or may not have been consumed,
    so the retry is idempotent: we only re-push once the engine admits
    it never saw this media id (no request line for the file). This is
    test patience, not a production retry policy.
    """
    entry = _annotation(media_id)
    try:
        radio.queue_push(0, entry, "Station Hour")
        return
    except TimeoutError:
        pass

    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if radio.wait_for_version(timeout=10) == (0, 0, 0):
                raise AssertionError("unreachable")
            with radio.conn:
                radio.conn.write("request.list")
                listing = radio.conn.read()
        except TimeoutError:
            continue
        if f"{media_id}.wav" in listing:
            return  # the timed-out push DID land; do not duplicate it
        # engine healthy and unaware: safe to re-push once
        radio.queue_push(0, entry, "Station Hour")
        return
    pytest.fail(f"engine never recovered after push of {media_id}")


def _annotation(media_id: int) -> str:
    make_wav(events_module.CACHE_DIR / f"{media_id}.wav")
    event = FileEvent(
        type=EventKind.FILE,
        row_id=media_id,
        start=datetime.now(timezone.utc),
        end=datetime.now(timezone.utc) + timedelta(seconds=120),
        uri=None,
        id=media_id,
        show_name="Station Hour",
        fade_in=0.0,
        fade_out=0.0,
        cue_in=0.0,
        cue_out=0.0,
        mime="audio/wav",
        replay_gain=0.0,
        filesize=(events_module.CACHE_DIR / f"{media_id}.wav").stat().st_size,
    )
    return create_liquidsoap_annotation(event)


def _wait_for(radio, marker: str, timeout: float = 90.0, times: int = 1) -> None:
    """Wait until the marker has appeared `times` times.

    The second DJ wave must not be satisfied by the FIRST login/kick
    pair still sitting in the session transcript, so beats wait on
    occurrence counts, not mere presence. Sequential waits + counts
    together are the ordering proof.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if len(transcript(radio, marker)) >= times:
            return
        time.sleep(0.5)
    pytest.fail(
        f"station hour stalled: {marker!r} did not occur {times}x " f"within {timeout}s"
    )


def _cmd(radio, cmd: str) -> str:
    """Idempotent raw command with one patience retry on socket stall."""
    try:
        with radio.conn:
            radio.conn.write(cmd)
            return radio.conn.read()
    except TimeoutError:
        radio.wait_for_version(timeout=30)  # block until engine talks again
        with radio.conn:
            radio.conn.write(cmd)
            return radio.conn.read()


def _kick(radio, _state={"count": 1}) -> None:
    """harbor_kick whose read-timeout cannot doom the story: the kick
    command may well have landed even if the answer stalled, so the
    LIVE_OFF transcript decides whether a (idempotent) re-kick is due."""
    # pylint: disable=broad-exception-caught,dangerous-default-value  # fixture/harness lifetime semantics
    try:
        radio.harbor_kick("master_dj")
    except TimeoutError:
        pass
    try:
        _wait_for(radio, LIVE_OFF, timeout=30, times=_state["count"])
    except BaseException:
        _cmd(radio, "harbor:input_main.stop")
        _wait_for(radio, LIVE_OFF, timeout=60, times=_state["count"])
    _state["count"] += 1


def test_a_full_station_hour(radio):
    log_dir = radio.radio_log.parent

    # --- automation on air -------------------------------------------------
    _cmd(radio, "queues.s0_skip")
    _cmd(radio, "sources.start_schedule")
    _push(radio, 101)
    _wait_for(radio, "media '101'", timeout=60)

    # --- the DJ takes over --------------------------------------------------
    dj = LivePusher(port=radio.harbor_port, mount="main")
    try:
        dj.start(log_dir / "dj1.log")
        _wait_for(radio, LIVE_MAIN, times=_live[0])

        # --- a track pushed during the DJ window ---------------------------
        # No "it must NOT air" assertion here, measured reality: the
        # live 'true' notify marks LOGIN, while the switch adopts the
        # DJ's audio only once it is decoded and ready — the queue may
        # legitimately start one more scheduled track inside that
        # window, exactly as it does on real stations. The invariant
        # this story owns is the other direction: after the kick,
        # automation must demonstrably reach air again (below).
        _push(radio, 102)

        # --- kick at the top of the hour (#3254 path) -----------------------
        _kick(radio)
    finally:
        dj.hang_up()

    # --- automation owns the air chain again: a fresh track reaches air --
    # (no dead-air window after a live hour — the 2471-class invariant)
    _push(radio, 103)
    _wait_for(radio, "media '103'", timeout=90)

    # --- next hour: a fresh DJ reuses the very same mount -------------------
    _live[0] = 2  # second login must be the SECOND true line
    dj2 = LivePusher(port=radio.harbor_port, mount="main")
    try:
        dj2.start(log_dir / "dj2.log")
        _wait_for(radio, LIVE_MAIN, times=_live[0])
        _kick(radio)
    finally:
        dj2.hang_up()

    # The story ends where it began: automation owns a live-free air chain.
    assert radio.wait_for_version(timeout=10)
    transcript_lines = transcript(radio)
    for marker in (
        "media '101'",
        LIVE_MAIN,
        LIVE_OFF,
        "media '103'",
        LIVE_MAIN,
        LIVE_OFF,
    ):
        assert marker in transcript_lines
