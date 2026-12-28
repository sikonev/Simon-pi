#!/bin/bash
# Makes "Pi Downloads.command", the file to double-click on the Mac: bash build.sh <where to>
cd "$(dirname "$0")" || exit 1
{ cat head.sh; tar cz --owner=0 --group=0 setup.sh pi-browser openbox.xml policy.json extension web | base64 -w 76; } > "$1" && chmod 755 "$1"
