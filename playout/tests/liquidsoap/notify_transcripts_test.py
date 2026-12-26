# pylint: disable=inconsistent-return-statements  # mechanical restack (tip polish reviews)
"""Reverse-channel transcripts: what the engine TELLS playout, pinned per
engine.

The forward channel (telnet commands) has its ledger in
commands_test.py. This file pins the other half of the protocol: every
`gateway()` the script makes ends up as
`libretime-playout-notify <args>` — the argv the notify CLI parses into
player state. When a new liquidsoap changes when handlers fire, how
often metadata fires, or what an output reconnect looks like, it
changes this transcript, and the story should fail here by name.

Deliberate exclusion: the live-auth call carries the source password in
argv; nothing in this directory parses or asserts auth payloads.
"""

import re
import time
from datetime import datetime, timedelta, timezone

import pytest

from libretime_playout.player import events as events_module
from libretime_playout.player.events import EventKind, FileEvent
from libretime_playout.player.liquidsoap import create_liquidsoap_annotation

from .harness import make_wav, transcript


def wait_for_transcript(radio, contains: str, timeout: float = 45.0) -> list[str]:
    # pylint: disable=import-outside-toplevel,inconsistent-return-statements  # fixture/harness lifetime semantics
    deadline = time.monotonic() + timeout
    seen: list[str] = []
    while time.monotonic() < deadline:
        seen = transcript(radio, contains)
        if seen:
            return seen
        time.sleep(0.5)
    pytest.fail(f"no notify transcript containing {contains!r}; tail: {seen[-5:]}")


def push_id(radio, media_id: int) -> None:
    make_wav(events_module.CACHE_DIR / f"{media_id}.wav", seconds=8.0)
    event = FileEvent(
        type=EventKind.FILE,
        row_id=media_id,
        start=datetime.now(timezone.utc),
        end=datetime.now(timezone.utc) + timedelta(seconds=120),
        uri=None,
        id=media_id,
        show_name="Transcripts",
        fade_in=0.0,
        fade_out=0.0,
        cue_in=0.0,
        cue_out=0.0,
        mime="audio/wav",
        replay_gain=0.0,
        filesize=(events_module.CACHE_DIR / f"{media_id}.wav").stat().st_size,
    )
    with radio.conn:
        radio.conn.write("sources.start_schedule")
        radio.conn.read()
    radio.queue_push(0, create_liquidsoap_annotation(event), "Transcripts")


WEBSTREAM_JSON_OF_REASON = (
    "liquidsoap 2.x json_of() serialises a metadata list as an ARRAY OF "
    '[k,v] PAIRS (measured: \'[  [  "liq_start_next",  "0"], ...\'), but '
    "the notify-webstream-data endpoint does json_decode + "
    "isset($data_arr->title) — an object check. Pairs decode to a PHP "
    "list, isset fails, and webstream history silently never inserts on "
    "any 2.x engine, relay or not. Fix: notify_stream must emit a JSON "
    "OBJECT; owned by the #3427 webstream rework."
)


def test_started_is_the_first_and_only_boot_line(radio):
    """`notify started` (from the entrypoint preamble) must be the FIRST
    reverse-channel line of the session and occur exactly once — the
    API call it triggers is what flips the station's on-air badge."""
    lines = transcript(radio)
    assert lines, "engine produced no notify transcript at all"
    assert lines[0] == "started", f"first transcript line was {lines[0]!r}"
    assert lines.count("started") == 1


def test_the_stream_output_connection_is_reported(radio):
    """At boot the radio connects to icecast and the script reports the
    stream going up: notify stream '<slug>' '<boot_timestamp>'.

    Playout uses the boot timestamp to date listener counts; the slug is
    the output id from config. This grammar is the CLI contract on
    every engine.
    """
    started = wait_for_transcript(radio, "stream '", timeout=20)
    # measured: boot timestamp is a float ("1798241118.57"), the stream
    # id is the output slug from config — pin the shape, not a myth.
    grammar = re.compile(r"^stream '[^']+' '[\d.]+'$")
    assert any(
        grammar.match(t) for t in started
    ), f"no clean 'stream <id> <boot>' line among: {started[-5:]}"


