# pylint: disable=import-outside-toplevel,inconsistent-return-statements,redefined-outer-name,reimported  # mechanical restack (tip polish reviews)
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
    # pylint: disable=import-outside-toplevel,inconsistent-return-statements,redefined-outer-name,reimported  # fixture/harness lifetime semantics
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


def test_webstream_lines_carry_a_parseable_json_object(radio):
    """`webstream '<id>' '<json>'` — the only structured line in the
    protocol. The CLI json.loads it and the legacy endpoint requires
    an OBJECT with a title key (isset($data_arr->title)); measured
    dead-on-all-engines as a pairs array, fixed in ls_lib by
    serializing a JSON object with the engine's own string.quote.

    This test is the permanent ratchet: a title hostile to every layer
    on this path — apostrophes, double quotes, hash, em-dash — must
    come out of the transcript as a parsed, EXACT match.
    """
    # pylint: disable=import-outside-toplevel,inconsistent-return-statements,redefined-outer-name,reimported  # fixture/harness lifetime semantics
    import json as _json

    from libretime_playout.player.events import EventKind, FileEvent
    from libretime_playout.player.liquidsoap import create_liquidsoap_annotation

    title = 'O\'Brien — the "Roundtrip" #42'
    media_id = 95
    wav = events_module.CACHE_DIR / f"{media_id}.wav"
    make_wav(wav, seconds=8.0)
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
        filesize=wav.stat().st_size,
        artist_name='Feat. "Guest" #2',
        track_title=title,
    )
    with radio.conn:
        radio.conn.write("sources.stop_web_stream")
        radio.conn.read()
        radio.conn.write("web_stream.set_id -1")
        radio.conn.read()
        radio.conn.write("sources.start_schedule")
        radio.conn.read()
        radio.conn.write("queues.s0_skip")  # own the timeline
        radio.conn.read()
        radio.conn.write("web_stream.set_id 77702")
        radio.conn.read()
    try:
        with radio.conn:
            radio.conn.write(f"s0.push {create_liquidsoap_annotation(event)}")
            radio.conn.read()
        # Consume until OUR metadata is retagged: engine releases emit
        # transition-time retags (empty or source-level maps — measured
        # on 2.4.1), which are legitimate traffic, not our payload.
        deadline = time.monotonic() + 90
        line = ""
        while time.monotonic() < deadline:
            for cand in transcript(radio, "webstream '77702'"):
                if '"media_id":"95"' in cand or '"media_id":"95"' in cand:
                    line = cand
                    break
            if line:
                break
            time.sleep(0.5)
        assert line, "no webstream retag carried our track metadata"
    finally:
        with radio.conn:
            radio.conn.write("web_stream.set_id -1")
            radio.conn.read()

    match = re.match(r"^webstream '(\d+)' '(.+)'$", line, re.DOTALL)
    assert match, f"malformed webstream line: {line[:120]!r}"
    payload = match.group(2).replace("'\\''", "'")  # shell apostrophe dance
    data = _json.loads(payload)
    assert isinstance(data, dict), (
        f"payload is {_type_name(data)}; the API does isset($data_arr->title) "
        "on json_decode — an object is the contract"
    )
    assert data.get("title") == title, (
        f"title did not survive the metadata + quote + shell layers exactly: "
        f"sent {title!r}, parsed {data.get('title')!r}"
    )


def _type_name(x) -> str:
    return type(x).__name__
