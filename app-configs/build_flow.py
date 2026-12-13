"""Builds the Node-RED flow of the plant node (the App Config of Node-RED).

The flow:
  - keeps the last reading of every inverter and of the weather station,
  - on every weather station reading, calculates the performance ratio (PR) of each
    inverter and its deviation from the median of the plant, publishes them on the
    topic acme/solar01/pv/field-a/performance, and sends the alarm rules to Alert
    Manager,
  - turns the Open-Meteo radiation forecast into an expected production of the plant,
    one value per hour, on acme/solar01/pv/field-a/forecast.

Usage: python build_flow.py appconfig-node-red.json
"""
import json
import sys

TAB = "solar01tab000001"
B = "solar01broker001"
PREFIX = "acme/solar01/pv/field-a"

PERFORMANCE = r"""// Performance ratio (PR) of every inverter: the AC power it delivers divided by
// the power its panels would give at the measured irradiance (peak power x
// irradiance / 1000 W/m2). Clouds lower the power and the irradiance alike, so
// the PR stays; a soiled or degraded inverter has a lower PR than the others.
const PEAK_KW = 250;          // peak DC power of each inverter
const MIN_IRRADIANCE = 200;   // below it the PR is not reliable (dawn, dusk, heavy cloud)
const MAX_DEVIATION = -0.08;  // alarm when an inverter is 0.08 below the median
const SMOOTHING = 0.2;        // weight of the newest reading in the moving average
const INVERTERS = ["inv-01", "inv-02", "inv-03", "inv-04"];

const m = msg.payload;
if (!m || m.error || !m.data) return null;
const last = flow.get("last") || {};
last[m.deviceDisplayName] = m.data;
flow.set("last", last);
if (m.deviceDisplayName !== "weather-station") return null;

const g = m.data.poa_irradiance_wm2;
const sunny = typeof g === "number" && g >= MIN_IRRADIANCE;
const data = { poa_irradiance_wm2: g, plant_ac_kw: 0 };
const pr = {};
for (const inv of INVERTERS) {
    const d = last[inv];
    if (!d) continue;
    data.plant_ac_kw += d.ac_power_kw || 0;
    if (sunny && d.status !== 2) pr[inv] = d.ac_power_kw / (PEAK_KW * g / 1000);
}
// The connector reads the devices one after another, so under passing clouds each
// reading sees a slightly different sky. A moving average of each PR removes that
// noise, while a soiled inverter stays low reading after reading.
const avg = sunny ? (flow.get("avg") || {}) : {};
for (const inv of Object.keys(pr)) {
    avg[inv] = inv in avg ? avg[inv] + SMOOTHING * (pr[inv] - avg[inv]) : pr[inv];
    pr[inv] = avg[inv];
}
for (const inv of Object.keys(avg)) if (!(inv in pr)) delete avg[inv];
flow.set("avg", avg);
const values = Object.values(pr).sort((a, b) => a - b);
const median = values.length
    ? (values[Math.floor((values.length - 1) / 2)] + values[Math.ceil((values.length - 1) / 2)]) / 2
    : null;
const round = v => Math.round(v * 1000) / 1000;
data.plant_ac_kw = Math.round(data.plant_ac_kw * 10) / 10;
if (median !== null) data.pr_median = round(median);
if (sunny) data.pr_plant = round(data.plant_ac_kw / (PEAK_KW * INVERTERS.length * g / 1000));

const events = [];
for (const inv of INVERTERS) {
    const key = inv.replace("-", "_");
    const d = last[inv] || {};
    if (inv in pr) {
        data["pr_" + key] = round(pr[inv]);
        data["dev_" + key] = round(pr[inv] - median);
        events.push({ enabled: true, name: "Inverter underperforming",
            deviceDisplayName: inv, displayName: "pr_deviation",
            value: data["dev_" + key], operation: "<", threshold: MAX_DEVIATION, retries: 6 });
    }
    if (typeof d.status === "number") {
        events.push({ enabled: true, name: "Inverter trip",
            deviceDisplayName: inv, displayName: "status",
            value: d.status, operation: "==", threshold: 2, retries: 2 });
    }
}
node.status({ fill: sunny ? "green" : "grey", shape: "dot",
    text: sunny ? "PR " + data.pr_plant + ", median " + data.pr_median : "irradiance below " + MIN_IRRADIANCE });

const perf = { payload: { deviceDisplayName: "performance", timestamp: new Date().toISOString(),
    isa95: "%PREFIX%/performance", error: false, errorDescription: "", data: data } };
const alarms = events.length
    ? { payload: events, headers: { "Content-Type": "application/json" } } : null;
return [perf, alarms];
"""

