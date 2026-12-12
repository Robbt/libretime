#!/usr/bin/env python3
"""Dead-air watcher for the rendered stream output.

All failures a playout pipeline can suffer (source never started, routing stuck on
the offline branch, playout alive while liquidsoap is dead, icecast disconnect)
look identical from the outside: silence on the mount. This service listens to
the mount itself, and only to the mount, so it catches the whole failure class
instead of one member of it. Silence is measured on the decoded audio, so an
in-band "silence" stream alerts exactly like a dead one.

Stdlib only; needs ffmpeg in the image for decoding.
"""

import argparse
import json
import logging
import math
import os
import smtplib
import struct
import subprocess
import sys
import time
import urllib.request
from email.message import EmailMessage

log = logging.info


def parse_args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", required=True, help="stream url to listen to")
    p.add_argument(
        "--max-silence", type=float, default=30.0, help="seconds of silence tolerated"
    )
    p.add_argument(
        "--silence-dbfs",
        type=float,
        default=-50.0,
        help="rms level at or below which audio counts as silent",
    )
    p.add_argument(
        "--re-notify",
        type=float,
        default=600.0,
        help="repeat the alarm at most every N seconds",
    )
    p.add_argument(
        "--webhook",
        default=os.environ.get("WATCHER_WEBHOOK", ""),
        help="url receiving a json alert on silence and on recovery",
    )
    smtp = p.add_argument_group("email")
    smtp.add_argument("--smtp-host", default=os.environ.get("SMTP_HOST", ""))
    smtp.add_argument(
        "--smtp-port", type=int, default=int(os.environ.get("SMTP_PORT", "25"))
    )
    smtp.add_argument(
        "--mail-from", default=os.environ.get("MAIL_FROM", "watcher@libretime.local")
    )
    smtp.add_argument("--mail-to", default=os.environ.get("MAIL_TO", ""))
    return p.parse_args()


def send_email(args, subject, body):
    if not args.smtp_host or not args.mail_to:
        return
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = args.mail_from, args.mail_to, subject
    msg.set_content(body)
    with smtplib.SMTP(args.smtp_host, args.smtp_port, timeout=15) as smtp:
        smtp.send_message(msg)


def notify(args, subject, body):
    log("ALERT: %s — %s", subject, body)
    try:
        send_email(args, f"[libretime-watcher] {subject}", body)
    except Exception:
        logging.exception("email notification failed")
    if args.webhook:
        try:
            req = urllib.request.Request(
                args.webhook,
                json.dumps({"subject": subject, "message": body}).encode(),
                {"Content-Type": "application/json"},
            )
            urllib.request.urlopen(req, timeout=10).read()
        except Exception:
            logging.exception("webhook notification failed")


def rms_dbfs(buf):
    """Decoded mono s16le bytes -> rms level in dBFS."""
    samples = struct.unpack(f"<{len(buf) // 2}h", buf)
    if not samples:
        return -120.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    return 20 * math.log10(math.sqrt(mean_sq) / 32768.0) if mean_sq else -120.0


def listen(url, on_level, stop_after=0.0):
    """Decode url to 8 kHz mono s16le and feed ~1 s chunks to on_level; a stream that
    refuses data is reported as silence (-120), so a dead source behaves like a quiet one.
    """
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        url,
        "-f",
        "s16le",
        "-ac",
        "1",
        "-ar",
        "8000",
        "-",
    ]
    while True:
        proc = None
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
            chunk_bytes, start = 16000, time.monotonic()
            while True:
                buf = proc.stdout.read(chunk_bytes)
                if not buf:
                    raise ConnectionError("stream closed")
                on_level(rms_dbfs(buf))
                if stop_after and time.monotonic() - start > stop_after:
                    return
        except Exception:
            on_level(-120.0)
            time.sleep(2.0)
        finally:
            if proc:
                proc.kill()


def main():
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    state = {"alarmed": False, "last_sound": time.monotonic(), "last_notify": 0.0}

    def on_level(dbfs):
        now = time.monotonic()
        if dbfs > args.silence_dbfs:
            if state["alarmed"]:
                notify(
                    args,
                    "audio recovered",
                    f"{args.url} is audible again at {dbfs:.1f} dBFS.",
                )
            state["alarmed"], state["last_sound"] = False, now
            return
        if (
            silent_for := now - state["last_sound"]
        ) >= args.max_silence and now - state["last_notify"] >= args.re_notify:
            state["alarmed"], state["last_notify"] = True, now
            notify(
                args,
                "dead air",
                f"no audio above {args.silence_dbfs:.0f} dBFS on {args.url} for {silent_for:.0f}s.",
            )

    listen(args.url, on_level)


if __name__ == "__main__":
    sys.exit(main())
