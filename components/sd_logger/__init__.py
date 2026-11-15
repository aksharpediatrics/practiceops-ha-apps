"""A backup record of sensor readings on a microSD card (SPI), one CSV file per day, readable over Wi-Fi.

Each line is written at a fixed clock time (every minute by default) from a real-time clock, so the record
keeps its times through Wi-Fi, Home Assistant and power outages. Files live at /YYYY/MM/DD.CSV on the card
and are listed at http://<device>/sdlog (download one at /sdlog/YYYY-MM-DD.csv).
"""

import re

import esphome.codegen as cg
from esphome.components import binary_sensor, sensor, socket, web_server_base
from esphome.components import time as time_
from esphome.components.esp32 import include_builtin_idf_component, require_fatfs, require_vfs_dir
from esphome.components.web_server_base import CONF_WEB_SERVER_BASE_ID
import esphome.config_validation as cv
from esphome.const import (
    CONF_CLK_PIN,
    CONF_CS_PIN,
    CONF_ID,
    CONF_MISO_PIN,
    CONF_MOSI_PIN,
    CONF_NAME,
    CONF_SENSOR,
    CONF_TIME_ID,
    DEVICE_CLASS_CONNECTIVITY,
    ENTITY_CATEGORY_DIAGNOSTIC,
    STATE_CLASS_MEASUREMENT,
)
from esphome import pins

CODEOWNERS = ["@aksharpediatrics"]
DEPENDENCIES = ["wifi"]
AUTO_LOAD = ["web_server_base", "binary_sensor", "sensor"]

CONF_COLUMNS = "columns"
CONF_LOG_INTERVAL = "log_interval"
CONF_CARD_OK = "card_ok"
CONF_FREE_SPACE = "free_space"

sd_logger_ns = cg.esphome_ns.namespace("sd_logger")
SdLogger = sd_logger_ns.class_("SdLogger", cg.Component)


def _column_name(value):
    value = cv.string_strict(value)
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", value):
        raise cv.Invalid("Column names are lower case letters, digits and _ (a CSV header like fridge_c)")
    return value


def _interval(value):
    value = cv.positive_time_period_seconds(value)
    if value.total_seconds < 10 or 86400 % value.total_seconds:
        raise cv.Invalid("log_interval must be at least 10 s and divide a day evenly (10s, 30s, 1min, 5min...)")
    return value


COLUMN_SCHEMA = cv.Schema(
    {
        cv.Required(CONF_NAME): _column_name,
        cv.Required(CONF_SENSOR): cv.use_id(sensor.Sensor),
    }
)

CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(SdLogger),
            cv.GenerateID(CONF_WEB_SERVER_BASE_ID): cv.use_id(web_server_base.WebServerBase),
            cv.Required(CONF_TIME_ID): cv.use_id(time_.RealTimeClock),
            cv.Optional(CONF_CS_PIN, default=5): pins.internal_gpio_output_pin_number,
            cv.Optional(CONF_CLK_PIN, default=18): pins.internal_gpio_output_pin_number,
            cv.Optional(CONF_MOSI_PIN, default=23): pins.internal_gpio_output_pin_number,
            cv.Optional(CONF_MISO_PIN, default=19): pins.internal_gpio_input_pin_number,
            cv.Optional(CONF_LOG_INTERVAL, default="60s"): _interval,
            cv.Required(CONF_COLUMNS): cv.All(cv.ensure_list(COLUMN_SCHEMA), cv.Length(min=1, max=8)),
            cv.Optional(CONF_CARD_OK): binary_sensor.binary_sensor_schema(
                device_class=DEVICE_CLASS_CONNECTIVITY,
                entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
            ),
            cv.Optional(CONF_FREE_SPACE): sensor.sensor_schema(
                unit_of_measurement="MB",
                accuracy_decimals=0,
                state_class=STATE_CLASS_MEASUREMENT,
                entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
                icon="mdi:micro-sd",
            ),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    cv.only_on_esp32,
    cv.only_with_framework("esp-idf"),
)


def _final_validate(config):
    socket.consume_sockets(1, "sd_logger")(config)
    names = [c[CONF_NAME] for c in config[CONF_COLUMNS]]
    if len(set(names)) != len(names):
        raise cv.Invalid("Each column needs its own name")


FINAL_VALIDATE_SCHEMA = _final_validate


async def to_code(config):
    base = await cg.get_variable(config[CONF_WEB_SERVER_BASE_ID])
    var = cg.new_Pvariable(config[CONF_ID], base)
    await cg.register_component(var, config)

    # ESPHome leaves the SD card and FAT filesystem parts of ESP-IDF out unless a component asks for them,
    # and switches off folder support (mkdir, opendir, stat...) unless required: without it they link to
    # stubs that always fail.
    for name in ("fatfs", "sdmmc", "esp_driver_sdspi", "esp_driver_sdmmc", "wear_levelling"):
        include_builtin_idf_component(name)
    require_fatfs()
    require_vfs_dir()

    cg.add(var.set_pins(config[CONF_CS_PIN], config[CONF_CLK_PIN], config[CONF_MOSI_PIN], config[CONF_MISO_PIN]))
    cg.add(var.set_time(await cg.get_variable(config[CONF_TIME_ID])))
    cg.add(var.set_interval_seconds(int(config[CONF_LOG_INTERVAL].total_seconds)))
    for column in config[CONF_COLUMNS]:
        cg.add(var.add_column(column[CONF_NAME], await cg.get_variable(column[CONF_SENSOR])))
    if CONF_CARD_OK in config:
        cg.add(var.set_card_ok_sensor(await binary_sensor.new_binary_sensor(config[CONF_CARD_OK])))
    if CONF_FREE_SPACE in config:
        cg.add(var.set_free_space_sensor(await sensor.new_sensor(config[CONF_FREE_SPACE])))
