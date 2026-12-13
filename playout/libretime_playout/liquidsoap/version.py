import re
from subprocess import run

LIQUIDSOAP_VERSION_RE = re.compile(r"(?:Liquidsoap )?(\d+).(\d+).(\d+)")
LIQUIDSOAP_MIN_VERSION = (1, 4, 0)


def parse_liquidsoap_version(version: str) -> tuple[int, int, int]:
    match = LIQUIDSOAP_VERSION_RE.search(version)

    if match is None:
        return (0, 0, 0)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def get_liquidsoap_version() -> tuple[int, int, int]:
    # `liquidsoap --check` stops executing top-level print() from 2.4 on,
    # which made version detection return (0, 0, 0) there; `--version`
    # prints "Liquidsoap X.Y.Z" on the first line from 1.4 through 2.4.
    cmd = run(
        ("liquidsoap", "--version"),
        check=True,
        capture_output=True,
        text=True,
    )

    return parse_liquidsoap_version(cmd.stdout)
