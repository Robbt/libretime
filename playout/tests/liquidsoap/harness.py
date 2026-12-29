# pylint: disable=consider-using-with,import-outside-toplevel,no-member  # mechanical restack (tip polish reviews)
"""Shared engine-test harness: the pieces every tier of real-radio
testing needs (fake icecast, media fixtures, telnet helpers).

Kept free of fixtures on purpose — the session-scoped `radio` fixture
lives in conftest.py so every module in this directory shares ONE
booted radio.
"""

import os
import re
import socket
import struct
import subprocess
import threading
import time
import wave
from math import pi, sin
from pathlib import Path

GATEWAY_RE = re.compile(r"libretime-playout-notify (.+?) &")


def transcript(radio, contains: str = "") -> list[str]:
    """The engine's reverse channel, as the playout CLI would see it:
    every gateway() call the script made, oldest first.

    The gateway logs the exact command line before backgrounding it
    (`timeout … libretime-playout-notify <args> &`), so radio.log IS
    the notify transcript — payload grammar, ordering and duplicates
    included. `contains` filters by substring.
    """
    text = radio.radio_log.read_text(errors="replace")
    found = GATEWAY_RE.findall(text)
    return [t for t in found if contains in t] if contains else found


def first_error_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip().lower().startswith("error"):
            return line.strip()[:200]
    return text.strip().splitlines()[0][:200] if text.strip() else "<no output>"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_wav(path: Path, seconds: float = 8.0, amp: float = 0.4):
    # pylint: disable=consider-using-with,import-outside-toplevel,no-member,reimported,too-many-instance-attributes  # fixture/harness lifetime semantics
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        for i in range(int(seconds * 44100)):
            v = int(amp * 32767 * sin(2 * pi * 440 * i / 44100))
            w.writeframes(struct.pack("<hh", v, v))


class FakeIcecast:
    """Enough of the icecast SOURCE protocol to let outputs stream (and
    thus let the queue be consumed): accept, 200 OK after headers, drain.

    `accepted` counts source connections — reconnect stories assert on it.
    `bytes_received` accumulates streamed audio for the decode tier.
    """

    # pylint: disable=consider-using-with,import-outside-toplevel,no-member,reimported,too-many-instance-attributes  # fixture/harness lifetime semantics

    def __init__(self, port: int | None = None):
        self.port = port if port is not None else free_port()
        self.stopped = threading.Event()
        self.accepted = 0
        self.bytes_received = 0
        self.conns: list[socket.socket] = []
        self._capf = None
        self._cap_bytes = 0
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", self.port))
        self.sock.listen(4)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start_capture(self, path: Path) -> None:
        """Pipe everything streamed to the relay into a file (capped):
        the audio-truth tier measures what LISTENERS receive."""
        # pylint: disable=consider-using-with,import-outside-toplevel,no-member,reimported,too-many-instance-attributes  # fixture/harness lifetime semantics
        self._cap_bytes = 0
        self._capf = open(path, "wb")

    def stop_capture(self) -> None:
        if self._capf is not None:
            self._capf.close()
            self._capf = None

    def drop_clients(self):
        """Hang up every live source connection without dying ourselves:
        the engine must notice, emit its error path, and reconnect."""
        for conn in list(self.conns):
            try:
                conn.close()
            except OSError:
                pass
        self.conns.clear()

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
        self.conns.append(conn)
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
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    self.bytes_received += len(chunk)
                    if self._capf is not None and self._cap_bytes < 4_000_000:
                        self._capf.write(chunk)
                        self._cap_bytes += len(chunk)
                except OSError:
                    break
        finally:
            if conn in self.conns:
                self.conns.remove(conn)
            conn.close()

    def stop(self):
        self.stopped.set()
        self.thread.join(timeout=3)
        self.sock.close()


class LivePusher:
    """A real DJ van: streams audio into a harbor mount using a second
    liquidsoap as the icecast client.

    Deliberately the proven station recipe (output.icecast(%mp3, sine))
    rather than a hand-rolled socket: raw SOURCE requests get rejected
    before any callback we can observe, while an engine pusher behaves
    byte-identically to buttinski on every supported version.

    The live-auth gate resolves against the fixture's notify stub
    (always accept), so this class tests the live-input mechanism —
    connect, kick, mount reuse — never an auth policy.
    """

    def __init__(self, port: int, mount: str = "main", seconds: float = 300.0):
        script = (
            "output.icecast(\n"
            "  %mp3(bitrate=64),\n"
            f'  host="127.0.0.1", port={port},\n'
            '  password="fixture-source-password", mount="/' + mount + '",\n'
            "  fallible=true,\n"  # no restart= on 2.x output.icecast
            f"  sine(duration={seconds}))\n"
        )
        if os.geteuid() == 0:  # CI container fact, same as the radio itself
            script = "settings.init.allow_root.set(true)\n" + script
        self._script = script
        self._proc: subprocess.Popen | None = None
        self._log = None

    def start(self, log_path: Path) -> None:
        self._log = open(log_path, "wb")
        self._proc = subprocess.Popen(  # noqa: S603
            ["liquidsoap", "-"],  # noqa: S607
            stdin=subprocess.PIPE,
            stdout=self._log,
            stderr=subprocess.STDOUT,
        )
        assert self._proc.stdin is not None
        self._proc.stdin.write(self._script.encode())
        self._proc.stdin.close()

    def hang_up(self) -> None:
        if self._proc is None:
            return
        self._proc.terminate()
        try:
            self._proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=5)
        if self._log is not None:
            self._log.close()
        self._proc = None

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None


