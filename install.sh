#!/bin/bash
# =====================================================================
#  Maschinen-App – Installation auf einem frischen Raspberry Pi OS
#
#  So geht's – direkt von GitHub (ein Befehl auf dem Pi):
#     curl -fsSL https://raw.githubusercontent.com/Fendt211/maschinen-app/main/install.sh | bash
#
#  Oder ohne Internet: install.sh und maschinen.py in denselben Ordner kopieren, dann:  bash install.sh
#  Danach im Browser:  http://<IP-des-Pi>:5000  -> ersten Admin anlegen
# =====================================================================
set -e

BENUTZER="${SUDO_USER:-$(whoami)}"
HEIM="$(getent passwd "$BENUTZER" | cut -d: -f6)"
ZIEL="$HEIM/maschinen"
QUELLE="${1:-https://raw.githubusercontent.com/Fendt211/maschinen-app/main}"   # von dort kommen App und Updates
QUELLE="${QUELLE%/}"
HIER="$(cd "$(dirname "$0")" 2>/dev/null && pwd || pwd)"

echo
echo "=== Maschinen-App wird eingerichtet ==="
echo "Benutzer: $BENUTZER   Ordner: $ZIEL"
echo

if [ ! -f "$HIER/maschinen.py" ] && [ -z "$QUELLE" ]; then
  echo "FEHLER: maschinen.py liegt nicht neben install.sh ($HIER), und keine GitHub-Adresse angegeben."
  exit 1
fi

echo "[1/5] Programme installieren (dauert ein paar Minuten) ..."
sudo apt-get update -qq
sudo apt-get install -y -qq python3-flask gunicorn sqlite3 curl openssl >/dev/null
# Argon2 für Passwörter und automatische Sicherheitsupdates des Systems
sudo apt-get install -y -qq python3-argon2 unattended-upgrades >/dev/null || echo "   Hinweis: python3-argon2/unattended-upgrades nicht installiert (App nutzt dann scrypt)."
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' | sudo tee /etc/apt/apt.conf.d/20auto-upgrades >/dev/null

echo "[2/5] App kopieren ..."
mkdir -p "$ZIEL"
if [ -f "$HIER/maschinen.py" ] && [ "$HIER" != "$ZIEL" ]; then
  cp "$HIER/maschinen.py" "$ZIEL/maschinen.py"
elif [ -n "$QUELLE" ]; then
  echo "   lade maschinen.py von $QUELLE ..."
  curl -fsSL "$QUELLE/maschinen.py" -o "$ZIEL/maschinen.py"
  python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$ZIEL/maschinen.py" || { echo "FEHLER: Download ist keine gültige App."; exit 1; }
fi
# Geheimer Schlüssel für die Anmeldung als Umgebungsvariable (Datei nur für den App-Benutzer lesbar)
if [ ! -f "$ZIEL/.env" ]; then
  umask 077
  echo "MASCHINEN_SECRET_KEY=$(openssl rand -hex 32)" > "$ZIEL/.env"
  echo "# MASCHINEN_PUSHOVER_TOKEN=..." >> "$ZIEL/.env"
  echo "# MASCHINEN_MAIL_PASSWORT=..." >> "$ZIEL/.env"
  umask 022
fi
chown -R "$BENUTZER":"$BENUTZER" "$ZIEL"
chmod 700 "$ZIEL"
chmod 600 "$ZIEL/.env"

echo "[3/5] Autostart einrichten ..."
# Mit Zertifikat (cert.pem/key.pem im App-Ordner) läuft die App über https, sonst über http.
sudo tee /etc/systemd/system/maschinen.service >/dev/null <<EOF
[Unit]
Description=Maschinen-App
After=network-online.target

[Service]
User=$BENUTZER
WorkingDirectory=$ZIEL
EnvironmentFile=-$ZIEL/.env
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
ExecStart=/bin/sh -c 'if [ -f cert.pem ] && [ -f key.pem ]; then exec /usr/bin/gunicorn --certfile cert.pem --keyfile key.pem -w 2 --threads 4 -b 0.0.0.0:5000 maschinen:app; else exec /usr/bin/gunicorn -w 2 --threads 4 -b 0.0.0.0:5000 maschinen:app; fi'
Restart=always

[Install]
WantedBy=multi-user.target
EOF

echo "[4/5] Tägliche Sicherung und Erinnerungen (7 Uhr) einrichten ..."
sudo tee /etc/systemd/system/maschinen-taeglich.service >/dev/null <<EOF
[Unit]
Description=Maschinen-App: Sicherung und Erinnerungen
[Service]
Type=oneshot
User=$BENUTZER
WorkingDirectory=$ZIEL
EnvironmentFile=-$ZIEL/.env
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
ExecStart=/usr/bin/python3 $ZIEL/maschinen.py --taeglich
EOF
sudo tee /etc/systemd/system/maschinen-taeglich.timer >/dev/null <<EOF
[Unit]
Description=Maschinen-App jeden Morgen
[Timer]
OnCalendar=*-*-* 07:00
Persistent=true
[Install]
WantedBy=timers.target
EOF
sudo timedatectl set-timezone Europe/Berlin || true

echo "[5/5] USB-Stick für die Sicherung (optional)"
sudo mkdir -p /mnt/usb
if lsblk -no NAME /dev/sda1 >/dev/null 2>&1 && ! grep -q " /mnt/usb " /etc/fstab; then
  read -r -p "USB-Stick gefunden (sda1). Für die Sicherung einrichten? (j/n) " antwort < /dev/tty
  if [ "$antwort" = "j" ]; then
    UUID="$(lsblk -no UUID /dev/sda1)"
    echo "UUID=$UUID /mnt/usb auto nofail,uid=$BENUTZER,gid=$BENUTZER,x-systemd.device-timeout=10 0 0" | sudo tee -a /etc/fstab >/dev/null
    sudo systemctl daemon-reload
    sudo mount -a && echo "   USB-Stick ist unter /mnt/usb eingebunden."
  fi
else
  echo "   Kein USB-Stick gefunden (oder schon eingerichtet) – kann später nachgeholt werden."
fi

sudo systemctl daemon-reload
sudo systemctl enable --now maschinen.service maschinen-taeglich.timer >/dev/null
sudo systemctl restart maschinen.service
sleep 3

# Update-Adresse gleich in der App hinterlegen (Einstellungen -> Updates)
if [ -n "$QUELLE" ] && [ -f "$ZIEL/maschinen.db" ]; then
  sudo -u "$BENUTZER" sqlite3 "$ZIEL/maschinen.db" "INSERT OR REPLACE INTO meta(k,v) VALUES('update_url','$QUELLE');" || true
fi

IP="$(hostname -I | awk '{print $1}')"
echo
if systemctl is-active --quiet maschinen; then
  echo "=== FERTIG – die App läuft ==="
else
  echo "=== ACHTUNG: Die App ist nicht gestartet. Fehler ansehen mit: journalctl -u maschinen -n 30 ==="
fi
echo
echo "Im Browser öffnen:   http://$IP:5000"
echo "Beim ersten Aufruf legst du den Admin (Name + Passwort) an."
echo "Danach unten auf der Startseite -> Einstellungen: Name des Betriebs eintragen und Pushover, E-Mail"
echo "und USB-Sicherung bei Bedarf mit dem Schalter einschalten (ausgeschaltet = nicht benutzt)."
echo
echo "Für Zugriff von unterwegs mit https: cert.pem und key.pem in $ZIEL legen,"
echo "dann:  sudo systemctl restart maschinen"
echo
