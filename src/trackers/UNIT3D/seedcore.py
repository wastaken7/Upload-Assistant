# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
from typing import Any, ClassVar, cast

from src.meta import Meta
from src.trackers.naming import add_incomplete_pack_marker
from src.trackers.UNIT3D import UNIT3D, ParamsList

_ROMANIAN = re.compile(r"(?:ro|ron|rum|romanian|română|romana)(?:[-_]ro)?(?:$|[\s(])", re.IGNORECASE)
# "DD+ 5.1" -> "DD+5.1", as the site's release names write audio.
_AUDIO_CHANNELS = re.compile(r"\b(DD\+|DDP|DD|EAC3|AC3|AAC|FLAC|LPCM|PCM|Opus|MP3) (\d\.\d)\b")
_SD_RESOLUTIONS = frozenset({"576p", "576i", "540p", "540i", "480p", "480i"})


def _is_romanian(labels: list[Any]) -> bool:
    return any(_ROMANIAN.match(part.strip()) for label in labels if isinstance(label, str) for part in re.split(r"[,;]", label))


class SeedCore(UNIT3D):
    """SeedCore (SC): a Romanian UNIT3D tracker whose types split each quality into plain and RO."""

    tracker = "SEEDCORE"
    display_name = "SeedCore"
    base_url = "https://seedcore.net"
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    tracker_urls = ("seedcore.net",)
    supported_categories = ("MOVIE", "TV")
    banned_groups = (
        "0neshot", "1337x", "1XBET", "24xHD", "300MB", "300MB Movies", "41RGB", "AceAres", "AFG", "AhmadDev", "Anime.Chap",
        "Anime.Land", "Anime.Time", "AnimeDynastyEN", "AnimeKuro", "AnimeRG", "Animesubs", "AnimeTR", "Anitsu", "AniVoid",
        "AnoZu", "AppleTor", "ArataEnc", "AROMA", "AZAZE", "BakedFish", "BARC0DE", "BAUCKLEY", "beAst", "BEN.THE.MEN",
        "BlackLuster", "Bolly4u", "BONE", "bonkai77", "BRiNK", "C1NEM4", "CameEsp", "Cat66", "CDDHD", "CHD", "Cinemaluxe",
        "CLEANUP", "Cleo", "CMRG", "COLLECTiVE", "Commie", "CREATiVE24", "CrEwSaDe", "CTFOH", "DaddySubs", "DARKFLiX",
        "DBArabic", "DeadFish", "DepraveD", "DKB", "DsunS", "EliteMovieRG", "EMBER", "Emmid", "Erai-raws", "ETRG", "ETTV",
        "EuReKA", "EVO", "ExREN", "ExtraTorrentRG", "EZTV", "FaNGDiNG0", "Feranki1980", "FGT", "Filmyzilla", "FunArts",
        "GalaxyRG", "GalaxyTV", "Ganool", "GERMini", "GHOSTS", "GPTHD", "Hakata.Ramen", "Hall_of_C", "Hatsuyuki", "HAV1T",
        "HDHUB4U", "HDTime", "HDWinG", "HENiL", "HiQVE", "Hitoku", "HollowRoxas", "HorribleSubs", "IceBane", "ICEBLUE",
        "iNTENSO", "ION10", "iPlanet", "iPUNISHER", "JacobSwaggedUp", "jennaortega", "jennaortegaUHD", "Judas", "Kallango",
        "Kanjouteki", "KatmovieHD", "KEKMASTERS", "KiNGDOM", "Kirion", "Kuttymovies", "L0SERNIGHT", "Liber8", "LiGaS",
        "LoliHouse", "Luvmichelle", "MagicStar", "mal.lu.zen", "MarkII", "MeGusta", "Metaljerk", "MiniFreeza", "MiniHD",
        "MiniMTBB", "MinisCuba", "MiniTheatre", "MkvCage", "MkvCinemas", "Modders.Bay", "Moozzi2", "MovieRulz", "mSD",
        "MTeam", "MySiLU", "NemDiggers", "neoHEVC", "NhaNc3", "nikt0", "nItRo", "Nokou", "NoobSubs", "Nyanpasu",
        "Ohys-Raws", "OldCastle", "Pahe", "Pahe.in", "PATOMiEL", "phazer11", "Plex.Friendly", "PnPSubs", "Polarwindz",
        "PRODJi", "PSA", "PSArips", "PuyaSubs", "QxR", "Rando235", "RARBG", "RARBG.COM", "RARTV", "RBG", "READ.NOTE",
        "ReinForce", "RiffTrax", "RightShiftBy2", "Rip.Time", "RMTeam", "RMTeamX", "RU4HD", "RZeroX", "Samir755",
        "SanKyuu", "SANTi", "SasukeducK", "sekkusu&ok", "ShAaNiG", "ShieldBearer", "shincaps", "Silence", "SkymoviesHD",
        "Sokudo", "SpaceFish", "SPHD", "SPWEB", "StrayGods", "STUTTERSHIT", "SubsPlease", "Suki.Desu", "SWTYBLZ", "SyncUP",
        "Taengoo", "Tamilmv", "TamilRockers", "TARTAR", "TeamTurquoize", "TeeWee", "TEKNO3D", "Tenrai.Sensei", "TERMiNAL",
        "TGx", "Tigole", "ToonsHub", "TorrentGalaxy", "Tsundere-Raws", "UNBIASED", "UTR", "Valenciano", "Vegamovies",
        "VIDEOHOLE", "VipapkStudios", "VISIONPLUSHDR", "VISIONPLUSHDR1000", "VXT", "Vyndros", "Wardevil", "WiKi",
        "Will1869", "worldmkv", "WtF.Anime", "Yabai_Desu_NeRandomRemux", "YakuboEncodes", "YIFY", "youshikibi", "YTS",
        "YuiSubs", "Zero00",
    )  # fmt: skip

    # Each pair is (plain, RO). RO is for releases with Romanian audio or subtitles.
    movie_type_ids: ClassVar[dict[str, tuple[str, str]]] = {
        "SD": ("10", "11"),
        "HD": ("12", "13"),
        "DVD": ("14", "15"),
        "BLURAY": ("16", "17"),
        "4K": ("20", "19"),
    }
    tv_type_ids: ClassVar[dict[str, tuple[str, str]]] = {
        "PACK": ("21", "22"),
        "SD": ("23", "24"),
        "HD": ("25", "26"),
    }
    romanian_production_type_ids: ClassVar[dict[str, str]] = {"MOVIE": "18", "TV": "27"}
    type_choices: ClassVar[tuple[tuple[str, str], ...]] = (
        ("9", "Movie Packs"),
        ("10", "SD"),
        ("11", "SD-RO"),
        ("12", "HD"),
        ("13", "HD-RO"),
        ("14", "DVD"),
        ("15", "DVD-RO"),
        ("16", "BluRay"),
        ("17", "BluRay-RO"),
        ("18", "MADE IN ROMANIA"),
        ("19", "4K-RO(2160p)"),
        ("20", "4K(2160p)"),
        ("21", "TV Packs"),
        ("22", "TV Packs RO"),
        ("23", "Episodes TV (SD)"),
        ("24", "Episodes TV RO (SD)"),
        ("25", "Episodes HDTV"),
        ("26", "Episodes HDTV RO"),
        ("27", "TV FROM ROMANIA"),
    )

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config, tracker_name=self.tracker)

    @staticmethod
    def _romanian_production(meta: Meta) -> bool:
        return "RO" in meta.origin_country

    @staticmethod
    def _track_languages(meta: Meta, kind: str) -> list[Any]:
        """Languages of the audio (kind "Audio") or subtitle ("Text") tracks, commentary left out."""
        labels: list[Any] = []
        detected = meta.audio_languages if kind == "Audio" else meta.subtitle_languages
        labels.extend([detected] if isinstance(detected, str) else detected or [])
        if kind == "Text" and meta.hardcoded_subs_language:
            labels.append(meta.hardcoded_subs_language)
        if meta.is_disc == "BDMV":
            if kind == "Text":
                return [*labels, *cast(list[Any], meta.bdinfo.get("subtitles") or [])]
            audio = [cast(dict[str, Any], track) for track in cast(list[Any], meta.bdinfo.get("audio") or []) if isinstance(track, dict)]
            return [*labels, *(track.get("language") for track in audio if not track.get("is_commentary"))]
        media = cast(dict[str, Any], meta.mediainfo.get("media") or {})
        tracks = [cast(dict[str, Any], track) for track in cast(list[Any], media.get("track") or []) if isinstance(track, dict)]
        labels.extend(track.get("Language") for track in tracks if track.get("@type") == kind and "commentary" not in str(track.get("Title", "")).casefold())
        return labels

    def _has_romanian_audio(self, meta: Meta) -> bool:
        return _is_romanian(self._track_languages(meta, "Audio"))

    def _is_ro_release(self, meta: Meta) -> bool:
        return self._has_romanian_audio(meta) or _is_romanian(self._track_languages(meta, "Text"))

    async def get_type_id(self, meta: Meta, type: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        if mapping_only:
            return {label: value for value, label in self.type_choices}
        if reverse:
            return dict(self.type_choices)

        if type:
            return {"type_id": {label: value for value, label in self.type_choices}.get(type, "0")}
        if meta.category not in self.romanian_production_type_ids:
            return {"type_id": "0"}
        if self._romanian_production(meta):
            return {"type_id": self.romanian_production_type_ids[meta.category]}

        sd = meta.sd or meta.resolution in _SD_RESOLUTIONS
        if meta.category == "TV":
            key = "PACK" if meta.tv_pack else "SD" if sd else "HD"
            plain, ro = self.tv_type_ids[key]
        else:
            if meta.is_disc in {"BDMV", "HDDVD"}:
                key = "BLURAY"
            elif meta.is_disc == "DVD":
                key = "DVD"
            elif meta.resolution in {"2160p", "4320p"}:
                key = "4K"
            else:
                key = "SD" if sd else "HD"
            plain, ro = self.movie_type_ids[key]
        return {"type_id": ro if self._is_ro_release(meta) else plain}

    async def get_name(self, meta: Meta) -> dict[str, str]:
        if meta.manual_name is not None:
            return {"name": meta.manual_name.strip()}

        name = _AUDIO_CHANNELS.sub(r"\1\2", add_incomplete_pack_marker(meta.name, meta, self.tracker))
        name = ".".join(name.split())
        # Romanian dubs are marked before the group; Romanian productions are not.
        if self._has_romanian_audio(meta) and not self._romanian_production(meta) and "rodubbed" not in name.casefold():
            tag = ".".join((meta.tag or "").split())
            name = f"{name[: -len(tag)]}.RoDubbed{tag}" if tag and name.endswith(tag) else f"{name}.RoDubbed"
        return {"name": name}

    async def get_search_urls(self, meta: Meta, request_params: ParamsList) -> list[tuple[str, ParamsList, bool]]:
        # The site's types split one slot into plain and RO, so search all of them.
        params = [(key, value) for key, value in request_params if key != "types[]"]
        return await super().get_search_urls(meta, params)
