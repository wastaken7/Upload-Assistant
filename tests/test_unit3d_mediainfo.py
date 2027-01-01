# ruff: noqa: S101

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from src.meta import Meta
from src.trackers.UNIT3D import UNIT3D
from src.trackers.UNIT3D.bitporn import BitPorn
from src.trackers.UNIT3D.cinematik import Cinematik
from src.trackers.UNIT3D.hawkeuno import HawkeUno
from src.trackers.UNIT3D.itatorrents import ItaTorrents
from src.trackers.UNIT3D.locadora import Locadora
from src.trackers.UNIT3D.oldtoonsworld import OldToonsWorld

pytestmark = pytest.mark.asyncio
CONFIG = {"DEFAULT": {}, "TRACKERS": {}}
IFO = "General\nComplete name : VTS_02_0.IFO\nDuration : 2 h 6 min\n\nAudio\nLanguage : Italian\n\nText\nLanguage : French"
VOB = "General\nComplete name : VTS_02_1.VOB\nDuration : 24 min 51 s\n"


@pytest.fixture
def release(tmp_path: Path) -> Meta:
    folder = tmp_path / "tmp" / "release"
    folder.mkdir(parents=True)
    (folder / "MEDIAINFO_CLEANPATH.txt").write_text(VOB, encoding="utf-8")
    return Meta(base_dir=str(tmp_path), uuid=folder.name, category="MOVIE", type="DISC", is_disc="DVD", disctype="PAL DVD9")


@pytest.mark.parametrize(
    "disc",
    [
        {"ifo_mi_full": f"\n{IFO}\n ", "ifo_mi": "short"},
        {"ifo_mi": f"  {IFO}\r\n"},
        {"ifo_mi_full": " \t\n", "ifo_mi": IFO},
        {"ifo_mi_full": "Folder name : /srv/Example/VIDEO_TS\n", "ifo_mi": IFO},
        {"ifo_mi_full": {}, "ifo_mi": IFO},
    ],
)
async def test_dvd_uses_first_nonblank_ifo_without_an_export(tmp_path, disc):
    meta = Meta(base_dir=str(tmp_path), uuid="no-export", is_disc="DVD", discs=[{**disc, "vob_mi": VOB}])
    assert await UNIT3D(CONFIG, "UNIT3D").get_mediainfo(meta) == {"mediainfo": IFO}


async def test_dvd_joins_only_usable_ifos_in_disc_order(release):
    release.discs = [
        None,
        {"ifo_mi": "  Disc one\n\n"},
        "invalid",
        {"ifo_mi_full": "\t", "ifo_mi": None, "vob_mi": VOB},
        {},
        {"ifo_mi_full": "\nDisc two ", "ifo_mi": "short"},
        {"ifo_mi_full": "", "ifo_mi": "Disc three"},
    ]
    assert await UNIT3D(CONFIG, "UNIT3D").get_mediainfo(release) == {"mediainfo": "Disc one\n\nDisc two\n\nDisc three"}


@pytest.mark.parametrize("discs", [None, [], [{}, None, {"ifo_mi": "  ", "ifo_mi_full": "\r\n", "vob_mi": "unusable"}]])
async def test_dvd_falls_back_to_cleanpath_without_usable_ifos(release, discs):
    release.discs = discs
    assert await UNIT3D(CONFIG, "UNIT3D").get_mediainfo(release) == {"mediainfo": VOB}


@pytest.mark.parametrize("category, audiobook", [("MOVIE", False), ("BOOK", True)])
async def test_file_uses_cleanpath_even_with_stale_disc_metadata(release, category, audiobook):
    release.category = category
    release.audiobook = audiobook
    release.is_disc = ""
    release.discs = [{"ifo_mi_full": IFO}]
    assert await UNIT3D(CONFIG, "UNIT3D").get_mediainfo(release) == {"mediainfo": VOB}


