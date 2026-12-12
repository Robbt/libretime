# silence-watcher

Dead-air detection on the **rendered output**: it listens to an icecast mount exactly like a listener does, and alerts (email via SMTP and/or a JSON webhook) when the stream holds silence — or stops delivering data — for longer than configured.

Why the mount, and not playout internals: every failure mode of a playout chain (source never started, routing stuck on the offline branch, a playout process alive while its audio path is mute-locked, icecast disconnect) looks identical from the outside — a `200 OK` stream of silence. In-band silence alerts exactly like a dead stream, because the measurement is made on decoded audio, not transport state.

## Usage

```
python3 watcher.py --url http://icecast:8000/main.ogg --max-silence 30
```

| flag / env | default | meaning |
|---|---|---|
| `--url` | — | mount to listen to |
| `--max-silence` | 30 | seconds of silence tolerated before alarming |
| `--silence-dbfs` | -50 | RMS level at or below which audio is considered silent |
| `--re-notify` | 600 | while silent, repeat the alarm at most every N seconds |
| `--webhook` / `WATCHER_WEBHOOK` | — | POSTs `{"subject", "message"}` on alarm and on recovery |
| `--smtp-host` / `SMTP_HOST`, `--smtp-port` / `SMTP_PORT` | — | email transport |
| `--mail-from` / `MAIL_FROM`, `--mail-to` / `MAIL_TO` | — | recipients |

Behavioral notes: a stream that refuses connection is silence (`-120 dBFS`), by design; an `audio recovered` notice with the level is sent as soon as sound returns; dependencies are the standard library plus ffmpeg.

## Compose

The example stack ships it as an opt-in service:

```
docker compose --profile silence-watcher up -d
```

## Tested behavior (live stack, icecast mount under a working LibreTime)

| scenario | result |
|---|---|
| live radio relay on the mount | stays quiet |
| stream url unreachable | `dead air` after threshold, webhook + email delivered |
| mount streaming in-band digital silence (HTTP 200, −91 dBFS) | `dead air` after threshold |
| audio returns after an alarm | `audio recovered — audible again at -37.6 dBFS` |
