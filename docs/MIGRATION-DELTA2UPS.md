# Migration Guide: `ecoflow_cloud` (`Delta2UPS`) → `ecoflow_local`

Target device: **EcoFlow DELTA 2** (`R331FAB59GCW1044`) + Extra Battery  
Network: `ecoflow` (`b0:81:84:72:5d:1c`, `IOT` VLAN 3 / `192.168.20.227`) → Home Assistant (`hassdevgate`, `Default` LAN / `192.168.5.192:18883`)

## 1. Before You Cut Over

1. **Take a Home Assistant backup** before removing `ecoflow_cloud` (do not delete `ecoflow_cloud` until you confirm `ecoflow_local` receives live telemetry and firmware versions).
2. **Assign a static DHCP lease** for `b0:81:84:72:5d:1c` in UniFi Network (`IOT` VLAN 3, e.g. `192.168.20.227`).
3. **Install this fork via HACS**:
   - HACS → Custom repositories → `https://github.com/dblinick/ecoflow-local` (Category: **Integration**).
   - Install **EcoFlow Local** (`v0.2.0`), restart Home Assistant.
   - Add Integration → **EcoFlow Local**:
     - Port: `18883`
     - Allowed client IPs / CIDRs: `192.168.20.227` (enforces source-IP allowlisting at TCP accept)
     - Enable Extra Battery sensors by default: `true`

## 2. UniFi Network Rules (Cross-VLAN, No Hairpin NAT Needed)

Because `ecoflow` (`192.168.20.227`) and `hassdevgate` (`192.168.5.192`) live on different VLANs, no hairpin NAT is needed:

1. **DNAT / Port Redirect** (UniFi Network → Settings → Routing → NAT):
   - Source: `192.168.20.227`
   - Protocol: `TCP`
   - Destination Port: `8883`
   - Translate Destination IP/Port: `192.168.5.192:18883`
