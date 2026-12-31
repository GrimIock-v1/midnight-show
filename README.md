# Midnight Show for WLED

A dependency-free Python 3.12 web app that previews and streams a custom New Year's show over DDP (UDP 4048). No WLED firmware modification, MQTT, music files, or external Internet service is required at runtime. The original fantasy-handbook UI uses a parchment palette and local Cormorant Garamond (Latin subset) and Lora fonts under the SIL Open Font License; licenses are in static/fonts. No fonts or artwork are downloaded at runtime.

## Install on Unraid from source

1. Extract this ZIP into a directory with the project files, for example `/mnt/user/appdata/midnight-show-source`. Ensure the Dockerfile and compose.yaml are in that directory.
2. Open the Unraid terminal and run:

   ```sh
   cd /mnt/user/appdata/midnight-show-source
   docker compose up -d --build
   ```

   If Unraid doesn't have the Compose plugin, build and run using standard Docker instead (do not run both):

   ```sh
   cd /mnt/user/appdata/midnight-show-source
   docker build -t midnight-show:local .
   mkdir -p /mnt/user/appdata/midnight-show
   docker run -d --name midnight-show --restart unless-stopped \
     -p 8099:8099 -e TZ=America/Vancouver \
     -v /mnt/user/appdata/midnight-show:/data midnight-show:local
   ```

3. Open the web interface on your Unraid server at port 8099.
4. Use **Find WLED** in the WLED controllers section or enter your Digi-Quad's IP manually. The defaults are 188 lower roof pixels and 196 upper roof pixels, in that order, totaling 384. Verify against WLED's logical count. Enable the optional Digi-Uno, enter its IP, and replace its placeholder 50 pixels with the actual count. Add other WLED controllers (including Dig-Next-2) using Add controller; set the real LED count and ensure powered outputs are enabled. Add runs as needed. Enter optional hidden logical pixel indexes only if appropriate for your current LED map.
5. Save settings, click **Check controller setup**, preview the show, then perform a real-light test while watching the house.

The Docker image build requires access to Docker Hub for `python:3.12-slim` unless it is already cached. Port 8099 is a chosen default; change the host mapping if another service uses it.

## Install or update from GitHub Container Registry (GHCR)

The GitHub Actions workflow builds the Docker image, runs the unit tests and performs an HTTP health smoke test. A successful build on main publishes:

- `ghcr.io/grimiock-v1/midnight-show:latest`
- `ghcr.io/grimiock-v1/midnight-show:sha-<commit>` (immutable-by-convention build tag)

For a **private** package, authenticate on Unraid using a GitHub classic personal access token with only the required `read:packages` scope. Enter the token when Docker prompts; do not put the token in the terminal command or template.

```sh
docker login ghcr.io -u YOUR_GITHUB_USERNAME
```

If the package has deliberately been made public, the pull does not require login.

Copy `unraid/my-midnight-show.xml` into `/boot/config/plugins/dockerMan/templates-user/` on Unraid, then choose it from Docker > Add Container. The port is 8099 and settings persist under `/mnt/user/appdata/midnight-show`. The local-build template is also provided separately at `unraid/my-midnight-show-local.xml`; if installing that version, copy it under the name `my-midnight-show.xml` and build the local image first.

If a local version is already installed, back up the appdata and edit the existing container's repository to the GHCR image instead of creating a second container with the same name/port. The Docker tab can check for new images after the first published build. Avoid updating or restarting while an armed or running show is imminent.

The registry image is private by default; visibility can be adjusted independently from the source repository. Never commit controller addresses, appdata/config.json, or registry credentials.

## Find WLED controllers

Open **WLED controllers**, check the suggested subnet (for example `10.0.0.0/24`), and click **Find WLED**. The app suggests a /24 based on an existing controller address or the IPv4 address used to open the web UI. If you open it by hostname, or the lights use a different subnet, enter their network manually. Only private IPv4 subnets of /24 or smaller are accepted. Scans use parallel read-only WLED JSON info requests on HTTP port 80; no lights are changed, and Docker bridge networking works when the container can reach the LAN.