# ---------------------------------------------------------------------------
# Audio truth: decode what the relay received, using the engine itself.
# (apt images ship ffmpeg, savonet images do NOT — but every container has
# the one decoder that defines audio here. Engine-decodes-engine.)
# ---------------------------------------------------------------------------


def decode_to_wav(src: Path, dst: Path, timeout: float = 240.0) -> None:
    """Decode a captured broadcast stream with the engine, in real time.

    liquidsoap paces audio to the clock and output.file happily keeps
    the server alive after the source is done — so we watch the wav:
    once its size stands still for 3 s the audio is complete, and a
    SIGTERM gives liquidsoap's graceful shutdown the chance to
    finalize the header (kill would corrupt it).
    """
    script = f'ignore(output.file(%wav, "{dst}", fallible=true, single("{src}")))\n'
    if os.geteuid() == 0:
        script = "settings.init.allow_root.set(true)\n" + script

    log = open(dst.with_suffix(".decodelog"), "wb")
    proc = subprocess.Popen(  # noqa: S603,S607
        ["liquidsoap", "-"],
        stdin=subprocess.PIPE,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        assert proc.stdin is not None
        proc.stdin.write(script.encode())
        proc.stdin.close()

        deadline = time.monotonic() + timeout
        last, stable_since = -1, time.monotonic()
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            size = dst.stat().st_size if dst.exists() else -1
            if size == last and size > 0:
                if time.monotonic() - stable_since > 3.0:
                    break
            else:
                last, stable_since = size, time.monotonic()
            time.sleep(0.5)
        proc.terminate()
        proc.wait(timeout=20)
    except Exception:
        proc.kill()
        raise
    finally:
        log.close()

    if not dst.exists() or dst.stat().st_size == 0:
        raise AssertionError(
            "decode produced no wav; decoder log tail:\n"
            + (dst.with_suffix(".decodelog").read_text(errors="replace")[-800:])
        )


def rms_dbfs(path: Path, t0: float = 0.0, t1: float | None = None) -> float:
    """Windowed RMS of a decoded wav, dBFS (stereo 16-bit assumed)."""
    # pylint: disable=consider-using-with,import-outside-toplevel,no-member,reimported,too-many-instance-attributes  # fixture/harness lifetime semantics
    import struct as _struct
    from math import log10 as _log10, sqrt as _sqrt

    with wave.open(str(path)) as w:
        rate, n = w.getframerate(), w.getnframes()
        start = max(0, int(t0 * rate))
        stop = n if t1 is None else min(n, int(t1 * rate))
        w.setpos(start)
        raw = w.readframes(stop - start)

    samples = [abs(a) for a, _ in _struct.iter_unpack("<hh", raw)]
    if not samples:
        return -120.0
    mean_sq = sum(x * x for x in samples) / len(samples)
    if mean_sq == 0:
        return -120.0
    return 20 * _log10(_sqrt(mean_sq) / 32768.0)


def loud_span_dbfs(path: Path, window: float = 0.25, floor_offset: float = 20.0):
    """(loud_seconds, peak_db): seconds whose window RMS sits within
    floor_offset dB of the loudest window.

    Duration comes from the BYTES ON DISK, not the header: liquidsoap
    2.4.x output.file writes streaming-sentinel chunk sizes
    (0xEFFFFFFF, measured) and does not finalize them even on a clean
    exit — a 14 s tape arrives claiming 6 h, and a header-trusting
    scan wanders through fictional silence (and the RMS windows past
    EOF happily oblige). Audio truth does not trust container
    metadata; the other measurement helpers only ever look at windows
    inside the real audio, which is why this bit them never.
    """
    with wave.open(str(path)) as w:
        rate = w.getframerate()
        frame_bytes = w.getnchannels() * w.getsampwidth()
        header_frames = w.getnframes()
    if not rate or not frame_bytes:
        raise ValueError(f"unreadable wav geometry on {path}")
    real_frames = max(0, path.stat().st_size - 44) // frame_bytes
    total = min(header_frames, real_frames) / rate
    peak = rms_dbfs(path)
    loud = 0.0
    t = 0.0
    while t < total:
        if rms_dbfs(path, t, t + window) >= peak - floor_offset:
            loud += window
        t += window
    return loud, peak


def encode_to_mp3(
    src: Path, dst: Path, seconds: float, timeout: float | None = None
) -> None:
    """Encode a wav to mp3 with the engine — the same real-time-pacing
    and stability-watch logic as decode_to_wav."""
    script = (
        f'ignore(output.file(%mp3(bitrate=64), "{dst}", fallible=true, '
        f'single("{src}")))\n'
    )
    if os.geteuid() == 0:
        script = "settings.init.allow_root.set(true)\n" + script
    proc = subprocess.Popen(  # noqa: S603,S607
        ["liquidsoap", "-"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )
    try:
        assert proc.stdin is not None
        proc.stdin.write(script.encode())
        proc.stdin.close()
        deadline = time.monotonic() + (timeout or seconds + 25)
        last, stable = -1, time.monotonic()
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            size = dst.stat().st_size if dst.exists() else -1
            if size == last and size > 0:
                if time.monotonic() - stable > 2.0:
                    break
            else:
                last, stable = size, time.monotonic()
            time.sleep(0.5)
        proc.terminate()
        proc.wait(timeout=15)
    except Exception:
        proc.kill()
        raise
    if not dst.exists() or dst.stat().st_size < 1000:  # noqa: PLR2004
        raise AssertionError("engine produced no mp3 payload")
