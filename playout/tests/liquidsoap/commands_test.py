"""Command ledger: EVERY telnet write the product sends, verified against
the real engine's real answer — on every engine in the matrix.

The LiquidsoapClient is the product's protocol surface with the engine.
When a new liquidsoap renames a command, changes an answer grammar,
starts interpreting stored values, or drops a source type, the breakage
must show up here as a named red test — not at minute three of somebody
going to air.

The meta test at the bottom scans the client source on every run, so
this ledger cannot silently rot: add a `conn.write` to the client
without a ledger row and CI fails with the missing command's name.
"""

import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from libretime_playout.player import events as events_module
from libretime_playout.player.events import EventKind, FileEvent
from libretime_playout.player.liquidsoap import create_liquidsoap_annotation

from .harness import make_wav
from .radio_test import WEBSTREAM_REASON

CLIENT_FILE = (
    Path(__file__).parents[2]
    / "libretime_playout"
    / "liquidsoap"
    / "client"
    / "_client.py"
)

# The patterns LiquidsoapClient writes, with {curly} placeholders
# normalised to *. Every entry here must be exercised by a test below.
CLIENT_WRITE_RE = re.compile(r'conn\.write\(f?["\']([^"\']+)')


def _normalized_writes() -> set[str]:
    writes = CLIENT_WRITE_RE.findall(CLIENT_FILE.read_text())
    return {re.sub(r"\{[^}]*\}", "*", w) for w in writes}


# pattern -> logical command (names used in this file's docstrings)
LEDGER: dict[str, str] = {
    "s*.push *": "queue push",
    "queues.s*_skip": "queue skip",
    "var.set *": "variable set",
    "version": "version probe",
    "sources.start_schedule": "schedule gate start",
    "sources.stop_schedule": "schedule gate stop",
    "sources.*_*": "source gate start/stop (input_main, input_show, ...)",
    "harbor:*.stop": "harbor kick",
    "web_stream.get_id": "web stream id read",
    "web_stream.set_id *": "web stream id write",
    "sources.start_web_stream": "web stream gate start",
    "sources.stop_web_stream": "web stream gate stop",
    "http.restart *": "web stream buffer start",
    "http.stop": "web stream buffer stop",
}


def ask(radio, cmd: str) -> str:
    with radio.conn:
        radio.conn.write(cmd)
        return radio.conn.read().strip()


def alive(radio) -> bool:
    return bool(radio.wait_for_version(timeout=10))


def push_product_track(radio, media_id: int, seconds: float = 20.0) -> str:
    """Push through the exact production annotation builder."""
    name = f"{media_id}.wav"
    make_wav(events_module.CACHE_DIR / name, seconds=seconds)
    event = FileEvent(
        type=EventKind.FILE,
        row_id=media_id,
        start=datetime.now(timezone.utc),
        end=datetime.now(timezone.utc) + timedelta(seconds=120),
        uri=None,
        id=media_id,
        show_name="Ledger",
        fade_in=0.0,
        fade_out=0.0,
        cue_in=0.0,
        cue_out=0.0,
        mime="audio/wav",
        replay_gain=0.0,
        filesize=(events_module.CACHE_DIR / name).stat().st_size,
    )
    radio.queue_push(0, create_liquidsoap_annotation(event), "Ledger")
    return name


# ---------------------------------------------------------------------------
# queue push / skip
# ---------------------------------------------------------------------------


def test_push_returns_a_request_id(radio):
    with radio.conn:
        radio.conn.write("sources.start_schedule")
        radio.conn.read()
    ask(radio, "queues.s0_skip")  # drain leftovers from other tests
    push_product_track(radio, 79)
    # queue_push already read the reply inside the client; the visible
    # effect must be that s0 now holds a request: skip answers cleanly.
    answer = ask(radio, "queues.s0_skip")
    assert "exception" not in answer.lower()
    assert alive(radio)


def test_skip_is_harmless_on_every_queue(radio):
    """Playout skips queues at shutdown whether or not they hold audio;
    the answer grammar may differ, the engine must always survive."""
    for q in range(7):
        ask(radio, f"queues.s{q}_skip")
        assert alive(radio), f"engine died skipping empty queue s{q}"


# ---------------------------------------------------------------------------
# variables
# ---------------------------------------------------------------------------


def test_wired_variables_roundtrip_literally(radio):
    """What playout stores is what var.get returns — quoting included.

    #{...} must stay LITERAL: if a future engine ever interpolates
    stored values, a station name becomes code. Pin the non-interpolation
    per engine.
    """
    tricky = 'R&B "#{1+1}" 105.7'
    radio.settings_update(station_name=tricky, message_offline="don't #{} off-air")
    with radio.conn:
        radio.conn.write("var.get station_name")
        got = radio.conn.read()
    assert "R&B" in got and "1+1" in got and "#{" in got

    with radio.conn:
        radio.conn.write("var.get message_offline")
        got = radio.conn.read()
    assert "don't" in got and "#{}" in got

    # float and int-as-string variables the client writes
    ask(radio, "var.set input_fade_transition=0.25")
    assert "0.25" in ask(radio, "var.get input_fade_transition")
    ask(radio, "var.set message_format=2")
    assert "2" in ask(radio, "var.get message_format")


