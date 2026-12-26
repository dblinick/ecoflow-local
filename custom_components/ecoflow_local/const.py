"""Constants for EcoFlow Local integration."""

DOMAIN = "ecoflow_local"

CONF_PORT = "port"
DEFAULT_PORT = 18883
CONF_ALLOWED_IPS = "allowed_ips"
DEFAULT_ALLOWED_IPS = ""
CONF_ENABLE_EXTRA_BATTERY = "enable_extra_battery"
DEFAULT_ENABLE_EXTRA_BATTERY = True

# EcoFlow /ota/module/inform module addresses (verified on DELTA 2 R331FAB59GCW1044)
OTA_MODULE_PD = 2
OTA_MODULE_BMS = 3
OTA_MODULE_INV = 4
OTA_MODULE_MPPT = 5
OTA_MODULE_BMS_SLAVE = 6
OTA_MODULE_WIFI = 53

SIGNAL_NEW_DEVICE = f"{DOMAIN}_new_device"
SIGNAL_DEVICE_UPDATE = f"{DOMAIN}_device_update"

TYPECODE_PREFIX: dict[str, str] = {
    "pdStatus": "pd",
    "mpptStatus": "mppt",
    "emsStatus": "ems",
    "bmsStatus": "bms",
    "invStatus": "inv",
    "bmsSlaveStatus": "bms_slave",
}

SCREEN_TIMEOUT_OPTIONS: dict[str, int] = {
    "Never": 0,
    "10 sec": 10,
    "30 sec": 30,
    "1 min": 60,
    "5 min": 300,
    "30 min": 1800,
}

TIMEOUT_MIN_OPTIONS: dict[str, int] = {
    "Never": 0,
    "30 min": 30,
    "1 hr": 60,
    "2 hr": 120,
    "4 hr": 240,
    "6 hr": 360,
    "12 hr": 720,
    "24 hr": 1440,
}

DC_CHARGE_CURRENT_OPTIONS: dict[str, int] = {
    "4A": 4000,
    "6A": 6000,
    "8A": 8000,
}

AC_FREQ_OPTIONS: dict[str, int] = {
    "50 Hz": 50,
    "60 Hz": 60,
}
