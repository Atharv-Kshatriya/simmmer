// Copy this file to simmmer_config.h (same folder) and fill it in. simmmer_config.h is git-ignored:
// it holds the device token and Wi-Fi password and must never be committed.
//
// While only this example exists, the firmware builds and logs to the SD card
// but does not upload.
#pragma once

// From `simmmer add-device --device-id SIM-07` (the token is printed once).
#define DEVICE_ID     "SIM-07"
#define DEVICE_TOKEN  "replace-with-the-token-printed-by-add-device"

#define WIFI_SSID     "site-or-hotspot-ssid"
#define WIFI_PASS     "password"

// Production: https://<API_DOMAIN>/v1/readings
#define API_URL       "https://api.example.org/v1/readings"

// Bench test against `simmmer serve --host 0.0.0.0` on a laptop in the same Wi-Fi:
//   #define API_URL "http://192.168.1.20:8000/v1/readings"
//   #define ALLOW_PLAIN_HTTP
// Never ship a logger with ALLOW_PLAIN_HTTP: the token would travel unencrypted.

// Root certificate of the API's TLS chain. Caddy uses Let's Encrypt, whose root is
// ISRG Root X1: https://letsencrypt.org/certs/isrgrootx1.pem (paste the whole PEM).
static const char ROOT_CA[] = R"(-----BEGIN CERTIFICATE-----
paste ISRG Root X1 here
-----END CERTIFICATE-----)";
