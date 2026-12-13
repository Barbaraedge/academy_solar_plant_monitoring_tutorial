"""Photovoltaic plant simulator for Barbara.

Simulates a solar plant of four string inverters and a weather station with a
plane-of-array pyranometer, as the plant controller of a real site would
expose them, and serves the data on a Modbus TCP server (holding registers,
IEEE 754 float32, high word first). The Marketplace Modbus Connector reads them.

The simulated day runs faster than real time (timeScale), so a full day from
sunrise to sunset takes a few minutes. The scenario and the other parameters
come from appconfig.json, which is reloaded when it changes. The night passes
four times faster than the day.
"""
import asyncio
import json
import logging
import math
import os
import random
import struct

from pymodbus.datastore import (
    ModbusSequentialDataBlock,
    ModbusServerContext,
    ModbusSlaveContext,
)
from pymodbus.server import ModbusTcpServer

APPCONFIG = os.environ.get("APPCONFIG_PATH", "/appconfig/appconfig.json")

# Register map: each device starts at its base address, each variable takes
# two holding registers (float32).
INVERTERS = ["inv-01", "inv-02", "inv-03", "inv-04"]
INVERTER_VARS = ["ac_power_kw", "dc_power_kw", "dc_voltage_v", "energy_kwh",
                 "status", "temperature_c"]
STATION_VARS = ["poa_irradiance_wm2", "module_temp_c", "ambient_temp_c", "hour_of_day"]
BASE = {name: 20 * i for i, name in enumerate(INVERTERS)}
BASE["weather-station"] = 80
SIZE = 100

SCENARIOS = ("clear", "clouds", "soiling", "inverter_trip")
SOILED, TRIPPED = "inv-03", "inv-02"

STANDBY, RUNNING, FAULT = 0.0, 1.0, 2.0

DEFAULTS = {
    "scenario": "clear",
    "timeScale": 60,
    "startHour": 9,
    "modbusPort": 5020,
    "inverterPeakKw": 250.0,
    "inverterMaxAcKw": 230.0,
    "soilingLossPct": 15,
    "debugLevel": "info",
}

log = logging.getLogger("pv_plant_simulator")


class Config:
    """Read appconfig.json and reload it when it changes (mtime)."""

    def __init__(self, path):
        self.path = path
        self.mtime = None
        self.data = dict(DEFAULTS)

    def reload(self):
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            return False
        if mtime == self.mtime:
            return False
        self.mtime = mtime
        try:
            with open(self.path) as f:
                new = json.load(f).get("pvPlantSimulator", {})
        except (OSError, ValueError) as e:
            log.error("invalid appconfig, keeping the previous one: %s", e)
            return False
        data = dict(DEFAULTS)
        data.update(new)
        if data["scenario"] not in SCENARIOS:
            log.error("invalid scenario '%s' (%s); using 'clear'",
                      data["scenario"], ", ".join(SCENARIOS))
            data["scenario"] = "clear"
        self.data = data
        logging.getLogger().setLevel(str(data["debugLevel"]).upper())
        log.info("appconfig loaded: scenario=%s timeScale=%s", data["scenario"], data["timeScale"])
        return True

    def __getitem__(self, k):
        return self.data[k]


def float_to_registers(value):
    hi, lo = struct.unpack(">HH", struct.pack(">f", float(value)))
    return [hi, lo]


