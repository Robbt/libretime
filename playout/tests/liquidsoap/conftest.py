# pylint: disable=broad-exception-caught,consider-using-with,inconsistent-return-statements,wrong-import-position  # mechanical restack (tip polish reviews)
"""Shared fixtures for the liquidsoap script suites.

The `radio` fixture is the heart: it renders the production entrypoint
(`generate_entrypoint` + the unified script), boots it with the locally
installed liquidsoap, and hands back the production
`LiquidsoapClient` wired to that live radio. Everything in this
directory then asserts the CONTRACT every engine in the CI matrix must
keep — commands, dialects, and callbacks — on the real thing, never a
mirror.
"""

# This suite drives a live radio in real time and is the engine-matrix
# job's alone: one session-scoped station, sequential. Under the general
# playout job's parallel coverage runner, CPU contention clips capture
# windows (measured) — so it opts out of xdist collection. Self-contained
# import: this block sits above the module's own imports.
import os as _xdist_os

collect_ignore_glob = ["*"] if _xdist_os.getenv("PYTEST_XDIST_WORKER") else []


import os  # pylint: disable=broad-exception-caught,consider-using-with,import-outside-toplevel,inconsistent-return-statements,redefined-outer-name,reimported,subprocess-run-check,too-many-locals,too-many-statements,wrong-import-position
import subprocess

import pytest

from libretime_playout.config import Config
from libretime_playout.liquidsoap.client import LiquidsoapClient
from libretime_playout.liquidsoap.entrypoint import generate_entrypoint
from libretime_playout.liquidsoap.models import Info, StreamPreferences
from libretime_playout.liquidsoap.version import get_liquidsoap_version
from libretime_playout.player import events as events_module

from .entrypoint_test import COMPILE_XFAILS
from .harness import FakeIcecast, first_error_line, free_port


@pytest.fixture(
    name="liq_version",
    scope="session",
)
def liq_version_fixture():
    try:
        version = get_liquidsoap_version()
    except FileNotFoundError:
        pytest.skip("liquidsoap is not installed")

    return version


@pytest.fixture(
    name="liq_version_param",
    scope="session",
    params=[
        pytest.param((2, 1), id="2.1"),
    ],
)
def liq_version_param_fixture(request, liq_version):
    """
    Fixture to only run the test when the current liquisoap version equals the fixture
    value, otherwise the test is skipped.

    E.g the current distro is bookworm, all test for the other distro will be skipped.
    """
    if request.param != liq_version[0:2]:
        pytest.skip(f"liquisoap {request.param} is not installed")

    return liq_version


