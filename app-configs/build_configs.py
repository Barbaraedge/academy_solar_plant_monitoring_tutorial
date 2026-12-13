"""Builds the App Configs of the Marketplace applications of both nodes.

Outputs (in this folder):
  - appconfig-modbus-connector.json   plant node: reads the PV Plant Simulator
  - appconfig-open-meteo.json         plant node: weather forecast of the plant
  - appconfig-alert-manager.json      plant node: alarms and service health
  - appconfig-mqtt-to-mqtt.json       plant node: bridge to the control center
  - appconfig-ingester-influxdb.json  control center: MQTT to InfluxDB

Usage: python build_configs.py
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ENTERPRISE, SITE, AREA, LINE = "acme", "solar01", "pv", "field-a"
PREFIX = f"{ENTERPRISE}/{SITE}/{AREA}/{LINE}"
INVERTERS = ["inv-01", "inv-02", "inv-03", "inv-04"]
INVERTER_VARS = ["ac_power_kw", "dc_power_kw", "dc_voltage_v", "energy_kwh", "status",
                 "temperature_c"]
STATION_VARS = ["poa_irradiance_wm2", "module_temp_c", "ambient_temp_c", "hour_of_day"]
BASE = {name: 20 * i for i, name in enumerate(INVERTERS)}
BASE["weather-station"] = 80
# Alarms raised by Node-RED through Alert Manager: (rule name, variable, short name)
ALARMS = [("Inverter underperforming", "pr_deviation", "underperforming"),
          ("Inverter trip", "status", "trip")]
SERVICES = [("pv_plant_simulator", "simulator_service"), ("connector_modbus", "modbus_service")]


def mapping(names, base):
    return [{"displayName": n, "address": base + 2 * i, "access": "RO", "bitQuantity": 32,
             "dataType": "float", "registerType": "holding", "bigEndian": True,
             "ieee754": True, "correctionFactor": 1, "alarmEnabled": False}
            for i, n in enumerate(names)]


def device(name, names):
    return {"slaveId": 1, "deviceDisplayName": name, "area": AREA, "line": LINE,
            "mapping": mapping(names, BASE[name])}


modbus = {"connectorModbus": {
    "system": {"debugLevel": "info", "persist": True, "maxPersistedMessages": 100000,
               "maxSentPersistedMessages": 100, "enableAlarms": False,
               "resetOnFailure": False, "resetOnFailureAttemps": 3, "rwGapTimeMs": 100,
               "blockRead": False, "isa95": True, "enterprise": ENTERPRISE, "site": SITE},
    "inputs": [{
        "connection": {"type": "tcp", "server": "pv_plant_simulator", "port": 5020,
                       "timeoutMs": 500, "refreshMs": 5000},
        "devices": [device(i, INVERTER_VARS) for i in INVERTERS] +
                   [device("weather-station", STATION_VARS)],
    }],
}}

open_meteo = {"openmeteoConnector": {
    "system": {"debugLevel": "info", "refresh": 10, "persist": True,
               "maxPersistedMessages": 100000, "maxSentPersistedMessages": 100,
               "isa95": True, "enterprise": ENTERPRISE, "site": SITE},
    "locations": [{"name": "weather", "latitude": 37.39, "longitude": -5.98,
                   "forecast_days": 2, "area": AREA, "line": LINE,
                   "measures": ["shortwave_radiation", "cloudcover", "temperature_2m"]}],
}}

alert_manager = {"alarmmanager": {
    "debugLevel": "info",
    "alias": "Solar plant SOLAR-01",
    "notification": {"email_enabled": False, "email_recipients": ["operator@example.com"],
                     "mqtt_enabled": True, "summary_enabled": False,
                     "summary_time_utc": "07:00"},
    "telemetry": {"disk_alarm_warning_threshold": 85, "disk_alarm_critical_threshold": 95},
    "services": [{"enabled": True, "serviceName": s, "interval": 30, "retries": 2}
                 for s, _ in SERVICES],
}}

bridge = {"ingestor_mqtt_mqtt": {
    "system": {"debugLevel": "info", "persist": True, "maxPersistedMessages": 100000,
               "maxSentPersistedMessages": 1000, "sleepSentPersistedMessagesMs": 50,
               "mode": "fifo"},
    "map": [
        *[{"input_topic": f"{PREFIX}/{d}", "output_topic": f"{PREFIX}/{d}", "direction": "in2out"}
          for d in INVERTERS + ["weather-station", "performance", "weather", "forecast"]],
        {"input_topic": "api/v1/notifications/healthcheck/#",
         "output_topic": f"{ENTERPRISE}/{SITE}/alarms", "direction": "in2out"},
    ],
}}


def ingest(device_name, measurement, name=None):
    item = {"bucketInflux": ENTERPRISE, "type": "read", "deviceDisplayName": device_name,
            "measurementInflux": measurement, "deviceTags": []}
    if name:
        item["deviceNameInflux"] = name
        item["userTags"] = [{"tag": "site", "value": SITE}]
    return item


inputs = [ingest(i, "inverter") for i in INVERTERS]
inputs += [ingest("weather-station", "weather_station"), ingest("performance", "performance"),
           ingest("weather", "weather"), ingest("forecast", "forecast")]
for rule, var, short in ALARMS:
    for inv in INVERTERS:
        inputs.append(ingest(f"{rule} ({inv}.{var})", "alarm", f"{inv}_{short}"))
inputs += [ingest(s, "alarm", short) for s, short in SERVICES]

ingester = {"ingestorMqttInfluxdb": {
    "system": {"debugLevel": "info", "bucketAutoCreate": True,
               "bucketAutoCreateRetention": "30d", "checkType": False, "forceType": False,
               "isa95": True},
    "inputs": inputs,
}}


def dump(obj, name):
    with open(os.path.join(HERE, name), "w") as f:
        json.dump(obj, f, indent=2)
        f.write("\n")
    print("written", name)


if __name__ == "__main__":
    dump(modbus, "appconfig-modbus-connector.json")
    dump(open_meteo, "appconfig-open-meteo.json")
    dump(alert_manager, "appconfig-alert-manager.json")
    dump(bridge, "appconfig-mqtt-to-mqtt.json")
    dump(ingester, "appconfig-ingester-influxdb.json")
