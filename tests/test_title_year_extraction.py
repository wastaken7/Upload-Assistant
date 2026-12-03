# ruff: noqa: S101
"""Release year detection must not read title years, resolutions or CRCs as the year."""

import pytest

from src.get_name import NameManager
from src.meta import Meta


@pytest.mark.parametrize(
    ("name", "title", "year"),
    [
        ("Neon Harbor 2049 (2017) [1080p]", "Neon Harbor 2049", "2017"),
        ("Copper Falcon 1984 (2020) 2160p", "Copper Falcon 1984", "2020"),
        ("[FakeSubs]_Show_01_(1920x1080_Blu-ray_FLAC)", "[FakeSubs] Show 01", None),
        ("[Grp] Show - 05 [1080p][AB2015CD]", "[Grp] Show - 05 [", None),
        ("The.Glass.Orchard.1999.1080p.BluRay.x264-GRP", "The Glass Orchard", "1999"),
        ("Movie_2020_1080p_WEB", "Movie", "2020"),
        ("Show.Name.2024.S01E01.1080p.WEB", "Show Name", "2024"),
        ("Show.S01E01.2020", "Show", "2020"),
    ],
)
@pytest.mark.asyncio
async def test_extract_title_and_year(name, title, year):
    extracted_title, secondary_title, extracted_year = await NameManager({}).extract_title_and_year(Meta(uuid=name), name)

    assert (extracted_title or "").strip() == title
    assert secondary_title is None
    assert extracted_year == year