Each result shows the device name, IP, firmware version, logical pixel count and active realtime status. Use **Assign to existing…** and **Use IP** to update the address of a mapped controller without changing its runs or hidden pixels. **Add disabled** creates a new controller with the reported count; verify its layout and enable it manually. Already-configured addresses are identified rather than added again. Save settings to persist the changes. In particular, do not enable a Digi-Uno separately if your Digi-Quad is already forwarding pixels to it.

Powered-off devices, controllers on unreachable VLANs, devices using a nonstandard HTTP port, or slow responses may not be discovered; enter their IP manually if needed. Discovery does not run while a show is armed or running.

## WLED configuration and electrical precautions

- Keep the controllers and pixels powered, including any relay-controlled supply, throughout the one-minute warning, countdown and celebration. An unpowered controller cannot receive DDP.
- In WLED **Config > Sync Interfaces**, confirm direct/realtime LED input is enabled, realtime timeout is finite (e.g. 2,500 ms, not 65,000), offset is zero and main-segment-only is off. Make sure live data override is off. Exact labels vary by firmware.
- Stop other live DDP/E1.31/Art-Net senders such as xLights or LEDFX; the app refuses to start if WLED reports an active realtime stream. If your Digi-Quad controls a Digi-Uno through another active network pixel stream, temporarily stop that stream before sending separately to each device. Ordinary WLED sync notifications are distinct, but test for interference.
- Disable or move your usual midnight off timer for New Year's Eve if it interrupts the show, especially if it cuts relay power. Set the normal behavior to resume after the show.
- Preserve WLED's electrical current limits and keep the app brightness conservative. Software RGB scaling is not a measurement or replacement for fuses/wiring/power supplies. The default is 35%. Leave Force max brightness off if you want WLED's normal brightness to remain an additional cap. The preview is indicative, not a calibrated representation of real LED output.
- The controller check verifies exact logical LED count via HTTP; a successful check does not prove UDP reception. The manual test confirms actual output and run direction.
- The app sends DDP only: no saved presets, API brightness values, LED mappings, or WLED configuration are edited. Stopping the stream lets WLED exit realtime mode after its configured timeout and resume its own state/timers. Allow that timeout after a stop; the app does not switch off your lights or force a specific preset.
- Tune synchronized RGB white flashes in the Show settings panel. Default: local flashbulbs and a club drop. During the first two seconds, up to 13 small white bursts pop at different positions on each controller, expand and fade. The next phase uses saturated moving colour bands on a 128 BPM visual beat; no audio is played or detected. The local pop rate is independent of synchronized whole-strip accents, which retain a 0.75-second minimum interval. The previous synchronized press-camera and regular pulse styles remain selectable. Select Throughout the celebration for flashes across the colour chases and comet storm as well. The strength slider is relative to the master brightness cap; set it to 0% to disable flashes. Do not use flashing effects around photosensitive viewers; warn people nearby and test at conservative brightness. Keep WLED current limits and power supplies within their rated limits, especially during all-white output.

## Midnight schedule

The timezone defaults to **America/Vancouver** and the date defaults to January 1 of the next year when the config is first created. Verify the date and local time shown in the UI. BC uses permanent UTC−07:00 following its March 2026 change; the app explicitly handles that timezone even if a container or browser has older timezone data.

- Celebration starts at the chosen local date and time, normally Jan 1 00:00.
- With the one-minute warning enabled (default), controllers are checked starting 68 seconds before the target. Three centre-out cyan, magenta and gold sweeps begin at T−60 seconds, lasting six seconds. A steady low gold glow holds until the final ten-second countdown. The same DDP stream continues through midnight, avoiding a second realtime takeover. Disable the warning to start at T−10 instead. Make sure the lights are already powered normally before the first cue.
- Click **Save settings**, then **Arm midnight show**. You can close the web page.
- The host must remain running with correct system time. The scheduler is one-shot; it disarms before sending to avoid replaying after a restart. If missed, it disarms instead of surprising you later. A failed controller check cancels the whole show; fix the problem and arm again.
- Test in advance. For a short scheduled rehearsal, choose a time at least two minutes in the future; afterward change the date back to January 1 and re-arm.

