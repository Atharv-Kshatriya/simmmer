# Simmmer logger firmware (ESP32)

Every minute the logger wakes, reads the black globe (DS18B20), air temperature and humidity (SHT31-D) and the battery, writes one CSV row to the microSD card and goes back to deep sleep. Every 15 minutes it also connects to Wi-Fi, corrects its clock by NTP and uploads the queued rows to the server.

Wiring is in [`docs/PHYSICAL_PROTOTYPE_GUIDE.md` §5.2](../docs/PHYSICAL_PROTOTYPE_GUIDE.md); the pins in `src/main.cpp` match it.

## Files

| Path | What it is |
|---|---|
| `src/main.cpp` | Hardware: sensors, SD card, clock, Wi-Fi, upload, deep sleep |
| `lib/simmmer_core/` | Everything else (row format, upload chunks, retry rules, timing). No Arduino code, so it is tested on a laptop |
| `include/simmmer_config.example.h` | Template for the per-logger settings. Copy it to `include/simmmer_config.h` (git-ignored) |
| `test/test_core/` | Unit tests for the core |
| `test/golden/` | The exact rows and upload body the firmware sends. The server's tests (`tests/test_firmware_contract.py`) check that it accepts them |

## Build and flash

Install [PlatformIO](https://platformio.org/) (the VS Code extension, or `pip install platformio`).

```powershell
cd firmware
copy include\simmmer_config.example.h include\simmmer_config.h    # then edit: device id, token, Wi-Fi, URL, root certificate
pio run -e esp32dev -t upload                      # hold BOOT if it stalls on "Connecting..."
pio device monitor                                 # one CSV row per minute
```

Get the device id and token from the server: `simmmer add-device --device-id SIM-07`. The token is printed once.

Without `simmmer_config.h` the firmware still builds and logs to the SD card, but it never uploads, and it says so on the serial monitor.

## Test without the sensors

| Build | Needs | Use it to |
|---|---|---|
| `pio test -e native` | a laptop with gcc | check the row format, chunking, retry and timing rules |
| `pio run -e esp32dev_sim -t upload` | a bare ESP32 board | check Wi-Fi, clock sync, buffering and upload, with invented readings |
| `pio run -e esp32dev -t upload` | the full logger | the real thing |

The simulated build tags every row with a `-sim` firmware version (for example `1.0.0-sim`) and stores the queue in the board's internal flash instead of an SD card. **Register a separate device id for it** so simulated rows never mix with a real site's data.

### Bench test against your laptop

1. Start the server so the board can reach it: `simmmer serve --host 0.0.0.0 --port 8000`.
2. In `simmmer_config.h`, set `API_URL` to `http://<laptop-ip>:8000/v1/readings` and add `#define ALLOW_PLAIN_HTTP`.
3. Flash, watch the serial monitor, then check `GET /v1/devices/<id>/status` or the review screen.
4. **Remove `ALLOW_PLAIN_HTTP` before the logger goes to a site.** Over plain HTTP the token travels unencrypted.

## What happens when things go wrong

| Situation | What the firmware does |
|---|---|
| Wi-Fi down for days | Rows wait in `/outbox.csv` on the SD card. When Wi-Fi returns, up to 2,000 rows go per cycle until the queue is empty |
| Server down, 429 or 5xx | Keeps the rows and tries again in 15 minutes |
| Wrong token (401/403) | Keeps the rows and stops for this cycle. Fix `simmmer_config.h` and reflash; nothing is lost |
| Upload succeeds but the answer is lost | The chunk is sent again next time. The server ignores duplicates |
| Clock lost (coin cell dead, first boot) | Connects at once to set the time by NTP. Until then rows go to `/unsynced.csv`, not the upload queue, because the server would reject them |
| Power loss | The row counter (`seq`) continues from `/state.txt`, so it never goes backwards |
| Battery below 3.45 V | Keeps logging to the SD card but skips Wi-Fi |
| A sensor unplugged | That value is written as `nan` and stored as empty on the server; the other values still count |
| SD card or network call hangs | The watchdog reboots the board after 90 s |

On the SD card:
- `/YYYYMMDD.csv`: the permanent daily log (UTC dates). Keep these; they are the record.
- `/outbox.csv`, `/outbox.pos`: the upload queue and how far it has been sent.
- `/state.txt`: the last saved row counter.
- `/unsynced.csv`: rows logged before the clock was set.

## Row format (firmware v1)

```
device_id,seq,ts_utc,ta_c,rh_pct,tg_c,vbat_v,fw
SIM-07,1234,2027-01-12T04:30:00Z,31.25,45.1,36.80,3.95,1.0.0
```

Timestamps are UTC. On USB power without a cell, `vbat_v` reads close to 0, and that is normal.
