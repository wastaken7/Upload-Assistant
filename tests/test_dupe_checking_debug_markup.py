import asyncio
import logging

from rich.console import Console
from rich.logging import RichHandler

from src.console import logger
from src.dupe_checking import DupeChecker
from src.meta import Meta


def test_debug_dupe_output_with_bbcode_does_not_crash_rich_markup():
    # A dupe's description is BBCode: "[/*]" closes no Rich tag and raised MarkupError
    # when --debug printed the pre-filtered dupes through a markup-enabled RichHandler.
    console = Console(record=True, width=200)
    handler = RichHandler(console=console, markup=True)
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        candidate = {
            "name": "Some Release",
            "size": 1,
            "files": ["Some Release.mkv"],
            "description": "[list][*]Disc one[/*][*]Disc two[/*][/list]",
        }
        asyncio.run(DupeChecker({"DEFAULT": {}}).filter_dupes([candidate], Meta(debug=True), "SUIO"))
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)

    assert "[/*]" in console.export_text()  # noqa: S101
