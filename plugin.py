# Domoticz Python plugin voor BYD elektrische auto's (via pyBYD)
#
"""
<plugin key="BydEV" name="BYD EV (pyBYD)" author="Eddy" version="1.1.1" externallink="https://github.com/jkaberg/pyBYD">
    <description>
        <h2>BYD EV</h2>
        Uitlezen en bedienen van een BYD via de BYD-cloud.<br/>
        Voer eerst <b>install.sh</b> uit in de pluginmap.<br/>
        Gebruik bij voorkeur een tweede BYD-account waarmee de auto gedeeld is.<br/><br/>
        pyBYD geinstalleerd: <b><span id="pybyd-installed">onbekend (voer install.sh uit)</span></b><br/>
        Nieuwste op PyPI: <img src="https://img.shields.io/pypi/v/pybyd" alt="niet beschikbaar"/>
    </description>
    <params>
        <param field="Username" label="BYD e-mail" width="250px" required="true"/>
        <param field="Password" label="BYD wachtwoord" width="250px" required="true" password="true"/>
        <param field="Mode1" label="Bedienings-PIN (leeg = alleen uitlezen)" width="80px" password="true"/>
        <param field="Mode2" label="Landcode" width="40px" default="NL"/>
        <param field="Mode3" label="Interval (minuten, min. 5)" width="50px" default="15"/>
        <param field="Mode4" label="VIN (leeg = eerste auto)" width="200px"/>
        <param field="Mode5" label="Python in venv (leeg = pluginmap/venv)" width="300px"/>
        <param field="Mode6" label="Debug" width="80px">
            <options>
                <option label="Uit" value="0" default="true"/>
                <option label="Aan" value="1"/>
            </options>
        </param>
    </params>
</plugin>
"""
import json
import math
import os
import queue
import subprocess
import threading
import time

import Domoticz

# Unit: (naam, argumenten voor Domoticz.Device)
CUSTOM = lambda axis: {"TypeName": "Custom", "Options": {"Custom": "1;" + axis}}
PUSH = {"Type": 244, "Subtype": 73, "Switchtype": 9}
SWITCH = {"Type": 244, "Subtype": 73, "Switchtype": 0}
CONTACT = {"Type": 244, "Subtype": 73, "Switchtype": 2}
DOORLOCK = {"Type": 244, "Subtype": 73, "Switchtype": 19}   # On = op slot

DEVICES = {
    1: ("Accu", {"TypeName": "Percentage"}),
    2: ("Actieradius", CUSTOM("km")),
    3: ("Kilometerstand", CUSTOM("km")),
    4: ("Laadstatus", {"TypeName": "Text"}),
    5: ("Laadvermogen", {"TypeName": "Usage"}),
    6: ("Tijd tot vol", {"TypeName": "Text"}),
    7: ("Stekker aangesloten", SWITCH),
    8: ("Temperatuur binnen", {"TypeName": "Temperature"}),
    9: ("Temperatuur buiten", {"TypeName": "Temperature"}),
    10: ("Slot", DOORLOCK),
    11: ("Portieren", CONTACT),
    12: ("Ramen", CONTACT),
    13: ("Klimaat", SWITCH),
    14: ("Klimaat temperatuur", {"Type": 242, "Subtype": 1}),
    15: ("Auto aan", SWITCH),
    16: ("Band linksvoor", {"TypeName": "Pressure"}),
    17: ("Band rechtsvoor", {"TypeName": "Pressure"}),
    18: ("Band linksachter", {"TypeName": "Pressure"}),
    19: ("Band rechtsachter", {"TypeName": "Pressure"}),
    20: ("Locatie", {"TypeName": "Text"}),
    21: ("Afstand tot huis", CUSTOM("km")),
    22: ("Thuis", SWITCH),
    23: ("Snelheid", CUSTOM("km/h")),
    24: ("Laden starten", PUSH),
    25: ("Zoek auto", PUSH),
    26: ("Lichten knipperen", PUSH),
    27: ("Ramen sluiten", PUSH),
    28: ("Accuverwarming", SWITCH),
    29: ("Nu verversen", PUSH),
    30: ("Laatste update", {"TypeName": "Text"}),
    31: ("Verbruik laatste 50 km", CUSTOM("kWh/100km")),
    32: ("Melding", {"TypeName": "Text"}),
    33: ("pyBYD versie", {"TypeName": "Text"}),
}

HOME_RADIUS_KM = 0.15
LINK_COLOR = "#1e90ff"      # kleur van de locatielink, leesbaar op licht en donker
RESTART_DELAY_SEC = 300

# Schakelaar-unit: (commando bij On, commando bij Off)
COMMANDS = {
    10: ("lock", "unlock"),
    13: ("climate_on", "climate_off"),
    24: ("start_charging", None),
    25: ("find", None),
    26: ("flash", None),
    27: ("close_windows", None),
    28: ("battery_heat_on", "battery_heat_off"),
}


