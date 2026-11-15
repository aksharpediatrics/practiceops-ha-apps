#include "sd_logger.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <memory>

#include <dirent.h>
#include <sys/stat.h>

#include "driver/sdspi_host.h"
#include "driver/spi_common.h"
#include "esp_http_server.h"
#include "esp_vfs_fat.h"

#include "esphome/core/hal.h"
#include "esphome/core/log.h"

namespace esphome::sd_logger {

static const char *const TAG = "sd_logger";
static const char *const MOUNT = "/sd";
static constexpr spi_host_device_t HOST = SPI3_HOST;  // VSPI on the original ESP32: GPIO18/19/23/5 by default
static constexpr uint32_t RETRY_MS = 60000;
static constexpr uint32_t SPACE_EVERY_MS = 600000;
static constexpr size_t CHUNK = 1024;

void SdLogger::setup() {
  for (size_t i = 0; i < this->columns_.size(); i++) {
    this->columns_[i].sensor->add_on_state_callback([this, i](float) { this->columns_[i].updated_ms = millis(); });
  }
  this->set_card_ok_(this->mount_());
  this->last_mount_try_ms_ = millis();
  this->base_->init();
  this->base_->add_handler(this);
}

bool SdLogger::mount_() {
  if (!this->bus_ready_) {
    spi_bus_config_t bus = {};
    bus.mosi_io_num = this->mosi_pin_;
    bus.miso_io_num = this->miso_pin_;
    bus.sclk_io_num = this->clk_pin_;
    bus.quadwp_io_num = -1;
    bus.quadhd_io_num = -1;
    bus.max_transfer_sz = 4000;
    esp_err_t err = spi_bus_initialize(HOST, &bus, SDSPI_DEFAULT_DMA);
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
      ESP_LOGE(TAG, "SPI bus failed to start: %s", esp_err_to_name(err));
      return false;
    }
    this->bus_ready_ = true;
  }
  sdmmc_host_t host = SDSPI_HOST_DEFAULT();
  host.slot = HOST;
  sdspi_device_config_t slot = SDSPI_DEVICE_CONFIG_DEFAULT();
  slot.gpio_cs = static_cast<gpio_num_t>(this->cs_pin_);
  slot.host_id = HOST;
  esp_vfs_fat_sdmmc_mount_config_t config = {};
  config.format_if_mount_failed = false;  // never wipe a card that has a record on it
  config.max_files = 4;
  config.allocation_unit_size = 16 * 1024;
  esp_err_t err = esp_vfs_fat_sdspi_mount(MOUNT, &host, &slot, &config, &this->card_);
  if (err != ESP_OK) {
    this->card_ = nullptr;
    if (err == ESP_FAIL) {
      ESP_LOGW(TAG, "The SD card isn't FAT32 (format it as FAT32 on a computer)");
    } else {
      ESP_LOGW(TAG, "No SD card found (%s); trying again in a minute", esp_err_to_name(err));
    }
    return false;
  }
  uint64_t mb = static_cast<uint64_t>(this->card_->csd.capacity) * this->card_->csd.sector_size / (1024 * 1024);
  ESP_LOGI(TAG, "SD card ready: %s, %llu MB", this->card_->cid.name, static_cast<unsigned long long>(mb));
  this->last_space_ms_ = 0;
  return true;
}

void SdLogger::unmount_() {
  if (this->card_ != nullptr && this->readers_.load() == 0) {
    esp_vfs_fat_sdcard_unmount(MOUNT, this->card_);
    this->card_ = nullptr;
  }
}

void SdLogger::set_card_ok_(bool ok) {
  this->ok_ = ok;
  if (this->card_ok_sensor_ != nullptr)
    this->card_ok_sensor_->publish_state(ok);
  if (ok)
    this->update_free_space_();
}

void SdLogger::update_free_space_() {
  if (this->free_space_sensor_ == nullptr || this->card_ == nullptr)
    return;
  uint64_t total = 0, free = 0;
  if (esp_vfs_fat_info(MOUNT, &total, &free) == ESP_OK)
    this->free_space_sensor_->publish_state(static_cast<float>(free / (1024 * 1024)));
  this->last_space_ms_ = millis();
}

