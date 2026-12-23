"""Archive files appear only complete; an interrupted write does not block a retry."""

import os
import stat

import pytest

from buddy.learning_boundary import archive

pytestmark = [pytest.mark.unit, pytest.mark.security]


@pytest.fixture
def private(tmp_path):
    directory = tmp_path / "archive"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    return directory


@pytest.mark.gate("P09-T12")
def test_new_archive_is_private_complete_and_leaves_no_temporary(private):
    path = private / "stream.checkpoint"
    archive._write_new(path, b"sealed bytes")
    assert path.read_bytes() == b"sealed bytes"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert os.listdir(private) == ["stream.checkpoint"]


@pytest.mark.gate("P09-T12")
def test_existing_archive_is_never_overwritten(private):
    path = private / "stream.checkpoint"
    archive._write_new(path, b"first")
    with pytest.raises(FileExistsError):
        archive._write_new(path, b"second")
    assert path.read_bytes() == b"first"
    assert os.listdir(private) == ["stream.checkpoint"]


@pytest.mark.gate("P09-T12")
def test_interrupted_write_leaves_nothing_and_retry_succeeds(private, monkeypatch):
    path = private / "stream.checkpoint"
    real_fsync = os.fsync

    def full_disk(fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(archive.os, "fsync", full_disk)
    with pytest.raises(OSError, match="No space"):
        archive._write_new(path, b"sealed bytes")
    assert os.listdir(private) == []
    monkeypatch.setattr(archive.os, "fsync", real_fsync)
    archive._write_new(path, b"sealed bytes")
    assert path.read_bytes() == b"sealed bytes"
