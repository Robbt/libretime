# pylint: disable=consider-using-with,import-outside-toplevel,no-member,redefined-outer-name  # mechanical restack (tip polish reviews)
"""Runtime contract of the REAL generated radio, on whatever engine is installed.

Everything here runs the production code path end to end:
`generate_entrypoint()` renders `entrypoint.liq.j2` + the unified
`ls_script.liq` exactly like `libretime-playout` does at start, we boot
that script with the local `liquidsoap`, and drive it with the real
`LiquidsoapClient`. This is the test that a version-branched script
must pass on every engine in the CI matrix (2.1 … 2.4): compile is not
enough — the commands, the annotate dialect, the switch logic and the
harbor wiring must actually work.
"""

import os
import socket
import struct
import subprocess
import threading
import time
import wave
from datetime import datetime, timedelta, timezone
from math import pi, sin
from pathlib import Path

import pytest

from libretime_playout.config import Config
from libretime_playout.liquidsoap.client import LiquidsoapClient
from libretime_playout.liquidsoap.entrypoint import generate_entrypoint
from libretime_playout.liquidsoap.models import Info, StreamPreferences
from libretime_playout.player import events as events_module
from libretime_playout.player.events import EventKind, FileEvent
from libretime_playout.player.liquidsoap import create_liquidsoap_annotation

# ---------------------------------------------------------------------------
# Defect registry reasons. Markers are STRICT: the PR that fixes a defect
# makes its test pass, the xfail flips to XPASS and CI goes red until the
# marker is removed there — so the suite becomes a permanent per-engine
# regression record of every defect we ever fixed.
# ---------------------------------------------------------------------------

CUE_ZERO_REASON = (
    "shipped create_liquidsoap_annotation() writes liq_cue_in/out=0.0 for "
    "un-cued items; liquidsoap 2.x ends the track at the absolute out-point "
    "before its metadata ever reaches the air chain. Fix: omit unset "
    "cue/fade overrides."
)
WEBSTREAM_REASON = (
    "shipped script comments the http input out (#http = "
    'input.http_restart(id="http")), so the http.restart/http.stop '
    "commands playout's web_stream_start_buffer()/stop_buffer() send are "
    "unknown to the engine on every version. Fix: the #3427 webstream "
    "rework."
)


def _first_error_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip().lower().startswith("error"):
            return line.strip()[:200]
    return text.strip().splitlines()[0][:200] if text.strip() else "<no output>"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _make_wav(path: Path, seconds: float = 20.0, amp: float = 0.4):
    # pylint: disable=broad-exception-caught,consider-using-with,import-outside-toplevel,no-member,redefined-outer-name,subprocess-run-check,too-few-public-methods,too-many-locals,too-many-statements  # fixture/harness lifetime semantics
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        for i in range(int(seconds * 44100)):
            v = int(amp * 32767 * sin(2 * pi * 440 * i / 44100))
            w.writeframes(struct.pack("<hh", v, v))


class FakeIcecast:
    """Enough of the icecast SOURCE protocol to let outputs stream (and
    thus let the queue be consumed): accept, 200 OK after headers, drain."""

    # pylint: disable=broad-exception-caught,consider-using-with,import-outside-toplevel,no-member,redefined-outer-name,subprocess-run-check,too-few-public-methods,too-many-locals,too-many-statements  # fixture/harness lifetime semantics

    def __init__(self):
        self.port = _free_port()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", self.port))
        self.sock.listen(4)
        self.stopped = threading.Event()
        self.accepted = 0
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        self.sock.settimeout(1.0)
        while not self.stopped.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            self.accepted += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
            conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            conn.settimeout(1.0)
            while not self.stopped.is_set():
                try:
                    if not conn.recv(65536):
                        break
                except OSError:
                    break
        finally:
            conn.close()

    def stop(self):
        self.stopped.set()
        self.thread.join(timeout=3)
        self.sock.close()


def _stream_preferences():
    # pylint: disable=broad-exception-caught,consider-using-with,import-outside-toplevel,no-member,redefined-outer-name,subprocess-run-check,too-few-public-methods,too-many-locals,too-many-statements  # fixture/harness lifetime semantics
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


@pytest.fixture(scope="session")
def radio(tmp_path_factory, liq_version):
    # pylint: disable=broad-exception-caught,consider-using-with,import-outside-toplevel,no-member,redefined-outer-name,subprocess-run-check,too-few-public-methods,too-many-locals,too-many-statements  # fixture/harness lifetime semantics
    if liq_version[0] != 2:
        pytest.skip(f"the shipped script targets the 2.x line; got {liq_version}")

    tmp = tmp_path_factory.mktemp("radio")
    icecast = FakeIcecast()
    icecast.thread.start()

    telnet, harbor_main, harbor_show = _free_port(), _free_port(), _free_port()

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

    # Defect registry (Part 1 of the matrix): the shipped 2.1-directory
    # script does not even compile on newer engines. Fail the module as
    # a MEASURED xfail — the CI table then reads as a defect list, and
    # the fix PR that repairs compilation flips it to XPASS-red, forcing
    # the marker's removal.
    from .entrypoint_test import COMPILE_XFAILS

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
            f"{_first_error_line(probe.stdout + probe.stderr)}"
        )

    engine_log = open(tmp / "engine.log", "wb")
    proc = subprocess.Popen(  # noqa: S603
        ["liquidsoap", str(target)],  # noqa: S607
        stdout=engine_log,
        stderr=subprocess.STDOUT,
    )

    try:
        client = LiquidsoapClient(port=telnet)
        client.wait_for_version(timeout=90)
        client.harbor_port = harbor_main
        client.radio_log = tmp / "radio.log"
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
        engine_log.close()


def test_engine_pin_matches_matrix(radio, liq_version):
    # pylint: disable=broad-exception-caught,consider-using-with,import-outside-toplevel,no-member,redefined-outer-name,subprocess-run-check,too-few-public-methods,too-many-locals,too-many-statements  # fixture/harness lifetime semantics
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


@pytest.mark.xfail(strict=True, reason=CUE_ZERO_REASON)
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
    _make_wav(events_module.CACHE_DIR / "77.wav", seconds=20.0)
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


@pytest.mark.xfail(strict=True, reason=CUE_ZERO_REASON)
def test_uncued_annotation_keeps_the_track_on_air(radio):
    """Main's exact annotation shape, product-exact floats included."""
    _make_wav(events_module.CACHE_DIR / "78.wav", seconds=20.0)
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
        if any(
            s in meta
            for s in ('status="playing"', 'status="resolving"', 'status="ready"')
        ):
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
