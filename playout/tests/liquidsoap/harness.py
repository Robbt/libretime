# pylint: disable=no-member  # mechanical restack (tip polish reviews)
"""Shared engine-test harness: the pieces every tier of real-radio
testing needs (fake icecast, media fixtures, telnet helpers).

Kept free of fixtures on purpose — the session-scoped `radio` fixture
lives in conftest.py so every module in this directory shares ONE
booted radio.
"""

import re
import socket
import struct
import threading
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
    # pylint: disable=no-member  # fixture/harness lifetime semantics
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

    def __init__(self):
        self.port = free_port()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", self.port))
        self.sock.listen(4)
        self.stopped = threading.Event()
        self.accepted = 0
        self.bytes_received = 0
        self.conns: list[socket.socket] = []
        self.thread = threading.Thread(target=self._run, daemon=True)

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
