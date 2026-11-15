#pragma once

#include <atomic>
#include <cstring>
#include <string>
#include <vector>

#include "esphome/components/binary_sensor/binary_sensor.h"
#include "esphome/components/sensor/sensor.h"
#include "esphome/components/time/real_time_clock.h"
#include "esphome/components/web_server_base/web_server_base.h"
#include "esphome/core/component.h"

#include "sdmmc_cmd.h"

namespace esphome::sd_logger {

/// Writes one CSV line per interval (on the clock, e.g. every whole minute) to a microSD card over SPI:
/// /sd/YYYY/MM/DD.CSV, local time plus its UTC offset, then each column's latest reading. Every line is
/// opened, written and closed, so a power cut loses at most the line being written. With no card, or a card
/// that fails, it tries again every minute; with no valid time yet (no clock and no Wi-Fi) it waits.
///
/// Also serves the files: GET /sdlog lists them, GET /sdlog/YYYY-MM-DD.csv downloads one (streamed in chunks,
/// so a day of minute readings never has to fit in memory).
class SdLogger : public Component, public AsyncWebHandler {
 public:
  explicit SdLogger(web_server_base::WebServerBase *base) : base_(base) {}

  void set_pins(int cs, int clk, int mosi, int miso) {
    this->cs_pin_ = cs;
    this->clk_pin_ = clk;
    this->mosi_pin_ = mosi;
    this->miso_pin_ = miso;
  }
  void set_time(time::RealTimeClock *time) { this->time_ = time; }
  void set_interval_seconds(uint32_t seconds) { this->interval_s_ = seconds; }
  void add_column(const std::string &name, sensor::Sensor *sensor) { this->columns_.push_back({name, sensor, 0}); }
  void set_card_ok_sensor(binary_sensor::BinarySensor *s) { this->card_ok_sensor_ = s; }
  void set_free_space_sensor(sensor::Sensor *s) { this->free_space_sensor_ = s; }

  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::LATE; }

  bool canHandle(AsyncWebServerRequest *request) const override;
  void handleRequest(AsyncWebServerRequest *request) override;

 protected:
  struct Column {
    std::string name;
    sensor::Sensor *sensor;
    uint32_t updated_ms{0};  ///< when it last published
  };

  bool mount_();
  void unmount_();
  bool write_line_(const ESPTime &now);
  void set_card_ok_(bool ok);
  void update_free_space_();
  void send_listing_(AsyncWebServerRequest *request);
  void send_file_(AsyncWebServerRequest *request, const char *name);

  web_server_base::WebServerBase *base_;
  time::RealTimeClock *time_{nullptr};
  std::vector<Column> columns_;
  binary_sensor::BinarySensor *card_ok_sensor_{nullptr};
  sensor::Sensor *free_space_sensor_{nullptr};

  int cs_pin_{5};
  int clk_pin_{18};
  int mosi_pin_{23};
  int miso_pin_{19};
  uint32_t interval_s_{60};

  sdmmc_card_t *card_{nullptr};
  bool bus_ready_{false};
  bool ok_{false};
  int64_t last_slot_{-1};
  uint32_t last_check_ms_{0};
  uint32_t last_mount_try_ms_{0};
  uint32_t last_space_ms_{0};
  uint32_t lines_written_{0};
  bool warned_no_time_{false};
  std::atomic<int> readers_{0};  ///< web downloads in progress (the card is not unmounted under them)
};

}  // namespace esphome::sd_logger
