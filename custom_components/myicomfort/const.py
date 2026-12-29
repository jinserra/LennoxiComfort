"""Constants for the Lennox iComfort / AirEase Comfort Sync integration."""

DOMAIN = "myicomfort"

CONF_SERVICE = "cloud_svc"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_MIN_TEMP = "min_temp"
CONF_MAX_TEMP = "max_temp"
# Entity names carried over from YAML, keyed by unique id (<gateway serial>z<zone>).
CONF_ZONE_NAMES = "zone_names"

SERVICE_LENNOX = "lennox"
SERVICE_AIREASE = "airease"
SERVICES = [SERVICE_LENNOX, SERVICE_AIREASE]
# Config entry titles. The account email is not used: titles show up in the UI and logs.
SERVICE_TITLES = {
    SERVICE_LENNOX: "Lennox iComfort",
    SERVICE_AIREASE: "AirEase Comfort Sync",
}

DEFAULT_SCAN_INTERVAL = 60  # seconds
# How often the values of every program are read, one request per program.
PROGRAM_SCAN_INTERVAL = 900  # seconds
MIN_SCAN_INTERVAL = 30
MAX_SCAN_INTERVAL = 900
# Per-zone min/max temperature carried over from YAML, keyed like CONF_ZONE_NAMES.
CONF_ZONE_LIMITS = "zone_limits"