def test_show_name_is_written_by_a_queue_push(radio):
    """queue_push() side-writes var.set show_name=... — pin the coupling."""
    with radio.conn:
        radio.conn.write("sources.start_schedule")
        radio.conn.read()
    push_product_track(radio, 80)
    assert "Ledger" in ask(radio, "var.get show_name")


def test_var_set_rejects_a_variable_that_does_not_exist(radio):
    answer = ask(radio, "var.set definitely_not_wired=1")
    # The engine may phrase it any way it likes, but it must not accept
    # writing a variable the script never declared.
    assert "ok" not in answer.lower() or "error" in answer.lower(), answer
    assert alive(radio)


# ---------------------------------------------------------------------------
# source gates
# ---------------------------------------------------------------------------

GATES = [
    "sources.start_schedule",
    "sources.stop_schedule",
    "sources.start_input_main",
    "sources.stop_input_main",
    "sources.start_input_show",
    "sources.stop_input_show",
    "sources.start_web_stream",
    "sources.stop_web_stream",
]


def test_every_source_gate_is_answered(radio):
    for gate in GATES:
        answer = ask(radio, gate)
        assert not answer.lower().startswith("error"), f"{gate} -> {answer!r}"
    # leave the schedule on air for the rest of the session
    ask(radio, "sources.start_schedule")
    assert alive(radio)


def test_harbor_kick_without_a_client_harms_nothing(radio):
    """Playout kicks harbor at every show end, connected or not (#3254):
    the command must exist and an idle kick must be survivable."""
    ask(radio, "harbor:input_main.stop")
    ask(radio, "harbor:input_show.stop")
    assert alive(radio)


# ---------------------------------------------------------------------------
# web stream
# ---------------------------------------------------------------------------


def test_web_stream_id_lifecycle(radio):
    assert "4242" in ask(radio, "web_stream.set_id 4242")
    assert "4242" in ask(radio, "web_stream.get_id")
    ask(radio, "web_stream.set_id -1")
    assert "-1" in ask(radio, "web_stream.get_id")


@pytest.mark.xfail(strict=True, reason=WEBSTREAM_REASON)
def test_http_stop_is_answered(radio):
    """Counterpart of web_stream_start_buffer's http.restart — same
    defect (#3427 supplies the http input both commands need)."""
    answer = ask(radio, "http.stop")
    assert not answer.lower().startswith("error"), answer


# ---------------------------------------------------------------------------
# robustness: the engine must answer garbage, never die on it
# ---------------------------------------------------------------------------


def test_garbage_command_is_answered_not_fatal(radio):
    answer = ask(radio, "definitely_not_a_command")
    assert "error" in answer.lower(), answer
    assert alive(radio)


def test_push_of_a_missing_file_does_not_kill_the_radio(radio):
    """Poison-pill guard: an annotation pointing at a vanished file must
    fail as a request, not as a station. Recovery is proven by following
    it with a real track that reaches the air chain."""
    entry = (
        "annotate:"
        'media_id="998",schedule_table_id="998":'
        f"{events_module.CACHE_DIR / 'does-not-exist.wav'}"
    )
    ask(radio, "sources.start_schedule")
    with radio.conn:
        radio.conn.write(f"s0.push {entry}")
        radio.conn.read()

    # The poison must not starve the queue: the next real track airs.
    name = push_product_track(radio, 81)
    marker = "notify media '81'"
    deadline = time.monotonic() + 60
    seen = ""
    while time.monotonic() < deadline:
        seen = radio.radio_log.read_text(errors="replace")
        if marker in seen:
            return
        time.sleep(0.5)
    pytest.fail(
        f"after pushing {name[:20]}-class poison the following track "
        f"never reached air; radio.log tail:\n{seen[-1200:]}"
    )


# ---------------------------------------------------------------------------
# the ledger cannot rot
# ---------------------------------------------------------------------------


def test_ledger_covers_every_command_the_client_sends():
    written = _normalized_writes()
    assert written, "no conn.write() found in the client — did the parser break?"
    patterns = [
        re.compile("^" + re.escape(key).replace("\\*", ".*") + "$") for key in LEDGER
    ]
    uncovered = {
        pattern for pattern in written if not any(p.match(pattern) for p in patterns)
    }
    assert not uncovered, (
        f"client sends commands with no ledger test: {sorted(uncovered)} — "
        "add a contract test in commands_test.py naming the behaviour"
    )
