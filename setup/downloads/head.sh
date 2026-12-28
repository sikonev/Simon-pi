#!/bin/bash
# Double-click me. I set up the browser on your Raspberry Pi that downloads to the SSD.
# Nothing on the SSD is erased. Open me again if something doesn't work.
clear
echo "Pi Downloads"
echo
to="simon@simon-pi.local"
sock=$(mktemp -d /tmp/pid.XXXXXX)
opt=(-o ControlMaster=auto -o "ControlPath=$sock/c" -o ControlPersist=60m -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 -o ServerAliveInterval=20)
finish() { ssh "${opt[@]}" -O exit "$to" 2>/dev/null; rm -rf "$sock"; echo; read -r -p "Press Return to close this window."; exit; }
echo "Type your Pi password (not the NAS one). Nothing shows while you type. That's normal."
if ! ssh "${opt[@]}" "$to" 'rm -rf ~/pi-downloads-setup && mkdir -m 700 ~/pi-downloads-setup'; then
  echo; echo "I couldn't connect. Check the password, and that the Pi has power and Ethernet. Nothing was changed."; finish
fi
sed '1,/^__FILES__$/d' "$0" | ssh "${opt[@]}" "$to" 'base64 -d | tar xz -C ~/pi-downloads-setup' || { echo "The files didn't arrive. Open me again."; finish; }
if caffeinate -i ssh -t "${opt[@]}" "$to" 'sudo bash ~/pi-downloads-setup/setup.sh; r=$?; rm -rf ~/pi-downloads-setup; exit $r'; then
  open "http://simon-pi.local:6080"
fi
finish
__FILES__
