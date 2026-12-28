#!/bin/bash
# Runs on the Pi. Sets up the browser, the folder for its downloads, and the way to that folder from Finder.
# Nothing on the SSD is erased. Opening it again repairs the setup.
here=$(cd "$(dirname "$0")" && pwd)
say() { echo; echo "$1"; }
stop() { echo; echo "$1"; echo "Nothing on your SSD was changed or deleted."; exit 1; }
[ "$(id -u)" = 0 ] || stop "I need the Pi password for this. Open me again."

if ! mountpoint -q /mnt/extra; then
  blkid -L extra >/dev/null 2>&1 && mount /mnt/extra 2>/dev/null
fi
mountpoint -q /mnt/extra || stop "I don't see the Extra part of your SSD yet. Open Pi Backup.command first (from our SSD chat), then open me again."
touch /mnt/extra/.pi-test 2>/dev/null && rm -f /mnt/extra/.pi-test || stop "I can't write to the SSD. Send this window to Claude."
me=${SUDO_USER:-simon}

say "Installing the browser. This takes a few minutes."
export DEBIAN_FRONTEND=noninteractive
had_samba=; [ -e /etc/samba/smb.conf ] && had_samba=1
apt-get update -qq >/dev/null 2>&1
browser=chromium; apt-cache show chromium >/dev/null 2>&1 || browser=chromium-browser
apt-get install -y -qq --no-remove $browser tigervnc-standalone-server tigervnc-tools novnc websockify openbox fonts-noto-core fonts-noto-color-emoji samba >/tmp/pi-downloads.log 2>&1 \
  || stop "Something couldn't be installed. Check the Pi's internet, then open me again. $(tail -n 2 /tmp/pi-downloads.log)"
apt-get install -y -qq --no-remove samba-vfs-modules >>/tmp/pi-downloads.log 2>&1      # a part of samba itself on newer systems
[ -e /usr/share/novnc/core/rfb.js ] || stop "The screen part is missing. Send this window to Claude."

