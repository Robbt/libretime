from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from dateutil.tz import tzutc

from libretime_playout.player.events import EventKind, FileEvent
from libretime_playout.player.liquidsoap import (
    Liquidsoap,
    TelnetLiquidsoap,
    create_liquidsoap_annotation,
)


@patch("libretime_playout.player.events.CACHE_DIR", Path("/fake"))
def test_create_liquidsoap_annotation():
    file_event = FileEvent(
        type=EventKind.FILE,
        row_id=1,
        start=datetime(2022, 9, 5, 11, tzinfo=tzutc()),
        end=datetime(2022, 9, 5, 11, 5, 2, tzinfo=tzutc()),
        uri=None,
        id=2,
        show_name="Show 1",
        fade_in=500.0,
        fade_out=500.0,
        cue_in=13.7008,
        cue_out=315.845,
        track_title='My Friend the "Forest"',
        artist_name="Nils Frahm",
        mime="audio/flac",
        replay_gain=11.46,
        filesize=10000,
    )

    assert create_liquidsoap_annotation(file_event) == (
        "annotate:"
        'media_id="2",'
        'schedule_table_id="1",'
        'liq_start_next="0",'
        'liq_fade_in="0.5",'
        'liq_fade_out="0.5",'
        'liq_cue_in="13.7008",'
        'liq_cue_out="315.845",'
        'replay_gain="11.46 dB",'
        'artist="Nils Frahm",'
        'title="My Friend the \\"Forest\\""'
        ":/fake/2.flac"
    )

    file_event.artist_name = "New\nline to space"
    file_event.track_title = "Trailing\nnewline\n"

    assert create_liquidsoap_annotation(file_event) == (
        "annotate:"
        'media_id="2",'
        'schedule_table_id="1",'
        'liq_start_next="0",'
        'liq_fade_in="0.5",'
        'liq_fade_out="0.5",'
        'liq_cue_in="13.7008",'
        'liq_cue_out="315.845",'
        'replay_gain="11.46 dB",'
        'artist="New line to space",'
        'title="Trailing newline"'
        ":/fake/2.flac"
    )


def test_liquidsoap():
    Liquidsoap(MagicMock())


def test_disconnect_source_kicks_harbor_too():
    """Flipping the switch flag off leaves the DJ's TCP session open
    (#3253): disconnect_source must also send the harbor stop."""
    liq_client = MagicMock()
    telnet = TelnetLiquidsoap(liq_client, MagicMock())

    telnet.disconnect_source("live_dj")

    liq_client.source_switch_status.assert_called_once_with("live_dj", False)
    liq_client.harbor_kick.assert_called_once_with("live_dj")


def _event(**over):
    base = dict(
        type=EventKind.FILE,
        row_id=1,
        start=datetime(2022, 9, 5, 11, tzinfo=tzutc()),
        end=datetime(2022, 9, 5, 11, 5, 2, tzinfo=tzutc()),
        uri=None,
        id=2,
        show_name="Show 1",
        fade_in=0.0,
        fade_out=0.0,
        cue_in=0.0,
        cue_out=0.0,
        track_title=None,
        artist_name=None,
        mime="audio/mpeg",
        replay_gain=None,
        filesize=1000,
    )
    base.update(over)
    return FileEvent(**base)


def test_unset_cue_and_fade_fields_are_omitted():
    """Measured in the CI engine matrix: liq_cue_out="0" ENDS a track on
    2.x (absolute out point) and liq_fade_*="0" mutes it on 2.3.x. Our DB
    stores 0 for "unset", so unset overrides must never be annotated."""
    annotation = create_liquidsoap_annotation(_event())

    for key in ("liq_cue_in", "liq_cue_out", "liq_fade_in", "liq_fade_out"):
        assert f'{key}="' not in annotation, annotation
    assert annotation.startswith('annotate:media_id="2",schedule_table_id="1"')


def test_real_overrides_still_annotated():
    annotation = create_liquidsoap_annotation(_event(fade_in=2000.0, cue_out=180.5))

    assert 'liq_fade_in="2.0"' in annotation
    assert 'liq_cue_out="180.5"' in annotation
    assert "liq_fade_out" not in annotation
    assert "liq_cue_in" not in annotation


def test_annotation_defuses_annotate_parser_hazards():
    """Measured on the engine matrix: a title containing "#{" is
    accepted by the engine and never reaches air (annotate-value
    interpolation), and a raw '"' must stay backslash-escaped. The
    producer defuses both; a newline is sanitized to a space (the
    connection layer refuses it outright as a second defense)."""
    file_event = FileEvent(
        type=EventKind.FILE,
        row_id=1,
        start=datetime(2020, 1, 1),
        end=datetime(2020, 1, 2),
        uri="dummy",
        id=1,
        show_name="test",
        fade_in=0,
        fade_out=0,
        cue_in=0,
        cue_out=0,
        mime="mime",
        replay_gain=0.0,
        filesize=1234,
        artist_name='Bad "Artist" #{1}',
        track_title="O'Brien\nnext #{hack}",
    )
    annotation = create_liquidsoap_annotation(file_event)

    assert "#{" not in annotation
    assert "# {" in annotation
    assert "\n" not in annotation
    assert r"\"Artist\"" in annotation  # engine-dialect quote escaping kept
