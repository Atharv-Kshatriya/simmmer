// Simmmer logger core: everything that does not touch hardware.
// Plain C++11, no Arduino headers, so it is unit-tested on a laptop (`pio test -e native`).
//
// The row format is the contract with the server (simmmer/api.py, parse_rows):
//   device_id,seq,ts_utc,ta_c,rh_pct,tg_c,vbat_v,fw
//   SIM-01,1234,2027-01-12T04:30:00Z,31.25,45.1,36.80,3.95,1.0.0
// A missing sensor value is written as "nan"; the server stores it as NULL.
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <string>
#include <vector>

namespace simmmer {

// 2026-01-01T00:00:00Z. The server rejects anything older as "clock never set".
const uint32_t EARLIEST_VALID_EPOCH = 1767225600UL;

struct Reading {
  std::string device_id;
  uint32_t seq;
  uint32_t epoch;      // seconds since 1970-01-01 UTC
  float ta_c;          // air temperature (SHT31)
  float rh_pct;        // relative humidity (SHT31)
  float tg_c;          // black-globe temperature (DS18B20)
  float vbat_v;        // battery voltage
  std::string fw;      // firmware version, "-sim" suffix for simulated sensors
};

// "2027-01-12T04:30:00Z"
std::string iso8601(uint32_t epoch);

// True if the clock has been set (after 2026-01-01).
bool clockValid(uint32_t epoch);

// Device ids go into a URL-free JSON body and the CSV; keep them boring.
bool validDeviceId(const std::string& id);

// Fixed-precision number, or "nan" if the value is missing or absurd.
std::string fmt(float v, int decimals);

// One CSV line, no trailing newline.
std::string formatRow(const Reading& r);

// {"device_id":"SIM-01","rows":["...","..."]}
std::string buildBody(const std::string& device_id, const std::vector<std::string>& rows);

// --- outbox chunking -------------------------------------------------------------------

// Something that hands out lines one at a time (an SD file on the device, a vector in tests).
class LineSource {
 public:
  virtual ~LineSource() {}
  virtual bool next(std::string& line) = 0;   // false at end
  virtual size_t position() const = 0;        // byte offset just after the last line read
};

struct Chunk {
  std::vector<std::string> rows;
  size_t end_pos;      // where the next chunk starts; save this only after a 2xx
};

// Up to max_rows non-empty lines, stopping early once the JSON body would pass max_bytes.
Chunk nextChunk(LineSource& src, size_t max_rows, size_t max_bytes);

// --- what to do with an HTTP answer ----------------------------------------------------

enum UploadAction {
  ADVANCE,       // 2xx: rows are stored (or were duplicates); move the outbox position on
  RETRY_LATER,   // network error, timeout, 429, 5xx: keep rows, try next cycle
  STOP_AUTH,     // 401/403: token or device id wrong; keep rows, stop trying this cycle
  STOP_REJECTED  // other 4xx: request itself is bad; keep rows (never drop data), flag it
};

UploadAction classify(int http_code);
const char* actionName(UploadAction a);

// --- timing and power ------------------------------------------------------------------

// Seconds to sleep so the next wake lands on the next whole minute (1..60).
// With no valid clock, just sleep the full period minus the time already spent awake.
uint32_t sleepSeconds(uint32_t epoch, bool clock_ok, uint32_t awake_ms, uint32_t period_s);

// Battery voltage from the ADC pin through a divider (100k/100k → ratio 2.0).
float vbatFromMilliVolts(uint32_t pin_mv, float divider_ratio);

// Wi-Fi uses ~150 mA for several seconds. Skip it when the cell is nearly flat,
// so the logger keeps measuring to the SD card for as long as possible.
// On USB power the divider reads ~0 V or the pin floats: treat < 1 V as "no battery fitted".
bool batteryAllowsWifi(float vbat_v, float min_v);

// Upload on every `every`-th wake; also try right after a cold boot (seq == 0),
// and keep trying every few wakes while the clock is unset.
bool shouldConnect(uint32_t seq, uint32_t every, bool clock_ok);

// After a power loss the RAM counter restarts. Continue from the last saved value
// plus one full save interval so seq never goes backwards.
uint32_t recoverSeq(uint32_t saved_seq, uint32_t save_every);

}  // namespace simmmer