id pibrowser >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir /mnt/extra/.browser --shell /usr/sbin/nologin pibrowser
install -d -o pibrowser -g pibrowser -m 755 /mnt/extra/Downloads
install -d -o pibrowser -g pibrowser -m 700 /mnt/extra/.browser
install -d /opt/pi-downloads /opt/pi-downloads/extension /opt/pi-downloads/web /etc/pi-downloads
install -m 755 "$here/pi-browser" /opt/pi-downloads/
install -m 644 "$here/openbox.xml" /opt/pi-downloads/
install -m 644 "$here"/extension/* /opt/pi-downloads/extension/
install -m 644 "$here/web/index.html" /opt/pi-downloads/web/
ln -sfn /usr/share/novnc /opt/pi-downloads/web/novnc
for d in /etc/chromium /etc/chromium-browser; do install -d "$d/policies/managed"; install -m 644 "$here/policy.json" "$d/policies/managed/pi-downloads.json"; done

vp=$(command -v tigervncpasswd || command -v vncpasswd)
ask() {   # $1 question, $2 smallest, $3 longest. The answer is in $word
  while true; do
    read -r -s -p "$1: " word; echo
    if [ ${#word} -lt "$2" ] || { [ "$3" -gt 0 ] && [ ${#word} -gt "$3" ]; }; then echo "It needs ${2}$([ "$3" -gt 0 ] && echo " to $3" || echo " or more") characters."; continue; fi
    read -r -s -p "Once more: " again; echo
    [ "$word" = "$again" ] && return; echo "They were different. Again, please."
  done
}
if [ ! -s /etc/pi-downloads/screen ]; then
  say "Choose a password for the browser's screen, 6 to 8 characters. Don't reuse an important one."
  ask "Browser password" 6 8
  printf '%s\n' "$word" | "$vp" -f > /etc/pi-downloads/screen
  chown pibrowser: /etc/pi-downloads/screen; chmod 400 /etc/pi-downloads/screen
fi

cat > /etc/systemd/system/pi-screen.service <<'E'
[Unit]
Description=Screen for the browser on this Pi
[Service]
User=pibrowser
ExecStart=/usr/bin/Xtigervnc :5 -localhost -rfbport 5905 -SecurityTypes VncAuth -PasswordFile /etc/pi-downloads/screen -geometry 1440x900 -depth 24 -AlwaysShared -nolisten tcp -desktop Pi
Restart=always
RestartSec=3
NoNewPrivileges=true
[Install]
WantedBy=multi-user.target
E
cat > /etc/systemd/system/pi-screen-page.service <<'E'
[Unit]
Description=Page that shows the browser on this Pi
After=network.target
[Service]
User=pibrowser
ExecStart=/usr/bin/websockify --web=/opt/pi-downloads/web 6080 127.0.0.1:5905
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
InaccessiblePaths=/mnt
[Install]
WantedBy=multi-user.target
E
# Without the SSD the browser doesn't run, so a download can never land on the memory card. Your other apps go first.
cat > /etc/systemd/system/pi-browser.service <<'E'
[Unit]
Description=The browser on this Pi
Requires=pi-screen.service
After=pi-screen.service network-online.target mnt-extra.mount
Wants=network-online.target
BindsTo=mnt-extra.mount
AssertPathIsMountPoint=/mnt/extra
[Service]
User=pibrowser
RuntimeDirectory=pi-browser
RuntimeDirectoryMode=0700
ExecStart=/opt/pi-downloads/pi-browser
Restart=always
RestartSec=5
TimeoutStopSec=25
UMask=0022
Nice=5
CPUWeight=40
MemoryHigh=1700M
MemoryMax=2200M
OOMScoreAdjust=500
ProtectHome=true
InaccessiblePaths=-/mnt/footage -/etc/footage
[Install]
WantedBy=multi-user.target mnt-extra.mount
E

say "Connecting the Downloads folder to Finder."
if ! pdbedit -L 2>/dev/null | grep -q "^$me:"; then
  echo "Choose the password for Finder. You can take your Pi password."
  ask "Finder password" 6 0
  printf '%s\n%s\n' "$word" "$word" | smbpasswd -s -a "$me" >/dev/null 2>&1 || stop "Finder's password couldn't be saved. Send this window to Claude."
fi
word= again=
if [ -z "$had_samba" ]; then
  cp -p /etc/samba/smb.conf /etc/samba/smb.conf.original
  printf '[global]\nserver role = standalone server\nmap to guest = never\nserver min protocol = SMB3\ndisable netbios = yes\nsmb ports = 445\nload printers = no\nprintcap name = /dev/null\nhosts allow = 127. 10. 172.16.0.0/12 192.168. fe80::/10 fc00::/7\n' > /etc/samba/smb.conf
  # What Macs like to have, but only if this Pi has it. With a missing part the folder wouldn't open at all.
  if [ -n "$(find /usr/lib -path '*samba/vfs/fruit.so' 2>/dev/null)" ]; then
    printf 'vfs objects = catia fruit streams_xattr\nfruit:metadata = stream\nfruit:model = MacSamba\n' >> /etc/samba/smb.conf
  fi
fi
if ! grep -q '^\[Downloads\]' /etc/samba/smb.conf; then
  cat >> /etc/samba/smb.conf <<E

[Downloads]
comment = What the browser on this Pi downloaded
path = /mnt/extra/Downloads
valid users = $me
force user = pibrowser
force group = pibrowser
read only = no
create mask = 0644
directory mask = 0755
root preexec = /usr/bin/mountpoint -q /mnt/extra
root preexec close = yes
E
fi
testparm -s >/dev/null 2>&1 || stop "The Finder part has a mistake. Send this window to Claude."

date > /etc/pi-downloads/ready
chmod 755 /etc/pi-downloads
systemctl daemon-reload
systemctl enable -q pi-screen pi-screen-page pi-browser smbd 2>/dev/null
systemctl restart smbd pi-screen pi-screen-page pi-browser
say "Starting it."
ok=
for _ in $(seq 90); do
  sleep 1
  systemctl is-active -q pi-screen pi-screen-page pi-browser smbd && curl -fs -o /dev/null http://127.0.0.1:6080/ && [ -d /mnt/extra/.browser/profile/Default ] && { ok=1; break; }
done
[ -n "$ok" ] || { echo; journalctl -n 12 --no-pager -o cat -u pi-screen -u pi-browser -u pi-screen-page; stop "It didn't start. Send this window to Claude."; }
say "Done"
echo "  Browser:     http://simon-pi.local:6080"
echo "  Your files:  smb://simon-pi.local/Downloads"
echo "  Free space:  $(df -BG --output=avail /mnt/extra | tail -1 | tr -d ' G') GB"
