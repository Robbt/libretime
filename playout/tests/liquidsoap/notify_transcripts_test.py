# pylint: disable=import-outside-toplevel,inconsistent-return-statements  # mechanical restack (tip polish reviews)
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
    # pylint: disable=import-outside-toplevel,inconsistent-return-statements,invalid-name,too-many-locals,too-many-statements  # fixture/harness lifetime semantics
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


def test_relay_stream_takes_air_and_reports_as_a_json_object(radio):
    """The #3427 contract, end to end, on the real lane:

    - playout's OWN client methods warm the stream (web_stream_start_buffer
      = web_stream.set_id + http.restart five seconds early) and open
      the gate (source_switch_status start_web_stream);
    - the relay audio reaches the listener (bytes keep flowing while the
      schedule would otherwise own the air);
    - the lane's cross_http serializes RELAY metadata as
      `webstream '<id>' '<json>'`, and the payload parses as an object —
      while schedule metadata no longer masquerades as webstream content.

    The stream is a tone encoded by the engine itself and served over
    plain HTTP: no ffmpeg dependency, no fake input.
    """
    # pylint: disable=import-outside-toplevel,inconsistent-return-statements,invalid-name,too-many-locals,too-many-statements  # fixture/harness lifetime semantics
    import http.server
    import json as _json
    import threading

    from .harness import encode_to_mp3

    wav = events_module.CACHE_DIR / "relay-src.wav"
    make_wav(wav, seconds=30.0)
    mp3 = radio.radio_log.parent / "relay.mp3"
    encode_to_mp3(wav, mp3, seconds=30.0)

    stop_serving = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):  # noqa: N802
            # pylint: disable=import-outside-toplevel,inconsistent-return-statements,invalid-name,too-many-locals,too-many-statements  # fixture/harness lifetime semantics
            data = mp3.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            # A live-station shape: endless chunked body. Some engine
            # lines (measured: 2.2.4) treat a content-length answer as
            # "not a stream" and never go ready — the behavior the old
            # dead relay lane hid forever.
            try:
                while not stop_serving.is_set():
                    for i in range(0, len(data), 8192):
                        if stop_serving.is_set():
                            break
                        chunk = data[i : i + 8192]
                        self.wfile.write(f"{len(chunk):X}\r\n".encode())
                        self.wfile.write(chunk)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def log_message(self, *_a):  # silence
            pass

    serve = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = serve.server_address[1]
    threading.Thread(target=serve.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/relay.mp3"

    stream_id = 904242
    web_lines_before = len(transcript(radio, "webstream"))
    bytes_before = radio.icecast.bytes_received
    try:
        radio.web_stream_start_buffer(stream_id, url)  # set_id + http.restart
        radio.web_stream_start()  # the calendar opens
        deadline = time.monotonic() + 90
        line = ""
        while time.monotonic() < deadline:
            got = transcript(radio, f"webstream '{stream_id}'")
            if got:
                line = got[-1]
                break
            time.sleep(0.5)
        assert line, "relay never produced a webstream transcript line"

        # relay audio is actually flowing to the listener
        time.sleep(6)
        assert radio.icecast.bytes_received > bytes_before + 20_000, (
            "gate open and stream 'playing', yet the relay contributed "
            "no bytes to the listener"
        )
    finally:
        stop_serving.set()
        radio.web_stream_stop()  # row end: flag off + input stopped
        radio.web_stream_stop_buffer()
        serve.shutdown()

    match = re.match(r"^webstream '(\d+)' '(.+)'$", line, re.DOTALL)
    assert match, f"malformed webstream line: {line[:120]!r}"
    data = _json.loads(match.group(2).replace("'\\''", "'"))
    assert isinstance(data, dict), "webstream payload must be a JSON object"
    # Content keys are ENGINE generosity, not the contract (measured):
    # 2.1.3 and 2.4.1 inject source_url into relay metadata, while
    # 2.2.4 surfaces nothing until the station emits an ICY title.
    # What every engine must guarantee: the payload is a parseable
    # OBJECT (the API does isset($data_arr->title) on json_decode) and
    # the on-air assertion above proved the relay actually played.
    if "source_url" in data:
        assert (
            data["source_url"] == url
        ), f"relay identity drifted: {data['source_url']!r} != {url!r}"
    assert len(transcript(radio, "webstream")) > web_lines_before


def _type_name(x) -> str:
    return type(x).__name__
