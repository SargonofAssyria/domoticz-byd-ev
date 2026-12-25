#!/bin/bash
# Maakt de venv voor de BYD-brug aan in de pluginmap.
# Gebruik: ./install.sh            (of: PYTHON=python3.12 ./install.sh)
#          ./install.sh 0.0.99     (andere pyBYD-versie installeren)
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON="${PYTHON:-python3}"

if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
	echo "pyBYD vereist Python 3.11 of nieuwer (gevonden: $("$PYTHON" -V))" >&2
	exit 1
fi

if [ -n "${1:-}" ]; then
	echo "pybyd==$1" > "$DIR/requirements.txt"
fi

"$PYTHON" -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install --upgrade pip
"$DIR/venv/bin/pip" install -r "$DIR/requirements.txt"
VERSION="$("$DIR/venv/bin/python" -c 'import pybyd; print(pybyd.__version__)')"
echo "pyBYD $VERSION geinstalleerd"
# Versie op de setup-pagina zetten (Domoticz leest die bij het starten)
sed -i "s|<span id=\"pybyd-installed\">[^<]*</span>|<span id=\"pybyd-installed\">$VERSION</span>|" "$DIR/plugin.py"
echo "Herstart nu Domoticz: sudo systemctl restart domoticz"
