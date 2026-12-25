"""Runtime contract of the REAL generated radio, on whatever engine is installed.

Everything here runs the production code path end to end:
`generate_entrypoint()` renders `entrypoint.liq.j2` + the unified
`ls_script.liq` exactly like `libretime-playout` does at start, we boot
that script with the local `liquidsoap` (see the `radio` fixture in
conftest.py), and drive it with the real `LiquidsoapClient`. This is the
test a version-branched script must pass on every engine in the CI
matrix (2.1 … 2.4): compile is not enough — the commands, the annotate
dialect, and the switch logic must actually work.
"""

import os
import time
from datetime import datetime, timedelta, timezone

import pytest

from libretime_playout.player import events as events_module
from libretime_playout.player.events import EventKind, FileEvent
from libretime_playout.player.liquidsoap import create_liquidsoap_annotation

from .harness import make_wav

# ---------------------------------------------------------------------------
# Defect registry reasons. Markers are STRICT: the PR that fixes a defect
# makes its test pass, the xfail flips to XPASS and CI goes red until the
# marker is removed there — so the suite becomes a permanent per-engine
# regression record of every defect we ever fixed.
# ---------------------------------------------------------------------------

WEBSTREAM_REASON = (
    "shipped script comments the http input out (#http = "
    "input.http_restart(id=\"http\")), so the http.restart/http.stop "
    "commands playout's web_stream_start_buffer()/stop_buffer() send are "
    "unknown to the engine on every version. Fix: the #3427 webstream "
    "rework."
)


def test_engine_pin_matches_matrix(radio, liq_version):
    pin = os.environ.get("LIQUIDSOAP_MATRIX_VERSION")
    assert radio.wait_for_version(timeout=10) == liq_version
    if pin:
        assert liq_version == tuple(int(x) for x in pin.split("."))


def test_product_command_surface_is_registered(radio):
    """Every namespace the LiquidsoapClient writes to must exist in the
    real script — the exact drift a mirror-based test can hide."""
    with radio.conn:
        for cmd in (
            "var.get station_name",
            "var.get message_format",
            "var.get show_name",
            "web_stream.get_id",
            "queues.s0_skip",
            "sources.start_web_stream",
            "sources.start_schedule",
        ):
            radio.conn.write(cmd)
            answer = radio.conn.read()
            assert not answer.lower().startswith("error"), f"{cmd} -> {answer!r}"


def test_settings_roundtrip_survives_engine_quoting(radio):
    name = 'R&B "Live" 105.7'
    radio.settings_update(station_name=name)
    with radio.conn:
        radio.conn.write("var.get station_name")
        found = radio.conn.read()
    assert len(found.strip().splitlines()) == 1
    for token in ("R&B", "Live", "105.7"):
        assert token in found


def test_web_stream_id_roundtrip(radio):
    with radio.conn:
        radio.conn.write("web_stream.set_id 12345")
        assert "12345" in radio.conn.read()
        radio.conn.write("web_stream.get_id")
        assert "12345" in radio.conn.read()


def test_pushed_track_reaches_the_air_chain(radio):
    """Product annotation -> product queue -> metadata through the air chain.

    This is the path where zero-valued cue/fade overrides used to skip
    or mute tracks (measured per engine); create_liquidsoap_annotation
    now omits them, and the track must reach the air and notify like the
    production playout expects. The oracle is the script's own notify
    gateway firing on metadata — the exact signal playout trusts —
    because request bookkeeping differs per engine (2.2+ drop consumed
    requests from request.all and purge metadata after playback).
    """
    make_wav(events_module.CACHE_DIR / "77.wav", seconds=20.0)
    event = FileEvent(
        type=EventKind.FILE,
        row_id=7,
        start=datetime.now(timezone.utc),
        end=datetime.now(timezone.utc) + timedelta(seconds=120),
        uri=None,
        id=77,
        show_name="Matrix Contract",
        fade_in=0.0,
        fade_out=0.0,
        cue_in=0.0,
        cue_out=0.0,
        mime="audio/wav",
        replay_gain=0.0,
        filesize=(events_module.CACHE_DIR / "77.wav").stat().st_size,
    )
    entry = create_liquidsoap_annotation(event)
    assert "liq_cue_out" not in entry and "liq_fade_out" not in entry

    # The product switch plays the queue only once the schedule is on
    # air — exactly what playout commands at show start.
    with radio.conn:
        radio.conn.write("sources.start_schedule")
        assert "Done" in radio.conn.read()

    radio.queue_push(0, entry, "Matrix Contract")

    deadline = time.monotonic() + 60
    marker = "notify media '7'"
    seen = ""
    while time.monotonic() < deadline:
        seen = radio.radio_log.read_text(errors="replace")
        if marker in seen:
            return
        time.sleep(0.5)
    pytest.fail(
        "track never pushed metadata through the notify gateway; "
        f"tail:\n{seen[-1500:]}"
    )


def test_uncued_annotation_keeps_the_track_on_air(radio):
    """Main's exact annotation shape, product-exact floats included."""
    make_wav(events_module.CACHE_DIR / "78.wav", seconds=20.0)
    entry = (
        "annotate:"
        'media_id="78",schedule_table_id="8",liq_start_next="0",'
        'liq_fade_in="0.0",liq_fade_out="0.0",'
        'liq_cue_in="0.0",liq_cue_out="0.0":'
        f"{events_module.CACHE_DIR / '78.wav'}"
    )
    with radio.conn:
        radio.conn.write("sources.start_schedule")
        radio.conn.read()
        radio.conn.write(f"s0.push {entry}")
        rid = radio.conn.read().strip()

    alive = 0
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        with radio.conn:
            radio.conn.write(f"request.metadata {rid}")
            meta = radio.conn.read()
        if any(s in meta for s in ('status="playing"', 'status="resolving"',
                                   'status="ready"')):
            alive += 1
        time.sleep(0.5)

    # A healthy 20s track answers alive for most of the 8s window.
    assert alive >= 8, f"survived only {alive * 0.5:.1f}s of the window"


@pytest.mark.xfail(strict=True, reason=WEBSTREAM_REASON)
def test_webstream_buffer_commands_are_answered(radio):
    """The exact telnet writes of LiquidsoapClient.web_stream_start_buffer."""
    with radio.conn:
        radio.conn.write("web_stream.set_id 555")
        assert not radio.conn.read().lower().startswith("error")
        radio.conn.write("http.restart http://127.0.0.1:9/pulse.mp3")
        restart = radio.conn.read()
        assert not restart.lower().startswith("error"), restart
