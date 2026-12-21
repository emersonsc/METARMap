# METARMap v2 — development alpha

A modernization of [Sarah Rueker's original METARMap](https://github.com/prueker/METARMap), preserving the upstream MIT license and history. The original scripts remain at the repository root while the new application is developed in this directory. The ejmmje fork was a reference, not the implementation base.

**Status:** development milestone, not a production installation. Raspberry Pi 3B is the primary target. Real LEDs and displays have not been tested. This map is a supplemental visualization, not a flight briefing or a substitute for official aviation weather.

## What's included

- Current [AWC JSON API](https://aviationweather.gov/data/api/), grouped station requests, latest observation selection, timeouts and backoff.
- Independent weather, LED and external display processing; partial, stale and expired observations are distinguished from actual weather. No copying of weather from nearby stations.
- Explicit one-based airport mappings, optional unused slots and legend placement at beginning, end, custom positions or none. Old airports lists can be imported.
- Local browser setup with server-side configuration validation, atomic saves, RGB color order, configurable brightness, customizable LED colors, wind/thunder indicators and estimated per-frame current limiting.
- Selectable SSD1306, SSD1309 and SSD1351 OLED drivers via luma.oled; experimental ST7796 SPI TFT driver with five high-resolution layouts, optional managed backlight and digital presence sensing. Screen failures are isolated from the LEDs. Raw/decoded display pages and airport subset selection.
- CLI simulation, individual LED and full-chain color tests; sample systemd unit.

## Try the setup wizard without hardware

On any computer with Python 3.11 or newer, run from the repository root:

```sh
cd v2
python3 portal.py --config config.json
```

Open http://127.0.0.1:8080. The default configuration leaves airports unassigned and the legend disabled, with 180 physical positions as an illustrative starting count. For the updated 174-airport Great Lakes example, use at least 181 physical LEDs if seven legend indicators are selected. Set the actual physical count. The setup server listens on loopback only; for a headless Pi run it under your normal SSH user and forward the same port from your computer:

```sh
ssh -L 8080:127.0.0.1:8080 YOUR_USER@YOUR_PI
cd METARMap/v2
python3 portal.py --config config.json
```

Browse to http://localhost:8080 on your computer. Do not expose the development setup server to the Internet or run it as root. It saves a local JSON data file, not executable code. Changes are loaded when the runtime starts; stop the wizard after saving and restart the runtime manually. It is not a live hardware-control dashboard yet.

### Mapping your chart

1. Enter the total number of physical LEDs, including any unused and legend pixels.
2. Choose your legend location and indicators. For the 174-airport Great Lakes example with 181 LEDs and seven indicators at the end, LEDs 175–181 are reserved.
3. Select the screen, orientation and bus settings, or none.
4. Enter one mapping per line, for example `1, KCAD`. Alternatively, paste the old `airports` file (one station or NULL per line) and import. Import replaces the assignments, preserves NULL gaps and skips reserved legend positions. Editing the legend will not move existing airport assignments; correct any conflicts before saving.
5. Configure brightness, thresholds and the LED current budget; validate and save.

Use `config.json` only after saving through the portal. The [Great Lakes example](examples/great-lakes-airports.txt) contains the 174-station sequence (KGDW at airport position 154) and can be imported rather than assigned manually.

### Partial reports and alerts

- Cyan (RGB 0, 255, 255) means a **fresh report with usable weather but no official flight category** (for example Harrow/CXHA). It does not imply VFR or safe flying conditions. Gray means unavailable/expired data; orange means stale data.
- The partial-report color is editable in Weather & power, along with all other palette colors. The optional Partial weather legend indicator is not selected by default, so existing mappings and seven-position legends are not moved. For eight legend indicators and 174 stations, use 182 physical LEDs if the chart has no other unused LEDs.
- A fresh partial report retains wind and reported lightning alerts, just like a categorized METAR. Defaults: wind/gusts at 15 kt blink the base color, 25 kt or greater alternate with yellow; a reported thunder/lightning event uses a brief configurable-color (white by default) double pulse in its own phase (subject to the selected phase length). Between alerts the base color remains visible. Wind fade/blink and thresholds, alert colors, phase length, and alert enable/disable controls are configurable. Older saved wind settings are retained. Stale/unknown observations do not trigger alerts. This is based on reported METAR weather, not live lightning detection.
- The decoded display retains available wind, temperature, dew point and sea-level pressure data. Missing visibility is shown as unavailable rather than clear. Older saved palettes are automatically extended with the new color without altering other settings.

## 3.5-inch ST7796 TFT

Select the ST7796 in the Display setup step. It defaults to landscape when newly selected in the wizard; landscape (480×320) and portrait (320×480) are supported. Choose decoded weather, raw METAR, both, regional summary, alerts, status, or rotate through all five layouts. The summary counts unique mapped stations; alerts include fresh partial observations. The status page reports the newest actual observation, not the time the API was polled. The optional airport subset applies to station pages, not regional totals.

**Experimental hardware support:** the driver uses documented ST7796S commands and reset defaults. This exact module has not been bench tested. Some panels require different initialization, inversion, color order or a lower SPI clock; the default clock is 16 MHz. Verify the actual board and its datasheet. See the [ST7796 SPI module reference](https://www.waveshare.com/wiki/3.5inch_LCD_Module) for controller context; that module may differ from yours.

### Preview on a desktop (no Pi required)

Install Pillow in a virtual environment, then use the Display step's Render sample button or generate PNGs with the same renderer used on the physical screen:

```sh
python3 -m venv .venv
.venv/bin/pip install 'Pillow>=10.1'
.venv/bin/python portal.py --config config.json
# Or export the five landscape pages with fictional METAR data:
.venv/bin/python display_preview.py --page all --rotation 90 --output previews
# Example partial-weather page:
.venv/bin/python display_preview.py --airport CXHA --output partial.png
```

Preview data is synthetic and does not save settings or access GPIO. For previews on Raspberry Pi OS or Linux install `fonts-dejavu-core` for consistent fonts; the renderer has a Pillow fallback.

### Default Pi 3B signals (BCM numbering)

| Function | GPIO | Physical pin |
| --- | --- | --- |
| WS2811 data via level shifter | 18 | 12 |
| SPI0 MOSI | 10 | 19 |
| SPI0 SCLK | 11 | 23 |
| SPI0 CE0 | 8 | 24 |
| TFT D/C | 25 | 22 |
| TFT reset | 24 | 18 |
| Optional backlight control | 17 | 11 |
| Optional digital presence input | 23 | 16 |

Enable SPI in Raspberry Pi OS. Common ground is required; verify your module's supply requirements separately from logic. The Pi GPIO is 3.3 V logic, not 5 V tolerant. SPI0 pins are reserved by validation; optional pins cannot conflict with LED or display pins.

Managed backlight is **off by default**. Enable only after verifying a compatible logic-level backlight enable/PWM input or an appropriate external transistor/driver. Do not connect the raw backlight power directly to a GPIO. Use a suitable external pull resistor to establish an off state during boot/shutdown. Configure polarity to match the verified interface. Backlight PWM is software-driven and does not use the LED's hardware PWM channel.

Optional PIR and mmWave selection uses an active-high digital presence output only (not serial radar communication). Confirm the sensor has a 3.3 V-compatible signal and provide appropriate power. A PIR detects movement rather than stationary occupancy; a suitable mmWave sensor may retain presence while people stand still. Default timeouts are 5 minutes to dim at up to 20% and 10 minutes to blank. Presence wakes the screen; the day/night schedule uses the same local times as the map but has independent brightness (100% / 25% defaults). With no sensor, or a detected sensor error, the screen uses its scheduled active brightness. A disconnected sensor that reads low cannot be distinguished from no presence. With backlight control disabled, no backlight or sensor GPIO is claimed. The LED map and weather updates continue regardless of screen power state.

## Tests and simulation

```sh
cd v2
python3 -m unittest discover -s tests -v
python3 metarmap.py --config config.json --check
python3 metarmap.py --config config.json --simulate --debug
```

Simulation uses the weather API but never imports GPIO hardware libraries. The automated tests use synthetic weather responses, not live meteorological conditions.

## Raspberry Pi bench test

Target Raspberry Pi OS Lite (Python 3.11+). Install in a virtual environment:

```sh
sudo apt update
sudo apt install python3-venv python3-dev build-essential
cd v2
python3 -m venv .venv
.venv/bin/pip install -r requirements-pi.txt
# Optional display dependency set:
.venv/bin/pip install -r requirements-display.txt
```

GPIO defaults to BCM18 (hardware PWM), DMA channel 10. See the [rpi_ws281x documentation](https://github.com/jgarff/rpi_ws281x) for disabling onboard PWM audio and driver restrictions. Enable I2C or SPI using raspi-config for the selected display. Configurable GPIO positions are BCM numbers. Confirm the actual panel wiring and supply-voltage requirements before connection; default SSD1351 D/C is GPIO25, reset GPIO24, SPI0 CE0. On Pi 3B, ensure the GPIO signal is level-shifted appropriately for 5V WS2811 pixels. Do not power the LEDs through the Pi.

Use a suitable externally fused power supply and common ground. Feed the Pi from its own branch. For the 180-LED example, 60mA/pixel RGB + 1mA/pixel idle is a conservative model, yielding 10.98A at full white. The default LED-only budget of 5.5A is intentionally conservative for the existing LRS-50-5; leave room for the Pi and accessories. With a verified 22A LRS-150F-5 supply and appropriately rated wiring, an LED-only budget of 12A allows full brightness for that example. The electrical model is not a current measurement, a fuse or a guarantee against wiring faults. Set brightness conservatively and measure the real load.

After confirming wiring, disable any legacy cron jobs controlling the LEDs and stop other LED applications. Run tests only when no other process is controlling the strip:

```sh
.venv/bin/python metarmap.py --check
sudo .venv/bin/python metarmap.py --test-led 1
sudo .venv/bin/python metarmap.py --test-colors
sudo .venv/bin/python metarmap.py
```

The tests use the configured daytime brightness and enforce the same estimated current budget as the weather display. Both end by clearing the LEDs. The systemd unit is a **deployment example**, not installed automatically: install root-owned application files in /opt/metarmap/v2, a root-owned venv in /opt/metarmap/.venv, and a validated config at /etc/metarmap/config.json before enabling it. No unprivileged user should be able to modify code run as root. Do not run the legacy scripts and the v2 service at the same time.

## Still to implement / validate

- Physical Pi 3B tests, exact OLED/TFT panel initialization, backlight/presence wiring and optical color verification.
- Authenticated LAN management portal, functional live LED mapping/test controls, live configuration reload and a native installer/updater.
- Sunrise/sunset schedules, OLED burn-in mitigation, persistent weather cache, TAF and MQTT.
- UI/browser visual QA and dependency verification on Raspberry Pi OS.

## Planned optional guest map

The core METARMap application will remain independently usable without guest-map hosting, a chart image, or an external hosting account. The guest map is a future, opt-in feature, not part of the current alpha.

- **Initial and later setup:** disabled by default. The setup wizard will offer the guest-map option once implemented, and the same setting will be editable later in the administrator portal. Disabling it must leave the LED and display engine operational and stop guest access/publication. Local read-only hosting and optional external publication are separate choices; no public access is enabled automatically.
- **Standard geographic map:** automatically position every configured station by its verified coordinates from station metadata (or a user-supplied correction). Fit the view to the configured stations. Use appropriately licensed geographic data with required attribution; choose the basemap implementation independently of any individual builder's chart. Unresolved coordinates are reported rather than guessed.
- **Custom chart image:** optionally upload a chart or photograph the builder is authorized to display, then calibrate the geographic image or place markers by LED position in a browser editor. Store normalized image coordinates so the markers stay aligned when the view scales. The physical LED sequence remains independent of map placement. Do not bundle an individual builder's chart image in the reusable core project unless redistribution is authorized.
- **Live weather:** serve a limited, read-only snapshot from the same weather and LED engine, including station identifiers, timestamps, base colors, wind/thunder alert states and legend. Display stale/unavailable data honestly; no separate NOAA polling per guest. Include a clear supplemental-weather disclaimer.
- **Access and hosting:** keep the setup/configuration interface private; guest-only service exposes no write operations, hardware controls, credentials or private configuration. External hosting, if chosen, receives only the published snapshot and chart assets expressly selected for sharing. An offline Pi is indicated with a last-update timestamp, not presented as live weather.

Acceptance: run the core app with hosting disabled; enable and disable later without moving airport or legend assignments; confirm a new installation can render the geographic map without a custom image; confirm resizing preserves markers on an uploaded image; verify guest access cannot mutate settings or operate hardware; verify both modes use the same source weather state.

MIT license: see the original repository's LICENSE.
