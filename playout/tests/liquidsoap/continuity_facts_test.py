# pylint: disable=import-outside-toplevel  # mechanical restack (tip polish reviews)
"""Continuity facts: the engine behavior four playout PRs stand on.

Incident #2471 produced a cluster of playout hardening — cache-cleanup
grace (#3402), never re-pushing an ended row and a stop() that really
flushes (#3406), never pushing cue ranges lateness has fully consumed
(#3407). Every one of those carries a PREMISE about what the engine
does: skip leaves pending items; duplicate pushes air twice; a missing
file must not poison the queue; an exhausted cue ends a request
instantly.

Those premises were reasoned from incident transcripts, never
measured as first-class engine facts — and four engines are under
CI now, not one. This tier listens to the relay with the same
decode-and-measure machinery as the audio-truth tier and records what
2.1.3 through 2.4.1 actually do, so the playout-side fixes stand on
recorded behavior instead of folklore. If a future engine release
changes any of these facts, the affected playout design gets a red
test naming the exact assumption that moved.

The oracle is LOUD SECONDS on the listener's tape. Transcripts cannot
carry some of these facts (a doubled media id is indistinguishable in
the log, and a track that never plays leaves no marker of its own),
and gateways carry no timestamps — but audio cannot lie about how
much of it existed.
"""

import time
from pathlib import Path

import pytest

from libretime_playout.player import events as events_module

from .harness import decode_to_wav, loud_span_dbfs, make_wav, transcript

_FACT_N = [0]  # capture files must not collide with the audio tier's


def _ask(radio, cmd: str) -> str:
    with radio.conn:
        radio.conn.write(cmd)
        return radio.conn.read().strip()


def _push(
    # pylint: disable=import-outside-toplevel,too-many-arguments,too-many-positional-arguments  # fixture/harness lifetime semantics
    radio,
    media_id: int,
    seconds: float = 8.0,
    annotations: str = "",
    amp: float = 0.4,
    delete_after: bool = False,
) -> None:
    src = events_module.CACHE_DIR / f"{media_id}.wav"
    make_wav(src, seconds=seconds, amp=amp)
    entry = (
        f'annotate:media_id="{media_id}",schedule_table_id="{media_id}"'
        f"{annotations}:{src}"
    )
    with radio.conn:
        radio.conn.write(f"s0.push {entry}")
        radio.conn.read()
    if delete_after:
        # The consequence #3402 guards against, reproduced WITHOUT the
        # race: cache cleanup deleted a file a live request still
        # referenced; here it is simply gone before resolution.
        src.unlink()


def _queue_pending(radio) -> int:
    """Count of requests pending in our schedule slot.

    Two measured engine facts went into this reader. The global
    `request.list` is gone on 2.4.1 ('unknown command'), so we use
    the per-queue listing that push/skip ride on — present on every
    engine under CI. And its output shape differs: 2.4.1 prints one
    bare request-id integer per pending item, older engines print
    URIs. Lines are therefore counted by shape — an id line is
    digits-only (plus an optional tab-delimited preview, which is
    stripped before the number test). Anything unrecognisable counts
    as pending: a phantom skip is harmless, a missed one is not.
    """
    with radio.conn:
        radio.conn.write("s0.queue")
        raw = radio.conn.read()
    n = 0
    for line in raw.splitlines():
        head = line.strip().split("\t")[0].strip()
        if head and (head.isdigit() or ".wav" in line):
            n += 1
    return n


