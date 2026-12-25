#!/usr/bin/env python3
"""Brug tussen de Domoticz plugin en pyBYD.

Draait als apart proces in een eigen venv, omdat de Rust-modules van pyBYD
(pydantic, cryptography) niet in de sub-interpreter van Domoticz horen.

Protocol: een JSON-object per regel.
  stdin  : {"cmd": "poll"} / {"cmd": "lock"} / {"cmd": "climate_on", "temp": 21} ...
  stdout : {"type": "data" | "result" | "log" | "fatal" | "ready", ...}

Instellingen komen uit omgevingsvariabelen (BYD_USERNAME, BYD_PASSWORD, ...),
zodat wachtwoorden niet in de proceslijst zichtbaar zijn.
"""

import asyncio
import json
import logging
import os
import sys
import threading
import time
import urllib.request

from pybyd import (
    __version__ as PYBYD_VERSION,
    BydAuthenticationError,
    BydClient,
    BydConfig,
    BydControlPasswordError,
    BydEndpointNotSupportedError,
    BydError,
    BydServiceBusyError,
    minutes_to_time_span,
)
from pybyd.models import BatteryHeatParams, ClimateStartParams

POLL_MIN = max(5, int(os.environ.get("BYD_POLL_MINUTES", "15")))
POLL_CHARGING_MIN = 5       # sneller verversen tijdens het laden
BACKOFF_MAX_MIN = 60        # maximale pauze als de BYD-server "busy" meldt
ENERGY_EVERY_SEC = 3600     # verbruik verandert langzaam
CLIMATE_MINUTES = 20        # 10, 15, 20, 25 of 30
UPDATE_CHECK_SEC = 24 * 3600   # controle op nieuwe pyBYD; 7 * 24 * 3600 = wekelijks
PYPI_URL = "https://pypi.org/pypi/pybyd/json"


def emit(msg_type, **fields):
    """Stuur een bericht naar de plugin."""
    print(json.dumps({"type": msg_type, **fields}, default=str), flush=True)


def log(text, level="info"):
    emit("log", level=level, text=text)


def to_bar(value, unit):
    """Bandenspanning omrekenen naar bar (unit: 1=bar, 2=psi, 3=kPa)."""
    if value is None or value <= 0:
        return None
    if unit == 2:
        return round(value * 0.0689476, 2)
    if unit == 3:
        return round(value / 100.0, 2)
    return round(value, 2)


def version_key(text):
    """'0.0.98' -> (0, 0, 98), zodat 0.0.100 hoger is dan 0.0.99."""
    return tuple(int(part) for part in text.split(".") if part.isdigit())


def latest_version():
    with urllib.request.urlopen(PYPI_URL, timeout=5) as response:
        return json.load(response)["info"]["version"]


async def check_updates():
    """Controleer bij de start en daarna periodiek; installeert zelf niets."""
    while True:
        try:
            latest = await asyncio.to_thread(latest_version)
            emit("version", installed=PYBYD_VERSION, latest=latest,
                 newer=version_key(latest) > version_key(PYBYD_VERSION))
        except (OSError, ValueError, KeyError) as exc:
            log(f"Versiecontrole mislukt: {exc}")
        await asyncio.sleep(UPDATE_CHECK_SEC)


