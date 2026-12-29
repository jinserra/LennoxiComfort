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
| Minimum / maximum temperature | HA default (45 / 95 F) | Range of the thermostat card until the thermostat's own limits have been read, in the thermostat's own unit. Applies to every zone. |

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
| Program | yes | Choose the program the thermostat runs, or manual mode. Only for thermostats that report programs. |
| Schedule | no (diagnostic) | Name of the running program; unknown in manual mode. |

### Temperature limits
The thermostat card uses the limits the thermostat reports: the heat limits in heat mode, the cool limits in cool mode,
and the lowest heat to the highest cool limit otherwise. They replace the minimum and maximum temperature from the
options or YAML, which are only used until the limits have been read. A change outside the heat or cool limits, or with the two set
points too close together, is refused. The `heat_min`, `heat_max`, `cool_min` and `cool_max` attributes show the limits.

Fixed safety limits apply on top of that, whatever the thermostat, the options or an automation says. Nothing is ever
sent with heat below 40 F or above 80 F, or cool below 60 F or above 90 F. Every change sends both set points, so if one
was set outside these limits at the thermostat, other changes such as the fan mode are refused until it is back inside.

### Making sure changes arrive
The cloud shows a change at once, even if the thermostat never gets it. So:

- Changes are refused while the cloud has no contact with the thermostat.
- Changes are sent at least 45 seconds apart, or as soon as the thermostat has confirmed the previous one. A newer change
  of the same kind replaces one that is still waiting.
- The climate entity's `last_change` attribute is `waiting` until the thermostat itself reports, then `confirmed`.
  It mostly reports when something changes, so this can take hours if nothing does.
- If the thermostat reports other values after 90 seconds, a notification says so. The change is not sent again, because
  that could undo something set at the thermostat since.

### Programs
The programs stored on the thermostat can be chosen in the Program selector, or as presets of the climate entity
next to `none` (manual) and `away`. Their names come from the thermostat. A program called none, away or manual, or a
repeated name, gets its number added.

- Manual mode keeps the temperatures and fan mode that were set when the program was stopped.
- Choosing the preset `none` while away only ends away mode. Choosing it again stops the program.
- Choosing a program as preset ends away mode. The Program selector refuses changes while away is on.
- The selector's `programs` attribute lists the heat, cool and fan values the cloud reports for each program, read
  every 15 minutes. The cloud gives one set per program, without times, even if the program has several periods.
- Before a switch, the values are checked against the limits the thermostat reports. If they are out of range, or the
  limits cannot be read, nothing is changed and an error is shown.
- Programs can only be edited on the thermostat.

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
