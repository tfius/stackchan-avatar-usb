# StackChan AVATAR.USB

Local control for the **M5Stack StackChan** robot over a USB cable: live camera, mic, speaker, head control,
and **on-device face tracking** with an expressive face — driven from a browser page or a small REST API on
your Mac. No cloud, no app, no WiFi needed.

```
 StackChan (ESP32-S3)                          Mac
┌──────────────────────────────┐   USB    ┌────────────────────────────┐
│ AVATAR.USB app               │◄────────►│ server/ (aiohttp)          │──► browser UI  http://localhost:12800
│  face tracker (ESP-DL, core1)│ framed   │  REST · MJPEG · WAV · SSE  │──► ctl.py, scripts, local models
│  eyes/mouth/LED animation    │ binary   │  live tuning, telemetry    │
│  camera · mic · speaker      │ protocol └────────────────────────────┘
└──────────────────────────────┘   (WiFi works too, as a fallback link)
```

## What it does

**On the robot (AVATAR.USB app)**
- **Face tracking on the device** — ESP-DL face detection on the second core and the
  [stackchan-gaze](https://github.com/lawrencewzen/stackchan-gaze) 50 Hz eye/neck pursuit. Toggle with the
  `track` pill on the screen or from the browser; the setting survives reboots.
- **A face that shows what the robot is doing**

  | State | Eyes | Mouth |
  |---|---|---|
  | No face (searching) | random look-around glances, cool blue | "hmm" wobble |
  | Tracking | wide, leading toward the face, icy white | slightly open, leaning toward you |
  | Zeroed in | on you; colour blooms in (generative, see below) | **smiles for 2 s**, then calm |
  | Just lost you | look toward where you went, doubtful, amber flicker | surprised "o" |
  | Speaking | — | **lip sync** to the audio level |
  | No Mac connected | sleepy | slow breathing; wakes up happy when the Mac connects |

  When it zeroes in, it also shows a little photo of your face on screen for a few seconds.

  Blinks run in every state. On every lock the eye colour moves on by the golden angle and rolls a random
  pattern (slow drift, two-tone breathing, slow rainbow, or odd eyes), so it is never the same twice. The body
  LEDs mirror the eye colour. Red/cyan dots show when the camera / microphone are streaming to the Mac.
- **Looking for people** when nobody is in view, in this order:
  1. *Motion* — it glances toward anything that moves (frame differencing while the head is still).
  2. *Memory* — it revisits the spots where it has found faces before (learned while zeroed in, saved across
     reboots, frequent and recent spots first).
  3. *Sweep* — a slow scan over the whole ±115° yaw range at three heights, repeated every 5 minutes.
- **Dancing to music** — the microphone listens for beats on the robot. When nobody was found and music plays,
  it dances. The head traces generative curves locked to a beat clock (figure-eights, circles, knots that morph
  into new random shapes at irregular times, with time "squeezed" into each beat for a suave feel, and short
  freezes in which it listens — so its own servo noise never counts as music). The robot also splits what it
  hears into bass, low-mid, mid and high: size follows loudness and bass,
  eyes that grow with the volume, pulse and dip on the beat, drift in colour with the tempo and jump every bar,
  winks every 8th beat, a mouth that sings with the bass and pops on sharp beats, matching LEDs and a little
  equalizer on screen. A **♪ dance** chip pops up whenever music is heard (tracking on or off) — tap to dance
  right away or to stop. The browser's **Hearing** panel shows the live bands, loudness, beats and tempo.
- **Camera, microphone and speaker over USB**; the home button hides itself (swipe up from the bottom edge).

**On the Mac (`server/`)**
- Browser UI: live video with the face box, landmarks and motion vectors drawn on top, head pad and sliders,
  click-to-look, mic monitor, text-to-speech, tracking toggle and look-ahead, live tracker statistics.
- REST API, MJPEG stream, WAV recording and server-sent events for scripts and local AI models.
- Live tuning of every robot setting from the page's **Tuning** panel (or `ctl.py track tune`), no reflashing.
- The video overlay also shows remembered face spots (purple), motion (orange), the phase (searching, locked,
  checking known spots, looking at motion, sweeping, dancing) and the detected music tempo.

## Requirements

- **M5Stack StackChan** (CoreS3 based), USB-C data cable
- macOS (Linux should work; the scripts look for `/dev/cu.usbmodem*` — pass the port explicitly elsewhere)
- Python 3.10+
- [ESP-IDF v6.1](https://docs.espressif.com/projects/esp-idf/en/v6.1/esp32s3/get-started/index.html)
  installed in `~/esp/esp-idf` (or set `IDF_PATH`)

## Install

```bash
git clone https://github.com/tfius/stackchan-avatar-usb.git
cd stackchan-avatar-usb
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Firmware

> **Back up first.** The robot's NVS partition holds its servo zero calibration and identity. Never erase or
> full-flash it; `flash.sh` writes only the app and the OTA selector.

```bash
cd firmware
./backup.sh                 # once: saves the whole 16 MB flash to stackchan-backup-<date>.bin
./build.sh                  # clones upstream StackChan @ 8d3675f, applies patches/, fetches deps, builds
./flash.sh                  # app + otadata only
```

The firmware is kept as a patch series on top of upstream M5Stack StackChan (`firmware/patches/`), so this repo
stays small and the upstream history stays intact. After flashing, the robot restarts into the launcher:
open **AVATAR.USB**.

To restore the factory state: `esptool --chip esp32s3 write-flash 0 stackchan-backup-<date>.bin`.

## Run

```bash
cd server
./run.sh start              # background; also: stop | restart | status | logs | fg
open http://localhost:12800/
```

The server finds the robot on `/dev/cu.usbmodem*` by itself (`--usb /dev/cu.usbmodemXXX` or `--usb off` to
override). Turn the camera on in the page, then click **Tracking**.

**WiFi (optional).** The same app also connects over WiFi, so you can unplug the cable. Set WiFi and the server
address once over BLE (robot on *Setup → Wi-Fi → Change Wi-Fi → Next*):

```bash
.venv/bin/python tools/ble_config.py wifi "MySSID" "password"
.venv/bin/python tools/ble_config.py server http://$(ipconfig getifaddr en0):12800
```

The UI/API only answer the Mac itself; for other devices start the server with `--token SECRET` and open
`http://<mac>:12800/?token=SECRET` once.

## Command line

```bash
cd server
../.venv/bin/python ctl.py status
../.venv/bin/python ctl.py camera on              # then: snap out.jpg
../.venv/bin/python ctl.py move --yaw 300 --pitch 500
../.venv/bin/python ctl.py speak "hello"          # macOS `say` -> robot speaker, with lip sync
../.venv/bin/python ctl.py say "hello"            # text bubble
../.venv/bin/python ctl.py track on               # on | off | status
../.venv/bin/python ctl.py track tune adapt_boost=1.6 eye_sat=0.6
../.venv/bin/python ctl.py track dance on         # on | off | auto (only while music is heard)
../.venv/bin/python ctl.py events                 # live JSON events (faces, stats, ...)
```

## API

| Method | Path | Body / query | |
|---|---|---|---|
| GET | `/api/status` | | robot state, latest face sample and tracker stats |
| POST | `/api/move` | `{yaw?, pitch?, speed?}` | absolute pose, 0.1°: yaw -1280..1280, pitch 30..870 |
| POST | `/api/nudge` | `{yaw?, pitch?, speed?}` | relative move |
| POST | `/api/home` | | yaw 0, pitch 45° |
| POST | `/api/camera` | `{on}` | JPEG stream on/off |
| POST | `/api/stream` | `{fps?, quality?, half?}` | stream settings; `half` = 160×120 (default, cheap for the robot) |
| POST | `/api/mic` | `{on}` | mic stream (int16 mono 24 kHz) |
| POST | `/api/say` | `{text, name?}` | text bubble |
| POST | `/api/speak` | `{text, voice?}` | text-to-speech on the robot speaker |
| POST | `/api/play` | audio file body | play WAV/MP3/AIFF/M4A on the robot |
| POST | `/api/avatar` | `{leftEye?, rightEye?, mouth?}` | raw face control |
| POST | `/api/track` | `{enabled?, tune?, dance?}` | face tracking on/off, live tuning, `dance`: `on`/`off`/`auto` |
| POST | `/api/link` | `{prefer}` | `auto` / `usb` / `wifi` |
| POST | `/api/usb` | `{release}` | free the USB port (for flashing) / take it back |
| GET | `/api/frame.jpg` | | latest frame |
| GET | `/api/stream.mjpg` | | MJPEG (VLC, ffmpeg, OpenCV) |
| GET | `/api/record.wav` | `?seconds=5` | record mic audio |
| GET | `/api/events` | | server-sent events: `face` (~20 Hz), `track` (1 Hz), state changes |

**Local models.** `server/robot.py` has a `Robot` with three topics — `frames` (JPEG), `audio` (PCM) and
`events` — that in-process code can subscribe to, or work over HTTP: read `/api/stream.mjpg` /
`/api/record.wav`, act through `/api/move`, `/api/speak`. The `name` field in face events is reserved for face
recognition.

## Tracker tuning (live)

Set with `ctl.py track tune key=value …` or `POST /api/track {"tune": {...}}`; current values come back in
`/api/status` → `track.tune`. They reset on reboot (defaults are in `face_tracker.h`).

| Key | Default | |
|---|---|---|
| `ctrl` | 0 | 0 = original stackchan-gaze controller, 1 = experimental Kalman + velocity feed-forward |
| `adapt_boost` | 1.0 | >1 pursues harder while the face is far off centre (original behaviour near centre) |
| `edge_coast_tau` | 0.09 | keep turning this long (s) when the face left through an edge the head was turning to |
| `omega_yaw` / `omega_pitch` | 8.4 / 6.6 | pursuit bandwidth (rad/s) |
| `accel_yaw` / `accel_pitch` | 3600 / 2400 | acceleration limit (0.1°/s²) |
| `rate_yaw` / `rate_pitch` | 1600 / 1050 | speed limit (0.1°/s) |
| `cap_lag_ms` | 25 | frame → exposure time offset used for head-motion compensation |
| `mnp_half` | 1 | run the face refinement on the 160×120 image (faster, same quality); 0 = 320×240 |
| `lock_photo` | 1 | show a face photo on screen when it zeroes in |
| `attend` / `motion_thresh` | 1 / 18 | glance toward motion while no face is visible / per-cell change that counts as motion |
| `recall_after_s` | 4 | no face this long → revisit remembered face spots (0 = off) |
| `sweep_after_s` / `sweep_every_s` / `sweep_rate` | 15 / 300 / 400 | then sweep the whole range, repeat interval, speed (0.1°/s) |
| `dance` | 1 | dance to music after a search found nobody (0 = off; the chip still works) |
| `dance_size` / `dance_lead_ms` | 1.0 / 80 | size of the dance moves / how far ahead of the beat they run (servo lag) |
| `exp_level` | -1 | camera max auto-exposure level 0..3 (lower = faster, sharper, darker); -1 = driver default |
| `vision_core` / `vision_prio` | 1 / 1 | where the detector runs |
| `eye_color` / `eye_sat` / `eye_leds` | 1 / 1.0 / 1 | generative eye colours, how colourful, mirror on body LEDs |
| `kf_q`, `kf_r`, `ff_gain`, `damping`, `lookahead_s`, `vel_deadband`, `coast_hold_s`, `coast_tau`, `edge_push` | | Kalman mode (`ctrl=1`) |

The page's tracking panel shows vision fps, per-stage timings (brightness, conversion, search, refinement),
the measured camera frame period, control-loop rate and the busiest robot tasks.

## Tools

| | |
|---|---|
| `tools/ble_config.py` | set WiFi / server URL over BLE, read WiFi status |
| `tools/calib_lag.py` | measures the camera delay and real field of view: sit still while it nods the head |
| `tools/track_sim.py` | offline closed-loop simulation of the tracker (latency, noise, misses, servo lag) to compare controllers |
| `tools/track_tune.py` | coordinate-descent search of controller settings against the simulator |
| `tools/fw_info.py` | which firmware is in each OTA slot |
| `tools/fake_robot.py` | a fake robot for testing the server without hardware (WiFi protocol) |

## Protocol

Over USB every frame is `[A5 5A 53 43] [type:1] [len:4 BE] [payload] [crc32:4 LE over type..payload]`; over
WiFi the same `[type][len][payload]` travels in WebSocket messages. Types are in `server/robot.py`
(`DataType`). Additions to the upstream protocol: `0x1C` mic PCM, `0x1D` speaker PCM, `0x1E` stream config
`[interval ms:u16][quality:u8][scale:u8]`, `0x1F` face-tracker JSON (robot → Mac), `0x20` tracker control JSON
(Mac → robot). The robot only streams while it hears the Mac's ping (every 2 s).

## Troubleshooting

- **No video in the browser** — make sure AVATAR.USB is open on the robot and the Camera button is on; reload
  the page. The server re-requests the stream when the robot comes back after a restart.
- **`flash.sh`: "No serial data received"** — the robot's USB is stuck; restart the robot and run it again.
- **Robot shows a sleepy face** — it does not hear the Mac: is the server running and the cable a data cable?
- **USB goes silent / flashing fails after the robot sat in the launcher** — upstream power saving puts it to
  sleep after 5 minutes there, which drops USB. Tap the screen or restart it. Inside AVATAR.USB it stays awake.
- **Head hunts or drifts** — `ctl.py track tune ctrl=0 adapt_boost=1.0` restores the original controller.

## Credits

Built on [M5Stack StackChan](https://github.com/m5stack/StackChan) and
[stackchan-gaze](https://github.com/lawrencewzen/stackchan-gaze) (both MIT). See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## License

MIT — see [LICENSE](LICENSE). The patches keep the upstream copyright headers of the files they change.
