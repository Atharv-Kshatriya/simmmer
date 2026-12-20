// Simmmer logger firmware (ESP32 DevKit).
//
// Every minute: wake → read globe, air temperature, humidity, battery → append one CSV row to
// the SD card → every 15th wake, connect Wi-Fi, correct the clock by NTP and upload the queue
// → deep sleep until the next whole minute.
//
// The SD card is the record. Uploads are a copy: if Wi-Fi is down for days, rows wait in
// /outbox.csv and go up later. The server ignores duplicates, so resending is always safe.
//
// Build `esp32dev_sim` to test with a bare ESP32 board: no sensors, no SD card, no RTC.
// Readings are invented, tagged "-sim" in the firmware field, and queued in internal flash.

#include <Arduino.h>
#include <FS.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <esp_arduino_version.h>
#include <esp_sleep.h>
#include <esp_system.h>
#include <esp_task_wdt.h>
#include <sys/time.h>
#include <time.h>

#ifdef SIMULATE_SENSORS
#include <LittleFS.h>
#else
#include <Adafruit_SHT31.h>
#include <DallasTemperature.h>
#include <OneWire.h>
#include <RTClib.h>
#include <SD.h>
#include <SPI.h>
#include <Wire.h>
#endif

// A unique file name on purpose: the ESP32 framework ships several headers called
// "config.h", and __has_include("config.h") finds one of those instead of ours.
#if __has_include("simmmer_config.h")
#include "simmmer_config.h"
#else
#include "simmmer_config.example.h"
#define USING_EXAMPLE_CONFIG 1
#endif

#include "simmmer_core.h"

using namespace simmmer;

#ifndef FW_VERSION
#define FW_VERSION "dev"
#endif

// --- pins (docs/BUILD_GUIDE.md §3.3, docs/PHYSICAL_PROTOTYPE_GUIDE.md §5.2) ---------------
#define PIN_SDA      21
#define PIN_SCL      22
#define PIN_ONEWIRE  4
#define PIN_SD_CS    5
#define PIN_VBAT     34
#define VBAT_RATIO   2.0f      // 100k / 100k divider

// --- behaviour ---------------------------------------------------------------------------
#define SAMPLE_S            60
#define UPLOAD_EVERY        15       // wakes between uploads (15 min)
#define CHUNK_ROWS          200
#define CHUNK_BYTES         16384
#define MAX_CHUNKS_PER_WAKE 10       // 2,000 rows; a long backlog drains over a few cycles
#define UPLOAD_BUDGET_MS    45000    // stop uploading after this long awake
#define WIFI_TIMEOUT_MS     10000
#define HTTP_TIMEOUT_MS     15000
#define WIFI_MIN_VBAT       3.45f    // below this, keep logging but skip Wi-Fi
#define WDT_TIMEOUT_S       90       // a hung SD card or socket reboots the board

static const char* OUTBOX   = "/outbox.csv";
static const char* POSFILE  = "/outbox.pos";
static const char* STATE    = "/state.txt";
static const char* UNSYNCED = "/unsynced.csv";

RTC_DATA_ATTR uint32_t seq = 0;          // survives deep sleep, not power loss
RTC_DATA_ATTR bool seqRecovered = false;

static fs::FS* store = nullptr;

#ifndef SIMULATE_SENSORS
static Adafruit_SHT31 sht;
static OneWire ow(PIN_ONEWIRE);
static DallasTemperature globe(&ow);
static RTC_DS3231 rtc;
static bool rtcOk = false;
#endif

// ----------------------------------------------------------------------------- watchdog

static void startWatchdog() {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  esp_task_wdt_config_t cfg = {};
  cfg.timeout_ms = WDT_TIMEOUT_S * 1000;
  cfg.trigger_panic = true;
  if (esp_task_wdt_reconfigure(&cfg) != ESP_OK) esp_task_wdt_init(&cfg);
#else
  esp_task_wdt_init(WDT_TIMEOUT_S, true);
#endif
  esp_task_wdt_add(nullptr);
}

