# METARMap v2 — development alpha

A modernization of [Sarah Rueker's original METARMap](https://github.com/prueker/METARMap), preserving the upstream MIT license and history. The original scripts remain at the repository root while the new application is developed in this directory. The ejmmje fork was a reference, not the implementation base.

**Status:** development milestone with an experimental Pi 3/4 installer. Raspberry Pi 4 is the bench-tested target. WS2811 LEDs, a 3.5-inch ST7796, and PIR motion sensing have passed a Raspberry Pi 4 bench integration test; other hardware combinations still require validation. This map is a supplemental visualization, not a flight briefing or a substitute for official aviation weather.

## What's included

- Current [AWC JSON API](https://aviationweather.gov/data/api/), grouped station requests, latest observation selection, per-batch timeout recovery and backoff.
- Independent weather, LED and external display processing; partial, stale and expired observations are distinguished from actual weather. No copying of weather from nearby stations.
- Explicit one-based airport mappings, optional unused slots and legend placement at beginning, end, custom positions or none. Old airports lists can be imported.
- Local browser setup with server-side configuration validation, atomic saves, RGB color order, configurable brightness, customizable LED colors, wind/thunder indicators and estimated per-frame current limiting.
- Selectable SSD1306, SSD1309 and SSD1351 OLED drivers via luma.oled; experimental ST7796 SPI TFT driver with five METAR layouts plus optional regional radar, optional managed backlight and digital presence sensing. Screen failures are isolated from the LEDs. Raw/decoded display pages and airport subset selection.
- Required setup weather preflight, including station/airport metadata checks and explicit acknowledgment of missing/stale/partial observations.
- Local virtual board: geographic coordinates, bundled lightweight geographic basemap, LED-chain view, live external display preview and shared weather/current-limiting renderer.
- Optional read-only guest map, sharing the active weather store without exposing the setup portal.
- CLI simulation, individual LED and full-chain color tests; Pi installer, automatic startup, private live dashboard, health and single-LED diagnostics.

## Install on Raspberry Pi (recommended for a dedicated map)

The installer targets Pi 3/4 with Raspberry Pi OS Lite and Python 3.11+.
It installs the application and Python dependencies in a root-owned release
under `/opt/metarmap`, creates a restricted `metarmap` setup-service account,
and enables two systemd services. First boot waits for valid, saved settings
before touching GPIO. An existing checkout configuration is used as a form
prefill only, not auto-activated. Existing installed settings at
`/var/lib/metarmap/config.json` survive updates.

Stop any old manual LED or TFT tests and disable legacy cron/service jobs
that also claim the same GPIO. Confirm the LEDs have their properly rated,
fused external supply and common ground. Do not connect or move wires under
power. Use conservative brightness and a verified current budget.

From your Git checkout of the development branch:

```sh
cd ~/METARMap
git pull --ff-only origin v2-development
cd v2
sudo bash install.sh
```

The installer asks before enabling SPI/I2C and disabling onboard PWM audio
(which conflicts with the WS281x driver). It backs up the boot configuration
and explicitly prompts for one reboot if the boot configuration changed or
SPI/I2C devices are not yet available. Answer **y** to reboot immediately, or
run `sudo reboot` later; both services are enabled but intentionally stopped
until that reboot. If no reboot is required, the installer starts both
services and checks that they are active. It never reboots without your
confirmation. Older releases remain under
`/opt/metarmap/releases/`; rerunning the installer updates the services and
preserves the saved settings. The service begins running automatically at
every boot, and systemd restarts it after an unexpected exit. To update,
pull the development branch again and rerun the same installer.

After a reboot, verify automatic startup with:

```sh
sudo systemctl status metarmap metarmap-portal --no-pager
```

Both units should report `enabled` and `active (running)`. The physical
service will wait for initial setup if no saved configuration exists.
If either unit is not running, inspect the current boot logs before
manually starting it: `sudo journalctl -b -u metarmap -u metarmap-portal --no-pager`.

### First-run setup and remote administration

The setup/administration listener is bound to the Pi's loopback interface;
SSH authentication provides remote access without exposing an unauthenticated
hardware-control port to the network. On your computer, open PowerShell or
a terminal (replace the username and host if needed):

```sh
ssh -L 8080:127.0.0.1:8080 -L 8081:127.0.0.1:8081 YOUR_USER@YOUR_PI
```

Keep that SSH connection open while using the wizard or live dashboard:

- Setup: http://127.0.0.1:8080/
- Live dashboard: http://127.0.0.1:8080/board
- Guest map, if enabled with default port 8081: http://127.0.0.1:8081/

The guest listener can separately be enabled for trusted LAN visitors. It
never exposes health, diagnostics, restart or configuration endpoints. If
you change the guest port, adjust forwarding accordingly. Do not forward
either development web listener to the public Internet.

Complete the setup and weather preflight, then select **Save & apply to
physical map** and confirm hardware power and wiring. The application
restarts itself through systemd (normally a few seconds). **Save only**
does not restart immediately, but the saved settings take effect on the
next runtime restart or boot. Both services run after closing the browser
or SSH connection.

The private live dashboard uses the same physical runtime's weather store
and radar cache, not a second simulator. Its geographic and LED-chain
views render the expected weather output (not optical measurements of the
LEDs); the screen view shows the latest successfully rendered physical TFT
frame and reported backlight level. The health section shows system CPU
temperature/usage/load, RAM, process RAM, disk space, uptime, backlight and
when available Raspberry Pi firmware undervoltage/throttling flags. Flags
from earlier events since boot are distinct from current events. These are
not measurements of LED supply voltage or current.

Select an LED or airport and choose its test color. The test replaces the
LED frame with a single lit pixel for ten seconds, capped at 20% or the
configured daytime level (whichever is lower) and the normal estimated
current limit. Click **Resume weather** to cancel immediately. Weather,
radar, screen and guest updates continue. The live weather rendering remains
visible on the board even when a physical diagnostic is active.

**Restart physical map** applies the current saved settings and restarts
the runtime, without rebooting Linux. The setup user cannot execute shell
commands as root; the private Unix socket only accepts fixed validated
operations. The guest service is separate and read-only.

Useful troubleshooting commands:

```sh
sudo systemctl status metarmap metarmap-portal --no-pager
sudo journalctl -u metarmap -u metarmap-portal -n 80 --no-pager
sudo journalctl -u metarmap -f
free -h
```

The new installer, startup workflow and physical-dash bridge must still be
validated on the actual Pi. The development automated tests use fake
hardware and weather.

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

Browse to http://localhost:8080 on your computer. Do not expose the development setup server to the Internet or run it as root. It saves a local JSON data file, not executable code. **Save & apply to virtual board** starts/restarts only the portal's own GPIO-free simulator. **Save only** writes the file without restarting either process. For physical-map control, use the installed services below instead of launching a second desktop portal.

### Mapping your chart

1. Enter the total number of physical LEDs, including any unused and legend pixels.
2. Choose your legend location and indicators. For the 174-airport Great Lakes example with 181 LEDs and seven indicators at the end, LEDs 175–181 are reserved.
3. Select the screen, orientation and bus settings, or none.
4. Enter one mapping per line, for example `1, KCAD`. Alternatively, paste the old `airports` file (one station or NULL per line) and import. Import replaces the assignments, preserves NULL gaps and skips reserved legend positions. Select **Reverse airport list (last station first)** when wiring from the opposite end of an existing sequence; NULL slots are reversed with the airports and legend positions stay unchanged. Editing the legend will not move existing airport assignments; correct any conflicts before saving.
5. Configure brightness, thresholds and the LED current budget. In the same step, optionally enable the read-only guest map and choose its title, port and access scope.
6. Run the weather service check. Resolve codes not recognized by AWC. Review and acknowledge warnings about recognized stations with partial, stale, expired or unavailable observations.
7. Choose **Save only** or **Save & apply**. On the installed Pi this restarts the physical map; on a manual desktop portal it starts the virtual board.

Use `config.json` only after saving through the portal. The [Great Lakes example](examples/great-lakes-airports.txt) contains the original 174-station sequence (KGDW at airport position 154) and can be imported rather than assigned manually. For a legend-first board with the airport chain wired backward, set total LEDs to 174 plus the number of physical legend pixels, choose Beginning, and import the same file with Reverse checked. With seven legend pixels, LED 8 is CYZE, LED 9 is KDRM, LED 28 is KGDW, and LED 181 is KMLI. The original source list is not modified.

### Weather service check

The wizard requests current official METARs in groups of up to 100 IDs, searches up to 24 hours of available history for missing reports in smaller groups, and checks exact identifiers in AWC's station and airport information if reports or coordinates are missing. HTTP 204 means no matching data, not a network error or an invalid code. Transient HTTP 408/500/502/503/504 errors and connection/read failures retry only the failed request, up to two additional attempts (normally after 2 and 5 seconds), retaining completed batches. Progress is displayed in the wizard. Server Retry-After delays up to 30 seconds are respected; longer delays ask the user to retry later. Rate limits, other non-retryable errors, unexpected response shapes and exhausted retries prevent completing the check; an HTTP or network failure is never treated as an invalid airport code. The check runs in the background so the browser remains responsive. It may take longer for very large lists or widespread station outages.

| Result | Meaning | Save behavior |
| --- | --- | --- |
| Current | Fresh categorized report | Continue |
| Partial | Fresh, usable data without official flight category | Acknowledge to continue |
| Stale | Report exceeds the configured stale threshold | Acknowledge to continue |
| Expired | Report exceeds the configured expiration threshold | Acknowledge to continue |
| No usable data | Identifier recognized, no usable report found in the checked window | Acknowledge to continue |
| Unrecognized | No exact match in the checked AWC records | Correct/verify the identifier and rerun |
| Check failed | Service or request failure | Retry; no identifiers are classified as invalid |

Absence from AWC does not prove an identifier is invalid worldwide. Airport metadata can confirm an airport exists even if it has no active METAR station; that is not proof it will ever report weather. The check does not consult NOTAMs, guess coordinates, or use nearby stations as substitutes. A successfully completed check is valid for 15 minutes and is bound to the exact normalized configuration. Changing settings requires another check. Unmapped coordinates do not block saving a recognized station.

### Test a live virtual board on Windows

From the `v2` directory in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.\.venv\Scripts\python.exe portal.py --config config.json
```

Open http://127.0.0.1:8080 and complete the weather check. Select **Save & apply to virtual board**, then **Open virtual board**, or browse to http://127.0.0.1:8080/board. The simulator does not need a Pi, LEDs, GPIO, display drivers or a separate `metarmap.py --simulate` process. Stop any old CLI simulator before starting the board to avoid duplicate weather polling.

- The **Geographic** tab plots verified coordinates from METAR or AWC metadata. The map auto-fits; zoom, drag, or select a station by LED number. No guessed locations are drawn.
- The **LED chain** tab shows every physical position in order, including legend LEDs, unused pixels and stations without coordinates.
- LED colors, wind and thunder phases, scheduled brightness and estimated current are computed by the same pure Python functions used by physical hardware. The brightness checkbox toggles between full-visibility weather colors and the simulated limited LED output. The estimate is not a measured electrical load.
- Select any airport for its observation time, category, wind, gust, coordinates and raw METAR. If a display is configured, the live screen preview uses the existing renderer. It shows the programmed pages and rotation but does not simulate electrical backlight or presence inputs.
- The board reuses the preflight observations, then polls AWC once per configured refresh interval in the background. Each METAR request allows a 30-second socket timeout. A failed batch does not discard results from successful batches; unrefreshed stations retain their most recent usable report and become stale/expired using the existing observation-age thresholds. A failed refresh retries after 60 seconds, backs off on repeated failures, and respects HTTP rate-limit responses and Retry-After. Logs identify rejected station IDs and reasons where available; an invalid observation timestamp is never replaced with the current time. Browser viewers read this shared snapshot; they do not make separate weather requests. Browser disconnects and AWC failures are indicated independently. Stale/expired colors follow the core runtime.
- The virtual board automatically renews its local session after a portal restart, pauses polling when its tab is hidden, and backs off when disconnected. A restart still stops the simulator: apply settings again to resume. An interrupted save or stop is never automatically replayed. Older tabs without this update should be closed or refreshed.
- The virtual board is local-only, stops when the setup server exits, and can be stopped or replaced from the browser. Reopen the setup wizard to run another check and start a board after server restart. This does not control a physical runtime. If enabled in Settings, a separate guest web listener shares the simulator’s weather cache.

The bundled basemap is derived from Natural Earth's public-domain 1:110m land, international boundaries and administrative lines plus 1:50m lakes. See [basemap provenance](BASEMAP.md). It uses a local projected coordinate view, not an FAA sectional chart. The generic basemap is included offline; no external mapping account or tiles are required.

### Partial reports and alerts

- Cyan (RGB 0, 255, 255) means a **fresh report with usable weather but no official flight category** (for example Harrow/CXHA). It does not imply VFR or safe flying conditions. Gray means unavailable/expired data; orange means stale data.
- The partial-report color is editable in Weather & power, along with all other palette colors. The optional Partial weather legend indicator is not selected by default, so existing mappings and seven-position legends are not moved. For eight legend indicators and 174 stations, use 182 physical LEDs if the chart has no other unused LEDs.
- The dedicated Thunder legend LED uses white pulses against black as bench-tested; airport indicators retain their base category between alerts. A fresh partial report retains wind and reported lightning alerts, just like a categorized METAR. Defaults: wind/gusts at 15 kt blink the base color, 25 kt or greater alternate with yellow; a reported thunder/lightning event uses a brief configurable-color (white by default) double pulse in its own phase (subject to the selected phase length). Between alerts the base color remains visible. Wind fade/blink and thresholds, alert colors, phase length, and alert enable/disable controls are configurable. Older saved wind settings are retained. Stale/unknown observations do not trigger alerts. This is based on reported METAR weather, not live lightning detection.
- The decoded display retains available wind, temperature, dew point and sea-level pressure data. Missing visibility is shown as unavailable rather than clear. Older saved palettes are automatically extended with the new color without altering other settings.

## 3.5-inch ST7796 TFT

Select the ST7796 in the Display setup step. It defaults to landscape when newly selected in the wizard; landscape (480×320) and portrait (320×480) are supported. Check any combination of decoded weather, raw METAR, regional summary, alerts, map status and regional radar (landscape only). OLED displays offer decoded weather and raw METAR. Enter an optional comma-separated airport subset in display order; blank uses all mapped airports in LED order. Each airport shows the selected station pages, followed by the selected regional pages once per rotation. For example, checking decoded weather and regional radar with KGDW, KHTL, KCAD gives KGDW → KHTL → KCAD → radar → repeat. The seconds-per-screen setting controls weather and static radar pages. Animated TFT radar automatically plays two complete loops, approximately 14 seconds for 30 minutes of history or 24 seconds for 60 minutes (plus display rendering overhead), regardless of the weather page interval. Missing observations are not fabricated; the latest available image is held for any remaining frame slots. Existing saved legacy modes remain supported; resaving in the wizard converts them to the corresponding checkboxes and the new rotation order. The summary counts unique mapped stations; alerts include fresh partial observations. The status page reports the newest actual observation, not the time the API was polled. The optional airport subset applies to station pages, not regional totals.

**Experimental hardware support:** the driver uses documented ST7796S commands and reset defaults. One 3.5-inch module has passed bench testing on a Pi 4; other variants may differ. Some panels require different initialization, inversion, color order or a lower SPI clock; the default clock is 8 MHz. Verify the actual board and its datasheet. See the [ST7796 SPI module reference](https://www.waveshare.com/wiki/3.5inch_LCD_Module) for controller context; that module may differ from yours.

### Optional regional radar (landscape ST7796 and browser maps)

Radar is disabled by default. Check **Regional radar** in the Display
setup step, either alone or alongside other screen layouts, and select
static or animated imagery. Automatic bounds use verified mapped airport
coordinates saved by the weather preflight; custom west/south/east/north
bounds are available for regional maps that need a different view.
The current provider is [MSC GeoMet / ECCC North American radar](https://eccc-msc.github.io/open-data/en/msc-data/obs_radar/readme_radar_geomet/).
Other providers are not exposed until validated. Coverage outside the
North American mosaic is not guaranteed; antimeridian-spanning bounds are
not supported. The 30- and 60-minute history settings retrieve actual
advertised timestamps at six-minute intervals, with separate rain-rate and
coverage-mask requests for each frame. The screen shows the observation
time and the age of the latest cached frame; radar data older than twenty
minutes is marked stale. Rate uses the provider's rain-scale mm/h
representation, not a diagnosis of precipitation type.

Radar downloads are background-only, retain successful cached frames on
transient failures, and continue during screen inactivity. They do not
modify METAR weather, LED animations or GPIO ownership. If radar cannot
initialize, its page displays an unavailable status and other weather pages
remain usable. The setup wizard's optional radar preview is synthetic and
clearly labeled. The virtual board can now preview live TFT radar pages as well.

**Enable radar overlay on virtual and guest maps** is a separate opt-in
in the Display setup step, even when the selected physical display is
None or an OLED. Guest access remains separately opt-in. On either browser
map, select **Show radar** to display the latest image under airport markers,
adjust opacity (default 65%), or select **Animate radar** for the configured
30/60-minute history. Animation starts off by default. UTC frame times,
stale and connection/update warnings are displayed beside the controls.
The PNGs are geographically reprojected once on the server; zooming or
panning does not fetch new coverage. Images share the TFT's regional extent
and 480 × 239 regional raster, so zooming in cannot reveal extra detail.
The single worker downloads and caches data independently of page visitors;
guest image endpoints can only return existing frames and reject writes.
When neither applicable radar feature is enabled, no radar worker runs.
For radar without a physical display, install Pillow via
`requirements-desktop.txt`. Provider intensity legend, higher-resolution
browser-specific imagery, NOAA alternative provider and custom chart
georeferencing remain future work.

The standalone live radar image and six-frame animation were successfully
bench-tested on the Great Lakes Pi 4 deployment. The new integrated
scheduler, wizard and browser overlay have automated tests but require an
on-device live regression test.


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

### Default Pi 3/4 signals (BCM numbering)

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

Managed backlight is **off by default**. Enable only after verifying a compatible logic-level backlight enable/PWM input or an appropriate external transistor/driver. Do not connect the raw backlight power directly to a GPIO. Use a suitable external pull resistor to establish an off state during boot/shutdown. Configure polarity to match the verified interface. Backlight PWM is software-driven (500 Hz by default, adjustable from 100–1000 Hz) and does not use the LED's hardware PWM channel.

Optional PIR and mmWave selection uses an active-high digital presence output only (not serial radar communication). Confirm the sensor has a 3.3 V-compatible signal and provide appropriate power. A PIR detects movement rather than stationary occupancy; a suitable mmWave sensor may retain presence while people stand still. A PIR gets 60 seconds to stabilize at startup; inactivity timers begin afterward, while pages and weather continue normally. Default timeouts are 5 minutes to dim at up to 20% and 10 minutes to blank. Presence wakes the screen; the day/night schedule uses the same local times as the map but has independent brightness (100% / 25% defaults). The optional **Also dim map LEDs during inactivity** checkbox uses the same sensor and dim timeout. Airport and legend LEDs drop to 20% of their usual scheduled, current-limited brightness and stay at that level after the screen blanks. Motion restores normal brightness. Weather updates and animations continue; normally visible RGB channels are kept at a minimum of one output step so inactivity alone cannot round them completely off. The configured brightness and current limit always take precedence, and ordinary wind/lightning flashes still apply. This option is off by default; the private dashboard reflects the dimmed LED scale, while the guest map remains unchanged. With no sensor, or a detected sensor error, the screen uses its scheduled active brightness. A disconnected sensor that reads low cannot be distinguished from no presence. With backlight control disabled, no backlight or sensor GPIO is claimed. The LED map and weather updates continue regardless of screen power state. If detected sensor/display sampling fails, optional LED inactivity dimming returns to normal scheduled brightness.

#### Raspberry Pi 4 / 3.5-inch TFT bench-tested settings

The XIITIA 320×480 ST7796 module (ASIN B0DFWL9M9B) displayed the correct colors and weather preview on a Pi 4 with SPI at 8 MHz, BGR enabled, inversion disabled and 90° rotation. These clock and color settings are now the defaults for new configurations; existing explicit values are retained. Other ST7796 variants may need different settings.

A separate GPIO bench test also successfully exercised the active-high software PWM signal on BCM17 at 500 Hz and the PIR input on BCM23, including dimming, complete blanking and wake-on-motion. Flickering was observed at 10% and 5%, so start at 20% or higher when dimmed. The 95 mA backlight current claim and the exact BL input circuit have not been electrically verified; confirm logic compatibility and current draw before directly connecting BL to GPIO. These individual hardware tests do not yet establish full-system performance while the WS2811 strip is running.

To reproduce the short motion test in the setup portal, select ST7796, enable managed backlight after verifying the interface, select PIR, set active brightness to 100%, dim brightness to 20%, disable the screen day/night schedule for the test, and set the dim/blank timeouts to 10/25 seconds. Save, restart the physical runtime and allow 60 seconds for startup. Restore longer timeouts after testing.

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

The tests use the configured daytime brightness and enforce the same estimated current budget as the weather display. Both end by clearing the LEDs. Do not run the legacy scripts or manual test commands while the installed physical service is operating. Stop the installed service before a manual hardware test, and restart it afterward.

## Still to implement / validate

- Full integrated Pi 4 test with LEDs, live weather, TFT and PIR; individual Pi 4 TFT/PIR tests passed. Other OLED/TFT modules and Pi 3B still need physical validation.
- Direct authenticated HTTPS LAN management (currently admin uses SSH forwarding), physical map remapping workflows and further installer validation.
- Sunrise/sunset schedules, OLED burn-in mitigation, persistent weather cache, TAF and MQTT.
- Browser visual QA on Windows and Pi performance/physical dependency verification. Virtual geographic board, LED-chain simulation, and local/trusted-LAN guest hosting are implemented; custom chart upload/calibration and external publication remain planned.

### Planned admin-panel software updates (before stable V2 release)

The installed Pi should be able to stay current without SSH, Git commands or
manually rerunning the installer. This is planned work, not an implemented
feature yet.

- Display the installed version, latest compatible release, release notes,
  update availability, last checked time, and update progress/result.
- Provide **Check for updates** and **Install update** actions. Check regularly
  in the background; make automatic installation an explicit opt-in (off by
  default). Make stable releases the normal update channel and keep
  development/pre-release builds separate.
- Use published, authenticated release artifacts and verify their integrity and
  compatibility before activation. Restrict the privileged updater to a
  narrow authenticated local control interface; never accept arbitrary
  commands or update URLs from browser requests. Guests cannot trigger updates.
- Download and stage dependencies in the existing versioned release layout
  while the map continues to run. Preserve settings, airport/LED assignments,
  legend, display calibration and installation-specific assets.
- Activate the staged release and restart the systemd services only when
  ready. Verify runtime and portal health, automatically restore the previous
  release and compatible configuration on failure, and provide a manual
  rollback and useful update logs.
- Prevent overlapping update jobs and support interruption/power-loss
  recovery. Test successful upgrades, rejected artifacts, failed health
  checks, recovery, rollback, and opt-in/out behavior on a simulated
  installation and Raspberry Pi hardware before releasing the feature.

## Optional read-only guest map

The core app is fully usable without guest hosting, a custom chart or an external hosting account. The guest map is **off by default**, including when loading existing configuration files.

### Enable and test

1. In the wizard, go to **Weather & power** → **Virtual guest map (optional)**.
2. Enable the guest map, choose a title and leave the port at 8081 (or select an unused port).
3. Leave **This computer only** selected for initial testing. Choose **Trusted local network** only if you want other devices on your LAN to see the map.
4. Complete the weather check, then select **Save & apply to virtual board** and **Open guest map**. Or open http://127.0.0.1:8081 on the computer running the wizard.
5. For a LAN-enabled map, other devices can open `http://PI_OR_PC_LAN_IP:8081/` (using the actual address and configured port). A host firewall may block access.

On Windows, this uses the same hardware-free simulator and cached weather as the local virtual board. On the Pi, the ordinary LED runtime (`metarmap.py`) hosts the guest view using its own active weather store. It does not need the setup portal running. Stop the simulator before starting the physical runtime with the same guest port; otherwise the guest listener cannot bind. A port conflict is logged/reported without stopping the LED runtime.

To change or disable it, edit that setting in the wizard. Save & apply on the installed Pi restarts the physical map and its guest service. Closing the admin browser or restarting the admin portal does not stop the physical map. In the desktop-only simulator, Save & apply restarts that simulator and its guest listener.

### What visitors can see

- Automatically fitted geographic map with drag, zoom, fit, station search, category counts and filters.
- Current LED base colors and configured wind/thunder animation patterns, using the same pure renderer as the physical map. The guest view displays full colors rather than replicating physical dimming or current limiting. A visitor can pause animations; reduced-motion preference is respected initially.
- A station's reported wind and gusts, visibility, temperature, dewpoint, clouds, altimeter, report time and raw METAR (when available). Missing values and stale/unavailable categories are labeled rather than invented.
- Verified locations remembered from wizard validation, including stations without current METARs. Unlocated stations remain searchable but are not plotted at invented coordinates. Coordinates from subsequent reports update the map.
- An explicit weather-service health indicator and last complete retrieval time; the browser labels a lost guest connection and stops animations. Each guest polls the same shared snapshot, not AWC directly.

### Access boundary

The guest listener uses a separate port and serves only a fixed set of static assets and a limited read-only station snapshot. It provides no configuration, setup token, GPIO controls, physical LED assignments, screen controls, private logs, or arbitrary filesystem routes. The setup wizard remains bound to loopback. Local access is the default; LAN mode listens on all IPv4 interfaces without authentication. Anyone who can reach the enabled guest service can view the configured station list and weather. The lightweight HTTP server is a **development/local-network service**, not a hardened Internet-facing server. Do not port-forward it directly. External publishing (including a deployment with an HTTPS reverse proxy, access controls as appropriate, and resource limits) is a separate future deployment step. Never tunnel the setup port.

### Planned chart customization

The bundled Natural Earth map is generic and works without a chart. Future work includes upload of an authorized chart/photo, image calibration or manual marker placement by normalized coordinates, and optional external publishing without bundling a builder's personal chart. This keeps the reusable baseline independent of any specific print.

MIT license: see the original repository's LICENSE.

### Optional geographic map layers

Both the administration virtual map and the read-only guest map include a
**Background** selector and **Wind barbs** checkbox. They are per-view
controls, initially off (basic map and no barbs). They never change
physical LEDs, wind alerts, the LED-chain view or the TFT display.

- **FAA sectional** loads the FAA Aeronautical Information Services
  [VFR sectional tile layer](https://tiles.arcgis.com/tiles/ssFJjBXIUyZDrSYZ/arcgis/rest/services/VFR_Sectional/MapServer)
  from the visitor's browser only when selected. The application reprojects
  the tiles to its geographic map so airport and radar overlays stay aligned.
  The service populates zoom levels 8–12; regional views use downscaled
  level-8 tiles, while very broad views require zooming in to avoid requesting
  excessive tiles.
  The basic map remains underneath; failed tile requests leave it visible.
  Chart coverage varies, particularly outside the United States. This is not
  a Canadian VNC replacement or a substitute for a current navigation chart.
  Internet access to the FAA's ArcGIS tile host is required for this option;
  the original locally bundled basemap remains available without it.
- **Wind barbs** show reported sustained wind from its reported direction.
  A half barb indicates 5 kt, a full barb 10 kt, a triangle 50 kt (rounded
  to the nearest 5 kt); a circle indicates calm, and VRB indicates variable
  direction. Missing direction, stale and unknown reports do not get a
  directional barb. Gusts remain available in station details and alerts.
- Radar is a separate overlay and may be displayed on either background.

Live ADS-B traffic is planned separately, with explicit opt-in, attribution,
an independent shared cache and a provider whose terms permit the intended
deployment. A local receiver/feed is also a potential option. No aircraft
queries are made by this release.

## Optional aircraft overlay (development preview)

In **Weather & power → Aircraft overlay**, enable aircraft tracking and choose one
or more sources. The admin geographic map and (independently opted-in) guest map
can show aircraft, callsign labels, altitude colors, short browser-local trails
and click/select details. The existing weather LEDs, TFT, radar and station
diagnostics are unchanged. No new Python packages are needed.

- **Personal receiver**: supply the full JSON URL ending in `/aircraft.json`.
  Examples: `http://piaware.local/skyaware/data/aircraft.json` and, if available,
  `http://piaware.local/skyaware978/data/aircraft.json`. HTTPS also works; use
  a direct endpoint without authentication or redirects. Each configured receiver
  is polled every five seconds. The Pi does not need an ADS-B radio itself.
- **ADSB.lol**: optionally use a keyless, ad-hoc key, or feeder key plan.
  The service fits a bounded set of up to eight 250 NM query circles to the
  verified airport locations. Requests are spaced at least 200, 100, or 15 seconds
  apart respectively, across all circles, with additional delay on errors.
  Keyless and ad-hoc service are intentionally slow and can have gaps in
  displayed traffic. For continuous tracking, a feeder key or local receiver
  is preferable. See [API limits](https://www.adsb.lol/docs/open-data/api) and
  [licensing and plans](https://www.adsb.lol/sponsor). Data is ODbL 1.0.
- **ADS-B Exchange**: experimental Community/RapidAPI and direct API adapters.
  A valid subscription/key is necessary. At most one request every 330 seconds
  per installation (across circles); a persisted quota timestamp survives normal
  restarts. This is deliberately conservative for the 10,000/month Community
  plan. It is **not** a live continuous regional feed at this quota; old positions
  disappear, rather than being presented as live. Check your provider billing
  limits and usage from other clients before enabling. See
  [Developer Hub](https://www.adsbexchange.com/community/developer-hub/).
  The installed service stores its pacing timestamp in
  `/var/lib/metarmap-aircraft`; desktop previews store it beside their config.
  Never run multiple installations against the same paid API key without
  allocating separate budgets. Neither paid adapter is enabled by default.

The map merges positions by hex identifier, retaining the newest received
position; anonymous/non-ICAO IDs remain distinct from standard ICAO addresses.
Position age is bounded at 120 seconds, with no extrapolation. Missing or
unavailable aircraft are **not** evidence of clear airspace. Aircraft speed is
ground speed, direction is track, and altitude is barometric when available.
Trails are sampled received positions, not reconstructed trajectories.

The private setup portal stores the keys and receiver URLs in its local
configuration. They are never returned by the guest or board snapshot APIs.
Guest sharing is separately opt-in per source; confirm provider permission
and attribution obligations before publishing any network data. Local receiver
sharing is also off by default. Do not expose the setup/admin port publicly.
If the provider is unavailable, weather and hardware keep running. This is
for informational visualization, not traffic separation or navigation.