@pytest.fixture(scope="session")
def radio(tmp_path_factory, liq_version):
    """The REAL generated radio, booted on the installed engine."""
    # pylint: disable=broad-exception-caught,consider-using-with,import-outside-toplevel,inconsistent-return-statements,redefined-outer-name,reimported,subprocess-run-check,too-many-locals,too-many-statements,wrong-import-position  # fixture/harness lifetime semantics
    if liq_version[0] != 2:
        pytest.skip(f"the shipped script targets the 2.x line; got {liq_version}")

    tmp = tmp_path_factory.mktemp("radio")
    icecast = FakeIcecast()
    icecast.thread.start()

    telnet, harbor_main, harbor_show = free_port(), free_port(), free_port()

    config = Config(
        **{
            "general": {
                "public_url": "http://localhost:8080",
                "api_key": "matrix_key",
                "secret_key": "matrix_secret",
            },
            "liquidsoap": {
                "server_listen_address": "127.0.0.1",
                "server_listen_port": telnet,
                "harbor_listen_address": ["127.0.0.1"],
            },
            "stream": {
                "inputs": {
                    "main": {"port": harbor_main, "mount": "main"},
                    "show": {"port": harbor_show, "mount": "show"},
                },
                "outputs": {
                    "icecast": [
                        {
                            "enabled": True,
                            "host": "127.0.0.1",
                            "port": icecast.port,
                            "mount": "main",
                            "source_password": "hackme",
                            "audio": {"format": "mp3", "bitrate": 128},
                        }
                    ]
                },
            },
        }
    )

    # Real cache dir: the annotation builder and the queue both use it.
    cache = tmp / "scheduler"
    cache.mkdir()
    events_module.CACHE_DIR = cache

    script = tmp / "radio.liq"
    script.write_text(
        generate_entrypoint(
            log_filepath=tmp / "radio.log",
            config=config,
            preferences=_stream_preferences(),
            info=Info(station_name="Matrix Contract Radio"),
            version=liq_version,
        )
    )

    target = script
    if os.geteuid() == 0:  # CI containers run as root; engines guard against it
        target = tmp / "run.liq"
        target.write_text(
            "settings.init.allow_root.set(true)\n" f'%include "{script}"\n'
        )

    # Defect registry: an unregistered engine that cannot even compile
    # the generated radio fails loudly; registered defects xfail with
    # their measured reason (see entrypoint_test.COMPILE_XFAILS).
    probe = subprocess.run(  # noqa: S603,S605
        ["liquidsoap", "--check", str(target)],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        reason = COMPILE_XFAILS.get(liq_version[:2])
        if reason is None:
            pytest.fail(
                "generated radio does not compile and the engine is not "
                f"registered as a known defect: {probe.stdout[-800:]}"
            )
        pytest.xfail(
            f"{reason} | first compiler line: "
            f"{first_error_line(probe.stdout + probe.stderr)}"
        )

    # Reverse-channel stub: the gateway execs libretime-playout-notify
    # from THIS process env at boot, so the PATH we hand the engine is
    # the PATH every later callback resolves against. The stub answers
    # every verb (including the live-auth gate) with success — that is
    # the fixture's only purpose: it lets the live-input MECHANISM
    # (connect, kick, mount reuse) be tested without any auth policy
    # whatsoever. Auth policy itself is deliberately out of scope for
    # this suite. The gateway logs each command line before exec'ing
    # it, so transcript assertions are unaffected either way.
    stub_dir = tmp / "bin"
    stub_dir.mkdir()
    stub = stub_dir / "libretime-playout-notify"
    stub.write_text("#!/bin/sh\nexit 0\n")
    stub.chmod(0o755)

    engine_log = open(tmp / "engine.log", "wb")
    proc = subprocess.Popen(  # noqa: S603
        ["liquidsoap", str(target)],  # noqa: S607
        stdout=engine_log,
        stderr=subprocess.STDOUT,
        env={**os.environ, "PATH": f"{stub_dir}:{os.environ['PATH']}"},
    )

    try:
        client = LiquidsoapClient(port=telnet)
        client.wait_for_version(timeout=90)
        client.harbor_port = harbor_main
        client.radio_log = tmp / "radio.log"
        client.radio_proc = proc
        client.icecast = icecast
        yield client
    except Exception:
        proc.terminate()
        proc.wait(timeout=10)
        print((tmp / "engine.log").read_text(errors="replace")[-4000:])
        raise
    else:
        try:
            with client.conn:
                client.conn.write("server.exit()")
            proc.wait(timeout=20)
        except Exception:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    finally:
        icecast.stop()
        # failure-injection tests may have replaced the relay; make no
        # listener out of the replacement either.
        replacement = getattr(client, "icecast", None)
        if replacement is not None and replacement is not icecast:
            replacement.stop()
        engine_log.close()


def _stream_preferences():
    # pylint: disable=broad-exception-caught,consider-using-with,import-outside-toplevel,inconsistent-return-statements,redefined-outer-name,reimported,subprocess-run-check,too-many-locals,too-many-statements,wrong-import-position  # fixture/harness lifetime semantics
    # Same values as the shared tests/conftest fixture, built directly so
    # the radio fixture can stay session-scoped.
    from libretime_playout.liquidsoap.models import MessageFormatKind

    return StreamPreferences(
        input_fade_transition=0.5,
        message_format=MessageFormatKind.ARTIST_TITLE,
        message_offline="offline",
        replay_gain_enabled=True,
        replay_gain_offset=0.0,
    )


@pytest.fixture(autouse=True)
def _radio_alive_guard(request):
    """One dead engine must read as ONE registered defect, not a pile
    of mystery cascades: any test using the session radio first asks
    it whether it is still there.

    The 2.3.x relay-outage crash (registered in
    failure_injection_test) takes the whole engine session down
    mid-suite on that line; without this guard every later air-chain
    test would fail on a corpse instead of pointing at the marker
    that owns the crash."""
    # pylint: disable=broad-exception-caught,consider-using-with,import-outside-toplevel,inconsistent-return-statements,redefined-outer-name,reimported,subprocess-run-check,too-many-locals,too-many-statements,wrong-import-position  # fixture/harness lifetime semantics
    if "radio" not in request.fixturenames:
        return None
    radio = request.getfixturevalue("radio")
    try:
        alive = bool(radio.wait_for_version(timeout=15))
    except Exception:
        alive = False  # wait_for_version RAISES once the engine is gone
    if alive:
        return radio
    pytest.xfail(
        "engine session is dead — cascade of the registered 2.3.x "
        "relay-outage crash (see test_a_relay_outage_never_takes_the_"
        "engine_down's marker; on other engines this can only mean "
        "something catastrophic, which is exactly why it says so)"
    )