@pytest.mark.parametrize("overrides", [{"bdinfo": {"title": "Example"}}, {"category": "GAME"}, {"category": "BOOK"}])
async def test_excluded_uploads_skip_both_ifo_and_export(release, overrides):
    release.discs = [{"ifo_mi": IFO}]
    release.update(overrides)
    assert await UNIT3D(CONFIG, "UNIT3D").get_mediainfo(release) == {"mediainfo": ""}


@pytest.mark.parametrize("tracker_cls", [ItaTorrents, OldToonsWorld, Cinematik, BitPorn, Locadora])
async def test_upload_form_uses_ifo_instead_of_stale_vob_export(release, tracker_cls):
    tracker = tracker_cls(CONFIG)
    tracker.get_description = AsyncMock(return_value={"description": "Example"})
    tracker.get_name = AsyncMock(return_value={"name": "Example"})
    release.discs = [{"ifo_mi_full": IFO, "vob_mi": VOB}]
    assert (await tracker.get_data(release))["mediainfo"] == IFO
    assert "mediainfo" not in await tracker.get_data(release, preview=True)


async def test_locadora_preserves_bdmv_and_regular_file_handling(release):
    tracker = Locadora(CONFIG)
    tracker.common.get_bdmv_mediainfo = AsyncMock(return_value="BDMV report")
    release.is_disc = "BDMV"
    release.bdinfo = {"title": "Example"}
    assert await tracker.get_mediainfo(release) == {"mediainfo": "BDMV report"}
    tracker.common.get_bdmv_mediainfo.assert_awaited_once_with(release, remove=["File size", "Overall bit rate"], char_limit=20000)
    release.is_disc = ""
    release.bdinfo = {}
    assert await tracker.get_mediainfo(release) == {"mediainfo": VOB}


@pytest.mark.parametrize("is_disc", ["DVD", "BDMV", ""])
async def test_hawkeuno_attaches_the_correct_report(release, is_disc):
    tracker = HawkeUno(CONFIG)
    tracker.common.create_torrent_for_upload = AsyncMock()
    folder = Path(release.base_dir) / "tmp" / release.uuid
    (folder / "[HAWKEUNO].torrent").write_bytes(b"torrent")
    (folder / "[HAWKEUNO]DESCRIPTION.txt").write_bytes(b"description")
    (folder / "BD_SUMMARY_00.txt").write_bytes(b"BDInfo")
    release.manual_name = "Example"
    release.is_disc = is_disc
    release.discs = [{"ifo_mi": IFO}, {"ifo_mi_full": "Disc deux · français"}]
    files = await tracker.get_files(release)
    if is_disc == "BDMV":
        assert files["bdinfo"] == ("bdinfo.txt", b"BDInfo", "text/plain")
        assert "mediainfo" not in files
    else:
        expected = f"{IFO}\n\nDisc deux · français".encode() if is_disc == "DVD" else (folder / "MEDIAINFO_CLEANPATH.txt").read_bytes()
        assert files["mediainfo"] == ("mediainfo.txt", expected, "text/plain")


@pytest.mark.parametrize("directory", ["/srv/Example/VIDEO_TS/", "C:\\Private\\VIDEO_TS\\", "C:/Private\\VIDEO_TS/", "\\\\?\\UNC\\host\\share\\VIDEO_TS\\"])
async def test_cached_dvd_reports_hide_local_paths(release, directory):
    cached = IFO.replace("VTS_", directory + "VTS_").replace("Duration", f"Folder name : {directory.rstrip('/\\')}\nDuration")
    release.discs = [{"ifo_mi_full": cached}]
    assert await UNIT3D(CONFIG, "UNIT3D").get_mediainfo(release) == {"mediainfo": IFO}


async def test_dvd_fallback_hides_local_paths(release):
    export = Path(release.base_dir) / "tmp" / release.uuid / "MEDIAINFO_CLEANPATH.txt"
    export.write_text(VOB.replace("VTS_", "C:/Private\\VIDEO_TS/VTS_"), encoding="utf-8")
    assert await UNIT3D(CONFIG, "UNIT3D").get_mediainfo(release) == {"mediainfo": VOB}
