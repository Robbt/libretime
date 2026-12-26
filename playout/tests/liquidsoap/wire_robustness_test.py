# pylint: disable=inconsistent-return-statements  # mechanical restack (tip polish reviews)
"""Wire robustness: nasty CONTENT, real producer encoding.

Library metadata is user-adjacent text — emoji, quotes, template
syntax, kilobyte-long titles. Every case here travels the PRODUCTION
path: create_liquidsoap_annotation (the exact escaping the playout
ships) -> s0.push -> resolve -> air, proven by the track's own notify
marker. Content that never reaches air is a lost track for a
broadcaster, whatever the parser's opinion about it.

Measured per engine (2.1.3 apt/upstream, 2.2.4, 2.3.2, 2.4.1): every
class passes — quotes, apostrophes, emoji, unicode, 4 KB titles, bare
hashes, bare braces. The one hazard ever measured (a title containing
the literal sequence "#{ — annotate-parser interpolation syntax — was
pushed, accepted and never reached air on EVERY engine) is defused by
the producer into "# {" and asserted on air below; the ratchet marker
was removed in the same commit that shipped the defuse.
"""

import itertools
import time
from datetime import datetime, timedelta, timezone

import pytest

from libretime_playout.player import events as events_module
from libretime_playout.player.events import EventKind, FileEvent
from libretime_playout.player.liquidsoap import create_liquidsoap_annotation

from .harness import make_wav, transcript

_ids = itertools.count(330)


def _ask(radio, cmd: str) -> str:
    with radio.conn:
        radio.conn.write(cmd)
        return radio.conn.read().strip()


def _air_the_title(radio, title: str, timeout: float = 60.0) -> int:
    """Push through the exact production annotation builder and wait
    for the track's media notify — the same signal playout trusts."""
    # pylint: disable=inconsistent-return-statements  # fixture/harness lifetime semantics
    media_id = next(_ids)
    wav = events_module.CACHE_DIR / f"{media_id}.wav"
    make_wav(wav, seconds=6.0)
    event = FileEvent(
        type=EventKind.FILE,
        row_id=media_id,
        start=datetime.now(timezone.utc),
        end=datetime.now(timezone.utc) + timedelta(seconds=60),
        uri=None,
        id=media_id,
        show_name="Robustness",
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
    # Two-beat drain: full-suite predecessors can leave a track current;
    # one skip lands us mid-tail, the second owns the timeline. (Slow CI
    # runners make a single beat insufficient — measured on 2.3.2.)
    _ask(radio, "queues.s0_skip")
    time.sleep(2.0)
    _ask(radio, "queues.s0_skip")
    _ask(radio, "sources.start_schedule")
    _ask(radio, f"s0.push {create_liquidsoap_annotation(event)}")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if transcript(radio, f"media '{media_id}'"):
            return media_id
        time.sleep(0.5)
    pytest.fail(
        f"title {title[:40]!r} never reached air through the production "
        "annotation path (no media notify)"
    )


@pytest.mark.parametrize(
    "title",
    [
        pytest.param('Space "The ' + "X" * 80 + ' Generation"', id="nested-quotes"),
        pytest.param("Don't Stop Believin' (Guitar 'Cover')", id="apostrophes"),
        pytest.param("🎵 Ünïcødé — 日本語 § OK", id="unicode-emoji"),
        pytest.param("A" * 4096, id="4KB-title"),
        pytest.param("Hash # braces { } dollar $( backtick `", id="shell-adjacent"),
    ],
)
def test_content_heavy_titles_reach_air(radio, title):
    """The producer escapes what the engine's annotate dialect cannot
    carry, and everything reaches air. If a release changes the
    dialect, this fails per engine BY TITLE, not as a station mystery."""
    _air_the_title(radio, title)
    assert radio.wait_for_version(timeout=10)


def test_curly_hash_title_reaches_air(radio):
    """The one annotate-parser hazard ever measured (2.1.3-2.4.1: a
    title containing the literal '#{' was pushed, accepted, and never
    reached air) — now defused by the producer into '# {', which every
    engine carries on air as ordinary text. Marker removed in the
    commit that shipped the defuse, per the ratchet rule."""
    media_id = _air_the_title(radio, "Track #{1+1} Name")
    assert media_id


def test_garbage_stream_ids_harm_nothing(radio):
    """A nonsensical web-stream id is data, not danger: the engine must
    keep answering, keep playing, and accept the -1 reset."""
    _ask(radio, 'web_stream.set_id "1; rm -rf /"')
    assert radio.wait_for_version(timeout=10)
    _ask(radio, "web_stream.set_id -1")
    assert "-1" in _ask(radio, "web_stream.get_id")
    _air_the_title(radio, "Back On Air")
