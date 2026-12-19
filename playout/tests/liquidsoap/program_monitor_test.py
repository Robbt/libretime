from pathlib import Path
from unittest.mock import MagicMock

import pytest

from libretime_playout.liquidsoap.client import LiquidsoapClient
from libretime_playout.liquidsoap.entrypoint import generate_entrypoint
from libretime_playout.liquidsoap.models import Info

from .fixtures import make_config_with_stream


def _prefs(*, monitor: bool):
    from libretime_playout.liquidsoap.models import StreamPreferences

    return StreamPreferences(
        input_fade_transition=0.0,
        message_format=0,
        message_offline="offline",
        replay_gain_enabled=False,
        replay_gain_offset=0.0,
        program_monitor_enabled=monitor,
    )


_CONFIG = make_config_with_stream(
    outputs={
        "icecast": [
            {
                "enabled": True,
                "mount": "main",
                "source_password": "hackme",
                "audio": {"format": "mp3", "bitrate": 256},
            }
        ]
    }
)


def _render(prefs):
    return generate_entrypoint(
        log_filepath=Path("/tmp/radio.log"),
        config=_CONFIG,
        preferences=prefs,
        info=Info(station_name="LibreTime"),
        version=(2, 1, 3),
    )


def test_program_monitor_off_by_default_is_dormant():
    """The gate exists and is closed: no mount until the setting flips."""
    script = _render(_prefs(monitor=False))
    assert "program_monitor_enabled = ref(false)" in script
    assert "switch:program-monitor" in script
    assert '"program_monitor.on"' in script
    assert "buffer:program-monitor-tap" in script
    assert "source.skip(program_monitor_on_air)" in script


def test_program_monitor_renders_private_feed():
    script = _render(_prefs(monitor=True))

    # gate opens at render time and taps the programme, never the master
    assert "program_monitor_enabled = ref(true)" in script

    # fallible end to end: the metadata-continuity noise mix (standard for
    # public ogg outputs) would make the mount unkillable — an infallible
    # source never lets a closed gate dismount it
    assert "amplify(0.00001, noise()), output_icecast_monitor_source" not in script
    assert "program_monitor_on_air" in script
    assert 'mount="program"' in script

    # a monitor is not a broadcast: no play-history notifications
    assert 'make_ouput_on_connect_handler("monitor")' not in script

    # ...and it stays out of the server's public listings
    assert "public=false" in script


def test_program_monitor_compiles(liq_version):
    import tempfile
    from pathlib import Path
    from subprocess import check_call

    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "radio.liq"
        f.write_text(_render(_prefs(monitor=True)))
        check_call(["liquidsoap", "--check", str(f)])


@pytest.mark.parametrize(
    ("enabled", "command"),
    [(True, "program_monitor.on"), (False, "program_monitor.off")],
)
def test_liq_client_program_monitor_gate(enabled, command):
    """Toggling the setting must reach the running engine as the registered
    gate command. var.set cannot work here: the switch captured the ref at
    build time, so replacing the global binding leaves the live predicate
    untouched — the command mutates the ref the switch actually reads."""
    client = LiquidsoapClient(host="localhost", port=1234)
    client.conn = MagicMock()

    client.settings_update(program_monitor=enabled)

    written = [c.args[0] for c in client.conn.write.call_args_list]
    assert command in written
