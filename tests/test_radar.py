"""Radar projection tests."""

from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientSession
from PIL import Image

from custom_components.wetteronline.camera import RadarRenderer, _tile


def test_web_mercator_tile() -> None:
    x, y = _tile(52.517, 13.4)
    assert (x, y) == (137, 83)


def _base_map(renderer: RadarRenderer) -> bytes:
    out = BytesIO()
    size = (renderer._cols * 256, renderer._rows * 256)
    Image.new("RGBA", size, "#dce7ed").save(out, "PNG")
    return out.getvalue()


def _png(color: str) -> bytes:
    out = BytesIO()
    Image.new("RGBA", (256, 256), color).save(out, "PNG")
    return out.getvalue()


@pytest.mark.parametrize(
    ("latitude", "longitude"),
    [(52.517, 13.4), (49.444, 11.09), (48.137, 11.575), (53.551, 9.993), (50.0, 8.0)],
)
def test_view_stays_on_canvas(latitude: float, longitude: float) -> None:
    renderer = RadarRenderer(None, latitude, longitude)  # type: ignore[arg-type]
    left, top, right, bottom = renderer._crop
    assert left >= 0 and top >= 0
    assert right <= renderer._cols * 256 and bottom <= renderer._rows * 256
    assert right - left == 768 and bottom - top == 768


def test_radar_sprites_use_even_zl7_names() -> None:
    # Nuremberg sits in ZL7 tile (67, 43); its sprite is named after (66, 42).
    renderer = RadarRenderer(None, 49.444, 11.09)  # type: ignore[arg-type]
    assert (66, 42) in renderer._radar_tiles
    assert all(x % 2 == 0 and y % 2 == 0 for x, y in renderer._radar_tiles)
    assert len(set(renderer._radar_tiles)) == len(renderer._radar_tiles)


async def test_radar_sprites_are_placed_at_their_position() -> None:
    async with ClientSession() as session:
        renderer = RadarRenderer(session, 49.444, 11.09)
        # Only the sprite east of Nuremberg (ZL7 68-69 / 42-43) carries rain. Its west
        # edge, zoom-8 pixel 68 * 512, lies 15 px east of the city at this latitude.
        layers = [_png("#ff0000") if tile == (68, 42) else b"" for tile in renderer._radar_tiles]
        image = renderer._compose_frame(_base_map(renderer), layers, "t")
    assert image.getpixel((384 + 30, 384))[:3] == (255, 0, 0)
    assert image.getpixel((384 - 30, 384))[:3] != (255, 0, 0)


async def test_current_radar_is_centered_and_cached() -> None:
    async with ClientSession() as session:
        renderer = RadarRenderer(session, 52.517, 13.4)
        renderer._metadata = AsyncMock(  # type: ignore[method-assign]
            return_value={"defaultIndex": 0, "timesteps": [{"id": "202607120000"}]}
        )
        renderer._base_map = AsyncMock(return_value=_base_map(renderer))  # type: ignore[method-assign]
        renderer._radar_layers = AsyncMock(  # type: ignore[method-assign]
            return_value=[b""] * len(renderer._radar_tiles)
        )

        first = await renderer.current()
        second = await renderer.current()

    assert first == second
    assert renderer._metadata.await_count == 1
    image = Image.open(BytesIO(first))
    assert image.size == (768, 768)
    assert image.getpixel((384, 384)) == (0, 167, 209)


async def test_animation_skips_unavailable_frames() -> None:
    async with ClientSession() as session:
        renderer = RadarRenderer(session, 52.517, 13.4)
        renderer._metadata = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "defaultIndex": 1,
                "timesteps": [{"id": "old"}, {"id": "now"}, {"id": "future"}],
            }
        )
        renderer._base_map = AsyncMock(return_value=_base_map(renderer))  # type: ignore[method-assign]
        renderer._radar_layers = AsyncMock(  # type: ignore[method-assign]
            side_effect=[
                ValueError("missing"),
                [b""] * len(renderer._radar_tiles),
                ValueError("missing"),
            ]
        )

        animation = await renderer.animation()

    assert animation is not None
    image = Image.open(BytesIO(animation))
    assert image.format == "GIF"
    assert image.n_frames == 1
