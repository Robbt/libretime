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

from .harness import FakeIcecast, transcript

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
