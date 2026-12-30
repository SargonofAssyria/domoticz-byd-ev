# Domoticz plugin: BYD EV

Leest en bedient een BYD via [pyBYD](https://github.com/jkaberg/pyBYD) (getest met versie 0.0.100; nog niet elke functie is op een echte auto geverifieerd).

> **Let op:** dit is een onofficieel hobbyproject, niet verbonden aan BYD. Het gebruikt een niet-officiële koppeling met de BYD-cloud via een alpha-library. Gebruik op eigen risico, zeker bij het bedienen van de auto.

## Mogelijkheden

- Accu, actieradius, laadstatus, temperaturen, deuren, ramen, banden en locatie uitlezen
- Slot, klimaat, accuverwarming, laden starten, zoeken, lichten en ramen bedienen
- Controle op nieuwe versies van pyBYD

## Opbouw

| Bestand | Functie |
|---|---|
| `plugin.py` | Domoticz-plugin: devices en bediening |
| `byd_bridge.py` | Apart proces dat via pyBYD met de BYD-cloud praat |
| `install.sh` | Maakt de Python-venv aan en installeert pyBYD |
| `requirements.txt` | Vastgezette pyBYD-versie |

De plugin en de brug wisselen JSON-regels uit via stdin/stdout. pyBYD draait apart omdat de Rust-onderdelen niet betrouwbaar werken in de Python-sub-interpreter van Domoticz.

## Installatie

Nodig: Domoticz met Python-plugins, Python 3.11+, `python3-venv`.

```bash
cd ~/domoticz/plugins
git clone https://github.com/SargonofAssyria/domoticz-byd-ev.git BYD-EV
cd BYD-EV
./install.sh                      # als dezelfde gebruiker die Domoticz draait
sudo systemctl restart domoticz
```

Daarna: **Setup > Hardware**, type **BYD EV (pyBYD)**. Zet eventueel **Accept new Hardware Devices** aan.

## Account

- Gebruik een **tweede BYD-account** en deel de auto daarmee ("Family and friends") in de BYD-app. BYD staat mogelijk maar een actieve sessie per account toe; de plugin en je telefoon kunnen elkaar anders uitloggen.
- Geef dat account rechten voor GPS en de gewenste bediening.
- Bedienen vereist de 6-cijferige PIN uit de app (van het account dat de plugin gebruikt). Leeg laten = alleen uitlezen.
- Domoticz bewaart wachtwoord en PIN in zijn database; bescherm die (en backups) daarop.

## Devices

| Groep | Devices |
|---|---|
| Accu en laden | Accu %, Actieradius, Laadstatus, Laadvermogen (W), Tijd tot vol, Stekker aangesloten |
| Status | Kilometerstand, Temperatuur binnen/buiten, Portieren, Ramen, Auto aan, 4x bandenspanning, Snelheid, Verbruik |
| Positie | Locatie, Afstand tot huis, Thuis (binnen 150 m) |
| Bediening | Slot, Klimaat + temperatuur, Accuverwarming, Laden starten, Zoek auto, Lichten knipperen, Ramen sluiten, Nu verversen |
| Diagnose | Laatste update, Melding |

Thuis en Afstand gebruiken de locatie uit **Setup > Settings > Location**.

## Gedrag

- Standaard elke 15 minuten uitlezen, tijdens laden elke 5 minuten. Bij "server busy" loopt de pauze op tot 60 minuten.
- Een schakelaar verandert pas als de auto het commando bevestigt; het resultaat staat in **Melding**.
- Klimaat start voor 20 minuten (`CLIMATE_MINUTES` in `byd_bridge.py`).
- **Laden stoppen kan niet**: de BYD-cloud ondersteunt dat niet. Stuur laden dus met je laadpaal of de laadplanning.
- Niet elk model ondersteunt elke functie; dat verschijnt in het log.
- Bij een fout wachtwoord stopt de plugin zonder nieuwe pogingen. Herstel het en zet de hardware uit en aan.
- Elke start doet een PIN-controle. Staat er "PIN geweigerd" in het log, corrigeer de PIN dan meteen; BYD blokkeert de bediening na herhaalde fouten.

## Plugin bijwerken

`install.sh` schrijft de pyBYD-versie in `plugin.py`. Zet die wijziging eerst terug, anders kan `git pull` weigeren:

```bash
cd ~/domoticz/plugins/BYD-EV
git checkout -- plugin.py requirements.txt
git pull
./install.sh
sudo systemctl restart domoticz
```

## pyBYD-versie

- De setup-pagina toont de geinstalleerde versie (bijgewerkt door `install.sh`, zichtbaar na een herstart van Domoticz) en de nieuwste versie op PyPI (badge, live geladen door je browser vanaf img.shields.io).
- De plugin controleert bij de start en daarna dagelijks PyPI en zet het resultaat in het device **pyBYD versie**. Wekelijks: `UPDATE_CHECK_SEC` in `byd_bridge.py`.
- Bijwerken gaat nooit automatisch: `./install.sh 0.0.99` en daarna Domoticz herstarten. Een nieuwe versie kan de plugin breken (alpha).

## Problemen

Brug los testen:

```bash
cd ~/domoticz/plugins/BYD-EV
read -r -p "E-mail: " BYD_USERNAME; read -r -s -p "Wachtwoord: " BYD_PASSWORD; echo
export BYD_USERNAME BYD_PASSWORD
venv/bin/python byd_bridge.py     # stoppen met Ctrl-D
```

Draait Domoticz in Docker, voer `install.sh` dan **in de container** uit.

## Licentie

MIT, zie [LICENSE](LICENSE). [pyBYD](https://github.com/jkaberg/pyBYD) is van Joel Kåberg (MIT).