// ----------------------------------------------------------------------------- clock

static void setSystemTime(uint32_t epoch) {
  struct timeval tv = {static_cast<time_t>(epoch), 0};
  settimeofday(&tv, nullptr);              // TLS certificate checks use the system clock
}

// The DS3231 keeps time through power loss on its coin cell. Fall back to the ESP32's own
// clock (kept through deep sleep only) if the module is missing or lost its time.
static uint32_t readClock(bool& ok) {
#ifndef SIMULATE_SENSORS
  if (rtcOk && !rtc.lostPower()) {
    uint32_t e = rtc.now().unixtime();
    if (clockValid(e)) {
      setSystemTime(e);
      ok = true;
      return e;
    }
  }
#endif
  uint32_t e = static_cast<uint32_t>(time(nullptr));
  ok = clockValid(e);
  return e;
}

static bool ntpSync() {
  configTime(0, 0, "pool.ntp.org", "time.google.com", "time.cloudflare.com");
  struct tm tmv;
  if (!getLocalTime(&tmv, 5000)) return false;
  uint32_t e = static_cast<uint32_t>(time(nullptr));
  if (!clockValid(e)) return false;
#ifndef SIMULATE_SENSORS
  if (rtcOk) {
    uint32_t r = rtc.now().unixtime();
    if (rtc.lostPower() || (r > e ? r - e : e - r) > 1) rtc.adjust(DateTime(e));
  }
#endif
  return true;
}

// ----------------------------------------------------------------------------- storage

static bool mountStorage() {
#ifdef SIMULATE_SENSORS
  if (!LittleFS.begin(true)) return false;   // format on first use
  store = &LittleFS;
#else
  if (!SD.begin(PIN_SD_CS)) return false;
  store = &SD;
#endif
  return true;
}

static void appendLine(const char* path, const std::string& line) {
  File f = store->open(path, FILE_APPEND);
  if (f) {
    f.print(line.c_str());
    f.print('\n');
    f.close();
  }
}

static uint32_t readNumber(const char* path, uint32_t fallback) {
  File f = store->open(path, FILE_READ);
  if (!f) return fallback;
  String s = f.readStringUntil('\n');
  f.close();
  s.trim();
  return s.length() ? static_cast<uint32_t>(strtoul(s.c_str(), nullptr, 10)) : fallback;
}

static void writeNumber(const char* path, uint32_t v) {
  File f = store->open(path, FILE_WRITE);  // FILE_WRITE truncates on ESP32
  if (f) {
    f.println(v);
    f.close();
  }
}

class FileLines : public LineSource {
 public:
  explicit FileLines(File& f) : f_(f) {}
  bool next(std::string& line) override {
    if (!f_.available()) return false;
    String s = f_.readStringUntil('\n');
    line.assign(s.c_str(), s.length());
    return true;
  }
  size_t position() const override { return const_cast<File&>(f_).position(); }

 private:
  File& f_;
};

// ----------------------------------------------------------------------------- sensors

struct Sample {
  float ta, rh, tg, vbat;
};

static float readVbat() {
  return vbatFromMilliVolts(analogReadMilliVolts(PIN_VBAT), VBAT_RATIO);
}

#ifdef SIMULATE_SENSORS
// Kitchen-like day in IST: cool morning, hot early afternoon. Clearly fake ("-sim" rows).
static Sample readSensors(uint32_t epoch) {
  float h = ((epoch + 19800) % 86400) / 3600.0f;           // local hour, UTC+5:30
  float wave = sinf((h - 8.0f) / 24.0f * 2.0f * PI);
  float noise = (static_cast<int>(esp_random() % 41) - 20) / 100.0f;
  Sample s;
  s.ta = 29.0f + 5.0f * wave + noise;
  s.rh = 52.0f - 6.0f * wave;
  s.tg = s.ta + 3.5f + 1.5f * wave;
  s.vbat = 4.05f;
  return s;
}
#else
static bool shtOk = false;
static uint32_t globeRequestedMs = 0;