def test_one_media_line_per_track(radio):
    """Exactly one `media '<schedule_table_id>'` per track reaching air.

    Duplicates mean the metadata handler fires twice (state churn that
    playout would have to absorb); silence means playout's now-playing
    goes stale. Both are reportable engine drift — this test is the
    tripwire, and the schedule id (not the media id) must appear,
    because the CLI looks up show rows by it.
    """
    before = len(transcript(radio, "media '91'"))
    push_id(radio, 91)  # row_id == 91: media '91' must appear
    wait_for_transcript(radio, "media '91'", timeout=60)
    # Let any duplicate firing land inside the same window the first one
    # needed to show up.
    time.sleep(5)
    hits = len(transcript(radio, "media '91'")) - before
    assert hits == 1, f"media '91' fired {hits} times; the CLI expects exactly one"


def test_starting_the_web_stream_gate_announces_its_buffer(radio):
    """sources.start_web_stream notifies with the web-stream id so
    playout flips the buffer source into its schedule accounting — even
    before the relay itself has produced a single frame."""
    with radio.conn:
        radio.conn.write("web_stream.set_id 424242")
        radio.conn.read()
        radio.conn.write("sources.start_web_stream")
        radio.conn.read()
        radio.conn.write("sources.stop_web_stream")
        radio.conn.read()
        radio.conn.write("web_stream.set_id -1")  # leave no residue
        radio.conn.read()
    wait_for_transcript(radio, "media '424242'", timeout=20)


def test_stream_error_is_reported_when_the_relay_hangs_up(radio):
    """Kill the live icecast socket under a streaming output: the
    on_error handler must reach the gateway with --error='...' (and on
    engines with restart_in callbacks, still in time to reconnect).

    This is the one place the shipped script's output-failure dialect is
    observable; it is also where 2.4.1 changed its callback signature,
    so the transcript is the proof the adaptation survived."""
    wait_for_transcript(radio, "stream '", timeout=20)
    reconnects_before = radio.icecast.accepted

    radio.icecast.drop_clients()

    errors = wait_for_transcript(radio, "--error=", timeout=60)
    assert re.search(r"^stream '[^']+' '[\d.]+' --error=", errors[-1]), errors[-1]

    # Recovery is half the contract: the output must reconnect on its own.
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if radio.icecast.accepted > reconnects_before:
            return
        time.sleep(1)
    pytest.fail(
        "output reported the failure but never reconnected "
        f"(accepted stayed at {reconnects_before})"
    )


@pytest.mark.xfail(strict=True, reason=WEBSTREAM_JSON_OF_REASON)
def test_webstream_lines_carry_parseable_json_while_the_id_is_set(radio):
    """`webstream '<id>' '<json>'` — the only structured line in the
    protocol, and the only one with an apostrophe-escape hack baked into
    the script. Whatever source feeds it (a relay when #3427 lands one,
    the schedule while an id is pinned), the CLI json.loads it, so the
    payload must stay single-line and parseable — per engine.

    Measured while writing this: setting web_stream_id retags ALL air
    metadata as webstream lines, which is exactly the behaviour the CLI
    relies on and no mirror suite would ever have discovered.
    """
    # pylint: disable=import-outside-toplevel,inconsistent-return-statements  # fixture/harness lifetime semantics
    import json

    with radio.conn:
        radio.conn.write("sources.stop_web_stream")
        radio.conn.read()
        radio.conn.write("web_stream.set_id -1")
        radio.conn.read()
    push_id(radio, 92)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not transcript(radio, "media '92'"):
        time.sleep(0.5)  # let the track reach air first

    with radio.conn:
        radio.conn.write("web_stream.set_id 77702")
        radio.conn.read()
    try:
        push_id(radio, 93)  # next track airs with the id pinned
        line = wait_for_transcript(radio, "webstream '77702'", timeout=60)[-1]
    finally:
        with radio.conn:
            radio.conn.write("sources.stop_web_stream")
            radio.conn.read()
            radio.conn.write("web_stream.set_id -1")
            radio.conn.read()

    match = re.match(r"^webstream '(\d+)' '(.+)'$", line, re.DOTALL)
    assert match, f"malformed webstream line: {line[:120]!r}"
    payload = match.group(2).replace("'\\''", "'")
    data = json.loads(payload)
    # This is the contract the legacy endpoint enforces: json_decode +
    # isset($data_arr->title). A list of pairs satisfies neither half.
    assert isinstance(
        data, dict
    ), f"payload is {type(data).__name__}; the API expects a JSON object"
    assert "title" in data, f"object carries no title key: {sorted(data)!r}"
