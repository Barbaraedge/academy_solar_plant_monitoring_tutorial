# Solar plant performance at the edge

Sample application and configurations for the Barbara Academy tutorial
*Solar plant performance at the edge*: an Edge Node at a photovoltaic plant
reads the inverters and the weather station over Modbus, calculates the
performance ratio of every inverter, raises an alarm when one underperforms or
trips, and forwards the data to a second Edge Node at the control center,
storing it while the link is down.

Follow the tutorial at <https://academy.barbara.tech/guides/energy/solar-plant-monitoring/overview/>.

## Contents

| Folder | What it holds |
|---|---|
| `pv-plant-simulator/` | The PV Plant Simulator Docker application, which emulates the plant controller: `docker-compose.yml`, `imageSource/` (Dockerfile and Python source) and its App Config. |
| `app-configs/` | App Configs of the Marketplace applications of both nodes, the Node-RED flow, the Grafana dashboard alone for a manual import, and `build_configs.py`, `build_flow.py` and `build_dashboard.py`, which regenerate them. |

The ZIP archive to upload to the App Library is attached to each
[release](https://github.com/Barbaraedge/academy_solar_plant_monitoring_tutorial/releases).
To build it yourself, zip `docker-compose.yml` and `imageSource/` from the
`pv-plant-simulator/` folder.

## Architecture

```
Plant node (solar-plant-01)
  PV Plant Simulator (Modbus TCP :5020)
        │ registers
  Modbus Connector ──telemetry──> MQTT Broker (mqttbbr:8883) <── Open-Meteo (radiation forecast)
                                      │   ▲
                       data, forecast │   │ performance, expected production, alarms
                                      ▼   │
                         Node-RED ──POST /event──> Alert Manager
                                      │
                         MQTT-to-MQTT Ingester (store-and-forward)
                                      │ port 8883
Control center node (control-center)  ▼
  MQTT Broker ──> MQTT-Influxdb Ingester ──> Influxdb (bucket acme) ──> Grafana
```

Every application except the simulator comes from the Barbara Marketplace.

## Simulator

The simulator models four string inverters (`inv-01` to `inv-04`) with a peak
DC power of `inverterPeakKw` each and a weather station with a plane-of-array
pyranometer. The clear-sky irradiance peaks at 1000 W/m² at 13:00 simulated
time; the inverters convert it with a temperature loss, small fixed differences
between them, and a cap of `inverterMaxAcKw` of AC power.

It serves the variables as 32-bit IEEE 754 floats in holding registers (two
registers each, big endian). Each inverter starts at address `20 × n`
(0, 20, 40, 60):

`ac_power_kw`, `dc_power_kw`, `dc_voltage_v`, `energy_kwh`, `status`
(0 standby, 1 running, 2 fault), `temperature_c`.

The weather station starts at address 80:

`poa_irradiance_wm2`, `module_temp_c`, `ambient_temp_c`, `hour_of_day`.

Change `scenario` in the App Config to test the solution:

| `scenario` | What the simulator reproduces |
|---|---|
| `clear` | A clear day. |
| `clouds` | Passing clouds over the whole plant, between approximately 25% and 100% of the clear-sky irradiance. |
| `soiling` | `inv-03` loses `soilingLossPct` percent of its power. |
| `inverter_trip` | `inv-02` trips and stays in fault. |

`timeScale` sets how fast the simulated time runs: with `60`, one simulated
hour lasts one real minute. The night runs four times faster, so a full day
takes approximately 16 real minutes. `startHour` sets the simulated time at
start. The simulator reloads its App Config when it changes.

## Plant logic (Node-RED)

- **Performance ratio**: on every reading of the weather station, Node-RED
  divides the AC power of every running inverter by its peak power times the
  irradiance / 1000 W/m², takes a moving average, and compares it with the
  median of the plant. It publishes the result on
  `acme/solar01/pv/field-a/performance`. Below 200 W/m², it calculates nothing.
- **Alarms**: Node-RED sends two rules per inverter to Alert Manager:
  *Inverter underperforming* when the PR is more than 0.08 below the median for
  6 consecutive readings, and *Inverter trip* when the status is 2.
- **Expected production**: for every forecast hour of Open-Meteo, the forecast
  shortwave radiation times 1000 kWp times a typical PR of 0.85, published on
  `acme/solar01/pv/field-a/forecast`. The hours ahead are published again with
  every reading of the current weather, so a late subscriber receives them too.

The thresholds are constants at the top of the function nodes, in
`build_flow.py`. Node-RED does not load the MQTT credentials from the App
Config: set them once in the editor, on the **Security** tab of the
**Plant MQTT Broker** node.

## Disclaimer

The plant data is simulated for a demo and does not come from a real
photovoltaic plant. The weather forecast is real, for the location in the
Open-Meteo App Config. Acme is a fictitious company.

## License

This sample is released under the [Apache License 2.0](LICENSE).
