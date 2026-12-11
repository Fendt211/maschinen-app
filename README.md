# Maschinen-App

Verwaltung von Maschinen, Arbeiten, Ersatzteilen, Kundendienst und TÜV. Läuft auf einem Raspberry Pi (oder einem anderen Linux-Rechner) im eigenen Netz und wird im Browser am Handy oder PC benutzt.

**Tipp:** Die Datei `Maschinen-App-Anleitung.html` herunterladen und im Browser öffnen. Dort oben Benutzername, Adresse des Pi und MyFRITZ!-Adresse eintragen, dann stehen alle Befehle fertig ausgefüllt zum Kopieren da.

## Was du brauchst

- Raspberry Pi (2, 3, 4 oder 5) mit passendem Netzteil
- microSD-Karte, mind. 16 GB (wird komplett gelöscht)
- Netzwerkkabel zum Router (WLAN geht auch)
- Laptop mit Windows oder Mac
- optional: USB-Stick für die tägliche Sicherung

## Schritt 1: SD-Karte vorbereiten

Mit dem [Raspberry Pi Imager](https://www.raspberrypi.com/software/):

1. Gerät: das Pi-Modell auswählen.
2. Betriebssystem: „Raspberry Pi OS (other)“ → **Raspberry Pi OS Lite**. Beim Pi 2 die 32-Bit-Version.
3. SD-Karte auswählen, dann **Einstellungen bearbeiten**:
   - Hostname `maschinen`, Benutzername und Passwort festlegen
   - Zeitzone `Europe/Berlin`, Tastatur `de`
   - Reiter „Dienste“: SSH mit Passwort-Anmeldung aktivieren
4. Schreiben, Karte in den Pi, Kabel und Strom dran. Der erste Start dauert 2–3 Minuten.

## Schritt 2: Mit dem Pi verbinden

Windows: PowerShell, Mac: Terminal.

```
ssh BENUTZERNAME@maschinen.local
```

Klappt das nicht, die IP des Pi aus der FRITZ!Box (Heimnetz → Netzwerk) statt `maschinen.local` nehmen.

## Schritt 3: App installieren

Am Pi, **in einer Zeile**:

```
curl -fsSL https://raw.githubusercontent.com/Fendt211/maschinen-app/main/install.sh | bash
```

Dauert 5–15 Minuten. Steckt ein USB-Stick, fragt das Skript, ob er für die Sicherung benutzt werden soll.

## Schritt 4: Erster Start

1. Im Browser `http://IP-DES-PI:5000` öffnen.
2. Admin anlegen (Passwort mindestens 8 Zeichen).
3. In den Einstellungen den Namen des Betriebs eintragen, unter „Benutzer“ weitere Personen anlegen.
4. Am iPhone: Safari → Teilen → „Zum Home-Bildschirm“.

Updates: Die App sucht jeden Tag selbst danach und zeigt einen gelben Hinweis. Dann in den Einstellungen „Jetzt aktualisieren“.

## Zugriff von unterwegs (FRITZ!Box)

1. Heimnetz → Netzwerk → beim Pi: „immer die gleiche IPv4-Adresse zuweisen“.
2. Internet → MyFRITZ!-Konto einrichten, dort steht die eigene MyFRITZ!-Adresse.
3. Internet → Freigaben → Portfreigaben → Pi hinzufügen und zwei Freigaben anlegen:
   - TCP **5000** (an Gerät 5000, extern 5000) für die App
   - TCP **80** (an Gerät 80, extern 80) fürs Zertifikat – nicht „HTTPS“ wählen
4. Bei beiden „Freigabe aktiv“ und, falls angeboten, **IPv6** anhaken.

Lädt die Seite auf einem Handy im Mobilfunk nicht, auf anderen Geräten aber schon, fehlt meist die IPv6-Freigabe.

## Zertifikat für https (Let's Encrypt)

In der App unter **Einstellungen → „Adresse der App“** die eigene Adresse eintragen, z. B. `https://abcd1234efgh.myfritz.net:5000`, und speichern. Danach stehen unter **Einstellungen → Zertifikat (https)** alle Befehle mit dieser Adresse fertig zum Kopieren. Dort zeigt die App auch, ob das Zertifikat passt und bis wann es gilt.

Von Hand (ADRESSE und BENUTZERNAME ersetzen):

```
sudo apt install -y certbot
sudo certbot certonly --standalone --cert-name ADRESSE -d ADRESSE
sudo tee /etc/letsencrypt/renewal-hooks/deploy/maschinen.sh >/dev/null <<'EOF'
#!/bin/sh
cp /etc/letsencrypt/live/ADRESSE/fullchain.pem /home/BENUTZERNAME/maschinen/cert.pem
cp /etc/letsencrypt/live/ADRESSE/privkey.pem /home/BENUTZERNAME/maschinen/key.pem
chown BENUTZERNAME: /home/BENUTZERNAME/maschinen/cert.pem /home/BENUTZERNAME/maschinen/key.pem
systemctl restart maschinen
EOF
sudo chmod +x /etc/letsencrypt/renewal-hooks/deploy/maschinen.sh
sudo /etc/letsencrypt/renewal-hooks/deploy/maschinen.sh
```

Die Freigabe für Port 80 muss bleiben, sonst klappt die automatische Erneuerung nicht.

## Nützliche Befehle

| Wofür | Befehl |
| --- | --- |
| Läuft die App? | `systemctl status maschinen` |
| App neu starten | `sudo systemctl restart maschinen` |
| Fehlermeldungen | `journalctl -u maschinen -n 30` |
| IP des Pi | `hostname -I` |
| Vorherige Version zurück | `cp ~/maschinen/maschinen.py.vorher ~/maschinen/maschinen.py && sudo systemctl restart maschinen` |

Daten: `~/maschinen/maschinen.db`, Fotos: `~/maschinen/fotos`.
