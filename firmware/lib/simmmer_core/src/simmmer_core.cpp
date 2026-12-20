#include "simmmer_core.h"

#include <math.h>
#include <stdio.h>

namespace simmmer {

// Days since 1970-01-01 → civil date (Howard Hinnant's algorithm), so no gmtime() is needed.
static void civilFromDays(int32_t z, int& y, unsigned& m, unsigned& d) {
  z += 719468;
  const int32_t era = (z >= 0 ? z : z - 146096) / 146097;
  const unsigned doe = static_cast<unsigned>(z - era * 146097);
  const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  const unsigned mp = (5 * doy + 2) / 153;
  d = doy - (153 * mp + 2) / 5 + 1;
  m = mp < 10 ? mp + 3 : mp - 9;
  y = static_cast<int>(yoe) + era * 400 + (m <= 2 ? 1 : 0);
}

std::string iso8601(uint32_t epoch) {
  int y;
  unsigned mo, d;
  civilFromDays(static_cast<int32_t>(epoch / 86400UL), y, mo, d);
  uint32_t s = epoch % 86400UL;
  char b[24];
  snprintf(b, sizeof b, "%04d-%02u-%02uT%02lu:%02lu:%02luZ", y, mo, d,
           (unsigned long)(s / 3600), (unsigned long)(s / 60 % 60), (unsigned long)(s % 60));
  return std::string(b);
}

bool clockValid(uint32_t epoch) { return epoch >= EARLIEST_VALID_EPOCH; }

bool validDeviceId(const std::string& id) {
  if (id.empty() || id.size() > 64) return false;
  for (size_t i = 0; i < id.size(); ++i) {
    char c = id[i];
    bool ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
              c == '-' || c == '_';
    if (!ok) return false;
  }
  return true;
}

std::string fmt(float v, int decimals) {
  // Sensor libraries return NaN on failure; DS18B20 returns -127 when unplugged.
  if (isnan(v) || isinf(v) || v < -60.0f || v > 150.0f) return "nan";
  char b[16];
  snprintf(b, sizeof b, "%.*f", decimals, static_cast<double>(v));
  return std::string(b);
}

std::string formatRow(const Reading& r) {
  char seq[12];
  snprintf(seq, sizeof seq, "%lu", (unsigned long)r.seq);
  std::string out;
  out.reserve(72);
  out += r.device_id; out += ',';
  out += seq;         out += ',';
  out += iso8601(r.epoch); out += ',';
  out += fmt(r.ta_c, 2);   out += ',';
  out += fmt(r.rh_pct, 1); out += ',';
  out += fmt(r.tg_c, 2);   out += ',';
  out += fmt(r.vbat_v, 2); out += ',';
  out += r.fw;
  return out;
}

static void appendJsonString(std::string& out, const std::string& s) {
  out += '"';
  for (size_t i = 0; i < s.size(); ++i) {
    char c = s[i];
    if (c == '"' || c == '\\') { out += '\\'; out += c; }
    else if (static_cast<unsigned char>(c) < 0x20) { /* drop control chars (\r etc.) */ }
    else out += c;
  }
  out += '"';
}

std::string buildBody(const std::string& device_id, const std::vector<std::string>& rows) {
  std::string out = "{\"device_id\":";
  appendJsonString(out, device_id);
  out += ",\"rows\":[";
  for (size_t i = 0; i < rows.size(); ++i) {
    if (i) out += ',';
    appendJsonString(out, rows[i]);
  }
  out += "]}";
  return out;
}

static std::string trim(const std::string& s) {
  size_t a = 0, b = s.size();
  while (a < b && (s[a] == ' ' || s[a] == '\r' || s[a] == '\n' || s[a] == '\t')) ++a;
  while (b > a && (s[b - 1] == ' ' || s[b - 1] == '\r' || s[b - 1] == '\n' || s[b - 1] == '\t')) --b;
  return s.substr(a, b - a);
}

Chunk nextChunk(LineSource& src, size_t max_rows, size_t max_bytes) {
  Chunk c;
  c.end_pos = src.position();
  size_t bytes = 40;                       // {"device_id":"...","rows":[]}
  std::string line;
  while (c.rows.size() < max_rows && src.next(line)) {
    line = trim(line);
    if (line.empty()) { c.end_pos = src.position(); continue; }
    if (!c.rows.empty() && bytes + line.size() + 3 > max_bytes) {
      // This line goes in the next chunk; end_pos stays before it, so it is re-read.
      return c;
    }
    bytes += line.size() + 3;
    c.rows.push_back(line);
    c.end_pos = src.position();
  }
  return c;
}

UploadAction classify(int code) {
  if (code >= 200 && code < 300) return ADVANCE;
  if (code == 401 || code == 403) return STOP_AUTH;
  if (code == 408 || code == 429 || code >= 500 || code <= 0) return RETRY_LATER;
  return STOP_REJECTED;
}

const char* actionName(UploadAction a) {
  switch (a) {
    case ADVANCE: return "advance";
    case RETRY_LATER: return "retry-later";
    case STOP_AUTH: return "stop-auth";
    default: return "stop-rejected";
  }
}

uint32_t sleepSeconds(uint32_t epoch, bool clock_ok, uint32_t awake_ms, uint32_t period_s) {
  if (clock_ok && period_s == 60) {
    return 60 - (epoch % 60);              // 1..60, wakes at about hh:mm:00
  }
  uint32_t spent = awake_ms / 1000;
  return spent + 1 < period_s ? period_s - spent : 1;
}

float vbatFromMilliVolts(uint32_t pin_mv, float divider_ratio) {
  return static_cast<float>(pin_mv) * divider_ratio / 1000.0f;
}

bool batteryAllowsWifi(float vbat_v, float min_v) {
  if (isnan(vbat_v) || vbat_v < 1.0f) return true;   // USB powered, no cell on the divider
  return vbat_v >= min_v;
}

bool shouldConnect(uint32_t seq, uint32_t every, bool clock_ok) {
  if (seq == 0) return true;
  if (!clock_ok) return seq % 5 == 0;
  return every > 0 && seq % every == 0;
}

uint32_t recoverSeq(uint32_t saved_seq, uint32_t save_every) { return saved_seq + save_every; }

}  // namespace simmmer
