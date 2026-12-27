# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import itertools
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

import aiofiles

from bin.get_bdinfo import BDInfoBinaryManager
from src import release_inventory
from src.binaries import configured_binary
from src.console import logger
from src.discparse import DiscParse
from src.exceptions import UnsupportedSiteCheckError
from src.meta import Meta

Disc = dict[str, Any]


class DiscInfoManager:
    def __init__(self, config: dict[str, Any]) -> None:
        self._parser = DiscParse(config)

    async def get_disc(self, meta: Meta) -> tuple[str, str, Any, list[Disc]]:
        is_disc: str = ""
        base_path = str(meta.path)
        videoloc = base_path
        bdinfo: Any = None
        discs: list[Disc] = []

        for path, directories, _files in sorted(release_inventory.walk(base_path)):
            for each in directories:
                if each.upper() == "BDMV":  # BDMVs
                    is_disc = "BDMV"
                    discs.append({"path": f"{path}/{each}", "name": Path(path).name, "type": "BDMV", "summary": "", "bdinfo": ""})
                elif each == "VIDEO_TS":  # DVDs
                    is_disc = "DVD"
                    discs.append({"path": f"{path}/{each}", "name": Path(path).name, "type": "DVD", "vob_mi": "", "ifo_mi": "", "main_set": [], "size": ""})
                elif each == "HVDVD_TS":
                    is_disc = "HDDVD"
                    discs.append({"path": f"{path}/{each}", "name": Path(path).name, "type": "HDDVD", "evo_mi": "", "largest_evo": ""})

        if is_disc == "BDMV":
            if meta.site_check:
                raise UnsupportedSiteCheckError("BDMV disc checking is not supported in site_check mode, yet.")
            await self._ensure_bdinfo(meta)

            if meta.edit is False:
                discs, bdinfo = await self._parser.get_bdinfo(meta, discs, meta.uuid, meta.base_dir, meta.discs)
            else:
                discs, bdinfo = await self._parser.get_bdinfo(meta, meta.discs, meta.uuid, meta.base_dir, meta.discs)
            if not isinstance(bdinfo, dict):
                raise RuntimeError("BDInfo did not produce a report for this Blu-ray disc. Check the BDInfo messages above, or set bdinfo_path in the config.")
            bdinfo = cast(dict[str, Any], bdinfo)
        elif is_disc == "DVD":
            discs = cast(list[Disc], await cast(Any, self._parser).get_dvdinfo(discs))
        elif is_disc == "HDDVD":
            discs = await self._parser.get_hddvd_info(discs, meta)
            async with aiofiles.open(
                f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/MEDIAINFO.txt",
                "w",
                newline="",
                encoding="utf-8",
            ) as export:
                await export.write(discs[0]["evo_mi"])

        discs = sorted(discs, key=lambda d: d["name"])
        return is_disc, videoloc, bdinfo, discs

    async def _ensure_bdinfo(self, meta: Meta) -> None:
        """Make a BDInfo executable available before scanning a BDMV disc."""
        if configured_binary("bdinfo_path", self._parser.config):
            return
        try:
            await BDInfoBinaryManager.ensure_bdinfo_binary(meta.base_dir)
        except Exception as e:
            if shutil.which("bdinfo"):
                logger.warning(f"Failed to download bdinfo binary ({e}); using the bdinfo found on PATH.", extra={"markup": False})
                return
            logger.error(f"[red]Failed to ensure bdinfo binary: {e}[/red]", extra={"markup": False})
            raise

    async def get_dvd_size(self, discs: Iterable[Disc], manual_dvds: str | None) -> str:
        sizes = [str(each["size"]) for each in discs]
        dvd_sizes: list[str] = []

        grouped_sizes = [list(i) for _j, i in itertools.groupby(sorted(sizes))]
        for each in grouped_sizes:
            if len(each) > 1:
                dvd_sizes.append(f"{len(each)}x{each[0]}")
            else:
                dvd_sizes.append(each[0])

        dvd_sizes.sort()
        compact = " ".join(dvd_sizes)

        if manual_dvds:
            compact = str(manual_dvds)

        return compact