def distance_km(lat1, lon1, lat2, lon2):
    """Haversine-afstand in kilometers."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


class BasePlugin:
    def __init__(self):
        self.proc = None
        self.reader = None
        self.inbox = queue.Queue()
        self.restart_at = None
        self.fatal = False
        self.debug = False

    # ---------------------------------------------------------------- start/stop
    def onStart(self):
        self.debug = Parameters["Mode6"] == "1"
        self.fatal = False
        for unit, (name, args) in DEVICES.items():
            if unit not in Devices:
                Domoticz.Device(Name=name, Unit=unit, Used=1, **args).Create()
        if 14 in Devices and Devices[14].sValue in ("", "0"):
            Devices[14].Update(nValue=0, sValue="21")
        Domoticz.Heartbeat(5)
        self.start_bridge()

    def onStop(self):
        self.stop_bridge()

    def start_bridge(self):
        self.restart_at = None
        folder = Parameters["HomeFolder"]
        python = Parameters["Mode5"].strip() or os.path.join(folder, "venv", "bin", "python")
        if not os.path.exists(python):
            Domoticz.Error("Python niet gevonden: " + python + " (voer install.sh uit)")
            self.fatal = True
            return

        env = dict(os.environ)
        # Domoticz-instellingen mogen de venv niet beinvloeden
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        env.update(
            PYTHONUNBUFFERED="1",
            BYD_USERNAME=Parameters["Username"].strip(),
            BYD_PASSWORD=Parameters["Password"],
            BYD_COUNTRY_CODE=Parameters["Mode2"].strip().upper() or "NL",
            BYD_LANGUAGE="en",
            BYD_TIME_ZONE="Europe/Amsterdam",
            BYD_VIN=Parameters["Mode4"].strip(),
            BYD_POLL_MINUTES=Parameters["Mode3"].strip() if Parameters["Mode3"].strip().isdigit() else "15",
        )
        env.pop("BYD_CONTROL_PIN", None)
        if Parameters["Mode1"].strip():
            env["BYD_CONTROL_PIN"] = Parameters["Mode1"].strip()

        try:
            self.proc = subprocess.Popen(
                [python, os.path.join(folder, "byd_bridge.py")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=env, cwd=folder, text=True, bufsize=1,
            )
        except OSError as exc:
            Domoticz.Error("Brug starten mislukt: " + str(exc))
            self.restart_at = time.time() + RESTART_DELAY_SEC
            return

        self.reader = threading.Thread(name="BydReader", target=self.read_output, args=(self.proc,))
        self.reader.start()
        Domoticz.Log("BYD-brug gestart")

    def read_output(self, proc):
        # Draait in een eigen thread: hier geen Domoticz-aanroepen doen
        for line in proc.stdout:
            self.inbox.put(line.rstrip("\n"))

    def stop_bridge(self):
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()     # EOF: de brug stopt zichzelf
        except OSError:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        if self.reader is not None:
            self.reader.join(timeout=5)
        self.proc = None
        self.reader = None

    # ---------------------------------------------------------------- berichten
    def onHeartbeat(self):
        while not self.inbox.empty():
            self.handle(self.inbox.get())

        if self.proc is not None and self.proc.poll() is not None:
            code = self.proc.returncode
            self.stop_bridge()
            while not self.inbox.empty():
                self.handle(self.inbox.get())
            if not self.fatal:
                Domoticz.Error("BYD-brug gestopt (code %s), herstart over %d minuten" % (code, RESTART_DELAY_SEC // 60))
                self.restart_at = time.time() + RESTART_DELAY_SEC

        if self.proc is None and not self.fatal and self.restart_at and time.time() >= self.restart_at:
            self.start_bridge()

    def handle(self, line):
        try:
            msg = json.loads(line)
            kind = msg["type"]
        except (ValueError, KeyError, TypeError):
            Domoticz.Log("brug: " + line)
            return

        if kind == "data":
            if self.debug:
                Domoticz.Log("Ontvangen: " + json.dumps(msg["values"]))
            self.update_devices(msg["values"])
        elif kind == "ready":
            Domoticz.Log("Verbonden met %s, bediening %s" % (msg.get("model"), "aan" if msg.get("commands") else "uit"))
        elif kind == "version":
            self.handle_version(msg["installed"], msg["latest"], msg["newer"])
        elif kind == "result":
            self.handle_result(msg)
        elif kind == "fatal":
            self.fatal = True
            Domoticz.Error(msg["text"])
            self.set_value(32, 0, msg["text"])
        elif kind == "log":
            (Domoticz.Error if msg.get("level") == "error" else Domoticz.Log)(msg["text"])

    def handle_version(self, installed, latest, newer):
        if newer:
            text = "%s, nieuw: %s" % (installed, latest)
            Domoticz.Log("Nieuwe pyBYD-versie: %s (geinstalleerd %s). Bijwerken: ./install.sh %s" % (latest, installed, latest))
        else:
            text = "%s (actueel)" % installed
        self.set_value(33, 0, "%s - gecontroleerd %s" % (text, time.strftime("%d-%m-%Y %H:%M:%S")), True)

    def handle_result(self, msg):
        cmd, ok = msg.get("cmd"), msg.get("ok")
        text = "%s %s: %s" % (time.strftime("%H:%M:%S"), cmd, msg.get("text"))
        (Domoticz.Log if ok else Domoticz.Error)(text)
        self.set_value(32, 0, text)
        if not ok:
            return
        # Schakelaars pas bijwerken als de auto het commando bevestigt
        for unit, (on_cmd, off_cmd) in COMMANDS.items():
            if off_cmd is None:
                continue
            if cmd == on_cmd:
                self.set_value(unit, 1, "On")
            elif cmd == off_cmd:
                self.set_value(unit, 0, "Off")

    # ---------------------------------------------------------------- devices
    def set_value(self, unit, nvalue, svalue, always=False):
        if unit not in Devices:
            return
        dev = Devices[unit]
        if always or dev.nValue != nvalue or dev.sValue != str(svalue):
            dev.Update(nValue=nvalue, sValue=str(svalue))

    def set_switch(self, unit, state):
        if state is not None:
            self.set_value(unit, 1 if state else 0, "On" if state else "Off")

    def update_devices(self, v):
        # meetwaarden altijd bijwerken (voor de grafieken)
        if "soc" in v:
            self.set_value(1, int(v["soc"]), "%.0f" % v["soc"], True)
        for unit, key in ((2, "range_km"), (3, "odometer"), (8, "temp_in"), (9, "temp_out"),
                          (16, "tire_lf"), (17, "tire_rf"), (18, "tire_lr"), (19, "tire_rr"),
                          (23, "speed"), (31, "consumption")):
            if key in v:
                self.set_value(unit, 0, v[key], True)
        if "power_w" in v:
            self.set_value(5, 0, "%.0f" % v["power_w"], True)

        if "charging" in v:
            if v["charging"]:
                status = "Laden"
            elif v.get("plugged"):
                status = "Aangesloten, laadt niet"
            else:
                status = "Niet aan het laden"
            self.set_value(4, 0, status)
            minutes = v.get("time_to_full")
            if v["charging"] and minutes is not None:
                self.set_value(6, 0, "%d:%02d u" % divmod(int(minutes), 60))
            else:
                self.set_value(6, 0, "-")

        self.set_switch(7, v.get("plugged"))
        self.set_switch(10, v.get("locked"))
        self.set_switch(13, v.get("ac_on"))
        self.set_switch(15, v.get("vehicle_on"))
        for unit, key in ((11, "door_open"), (12, "window_open")):
            if key in v:
                self.set_value(unit, 1 if v[key] else 0, "Open" if v[key] else "Closed")

        if "lat" in v and "lon" in v:
            self.update_location(v["lat"], v["lon"])

        self.set_value(30, 0, time.strftime("%d-%m-%Y %H:%M:%S"))

    def update_location(self, lat, lon):
        # self.set_value(20, 0, '<a href="https://www.google.com/maps?q=%.6f,%.6f" target="_blank">%.5f, %.5f</a>'
        # % (lat, lon, lat, lon))
        link = ('<a href="https://www.google.com/maps?q=%.6f,%.6f" target="_blank" '
                'style="color:%s !important; text-decoration:underline;">%.5f, %.5f</a>'
                % (lat, lon, LINK_COLOR, lat, lon))
        self.set_value(20, 0, link)
        try:
            home_lat, home_lon = (float(x) for x in Settings["Location"].split(";")[:2])
        except (KeyError, ValueError):
            return
        dist = distance_km(home_lat, home_lon, lat, lon)
        self.set_value(21, 0, "%.2f" % dist, True)
        self.set_switch(22, dist <= HOME_RADIUS_KM)

    # ---------------------------------------------------------------- bediening
    def send(self, **msg):
        if self.proc is None or self.proc.poll() is not None:
            Domoticz.Error("BYD-brug draait niet, commando genegeerd: " + msg["cmd"])
            return
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except OSError as exc:
            Domoticz.Error("Commando versturen mislukt: " + str(exc))

    def setpoint(self):
        try:
            return float(Devices[14].sValue)
        except (KeyError, ValueError):
            return 21.0

    def onCommand(self, Unit, Command, Level, Hue):
        Domoticz.Log("Commando: unit %d, %s, %s" % (Unit, Command, Level))
        if Unit == 14:
            self.set_value(14, 0, "%g" % float(Level))
            self.send(cmd="climate_temp", temp=float(Level))
        elif Unit == 29:
            self.send(cmd="poll")
        elif Unit in COMMANDS:
            on_cmd, off_cmd = COMMANDS[Unit]
            cmd = off_cmd if Command == "Off" else on_cmd
            if cmd:
                self.send(cmd=cmd, temp=self.setpoint())


_plugin = BasePlugin()


def onStart():
    _plugin.onStart()


def onStop():
    _plugin.onStop()


def onHeartbeat():
    _plugin.onHeartbeat()


def onCommand(Unit, Command, Level, Hue):
    _plugin.onCommand(Unit, Command, Level, Hue)
