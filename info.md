# Lennox iComfort WiFi Component
A custom component for Home Assistant to integrate with Lennox iComfort WiFi thermostats and AirEase Comfort Sync thermostats.

**Requirement:** You must have your thermostat linked to a myicomfort.com (Lennox) or mycomfortsync.com (AirEase) account for this integration to work.

> **Please Note:** This component **does not** support the Lennox iComfort S30 or Lennox iComfort E30 thermostats.  

## Configuration
Add the integration from **Settings > Devices & services > Add integration > Lennox iComfort**
and sign in with your cloud account. All thermostats on the account are added, each with a climate entity
and sensors for temperature, humidity, system status and connectivity.

Upgrading from the YAML configuration of version 3? It is imported automatically on the first start; then remove
the `platform: myicomfort` lines from your YAML.

# Documentation
Please visit the [GitHub Repository](https://github.com/thevoltagesource/LennoxiComfort) for full documentation.