void SdLogger::loop() {
  const uint32_t ms = millis();
  if (ms - this->last_check_ms_ < 1000)
    return;
  this->last_check_ms_ = ms;

  if (!this->ok_ && ms - this->last_mount_try_ms_ >= RETRY_MS) {
    this->last_mount_try_ms_ = ms;
    this->unmount_();
    this->set_card_ok_(this->mount_());
  }
  if (this->ok_ && ms - this->last_space_ms_ >= SPACE_EVERY_MS)
    this->update_free_space_();

  ESPTime now = this->time_->now();
  if (!now.is_valid()) {
    if (!this->warned_no_time_) {
      ESP_LOGW(TAG, "Waiting for the clock (the real-time clock or Wi-Fi) before writing readings");
      this->warned_no_time_ = true;
    }
    return;
  }
  const int64_t slot = static_cast<int64_t>(now.timestamp) / this->interval_s_;
  if (slot == this->last_slot_)
    return;
  this->last_slot_ = slot;
  if (!this->ok_)
    return;  // no card: this line can't be kept
  ESPTime at = ESPTime::from_epoch_local(static_cast<time_t>(slot * this->interval_s_));
  if (this->write_line_(at)) {
    this->lines_written_++;
  } else {
    ESP_LOGW(TAG, "Couldn't write to the SD card (removed or full?); trying again in a minute");
    this->unmount_();
    this->set_card_ok_(false);
  }
}

bool SdLogger::write_line_(const ESPTime &at) {
  char path[40];
  snprintf(path, sizeof(path), "%s/%04u", MOUNT, at.year);
  mkdir(path, 0775);  // already there is fine
  snprintf(path, sizeof(path), "%s/%04u/%02u", MOUNT, at.year, at.month);
  mkdir(path, 0775);
  snprintf(path, sizeof(path), "%s/%04u/%02u/%02u.CSV", MOUNT, at.year, at.month, at.day_of_month);

  struct stat st;
  const bool fresh = stat(path, &st) != 0;
  FILE *f = fopen(path, "a");
  if (f == nullptr)
    return false;
  if (fresh) {
    fputs("local_time,utc_offset", f);
    for (const auto &c : this->columns_)
      fprintf(f, ",%s", c.name.c_str());
    fputs("\n", f);
  }
  const int32_t offset = ESPTime::timezone_offset() / 60;  // minutes east of UTC (-300 in winter here)
  const int32_t off = std::abs(offset);
  fprintf(f, "%04u-%02u-%02u %02u:%02u:%02u,%c%02d:%02d", at.year, at.month, at.day_of_month, at.hour, at.minute,
          at.second, offset < 0 ? '-' : '+', static_cast<int>(off / 60), static_cast<int>(off % 60));
  // A reading older than three intervals (a probe that stopped answering) is left blank, never repeated.
  const uint32_t stale_ms = std::max<uint32_t>(180, 3 * this->interval_s_) * 1000;
  const uint32_t ms = millis();
  for (const auto &c : this->columns_) {
    const bool fresh_value = c.sensor->has_state() && c.updated_ms != 0 && ms - c.updated_ms <= stale_ms;
    const float v = c.sensor->get_state();
    if (fresh_value && !std::isnan(v)) {
      fprintf(f, ",%.2f", v);
    } else {
      fputs(",", f);
    }
  }
  fputs("\n", f);
  const bool ok = ferror(f) == 0;
  return (fclose(f) == 0) && ok;
}

void SdLogger::dump_config() {
  ESP_LOGCONFIG(TAG, "SD card logger:");
  ESP_LOGCONFIG(TAG, "  Pins: CS GPIO%d, SCK GPIO%d, MOSI GPIO%d, MISO GPIO%d", this->cs_pin_, this->clk_pin_,
                this->mosi_pin_, this->miso_pin_);
  ESP_LOGCONFIG(TAG, "  Every %u s, columns:", static_cast<unsigned>(this->interval_s_));
  for (const auto &c : this->columns_)
    ESP_LOGCONFIG(TAG, "    %s", c.name.c_str());
  ESP_LOGCONFIG(TAG, "  Card: %s", this->ok_ ? "ready" : "not found");
  ESP_LOGCONFIG(TAG, "  Files: http://<this device>/sdlog");
}

// ---------------------------------------------------------------- web: /sdlog and /sdlog/YYYY-MM-DD.csv

bool SdLogger::canHandle(AsyncWebServerRequest *request) const {
  if (request->method() != HTTP_GET)
    return false;
  char buf[AsyncWebServerRequest::URL_BUF_SIZE];
  StringRef url = request->url_to(buf);
  return url.starts_with("/sdlog");
}

void SdLogger::handleRequest(AsyncWebServerRequest *request) {
  char buf[AsyncWebServerRequest::URL_BUF_SIZE];
  std::string url = request->url_to(buf).str();
  if (this->card_ == nullptr || !this->ok_) {
    request->send(503, "text/plain", "No SD card in the vaccine temperature monitor.");
    return;
  }
  if (url == "/sdlog" || url == "/sdlog/") {
    this->send_listing_(request);
  } else if (url.rfind("/sdlog/", 0) == 0) {
    this->send_file_(request, url.c_str() + 7);
  } else {
    request->send(404, "text/plain", "Not found");
  }
}

