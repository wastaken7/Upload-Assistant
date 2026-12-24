# ruff: noqa: S101
"""Torrents wrapped in a top-level folder for trackers that require one."""

import os
import shutil
from pathlib import Path

import pytest
from torf import Torrent

from src.meta import Meta
from src.torrent_folder import folder_name, link_into_folder, select_folder_variant, wrapped_release_file
from src.torrent_manifest import TorrentManifest


def release(tmp_path: Path, *, in_folder: bool) -> tuple[Meta, Path]:
    name = "Homestead.The.Series.S02E04.720p.ANGL.WEB-DL.DDP5.1.H.264-Jeditwo"
    folder = tmp_path / "torrents" / name if in_folder else tmp_path / "torrents"
    folder.mkdir(parents=True)
    video = folder / f"{name}.mkv"
    video.write_bytes(bytes(range(256)) * 4000)
    path = folder if in_folder else video
    return Meta({"base_dir": str(tmp_path / "ua"), "uuid": "release", "path": str(path), "isdir": in_folder, "filelist": [str(video)]}), video


def manifest_with_base(meta: Meta, source: Path) -> tuple[TorrentManifest, Path]:
    torrent = Torrent(path=source, private=True, piece_size=262144)
    torrent.generate()
    staging = Path(meta.base_dir) / "BASE.torrent"
    staging.parent.mkdir(parents=True, exist_ok=True)
    torrent.write(staging, overwrite=True)
    manifest = TorrentManifest(meta.base_dir, meta.uuid)
    manifest.register(staging, "base", "generated", make_default=True)
    for tracker in ("SEEDCORE", "AITHER"):
        manifest.select(tracker, "base")
    current = manifest.selected_path("SEEDCORE")
    assert current is not None
    return manifest, current


@pytest.mark.parametrize("in_folder", [True, False])
def test_a_single_file_is_wrapped_for_one_tracker_only(tmp_path, in_folder):
    meta, video = release(tmp_path, in_folder=in_folder)
    manifest, current = manifest_with_base(meta, video)

    wrapped = select_folder_variant(meta, "SEEDCORE", current)

    assert wrapped is not None and wrapped != current
    torrent = Torrent.read(wrapped)
    assert torrent.mode == "multifile"
    assert torrent.name == video.stem
    assert [Path(str(file)).parts for file in torrent.files] == [(video.stem, video.name)]
    assert manifest.selected_path("SEEDCORE") == wrapped
    assert manifest.selected_path("AITHER") == current
    assert manifest.default_path("base") == current
    assert not list(manifest.root.glob("BASE_FOLDER_*"))
    # The same pieces fit the file inside the folder.
    check = tmp_path / "check" / video.stem
    check.mkdir(parents=True)
    shutil.copy(video, check / video.name)
    assert torrent.verify(check)


def test_the_real_folder_name_is_kept_when_it_differs_from_the_file(tmp_path):
    folder = tmp_path / "Day.Pass.S02.2160p.NBLA.WEB-DL.AAC2.0.H.265-GROUP"
    folder.mkdir()
    video = folder / "Day.Pass.S02E01.2160p.NBLA.WEB-DL.AAC2.0.H.265-GROUP.mkv"
    meta = Meta({"path": str(folder), "isdir": True, "filelist": [str(video)]})

    assert folder_name(meta, video.name) == folder.name
    assert folder_name(Meta({"path": str(video), "isdir": False, "filelist": [str(video)]}), video.name) == video.stem
    nested = folder / "Video" / video.name
    assert folder_name(Meta({"path": str(folder), "isdir": True, "filelist": [str(nested)]}), video.name) == video.stem


def test_a_torrent_that_has_a_folder_is_kept(tmp_path):
    meta, video = release(tmp_path, in_folder=True)
    (video.parent / "extra.mkv").write_bytes(b"second file")
    manifest, current = manifest_with_base(meta, video.parent)

    assert select_folder_variant(meta, "SEEDCORE", current) == current
    assert manifest.entries("base_folder") == []
    assert manifest.selected_path("SEEDCORE") == current