## What the show does

Optional one-minute centre-out warning and steady gold ready glow, 10-second gold countdown, localized camera bursts, club beat drop, opposing prismatic chases, comet trails, gold/silver finale and fade. Adjust flash style (local camera + drop, synchronized camera, or regular), local pop rate (3–7 per second), intro length (1–3 seconds), maximum spread (3–15 pixels, automatically limited on small strips), local tail (150–400 ms), visual beat (100–150 BPM), later synchronized accent interval (0.75–5 seconds), hold (100–400 ms), synchronized flash tail (150–1000 ms), placement, colour speed (50–200%) and intensity (50–150%). Faster flash intervals shorten the fade as needed to keep separate flashes. Local camera pops use distinct, disjoint areas of each controller, do not cross individual run boundaries, and never animate hidden or verified relay channels. The local opening and club drop do not send synchronized full-strip white hits. Later synchronized white accents follow the chosen placement; all LED output remains under the master brightness cap. Fast localized flashes can still provoke photosensitive reactions. Do not expose susceptible viewers or use distracting lighting toward road traffic. Colour controls do not change the countdown or phase lengths. Save settings before previewing or running. Existing saved configurations using the previous default synchronized flashbulb style migrate to the new local camera + drop style; explicit regular pulses remain regular. After saving with the new version, all three styles remain selectable. Other existing brightness, tuning, schedules and controller mappings are preserved. The one-minute warning is unchanged. The preview includes the full sequence; jump to the warning, final countdown, midnight or club drop for a quick inspection. Live manual tests use the full enabled sequence. Celebration length is adjustable from 20–180 seconds, stream FPS from 10–40, and RGB brightness from 1–100%. Per-controller runs concatenate in the declared pixel order. Run reverse changes direction; hidden pixels are sent black. The optional roof drawing is schematic, not derived from a house photo.

Preview and live streaming share the same Python animation engine. The preview never sends any DDP.

## Check controller setup

Save settings, stop any test, and click **Check controller setup** in Live controls. It performs read-only requests to the saved controller addresses, including disabled entries that have an IP. It compares the WLED logical count against the Midnight Show runs and checks realtime override, existing live streams, receive-realtime settings, main-segment-only mode, LED offset, timeout, brightness, gamma, available Wi-Fi/current information and LED output ranges. It identifies virtual network outputs that point at another directly enabled controller, such as a Digi-Quad forwarding to a Digi-Uno. It doesn't change WLED settings, write to its configuration, or send DDP. Only selected fields and findings, not the full WLED config or credentials, are returned or logged.

An **error** flags a definite issue such as a mismatched pixel count or realtime override; **review** flags possible issues and settings that could not be read (for example PIN-protected config); **passed** means no detected issues, not proof that wiring, colour order, network delivery, current limits or physical mapping are correct. A real-light test remains necessary. The scheduled show checks state and output types before streaming; binary power relay outputs must be explicitly confirmed, and cannot be animated.

For a whole-strip DDP test, verify **Config → Sync Interfaces**: Receive UDP realtime enabled, main segment only disabled, realtime offset 0 unless intentional, and live override off. DDP uses UDP 4048; the E1.31/Art-Net port field does not need to be changed to 4048. Keep deliberate LED maps and electrical current limits, and check your WLED main brightness if the effect is too dim.

## Power relay outputs and read-only diagnostics

