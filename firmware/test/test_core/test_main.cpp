// Core logic tests, run on the laptop: `pio test -e native` (from firmware/).
// The golden files in test/golden/ are also parsed by the server's test suite
// (tests/test_firmware_contract.py), so firmware and server cannot drift apart.
#include <math.h>
#include <stdio.h>
#include <unity.h>

#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include "simmmer_core.h"

using namespace simmmer;

void setUp() {}
void tearDown() {}

static std::string readFile(const char* name) {
  const char* dirs[] = {"test/golden/", "firmware/test/golden/", "../test/golden/", "../../test/golden/"};
  for (size_t i = 0; i < sizeof dirs / sizeof dirs[0]; ++i) {
    std::ifstream f((std::string(dirs[i]) + name).c_str(), std::ios::binary);
    if (f) {
      std::stringstream ss;
      ss << f.rdbuf();
      return ss.str();
    }
  }
  TEST_FAIL_MESSAGE("golden file not found; run the tests from firmware/");
  return "";
}

static std::vector<std::string> goldenRows() {
  std::vector<std::string> out;
  std::istringstream in(readFile("rows.txt"));
  std::string l;
  while (std::getline(in, l)) if (!l.empty()) out.push_back(l);
  return out;
}

static std::vector<Reading> sampleReadings() {
  Reading a = {"SIM-01", 1234, 1799728200UL, 31.25f, 45.1f, 36.8f, 3.95f, "1.0.0"};
  Reading b = {"SIM-01", 1235, 1799728260UL, NAN, NAN, 36.75f, 3.95f, "1.0.0"};          // SHT31 failed
  Reading c = {"SIM-01", 0, 1835481599UL, -2.5f, 100.0f, -127.0f, 0.0f, "1.0.0-sim"};   // globe unplugged
  std::vector<Reading> v;
  v.push_back(a);
  v.push_back(b);
  v.push_back(c);
  return v;
}

// ---------------------------------------------------------------- contract with the server

void test_rows_match_golden() {
  std::vector<std::string> g = goldenRows();
  std::vector<Reading> r = sampleReadings();
  TEST_ASSERT_EQUAL(g.size(), r.size());
  for (size_t i = 0; i < r.size(); ++i) TEST_ASSERT_EQUAL_STRING(g[i].c_str(), formatRow(r[i]).c_str());
}

void test_body_matches_golden() {
  std::string want = readFile("body.json");
  while (!want.empty() && (want[want.size() - 1] == '\n' || want[want.size() - 1] == '\r')) want.erase(want.size() - 1);
  TEST_ASSERT_EQUAL_STRING(want.c_str(), buildBody("SIM-01", goldenRows()).c_str());
}

// ---------------------------------------------------------------- formatting

void test_iso8601() {
  TEST_ASSERT_EQUAL_STRING("1970-01-01T00:00:00Z", iso8601(0).c_str());
  TEST_ASSERT_EQUAL_STRING("2026-01-01T00:00:00Z", iso8601(EARLIEST_VALID_EPOCH).c_str());
  TEST_ASSERT_EQUAL_STRING("2028-02-29T23:59:59Z", iso8601(1835481599UL).c_str());
  TEST_ASSERT_EQUAL_STRING("2106-02-07T06:28:15Z", iso8601(0xFFFFFFFFUL).c_str());
}

void test_clock_validity() {
  TEST_ASSERT_FALSE(clockValid(946684800UL));          // DS3231 reset value: 2000-01-01
  TEST_ASSERT_FALSE(clockValid(EARLIEST_VALID_EPOCH - 1));
  TEST_ASSERT_TRUE(clockValid(EARLIEST_VALID_EPOCH));
}

