# ruff: noqa: S101
"""Single-pass release inventory and artwork/metadata overlap in prep."""

import asyncio
import os
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src import prep as prep_module
from src import prep_helpers, release_inventory
from src.audio_classifier import detect_audio_category
from src.get_disc import DiscInfoManager
from src.meta import Meta
from src.prep import Prep
from src.prep_helpers import detect_disc_and_category, is_xxx_video_release, process_media_files
from src.release_inventory import InventoryCache, ReleaseInventory
from src.video import VideoManager

_TREE = {
    "Movie.2020.1080p.BluRay.x264-GRP.mkv": b"main",
    "Movie.2020.1080p.BluRay.x264-GRP.nfo": b"nfo",
    "Movie.2020.1080p.BluRay.x264-GRP.srt": b"sub",
    "Subs/English.srt": b"sub",
    "Subs/Forced/English.Forced.ass": b"sub",
    "Sample/Movie.sample.mkv": b"sample",
    "Extras/Featurette.mkv": b"extra",
    "Extras/Deeper/Interview.MP4": b"extra",
    "._Extras/Hidden.mkv": b"sidecar",
    "._Movie.2020.1080p.BluRay.x264-GRP.mkv": b"sidecar",
    "Screens/shot.png": b"png",
    "Empty/.keep": b"",
}


def _make_release(root: Path, tree: dict[str, bytes] = _TREE) -> Path:
    for relative, payload in tree.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    (root / "EmptyDir").mkdir()
    (root / "directory.mkv").mkdir()  # a folder with a video suffix is not a file
    return root


def _try_symlink(link: Path, target: Path, *, target_is_directory: bool) -> bool:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError, NotImplementedError:
        return False
    return True


@pytest.fixture
def release(tmp_path: Path) -> Path:
    root = _make_release(tmp_path / "Movie.2020.1080p.BluRay.x264-GRP")
    outside = tmp_path / "Library"
    outside.mkdir()
    (outside / "Other.Movie.mkv").write_bytes(b"other")
    # Directory symlinks are listed but never followed; a dangling link is a non-file entry.
    _try_symlink(root / "LinkedLibrary", outside, target_is_directory=True)
    _try_symlink(root / "dangling.mkv", tmp_path / "missing.mkv", target_is_directory=False)
    return root


def test_replayed_walk_matches_os_walk(release: Path) -> None:
    inventory = ReleaseInventory.scan(release)

    assert list(inventory.walk(str(release))) == list(os.walk(str(release)))
    assert list(inventory.walk(release)) == list(os.walk(release))
    assert list(inventory.walk(str(release), regular_only=True)) == [
        (dirpath, dirnames, [name for name in filenames if (Path(dirpath) / name).is_file()]) for dirpath, dirnames, filenames in os.walk(str(release))
    ]
    assert inventory.regular_files(release) == [p.name for p in release.iterdir() if p.is_file()]


def test_replayed_walk_honours_in_place_pruning(release: Path) -> None:
    def pruned(walker: Any) -> list[tuple[str, list[str], list[str]]]:
        seen = []
        for dirpath, dirnames, filenames in walker:
            dirnames[:] = [d for d in dirnames if not d.startswith("._") and d.lower() not in ("sample", "samples")]
            seen.append((dirpath, list(dirnames), filenames))
        return seen

    assert pruned(ReleaseInventory.scan(release).walk(str(release))) == pruned(os.walk(str(release)))


def test_unreadable_directories_are_skipped_or_reported_like_os_walk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _make_release(tmp_path / "Pack")
    blocked = os.path.join(str(root), "Extras")
    real_scandir = os.scandir

    def scandir(path: Any = ".") -> Any:
        if os.fspath(path) == blocked:
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    inventory = ReleaseInventory.scan(str(root))

    assert list(inventory.walk(str(root))) == list(os.walk(str(root)))
    live_errors: list[OSError] = []
    replay_errors: list[OSError] = []
    list(os.walk(str(root), onerror=live_errors.append))
    list(inventory.walk(str(root), onerror=replay_errors.append))
    assert [(type(e), e.errno, e.filename) for e in replay_errors] == [(type(e), e.errno, e.filename) for e in live_errors]

    with pytest.raises(FileNotFoundError):
        ReleaseInventory.scan(str(tmp_path / "missing")).regular_files(str(tmp_path / "missing"))


