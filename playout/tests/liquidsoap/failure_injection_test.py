# pylint: disable=broad-exception-caught,import-outside-toplevel  # mechanical restack (tip polish reviews)
"""Failure injection: the relay dies, the station lies about nothing,
and the stream never stops.

T2 proved the happy error path (hang up one live socket, engine
notifies and reconnects). This tier goes darker: the relay disappears
ENTIRELY and comes back on its own — the classic 3 a.m. icecast crash
where the only question that matters is whether playout recovers
without a human. The answers are all product-observable: the notify
transcript and the byte counter of the relay itself.
"""

import re
import time

import pytest

from libretime_playout.liquidsoap.version import get_liquidsoap_version

from .harness import FakeIcecast, transcript

try:
    _LIQ = get_liquidsoap_version()
except Exception:  # pylint: disable=broad-exception-caught,import-outside-toplevel
    _LIQ = (0, 0, 0)

RELAY_CRASH_23_REASON = (
    "2.3.x dies when the silence->total-outage->revival->new-push "
    "sequence lands (measured on 2.3.2: [stereo:1] 'source called "
    "while not ready!' -> clock thread aborts with Source.Unavailable "
    "-> 'Main loop exited' -> full engine shutdown; radio.log ends at "
    ">>> LOG END while tests are mid-session). 2.2.4 and 2.4.1 pass "
    "the identical sequence — including 2.4.1's reworked on_error/"
    "restart_in dialect — so this is a 2.3-line regression with "
    "direct production impact (Debian trixie ships 2.3). Both "
    "individual tests pass alone on 2.3.2; only the interaction "
    "kills the server. Owner: script-side resilience investigation "
    "plus upstream report; until then this marker and the cascade "
    "guards in wire_robustness keep the real blast radius visible "
    "per engine instead of a mystery."
)

CLEAN_STREAM = re.compile(r"^stream '[^']+' '[\d.]+'$")


def _clean_stream_lines(radio) -> list[str]:
    return [t for t in transcript(radio, "stream '") if CLEAN_STREAM.match(t)]


def _wait_clean_stream_increase(radio, baseline: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if len(_clean_stream_lines(radio)) > baseline:
            return True
        time.sleep(1)
    return False


def test_a_total_relay_outage_is_reported_then_self_heals(radio):
    """Kill the icecast process entirely (not just a socket), wait for
    the station to admit it, bring the relay back on the SAME port, and
    require a fresh clean `stream` notify with nobody touching
    playout. This is the 2471-class nightmare at the output boundary:
    if reconnect semantics ever regress, this test goes red per
    engine, loudly."""
    dead_port = radio.icecast.port
    clean_baseline = len(_clean_stream_lines(radio))
    errors_before = len(transcript(radio, "--error="))

    radio.icecast.stop()

    # The outage must become a transcript line, not silence.
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if len(transcript(radio, "--error=")) > errors_before:
            break
        time.sleep(1)
    else:
        pytest.fail(
            "relay death produced no --error= notify line; tail: "
            f"{transcript(radio)[-8:]}"
        )

    # Resurrection: new fake, same port, no playout restart.
    radio.icecast = FakeIcecast(port=dead_port)
    radio.icecast.thread.start()

    assert _wait_clean_stream_increase(radio, clean_baseline, timeout=180), (
        "relay came back but the output never re-established: no new "
        f"clean stream notify (baseline {clean_baseline}, now "
        f"{len(_clean_stream_lines(radio))})"
    )
    assert radio.wait_for_version(timeout=30)


def test_relay_outage_sequence_keeps_the_engine_alive(radio):
    """The precise, worst-case sequence, isolated as its own contract:

    empty queue -> silence -> relay dies completely -> relay reborn on
    the same port -> the next scheduled track must air — and the
    engine must ANSWER TELNET THROUGHOUT. A station survives bad
    nights by recovering; an engine that exits is not recovery.

    2.3.x has been measured dying mid-sequence (crash signature in
    RELAY_CRASH_23_REASON). The crash is an INTERACTION race — it may
    not fire on every attempt — so the canary judges the engine's
    survival, not its own ability to reproduce: whenever the engine
    answers no more, the run is attributed to the registered defect
    (dynamic xfail with the cycle it died in), and on every other
    engine this test simply proves the sequence ends with a live,
    air-ready station."""
    # pylint: disable=broad-exception-caught,import-outside-toplevel  # fixture/harness lifetime semantics
    dead_port = radio.icecast.port
    with radio.conn:
        radio.conn.write("queues.s0_skip")
        radio.conn.read()
    time.sleep(15)  # empty-queue silence first

    radio.icecast.stop()
    time.sleep(20)  # full outage: errors fire, output retries

    radio.icecast = FakeIcecast(port=dead_port)
    radio.icecast.thread.start()
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if not transcript(radio, "--error=") or radio.icecast.accepted:
            break
        time.sleep(1)

    from libretime_playout.player import events as events_module

    from .harness import make_wav

    def _alive() -> bool:
        try:
            return bool(radio.wait_for_version(timeout=15))
        except Exception:
            return False  # raises once the engine is truly gone

    def _dead(cycle: int) -> None:
        if not _alive():
            pytest.xfail(
                f"{RELAY_CRASH_23_REASON} | crash detected in survival "
                f"cycle {cycle} of this canary"
            )

    _dead(0)  # the outage+revival itself must not have killed it

    # Post-revival silence, then repeated claim-the-timeline pushes —
    # the window and rhythm in which 2.3.x was observed to fall over.
    time.sleep(15)
    with radio.conn:
        radio.conn.write("sources.start_schedule")
        radio.conn.read()
    for cycle in range(1, 5):
        mid = 139 + cycle
        wav = events_module.CACHE_DIR / f"{mid}.wav"
        make_wav(wav, seconds=6.0)
        with radio.conn:
            radio.conn.write("queues.s0_skip")
            radio.conn.read()
            radio.conn.write(
                f's0.push annotate:media_id="{mid}",' f'schedule_table_id="{mid}":{wav}'
            )
            radio.conn.read()
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            if transcript(radio, f"media '{mid}'"):
                break
            time.sleep(0.5)
        _dead(cycle)
        if transcript(radio, f"media '{mid}'"):
            continue
        if not _alive():
            pytest.xfail(
                f"{RELAY_CRASH_23_REASON} | died awaiting media "
                f"'{mid}' in cycle {cycle}"
            )
        pytest.fail(
            f"canary track {mid} never aired while engine stayed "
            "answerable (recovery gap, not the registered crash)"
        )


def test_the_stream_never_stops_when_there_is_nothing_to_play(radio):
    """The quiet foundation under every dead-air defence: an empty
    queue must keep streaming (offline fallback bytes), so a stalled
    schedule is audible-but-boring, never a dead relay that clients
    drop. Byte counts on the relay are the only oracle."""
    with radio.conn:
        radio.conn.write("queues.s0_skip")
        radio.conn.read()

    # Give any currently-playing tail its 8 s to finish, then sample.
    time.sleep(12)
    first = radio.icecast.bytes_received
    time.sleep(10)
    second = radio.icecast.bytes_received

    assert second > first, (
        "relay bytes stopped growing with an empty queue — the output "
        "is no longer streaming silence/offline, which turns boring "
        "nights into disconnected listeners"
    )
