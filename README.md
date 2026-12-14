# WetterOnline for Home Assistant

[![Validate](https://github.com/metwork/home-assistant-wetteronline/actions/workflows/validate.yml/badge.svg)](https://github.com/metwork/home-assistant-wetteronline/actions/workflows/validate.yml)

Unofficial Home Assistant integration for the freely accessible location pages on
[WetterOnline](https://www.wetteronline.de/). No account or API key is required.

This is a fork of [GLG9/home-assistant-wetteronline](https://github.com/GLG9/home-assistant-wetteronline).
It keeps the original integration and adds the changes listed under
[Changes in this fork](#changes-in-this-fork).

> [!IMPORTANT]
> WetterOnline does not provide a supported public API. This integration reads
> structured data embedded in the public website. Website changes can temporarily
> break individual entities until the integration is updated.

## Changes in this fork

- **Radar shows the right place.** The radar cameras requested the wrong part of
  WetterOnline's radar tiles, so most of the image showed rain from somewhere else,
  with visible seams. Each tile is now requested and placed correctly.
- **No black band.** The map behind the radar always covers the full image,
  wherever the location lies.
- **Local time on every frame.** The time of each radar image is shown at the top
  left in Home Assistant's time zone, as on WetterOnline.
- **Calmer animation.** The animated radar covers the last hour, shows each frame
  for one second and holds the newest frame for 2.5 seconds.

The radar fix is offered upstream as a pull request. If it is merged and released
there, you can switch back to the original repository.

## Features

- Setup and reconfiguration through the Home Assistant user interface
- Search by city, postal code, WetterOnline path, or complete location URL
- Support for multiple locations
- Current conditions and a native Home Assistant weather entity
- Hourly forecast for up to 49 hours
- Daily forecast for up to 14 days
- Sensors for temperature, apparent temperature, dew point, pressure, humidity,
  wind speed, wind direction, gusts, visibility, precipitation, UV index, sunshine,
  smog, and WetterOnline weather symbols
- Additional data for pollen, warnings, sunrise and sunset, moon information,
  forecast text, editorial content, and nearby water stations when available
- Current and animated location-centred WetterOnline rain radar cameras
- Diagnostics and migration from the original 1.x config-entry format
- Updates every 15 minutes

The exact entities depend on the data WetterOnline provides for the selected location.

## Installation

### Home Assistant 2026.11 and later (Marketplace)

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=metwork&repository=home-assistant-wetteronline&category=integration)

The button opens this repository in the Marketplace; then continue with step 3.
Without the button:

1. Open **Settings → Marketplace**. If asked, read and accept the notice about
   community projects.
2. Choose **Add from link** and enter
   `https://github.com/metwork/home-assistant-wetteronline` with the category
   **Integration**. A GitHub account must be connected in the Marketplace for this.
3. Open **WetterOnline** and select **Download**.
4. Restart Home Assistant.
5. Continue with [Configure the integration](#configure-the-integration).

### Home Assistant 2026.10 and earlier (HACS)

1. Open **HACS** in Home Assistant.
2. Select the three-dot menu in the upper-right corner.
3. Select **Custom repositories**.
4. Enter `https://github.com/metwork/home-assistant-wetteronline`.
5. Select **Integration** as the category and choose **Add**.
6. Open **WetterOnline**, select **Download**.
7. Restart Home Assistant.

The button above works with HACS as well.

### Switching from the original repository

The Marketplace and HACS install only one repository per integration folder. To
switch from `GLG9/home-assistant-wetteronline` to this fork:

1. Note your WetterOnline locations.
2. Remove the WetterOnline entries under **Settings → Devices & services**.
3. Uninstall the original repository, then install this fork as described above.
4. Restart Home Assistant and add your locations again.

Home Assistant restores the previous entity IDs when the same locations are added
again shortly afterwards, so dashboards and automations keep working.

### Manual installation

1. Download the source code of this repository.
2. Copy `custom_components/wetteronline` into your Home Assistant configuration so
   the final path is `/config/custom_components/wetteronline`.
3. Restart Home Assistant.
4. Continue with [Configure the integration](#configure-the-integration).

Updates installed manually must also be applied manually.

## Configure the integration

[![Open your Home Assistant instance and start setting up WetterOnline.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=wetteronline)

Alternatively:

1. Open **Settings → Devices & services**.
2. Select **Add integration**.
3. Search for **WetterOnline**.
4. Enter one of the following:
   - a city, for example `Berlin`
   - a postal code, for example `10115`
   - a WetterOnline path, for example `/wetter/berlin`
   - a complete WetterOnline location URL
5. Select the correct result when more than one location matches.

To change an existing location, open the integration entry and select
**Reconfigure**. You can add the integration multiple times for different places.

## Troubleshooting

### WetterOnline is not shown after installation

- Confirm that `/config/custom_components/wetteronline/manifest.json` exists.
- Restart Home Assistant completely; reloading YAML is not sufficient.
- Clear the browser cache or reload the Home Assistant frontend.
- Check **Settings → System → Logs** for messages containing `wetteronline`.

### Setup or updates fail

- Verify that Home Assistant can reach `www.wetteronline.de`.
- Try a complete WetterOnline location URL instead of only a city name.
- Check whether the public WetterOnline page for the location is available.

### The radar is empty or outdated

- The radar needs `tiles.wo-cloud.com` and `tile.openstreetmap.org` to be reachable.
- Radar images are cached for five minutes.

When reporting a problem, attach the integration diagnostics from
**Settings → Devices & services → WetterOnline → Download diagnostics**. Remove any
information you do not want to share before uploading it publicly.

## Data source and attribution

All weather data is provided by WetterOnline. The radar uses WetterOnline
precipitation layers over map data from © OpenStreetMap contributors. This project is
not affiliated with or endorsed by WetterOnline.

The integration was written by [GLG9](https://github.com/GLG9); this fork only adds
the changes listed above.

## Development

```bash
uv sync --dev
uv run ruff check .
uv run pytest
```

The repository also runs Ruff, pytest, Home Assistant Hassfest, and HACS validation
through GitHub Actions.

## License

MIT — see [LICENSE](LICENSE).
