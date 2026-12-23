"""Unit tests for file_manager.FileManager using isolated temporary directories."""

from __future__ import annotations

import pytest

import file_manager
from file_manager import FileManager


@pytest.fixture
def fm(tmp_path, monkeypatch):
    shared_dir = tmp_path / "shared"
    monkeypatch.setenv("BRIDGE_SHARED_DIR", str(shared_dir))
    return FileManager()


def test_upload_list_download_delete(fm):
    payload = b"hello phone-to-laptop bridge v2"
    meta = fm.save_upload("notes.txt", payload)

    assert meta["name"] == "notes.txt"
    assert meta["rel_path"] == "notes.txt"
    assert meta["size"] == len(payload)
    assert meta["is_dir"] is False
    assert isinstance(meta["modified"], float)

    entries = fm.list_files()
    assert len(entries) == 1
    assert entries[0]["name"] == "notes.txt"

    downloaded_path = fm.get_file_path("notes.txt")
    assert downloaded_path.read_bytes() == payload

    assert fm.delete_file("notes.txt") is True
    assert fm.list_files() == []


def test_duplicate_filename_suffixing(fm):
    first = fm.save_upload("photo.png", b"v1")
    second = fm.save_upload("photo.png", b"v2")
    third = fm.save_upload("photo.png", b"v3")

    assert first["name"] == "photo.png"
    assert second["name"] == "photo (1).png"
    assert third["name"] == "photo (2).png"
    assert fm.get_file_path(first["rel_path"]).read_bytes() == b"v1"
    assert fm.get_file_path(second["rel_path"]).read_bytes() == b"v2"
    assert fm.get_file_path(third["rel_path"]).read_bytes() == b"v3"


def test_oversized_upload_rejected(fm, monkeypatch):
    monkeypatch.setattr(file_manager, "MAX_UPLOAD_BYTES", 16)
    with pytest.raises(ValueError, match=r"(?i)(too large|exceeds)"):
        fm.save_upload("big.bin", b"x" * 17)


def test_delete_directory_rejected(fm):
    subdir = fm.root_dir / "folder"
    subdir.mkdir(parents=True, exist_ok=True)
    assert fm.root_dir.exists()

    with pytest.raises(ValueError, match=r"(?i)director"):
        fm.delete_file("folder")
    assert subdir.is_dir()

    with pytest.raises(ValueError):
        fm.delete_file("")


def test_list_files_missing_and_not_dir(fm):
    fm.save_upload("only.txt", b"data")

    with pytest.raises(FileNotFoundError):
        fm.list_files("does_not_exist")

    with pytest.raises(ValueError):
        fm.list_files("only.txt")


def test_get_file_path_missing(fm):
    with pytest.raises(FileNotFoundError):
        fm.get_file_path("missing.txt")


@pytest.mark.parametrize(
    "bad_path",
    [
        "../secret.txt",
        "..\\secret.txt",
        "sub/../../secret.txt",
        "C:\\Windows\\System32\\drivers\\etc\\hosts",
        "C:/Windows/win.ini",
        "\\\\server\\share\\secret.txt",
        "/etc/passwd",
        "notes\x00.txt",
    ],
)
def test_path_traversal_rejected(fm, bad_path):
    with pytest.raises(ValueError):
        fm.resolve_safe_path(bad_path)
    with pytest.raises(ValueError):
        fm.get_file_path(bad_path)
    with pytest.raises(ValueError):
        fm.delete_file(bad_path)


def test_save_upload_sanitizes_path_and_illegal_chars(fm):
    meta = fm.save_upload("..\\..\\dir/bad:name*?.txt", b"safe")
    assert meta["name"] == "badname.txt"
    assert (fm.root_dir / "badname.txt").read_bytes() == b"safe"
    assert fm.root_dir.resolve() == fm.get_file_path("badname.txt").parent.resolve()
