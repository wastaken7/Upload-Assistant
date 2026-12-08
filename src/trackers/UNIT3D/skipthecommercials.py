# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
from typing import Any, ClassVar

from src.console import logger
from src.get_desc import DescriptionBuilder
from src.meta import Meta
from src.rehostimages import ImageHostPolicy, RehostImagesManager
from src.trackers.common import Common
from src.trackers.naming import BLU_EDITION_TERMS, VideoNameRules, build_video_name
from src.trackers.UNIT3D import UNIT3D

Config = dict[str, Any]

# STC's guide follows Aither's template, but a foreign-language label sits right before the audio
# ("NF WEB-DL FRENCH DD+ 5.1"), and DVD-sourced releases omit resolution and video codec.
STC_NAME_RULES = VideoNameRules(
    language_slot="before_audio",
    english_dub_only=True,
    edition_terms=BLU_EDITION_TERMS,
    honor_manual_year_on_tv=True,
)


class SkipTheCommercials(UNIT3D):
    """
    SkipTheCommercials (STC) is a Private Torrent Tracker for TV and
    documentary movies.

    Naming guide: https://skipthecommercials.xyz/wikis/3
    Synced with: last updated May 24, 2026.
    """

    # Options of the ID fields, offered in the Web UI preview (the getters ignore mapping_only).
    payload_choices: ClassVar[dict[str, tuple[tuple[str, str], ...]]] = {
        "type_id": (
            ("1", "DISC"),
            ("2", "REMUX"),
            ("3", "ENCODE"),
            ("4", "WEBDL"),
            ("5", "WEBRIP"),
            ("6", "HDTV"),
            ("13", "WEB pack"),
            ("14", "SD WEB pack"),
            ("17", "SD pack"),
            ("18", "HD pack"),
        ),
    }

    tracker = "SKIPTHECOMMERCIALS"
    display_name = "SkipTheCommercials"
    allows_bloated_audio = True
    base_url = "https://skipthecommercials.xyz"
    banned_groups = ("",)
    approved_image_hosts = ("imgbox", "imgbb", "onlyimage", "ptscreens")
    image_host_policy = ImageHostPolicy({"ibb.co": "imgbb", "imgbox.com": "imgbox", "onlyimage.org": "onlyimage", "ptscreens.com": "ptscreens"}, approved_image_hosts)
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    supported_categories = ("TV", "MOVIE")
    tracker_urls = ("https://skipthecommercials.xyz",)

    def __init__(self, config: Config) -> None:
        super().__init__(config, tracker_name="SKIPTHECOMMERCIALS")
        self.config: Config = config
        self.common = Common(config)
        self.rehost_images_manager = RehostImagesManager(config)

    async def get_name(self, meta: Meta) -> dict[str, str]:
        # A manual --name or a type outside the guide falls back to the generic name.
        name = await build_video_name(meta, STC_NAME_RULES, self.tracker)
        return {"name": name} if name else await super().get_name(meta)

    async def get_type_id(
        self,
        meta: Meta,
        type: str | None = None,
        reverse: bool = False,
        mapping_only: bool = False,
    ) -> dict[str, str]:
        _ = (type, reverse, mapping_only)
        type_value = str(meta.type)
        type_id = {"DISC": "1", "REMUX": "2", "WEBDL": "4", "WEBRIP": "5", "HDTV": "6", "ENCODE": "3"}.get(type_value, "0")
        if meta.tv_pack:
            is_web = type_value in ["WEBDL", "WEBRIP"]
            type_id = ("17" if not is_web else "14") if meta.sd else ("18" if not is_web else "13")

        return {"type_id": type_id}

    async def get_additional_checks(self, meta: Meta) -> bool:
        passed = True
        category = str(meta.category).upper()
        combined_genres = meta.combined_genres if isinstance(meta.combined_genres, list) else [genre.strip() for genre in str(meta.combined_genres).split(",") if genre.strip()]
        documentary_metadata = [*(meta.genres or []), *(meta.keywords or []), *combined_genres]
        is_documentary = any(str(value).strip().lower() in {"documentary", "documentaries"} for value in documentary_metadata)

        if category != "TV" and not (category == "MOVIE" and is_documentary):
            logger.info(f"{self.tracker}: [bold red]Only TV and documentary movie uploads are allowed at {self.tracker}.[/bold red]")
            return False

        genres = ", ".join(str(value) for value in [*(meta.keywords or []), *combined_genres])
        adult_keywords = ["xxx", "erotic", "porn", "adult", "orgy", "hentai", "adult animation", "softcore"]
        if any(re.search(rf"(^|,\s*){re.escape(keyword)}(\s*,|$)", genres, re.IGNORECASE) for keyword in adult_keywords):
            logger.info(f"{self.tracker}: [bold red]Porn is not allowed at {self.tracker}.[/bold red]")
            passed = False

        return passed

    async def get_description(self, meta: Meta) -> dict[str, str]:
        return {
            "description": await DescriptionBuilder(self.tracker, self.config).general_description_generator(
                meta,
                mediainfo=False,
                nfo=False,
                approved_image_hosts=self.approved_image_hosts,
                image_host_mapping=self.image_host_policy.url_host_mapping,
            )
        }