class Bridge:
    def __init__(self, client):
        self.client = client
        self.vin = ""
        self.unsupported = set()
        self.busy_count = 0
        self.charging = False
        self.ac_running = False
        self.temp_offset = None
        self.last_energy = None

    async def fetch(self, name, func):
        """Voer een uitvraag uit; een fout in het ene onderdeel stopt de rest niet."""
        if name in self.unsupported:
            return None
        try:
            return await func(self.vin)
        except BydEndpointNotSupportedError as exc:
            self.unsupported.add(name)
            log(f"'{name}' wordt niet ondersteund voor deze auto/account: {exc}")
        except BydServiceBusyError:
            self.busy = True
            log(f"BYD-server is druk bij '{name}', later opnieuw")
        except BydError as exc:
            log(f"Ophalen van '{name}' mislukt: {exc}", "error")
        return None

    async def poll(self):
        self.busy = False
        data = {}

        rt = await self.fetch("realtime", self.client.get_vehicle_realtime)
        if rt is not None:
            unit = int(rt.tire_press_unit) if rt.tire_press_unit is not None else 1
            rng = rt.endurance_mileage if rt.endurance_mileage is not None else rt.ev_endurance
            data.update(
                soc=rt.elec_percent,
                range_km=rng,
                odometer=rt.total_mileage,
                speed=rt.speed,
                temp_in=rt.temp_in_car,
                locked=rt.is_locked,
                # alleen melden als de auto de status echt doorgeeft
                door_open=rt.is_any_door_open if rt.left_front_door is not None else None,
                window_open=rt.is_any_window_open if rt.left_front_window is not None else None,
                vehicle_on=rt.is_vehicle_on if rt.power_gear is not None else None,
                tire_lf=to_bar(rt.left_front_tire_pressure, unit),
                tire_rf=to_bar(rt.right_front_tire_pressure, unit),
                tire_lr=to_bar(rt.left_rear_tire_pressure, unit),
                tire_rr=to_bar(rt.right_rear_tire_pressure, unit),
                time_to_full=rt.time_to_full_minutes,
            )

        ch = await self.fetch("laden", self.client.get_charging_status)
        if ch is not None:
            self.charging = ch.is_charging
            power_w = 0
            if ch.is_charging:
                power = ch.charge_power
                unit = (ch.charge_power_unit or "kW").lower()
                power_w = None if power is None else abs(power) * (1000 if unit == "kw" else 1)
            data.update(plugged=ch.is_connected, charging=ch.is_charging, power_w=power_w)
            if data.get("soc") is None:
                data["soc"] = ch.soc
            if data.get("time_to_full") is None:
                data["time_to_full"] = ch.time_to_full_minutes
        elif rt is not None and rt.is_charging is not None:
            self.charging = bool(rt.is_charging)
            data["charging"] = self.charging

        hvac = await self.fetch("klimaat", self.client.get_hvac_status)
        if hvac is not None:
            self.temp_offset = hvac.temp_offset
            if hvac.status is not None:
                self.ac_running = hvac.is_ac_on
                data["ac_on"] = self.ac_running
            data["temp_out"] = hvac.temp_out_car
            if data.get("temp_in") is None:
                data["temp_in"] = hvac.temp_in_car

        gps = await self.fetch("gps", self.client.get_gps_info)
        if gps is not None and gps.latitude and gps.longitude:
            data.update(lat=gps.latitude, lon=gps.longitude)

        if self.last_energy is None or time.monotonic() - self.last_energy > ENERGY_EVERY_SEC:
            energy = await self.fetch("verbruik", self.client.get_energy_consumption)
            if energy is not None:
                self.last_energy = time.monotonic()
                near = energy.nearest_energy_consumption
                if near is not None:
                    data["consumption"] = near.avg_ev_consumption

        self.busy_count = self.busy_count + 1 if self.busy else 0
        if data:
            emit("data", values={k: v for k, v in data.items() if v is not None})

    def next_delay(self):
        """Seconden tot de volgende uitvraag."""
        minutes = min(POLL_MIN, POLL_CHARGING_MIN) if self.charging else POLL_MIN
        if self.busy_count:
            minutes = min(BACKOFF_MAX_MIN, minutes * 2 ** min(self.busy_count, 4))
        return minutes * 60

    def climate_params(self, temp, adjust=False):
        kwargs = {"temperature": float(temp), "time_span": minutes_to_time_span(CLIMATE_MINUTES)}
        if self.temp_offset is not None:
            kwargs["temp_offset"] = self.temp_offset
        if adjust:
            kwargs["air_set"] = "14"    # temperatuur van een lopende sessie aanpassen
        return ClimateStartParams(**kwargs)

    async def command(self, msg):
        cmd = msg.get("cmd")
        c, vin = self.client, self.vin
        actions = {
            "lock": lambda: c.lock(vin),
            "unlock": lambda: c.unlock(vin),
            "climate_on": lambda: c.start_climate(vin, params=self.climate_params(msg.get("temp", 21))),
            "climate_temp": lambda: c.start_climate(vin, params=self.climate_params(msg.get("temp", 21), True)),
            "climate_off": lambda: c.stop_climate(vin),
            "find": lambda: c.find_car(vin),
            "flash": lambda: c.flash_lights(vin),
            "close_windows": lambda: c.close_windows(vin),
            "battery_heat_on": lambda: c.set_battery_heat(vin, params=BatteryHeatParams(on=True)),
            "battery_heat_off": lambda: c.set_battery_heat(vin, params=BatteryHeatParams(on=False)),
            "start_charging": lambda: c.start_charging(vin),
        }
        if cmd not in actions:
            log(f"Onbekend commando: {cmd}", "error")
            return
        # Temperatuur wijzigen heeft alleen zin als de airco al loopt
        if cmd == "climate_temp" and not self.ac_running:
            return
        try:
            result = await actions[cmd]()
            # start_charging geeft bij mislukken een exception, geen 'success'
            ok = bool(getattr(result, "success", True))
            emit("result", cmd=cmd, ok=ok, text="uitgevoerd" if ok else "door de auto geweigerd")
        except (BydError, ValueError) as exc:
            emit("result", cmd=cmd, ok=False, text=str(exc))


