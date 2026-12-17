# pylint: disable=unused-argument  # storage fixture is requested for its side effects
import json
from io import StringIO
from pathlib import Path
from shutil import copy

import pytest
from django.conf import settings
from django.core import management
from model_bakery import baker

from ....._fixtures import AUDIO_FILENAME, fixture_path
from ....models import File
from ....publishers import build_analyze_message

pytestmark = pytest.mark.django_db


@pytest.fixture(name="storage")
def _storage(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings.CONFIG.storage, "path", str(tmp_path))
    copy(fixture_path / AUDIO_FILENAME, tmp_path / "good.mp3")
    return tmp_path


@pytest.fixture(name="published")
def _published(monkeypatch):
    calls: list[list[File]] = []
    monkeypatch.setattr(
        "libretime_api.storage.management.commands.repair_library."
        "publish_analyze_files",
        lambda files: calls.append(list(files)) or len(files),
    )
    return calls


def run(command_args, stdin="", tmp_path=None):
    report = tmp_path / "report.jsonl"
    report.write_text(stdin)
    out, err = StringIO(), StringIO()
    code = management.call_command(
        "repair_library", str(report), *command_args, stdout=out, stderr=err
    )
    rows = [json.loads(line) for line in out.getvalue().splitlines() if line]
    summary = json.loads(err.getvalue().strip().splitlines()[-1])
    return code, rows, summary


def make(**kw):
    kw.setdefault("filepath", "good.mp3")
    return baker.make("storage.File", **kw)


def test_payload_matches_legacy_php_publisher(storage):
    """Golden payload from RabbitMq.php::publishMediaAnalyze: key order,
    options from the track type, paths derived from the DB row."""
    library = baker.make(
        "storage.Library", name="SFX", description="", analyze_cue_points=True
    )
    file = make(library=library)
    assert build_analyze_message(file) == {
        "file_id": file.id,
        "tmp_file_path": str(storage / "good.mp3"),
        "import_directory": str(storage),
        "original_filename": "good.mp3",
        "options": {"skip_organize": True, "analyze_cue_points": True},
    }
    # no track type: analyze_cue_points stays absent (legacy only sends it
    # with a type), while the requeue safety flag is always present
    bare = make(library=None)
    assert build_analyze_message(bare)["options"] == {"skip_organize": True}


def test_dry_run_prints_plan_and_publishes_nothing(storage, published, tmp_path):
    stuck = make(import_status=File.ImportStatus.PENDING)
    report = json.dumps({"id": stuck.id, "problems": ["stuck_ingestion"]})
    code, rows, summary = run([], stdin=report + "\n", tmp_path=tmp_path)
    assert code == 0
    assert rows == [
        {"id": stuck.id, "action": "requeue", "because": ["stuck_ingestion"]}
    ]
    assert summary["mode"] == "dry-run"
    assert published == []


def test_execute_publishes_requeueable_and_flags_manual(storage, published, tmp_path):
    fixable = make(import_status=File.ImportStatus.PENDING)
    gone = make(filepath="gone.mp3")
    report = "\n".join(
        [
            json.dumps({"id": fixable.id, "problems": ["replay_gain_missing"]}),
            json.dumps({"id": gone.id, "problems": ["bytes_gone"]}),
        ]
    )
    _, rows, summary = run(["--execute"], stdin=report + "\n", tmp_path=tmp_path)
    assert [r["action"] for r in rows] == ["requeue", "manual"]
    assert summary["published"] == 1
    assert summary["manual"] == 1
    assert [f.id for call in published for f in call] == [fixable.id]


def test_recompute_values_selects_only_readable_rows(storage, published, tmp_path):
    with_bytes = make()
    make(filepath="gone.mp3")

    _, rows, summary = run(["--recompute-values"], tmp_path=tmp_path)
    assert rows == [{"id": with_bytes.id, "action": "requeue"}]
    assert summary["selected"] == 1

    _, _, summary = run(["--recompute-values", "--execute"], tmp_path=tmp_path)
    assert summary["published"] == 1
    assert published[-1] == [with_bytes]


def test_recompute_honours_cursor(storage, published, tmp_path):
    assert published == []  # the point of the fixture: nothing published here
    first = make()
    second = make()
    _, rows, _ = run(
        ["--recompute-values", "--from-id", str(first.id)], tmp_path=tmp_path
    )
    assert [r["id"] for r in rows] == [second.id]
