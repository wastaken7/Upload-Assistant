import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import web_ui.config_store as config_store

ROOT = Path(__file__).resolve().parents[1]


def _keys(section: Mapping[str, Any]) -> Iterator[str]:
    for key, value in section.items():
        yield str(key)
        if isinstance(value, Mapping):
            yield from _keys(value)


def test_search_keywords_only_reference_existing_settings() -> None:
    source = (ROOT / "web_ui/static/js/config_search.js").read_text(encoding="utf-8")
    block = re.search(r"const SETTING_KEYWORDS = \{\n(.*?)\n  \};", source, re.DOTALL)
    assert block is not None
    keyword_keys = re.findall(r'^    "?(\w+)"?: \[', block.group(1), re.MULTILINE)
    assert keyword_keys

    example = config_store._load_config_from_file(ROOT / "data/example_config.py")
    assert example
    comments, subsections = config_store._extract_example_metadata(ROOT / "data/example_config.py")
    webui_defaults = config_store._prepare_default_webui_section(example["DEFAULT"], comments, subsections)
    known = {*_keys(example), *webui_defaults}

    assert sorted(set(keyword_keys) - known) == []
