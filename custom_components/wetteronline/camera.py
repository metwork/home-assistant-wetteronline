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
from PIL import Image, ImageDraw

from . import WetterOnlineConfigEntry
from .const import ATTRIBUTION
from .coordinator import WeatherOnlineDataUpdateCoordinator

METADATA_URL = "https://tiles.wo-cloud.com/metadata"
COMPOSITE_URL = "https://tiles.wo-cloud.com/composite"
OSM_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_TILE = 256
RADAR_TILE = 512
VIEW_SIZE = 768
HEADERS = {
    "User-Agent": "HomeAssistant-WetterOnline/2.0 (+https://github.com/GLG9/home-assistant-wetteronline)"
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
        half = VIEW_SIZE // 2
        # WetterOnline serves radar as ZL7 tiles; one ZL7 tile covers 2x2 OSM zoom-8 tiles
        # (512 px). Fetch every ZL7 tile the 768 px view touches, so the crop never leaves
        # the canvas, wherever the location sits inside its tile.
        x_first = math.floor((world_x - half) / RADAR_TILE)
        x_last = math.floor((world_x + half - 1) / RADAR_TILE)
        y_first = math.floor((world_y - half) / RADAR_TILE)
        y_last = math.floor((world_y + half - 1) / RADAR_TILE)
        self._radar_tiles = [
            (x7, y7) for y7 in range(y_first, y_last + 1) for x7 in range(x_first, x_last + 1)
        ]
        self._radar_origin = (x_first, y_first)
        self._left, self._top = x_first * 2, y_first * 2
        self._cols = (x_last - x_first + 1) * 2
        self._rows = (y_last - y_first + 1) * 2
        marker_x = int(world_x - x_first * RADAR_TILE)
        marker_y = int(world_y - y_first * RADAR_TILE)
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

    async def _radar_layer(self, timestep: dict[str, Any], x7: int, y7: int) -> bytes:
        layers = timestep.get("layers") or {}
        europe = (layers.get("europe") or {}).get("rain")
        global_layer = (layers.get("global") or {}).get("rain")
        if not europe or not global_layer:
            raise ValueError("No WetterOnline radar layer for this timestep")
        descriptor = (
            f"r|2;;0;1;false|{_layer_path(europe)}/ZL7/522/sprite/{x7}_{y7}.png;"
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
        x_first, y_first = self._radar_origin
        for (x7, y7), radar in zip(self._radar_tiles, radar_layers, strict=True):
            if radar:
                layer = Image.open(BytesIO(radar)).convert("RGBA")
                layer = layer.resize((RADAR_TILE, RADAR_TILE))
                image.alpha_composite(
                    layer, ((x7 - x_first) * RADAR_TILE, (y7 - y_first) * RADAR_TILE)
                )
        draw = ImageDraw.Draw(image)
        px, py = self._marker
        draw.ellipse(
            (px - 10, py - 10, px + 10, py + 10),
            fill="#00a7d1",
            outline="white",
            width=3,
        )
        image = image.crop(self._crop)
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, VIEW_SIZE - 30, VIEW_SIZE, VIEW_SIZE), fill=(0, 0, 0, 175))
        draw.text((10, VIEW_SIZE - 22), f"{label} · WetterOnline · © OpenStreetMap", fill="white")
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
                image = await asyncio.to_thread(self._compose_frame, base, radar, step["id"])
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
                index = int(metadata["defaultIndex"])
                steps = metadata["timesteps"][max(0, index - 6) : index + 7]
                layers = await asyncio.gather(
                    *(self._radar_layers(step) for step in steps), return_exceptions=True
                )
                frames = [
                    await asyncio.to_thread(self._compose_frame, base, layer, step["id"])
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
                    duration=650,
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