static void startSensors() {
  Wire.begin(PIN_SDA, PIN_SCL);
  shtOk = sht.begin(0x44);
  rtcOk = rtc.begin();
  globe.begin();
  globe.setResolution(12);
  globe.setWaitForConversion(false);       // ~750 ms conversion runs while we do other work
  globe.requestTemperatures();
  globeRequestedMs = millis();
}

static Sample readSensors(uint32_t /*epoch*/) {
  Sample s;
  s.ta = shtOk ? sht.readTemperature() : NAN;
  s.rh = shtOk ? sht.readHumidity() : NAN;
  uint32_t waited = millis() - globeRequestedMs;
  if (waited < 760) delay(760 - waited);
  s.tg = globe.getDeviceCount() ? globe.getTempCByIndex(0) : NAN;
  if (s.tg == DEVICE_DISCONNECTED_C) s.tg = NAN;
  s.vbat = readVbat();
  return s;
}
#endif

// ----------------------------------------------------------------------------- upload

static bool configLooksReal() {
#ifdef USING_EXAMPLE_CONFIG
  return false;
#else
  return validDeviceId(DEVICE_ID) && strlen(DEVICE_TOKEN) >= 20 &&
         strstr(DEVICE_TOKEN, "replace") == nullptr;
#endif
}

static int post(const std::string& body) {
  String url = API_URL;
  HTTPClient http;
  http.setTimeout(HTTP_TIMEOUT_MS);
  http.setConnectTimeout(WIFI_TIMEOUT_MS);
  WiFiClientSecure tls;
  WiFiClient plain;
  if (url.startsWith("https://")) {
    tls.setCACert(ROOT_CA);
    if (!http.begin(tls, url)) return -1;
  } else {
#ifdef ALLOW_PLAIN_HTTP
    if (!http.begin(plain, url)) return -1;
#else
    Serial.println("upload: API_URL must be https:// (define ALLOW_PLAIN_HTTP only for bench tests)");
    return -2;
#endif
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("Authorization", String("Bearer ") + DEVICE_TOKEN);
  int code = http.POST(reinterpret_cast<uint8_t*>(const_cast<char*>(body.data())), body.size());
  if (code > 0 && (code < 200 || code >= 300)) {
    Serial.printf("upload: HTTP %d %s\n", code, http.getString().substring(0, 120).c_str());
  }
  http.end();
  return code;
}

// Returns true when the whole queue has been delivered.
static bool uploadOutbox(uint32_t wakeStartMs) {
  File f = store->open(OUTBOX, FILE_READ);
  if (!f) return true;                     // nothing queued
  size_t pos = readNumber(POSFILE, 0);
  if (pos > f.size()) pos = 0;             // stale position file: resend (duplicates are fine)
  FileLines src(f);
  size_t sent = 0;
  for (int i = 0; i < MAX_CHUNKS_PER_WAKE && millis() - wakeStartMs < UPLOAD_BUDGET_MS; ++i) {
    f.seek(pos);
    Chunk c = nextChunk(src, CHUNK_ROWS, CHUNK_BYTES);
    if (c.rows.empty()) {
      f.close();
      store->remove(OUTBOX);
      store->remove(POSFILE);
      Serial.printf("upload: queue empty, %u rows sent\n", static_cast<unsigned>(sent));
      return true;
    }
    int code = post(buildBody(DEVICE_ID, c.rows));
    UploadAction a = classify(code);
    if (a != ADVANCE) {
      Serial.printf("upload: %s (code %d), %u rows kept for later\n", actionName(a), code,
                    static_cast<unsigned>(c.rows.size()));
      f.close();
      return false;
    }
    pos = c.end_pos;
    writeNumber(POSFILE, pos);
    sent += c.rows.size();
  }
  f.close();
  Serial.printf("upload: %u rows sent, more waiting for the next cycle\n", static_cast<unsigned>(sent));
  return false;
}

static bool wifiConnect() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < WIFI_TIMEOUT_MS) delay(200);
  return WiFi.status() == WL_CONNECTED;
}

