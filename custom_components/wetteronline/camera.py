"""Current and animated WetterOnline radar cameras."""

from __future__ import annotations

import asyncio
import base64
import math
from datetime import UTC, datetime, timedelta
from io import BytesIO
from typing import Any, override
from urllib.parse import urlencode

from aiohttp import ClientError, ClientSession
from homeassistant.components.camera import Camera
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util
from PIL import Image, ImageDraw, ImageFont

from . import WetterOnlineConfigEntry
from .const import ATTRIBUTION
from .coordinator import WeatherOnlineDataUpdateCoordinator

METADATA_URL = "https://tiles.wo-cloud.com/metadata"
COMPOSITE_URL = "https://tiles.wo-cloud.com/composite"
OSM_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_TILE = 256
# WetterOnline stores radar as ZL7 sprites named after even zoom-7 tile numbers; each
# holds 2x2 zoom-7 tiles. The composite endpoint cuts one of them out ("2;;<dx>;<dy>")
# and returns it as 512 px, which is exactly that tile at OSM zoom 8.
RADAR_TILE = 512
VIEW_SIZE = 768
FRAME_MS = 1000
LAST_FRAME_MS = 2500
ANIMATION_HISTORY = timedelta(hours=1)
HEADERS = {
    "User-Agent": "HomeAssistant-WetterOnline/2.0 (+https://github.com/metwork/home-assistant-wetteronline)"
}


def _tile(latitude: float, longitude: float, zoom: int = 8) -> tuple[int, int]:
    lat = math.radians(max(min(latitude, 85.0511), -85.0511))
    n = 2**zoom
    return (
        int((longitude + 180.0) / 360.0 * n),
        int((1.0 - math.asinh(math.tan(lat)) / math.pi) / 2.0 * n),
    )


def _world_pixels(latitude: float, longitude: float, zoom: int = 8) -> tuple[float, float]:
    """Return the Web Mercator pixel position at the given zoom level."""
    lat = math.radians(max(min(latitude, 85.0511), -85.0511))
    size = OSM_TILE * 2**zoom
    return (
        (longitude + 180.0) / 360.0 * size,
        (1.0 - math.asinh(math.tan(lat)) / math.pi) / 2.0 * size,
    )


def _step_datetime(step_id: str) -> datetime | None:
    """Return the UTC time of a radar timestep id such as 20261214-1335-1."""
    try:
        return datetime.strptime(step_id[:13], "%Y%m%d-%H%M").replace(tzinfo=UTC)
    except ValueError:
        return None


def _step_time(step_id: str) -> str:
    """Return a radar timestep id as local HH:MM."""
    moment = _step_datetime(step_id)
    return dt_util.as_local(moment).strftime("%H:%M") if moment else step_id