FORECAST = r"""// Expected production of the plant for every forecast hour: the forecast
// shortwave radiation (W/m2) x the peak power of the plant x a typical PR.
// Open-Meteo sends the hourly forecast when it starts and when new hours come in,
// so the node keeps the hours ahead and sends them again with every reading of
// the current weather (every 10 minutes): an application that connects later,
// such as the bridge to the control center, receives the forecast too.
const PLANT_PEAK_KW = 1000;
const TYPICAL_PR = 0.85;
const m = msg.payload;
if (!m || m.error || !m.data || typeof m.data.shortwave_radiation !== "number") return null;
const expected = kw => Math.round(kw / 1000 * PLANT_PEAK_KW * TYPICAL_PR);
const hours = flow.get("forecast") || {};
const out = (timestamp, kw, type) => ({ payload: { deviceDisplayName: "forecast",
    timestamp: timestamp, isa95: "%PREFIX%/forecast", error: false, errorDescription: "",
    data: { expected_kw: kw, type: type } } });
if (m.type === "forecast") {
    hours[m.timestamp] = expected(m.data.shortwave_radiation);
    flow.set("forecast", hours);
    return out(m.timestamp, hours[m.timestamp], "forecast");
}
const now = Date.now();
for (const t of Object.keys(hours)) if (Date.parse(t) < now - 3600000) delete hours[t];
flow.set("forecast", hours);
const msgs = [out(m.timestamp, expected(m.data.shortwave_radiation), "realtime")];
for (const t of Object.keys(hours).sort()) msgs.push(out(t, hours[t], "forecast"));
node.status({ fill: "green", shape: "dot", text: (msgs.length - 1) + " forecast hours" });
return [msgs];
"""


def fn(id, name, func, x, y, wires, outputs=1):
    return {"id": id, "type": "function", "z": TAB, "name": name,
            "func": func.replace("%PREFIX%", PREFIX), "outputs": outputs, "timeout": 0,
            "noerr": 0, "initialize": "", "finalize": "", "libs": [], "x": x, "y": y,
            "wires": wires}


def mqin(id, name, topic, x, y, wires):
    return {"id": id, "type": "mqtt in", "z": TAB, "name": name, "topic": topic, "qos": "0",
            "datatype": "json", "broker": B, "nl": False, "rap": True, "rh": 0, "inputs": 0,
            "x": x, "y": y, "wires": wires}


def mqout(id, name, topic, x, y):
    return {"id": id, "type": "mqtt out", "z": TAB, "name": name, "topic": topic, "qos": "1",
            "retain": "false", "respTopic": "", "contentType": "", "userProps": "",
            "correl": "", "expiry": "", "broker": B, "x": x, "y": y, "wires": []}


def comment(id, name, x, y):
    return {"id": id, "type": "comment", "z": TAB, "name": name, "info": "", "x": x, "y": y,
            "wires": []}


flow = [
    {"id": TAB, "type": "tab", "label": "Solar plant SOLAR-01", "disabled": False,
     "info": "Performance ratio per inverter, alarms for Alert Manager and expected "
             "production from the weather forecast.", "env": []},
    comment("solar01c0000001", "Performance ratio and alarms", 190, 60),
    mqin("solar01n0000001", "Inverters and weather station", f"{PREFIX}/+", 190, 120,
         [["solar01n0000002"]]),
    fn("solar01n0000002", "Performance ratio", PERFORMANCE, 430, 120,
       [["solar01n0000003"], ["solar01n0000004"]], outputs=2),
    mqout("solar01n0000003", "Performance", f"{PREFIX}/performance", 650, 80),
    {"id": "solar01n0000004", "type": "http request", "z": TAB, "name": "Alert Manager",
     "method": "POST", "ret": "obj", "paytoqs": "ignore",
     "url": "http://alarmmanager:5100/event", "tls": "", "persist": False, "proxy": "",
     "insecureHTTPParser": False, "authType": "", "senderr": False, "headers": [],
     "x": 650, "y": 160, "wires": [["solar01n0000005"]]},
    {"id": "solar01n0000005", "type": "debug", "z": TAB, "name": "Alert Manager response",
     "active": False, "tosidebar": True, "console": False, "tostatus": False,
     "complete": "payload", "targetType": "msg", "statusVal": "", "statusType": "auto",
     "x": 670, "y": 220, "wires": []},
    comment("solar01c0000002", "Expected production from the forecast", 210, 300),
    mqin("solar01n0000006", "Weather forecast", f"{PREFIX}/weather", 160, 360,
         [["solar01n0000007"]]),
    fn("solar01n0000007", "Expected production", FORECAST, 410, 360, [["solar01n0000008"]]),
    mqout("solar01n0000008", "Forecast", f"{PREFIX}/forecast", 640, 360),
    {"id": B, "type": "mqtt-broker", "name": "Plant MQTT Broker", "broker": "mqttbbr",
     "port": "8883", "clientid": "nodered_solar01", "autoConnect": True, "usetls": False,
     "protocolVersion": "4", "keepalive": "60", "cleansession": True,
     "autoUnsubscribe": True, "birthTopic": "", "birthQos": "0", "birthPayload": "",
     "closeTopic": "", "willTopic": "", "sessionExpiry": ""},
]

if __name__ == "__main__":
    json.dump(flow, open(sys.argv[1], "w"), indent=2)
    print(len(flow), "nodes")
