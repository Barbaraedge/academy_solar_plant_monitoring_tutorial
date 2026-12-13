"""Builds the Grafana dashboard of the control center and the Grafana App Config.

Outputs:
  - dashboard-solar-plant.json   dashboard to import from the Grafana UI
  - appconfig-grafana.json       Grafana App Config with the dashboard preloaded

Data model in InfluxDB (bucket "acme"), written by the MQTT-Influxdb Ingester of the
control center from the topics that the plant forwards:
  - measurement "inverter": one series per inverter (tag "device" inv-01 ... inv-04)
  - measurement "weather_station": irradiance and temperatures of the plant
  - measurement "performance": PR per inverter, its deviation from the median, plant power
  - measurement "weather" and "forecast": Open-Meteo forecast and expected production
  - measurement "alarm": Alert Manager events; tag "device" names the alarm
  - tag "site" (solar01, ...) selects the plant.

Usage: python build_dashboard.py
"""
import json
import os

BUCKET = "acme"
DS = {"type": "influxdb", "uid": "${DS}"}
HERE = os.path.dirname(os.path.abspath(__file__))

SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05"]  # blue, orange, aqua, yellow
GOOD, WARN, CRIT, IDLE = "#0aac23", "#fbb315", "#dc3c3d", "#8e8e8e"
BRAND_RED = "#FB3449"
INVERTERS = ["inv-01", "inv-02", "inv-03", "inv-04"]
with open(os.path.join(HERE, "barbara-logo-white.b64")) as _f:
    LOGO_B64 = _f.read().strip()

ALARMS = ([(f"{i}_underperforming", f"{i} underperforming") for i in INVERTERS] +
          [(f"{i}_trip", f"{i} trip") for i in INVERTERS] +
          [("simulator_service", "Plant controller"), ("modbus_service", "Modbus link")])


def steps(*pairs):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in pairs]}


AGE_THRESHOLDS = steps((None, GOOD), (30, WARN), (120, CRIT))
PR_THRESHOLDS = steps((None, CRIT), (0.7, WARN), (0.78, GOOD))
STATUS_MAPPINGS = [{"type": "value", "options": {
    "standby": {"text": "Standby", "color": IDLE, "index": 0},
    "running": {"text": "Running", "color": GOOD, "index": 1},
    "fault": {"text": "Fault", "color": CRIT, "index": 2}}}]
OK_MAPPINGS = [{"type": "value", "options": {
    "ok": {"text": "OK", "color": GOOD, "index": 0},
    "alarm": {"text": "ALARM", "color": CRIT, "index": 1}}}]


def base(measurement, fields=None, extra=""):
    q = (f'from(bucket: "{BUCKET}")\n'
         f'  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n'
         f'  |> filter(fn: (r) => r._measurement == "{measurement}")\n'
         f'  |> filter(fn: (r) => r.site == "${{site}}")')
    if fields:
        q += "\n  |> filter(fn: (r) => " + " or ".join(f'r._field == "{f}"' for f in fields) + ")"
    return q + extra


def q_last(measurement, field):
    return base(measurement, [field]) + '\n  |> last()\n  |> keep(columns: ["_time", "_value"])'


def q_series(measurement, field, fn="mean"):
    return (base(measurement, [field]) +
            f'\n  |> aggregateWindow(every: v.windowPeriod, fn: {fn}, createEmpty: false)'
            '\n  |> keep(columns: ["_time", "_value"])')


def q_alarms(last):
    label = "".join(f'if r.device == "{d}" then "{lab}" else ' for d, lab in ALARMS) + "r.device"
    # Alarms are events: read from 30 days back, so an alarm that changed before the
    # time range still shows its current state.
    q = base("alarm", ["status"]).replace("start: v.timeRangeStart", "start: -30d")
    return (q +
            ('\n  |> last()' if last else '') +
            '\n  |> map(fn: (r) => ({_time: r._time, alarm: ' + label + ', '
            '_value: if (r.type == "service" and r._value) or (r.type == "variable" and not r._value) '
            'then "ok" else "alarm"}))'
            '\n  |> group(columns: ["alarm"])')


KEEP_VALUE = '\n  |> keep(columns: ["_value"])'


def target(ref, query):
    return {"refId": ref, "datasource": DS, "query": query}


def by_ref(ref, props):
    return {"matcher": {"id": "byFrameRefID", "options": ref},
            "properties": [{"id": k, "value": v} for k, v in props.items()]}


_next_id = [0]


def pid():
    _next_id[0] += 1
    return _next_id[0]


def pos(x, y, w, h):
    return {"x": x, "y": y, "w": w, "h": h}


def row(title, y):
    return {"id": pid(), "type": "row", "title": title, "collapsed": False,
            "gridPos": pos(0, y, 24, 1), "panels": []}