void test_missing_values_are_nan() {
  TEST_ASSERT_EQUAL_STRING("nan", fmt(NAN, 2).c_str());
  TEST_ASSERT_EQUAL_STRING("nan", fmt(INFINITY, 2).c_str());
  TEST_ASSERT_EQUAL_STRING("nan", fmt(-127.0f, 2).c_str());   // DallasTemperature "disconnected"
  TEST_ASSERT_EQUAL_STRING("nan", fmt(185.0f, 2).c_str());    // DS18B20 power-on value is 85, still fine
  TEST_ASSERT_EQUAL_STRING("85.00", fmt(85.0f, 2).c_str());
  TEST_ASSERT_EQUAL_STRING("0.0", fmt(0.0f, 1).c_str());
}

void test_device_id_rules() {
  TEST_ASSERT_TRUE(validDeviceId("SIM-07"));
  TEST_ASSERT_TRUE(validDeviceId("site_3-A"));
  TEST_ASSERT_FALSE(validDeviceId(""));
  TEST_ASSERT_FALSE(validDeviceId("SIM 07"));
  TEST_ASSERT_FALSE(validDeviceId("SIM,07"));
  TEST_ASSERT_FALSE(validDeviceId("a\"b"));
  TEST_ASSERT_FALSE(validDeviceId(std::string(65, 'x')));
}

void test_json_escaping() {
  std::vector<std::string> rows;
  rows.push_back("a\"b\\c\r");
  TEST_ASSERT_EQUAL_STRING("{\"device_id\":\"X\",\"rows\":[\"a\\\"b\\\\c\"]}", buildBody("X", rows).c_str());
  TEST_ASSERT_EQUAL_STRING("{\"device_id\":\"X\",\"rows\":[]}", buildBody("X", std::vector<std::string>()).c_str());
}

// ---------------------------------------------------------------- outbox chunking

class VectorSource : public LineSource {
 public:
  explicit VectorSource(const std::vector<std::string>& lines) : lines_(lines), i_(0) {}
  bool next(std::string& line) override {
    if (i_ >= lines_.size()) return false;
    line = lines_[i_++];
    return true;
  }
  size_t position() const override { return i_; }   // "byte offset" = line index here
  void seek(size_t p) { i_ = p; }

 private:
  std::vector<std::string> lines_;
  size_t i_;
};

void test_chunks_cover_every_row_once() {
  std::vector<std::string> lines;
  for (int i = 0; i < 450; ++i) {
    char b[16];
    snprintf(b, sizeof b, "row%03d", i);
    lines.push_back(b);
    if (i % 100 == 0) lines.push_back("");             // blank lines are skipped
  }
  VectorSource src(lines);
  std::vector<std::string> got;
  size_t pos = 0;
  int chunks = 0;
  for (;;) {
    src.seek(pos);
    Chunk c = nextChunk(src, 200, 1 << 20);
    if (c.rows.empty()) break;
    TEST_ASSERT_TRUE(c.rows.size() <= 200);
    got.insert(got.end(), c.rows.begin(), c.rows.end());
    pos = c.end_pos;
    ++chunks;
  }
  TEST_ASSERT_EQUAL(3, chunks);
  TEST_ASSERT_EQUAL(450, got.size());
  TEST_ASSERT_EQUAL_STRING("row000", got.front().c_str());
  TEST_ASSERT_EQUAL_STRING("row449", got.back().c_str());
}

void test_chunk_respects_byte_limit_without_losing_rows() {
  std::vector<std::string> lines(10, std::string(60, 'x'));
  VectorSource src(lines);
  size_t pos = 0, total = 0;
  for (;;) {
    src.seek(pos);
    Chunk c = nextChunk(src, 200, 200);                 // room for only ~2 rows
    if (c.rows.empty()) break;
    TEST_ASSERT_TRUE(buildBody("SIM-01", c.rows).size() <= 220);
    total += c.rows.size();
    pos = c.end_pos;
  }
  TEST_ASSERT_EQUAL(10, total);
}