def _wait_active(radio, media_id: int, timeout: float = 120.0) -> bool:
    """The engine notified THIS media_id — it is (or was) active.
    Marker truth beats queue archaeology: a station's own notify
    transcript is the product oracle everything else defers to."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if transcript(radio, f"media '{media_id}'"):
            return True
        time.sleep(0.25)
    return False


def _drain_foreign(radio, anchor_id: int, keep_anchor: int = 0) -> None:
    """Skip until OUR anchor is no longer queued behind foreign
    backlog: stop once the anchor's notify fired, or once the slot's
    pending count falls to `keep_anchor` (the fallback when the
    anchor itself is the sacrificial silent dummy — grace lets it
    stay queued to absorb what is ahead of the tracks under test).

    Every test pushes its anchor FIRST and alone; skipping is then
    safe by construction — the only request we could ever skip away
    is foreign or our own sacrificial anchor. (An earlier version
    read '.wav' out of s0.queue to tell ours from foreign; on 2.4.1
    the listing shows bare request ids, the read was blind, and the
    measured wreckage — a 32 s 'probe-only' window — was the
    evidence.)"""
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if transcript(radio, f"media '{anchor_id}'"):
            return
        if _queue_pending(radio) <= keep_anchor:
            return
        _ask(radio, "queues.s0_skip")
        time.sleep(0.4)


def _tape(radio, hold_after_marker: float, marker_id: int) -> Path:
    """Tap the relay NOW, wait for marker_id's notify (a stale marker
    in the session log exits immediately — deliberate: the window is
    then measured from capture start), hold, stop, decode."""
    _FACT_N[0] += 1
    cap = radio.radio_log.parent / f"fact{_FACT_N[0]}.mp3"
    decoded = radio.radio_log.parent / f"fact{_FACT_N[0]}.wav"

    radio.icecast.start_capture(cap)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if transcript(radio, f"media '{marker_id}'"):
                break
            time.sleep(0.25)
        else:
            pytest.fail(f"track {marker_id} never reached air during capture")
        time.sleep(hold_after_marker)
    finally:
        radio.icecast.stop_capture()

    assert (
        cap.exists() and cap.stat().st_size > 10_000
    ), "relay captured nothing — no bytes, no facts"
    decode_to_wav(cap, decoded, timeout=cap.stat().st_size / 16_000 + 20)
    return decoded


def test_stop_style_skip_leaves_pending_items_unflushed(radio):
    """What today's stop() primitive does NOT do: the registered
    queues.sN_skip wraps source.skip, which cuts the ACTIVE request
    only. An item pushed behind it — a duplicate from a bootstrap
    race (#3415) — survives and airs, shifting the station one item
    behind its own schedule. That survival is #3406's premise,
    recorded here on every engine.

    Tape structure: A airs partially (skip ~2 s in), then B — pushed
    BEFORE the skip, the squatter — then C, pushed after. Loud
    seconds ≈ A-remnant + B + C ≈ 21. Had skip flushed pending
    requests, the tape could hold at most A-remnant + C ≈ 13.
    """
    _push(radio, 900)
    _drain_foreign(radio, 900)  # foreign backlog dies
    assert _wait_active(radio, 900, 60), "anchor A never aired"
    _push(radio, 901)  # B: the squatter
    time.sleep(2.0)

    _FACT_N[0] += 1
    cap = radio.radio_log.parent / f"fact{_FACT_N[0]}.mp3"
    decoded = radio.radio_log.parent / f"fact{_FACT_N[0]}.wav"

    radio.icecast.start_capture(cap)
    try:
        _ask(radio, "queues.s0_skip")  # EXACTLY what stop() sends today
        _push(radio, 902)  # C: what the schedule wants next
        deadline = time.monotonic() + 45
        while not transcript(radio, "media '902'"):
            if time.monotonic() > deadline:
                pytest.fail("C never aired — the queue wedged outright")
            time.sleep(0.25)
        time.sleep(9.5)
    finally:
        radio.icecast.stop_capture()

    decode_to_wav(cap, decoded, timeout=cap.stat().st_size / 16_000 + 20)
    loud, _ = loud_span_dbfs(decoded)
    assert loud >= 18.0, (
        f"tape holds {loud:.1f} s after skip + one push — on this "
        "engine a skip apparently DOES evict pending items, changing "
        "the premise #3406's flush-on-stop is built on (re-measure before "
        "merging anything that assumes the opposite)"
    )


def test_flush_and_skip_empties_the_slot(radio):
    """The other half of #3406: the command it puts in stop()'s place,
    per engine. A fix is only as good as its primitive — measured, not
    asserted. Two pushes into one slot, flush_and_skip, then a probe:
    the pending request's notify marker may NEVER fire — that single
    fact is the contract.

    (Loudness was the first oracle here and it produced measured
    FALSE REDS by design: flush cuts the active anchor mid-play, so
    even a perfectly flushed tape legitimately carries
    anchor-remnant + probe ≈ 15 s — and an item's request id is not
    its media id, so no queue listing can name what it dropped. The
    engine's own transcript is the only witness with media identity.)"""
    _push(radio, 910)
    _drain_foreign(radio, 910)
    # Notify-proven active, not merely "queue looks empty": between
    # push and air a request transits the prefetch chain, where the
    # slot listing no longer sees it (measured) — flushing during that
    # transit would prove nothing about pending semantics.
    assert _wait_active(radio, 910, 60), "anchor never aired to be flushed from"
    _push(radio, 911)  # the item that must die
    time.sleep(1.0)  # let resolution register it

    resp = _ask(radio, "s0.flush_and_skip")
    assert "unknown" not in resp.lower(), (
        f"flush_and_skip is not a command on this engine ({resp!r}) — "
        "#3406 would ship a stop() whose command the engine refuses"
    )

    # The answer is a marker-timeline fact: 912's notify can only
    # arrive after whatever survived the flush, and 911's notify must
    # never arrive at all. No capture, no decode, no clock games.
    _push(radio, 912)  # probe: only this may be heard
    aired_first = None
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and aired_first is None:
        if transcript(radio, "media '911'"):
            aired_first = 911
        elif transcript(radio, "media '912'"):
            aired_first = 912
        else:
            time.sleep(0.25)
    assert aired_first != 911, (
        "the pending request SURVIVED flush_and_skip and aired — the "
        "primitive stop() would rely on is lying on this engine"
    )
    assert aired_first == 912, (
        "neither survivor nor probe aired within 60 s — flush_and_skip "
        "did not just flush, it killed the slot itself"
    )


def test_duplicate_push_airs_twice(radio):
    """Nothing between playout and the listener de-duplicates: the
    same media pushed twice plays twice (~16 loud seconds of one 8 s
    tone). 'Was this row already handed to Liquidsoap?' can therefore
    only live in playout's bookkeeping — the premise of #3406's
    re-push guard."""
    _push(radio, 920)
    _drain_foreign(radio, 920)
    assert _wait_active(radio, 920, 60), "first copy never aired"
    _push(radio, 920)  # the bootstrap-race replay

    decoded = _tape(radio, 16.5, 920)  # stale marker: OK
    loud, _ = loud_span_dbfs(decoded)
    assert loud >= 14.0, (
        f"double push measured only {loud:.1f} s — some layer quietly "
        "de-duplicated the replay; the playout-side guard would need "
        "rethinking (one copy ≈ 8 s, two ≈ 16)"
    )


def test_missing_file_does_not_poison_the_queue(radio):
    """The blast radius #3402's grace period protects: a file vanishes
    while a live request references it — reproduced as a deterministic
    consequence (gone before resolution) instead of a racing one. The
    engine fact that keeps a bad afternoon from becoming dead air: the
    error is contained, the NEXT request airs, and the relay keeps
    receiving bytes the whole way through."""
    before = radio.icecast.bytes_received
    _push(radio, 930, delete_after=True)  # queued, then gone
    _drain_foreign(radio, 930)  # foreign backlog dies; the bad
    # request burns down in the open
    _push(radio, 931)  # the schedule must not die here

    decoded = _tape(radio, 9.0, 931)
    loud, _ = loud_span_dbfs(decoded)
    assert loud >= 5.5, (
        "survivor track silent on the tape — a missing file poisoned "
        "the queue slot: the #2471 wedge, engine-recorded"
    )
    during = radio.icecast.bytes_received - before
    assert during > 40_000, (
        f"relay saw only {during} bytes across the window — the stream "
        "stopped instead of degrading around the bad request"
    )


def test_exhausted_cue_ends_the_request_and_the_queue_survives(radio):
    """#3407's premise at the engine: a cue range lateness has fully
    consumed (liq_cue_in past the end of the file).

    ENGINE FACTS, measured per engine — this is the divergence record:

    * 2.3.2 / 2.4.1 transcripts show the exhausted request ending at
      once ("Decoding … ended: End_of_file" seconds after it is
      prepared) — and 2.4.1 additionally airs it (the earlier tape
      read: full-track loud seconds), so its end is neither clean nor
      silent. Until #3407 merges, main pushes exactly such requests
      on late wake-ups, and on 2.4.1 every one RE-AIRS consumed
      content in full. The playout-side skip is not belt-and-braces;
      it is the only defense.
    * 2.2.4 carries a nastier compound, reproduced only AFTER a
      missing-file request had come and gone earlier in the session
      (the #3402 poison class): the exhausted cue airs, the FOLLOWER
      airs too — but no media notify fires for either (radio.log:
      notify lines for every track up to the dummy, then decoded
      audio with silence from the transcript). The engine's own
      track-boundary channel dies. An oracle keyed on notifies would
      read a wedged station while audio flows; that false-blindness
      is why this test measures a fixed-window TAIL SEGMENT of the
      tape instead. It is also the most alarming exhibit assembled
      for this cluster: the listener keeps hearing music while
      playout's schedule bookkeeping goes deaf — the #2471 failure
      family, engine-recorded, on a supported release.

    The invariant pinned here never moves on any engine: whatever the
    exhausted request costs, the NEXT schedule item airs and the
    relay never stops streaming bytes."""
    # pylint: disable=import-outside-toplevel,too-many-arguments,too-many-positional-arguments  # fixture/harness lifetime semantics
    before = radio.icecast.bytes_received

    # Window budget: worst-case prefix is ≤8 s of previous-test tail
    # + ≤8 s dummy + ≤8 s exhausted-track-if-aired (2.4.1) ≈ 24 s,
    # then 8 s of follower. A 44 s capture with a 20 s tail segment
    # keeps ≥12 s of margin against prefetch/notify pacing jitter —
    # the first version (36 s tape, 14 s tail) had ~2 s and a board
    # run proved that margin is where flaky reds are born.
    # Drain to a KNOWN prefix budget first: whatever earlier tiers or
    # earlier tests in this file left pending gets skipped while the
    # dummy is allowed to remain (keep_anchor=1) — without this, an
    # inherited backlog stacked beyond the fixed 36 s window and the
    # follower fell off the measured tail (full-board false red,
    # reproduced on 2.3.2/2.4.1; file-alone runs were green, which is
    # how the coupling hid until the full board).
    _push(radio, 940, amp=0.0001)  # silent dummy: absorbs backlog
    _drain_foreign(radio, 940, keep_anchor=1)
    _push(radio, 941, annotations=',liq_cue_in="12.0"')  # 8 s file, cue past end
    _push(radio, 942)  # the follower — must be audible

    _FACT_N[0] += 1
    cap = radio.radio_log.parent / f"fact{_FACT_N[0]}.mp3"
    decoded = radio.radio_log.parent / f"fact{_FACT_N[0]}.wav"
    radio.icecast.start_capture(cap)
    try:
        time.sleep(44.0)
    finally:
        radio.icecast.stop_capture()
    assert cap.stat().st_size > 10_000, "nothing captured"
    decode_to_wav(cap, decoded, timeout=cap.stat().st_size / 16_000 + 20)

    import wave

    with wave.open(str(decoded)) as w:
        dur = (
            min(
                w.getnframes(),
                max(0, decoded.stat().st_size - 44)
                // (w.getnchannels() * w.getsampwidth()),
            )
            / w.getframerate()
        )
    from .harness import rms_dbfs

    peak = rms_dbfs(decoded)
    t = max(0.0, dur - 20.0)
    tail_loud = 0.0
    while t < dur:
        if rms_dbfs(decoded, t, min(t + 0.25, dur)) >= peak - 20.0:
            tail_loud += 0.25
        t += 0.25
    assert tail_loud >= 5.5, (
        f"only {tail_loud:.1f} loud s in the final window — the "
        "exhausted cue wedged the queue slot even at #3407-less "
        "playout (engine bug, upstream)"
    )
    during = radio.icecast.bytes_received - before
    assert during > 250_000, (
        f"relay saw only {during} bytes across 44 s — dead air, not "
        "degradation, around the exhausted request"
    )