def tile(title, query, x, y, w, h, unit="", dec=None, thr=None, mappings=None, spark=False,
         desc="", size=36, text=False):
    color = {"mode": "thresholds"} if (thr or mappings) else {"mode": "fixed", "fixedColor": "text"}
    defaults = {"unit": unit, "displayName": title, "noValue": "—", "color": color}
    if dec is not None:
        defaults["decimals"] = dec
    if thr:
        defaults["thresholds"] = thr
    if mappings:
        defaults["mappings"] = mappings
        defaults.setdefault("thresholds", steps((None, "text")))
    return {
        "id": pid(), "type": "stat", "title": title, "description": desc, "datasource": DS,
        "gridPos": pos(x, y, w, h), "targets": [target("A", query)],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"],
                                      "fields": "/.*/" if text else "", "values": False},
                    "colorMode": "value", "graphMode": "area" if spark else "none",
                    "textMode": "value", "justifyMode": "center", "wideLayout": True,
                    "showPercentChange": False, "text": {"valueSize": size}},
    }


def timeseries(title, items, x, y, w, h, desc="", custom_extra=None, defaults_extra=None,
               draw="line"):
    """items: (refId, query, label, unit, color[, props])."""
    overrides = []
    for it in items:
        ref, _, label, unit, color = it[:5]
        props = {"displayName": label, "unit": unit, "color": {"mode": "fixed", "fixedColor": color}}
        if len(it) > 5:
            props.update(it[5])
        overrides.append(by_ref(ref, props))
    custom = {"drawStyle": draw, "lineWidth": 2, "fillOpacity": 12, "gradientMode": "opacity",
              "showPoints": "never", "lineInterpolation": "linear", "axisBorderShow": False,
              "axisLabel": "", "insertNulls": 120000, "spanNulls": False}
    custom.update(custom_extra or {})
    return {
        "id": pid(), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
        "gridPos": pos(x, y, w, h), "targets": [target(it[0], it[1]) for it in items],
        "fieldConfig": {"defaults": {"custom": custom, **(defaults_extra or {})},
                        "overrides": overrides},
        "options": {"legend": {"displayMode": "list", "placement": "bottom",
                               "showLegend": len(items) > 1},
                    "tooltip": {"mode": "multi"}},
    }



def q_inv(field, last=False, fn="mean"):
    q = base("inverter", [field])
    q += ('\n  |> last()' if last else
          f'\n  |> aggregateWindow(every: v.windowPeriod, fn: {fn}, createEmpty: false)')
    return q + '\n  |> keep(columns: ["_time", "_value", "device"])\n  |> group(columns: ["device"])'


def header(y):
    html = (
        '<div style="display:flex;align-items:center;justify-content:space-between;'
        'height:100%;padding:0 8px;">'
        '<div style="display:flex;align-items:center;gap:22px;">'
        f'<img src="data:image/png;base64,{LOGO_B64}" alt="Barbara" style="height:30px;"/>'
        f'<div style="width:1px;height:34px;background:{BRAND_RED};"></div>'
        '<div>'
        '<div style="font-size:22px;font-weight:600;letter-spacing:0.2px;line-height:1.2;">'
        'Solar Plant Performance</div>'
        '<div style="font-size:13px;opacity:0.6;margin-top:2px;">'
        'Acme Energy &middot; plant ${site} &middot; analyzed at the edge, '
        'monitored from the control center</div>'
        '</div></div>'
        '<div style="font-size:12px;opacity:0.55;text-align:right;line-height:1.5;">'
        'Live &middot; refresh 5 s<br/>Barbara Edge Platform</div>'
        '</div>')
    return {"id": pid(), "type": "text", "title": "", "transparent": True,
            "gridPos": pos(0, y, 24, 3),
            "options": {"mode": "html", "content": html,
                        "code": {"language": "plaintext", "showLineNumbers": False,
                                 "showMiniMap": False}}}


def by_name(name, props):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": k, "value": v} for k, v in props.items()]}


def inverter_colors():
    return [by_name(i, {"color": {"mode": "fixed", "fixedColor": SERIES[n]}})
            for n, i in enumerate(INVERTERS)]


