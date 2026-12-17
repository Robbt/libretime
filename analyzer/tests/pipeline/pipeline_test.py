from datetime import timedelta
from pathlib import Path
from queue import Queue

import pytest

from libretime_analyzer.pipeline import Pipeline, PipelineOptions

from ..conftest import AUDIO_FILENAME, AUDIO_IMPORT_DEST


def test_run_analysis(src_dir: Path, dest_dir: Path):
    queue = Queue()
    Pipeline.run_analysis(
        queue,
        str(src_dir / AUDIO_FILENAME),
        str(dest_dir),
        AUDIO_FILENAME,
        PipelineOptions(),
    )
    metadata = queue.get()

    assert metadata["track_title"] == "Test Title"
    assert metadata["artist_name"] == "Test Artist"
    assert metadata["album_title"] == "Test Album"
    assert metadata["year"] == "1999"
    assert metadata["genre"] == "Test Genre"
    assert metadata["mime"] == "audio/mp3"
    assert metadata["length_seconds"] == pytest.approx(15.0, abs=0.1)
    assert metadata["length"] == str(timedelta(seconds=metadata["length_seconds"]))
    assert (dest_dir / AUDIO_IMPORT_DEST).exists()


def test_run_analysis_skip_organize(src_dir: Path, dest_dir: Path):
    """Library requeue: the file already lives at its row's path. Re-analysis
    must compute values IN PLACE - organise_file would re-nest the file under
    artist/album dirs and move it out from under the database row."""
    from shutil import copy

    target = dest_dir / AUDIO_FILENAME
    copy(src_dir / AUDIO_FILENAME, target)

    queue = Queue()
    Pipeline.run_analysis(
        queue,
        str(target),
        str(target.parent),
        target.name,
        PipelineOptions(skip_organize=True),
    )
    metadata = queue.get()

    assert target.exists(), "skip_organize must not move or rename"
    assert list(dest_dir.iterdir()) == [target]
    assert metadata["full_path"] == str(target)
    assert metadata["track_title"] == "Test Title"  # analysis still ran