static void wifiOff() {
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
}

// ----------------------------------------------------------------------------- main

static void banner(bool storageOk) {
  Serial.printf("\nSimmmer logger %s%s  device %s\n", FW_VERSION,
#ifdef SIMULATE_SENSORS
                "-sim (SIMULATED SENSORS)",
#else
                "",
#endif
                DEVICE_ID);
  Serial.printf("storage %s, upload to %s\n", storageOk ? "ok" : "FAILED", API_URL);
#ifndef SIMULATE_SENSORS
  Serial.printf("SHT31 %s, DS18B20 %d found, DS3231 %s\n", shtOk ? "ok" : "MISSING",
                globe.getDeviceCount(), rtcOk ? (rtc.lostPower() ? "lost time" : "ok") : "MISSING");
#endif
  if (!configLooksReal()) {
    Serial.println("config: example or placeholder values; logging only, NO uploads. "
                   "Copy include/simmmer_config.example.h to include/simmmer_config.h and fill it in.");
  }
}

void setup() {
  uint32_t t0 = millis();
  Serial.begin(115200);
  startWatchdog();
  bool cold = esp_reset_reason() != ESP_RST_DEEPSLEEP;

#ifndef SIMULATE_SENSORS
  startSensors();
#endif
  bool storageOk = mountStorage();
  if (cold) banner(storageOk);

  if (!seqRecovered && storageOk) {        // power was lost: continue the counter
    uint32_t saved = readNumber(STATE, UINT32_MAX);
    if (saved != UINT32_MAX) seq = recoverSeq(saved, UPLOAD_EVERY);
    seqRecovered = true;
  }

  bool clockOk = false;
  uint32_t epoch = readClock(clockOk);
  Sample s = readSensors(epoch);
  float vbat = s.vbat;

  bool canUpload = storageOk && configLooksReal() && batteryAllowsWifi(vbat, WIFI_MIN_VBAT);
  bool connect = canUpload && shouldConnect(seq, UPLOAD_EVERY, clockOk);

  // An unset clock makes every row useless to the server, so fix it before logging.
  bool wifiUp = false;
  if (connect && !clockOk) {
    wifiUp = wifiConnect();
    if (wifiUp && ntpSync()) epoch = readClock(clockOk);
  }

  Reading r;
  r.device_id = DEVICE_ID;
  r.seq = seq;
  r.epoch = epoch;
  r.ta_c = s.ta;
  r.rh_pct = s.rh;
  r.tg_c = s.tg;
  r.vbat_v = vbat;
#ifdef SIMULATE_SENSORS
  r.fw = std::string(FW_VERSION) + "-sim";
#else
  r.fw = FW_VERSION;
#endif
  std::string row = formatRow(r);
  Serial.println(row.c_str());

  if (storageOk) {
    if (clockOk) {
      char daily[16];
      std::string d = iso8601(epoch);      // YYYY-MM-DD...
      snprintf(daily, sizeof daily, "/%.4s%.2s%.2s.csv", d.c_str(), d.c_str() + 5, d.c_str() + 8);
      appendLine(daily, row);
      appendLine(OUTBOX, row);
    } else {
      appendLine(UNSYNCED, row);           // kept for the record; the server would reject it
    }
  }

  if (connect) {
    if (!wifiUp) wifiUp = wifiConnect();
    if (wifiUp) {
      if (ntpSync()) epoch = readClock(clockOk);
      if (clockOk) uploadOutbox(t0);
    } else {
      Serial.println("wifi: not connected; rows stay queued");
    }
    writeNumber(STATE, seq);
  }
  if (wifiUp || connect) wifiOff();
  seq++;

  uint32_t sleepS = sleepSeconds(static_cast<uint32_t>(time(nullptr)), clockOk, millis() - t0, SAMPLE_S);
  Serial.flush();
  esp_task_wdt_delete(nullptr);
  esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(sleepS) * 1000000ULL);
  esp_deep_sleep_start();
}

void loop() {}