def build_dashboard():
    p = [header(0)]
    y = 3
    p.append(row("Plant now", y)); y += 1
    data_age = (base("weather_station", ["poa_irradiance_wm2"]) + '\n  |> last()'
                '\n  |> map(fn: (r) => ({_time: r._time, '
                '_value: float(v: uint(v: now()) - uint(v: r._time)) / 1000000000.0}))')
    energy = (base("inverter", ["energy_kwh"]) + '\n  |> spread()'
              '\n  |> group()\n  |> sum()\n  |> keep(columns: ["_value"])')
    p += [
        tile("Plant power", q_last("performance", "plant_ac_kw"), 0, y, 4, 5, "kwatt", 0,
             spark=True, desc="AC power delivered by the four inverters."),
        tile("Irradiance", q_last("weather_station", "poa_irradiance_wm2"), 4, y, 4, 5,
             "Wm2", 0, desc="Irradiance on the plane of the panels, from the pyranometer "
                            "of the weather station."),
        tile("Plant PR", q_last("performance", "pr_plant"), 8, y, 4, 5, "percentunit", 1,
             PR_THRESHOLDS, desc="Performance ratio of the plant: delivered power divided "
                                 "by the power the panels would give at the measured "
                                 "irradiance. Calculated when the irradiance is 200 W/m² "
                                 "or more."),
        tile("Module temperature", q_last("weather_station", "module_temp_c"), 12, y, 4, 5,
             "celsius", 1),
        tile("Energy", energy, 16, y, 4, 5, "kwatth", 0,
             desc="Energy delivered by the plant in the selected time range."),
        tile("Data age", data_age, 20, y, 4, 5, "s", 0, AGE_THRESHOLDS,
             desc="Seconds since the last reading from the plant. It grows while the link "
                  "is down; the buffered readings fill the gap when it returns."),
    ]
    y += 5

    p.append(row("Performance", y)); y += 1
    power = timeseries("Plant power and irradiance", [
        ("A", q_series("performance", "plant_ac_kw"), "Plant power", "kwatt", SERIES[0]),
        ("B", q_series("weather_station", "poa_irradiance_wm2"), "Irradiance", "Wm2",
         SERIES[3], {"custom.axisPlacement": "right", "custom.fillOpacity": 0,
                     "custom.lineStyle": {"fill": "dash", "dash": [8, 6]}}),
    ], 0, y, 12, 9, desc="AC power of the plant and irradiance on the panels. Clouds "
                         "lower both together.",
        defaults_extra={"min": 0, "decimals": 0})
    pr_items = []
    for n, inv in enumerate(INVERTERS):
        pr_items.append((chr(65 + n), q_series("performance", "pr_" + inv.replace("-", "_")),
                         inv, "percentunit", SERIES[n]))
    pr = timeseries("Performance ratio per inverter", pr_items, 12, y, 12, 9,
                    desc="PR of each inverter. The inverters of a healthy plant stay "
                         "together; a soiled or degraded inverter falls below the others. "
                         "The PR is not calculated below 200 W/m².",
                    defaults_extra={"min": 0.5, "max": 1, "decimals": 2},
                    custom_extra={"fillOpacity": 0})
    p += [power, pr]
    y += 9

    p.append(row("Inverters", y)); y += 1
    # 0 standby, 1 running, 2 fault: mapped to text, as value mappings on floats stay grey
    status_q = (q_inv("status", fn="last") +
                '\n  |> map(fn: (r) => ({r with _value: if r._value > 1.5 then "fault" '
                'else if r._value > 0.5 then "running" else "standby"}))')
    timeline = {
        "id": pid(), "type": "state-timeline", "title": "Inverter status", "datasource": DS,
        "description": "Standby (night), running and fault periods of each inverter.",
        "gridPos": pos(0, y, 12, 7),
        "targets": [target("A", status_q)],
        "fieldConfig": {"defaults": {"mappings": STATUS_MAPPINGS,
                                     "color": {"mode": "thresholds"},
                                     "thresholds": steps((None, IDLE)),
                                     "displayName": "${__field.labels.device}",
                                     "custom": {"fillOpacity": 80, "lineWidth": 0}},
                        "overrides": []},
        "options": {"showValue": "never", "mergeValues": True, "rowHeight": 0.8,
                    "alignValue": "left", "legend": {"showLegend": False},
                    "tooltip": {"mode": "single"}},
    }
    inv_power = timeseries("AC power per inverter", [
        ("A", q_inv("ac_power_kw"), "", "kwatt", SERIES[0])], 12, y, 12, 7,
        defaults_extra={"min": 0, "decimals": 0,
                        "displayName": "${__field.labels.device}"},
        custom_extra={"fillOpacity": 0})
    inv_power["fieldConfig"]["overrides"] = inverter_colors()
    inv_power["options"]["legend"]["showLegend"] = True
    p += [timeline, inv_power]
    y += 7

    p.append(row("Forecast and alarms", y)); y += 1
    forecast = (f'from(bucket: "{BUCKET}")\n'
                '  |> range(start: now(), stop: 24h)\n'
                '  |> filter(fn: (r) => r._measurement == "forecast")\n'
                '  |> filter(fn: (r) => r.site == "${site}" and r._field == "expected_kw")\n'
                '  |> group()\n  |> sort(columns: ["_time"])\n'
                '  |> unique(column: "_time")\n'
                '  |> map(fn: (r) => ({hour: string(v: r._time), expected: r._value}))')
    # a bar chart, not a time series: the hours ahead are outside the dashboard time range
    forecast_chart = {
        "id": pid(), "type": "barchart", "title": "Expected production, next 24 h",
        "datasource": DS,
        "description": "Expected power of the plant for the next hours, calculated on the "
                       "plant node from the radiation forecast of Open-Meteo for the plant "
                       "location.",
        "gridPos": pos(0, y, 10, 10), "targets": [target("A", forecast)],
        "fieldConfig": {"defaults": {"unit": "kwatt", "decimals": 0, "min": 0,
                                     "noValue": "No forecast received yet",
                                     "color": {"mode": "fixed", "fixedColor": SERIES[2]},
                                     "custom": {"fillOpacity": 80, "lineWidth": 0}},
                        "overrides": []},
        "options": {"xField": "hour", "orientation": "vertical", "showValue": "never",
                    "barWidth": 0.8, "legend": {"showLegend": False},
                    "tooltip": {"mode": "single"}, "xTickLabelRotation": 0,
                    "xTickLabelSpacing": 100},
        "transformations": [{"id": "convertFieldType", "options": {
            "conversions": [{"targetField": "hour", "destinationType": "time"}]}}],
    }
    status = {
        "id": pid(), "type": "stat", "title": "Alarms", "datasource": DS,
        "description": "Last state of every alarm of the Alert Manager of the plant: "
                       "underperforming and tripped inverters, and the health of the plant "
                       "services.",
        "gridPos": pos(10, y, 14, 4),
        "targets": [target("A", q_alarms(last=True) + '\n  |> keep(columns: ["alarm", "_value"])')],
        "fieldConfig": {"defaults": {"mappings": OK_MAPPINGS, "color": {"mode": "thresholds"},
                                     "thresholds": steps((None, "text")), "noValue": "—",
                                     "displayName": "${__field.labels.alarm}"},
                        "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "/.*/", "values": False},
                    "colorMode": "background", "graphMode": "none", "textMode": "value_and_name",
                    "justifyMode": "center", "orientation": "vertical", "wideLayout": True,
                    "showPercentChange": False, "text": {"titleSize": 12, "valueSize": 16}},
    }
    alarm_timeline = {
        "id": pid(), "type": "state-timeline", "title": "Alarm history", "datasource": DS,
        "gridPos": pos(10, y + 4, 14, 6), "targets": [target("A", q_alarms(last=False))],
        "fieldConfig": {"defaults": {"mappings": OK_MAPPINGS, "color": {"mode": "thresholds"},
                                     "thresholds": steps((None, IDLE)),
                                     "displayName": "${__field.labels.alarm}",
                                     "custom": {"fillOpacity": 80, "lineWidth": 0}},
                        "overrides": []},
        "options": {"showValue": "never", "mergeValues": True, "rowHeight": 0.8,
                    "alignValue": "left", "legend": {"showLegend": False},
                    "tooltip": {"mode": "single"}},
    }
    p += [forecast_chart, status, alarm_timeline]

    return {
        "annotations": {"list": [{"builtIn": 1, "datasource": {"type": "grafana",
                                                                "uid": "-- Grafana --"},
                                  "enable": True, "hide": True,
                                  "iconColor": "rgba(0, 211, 255, 1)",
                                  "name": "Annotations & Alerts", "type": "dashboard"}]},
        "editable": True, "fiscalYearStartMonth": 0, "graphTooltip": 1, "id": None, "links": [],
        "liveNow": False,
        "title": "Acme — Solar Plant Performance",
        "uid": "acme-solar-plant",
        "tags": ["energy", "solar", "barbara", "demo"],
        "timezone": "", "weekStart": "", "schemaVersion": 39, "version": 1,
        "time": {"from": "now-30m", "to": "now"},
        "refresh": "5s",
        "templating": {"list": [
            {"name": "DS", "label": "InfluxDB", "type": "datasource", "query": "influxdb",
             "current": {}, "hide": 0},
            {"name": "site", "label": "Plant", "type": "query", "datasource": DS,
             "query": f'import "influxdata/influxdb/schema"\n'
                      f'schema.tagValues(bucket: "{BUCKET}", tag: "site")',
             "definition": f'schema.tagValues(bucket: "{BUCKET}", tag: "site")',
             "refresh": 2, "sort": 1, "multi": False, "includeAll": False,
             "current": {}, "hide": 0},
        ]},
        "panels": p,
    }


def dump(obj, name):
    with open(os.path.join(HERE, name), "w") as f:
        json.dump(obj, f, indent=2, ensure_ascii=True)
        f.write("\n")
    print("written", name)


if __name__ == "__main__":
    dash = build_dashboard()
    dump(dash, "dashboard-solar-plant.json")
    dump({"grafana": {"defaultDashboards": [dash]}}, "appconfig-grafana.json")