def start_stdin_reader(loop, queue):
    """Lees commando's in een aparte thread; EOF betekent: stoppen."""
    def reader():
        for line in sys.stdin:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, json.loads(line))
            except json.JSONDecodeError:
                pass
        loop.call_soon_threadsafe(queue.put_nowait, None)

    threading.Thread(target=reader, daemon=True).start()


async def run(bridge, queue):
    client = bridge.client
    await client.login()
    vehicles = await client.get_vehicles()
    if not vehicles:
        emit("fatal", text="Geen voertuigen gevonden bij dit account")
        return

    wanted = os.environ.get("BYD_VIN", "").strip().upper()
    matches = [v for v in vehicles if v.vin.upper() == wanted] if wanted else vehicles[:1]
    if not matches:
        emit("fatal", text=f"VIN {wanted} niet gevonden bij dit account")
        return
    vehicle = matches[0]
    bridge.vin = vehicle.vin

    commands = False
    if os.environ.get("BYD_CONTROL_PIN"):
        # Precies een poging: herhaald een foute PIN sturen blokkeert de bediening
        try:
            await client.verify_command_access(bridge.vin)
            commands = True
        except BydControlPasswordError as exc:
            log(f"PIN geweigerd, bediening staat uit: {exc}", "error")
        except BydError as exc:
            log(f"PIN niet te controleren, bediening staat uit: {exc}", "error")

    emit("ready", model=vehicle.model_name, commands=commands)

    loop = asyncio.get_running_loop()
    next_poll = loop.time()
    while True:
        try:
            msg = await asyncio.wait_for(queue.get(), max(0, next_poll - loop.time()))
        except TimeoutError:
            await bridge.poll()
            next_poll = loop.time() + bridge.next_delay()
            continue
        if msg.get("cmd") == "poll":
            next_poll = loop.time()
        elif not commands:
            emit("result", cmd=msg.get("cmd"), ok=False, text="bediening uit (geen geldige PIN)")
        else:
            await bridge.command(msg)
            # even wachten tot de auto de nieuwe status heeft doorgegeven
            next_poll = min(next_poll, loop.time() + 15)


async def main():
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(name)s: %(message)s")
    queue = asyncio.Queue()
    start_stdin_reader(asyncio.get_running_loop(), queue)

    # commando's apart opvangen zodat stoppen ook tijdens een lange uitvraag werkt
    commands = asyncio.Queue()

    async def dispatch(task):
        while True:
            msg = await queue.get()
            if msg is None:
                task.cancel()
                return
            commands.put_nowait(msg)

    async with BydClient(BydConfig.from_env()) as client:
        task = asyncio.create_task(run(Bridge(client), commands))
        dispatcher = asyncio.create_task(dispatch(task))
        updates = asyncio.create_task(check_updates())
        try:
            await task
        except asyncio.CancelledError:
            pass
        finally:
            dispatcher.cancel()
            updates.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except BydAuthenticationError as exc:
        # niet opnieuw proberen, anders kan het account geblokkeerd raken
        emit("fatal", text=f"Inloggen mislukt, controleer e-mail/wachtwoord: {exc}")
        sys.exit(2)
    except Exception as exc:
        emit("log", level="error", text=f"Brug gestopt: {type(exc).__name__}: {exc}")
        sys.exit(1)
