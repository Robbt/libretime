"""Read-only library audit: compare what the database claims with what the
storage says, and emit a machine-readable report of the disagreements.

This command never writes: it classifies rows and (optionally) finds storage
orphans, so an operator can see the drift before deciding what to repair.
Each problem carries a ``repair`` hint; the repairs themselves (re-queueing
the analyzer for replay-gain/cue/corruption work, purging orphans) are
deliberately out of scope here — the analyzer pipeline is idempotent, so
almost every hint says ``requeue`` and a future --requeue can act on this
report's ids as-is.

Exit status: 0 = library consistent, 1 = problems reported (cron-able),
2 = usage/environment error.
"""

import json
import os
import sys
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from libretime_shared.files import compute_md5

from ...models import File


class Command(BaseCommand):
    help = (
        "Audit the file library (read-only): missing bytes, size/md5 drift, "
        "stuck ingestion, and values the analyzer never produced. "
        "Prints one JSON object per problem file to stdout; summary to stderr."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--from-id",
            type=int,
            default=0,
            help="start at this file id (resume after a previous pass)",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="maximum rows to inspect this run (0 = all)",
        )
        parser.add_argument(
            "--md5",
            action="store_true",
            help="also recompute md5 of present files (full storage read)",
        )
        parser.add_argument(
            "--orphans",
            action="store_true",
            help="also report storage files no database row references "
            "(walks the storage tree)",
        )

    def handle(self, *args, **options):
        storage = Path(settings.CONFIG.storage.path)
        if not storage.is_dir():
            self.stderr.write(f"storage path is not a directory: {storage}")
            return 2

        stats: dict[str, int] = {}
        problems = 0
        inspected = 0
        seen_paths: set[str] = set()

        queryset = File.objects.order_by("id").filter(id__gt=options["from_id"])
        if options["limit"]:
            queryset = queryset[: options["limit"]]

        for file in queryset.iterator(chunk_size=500):
            inspected += 1
            seen_paths.add(file.filepath or "")
            found = self._check_row(file, storage, do_md5=options["md5"])
            for problem in found:
                problems += 1
                kind = problem.split(":", 1)[0]
                stats[kind] = stats.get(kind, 0) + 1
            if found:
                self.stdout.write(
                    json.dumps(
                        {
                            "id": file.id,
                            "filepath": file.filepath,
                            "problems": found,
                        }
                    )
                )

        if options["orphans"]:
            for name in self._find_orphans(storage, seen_paths):
                problems += 1
                self.stdout.write(
                    json.dumps({"filepath": name, "problems": ["orphan_bytes"]})
                )

        summary = {
            "inspected": inspected,
            "problems": problems,
            "by_kind": stats,
        }
        self.stderr.write(json.dumps(summary))
        if problems:
            # SystemExit, not a returned int: BaseCommand.execute() would
            # print a returned value into the JSON report on stdout.
            raise SystemExit(1)
        return 0

    @staticmethod
    def _check_row(file: File, storage: Path, do_md5: bool) -> list[str]:
        found: list[str] = []

        if not file.filepath:
            found.append(
                "import_failed_no_path"
                if file.import_status == File.ImportStatus.FAILED
                else "missing_path"
            )
            return found

        path = storage / file.filepath

        try:
            actual_size = path.stat().st_size
        except OSError:
            # A failed import legitimately has no bytes; anything else is
            # a library row that playout will trip over.
            found.append(
                "bytes_gone"
                if file.import_status != File.ImportStatus.FAILED
                else "import_failed_no_bytes"
            )
            return found

        if file.size and file.size != actual_size:
            found.append(
                f"size_mismatch:{file.size}!={actual_size}"
            )  # truncated downloads are the classic case

        if do_md5 and file.md5:
            if compute_md5(path) != file.md5:
                found.append("md5_mismatch")

        if file.import_status == File.ImportStatus.PENDING:
            found.append("stuck_ingestion")  # queued, never reported back
        elif file.import_status == File.ImportStatus.FAILED:
            found.append("import_failed")

        # Values the analyzer produces; missing means "never analyzed or the
        # analyzer failed halfway" - both are fixed by the same requeue.
        if not file.replay_gain:
            found.append("replay_gain_missing")
        if file.cue_in is None and file.cue_out is None:
            found.append("cues_missing")

        return found

    @staticmethod
    def _find_orphans(storage: Path, seen_paths: set[str]):
        known = set(os.path.normpath(p) for p in seen_paths if p)
        for root, _dirs, files in os.walk(storage):
            for name in files:
                rel = os.path.relpath(os.path.join(root, name), storage)
                if os.path.normpath(rel) not in known:
                    yield rel