2. **Firewall Policy (Allow)**:
   - Allow `192.168.20.227` → `192.168.5.192` TCP `18883`.
   - Block all other VLANs/clients from reaching `192.168.5.192:18883` (defense-in-depth alongside the integration's `allowed_ips` setting).
3. **Block WAN Egress**:
   - Drop outbound traffic from `192.168.20.227` to `Internet / WAN` (keeps traffic local and blocks silent OTAs that might enforce TLS CA validation).
4. **Force Reconnect**:
   - Temporarily toggle Wi-Fi / reconnect client in UniFi (or wait ~30–90 seconds for keepalive timeout).
   - Immediately check the two new diagnostic sensors in HA:
     - `sensor.ecoflow_delta_2_wi_fi_firmware_version` (expected working baseline: `1.0.6.113`)
     - `sensor.ecoflow_delta_2_pd_firmware_version` (expected working baseline: `1.2.1.87`)

## 3. Entity Mapping Table (`ecoflow_cloud` → `ecoflow_local`)

With `has_entity_name = True`, default entity IDs use the device name (`ecoflow_delta_2_*`). You can rename the device in HA to `Delta2UPS` or keep these exact entity mappings when updating YAML/dashboards.

| Existing (`ecoflow_cloud`) | New (`ecoflow_local` v0.2.0) | Notes |
| --- | --- | --- |
| `sensor.delta2ups_status` | `sensor.ecoflow_delta_2_status` | `online` / `offline` |
| `sensor.delta2ups_battery_level` | `sensor.ecoflow_delta_2_battery_level` | Combined SoC (%) |
| `sensor.delta2ups_main_battery_level` | `sensor.ecoflow_delta_2_main_battery_level` | Main BMS SoC (%) |
| `sensor.delta2ups_main_remain_capacity` | `sensor.ecoflow_delta_2_remaining_capacity` | mAh |
| `sensor.delta2ups_main_full_capacity` | `sensor.ecoflow_delta_2_full_capacity` | mAh |
| `sensor.delta2ups_slave_battery_level` | `sensor.ecoflow_delta_2_extra_battery_level` | Enabled by default |
| `sensor.delta2ups_slave_state_of_health` | `sensor.ecoflow_delta_2_extra_battery_health` | Enabled by default |
| `sensor.delta2ups_slave_remain_capacity` | `sensor.ecoflow_delta_2_extra_battery_remaining_capacity` | mAh, added in v0.2.0 |
| `sensor.delta2ups_slave_full_capacity` | `sensor.ecoflow_delta_2_extra_battery_full_capacity` | mAh, added in v0.2.0 |
| `sensor.delta2ups_state_of_health` | `sensor.ecoflow_delta_2_battery_health` | % |
| `sensor.delta2ups_cycles` | `sensor.ecoflow_delta_2_battery_cycles` | `total_increasing` |
| `sensor.delta2ups_battery_charging_state` | `sensor.ecoflow_delta_2_battery_charging_state` | `charging` / `discharging` / `unused` |
| `sensor.delta2ups_power_difference` | `sensor.ecoflow_delta_2_power_difference` | W (`watts_in - watts_out`) |
| `sensor.delta2ups_ac_in_volts` | `sensor.ecoflow_delta_2_ac_in_voltage` | V |
| `sensor.delta2ups_ac_out_volts` | `sensor.ecoflow_delta_2_ac_out_voltage` | V |
| `sensor.delta2ups_ac_in_power` | `sensor.ecoflow_delta_2_ac_in_power` | W |
| `sensor.delta2ups_ac_out_power` | `sensor.ecoflow_delta_2_ac_out_power` | W |
| `sensor.delta2ups_total_in_power` | `sensor.ecoflow_delta_2_total_in_power` | W |
| `sensor.delta2ups_total_out_power` | `sensor.ecoflow_delta_2_total_out_power` | W |
| `sensor.delta2ups_battery_temperature` | `sensor.ecoflow_delta_2_battery_temperature` | Native °C; HA auto-converts to °F |
| `sensor.delta2ups_inv_out_temperature` | `sensor.ecoflow_delta_2_inverter_temperature` | Native °C; HA auto-converts to °F |
| `sensor.delta2ups_ac_in_energy` | `sensor.ecoflow_delta_2_ac_in_energy` | HA 2026.12-safe `RestoreSensor` kWh |
| `sensor.delta2ups_ac_out_energy` | `sensor.ecoflow_delta_2_ac_out_energy` | HA 2026.12-safe `RestoreSensor` kWh |
| `sensor.delta2ups_solar_in_energy` | `sensor.ecoflow_delta_2_solar_in_energy` | HA 2026.12-safe `RestoreSensor` kWh |
| `sensor.delta2ups_total_in_energy` | `sensor.ecoflow_delta_2_total_in_energy` | HA 2026.12-safe `RestoreSensor` kWh |
| `sensor.delta2ups_total_out_energy` | `sensor.ecoflow_delta_2_total_out_energy` | HA 2026.12-safe `RestoreSensor` kWh |
| `button.delta2ups_reconnect` | `button.ecoflow_delta_2_reconnect` | Drops active MQTT socket |

## 4. Home Assistant Consumers to Update

- **`/config/configuration.yaml`:**
  - `recorder` include/exclude lists (lines ~290–308 and ~416–418).
  - `sensor.backup_power_summary` template (lines ~954–963: `ac_in_volts`, `battery_level`, `slave_battery_level`, `ac_out_power`).
- **`automation.power_outage_alert`:** Update `ac_in_volts`, `ac_in_power`, `status`, `battery_level`, and `ac_out_power`.
- **`automation.reload_ecoflow`:** Disable after cutover (no longer needed without the cloud API).
- **Dashboards:**
  - `it-dashboard`, view 2 ("EcoFlow Delta 2 UPS").
  - `main-dash`, view 3 (mini-graph card for `ac_in_power`).

## 5. US Hardware Checks

- Verify `select.ecoflow_delta_2_ac_output_frequency` reads **`60 Hz`** after first connect (do not toggle unless intentional).
- Verify `switch.ecoflow_delta_2_backup_reserve` preserves your Backup Reserve % (`pd.bpPowerSoc`, currently `80%`) when toggled off.
