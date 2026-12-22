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

### Humidity 
The humidity is exposed to HA as an attribute of the climate entity but since the device doesn't support set_humdity, most of the thermostat cards won't display it. The template platform can be used to capture the humidity and make it accessible as a sensor. You can use the [Simple Thermostat card](https://github.com/nervetattoo/simple-thermostat) to add the sensor to a thermostat card.

Below is a an example to expose the current humidity as a sensor. The climate device is named 'lennox' and the resulting sensor is 'lennox_humidity'.
```yaml
template:
  - sensor:
    - name: lennox_humidity
      unit_of_measurement: '%'
      state: '{{ states.climate.lennox.attributes.current_humidity | float }}'
```

### HA 0.96 to 2021.4 
There were minor changes to the climate platform between 0.96 and 2021.4. You can read thru release notes in this repository to find a version that works for you.

### HA 0.95 or older
If for some reason you are still running HA 0.95 or older, you can still integrate with your thermostat. You just need to grab one of the older code sets from here: https://github.com/thevoltagesource/LennoxiComfort-archive

# Credits
My code is built on the work of Jerome Avondo (ut666)
- API: https://github.com/ut666/LennoxPy
- HA Component: https://github.com/ut666/Homeassistant/tree/master/custom_components/climate
- Lennox Cloud API details: https://github.com/ut666/LennoxThermoPi-II
