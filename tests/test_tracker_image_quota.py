# ruff: noqa: S101
"""Only check tracker screenshots that could still be selected."""

import asyncio

import pytest

from src.trackermeta import _collect_valid_images


@pytest.mark.asyncio
async def test_quota_preserves_source_order_with_two_checks_in_flight():
    images = [{"raw_url": f"https://host.invalid/{i}.png"} for i in range(40)]
    started = []
    second_finished = asyncio.Event()

    async def check(image):
        started.append(image)
        if image == images[0]:
            await asyncio.wait_for(second_finished.wait(), timeout=2)
        if image == images[1]:
            second_finished.set()
        return image

    assert await _collect_valid_images(images, 3, check) == images[:3]
    assert started == images[:3]


@pytest.mark.asyncio
@pytest.mark.parametrize(("limit", "checks", "selected"), [(0, 0, []), (1, 2, [1]), (2, 4, [1, 3]), (6, 5, [1, 3, 4])])
async def test_only_rejected_images_require_a_replacement(limit, checks, selected):
    images = [{"raw_url": f"https://host.invalid/{i}.png"} for i in range(5)]
    started = []

    async def check(image):
        started.append(image)
        return None if image in (images[0], images[2]) else image

    assert await _collect_valid_images(images, limit, check) == [images[i] for i in selected]
    assert started == images[:checks]
