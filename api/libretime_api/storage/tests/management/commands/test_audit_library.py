# pylint: disable=unused-argument  # storage fixture is requested for its side effects
import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from shutil import copy

import pytest
from django.conf import settings
from django.core import management
from model_bakery import baker

from ....._fixtures import AUDIO_FILENAME, fixture_path
from ....models import File

pytestmark = pytest.mark.django_db


@pytest.fixture(name="storage")
def _storage(tmp_path: Path, monkeypatch):
    """Isolated storage: one good file of known size."""
    monkeypatch.setattr(settings.CONFIG.storage, "path", str(tmp_path))
    good = tmp_path / "good.mp3"
    copy(fixture_path / AUDIO_FILENAME, good)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "orphan.mp3").write_bytes(b"\x00\x01")
    return tmp_path


def run_audit(*args):
    out, err = StringIO(), StringIO()
    code = 0
    try:
        management.call_command("audit_library", *args, stdout=out, stderr=err)
    except SystemExit as raised:  # problems present: non-zero for cron
        code = raised.code
    rows = [json.loads(line) for line in out.getvalue().splitlines() if line]
    summary = json.loads(err.getvalue().strip().splitlines()[-1])
    return code, rows, summary


def make_file(storage, **kw):
    return baker.make(
        "storage.File", filepath=str(kw.pop("filepath", "good.mp3")), **kw
    )


def test_clean_library_is_quiet(storage):
    make_file(
        storage,
        size=(storage / "good.mp3").stat().st_size,
        import_status=File.ImportStatus.SUCCESS,
        replay_gain=0.5,
        cue_in=timedelta(0),
        cue_out=timedelta(seconds=10),
    )
    code, rows, summary = run_audit()
    assert rows == []
    assert code == 0
    assert summary["inspected"] == 1


def test_detects_missing_bytes_and_drift(storage):
    make_file(
        storage,
        filepath="gone.mp3",
        import_status=File.ImportStatus.SUCCESS,
        replay_gain=0.5,
        cue_in=timedelta(0),
        cue_out=timedelta(seconds=1),
    )
    good = (storage / "good.mp3").stat().st_size
    make_file(
        storage,
        size=good + 1000,  # promised bytes that never arrived
        import_status=File.ImportStatus.SUCCESS,
        replay_gain=0.5,
        cue_in=timedelta(0),
        cue_out=timedelta(seconds=1),
    )
    code, rows, summary = run_audit()
    kinds = {r["filepath"]: r["problems"] for r in rows}
    assert any(p.startswith("bytes_gone") for p in kinds["gone.mp3"])
    assert any(p.startswith("size_mismatch") for p in kinds["good.mp3"])
    assert code == 1
    assert summary["by_kind"]["bytes_gone"] == 1
    assert summary["by_kind"]["size_mismatch"] == 1


def test_flags_stuck_ingestion_and_missing_analyzer_values(storage):
    make_file(
        storage,
        size=(storage / "good.mp3").stat().st_size,
        import_status=File.ImportStatus.PENDING,
        replay_gain=None,
        cue_in=None,
        cue_out=None,
    )
    _, rows, _ = run_audit()
    problems = rows[0]["problems"]
    assert "stuck_ingestion" in problems
    assert "replay_gain_missing" in problems
    assert "cues_missing" in problems


def test_failed_imports_report_without_alarm(storage):
    """A row whose import failed with no bytes is history, not corruption."""
    make_file(
        storage,
        filepath="rejected.mp3",
        import_status=File.ImportStatus.FAILED,
        replay_gain=0.5,
        cue_in=timedelta(0),
        cue_out=timedelta(seconds=1),
    )
    _, rows, summary = run_audit()
    assert rows[0]["problems"] == ["import_failed_no_bytes"]
    assert summary["by_kind"]["import_failed_no_bytes"] == 1


def test_md5_and_orphans_opt_in(storage):
    make_file(
        storage,
        size=(storage / "good.mp3").stat().st_size,
        import_status=File.ImportStatus.SUCCESS,
        md5="0" * 32,  # wrong on purpose
        replay_gain=0.5,
        cue_in=timedelta(0),
        cue_out=timedelta(seconds=1),
    )
    _, rows, _ = run_audit("--md5")
    assert "md5_mismatch" in rows[0]["problems"]

    _, rows, _ = run_audit("--orphans")
    orphans = [r for r in rows if r.get("problems") == ["orphan_bytes"]]
    assert {o["filepath"] for o in orphans} == {str(Path("sub") / "orphan.mp3")}


def test_resume_from_id(storage):
    first = make_file(
        storage,
        filepath="gone.mp3",
        import_status=File.ImportStatus.SUCCESS,
        replay_gain=0.5,
        cue_in=timedelta(0),
        cue_out=timedelta(seconds=1),
    )
    make_file(
        storage,
        size=(storage / "good.mp3").stat().st_size,
        import_status=File.ImportStatus.SUCCESS,
        replay_gain=0.5,
        cue_in=timedelta(0),
        cue_out=timedelta(seconds=1),
    )
    _, rows, summary = run_audit("--from-id", str(first.id))
    assert summary["inspected"] == 1
    assert rows == []
