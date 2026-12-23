# Lennox iComfort WiFi Component
A custom component for Home Assistant to integrate with Lennox iComfort WiFi thermostats and AirEase Comfort Sync thermostats.

[![hacs_badge](https://img.shields.io/badge/HACS-Default-orange.svg)](https://github.com/custom-components/hacs)

> **Please Note:** This component **does not** support the Lennox iComfort S30 or Lennox iComfort E30 thermostats. For those thermostats please check out [PeteRager's repository](https://github.com/PeteRager/lennoxs30).

# Requirements

- Home Assistant >= 2026.12
- Thermostat linked to a myicomfort.com (Lennox) or mycomfortsync.com (AirEase) account

# Installation
This integration is available in HACS for ease of installation.  
If you wish to manually install this component, copy the 'myicomfort' folder and contents to &lt;HA config directory&gt;/custom_components/ 

# Configuration
Version 4 is set up from the UI: **Settings > Devices & services > Add integration > Lennox iComfort**.
Enter the username and password of your cloud account and choose the cloud service (Lennox or AirEase).
Every enabled zone on every system of the account is added as a climate entity, named from the cloud
(for example "System 1"). Rename entities from their settings page.

### Options
Open the integration's **Configure** dialog to change:

| Option | Default | Description |
| ------ | ------- | ----------- |
| Update interval | 60 s | How often each system is polled (30 to 900 s). |
| Minimum / maximum temperature | HA default (45 / 95 F) | Limits for the thermostat card, in the thermostat's own unit. Applies to every zone. |

If the password changes, Home Assistant asks you to sign in again. Use **Download diagnostics** on the
integration to get a report with credentials and serial numbers removed.

### Upgrading from YAML (version 3.x)
Existing `climate: - platform: myicomfort` entries are imported automatically the first time Home Assistant
starts with version 4. Entity IDs, names, history and per-entry `min_temp`/`max_temp` are kept. Home Assistant then
shows a repair notice: remove the `platform: myicomfort` entries from your YAML configuration and restart.
YAML configuration is no longer used after the import.

# Notes

### Sensors
Every zone has a device with these entities besides the climate entity:

| Entity | Enabled by default | Description |
| ------ | ------------------ | ----------- |
| Temperature | yes | Indoor temperature, in the thermostat's own unit. |
| Humidity | yes | Indoor humidity. |
| System status | yes | idle, heating, cooling or waiting. |
| Connected | yes | Whether the cloud can reach the thermostat. It follows every poll and stays available while the thermostat is offline, so it can be used for alerts. |
| Last reported | no (diagnostic) | When the thermostat last reported to the cloud. This may be an hour off if the cloud does not adjust its time zone offset for daylight saving time. |
| Schedule | no (diagnostic) | Name of the active schedule. |

The climate entity becomes unavailable when the cloud has reported the thermostat as not connected for two polls in a row, because the cloud keeps serving the last known values while a thermostat is offline.
The thermostat does not report humidifier, auxiliary heat or fan-running state to the cloud, so those cannot be shown.

### HA 0.96 to 2021.4 
There were minor changes to the climate platform between 0.96 and 2021.4. You can read thru release notes in this repository to find a version that works for you.

### HA 0.95 or older
If for some reason you are still running HA 0.95 or older, you can still integrate with your thermostat. You just need to grab one of the older code sets from here: https://github.com/thevoltagesource/LennoxiComfort-archive

# Credits
My code is built on the work of Jerome Avondo (ut666)
- API: https://github.com/ut666/LennoxPy
- HA Component: https://github.com/ut666/Homeassistant/tree/master/custom_components/climate
- Lennox Cloud API details: https://github.com/ut666/LennoxThermoPi-II