def test_cache_is_only_used_inside_an_active_block(release: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scans = Counter[str]()
    real_scan = ReleaseInventory.scan.__func__  # type: ignore[attr-defined]

    def counting_scan(cls: type[ReleaseInventory], top: Any) -> ReleaseInventory:
        scans[os.fspath(top)] += 1
        return real_scan(cls, top)

    monkeypatch.setattr(ReleaseInventory, "scan", classmethod(counting_scan))
    assert release_inventory.cached_regular_files(release) is None
    list(release_inventory.walk(release))
    assert not scans

    cache = InventoryCache()
    with cache.activate():
        list(release_inventory.walk(str(release)))
        list(release_inventory.walk(release.resolve()))
    with cache.activate():
        assert release_inventory.has_regular_file(release, {".mkv"})
    assert sum(scans.values()) == 1
    assert release_inventory.cached_regular_files(release) is None


class _ScandirCounter:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = Counter[str]()
        real_scandir = os.scandir

        def scandir(path: Any = ".") -> Any:
            self.calls[os.path.normcase(os.path.realpath(os.fspath(path)))] += 1
            return real_scandir(path)

        monkeypatch.setattr(os, "scandir", scandir)


async def _discover(meta: Meta) -> tuple[Any, ...]:
    """Run the prep stages that inspect the release tree, stopping before scene lookups."""

    async def stop_at_scene(*_args: Any) -> Any:
        raise RuntimeError("stop after discovery")

    prep = SimpleNamespace(disc_info_manager=DiscInfoManager({}), scene_manager=SimpleNamespace(is_scene=stop_at_scene))
    videoloc, bdinfo = await detect_disc_and_category(prep, meta)
    audio = await detect_audio_category(meta, str(meta.path))
    xxx = await asyncio.to_thread(is_xxx_video_release, str(meta.path))
    with pytest.raises(RuntimeError, match="stop after discovery"):
        await process_media_files(prep, meta, videoloc, bdinfo)
    return (meta.is_disc, meta.category, meta.audiobook, list(meta.filelist or []), list(meta.subtitle_files), audio.category, xxx)


@pytest.mark.parametrize("name", ["Movie.2020.1080p.BluRay.x264-GRP", "Studio.XXX.2020.Pack"])
def test_prep_discovery_lists_each_directory_once_with_identical_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    root = _make_release(tmp_path / name)

    baseline_counter = _ScandirCounter(monkeypatch)
    baseline = asyncio.run(_discover(Meta(path=str(root), isdir=True)))
    assert max(baseline_counter.calls.values()) > 1  # the old path walks the root repeatedly

    counter = _ScandirCounter(monkeypatch)

    async def with_inventory() -> tuple[Any, ...]:
        cache = InventoryCache()
        meta = Meta(path=str(root), isdir=True)
        with cache.activate():
            return await _discover(meta)

    assert asyncio.run(with_inventory()) == baseline
    assert baseline[3], "the synthetic release should yield videos"
    assert baseline[4], "the synthetic release should yield subtitles"
    walked = {key for key in counter.calls if key.startswith(os.path.normcase(os.path.realpath(root)))}
    assert walked
    assert all(counter.calls[key] == 1 for key in walked), counter.calls


def test_get_video_matches_without_and_with_inventory(release: Path) -> None:
    manager = VideoManager()

    async def run(recursive: bool) -> tuple[tuple[str, list[str]], tuple[str, list[str]]]:
        plain = await manager.get_video(str(release), recursive=recursive)
        with InventoryCache().activate():
            cached = await manager.get_video(str(release), recursive=recursive)
        return plain, cached

    for recursive in (False, True):
        plain, cached = asyncio.run(run(recursive))
        assert cached == plain


def test_disc_detection_matches_without_and_with_inventory(tmp_path: Path) -> None:
    root = tmp_path / "Movie.2020.NTSC.DVD9"
    for disc in ("Disc 2", "Disc 1"):
        (root / disc / "VIDEO_TS").mkdir(parents=True)
        (root / disc / "VIDEO_TS" / "VTS_01_1.VOB").write_bytes(b"vob")
    manager = DiscInfoManager({})

    async def fake_dvdinfo(discs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return discs

    manager._parser.get_dvdinfo = fake_dvdinfo  # type: ignore[method-assign]

    async def run() -> tuple[Any, Any]:
        plain = await manager.get_disc(Meta(path=str(root)))
        with InventoryCache().activate():
            cached = await manager.get_disc(Meta(path=str(root)))
        return plain, cached

    plain, cached = asyncio.run(run())
    assert cached == plain
    assert plain[0] == "DVD"
    assert [disc["name"] for disc in plain[3]] == ["Disc 1", "Disc 2"]


# --- prepare_artwork overlapping finalize_metadata ---------------------------------


class _InFlight:
    def __init__(self) -> None:
        self.current = 0
        self.peak = 0
        self.order: list[str] = []

    async def run(self, label: str, delay: float) -> None:
        self.current += 1
        self.peak = max(self.peak, self.current)
        self.order.append(f"{label}:start")
        try:
            await asyncio.sleep(delay)
        finally:
            self.current -= 1
            self.order.append(f"{label}:end")


def _prep(config: dict[str, Any] | None = None) -> Prep:
    prep = Prep.__new__(Prep)
    prep.config = config or {"DEFAULT": {}}
    return prep


def _install_fakes(monkeypatch: pytest.MonkeyPatch, tracker: _InFlight, *, finalize_effect: Any = None) -> list[tuple[Any, ...]]:
    artwork_inputs: list[tuple[Any, ...]] = []

    async def finalize(_prep: Any, meta: Meta, *_args: Any) -> None:
        await tracker.run("finalize", 0.05)
        meta.aka = "AKA Finalized"
        meta.tvdb_id = 1234
        if finalize_effect is not None:
            finalize_effect(meta)

    async def artwork(meta: Meta) -> None:
        artwork_inputs.append((meta.explicit_poster, meta.category))
        await tracker.run("artwork", 0.05)
        meta.artwork_path = f"/tmp/{meta.uuid}/POSTER.png"

    monkeypatch.setattr(prep_helpers, "finalize_metadata", finalize)
    monkeypatch.setattr(prep_module, "prepare_artwork", artwork)
    return artwork_inputs


def _finalize(prep: Prep, meta: Meta) -> None:
    asyncio.run(prep._finalize_metadata_and_artwork(meta, "video.mkv", {}, None, "Movie", "Movie.mkv", "video.mkv"))


def _observable(meta: Meta) -> tuple[Any, ...]:
    return (meta.aka, meta.tvdb_id, meta.artwork_path, meta.artwork_url, meta.explicit_poster)


def test_artwork_overlaps_finalize_and_keeps_identical_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    concurrent = _InFlight()
    _install_fakes(monkeypatch, concurrent)
    meta = Meta(uuid="release", category="MOVIE", artwork_url="https://image.example/poster.jpg")
    _finalize(_prep(), meta)
    assert concurrent.peak == 2

    sequential = _InFlight()
    _install_fakes(monkeypatch, sequential)
    expected = Meta(uuid="release", category="MOVIE", artwork_url="https://image.example/poster.jpg")
    _finalize(_prep({"DEFAULT": {"user_overrides": True}}), expected)
    assert sequential.peak == 1
    assert sequential.order == ["finalize:start", "finalize:end", "artwork:start", "artwork:end"]

    assert _observable(meta) == _observable(expected)


def test_user_overrides_keep_the_sequential_order_unless_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = _InFlight()
    _install_fakes(monkeypatch, tracker)
    _finalize(_prep({"DEFAULT": {"user_overrides": True}}), Meta(uuid="r", no_override=True))
    assert tracker.peak == 2


def test_artwork_is_redone_when_its_inputs_change_during_finalize(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = _InFlight()

    def set_poster(meta: Meta) -> None:
        meta.explicit_poster = "/posters/override.png"

    calls = _install_fakes(monkeypatch, tracker, finalize_effect=set_poster)
    _finalize(_prep(), Meta(uuid="r", category="MOVIE"))
    assert calls == [("", "MOVIE"), ("/posters/override.png", "MOVIE")]


def test_finalize_failure_cancels_the_artwork_download(monkeypatch: pytest.MonkeyPatch) -> None:
    cancelled = asyncio.Event()

    async def finalize(*_args: Any) -> None:
        await asyncio.sleep(0.01)
        raise SystemExit(1)

    async def artwork(_meta: Meta) -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(prep_helpers, "finalize_metadata", finalize)
    monkeypatch.setattr(prep_module, "prepare_artwork", artwork)

    with pytest.raises(SystemExit):
        _finalize(_prep(), Meta(uuid="r"))
    assert cancelled.is_set()