def _animation_steps(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the timesteps from one hour before the current one onwards."""
    timesteps = metadata["timesteps"]
    index = int(metadata["defaultIndex"])
    current = _step_datetime(str(timesteps[index]["id"]))
    start = max(0, index - 4)
    if current is not None:
        start = index
        for candidate in range(index - 1, -1, -1):
            moment = _step_datetime(str(timesteps[candidate]["id"]))
            if moment is None or moment < current - ANIMATION_HISTORY:
                break
            start = candidate
    return timesteps[start : index + 7]


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError, OSError:
        return ImageFont.load_default()


def _layer_path(layer: dict[str, Any]) -> str:
    return f"{layer['ptypPath']}{layer['path']}/{'/'.join(layer['timePath'])}"


class RadarRenderer:
    """Fetch public radar layers and render them over OpenStreetMap."""

    def __init__(self, session: ClientSession, latitude: float, longitude: float) -> None:
        self.session = session
        self.latitude = latitude
        self.longitude = longitude
        self._base: bytes | None = None
        self._current: tuple[datetime, bytes] | None = None
        self._animation: tuple[datetime, bytes] | None = None
        self._lock = asyncio.Lock()
        world_x, world_y = _world_pixels(latitude, longitude)
        px, py = math.floor(world_x), math.floor(world_y)
        half = VIEW_SIZE // 2
        # The view spans [p - half, p + half) in zoom-8 pixels on both axes. Load exactly
        # the OSM tiles and radar sprites that touch it.
        self._left, self._top = (px - half) // OSM_TILE, (py - half) // OSM_TILE
        self._cols = (px + half - 1) // OSM_TILE - self._left + 1
        self._rows = (py + half - 1) // OSM_TILE - self._top + 1
        tile_xs = range((px - half) // RADAR_TILE, (px + half - 1) // RADAR_TILE + 1)
        tile_ys = range((py - half) // RADAR_TILE, (py + half - 1) // RADAR_TILE + 1)
        self._radar_tiles = [(tx, ty) for ty in tile_ys for tx in tile_xs]
        marker_x = px - self._left * OSM_TILE
        marker_y = py - self._top * OSM_TILE
        self._marker = (marker_x, marker_y)
        self._crop = (marker_x - half, marker_y - half, marker_x + half, marker_y + half)

    async def _metadata(self) -> dict[str, Any]:
        async with self.session.get(
            METADATA_URL,
            params={
                "lg": "wr",
                "newMetadata": "true",
                "period": "periodCurrentLowRes",
                "type": "period",
            },
            headers=HEADERS,
        ) as response:
            response.raise_for_status()
            return await response.json()

    async def _base_map(self) -> bytes:
        if self._base:
            return self._base
        urls = [
            OSM_URL.format(z=8, x=self._left + dx, y=self._top + dy)
            for dy in range(self._rows)
            for dx in range(self._cols)
        ]

        async def fetch(url: str) -> bytes:
            async with self.session.get(url, headers=HEADERS) as response:
                response.raise_for_status()
                return await response.read()

        tiles = await asyncio.gather(*(fetch(url) for url in urls))
        self._base = await asyncio.to_thread(self._compose_base, tiles)
        return self._base

    def _compose_base(self, tiles: list[bytes]) -> bytes:
        canvas = Image.new("RGBA", (self._cols * OSM_TILE, self._rows * OSM_TILE))
        for index, raw in enumerate(tiles):
            image = Image.open(BytesIO(raw)).convert("RGBA")
            canvas.alpha_composite(
                image, ((index % self._cols) * OSM_TILE, (index // self._cols) * OSM_TILE)
            )
        out = BytesIO()
        canvas.save(out, "PNG")
        return out.getvalue()

    async def _radar_layer(self, timestep: dict[str, Any], tile_x: int, tile_y: int) -> bytes:
        x7, y7 = tile_x // 2 * 2, tile_y // 2 * 2
        layers = timestep.get("layers") or {}
        europe = (layers.get("europe") or {}).get("rain")
        global_layer = (layers.get("global") or {}).get("rain")
        if not europe or not global_layer:
            raise ValueError("No WetterOnline radar layer for this timestep")
        descriptor = (
            f"r|2;;{tile_x % 2};{tile_y % 2};false|{_layer_path(europe)}/ZL7/522/sprite/{x7}_{y7}.png;"
            f"{_layer_path(global_layer)}/ZL7/522/border/{x7}_{y7}.png"
        )
        params = {
            "format": "webp",
            "k": "0",
            "lg": "wr",
            "tiles": base64.b64encode(descriptor.encode()).decode(),
            "time": timestep["id"],
        }
        async with self.session.get(
            f"{COMPOSITE_URL}?{urlencode(params)}", headers=HEADERS
        ) as response:
            response.raise_for_status()
            return await response.read()

    async def _radar_layers(self, timestep: dict[str, Any]) -> list[bytes]:
        layers = await asyncio.gather(
            *(self._radar_layer(timestep, x, y) for x, y in self._radar_tiles),
            return_exceptions=True,
        )
        return [layer if isinstance(layer, bytes) else b"" for layer in layers]

    def _compose_frame(self, base: bytes, radar_layers: list[bytes], label: str) -> Image.Image:
        image = Image.open(BytesIO(base)).convert("RGBA")
        width, height = image.size
        for (tx, ty), radar in zip(self._radar_tiles, radar_layers, strict=True):
            if not radar:
                continue
            ox = tx * RADAR_TILE - self._left * OSM_TILE
            oy = ty * RADAR_TILE - self._top * OSM_TILE
            x0, y0 = max(ox, 0), max(oy, 0)
            x1, y1 = min(ox + RADAR_TILE, width), min(oy + RADAR_TILE, height)
            if x1 <= x0 or y1 <= y0:
                continue
            layer = Image.open(BytesIO(radar)).convert("RGBA")
            if layer.size != (RADAR_TILE, RADAR_TILE):
                layer = layer.resize((RADAR_TILE, RADAR_TILE), Image.Resampling.BILINEAR)
            image.alpha_composite(layer, (x0, y0), (x0 - ox, y0 - oy, x1 - ox, y1 - oy))
        draw = ImageDraw.Draw(image)
        px, py = self._marker
        draw.ellipse(
            (px - 10, py - 10, px + 10, py + 10),
            fill="#00a7d1",
            outline="white",
            width=3,
        )
        image = image.crop(self._crop)
        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        time_font = _font(30)
        left, top, right, bottom = draw.textbbox((0, 0), label, font=time_font)
        draw.rounded_rectangle(
            (12, 12, 12 + right - left + 28, 12 + bottom - top + 22),
            radius=10,
            fill=(0, 0, 0, 160),
        )
        draw.text((26 - left, 23 - top), label, fill="white", font=time_font)
        draw.rectangle((0, VIEW_SIZE - 30, VIEW_SIZE, VIEW_SIZE), fill=(0, 0, 0, 175))
        draw.text(
            (10, VIEW_SIZE - 22), "WetterOnline · © OpenStreetMap", fill="white", font=_font(13)
        )
        image.alpha_composite(overlay)
        return image

    async def current(self) -> bytes | None:
        """Return a cached current radar PNG."""
        if self._current and datetime.now(UTC) - self._current[0] < timedelta(minutes=5):
            return self._current[1]
        async with self._lock:
            try:
                metadata, base = await asyncio.gather(self._metadata(), self._base_map())
                step = metadata["timesteps"][metadata["defaultIndex"]]
                radar = await self._radar_layers(step)
                image = await asyncio.to_thread(
                    self._compose_frame, base, radar, _step_time(step["id"])
                )
                out = BytesIO()
                await asyncio.to_thread(image.convert("RGB").save, out, "PNG")
                self._current = (datetime.now(UTC), out.getvalue())
            except ClientError, TimeoutError, KeyError, ValueError, OSError:
                return self._current[1] if self._current else None
        return self._current[1]

    async def animation(self) -> bytes | None:
        """Return a cached 13-frame radar GIF."""
        if self._animation and datetime.now(UTC) - self._animation[0] < timedelta(minutes=5):
            return self._animation[1]
        async with self._lock:
            try:
                metadata, base = await asyncio.gather(self._metadata(), self._base_map())
                steps = _animation_steps(metadata)
                layers = await asyncio.gather(
                    *(self._radar_layers(step) for step in steps), return_exceptions=True
                )
                frames = [
                    await asyncio.to_thread(
                        self._compose_frame, base, layer, _step_time(step["id"])
                    )
                    for step, layer in zip(steps, layers, strict=True)
                    if isinstance(layer, list)
                ]
                if not frames:
                    return self._animation[1] if self._animation else None
                out = BytesIO()
                await asyncio.to_thread(
                    frames[0].convert("P").save,
                    out,
                    "GIF",
                    save_all=True,
                    append_images=[frame.convert("P") for frame in frames[1:]],
                    duration=[FRAME_MS] * (len(frames) - 1) + [LAST_FRAME_MS],
                    loop=0,
                    optimize=True,
                )
                self._animation = (datetime.now(UTC), out.getvalue())
            except ClientError, TimeoutError, KeyError, ValueError, OSError:
                return self._animation[1] if self._animation else None
        return self._animation[1]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WetterOnlineConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up current and animated radar cameras."""
    coordinator = entry.runtime_data
    location = coordinator.data.location
    renderer = RadarRenderer(async_get_clientsession(hass), location.latitude, location.longitude)
    async_add_entities(
        [
            WetterOnlineRadarCamera(coordinator, renderer, False),
            WetterOnlineRadarCamera(coordinator, renderer, True),
        ]
    )


class WetterOnlineRadarCamera(Camera):
    """A WetterOnline radar still or animation camera."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: WeatherOnlineDataUpdateCoordinator,
        renderer: RadarRenderer,
        animated: bool,
    ) -> None:
        super().__init__()
        self.coordinator = coordinator
        self.renderer = renderer
        self.animated = animated
        self._attr_translation_key = "weather_radar_animation" if animated else "weather_radar"
        self._attr_unique_id = (
            f"{coordinator.data.location.gid}_radar_{'animation' if animated else 'current'}"
        )
        self._attr_device_info = coordinator.device_info
        self.content_type = "image/gif" if animated else "image/png"

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        return await (self.renderer.animation() if self.animated else self.renderer.current())
