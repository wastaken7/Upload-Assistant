# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import base64
from pathlib import Path
from typing import Any

from deluge_client import DelugeRPCClient
from torf import Torrent

from src.console import logger
from src.torrent_clients.path_utils import map_save_path
from src.torrent_folder import wrapped_release_file


class DelugeClientMixin:
    def deluge(self, path: str, torrent_path: str, torrent: Torrent, local_path: str, remote_path: str, client: dict[str, Any], filelist: list[str] | None = None) -> None:
        deluge_client: Any = DelugeRPCClient(client["deluge_url"], int(client["deluge_port"]), client["deluge_user"], client["deluge_pass"])
        # deluge_client = LocalDelugeRPCClient()
        deluge_client.connect()
        if deluge_client.connected:
            logger.info("Connected to Deluge")
            options: dict[str, Any] = {"seed_mode": True}
            wrapped = wrapped_release_file(torrent, filelist or [])
            if wrapped is not None and wrapped.parent.name == torrent.name:
                path = map_save_path(str(wrapped.parent), local_path, remote_path, trailing_slash=False)
                path = Path(path).parent.as_posix()
            elif wrapped is not None:
                # Seed a loose file in place.
                path = map_save_path(str(wrapped.parent), local_path, remote_path, trailing_slash=False)
                options["mapped_files"] = {0: wrapped.name}
            else:
                # Remote path mount
                path = map_save_path(path, local_path, remote_path, trailing_slash=False)
                path = Path(path).parent.as_posix()
            options["download_location"] = path

            deluge_client.call("core.add_torrent_file", torrent_path, base64.b64encode(torrent.dump()), options)
            logger.debug(f"[cyan]Path: {path}")
        else:
            logger.info("[bold red]Unable to connect to deluge")