void test_failed_chunk_is_resent() {
  // A non-2xx answer means end_pos is not saved: re-reading from the old position
  // must give exactly the same rows.
  std::vector<std::string> lines;
  lines.push_back("a");
  lines.push_back("b");
  lines.push_back("c");
  VectorSource src(lines);
  Chunk first = nextChunk(src, 2, 1 << 20);
  src.seek(0);
  Chunk again = nextChunk(src, 2, 1 << 20);
  TEST_ASSERT_EQUAL(first.rows.size(), again.rows.size());
  TEST_ASSERT_EQUAL_STRING(first.rows[1].c_str(), again.rows[1].c_str());
}

// ---------------------------------------------------------------- upload decisions

void test_http_classification() {
  TEST_ASSERT_EQUAL(ADVANCE, classify(200));
  TEST_ASSERT_EQUAL(STOP_AUTH, classify(401));
  TEST_ASSERT_EQUAL(STOP_AUTH, classify(403));
  TEST_ASSERT_EQUAL(RETRY_LATER, classify(429));
  TEST_ASSERT_EQUAL(RETRY_LATER, classify(502));
  TEST_ASSERT_EQUAL(RETRY_LATER, classify(-1));          // HTTPClient connection refused
  TEST_ASSERT_EQUAL(RETRY_LATER, classify(-11));         // HTTPClient read timeout
  TEST_ASSERT_EQUAL(STOP_REJECTED, classify(422));
}

void test_when_to_connect() {
  TEST_ASSERT_TRUE(shouldConnect(0, 15, true));          // cold boot: report in at once
  TEST_ASSERT_FALSE(shouldConnect(7, 15, true));
  TEST_ASSERT_TRUE(shouldConnect(30, 15, true));
  TEST_ASSERT_TRUE(shouldConnect(5, 15, false));         // clock unset: try every 5 min
  TEST_ASSERT_FALSE(shouldConnect(6, 15, false));
}

void test_battery_guard() {
  TEST_ASSERT_TRUE(batteryAllowsWifi(3.9f, 3.45f));
  TEST_ASSERT_FALSE(batteryAllowsWifi(3.4f, 3.45f));
  TEST_ASSERT_TRUE(batteryAllowsWifi(0.05f, 3.45f));     // USB powered, no cell
  TEST_ASSERT_TRUE(batteryAllowsWifi(NAN, 3.45f));
  TEST_ASSERT_FLOAT_WITHIN(0.001f, 3.95f, vbatFromMilliVolts(1975, 2.0f));
}

void test_sleep_lands_on_the_minute() {
  TEST_ASSERT_EQUAL(60, sleepSeconds(1799728200UL, true, 2000, 60));        // woke at :00
  TEST_ASSERT_EQUAL(58, sleepSeconds(1799728202UL, true, 2000, 60));
  TEST_ASSERT_EQUAL(1, sleepSeconds(1799728259UL, true, 2000, 60));
  TEST_ASSERT_EQUAL(57, sleepSeconds(0, false, 3500, 60));                  // no clock: period - awake
  TEST_ASSERT_EQUAL(1, sleepSeconds(0, false, 90000, 60));
}

void test_seq_never_goes_backwards() {
  TEST_ASSERT_EQUAL(115, recoverSeq(100, 15));
}

int main(int, char**) {
  UNITY_BEGIN();
  RUN_TEST(test_rows_match_golden);
  RUN_TEST(test_body_matches_golden);
  RUN_TEST(test_iso8601);
  RUN_TEST(test_clock_validity);
  RUN_TEST(test_missing_values_are_nan);
  RUN_TEST(test_device_id_rules);
  RUN_TEST(test_json_escaping);
  RUN_TEST(test_chunks_cover_every_row_once);
  RUN_TEST(test_chunk_respects_byte_limit_without_losing_rows);
  RUN_TEST(test_failed_chunk_is_resent);
  RUN_TEST(test_http_classification);
  RUN_TEST(test_when_to_connect);
  RUN_TEST(test_battery_guard);
  RUN_TEST(test_sleep_lands_on_the_minute);
  RUN_TEST(test_seq_never_goes_backwards);
  return UNITY_END();
}