class Plant:
    """Four inverters of the same size under the same sky."""

    def __init__(self, cfg):
        self.seconds = float(cfg["startHour"]) * 3600
        self.cloud = 1.0
        self.cloud_target = 1.0
        self.energy = {inv: 0.0 for inv in INVERTERS}
        # Small, fixed differences between inverters (strings, cabling)
        self.mismatch = {inv: random.uniform(0.985, 1.005) for inv in INVERTERS}

    @property
    def hour(self):
        return (self.seconds / 3600) % 24

    def clear_sky(self):
        """Plane-of-array irradiance of a clear day, peak 1000 W/m2 at 13:00."""
        h = self.hour
        if h <= 6.5 or h >= 19.5:
            return 0.0
        return 1000.0 * math.sin(math.pi * (h - 6.5) / 13) ** 1.3

    def step(self, cfg, dt):
        # The night passes four times faster, so the test waits less for the sun.
        if self.clear_sky() == 0.0:
            dt *= 4
        self.seconds += dt
        scenario = cfg["scenario"]

        # Passing clouds: the sky moves toward a random cover every few
        # simulated minutes, the same for the whole plant.
        if scenario == "clouds":
            if abs(self.cloud - self.cloud_target) < 0.02:
                self.cloud_target = random.choice([1.0, 0.85, 0.6, 0.35, 0.25])
            self.cloud += (self.cloud_target - self.cloud) * min(1.0, dt / 900)
        else:
            self.cloud += (1.0 - self.cloud) * min(1.0, dt / 900)

        g = self.clear_sky() * self.cloud * random.uniform(0.99, 1.01)
        h = self.hour
        ambient = 14 + 10 * math.sin(math.pi * (h - 9) / 12) if 9 <= h <= 21 else 14 - 2 * random.random()
        module = ambient + g / 800 * 25

        values = {"weather-station": {
            "poa_irradiance_wm2": round(g, 1),
            "module_temp_c": round(module, 1),
            "ambient_temp_c": round(ambient, 1),
            "hour_of_day": round(h, 2),
        }}

        peak, max_ac = float(cfg["inverterPeakKw"]), float(cfg["inverterMaxAcKw"])
        temp_factor = 1 - 0.004 * (module - 25)
        for inv in INVERTERS:
            soil = 1 - float(cfg["soilingLossPct"]) / 100 if scenario == "soiling" and inv == SOILED else 1.0
            tripped = scenario == "inverter_trip" and inv == TRIPPED
            dc = peak * g / 1000 * temp_factor * 0.97 * soil * self.mismatch[inv]
            if tripped:
                status, ac, dc = FAULT, 0.0, 0.0
            elif g < 20:
                status, ac, dc = STANDBY, 0.0, 0.0
            else:
                status, ac = RUNNING, min(dc * 0.975, max_ac)
            self.energy[inv] += ac * dt / 3600
            values[inv] = {
                "ac_power_kw": round(ac, 2),
                "dc_power_kw": round(dc, 2),
                "dc_voltage_v": round(620 - 2.2 * (module - 25), 1) if status == RUNNING else 0.0,
                "energy_kwh": round(self.energy[inv], 2),
                "status": status,
                "temperature_c": round(ambient + ac / max_ac * 22 + random.uniform(-0.3, 0.3), 1),
            }
        return values


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = Config(APPCONFIG)
    cfg.reload()
    plant = Plant(cfg)

    block = ModbusSequentialDataBlock(0, [0] * SIZE)
    slave = ModbusSlaveContext(hr=block, zero_mode=True)
    context = ModbusServerContext(slaves=slave, single=True)
    server = ModbusTcpServer(context, address=("0.0.0.0", int(cfg["modbusPort"])))
    asyncio.create_task(server.serve_forever())
    log.info("Modbus TCP server listening on :%s", cfg["modbusPort"])

    last_log = -1
    while True:
        cfg.reload()
        values = plant.step(cfg, float(cfg["timeScale"]))
        for device, data in values.items():
            names = STATION_VARS if device == "weather-station" else INVERTER_VARS
            regs = []
            for name in names:
                regs += float_to_registers(data[name])
            context[0].setValues(3, BASE[device], regs)

        hour = int(plant.hour)
        if hour != last_log:
            last_log = hour
            ws = values["weather-station"]
            log.info("hour=%02d:00 irradiance=%.0f W/m2 power=%s kW scenario=%s", hour,
                     ws["poa_irradiance_wm2"],
                     "/".join(f'{values[i]["ac_power_kw"]:.0f}' for i in INVERTERS),
                     cfg["scenario"])
        await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main())
