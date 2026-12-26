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

try:  # collection on a machine without liquidsoap must still work
    from libretime_playout.liquidsoap.version import get_liquidsoap_version

    _LIQ = get_liquidsoap_version()
except Exception:  # pylint: disable=broad-exception-caught,import-outside-toplevel
    _LIQ = (0, 0, 0)

# ---------------------------------------------------------------------------
# Defect registry reasons. Markers are STRICT: the PR that fixes a defect
# makes its test pass, the xfail flips to XPASS and CI goes red until the
# marker is removed there — so the suite becomes a permanent per-engine
# regression record of every defect we ever fixed.
# ---------------------------------------------------------------------------

WEBSTREAM_REASON = (
    "shipped script comments the http input out (#http = "
    'input.http_restart(id="http")), so the http.restart/http.stop '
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
    make_wav(events_module.CACHE_DIR / "77.wav", seconds=8.0)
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


CUE_ZERO_DIALECT_REASON = (
    'an explicit liq_cue_out="0.0" is an ABSOLUTE out-point at second '
    "zero: 2.2, 2.3 and 2.4 all end the track before air (no media "
    "notify within 90s, measured per engine), while 2.1.3 tolerates the "
    "same annotation and plays it (measured). The producer stopped "
    "emitting zero overrides in the omit-zero fix; this marker keeps the "
    "raw dialect's per-engine truth on the record. If a future engine "
    "forgives zeros again, this xfail XPASSes red and we flip the test "
    "into a positive assertion."
)


@pytest.mark.xfail(
    condition=_LIQ >= (2, 2), strict=True, reason=CUE_ZERO_DIALECT_REASON
)
def test_uncued_annotation_keeps_the_track_on_air(radio):
    """The historical poison shape — explicit 0.0 cue/fade overrides —
    must still reach air.

    liq_cue_out="0.0" is an ABSOLUTE out-point at second zero, so an
    un-cued track expired before it ever played and its metadata never
    reached the notify gateway (per-engine verdicts in the marker
    reason below). The annotation
    builder omits zeros now (fix PR); this test guards the raw dialect
    itself, and uses the same production oracle the defect destroyed:
    the media notify line. request.* bookkeeping is deliberately not
    consulted — 2.3+ purges requests mid-flight and answers "No such
    request" for live ids, which is engine bookkeeping, not on-air
    truth.
    """
    # pylint: disable=broad-exception-caught,import-outside-toplevel  # fixture/harness lifetime semantics
    make_wav(events_module.CACHE_DIR / "94.wav", seconds=8.0)
    entry = (
        "annotate:"
        'media_id="94",schedule_table_id="94",liq_start_next="0",'
        'liq_fade_in="0.0",liq_fade_out="0.0",'
        'liq_cue_in="0.0",liq_cue_out="0.0":'
        f"{events_module.CACHE_DIR / '94.wav'}"
    )
    with radio.conn:
        radio.conn.write("sources.start_schedule")
        radio.conn.read()
        radio.conn.write("queues.s0_skip")  # drop other tests' backlog
        radio.conn.read()
        radio.conn.write(f"s0.push {entry}")
        radio.conn.read()

    from .harness import transcript

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if transcript(radio, "media '94'"):
            return
        time.sleep(0.5)
    pytest.fail(
        "zero-override annotation never produced a media notify line — "
        "the track died before air (the original cue-zero signature)"
    )


@pytest.mark.xfail(strict=True, reason=WEBSTREAM_REASON)
def test_webstream_buffer_commands_are_answered(radio):
    """The exact telnet writes of LiquidsoapClient.web_stream_start_buffer."""
    with radio.conn:
        radio.conn.write("web_stream.set_id 555")
        assert not radio.conn.read().lower().startswith("error")
        radio.conn.write("http.restart http://127.0.0.1:9/pulse.mp3")
        restart = radio.conn.read()
        assert not restart.lower().startswith("error"), restart
