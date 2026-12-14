"""Radar projection tests."""

import base64
from io import BytesIO
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
from aiohttp import ClientSession
from homeassistant.util import dt as dt_util
from PIL import Image

from custom_components.wetteronline.camera import RadarRenderer, _animation_steps, _step_time, _tile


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


def test_radar_tiles_are_zoom7_tiles_around_location() -> None:
    # Nuremberg sits in zoom-7 tile (67, 43).
    renderer = RadarRenderer(None, 49.444, 11.09)  # type: ignore[arg-type]
    assert (67, 43) in renderer._radar_tiles
    assert len(set(renderer._radar_tiles)) == len(renderer._radar_tiles)


async def test_radar_layer_requests_sprite_quadrant() -> None:
    renderer = RadarRenderer(None, 49.444, 11.09)  # type: ignore[arg-type]
    seen: list[str] = []

    class _Response:
        async def __aenter__(self) -> _Response:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        async def read(self) -> bytes:
            return b"x"

    class _Session:
        def get(self, url: str, **kwargs: object) -> _Response:
            seen.append(url)
            return _Response()

    renderer.session = _Session()  # type: ignore[assignment]
    layer = {"ptypPath": "p/", "path": "rain", "timePath": ["2026", "12"]}
    step = {"id": "t", "layers": {"europe": {"rain": layer}, "global": {"rain": layer}}}
    await renderer._radar_layer(step, 67, 43)
    tiles = parse_qs(urlparse(seen[0]).query)["tiles"][0]
    descriptor = base64.b64decode(tiles).decode()
    assert descriptor.startswith("r|2;;1;1;false|")
    assert "/ZL7/522/sprite/66_42.png" in descriptor


async def test_radar_tiles_are_placed_at_their_position() -> None:
    async with ClientSession() as session:
        renderer = RadarRenderer(session, 49.444, 11.09)
        # Only zoom-7 tile (68, 43), east of Nuremberg, carries rain. Its west edge,
        # zoom-8 pixel 68 * 512, lies 15 px east of the city at this longitude.
        layers = [_png("#ff0000") if tile == (68, 43) else b"" for tile in renderer._radar_tiles]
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
    assert image.info["duration"] == 2500


def test_step_time_is_local_clock_time() -> None:
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("Europe/Berlin"))
    try:
        assert _step_time("20261214-1335-1") == "14:35"
        assert _step_time("20260712-2350-1") == "01:50"
    finally:
        dt_util.set_default_time_zone(previous)
    assert _step_time("not-a-time") == "not-a-time"


def test_animation_starts_one_hour_before_current_step() -> None:
    ids = [f"20261214-{h:02d}{m:02d}-1" for h in range(11, 15) for m in (0, 15, 30, 45)]
    metadata = {"defaultIndex": ids.index("20261214-1330-1"), "timesteps": [{"id": i} for i in ids]}
    steps = _animation_steps(metadata)
    assert steps[0]["id"] == "20261214-1230-1"
    assert "20261214-1330-1" in [step["id"] for step in steps]
