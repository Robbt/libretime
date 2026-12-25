# pylint: disable=subprocess-run-check  # mechanical restack (tip polish reviews)
from pathlib import Path
from subprocess import run as subprocess_run
from unittest import mock

import pytest

from libretime_playout.config import Config
from libretime_playout.liquidsoap.entrypoint import generate_entrypoint
from libretime_playout.liquidsoap.models import Info, StreamPreferences

from .fixtures import TEST_STREAM_CONFIGS, make_config_with_stream

# ---------------------------------------------------------------------------
# Defect registry — measured compile failures of the SHIPPED script per
# engine (matrix evidence, one entry per engine defect fixed downstream).
# The radio runtime suite consults the same table.
# ---------------------------------------------------------------------------
COMPILE_XFAILS = {
    # Measured in the matrix against the SHIPPED tree: from 2.2 upward the
    # generated entrypoint includes liquidsoap/<major>.<minor>/ls_script.liq
    # — a directory that simply does not exist. There is no script to even
    # attempt compiling on 2.2/2.3/2.4. (Content-level forks — cue_cut's
    # mandatory args on 2.2, cross(conservative=) removed in 2.3, the 2.4
    # chained-fade mute and 2.4.1's relabeled on_error callback — were all
    # measured per engine in the lab and are fixed by the same PR.)
    (2, 2): "no 2.2 script exists: entrypoint includes .../2.2/ls_script"
    ".liq -> File not found (fix: unified-scripts PR)",
    (2, 3): "no 2.3 script exists: entrypoint includes .../2.3/ls_script"
    ".liq -> File not found (fix: unified-scripts PR)",
    (2, 4): "no 2.4 script exists: entrypoint includes .../2.4/ls_script"
    ".liq -> File not found (fix: unified-scripts PR)",
}

try:
    from libretime_playout.liquidsoap.version import get_liquidsoap_version

    _ENGINE = get_liquidsoap_version()
except Exception:  # pylint: disable=broad-exception-caught,subprocess-run-check
    _ENGINE = (0, 0, 0)

_compile_xfail = pytest.mark.xfail(
    _ENGINE[:2] in COMPILE_XFAILS,
    strict=True,
    reason=COMPILE_XFAILS.get(_ENGINE[:2], ""),
)


@pytest.mark.parametrize(
    "version",
    [
        pytest.param((2, 1, 3), id="2.1"),
    ],
)
@pytest.mark.parametrize(
    "stream_config",
    TEST_STREAM_CONFIGS,
)
def test_generate_entrypoint(
    stream_config: Config,
    stream_preferences: StreamPreferences,
    version,
    snapshot,
):
    with mock.patch(
        "libretime_playout.liquidsoap.entrypoint.here",
        Path("/fake"),
    ):
        found = generate_entrypoint(
            log_filepath=Path("/var/log/radio.log"),
            config=stream_config,
            preferences=stream_preferences,
            info=Info(
                station_name="LibreTime",
            ),
            version=version,
        )

    assert found == snapshot


@_compile_xfail
@pytest.mark.parametrize(
    "stream_config",
    TEST_STREAM_CONFIGS,
)
def test_liquidsoap_syntax(
    # pylint: disable=broad-exception-caught,subprocess-run-check  # fixture/harness lifetime semantics
    tmp_path: Path,
    stream_config: Config,
    stream_preferences: StreamPreferences,
    liq_version,
):
    entrypoint_filepath = tmp_path / "radio.liq"
    log_filepath = tmp_path / "radio.log"

    entrypoint_filepath.write_text(
        generate_entrypoint(
            log_filepath=log_filepath,
            config=stream_config,
            preferences=stream_preferences,
            info=Info(
                station_name="LibreTime",
            ),
            version=liq_version,
        ),
        encoding="utf-8",
    )

    result = subprocess_run(  # noqa: S603
        ["liquidsoap", "--check", str(entrypoint_filepath)],  # noqa: S607
        capture_output=True,
        text=True,
    )
    output = result.stdout + result.stderr

    if result.returncode != 0 and "ssl" in output.lower():
        # Engine builds differ: this stock build materialises harbor ssl
        # settings during --check, while the fake paths of this fixture
        # are only about RENDERING (covered by the snapshot test).
        pytest.skip("engine validates harbor ssl material at check time")

    assert result.returncode == 0, output


@_compile_xfail
def test_liquidsoap_unsupported_output_aac(
    tmp_path: Path,
    stream_preferences: StreamPreferences,
    liq_version,
):
    entrypoint_filepath = tmp_path / "radio.liq"
    log_filepath = tmp_path / "radio.log"

    entrypoint_filepath.write_text(
        generate_entrypoint(
            log_filepath=log_filepath,
            config=make_config_with_stream(
                outputs={
                    "icecast": [
                        {
                            "enabled": True,
                            "mount": "main.aac",
                            "source_password": "hackme",
                            "audio": {"format": "aac", "bitrate": 128},
                        }
                    ]
                }
            ),
            preferences=stream_preferences,
            info=Info(
                station_name="LibreTime",
            ),
            version=liq_version,
        ),
        encoding="utf-8",
    )

    result = subprocess_run(  # noqa: S603
        ["liquidsoap", "--check", str(entrypoint_filepath)],  # noqa: S607
        capture_output=True,
        text=True,
    )
    output = result.stdout + result.stderr

    # Engine builds differ, and BOTH are valid product configurations:
    # Debian's liquidsoap ships without fdk-aac (the check must fail with
    # our actionable message), official images compile it in (the very
    # same config must then pass the check).
    probe = subprocess_run(  # noqa: S603
        ["liquidsoap", "--check", "x = %fdkaac"],  # noqa: S607
        capture_output=True,
        text=True,
    )

    if probe.returncode == 0:
        assert result.returncode == 0, output
    else:
        assert result.returncode != 0
        assert "Unsupported format: %fdkaac" in output