void SdLogger::send_listing_(AsyncWebServerRequest *request) {
  struct Day {
    std::string date;
    long size;
  };
  std::vector<Day> days;
  this->readers_++;
  if (DIR *root = opendir(MOUNT)) {
    while (struct dirent *y = readdir(root)) {
      unsigned year;
      if (strlen(y->d_name) != 4 || sscanf(y->d_name, "%4u", &year) != 1)
        continue;
      char ypath[24];
      snprintf(ypath, sizeof(ypath), "%s/%04u", MOUNT, year);
      DIR *ydir = opendir(ypath);
      if (ydir == nullptr)
        continue;
      while (struct dirent *m = readdir(ydir)) {
        unsigned month;
        if (strlen(m->d_name) != 2 || sscanf(m->d_name, "%2u", &month) != 1)
          continue;
        char mpath[32];
        snprintf(mpath, sizeof(mpath), "%s/%02u", ypath, month);
        DIR *mdir = opendir(mpath);
        if (mdir == nullptr)
          continue;
        while (struct dirent *d = readdir(mdir)) {
          unsigned day;
          if (sscanf(d->d_name, "%2u.", &day) != 1 || strstr(d->d_name, ".") == nullptr)
            continue;
          char fpath[48], date[12];
          snprintf(fpath, sizeof(fpath), "%s/%02u.CSV", mpath, day);
          snprintf(date, sizeof(date), "%04u-%02u-%02u", year, month, day);
          struct stat st;
          days.push_back({date, stat(fpath, &st) == 0 ? static_cast<long>(st.st_size) : 0L});
        }
        closedir(mdir);
      }
      closedir(ydir);
    }
    closedir(root);
  }
  this->readers_--;
  std::sort(days.begin(), days.end(), [](const Day &a, const Day &b) { return a.date > b.date; });

  std::string html =
      "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
      "<title>Vaccine temperatures: SD card</title>"
      "<style>body{font:15px system-ui,sans-serif;margin:24px;max-width:640px}td{padding:3px 12px 3px 0}"
      "a{color:#5b4fd6}</style><h1>Vaccine temperatures</h1>"
      "<p>One file per day, a line every minute: local time, UTC offset, then each probe in &deg;C. "
      "A blank reading means the probe didn't answer.</p><table>";
  if (days.empty())
    html += "<tr><td>No readings on the card yet.</td></tr>";
  for (const auto &d : days) {
    char row[160];
    snprintf(row, sizeof(row), "<tr><td><a href='/sdlog/%s.csv'>%s</a></td><td>%ld KB</td></tr>", d.date.c_str(),
             d.date.c_str(), (d.size + 1023) / 1024);
    html += row;
  }
  html += "</table>";
  httpd_req_t *req = *request;
  httpd_resp_set_type(req, "text/html");
  httpd_resp_send(req, html.c_str(), html.size());
}

void SdLogger::send_file_(AsyncWebServerRequest *request, const char *name) {
  unsigned year, month, day;
  char ext[5] = {0};
  if (sscanf(name, "%4u-%2u-%2u.%4s", &year, &month, &day, ext) != 4 || month < 1 || month > 12 || day < 1 ||
      day > 31) {
    request->send(404, "text/plain", "Ask for a day as /sdlog/YYYY-MM-DD.csv");
    return;
  }
  char path[40];
  snprintf(path, sizeof(path), "%s/%04u/%02u/%02u.CSV", MOUNT, year, month, day);
  this->readers_++;
  FILE *f = fopen(path, "rb");
  if (f == nullptr) {
    this->readers_--;
    request->send(404, "text/plain", "No readings for that day.");
    return;
  }
  char disposition[80];
  snprintf(disposition, sizeof(disposition), "attachment; filename=\"vaccine-temps-%04u-%02u-%02u.csv\"", year,
           month, day);
  httpd_req_t *req = *request;
  httpd_resp_set_type(req, "text/csv");
  httpd_resp_set_hdr(req, "Content-Disposition", disposition);
  std::unique_ptr<char[]> chunk(new char[CHUNK]);
  size_t n;
  while ((n = fread(chunk.get(), 1, CHUNK, f)) > 0) {
    if (httpd_resp_send_chunk(req, chunk.get(), n) != ESP_OK)
      break;
  }
  fclose(f);
  this->readers_--;
  httpd_resp_send_chunk(req, nullptr, 0);
}

}  // namespace esphome::sd_logger