def test_wrapped_release_file_recognises_only_a_single_wrapped_release_file(tmp_path):
    meta, video = release(tmp_path, in_folder=False)
    _manifest, current = manifest_with_base(meta, video)
    wrapped = select_folder_variant(meta, "SEEDCORE", current)
    assert wrapped is not None

    assert wrapped_release_file(Torrent.read(wrapped), [str(video)]) == video
    assert wrapped_release_file(Torrent.read(current), [str(video)]) is None
    assert wrapped_release_file(Torrent.read(wrapped), [str(video.with_name("other.mkv"))]) is None
    assert wrapped_release_file(Torrent.read(wrapped), [str(video), str(video)]) is None


def test_link_into_folder_links_once_and_never_replaces_another_file(tmp_path):
    video = tmp_path / "Film.2024.1080p.WEB-DL-GRP.mkv"
    video.write_bytes(b"film")

    first = link_into_folder(video, video.stem)
    again = link_into_folder(video, video.stem)

    assert first == again == tmp_path / video.stem / video.name
    assert first.samefile(video)
    other = tmp_path / "Other.mkv"
    other.write_bytes(b"other")
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / other.name).write_bytes(b"a different file")
    with pytest.raises(FileExistsError):
        link_into_folder(other, "taken")


def test_link_into_folder_falls_back_to_a_relative_symlink(tmp_path, monkeypatch):
    video = tmp_path / "Film.2024.1080p.WEB-DL-GRP.mkv"
    video.write_bytes(b"film")

    def refuse(*_args):
        raise OSError("cross-device link")

    monkeypatch.setattr(os, "link", refuse)
    link = link_into_folder(video, video.stem)

    assert link.is_symlink()
    assert link.readlink() == Path(os.pardir) / video.name
    assert link.samefile(video)


def test_link_into_folder_symlink_follows_a_symlinked_folder(tmp_path, monkeypatch):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    video = downloads / "Film.2024.1080p.WEB-DL-GRP.mkv"
    video.write_bytes(b"film")
    elsewhere = tmp_path / "elsewhere" / video.stem
    elsewhere.mkdir(parents=True)
    (downloads / video.stem).symlink_to(elsewhere, target_is_directory=True)

    def refuse(*_args):
        raise OSError("cross-device link")

    monkeypatch.setattr(os, "link", refuse)
    link = link_into_folder(video, video.stem)

    assert link.samefile(video)


def test_link_into_folder_accepts_concurrent_same_file_hardlink_race(tmp_path, monkeypatch):
    video = tmp_path / "Film.2024.1080p.WEB-DL-GRP.mkv"
    video.write_bytes(b"film")
    real_link = os.link
    symlink_calls = []

    def racing_link(src, dst):
        real_link(src, dst)
        raise FileExistsError(dst)

    def unexpected_symlink(self, target):
        symlink_calls.append((self, target))
        raise AssertionError("symlink fallback must not run after same-file FileExistsError")

    monkeypatch.setattr(os, "link", racing_link)
    monkeypatch.setattr(Path, "symlink_to", unexpected_symlink)

    linked = link_into_folder(video, video.stem)

    assert linked == tmp_path / video.stem / video.name
    assert linked.samefile(video)
    assert symlink_calls == []


def test_link_into_folder_rejects_concurrent_different_file_hardlink_race(tmp_path, monkeypatch):
    video = tmp_path / "Film.2024.1080p.WEB-DL-GRP.mkv"
    video.write_bytes(b"film")

    def racing_link(_src, dst):
        Path(dst).write_bytes(b"different content")
        raise FileExistsError(dst)

    monkeypatch.setattr(os, "link", racing_link)

    with pytest.raises(FileExistsError, match="already exists and is a different file"):
        link_into_folder(video, video.stem)


@pytest.mark.parametrize("same_file", [True, False])
def test_link_into_folder_handles_concurrent_symlink_race(tmp_path, monkeypatch, same_file):
    video = tmp_path / "Film.2024.1080p.WEB-DL-GRP.mkv"
    video.write_bytes(b"film")
    real_link = os.link

    def refuse_hardlink(*_args):
        raise OSError("cross-device link")

    def racing_symlink(self, _target):
        if same_file:
            real_link(video, self)
        else:
            self.write_bytes(b"different content")
        raise FileExistsError(str(self))

    monkeypatch.setattr(os, "link", refuse_hardlink)
    monkeypatch.setattr(Path, "symlink_to", racing_symlink)

    if same_file:
        linked = link_into_folder(video, video.stem)
        assert linked == tmp_path / video.stem / video.name
        assert linked.samefile(video)
    else:
        with pytest.raises(FileExistsError, match="already exists and is a different file"):
            link_into_folder(video, video.stem)
