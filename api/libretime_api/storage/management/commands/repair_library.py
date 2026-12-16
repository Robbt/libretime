"""Repair action for audit_library reports: re-queue the analyzer.

The audit PR established the doctrine - almost every library problem maps
to one repair verb, because the analyzer pipeline (playability incl.
corruption/truncation detection, metadata, replay gain, cue points) is
idempotent. This command consumes an ``audit_library`` JSON report (or,
with --recompute-values, streams the whole library) and re-publishes
analyze messages for what can be fixed that way.

Dry-run by default: it prints a plan (one JSON line per row, action
``requeue`` or ``manual``) and publishes nothing. --execute publishes.
Rows the analyzer cannot fix from existing bytes (gone/missing) are
reported as manual, never silently requeued - requeueing them would spawn
guaranteed-failed imports.

--recompute-values is the "defaults changed" tool: replay gain and cue
points on rows that analyzed fine under older analyzer builds or different
track-type options are re-analyzed with CURRENT settings. It selects rows
whose bytes exist and streams them with the same --from-id/--limit cursor
discipline as the audit, so a 30k library is a ratable nightly cron, not
one giant queue dump.
"""

import json
import sys
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from ...models import File
from ...publishers import publish_analyze_files

# analyzer re-derives these from the file itself; requeue fixes the row
REQUEUE_KINDS = {
    "stuck_ingestion",
    "import_failed",
    "size_mismatch",
    "md5_mismatch",
    "replay_gain_missing",
    "cues_missing",
}
# nothing in storage to analyze; a human (or a restore/purge) must act
MANUAL_KINDS = {
    "bytes_gone",
    "missing_path",
    "import_failed_no_bytes",
    "import_failed_no_path",
    "orphan_bytes",
}


class Command(BaseCommand):
    help = (
        "Re-queue the analyzer for problems reported by audit_library "
        "(dry-run by default; --execute to publish)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "report",
            nargs="?",
            default="-",
            help="audit_library JSONL report file, or - for stdin",
        )
        parser.add_argument(
            "--execute",
            action="store_true",
            help="actually publish (default: print the plan only)",
        )
        parser.add_argument(
            "--recompute-values",
            action="store_true",
            help="ignore the report; re-queue every row whose bytes exist, "
            "normalizing replay gain / cue points to current settings",
        )
        parser.add_argument("--from-id", type=int, default=0)
        parser.add_argument("--limit", type=int, default=0)

    def handle(self, *args, **options):
        if options["recompute_values"]:
            return self._recompute_values(options)
        return self._from_report(options)

    # -- report mode ------------------------------------------------------

    def _from_report(self, options) -> int:
        if options["report"] == "-":
            lines = sys.stdin.readlines()
        else:
            with open(options["report"], encoding="utf-8") as fh:
                lines = fh.readlines()

        wanted: list[int] = []
        manual: list[int] = []
        by_kind: dict[str, int] = {}
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                self.stderr.write(f"unparseable report line: {line[:80]}")
                return 2
            kinds = [p.split(":", 1)[0] for p in entry.get("problems", [])]
            actionable = sorted(set(kinds) & REQUEUE_KINDS)
            if actionable:
                wanted.append(entry["id"])
                for kind in actionable:
                    by_kind[kind] = by_kind.get(kind, 0) + 1
                self.stdout.write(
                    json.dumps(
                        {
                            "id": entry["id"],
                            "action": "requeue",
                            "because": actionable,
                        }
                    )
                )
            elif set(kinds) & MANUAL_KINDS:
                manual.append(entry["id"])
                self.stdout.write(
                    json.dumps(
                        {
                            "id": entry["id"],
                            "action": "manual",
                            "because": sorted(set(kinds) & MANUAL_KINDS),
                        }
                    )
                )

        published = 0
        if options["execute"] and wanted:
            published = self._publish_ids(wanted)

        self.stderr.write(
            json.dumps(
                {
                    "mode": "execute" if options["execute"] else "dry-run",
                    "requeue_planned": len(wanted),
                    "published": published,
                    "manual": len(manual),
                    "by_kind": by_kind,
                }
            )
        )
        return 0

    def _publish_ids(self, ids: list[int]) -> int:
        published = 0
        for chunk_start in range(0, len(ids), 500):
            files = list(
                File.objects.filter(id__in=ids[chunk_start : chunk_start + 500])
                .select_related("library")
                .order_by("id")
            )
            published += publish_analyze_files(files)
        return published

    # -- recompute mode ---------------------------------------------------

    def _recompute_values(self, options) -> int:
        storage = Path(settings.CONFIG.storage.path)
        queryset = File.objects.order_by("id").filter(id__gt=options["from_id"])
        if options["limit"]:
            queryset = queryset[: options["limit"]]

        batch: list[File] = []
        selected = 0
        published = 0

        def flush():
            nonlocal published, batch
            if batch and options["execute"]:
                published += publish_analyze_files(batch)
            batch = []

        for file in queryset.iterator(chunk_size=500):
            if not file.filepath:
                continue
            if not (storage / file.filepath).is_file():
                continue  # never requeue what the analyzer cannot read
            selected += 1
            self.stdout.write(json.dumps({"id": file.id, "action": "requeue"}))
            batch.append(file)
            if len(batch) >= 500:
                flush()
        flush()

        self.stderr.write(
            json.dumps(
                {
                    "mode": "execute" if options["execute"] else "dry-run",
                    "selected": selected,
                    "published": published,
                }
            )
        )
        return 0