A WLED type-40 On/Off output is a binary control channel, not an RGB light, and is not necessarily the power relay. QuinLED Dig-Next-2 power relays are normally managed by the dedicated Multi-Relay usermod, separate from LED outputs (see the [QuinLED Multi-Relay guide](https://quinled.info/dig-next-2-multi-relay-guide/)). Setup checks report the binary output GPIO when available, as well as available dedicated relay/usermod information; confirm what the binary output actually controls before assigning it. If a known output powers the same LEDs, enter its zero-based logical index in **Power relay pixels**, keep it in the logical pixel count, and do not put it in Hidden pixels. For example, an 86-LED strip plus a verified power relay at 86 uses 87 logical pixels. No relay is assigned automatically, and a controller with detected unassigned binary outputs is blocked from streaming. For configured relay channels, the app verifies reported binary outputs (type 40), requires WLED to already be on with realtime override off, and requires direct addressing (main segment only off, offset zero, Respect LED maps off, DMX start address 1 when reported). If the config cannot be read, confirmed relay output streaming is blocked. Older or protected controllers with no configured relay and unreadable config have unverified output types; verify them manually before testing.

Power relay pixels send a constant ON signal throughout countdown, colour effects, flashes and fade, separate from the LED brightness cap, and are masked in the preview. The stream never uses animated or hidden values for these channels. WLED resumes its prior state after the realtime timeout; the app cannot guarantee physical relay state or power during network interruptions. Do not assign any relay that controls an unrelated device.

There is no separate live relay test. Use **Check controller setup**, which only reads WLED JSON and reports selected information; it does not send pixel data, change power, or toggle relays. Keep the relay active through normal WLED operation, and do not use the show on an unverified binary output or relay assignment. If LEDs or power flicker during live output, stop and inspect the controller before retrying.

## Troubleshooting

Open **Troubleshooting & logs** under Live controls. The log reports the result of each controller check, then per-controller DDP frame, coloured-frame and UDP datagram counts, current phase, lit and coloured pixels, and peak RGB channel bytes at phase boundaries and about every five seconds. These are the actual bytes submitted to the network, not delivery confirmations. The log is also printed to the Docker container output (Unraid Docker tab → container icon → Logs). In-memory logs retain the last 200 events until the container restarts.

While a live test is running, click **Read WLED status**. The app queries the configured, enabled controllers' read-only `/json/si` endpoint and logs realtime mode, source IP, logical LED count, WLED brightness (0–255), live override, Wi-Fi RSSI, firmware version and other available fields. `null` means a firmware did not supply that field. `live:true` with the expected source and DDP mode suggests reception, but cannot establish whether every packet arrived. If coloured pixels are being sent but the strip only shows white flashes, check WLED brightness, realtime override (normally 0), other senders, configured LED count/type, and power settings. Test one device at a time at conservative brightness and try 10–15 FPS before raising it. Use **Copy logs** to share the result for troubleshooting. The diagnostic read never changes WLED settings or sends pixel data.


```sh
docker logs -f midnight-show
docker inspect --format '{{.State.Health.Status}}' midnight-show
```

If connections fail, open the controller's IP from your LAN. Ensure Docker's bridge network can route to the WLED devices, no VLAN/client isolation blocks them, and UDP 4048 is reachable. If Wi-Fi stutters, reduce FPS to 15–20. Reserve addresses in your router.

This is intentionally a private LAN app without accounts. Do not port-forward it or expose it through a public reverse proxy; anyone who can access it can control the configured lights.

To remove the container without deleting settings:

```sh
docker compose down
```

Or, for plain Docker: `docker rm -f midnight-show`. Configuration persists at `/mnt/user/appdata/midnight-show/config.json`.

## Run locally without Docker

With Python 3.12 and system timezone data installed:

```sh
CONFIG_PATH=./config.json PORT=8099 python3 app.py
```

Tests: `python3 -m unittest discover -s tests -v`.

Protocol references: https://kno.wled.ge/interfaces/ddp/ and https://kno.wled.ge/features/settings/.
