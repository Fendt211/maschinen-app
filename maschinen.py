# maschinen.py – Maschinenverwaltung (Flask + SQLite)
# Start:  sudo apt install python3-flask   &&   python3 maschinen.py
# Dann im Browser:  http(s)://<IP-vom-Pi>:5000
# HTTPS: liegen cert.pem und key.pem neben dieser Datei, läuft die App automatisch verschlüsselt.
import sqlite3, datetime, os, secrets, time
from flask import Flask, request, redirect, render_template_string, g, abort, session, send_file, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
import ipaddress, re as _re, threading
from collections import deque

# Passwörter: Argon2id (python3-argon2), sonst scrypt – beides bewährte, langsame Hash-Verfahren.
try:
    from argon2 import PasswordHasher as _Argon2
    _ARGON2 = _Argon2()
except Exception:
    _ARGON2 = None

def pw_hash(pw):
    if _ARGON2:
        return _ARGON2.hash(pw)
    try:
        return generate_password_hash(pw, method="scrypt")
    except Exception:
        return generate_password_hash(pw, method="pbkdf2:sha256:600000")

def pw_ok(gespeichert, pw):
    """Prüft ein Passwort gegen den gespeicherten Hash (Argon2, scrypt oder ältere pbkdf2-Hashes)."""
    if not gespeichert or not pw:
        return False
    if gespeichert.startswith("$argon2"):
        if not _ARGON2:
            return False
        try:
            return _ARGON2.verify(gespeichert, pw)
        except Exception:
            return False
    try:
        return check_password_hash(gespeichert, pw)
    except Exception:
        return False

def pw_veraltet(gespeichert):
    """Alter/schwacher Hash? Dann beim nächsten Anmelden neu berechnen."""
    if _ARGON2:
        try:
            return not gespeichert.startswith("$argon2") or _ARGON2.check_needs_rehash(gespeichert)
        except Exception:
            return True
    if gespeichert.startswith(("scrypt:", "$argon2")):
        return False
    if gespeichert.startswith("pbkdf2:"):
        try:
            return int(gespeichert.split("$")[0].split(":")[2]) < 600000
        except Exception:
            return True
    return True

VERSION = "2026.12.30-75"   # Datum, dahinter fortlaufende Nummer aller Versionen (zählt immer weiter, auch über Tage)
UPDATE_QUELLE = "https://raw.githubusercontent.com/Fendt211/maschinen-app/main"   # hier liegen neue Versionen    # bei jeder neuen Version hochzählen – daran erkennt „Nach Update suchen“ neue Versionen
HIER = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__)
app.config["DEBUG"] = False                 # nie mit Debug-Modus laufen (keine Fehlerdetails nach außen)
app.config["PROPAGATE_EXCEPTIONS"] = False
app.config["MAX_CONTENT_LENGTH"] = 15 * 1024 * 1024     # Fotos (werden im Handy schon verkleinert)
DB = os.path.join(HIER, "maschinen.db")
CERT, KEY = os.path.join(HIER, "cert.pem"), os.path.join(HIER, "key.pem")
STATUS = ["benötigt", "bestellt", "erhalten"]
WECHSEL_STANDARD = ["Motoröl", "Motorluftfilter", "Kabinenluftfilter", "Hydrauliköl", "Batterie"]
WECHSEL_FAHRZEUG = ["Motoröl", "Batterie"]          # PKW / LKW
KATEGORIEN = {"selbst": "Selbstfahrend", "fzg": "PKW / LKW", "anh": "Anhänger", "anbau": "Anbaugerät"}
SELBST_ARTEN = {"traktor": "Traktor", "traktor_gross": "Großer Traktor", "traktor_schmal": "Schmalspurtraktor", "traktor_klein": "Kleiner Traktor", "unimog": "Unimog",
                "ernte": "Erntemaschine", "bagger": "Bagger", "mobilbagger": "Mobilbagger", "radlader": "Radlader", "quad": "Quad", "stapler": "Stapler"}   # Unterart bei „Selbstfahrend“
FZG_ARTEN = {"transporter": "Transporter", "caddy": "Kleintransporter", "auto": "Auto", "gelaende": "Geländewagen", "lkw": "LKW", "sattelzug": "Sattelzug"}                                  # Unterart bei „PKW/LKW“
ANBAU_ARTEN = {"anbau": "Anbaugerät", "entlauber": "Entlauber", "kreiselegge": "Kreiselegge", "mulcher": "Mulcher", "fraese": "Fräse", "grubber": "Grubber", "fronthaecksler": "Fronthäcksler"}   # Unterart bei „Anbaugerät“ (erstes = allgemein)
ARTEN = {"selbst": SELBST_ARTEN, "fzg": FZG_ARTEN, "anbau": ANBAU_ARTEN}
KAT_BILD = {"selbst": "traktor", "fzg": "transporter", "anh": "anhaenger", "anbau": "anbau"}
# Symbole, die noch fehlen, zeigen solange ein vorhandenes: neues Bild in BILDER eintragen ('ernte', 'bagger') – fertig
BILD_ERSATZ = {"ernte": "traktor", "bagger": "traktor"}
MIT_ZAEHLER = ("selbst", "fzg")            # haben Stunden bzw. Kilometer
MIT_TUEV = ("selbst", "fzg", "anh")        # können TÜV haben
MIT_OEL_HAKEN = ("anbau", "anh")           # „Hat Öl“-Haken beim Anlegen


# ---------- Datenbank ----------
def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
        # wer() liefert den angemeldeten Benutzer; die Trigger tragen ihn bei jedem Eintrag automatisch ein
        g.db.create_function("wer", 0, lambda: session.get("name"))
        g.db.executescript("""
        CREATE TEMP TRIGGER IF NOT EXISTS t_rep_neu AFTER INSERT ON main.reparatur BEGIN
            UPDATE reparatur SET von=wer(), erledigt_von=CASE WHEN NEW.erledigt=1 THEN wer() END WHERE id=NEW.id; END;
        CREATE TEMP TRIGGER IF NOT EXISTS t_rep_erl AFTER UPDATE OF erledigt ON main.reparatur
            WHEN NEW.erledigt=1 AND OLD.erledigt=0 BEGIN UPDATE reparatur SET erledigt_von=wer() WHERE id=NEW.id; END;
        CREATE TEMP TRIGGER IF NOT EXISTS t_teil_neu AFTER INSERT ON main.teil BEGIN
            UPDATE teil SET von=wer(), status_von=wer() WHERE id=NEW.id; END;
        CREATE TEMP TRIGGER IF NOT EXISTS t_teil_st AFTER UPDATE OF status ON main.teil BEGIN
            UPDATE teil SET status_von=wer() WHERE id=NEW.id; END;
        CREATE TEMP TRIGGER IF NOT EXISTS t_std_neu AFTER INSERT ON main.stunden BEGIN
            UPDATE stunden SET von=wer() WHERE id=NEW.id; END;
        """)
    return g.db

@app.teardown_appcontext
def close_db(e):
    d = g.pop("db", None)
    if d:
        d.close()

def init_db():
    c = sqlite3.connect(DB)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS maschine(
        id INTEGER PRIMARY KEY, name TEXT, kennzeichen TEXT, typ TEXT, notiz TEXT);
    CREATE TABLE IF NOT EXISTS reparatur(
        id INTEGER PRIMARY KEY, maschine_id INT, datum TEXT, stand TEXT, beschreibung TEXT);
    CREATE TABLE IF NOT EXISTS teil(
        id INTEGER PRIMARY KEY, maschine_id INT, name TEXT, nummer TEXT, lieferant TEXT, status TEXT);
    """)
    # neue Spalten nachrüsten (falls schon eine alte Datenbank existiert)
    cols = [r[1] for r in c.execute("PRAGMA table_info(maschine)")]
    if "kategorie" not in cols:
        c.execute("ALTER TABLE maschine ADD COLUMN kategorie TEXT DEFAULT 'selbst'")
    if "nummer" not in cols:
        c.execute("ALTER TABLE maschine ADD COLUMN nummer TEXT DEFAULT ''")
    rcols = [r[1] for r in c.execute("PRAGMA table_info(reparatur)")]
    if "erledigt" not in rcols:
        c.execute("ALTER TABLE reparatur ADD COLUMN erledigt INT DEFAULT 1")
    if "art" not in rcols:
        c.execute("ALTER TABLE reparatur ADD COLUMN art TEXT DEFAULT 'arbeit'")
    c.execute("CREATE TABLE IF NOT EXISTS stunden(id INTEGER PRIMARY KEY, maschine_id INT, datum TEXT, stand REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS wechsel(id INTEGER PRIMARY KEY, maschine_id INT, name TEXT)")
    if "typ" not in [r[1] for r in c.execute("PRAGMA table_info(wechsel)")]:
        c.execute("ALTER TABLE wechsel ADD COLUMN typ TEXT")         # Typenbezeichnung, z. B. Filternummer oder Ölsorte
    # Einsätze: welche Arbeit (z. B. Laub schneiden) wie viele Betriebsstunden gebraucht hat (Stand Beginn -> Stand Ende)
    c.execute("""CREATE TABLE IF NOT EXISTS einsatz(id INTEGER PRIMARY KEY, maschine_id INT, arbeit TEXT,
                 start_datum TEXT, start REAL, ende_datum TEXT, ende REAL, von TEXT)""")
    if "wechsel_id" not in rcols:
        c.execute("ALTER TABLE reparatur ADD COLUMN wechsel_id INT")
    # Standard-Zeilen einmalig für bestehende selbstfahrende Maschinen
    c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS login_fehler(ip TEXT, name TEXT, zeit REAL)")   # gegen Passwort-Raten
    if not c.execute("SELECT 1 FROM meta WHERE k='wechsel_init'").fetchone():
        for (mid,) in c.execute("SELECT id FROM maschine WHERE kategorie='selbst'").fetchall():
            for n in WECHSEL_STANDARD:
                c.execute("INSERT INTO wechsel(maschine_id,name) VALUES(?,?)", (mid, n))
        c.execute("INSERT INTO meta VALUES('wechsel_init','1')")
    if not c.execute("SELECT 1 FROM meta WHERE k='motorluftfilter'").fetchone():   # alte Bezeichnung umbenennen
        c.execute("UPDATE wechsel SET name='Motorluftfilter' WHERE name='Luftfilter'")
        c.execute("UPDATE reparatur SET beschreibung='Motorluftfilter'||substr(beschreibung,11) WHERE art='wechsel' AND beschreibung LIKE 'Luftfilter gewechselt%'")
        c.execute("INSERT INTO meta VALUES('motorluftfilter','1')")
    mcols = [r[1] for r in c.execute("PRAGMA table_info(maschine)")]
    if "kd_intervall" not in mcols:      # Kundendienst alle X Std./km (leer = keine Erinnerung)
        c.execute("ALTER TABLE maschine ADD COLUMN kd_intervall REAL")
        c.execute("UPDATE maschine SET kd_intervall=500 WHERE kategorie='selbst'")   # bisheriges festes Intervall übernehmen
    if "kd_monate" not in mcols:         # Kundendienst alle X Monate (leer = keine Erinnerung)
        c.execute("ALTER TABLE maschine ADD COLUMN kd_monate INT")
    if "kd_datum" not in mcols:          # nächster Kundendienst an einem festen Datum (springt danach 1 Jahr weiter)
        c.execute("ALTER TABLE maschine ADD COLUMN kd_datum TEXT")
    if "art" not in mcols:               # Unterart bei Selbstfahrend: traktor | ernte | bagger
        c.execute("ALTER TABLE maschine ADD COLUMN art TEXT")
    if "tuev" not in mcols:              # nächster TÜV (Monat: 2027-03)
        c.execute("ALTER TABLE maschine ADD COLUMN tuev TEXT")
    c.execute("UPDATE maschine SET tuev=substr(tuev,1,7) WHERE length(tuev)>7")
    # Kilometer bei Selbstfahrenden (z. B. Quad) – eigener Zähler neben den Stunden
    if "rep_id" not in [r[1] for r in c.execute("PRAGMA table_info(teil)")]:
        c.execute("ALTER TABLE teil ADD COLUMN rep_id INT")      # Teil gehört zu einer Arbeit (optional)
    if "wechsel_id" not in [r[1] for r in c.execute("PRAGMA table_info(teil)")]:
        c.execute("ALTER TABLE teil ADD COLUMN wechsel_id INT")  # aus einer Wechsel-Zeile übernommen (Filter, Öl …)
    # Fotos zu Arbeiten (Dateien im Ordner fotos/ neben der App)
    c.execute("CREATE TABLE IF NOT EXISTS foto(id INTEGER PRIMARY KEY, rep_id INT, datei TEXT, datum TEXT, von TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS km_stand(id INTEGER PRIMARY KEY, maschine_id INT, datum TEXT, km REAL, von TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS vorlage(id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE)")
    # Checklisten: Vorlage (Name + Punkte, je Zeile einer) und die abhakbaren Punkte einer Arbeit
    c.execute("CREATE TABLE IF NOT EXISTS checkliste(id INTEGER PRIMARY KEY, name TEXT, punkte TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS punkt(id INTEGER PRIMARY KEY, rep_id INT, text TEXT, erledigt INT DEFAULT 0, datum TEXT, von TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    if not c.execute("SELECT 1 FROM meta WHERE k='checkliste_init'").fetchone():
        c.execute("INSERT INTO checkliste(name,punkte) VALUES(?,?)",
                  ("Generalreinigung", "Abschmieren\nInnenreinigung\nUnterbodenreinigung"))
        c.execute("INSERT INTO meta VALUES('checkliste_init','1')")
    c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    if not c.execute("SELECT 1 FROM meta WHERE k='vorlagen_init'").fetchone():
        for n in ("Abschmieren", "Ölstand prüfen", "Reifendruck prüfen"):
            c.execute("INSERT OR IGNORE INTO vorlage(name) VALUES(?)", (n,))
        c.execute("INSERT INTO meta VALUES('vorlagen_init','1')")
    c.execute("CREATE TABLE IF NOT EXISTS benutzer(id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, pw_hash TEXT, admin INT DEFAULT 0)")
    if "loeschen" not in [r[1] for r in c.execute("PRAGMA table_info(benutzer)")]:
        c.execute("ALTER TABLE benutzer ADD COLUMN loeschen INT DEFAULT 0")   # darf Sachen löschen
    bcols = [r[1] for r in c.execute("PRAGMA table_info(benutzer)")]
    if "po_key" not in bcols:
        c.execute("ALTER TABLE benutzer ADD COLUMN po_key TEXT")     # eigener Pushover-Key (optional)
    if "ntfy" not in bcols:
        c.execute("ALTER TABLE benutzer ADD COLUMN ntfy TEXT")       # eigener ntfy-Kanal (optional, kostenlos)
    if "empf" not in bcols:
        c.execute("ALTER TABLE benutzer ADD COLUMN empf TEXT DEFAULT 'alles'")   # alles | faellig | direkt
    if "mail" not in bcols:
        c.execute("ALTER TABLE benutzer ADD COLUMN mail TEXT")       # eigene Mailadresse (optional)
    if "drucken" not in [r[1] for r in c.execute("PRAGMA table_info(benutzer)")]:
        c.execute("ALTER TABLE benutzer ADD COLUMN drucken INT DEFAULT 1")    # darf Arbeitsliste drucken (Standard: ja)
    _mspalten = [r[1] for r in c.execute("PRAGMA table_info(maschine)")]
    if "foto" not in _mspalten:
        c.execute("ALTER TABLE maschine ADD COLUMN foto TEXT")            # eigenes Foto der Maschine (Dateiname in fotos/)
    if "foto_symbol" not in _mspalten:
        c.execute("ALTER TABLE maschine ADD COLUMN foto_symbol INT DEFAULT 0")   # Foto statt Symbol anzeigen
    if "sitzung" not in [r[1] for r in c.execute("PRAGMA table_info(benutzer)")]:
        c.execute("ALTER TABLE benutzer ADD COLUMN sitzung INT DEFAULT 0")    # hochzählen = alle Anmeldungen ungültig
    if "vorlagen" not in [r[1] for r in c.execute("PRAGMA table_info(benutzer)")]:
        c.execute("ALTER TABLE benutzer ADD COLUMN vorlagen INT DEFAULT 0")   # darf Vorauswahl & Checklisten pflegen
    for tab, spalten in (("reparatur", ("von", "erledigt_von")), ("teil", ("von", "status_von")), ("stunden", ("von",))):
        vorhanden = [r[1] for r in c.execute(f"PRAGMA table_info({tab})")]
        for sp in spalten:
            if sp not in vorhanden:
                c.execute(f"ALTER TABLE {tab} ADD COLUMN {sp} TEXT")
    rcols = [r[1] for r in c.execute("PRAGMA table_info(reparatur)")]
    if "kd_id" not in rcols:      # Wechsel gehört zu diesem Kundendienst
        c.execute("ALTER TABLE reparatur ADD COLUMN kd_id INT")
    if not c.execute("SELECT 1 FROM meta WHERE k='hydraulikoel'").fetchone():   # neue Zeile für bestehende Traktoren
        for (mid,) in c.execute("""SELECT id FROM maschine WHERE kategorie='selbst' AND id NOT IN
                                     (SELECT maschine_id FROM wechsel WHERE name='Hydrauliköl')""").fetchall():
            c.execute("INSERT INTO wechsel(maschine_id,name) VALUES(?,'Hydrauliköl')", (mid,))
        c.execute("INSERT INTO meta VALUES('hydraulikoel','1')")
    if not c.execute("SELECT 1 FROM meta WHERE k='batterie'").fetchone():
        for (mid,) in c.execute("""SELECT id FROM maschine WHERE kategorie='selbst' AND id NOT IN
                                     (SELECT maschine_id FROM wechsel WHERE name='Batterie')""").fetchall():
            c.execute("INSERT INTO wechsel(maschine_id,name) VALUES(?,'Batterie')", (mid,))
        c.execute("INSERT INTO meta VALUES('batterie','1')")
    c.commit()
    c.close()
    # Nur der App-Benutzer darf Datenbank, Fotos und Sicherungen lesen
    for pfad, modus in ((DB, 0o600), (os.path.join(HIER, "fotos"), 0o700), (os.path.join(HIER, "sicherungen"), 0o700),
                        (os.path.join(HIER, "key.pem"), 0o600), (os.path.join(HIER, ".env"), 0o600)):
        try:
            if os.path.exists(pfad):
                os.chmod(pfad, modus)
        except OSError:
            pass


# ---------- Aussehen ----------
BASE = """<!doctype html>
<html lang="de"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="manifest" href="/manifest.webmanifest">
<title>Maschinen</title>
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v=18">
<link rel="icon" type="image/png" href="/apple-touch-icon.png?v=18">
<meta name="apple-mobile-web-app-title" content="Maschinen">
<meta name="theme-color" content="#24452E">
<script>(function(){var t='';try{t=localStorage.getItem('maschinen-theme')||''}catch(e){}
  if(!t&&window.matchMedia&&matchMedia('(prefers-color-scheme: dark)').matches)t='dark';
  if(t==='dark')document.documentElement.dataset.theme='dark';})();</script>
<style>
:root{color-scheme:light;--bg:#F4F3EE;--fg:#1C1F1A;--card:#fff;--line:#E3E1D8;--line2:#ECEAE2;--muted:#5B6157;--eingabe:#C9C6BA;--seg:#E6E4DB;--kreis:#9AA095;
  --accent:#24452E;--kd:#E6EDE7;--dunkelknopf:#1C1F1A;
  --rot-bg:#FBE1DE;--rot:#9B1C12;--rot-rand:#F0A8A0;--or-bg:#FCEBD3;--or:#8A4B08;--or-rand:#EFC98F;--gr-bg:#DDEFE3;--gr:#1B6B3F;--bl-bg:#E3ECF6;--bl-rand:#B9CDE4;--bl:#1F3F66}
:root[data-theme=dark]{color-scheme:dark;--bg:#121512;--fg:#E8EAE4;--card:#1D221D;--line:#323A32;--line2:#2A312A;--muted:#A3AB9F;--eingabe:#4A544A;--seg:#2A312A;--kreis:#7D867A;
  --accent:#9FD0AE;--kd:#243A2B;--dunkelknopf:#2C352D;
  --rot-bg:#3D1A17;--rot:#F5B5AD;--rot-rand:#6B2A24;--or-bg:#3B2A12;--or:#F3C98A;--or-rand:#6B4A1A;--gr-bg:#183524;--gr:#9FD9B2;--bl-bg:#1A2A3D;--bl-rand:#2E4A6B;--bl:#A9C6EA}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:inherit;text-decoration:none}
.wrap{max-width:640px;margin:0 auto}
header{background:#24452E;color:#fff;padding:calc(20px + env(safe-area-inset-top)) calc(16px + env(safe-area-inset-right)) 20px calc(16px + env(safe-area-inset-left))}
html{background:#24452E}body{min-height:100vh;touch-action:pan-y pinch-zoom}
.wrap{transition:transform .2s ease-out}
header h1{margin:6px 0 0;font-size:26px}
.back{color:#D6E3D9;font-size:15px;display:inline-block;padding:4px 0}
.row{display:flex;align-items:center;gap:10px}
.between{justify-content:space-between}
main{padding:16px 16px calc(24px + env(safe-area-inset-bottom));display:flex;flex-direction:column;gap:20px}
h2{margin:0;font-size:18px}
.label{font-size:13px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px 14px;display:flex;align-items:center;gap:12px}
.card .t{font-weight:600;font-size:16px}
.card .s{font-size:13px;color:var(--muted);margin-top:2px}
.list{display:flex;flex-direction:column;gap:8px}
.grow{flex:1;min-width:0}
.badge{font-size:12px;font-weight:600;padding:5px 9px;border-radius:999px;white-space:nowrap;border:none}
.benötigt{background:var(--rot-bg);color:var(--rot)}
.bestellt{background:var(--or-bg);color:var(--or)}
.erhalten{background:var(--gr-bg);color:var(--gr)}
.plate{background:#FFFFFF;color:#111;border:2px solid #111;border-radius:6px;padding:3px 9px;font-weight:600;font-size:14px}
.gear{width:44px;height:44px;border-radius:12px;border:none;background:rgba(255,255,255,.14);color:#fff;display:flex;align-items:center;justify-content:center;cursor:pointer;flex-shrink:0}
.tag{background:#3A5E45;border-radius:6px;padding:5px 10px;font-size:14px}
input,select,textarea{color:var(--fg);width:100%;height:46px;border:1px solid var(--eingabe);border-radius:12px;padding:0 12px;font:inherit;font-size:16px;background:var(--card)}
textarea{height:80px;padding:10px 12px}
.karte{display:flex;flex-direction:column;gap:10px}
form.karten{display:flex;flex-direction:column;gap:14px}
.kt{font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
/* iPhone: Datums-/Monatsfelder sonst breiter als die anderen Felder */
input[type=date],input[type=month],input[type=time]{-webkit-appearance:none;appearance:none;display:block;min-width:0;max-width:100%;box-sizing:border-box;text-align:left}
input[type=date]::-webkit-date-and-time-value,input[type=month]::-webkit-date-and-time-value,input[type=time]::-webkit-date-and-time-value{text-align:left;margin:0}
label.f{min-width:0}
.karte,form.box{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;display:flex;flex-direction:column;gap:10px}
label.f{display:flex;flex-direction:column;gap:5px;font-size:14px;font-weight:600}
.btn{display:flex;align-items:center;justify-content:center;height:48px;border-radius:12px;border:none;background:#24452E;color:#fff;font:inherit;font-weight:600;font-size:16px;cursor:pointer;padding:0 16px}
.btn.dark{background:var(--dunkelknopf)}
.btn.plus{background:#E8A33D;color:var(--fg);width:46px;height:46px;font-size:24px;padding:0;border-radius:50%}
.bild{width:50px;height:50px;flex-shrink:0;display:block}
.stand-i{display:inline-flex;align-items:center;justify-content:center;flex:none;width:24px;height:24px;border-radius:50%;background:#2F6FB5;color:#fff;font:italic 700 15px/1 Georgia,serif}
.stand-i.si-warn{background:#D98A00;font:700 16px/1 -apple-system,system-ui,sans-serif}
.stand-i.si-rot{background:#C0392B;font:700 16px/1 -apple-system,system-ui,sans-serif}
.foto-symbol{border-radius:50%;object-fit:cover;border:3px solid rgb(98,122,100);box-sizing:border-box;background:rgb(33,44,48)}
.ico{width:46px;height:46px;border-radius:50%;display:flex;align-items:center;justify-content:center;flex-shrink:0;background:#1F4A2A;color:#7CC47F}
.ico svg{width:28px;height:28px}
.ico.anbau{background:#E88A2A;color:#5A2E00}
.i svg{display:block;width:100%;height:100%}
.seg{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;background:var(--seg);padding:4px;border-radius:12px}
.seg input{display:none}
.seg span{display:flex;align-items:center;justify-content:center;text-align:center;font-size:13px;height:42px;border-radius:9px;font-weight:600;color:var(--muted);cursor:pointer}
.seg input:checked+span{background:var(--card);color:var(--accent);box-shadow:0 1px 3px rgba(0,0,0,.12)}
.seg.symbole{grid-template-columns:repeat(4,minmax(0,1fr))}
.seg.symbole span{height:64px}
.seg.symbole img{width:48px;height:48px;opacity:.55;transition:opacity .15s,transform .15s}
.seg.symbole input:checked+span img{opacity:1;transform:scale(1.08)}
details summary{cursor:pointer;font-weight:600;color:var(--accent);padding:6px 0}
.rep{background:var(--card);border:1px solid var(--line);border-radius:12px}
.rep div.e{padding:12px 14px;border-bottom:1px solid var(--line2)}
.rep div.e:last-child{border-bottom:none}
.muted{font-size:12px;color:var(--muted);font-weight:600}
.del{background:none;border:none;color:var(--rot);font:inherit;font-size:14px;cursor:pointer;padding:8px 0}
.hint{display:flex;flex-direction:column;gap:2px;border-radius:12px;padding:10px 12px;font-size:14px}
.hint b{font-size:15px}
.warn{background:var(--or-bg);border:1px solid var(--or-rand);color:var(--or)}
.info{background:var(--bl-bg);border:1px solid var(--bl-rand);color:var(--bl)}
.rot{background:var(--rot-bg);border:1px solid var(--rot-rand);color:var(--rot)}
.ok{background:var(--gr-bg);color:var(--gr)}
.check{width:26px;height:26px;border-radius:50%;border:2px solid var(--kreis);background:var(--card);cursor:pointer;flex-shrink:0;padding:0}
.done{width:26px;height:26px;border-radius:50%;background:#1F7A4D;color:#fff;display:flex;align-items:center;justify-content:center;flex-shrink:0;font-size:14px;font-weight:700}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.punkte{display:flex;flex-direction:column;gap:4px;margin-top:8px;padding-top:8px;border-top:1px solid var(--line2)}
.punkt{display:flex;align-items:center;gap:10px;width:100%;background:none;border:none;font:inherit;font-size:15px;color:inherit;text-align:left;cursor:pointer;min-height:40px;padding:2px 0}
.punkt .box{width:24px;height:24px;border-radius:6px;border:2px solid var(--kreis);display:flex;align-items:center;justify-content:center;flex-shrink:0;font-size:14px;font-weight:700;padding:0}
.punkt.ja .box{background:#1F7A4D;border-color:#1F7A4D;color:#fff}
.punkt.ja .ptt{color:var(--muted);text-decoration:line-through}
.chip{border:1px solid var(--eingabe);background:var(--bg);color:var(--accent);border-radius:999px;padding:0 12px;min-height:36px;font:inherit;font-size:14px;font-weight:600;cursor:pointer}
.kdtag{font-size:11px;font-weight:700;background:var(--kd);color:var(--accent);padding:4px 8px;border-radius:999px;white-space:nowrap}
table{width:100%;border-collapse:separate;border-spacing:0;background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden}
th,td{padding:10px 12px;text-align:left;border-bottom:1px solid var(--line2);font-size:15px}
th{background:var(--line2);font-size:12px;color:var(--muted);text-transform:uppercase}
tr:last-child td{border-bottom:none}
td.r,th.r{text-align:right}
#stunden details>summary{list-style:none;display:flex;align-items:center;justify-content:center;border:1px solid var(--line);border-radius:12px;background:var(--bg);min-height:46px}
#stunden details>summary::-webkit-details-marker{display:none}
details.tick{width:100%}
details.tick>summary{list-style:none;cursor:pointer;color:inherit;font-weight:400;padding:0}
details.tick>summary::-webkit-details-marker{display:none}
details.tick[open] .check{border-color:#1F7A4D;background:var(--gr-bg)}
.augewrap{position:relative;display:block}.augewrap>input{width:100%;box-sizing:border-box;padding-right:48px}
button.auge{position:absolute;right:0;top:0;bottom:0;width:46px;min-height:0!important;margin:0;padding:0!important;background:none!important;border:0!important;box-shadow:none!important;font-size:20px;line-height:1;border-radius:10px;filter:grayscale(.3);cursor:pointer}
</style>
</head><body><div id="ptr" style="position:fixed;left:0;right:0;top:0;text-align:center;color:#fff;font-size:14px;padding-top:calc(6px + env(safe-area-inset-top));transform:translateY(-60px);transition:transform .2s;z-index:9;pointer-events:none">↓ Zum Neuladen ziehen</div>
<div class="wrap">{{ body|safe }}</div>
<script>
/* Als App vom Homescreen gibt es keinen Neuladen-Knopf: oben nach unten ziehen lädt neu */
(function(){
  var y0 = null, d = 0, el = document.getElementById('ptr');
  addEventListener('touchstart', function(e){ y0 = (scrollY <= 0) ? e.touches[0].clientY : null; d = 0; }, {passive:true});
  addEventListener('touchmove', function(e){
    if (y0 === null) return;
    d = e.touches[0].clientY - y0;
    if (d > 0) { el.style.transition = 'none'; el.style.transform = 'translateY(' + (Math.min(d, 90) - 60) + 'px)';
                 el.textContent = d > 80 ? '↻ Loslassen zum Neuladen' : '↓ Zum Neuladen ziehen'; }
  }, {passive:true});
  addEventListener('touchend', function(){
    el.style.transition = 'transform .2s';
    if (y0 !== null && d > 80) { el.textContent = 'Lädt …'; el.style.transform = 'translateY(0)'; location.reload(); }
    else el.style.transform = 'translateY(-60px)';
    y0 = null;
  });
})();
/* Vom linken Rand nach rechts wischen = eine Seite zurück (wie in iPhone-Apps) */
(function(){
  var x0 = null, y0 = 0, dx = 0, quer = false, wrap = document.querySelector('.wrap');
  addEventListener('touchstart', function(e){
    var t = e.touches[0]; x0 = (t.clientX < 40 && e.touches.length === 1) ? t.clientX : null; y0 = t.clientY; dx = 0; quer = false;
  }, {passive:true});
  addEventListener('touchmove', function(e){
    if (x0 === null) return;
    var t = e.touches[0]; dx = t.clientX - x0;
    if (!quer && Math.abs(t.clientY - y0) > 30 && Math.abs(t.clientY - y0) > Math.abs(dx)) { x0 = null; wrap.style.transform = ''; return; }
    if (dx > 10) { quer = true; wrap.style.transition = 'none'; wrap.style.transform = 'translateX(' + Math.min(dx, innerWidth) * 0.6 + 'px)'; }
  }, {passive:true});
  addEventListener('touchend', function(){
    if (x0 === null) return;
    wrap.style.transition = 'transform .2s ease-out';
    if (quer && dx > 90) {
      var zurueck = document.querySelector('header a.back');
      wrap.style.transform = 'translateX(' + innerWidth + 'px)';
      setTimeout(function(){ if (zurueck) location.href = zurueck.href; else history.back(); }, 150);
    } else { wrap.style.transform = ''; }
    x0 = null;
  });
  addEventListener('pageshow', function(){ wrap.style.transform = ''; });
})();
/* Position beibehalten: nach dem Speichern steht die Seite wieder da, wo sie war */
(function(){
  var key = 'pos:' + location.pathname;
  try { if ('scrollRestoration' in history) history.scrollRestoration = 'manual'; } catch (e) {}
  document.addEventListener('submit', function(){ try { sessionStorage.setItem(key, String(window.scrollY)); } catch (e) {} }, true);
  function zurueck(){
    var v = null; try { v = sessionStorage.getItem(key); sessionStorage.removeItem(key); } catch (e) {}
    if (location.hash) { var z = null; try { z = document.querySelector(location.hash); } catch (e) {}
      if (z) {
        if (/^#[at]\\d+$/.test(location.hash)) {   /* von „Offene Arbeiten“/„Teile“ hierher gesprungen: hinscrollen und kurz grün umrahmen */
          for (var d = z.parentElement; d; d = d.parentElement) if (d.tagName === 'DETAILS') d.open = true;
          z.scrollIntoView({block: 'center'});
          var ziel = z.tagName === 'DETAILS' ? (z.querySelector('summary') || z) : z;
          ziel.style.transition = 'box-shadow .4s, background-color .4s'; ziel.style.boxShadow = '0 0 0 3px #1F7A4D'; ziel.style.borderRadius = '12px';
          setTimeout(function(){ ziel.style.boxShadow = ''; }, 2200);
        } else z.scrollIntoView();
        return; } }
    if (v !== null) window.scrollTo(0, parseInt(v, 10) || 0);
  }
  if (document.readyState === 'complete') zurueck(); else addEventListener('load', zurueck);
  addEventListener('pageshow', function(e){ if (e.persisted) zurueck(); });
  /* iPhone: nach dem Schließen der Tastatur bleibt die Seite sonst manchmal verschoben */
  document.addEventListener('focusout', function(e){
    if (!/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
    var y = window.scrollY;
    setTimeout(function(){ if (!document.activeElement || !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) window.scrollTo(0, y); }, 50);
  });
})();
/* Speichern ohne Neuladen: Formulare im Hintergrund abschicken und nur den Inhalt austauschen –
   die Seite bleibt stehen und flackert nicht. Geht etwas schief, wird ganz normal abgeschickt. */
(function(){
  if (!window.fetch || !window.DOMParser || window.__ohneNeuladen) return;
  window.__ohneNeuladen = true;
  var key = 'pos:' + location.pathname;
  document.addEventListener('submit', function(e){
    var f = e.target, sub = e.submitter;
    if (e.defaultPrevented || f.dataset.normal !== undefined || (f.method || '').toLowerCase() !== 'post' || f.target) return;
    var ziel = new URL(f.getAttribute('action') || location.href, location.href);
    if (ziel.origin !== location.origin || ziel.pathname === '/login') return;
    e.preventDefault();
    var daten = new FormData(f);
    if (sub && sub.name) daten.append(sub.name, sub.value);
    var knoepfe = f.querySelectorAll('button'); knoepfe.forEach(function(b){ b.disabled = true; });
    var normal = function(){ knoepfe.forEach(function(b){ b.disabled = false; }); f.dataset.normal = ''; if (sub && sub.name) { var h = document.createElement('input'); h.type = 'hidden'; h.name = sub.name; h.value = sub.value; f.appendChild(h); } HTMLFormElement.prototype.submit.call(f); };
    fetch(ziel.href, {method: 'POST', body: daten, credentials: 'same-origin'}).then(function(r){
      var url = new URL(r.url || ziel.href);
      if (!r.ok || url.pathname !== location.pathname || (r.headers.get('Content-Type') || '').indexOf('text/html') < 0) {
        if (r.ok && r.redirected) { location.assign(r.url); return; }
        throw 0;
      }
      return r.text().then(function(html){
        var neu = new DOMParser().parseFromString(html, 'text/html'), alt = document.querySelector('.wrap'), inhalt = neu.querySelector('.wrap');
        if (!alt || !inhalt) throw 0;
        var y = window.scrollY;
        alt.innerHTML = inhalt.innerHTML;
        if (neu.title) document.title = neu.title;
        alt.querySelectorAll('script').forEach(function(a){ var b = document.createElement('script'); b.textContent = a.textContent; a.replaceWith(b); });
        window.scrollTo(0, y);
        try { sessionStorage.removeItem(key); } catch (x) {}
        var m = document.getElementById('meldung'); if (m) { var rr = m.getBoundingClientRect(); if (rr.top < 0 || rr.bottom > innerHeight) m.scrollIntoView({block: 'center'}); }
      });
    }).catch(normal);
  });
})();
/* Auge im Passwortfeld wie in der Tor-App: 👁 zeigt das Passwort, 🙈 verbirgt es wieder */
(function(){
  function augen(){
    document.querySelectorAll('input[type=password]:not([data-auge])').forEach(function(i){
      i.dataset.auge = '1';
      var w = document.createElement('span'); w.className = 'augewrap';
      i.parentNode.insertBefore(w, i); w.appendChild(i);
      var b = document.createElement('button'); b.type = 'button'; b.className = 'auge'; b.textContent = '👁';
      b.setAttribute('aria-label', 'Passwort anzeigen');
      b.onclick = function(e){ e.preventDefault(); var z = i.type === 'password'; i.type = z ? 'text' : 'password'; b.textContent = z ? '🙈' : '👁';
        b.setAttribute('aria-label', z ? 'Passwort verbergen' : 'Passwort anzeigen'); };
      w.appendChild(b);
    });
  }
  augen();
  new MutationObserver(augen).observe(document.body, {childList: true, subtree: true});
})();
</script></body></html>"""

# ---------- Kleine Symbole in der App (Farbe über currentColor) ----------
ICONS = {
    'neu': '<svg viewBox="0 0 48 48" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="5.5" stroke-linecap="round"><path d="M24 10v28M10 24h28"/></svg>',
    'traktor': '<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="currentColor" fill-rule="evenodd" d="M12 7h14a2 2 0 0 1 2 2v9h13a2 2 0 0 1 2 2v8h-4a7 7 0 0 0-11 0h-5a11 11 0 0 0-19-3v-5a2 2 0 0 1 2-2h4V9a2 2 0 0 1 2-2zm3 4v8h9v-8z"/><path fill="currentColor" d="M33 10h3.5v8H33z"/><circle cx="14" cy="33" r="8.5" fill="none" stroke="currentColor" stroke-width="4.5"/><circle cx="14" cy="33" r="2.5" fill="currentColor"/><circle cx="35.5" cy="35.5" r="5" fill="none" stroke="currentColor" stroke-width="4"/></svg>',
    'transporter': '<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="currentColor" d="M5 13a3 3 0 0 1 3-3h22a3 3 0 0 1 3 3v3h5.5a3 3 0 0 1 2.4 1.2l3.6 4.8a3 3 0 0 1 .5 1.7V33a2 2 0 0 1-2 2h-2.3a6 6 0 0 0-11.4 0H18.7a6 6 0 0 0-11.4 0H7a2 2 0 0 1-2-2zm28 7v5h8l-3.7-5z"/><circle cx="13" cy="36" r="4.5" fill="currentColor"/><circle cx="35" cy="36" r="4.5" fill="currentColor"/></svg>',
    'anbau': '<svg viewBox="0 0 48 48" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6 8l12 14"/><path d="M14 22h20a6 6 0 0 1 6 6v2H10v-4a4 4 0 0 1 4-4z" fill="currentColor"/><path d="M26 22v-5h7l3 5"/><circle cx="14" cy="35" r="4.5"/><circle cx="36" cy="35" r="4.5"/></svg>',
    'wartung': '<svg viewBox="0 0 48 48" aria-hidden="true" fill="none" stroke-linecap="round" stroke-linejoin="round"><path stroke="currentColor" stroke-width="4" d="M29 7a9 9 0 0 0-8.5 12L7 32.5a3.5 3.5 0 0 0 5 5L25.5 24A9 9 0 0 0 37 13l-5 5-5-1-1-5z"/><circle cx="36" cy="36" r="8" fill="#E8821E" stroke="none"/><path stroke="#fff" stroke-width="2.5" d="M36 32v4.5l3 2"/></svg>',
    'plus': '<svg viewBox="0 0 48 48" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="4.5" stroke-linecap="round"><circle cx="24" cy="24" r="18"/><path d="M24 15v18M15 24h18"/></svg>',
    'teile': '<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="currentColor" fill-rule="evenodd" d="M21 4h6l1 5.2a15 15 0 0 1 4 1.7l4.4-3 4.2 4.2-3 4.4a15 15 0 0 1 1.7 4L44 21v6l-5.2 1a15 15 0 0 1-1.7 4l3 4.4-4.2 4.2-4.4-3a15 15 0 0 1-4 1.7L27 44h-6l-1-5.2a15 15 0 0 1-4-1.7l-4.4 3-4.2-4.2 3-4.4a15 15 0 0 1-1.7-4L4 27v-6l5.2-1a15 15 0 0 1 1.7-4l-3-4.4 4.2-4.2 4.4 3a15 15 0 0 1 4-1.7zm3 13a7 7 0 1 0 0 14 7 7 0 0 0 0-14z"/></svg>',
}

def icon(name):
    from markupsafe import Markup
    return Markup(ICONS.get(name, ""))

KAT_ICON = {"selbst": "traktor", "fzg": "transporter", "anbau": "anbau"}

def symbol_src(m):
    """Bild-Adresse für die Maschine: eigenes Foto (wenn als Symbol gewählt) oder das passende Symbol."""
    try:
        if m["foto"] and m["foto_symbol"]:
            return f"/mbild/{m['id']}?v={m['foto'][:16]}"
    except (IndexError, KeyError):
        pass
    return f"/bild/{bild_name(m)}.png?v=18"

def ist_foto_symbol(m):
    try:
        return bool(m["foto"] and m["foto_symbol"])
    except (IndexError, KeyError):
        return False

def bild_name(m):
    """Welches Symbol eine Maschine bekommt (bei Selbstfahrend je nach Art)."""
    try:
        if m["art"] in ARTEN.get(m["kategorie"], {}):
            return m["art"]
    except (IndexError, KeyError):
        pass
    return KAT_BILD.get(m["kategorie"], "traktor")

def page(tpl, **kw):
    kw.setdefault("icon", icon)
    kw.setdefault("bild_name", bild_name)
    kw.setdefault("symbol_src", symbol_src)
    kw.setdefault("ist_foto_symbol", ist_foto_symbol)
    kw.setdefault("KAT_ICON", KAT_ICON)
    kw.setdefault("g", g)
    kw.setdefault("darf_loeschen", darf_loeschen())
    kw.setdefault("darf_vorlagen", darf_vorlagen())
    kw.setdefault("darf_drucken", darf_drucken())
    kw.setdefault("SENDEN_JS", SENDEN_JS)
    kw.setdefault("std", std)
    return render_template_string(BASE, body=render_template_string(tpl, **kw))

def kennung(m):
    return m["kennzeichen"] if m["kategorie"] != "anbau" else (("Nr. " + m["nummer"]) if m["nummer"] else "")

# Kundendienst-Intervall je Maschine (Stunden/km und/oder Monate). Fällig bei festen Marken,
# z. B. Intervall 500 -> 500, 1000, 1500 … Ein Kundendienst bis 10 % vor einer Marke zählt für diese Marke.
KD_TOLERANZ_ANTEIL = 0.1

def plus_monate(d, n):
    m = d.month - 1 + n
    j, m = d.year + m // 12, m % 12 + 1
    import calendar
    return datetime.date(j, m, min(d.day, calendar.monthrange(j, m)[1]))

def zahl(text):
    """'4.812 Std.' -> 4812.0 ; '4812,5' -> 4812.5 ; leer -> None"""
    s = "".join(ch for ch in str(text or "") if ch.isdigit() or ch == ",").replace(",", ".")
    try:
        return float(s) if s else None
    except ValueError:
        return None

def std(x):
    """4812.0 -> '4.812'"""
    if x is None:
        return "–"
    return f"{x:,.1f}".rstrip("0").rstrip(".").replace(",", "X").replace(".", ",").replace("X", ".")

@app.template_filter("datum")
def datum_de(iso):
    try:
        return datetime.date.fromisoformat(iso).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return iso or ""

def staende(mid):
    """Alle bekannten Stundenstände (Datum, Stand) aus Stunden-Einträgen und Kundendiensten."""
    rows = db().execute("SELECT datum, stand FROM stunden WHERE maschine_id=?", (mid,)).fetchall()
    out = [(r["datum"], r["stand"]) for r in rows if r["stand"] is not None]
    for r in db().execute("SELECT datum, stand FROM reparatur WHERE maschine_id=? AND erledigt=1", (mid,)):
        z = zahl(r["stand"])
        if z is not None:
            out.append((r["datum"], z))
    return sorted(out)

def letzter_kd(mid):
    return db().execute("""SELECT * FROM reparatur WHERE maschine_id=? AND art='kundendienst'
        ORDER BY datum DESC, id DESC LIMIT 1""", (mid,)).fetchone()

def wartung(mid):
    """aktueller Stand, letzter KD, nächster KD nach Stunden/km und/oder Datum, fällig?"""
    m = db().execute("SELECT kategorie, kd_intervall, kd_monate, kd_datum FROM maschine WHERE id=?", (mid,)).fetchone()
    iv = m["kd_intervall"] if m and m["kategorie"] in MIT_ZAEHLER and m["kd_intervall"] else None
    mon = m["kd_monate"] if m and m["kd_monate"] else None
    st = staende(mid)
    aktuell = max((s for _, s in st), default=None)
    kd = letzter_kd(mid)
    kd_stand = zahl(kd["stand"]) if kd else None
    seit = aktuell - kd_stand if (aktuell is not None and kd_stand is not None) else None
    naechster = (int((kd_stand + iv * KD_TOLERANZ_ANTEIL) // iv) + 1) * iv if (iv and kd_stand is not None) else None
    rest = naechster - aktuell if (naechster is not None and aktuell is not None) else None
    datum_faellig = tage_rest = None
    termine = []
    if mon and kd:
        try:
            termine.append(plus_monate(datetime.date.fromisoformat(kd["datum"]), int(mon)))
        except (TypeError, ValueError):
            pass
    if m and m["kd_datum"]:                  # fester Termin (z. B. jedes Jahr im Juli)
        try:
            termine.append(datetime.date.fromisoformat(m["kd_datum"]))
        except ValueError:
            pass
    if termine:
        datum_faellig = min(termine)
        tage_rest = (datum_faellig - datetime.date.today()).days
    faellig_std = rest is not None and rest <= 0
    faellig_dat = tage_rest is not None and tage_rest <= 0
    return {"aktuell": aktuell, "kd": kd, "kd_stand": kd_stand, "seit": seit,
            "naechster": naechster, "rest": rest, "datum_faellig": datum_faellig, "tage_rest": tage_rest,
            "intervall": iv, "monate": mon, "plan": naechster is not None or datum_faellig is not None,
            "faellig": faellig_std or faellig_dat, "faellig_std": faellig_std, "faellig_dat": faellig_dat}

def km_aktuell(mid):
    return db().execute("SELECT * FROM km_stand WHERE maschine_id=? ORDER BY datum DESC, id DESC LIMIT 1", (mid,)).fetchone()

def tuev_status(m):
    """TÜV gilt bis Ende des Monats. Orange ab dem Monat davor, rot wenn der Monat vorbei ist."""
    if m["kategorie"] not in MIT_TUEV or not m["tuev"]:
        return None
    try:
        j, mo = int(m["tuev"][:4]), int(m["tuev"][5:7])
    except ValueError:
        return None
    heute = datetime.date.today()
    diff = (j - heute.year) * 12 + (mo - heute.month)    # 0 = dieser Monat, 1 = nächster Monat
    txt = f"{mo:02d}/{j}"
    if diff < 0:
        return {"klasse": "rot", "oben": True, "titel": "TÜV abgelaufen", "text": f"war fällig {txt}"}
    if diff == 0:
        return {"klasse": "warn", "oben": True, "titel": "TÜV diesen Monat fällig", "text": txt}
    if diff == 1:
        return {"klasse": "warn", "oben": True, "titel": "TÜV nächsten Monat fällig", "text": txt}
    return {"klasse": "ok", "oben": False, "titel": "Nächster TÜV", "text": txt}

def tuev_vorschlag(m):
    """Neuer TÜV-Termin: alter Termin + 2 Jahre, sonst heute + 2 Jahre (Monat/Jahr)."""
    heute = datetime.date.today()
    try:
        j, mo = int(m["tuev"][:4]), int(m["tuev"][5:7])
    except (TypeError, ValueError):
        j, mo = heute.year, heute.month
    return f"{j + 2}-{mo:02d}"

def untertitel(m, w):
    """Zeile unter dem Namen: Kennzeichen/Nummer · Typ · km · KD – ohne Striche bei leeren Feldern."""
    teile = [x for x in (kennung(m), m["typ"]) if x]
    if m["kategorie"] == "selbst":
        k = km_aktuell(m["id"])
        if k:
            teile.append(f"{std(k['km'])} km")
    if w and w["kd"]:
        teile.append("KD " + datum_de(w["kd"]["datum"]))
    return " · ".join(teile)

def alter(iso):
    """'2025-04-10' -> 'vor 1 J. 8 Mon.'"""
    try:
        d = datetime.date.fromisoformat(iso)
    except (TypeError, ValueError):
        return ""
    t = datetime.date.today()
    tage = (t - d).days
    if tage <= 0:
        return "heute"
    if tage < 45:
        return "vor 1 Tag" if tage == 1 else f"vor {tage} Tagen"
    mon = (t.year - d.year) * 12 + t.month - d.month
    j, r = divmod(mon, 12)
    return (f"vor {j} J." + (f" {r} Mon." if r else "")) if j else f"vor {mon} Mon."

def kd_teile(kd_id):
    """Was wurde bei diesem Kundendienst mitgewechselt?"""
    return [r["name"] for r in db().execute("""SELECT w.name FROM reparatur r JOIN wechsel w ON w.id=r.wechsel_id
                                                WHERE r.kd_id=? ORDER BY w.id""", (kd_id,))]

def jahresstunden(mid):
    """[(jahr, stand_ende, stunden_im_jahr)] – neuestes Jahr zuerst.
    Stände aus dem Januar zählen als Jahresende vom Vorjahr."""
    ende = {}
    for d, s in staende(mid):
        j = int(d[:4]) - (1 if d[5:7] == "01" else 0)
        ende[j] = max(ende.get(j, 0), s)
    jahre = sorted(ende)
    out = []
    for i, j in enumerate(jahre):
        vorher = ende[jahre[i - 1]] if i > 0 else None
        out.append((j, ende[j], ende[j] - vorher if vorher is not None else None))
    return list(reversed(out))


# ---------- Übersicht ----------
# ---------- Login ----------
def meta_get(k):
    r = db().execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else None

def meta_set(k, v):
    db().execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (k, v))
    db().commit()

LOGIN = """
<header><h1>Maschinen</h1></header>
<main>
<form class="box" method="post">
  {% if neu %}<p style="margin:0">Leg den ersten Benutzer an. Er ist Admin und kann danach weitere Benutzer anlegen.</p>{% endif %}
  {% if fehler %}<div class="hint rot"><b>{{fehler}}</b></div>{% endif %}
  <label class="f">Name<input name="name" required autofocus autocomplete="username" value="{{name}}"></label>
  <label class="f">Passwort<input type="password" name="pw" required autocomplete="{{ 'new-password' if neu else 'current-password' }}"></label>
  {% if neu %}<label class="f">Passwort wiederholen<input type="password" name="pw2" required autocomplete="new-password"></label>{% endif %}
  <button class="btn">{{ 'Benutzer anlegen' if neu else 'Anmelden' }}</button>
</form>
</main>"""

def darf_loeschen():
    u = g.get("user")
    return bool(u and (u["admin"] or u["loeschen"]))

def darf_drucken():
    u = g.get("user")
    return bool(u and (u["admin"] or (u["drucken"] if "drucken" in u.keys() else 1)))

def darf_vorlagen():
    u = g.get("user")
    return bool(u and (u["admin"] or u["vorlagen"]))

LOESCH_AKTIONEN = {"teil_del", "rep_del", "stunden_del", "wechsel_del", "del", "foto_del", "einsatz_del", "rep_bearb"}
FOTOS = os.path.join(HIER, "fotos")

def fotos_loeschen(where, args):
    """Löscht Foto-Dateien und Einträge, z. B. wenn eine Arbeit gelöscht wird."""
    for f in db().execute("SELECT * FROM foto WHERE " + where, args).fetchall():
        try:
            os.remove(os.path.join(FOTOS, f["datei"]))
        except OSError:
            pass
        db().execute("DELETE FROM foto WHERE id=?", (f["id"],))

def punkte_liste(text):
    return [z.strip() for z in (text or "").splitlines() if z.strip()]

def benutzer_aktuell():
    if not session.get("uid"):
        return None
    u = db().execute("SELECT * FROM benutzer WHERE id=?", (session["uid"],)).fetchone()
    if not u or session.get("sv", 0) != (u["sitzung"] or 0):    # Passwort geändert -> alte Anmeldungen ungültig
        return None
    return u

def anmelden(u):
    session.clear()
    session.permanent = True            # Handy bleibt angemeldet (bis Passwortwechsel oder Abmelden)
    session["uid"], session["name"], session["sv"] = u["id"], u["name"], u["sitzung"] or 0

def sitzungen_beenden(uid):
    """Meldet den Benutzer auf allen Geräten ab (z. B. nach Passwortwechsel)."""
    db().execute("UPDATE benutzer SET sitzung = COALESCE(sitzung,0) + 1 WHERE id=?", (uid,))

def pw_pruefen(pw, pw2):
    if len(pw) < 8:
        return "Bitte mindestens 8 Zeichen."
    if pw != pw2:
        return "Die Passwörter sind nicht gleich."
    return None

def ip_privat(ip):
    try:
        a = ipaddress.ip_address(ip)
        if getattr(a, "ipv4_mapped", None):
            a = a.ipv4_mapped
        return a.is_private or a.is_loopback or a.is_link_local
    except ValueError:
        return False

_BREMSE, _BREMSE_SPERRE = {}, threading.Lock()
def zu_viele(schluessel, max_anzahl, sekunden):
    """Einfache Anfragebremse (gleitendes Fenster, im Speicher)."""
    jetzt = time.monotonic()
    with _BREMSE_SPERRE:
        q = _BREMSE.setdefault(schluessel, deque())
        while q and q[0] < jetzt - sekunden:
            q.popleft()
        if len(q) >= max_anzahl:
            return True
        q.append(jetzt)
        if len(_BREMSE) > 5000:                      # Speicher begrenzen
            for k in [k for k, v in _BREMSE.items() if not v or v[-1] < jetzt - 600]:
                _BREMSE.pop(k, None)
        return False

DATUM_RE = _re.compile(r"\d{4}-\d{2}-\d{2}")
MONAT_RE = _re.compile(r"\d{4}-\d{2}")
ZAHL_FELDER = {"stand", "km", "kd_intervall", "kd_monate", "stand_vorlauf", "mail_port"}
LANGTEXT_FELDER = {"notiz", "teile", "punkte", "mail_an", "beschreibung", "text"}

def eingaben_pruefen(f):
    """Prüft jedes Formular auf dem Server: Längen, Datums- und Zahlenfelder. Gibt Fehlertext oder None."""
    for k in f.keys():
        for v in f.getlist(k):
            if "\x00" in v:
                return "Ungültige Zeichen."
            if len(v) > (5000 if k in LANGTEXT_FELDER else 500):
                return "Eine Eingabe ist zu lang."
            v = v.strip()
            if not v:
                continue
            if k in ("datum", "kd_datum"):
                if not DATUM_RE.fullmatch(v):
                    return "Ungültiges Datum."
                try:
                    datetime.date.fromisoformat(v)
                except ValueError:
                    return "Ungültiges Datum."
            elif k == "tuev":
                if not MONAT_RE.fullmatch(v) or not 1 <= int(v[5:7]) <= 12:
                    return "Ungültiger TÜV-Monat."
            elif k in ZAHL_FELDER:
                if len(v) > 20 or zahl(v) is None:
                    return "Bitte eine Zahl eingeben."
    return None

FEHLER_SEITE = """<header><a class="back" href="/">‹ Zurück</a><h1>{{ titel }}</h1></header>
<main><div class="box"><p>{{ text }}</p><a class="btn" href="/" style="text-align:center;text-decoration:none">Zur Startseite</a></div></main>"""

def fehlerseite(code, titel, text):
    return render_template_string(BASE, body=render_template_string(FEHLER_SEITE, titel=titel, text=text)), code

@app.before_request
def schutz():
    ip = request.remote_addr or "?"
    # 1. Von außerhalb des Heimnetzes nur verschlüsselt (https)
    if not request.is_secure and not ip_privat(ip) and os.environ.get("MASCHINEN_HTTP_ERLAUBT") != "1":
        return fehlerseite(403, "Nur über https", "Von unterwegs geht die App nur verschlüsselt. Bitte das Zertifikat einrichten (Einstellungen → Zertifikat).")
    # 2. Anfragebremse: allgemein und besonders für Formulare
    if zu_viele(("alle", ip), 600, 60) or (request.method == "POST" and zu_viele(("post", ip), 90, 60)):
        return fehlerseite(429, "Zu viele Anfragen", "Bitte kurz warten und dann noch einmal versuchen.")
    if request.method == "POST":
        # 3. Formulare nur von der App selbst annehmen (Schutz vor fremden Seiten, CSRF)
        herkunft = request.headers.get("Origin") or request.headers.get("Referer")
        if herkunft and herkunft != "null":
            from urllib.parse import urlsplit
            if urlsplit(herkunft).netloc != request.host:
                return fehlerseite(403, "Nicht erlaubt", "Diese Anfrage kam nicht von der App selbst.")
        # 4. Eingaben prüfen
        fehler = eingaben_pruefen(request.form)
        if fehler:
            return fehlerseite(400, "Eingabe prüfen", fehler + " Bitte zurückgehen und korrigieren.")

@app.before_request
def anmeldung_pruefen():
    if request.endpoint in ("login", "static", "symbol", "zertifikat", "manifest"):
        return
    g.user = benutzer_aktuell()
    if not g.user:
        session.clear()
        return redirect("/login")
    session["name"] = g.user["name"]

@app.after_request
def sicherheits_kopfzeilen(r):
    """Schutz gegen Einbetten in fremde Seiten, falsch erkannte Dateitypen und Weitergabe von Adressen."""
    r.headers.setdefault("X-Frame-Options", "DENY")
    r.headers.setdefault("X-Content-Type-Options", "nosniff")
    r.headers.setdefault("Referrer-Policy", "same-origin")
    r.headers.setdefault("Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    r.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=(), payment=(), usb=()")
    r.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if request.endpoint not in ("symbol", "manifest", "foto_zeigen", "maschinen_bild"):
        r.headers.setdefault("Cache-Control", "no-store")      # keine Seiten mit Daten im Zwischenspeicher
    if request.is_secure:
        r.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return r

@app.errorhandler(400)
def _f400(e):
    return fehlerseite(400, "Ungültige Anfrage", "Die Anfrage war unvollständig. Bitte noch einmal versuchen.")

@app.errorhandler(403)
def _f403(e):
    return fehlerseite(403, "Nicht erlaubt", "Dafür fehlt dir die Berechtigung.")

@app.errorhandler(404)
def _f404(e):
    return fehlerseite(404, "Nicht gefunden", "Diese Seite gibt es nicht (mehr).")

@app.errorhandler(413)
def _f413(e):
    return fehlerseite(413, "Zu groß", "Die Datei ist zu groß (höchstens 15 MB).")

@app.errorhandler(500)
def _f500(e):
    return fehlerseite(500, "Fehler", "Da ist etwas schiefgegangen. Bitte noch einmal versuchen.")

# ---------- App-Symbol für den Homescreen (Traktor auf Grün) ----------
import base64
# Deine Symbole (Logo für den Homescreen + Bilder in der App)
BILDER = {
    'logo': base64.b64decode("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"),
    'traktor': base64.b64decode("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"),
    'transporter': base64.b64decode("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"),
    'caddy': base64.b64decode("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"),
    'anhaenger': base64.b64decode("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"),
    'ernte': base64.b64decode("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"),
    'bagger': base64.b64decode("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"),
    'mobilbagger': base64.b64decode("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"),
    'radlader': base64.b64decode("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"),
    'auto': base64.b64decode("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"),
    'gelaende': base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAMAAABlApw1AAADAFBMVEUhKzAAAAAwNTlkemYdJis6Q0VNVlZERjlFSUs3PEFngWkYHSRkaWp1fnaPl5dbY2RSZleFiYk5QTpVqlVje2VjfGWWp6djfGV8goOkpaRjfGVjfGUQFRxZXmFVVVVjfWZacV7X2NQA/wA/fz8/f39nh2r///+ztrVedmEHCxPLy8dceW16foBmmWagoZ3g4dsA//9Vf1VYdJRmZmZ/fwBngGf//wAtTXRhYV+RoJ+bn6Dp6uc0UXdAKS5OPD9JUD59kZCDgn6dsK+gn52+wLy+wcDf4NoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAACF36inAAABAHRSTlP/AP/8/////////v//Cv//////A1GO/87//64w//8Dbf//AQQEEgH/////Ef8F//8BDP8FAlsB/////////////////////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAUUnylQAAFjFJREFUeNrdXQd7GzmSBdEABLATmwoMIk1ZMiXLY89tmr2Z3ct3u///J11VITSa7EBRkk0O/NlKlPkeKhequ9nojVb+kN/TJ9/y26vN9XI5S6I1Wy6vN1e3+Td6yT28+K3el73Ff3L/4RN93N4CcgQ+Ho+TnWW/NQMet1t68acP96dB4PHyA364vbqetSJv4TG7vrrF3/lw+fijCdwT+hzB72Dv/2qMJHLicP8DCeSXqDe/LGN8+NndZKKUlHI65bCmU/hUqcnkzv04cFr+gtp0mf8gApe09xH6MUJXknPGRMtijHOpkMY44kByuPz+BB4fUO+vA/px8hmxMwe1fdkfIovPngT8/jXaw8PjdyWAurPdzAKKZKKmvA/6Lg0+VZP6t2eb7dGaxI6En29mbvMBPe08e9EiSXgO4/Fskx9JgR3heKzu1OjFS9EHSUQcSJOOcEnsCNMN8JM7dSz6moO6S2IK70wAvP42wJ9I9hr0QZdADJ7Clt7i3Qg8Xo7+vAnw+evRew48UNj8efSy8Mxepj1XMwdfvRl8R0E5CrOrl+nR4QTyfJQvk/eA36SQLHN8rzcnALvitWfy5vAbigR69AIhsIOtN18S/PFEvgd8S0FO7HuAED68KQGQ6JXbfsXeCT5RYMoJ4Yre9K0IPIzy66A97F1X0KPrfPTwVgQeRrfW+Xx+N+1p6NFn645uD2IwTOAxd+ozfvftD0IYOzXKH19PADTRqc932P4gBKdGBxgCG/Sef7Te5zttf8MSxss/DvpTNmi+M6s+7DviR3dk1Wg2aMpsQH+c+arvCp8oKG/K+fEEAL+N7tPvjh8YTO17DzBgvfivbNbPfwB+NARbKVz1MmDD+Cc/Bn8d1HoZsGH87AfhJ1MeZMAG8IP7+aHLZnc9DFh3+mDxix9LQFgG3WkF68qeTwN/xODDSwjko59OBH9g8FOHFrUSuM9/ovg1YSexJhTRfsrvDybwMFqeEH7HYNluBqxVgSj/vOPiNPDbiAa5aX4YgcvRFWndqeBHBmSRV22pKetMgOTJ4AcGsjMtYvsHdls04LE6IfyYmyKm2Xb/YHCPwCdrAJOTwo/O1JrBpyECzgDu2Mmtu3Yz2CGQ3+fJaRlw05ATANhL4JIiwFiK05OAkGOKBpd9BJwCTU4QvzeDXSVizQb0lvpX/DQJcOp4bZuta7avQIk8SfwuGuwqEWvk0CesQLESfeggkH+bnaYHanqi2be8ncDlaHN6IbgtIG9iJaoJPD7mySnl0N2ZdZI/PrYQuLQ5hBSnjN/a8XUkArYTgyfitCUgJjvxmO0IgJ86Ab4jAhaqgLy1ifvmp6l7Q0RHNX3zUBmwAQG8ZhRiHyq3y3Bj8C9XLxf4rggcgb90COD4pqBHC1CNxKXhDy7EjgtfoUp2tAj+0iDwiWLAngCO5qON1gTWIvVSSBsSEcKU8sUitiLY+NIm2ECbCzpGfQgn5wEmbL1SZZklydf5vKqqwq6bopjDiJrUHKel0ojGICPniBoq9MlmQbybgBiWhpuIMzChmCVfLdQsubGAAfp8bk8ssiyZ3xT21NxIXfytmGdrbcftUPGGRG9FcOVEwJwPwkK+LwYMw0eNTmCPA9YsWyultNZW963644J91xKga5ANkk2q4mZxU1RAQxvAz43qDacogvHM+SEWtXLlvgtq7m43G1CVkjAjYsn7FxiG5mTkRtMiGnPQqwWw0DxNZdbnnmyTxbV7mW0log+9a5umcniHFJP2N3id8En7UqWU3NPEDSdpAI010SiqBPxW7zvekSd9qFUIe9Etaah1FQeEHIAraWfxk0DBO8u9pUD38fUyuCp6mbTiKJMq0Tz72n2wTkkp9Ks9gQ4TdhKAf4YJaGW8ogMEUPAaefhBWPBqimX251aLpAx0DfotVc6rdZcexWbMyASWvSY8HPIBUVmWaJJr/ChlbQYRfq9CgJkTSIUCYBjh8JUkAFlrILxK9JnxkowACPyVgkBPK2WQAKQEZVJWBfgeh18GJYp8kCUBP8IAoKwPUgoGYHWtcto5LnQFPQSwxQKh4K9EoFOD2IEmLODdknL+dGPXnCA7QB44fTREgFsCfiHHYN+ojNy5J5V1ZjaRDrFhDRpeypRZ6eBD4FKc5u1xAl8rrRvqQ9S6CViJOS3SRrBBHWIujXhFM05A3MnKJOB3BEpnFUrR3uvahqUygYC2BJzTBduvVc4adb8OIYHLfg06RACAdl1Y/L8hAeMkoILum7Dj5ITAQoMEwKYjO48ISG4G04lLIGD76cfX8jDwaWCzawEU2ljA1pyd6SrvdQyFAUcAbF/GBCQS0MMEqLqnbjuo0OPsdc0UheY2r/EXfscnuvafREBTIcPhIzghRwDsIdgAQGe6Tp6M4f0Nlhk0J5irJY8eqGkIgPDPg8rIHQI2SBsFIvIESiQgawtnskFA9A/jAHgggCbwmQ8VWKLbh+rECeC3DgKyQUCq2iSAgGZIwEXxBgGw4u5txU4vGAESuO50ogdJhYJwUQugSAgNqYwJLhQrSuchYxvOQALMe1mIGoZRBAiZ4UBODSev7A9YChxvAsJok5Xz/6nxOwLkRbV0u6lddIXNxkTCIEFNWw6eEzfb7iroDPd50RABMAIoCv7ARtsDzlRF58ULEMRUAgIoIBH+L0sg4zZjqLMg7Vw+RjaJNsxlgmnzPEOvykAgnNkCAT7qOrFgplsJbFGwBS90e3RHWkAGBOESwxIVUqDdUCvelDxqTDAua5dPumHwai3oLGDxViQ1AZ9+y7ogYj1GYDvVt0BgMx4+lOxIhsoM3xtMMaMcDpK6jC4uqKsB9JuNdA6LAas1GJ9puxlFYAeYaiN2AAFb1WyAwPWxiRA4UNhKhaZHyb0hvHEp5gvIqBqDekUh5lBJot1SFhck0CAwaMUMM7njbFjIEvfTZb+2ekcd9t+xi1O5E7606Rv35YzRGHx5RIDHxcSgFS9HjE5ljszkovTdazl0R1yQiig0GViFD9U0NxkI0f+P0BzwFT++RvN+K559Y/mxNizEKmUOtS0Mg9y93jgn6itHn85FeoFZaZZR2SDJcfEEnRh3jqivv2KtOGdHOCHXwXKA0LlrF1V9eC3X+H1SE1fhZklmfwxtE45NJF8/Yz4KNuTZrUsdogYp5ZAbYlcvnIyANiB4m6RaPNHCTg7oR+mbblmGPLSFhg1F6y6L324Wi4JIoAYJxiM7NyaYObZYbOnmQ0hPOoDTE1ds84JcGjdeUydtsVhAF8p2OW+gy4n9TwRvJUC4sTuHzVD8C/8iPbrWGDHjVZTxMjuti8hrDWTUG3aAF/XNZDCwarGoLLSvxYIaiOPxvEKgvvOZuLailwjuOTZ+SHIGvRUh1LaB4RYaQvRVVobYV/L+svKaYT3c70UFr6pFBZuWIc4srNJ9xEYutkT9teaZwq+wQ0KXdqeCHKl9NVqGb4FxHrXyGq27usIxfW5IYV3MloPVDF98LIoF13Zf0D53VrmGP5VVIOyGLL4sFn9XKwSOgQuFAX1e9LBpyj16E2NuEuCRDvUSgL1fstlASwjyzSzDLn7PojdE+05TLBAqEEIJzofUyLacyb+CNJjxLjba/z0CsTB6OhNY2M9Yby4qqOuGzg/rWGPa8VMumWJ6QBZMYQHQo3eKfwNPPpjcVxjjmqqRW+L+m5CmDOSjvQTE+AnczeIJtrFatK+fF1WW6Op/i3glOlNyr6/LOprtjByTcadpJKE6FKiDCHQVxMImBNhiaiQz5DQmzoQVhs+kcosILAqUwZp+7KKDNRA0bExC41CF1Q2VAbRw5wWL29sDZXE/AalSSki0u1UEKHm6QkXHj6vV8/Pz6nllJHyHC/xGCkqCG18kHLwkoF6vnc2HyAptByN41IJnPO5g0Tfqz8H2DiHQ2RZVGbiNZI4HcWadzF1MUhmcoyQFff61UhhsCEIKETpD1wP1CuO+pSjDqWp7PrjjUSm3puKIupJ6qKQZIJCsmCpAAvHRr2Z8nSZBpeAvpZHw578zVVSg0UxVAXDqj1djuE0DNu6vzym4hkY3at1a81cTgIQzQQIWBGmQedbZs1k/kwo9P0NXhAgwllVgIV8g3RdAINpX65zIDshYW03ZeF7wcV7cKHtcK+UrCXwVrHzKKJwol9lk7LlMniGRTnCPwL1qn8wnFeREIK+aAFOYMc1tJhqKmcj915VN9D1It8oVmlsqpDmIQLcXqkCv/77AmpUSAnJCnJU3KrUJKGyrdAQ4gz5DVlUxAVM9/eNJRXeLMdrDrXnwRnwBNYOGoyECcFVoqdlrvNC6WklZfKTKDrwMOprVSvFUJJlM7ZegQoa0W/H5x8XTx4I23hEAkoWiCO2WaI/o9mSMtkcjgcz+CupQdz4dEZDdEljpBHuvlI/RlpeQIAJ0xZgXuaQKEBIItnha/F8Gn6clEWASwkDGWQ0fvGwU0Rzm9Ro6YO40Ad4Lexs6JXvD1EP/u3hFJF5XqabSiqVU/1HaD8kCjji4LHRu7UxV2E7JwFyUJ8BImzXiCAxS4VFT4rymACFlFKUxdylt1Yy/YP6DDRDoS+ZWSbVSxSIBnV1nisYAGIYx6CSkVp1gkaczJR1UIGTwfTGBev+JQGpsEbqTV0UEsNEhqIbmSGDglGbWl04LVmQpbAggl8XPmPjQWvzspjeozEqoc2J05otKoLFKsGOHBOAmCA64Z9B+9s1qAcBBvhE2s6Dd6j/uXvYVNIJDHQuFrAntGX+ciw7xV5fpgAJgGj13WdACvtJPmhEmnbmurZUdLtZlxUGD1gr7i3oKJESqq0qJ3oKmr6Sk1kOWKLtr7aVmClGu7n4q0OqyesocW7W2Qdp2XUgOojMtdZMTqtQoABvzGSqc6C0p+4p62IAEG4Gch0Rrf3gFmlJJI5mGSQcSn8FGdEq/5jtcyKCNAKs7i+CPMDfFtIpPpeA9pxy2qO9tq2RFQp0o7IPwf/vTF+yjLEj/Ud0NceRyVzYrfDWmDJI0iIfOIyp1GwEWEYDaCX7jQus1mJ5PE/vaKj2NLeFUHsM80PjXP31sLi1sAcJoTkuGgoHqgIzqsrD/3PuVPgJ2DlBS6zcFgUkkwER/Y2uotRiCDyMCX8ICAjjwILGf2WjnalfCgAZRmge54IXFaP1KKwHmrExiqgK7AEc1MPekOeNDrcVDmruUzKRA4F9w/TNIwP9wt0amTB7PU0l/+JT8LNkybxKIawKK6mACQBoIQBcH+jhTPjC3Bc3dQ9rrbnbSrKkJBM4S+4pfvsjUE2jMU3pPCThS64AYT6psDq+7ABGIsKtxJh2a6xyPybjTwL4DDt9eP+SAw22WSF38pfYJo5vL2bfd0VOfS3MIg3qqUQrgDBgQcQR2gUdqZNY4boAliBE9E0PRAccBR0wtFSH5UZF662shACGVLOCCQwHHMq1W6FZ4KvYMgLp3UENmX3HkEQ33ogIXJkwiDzliOqS/3qWKPQQ0OXD6gK0ROnXHsyMhGshTGyxxzBQyExx6xFeAFYE3OvCQr+eYVWCtIkjLdVtdbsucNgLY1wJ1IbvFozQslDEzg6gn/CwybXpSUejLqGBD36XRe2vs6OChNx8+Zu076BYKMiEVpih56KLV0ZPZT9IWmwFa6EI55gJ4Arjic6qu0Q1p6HFUhdt0ZaFPlB/fxQRXK/JgYvCgu2/UABFkie7ugxAlcN4lSxsZlNcrymmyv/EUCWDRT+0BplHXkzWNzVHrF3vCjFpOwqZO4MKGCPhRg4OGPVgqast1c5iNqcVM1xcM6MT3QpmbEl1TmgwcrATQ0fvWL257uEtpaL5oa0Oqh0A07HHAuA1mkeRHmyOxdVonMfpSkZVllQoWrsEHQVBKaZCAsflXZglIu+1+yL05KUwuABMtrboDWT1uMzjwhPkvpZEdGTedYNCZlz0q8jWUcAaui0piAAA2maJAYGfUW6Zp/decymKeqekBA0/DI2fc1adp8w1FGMlMRd9FHHb8Z03HXTYQdA8CC/+G02ySmqzvCpV65Gxo6E+4OGm7Co6IiLQoiCJOJ4T3sLDnK2gHwZATnuyRDexdCCT2RfDrhNpgQgwP/Q2NXQYC+FaN+pwIuetKYkt3FuMlgNmDkaj9Eg2WT9tz0bhMsiMASnfG0HjscmjwVbBwHUzKAgNGQZRZGh2zLQBjShkoTsbaigD+p4v2NbU3qQ5KpAk/ZrJiaPB1cPTYJWwkAk4qkMbb3K7L1K4mny6pQkS3riSAvOhdgTtHSV1MgRkfGj0eGv62uUQwV0740l3TDT5VOLn7ISyJ2agk16JQh/oJcIoyLn903xoa/j5Ih3hDuYVNwxo3C+Vh5+BNa/eFQ4owF5Wu4KQEQi+b9hO4mNpWKr4p7n77DaGb4/dDOmQVgtldD26mpmL3HFQ4whb6MKjN88RoOFYwGLrYxfDyt2znXYP/uxdAdF6CsnMFlnAu1FmA8KGK7+9qXHPpxGQGivmEavuLQxg4ibMDL0HpvAiozpnDpEoQAIWbabci+GMn9D1qvQIVSyDLZ20E1M7ms8GLdnYvAuq6DMtnEiGeeAaAf2AT66BKJ640qdWlQeo/632vkYsXXIbVdyEc7nNI25g7ahWDmhAMClBd2JMLbJi0CmACIginOAdeFN28EK7HjIUANSEld9cIUjA4QI+jYtSG1V/VbhRzIdnaLGXf07qGFM6fHnYpYsfFoPjiiyNXyM+5Y0BpxI6lB30PHuGAK4/aLgbtvBz3eAIXocyMuj6N3e+Yqxq6qrX9ctzOC6IFa/eTHUs1GIgGgYCfe4XvHdDuJNB6QXTPPQF6/f0+ARWrSJ2pIpHI07zoEoVDLknvvClA8/J4v59dAQDwq4Ya8diZuY3vnq1ir7gpwKG3ZdhhssMGntUyUR2pARPiDW6b3HlbhpffGKP1fgVTl9bvFCwBu3i/G2O89tYkonsx9j1uTXL+N4c5+9vznP8Nks7/FlVnf5Ow879N29nfKO/8b1V4/jeLPPvbdZ7/DVPP/5a1Z3/T4PO/bfP53zj7/G9dfv43jz/72/ef/wMUzv8RFuf/EJHzf4zL+T9I5/wfZXT+D5M6/8d5nf8D1c7/kXbn/1DB83+s4/k/WPN38GjT83+47Pk/3vd38IDl83/E9fk/ZPx38Jh3suXR9jpQkOz1HPDu5gH+9XZ0sPUeR4DEexso3KEmiVc9joCruwD/9mXacxyB0X1MYQxiOJYDoofNH8fw70fvTwD8EVDIN7NxxOHFukSX0AT049kG/M5lfgSYYwhYCtvNzGsScIBrFQ6dKsDX8ama1L8922yPhH8sAXBImKigJgUUnydK8v7BPeEvXpp8Duit7oweHo8EciwBa86j/GoZOCCmuwndCIy1z3zgHVMmd0kSfmGcLK/y0RGm+yYErCaNtr9EHCy4O5gawtu9+hliun/qZHKX1Ngt+l+2o6N15y0IoEv6QHK4BnuIWFh8PV+B3l/T3n84wvG8JQEKzxR6bpHELov9RS8A8LcUFi8fX/32rydAB4P28HB7u7lezpJWHvZbs+X15nZrj0M/3L/Fe78JAbKHB3cA8S2/vQIeRCSs2RKQX93m39wBykP+Vu/7/12KpynBWmKyAAAAAElFTkSuQmCC"),
    'unimog': base64.b64decode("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"),
    'lkw': base64.b64decode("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"),
    'traktor_gross': base64.b64decode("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"),
    'traktor_schmal': base64.b64decode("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"),
    'quad': base64.b64decode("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"),
    'stapler': base64.b64decode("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"),
    'traktor_klein': base64.b64decode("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"),
    'sattelzug': base64.b64decode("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"),
    'anbau': base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAMAAABlApw1AAADAFBMVEUhKy8AAABiemQ0QzYsODMcKSt3mmxFV0w3VTtaeFVog2hOZlE7VkI5SURkg1p1fnZifVpVqlVje2VjfGVjfGVBTUljfGVjfGUdNCcUJxxVVVVegVZjfWaDond8oHNedmIA/wA/fz+vmEg/f39nh2r///+SllNKVjOCnHCKpYisxqu5lDq2izVLSilURRVceW1mmWaDm4envK1paDdrUxqMiEuYtJRWZjoA//9Vf1VlakRmZmZ/fwBngGeDfEutjEO30rX//wA9YENlXi57lF2TdjMaMh5PPhhoSxN2dj17koKDhWKcsqXAjDLDlTowOx41P0A8YD1ZbWJfg2FgTid0joCIaSu5ok6808AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB7Xw7KAAABAHRSTlP/APz//////////v////8K/wNRjs7/rjD//wP/bf///wEE/wQSAf///////////xEF/////////wEM/wUCW////wH//////////////////////////////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA3UC8kAAAFPJJREFUeNrdXQdj2ziyhkhQJAg2y5Is27JlJ3JsZ+NsnHq3d1tu912/1+v//yVvCgiSklisEkuL3bjb+j5MwcxgAIrelkZ6nV7RB+/Sk8H0eDweOqUxHI+Pp4OT9B39yBX88LZeV2zjj1ydvaT38xNAjsDDMHQWBn9pCDxO5vTDL8+u9oPAzdEZvjsZHA9XIl/BY3g8OMHfOTu6eW4CV4Q+RfAL2Js/C5FEShyunpFAeoR68/24jA8/Ulr7fhzHrithuC586PtaK/Nty2n8PWrTUfpMBI5o7kvoQ4Tux1IK4a0YQkgZ+0gjLHEgORx9fQI316j3xxZ96MwQuzBQVw/+JrKY5STg94/RHq5vvioB1J35dGhRONp3ZRP0RRrS9XXx28PpfG1NEmvCT6dDM/mAnmZePGmQJHIOYTicpmtSEGs4HtadAr33VPRWEiUOpElruCSxhula+I7y10VfcPCVU6awYwLg9ecWvo7FJuitLoEYcgpzeomdEbg56v1uauHLzdHnHKSlMP1d72nLs3ia9gyGBr6/NfiGgm8oDAdP06PuBNK0l46dXcCvUnDGKb7W1gnArOTao7cOv6JIoEdPEILobL3pmOCHOt4FfKYQa34NEMLZVgmARAdm+n2xI/hEQfhGCAN60W0RuO6lx1Z7xE6H1aPjtHe9LQLXvRN2PrOdaU9Fj2bsjk46MWgncJMa9Ql3Pv1WCKFRo/RmcwKgiUZ9vsL0WyEYNepgCKLVe/6Wvc9Xmv6KJYTj37b6U9FqvkNWH/EV8aM7YjUatpqyaNEfY77+V4VPFPzclNP1CQB+Xt3dr44fGLj82i0MRCP+AUf98hnwoyFwpjBoZCDa8evnwV8sao0MRDt+8Uz4yZRbGYgW/OB+nnVwdNfAQNSHD4zfe14CHjOoDytEXfS8H/hLDM6eQiDtfbsn+C2Db2u0aCWBq/RbWr+02IuhaUX7Nr3qTOC6N94j/IbBeLUZiJUKRPGnkt5+4OcVDWLTtBuBo96AtG5f8CMDssjBqtBU1AZA8d7gBwZxbVgkljfs5mjAob9H+DE2RUzD+fLG4BKBl2wAeq/wozNlM3jZRsAYgBJ7N9RqM1ggkF6lzn4ZcNWQHQDYSOCIVoAw9vZPAl4c0mpw1ETAKJDeQ/y5GSwqkagWoOdUv5L7SUBSxWteLV2LZQVy4r3Eb1aDRSUSlRh6jxWorERnNQTSd8P99EBVTzR8l64mcNSb7t8SvGpBnpaVqCBwc5M6+xRD10fWTnpzs4LAEccQsbfP+NmOj0siEAtr8PNZcLmtpcWOy+uxWBDAs1nwQmdOox2XRSBsFpA+TxG3iv309LSFAhd9U5sZiGcXAIJl0BMXB+zhNjVgLIrAEPj9cwnAzDx2pmmHQgUdIfwGBkYEv68QeElrwDMIgPQG+p/iKNKz0FFKhaGeAKFaBiyCaZ7aWBt4JhfE7VvQHhiB9kRhqJCC+pPX0AxgHFFFhV5yFNQkgB3t8CEBAh8E+AYYJJkKNQilxRENjAiE8UGYyDcIwPN2Q4AFQPiBQOAGMP1JoiCekaJRBOHQ+CFRKuXGz0MgzuHjW5JBmEBRrV4duMhiyr2CS4noQ9UudyqqkyDtl0EAEU69S/MPDHQ/AQahf9o0Y4o86XWhQliL3l0YurjEekzBsIpdMwIeIIIsc8ATeaJOiygohXp1TqCDCW+MP6dh5WGb/hh85PsBU1D9TGWIpl5ty2YsyATG4c58aGX2K5Ak9iJLWACiINLYwmtk0AcRKCc69Zo9KeSWZ0zgD7QI7KqUUumdXmAgqSvc96MIWsOdUBF+V+Fi4IARtJRYYCn4AxHYrQatbgLHfyPfZ/Q0fN8JQRTAQHcgUOiQ2LEGlQhgK775XLoGfWmAHkUuUcD1GMIyr5MOCRNG7KwYB26GG8MhYIAzBcBByhJsDRJAL8rCCPA/0iEi0K5DSOBotz7o1IXzGrBb6PrxKIb/eeoj+h8/wEMSeE7CNWIAI/BDpdsIyLxKJ0w9fVe5vHcKm4xhP/Rh+n04y1GaeZx7F7xogDyAQYRfRAmACHSzDXB2T9V2UKGb4Q5XMW8yU7AwgRbFrpllHLR64RIQaBzw+vAxEGARgBk78alo6nGgtWwIxQlhcsldNdRg04xS+k8TqyW+PyKV+VfXvdVw2kYr1e/f9ZERmQGuBgiohYBrMksggCYwk2JnBMApavRAoD4xTT58/PDw9vYLfgPinv5F/+KirzAfgG9TYA1q12aTWOkFI0ACx7t0ohOYYJVp0JeY7JZ05+HLhw8/vPr04YtK+v3+5SW+yUVAiYGPTkW21klx51X8BlOBHZgA5lSTiTfBFEvpXP8j1Pvvkl9++fQCxqu7u7t+PjQ4I3ROFJzOZuh426qMkBT8RvTm295TtaEbxvTSEGD8wOPB/e7vt28//vjim29evHrV768moJ1JSwLCScEcvNDJTirSVCbx5KmbE9BEwH14uP37h7dI4A0SKASARkBi4tQGvEozJq5UnwCB6dZzGY+EMKEylZ8RAV61QH1uH7IMLPjjm2/e/AvqkMV/mROI2Iy1N2lpFVNUnBBbt2GPyzpQYpu45CSRgK9zArc//PL24e1f3nzzzyiCMgFpJEAhaeTINhGwFQuM5Day4SLR8mzqAlMP6BUE+YaAwR8Etx+y2z8//Pnjizd1BCJOjmEplq17BRDPCdqVWduGjb1a+BPBhapIYwTkhFkuAQgeENnt7XfZ7cN/vf2fF2+WVGhSkgCacZsbimm3RqQb2XAlzody2ilW2Xyc+jDLEiwvWAIsgIfvfgAN+vjjmzfkhf6pjgAE1a7XwYpTsYkT8srBPtWWscKJU5/BgAIPDFzHcgJoAh9++Pj2L38EH2QJXBKBkAlEWpvMUunTSQc3JAYbdEaUUhUPbZYUB6FniRlY40nIBECDbjMNBD59fPvHH0v4CX2C4QYuxZGaMQFYjdsWY+yeGIjpBrG00RucerDZGao9o04wyEmgSAjAIFrIwAvBUqDu7/pfbv/6AeafFOhTwujD/zRrBRLQYS6Cmd9CAN3QVGzgRc2ehDcxioP4zxUR0JDaZpBYgSgg1AwVSAAJXFzcJX+lKOKFWcXISjRmwoaAH/bx0yCCGZGNKwH7UYH58LpelPyl9Bl9glYLBM65wOxinTM0GqINAQg7Ly5evXrxv0DgExsILBWBO8HKkEtJDUSixADianCOsqVBPxyL8dOzGawrkN6Yc80ZpizK2Ow5EYDioMYaVZ8paLJhdQEf3gEBGJ8SXqJ9zmswtaGQG1OcsK+wShrMdHNijznNWAyfktAbjz+BMNMsVU6WIHhEz6ZLnwDsiz5V2aoEkAG8gZ/CXyL0dG0Aby5NmAp4YZCL8l1/Jk8bGFBiPxSdY1EGnxstLFW4IcRuPkNlOM89T0gg+/0Ei1T9MoG7Pn2daOpbAD+ZEH5jAJjSQCSEWzX3/3h/r10n8hrOinM82p2A4BiHph7uJkCHqRQrgkrMm/OkFB9fJCQDYwM+eyEUVEYuh+YeJj3woYjiRIYBZgzR/evX7//x+t73Z40qVBBwuxIA8LjQks2qhZEkZfTEAGuFYSEBDU4WfhOcDuk95/T8y6ETsBpFuN797fV7GH/zXcyMvea0uBsBM/meXWjNrJ+bfwtzXyQpLIIwJ6AsejJbn+Fn8CcxHQD9wWACfvD9+/vHR9iv1LOJ7EKgLZIwu7hUQ8YgAXX4HN0Nu5xz0vtVIwFnUiLglNGbuc94AaHqyn+gKcDP6MfHkFyzChugcSzRgYCZfLjOAi9iyEiHETajV0nSrx+wqipLIHDdAj0vFzw41sABMoAVQ/fxq/BGoXJ4mxDwcgJgXbhcsr80VmscZsO4CANCg3U40vogn3v0WSX0vrbxXqRc9YgBBrwGenhvMwLkNyewExpFlKxqVJtzxp/kkWQNelIe0PQgYHARe3le8og55Au+QR9hqTEyltLnDWP0TvVZQYmA67VshEYAIop4G5Glf9489cYEAKs29R6qCEXofmkTjyNoTbrDewQureq48qFYYG2hKNyFSGszL0Tqz+Dz0aw5VigJyykg7x5hSUVhL0GOPlOahx8Zu3D69/f3GN4lGX0XxOGLBhVyuyxkNP8V+GgKpB4VtEuTn1uJowLcECAC2jHxHWk+oye9xyppCAXSkGIqMgwsr8Ru7G26EpP7KRjghlyEDBomn3IC9LFs6jNtip4QM8yq6PPJ9xk9L+u81OGekz+StK/WTKAlmMP5L0sA0WNHQN3cJ5TMZJzVmBHgtgCagAzCQnM0p7+RmXuy2iyDRRJ1h/cRRtITQrQEc83hNPnPBQ3CTyN1Was3idYkhCxnEEB4E6MhoJ1q7Zfg49yTOTP8zDHpM8H3Y+EJT7SE080JjccOdIEBfqGqO0AnOc9nXAdghkme0lPkFtPmTGT2Mwz6W4j87/u5y8zwshzMhZHAyBJoTWiaU8oFAlHxTi15TBvVQQynwhw9OKwwoIvC0GHGtGCZ5QySmwsLP+P0gLdAJKtQl9JcS1JfJsD7uZZF4UmXIlPkl2Xn1ts6aKkxmnIckd0Gt6A69/d3lIca9FEEe5iu0f0YBTCSXoekvrmsUpWAsWci4eoc/VJgrQJasktrRfj4CNt4kaa72+B7CaU8lMVBMAeq46Khxz4QgJ1MQA4q1H7vFZdVmgtbVQkEhkDEnT258dm8xsSXits2NEXSkAV/fv/6/f898iYebEXOCD2JDV2+g2uBRPijEawYoxESgH2otmPMeWErbSEgo9L0E/yfg+BnAniuaobpO8H0vH/x+TWOnx5J74H24/2FUTqzYtEaAROPwF3cRx5JKdpPYeelxebibokANTGYiIjflie9OtzcUNT9T4T/8+cQExjlawoieMGiYId2DqjnA+aedF/KTu1heXG3ubxeCSSAQMWlltUmMVkCRKohpgFIAQPY8Cdg8BmdJbYQUPhsckiKFshkR4YAGPGo+41veXm9eYOjFMkZ+9Whzv2pLkkgM3mCsdyEq2sAmuHTYkXVL4qPMlUsWOjywYJRdWJqF5XdDvHbDY7GLSbIJOPc8zAJzZW/iggyBl9JzUz3jy5/xYR3kOxG2GkAjr4ggG5H2txbdDsZR1tMjW6Iujoj9kD5vEe5ggeq8KCLAfYl/Kf+HQnccZHIrLZYtMLSidnzJnePXSwY63kme/W6H0fBTb7mbdYiGDJvK2F1omxafHm5GJbCV1TwheGfc2RNm00u+fsRzfmI3o+klJXOug4c7DZr40Y3/l1pl6+fdVQNJ4K8onK5OrYG8Oe4Xp1jjoJlvNzhSNR5sF1pVH+NvmC70d3YaoCVPe7Lo5S+ryrxHBCA3Lw69xUCFOMl5+CY+CpS3y1CBVSdmMJsz1unrda2GjQ2e7BQoZjAMbTWdvZNe1tzTozrFVcfSPOxcMV+U+KyhSoUS6+z0tQ2ezS025BDgDeRZq9ObhRjXrMsQ7RwcVmLPuH8yjGVEz+XAOgMuc241Bv6VAJFu01zwxOVVaSn73VgbBh6qZiAMYYaColJsMJwhuWqKO9zsuFyXF1wn0zANjy1tpyBECb+f2NDYSWlsXG1XrZhk9tgfoiqYzKsCoGihdRbr7O8aDlrafoz25CTiRuZpkIbV9uVIbws+89SaqZNa1+VQCyNdS10hz/1UKJp+mtvu5RcykcLcMvZTeFT1XJyk2EdOogqE08+1JVbuKqx3HbZ2vgKnZ9MwaIPqmkyfpIU6Cmww60712SGkITl3XJxvJ2LJiuNr22tx0AgZhHkKYHJLku5GhZaeO4dU5YKrNcvJBBLsZ3blqqtx63N3xCR4mYQ3uG9UKIo0zDBTubovLeS0pSCgGvcjrel8/W2+btdh6SfK5G7UGOxlsBFc9IdLsRhBo/LVkwOH3sV89MDntyiBnU6AAHtztQsOcFNRXepTGQI8LZvUGj8CCaeFlzfFQY9hfreNjWo0xEUjOiwnIBqhHu5JrepMIHKeaE6uepL38/LC/YIxDZ0aPEIStshIJo78IAVClUjplNgVZONiQC2q3veugFP10NA7cewzHELUiRc1Bb9EOy+nLrLEijFalvEv3wMq+0gnMk08MQjccDuNvKpQbGsud4SAbni2M+2LjeoHoTrdhSxoEAcckViAUTytKpCmGWZcz5NY0MT7nYY1LPBIkZFyMG1TjXiLQqQiYgLAiM+qcEIZdfxlNslFg6Dth3H9copZm4MLAbzmArQ9rik+qtGvkm8IZXVx3HbDkQvvAC4pMitfO56JvDhsMPNDzg0jrVYrD4Q3XQkvTqNFnKuSDj9sTkf4MflqV5vtHCoOZLecCmAVYBcYVz6hA8l0XvDhLKsDdG3U6i7FKBWBMtTWkgi5oe1gL3ip//G7nUbFFj/VhGovZah9mKMJQLWIkvaU/7yFscKBvUXY9RdTbIEzKAlXRIV9KxacmvYV+Gvv5qk9nKYGkdooMqySrlbRr/CBBouh6m/nqfGzbmLOiPX1v+ujrTxep7mC5Lq3fX2PE7rKtByQVKXK6rk7scGV1Q96ZKwr4i78yVhG13Ttn28a1zTdvAX5R3+VYWHf1nkwV/XefgXph7+lbUHf2nw4V/bfPgXZx/+1eWHf3n8wV/ff/gPUDj8R1gc/kNEDv8xLof/IJ3Df5TR4T9M6vAf53X4D1Q7/EfaHf5DBQ//sY6H/2DNX8GjTQ//4bKH/3jfX8EDlg//EdeH/5DxX8Fj3smWe/NjSyHewn3g8BdiC/943utsvesRIPGeWArKlxv1YWELkq8s/JOnac96BHpXZQpwDi9elwMddtf2DxH8q97uCYA/AgrpdBiWODy9fR76+gv04XAKfucoXQPMOgSYwnw6zDUJz0NSY6vX/cJ4Xxe/PZzO14S/LgFwSBiooCZZFDNtO0Sb7wDHO0JmFj3rTu/6Zk0g6xJgc+6lg7Hl4PBJn9hezrzivmnArhzH/kLojAdpbw3T3QoB1qTe/PsSBwZHZ2Zi095Ip7nxOLdWToGd0X8/762tO9sggC7pjORwPKRre0qj+TPQ+2Oa+7M1HM82CdDyTEvPCZJYZLE86AcA/Akti0c3G7/85gRoY5A3D+cn0+Px0FnJg780HB9PT+a8HXp2tY3X3goBsodrswHxLj0ZAA8iYsdwDMgHJ+k7s4FynW7rdf8f2RbXFZsQRPcAAAAASUVORK5CYII="),
    'entlauber': base64.b64decode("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"),
    'kreiselegge': base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAMAAABlApw1AAADAFBMVEUhKi4AAAAeKCxkemWsNS4yNjVyaVSNKydxJyRQSTtVVEiSNS56cVuIe2NLSkZngWnGPDJxNS9RGxqDdlvMRDdoWkpQJyVKODGuRDl3fXfPV0mxVkw7RENtIh3RZVZVZ1WmLSmRQzkvGhpiemSOgWg6PUGuSkNnaGdiemRiemRSIR2SSUNXUD5heGJVVVVVqlUYHSIA/wBiemTneWlddWAYGhuRVUzRdWlrVzJyRTdmHRvjaFWyamU/fz/IqE1aeVqUdzWzY1ovIxw4QjxySESshjeGajLNTEHqhHOylkp5YzG2dW7Jl5Nadmb///8pHSFacV3VtFFdYWJjfGXnycWseTLTuWbNa2EAfwAA//9lh2WJiYaqqqrGiofZtrHu2NTiXErkyGzu03JbXWGSZVPIlzlLHiBkamSkiEe2lDyEIh6Vgk/DijjMo5riuLJrHiCdgjuRlJCtVy6yazK7oVKNaGHYUT7TqKPUx8PkcVz35+QzZjNaaVpdd2JeeWFfd2KqVaqppaOxtbHLhHvMt5nXwbYXIB17hYOIHhu0oY/PqD3bxG3iwr07MR2MVzC7gXuqmJHMm0HibWAcDggoDw9OPxtDPEGcoJ2mPEC6hYGmlGG8p2HEczvewFrbw4Hlxl4AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADA3qY8AAABAHRSTlP/AP/8////////////////////////////B////////////4v/////T8z///8wAwP/Aa//////////////BP8Q/////////////////xYB/////2j/////AgEP/wP/////////////Dv////////////////////////8FETFWYAP/////////////////////////////////////////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA+r6dhQAALxFJREFUeF69fYd/20a2LkhiMAMMBQksAESQlEiZpETKtmxHXVYkWbLjknjtxMnd5KaXTTab7f3e++7ddnt/vf+r7/edGTSSarb3zW5smRSJ88055ztlBgOj8JLG/O35efqq+XeXl5eWbq6srJSSsbKycnNpaXn5Xf0r87fVDy9hGC/hOwqFa7eV7FeXl25C7tnZ2VR6NdRLKzeXlq8q4W9feymXfnEA80qS+eWllamS5wfhWFlaJhDXXoIiXhTAdUjyLoTPzbpSwCt6KBWkSPCrK0vL7wL39RfUwwsBuIarz795s5RazGyp9MrCguM0GbvDDEbDYHcYazrOwsIrGRyzs6WbbwL+9ReypRcAcP0NzH0q/WypRJIbRlEPw0h/xjAMwpGgAAbo4Y0XUMPzAvg2rnl1KTP3C84dpkSH3NOHepvdAYjYt0tLV6GGbz+nKT0fgPnbhcKrmHxt3QuY+FR0QDgDB1AQiPjjN5dfLRSe06GfB8CNa4XCfDz5s6UFJxG+WCTplOnQn7EmUrXQ+6QKFmOYnS0tzRcK1248hxYuD+DG7ULh6psxqXyLpE8MJiunBqD8ITWpxD8Uhm9pUyq9ebVQuH15CJcGcF3NviLGhTtTTWVC4Nib815NijDuaFNSWri0O18SwLVC4fVY/FccdorHqinHH2r2Y5uZoCX1BnNe0ROy9HoBl7jMuBSAb98u/FlsPAsQf5xrSCBl4frP9MeMIcU0q19T3qB0+uafFW5fipAuA+B6obC8ouZqoZkx97zJKO4naDmEWQBJeNC/WywWmwvqm1eWL2dHFwdw4xqMny7ySiy+to5xRYwFsPyMK6Ma/wwgKEOCK1yCjy4MANNPvjtbclju8tMZ/zSLic1mEnSROfoCl1HCRQHcLrx+U03QhPh5T07NJwaWs/jYFaYZGUEgFd98vaAS9PPHxQDMJ9O/MOa6sXRJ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"),
    'mulcher': base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAMAAABlApw1AAADAFBMVEUhKS0AAAAeJittaldleWVHRTpTVk2wVTI0NzPRZDJJSkXPxa2QSC9ngWnt5s/rh0yNh3XHvKOvppHHWy5yNyexZ0nKd093fXdoWkvKuJmGemrmdjhWZlWnTCxNOC2ZlYdqaWTtl2elm4hxRTQVGRpiemTThVeWUjjl3MWGOyeOWUViemRiemRycVzPiGW3c1MYHiO6sprSl3HmfERheGI6R0Lm17rb07lVVVVVqlU6QTxddWHa1sYA/wBiemS6tqiPZlGZkntNJxvwklk/fz8wJBz69eNqLByzl0/Fa0SqW0OOdlBaeVqmlnf48dtMLCNxVjaQi4PUqoi6YzrYdDhbcV7xo3NsLSGtq6TKpkxadmaUdziliUv///90MR3To3jKy8ZjfGXjbTMsGxboya16ZDm8o07kt48AfwAA//9tTUFlh2WqqqrYtkqHaTWahU6phjiriXDQiDvkjWJkamS0lTjRl0QaIh5NMx2zemLo6eNUUT7FfWHoxk7MqTrprIIzZjNaaVpdd2JeeWFfd2KtTB2qVarngD3pxnOmfTfMljrMtHn24b46Mx45PkJPHhFZYmGNT0CCamCbgTm+pT27pWHQnIbTwZDhvlALCggfMS4+UkdfSBtbXWB3f4GJOx2enaOepqa9Ux6mi4K+wrTBX0DVtD7cwD3fwnTZ4N7mvmXjwZ/51X0AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABPp8kzAAABAHRSTlP/AP///P///////////////////////wf/////////////////i///////T8z/////////MP///wMD////Aa///////wT/////////EP////////////////8W//8B////aP///////wIB/w8D/////////w7//////////////wURMVZg/wP//////////////////////////////////////////////////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAlPqAkQAALXxJREFUeF69fYl/2la2v+BKVxdJhouQZCHbEgYMGNtgcGwSx4m3eK9jO06zNGmSJm3zpn3dp522s71t3sy8fV9++77/kb/PuVcCCYSXJJ3zST6JMaDzPfu5q5B4QzR6a3SUfdXoxzMzU1M3Z2dnxS7Nzs7enJqamfnYf8voLf6fN0DCG/iOROLqLc77lZmpm8D3yMhIj3tO/KXZm1MzVzjzt66+kUe/PoBRzsnozNRsLOdRYjhmp2YYiKtvQBGvC+AacPIxMB+Wuq+A6wH1KQXeOjs18zHgvvaaengtAFfh6aPv3QwYBj5F8fr4OMaLhBChS4SQRQWPj19nbwhsSrz5HsC/9lq29BoArr0Lsu9xPyKK4xgvEyGZTM4nBwheEsiygse7KEZGxJugh3dfQw2vCuBH8MwrU4HsGfPLwDqQIMBfIcl/hh+6cObn55MC6YEYGRGnroAafvSKpvRqAEZvJRJvgfB5gOkxD2z7PAOAHuMRCkAEH78581Yi8YoO/SoAblxNJEYD4QP3ZNBgAMoQ9jnNzydBEQwDqGE0kbh64xW0cHkAN24lElfeC5zx7VjumRmdBwGI4Ld9lxbfu5JI3Lo8hEsDuMal75sOEWLcNWr155BAAjUwLVzanS8J4Goi8U7A/nVM4qINd4HLEMHXfYFMvZOAR1yGLgXgR7cSfxAYzziOFX6IzvaBLgnJ5LwAYYmFg/f+IHHrUgHpMgCuJRIzs1xW48vni9gPSBdUx+I4/+bZmcvZ0cUB3LgKxs8e8vbyENsZThfw6MW3eVidGr1MPLowABA/890RcfE84+kj0EEAoAukXzECGJL/gMso4aIAbiXeuckFdK7t+9TlEBIaT2/s365NcVwRZyCYq/jmOwleoJ9PFwMw2hX/OImLm1GKmj3LyDEAomg4vmSSMFcYASVcrOe5EIBbiVtTXPyL5xt/twTlAZWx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"),
    'fraese': base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAMAAABlApw1AAADAFBMVEUhKi4AAABjemQdJytpbFutOSyQNStwKSRKTEMxNjdPVUqxRDbOSjdRKCRngWmJLCRzNC3SWEXWUztsJB3RZ1NHSD13fXdSIhywVkhXZlaSQzdQNjHkZ1DneWQ7RUNrbGPiW0RPHBkuGxrshnFiemTnc1tiemRiemTSd2c5PUEXGxxheGI6QTxVVVVVqlUYHSJddWAA/wBiemSxZlhtcF4zIR0/fz+QVky2d22SS0JaeVpwQzrNhXlsVk+pTEJmHRjYclWxbGInHiHtuU3yxU5admaHKh3///9bcV5vSEO1lUbs1c9jfGXOmI7UopjluLG3UzzOp0nTiEjXq6Xat7DzkXvwmonypZYAfwAA//9ZXWFlh2W7gnaqqqrpycTMjILhVj1dYWSSY1qSa2XNlUfnmk1kamSGiYmui0XQZjjpxbvoqFXGTkDnilOVVDizkzvAPjDPdjratUvz494zZjNaaVpdd2JeeWFfd2KLaC2GgmmqVarUwb341Ffy5+JPUT9jXWCNlZOrZDitdDuniD7FbWHxtmIZIB1APkF8goGkLyO+j4emoJm1t7LInDjIysfmp2Xltj0zDwt2Xix7f4CPMB+dhTqeo5+7cF6/oVS8xsLdmWDew1Lgaz/zraD4w2H+8eoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAEHKWkAAABAHRSTlP/APz/////////////////////////B/////////////////+L/0/M////MP8DA///Aa////8E////EP////////////8W/wH/////aP//////////////AgH/D/8D//////////8O/////////////////wURMVZg//8D/////////////////////////////////////////////////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAvQFiDwAAKp5JREFUeF7VfYd320bW75AgZgAMIQAEKUAARYpUo2jZsi3LkqLiGie24xY7zsbJpmfTtu/Xdr/t7evt9f7en/rO786AvUlW9rx3z7ElURRxf3P7vYMBy50RzV+dn6ePmn93bW1l5fL6+nq+Q+vr65dXVtbW3tVvmb+qvjkDYmfwGbnc+auK93NrK5fB99zcXJd7Reql9csra+cU81fPn8mlXx7AvOJkfm1lfSTn/UQ41lfWCMT5MxDEywK4AE7eBfO9q64FcFGTFkEHCt66vrL2LnBfeEk5vBSA87j6/BuXM4ahKfn8xYUFx6nZtm0zTfi+5jgLCxfpDZlO5S+/AfgXXkqXXgLAhdew9l3u5/J54pwZHcK3PT8ajHB0UMzN5S9DDq+9hBhOC+AdXPPcSs/aL3R4zxZ+BAEaUCz0yGHlHMTwzilV6XQA5q/mcq9g8ZV25xecTZt4m4nwTnvTWej8+eW1V3K5Uxr0aQBcOp/LzWeLD+5Ja2bivUMkiQzD3Fx+ZT6XO3/pFFI4OYBLV3O5c29kxvg6cX8y5jMiDK9rk86/cS6Xu3pyCCcGcEGtvladzZHczw7IMNimViUlhROb8wkBnM/lXs3Yv+hA70ea6kkkYhi2c1EvyMqrOVziJHQiAO9czf1ZpjwLzqlVZ5AMg2m3NJd/489yV0/kkE4C4EIut7au1mqhdmbsgwyD1RbUJ6+vnUyPZgdw6TyUny5ysQY1H6E+g7pjjDaHESoGCEqRYAon8EczA8Dyk+3O5Z2ZrfRkxsAcfYGTCGFWAFdzr15WCwTTnUl/Tu5dDdtRIr78ak4l6NNpNgDzneVfAPuz0azv6yHDsMkU5iCE2WqemQBczV1d0ct/GrZOQoahhbBydTYhzAJgPneOnA+W/yTMnI4yIayfm0kG0wFcmtfWO2S8J06AJlJHNbUQoEbz01OLqQDmcznlPF8fWn5K+0+3zFOw2CpDWpnBEKYBgPNX6jOs/S/B/JQ/NZiyZYSEKY5oCoALuT9Xsbc2W9ajGRvF34ngGkZNxeU/n5beTQYwn/sL4v+iUp9hHoZDr0oNRqjIiQAwZtjoBcyt/8UUU54IYD53DrGx430GpDDCAvCOUxhGV3DdSyhvNJef4owmAQD/oBHqn6VgQ4mlTs3GvmEk9SxM77dMVc6TEUwAoPmfc0aqv+o3DPDT/fmECjMGmEP2NxHBeADZ+jvjapZhJ9qjPJlSjNKn2bwvaaMKy5MQjAVwVetPbcxajhTLyRd+SiBRzih/bnxaMQ7Ahcn89y1iBhFKNdIoJtB4AOo3HQTjiuUxAMbwP2W9zpA6KzENwWgA87lXyP8P6c+Z2OYs1OMOoEVz66+MiQcjAVx6bR78z42235ehXhFOEGffr8gXza3PvzYysxsJYD5H1dfZ89+bcs5uGeSL5i6PFsEoAPM55G9zCwPXmHTJSb+bFrumk0ExeWUkghEALuTWsP4Lg0FqKoCJ7+in/vAwHT5i8tzaKFc0DCALYCervrYYu3nTMLb6UgmVcIxK7vqVnH6aBN+wxwa0IQCXzl8gBzQu/xxFBts6uit87rNdDorGpxgjsiQdPiYBUAjm1i8MN4yGAGgDGBeAO4vaR1vWITe56X18Q3KfS9lEGtDzjuk6Mo2M2hgzGASQGcCIS07I1KxP4tA/OvL3JD+qpz7nzQ5DPfnpWBhjf9G7BmPMYADAt+Zfofp3jOsY87L9+cdxmP+nn3++LZN6/R8/P5J+N5J2bSBL8Kat9hg1pTr5lflv9deYAwB0BDiZARvM2Y3Do3y+sC19x3IKR2bRzZLt4cp/vCQnQlNmMBQN+gFcyP3laSKwYe9K7qapu53wNHUFLxZlpkSU9vVxNp7N8b8hd0YR+S8HfGkfAK1AgxFglOvQDlJVNQSACz+MORcRN4vFYrHHDEY3ssd0rnvVfhAQVWgDStQH4NsqhRitQCPql8zDG9Zuwk3PC2NugmSxaEq3R1VGuYThgm5CgacWTCvRt3utoBfAeaoBJqRwY3MLBxLgCoA0pSwmRx+L8bp+WlIl5rm+XlEvgHnKoUcrUI8z6feQIJvtS9EQXhRz0eBSyiLP/6PbjcFDcW3sSvRp0HAIhy+dW3+lt2/dA+BC7q/GK9Bk2tqVYdP3wlhGrgKQ7gqeIrHoxIEepjWAEYo10QQyJfqrXjvuArj02quTFWgsGcxITNEU/FosRWgWYQbcC3nst3u51oqszX/Cp00gpUSv9pQGXQAqh5iQA00IpIbLucf5tZBLU5Idm2bIzeD7vU5/yoJ3fN0kKSg77k2sOwAuvdMrgFEXm8CAwXyPc080BAf/xaBUDBJhFkuBS/mppgmfMEyje3xaBO90qrMOgPMkgIsnu0iXtaYQJhd+JHjRNGVQKpVKHAGhfAA1msHpz0yvkwg6TesMwLeUC52YhE7Q263d40YYCh41IlhBEJRKQSwQ0cq7SE1P0zEafTlKS/PncllKlAH4NglgXAyeRoa7WOWhECISbrspS48hgiXuAUGwTePijjd6aYIrXelEMw3gUo6y0LECmFxtGO3dVRl64F8I1vaDYjkolT4MkBQVi6Vy2j4J19O8KzXrXslpK9AARghgusV1UBluKxAQQEOEorm1UyoGZYhANhSC1t02dGi6H1Ib1Ka52D4RKABKAP1JxAkAtHer8poQXuSKMHRZmwcliKAUCI1gURvCTDTtwsoRZSJQAOapEdHvgqb3kLPFMtLFQICabhiGomm4QSkoF0ulUrHZEBIyWL0xla8ZnK1ul2J2M7emmywawPzlucEsbhaRK2pvr0IAQmwxIULhGkayVIQOFZeStitkqVgqVVvaEKat7wwEEcxd1judCYBKQ09Yh3VXLF0sKwswmBCC+8xwg6ISQeAaDN60VApaBzCE6XYwhRBVqMmik1IC8NfKh3YWR4tqckJPhLd0BHCTGW4oOGfsJv+QRFAqxYyxiANLaXG3Pb2I6X7spLCjzPivwTsAXMrNA9LmUNbbXeRxgsd6aAvwUAYzIUzTNZQIwHWA8j4SiM3F6syGoC43/qqb4HeePCkAnCcTfn3wz3r7ZeMAMCMTgMfpTYKbps9Ym5cggi/f/KwcGcxoEgIYQm9qNIImZnI9hHxijfIJAKBWRNeHZoVEF4DeSjzyiloAHhcUb13PNDkzjKhULJffvP3kf3yWtA3DuBmZwYeZIUway3QUcyIpMyY/xLIgMNaEVZNtrE9qfwwX5HElAINE4BoUC1o/uv2DH9y67lIq1+DBUqlUWoUhvDQpM6ZQwCCAN4bToN6rTAqPSgAh50L/CelQG1ZQKpc//fHv770pdwh9QxCCKlKjlyeY8RsQAYMJDAeBHoL+bLW7UavftNrbVbMhPI/rJoTSoR2DtROI4N69//T7L32VCu2EZAhL5fGGMDM0rUPnAUD7oHHNOMM+EL6PlvMo1VUC8DzuZ9VvpkMurOD6j+49+fFnJZcBn9GMOPLskqoRZqNxSTXpEPwQgw8aMc7IyEhvmFJKaZpyqGkOnb+xyhteJgDKPlwYAUv3XR6Urn9569atL67LiLsIGB0EA6nROC6HA1KX0OSCH2K6Fh47D9tDgS48rRgD1zLS5SAU3PP8Ji6GmzYM5ooo4YlMQjiiH/3zj3/6u7Lvx3Gc+DtbO0KWSkFpKVYV45S4ZbC7rpsK3705BBFzM6qNWU5NJIeimKKto9jknEvJhVkUQ068vb2ahJwEYNi1Ddu2NyzHcSzXFYILxIIvP/3BD+5df+wHEs1HlzVdZQiBC8MY4quPjPTQ93myK4v+kL6hKsDkMscu5VDMj2sn2nvcTBJpmpx7poy2+iMCBCA4AOwYG9kdMxtOPb9gO07qiyJEcPv27TdLXHAPPUflTxGiy309l5G09d6+b5o85ehTDmBVRvBq7hK7SmF4zECj/Uli8iThx+gconHrulDmnR12c2urvdXeXgVnHhftGvhXGGzLydetfN7Z4UVZ/vKzN7/8shQITpKEHTV46cNSCe3fbvI1ShpblT0uTYg/SZJUNfq6RPnQWu4q+w4SOYRh+n0XKHXFKzc8k0sZt8rLy8vLi6ur16+Xy+UgjmN8qO8vBsIDgCbdsdS5a8ly6o7tODYcURU6XypJwfk298kR7IhisPRDM6BJ1Hhq7+0mkstqtbq6GEs5oEbkSFdy32HnX4MJ1AhAVsN0YOxh3aQMgvIiEWB0Kd6uagGwDfDfve3KchyrZlmMf1hapKS09CH3lwNTCuQVRrMBC+FFOYl/lh4mu1wuL14vL8dQv+7Uh5aajOC180xV8/1RQANoH217EDw3zRJqW0qKS0EQlBXtXy+GHvlQYl3zjy81y7Fsy7LdACKg6jLgj7l5h0dRFLHmQau1LaJrXPjNra3MsAZKwPSTG37hoPX228/f3lZN+/70QGcTjGoZaqf02wlEssdNkyNMeSZ65hkBBkYYcZXDBXlejwAMZtkwA8uybctislRaVSJYkqHk8eL1VqtV3n3+1jL3EF6ShPugNHVdtrPTbDbbTQK0le7vJftcPn/7+dvPVa9S9jTsQYgE53Ks14b7E6D2J5CcKUwwqRueXZImXy0S/1zQqvcIwGa2bdmspkSgKptSIARffOut5289b+3uLQfXys/feust0sfnX73/1aNHjx4+fPDg8L29G/Ex2dfHe77kZQigpa/K+60YkWAtxzIbVtQDwUj3iG1kyqgUiXoQhNoCPB71mbBtVxzbtjc3WM2ymmZRtrQVyIaE/gUBt36dcL6qTer582fPfv6T93/57Jdf3f/JT/7P/fuPgKvl7+1zkx++/fbb/wvrGASmafavsLJiRlOlUQ2tJhQIjfIQABqNBjUeqPgVmMofLJe0AHpMoJC/8rOfXalsMnvTYvaGbbiIBVqJuCBJFPl24nGKBmjclVtPZXwYH27vPWhtl1sfPHwfUvkvB4d+wnl5eXH5uTTN8qI0+YARwIov59g87v8dkckpCyYRNATnQnBqnEsOP7JlsOZeFeYBASjtsZnNrEIlXzhyKrj7Ez8z1pTFQDsiHQzQeBfXGp62qCCQz549ffjgwd7he3utG9vvPfgKboJ/3BKcm9VqefXQNOUyYmnv2E2X9uvz7DvYmDvozjILDhWCUIQh99D7l1IikjFm3NUC8AQzyIniv0qhUnB+Rfxru2gKZESZEoXQQs4lZJppY2zGDx4+ffTo0VdPH73//v1nj1qQC38vRuCrVsuLLdOUZbJiqrq7hK2932GUig6X8+2Pd5G/qatA+7HWiprtLcNo3lAxwOPulgGVh9UyVsg7lZ71Z8xtyGLpugJQCkQkfEgzbECi2rnEWF1iUEoZbx+T5SUfAKqsVoPlsmkWS/Revx8AJaQjARiw4LBrsJyHIMGPj7Xjc/1F7YJ4k7nwmLa1qWxZeaQsqLmCRKBCSLHYcBF9m5BAKFzYkwdIPEkSsK8Sd9M0vRs3IKgAAGLTLNLYCgAGkon8GkNHaDiXbu8l2dpTrkDLn61SUQbJjaqnHZPw/dS2rQ14fmjOpoX/MwCR15BFqXSoWCyatI/FXeTCdRsNJK1CNNnNZrPZZMwlIhch3kMSxoPqUgD1p3qEj/KjKwAwPBluH93ApAWFADel/O53VSQuFtUaSS7KSG4geeQEwq5BBPamRVGsczO3zRpY5KJJVkAf4Lbb7bYfh7T43DTvfkya3UNbW1tb7XSP84MCX6oulZczTeBSNQ4yUn6UXR4cC1BEVy5UyOufvfnm9evb5cePMXLBALUYBEG8vx8okXAfEUKkWH/LsSxrQwHYoGDGmpEIRUMWg1ViX5rcb7qpT1JVwfFuweQ7QykRYij3fV6tLlVbYMUzi8MAMCi4zIa8qMGyGOzJ/3nr9r0nt2/duvXHP976HmWioG1/j8fCp/6Dk8KzpJT51B2bEDBWU1oUCU8Iv+GVikGRPAEV12BIZtEdAmy2B/Ihg73HTR9edGlpVQHwzDumHIhkyIbWhwAYzGjfpRjMzerXT774/ZPbT27dfvLTr8vBEsJotbqa7Ekei8KRx03upyH6uamFBDTv1CxLHQdgM7bj+kII1xUNWZI8Ubx3gjlJgGxLZea+r2oNxm6y9tGeZ6IEqi4Fi+RBeUgT3OF0rgugU59usXQXoDkvf+/evXs/ePJvt/75yU/vrQbVYGlpqRqU+Y2Y81hYR2DHjyAB7qeOU3AAAmpUY6zJmg2iZrPR4AE/3Cel5PWPtUp7YYg0EYC0YhLFIH9v3+TC9CRsmBIyk8LoqEjGsmQ6A3DzaJ/fgdsPj4M33/z000+/vnXr9u0n36uCgjhJ3N1tzxTH0H4RhthdQyubOo7j2Lb1t/bGBmPIO2joFzUaYYMjLB3twxHWd02J1ceGBO0ydZTBi8rPFfc/4Cb3TK9YDYLl4647l1Hf1JkSagCgyUy2fyG9gWVJkBF26PFvf/s4DoLjfe774qDlmabnCxFeQ+VOimAWq3EK28W/FK7Q8zzqF8HQudhucT//CfjDJNxL4qBcpgXXEa4UkIfTrN7ZQyHlmV4AANmr5FV69vAwRqFYAegmokaaCFmOt83rlOketq6Xt+M43vd94W+TshwqXVBxWWcEwdJStey7qZ1iwxYWk1I+D0P7wPQE9jSmdzPlkaq+a4GUW1BQyM8GQZB8kJgmPj9YCqodL2qaf2+KfkfaD0Dn0y73pJlwrlSyXC5fv95qLf8h3t8/TJCIHcbk/rgXhteuXWtgmU1ZxIqSLiDpIAShCD1uUgQO9445OFLKLGSR1FHRKrLqf/3jv/73zz6Fwy6XvywHu1gjfNLSUqC8KDRr+/CDY+H3iWAMACFN6dF8tEv8ONzfvmN63v4h5aieSGQcw+Qeo+FDoqHgpEm5HBksfbhUlds3snoIMgt5sNqDoFqtfu8Xv/ivX/zi9q3bcNi3Pov3YLeUCS0Fq1TNxIdP37///tPD8G46mM11VSiTQBKa/NjLsl1NSYLEwf/kaDfmB4KbIZdKOLrEXyyXy3FCeVoYhtG1a9cAB1E8eLyvlC7LBaU3AGD1f9/+4t4Xt2//263bv/ji399aTSiKcjihKnnR+NH9+88e7MU3PhDpGABdWIaL0CIHAJjHXHAZHv23f/o4TuoVOGna2ZdpbVB++PbDtx98cNiinouq+uOYZCM+ID8i9nd1NuXJxdVeGXx2D/Tk1q0ff/rk4N5nJXg5k/NElJaUF209ffBefCPee3joidkA7Ju8XwI89gRPwkq9vi8PjhxIoAsAlvfw/fs/+eUv7//k/n2Ut4fKcIjKN+C1TE/LwfTuhJR7kgoC5+rXXzy59+kXT27fvn37x/e+/p6kPJL7dR+Rczk25SGP9x48ff/RBzH3KaPO1rtrA70SSMJGjPwZyRb0GN2IRN5BC1G4biL91Od9EkBZ+FDGD957ePj0H54+e/b+s/tlLRxsG4JLMU1xKM2/h+3DBZWT7VgmMiHbSZLvf//7P/3t73735puffv319x5vQwAIkbDh4K3HUrYePnv09BCZGOd9GXUGgCpKjQEqlBxzBG7ah6hoX3KBFAyKRMETDqZLQfFhq9Xafm87frAdxzfe+/mDHvOPOffvHvhlj9/1uYDptOJtGeiOxPJi63q5HKPO8L+fiCS5oUI2edGgGixKM44/2D5WtQLnPW5IBzIkc72t6R1ejmVolldBVeWjeWzysANAfX4vgHKx/NV9aM/9pz9/9vDhP9w/LOpOWLHEpef/5l/+ZTfwPvncOQrVptj4jvLS0KGWVrbW3rZslbe3kceTF0UzqhiY5jHWXo0osLENAysVuEYmc0a6HMd35Ori6uIiYVhdXV2MY34H3fGGEL7kyEJ5SJmCzmSCMgJQ+Q+twwcPnz579OhBoAEUFYD8b35zN+D1/N/9Z5cAJMd3ijpudZplgbzhyXIcc6kCpWpnm99VpSZFAtQhoex0h0YCMNzWYszjLvOgcpzcCQIuG01f+IloqCu4N7faW7qQQhufd4rC71ITUrEGADy1LD/g1gun7sI5mPvyTgdhB4GMQ4mk+6BORixMAqBqSU1F3290exMaQKegIfPeKSM0alpdhRCqqzH3gmriSyG450uBGZJJMyM9lGHM2NpqY7e366a+TzUOlo14w4oiswg4rF9gE5cZS09mNV7H3GV8zSzJLgAlgS4AVILCd0Mza8vrgqa3pDRYebXaAwD+GkYgg+pjdwf9BNcl1yFcNTw2dAlPTgBFALU1t9rtmzebzHWjyBWC0ghPHNOeZLIdHpt3+rwwJCVjeYcAkIoi6+sFgL6KAuCGWVKtS8qeot5gf1isYskzCSCBhqVVq7HQgboZCeHepLoRIlPlOzJZYMkqeRS5BM3YakcxcnMhJMcSUpKXxCbS6b5cpWTGpkcAtLqESoV0LoqEBe1dPxKNzJWqMVlvW8XYXW519adaVRkvkeLfhpLcbKqyvdvQVZk4vUSDRfqG8GDvQcwj4XlCG78QzX+3+9hEqxLZhqoBgIXH3DODDgD0vXsASLNIybhoiEgkejGH+0Ku6/tJsh9vl1ut8nXoP1UxQVk0UUnYNto8qPyQ90ME9GNTzb5JGMZWhk63Vgw39jAIF5JHPmynIZJYoreOsdsdQTktyI9R5XBkvKZpHtRdXTwrgXB0VQAgEiLMKksFQLUWtWelL00WRaEQfpLEMdz0Yos33JtbhmEzIVLoALtJCBiK3lSIJnlmSAR9HSUKjccw2DFHSBePeeiZkkdRWcY8lEuKUAhQKeMl0kOGDhPDYK8ecSUc3egiAFwD0Dm1ai0ONXdpWB2pgrYRuQLlNosicphCUCsKXDLbdv2UXlDwbdYU9AKgKBNgLuaqAjbvxig9o51mXD6Or2X8d6gqYy68IEg4v1sgVkPf7wUQolHIRdTAxgzKJ5QXnR/dXvdVak+dMqXvTXCGppkIw6gRNfEa+AVzKSGwm/gLIegnAqDAt9vNpmHb6E40d5q8GiS+XPqwyzs6BdWqjEUYrC5ynx8ckRaFd+lrVmeq2NNIRCRCnxMA3V7vDDh6KoUtFOwoycF/baO2YdcsBvGlQoQ+PIkLBYLHE65juaoZ5mP9OeTFGMbGAOP7qTpSzmaQhQjLS9UAZU7P4lPkieNrwepqvLND0R3q3icB5Y08IX2IIKE1ygYcGBMPNEcN16eqtuEK17ZqGxt/67yw2A4UPtIdUddmPvFv1et1CyrmI1LR8GMHJ/nZLiKaJ1K0c0kgaIcO6g5GqET7yfHqallgq4XSekTNHjekX9tNAYCsWA+Ke4Z8PV3HiJPDxk5il1mW5fza2dhg0OZI9UOkb6fJQSrCtF6v1z/Pu77Ypxqfc1+4Ozs3N1LuW2jMCR/OFAonUsapt5RRtdpx2hjhLi4mzZs3Iz048IYBSOHXCQB2VHWHfMNjVmiDsFJSIRhC+qK+YNVs0go18pCSMz9JU+E6CoDF/NjnXLfkuemzA7RgQuqisx1GCiX88pJqpEDvuxFfjaAXl8uNpus23YSW3vP6IhldFcuTWXFnzNoZdHepfdf3/Q6AhhCu42xswHOyCK0GaCRnB9zTGvQfPndqNXZw1xfYD6Ta13RfazYa5L7NfFeEMfooWSuik3Hpb5aXeSN1G+527EMIWTaHdFSTDE1JgUBwg2HnIg26O1sNVI691W5vsd0QbSC9Gx1/4lo1SMC2XQRPz/Pu8AYAhL5InfzndatW22ApD02d41djZBBKicl9MNevpCFcY7K/H29vZ0UA7WDQIogbLgDESQgxZwAwncwo5CG0Wohkp7vVYGCzx92jCpJG6ot4ZAToD7pNu1bbsDds1wcTlM9hRI1trq71dx9RS5d1xkbFovRj3xeequ6DonR9ZeFheK0RwrnByST7cQwoh4Dx1qGI0N/djnE7oCmzXEJJQHlTigL4lGTH6Gz26NtuY7DdeHvbx2CVEISRUB3mLMC6XERRJFzXdzm3aLcfF6lDADZchFx1PTNJUj+8I4tqMlyOEg9vpjqVpzazm27k6lBJ1cR+nKCf2nCrpTLGAf3JkFwkQaiJjhDXEr+73UZveNKT4i2BjpII3Sa5S9EgBFGE1UGwxatwLMzYSpEi0Ajch69FUzRSOw8wvEcdg9aiIhkeex4ASLQOOUVB13Uh4IbS3Z0m23FF2PDLxYAaljw8QO6kCoJWC1+5ygNAcZNMABue+racGUYTWa8nmoZGEDUi3BcjXCBwMaIQKVUDW03+H2HGwnUjbI7A5gKYlyLhS9NEJ4PINGkgksUoiACsaIV2ybpsxlI3ivzVUuDXXYTiIwrFBKBMd3dxESn15SHnKoxhy1l30x+l9RF8iOduGRHdGpbZgdvcwbIRAMbYprPJELkEJXEq1m7Ygrox0HDXR2kS+trmEUItmooRHF8BUKMF0ikC4LoiPFgMAt+q+51QDABZH77r1UJ5pbPpr7vtUu01dmmDmUJApQjZcRPZD/JPn3i28vl8KnzftTcse3NTj+rhp32f2axScZODA8ozkF4g53DBs+fdASSRYmegAkBOCpkJYRLJahDwMD3iGIpnKqQAIEZqxDz0u9suOxtfswlBRH0f1zB21IoJ4TabyH4oEOxUqJLJF/IFV/hUvDg/u1IoFFTu5leazGYL+UqCXCCtf1T/tWWlMFusuvZgXDBXpCkKTpokeD62W5DLS66XA5SsyFMUAIQVFXq4u6PmsL7vHV3ERgna+Kq3Hr++me0X+psGdBsIUNS6wo2Qhykxu6nl0HI7jlOwXFdt9bOxx8NpcJ76SJJsDOxRQTetuvOiXq87SsnVwKYZuW7KUt9FeSWQMME1Uqx2UTJ6otHAqxCPVDagYqeJ5jroJttxe7ce61uwLCvbemcgJRRcNO/6TdTmWFmR1lADVLCTCTxbjvMrR422YQUVp+CwHeEL98hhzMpfqWO7p+HUX3z04sVHmPsxy3apOcmMdntryyUHBvcAEBxNDjeNBA/jIiabPvehwQAg1WhBclP4R9n+4L7N33r7fc2xDJuO4qQ96FAdXEFn1oI5FrMxw6tUoA624ziVGnFG1ZdlkSGQgPC7QqXhMubUP3rxoq7OMbdt5NepWygsOI6TosMBkUSYEu/QgDKFXy1XUXhxv54KOBGa7WGGZXoyuquyZmNg+312A4S9YGTHXxtGk7RHkRu5aVrZeGHZlYpl0XYmCMO26Dv6wXGcTdpvk8G0nBS4nI/qH32kNMi23dRPmXOlcKV+JX8Ew42EizBA3RhENixYuYo+bOIfpSHMQBmCx83Q5KoOIOq/AUL5oTnb2bTU+d02bTus2DtkNG5awXZcm6bx0CHHgk1iYx84w2jVcSzHxtZRvJFGrY7aNMTsmvWRVjXX9/2osuAUiNJ0w7Kj1L4Jh1BYcCrI9oSIIIHIl2oIqqMI3Z1cjESnIzRwC0p2E5DtOLRtdaGQz+chaMva3KxUMp6wiQ/8W7Sl0rI2NhxrA2tOBPSQQJd/WAhFOLITcpQ7tkOfgDXYsC3L9bH+uFw+nzYpgJSXTI7b2lGSuRE6L+o+/aJsiCTbaDpwE1B2G9ZCoeAUiHkoeKVCC685sqAvlg0rcHD12sbGBkSyqfnvAYC/qNg1xTnNviv4I7IWxbzlVGwyH0qxmLMAkSAUp40Iw8KmL4ucpnC7+76Llik1tThHB8ewN4duw8rRjXD5vBKuWkM9daclpVcqUBy14M4mAwAYQsY/vJNlM4irUtnEKf3EIfZfarVSAH5FH1jZUPDU5qgOPpRPAJDuYtzGfW7KRXnMQ1n8oeRCcp92VtkOWnJ9N8LpWxE7AOgaStaZhiiqZBwDi419Tl1Sq0obXskmyHTJZhQpAJBHZVNbBTTJrsHg8A3aME0CkLT2YiE4srmAm0Xa0SNM02/4/kGlQBo+cCuiDgUKgRZFr/po9pVKKShQsF7+IRcbnta2rFqtVoPSkMZ0sGMfC4zHwc5qIlh6raacM8IMdt1RIIbxIg6YZoC+o9oCbjZEUD2O1OF/AzeD6ttxtQgUXcnX6/gKr+2o/4lvEk32r4/geNimZdfIxi2rl3/L2oSXUqvyQukXuSq9z2iTdugw+6Css2lKfEwzkGZRFos//KFZFA1zSfoMCtRzR3T/DdHIaXqpXqjXrxSu4GX9OwKipTCgX+RbbKNi2zWUb/DFfRpGXkqpJWkM7AW+SFmV2qhWOaiW1P4FtdPTLJVQ36H/azZ4EHC3UiERDN4QPUIE9Xq9UM+TEPopXyBRdFx+Zi2Ks0rFou7okIaRkW8oTB85EBU8k+K/4lQsx4BTOFhVEsB+EsqGAkomTLMYhrLMhe1Y6lSA7ICV/kMBMhE4Ktrk4VaHCExW4Pq0c6KfoVldg+2VUkZOZYOMXFs02GYqDJKJsxcwoMpBtchFk2ZA2JXAudouZBa9UJalnzpKAMOHAuhjGfqsoDBi+cnNAl/eUe5dQ9Q2Qlj6LaOLAHtLNSn3S1Ik52bbDJ63QgB8mwyYc9xfBOv9oZR+xGPwb2kLGDqWQR+Mkc8rjQehZTUagibEH61k9XqvyevgNUAVZxPZt4KtFE7BIFAGvKld2UUqVLHp1i6PIyHDYS1UTCa0LYxc0KiDMbKjSfC55GmHLHqQOkg7VFeo6WetRZnbUsZrVTZZpddotPrQ9IRiBQHYdFiE9kCYRDs7jQb6IBhx25qx0UeTdA6H2aJsroaUqNCvUc7Az0PUlVhXegqI1qweB9broCyYfIUQAIBbqaB4QFsHS0/dAHQ+CoUrWgAjD4fpOZ5HbUNFYrfQ1SEHAChrORUhOOsA0tWeroETAttiCoDlOKlK5lURjNWnq6KUH3c8T65zQJLu5xMOqyMERDNS+0HqsZOFwsIYiJQd9iaHvS4rw2HbGQCoW4r8temi+ZES+/k8JRFjD0jKjqiqMbxdFZi20yMCx3GybL5X7WchuCzlsKBPXSDKZyE/VTZi75MEKOcl1YPfqjjK3hz1fIXxR1R1DgmzazXVKekNAyoE93IL1znG1Y4krAWyPBiXNnUV2LuqZR8vSexMyJJhQqKzs4W/wfayucvjDwnrHNOW3RFlOONiQcfRzLL8A5Tvhvcrdf2DCiMVDaCbglSwRPkCylCkZdOOaRs8KA/PuMFqjeOyXh+IfCcl9cl18u31QmGhUCEJZBkvBUxlhACAd00+KE83KHruqYE9k0MFq/1O9WXJWSBl6iMnjZUNwPGS7uioChsgDzTlqMLuYZE9m9BUma8sr/eK9VkBjZDgwoJTGArz+UoSy4B72ImNZIuYzxCQB5p+WOSY4zo79yd051BIJDP5TiHY+mCiPoryVoLNjlIK1uccSL/osVkjTq2dfmBq/w1CqrOk77lgmz1SnkC9crsyIcOqO9hu5LuVjt0p48Dj2tBJGXVu8JQja6cQ5sEq5wBNwgAFVpaaxbqhbAsuAQ0RZGKFwpUrV/CFSh+0ImY+sjY7NJge+jB4e9YwaQtBdaKj5TARMLSZNlUnUuVum7oBlddJ4RVQ9sf1wgLe3jkO5wSHBnfNYAb2NWW5EwxjU9XtmhCSNNt9dtTJtlD8DwZHmhj2n7R6kmObs8R66ODskTRgIeNp9F9nIVP3WDXbelTROdHzhAdnd6LBN3B0+QQYHTAdygYWJz66fNTh8WPP+vnmSG/COs3h8SOO7//TA+iMvE5xfD8MWT0A5ZRHF54FaZU63QMU/l9AoOx7Gv/DgSyj7kNEstHZmdH06NK141M/RKQT0MgXzWYBo96VWWKvb6EVmQnFyzzGpYNgzIN0/gRkvNyDdLoyOEFMPkt66UcZKQR9D5M6S/6m0Rk8TAoI+h7n9aekM3mcF7zp5AeqfVN0Vg9UQ69o/CPtvjk6u0fa0VP96KGCc8MPFfzGyLBfp+d4ncVDBXMTHuv4DRGe0aqfDnoWj3VUzuj/5wdr5nJ/0kebquXPn+mjTckQ9LN9T/Bw2VPQN/VwWRJCz+N9T8HaTPTNPd6XIkL3Acsne0jKrAT2O8/2nflp6UN9obE09Ijrs6Vv/BHXWgg9Dxk/SwB/ioeM53IDj3mf/VnRUwhdfPUMzW/4Me+UWeReXSFNzc9dPBsIYF89H30uv/IqXeIkNLsNaLqQw9Pe9QUXNmcsrcaRYbDNhezTVuZP9oh6ohMDyF26msude0NdNJ9/3UHvdZqSjCbMHahrrpTnXC53dfoToQfp5ABy8EckhUwMhOGEIGhq4mSLP0erP/y0tBnoNAByufmrudwra5e1GObyC07tBCCI+VrGfX4uf3ntlVzu6myPdT8LCZBDQqQ5l4kBlIGYKArVjQfzmrD45+Ci35lhtUfR6SRAdOG1XO5diEGbA85dBQp1W3TWYgZ1frbBOzZ9asXH4r+by702c9wdppcAkMudx4Xn3+hiINYuLizQpkvsRdY7kzfBubOwgCcf9Kz95TegNhdO6Dj76aUA4Opg4d21lfX8XCYJ5VRAFzX1vKS+nZvLr69g7XPzL7H4p3SjgzR/lVZwHiD6UYwigrm+skYWe/6UhttLLysBReev0pf5c2srl3HSRp80uquez69fXlk7p9yNwv3SdDYAyLPqh2LMv7u2trJyeX0dSDStr69fXllZW3tX8T4/fwZLr+n/AlzIwD63JzSyAAAAAElFTkSuQmCC"),
    'grubber': base64.b64decode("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"),
    'fronthaecksler': base64.b64decode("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"),
    'wartung': base64.b64decode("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"),
    'kd_faellig': base64.b64decode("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"),
    'neu': base64.b64decode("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"),
    'wartung_maschinen': base64.b64decode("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"),
    'teile': base64.b64decode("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"),
}

@app.route("/manifest.webmanifest")
def manifest():
    """Damit die App vom Homescreen ohne Browser-Leisten startet (wie eine echte App)."""
    from flask import jsonify
    r = jsonify({"name": "Maschinen", "short_name": "Maschinen", "start_url": "/", "scope": "/",
                 "display": "standalone", "background_color": "#24452E", "theme_color": "#24452E",
                 "icons": [{"src": "/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"},
                           {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]})
    r.mimetype = "application/manifest+json"
    return r

@app.route("/apple-touch-icon.png", endpoint="symbol")
@app.route("/apple-touch-icon-precomposed.png", endpoint="symbol")
@app.route("/icon-512.png", endpoint="symbol")
@app.route("/bild/<name>.png", endpoint="symbol")
def symbol(name="logo"):
    from flask import Response
    name = name if name in BILDER else BILD_ERSATZ.get(name, name)
    if name not in BILDER:
        abort(404)
    return Response(BILDER[name], mimetype="image/png", headers={"Cache-Control": "public, max-age=604800"})

# Stamm-Zertifikat (ca.pem) zum Installieren auf dem iPhone -> keine Warnung mehr, Homescreen-Symbol klappt
@app.route("/zertifikat")
def zertifikat():
    from flask import Response
    pfad = os.path.join(HIER, "ca.pem")
    if not os.path.exists(pfad):
        abort(404)
    with open(pfad, "rb") as f:
        return Response(f.read(), mimetype="application/x-x509-ca-cert",
                        headers={"Content-Disposition": 'attachment; filename="Maschinen-App.crt"'})

@app.route("/login", methods=["GET", "POST"])
def login():
    neu = db().execute("SELECT COUNT(*) FROM benutzer").fetchone()[0] == 0
    fehler, name = None, request.form.get("name", "").strip()
    if request.method == "POST":
        pw = request.form.get("pw", "")
        if neu:
            fehler = "Bitte einen Namen eingeben." if not name else pw_pruefen(pw, request.form.get("pw2"))
            if not fehler:
                db().execute("INSERT INTO benutzer(name,pw_hash,admin) VALUES(?,?,1)", (name, pw_hash(pw)))
                db().execute("DELETE FROM meta WHERE k='pw_hash'")      # altes gemeinsames Passwort entfällt
                db().commit()
                anmelden(db().execute("SELECT * FROM benutzer WHERE name=?", (name,)).fetchone())
                return redirect("/")
        else:
            ip, jetzt = request.remote_addr or "?", time.time()
            db().execute("DELETE FROM login_fehler WHERE zeit < ?", (jetzt - 900,))
            n_ip = db().execute("SELECT COUNT(*) FROM login_fehler WHERE ip=?", (ip,)).fetchone()[0]
            n_name = db().execute("SELECT COUNT(*) FROM login_fehler WHERE name=?", (name.lower(),)).fetchone()[0]
            if n_ip >= 10 or n_name >= 5:   # zu viele Fehlversuche in 15 Minuten -> gesperrt
                db().commit()
                time.sleep(1.5)
                fehler = "Zu viele Fehlversuche. Bitte 15 Minuten warten."
                return page(LOGIN, neu=neu, fehler=fehler, name=name)
            u = db().execute("SELECT * FROM benutzer WHERE name=?", (name,)).fetchone()
            if u and pw_ok(u["pw_hash"], pw):
                db().execute("DELETE FROM login_fehler WHERE name=?", (name.lower(),))
                if pw_veraltet(u["pw_hash"]):          # alten Hash gleich auf das sichere Verfahren umstellen
                    db().execute("UPDATE benutzer SET pw_hash=? WHERE id=?", (pw_hash(pw), u["id"]))
                db().commit()
                anmelden(u)
                return redirect("/")
            db().execute("INSERT INTO login_fehler(ip,name,zeit) VALUES(?,?,?)", (ip, name.lower(), jetzt))
            db().commit()
            time.sleep(1.5)                 # bremst Passwort-Raten
            fehler = "Name oder Passwort falsch."
    return page(LOGIN, neu=neu, fehler=fehler, name=name)

PW_FORM = """
<header><a class="back" href="/">‹ Alle Maschinen</a><h1>Mein Konto</h1></header>
<main>
{% if (po_an or ntfy_an or mail_an) and selbst %}<form class="box" method="post" autocomplete="off"><input type="hidden" name="art" value="benachrichtigung">
  <h2>Benachrichtigungen für mich</h2>
  <div class="muted">Trag ein, worüber du Fällige Kundendienste, TÜV und die Übersicht bekommen willst. Leer lassen = nichts bekommen.</div>
  {% if po_an %}<label class="f">Mein Pushover User Key <span class="muted">(aus der Pushover-App bzw. pushover.net)</span><input name="po_key" value="{{ g.user.po_key or '' }}" autocapitalize="off" autocorrect="off" spellcheck="false" data-1p-ignore data-lpignore="true"></label>{% endif %}
  {% if ntfy_an %}<label class="f">Mein ntfy-Kanal <span class="muted">(in der ntfy-App abonniert; nur Buchstaben, Zahlen, - und _)</span><input name="ntfy" value="{{ g.user.ntfy or '' }}" autocapitalize="off" autocorrect="off" spellcheck="false" pattern="[A-Za-z0-9_-]{1,64}" data-1p-ignore data-lpignore="true"></label>{% endif %}
  {% if mail_an %}<label class="f">Meine E-Mail-Adresse<input name="mail" value="{{ g.user.mail or '' }}" inputmode="email" autocapitalize="off" autocorrect="off" spellcheck="false" data-1p-ignore data-lpignore="true"></label>{% endif %}
  <button class="btn">Speichern</button>
  {% if ok == 'b' %}<div class="hint ok" id="meldung"><b>Gespeichert.</b></div>{% endif %}
</form>{% endif %}
<form class="box" method="post"><input type="hidden" name="art" value="pw">
  <h2>Passwort ändern</h2>
  <div class="muted">Angemeldet als {{ g.user.name }}</div>
  {% if fehler %}<div class="hint rot"><b>{{fehler}}</b></div>{% endif %}
  {% if ok == True %}<div class="hint ok"><b>Passwort geändert.</b></div>{% endif %}
  <label class="f">Altes Passwort<input type="password" name="alt" required autocomplete="current-password"></label>
  <label class="f">Neues Passwort<input type="password" name="pw" required autocomplete="new-password"></label>
  <label class="f">Neues Passwort wiederholen<input type="password" name="pw2" required autocomplete="new-password"></label>
  <button class="btn">Speichern</button>
</form>
</main>"""

def benachrichtigung_speichern(uid, f):
    """Nur die Felder ändern, die auch angezeigt wurden (ausgeblendete bleiben erhalten)."""
    if "po_key" in f:
        db().execute("UPDATE benutzer SET po_key=? WHERE id=?", ((f.get("po_key") or "").strip(), uid))
    if "ntfy" in f:
        k = (f.get("ntfy") or "").strip()
        db().execute("UPDATE benutzer SET ntfy=? WHERE id=?", (k if ntfy_kanal_ok(k) else "", uid))
    if "mail" in f:
        mail = (f.get("mail") or "").strip()
        db().execute("UPDATE benutzer SET mail=? WHERE id=?", (mail if "@" in mail else "", uid))
    if "empf" in f and f.get("empf") in dict(EMPF_ARTEN) and g.user["admin"]:
        db().execute("UPDATE benutzer SET empf=? WHERE id=?", (f.get("empf"), uid))

@app.route("/passwort", methods=["GET", "POST"])
def passwort():
    fehler, ok = None, False
    if request.method == "POST" and request.form.get("art") == "benachrichtigung" and meta_get("selbst_eintragen", "1") != "0":
        f = request.form
        benachrichtigung_speichern(g.user["id"], f)
        db().commit()
        g.user = db().execute("SELECT * FROM benutzer WHERE id=?", (g.user["id"],)).fetchone()
        return page(PW_FORM, fehler=None, ok="b", po_an=aktiv("po"), ntfy_an=aktiv("ntfy"), mail_an=aktiv("mail"), selbst=True)
    if request.method == "POST":
        f = request.form
        ip, jetzt, kname = request.remote_addr or "?", time.time(), g.user["name"].lower()
        db().execute("DELETE FROM login_fehler WHERE zeit < ?", (jetzt - 900,))
        if db().execute("SELECT COUNT(*) FROM login_fehler WHERE name=?", (kname,)).fetchone()[0] >= 5:
            db().commit()
            fehler = "Zu viele Fehlversuche. Bitte 15 Minuten warten."
        elif not pw_ok(g.user["pw_hash"], f.get("alt", "")):
            db().execute("INSERT INTO login_fehler(ip,name,zeit) VALUES(?,?,?)", (ip, kname, jetzt))
            db().commit()
            time.sleep(1.5)
            fehler = "Altes Passwort ist falsch."
        else:
            fehler = pw_pruefen(f.get("pw", ""), f.get("pw2"))
            if not fehler:
                db().execute("UPDATE benutzer SET pw_hash=? WHERE id=?", (pw_hash(f["pw"]), g.user["id"]))
                sitzungen_beenden(g.user["id"])                 # andere Geräte abmelden …
                db().commit()
                anmelden(db().execute("SELECT * FROM benutzer WHERE id=?", (g.user["id"],)).fetchone())   # … dieses bleibt angemeldet
                ok = True
    return page(PW_FORM, fehler=fehler, ok=ok, po_an=aktiv("po"), ntfy_an=aktiv("ntfy"), mail_an=aktiv("mail"),
                selbst=meta_get("selbst_eintragen", "1") != "0")

BENUTZER = """
<header><a class="back" href="/">‹ Alle Maschinen</a><h1>Benutzer</h1></header>
<main>
  {% if fehler %}<div class="hint rot"><b>{{fehler}}</b></div>{% endif %}
  {% if ok %}<div class="hint ok"><b>{{ok}}</b></div>{% endif %}
  <div class="list">
    {% for u in liste %}
    <div class="card" style="flex-direction:column;align-items:stretch">
      <details class="tick"><summary class="row">
        <div class="grow"><div class="t">{{u.name}}</div><div class="s">{{ 'Admin' if u.admin else 'Benutzer' }}{% if not u.admin %} · {{ 'darf löschen' if u.loeschen else 'darf nicht löschen' }} · {{ 'darf Vorlagen bearbeiten/löschen' if u.vorlagen else 'Vorlagen nur anlegen' }} · {{ 'darf drucken' if u.drucken != 0 else 'darf nicht drucken' }}{% endif %}{% if u.id == g.user.id %} · das bist du{% endif %}</div></div>
        <span class="muted">bearbeiten</span></summary>
        {% if po_an or ntfy_an or mail_an %}<form method="post" class="list" style="margin-top:10px" autocomplete="off"><input type="hidden" name="art" value="benachrichtigung"><input type="hidden" name="uid" value="{{u.id}}">
          {% if po_an %}<label class="f">Pushover User Key von {{u.name}}<input name="po_key" value="{{ u.po_key or '' }}" autocapitalize="off" spellcheck="false" data-1p-ignore data-lpignore="true"></label>{% endif %}
          {% if ntfy_an %}<label class="f">ntfy-Kanal von {{u.name}}<input name="ntfy" value="{{ u.ntfy or '' }}" autocapitalize="off" spellcheck="false" pattern="[A-Za-z0-9_-]{1,64}" data-1p-ignore data-lpignore="true"></label>{% endif %}
          {% if mail_an %}<label class="f">E-Mail von {{u.name}}<input name="mail" value="{{ u.mail or '' }}" inputmode="email" autocapitalize="off" spellcheck="false" data-1p-ignore data-lpignore="true"></label>{% endif %}
          <label class="f">Was bekommt {{u.name}} automatisch?<select name="empf">{% for k, t in empf_arten %}<option value="{{k}}" {% if (u.empf or 'alles') == k %}selected{% endif %}>{{t}}</option>{% endfor %}</select></label>
          <button class="btn dark">Benachrichtigungen speichern</button></form>
        {% if (po_an and u.po_key) or (ntfy_an and u.ntfy) or (mail_an and u.mail) %}<form class="senden" style="display:flex;flex-direction:column;gap:6px;margin-top:8px"><input type="hidden" name="was" value="uebersicht"><input type="hidden" name="uid" value="{{u.id}}">
          <button class="btn">📤 Übersicht jetzt an {{u.name}} senden</button><div class="ergebnis"></div></form>{% endif %}{% endif %}
        <form method="post" class="list" style="margin-top:10px"><input type="hidden" name="art" value="pw"><input type="hidden" name="uid" value="{{u.id}}">
          <label class="f">Neues Passwort für {{u.name}}<input type="password" name="pw" required autocomplete="new-password"></label>
          <button class="btn">Passwort setzen</button></form>
        {% if not u.admin %}
        <form method="post" style="margin-top:8px"><input type="hidden" name="art" value="loeschen"><input type="hidden" name="uid" value="{{u.id}}">
          <button class="btn" style="background:var(--card);color:var(--accent);border:1px solid var(--eingabe);width:100%">{{ 'Löschen wieder sperren' if u.loeschen else 'Löschen erlauben' }}</button></form>
        <form method="post" style="margin-top:8px"><input type="hidden" name="art" value="vorlagen"><input type="hidden" name="uid" value="{{u.id}}">
          <button class="btn" style="background:var(--card);color:var(--accent);border:1px solid var(--eingabe);width:100%">{{ 'Vorlagen bearbeiten/löschen sperren' if u.vorlagen else 'Vorlagen bearbeiten/löschen erlauben' }}</button></form>
        <form method="post" style="margin-top:8px"><input type="hidden" name="art" value="drucken"><input type="hidden" name="uid" value="{{u.id}}">
          <button class="btn" style="background:var(--card);color:var(--accent);border:1px solid var(--eingabe);width:100%">{{ 'Drucken sperren' if u.drucken != 0 else 'Drucken erlauben' }}</button></form>{% endif %}
        {% if u.id != g.user.id %}
        <form method="post" style="margin-top:8px"><input type="hidden" name="art" value="admin"><input type="hidden" name="uid" value="{{u.id}}">
          <button class="btn" style="background:var(--card);color:var(--accent);border:1px solid var(--eingabe);width:100%">{{ 'Admin-Recht entziehen' if u.admin else 'Zum Admin machen' }}</button></form>
        <form method="post" data-frage="{{u.name}} löschen? Die Einträge bleiben erhalten." onsubmit="return confirm(this.dataset.frage)"><input type="hidden" name="art" value="del"><input type="hidden" name="uid" value="{{u.id}}">
          <button class="del">Benutzer löschen</button></form>{% endif %}
      </details>
    </div>
    {% endfor %}
  </div>
  <form class="box" method="post"><input type="hidden" name="art" value="neu">
    <h2>Neuer Benutzer</h2>
    <label class="f">Name<input name="name" required autocomplete="off"></label>
    <label class="f">Passwort<input type="password" name="pw" required autocomplete="new-password"></label>
    <label class="row" style="font-size:15px;min-height:40px"><input type="checkbox" name="loeschen" style="width:22px;height:22px"> Darf löschen</label>
    <label class="row" style="font-size:15px;min-height:40px"><input type="checkbox" name="vorlagen" style="width:22px;height:22px"> Darf Vorauswahl &amp; Checklisten bearbeiten und löschen <span class="muted">(anlegen dürfen alle)</span></label>
    <label class="row" style="font-size:15px;min-height:40px"><input type="checkbox" name="drucken" checked style="width:22px;height:22px"> Darf Arbeitslisten drucken</label>
    <label class="row" style="font-size:15px;min-height:40px"><input type="checkbox" name="admin" style="width:22px;height:22px"> Admin (darf alles, auch Benutzer verwalten)</label>
    <button class="btn">Anlegen</button>
  </form>
</main>{{ SENDEN_JS|safe }}"""

@app.route("/benutzer", methods=["GET", "POST"])
def benutzer():
    if not g.user["admin"]:
        abort(403)
    fehler = ok = None
    if request.method == "POST":
        f = request.form
        if f["art"] == "neu":
            name = f.get("name", "").strip()
            fehler = "Bitte einen Namen eingeben." if not name else "Name ist zu lang (höchstens 60 Zeichen)." if len(name) > 60 else pw_pruefen(f.get("pw", ""), f.get("pw", ""))
            if not fehler and db().execute("SELECT 1 FROM benutzer WHERE name=?", (name,)).fetchone():
                fehler = f"„{name}“ gibt es schon."
            if not fehler:
                db().execute("INSERT INTO benutzer(name,pw_hash,admin,loeschen,vorlagen,drucken) VALUES(?,?,?,?,?,?)",
                             (name, pw_hash(f["pw"]), 1 if f.get("admin") else 0,
                              1 if f.get("loeschen") else 0, 1 if f.get("vorlagen") else 0, 1 if f.get("drucken") else 0))
                ok = f"{name} angelegt."
        elif f["art"] == "pw":
            fehler = pw_pruefen(f.get("pw", ""), f.get("pw", ""))
            if not fehler:
                db().execute("UPDATE benutzer SET pw_hash=? WHERE id=?", (pw_hash(f["pw"]), f["uid"]))
                sitzungen_beenden(f["uid"])
                if str(f["uid"]) == str(g.user["id"]):
                    db().commit()
                    anmelden(db().execute("SELECT * FROM benutzer WHERE id=?", (g.user["id"],)).fetchone())
                ok = "Passwort gesetzt – alle Geräte dieses Benutzers sind abgemeldet."
        elif f["art"] == "admin" and str(g.user["id"]) != f["uid"]:   # sich selbst nicht entziehen -> immer ein Admin
            db().execute("UPDATE benutzer SET admin = 1 - COALESCE(admin,0) WHERE id=?", (f["uid"],))
            sitzungen_beenden(f["uid"])
            ok = "Gespeichert."
        elif f["art"] == "benachrichtigung":
            benachrichtigung_speichern(f["uid"], f)
            ok = "Benachrichtigungen gespeichert."
        elif f["art"] == "drucken":
            db().execute("UPDATE benutzer SET drucken = 1 - COALESCE(drucken,1) WHERE id=? AND admin=0", (f["uid"],))
        elif f["art"] == "vorlagen":
            db().execute("UPDATE benutzer SET vorlagen = 1 - COALESCE(vorlagen,0) WHERE id=? AND admin=0", (f["uid"],))
            ok = "Gespeichert."
        elif f["art"] == "loeschen":
            db().execute("UPDATE benutzer SET loeschen = 1 - COALESCE(loeschen,0) WHERE id=? AND admin=0", (f["uid"],))
            ok = "Gespeichert."
        elif f["art"] == "del" and str(g.user["id"]) != f["uid"]:
            db().execute("DELETE FROM benutzer WHERE id=?", (f["uid"],))
            ok = "Benutzer gelöscht."
        db().commit()
    liste = db().execute("SELECT * FROM benutzer ORDER BY name").fetchall()
    return page(BENUTZER, liste=liste, fehler=fehler, ok=ok, po_an=aktiv("po"), ntfy_an=aktiv("ntfy"), mail_an=aktiv("mail"), empf_arten=EMPF_ARTEN)

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.route("/")
def index():
    q = request.args.get("q", "").strip()
    rows = db().execute("""
        SELECT m.*, (SELECT COUNT(*) FROM teil t
                     WHERE t.maschine_id=m.id AND t.status!='erhalten') AS offen,
                    (SELECT COUNT(*) FROM reparatur r WHERE r.maschine_id=m.id AND r.erledigt=0) AS arb_offen
        FROM maschine m
        WHERE name LIKE ? OR kennzeichen LIKE ? OR nummer LIKE ? OR typ LIKE ?
        ORDER BY name""", (f"%{q}%",) * 4).fetchall()
    # Suche auch in Arbeiten und Teilen (z. B. „Schuppen“ oder eine Teilenummer)
    treffer_arb = treffer_teil = []
    if len(q) >= 2:
        treffer_arb = db().execute("""SELECT r.*, m.name AS mname FROM reparatur r JOIN maschine m ON m.id=r.maschine_id
            WHERE r.beschreibung LIKE ? ORDER BY r.erledigt, r.datum DESC LIMIT 30""", (f"%{q}%",)).fetchall()
        treffer_teil = db().execute("""SELECT t.*, m.name AS mname FROM teil t JOIN maschine m ON m.id=t.maschine_id
            WHERE t.name LIKE ? OR t.nummer LIKE ? OR t.lieferant LIKE ? ORDER BY t.status='erhalten', t.name LIMIT 30""",
            (f"%{q}%",) * 3).fetchall()
    gruppen = [
        ("Selbstfahrend", [m for m in rows if m["kategorie"] == "selbst"]),
        ("PKW / LKW", [m for m in rows if m["kategorie"] == "fzg"]),
        ("Anhänger", [m for m in rows if m["kategorie"] == "anh"]),
        ("Anbaugeräte", [m for m in rows if m["kategorie"] == "anbau"]),
    ]
    offen_gesamt = db().execute("SELECT COUNT(*) FROM teil WHERE status!='erhalten'").fetchone()[0]

    # Hinweise oben
    heute = datetime.date.today()
    alle = db().execute("SELECT * FROM maschine ORDER BY name").fetchall()
    w = {m["id"]: wartung(m["id"]) for m in alle}
    faellig = [(m, w[m["id"]]) for m in alle if w[m["id"]]["faellig"]]
    tuev_liste = [(m, t) for m in alle for t in [tuev_status(m)] if t and t["oben"]]
    tuev_liste.sort(key=lambda x: x[0]["tuev"])
    arbeiten_offen = db().execute("SELECT COUNT(*) FROM reparatur WHERE erledigt=0").fetchone()[0]
    # Erinnerung: Stunden-/Kilometerstand eintragen (Rhythmus in den Einstellungen)
    januar_offen, jahr_vorher, erinnerung = [], None, None
    se = stand_erinnerung(heute)
    if se:
        ab, erinnerung, jahr_vorher = se
        for m in alle:
            if m["kategorie"] in MIT_ZAEHLER and not db().execute(
                    "SELECT 1 FROM stunden WHERE maschine_id=? AND datum>=?",
                    (m["id"], ab.isoformat())).fetchone():
                januar_offen.append(m)

    # Symbol hinten an jeder Maschine: rot ! (abgelaufen/überfällig) > orange ! (fällig) > blau i (Stand eintragen)
    zeichen, rang = {}, {"info": 1, "warn": 2, "rot": 3}
    def merken(mid_, klasse, text):
        z = zeichen.setdefault(mid_, {"klasse": klasse, "gruende": []})
        z["gruende"].append(text)
        if rang[klasse] > rang[z["klasse"]]:
            z["klasse"] = klasse
    for m, _ in faellig:
        merken(m["id"], "warn", "Kundendienst fällig")
    for m, t in tuev_liste:
        merken(m["id"], "rot" if t["klasse"] == "rot" else "warn", t["titel"])
    for m in januar_offen:
        merken(m["id"], "rot" if erinnerung == "rot" else "info", f"{jahr_vorher} eintragen")
    for z in zeichen.values():
        z["text"] = " · ".join(z["gruende"])
    return page("""
<header>
  {% if update_da %}<a href="/einstellungen#updates" title="Version {{update_da}}" style="align-self:flex-start;display:inline-block;background:#F5C518;color:#3A2E00;font-size:13px;font-weight:600;border-radius:999px;padding:3px 12px;text-decoration:none;margin-bottom:2px">⬆︎ Update verfügbar</a>{% endif %}
  <div class="row between" style="align-items:center"><div>{% if betrieb %}<div style="font-size:15px;font-weight:600;opacity:.8;margin-bottom:-6px">{{ betrieb }}</div>{% endif %}<h1 style="margin:0;line-height:52px">Maschinen</h1></div><a href="/neu" aria-label="Neue Maschine" style="display:flex;align-items:center;justify-content:center;width:52px;height:52px;flex:none"><img src="/bild/neu.png?v=18" alt="" style="width:52px;height:52px;display:block"></a></div>
  <form method="get" style="margin-top:14px;position:relative" autocomplete="off"><input name="q" id="suche" value="{{q}}" placeholder="Maschine, Arbeit oder Teil suchen" autocomplete="off" autocorrect="off" spellcheck="false">
    <div id="vorschlag" hidden style="position:absolute;left:0;right:0;top:calc(100% + 4px);z-index:20;background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:0 8px 24px rgba(0,0,0,.25);overflow:hidden;max-height:60vh;overflow-y:auto"></div></form>
  <script>
  (function(){
    var feld = document.getElementById('suche'), box = document.getElementById('vorschlag'), timer = null, nr = 0;
    var farbe = {Maschine: '#24452E', Arbeit: '#1F3F66', Teil: '#8A4B08'};
    function esc(t){ return String(t).replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }
    function zeigen(liste){
      if (!liste.length) { box.innerHTML = '<div style="padding:12px 14px;color:var(--muted);font-size:14px">Nichts gefunden – Enter sucht trotzdem.</div>'; box.hidden = false; return; }
      box.innerHTML = liste.map(function(v){
        return '<a href="' + v.url + '" style="display:flex;gap:10px;align-items:center;padding:10px 14px;border-bottom:1px solid var(--line2);color:var(--fg);text-decoration:none">'
          + '<span style="font-size:11px;font-weight:700;color:#fff;background:' + farbe[v.art] + ';border-radius:6px;padding:2px 6px;flex:none">' + v.art + '</span>'
          + '<span style="min-width:0"><span style="display:block;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">' + esc(v.text) + '</span>'
          + (v.zusatz ? '<span style="display:block;font-size:13px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">' + esc(v.zusatz) + '</span>' : '')
          + '</span></a>';
      }).join('');
      box.hidden = false;
    }
    feld.addEventListener('input', function(){
      clearTimeout(timer);
      var q = feld.value.trim();
      if (q.length < 2) { box.hidden = true; return; }
      timer = setTimeout(function(){
        var meine = ++nr;
        fetch('/vorschlaege?q=' + encodeURIComponent(q), {credentials: 'same-origin'})
          .then(function(r){ return r.json(); })
          .then(function(l){ if (meine === nr && feld.value.trim()) zeigen(l); })
          .catch(function(){});
      }, 200);
    });
    document.addEventListener('click', function(e){ if (!e.target.closest('#vorschlag') && e.target !== feld) box.hidden = true; });
    feld.addEventListener('keydown', function(e){ if (e.key === 'Escape') box.hidden = true; });
  })();
  </script>
</header>
<main>
  {% if faellig %}
  <div class="hint warn" style="padding-left:60px;position:relative"><img src="/bild/wartung.png?v=18" alt="" style="position:absolute;left:8px;top:50%;transform:translateY(-50%);width:42px;height:42px"><b>Kundendienst fällig</b><span>Bei {{ faellig|length }} {{ 'Maschine' if faellig|length == 1 else 'Maschinen' }}.</span></div>
  {% endif %}
  {% set tuev_rot = tuev_liste|selectattr('1.klasse', 'equalto', 'rot')|list %}{% set tuev_bald = tuev_liste|rejectattr('1.klasse', 'equalto', 'rot')|list %}
  {% if tuev_rot %}<div class="hint rot"><b>TÜV abgelaufen</b><span>Bei {{ tuev_rot|length }} {{ 'Fahrzeug' if tuev_rot|length == 1 else 'Fahrzeugen' }}.</span></div>{% endif %}
  {% if tuev_bald %}<div class="hint warn"><b>TÜV bald fällig</b><span>Bei {{ tuev_bald|length }} {{ 'Fahrzeug' if tuev_bald|length == 1 else 'Fahrzeugen' }}.</span></div>{% endif %}
  {% if januar_offen %}
  <div class="hint {{ 'rot' if erinnerung == 'rot' else 'info' }}"><b>{{jahr_vorher}} eintragen{% if erinnerung == 'rot' %} – überfällig{% endif %}</b>
    <span>Noch bei {{ januar_offen|length }} {{ 'Maschine' if januar_offen|length == 1 else 'Maschinen' }} offen.</span></div>
  {% endif %}
  {% for titel, liste in gruppen %}{% if liste %}
  <div class="list">
    <div class="label">{{titel}} ({{liste|length}})</div>
    {% for m in liste %}
    <a class="card" href="/m/{{m.id}}">
      <img class="bild{{ ' foto-symbol' if ist_foto_symbol(m) }}" src="{{ symbol_src(m) }}" alt="">
      <div class="grow">
        <div class="t">{{m.name}}</div>
        <div class="s">{{ untertitel(m, w[m.id]) }}</div>
      </div>
      {% if m.offen or m.arb_offen %}<div style="display:flex;flex-direction:column;align-items:flex-end;gap:4px;flex:none">
        {% if m.offen %}<span class="badge bestellt">{{m.offen}} {{ 'Teil' if m.offen==1 else 'Teile' }} offen</span>{% endif %}
        {% if m.arb_offen %}<span class="badge bestellt">{{m.arb_offen}} {{ 'Arbeit' if m.arb_offen==1 else 'Arbeiten' }} offen</span>{% endif %}
      </div>{% endif %}
      {% set z = zeichen.get(m.id) %}{% if z %}<span class="stand-i si-{{ z.klasse }}" title="{{ z.text }}" aria-label="{{ z.text }}">{{ 'i' if z.klasse == 'info' else '!' }}</span>{% endif %}
    </a>
    {% endfor %}
  </div>
  {% endif %}{% endfor %}
  {% if treffer_arb %}<div class="list"><div class="label">Arbeiten mit „{{q}}“ ({{treffer_arb|length}})</div>
    {% for r in treffer_arb %}<a class="card" href="/m/{{r.maschine_id}}{% if not r.erledigt %}#a{{r.id}}{% endif %}"><div class="grow"><div class="t" style="font-size:15px">{{r.beschreibung}}</div>
      <div class="s">{{r.mname}} · {% if r.erledigt %}erledigt {{r.datum|datum}}{% else %}offen{% endif %}</div></div></a>{% endfor %}</div>{% endif %}
  {% if treffer_teil %}<div class="list"><div class="label">Teile mit „{{q}}“ ({{treffer_teil|length}})</div>
    {% for t in treffer_teil %}<a class="card" href="/m/{{t.maschine_id}}#t{{t.id}}"><div class="grow"><div class="t" style="font-size:15px">{{t.name}}</div>
      <div class="s">{{t.mname}}{% if t.nummer %} · Nr. {{t.nummer}}{% endif %}{% if t.lieferant %} · {{t.lieferant}}{% endif %}</div></div>
      <span class="badge {{t.status}}">{{t.status}}</span></a>{% endfor %}</div>{% endif %}
  {% if q and not rows and not treffer_arb and not treffer_teil %}<p>Nichts gefunden zu „{{q}}“.</p>
  {% elif not rows and not q %}<p>Noch keine Maschinen. Tipp oben auf „+“.</p>{% endif %}
  <div class="row" style="gap:10px;align-items:stretch">
    <a class="btn dark grow" href="/teile" style="flex:1 1 0;min-width:0"><img src="/bild/teile.png?v=18" alt="" style="width:34px;height:34px;margin-left:-6px"> Offene Teile ({{offen_gesamt}})</a>
    <a class="btn dark grow" href="/arbeiten" style="flex:1 1 0;min-width:0"><img src="/bild/wartung.png?v=18" alt="" style="width:34px;height:34px;margin-left:-6px"> Offene Arbeiten ({{arbeiten_offen}})</a>
  </div>
  <div style="text-align:center;color:var(--muted);font-size:13px">Angemeldet als <b>{{ g.user.name }}</b></div>
  <div class="seg" id="thema" style="grid-template-columns:repeat(3,minmax(0,1fr))">
    <label><input type="radio" name="thema" value=""><span>Automatisch</span></label>
    <label><input type="radio" name="thema" value="light"><span>☀︎ Hell</span></label>
    <label><input type="radio" name="thema" value="dark"><span>☾ Dunkel</span></label>
  </div>
  <script>
  (function(){
    var t=''; try{t=localStorage.getItem('maschinen-theme')||''}catch(e){}
    document.querySelector('#thema input[value="'+t+'"]').checked=true;
    document.querySelectorAll('#thema input').forEach(function(r){r.onchange=function(){
      try{ r.value?localStorage.setItem('maschinen-theme',r.value):localStorage.removeItem('maschinen-theme') }catch(e){}
      var d = r.value==='dark' || (!r.value && matchMedia('(prefers-color-scheme: dark)').matches);
      if(d) document.documentElement.dataset.theme='dark'; else delete document.documentElement.dataset.theme;
    }});
  })();
  </script>
  <div class="row" style="justify-content:center;gap:18px;flex-wrap:wrap">
    <a href="/passwort" style="color:var(--muted);font-size:14px;padding:8px">Mein Konto</a>
    {% if g.user.admin %}<a href="/benutzer" style="color:var(--muted);font-size:14px;padding:8px">Benutzer</a>
    <a href="/einstellungen" style="color:var(--muted);font-size:14px;padding:8px">Einstellungen</a>{% endif %}
    <a href="/logout" style="color:var(--muted);font-size:14px;padding:8px">Abmelden</a></div>
</main>""", rows=rows, gruppen=gruppen, q=q, betrieb=meta_get("betrieb").strip(), treffer_arb=treffer_arb, treffer_teil=treffer_teil, offen_gesamt=offen_gesamt, kennung=kennung,
                w=w, faellig=faellig, tuev_liste=tuev_liste, arbeiten_offen=arbeiten_offen, untertitel=untertitel, januar_offen=januar_offen, zeichen=zeichen, jahr_vorher=jahr_vorher, erinnerung=erinnerung, std=std,
                update_da=(version_de(meta_get("update_neu")) if g.user["admin"] and meta_get("update_neu")
                           and version_zahl(meta_get("update_neu")) > version_zahl(VERSION) else ""))


# ---------- Neue Maschine / Bearbeiten ----------
FORM = """
<header><a class="back" href="{{zurueck}}">‹ Abbrechen</a><h1>{{titel}}</h1></header>
<main>
<form class="karten" method="post" enctype="multipart/form-data">
<div class="karte">
  <div class="kt">Symbol</div>
  <div class="f" style="font-size:14px;font-weight:600">Kategorie: <span id="kat-name" style="font-weight:600;color:var(--accent)"></span></div>
  <div class="seg symbole">
    {% for k, t in kategorien.items() %}<label title="{{t}}"><input type="radio" name="kategorie" value="{{k}}" data-name="{{t}}" {% if kat==k %}checked{% endif %} onchange="umschalten()"><span><img src="/bild/{{ kat_bild[k] }}.png?v=18" alt="{{t}}"></span></label>{% endfor %}
  </div>
  {% for kk, liste in arten.items() %}<div class="f-art" data-kat="{{kk}}">
    <div class="f" style="font-size:14px;font-weight:600;margin-top:10px">Art: <span class="art-name" style="font-weight:600;color:var(--accent)"></span></div>
    <div class="seg symbole" style="grid-template-columns:repeat({{ [liste|length, 4]|min }},minmax(0,1fr))">
      {% set gew = art if kat == kk and art in liste else (liste|list)[0] %}
      {% for k, t in liste.items() %}<label title="{{t}}"><input type="radio" name="art_{{kk}}" value="{{k}}" data-name="{{t}}" {% if gew==k %}checked{% endif %} onchange="umschalten()"><span><img src="/bild/{{k}}.png?v=18" alt="{{t}}"></span></label>{% endfor %}
    </div>
  </div>{% endfor %}
  <div class="f" style="font-size:14px;font-weight:600;margin-top:14px">Foto der Maschine</div>
  <div class="row" style="gap:12px;align-items:center;margin-top:6px">
    <img id="mfoto-vorschau" src="{{ '/mbild/' ~ m.id ~ '?v=' ~ m.foto[:16] if m and m.foto else '' }}" alt="" style="width:64px;height:64px;border-radius:50%;object-fit:cover;{{ '' if m and m.foto else 'display:none;' }}box-shadow:0 0 0 3px rgb(98,122,100)">
    <label class="btn dark" style="cursor:pointer;margin:0">📷 {{ 'Foto ändern' if m and m.foto else 'Foto aufnehmen' }}<input type="file" name="mfoto" id="mfoto" accept="image/*" style="display:none"></label>
  </div>
  <label class="row" style="gap:8px;margin-top:10px;font-size:15px"><input type="checkbox" name="foto_symbol" value="1" {{ 'checked' if m and m.foto_symbol }} style="width:22px;height:22px"> Foto als Symbol verwenden</label>
  {% if m and m.foto %}<label class="row" style="gap:8px;margin-top:6px;font-size:15px"><input type="checkbox" name="foto_weg" value="1" style="width:22px;height:22px"> Foto entfernen</label>{% endif %}
  <script>
  { const inp = document.getElementById('mfoto'), vs = document.getElementById('mfoto-vorschau');
    inp.addEventListener('change', () => {           /* am Handy verkleinern, damit es schnell hochlädt */
      const d = inp.files && inp.files[0]; if (!d) return;
      const img = new Image(), url = URL.createObjectURL(d);
      img.onload = () => {
        try {
          const max = 1200, f = Math.min(1, max / Math.max(img.width, img.height));
          const c = document.createElement('canvas'); c.width = Math.round(img.width * f); c.height = Math.round(img.height * f);
          c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
          c.toBlob(b => { try { if (b) { const dt = new DataTransfer(); dt.items.add(new File([b], 'maschine.jpg', {type: 'image/jpeg'})); inp.files = dt.files; } } catch (e) {} }, 'image/jpeg', 0.85);
          vs.src = c.toDataURL('image/jpeg', 0.6); vs.style.display = 'block';
        } catch (e) { vs.src = url; vs.style.display = 'block'; }
      };
      img.src = url;
    });
  }
  </script>
</div>
<div class="karte">
  <div class="kt">Angaben</div>
  <label class="f">Name<input name="name" required value="{{m.name if m else ''}}"></label>
  <label class="f" id="f-kz">Kennzeichen<input name="kennzeichen" value="{{m.kennzeichen if m else ''}}" placeholder="z. B. BKS-AB 123" autocapitalize="characters" autocomplete="off" style="text-transform:uppercase"></label>
  {% if not m %}<div class="row" id="f-stand">
    <label class="f grow"><span id="f-stand-t">Aktueller Stundenstand</span><input name="stand" inputmode="decimal" placeholder="z. B. 4950"></label>
    <label class="f grow" id="f-km0">Kilometer (optional)<input name="km" inputmode="decimal" placeholder="z. B. 12500"></label></div>{% endif %}
  <label class="f" id="f-nr">Serien- oder Inventarnummer<input name="nummer" value="{{m.nummer if m else ''}}" placeholder="z. B. AG-03"></label>
  <label class="f">Typ<input name="typ" value="{{m.typ if m else ''}}" placeholder="z. B. Traktor, Stapler, Mulcher"></label>
</div>
<div class="karte" id="f-tuev">
  <div class="kt">TÜV</div>
  <label class="f">Nächster TÜV – Monat und Jahr <span class="muted">(leer lassen = keine Erinnerung)</span><input type="month" name="tuev" value="{{ m.tuev[:7] if m and m.tuev else '' }}"></label>
</div>
<div class="karte">
    <div class="kt">Kundendienst-Erinnerung</div>
    <div class="muted" style="margin-top:-6px">Leer lassen = keine Erinnerung</div>
    <div class="row">
      <label class="f grow" id="f-iv"><span id="f-iv-t">Alle … Stunden</span><input name="kd_intervall" inputmode="decimal" value="{{ std(m.kd_intervall) if m and m.kd_intervall else '' }}" placeholder="z. B. 500"></label>
      <label class="f grow">Alle … Monate<input name="kd_monate" inputmode="numeric" value="{{ m.kd_monate if m and m.kd_monate else '' }}" placeholder="z. B. 12"></label>
    </div>
    <label class="f">Oder fester Termin: nächster Kundendienst am<input type="date" name="kd_datum" value="{{ m.kd_datum if m and m.kd_datum else '' }}"></label>
    <div class="muted" id="f-iv-h">Stunden/km: fällig bei festen Marken, z. B. bei 500: 500, 1.000, 1.500 … Monate zählen ab dem letzten Kundendienst. Der feste Termin springt nach dem Kundendienst ein Jahr weiter. Was zuerst erreicht ist, zählt.</div>
  </div>
<div class="karte" id="f-oel">
    <div class="kt">Öl</div>
    <label class="row" style="font-size:15px;font-weight:600;min-height:40px"><input type="checkbox" name="oel" {% if oel %}checked{% endif %} style="width:24px;height:24px;height:24px"> Hat Öl – Ölwechsel eintragen</label>
    <label class="f">Welches Öl?<input name="oelname" value="{{ oel.name if oel else 'Getriebeöl' }}"></label>
  </div>
<div class="karte">
  <div class="kt">Notiz</div>
  <label class="f"><textarea name="notiz" placeholder="z. B. Baujahr, Ölsorte, Reifengröße">{{ (m.notiz or '') if m else '' }}</textarea></label>
</div>
  <button class="btn" style="width:100%">Speichern</button>
</form>
<div style="height:calc(90px + env(safe-area-inset-bottom))"></div>
</main>
<script>
function umschalten(){
  var kr = document.querySelector('input[name=kategorie]:checked'), k = kr.value;
  document.getElementById('kat-name').textContent = kr.dataset.name;
  document.querySelectorAll('.f-art').forEach(function(b){
    b.style.display = b.dataset.kat === k ? '' : 'none';
    var ar = b.querySelector('input:checked'); b.querySelector('.art-name').textContent = ar ? ar.dataset.name : '';
  });
  var zaehler = (k === 'selbst' || k === 'fzg'), car = (k === 'fzg');
  var zeig = function(id, an, art){ var e = document.getElementById(id); if (e) e.style.display = an ? (art || '') : 'none'; };
  zeig('f-kz', k !== 'anbau');
  zeig('f-nr', k === 'anbau');
  zeig('f-oel', k === 'anbau' || k === 'anh', 'flex');
  zeig('f-tuev', k !== 'anbau');
  zeig('f-iv', zaehler);
  document.getElementById('f-iv-t').textContent = car ? 'Alle … Kilometer' : 'Alle … Stunden';
  document.querySelector('input[name=kd_intervall]').placeholder = car ? 'z. B. 30000' : 'z. B. 500';
  var st = document.getElementById('f-stand');
  if (st) {
    zeig('f-stand', zaehler, 'flex');
    zeig('f-km0', k === 'selbst');
    document.getElementById('f-stand-t').textContent = car ? 'Aktueller Kilometerstand' : 'Aktueller Stundenstand';
    st.querySelector('input[name=stand]').placeholder = car ? 'z. B. 148300' : 'z. B. 4950';
  }
}
umschalten();
</script>"""

def oel_zeile(mid):
    for x in db().execute("SELECT * FROM wechsel WHERE maschine_id=? ORDER BY id", (mid,)).fetchall():
        if x["name"].lower().endswith("öl"):
            return x
    return None

def oel_speichern(mid, kategorie):
    """Anbaugerät: Haken 'Hat Öl' -> eigene Wechsel-Zeile (z. B. Getriebeöl)"""
    if kategorie not in MIT_OEL_HAKEN:
        return
    o = oel_zeile(mid)
    name = request.form.get("oelname", "").strip() or "Getriebeöl"
    if request.form.get("oel"):
        if o:
            db().execute("UPDATE wechsel SET name=? WHERE id=?", (name, o["id"]))
        else:
            db().execute("INSERT INTO wechsel(maschine_id,name) VALUES(?,?)", (mid, name))
    elif o and darf_loeschen():
        db().execute("DELETE FROM wechsel WHERE id=?", (o["id"],))
        db().execute("UPDATE reparatur SET wechsel_id=NULL WHERE wechsel_id=?", (o["id"],))
        db().execute("UPDATE teil SET wechsel_id=NULL WHERE wechsel_id=?", (o["id"],))

def datum_feld(name):
    v = (request.form.get(name) or "").strip()
    try:
        return datetime.date.fromisoformat(v).isoformat()
    except ValueError:
        return None

def monat_feld(name):
    """'2027-03' (oder ein volles Datum) -> '2027-03'"""
    v = (request.form.get(name) or "").strip()[:7]
    try:
        datetime.date.fromisoformat(v + "-01")
        return v
    except ValueError:
        return None

def intervall_daten():
    iv, mon = zahl(request.form.get("kd_intervall")), zahl(request.form.get("kd_monate"))
    kat = request.form.get("kategorie")
    return (iv if iv and iv > 0 and kat in MIT_ZAEHLER else None, int(mon) if mon and mon > 0 else None,
            datum_feld("kd_datum"), monat_feld("tuev") if kat in MIT_TUEV else None)

def form_daten():
    f = request.form
    return (f["name"], f.get("kategorie", "selbst") if f.get("kategorie") in KATEGORIEN else "selbst", f.get("kennzeichen", "").strip().upper(),
            f.get("nummer", ""), f.get("typ", ""), f.get("notiz", ""))

def maschinen_foto_speichern(mid):
    """Foto der Maschine speichern, entfernen und „als Symbol“ setzen. Gibt Fehlertext oder None."""
    f = request.form
    alt = db().execute("SELECT foto FROM maschine WHERE id=?", (mid,)).fetchone()
    alt = alt["foto"] if alt else None
    datei = request.files.get("mfoto")
    daten = datei.read() if datei else b""
    neu = None
    if daten:
        if daten[:3] == b"\xff\xd8\xff":
            endung = "jpg"
        elif daten[:8] == b"\x89PNG\r\n\x1a\n":
            endung = "png"
        else:
            return "Das Foto konnte nicht gelesen werden (nur JPG oder PNG)."
        os.makedirs(FOTOS, exist_ok=True)
        neu = f"m{mid}_{int(time.time())}_{secrets.token_hex(4)}.{endung}"
        with open(os.path.join(FOTOS, neu), "wb") as fh:
            fh.write(daten)
    if neu or f.get("foto_weg"):
        if alt:
            try:
                os.remove(os.path.join(FOTOS, os.path.basename(alt)))
            except OSError:
                pass
        db().execute("UPDATE maschine SET foto=? WHERE id=?", (neu, mid))
    db().execute("UPDATE maschine SET foto_symbol=? WHERE id=?", (1 if f.get("foto_symbol") else 0, mid))
    return None

def art_speichern(mid, kat):
    art = request.form.get("art")
    art = request.form.get("art_" + kat)
    db().execute("UPDATE maschine SET art=? WHERE id=?", (art if art in ARTEN.get(kat, {}) else None, mid))

@app.route("/neu", methods=["GET", "POST"])
def neu():
    if request.method == "POST":
        daten = form_daten()
        cur = db().execute("INSERT INTO maschine(name,kategorie,kennzeichen,nummer,typ,notiz,kd_intervall,kd_monate,kd_datum,tuev) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           daten + intervall_daten())
        standard = {"selbst": WECHSEL_STANDARD, "fzg": WECHSEL_FAHRZEUG}.get(daten[1], [])
        if standard:
            for n in standard:
                db().execute("INSERT INTO wechsel(maschine_id,name) VALUES(?,?)", (cur.lastrowid, n))
        oel_speichern(cur.lastrowid, daten[1])
        art_speichern(cur.lastrowid, daten[1])
        maschinen_foto_speichern(cur.lastrowid)
        z = zahl(request.form.get("stand"))
        if z is not None and daten[1] in MIT_ZAEHLER:     # Stand gleich beim Anlegen
            db().execute("INSERT INTO stunden(maschine_id,datum,stand) VALUES(?,?,?)",
                         (cur.lastrowid, datetime.date.today().isoformat(), z))
        k = zahl(request.form.get("km"))
        if k is not None and daten[1] == "selbst":        # Kilometer (z. B. Quad)
            db().execute("INSERT INTO km_stand(maschine_id,datum,km,von) VALUES(?,?,?,wer())",
                         (cur.lastrowid, datetime.date.today().isoformat(), k))
        db().commit()
        return redirect(f"/m/{cur.lastrowid}")
    return page(FORM, m=None, kat="selbst", art=None, titel="Neue Maschine", zurueck="/", oel=None,
                kategorien=KATEGORIEN, kat_bild=KAT_BILD, arten=ARTEN)

@app.route("/m/<int:mid>/bearbeiten", methods=["GET", "POST"])
def bearbeiten(mid):
    m = db().execute("SELECT * FROM maschine WHERE id=?", (mid,)).fetchone() or abort(404)
    if request.method == "POST":
        db().execute("UPDATE maschine SET name=?,kategorie=?,kennzeichen=?,nummer=?,typ=?,notiz=?,kd_intervall=?,kd_monate=?,kd_datum=?,tuev=? WHERE id=?",
                     form_daten() + intervall_daten() + (mid,))
        oel_speichern(mid, form_daten()[1])
        art_speichern(mid, form_daten()[1])
        fehler = maschinen_foto_speichern(mid)
        db().commit()
        if fehler:
            return fehlerseite(400, "Foto", fehler)
        return redirect(f"/m/{mid}")
    return page(FORM, m=m, kat=m["kategorie"], art=m["art"], titel="Bearbeiten", zurueck=f"/m/{mid}", oel=oel_zeile(mid),
                kategorien=KATEGORIEN, kat_bild=KAT_BILD, arten=ARTEN)


# ---------- Detailseite ----------
def foto_speichern(rid, d):
    """Speichert ein hochgeladenes Foto zu einer Arbeit. Gibt Fehlertext oder None zurück."""
    daten = d.read() if d else b""
    if not daten:
        return None
    if daten[:3] == b"\xff\xd8\xff":
        endung = "jpg"
    elif daten[:8] == b"\x89PNG\r\n\x1a\n":
        endung = "png"
    else:
        return "Kein Foto (nur JPG oder PNG)."
    os.makedirs(FOTOS, exist_ok=True)
    name = f"{int(time.time())}_{secrets.token_hex(4)}.{endung}"
    with open(os.path.join(FOTOS, name), "wb") as fh:
        fh.write(daten)
    db().execute("INSERT INTO foto(rep_id,datei,datum,von) VALUES(?,?,?,wer())", (rid, name, datetime.date.today().isoformat()))
    return None

@app.route("/mbild/<int:mid>")
def maschinen_bild(mid):
    m = db().execute("SELECT foto FROM maschine WHERE id=?", (mid,)).fetchone()
    if not m or not m["foto"]:
        abort(404)
    pfad = os.path.join(FOTOS, os.path.basename(m["foto"]))
    if not os.path.exists(pfad):
        abort(404)
    return send_file(pfad, mimetype="image/png" if pfad.endswith(".png") else "image/jpeg", max_age=86400 * 30)

@app.route("/m/<int:mid>/druck")
def druck(mid):
    """Saubere Arbeitsliste zum Ausdrucken – z. B. für die Werkstatt."""
    if not darf_drucken():
        abort(403)
    m = db().execute("SELECT * FROM maschine WHERE id=?", (mid,)).fetchone()
    if not m:
        abort(404)
    arbeiten = db().execute("SELECT * FROM reparatur WHERE maschine_id=? AND erledigt=0 ORDER BY id", (mid,)).fetchall()
    punkte = {}
    for p_ in db().execute("""SELECT p.* FROM punkt p JOIN reparatur r ON r.id=p.rep_id
                              WHERE r.maschine_id=? AND r.erledigt=0 ORDER BY p.id""", (mid,)):
        punkte.setdefault(p_["rep_id"], []).append(p_)
    teile = db().execute("""SELECT * FROM teil WHERE maschine_id=? AND status!='erhalten' ORDER BY name""", (mid,)).fetchall()
    fotos = {}
    for fo in db().execute("""SELECT f.* FROM foto f JOIN reparatur r ON r.id=f.rep_id
                              WHERE r.maschine_id=? AND r.erledigt=0 ORDER BY f.id""", (mid,)):
        fotos.setdefault(fo["rep_id"], []).append(fo)
    teile_je, teile_frei = {}, []
    offen_ids = {a["id"] for a in arbeiten}
    for t in teile:
        (teile_je.setdefault(t["rep_id"], []) if t["rep_id"] in offen_ids else teile_frei).append(t)
    w = wartung(mid)
    return render_template_string("""<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Arbeitsliste {{ m.name }}</title>
<style>
  *{box-sizing:border-box} body{font:15px/1.4 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:#111;background:#fff;margin:0;padding:24px;max-width:800px;margin:auto}
  .leiste{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:18px;padding:12px;background:#F4F3EE;border-radius:12px;align-items:center}
  .leiste a,.leiste button{font:inherit;font-weight:600;padding:10px 16px;border-radius:10px;border:none;cursor:pointer;text-decoration:none}
  .leiste button{background:#24452E;color:#fff} .leiste a{background:#fff;color:#24452E;border:1px solid #C9C6BA}
  .leiste .hinweis{flex-basis:100%;font-size:13px;color:#5B6157}
  h1{font-size:24px;margin:0} .kopf{display:flex;justify-content:space-between;align-items:flex-start;border-bottom:2px solid #111;padding-bottom:10px;margin-bottom:14px;gap:12px}
  .kopf img{width:56px;height:56px} .daten{font-size:14px;color:#333;margin-top:4px}
  table.info{border-collapse:collapse;width:100%;margin-bottom:16px;font-size:14px} table.info td{border:1px solid #999;padding:6px 8px;vertical-align:top} table.info td.l{width:34%;background:#f3f3f3;font-weight:600}
  h2{font-size:17px;margin:18px 0 8px;border-bottom:1px solid #999;padding-bottom:3px}
  .arbeit{border:1px solid #999;border-radius:6px;padding:8px 10px;margin-bottom:8px;break-inside:avoid;display:flex;gap:10px}
  .kasten{width:18px;height:18px;border:1.5px solid #111;flex:none;margin-top:2px;border-radius:3px}
  .kasten.ja{background:#111}
  .titel{font-weight:600;font-size:16px} .klein{font-size:13px;color:#444}
  ul{margin:6px 0 0;padding-left:0;list-style:none} li{display:flex;gap:8px;margin:3px 0;font-size:14px} li .kasten{width:14px;height:14px}
  .linien div{border-bottom:1px solid #999;height:30px}
  .unterschrift{display:flex;gap:30px;margin-top:30px} .unterschrift div{flex:1;border-top:1px solid #111;padding-top:4px;font-size:13px;color:#444}
  .mit{display:flex;align-items:center;gap:6px;font-size:13px;color:#5B6157;white-space:nowrap}
  .aus{opacity:.35}
  .bilder{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px} .bild{display:flex;flex-direction:column;gap:4px} .bild select{font:inherit;font-size:13px;padding:4px}
  .verweis{display:none;font-size:13px;font-style:italic;color:#444} .bild.gross img{display:none} .bild.gross .verweis{display:block}
  .seite{display:none} .seite.an{display:block;margin-top:24px;border-top:2px dashed #999;padding-top:12px}
  .seite h3{font-size:17px;margin:0 0 8px} .seite img{width:100%;max-height:240mm;object-fit:contain;display:block} .bilder img{height:150px;max-width:220px;object-fit:cover;border:1px solid #999;border-radius:4px}
  body.ohnefotos .bilder{display:none}
  @media print{ body{padding:0;max-width:none;font-size:13px} .leiste,.mit{display:none!important} .aus{display:none!important}
    .seite.an{break-before:page;page-break-before:always;border:none;margin:0;padding:0} body.ohnefotos .seite{display:none!important} @page{size:A4;margin:14mm} }
</style></head><body>
<div class="leiste">
  <button onclick="window.print()">🖨 Drucken</button>
  <a href="/m/{{ m.id }}">‹ Zurück</a>
  {% if fotos %}<label style="display:flex;align-items:center;gap:6px;font-weight:600;color:#24452E"><input type="checkbox" checked onchange="document.body.classList.toggle('ohnefotos',!this.checked)" style="width:20px;height:20px"> Alle Fotos mitdrucken</label>{% endif %}
  <span class="hinweis">Mit den Häkchen rechts wählst du, welche Arbeiten auf den Zettel kommen. Am iPhone: Drucken → oben „Teilen“ → als PDF sichern oder per WhatsApp/Mail schicken.</span>
</div>
<div class="kopf">
  <div><h1>Arbeitsliste: {{ m.name }}</h1>
    <div class="daten">{{ [kennung(m), m.typ]|select|join(' · ') }}</div></div>
  <img src="/apple-touch-icon.png?v=18" alt="">
</div>
<table class="info">
  <tr><td class="l">Datum</td><td>{{ heute }}</td></tr>
  {% if m.kategorie in ('selbst','fzg') %}<tr><td class="l">{{ 'Kilometerstand' if m.kategorie=='fzg' else 'Betriebsstunden' }}</td><td>{{ std(w.aktuell) if w.aktuell is not none else '' }}{% if w.aktuell is not none %} {{ 'km' if m.kategorie=='fzg' else 'Std.' }}{% endif %}&nbsp;</td></tr>{% endif %}
  {% if w.kd %}<tr><td class="l">Letzter Kundendienst</td><td>{{ w.kd.datum|datum }}{% if w.kd_stand is not none %} bei {{ std(w.kd_stand) }} {{ 'km' if m.kategorie=='fzg' else 'Std.' }}{% endif %}</td></tr>{% endif %}
  {% if w.faellig %}<tr><td class="l">Kundendienst</td><td><b>fällig</b>{% if w.naechster is not none %} (bei {{ std(w.naechster) }}){% endif %}</td></tr>{% endif %}
  {% if tuev %}<tr><td class="l">TÜV</td><td>{{ tuev.titel }} – {{ tuev.text }}</td></tr>{% endif %}
</table>

<h2>Zu erledigen (<span id="anzahl">{{ arbeiten|length + (1 if w.faellig else 0) }}</span>)</h2>
{% if w.faellig %}<div class="arbeit"><span class="kasten"></span><div class="grow" style="flex:1"><div class="titel">Kundendienst</div></div>
  <label class="mit"><input type="checkbox" checked onchange="this.closest('.arbeit').classList.toggle('aus',!this.checked);document.querySelectorAll('.seite[data-a=&quot;'+this.closest('.arbeit').dataset.a+'&quot;]').forEach(function(x){x.classList.toggle('aus',!this.checked)},this);document.getElementById('anzahl').textContent=document.querySelectorAll('.arbeit > .mit input:checked').length"> mitdrucken</label></div>{% endif %}
{% for a in arbeiten %}
<div class="arbeit" data-a="{{ a.id }}"><span class="kasten"></span><div style="flex:1">
  <div class="titel">{{ a.beschreibung }}</div>
  {% if a.von or a.datum %}<div class="klein">eingetragen{% if a.datum %} am {{ a.datum|datum }}{% endif %}{% if a.von %} von {{ a.von }}{% endif %}</div>{% endif %}
  {% set pl = punkte.get(a.id, []) %}{% if pl %}<ul>{% for p in pl %}<li><span class="kasten {{ 'ja' if p.erledigt }}"></span>{{ p.text }}</li>{% endfor %}</ul>{% endif %}
  {% set fl = fotos.get(a.id, []) %}{% if fl %}<div class="bilder">{% for fo in fl %}<div class="bild" id="b{{ fo.id }}"><img src="/foto/{{ fo.id }}" alt="Foto">
    <span class="verweis">Foto {{ fo.id }}: siehe eigene Seite</span>
    <select class="mit" onchange="fotoArt({{ fo.id }}, this.value)"><option value="klein">Klein drucken</option><option value="gross">Ganze Seite</option><option value="beide">Klein + ganze Seite</option><option value="aus">Nicht drucken</option></select></div>{% endfor %}</div>{% endif %}
  {% set tl = teile_je.get(a.id, []) %}{% if tl %}<div class="klein" style="margin-top:6px"><b>Teile:</b> {% for t in tl %}{{ t.name }}{% if t.nummer %} (Nr. {{ t.nummer }}){% endif %} – {{ t.status }}{% if not loop.last %}; {% endif %}{% endfor %}</div>{% endif %}
</div><label class="mit"><input type="checkbox" checked onchange="this.closest('.arbeit').classList.toggle('aus',!this.checked);document.querySelectorAll('.seite[data-a=&quot;'+this.closest('.arbeit').dataset.a+'&quot;]').forEach(function(x){x.classList.toggle('aus',!this.checked)},this);document.getElementById('anzahl').textContent=document.querySelectorAll('.arbeit > .mit input:checked').length"> mitdrucken</label></div>
{% endfor %}
{% if not arbeiten and not w.faellig %}<p class="klein">Keine offenen Arbeiten.</p>{% endif %}

{% if teile_frei %}<h2>Weitere offene Teile</h2>
<ul>{% for t in teile_frei %}<li><span class="kasten"></span>{{ t.name }}{% if t.nummer %} (Nr. {{ t.nummer }}){% endif %}{% if t.lieferant %} · {{ t.lieferant }}{% endif %} – {{ t.status }}</li>{% endfor %}</ul>{% endif %}

<h2>Notizen</h2>
<div class="linien"><div></div><div></div><div></div><div></div></div>
<div class="unterschrift"><div>Datum</div><div>{{ 'Stand ' ~ ('km' if m.kategorie=='fzg' else 'Std.') if m.kategorie in ('selbst','fzg') else 'Erledigt von' }}</div><div>Unterschrift</div></div>
{% for a in arbeiten %}{% for fo in fotos.get(a.id, []) %}
<div class="seite" id="s{{ fo.id }}" data-a="{{ a.id }}"><h3>Foto {{ fo.id }} – {{ m.name }}: {{ a.beschreibung }}</h3><img src="/foto/{{ fo.id }}" alt="Foto"></div>{% endfor %}{% endfor %}
<script>
function fotoArt(id, art){
  var b = document.getElementById('b' + id), s = document.getElementById('s' + id);
  b.classList.toggle('aus', art === 'aus'); b.classList.toggle('gross', art === 'gross'); s.classList.toggle('an', art === 'gross' || art === 'beide');
}
</script>
</body></html>""", m=m, arbeiten=arbeiten, punkte=punkte, teile_je=teile_je, teile_frei=teile_frei, w=w,
        tuev=tuev_status(m), kennung=kennung, std=std, fotos=fotos, heute=datetime.date.today().strftime("%d.%m.%Y"))


@app.route("/m/<int:mid>/foto", methods=["POST"])
def foto_hoch(mid):
    rid = request.form.get("rid")
    if not db().execute("SELECT 1 FROM reparatur WHERE id=? AND maschine_id=?", (rid, mid)).fetchone():
        abort(404)
    d = request.files.get("foto")
    daten = d.read() if d else b""
    if daten[:3] == b"\xff\xd8\xff":
        endung = "jpg"
    elif daten[:8] == b"\x89PNG\r\n\x1a\n":
        endung = "png"
    else:
        return jsonify(ok=False, fehler="Kein Foto (nur JPG oder PNG)."), 400
    os.makedirs(FOTOS, exist_ok=True)
    name = f"{int(time.time())}_{secrets.token_hex(4)}.{endung}"
    with open(os.path.join(FOTOS, name), "wb") as fh:
        fh.write(daten)
    db().execute("INSERT INTO foto(rep_id,datei,datum,von) VALUES(?,?,?,wer())", (rid, name, datetime.date.today().isoformat()))
    db().commit()
    return jsonify(ok=True)

@app.route("/foto/<int:fid>")
def foto_zeigen(fid):
    f = db().execute("SELECT datei FROM foto WHERE id=?", (fid,)).fetchone()
    if not f or not os.path.exists(os.path.join(FOTOS, f["datei"])):
        abort(404)
    r = send_file(os.path.join(FOTOS, f["datei"]), max_age=86400 * 30)
    r.headers["Cache-Control"] = "private, max-age=2592000"
    return r

@app.route("/m/<int:mid>", methods=["GET", "POST"])
def maschine(mid):
    m = db().execute("SELECT * FROM maschine WHERE id=?", (mid,)).fetchone() or abort(404)
    if request.method == "POST":
        f = request.form
        art = f["art"]
        heute = datetime.date.today().isoformat()
        if art in LOESCH_AKTIONEN and not darf_loeschen():
            abort(403)                  # Löschen nur mit Freigabe
        # Zähler laufen nur vorwärts: kleinerer Stand als ein früher/gleichzeitig eingetragener wird abgelehnt
        if art in ("stunden", "kd", "wechsel", "einsatz_start", "einsatz_ende") and m["kategorie"] in MIT_ZAEHLER:
            d = f.get("datum") or heute
            ziel = "#einsatz" if art.startswith("einsatz") else "#stunden"
            z = zahl(f.get("stand"))
            if z is not None:
                vor = [(dd, st) for dd, st in staende(mid) if dd and dd <= d]
                if vor:
                    dd, st = max(vor, key=lambda x: x[1])
                    if z < st:
                        einheit = "km" if m["kategorie"] == "fzg" else "Std."
                        return redirect(f"/m/{mid}?fehler={'stand_e' if ziel == '#einsatz' else 'stand'}&v={std(st)}+{einheit}&vd={dd}{ziel}")
            k = zahl(f.get("km")) if art == "stunden" else None
            if k is not None:
                kv = db().execute("SELECT datum, km FROM km_stand WHERE maschine_id=? AND datum<=? ORDER BY km DESC LIMIT 1", (mid, d)).fetchone()
                if kv and k < kv["km"]:
                    return redirect(f"/m/{mid}?fehler=stand&v={std(kv['km'])}+km&vd={kv['datum']}#stunden")
        if art in ("arbeit", "rep") and f.get("merken") and f.get("beschreibung", "").strip():   # anlegen dürfen alle
            db().execute("INSERT OR IGNORE INTO vorlage(name) VALUES(?)", (f["beschreibung"].strip(),))
        if art == "arbeit":            # neue offene Arbeit (optional gleich mit Teilen)
            rid = db().execute("""INSERT INTO reparatur(maschine_id,datum,stand,beschreibung,erledigt,art)
                            VALUES(?,?,?,?,0,'arbeit')""", (mid, heute, "", f["beschreibung"])).lastrowid
            foto_speichern(rid, request.files.get("foto"))
            for zeile in punkte_liste(f.get("teile")):
                db().execute("INSERT INTO teil(maschine_id,name,nummer,lieferant,status,rep_id) VALUES(?,?,'','','benötigt',?)",
                             (mid, zeile, rid))
        elif art == "rep":             # bereits erledigte Arbeit nachtragen
            rid = db().execute("""INSERT INTO reparatur(maschine_id,datum,stand,beschreibung,erledigt,art)
                            VALUES(?,?,?,?,1,'arbeit')""", (mid, f["datum"], f.get("stand", ""), f["beschreibung"])).lastrowid
            foto_speichern(rid, request.files.get("foto"))
        elif art == "kd" and zahl(f.get("stand")) is None and m["kategorie"] in MIT_ZAEHLER:   # ohne Stunden nicht speichern
            return redirect(f"/m/{mid}?fehler=kd#stunden")
        elif art == "kd":              # Kundendienst
            kd = db().execute("""INSERT INTO reparatur(maschine_id,datum,stand,beschreibung,erledigt,art)
                            VALUES(?,?,?,?,1,'kundendienst')""",
                         (mid, f["datum"], f.get("stand", ""), f.get("beschreibung") or "Kundendienst")).lastrowid
            z = zahl(f.get("stand"))
            mm = db().execute("SELECT kd_datum FROM maschine WHERE id=?", (mid,)).fetchone()
            if mm and mm["kd_datum"]:            # fester Termin springt ein Jahr weiter
                try:
                    termin, gemacht = datetime.date.fromisoformat(mm["kd_datum"]), datetime.date.fromisoformat(f["datum"])
                    termin = plus_monate(termin, 12)
                    while termin <= gemacht:
                        termin = plus_monate(termin, 12)
                    db().execute("UPDATE maschine SET kd_datum=? WHERE id=?", (termin.isoformat(), mid))
                except ValueError:
                    pass
            for wid in f.getlist("w"):          # mitgewechselte Filter/Öl
                x = db().execute("SELECT * FROM wechsel WHERE id=? AND maschine_id=?", (wid, mid)).fetchone()
                if x:
                    db().execute("""INSERT INTO reparatur(maschine_id,datum,stand,beschreibung,erledigt,art,wechsel_id,kd_id)
                                    VALUES(?,?,?,?,1,'wechsel',?,?)""",
                                 (mid, f["datum"], std(z) if z is not None else "", x["name"] + " gewechselt (Kundendienst)", x["id"], kd))
        elif art == "erledigt":        # offene Arbeit abhaken -> grün, mit Datum und Stundenstand
            z = zahl(f.get("stand"))
            db().execute("UPDATE reparatur SET erledigt=1, datum=?, stand=? WHERE id=? AND maschine_id=?",
                         (f.get("datum") or heute, std(z) if z is not None else "", f["rid"], mid))
            db().execute("""UPDATE punkt SET erledigt=1, datum=COALESCE(datum,?), von=COALESCE(von,wer())
                            WHERE rep_id=? AND erledigt=0 AND rep_id IN (SELECT id FROM reparatur WHERE maschine_id=?)""",
                         (f.get("datum") or heute, f["rid"], mid))
        elif art == "checkliste":      # Checkliste als offene Arbeit anlegen
            cl = db().execute("SELECT * FROM checkliste WHERE id=?", (f["cid"],)).fetchone()
            if cl:
                rid = db().execute("""INSERT INTO reparatur(maschine_id,datum,stand,beschreibung,erledigt,art)
                                      VALUES(?,?,?,?,0,'arbeit')""", (mid, heute, "", cl["name"])).lastrowid
                for t in punkte_liste(cl["punkte"]):
                    db().execute("INSERT INTO punkt(rep_id,text) VALUES(?,?)", (rid, t))
        elif art == "punkt":           # einzelnen Punkt abhaken / zurücknehmen
            pk = db().execute("""SELECT p.* FROM punkt p JOIN reparatur r ON r.id=p.rep_id
                                 WHERE p.id=? AND r.maschine_id=?""", (f["pid"], mid)).fetchone()
            if pk:
                if pk["erledigt"]:
                    db().execute("UPDATE punkt SET erledigt=0, datum=NULL, von=NULL WHERE id=?", (pk["id"],))
                else:
                    db().execute("UPDATE punkt SET erledigt=1, datum=?, von=wer() WHERE id=?", (heute, pk["id"]))
                    rest = db().execute("SELECT COUNT(*) FROM punkt WHERE rep_id=? AND erledigt=0", (pk["rep_id"],)).fetchone()[0]
                    if rest == 0:      # alles abgehakt -> ganze Arbeit erledigt
                        a = wartung(mid)["aktuell"]
                        db().execute("UPDATE reparatur SET erledigt=1, datum=?, stand=? WHERE id=?",
                                     (heute, std(a) if a is not None else "", pk["rep_id"]))
        elif art == "tuev":            # TÜV gemacht -> neuer Termin
            neu_t = monat_feld("tuev")
            if neu_t and m["kategorie"] in MIT_TUEV:
                if m["tuev"]:
                    db().execute("""INSERT INTO reparatur(maschine_id,datum,stand,beschreibung,erledigt,art)
                                    VALUES(?,?,?,?,1,'arbeit')""", (mid, heute, "", "TÜV gemacht"))
                db().execute("UPDATE maschine SET tuev=? WHERE id=?", (neu_t, mid))
            db().commit()
            return redirect(f"/m/{mid}#tuev")
        elif art == "stunden":         # Stunden aktualisieren
            wert = zahl(f.get("stand"))
            if wert is not None:
                db().execute("INSERT INTO stunden(maschine_id,datum,stand) VALUES(?,?,?)",
                             (mid, f.get("datum") or heute, wert))
            k = zahl(f.get("km"))
            if k is not None:                 # Kilometer bei Selbstfahrenden (optional)
                db().execute("INSERT INTO km_stand(maschine_id,datum,km,von) VALUES(?,?,?,wer())",
                             (mid, f.get("datum") or heute, k))
        elif art == "wechsel":         # Filter/Öl gewechselt
            x = db().execute("SELECT * FROM wechsel WHERE id=? AND maschine_id=?", (f["wid"], mid)).fetchone()
            if x:
                z = zahl(f.get("stand"))
                db().execute("""INSERT INTO reparatur(maschine_id,datum,stand,beschreibung,erledigt,art,wechsel_id)
                                VALUES(?,?,?,?,1,'wechsel',?)""",
                             (mid, f.get("datum") or heute, std(z) if z is not None else "", x["name"] + " gewechselt", x["id"]))
        elif art == "wechsel_teil":    # Filter/Öl mit einem Tipp in die Teileliste (nur, wenn er dort nicht schon offen ist)
            x = db().execute("SELECT * FROM wechsel WHERE id=? AND maschine_id=?", (f.get("wid"), mid)).fetchone()
            if x and not db().execute("SELECT 1 FROM teil WHERE wechsel_id=? AND maschine_id=? AND status!='erhalten'",
                                      (x["id"], mid)).fetchone():
                typ, oel = (x["typ"] or "").strip(), x["name"].lower().endswith("öl")
                # Öl: Sorte gehört zum Namen („Motoröl 10W-40“), Filter & Co.: Bezeichnung ist die Teilenummer
                db().execute("INSERT INTO teil(maschine_id,name,nummer,lieferant,status,wechsel_id) VALUES(?,?,?,'','benötigt',?)",
                             (mid, f"{x['name']} {typ}".strip() if oel else x["name"], "" if oel else typ, x["id"]))
        elif art == "wechsel_typ":     # Typenbezeichnung der Wechsel-Zeile (leer = wieder entfernen)
            db().execute("UPDATE wechsel SET typ=? WHERE id=? AND maschine_id=?",
                         ((f.get("typ") or "").strip()[:80], f.get("wid"), mid))
        elif art == "wechsel_neu":
            if f.get("name", "").strip():
                db().execute("INSERT INTO wechsel(maschine_id,name,typ) VALUES(?,?,?)",
                             (mid, f["name"].strip(), (f.get("typ") or "").strip()[:80]))
        elif art == "wechsel_del":
            db().execute("DELETE FROM wechsel WHERE id=? AND maschine_id=?", (f["wid"], mid))
            db().execute("UPDATE reparatur SET wechsel_id=NULL WHERE wechsel_id=?", (f["wid"],))
            db().execute("UPDATE teil SET wechsel_id=NULL WHERE wechsel_id=? AND maschine_id=?", (f["wid"], mid))
        elif art == "stunden_del":
            db().execute("DELETE FROM stunden WHERE id=? AND maschine_id=?", (f["sid"], mid))
        elif art == "einsatz_start":   # Arbeit beginnen: Name + Stundenstand am Anfang
            name, wert = (f.get("arbeit") or "").strip()[:60], zahl(f.get("stand"))
            if name and wert is not None and not db().execute(
                    "SELECT 1 FROM einsatz WHERE maschine_id=? AND ende IS NULL", (mid,)).fetchone():
                db().execute("INSERT INTO einsatz(maschine_id,arbeit,start_datum,start,von) VALUES(?,?,?,?,wer())",
                             (mid, name, f.get("datum") or heute, wert))
            db().commit()
            return redirect(f"/m/{mid}#einsatz")
        elif art == "einsatz_ende":    # Arbeit fertig: Stundenstand am Ende -> Stunden = Ende - Anfang
            e = db().execute("SELECT * FROM einsatz WHERE maschine_id=? AND ende IS NULL", (mid,)).fetchone()
            wert = zahl(f.get("stand"))
            if e and wert is not None and wert >= e["start"]:
                d = f.get("datum") or heute
                db().execute("UPDATE einsatz SET ende=?, ende_datum=? WHERE id=?", (wert, d, e["id"]))
                db().execute("INSERT INTO stunden(maschine_id,datum,stand) VALUES(?,?,?)", (mid, d, wert))
            elif e and wert is not None:
                db().commit()
                return redirect(f"/m/{mid}?fehler=einsatz#einsatz")
            db().commit()
            return redirect(f"/m/{mid}#einsatz")
        elif art == "einsatz_weg":     # nur die gerade laufende Arbeit verwerfen (darf jeder)
            db().execute("DELETE FROM einsatz WHERE maschine_id=? AND ende IS NULL", (mid,))
            db().commit()
            return redirect(f"/m/{mid}#einsatz")
        elif art == "einsatz_del":
            db().execute("DELETE FROM einsatz WHERE id=? AND maschine_id=?", (f.get("eid"), mid))
            db().commit()
            return redirect(f"/m/{mid}#einsatz")
        elif art == "teil":
            rid = f.get("rep_id") or None
            if rid and not db().execute("SELECT 1 FROM reparatur WHERE id=? AND maschine_id=?", (rid, mid)).fetchone():
                rid = None
            db().execute("INSERT INTO teil(maschine_id,name,nummer,lieferant,status,rep_id) VALUES(?,?,?,?,?,?)",
                         (mid, f["name"], f.get("nummer", ""), f.get("lieferant", ""), f.get("status") or "benötigt", rid))
        elif art == "status":
            alt = db().execute("SELECT status FROM teil WHERE id=? AND maschine_id=?", (f["tid"], mid)).fetchone()
            if alt:
                neu_status = STATUS[(STATUS.index(alt["status"]) + 1) % 3] if alt["status"] in STATUS else STATUS[0]
                db().execute("UPDATE teil SET status=? WHERE id=? AND maschine_id=?", (neu_status, f["tid"], mid))
        elif art == "teil_zuordnen":    # vorhandenes Teil einer Arbeit zuordnen (oder lösen)
            rid = f.get("rep_id") or None
            if rid and not db().execute("SELECT 1 FROM reparatur WHERE id=? AND maschine_id=?", (rid, mid)).fetchone():
                rid = None
            db().execute("UPDATE teil SET rep_id=? WHERE id=? AND maschine_id=?", (rid, f["tid"], mid))
        elif art == "teil_del":
            db().execute("DELETE FROM teil WHERE id=? AND maschine_id=?", (f["tid"], mid))
        elif art == "rep_bearb":       # erledigten Eintrag (Kundendienst, Wechsel, Arbeit) nachträglich ändern
            r = db().execute("SELECT * FROM reparatur WHERE id=? AND maschine_id=? AND erledigt=1", (f.get("rid"), mid)).fetchone()
            datum = f.get("datum") or ""
            try:
                datetime.date.fromisoformat(datum)
            except ValueError:
                datum = None
            if r and datum:
                z = zahl(f.get("stand"))
                stand = std(z) if z is not None else (f.get("stand") or "").strip()[:30]
                if r["art"] == "kundendienst" and z is None and m["kategorie"] in MIT_ZAEHLER:
                    return redirect(f"/m/{mid}?fehler=kd#e{r['id']}")
                text = (f.get("beschreibung") or "").strip()[:500] or r["beschreibung"]
                db().execute("UPDATE reparatur SET datum=?, stand=?, beschreibung=? WHERE id=?", (datum, stand, text, r["id"]))
                # beim Kundendienst mitgewechselte Teile bekommen dasselbe Datum und denselben Stand
                db().execute("UPDATE reparatur SET datum=?, stand=? WHERE kd_id=?", (datum, stand, r["id"]))
            db().commit()
            return redirect(f"/m/{mid}#e{f.get('rid')}")
        elif art == "rep_del":
            if db().execute("SELECT 1 FROM reparatur WHERE id=? AND maschine_id=?", (f["rid"], mid)).fetchone():
                db().execute("DELETE FROM punkt WHERE rep_id=?", (f["rid"],))
                db().execute("UPDATE teil SET rep_id=NULL WHERE rep_id=?", (f["rid"],))   # Teile bleiben
                fotos_loeschen("rep_id IN (SELECT id FROM reparatur WHERE (id=? OR kd_id=?) AND maschine_id=?)", (f["rid"], f["rid"], mid))
            db().execute("DELETE FROM reparatur WHERE (id=? OR kd_id=?) AND maschine_id=?", (f["rid"], f["rid"], mid))
        elif art == "foto_del":
            fotos_loeschen("id=? AND rep_id IN (SELECT id FROM reparatur WHERE maschine_id=?)", (f.get("fid"), mid))
        elif art == "del":
            fotos_loeschen("rep_id IN (SELECT id FROM reparatur WHERE maschine_id=?)", (mid,))
            mf = db().execute("SELECT foto FROM maschine WHERE id=?", (mid,)).fetchone()
            if mf and mf["foto"]:
                try:
                    os.remove(os.path.join(FOTOS, os.path.basename(mf["foto"])))
                except OSError:
                    pass
            for sql in ("DELETE FROM teil WHERE maschine_id=?", "DELETE FROM reparatur WHERE maschine_id=?",
                        "DELETE FROM stunden WHERE maschine_id=?", "DELETE FROM wechsel WHERE maschine_id=?",
                        "DELETE FROM maschine WHERE id=?"):
                db().execute(sql, (mid,))
            db().commit()
            return redirect("/")
        db().commit()
        if f.get("zurueck") == "arbeiten":
            return redirect("/arbeiten")
        return redirect(f"/m/{mid}")

    offen = db().execute("SELECT * FROM reparatur WHERE maschine_id=? AND erledigt=0 ORDER BY id", (mid,)).fetchall()
    reps = db().execute("""SELECT * FROM reparatur WHERE maschine_id=? AND erledigt=1 AND kd_id IS NULL
                           ORDER BY datum DESC, id DESC""", (mid,)).fetchall()
    w = wartung(mid)
    jahre = jahresstunden(mid)
    wl = []
    for x in db().execute("SELECT * FROM wechsel WHERE maschine_id=? ORDER BY id", (mid,)).fetchall():
        last = db().execute("""SELECT * FROM reparatur WHERE wechsel_id=? AND erledigt=1
                               ORDER BY datum DESC, id DESC LIMIT 1""", (x["id"],)).fetchone()
        ls = zahl(last["stand"]) if last else None
        wl.append({"id": x["id"], "name": x["name"], "typ": x["typ"] or "",
                   "teil": db().execute("SELECT id, status FROM teil WHERE wechsel_id=? AND maschine_id=? AND status!='erhalten'",
                                        (x["id"], mid)).fetchone(), "last": last, "stand": ls,
                   "her": w["aktuell"] - ls if (ls is not None and w["aktuell"] is not None) else None})
    vorlagen = db().execute("SELECT * FROM vorlage ORDER BY name").fetchall()
    checklisten = db().execute("SELECT * FROM checkliste ORDER BY name").fetchall()
    punkte = {}
    for pk in db().execute("""SELECT p.* FROM punkt p JOIN reparatur r ON r.id=p.rep_id
                              WHERE r.maschine_id=? ORDER BY p.id""", (mid,)):
        punkte.setdefault(pk["rep_id"], []).append(pk)
    fotos = {}
    for fo in db().execute("""SELECT f.* FROM foto f JOIN reparatur r ON r.id=f.rep_id
                              WHERE r.maschine_id=? ORDER BY f.id""", (mid,)):
        fotos.setdefault(fo["rep_id"], []).append(fo)
    stunden_liste = db().execute("SELECT * FROM stunden WHERE maschine_id=? ORDER BY datum DESC, id DESC LIMIT 5",
                                 (mid,)).fetchall()
    einsatz_laeuft = db().execute("SELECT * FROM einsatz WHERE maschine_id=? AND ende IS NULL", (mid,)).fetchone()
    # Stand-Erinnerung nur für diese Maschine: offen (blau/rot) oder schon eingetragen (grün)
    stand_hinweis = None
    if m["kategorie"] in MIT_ZAEHLER:
        se = stand_erinnerung(datetime.date.today())
        if se:
            ab_, farbe_, titel_ = se
            erledigt_ = db().execute("SELECT datum FROM stunden WHERE maschine_id=? AND datum>=? ORDER BY datum DESC LIMIT 1",
                                     (mid, ab_.isoformat())).fetchone()
            stand_hinweis = {"titel": titel_, "farbe": "ok" if erledigt_ else farbe_, "datum": erledigt_[0] if erledigt_ else None}
            # Grün nur am Tag des Eintragens – danach heißt „kein Hinweis“: erledigt
            if erledigt_ and erledigt_[0] < datetime.date.today().isoformat():
                stand_hinweis = None
    einsatz_jahr = request.args.get("ej") or str(datetime.date.today().year)
    einsatz_jahre = [r[0] for r in db().execute(
        "SELECT DISTINCT substr(ende_datum,1,4) FROM einsatz WHERE maschine_id=? AND ende IS NOT NULL ORDER BY 1 DESC", (mid,))]
    einsatz_summe = db().execute("""SELECT arbeit, SUM(ende-start) AS std, COUNT(*) AS anzahl FROM einsatz
        WHERE maschine_id=? AND ende IS NOT NULL AND substr(ende_datum,1,4)=? GROUP BY arbeit COLLATE NOCASE ORDER BY std DESC""",
        (mid, einsatz_jahr)).fetchall()
    einsatz_liste = db().execute("""SELECT * FROM einsatz WHERE maschine_id=? AND ende IS NOT NULL
        ORDER BY ende_datum DESC, id DESC LIMIT 8""", (mid,)).fetchall()
    einsatz_namen = [r[0] for r in db().execute("SELECT DISTINCT arbeit FROM einsatz ORDER BY arbeit COLLATE NOCASE")]
    for v in ("Laub schneiden", "Mulchen", "Spritzen", "Entlauben", "Grubbern", "Lese", "Transport"):
        if v.lower() not in [x.lower() for x in einsatz_namen]:
            einsatz_namen.append(v)
    teile = db().execute("""SELECT t.*, r.beschreibung AS fuer FROM teil t LEFT JOIN reparatur r ON r.id=t.rep_id
        WHERE t.maschine_id=?
        ORDER BY t.id""", (mid,)).fetchall()   # feste Reihenfolge (wie eingetragen) – Status ändern verschiebt nichts
    teile_je = {}
    for t in teile:
        if t["rep_id"]:
            teile_je.setdefault(t["rep_id"], []).append(t)
    return page("""
{% macro vorauswahl() %}
        <a href="/vorlagen" style="align-self:flex-end;color:var(--accent);font-size:14px;font-weight:600">✎ {{ 'Vorauswahl bearbeiten' if darf_vorlagen else 'Vorauswahl ansehen / anlegen' }}</a>
        {% if vorlagen %}<div class="chips">{% for v in vorlagen %}<button type="button" class="chip" onclick="this.form.beschreibung.value=this.textContent;this.form.beschreibung.focus()">{{v.name}}</button>{% endfor %}</div>{% endif %}
{% endmacro %}
{% macro merken() %}{% if true %}
        <label class="row" style="font-size:14px;min-height:36px"><input type="checkbox" name="merken" style="width:20px;height:20px"> Als Vorauswahl merken</label>{% endif %}
{% endmacro %}
{% macro kd_form() %}
    <details {% if fehler == 'kd' %}open{% endif %}><summary>Kundendienst eintragen</summary>
      <form class="box" method="post" style="border:none;padding:6px 0 0"><input type="hidden" name="art" value="kd">
        <label class="f">Datum<input type="date" name="datum" value="{{heute}}" required></label>
        {% if zaehler %}<label class="f">{{SL}} beim Kundendienst<input name="stand" inputmode="decimal" required placeholder="{{ 'Kilometer' if car else 'Stunden' }} eingeben"></label>{% endif %}
        {% if wl %}<div style="font-size:14px;font-weight:600">Mitgewechselt?</div>
        {% for x in wl %}<label class="row" style="min-height:40px;font-size:15px"><input type="checkbox" name="w" value="{{x.id}}" style="width:22px;height:22px" {% if x.name == 'Motoröl' %}checked{% endif %}> <span>{{x.name}}{% if x.typ %} <span class="muted" style="font-size:14px">· {{x.typ}}</span>{% endif %}</span></label>{% endfor %}{% endif %}
        <label class="f">Notiz<input name="beschreibung" placeholder="{{ 'z. B. Inspektion, Werkstatt' if car else 'z. B. Kundendienst 5.000 Std., Werkstatt' }}"></label>
        <button class="btn">Speichern</button>
      </form>
    </details>
{% endmacro %}
{% set zaehler = m.kategorie in ('selbst','fzg') %}{% set box = zaehler or w.aktuell is not none or w.kd or w.plan %}
<header>
  <div class="row between"><a class="back" href="/">‹ Alle Maschinen</a>
    <a class="gear" href="/m/{{m.id}}/bearbeiten" aria-label="Maschine bearbeiten" title="Bearbeiten"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg></a></div>
  <h1>{{m.name}}</h1>
  <div class="row" style="margin-top:10px;flex-wrap:wrap">
    {% if m.kategorie!='anbau' and m.kennzeichen %}<span class="plate">{{m.kennzeichen}}</span>{% endif %}
    {% if m.kategorie=='anbau' and m.nummer %}<span class="plate">Nr. {{m.nummer}}</span>{% endif %}
    <span class="tag">{{ kategorien[m.kategorie] }}{% if m.typ %} · {{m.typ}}{% endif %}</span>
  </div>
  {% if m.notiz %}<p style="margin:10px 0 0;color:#D6E3D9">{{m.notiz}}</p>{% endif %}
  {% if m.foto %}<a href="/mbild/{{m.id}}?v={{m.foto[:16]}}" target="_blank" style="display:block;margin-top:12px"><img src="/mbild/{{m.id}}?v={{m.foto[:16]}}" alt="Foto {{m.name}}" style="width:100%;max-height:240px;object-fit:cover;border-radius:14px;display:block"></a>{% endif %}
</header>
<main>
  {% if m.kategorie in ('selbst','fzg','anh') and (m.tuev or m.kategorie != 'selbst') %}
  <div class="box" id="tuev" style="background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;display:flex;flex-direction:column;gap:10px">
    {% if tuev %}<div class="hint {{ tuev.klasse }}"><b>{{ tuev.titel }}</b><span>{{ tuev.text }}</span></div>
    {% else %}<div class="muted">Kein TÜV-Termin eingetragen.</div>{% endif %}
    <details {% if tuev and tuev.oben %}open{% endif %}><summary>{{ 'TÜV gemacht – neuen Termin eintragen' if m.tuev else 'TÜV-Termin eintragen' }}</summary>
      <form class="box" method="post" style="border:none;padding:6px 0 0"><input type="hidden" name="art" value="tuev">
        <label class="f">Nächster TÜV – Monat und Jahr<input type="month" name="tuev" value="{{ tuev_vorschlag }}" required></label>
        {% if m.tuev %}<div class="muted">Vorschlag: 2 Jahre weiter. Bei Bedarf einfach ändern.</div>{% endif %}
        <button class="btn">Speichern</button>
      </form>
    </details>
  </div>
  {% endif %}
  {% if box %}
  <div class="box" style="background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;display:flex;flex-direction:column;gap:10px" id="stunden">
    {% if stand_hinweis %}{% if stand_hinweis.farbe == 'ok' %}<div class="hint ok"><b>✓ {{ stand_hinweis.titel }} eingetragen</b><span>am {{ stand_hinweis.datum|datum }}</span></div>
    {% else %}<div class="hint {{ 'rot' if stand_hinweis.farbe == 'rot' else 'info' }}"><b>{{ stand_hinweis.titel }} eintragen{% if stand_hinweis.farbe == 'rot' %} – überfällig{% endif %}</b><span>Unten auf „{{ 'Kilometer' if car else 'Stunden' }} aktualisieren“ tippen. Ist der Stand gleich geblieben, einfach denselben noch einmal eintragen.</span></div>{% endif %}{% endif %}
    {% if zaehler %}<div class="row between" style="align-items:flex-end">
      <div><div class="label">Aktueller Stand</div><div style="font-size:26px;font-weight:700">{{ std(w.aktuell) }} {{U}}</div>
        {% if km_akt %}<div style="font-size:17px;font-weight:600;color:var(--muted)">{{ std(km_akt.km) }} km <span class="muted">({{ km_akt.datum|datum }})</span></div>{% endif %}</div>
    </div>{% endif %}
    {% if fehler == 'stand' %}<div class="hint" style="background:var(--rot-bg);color:var(--rot)"><b>Nicht gespeichert</b><span>Der Stand ist kleiner als ein schon eingetragener: {{ request.args.get('v','') }} am {{ request.args.get('vd','')|datum }}. Bitte prüfen – oder den falschen Eintrag löschen.</span></div>{% endif %}
    {% if fehler == 'kd' %}<div class="hint" style="background:var(--rot-bg);color:var(--rot)"><b>Kundendienst nicht gespeichert</b><span>Bitte den {{SL}} eintragen.</span></div>{% endif %}
    {% if w.kd or w.plan %}
    <div class="hint {{ 'warn' if w.faellig else 'ok' }}" style="padding-left:60px;position:relative">
      <img src="/bild/kd_faellig.png?v=18" alt="" style="position:absolute;left:8px;top:10px;width:42px;height:42px">
      <b>{% if not w.plan %}Letzter Kundendienst{% elif w.faellig %}Kundendienst fällig{% else %}Nächster Kundendienst{% endif %}</b>
      {% if w.naechster is not none %}<span>bei {{ std(w.naechster) }} {{U}}{% if not w.faellig_std %} – noch {{ std(w.rest) }} {{U}}{% else %} – erreicht{% endif %}</span>{% endif %}
      {% if w.datum_faellig %}<span>{{ 'oder ' if w.naechster is not none }}am {{ w.datum_faellig.isoformat()|datum }}{% if not w.faellig_dat %} – noch {{ w.tage_rest }} Tage{% else %} – erreicht{% endif %}</span>{% endif %}
      {% if w.kd %}<span>{% if w.plan %}Letzter: {% endif %}{{ w.kd.datum|datum }}{% if w.kd_stand is not none %} bei {{ std(w.kd_stand) }} {{U}}{% endif %}{% if car and w.seit is not none %} ({{ std(w.seit) }} km her){% endif %}</span>
      {% set kt = kd_teile(w.kd.id) %}{% if kt %}<span>Beim letzten gewechselt: {{ kt|join(', ') }}</span>{% endif %}{% endif %}
    </div>
    {% else %}<div class="muted">Noch kein Kundendienst eingetragen.</div>{% endif %}
    {% if w.intervall or w.monate or m.kd_datum %}<div class="muted">Intervall: {% if w.intervall %}alle {{ std(w.intervall) }} {{U}}{% endif %}{% if w.intervall and w.monate %} · {% endif %}{% if w.monate %}alle {{w.monate}} Monate{% endif %}{% if m.kd_datum %}{% if w.intervall or w.monate %} · {% endif %}Termin {{ m.kd_datum|datum }}{% endif %}</div>{% endif %}
    {% if zaehler %}<details><summary>{{ 'Kilometer' if car else 'Stunden' }} aktualisieren</summary>
      <form class="box" method="post" style="border:none;padding:6px 0 0"><input type="hidden" name="art" value="stunden">
        <div class="row"><label class="f grow">{{SL}}<input name="stand" inputmode="decimal" {% if car %}required{% endif %}></label>
        {% if m.kategorie == 'selbst' %}<label class="f grow">Kilometer <span class="muted">(optional)</span><input name="km" inputmode="decimal" placeholder="{{ std(km_akt.km) if km_akt else '' }}"></label>{% endif %}</div>
        <label class="f">Datum<input type="date" name="datum" value="{{heute}}"></label>
        <button class="btn">Speichern</button>
      </form>
      {% if stunden_liste %}<div class="list" style="margin-top:10px">
        {% for s in stunden_liste %}<div class="row between s" style="font-size:14px">
          <span>{{ s.datum|datum }} · {{ std(s.stand) }} {{U}}{% if s.von %} · {{s.von}}{% endif %}</span>
          {% if darf_loeschen %}<form method="post" onsubmit="return confirm('Eintrag löschen?')"><input type="hidden" name="art" value="stunden_del"><input type="hidden" name="sid" value="{{s.id}}"><button class="del" aria-label="Löschen">✕</button></form>{% endif %}
        </div>{% endfor %}</div>{% endif %}
    </details>{% endif %}
    {{ kd_form() }}
  </div>
  {% endif %}
  {% if m.kategorie == 'selbst' %}
  <div class="box" style="background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;display:flex;flex-direction:column;gap:10px" id="einsatz">
    <div style="font-size:17px;font-weight:700">Arbeitsstunden je Arbeit</div>
    {% if fehler == 'stand_e' %}<div class="hint" style="background:var(--rot-bg);color:var(--rot)"><b>Nicht gespeichert</b><span>Der Stand ist kleiner als ein schon eingetragener: {{ request.args.get('v','') }} am {{ request.args.get('vd','')|datum }}. Bitte prüfen – oder den falschen Eintrag löschen.</span></div>{% endif %}
    {% if fehler == 'einsatz' %}<div class="hint" style="background:var(--rot-bg);color:var(--rot)"><b>Nicht gespeichert</b><span>Der Stand am Ende ist kleiner als am Anfang.</span></div>{% endif %}
    {% if einsatz_laeuft %}
    <div class="hint ok"><b>Läuft: {{ einsatz_laeuft.arbeit }}</b><span>seit {{ einsatz_laeuft.start_datum|datum }} bei {{ std(einsatz_laeuft.start) }} Std.{% if einsatz_laeuft.von %} · {{ einsatz_laeuft.von }}{% endif %}</span></div>
    <form method="post" class="box" style="border:none;padding:0"><input type="hidden" name="art" value="einsatz_ende">
      <div class="row"><label class="f grow">Stundenstand am Ende<input name="stand" inputmode="decimal" required placeholder="z. B. {{ std(einsatz_laeuft.start) }}"></label>
      <label class="f grow">Datum<input type="date" name="datum" value="{{heute}}"></label></div>
      <button class="btn">Arbeit beenden</button>
    </form>
    <form method="post" onsubmit="return confirm('Begonnene Arbeit verwerfen?')"><input type="hidden" name="art" value="einsatz_weg"><button class="del" style="width:auto">Verwerfen</button></form>
    {% else %}
    <details><summary>Arbeit beginnen</summary>
      <form method="post" class="box" style="border:none;padding:6px 0 0"><input type="hidden" name="art" value="einsatz_start">
        <label class="f">Welche Arbeit?<input name="arbeit" list="einsatz-namen" required placeholder="z. B. Laub schneiden" autocomplete="off"></label>
        <datalist id="einsatz-namen">{% for n in einsatz_namen %}<option value="{{n}}">{% endfor %}</datalist>
        <div class="row"><label class="f grow">Stundenstand am Anfang<input name="stand" inputmode="decimal" required value="{{ std(w.aktuell) if w.aktuell is not none else '' }}"></label>
        <label class="f grow">Datum<input type="date" name="datum" value="{{heute}}"></label></div>
        <button class="btn">Arbeit beginnen</button>
      </form>
    </details>
    {% endif %}
    {% if einsatz_summe or einsatz_jahre %}
    <div class="row between" style="align-items:center"><div class="label">Übersicht {{ einsatz_jahr }}</div>
      {% if einsatz_jahre|length > 1 %}<div class="row" style="gap:6px">{% for j in einsatz_jahre %}<a href="?ej={{j}}#einsatz" style="font-size:14px;{{ 'font-weight:700' if j==einsatz_jahr else 'color:var(--muted)' }}">{{j}}</a>{% endfor %}</div>{% endif %}</div>
    {% if einsatz_summe %}<table class="kv" style="width:100%">
      {% for e in einsatz_summe %}<tr><td class="l">{{ e.arbeit }}</td><td style="text-align:right"><b>{{ std(e.std) }} Std.</b> <span class="muted">({{ e.anzahl }}×)</span></td></tr>{% endfor %}
      <tr><td class="l"><b>Zusammen</b></td><td style="text-align:right"><b>{{ std(einsatz_summe|sum(attribute='std')) }} Std.</b></td></tr>
    </table>{% else %}<div class="muted">In {{ einsatz_jahr }} noch nichts abgeschlossen.</div>{% endif %}
    {% endif %}
    {% if einsatz_liste %}<details><summary>Letzte Einsätze</summary><div class="list" style="margin-top:8px">
      {% for e in einsatz_liste %}<div class="row between s" style="font-size:14px">
        <span><b>{{ e.arbeit }}</b> · {{ e.start_datum|datum }}{% if e.ende_datum != e.start_datum %}–{{ e.ende_datum|datum }}{% endif %} · {{ std(e.start) }} → {{ std(e.ende) }} = <b>{{ std(e.ende - e.start) }} Std.</b>{% if e.von %} · {{e.von}}{% endif %}</span>
        {% if darf_loeschen %}<form method="post" onsubmit="return confirm('Einsatz löschen?')"><input type="hidden" name="art" value="einsatz_del"><input type="hidden" name="eid" value="{{e.id}}"><button class="del" aria-label="Löschen">✕</button></form>{% endif %}
      </div>{% endfor %}</div></details>{% endif %}
  </div>
  {% endif %}

  {% if wl or zaehler %}
  <div class="list">
    <h2 class="row" style="gap:8px"><img src="{{ symbol_src(m) }}" alt="" class="{{ 'foto-symbol' if ist_foto_symbol(m) }}" style="width:34px;height:34px">Wechsel</h2>
    <div class="rep">
      {% for x in wl %}<div class="e">
        <details class="tick"><summary class="row">
          <div class="grow"><div class="t" style="font-size:15px">{{x.name}}</div>
            {% if x.typ %}<div style="font-size:14px;font-weight:600;color:var(--accent);overflow-wrap:anywhere">{{x.typ}}</div>{% endif %}
            <div class="s">{% if x.last and x.stand is not none %}gewechselt bei {{ std(x.stand) }} {{U}} · {{ x.last.datum|datum }}{% if x.last.erledigt_von %} · {{x.last.erledigt_von}}{% endif %}{% elif x.last %}gewechselt am {{ x.last.datum|datum }}{% if x.last.erledigt_von %} · {{x.last.erledigt_von}}{% endif %}{% else %}noch nicht eingetragen{% endif %}</div></div>
          {% if x.her is not none %}<div class="r"><b>{{ std(x.her) }}</b><div class="s" style="margin:0">{{U}} her</div></div>
          {% elif x.last %}<div class="r"><b>{{ alter(x.last.datum) }}</b></div>{% endif %}
        </summary>
        <form method="post" class="list" style="margin-top:10px"><input type="hidden" name="art" value="wechsel"><input type="hidden" name="wid" value="{{x.id}}">
          <div class="row"><label class="f grow">{{SL}}{% if not zaehler %} (optional){% endif %}<input name="stand" inputmode="decimal" value="{{ w.aktuell|round|int if w.aktuell is not none else '' }}"></label>
          <label class="f grow">Datum<input type="date" name="datum" value="{{heute}}"></label></div>
          <button class="btn" style="background:#1F7A4D">✓ {{x.name}} gewechselt</button></form>
        <form method="post" class="row" style="margin-top:12px;align-items:flex-end"><input type="hidden" name="art" value="wechsel_typ"><input type="hidden" name="wid" value="{{x.id}}">
          <label class="f grow">Typenbezeichnung<input name="typ" value="{{x.typ}}" maxlength="80" autocomplete="off" autocorrect="off" spellcheck="false" placeholder="{{ 'z. B. 10W-40' if x.name.lower().endswith('öl') else 'z. B. Hersteller und Nummer' }}"></label>
          <button class="btn" style="background:var(--card);color:var(--accent);border:1px solid var(--eingabe)">Speichern</button></form>
        {% if darf_loeschen %}<form method="post" onsubmit="return confirm('Zeile löschen?')"><input type="hidden" name="art" value="wechsel_del"><input type="hidden" name="wid" value="{{x.id}}"><button class="del">Zeile löschen</button></form>{% endif %}
        </details>
        {% if x.teil %}<a href="#t{{x.teil.id}}" class="badge {{x.teil.status}}" style="margin-top:8px;height:34px;display:inline-flex;align-items:center;text-decoration:none">✓ in Teile: {{x.teil.status}}</a>
        {% elif x.typ %}<form method="post" style="margin-top:8px"><input type="hidden" name="art" value="wechsel_teil"><input type="hidden" name="wid" value="{{x.id}}">
          <button aria-label="{{x.name}} in Teile übernehmen" style="font:inherit;font-size:14px;font-weight:600;min-height:38px;padding:0 14px;border-radius:19px;background:var(--card);color:var(--accent);border:1px solid var(--eingabe);cursor:pointer">+ In Teile übernehmen</button></form>{% endif %}
        </div>{% endfor %}
    </div>
    <div class="muted">Zeile antippen, wenn gewechselt: {{ ('Kilometer' if car else 'Stunden') ~ ' und Datum' if zaehler else 'Datum' }} eintragen</div>
    <form method="post" class="row"><input type="hidden" name="art" value="wechsel_neu">
      <div class="grow" style="display:flex;flex-direction:column;gap:8px"><input name="name" required placeholder="Weitere Zeile, z. B. Kraftstofffilter">
      <input name="typ" maxlength="80" autocomplete="off" placeholder="Typenbezeichnung (optional)"></div><button class="btn" style="background:var(--card);color:var(--accent);border:1px solid var(--eingabe)" aria-label="Zeile hinzufügen">+</button></form>
  </div>
  {% endif %}

  {% macro fotoreihe(rid, knopf=true) %}{% set fl = fotos.get(rid, []) %}
    {% if fl or knopf %}<div class="row" style="flex-wrap:wrap;gap:6px;margin-top:8px">
      {% for fo in fl %}<button type="button" class="fbild" data-fid="{{fo.id}}" data-info="{{fo.datum|datum}}{% if fo.von %} · {{fo.von}}{% endif %}"
        style="width:64px;height:64px;padding:0;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--bg);cursor:pointer">
        <img src="/foto/{{fo.id}}" alt="Foto" loading="lazy" style="width:100%;height:100%;object-fit:cover;display:block"></button>{% endfor %}
      {% if knopf %}<label style="width:64px;height:64px;border:1.5px dashed var(--eingabe);border-radius:10px;display:flex;flex-direction:column;align-items:center;justify-content:center;font-size:11px;font-weight:600;color:var(--accent);cursor:pointer;text-align:center">
        <span style="font-size:22px;line-height:1">📷</span>Foto<input type="file" accept="image/*" data-rid="{{rid}}" class="fotoinput" style="display:none"></label>{% endif %}
    </div>{% endif %}{% endmacro %}
  <div class="list">
    <h2>Offene Arbeiten</h2>
    {% for a in offen %}
    <div class="card" style="flex-direction:column;align-items:stretch">
  {% set st %}{{m.name}}{% if m.kennzeichen %} ({{m.kennzeichen}}){% endif %} – Arbeit:
{{a.beschreibung}}{% for p_ in punkte.get(a.id, []) %}
{{ '✓' if p_.erledigt else '☐' }} {{p_.text}}{% endfor %}{% if teile_je.get(a.id) %}

Teile:{% for t in teile_je.get(a.id) %}
– {{t.name}}{% if t.nummer %}, Nr. {{t.nummer}}{% endif %} ({{t.status}}){% endfor %}{% endif %}{% endset %}
      <details class="tick" id="a{{a.id}}"><summary class="row">
        {% set tl = teile_je.get(a.id, []) %}{% set fehlt = tl|rejectattr('status','equalto','erhalten')|list|length %}
        <span class="check" aria-label="Erledigt"></span><span class="grow" style="font-size:15px">{{a.beschreibung}}{% if a.von %}<span class="s" style="display:block">eingetragen von {{a.von}}</span>{% endif %}
          {% if tl %}<span class="badge {{ 'benötigt' if fehlt else 'erhalten' }}" style="display:inline-block;margin-top:4px;font-size:12px;padding:2px 8px">{{ 'wartet auf Teile (' ~ fehlt ~ ' von ' ~ tl|length ~ ')' if fehlt else 'alle Teile da' }}</span>{% endif %}</span><span class="aktionen" style="display:flex;align-items:center;gap:2px;flex:none;align-self:flex-start"><input type="file" accept="image/*" class="fotoinput" data-rid="{{a.id}}" style="display:none"><button type="button" class="ak-foto" title="Foto hinzufügen" aria-label="Foto hinzufügen" style="display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;font-size:15px;line-height:1;background:none;border:0;padding:0;cursor:pointer;color:var(--muted)">📷</button>{% if ziele %}<button type="button" class="ak-intern" title="An einen Benutzer der App senden" aria-label="An Benutzer senden" style="display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;font-size:15px;line-height:1;background:none;border:0;padding:0;cursor:pointer;color:var(--muted)">✉️</button>{% endif %}<button type="button" class="ak-teilen" data-text="{{ st }}" title="Extern teilen (WhatsApp, Mail …)" aria-label="Arbeit extern teilen" style="display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;font-size:15px;line-height:1;background:none;border:0;padding:0;cursor:pointer;color:var(--muted)"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v12"/><path d="M8 7l4-4 4 4"/><path d="M5 11v8a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-8"/></svg></button></span></summary>
        <form method="post" class="list" style="margin-top:10px"><input type="hidden" name="art" value="erledigt"><input type="hidden" name="rid" value="{{a.id}}">
          <div class="row"><label class="f grow">{{SL}}<input name="stand" inputmode="decimal" value="{{ w.aktuell|round|int if w.aktuell is not none else '' }}"></label>
          <label class="f grow">Datum<input type="date" name="datum" value="{{heute}}"></label></div>
          <button class="btn" style="background:#1F7A4D">✓ Erledigt</button>
        </form>
        <form method="post" class="row" style="margin-top:8px"><input type="hidden" name="art" value="teil"><input type="hidden" name="rep_id" value="{{a.id}}">
          <input name="name" required placeholder="Teil für diese Arbeit hinzufügen"><button class="btn" style="background:var(--card);color:var(--accent);border:1px solid var(--eingabe)" aria-label="Teil hinzufügen">+</button></form>
        {% if ziele %}<form class="senden" style="display:none;flex-direction:column;gap:6px;margin-top:8px"><input type="hidden" name="was" value="arbeit"><input type="hidden" name="rid" value="{{a.id}}">
          <div class="row" style="gap:8px"><select name="uid" class="grow" style="min-width:0"><option value="">📤 Senden an …</option>{% for z in ziele %}<option value="{{z.id}}">{{z.name}} ({{z.wege}})</option>{% endfor %}</select>
          <button class="btn dark" style="flex:none">Senden</button></div><div class="ergebnis"></div></form>{% endif %}
        {% if darf_loeschen %}<form method="post" onsubmit="return confirm('Arbeit löschen?')"><input type="hidden" name="art" value="rep_del"><input type="hidden" name="rid" value="{{a.id}}"><button class="del">Arbeit löschen</button></form>{% endif %}
      </details>
      {% if tl %}<div class="punkte">
        {% for t in tl %}<div class="row" style="gap:8px"><span class="grow" style="font-size:14px">🔧 {{t.name}}{% if t.nummer %} <span class="s">Nr. {{t.nummer}}</span>{% endif %}</span>
          <a class="badge {{t.status}}" href="#t{{t.id}}" style="height:30px;min-width:84px;display:inline-flex;align-items:center;justify-content:center;text-decoration:none" title="Status unten bei „Teile“ ändern">{{t.status}}</a></div>{% endfor %}
      </div>{% endif %}
      {{ fotoreihe(a.id, false) }}
      {% set pl = punkte.get(a.id, []) %}{% if pl %}
      <div class="punkte">
        <div class="muted">{{ pl|selectattr('erledigt')|list|length }} von {{ pl|length }} erledigt</div>
        {% for pk in pl %}<form method="post"><input type="hidden" name="art" value="punkt"><input type="hidden" name="pid" value="{{pk.id}}">
          <button class="punkt {{ 'ja' if pk.erledigt }}"><span class="box">{% if pk.erledigt %}✓{% endif %}</span>
            <span class="grow"><span class="ptt">{{pk.text}}</span>{% if pk.erledigt and pk.von %}<span class="s" style="display:block">{{ pk.datum|datum }} · {{pk.von}}</span>{% endif %}</span></button></form>{% endfor %}
      </div>{% endif %}
    </div>
    {% else %}<p class="s">Keine offenen Arbeiten.</p>{% endfor %}
    {% if offen %}<div class="muted">Kreis antippen, wenn erledigt: {{ 'Kilometer' if car else 'Stunden' }} eintragen, dann wird es grün</div>{% endif %}
    <details><summary>+ Arbeit eintragen</summary>
      <form class="box" method="post" enctype="multipart/form-data"><input type="hidden" name="art" value="arbeit">
        {{ vorauswahl() }}
        <label class="f">Was muss gemacht werden?<input name="beschreibung" required></label>
        {{ merken() }}
        <label class="f">Teile dafür <span class="muted">(optional, ein Teil pro Zeile)</span><textarea name="teile" style="height:80px" placeholder="z. B. Schuppen&#10;Federn"></textarea></label>
        <label class="f">Foto <span class="muted">(optional, z. B. Schaden oder Typenschild)</span><input type="file" name="foto" accept="image/*" class="fotofeld" style="height:auto;padding:10px 12px"></label>
        <button class="btn">Speichern</button>
      </form>
    </details>
    <details><summary>+ Checkliste hinzufügen</summary>
      <div class="box">
        {% for cl in checklisten %}<form method="post"><input type="hidden" name="art" value="checkliste"><input type="hidden" name="cid" value="{{cl.id}}">
          <button class="card" style="width:100%;font:inherit;text-align:left;cursor:pointer"><span class="grow"><span class="t" style="display:block">☰ {{cl.name}}</span>
            <span class="s" style="display:block">{{ punkte_liste(cl.punkte)|join(' · ') }}</span></span></button></form>
        {% else %}<p class="s" style="margin:0">Noch keine Checklisten.</p>{% endfor %}
        <a href="/vorlagen#checklisten" style="color:var(--accent);font-weight:600;font-size:14px">✎ Checklisten anlegen{{ ' / bearbeiten' if darf_vorlagen }}</a>
      </div>
    </details>
  </div>

  <div class="list">
    <h2>Teile</h2>
    {% for t in teile %}
    <div class="card" id="t{{t.id}}">
      <div class="grow">
        <div class="t" style="font-size:15px">{{t.name}}</div>
        <div class="s">{% if t.nummer %}Nr. {{t.nummer}}{% endif %}{% if t.nummer and t.lieferant %} · {% endif %}{{t.lieferant}}</div>
        {% if t.fuer %}<div class="s">für: {{t.fuer}}</div>{% endif %}
        {% if t.status_von %}<div class="s">{{t.status}}: {{t.status_von}}</div>{% endif %}
        {% if offen or t.rep_id %}<details style="margin-top:4px"><summary class="s" style="color:var(--accent);font-weight:600;cursor:pointer">{{ 'Andere Arbeit zuordnen' if t.rep_id else 'Einer Arbeit zuordnen' }}</summary>
          <form method="post" style="margin-top:6px"><input type="hidden" name="art" value="teil_zuordnen"><input type="hidden" name="tid" value="{{t.id}}">
            <select name="rep_id" onchange="this.form.requestSubmit ? this.form.requestSubmit() : this.form.submit()"><option value="" {% if not t.rep_id %}selected{% endif %}>– keine Arbeit –</option>
              {% for a in offen %}<option value="{{a.id}}" {% if a.id == t.rep_id %}selected{% endif %}>{{a.beschreibung}}</option>{% endfor %}</select></form>
        </details>{% endif %}
      </div>
      <form method="post"><input type="hidden" name="art" value="status"><input type="hidden" name="tid" value="{{t.id}}">
        <button class="badge {{t.status}}" style="height:34px;min-width:90px;cursor:pointer" title="Status weiterschalten">{{t.status}}</button></form>
      {% if darf_loeschen %}<form method="post" onsubmit="return confirm('Teil löschen?')"><input type="hidden" name="art" value="teil_del"><input type="hidden" name="tid" value="{{t.id}}">
        <button class="del" aria-label="Löschen">✕</button></form>{% endif %}
    </div>
    {% else %}<p class="s">Noch keine Teile.</p>{% endfor %}
    {% if teile %}<div class="muted">Status antippen: benötigt → bestellt → erhalten</div>{% endif %}
    <details><summary>+ Teil hinzufügen</summary>
      <form class="box" method="post"><input type="hidden" name="art" value="teil">
        <label class="f">Teil<input name="name" required></label>
        <label class="f">Teilenummer<input name="nummer"></label>
        <label class="f">Lieferant<input name="lieferant"></label>
        <label class="f">Status<select name="status">{% for s in status %}<option>{{s}}</option>{% endfor %}</select></label>
        {% if offen %}<label class="f">Für Arbeit <span class="muted">(optional)</span><select name="rep_id"><option value="">– keine –</option>{% for a in offen %}<option value="{{a.id}}">{{a.beschreibung}}</option>{% endfor %}</select></label>{% endif %}
        <button class="btn">Speichern</button>
      </form>
    </details>
  </div>

  <div class="list">
    <h2>Erledigt</h2>
    {% if reps %}<div class="rep">
      {% for r in reps %}<div class="e row" id="e{{r.id}}">
        <span class="done">✓</span>
        {% set rs = zahl(r.stand) %}
        <div class="grow">{% if r.art=='kundendienst' %}<span class="kdtag" style="display:inline-block;margin-bottom:4px">Kundendienst</span>{% endif %}<div class="muted">{{r.datum|datum}}{% if rs is not none %} · bei {{ std(rs) }} {{U}}{% elif r.stand %} · {{r.stand}}{% endif %}{% if r.erledigt_von or r.von %} · {{ r.erledigt_von or r.von }}{% endif %}</div><div style="margin-top:3px">{{r.beschreibung}}</div>
          {% if punkte.get(r.id) %}<div style="font-size:14px;color:var(--gr);font-weight:600">✓ {{ punkte[r.id]|map(attribute='text')|join(' · ') }}</div>{% endif %}
          {% if r.art=='kundendienst' %}{% set kt = kd_teile(r.id) %}{% if kt %}<div style="font-size:14px;font-weight:600;color:var(--gr)">Gewechselt: {{ kt|join(', ') }}</div>{% endif %}{% endif %}
          {% if rs is not none and w.aktuell is not none %}<div class="s">seitdem {{ std(w.aktuell - rs) }} {{U}}</div>{% endif %}
          {% if darf_loeschen %}<details class="bearb" style="margin-top:4px"><summary style="font-size:13px;color:var(--muted);cursor:pointer;list-style:none">✎ Bearbeiten</summary>
            <form method="post" class="box" style="border:none;padding:6px 0 0"><input type="hidden" name="art" value="rep_bearb"><input type="hidden" name="rid" value="{{r.id}}">
              <div class="row"><label class="f grow">Datum<input type="date" name="datum" value="{{r.datum}}" required></label>
              <label class="f grow">{{SL}}<input name="stand" inputmode="decimal" value="{{ std(rs) if rs is not none else (r.stand or '') }}"></label></div>
              <label class="f">Beschreibung<input name="beschreibung" value="{{r.beschreibung}}"></label>
              <button class="btn">Speichern</button>
            </form></details>{% endif %}
          {{ fotoreihe(r.id, false) }}
          <label style="display:inline-flex;align-items:center;gap:4px;font-size:13px;color:var(--muted);cursor:pointer;margin-top:2px;font-size:12px;opacity:.7"title="Foto hinzufügen" aria-label="Foto hinzufügen"><span style="font-size:18px;line-height:1">📷</span><input type="file" accept="image/*" class="fotoinput" data-rid="{{r.id}}" style="display:none"></label></div>
        {% if darf_loeschen %}<form method="post" onsubmit="return confirm('Eintrag löschen?')"><input type="hidden" name="art" value="rep_del"><input type="hidden" name="rid" value="{{r.id}}"><button class="del" aria-label="Löschen">✕</button></form>{% endif %}
      </div>{% endfor %}
    </div>{% else %}<p class="s">Noch nichts erledigt.</p>{% endif %}
    {% if not box %}{{ kd_form() }}{% endif %}
    <details><summary>+ Erledigte Arbeit nachtragen</summary>
      <form class="box" method="post" enctype="multipart/form-data"><input type="hidden" name="art" value="rep">
        <label class="f">Datum<input type="date" name="datum" value="{{heute}}" required></label>
        <label class="f">{{SL}}<input name="stand" inputmode="decimal"></label>
        {{ vorauswahl() }}
        <label class="f">Was wurde gemacht?<textarea name="beschreibung" required></textarea></label>
        {{ merken() }}
        <label class="f">Foto <span class="muted">(optional, z. B. Schaden oder Typenschild)</span><input type="file" name="foto" accept="image/*" class="fotofeld" style="height:auto;padding:10px 12px"></label>
        <button class="btn">Speichern</button>
      </form>
    </details>
  </div>

  {% if jahre %}
  <div class="list">
    <h2>{{ 'Kilometer pro Jahr' if car else 'Jahresstunden' }}</h2>
    <table>
      <tr><th>Jahr</th><th>Stand Ende</th><th class="r">{{ 'Kilometer' if car else 'Stunden' }}</th></tr>
      {% for j, ende, std_jahr in jahre %}
      <tr><td>{{j}}{% if j == jahr_jetzt %} <span class="muted">läuft</span>{% endif %}</td><td>{{ std(ende) }}</td>
          <td class="r"><b>{{ std(std_jahr) }}</b></td></tr>
      {% endfor %}
    </table>
    <div class="muted">Was du im Januar einträgst, zählt als Jahresende vom Vorjahr.</div>
  </div>
  {% endif %}

  {% if darf_drucken %}<a class="btn dark" href="/m/{{m.id}}/druck" style="text-decoration:none">🖨 Arbeitsliste drucken</a>{% endif %}
  {% if darf_loeschen %}<form method="post" onsubmit="return confirm('Maschine mit allen Einträgen löschen?')">
    <input type="hidden" name="art" value="del"><button class="del">Maschine löschen</button></form>{% endif %}
</main>{{ SENDEN_JS|safe }}
<script>
document.querySelectorAll('.aktionen button').forEach(function(k){
  k.addEventListener('click', function(e){
    e.preventDefault(); e.stopPropagation();          // Arbeit dabei nicht auf-/zuklappen
    var det = k.closest('details');
    if (k.classList.contains('ak-foto')) { k.parentNode.querySelector('.fotoinput').click(); }
    else if (k.classList.contains('ak-intern')) {
      var f = det.querySelector('form.senden'), zeigen = !det.open || f.style.display === 'none';
      det.open = true; f.style.display = zeigen ? 'flex' : 'none';
      if (zeigen) f.scrollIntoView({block: 'nearest', behavior: 'smooth'});
    } else {
      var t = k.dataset.text;
      if (navigator.share) { navigator.share({text: t}).catch(function(){}); }
      else if (navigator.clipboard) { navigator.clipboard.writeText(t).then(function(){ alert('Text kopiert – jetzt in WhatsApp oder Mail einfügen.'); }); }
      else { prompt('Text kopieren:', t); }
    }
  });
});
</script>
<div id="fotoansicht" style="display:none;position:fixed;inset:0;z-index:50;background:rgba(0,0,0,.92);flex-direction:column;align-items:center;justify-content:center;padding:calc(12px + env(safe-area-inset-top)) 12px calc(12px + env(safe-area-inset-bottom))">
  <img id="fa-bild" alt="Foto" style="max-width:100%;max-height:78vh;border-radius:8px">
  <div id="fa-info" style="color:#ddd;font-size:14px;margin-top:10px"></div>
  <div class="row" style="margin-top:14px;gap:12px">
    <button type="button" class="btn" id="fa-zu" style="background:#fff;color:#1C1F1A">Schließen</button>
    {% if darf_loeschen %}<form method="post" onsubmit="return confirm('Foto löschen?')"><input type="hidden" name="art" value="foto_del"><input type="hidden" name="fid" id="fa-fid">
      <button class="btn" style="background:#9B1C12">Löschen</button></form>{% endif %}
  </div>
</div>
<div id="fotolaedt" style="display:none;position:fixed;left:50%;bottom:calc(24px + env(safe-area-inset-bottom));transform:translateX(-50%);background:#1C1F1A;color:#fff;padding:10px 16px;border-radius:999px;font-size:14px;z-index:60">Foto wird hochgeladen …</div>
<script>
(function(){
  var fa = document.getElementById('fotoansicht');
  document.querySelectorAll('.fbild').forEach(function(b){ b.onclick = function(){
    document.getElementById('fa-bild').src = '/foto/' + b.dataset.fid;
    document.getElementById('fa-info').textContent = b.dataset.info;
    var f = document.getElementById('fa-fid'); if (f) f.value = b.dataset.fid;
    fa.style.display = 'flex';
  }});
  document.getElementById('fa-zu').onclick = function(){ fa.style.display = 'none'; };
  fa.onclick = function(e){ if (e.target === fa) fa.style.display = 'none'; };

  // Foto im Handy verkleinern (max. 1600 px), dann hochladen
  function verkleinern(datei, fertig){
    var img = new Image(), url = URL.createObjectURL(datei);
    img.onload = function(){
      var max = 1600, w = img.naturalWidth, h = img.naturalHeight, f = Math.min(1, max / Math.max(w, h));
      var c = document.createElement('canvas'); c.width = Math.round(w * f); c.height = Math.round(h * f);
      c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url);
      c.toBlob(function(b){ fertig(b || datei); }, 'image/jpeg', 0.82);
    };
    img.onerror = function(){ URL.revokeObjectURL(url); fertig(datei); };
    img.src = url;
  }
  document.querySelectorAll('input.fotofeld').forEach(function(inp){
    inp.form.addEventListener('submit', function(e){
      var datei = inp.files && inp.files[0]; if (!datei) return;      // ohne Foto: ganz normal senden
      e.preventDefault();
      var form = inp.form, hinweis = document.getElementById('fotolaedt'); hinweis.style.display = 'block';
      verkleinern(datei, function(blob){
        var fd = new FormData(form); fd.set('foto', blob, 'foto.jpg');
        fetch(location.pathname, {method: 'POST', body: fd, credentials: 'same-origin'})
          .then(function(){ location.href = location.pathname; })
          .catch(function(){ hinweis.style.display = 'none'; alert('Keine Verbindung – nicht gespeichert.'); });
      });
    });
  });
  document.querySelectorAll('.fotoinput').forEach(function(inp){ inp.onchange = function(){
    var datei = inp.files && inp.files[0]; if (!datei) return;
    var hinweis = document.getElementById('fotolaedt'); hinweis.style.display = 'block';
    verkleinern(datei, function(blob){
      var fd = new FormData(); fd.append('rid', inp.dataset.rid); fd.append('foto', blob, 'foto.jpg');
      fetch('/m/{{m.id}}/foto', {method: 'POST', body: fd, credentials: 'same-origin'})
        .then(function(r){ return r.json().catch(function(){ return {ok: false, fehler: 'Hochladen fehlgeschlagen.'}; }); })
        .then(function(j){ if (j.ok) location.reload(); else { hinweis.style.display = 'none'; alert(j.fehler || 'Hochladen fehlgeschlagen.'); } })
        .catch(function(){ hinweis.style.display = 'none'; alert('Keine Verbindung – Foto nicht gespeichert.'); });
    });
  }});
})();
</script>""", m=m, reps=reps, offen=offen, teile=teile, status=STATUS, w=w, jahre=jahre, std=std,
        stunden_liste=stunden_liste, stand_hinweis=stand_hinweis, einsatz_laeuft=einsatz_laeuft, einsatz_summe=einsatz_summe, einsatz_liste=einsatz_liste,
        einsatz_namen=einsatz_namen, einsatz_jahr=einsatz_jahr, einsatz_jahre=einsatz_jahre, zahl=zahl, wl=wl, kd_teile=kd_teile, alter=alter, kategorien=KATEGORIEN, vorlagen=vorlagen, teile_je=teile_je, ziele=senden_ziele(), punkte_liste=punkte_liste, checklisten=checklisten, punkte=punkte, fotos=fotos,
        km_akt=km_aktuell(mid) if m["kategorie"] == "selbst" else None, tuev=tuev_status(m), tuev_vorschlag=tuev_vorschlag(m),
        car=m["kategorie"] == "fzg", U="km" if m["kategorie"] == "fzg" else "Std.",
        SL="Kilometerstand" if m["kategorie"] == "fzg" else "Stundenstand", fehler=request.args.get("fehler"), heute=datetime.date.today().isoformat(),
        jahr_jetzt=datetime.date.today().year - (1 if datetime.date.today().month == 1 else 0))


# ---------- Offene Teile ----------
VORLAGEN = """
<header><a class="back" href="javascript:history.back()">‹ Zurück</a><h1>Vorlagen</h1></header>
<main>
  {% if ok %}<div class="hint ok"><b>{{ok}}</b></div>{% endif %}
  <div class="list">
    <h2>Vorauswahl für Arbeiten</h2>
    <div class="chips">{% for v in vorauswahl %}{% if darf_vorlagen %}<form method="post" style="display:inline" data-frage="„{{v.name}}“ aus der Vorauswahl löschen?" onsubmit="return confirm(this.dataset.frage)">
      <input type="hidden" name="art" value="v_del"><input type="hidden" name="vid" value="{{v.id}}">
      <button class="chip" title="Löschen">{{v.name}} ✕</button></form>{% else %}<span class="chip">{{v.name}}</span>{% endif %}{% else %}<span class="s">Noch keine Vorauswahl.</span>{% endfor %}</div>
    <div class="muted">{{ 'Antippen löscht den Eintrag aus der Vorauswahl.' if darf_vorlagen else 'Neue anlegen geht. Ändern und Löschen darf nur, wer die Freigabe hat.' }}</div>
    <form method="post" class="row"><input type="hidden" name="art" value="v_neu">
      <input name="name" required placeholder="Neue Vorauswahl, z. B. Kühler ausblasen"><button class="btn">+</button></form>
  </div>

  <div class="list" id="checklisten">
    <h2>Checklisten</h2>
    {% for cl in liste %}{% if darf_vorlagen %}
    <form class="box" method="post"><input type="hidden" name="art" value="speichern"><input type="hidden" name="cid" value="{{cl.id}}">
      <label class="f">Name<input name="name" value="{{cl.name}}" required></label>
      <label class="f">Punkte (einer pro Zeile)<textarea name="punkte" style="height:120px">{{cl.punkte}}</textarea></label>
      <button class="btn">Speichern</button>
    </form>
    <form method="post" onsubmit="return confirm('Checkliste löschen?')"><input type="hidden" name="art" value="loeschen"><input type="hidden" name="cid" value="{{cl.id}}"><button class="del">„{{cl.name}}“ löschen</button></form>
    {% else %}<div class="box"><b>{{cl.name}}</b><div class="muted" style="white-space:pre-line">{{cl.punkte}}</div></div>{% endif %}
    {% endfor %}
    <form class="box" method="post"><input type="hidden" name="art" value="neu">
      <h2>Neue Checkliste</h2>
      <label class="f">Name<input name="name" required placeholder="z. B. Winterfest machen"></label>
      <label class="f">Punkte (einer pro Zeile)<textarea name="punkte" style="height:120px" placeholder="Abschmieren&#10;Frostschutz prüfen&#10;Batterie laden"></textarea></label>
      <button class="btn">Anlegen</button>
    </form>
    <div class="muted">Bereits angelegte Arbeiten auf den Maschinen ändern sich dadurch nicht.</div>
  </div>
</main>"""

@app.route("/checklisten")
def checklisten_alt():
    return redirect("/vorlagen#checklisten")

@app.route("/vorlagen", methods=["GET", "POST"])
def vorlagen():
    ok = None                          # anlegen dürfen alle, bearbeiten/löschen nur mit Freigabe
    if request.method == "POST":
        f = request.form
        name, punkte = f.get("name", "").strip(), "\n".join(punkte_liste(f.get("punkte")))
        if f["art"] == "v_neu" and name:
            db().execute("INSERT OR IGNORE INTO vorlage(name) VALUES(?)", (name,))
            ok = f"„{name}“ hinzugefügt."
        elif f["art"] in ("v_del", "speichern", "loeschen") and not darf_vorlagen():
            abort(403)
        elif f["art"] == "v_del":
            db().execute("DELETE FROM vorlage WHERE id=?", (f["vid"],))
            ok = "Aus der Vorauswahl gelöscht."
        elif f["art"] == "neu" and name:
            db().execute("INSERT INTO checkliste(name,punkte) VALUES(?,?)", (name, punkte))
            ok = f"„{name}“ angelegt."
        elif f["art"] == "speichern" and name:
            db().execute("UPDATE checkliste SET name=?, punkte=? WHERE id=?", (name, punkte, f["cid"]))
            ok = "Gespeichert."
        elif f["art"] == "loeschen":
            db().execute("DELETE FROM checkliste WHERE id=?", (f["cid"],))
            ok = "Checkliste gelöscht."
        db().commit()
    liste = db().execute("SELECT * FROM checkliste ORDER BY name").fetchall()
    vorauswahl = db().execute("SELECT * FROM vorlage ORDER BY name").fetchall()
    return page(VORLAGEN, liste=liste, vorauswahl=vorauswahl, ok=ok)

@app.route("/teil/<int:tid>/status", methods=["POST"])
def teil_status(tid):
    """Status eines Teils weiterschalten (benötigt → bestellt → erhalten) – von der Teile-Übersicht aus, ohne Neuladen."""
    if request.headers.get("X-Requested-With") != "fetch":
        abort(400)
    alt = db().execute("SELECT status FROM teil WHERE id=?", (tid,)).fetchone() or abort(404)
    neu = STATUS[(STATUS.index(alt["status"]) + 1) % 3] if alt["status"] in STATUS else STATUS[0]
    db().execute("UPDATE teil SET status=? WHERE id=?", (neu, tid))
    db().commit()
    return jsonify(status=neu)

@app.route("/teile")
def teile():
    rows = db().execute("""SELECT t.*, m.name AS mname, m.id AS mid, m.kennzeichen AS mkz, r.beschreibung AS fuer FROM teil t
        JOIN maschine m ON m.id=t.maschine_id LEFT JOIN reparatur r ON r.id=t.rep_id
        WHERE t.status!='erhalten' ORDER BY m.name, t.name""").fetchall()
    gruppen = [("Benötigt – noch bestellen", "benötigt", [t for t in rows if t["status"] == "benötigt"]),
               ("Bestellt – kommt noch", "bestellt", [t for t in rows if t["status"] == "bestellt"])]
    bestell = [{"maschine": t["mname"] + (" (" + t["mkz"] + ")" if t["mkz"] else ""), "name": t["name"], "nummer": t["nummer"] or "", "lieferant": (t["lieferant"] or "").strip()}
               for t in rows if t["status"] == "benötigt"]
    lieferanten = sorted({b["lieferant"] for b in bestell})
    return page("""
<header><a class="back" href="/">‹ Alle Maschinen</a><h1>Offene Teile</h1></header>
<main>
  {% if bestell %}
  <div class="box" style="background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;display:flex;flex-direction:column;gap:10px">
    <b>Bestellliste verschicken</b>
    {% if lieferanten|length > 1 %}<label class="f">Welche Teile?<select id="b-lief"><option value="__alle__">Alle „benötigt“-Teile ({{bestell|length}})</option>
      {% for l in lieferanten %}<option value="{{l}}">nur {{ l if l else 'ohne Lieferant' }}</option>{% endfor %}</select></label>{% endif %}
    <button class="btn" id="b-teilen" type="button">📤 Liste teilen (WhatsApp, Mail …)</button>
    {% if ziele %}<div class="muted" style="margin-top:4px">Oder direkt in der App an einen Benutzer schicken:</div>
    <form class="senden" style="display:flex;flex-direction:column;gap:6px;margin-top:8px"><input type="hidden" name="was" value="teile"><input type="hidden" name="lieferant" value="__alle__">
          <div class="row" style="gap:8px"><select name="uid" class="grow" style="min-width:0"><option value="">📤 Senden an …</option>{% for z in ziele %}<option value="{{z.id}}">{{z.name}} ({{z.wege}})</option>{% endfor %}</select>
          <button class="btn dark" style="flex:none">Senden</button></div><div class="ergebnis"></div></form>{% endif %}
    <div class="muted" id="b-info">Schickt alle Teile, die noch bestellt werden müssen, als fertigen Text.</div>
  </div>
  <script>
  (function(){
    var teile = {{ bestell|tojson }};
    function text(){
      var sel = document.getElementById('b-lief'), wahl = sel ? sel.value : '__alle__';
      var liste = wahl === '__alle__' ? teile : teile.filter(function(t){ return t.lieferant === wahl; });
      var l = (wahl === '__alle__') ? '' : wahl;
      var z = ['Teile bestellen' + (l ? ' bei ' + l : '') + ' (' + new Date().toLocaleDateString('de-DE') + '):'], m = null;
      liste.forEach(function(t){
        if (t.maschine !== m) { m = t.maschine; z.push(''); z.push(m + ':'); }
        z.push('– ' + t.name + (t.nummer ? ', Nr. ' + t.nummer : ''));
      });
      return z.join('\\n');
    }
    document.getElementById('b-teilen').onclick = function(){
      var t = text(), info = document.getElementById('b-info');
      if (navigator.share) { navigator.share({text: t}).catch(function(){}); }
      else if (navigator.clipboard) { navigator.clipboard.writeText(t).then(function(){ info.textContent = 'Liste kopiert – jetzt in WhatsApp oder Mail einfügen.'; }); }
      else { prompt('Liste kopieren:', t); }
    };
  })();
  </script>
  {% endif %}
  {% for titel, st, liste in gruppen %}
  <div class="list">
    <div class="row"><span class="badge {{st}}" style="padding:4px 6px"> </span><h2>{{titel}} ({{liste|length}})</h2></div>
    {% for t in liste %}
    <div class="card" style="align-items:center"><a class="grow" href="/m/{{t.mid}}#t{{t.id}}" style="text-decoration:none;color:inherit">
      <div class="s" style="font-weight:700;color:var(--fg)">{{t.mname}}{% if t.mkz %} · {{t.mkz}}{% endif %}</div>
      <div class="t" style="font-size:15px">{{t.name}}</div>
      <div class="s">{% if t.nummer %}Nr. {{t.nummer}}{% endif %}{% if t.fuer %}{{ ' · ' if t.nummer }}für: {{t.fuer}}{% endif %}{% if t.lieferant %}{{ ' · ' if t.nummer or t.fuer }}{{t.lieferant}}{% endif %}</div></a>
      <button type="button" class="badge {{t.status}} st-knopf" data-tid="{{t.id}}" style="height:34px;min-width:90px;cursor:pointer;flex:none" title="Status weiterschalten">{{t.status}}</button></div>
    {% else %}<p class="s">Nichts.</p>{% endfor %}
  </div>
  {% endfor %}
<script>
document.querySelectorAll('.st-knopf').forEach(function(b){
  b.addEventListener('click', function(){
    b.disabled = true;
    fetch('/teil/' + b.dataset.tid + '/status', {method: 'POST', headers: {'X-Requested-With': 'fetch'}})
      .then(function(r){ return r.ok ? r.json() : Promise.reject(); })
      .then(function(d){ b.className = 'badge ' + d.status + ' st-knopf'; b.textContent = d.status; })
      .catch(function(){ alert('Status konnte nicht geändert werden.'); })
      .then(function(){ b.disabled = false; });
  });
});
</script>
</main>{{ SENDEN_JS|safe }}""", gruppen=gruppen, bestell=bestell, lieferanten=lieferanten, ziele=senden_ziele())


@app.route("/vorschlaege")
def vorschlaege():
    """Vorschläge für die Suche, während man tippt (Maschinen, Arbeiten, Teile)."""
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:                       # Vorschläge erst ab dem 2. Buchstaben
        return jsonify([])
    l = f"%{q}%"
    out = []
    for m in db().execute("""SELECT id, name, kennzeichen, nummer, typ FROM maschine
                             WHERE name LIKE ? OR kennzeichen LIKE ? OR nummer LIKE ? OR typ LIKE ?
                             ORDER BY name LIMIT 5""", (l, l, l, l)):
        out.append({"art": "Maschine", "text": m["name"], "zusatz": " · ".join(x for x in (m["kennzeichen"], m["typ"]) if x),
                    "url": f"/m/{m['id']}"})
    if len(q) >= 2:
        for r in db().execute("""SELECT r.beschreibung, r.erledigt, r.datum, m.name, m.id FROM reparatur r
                                 JOIN maschine m ON m.id=r.maschine_id WHERE r.beschreibung LIKE ?
                                 ORDER BY r.erledigt, r.datum DESC LIMIT 5""", (l,)):
            out.append({"art": "Arbeit", "text": r["beschreibung"], "url": f"/m/{r['id']}",
                        "zusatz": r["name"] + (" · erledigt " + datum_de(r["datum"]) if r["erledigt"] else " · offen")})
        for t in db().execute("""SELECT t.name, t.nummer, t.status, m.name AS mname, m.id FROM teil t
                                 JOIN maschine m ON m.id=t.maschine_id WHERE t.name LIKE ? OR t.nummer LIKE ?
                                 ORDER BY t.status='erhalten', t.name LIMIT 5""", (l, l)):
            out.append({"art": "Teil", "text": t["name"], "url": f"/m/{t['id']}",
                        "zusatz": t["mname"] + (" · Nr. " + t["nummer"] if t["nummer"] else "") + " · " + t["status"]})
    return jsonify(out)


def senden_ziele():
    """Benutzer, denen man etwas direkt schicken kann (Pushover-Key bzw. E-Mail eingetragen und Kanal an)."""
    po = aktiv("po") and meta_get("po_token").strip()
    nt = aktiv("ntfy")
    ma = aktiv("mail") and meta_get("mail_server").strip()
    out = []
    for u in db().execute("SELECT id, name, po_key, ntfy, mail FROM benutzer ORDER BY name"):
        wege = (["Pushover"] if po and (u["po_key"] or "").strip() else []) + (["ntfy"] if nt and ntfy_kanal_ok(u["ntfy"]) else []) \
               + (["Mail"] if ma and "@" in (u["mail"] or "") else [])
        if wege:
            out.append({"id": u["id"], "name": u["name"], "wege": " + ".join(wege)})
    return out

@app.route("/senden", methods=["POST"])
def senden():
    """Eine Arbeit oder die Bestellliste direkt an einen Benutzer schicken."""
    f = request.form
    u = db().execute("SELECT * FROM benutzer WHERE id=?", (f.get("uid"),)).fetchone()
    if not u:
        return jsonify(ok=False, text="Bitte einen Empfänger auswählen.")
    absender = g.user["name"]
    if f.get("was") == "arbeit":
        r = db().execute("""SELECT r.*, m.name AS mname, m.kennzeichen FROM reparatur r JOIN maschine m ON m.id=r.maschine_id
                            WHERE r.id=?""", (f.get("rid"),)).fetchone()
        if not r:
            return jsonify(ok=False, text="Arbeit nicht gefunden.")
        titel = f"Arbeit: {r['mname']}"
        z = [f"{r['mname']}{' · ' + r['kennzeichen'] if r['kennzeichen'] else ''}", "", r["beschreibung"]]
        pl = db().execute("SELECT * FROM punkt WHERE rep_id=? ORDER BY id", (r["id"],)).fetchall()
        if pl:
            z += [""] + [("✓ " if p_["erledigt"] else "☐ ") + p_["text"] for p_ in pl]
        tl = db().execute("SELECT * FROM teil WHERE rep_id=? ORDER BY name", (r["id"],)).fetchall()
        if tl:
            z += ["", "Teile:"] + [f"– {t['name']}{', Nr. ' + t['nummer'] if t['nummer'] else ''} ({t['status']})" for t in tl]
    elif f.get("was") == "teile":
        lief = f.get("lieferant", "__alle__")
        rows = db().execute("""SELECT t.*, m.name AS mname FROM teil t JOIN maschine m ON m.id=t.maschine_id
                               WHERE t.status='benötigt' ORDER BY m.name, t.name""").fetchall()
        if lief != "__alle__":
            rows = [t for t in rows if (t["lieferant"] or "").strip() == lief]
        if not rows:
            return jsonify(ok=False, text="Keine Teile zum Bestellen.")
        titel = "Teile bestellen" + (f" bei {lief}" if lief not in ("__alle__", "") else "")
        z, letzte = [], None
        for t in rows:
            if t["mname"] != letzte:
                z += (["", t["mname"] + ":"] if z else [t["mname"] + ":"]); letzte = t["mname"]
            z.append(f"– {t['name']}{', Nr. ' + t['nummer'] if t['nummer'] else ''}")
    elif f.get("was") == "uebersicht":
        titel = f"Übersicht {datetime.date.today():%d.%m.%Y}"
        z = [f"{absender} hat dir die aktuelle Übersicht geschickt.", ""] + [bericht()[0]]
    else:
        abort(400)
    text = "\n".join(z) + ("" if f.get("was") == "uebersicht" else f"\n\nGeschickt von {absender}")
    ergebnisse, ok_irgendwo = [], False
    if aktiv("po") and (u["po_key"] or "").strip() and meta_get("po_token").strip():
        po_text = text
        if f.get("was") == "uebersicht":
            po_text = "\n".join(t for _, t in faellig_liste()) or "Zurzeit ist nichts fällig. 👍"
        ok, msg = pushover(po_text, "Maschinen – " + titel, an=[u["po_key"].strip()])
        ok_irgendwo |= ok; ergebnisse.append("Pushover " + ("✓" if ok else "✗ " + msg))
    if aktiv("ntfy") and ntfy_kanal_ok(u["ntfy"]):
        nt_text = "\n".join(t for _, t in faellig_liste()) or "Zurzeit ist nichts fällig. 👍" if f.get("was") == "uebersicht" else text
        ok, msg = ntfy(nt_text, "Maschinen – " + titel, an=[u["ntfy"].strip()])
        ok_irgendwo |= ok; ergebnisse.append("ntfy " + ("✓" if ok else "✗ " + msg))
    if aktiv("mail") and "@" in (u["mail"] or "") and meta_get("mail_server").strip():
        ok, msg = mail_senden("Maschinen – " + titel, text, an=[u["mail"].strip()], anhang=f.get("was") == "uebersicht")
        ok_irgendwo |= ok; ergebnisse.append("Mail " + ("✓" if ok else "✗ " + msg))
    if not ergebnisse:
        return jsonify(ok=False, text=f"{u['name']} hat weder Pushover, ntfy noch Mail eingetragen.")
    return jsonify(ok=ok_irgendwo, text=f"An {u['name']} gesendet: " + ", ".join(ergebnisse) if ok_irgendwo
                   else "Nicht gesendet: " + ", ".join(ergebnisse))

SENDEN_JS = """<script>
document.querySelectorAll('form.senden').forEach(function(f){
  f.addEventListener('submit', function(e){
    e.preventDefault();
    var aus = f.querySelector('.ergebnis'), knopf = f.querySelector('button');
    var lief = document.getElementById('b-lief'); if (lief && f.lieferant) f.lieferant.value = lief.value;
    knopf.disabled = true; aus.textContent = 'Wird gesendet …'; aus.className = 'ergebnis muted';
    fetch('/senden', {method: 'POST', body: new FormData(f), credentials: 'same-origin'})
      .then(function(r){ return r.json(); })
      .then(function(j){ aus.textContent = j.text; aus.className = 'ergebnis hint ' + (j.ok ? 'ok' : 'rot'); })
      .catch(function(){ aus.textContent = 'Keine Verbindung.'; aus.className = 'ergebnis hint rot'; })
      .finally(function(){ knopf.disabled = false; });
  });
});
</script>"""


@app.route("/arbeiten")
def arbeiten():
    rows = db().execute("""SELECT r.*, m.name AS mname, m.id AS mid, m.kennzeichen, m.kategorie,
               (SELECT COUNT(*) FROM punkt p WHERE p.rep_id=r.id) AS p_alle,
               (SELECT COUNT(*) FROM punkt p WHERE p.rep_id=r.id AND p.erledigt=1) AS p_fertig,
               (SELECT COUNT(*) FROM teil t WHERE t.rep_id=r.id AND t.status!='erhalten') AS t_fehlt
        FROM reparatur r JOIN maschine m ON m.id=r.maschine_id
        WHERE r.erledigt=0 ORDER BY m.name, r.id""").fetchall()
    punkte, teile_je = {}, {}
    for pk in db().execute("SELECT p.* FROM punkt p JOIN reparatur r ON r.id=p.rep_id WHERE r.erledigt=0 ORDER BY p.id"):
        punkte.setdefault(pk["rep_id"], []).append(pk)
    for t in db().execute("SELECT t.* FROM teil t JOIN reparatur r ON r.id=t.rep_id WHERE r.erledigt=0 ORDER BY t.name"):
        teile_je.setdefault(t["rep_id"], []).append(t)
    gruppen, staende = [], {}
    for r in rows:
        if r["mid"] not in staende:
            staende[r["mid"]] = wartung(r["mid"])["aktuell"] if r["kategorie"] in MIT_ZAEHLER else None
        if not gruppen or gruppen[-1][0]["mid"] != r["mid"]:
            gruppen.append((r, []))
        gruppen[-1][1].append(r)
    return page("""
<header><a class="back" href="/">‹ Alle Maschinen</a><h1>Offene Arbeiten ({{ rows|length }})</h1></header>
<main>
  {% for m, liste in gruppen %}
  <div class="list">
    <div class="label">{{ m.mname }}{% if m.kennzeichen and m.kategorie != 'anbau' %} · {{ m.kennzeichen }}{% endif %} ({{ liste|length }})</div>
    {% for r in liste %}
    <div class="wisch" data-loeschen="{{ 1 if darf_loeschen else 0 }}">
    {% set st %}{{r.mname}}{% if r.kennzeichen %} ({{r.kennzeichen}}){% endif %} – Arbeit:
{{r.beschreibung}}{% for p_ in punkte.get(r.id, []) %}
{{ '✓' if p_.erledigt else '☐' }} {{p_.text}}{% endfor %}{% if teile_je.get(r.id) %}

Teile:{% for t in teile_je.get(r.id) %}
– {{t.name}}{% if t.nummer %}, Nr. {{t.nummer}}{% endif %} ({{t.status}}){% endfor %}{% endif %}{% endset %}
    <div class="wbahn" style="position:relative;border-radius:14px;overflow:hidden">
      <div class="whinten" style="visibility:hidden;position:absolute;inset:0;display:flex;justify-content:space-between;align-items:stretch">
        <div style="display:flex">{% if darf_loeschen %}<button type="button" class="w-del" aria-label="Löschen" style="width:76px;border:0;background:#C0392B;color:#fff;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;font-size:12px;cursor:pointer"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M6 6l1 14h10l1-14"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>Löschen</button>{% endif %}</div>
        <div style="display:flex"><button type="button" class="w-mehr" aria-label="Mehr" style="width:76px;border:0;background:#8E8E93;color:#fff;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;font-size:12px;cursor:pointer"><span style="font-size:22px;line-height:18px">•••</span>Mehr</button>
          <button type="button" class="w-ok" aria-label="Erledigt" style="width:76px;border:0;background:#1F7A4D;color:#fff;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;font-size:12px;cursor:pointer"><span style="font-size:24px;line-height:20px">✓</span>Erledigt</button></div>
      </div>
      <a class="card" href="/m/{{ r.mid }}#a{{ r.id }}" style="position:relative;margin:0;transition:transform .25s;touch-action:pan-y"><div class="grow">
      <div class="t" style="font-size:15px">{{ r.beschreibung }}</div>
      <div class="s">{% if r.datum %}seit {{ r.datum|datum }}{% endif %}{% if r.von %} · {{ r.von }}{% endif %}{% if r.p_alle %} · {{ r.p_fertig }}/{{ r.p_alle }} erledigt{% endif %}</div>
      {% if r.t_fehlt %}<span class="badge benötigt" style="display:inline-block;margin-top:4px;font-size:12px;padding:2px 8px">wartet auf {{ r.t_fehlt }} {{ 'Teil' if r.t_fehlt == 1 else 'Teile' }}</span>{% endif %}
    </div><span style="font-size:22px;color:#9AA096">›</span></a>
    </div>
    <div class="mehrbox" hidden style="margin-top:6px;border:1px solid var(--line);border-radius:14px;overflow:hidden">
      <input type="file" accept="image/*" class="fotoinput2" data-rid="{{r.id}}" data-mid="{{r.mid}}" style="display:none">
      <button type="button" class="ak-foto" style="display:flex;align-items:center;gap:10px;width:100%;height:46px;padding:0 14px;font-size:16px;background:var(--card);border:0;color:var(--fg);cursor:pointer;text-align:left">📷 <span class="grow">Foto hinzufügen</span></button>
      {% if ziele %}<button type="button" class="ak-intern" style="display:flex;align-items:center;gap:10px;width:100%;height:46px;padding:0 14px;font-size:16px;background:var(--card);border:0;border-top:1px solid var(--line2);color:var(--fg);cursor:pointer;text-align:left">✉️ <span class="grow">An Benutzer senden</span></button>{% endif %}
      <button type="button" class="ak-teilen" data-text="{{ st }}" style="display:flex;align-items:center;gap:10px;width:100%;height:46px;padding:0 14px;font-size:16px;background:var(--card);border:0;border-top:1px solid var(--line2);color:var(--fg);cursor:pointer;text-align:left"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v12"/><path d="M8 7l4-4 4 4"/><path d="M5 11v8a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-8"/></svg> <span class="grow">Extern teilen (WhatsApp, Mail …)</span></button>
      <div class="fotohinweis muted" hidden style="padding:8px 14px;border-top:1px solid var(--line2)"></div>
    </div>
    {% if ziele %}<form class="senden" style="display:none;flex-direction:column;gap:6px;margin-top:6px;margin-bottom:2px"><input type="hidden" name="was" value="arbeit"><input type="hidden" name="rid" value="{{r.id}}">
      <div class="row" style="gap:8px"><select name="uid" class="grow" style="min-width:0"><option value="">📤 Senden an …</option>{% for z in ziele %}<option value="{{z.id}}">{{z.name}} ({{z.wege}})</option>{% endfor %}</select>
      <button class="btn dark" style="flex:none">Senden</button></div><div class="ergebnis"></div></form>{% endif %}
    <form method="post" action="/m/{{ r.mid }}" class="box abhaken" hidden style="margin-top:6px;display:flex;flex-direction:column;gap:8px;border:1px solid #1F7A4D">
      <input type="hidden" name="art" value="erledigt"><input type="hidden" name="rid" value="{{ r.id }}"><input type="hidden" name="zurueck" value="arbeiten">
      <b style="font-size:15px">„{{ r.beschreibung }}“ erledigt?</b>
      <div class="row">{% if r.kategorie in mit_zaehler %}<label class="f grow">{{ 'Kilometer' if r.kategorie == 'fzg' else 'Stunden' }}<input name="stand" inputmode="decimal" value="{{ staende[r.mid]|round|int if staende[r.mid] is not none else '' }}"></label>{% endif %}
        <label class="f grow">Datum<input type="date" name="datum" value="{{ heute }}"></label></div>
      <div class="row" style="gap:8px"><button type="button" class="btn zu" style="background:var(--card);color:var(--fg);border:1px solid var(--eingabe)">Abbrechen</button>
        <button class="btn grow" style="background:#1F7A4D">✓ Erledigt</button></div>
    </form>
    {% if darf_loeschen %}<form method="post" action="/m/{{ r.mid }}" class="loeschen" hidden><input type="hidden" name="art" value="rep_del"><input type="hidden" name="rid" value="{{ r.id }}"><input type="hidden" name="zurueck" value="arbeiten"></form>{% endif %}
    </div>
    {% endfor %}
  </div>
  {% else %}<p>Keine offenen Arbeiten. 👍</p>{% endfor %}
  {% if rows %}<div class="muted">Tipp: Arbeit nach links wischen = erledigt oder mehr{% if darf_loeschen %}, nach rechts wischen = löschen{% endif %}.</div>{% endif %}
</main>
<style>.abhaken[hidden],.mehrbox[hidden]{display:none!important}.wisch{margin-bottom:0}.wbahn .card{border-radius:14px}</style>
{{ SENDEN_JS|safe }}
<script>
function verkleinern(datei, fertig){
  var img = new Image(), url = URL.createObjectURL(datei);
  img.onload = function(){
    var max = 1600, w = img.naturalWidth, h = img.naturalHeight, f = Math.min(1, max / Math.max(w, h));
    var c = document.createElement('canvas'); c.width = Math.round(w * f); c.height = Math.round(h * f);
    c.getContext('2d').drawImage(img, 0, 0, c.width, c.height); URL.revokeObjectURL(url);
    c.toBlob(function(b){ fertig(b || datei); }, 'image/jpeg', 0.82);
  };
  img.onerror = function(){ URL.revokeObjectURL(url); fertig(datei); };
  img.src = url;
}
var alleWisch = [];
document.querySelectorAll('.wisch').forEach(function(w){
  var karte = w.querySelector('.card'), form = w.querySelector('.abhaken'), mehr = w.querySelector('.mehrbox'),
      sendf = w.querySelector('form.senden'), darfDel = w.dataset.loeschen === '1',
      LINKS = -152, RECHTS = 76, pos = 0, x0 = null, y0 = 0, dx = 0, quer = null;
  var hinten = w.querySelector('.whinten');
  function setze(p, weich){ pos = p; karte.style.transition = weich === false ? 'none' : 'transform .25s'; karte.style.transform = p ? 'translateX(' + p + 'px)' : '';
    if (p) hinten.style.visibility = 'visible';
    else setTimeout(function(){ if (!pos) hinten.style.visibility = 'hidden'; }, weich === false ? 0 : 260); }
  function zuklappen(){ setze(0); }
  function alleZu(){ form.hidden = true; mehr.hidden = true; if (sendf) sendf.style.display = 'none'; }
  w.zuklappen = zuklappen; alleWisch.push(w);
  karte.addEventListener('touchstart', function(e){ var t = e.touches[0]; if (t.clientX < 40 && pos === 0) { x0 = null; return; }   // linker Rand = zurück
    alleWisch.forEach(function(a){ if (a !== w) a.zuklappen(); });
    x0 = t.clientX; y0 = t.clientY; dx = 0; quer = null; }, {passive: true});
  karte.addEventListener('touchmove', function(e){
    if (x0 === null) return;
    var t = e.touches[0]; dx = t.clientX - x0;
    if (quer === null && (Math.abs(dx) > 8 || Math.abs(t.clientY - y0) > 8)) quer = Math.abs(dx) > Math.abs(t.clientY - y0);
    if (!quer) return;
    var p = pos + dx; p = Math.max(LINKS - 30, Math.min(darfDel ? RECHTS + 30 : 0, p));
    setze(p, false);
  }, {passive: true});
  karte.addEventListener('touchend', function(){
    if (x0 === null) return; x0 = null;
    if (!quer) return;
    karte.dataset.gewischt = '1';
    var p = pos;
    if (p < LINKS / 2) setze(LINKS); else if (darfDel && p > RECHTS / 2) setze(RECHTS); else setze(0);
  });
  karte.addEventListener('click', function(e){
    if (karte.dataset.gewischt) { e.preventDefault(); delete karte.dataset.gewischt; return; }
    if (pos !== 0) { e.preventDefault(); zuklappen(); }      // offen -> erst mal nur zuschieben
  });
  w.querySelector('.w-ok').addEventListener('click', function(){ zuklappen(); var war = !form.hidden; alleZu(); form.hidden = war; });
  w.querySelector('.w-mehr').addEventListener('click', function(){ zuklappen(); var war = !mehr.hidden; alleZu(); mehr.hidden = war; });
  var del = w.querySelector('.w-del');
  if (del) del.addEventListener('click', function(){
    if (confirm('Arbeit „' + w.querySelector('.t').textContent.trim() + '“ wirklich löschen?')) { var lf = w.querySelector('form.loeschen'); if (lf.requestSubmit) lf.requestSubmit(); else lf.submit(); }
    else zuklappen();
  });
  form.querySelector('.zu').addEventListener('click', function(){ form.hidden = true; });
  w.querySelectorAll('.mehrbox button').forEach(function(k){
    k.addEventListener('click', function(){
      if (k.classList.contains('ak-foto')) w.querySelector('.fotoinput2').click();
      else if (k.classList.contains('ak-intern')) sendf.style.display = sendf.style.display === 'none' ? 'flex' : 'none';
      else {
        var t = k.dataset.text;
        if (navigator.share) navigator.share({text: t}).catch(function(){});
        else if (navigator.clipboard) navigator.clipboard.writeText(t).then(function(){ alert('Text kopiert – jetzt in WhatsApp oder Mail einfügen.'); });
        else prompt('Text kopieren:', t);
      }
    });
  });
  var inp = w.querySelector('.fotoinput2');
  inp.onchange = function(){
    var datei = inp.files && inp.files[0]; if (!datei) return;
    var h = w.querySelector('.fotohinweis'); h.hidden = false; h.textContent = 'Foto wird hochgeladen …';
    verkleinern(datei, function(blob){
      var fd = new FormData(); fd.append('rid', inp.dataset.rid); fd.append('foto', blob, 'foto.jpg');
      fetch('/m/' + inp.dataset.mid + '/foto', {method: 'POST', body: fd, credentials: 'same-origin'})
        .then(function(r){ return r.json().catch(function(){ return {ok: false}; }); })
        .then(function(j){ h.textContent = j.ok ? '📷 Foto gespeichert.' : (j.fehler || 'Hochladen fehlgeschlagen.'); inp.value = ''; })
        .catch(function(){ h.textContent = 'Keine Verbindung – Foto nicht gespeichert.'; });
    });
  };
});
</script>""", rows=rows, gruppen=gruppen, staende=staende, mit_zaehler=MIT_ZAEHLER, punkte=punkte, teile_je=teile_je, ziele=senden_ziele(), heute=datetime.date.today().isoformat())


def schluessel():
    """Geheimer Schlüssel für die Anmelde-Cookies: aus MASCHINEN_SECRET_KEY, sonst einmal erzeugt und in der DB gespeichert."""
    if len(os.environ.get("MASCHINEN_SECRET_KEY", "")) >= 32:
        return os.environ["MASCHINEN_SECRET_KEY"]
    c = sqlite3.connect(DB)
    r = c.execute("SELECT v FROM meta WHERE k='secret'").fetchone()
    if not r:
        r = (secrets.token_hex(32),)
        c.execute("INSERT INTO meta VALUES('secret',?)", r)
        c.commit()
    c.close()
    return r[0]

# ---------------- Einstellungen, Sicherung auf USB-Stick, Pushover ----------------
GEHEIM_ENV = {"po_token": "MASCHINEN_PUSHOVER_TOKEN", "mail_pw": "MASCHINEN_MAIL_PASSWORT"}

def meta_get(k, standard=""):
    if k in GEHEIM_ENV and os.environ.get(GEHEIM_ENV[k]):      # Schlüssel aus Umgebungsvariable haben Vorrang
        return os.environ[GEHEIM_ENV[k]]
    r = sqlite3.connect(DB).execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r[0] if r and r[0] is not None else standard

def meta_set(k, v):
    c = sqlite3.connect(DB)
    c.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (k, v))
    c.commit(); c.close()

def pushover(text, titel="Maschinen", an=None):
    """Schickt eine Nachricht an Pushover (an = Liste von Keys, sonst alle). Gibt (ok, Meldung) zurück."""
    import urllib.request, urllib.parse, json
    user, token = ",".join(po_empfaenger() if an is None else an), meta_get("po_token").strip()
    if not user or not token:
        return False, "Pushover ist noch nicht eingerichtet."
    daten = urllib.parse.urlencode({"token": token, "user": user, "title": titel, "message": text[:1000],
                                    "url": meta_get("app_url"), "url_title": "App öffnen"}).encode()
    try:
        with urllib.request.urlopen("https://api.pushover.net/1/messages.json", daten, timeout=20) as r:
            j = json.loads(r.read().decode())
        return (j.get("status") == 1), ("Gesendet." if j.get("status") == 1 else ", ".join(j.get("errors", ["Fehler"])))
    except Exception as e:
        try:
            j = json.loads(e.read().decode())          # Pushover sagt, was falsch ist (z. B. falscher Schlüssel)
            return False, ", ".join(j.get("errors", [str(e)]))
        except Exception:
            return False, f"Keine Verbindung zu Pushover ({e.__class__.__name__})."

EMPF_ARTEN = [("alles", "Alles: Fälliges und Übersichten"), ("faellig", "Nur wenn etwas fällig ist"),
              ("uebersicht", "Nur die Übersicht (Woche/Monat)"),
              ("direkt", "Nichts automatisch – nur was man ihm schickt")]

def _benutzer_empf(spalte, art):
    """Benutzer-Empfänger. art: None = alle, 'uebersicht' = 'alles' + 'uebersicht', 'faellig' = 'alles' + 'faellig'."""
    erlaubt = {None: ("alles", "faellig", "uebersicht", "direkt"), "uebersicht": ("alles", "uebersicht"),
               "faellig": ("alles", "faellig")}[art]
    return [r[0].strip() for r in sqlite3.connect(DB).execute(
        f"SELECT {spalte} FROM benutzer WHERE {spalte} IS NOT NULL AND trim({spalte})!='' AND COALESCE(empf,'alles') IN ({','.join('?' * len(erlaubt))})",
        erlaubt)]

NTFY_KANAL = _re.compile(r"[A-Za-z0-9_-]{1,64}")

def ntfy_kanal_ok(k):
    return bool(NTFY_KANAL.fullmatch((k or "").strip()))

def ntfy_empfaenger(art=None):
    """ntfy-Kanäle: der in den Einstellungen (bekommt alles) + Kanäle der Benutzer je nach ihrer Einstellung."""
    k = [meta_get("ntfy_kanal").strip()] + _benutzer_empf("ntfy", art)
    return list(dict.fromkeys(x for x in k if ntfy_kanal_ok(x)))[:50]

def ntfy_server():
    s_ = (meta_get("ntfy_server") or "https://ntfy.sh").strip().rstrip("/")
    return s_ if s_.startswith("https://") or s_.startswith("http://") else "https://ntfy.sh"

def ntfy(text, titel="Maschinen", an=None):
    """Schickt eine Nachricht über ntfy (kostenlos) an die Kanäle (an = Liste, sonst alle). Gibt (ok, Meldung) zurück."""
    import urllib.request, json
    kanaele = ntfy_empfaenger() if an is None else [k for k in an if ntfy_kanal_ok(k)]
    if not kanaele:
        return False, "ntfy ist noch nicht eingerichtet (kein Kanal eingetragen)."
    fehler = []
    for k in kanaele:
        nachricht = {"topic": k, "title": titel, "message": text[:3500]}
        if meta_get("app_url").strip():
            nachricht["click"] = meta_get("app_url").strip()
        req = urllib.request.Request(ntfy_server(), json.dumps(nachricht).encode(), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                r.read()
        except Exception as e:
            fehler.append(f"{k}: {e.__class__.__name__}")
    if len(fehler) == len(kanaele):
        return False, "Keine Verbindung zu ntfy (" + ", ".join(fehler) + ")."
    return True, "Gesendet." + (" Nicht erreicht: " + ", ".join(fehler) if fehler else "")

def push(text, titel="Maschinen", art=None, po_an=None, ntfy_an=None):
    """Schickt über alle eingeschalteten Handy-Kanäle (Pushover und/oder ntfy). Gibt (ok, Meldung) zurück."""
    ergebnisse, ok = [], False
    if aktiv("po") and meta_get("po_token").strip():
        keys = po_empfaenger(art) if po_an is None else po_an
        if keys:
            o, m = pushover(text, titel, an=keys); ok |= o; ergebnisse.append("Pushover " + ("✓" if o else "✗ " + m))
    if aktiv("ntfy"):
        kan = ntfy_empfaenger(art) if ntfy_an is None else ntfy_an
        if kan:
            o, m = ntfy(text, titel, an=kan); ok |= o; ergebnisse.append("ntfy " + ("✓" if o else "✗ " + m))
    return ok, (", ".join(ergebnisse) or "Weder Pushover noch ntfy ist eingerichtet.")

def po_empfaenger(art=None):
    """Pushover-Keys: der in den Einstellungen (bekommt alles) + Keys der Benutzer je nach ihrer Einstellung."""
    keys = [meta_get("po_user").strip()] + _benutzer_empf("po_key", art)
    return list(dict.fromkeys(k for k in keys if k))[:50]

def mail_empfaenger(art=None):
    import re
    liste = [a for a in re.split(r"[\s,;]+", meta_get("mail_an")) if "@" in a]
    liste += [a for a in _benutzer_empf("mail", art) if "@" in a]
    return list(dict.fromkeys(a.lower() for a in liste))

def pdf_aus_text(titel, text):
    """Baut ein einfaches A4-PDF (ohne Zusatzprogramme). Überschriften = Zeilen ohne Einrückung."""
    import re, textwrap
    def sauber(t):
        t = re.sub(r"[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F]", "", t).replace("–", "-")
        t = t.encode("cp1252", "replace").decode("cp1252")
        return t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    zeilen = []                                   # (Schrift, Größe, Text)
    for z in text.split("\n"):
        z = re.sub(r"[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F]\s*", "", z)
        if not z.strip():
            zeilen.append(("F1", 6, ""))
        elif not z.startswith(" "):
            zeilen.append(("F2", 12, z.strip()))
        else:
            for i, teil in enumerate(textwrap.wrap(z.strip(), 88) or [""]):
                zeilen.append(("F1", 10, ("    " if i else "") + teil))
    seiten, akt, y = [], [], 760
    for f, g, t in zeilen:
        h = g + 5
        if y - h < 50:
            seiten.append(akt); akt, y = [], 790
        y -= h
        if t:
            akt.append(f"BT /{f} {g} Tf 50 {y} Td ({sauber(t)}) Tj ET")
    seiten.append(akt)
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"]
    kids = []
    for n, inhalt in enumerate(seiten):
        kopf = [f"BT /F2 16 Tf 50 800 Td ({sauber(titel)}) Tj ET", "0.5 w 50 790 m 545 790 l S"] if n == 0 else []
        fuss = [f"BT /F1 8 Tf 50 30 Td (Maschinen-App - Seite {n + 1} von {len(seiten)}) Tj ET"]
        strom = "\n".join(kopf + inhalt + fuss).encode("cp1252", "replace")
        objs.append(f"<< /Length {len(strom)} >>\nstream\n".encode() + strom + b"\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, pos = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        pos.append(len(out))
        out += f"{i} 0 obj\n".encode() + (o if isinstance(o, bytes) else o.encode("cp1252", "replace")) + b"\nendobj\n"
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + "".join(f"{p_:010d} 00000 n \n" for p_ in pos).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode()
    return bytes(out)

LOGO_JPG = base64.b64decode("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")

def bericht_daten():
    """Daten für die schöne PDF-Übersicht."""
    faellig = [t for _, t in faellig_liste()]
    teile = db().execute("""SELECT t.*, m.name AS mname FROM teil t JOIN maschine m ON m.id=t.maschine_id
                            WHERE t.status!='erhalten' ORDER BY m.name, t.status, t.name""").fetchall()
    arb = db().execute("""SELECT r.*, m.name AS mname,
                            (SELECT COUNT(*) FROM teil t WHERE t.rep_id=r.id AND t.status!='erhalten') AS t_fehlt
                          FROM reparatur r JOIN maschine m ON m.id=r.maschine_id
                          WHERE r.erledigt=0 ORDER BY m.name, r.id""").fetchall()
    return faellig, teile, arb

def pdf_bericht(untertitel):
    """Gestaltete A4-Übersicht mit Logo – wie die Arbeitsliste, ohne Zusatzprogramme."""
    import re, textwrap
    faellig, teile, arb = bericht_daten()
    def sauber(t):
        t = re.sub(r"[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F]\s*", "", str(t)).replace("–", "-").replace("…", "...")
        t = t.encode("cp1252", "replace").decode("cp1252")
        return t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    GRUEN = "0.141 0.271 0.18"
    seiten, ops = [], []
    y = [0]
    def neue_seite(erste=False):
        if ops:
            seiten.append(list(ops)); ops.clear()
        if erste:
            ops.append("q 56 0 0 56 489 760 cm /Logo Do Q")
            b_ = meta_get("betrieb").strip()
            if b_:
                ops.append(f"BT /F2 11 Tf 0.4 g 50 815 Td ({sauber(b_)}) Tj ET")
            ops.append(f"BT /F2 22 Tf {GRUEN} rg 50 790 Td (Maschinen-Übersicht) Tj ET".replace("Ü", "\\334"))
            ops.append(f"BT /F1 11 Tf 0.3 g 50 771 Td ({sauber(untertitel)} - Stand {datetime.date.today():%d.%m.%Y}) Tj ET")
            ops.append(f"{GRUEN} RG 1.5 w 50 752 m 545 752 l S")
            y[0] = 730
        else:
            ops.append(f"BT /F2 11 Tf {GRUEN} rg 50 805 Td (Maschinen-\\334bersicht - Fortsetzung) Tj ET")
            ops.append("0.6 G 0.5 w 50 797 m 545 797 l S")
            y[0] = 780
    def platz(h):
        if y[0] - h < 60:
            neue_seite()
    def text(x, s_, f="F1", g=10, farbe="0 g"):
        ops.append(f"BT /{f} {g} Tf {farbe} {x} {y[0]} Td ({sauber(s_)}) Tj ET")
    def ueberschrift(t, anzahl):
        platz(50)
        y[0] -= 14
        ops.append(f"0.93 0.95 0.93 rg 50 {y[0] - 6} 495 22 re f")
        ops.append(f"{GRUEN} rg 50 {y[0] - 6} 4 22 re f")
        y[0] += 0
        text(62, f"{t} ({anzahl})", "F2", 12, GRUEN + " rg")
        y[0] -= 26
    def kasten(x):
        ops.append(f"0 G 0.8 w {x} {y[0] - 1.5} 9 9 re S")
    def maschine(name):
        platz(36)
        y[0] -= 4
        text(50, name, "F2", 11)
        ops.append(f"0.75 G 0.4 w 50 {y[0] - 4} m 545 {y[0] - 4} l S")
        y[0] -= 17
    def eintrag(t, zusatz="", haken=True, einzug=58):
        zeilen = textwrap.wrap(t, 82 if haken else 86) or [""]
        platz(14 * len(zeilen) + (12 if zusatz else 0))
        if haken:
            kasten(einzug)
        for i, z in enumerate(zeilen):
            text(einzug + (16 if haken else 0), z, "F1", 10)
            y[0] -= 13
        if zusatz:
            text(einzug + (16 if haken else 0), zusatz, "F1", 8.5, "0.4 g")
            y[0] -= 12
        y[0] -= 3

    neue_seite(erste=True)
    # Kästen mit Zahlen
    for i, (wert, name, rot) in enumerate([(len(faellig), "fällig", len(faellig) > 0),
                                            (len(teile), "Teile offen", False), (len(arb), "Arbeiten offen", False)]):
        x = 50 + i * 168
        ops.append(("0.99 0.92 0.91 rg" if rot else "0.96 0.96 0.94 rg") + f" {x} {y[0] - 30} 159 44 re f")
        ops.append(f"BT /F2 20 Tf {'0.61 0.11 0.07' if rot else GRUEN} rg {x + 12} {y[0] - 12} Td ({wert}) Tj ET")
        ops.append(f"BT /F1 10 Tf 0.3 g {x + 12} {y[0] - 25} Td ({sauber(name)}) Tj ET")
    y[0] -= 56

    ueberschrift("Fällig", len(faellig))
    if faellig:
        for t in faellig:
            eintrag(t)
    else:
        eintrag("Nichts fällig.", haken=False)

    ueberschrift("Offene Teile", len(teile))
    if not teile:
        eintrag("Keine.", haken=False)
    letzte = None
    for t in teile:
        if t["mname"] != letzte:
            maschine(t["mname"]); letzte = t["mname"]
        z = " · ".join(x for x in [("Nr. " + t["nummer"]) if t["nummer"] else "", t["lieferant"] or "", t["status"]] if x)
        eintrag(t["name"], z.replace("·", "-"))

    ueberschrift("Offene Arbeiten", len(arb))
    if not arb:
        eintrag("Keine.", haken=False)
    letzte = None
    for a in arb:
        if a["mname"] != letzte:
            maschine(a["mname"]); letzte = a["mname"]
        z = []
        if a["datum"]:
            z.append("seit " + datum_de(a["datum"]))
        if a["von"]:
            z.append(a["von"])
        if a["t_fehlt"]:
            z.append(f"wartet auf {a['t_fehlt']} {'Teil' if a['t_fehlt'] == 1 else 'Teile'}")
        eintrag(a["beschreibung"], " - ".join(z))
    seiten.append(list(ops))

    # PDF zusammenbauen
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
            f"<< /Type /XObject /Subtype /Image /Width 180 /Height 180 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(LOGO_JPG)} >>\nstream\n".encode()
            + LOGO_JPG + b"\nendstream"]
    kids = []
    for n, inhalt in enumerate(seiten):
        betrieb = meta_get("betrieb").strip()
        fuss = [f"BT /F1 8 Tf 0.45 g 50 30 Td ({sauber('Maschinen-App' + (' - ' + betrieb if betrieb else ''))}) Tj ET",
                f"BT /F1 8 Tf 0.45 g 490 30 Td (Seite {n + 1} von {len(seiten)}) Tj ET",
                "0.8 G 0.4 w 50 42 m 545 42 l S"]
        strom = "\n".join(inhalt + fuss).encode("cp1252", "replace")
        objs.append(f"<< /Length {len(strom)} >>\nstream\n".encode() + strom + b"\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> /XObject << /Logo 5 0 R >> >> /Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, pos = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        pos.append(len(out))
        out += f"{i} 0 obj\n".encode() + (o if isinstance(o, bytes) else o.encode("cp1252", "replace")) + b"\nendobj\n"
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + "".join(f"{p_:010d} 00000 n \n" for p_ in pos).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode()
    return bytes(out)

def mail_senden(betreff, text, an=None, anhang=True):
    """Schickt eine Mail (an = Liste, sonst alle Empfänger). Gibt (ok, Meldung) zurück."""
    import smtplib, ssl
    from email.message import EmailMessage
    server, user, pw = meta_get("mail_server").strip(), meta_get("mail_user").strip(), meta_get("mail_pw")
    an = mail_empfaenger() if an is None else an
    if not server or not user or not pw:
        return False, "E-Mail ist noch nicht eingerichtet (Server, Benutzer, Passwort)."
    if not an:
        return False, "Keine Empfänger eingetragen."
    try:
        port = int(meta_get("mail_port") or 587)
    except ValueError:
        port = 587
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = betreff, meta_get("mail_von").strip() or user, ", ".join(an)
    url = meta_get("app_url")
    msg.set_content(text + (f"\n\nApp öffnen: {url}" if url else "") + "\n\n– Maschinen-App" + (" · " + meta_get("betrieb").strip() if meta_get("betrieb").strip() else "") + ("\n(Die Übersicht hängt auch als PDF an.)" if anhang else ""))
    if anhang:
        try:
            try:
                pdf = pdf_bericht(betreff.split("– ", 1)[-1])
            except Exception:
                pdf = pdf_aus_text(betreff, text)      # einfache Variante als Rückfall
            msg.add_attachment(pdf, maintype="application", subtype="pdf",
                               filename=f"Maschinen-Uebersicht-{datetime.date.today():%Y-%m-%d}.pdf")
        except Exception:
            pass                                    # Mail geht auch ohne PDF raus
    try:
        ctx = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(server, port, context=ctx, timeout=30) as smtp:
                smtp.login(user, pw); smtp.send_message(msg)
        else:
            with smtplib.SMTP(server, port, timeout=30) as smtp:
                smtp.starttls(context=ctx); smtp.login(user, pw); smtp.send_message(msg)
        return True, f"Mail an {len(an)} {'Empfänger' if len(an) == 1 else 'Empfänger'} gesendet."
    except smtplib.SMTPAuthenticationError:
        return False, "Anmeldung beim Mail-Server abgelehnt – Benutzer oder Passwort falsch (bei Gmail ein App-Passwort nehmen)."
    except Exception as e:
        return False, f"Mail nicht gesendet: {e.__class__.__name__}: {e}"

def bericht():
    """Übersicht für die Mail: Fälliges, Teile zum Bestellen, offene Arbeiten."""
    z = []
    alles = faellig_liste()
    z.append("FÄLLIG")
    z += [("  " + t) for _, t in alles] or ["  Nichts fällig. 👍"]
    teile = db().execute("""SELECT t.name, t.nummer, t.status, m.name AS mname FROM teil t JOIN maschine m ON m.id=t.maschine_id
                            WHERE t.status!='erhalten' ORDER BY t.status, m.name, t.name""").fetchall()
    z.append(""); z.append(f"OFFENE TEILE ({len(teile)})")
    z += [f"  {t['mname']}: {t['name']}{', Nr. ' + t['nummer'] if t['nummer'] else ''} ({t['status']})" for t in teile] or ["  Keine."]
    arb = db().execute("""SELECT r.beschreibung, m.name AS mname FROM reparatur r JOIN maschine m ON m.id=r.maschine_id
                          WHERE r.erledigt=0 ORDER BY m.name, r.id""").fetchall()
    z.append(""); z.append(f"OFFENE ARBEITEN ({len(arb)})")
    z += [f"  {a['mname']}: {a['beschreibung']}" for a in arb] or ["  Keine."]
    return "\n".join(z), alles

def sichern():
    """Kopiert Datenbank und Fotos auf den USB-Stick. Behält die letzten 14 Sicherungen."""
    import shutil
    ziel_basis = meta_get("backup_pfad", "/mnt/usb").rstrip("/") or "/mnt/usb"
    if not os.path.ismount(ziel_basis) and not meta_get("backup_ohne_mount"):
        meta_set("backup_status", f"FEHLER {datetime.datetime.now():%d.%m.%Y %H:%M}: USB-Stick unter {ziel_basis} nicht gefunden")
        return False, f"USB-Stick unter {ziel_basis} nicht gefunden."
    try:
        basis = os.path.join(ziel_basis, "maschinen-sicherung")
        ziel = os.path.join(basis, datetime.date.today().isoformat())
        os.makedirs(ziel, exist_ok=True)
        quelle, kopie = sqlite3.connect(DB), sqlite3.connect(os.path.join(ziel, "maschinen.db"))
        quelle.backup(kopie)                       # sichere Kopie, auch während die App läuft
        kopie.close(); quelle.close()
        for datei in ("cert.pem", "key.pem"):
            if os.path.exists(os.path.join(HIER, datei)):
                shutil.copy2(os.path.join(HIER, datei), ziel)
        # Fotos: ein gemeinsamer Ordner, nur neue Dateien kopieren
        if os.path.isdir(FOTOS):
            fziel = os.path.join(basis, "fotos")
            os.makedirs(fziel, exist_ok=True)
            for f in os.listdir(FOTOS):
                if not os.path.exists(os.path.join(fziel, f)):
                    shutil.copy2(os.path.join(FOTOS, f), fziel)
        tage = sorted(d for d in os.listdir(basis) if len(d) == 10 and d[4] == "-")
        for alt in tage[:-14]:
            shutil.rmtree(os.path.join(basis, alt), ignore_errors=True)
        meta_set("backup_status", f"OK {datetime.datetime.now():%d.%m.%Y %H:%M} – {min(len(tage), 14)} Sicherungen auf dem Stick")
        return True, "Gesichert."
    except Exception as e:
        meta_set("backup_status", f"FEHLER {datetime.datetime.now():%d.%m.%Y %H:%M}: {e}")
        return False, f"Sicherung fehlgeschlagen: {e}"

LOKAL_SICHERUNG = os.path.join(HIER, "sicherungen")      # Stand vor dem Zurückspielen (auf dem Pi selbst)

def _usb_basis():
    return os.path.join(meta_get("backup_pfad", "/mnt/usb").rstrip("/") or "/mnt/usb", "maschinen-sicherung")

def sicherungen_liste():
    """Alle Sicherungen, die man zurückspielen kann: (Schlüssel, Anzeige, Pfad zur Datenbank), neueste zuerst."""
    out = []
    basis = _usb_basis()
    try:
        for d in sorted(os.listdir(basis), reverse=True):
            pfad = os.path.join(basis, d, "maschinen.db")
            if len(d) == 10 and d[4] == "-" and os.path.isfile(pfad):
                out.append(("usb:" + d, f"USB-Stick – {d[8:10]}.{d[5:7]}.{d[:4]}", pfad))
    except OSError:
        pass
    try:
        for d in sorted(os.listdir(LOKAL_SICHERUNG), reverse=True):
            pfad = os.path.join(LOKAL_SICHERUNG, d, "maschinen.db")
            if os.path.isfile(pfad):
                t = datetime.datetime.strptime(d[:19], "%Y-%m-%d_%H-%M-%S")
                out.append(("lokal:" + d, f"Stand vor dem Zurückspielen – {t:%d.%m.%Y %H:%M} Uhr", pfad))
    except (OSError, ValueError):
        pass
    return out

def stand_lokal_sichern():
    """Aktuellen Stand auf dem Pi sichern (vor dem Zurückspielen). Behält die letzten 10."""
    import shutil
    jetzt = datetime.datetime.now()
    ziel = os.path.join(LOKAL_SICHERUNG, f"{jetzt:%Y-%m-%d_%H-%M-%S}-vor-zurueckspielen")
    n = 2
    while os.path.exists(ziel):                      # nie eine vorhandene Sicherung überschreiben
        ziel = os.path.join(LOKAL_SICHERUNG, f"{jetzt:%Y-%m-%d_%H-%M-%S}-vor-zurueckspielen-{n}"); n += 1
    os.makedirs(ziel)
    quelle, kopie = sqlite3.connect(DB), sqlite3.connect(os.path.join(ziel, "maschinen.db"))
    quelle.backup(kopie)
    kopie.close(); quelle.close()
    alte = sorted(os.listdir(LOKAL_SICHERUNG))
    for alt in alte[:-10]:
        shutil.rmtree(os.path.join(LOKAL_SICHERUNG, alt), ignore_errors=True)
    return ziel

def zurueckspielen(schluessel):
    """Spielt eine Sicherung zurück. Vorher wird der aktuelle Stand automatisch gesichert."""
    import shutil
    treffer = [x for x in sicherungen_liste() if x[0] == schluessel]
    if not treffer:
        return False, "Diese Sicherung gibt es nicht (mehr)."
    _, anzeige, pfad = treffer[0]
    try:
        pruef = sqlite3.connect(f"file:{pfad}?mode=ro", uri=True)
        ok = pruef.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and \
             pruef.execute("SELECT count(*) FROM sqlite_master WHERE name='maschine'").fetchone()[0] == 1
        pruef.close()
        if not ok:
            return False, "Die Sicherung ist beschädigt oder keine Maschinen-Datenbank – nichts geändert."
    except Exception as e:
        return False, f"Sicherung lässt sich nicht lesen – nichts geändert: {e}"
    # Sicherung erst komplett in den Speicher lesen – so ist sie sicher, egal was danach passiert
    speicher = sqlite3.connect(":memory:")
    quelle = sqlite3.connect(f"file:{pfad}?mode=ro", uri=True)
    quelle.backup(speicher); quelle.close()
    try:
        vorher = stand_lokal_sichern()
    except Exception as e:
        return False, f"Der aktuelle Stand konnte nicht gesichert werden, deshalb wurde nichts zurückgespielt: {e}"
    behalten = {k: meta_get(k) for k in ("backup_pfad", "update_url")}   # Einstellungen, die zum Gerät gehören
    d = g.pop("db", None)
    if d:
        d.close()
    ziel = sqlite3.connect(DB)
    speicher.backup(ziel)
    ziel.close(); speicher.close()
    init_db()                                        # ältere Sicherung auf den aktuellen Aufbau bringen
    for k, v in behalten.items():
        if v:
            meta_set(k, v)
    # Fotos vom Stick zurückholen, die auf dem Pi fehlen (vorhandene bleiben)
    fquelle = os.path.join(_usb_basis(), "fotos")
    if schluessel.startswith("usb:") and os.path.isdir(fquelle):
        os.makedirs(FOTOS, exist_ok=True)
        for f_ in os.listdir(fquelle):
            if not os.path.exists(os.path.join(FOTOS, f_)):
                shutil.copy2(os.path.join(fquelle, f_), FOTOS)
    return True, (f"Zurückgespielt: {anzeige}. Der Stand von eben ist gesichert und steht in der Liste als "
                  f"„Stand vor dem Zurückspielen – {os.path.basename(vorher)[8:10]}.{os.path.basename(vorher)[5:7]}.{os.path.basename(vorher)[:4]} "
                  f"{os.path.basename(vorher)[11:13]}:{os.path.basename(vorher)[14:16]} Uhr“.")

def faellig_liste():
    """Alles, was gerade fällig ist: Kundendienst und TÜV. Liste von (Schlüssel, Text)."""
    out = []
    for m in db().execute("SELECT * FROM maschine ORDER BY name").fetchall():
        w = wartung(m["id"])
        if w["faellig"]:
            if w.get("faellig_dat") and w.get("datum_faellig"):
                grund = f"fällig seit {w['datum_faellig']:%d.%m.%Y}"
            elif w.get("naechster") is not None:
                grund = f"fällig bei {std(w['naechster'])} {'km' if m['kategorie'] == 'fzg' else 'Std.'}"
            else:
                grund = "fällig"
            out.append((f"kd-{m['id']}-{w.get('naechster')}-{w.get('datum_faellig')}", f"🔧 {m['name']}: Kundendienst {grund}"))
        t = tuev_status(m)
        if t and t["oben"]:
            out.append((f"tuev-{m['id']}-{m['tuev']}-{t['klasse']}", f"🚗 {m['name']}: {t['titel']} ({t['text']})"))
    return out

STAND_RHYTHMEN = [("jahr", "Einmal im Jahr (zum Jahresende)"), ("halbjahr", "Jedes Halbjahr"),
                  ("quartal", "Jedes Vierteljahr"), ("monat", "Jeden Monat"), ("woche", "Jede Woche (zum Sonntag)")]

def stand_erinnerung(heute):
    """Erinnerung an Stunden-/km-Stand. Gibt (ab_datum, 'info'|'rot', Titel) oder None.
    Blau: die letzten X Tage vor Ende des Zeitraums. Rot: danach, bis ein Stand eingetragen ist."""
    if not aktiv("stand"):
        return None
    r = meta_get("stand_rhythmus") or "jahr"
    try:
        vor = max(1, min(30, int(meta_get("stand_vorlauf") or 7)))
    except ValueError:
        vor = 7
    def ende_von(d):                       # Ende des Zeitraums, in dem d liegt
        if r == "woche":
            return d + datetime.timedelta(days=6 - d.weekday())
        monate = {"jahr": 12, "halbjahr": 6, "quartal": 3, "monat": 1}.get(r, 12)
        m_end = ((d.month - 1) // monate + 1) * monate
        return plus_monate(datetime.date(d.year, m_end, 1), 1) - datetime.timedelta(days=1)
    def name(e):
        if r == "jahr":
            return f"Jahresstand {e.year}"
        if r == "halbjahr":
            return f"Stand {'1.' if e.month == 6 else '2.'} Halbjahr {e.year}"
        if r == "quartal":
            return f"Stand {(e.month - 1) // 3 + 1}. Quartal {e.year}"
        if r == "monat":
            return "Stand " + ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
                               "Oktober", "November", "Dezember"][e.month - 1] + f" {e.year}"
        return f"Stand KW {e.isocalendar()[1]}/{e.isocalendar()[0]}"
    def anfang_von(e):                     # erster Tag des Zeitraums, der am Tag e endet
        if r == "woche":
            return e - datetime.timedelta(days=6)
        monate = {"jahr": 12, "halbjahr": 6, "quartal": 3, "monat": 1}.get(r, 12)
        return plus_monate(datetime.date(e.year, e.month, 1), 1 - monate)
    ende = ende_von(heute)
    laenge = (ende - anfang_von(ende)).days + 1
    vor = min(vor, max(1, laenge - 1))
    ab = ende - datetime.timedelta(days=vor - 1)
    if heute >= ab:
        return ab, "info", name(ende)
    vorher = anfang_von(ende) - datetime.timedelta(days=1)          # Ende des letzten Zeitraums
    if (heute - vorher).days > min(31, laenge - vor):                # rot höchstens etwa einen Monat lang
        return None
    return vorher - datetime.timedelta(days=vor - 1), "rot", name(vorher)

def stunde(was, standard=7):
    try:
        return max(0, min(23, int(meta_get(was + "_stunde") or standard)))
    except ValueError:
        return standard

def dran(was, std):
    """True, wenn die eingestellte Uhrzeit erreicht ist und es heute noch nicht gelaufen ist."""
    heute = datetime.date.today().isoformat()
    return datetime.datetime.now().hour >= std and meta_get(was + "_lauf") != heute

def gelaufen(was):
    meta_set(was + "_lauf", datetime.date.today().isoformat())

def taeglich():
    """Wird regelmäßig aufgerufen (App selbst alle paar Minuten + systemd-Timer um 7 Uhr).
    Jede Aufgabe läuft einmal am Tag, sobald ihre eingestellte Uhrzeit erreicht ist."""
    with app.test_request_context():
        if aktiv("usb") and dran("usb", 7):
            gelaufen("usb")
            ok, meldung = sichern()
            if not ok:
                push(f"⚠️ Datensicherung hat nicht geklappt: {meldung}", "Maschinen – Sicherung")
        heute = datetime.date.today()
        montag = heute.weekday() == 0
        alles = faellig_liste()
        neu_keys = lambda key: [t for k, t in alles if k not in set(filter(None, meta_get(key).split("|")))]
        # Update-Suche (einmal am Tag, nur Hinweis – nichts wird automatisch eingespielt)
        if meta_get("auto_update", "1") != "0" and dran("updatecheck", 6):
            gelaufen("updatecheck")
            try:
                _, neu_v = update_holen()
                if version_zahl(neu_v) > version_zahl(VERSION):
                    meta_set("update_neu", neu_v)
                    if meta_get("update_gemeldet") != neu_v:          # jede neue Version nur einmal melden
                        meta_set("update_gemeldet", neu_v)
                        txt = f"Neue Version {version_de(neu_v)} ist verfügbar (installiert: {version_de(VERSION)}). In den Einstellungen auf „Jetzt aktualisieren“ tippen."
                        push(txt, "Maschinen – Update", po_an=[k for k in [meta_get("po_user").strip()] if k],
                             ntfy_an=[k for k in [meta_get("ntfy_kanal").strip()] if ntfy_kanal_ok(k)])
                        mail_an = [a for a in mail_empfaenger("uebersicht") if a in meta_get("mail_an").lower()]
                        if aktiv("mail") and mail_an:
                            mail_senden("Maschinen – Update verfügbar", txt, an=mail_an, anhang=False)
            except Exception:
                pass                                    # kein Internet o. Ä. – morgen wieder
        # Stand-Erinnerung zusätzlich per Pushover/Mail (je Zeitraum einmal blau, einmal rot)
        se = stand_erinnerung(heute)
        if se and (meta_get("stand_push") == "1" or meta_get("stand_mail") == "1") and dran("standmeldung", stunde("po")):
            gelaufen("standmeldung")
            ab, farbe, titel = se
            schluessel = f"{titel}|{farbe}"
            if meta_get("stand_gemeldet") != schluessel:
                fehlt = [m["name"] for m in db().execute("SELECT * FROM maschine ORDER BY name COLLATE NOCASE")
                         if m["kategorie"] in MIT_ZAEHLER and not db().execute(
                             "SELECT 1 FROM stunden WHERE maschine_id=? AND datum>=?", (m["id"], ab.isoformat())).fetchone()]
                if fehlt:
                    kopf = f"{titel} eintragen" + (" – überfällig" if farbe == "rot" else "")
                    txt = kopf + ":\n" + "\n".join("• " + n for n in fehlt)
                    ok = False
                    if meta_get("stand_push") == "1":
                        ok |= push(txt, "Maschinen – Stand eintragen", art="faellig")[0]
                    if meta_get("stand_mail") == "1" and aktiv("mail") and mail_empfaenger("faellig"):
                        ok |= mail_senden(f"Maschinen – {kopf}", txt, an=mail_empfaenger("faellig"), anhang=False)[0]
                    if ok:
                        meta_set("stand_gemeldet", schluessel)
        # Handy-Nachrichten: Pushover und ntfy, jeder Kanal mit eigenem Rhythmus und eigener Uhrzeit
        for kanal, empf, sende in (("po", po_empfaenger, pushover), ("ntfy", ntfy_empfaenger, ntfy)):
            po = rhythmus(kanal)
            if kanal == "po" and not meta_get("po_token").strip():
                continue
            if empf() and po and aktiv(kanal) and dran(kanal, stunde(kanal)):
                gelaufen(kanal)
                neu = neu_keys(kanal + "_gesendet")
                ueber = ("woche" in po and montag) or ("monat" in po and heute.day == 1)
                gesendet = False
                u_an = empf("uebersicht")
                if ueber and alles and u_an:
                    titel = "Maschinen – " + ("Monatsübersicht" if heute.day == 1 and "monat" in po else "Wochenübersicht")
                    gesendet |= sende("\n".join(t for _, t in alles), titel, an=u_an)[0]
                if "neu" in po and neu:
                    # wer heute schon die Übersicht bekommt, braucht „neu fällig“ nicht extra
                    f_an = [k for k in empf("faellig") if not (ueber and alles and k in u_an)]
                    if f_an:
                        gesendet |= sende("\n".join(neu), "Maschinen – neu fällig", an=f_an)[0]
                if gesendet:
                    meta_set(kanal + "_gesendet", "|".join(k for k, _ in alles))
        # E-Mail
        ma = rhythmus("mail")
        if ma and mail_empfaenger() and aktiv("mail") and dran("mail", stunde("mail")):
            gelaufen("mail")
            neu = neu_keys("mail_gesendet")
            ueber = ("woche" in ma and montag) or ("monat" in ma and heute.day == 1)
            gesendet = False
            text, alles2 = bericht()
            u_an = mail_empfaenger("uebersicht")
            if ueber and u_an:
                titel = "Monatsübersicht" if heute.day == 1 and "monat" in ma else "Wochenübersicht"
                gesendet |= mail_senden(f"Maschinen – {titel} {heute:%d.%m.%Y}", text, an=u_an)[0]
            if "neu" in ma and neu:
                f_an = [a for a in mail_empfaenger("faellig") if not (ueber and a in u_an)]
                if f_an:
                    gesendet |= mail_senden(f"Maschinen – Neu fällig {heute:%d.%m.%Y}",
                                            "NEU FÄLLIG\n" + "\n".join("  " + t for t in neu) + "\n\n" + text, an=f_an)[0]
            if gesendet:
                meta_set("mail_gesendet", "|".join(k for k, _ in alles2))

def aktiv(was):
    """Ein/Aus-Schalter in den Einstellungen. Ohne Einstellung: an, wenn schon etwas eingetragen ist."""
    v = meta_get(was + "_aktiv")
    if v in ("0", "1"):
        return v == "1"
    if was == "stand":
        return True                       # Stand-Erinnerung ist von Anfang an an
    return bool(meta_get({"po": "po_user", "mail": "mail_server", "usb": "backup_pfad", "ntfy": "ntfy_kanal"}[was]).strip())

def rhythmus(was):
    """Gewählte Haken: 'neu' (sobald etwas neu fällig ist), 'woche' (montags), 'monat' (am 1.)."""
    if meta_get(was + "_wann_gesetzt"):
        v = meta_get(was + "_wann")
    elif was == "ntfy":
        v = "neu,woche"
    else:              # alte Einstellung übernehmen
        alt = meta_get("po_rhythmus", "standard") if was == "po" else meta_get("mail_rhythmus", "aus")
        v = {"standard": "neu,woche", "wie_push": "neu,woche", "nur_neu": "neu", "woche": "woche", "monat": "monat"}.get(alt, "")
    return set(filter(None, v.split(",")))

def version_zahl(v):
    """'2026.12.04-10' -> (2026, 12, 4, 10) – so ist -10 neuer als -9."""
    import re
    return tuple(int(x) for x in re.findall(r"\d+", v or ""))

def version_de(v):
    """'2026.12.04-6' -> '04.12.2026-6' (nur für die Anzeige; intern bleibt das sortierbare Format)."""
    import re
    m = re.match(r"(\d{4})\.(\d{2})\.(\d{2})(.*)$", v or "")
    return f"{m.group(3)}.{m.group(2)}.{m.group(1)}{m.group(4)}" if m else (v or "")

def update_url():
    u = meta_get("update_url").strip() or UPDATE_QUELLE
    if u and not u.endswith(".py"):
        u = u.rstrip("/") + "/maschinen.py"
    return u

def update_holen():
    """Lädt die neue maschinen.py. Gibt (Inhalt, Version) zurück oder wirft einen Fehler mit Text."""
    import urllib.request, re
    u = update_url()
    if not u.startswith("https://raw.githubusercontent.com/"):
        raise ValueError("Updates kommen nur von GitHub (Adresse muss mit https://raw.githubusercontent.com/ beginnen).")
    with urllib.request.urlopen(urllib.request.Request(u, headers={"Cache-Control": "no-cache"}), timeout=30) as r:
        daten = r.read()
    text = daten.decode("utf-8")
    m = re.search(r'^VERSION = "([^"]+)"', text, re.M)
    if not m or "app = Flask(" not in text:
        raise ValueError("Unter der Adresse liegt keine gültige Maschinen-App.")
    compile(text, "maschinen.py", "exec")          # Tippfehler im Update? Dann gar nicht erst einspielen
    return daten, m.group(1)

def update_einspielen():
    import shutil, signal
    daten, version = update_holen()
    ziel = os.path.abspath(__file__)
    shutil.copy2(ziel, ziel + ".vorher")            # alte Version aufheben
    neu = ziel + ".neu"
    with open(neu, "wb") as fh:
        fh.write(daten)
    os.replace(neu, ziel)
    # Gunicorn sanft neu starten lassen (lädt die neue Datei, Daten bleiben)
    try:
        with open(f"/proc/{os.getppid()}/cmdline", "rb") as fh:
            ist_gunicorn = b"gunicorn" in fh.read()
        if ist_gunicorn:
            os.kill(os.getppid(), signal.SIGHUP)
            return version, True
    except Exception:
        pass
    return version, False

# ---------- Zertifikat (https) ----------
def app_host():
    """Rechnername aus „Adresse der App“, z. B. abcd.myfritz.net – None, wenn keiner eingetragen oder ungültig."""
    import re
    from urllib.parse import urlsplit
    u = (meta_get("app_url") or "").strip()
    if not u:
        return None
    if "://" not in u:
        u = "https://" + u
    try:
        h = (urlsplit(u).hostname or "").lower()
    except ValueError:
        return None
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", h) or re.fullmatch(r"[0-9.]+", h):
        return None
    return h

def zert_info():
    """Was steckt im cert.pem? Liest es mit openssl aus."""
    import subprocess, re
    if not os.path.exists(CERT):
        return None
    try:
        out = subprocess.run(["openssl", "x509", "-in", CERT, "-noout", "-subject", "-issuer", "-enddate", "-ext", "subjectAltName"],
                             capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return {"fehler": True}
    namen = [n.lower() for n in re.findall(r"DNS:([^,\s]+)", out)]
    m = re.search(r"subject=.*?CN\s*=\s*([^,\n/]+)", out)
    if m and not namen:
        namen.append(m.group(1).strip().lower())
    aussteller = re.search(r"issuer=(.*)", out)
    aussteller = aussteller.group(1).strip() if aussteller else ""
    bis = None
    m = re.search(r"notAfter=(.*)", out)
    if m:
        try:
            bis = datetime.datetime.strptime(m.group(1).strip().replace("  ", " "), "%b %d %H:%M:%S %Y %Z").date()
        except ValueError:
            pass
    return {"namen": namen, "le": "Let's Encrypt" in aussteller, "aussteller": aussteller, "bis": bis,
            "eigen": aussteller.split("=")[-1].strip() == (namen[0] if namen else "")}

def zert_befehle(host):
    import pwd
    try:
        nutzer = pwd.getpwuid(os.stat(HIER).st_uid).pw_name
    except Exception:
        nutzer = os.environ.get("USER", "pi")
    hook = "/etc/letsencrypt/renewal-hooks/deploy/maschinen.sh"
    return (f"sudo apt install -y certbot\n"
            f"sudo certbot certonly --standalone --cert-name {host} -d {host}\n"
            f"sudo tee {hook} >/dev/null <<'EOF'\n"
            f"#!/bin/sh\n"
            f"cp /etc/letsencrypt/live/{host}/fullchain.pem {HIER}/cert.pem\n"
            f"cp /etc/letsencrypt/live/{host}/privkey.pem {HIER}/key.pem\n"
            f"chown {nutzer}: {HIER}/cert.pem {HIER}/key.pem\n"
            f"systemctl restart maschinen\n"
            f"EOF\n"
            f"sudo chmod +x {hook}\n"
            f"sudo {hook}\n")

@app.route("/zertifikat.txt")
def zertifikat_txt():
    if not g.user["admin"]:
        abort(403)
    host = app_host()
    if not host:
        abort(404)
    text = (f"Zertifikat für https://{host}:5000 einrichten\n"
            f"================================================\n\n"
            f"Vorher in der FRITZ!Box: Portfreigabe für dieses Gerät, Port 80 (TCP, an Gerät 80, extern 80).\n"
            f"Dann per SSH auf dem Rechner der App diese Befehle eingeben (alles auf einmal einfügen geht):\n\n"
            + zert_befehle(host) +
            f"\nCertbot fragt beim ersten Mal nach einer E-Mail-Adresse und den Bedingungen (Y).\n"
            f"Danach läuft die App über https://{host}:5000 und das Zertifikat erneuert sich alle 90 Tage selbst.\n"
            f"Die Freigabe für Port 80 muss dafür bleiben.\n")
    from flask import Response
    return Response(text, mimetype="text/plain; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=zertifikat-einrichten.txt"})

@app.route("/einstellungen", methods=["GET", "POST"])
def einstellungen():
    if not g.user["admin"]:
        abort(403)
    meldung = None
    if request.method == "POST":
        f = request.form
        if f.get("art") == "speichern":
            for k in ("betrieb", "po_user", "backup_pfad", "app_url",
                      "mail_server", "mail_port", "mail_von", "mail_an"):
                meta_set(k, (f.get(k) or "").strip())
            if (f.get("po_token") or "").strip():      # leer lassen = gespeicherten Token behalten
                meta_set("po_token", f.get("po_token").strip())
            if "mail_konto" in f or "mail_user" in f:
                meta_set("mail_user", (f.get("mail_konto") or f.get("mail_user") or "").strip())
            meta_set("selbst_eintragen", "1" if f.get("selbst_eintragen") else "0")
            meta_set("auto_update", "1" if f.get("auto_update") else "0")
            for was in ("po", "mail", "usb", "stand", "ntfy"):
                meta_set(was + "_aktiv", "1" if f.get(was + "_aktiv") else "0")
            if "ntfy_kanal" in f:
                k = (f.get("ntfy_kanal") or "").strip()
                meta_set("ntfy_kanal", k if ntfy_kanal_ok(k) else "")
                srv = (f.get("ntfy_server") or "").strip().rstrip("/")
                meta_set("ntfy_server", srv if srv.startswith(("https://", "http://")) else "")
            if f.get("stand_rhythmus") in dict(STAND_RHYTHMEN):
                meta_set("stand_rhythmus", f.get("stand_rhythmus"))
            if (f.get("stand_vorlauf") or "").strip().isdigit():
                meta_set("stand_vorlauf", str(max(1, min(30, int(f.get("stand_vorlauf"))))))
            meta_set("stand_push", "1" if f.get("stand_push") else "0")
            meta_set("stand_mail", "1" if f.get("stand_mail") else "0")
            for was in ("po", "mail", "ntfy"):
                if f.get(was + "_stunde", "").isdigit():
                    meta_set(was + "_stunde", f.get(was + "_stunde"))
            for was in ("po", "mail", "ntfy"):
                meta_set(was + "_wann", ",".join(x for x in ("neu", "woche", "monat") if x in f.getlist(was + "_wann")))
                meta_set(was + "_wann_gesetzt", "1")
            if f.get("mail_pw"):                   # leer lassen = altes Passwort behalten
                meta_set("mail_pw", f.get("mail_pw"))
            meldung = ("ok", "Gespeichert.")
        elif f.get("art") == "test":
            ok, txt = pushover("✅ Test von der Maschinen-App – Pushover funktioniert.")
            meldung = ("ok" if ok else "rot", txt)
        elif f.get("art") == "ntfytest":
            ok, txt = ntfy("✅ Test von der Maschinen-App – ntfy funktioniert.")
            meldung = ("ok" if ok else "rot", txt)
        elif f.get("art") == "faellig":
            alles = faellig_liste()
            ok, txt = pushover("\n".join(t for _, t in alles) if alles else "Zurzeit ist nichts fällig. 👍", "Maschinen – fällig")
            meldung = ("ok" if ok else "rot", txt)
        elif f.get("art") == "update_suchen":
            try:
                _, neu = update_holen()
                if version_zahl(neu) > version_zahl(VERSION):
                    meldung = ("warn", f"Neue Version {version_de(neu)} verfügbar (installiert: {version_de(VERSION)}). Unten auf „Jetzt aktualisieren“ tippen.")
                    meta_set("update_neu", neu)
                else:
                    meldung = ("ok", f"Die App ist aktuell (Version {version_de(VERSION)}).")
                    meta_set("update_neu", "")
            except Exception as e:
                meldung = ("rot", f"Update-Suche fehlgeschlagen: {e}")
        elif f.get("art") == "update_jetzt":
            try:
                version, neustart = update_einspielen()
                meta_set("update_neu", "")
                meldung = ("ok", f"Version {version_de(version)} ist eingespielt." + (" Die App startet neu – Seite in ein paar Sekunden neu laden." if neustart
                           else " Bitte die App neu starten: sudo systemctl restart maschinen"))
            except Exception as e:
                meldung = ("rot", f"Update fehlgeschlagen, die alte Version läuft weiter: {e}")
        elif f.get("art") == "mailtest":
            text, _ = bericht()
            ok, txt = mail_senden("Maschinen – Test-Mail", "So sieht die Übersicht aus:\n\n" + text)
            meldung = ("ok" if ok else "rot", txt)
        elif f.get("art") == "sichern":
            ok, txt = sichern()
            meldung = ("ok" if ok else "rot", txt)
        elif f.get("art") == "zurueck":
            ok, txt = zurueckspielen(f.get("sicherung", ""))
            meldung = ("ok" if ok else "rot", txt)
            if ok and not db().execute("SELECT 1 FROM benutzer WHERE id=?", (session.get("uid"),)).fetchone():
                session.clear()                  # den Benutzer gab es in der Sicherung nicht
                return redirect("/login")
        if meldung:                       # Meldung erscheint beim Knopf, der gedrückt wurde
            ort = {"test": "po", "faellig": "po", "ntfytest": "ntfy", "update_jetzt": "update_suchen"}.get(f.get("art"), f.get("art"))
            meldung = (meldung[0], meldung[1], ort)
    return page("""
{% macro hinweis(ort) %}{% if meldung and meldung[2] == ort %}<div class="hint {{ meldung[0] }}" id="meldung">{{ meldung[1] }}</div>{% endif %}{% endmacro %}
{% macro schalter(was, titel, an) %}<label class="schalter"><input type="checkbox" name="{{was}}_aktiv" value="1" data-teil="{{was}}" {% if an %}checked{% endif %}><span class="knopf"></span><span class="titel">{{titel}}</span></label>{% endmacro %}
<style>
.schalter{display:flex;align-items:center;gap:12px;margin-top:14px;padding-top:14px;border-top:1px solid var(--line);cursor:pointer}
.schalter input{position:absolute;opacity:0;width:1px;height:1px}
.schalter .knopf{width:50px;height:30px;border-radius:15px;background:var(--eingabe);position:relative;flex:none;transition:background .2s}
.schalter .knopf::after{content:"";position:absolute;top:3px;left:3px;width:24px;height:24px;border-radius:50%;background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.3);transition:left .2s}
.schalter input:checked+.knopf{background:#1F7A4D}
.schalter input:checked+.knopf::after{left:23px}
.schalter .titel{font-size:18px;font-weight:700}
.teil{display:flex;flex-direction:column;gap:12px}
.teil[hidden]{display:none}
</style>
{% macro uhrzeit(was, gewaehlt) %}<label class="f">Uhrzeit<select name="{{was}}_stunde">
      {% for h in range(24) %}<option value="{{h}}" {% if h == gewaehlt %}selected{% endif %}>{{ '%02d' % h }}:00 Uhr</option>{% endfor %}</select></label>{% endmacro %}
{% macro wann_haken(was, gewaehlt) %}<div class="label" style="margin-top:4px">Wann senden? <span class="muted">(mehrere möglich, keiner = aus)</span></div>
    {% for k, t in [('neu','Sobald etwas neu fällig ist'),('woche','Jeden Montag eine Übersicht'),('monat','Jeden Monat am 1. eine Übersicht')] %}
    <label class="row" style="font-size:15px;min-height:38px;gap:10px"><input type="checkbox" name="{{was}}_wann" value="{{k}}" {% if k in gewaehlt %}checked{% endif %} style="width:22px;height:22px"> {{t}}</label>{% endfor %}{% endmacro %}
<header><a class="back" href="/">‹ Alle Maschinen</a><h1>Einstellungen</h1></header>
<main>
  <form class="box" method="post" autocomplete="off" onsubmit="var f=document.getElementById('mailpw-feld');document.getElementById('mailpw').value=f?f.value:''"><input type="hidden" name="art" value="speichern">
    <h2>Betrieb</h2>
    <label class="f">Name des Betriebs <span class="muted">(steht oben in der App, im PDF und in der Mail)</span><input name="betrieb" value="{{ v.betrieb }}" placeholder="z. B. Weingut Mustermann"></label>
    <label class="f">Adresse der App <span class="muted">(Link in Pushover und Mail)</span><input name="app_url" value="{{ v.app_url }}" placeholder="z. B. https://deine-adresse:5000" autocapitalize="off"></label>

    {{ schalter('po', 'Pushover-Benachrichtigung', v.po_aktiv) }}
    <div class="teil" id="teil-po" {% if not v.po_aktiv %}hidden{% endif %}>
      <div class="muted">Kommt aufs Handy, wenn Kundendienst oder TÜV fällig ist – zur eingestellten Uhrzeit.</div>
      {{ wann_haken('po', v.po_wann) }}
      {{ uhrzeit('po', v.po_stunde) }}
      <label class="f">User Key <span class="muted">(optional – jeder Benutzer kann unter „Mein Konto“ seinen eigenen eintragen)</span><input name="po_user" value="{{ v.po_user }}" autocomplete="off" autocapitalize="off"></label>
      <label class="f">API Token <span class="muted">(von der Anwendung „Maschinen“){{ ' – gespeichert, leer lassen, um ihn zu behalten' if v.po_token_da else '' }}</span><input name="po_token" value="" autocomplete="off" autocapitalize="off" data-1p-ignore data-lpignore="true"></label>
      <button class="btn dark" form="f-test">Test-Nachricht</button>
      {{ hinweis('po') }}
    </div>

    {{ schalter('ntfy', 'ntfy-Benachrichtigung (kostenlos)', v.ntfy_aktiv) }}
    <div class="teil" id="teil-ntfy" {% if not v.ntfy_aktiv %}hidden{% endif %}>
      <div class="muted">Wie Pushover, nur kostenlos: App „ntfy“ aufs Handy laden, dort „+“ tippen und einen eigenen, schwer zu erratenden Kanalnamen abonnieren (z. B. maschinen-k7f3q9). Denselben Namen hier bzw. unter „Mein Konto“ eintragen. Achtung: Wer den Kanalnamen kennt, kann mitlesen – also nichts Einfaches nehmen.</div>
      {{ wann_haken('ntfy', v.ntfy_wann) }}
      {{ uhrzeit('ntfy', v.ntfy_stunde) }}
      <label class="f">Mein Kanal <span class="muted">(optional – jeder Benutzer kann unter „Mein Konto“ seinen eigenen eintragen; nur Buchstaben, Zahlen, - und _)</span><input name="ntfy_kanal" value="{{ v.ntfy_kanal }}" autocomplete="off" autocapitalize="off" spellcheck="false" pattern="[A-Za-z0-9_-]{1,64}"></label>
      <label class="f">Server <span class="muted">(leer = ntfy.sh; nur ändern, wenn du einen eigenen ntfy-Server hast)</span><input name="ntfy_server" value="{{ v.ntfy_server }}" placeholder="https://ntfy.sh" autocomplete="off" autocapitalize="off"></label>
      <button class="btn dark" form="f-ntfytest">Test-Nachricht</button>
      {{ hinweis('ntfy') }}
    </div>

    {{ schalter('mail', 'E-Mail-Übersicht', v.mail_aktiv) }}
    <div class="teil" id="teil-mail" {% if not v.mail_aktiv %}hidden{% endif %}>
      <div class="muted">Schickt eine Übersicht mit Fälligem, offenen Teilen und offenen Arbeiten an alle Empfänger, mit PDF im Anhang.</div>
      {{ wann_haken('mail', v.mail_wann) }}
      {{ uhrzeit('mail', v.mail_stunde) }}
      <label class="f">Weitere Empfänger <span class="muted">(eine Adresse pro Zeile – Benutzer tragen ihre unter „Mein Konto“ selbst ein)</span><textarea name="mail_an" style="height:90px" autocapitalize="off" placeholder="name@beispiel.de&#10;werkstatt@beispiel.de">{{ v.mail_an }}</textarea></label>
      <details {% if not v.mail_server %}open{% endif %}><summary>Mail-Konto zum Versenden</summary>
        <div class="list" style="gap:10px;margin-top:6px">
        <div class="muted">Strato: Server smtp.strato.de, Port 587, Benutzer = komplette Mailadresse, Passwort des Postfachs. Gmail: smtp.gmail.com, Port 587, mit App-Passwort.</div>
        <div class="row"><label class="f grow">Server<input name="mail_server" value="{{ v.mail_server }}" placeholder="smtp.strato.de" autocapitalize="off"></label>
          <label class="f" style="width:90px">Port<input name="mail_port" value="{{ v.mail_port or '587' }}" inputmode="numeric"></label></div>
        <label class="f">Benutzer <span class="muted">(Mailadresse)</span><input name="mail_konto" value="{{ v.mail_user }}" autocapitalize="off" autocomplete="off" autocorrect="off" spellcheck="false" data-1p-ignore data-lpignore="true"></label>
        <label class="f">Passwort <span class="muted">{{ '(gespeichert – leer lassen, um es zu behalten)' if v.mail_pw_da else '' }}</span><input type="text" id="mailpw-feld" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" data-1p-ignore data-lpignore="true" style="-webkit-text-security:disc"><input type="hidden" name="mail_pw" id="mailpw"></label>
        <label class="f">Absender <span class="muted">(optional, sonst der Benutzer)</span><input name="mail_von" value="{{ v.mail_von }}" autocapitalize="off"></label>
        </div></details>
      <button class="btn dark" form="f-mailtest">Test-Mail an alle Empfänger</button>
      {{ hinweis('mailtest') }}
    </div>

    <h2 style="margin-top:14px;padding-top:14px;border-top:1px solid var(--line)">Benutzer und Benachrichtigungen</h2>
    <label class="row" style="font-size:15px;min-height:40px;gap:10px"><input type="checkbox" name="selbst_eintragen" value="1" {% if v.selbst_eintragen %}checked{% endif %} style="width:22px;height:22px">
      Benutzer dürfen ihren Pushover-Key und ihre E-Mail unter „Mein Konto“ selbst eintragen</label>
    <div class="muted">Ohne Haken trägst du das als Admin unter „Benutzer“ ein. Dort legst du auch fest, was jeder automatisch bekommt: alles, nur Fälliges oder nur, was man ihm direkt schickt.</div>

    <label class="row" style="font-size:15px;min-height:40px;gap:10px"><input type="checkbox" name="auto_update" value="1" {% if v.auto_update %}checked{% endif %} style="width:22px;height:22px">
      Jeden Tag selbst nach Updates suchen und Bescheid geben</label>
    <div class="muted">Eingespielt wird nichts von allein – du bekommst nur einen Hinweis auf der Startseite (und per Pushover/Mail an die Adressen hier in den Einstellungen).</div>

    {{ schalter('stand', 'Erinnerung: Stunden-/km-Stand', v.stand_aktiv) }}
    <div class="teil" id="teil-stand" {% if not v.stand_aktiv %}hidden{% endif %}>
      <div class="muted">Oben auf der Startseite erscheint ein Hinweis, bei welchen Maschinen der Stand noch eingetragen werden muss – erst blau, nach Ablauf rot.</div>
      <label class="f">Wie oft?<select name="stand_rhythmus">
        {% for k, t in stand_rhythmen %}<option value="{{k}}" {% if v.stand_rhythmus == k %}selected{% endif %}>{{t}}</option>{% endfor %}</select></label>
      <label class="f">Wie viele Tage vorher erinnern?<input name="stand_vorlauf" inputmode="numeric" value="{{ v.stand_vorlauf }}"></label>
      <label class="row" style="font-size:15px;min-height:40px;gap:10px"><input type="checkbox" name="stand_push" value="1" {% if v.stand_push %}checked{% endif %} style="width:22px;height:22px"> Zusätzlich aufs Handy (Pushover / ntfy)</label>
      <label class="row" style="font-size:15px;min-height:40px;gap:10px"><input type="checkbox" name="stand_mail" value="1" {% if v.stand_mail %}checked{% endif %} style="width:22px;height:22px"> Zusätzlich per E-Mail erinnern</label>
      <div class="muted">Kommt einmal, wenn der Hinweis blau wird, und noch einmal, wenn er rot wird – an alle, die Fälliges bekommen, und nur, solange noch Maschinen fehlen.</div>
    </div>

    {{ schalter('usb', 'Sicherung auf USB-Stick', v.usb_aktiv) }}
    <div class="teil" id="teil-usb" {% if not v.usb_aktiv %}hidden{% endif %}>
      <div class="muted">Jeden Morgen um 7 Uhr: Datenbank und Fotos auf den Stick, die letzten 14 Tage bleiben.</div>
      <label class="f">Ordner des USB-Sticks<input name="backup_pfad" value="{{ v.backup_pfad }}" placeholder="/mnt/usb" autocapitalize="off"></label>
      <div class="muted">Letzte Sicherung: {{ v.backup_status or 'noch keine' }}</div>
      <button class="btn dark" form="f-sichern">Jetzt auf USB-Stick sichern</button>
      {{ hinweis('sichern') }}
    </div>

    <button class="btn" style="margin-top:6px">Speichern</button>
    {{ hinweis('speichern') }}
  </form>
  <div class="box" id="zertifikat" style="display:flex;flex-direction:column;gap:10px">
    <h2>Zertifikat (https)</h2>
    {% if z is none %}<div class="hint warn">Kein Zertifikat – die App läuft ohne Verschlüsselung (http).</div>
    {% elif z.fehler %}<div class="muted">Zertifikat vorhanden, konnte aber nicht gelesen werden.</div>
    {% else %}
      {% if z.le and (not zhost or zhost in z.namen) and z.bis and z.bis > heute %}<div class="hint ok">Zertifikat in Ordnung: Let's Encrypt für {{ z.namen|join(', ') }}, gültig bis {{ z.bis.strftime('%d.%m.%Y') }}.</div>
      {% else %}<div class="hint warn">
        {% if not z.le %}Das Zertifikat ist nicht von Let's Encrypt{% if z.eigen %} (selbst erstellt){% endif %} – Browser und Handy zeigen deshalb eine Warnung.
        {% elif zhost and zhost not in z.namen %}Das Zertifikat gilt für {{ z.namen|join(', ') }}, nicht für {{ zhost }} – deshalb kommt eine Warnung. Entweder die Adresse oben anpassen oder das Zertifikat neu holen.
        {% elif z.bis and z.bis <= heute %}Das Zertifikat ist am {{ z.bis.strftime('%d.%m.%Y') }} abgelaufen.{% endif %}
      </div>{% endif %}
    {% endif %}
    {% if zhost %}
      <div class="muted">So bekommt die App ein Zertifikat für <b>{{ zhost }}</b>: In der FRITZ!Box eine Portfreigabe für Port 80 (TCP) auf dieses Gerät anlegen, dann per SSH diese Befehle eingeben. Die Adresse ist schon eingesetzt.</div>
      <pre id="zbef" style="white-space:pre-wrap;word-break:break-all;font-size:12px;background:var(--eingabe);padding:10px;border-radius:8px;margin:0">{{ zbefehle }}</pre>
      <div class="row" style="gap:8px">
        <button type="button" class="btn dark grow" onclick="var t=document.getElementById('zbef').textContent;(navigator.clipboard?navigator.clipboard.writeText(t):Promise.reject()).then(function(){alert('Befehle kopiert')},function(){alert('Bitte den Text markieren und kopieren')})">Befehle kopieren</button>
        <a class="btn dark grow" href="/zertifikat.txt" style="text-align:center">Als Datei</a>
      </div>
      <div class="muted">Lädt die Seite am Handy im Mobilfunk nicht, am PC aber schon: In der FRITZ!Box bei beiden Portfreigaben (5000 und 80) „IPv6“ mit freigeben und als Adresse die MyFRITZ!-Adresse des Geräts nehmen (steht unter Internet → Freigaben beim Gerät, mit dem Gerätenamen vorne).</div>
    {% else %}<div class="muted">Trag oben unter „Adresse der App“ deine MyFRITZ!-Adresse oder Domain ein und speichere – dann stehen hier die fertigen Befehle für das Zertifikat.</div>{% endif %}
  </div>
  <form class="box" id="updates" method="post" style="display:flex;flex-direction:column;gap:10px"><input type="hidden" name="art" value="update_suchen">
    <h2>Updates</h2>
    <div class="muted">Installiert: Version {{ version_de(version) }}{% if v.auto_update %} · sucht jeden Tag selbst nach Updates{% endif %}</div>
    <button class="btn dark">Nach Update suchen</button>
    {{ hinweis('update_suchen') }}
    {% if v.update_neu and version_zahl(v.update_neu) > version_zahl(version) %}<button class="btn" form="f-update" data-frage="Version {{ version_de(v.update_neu) }} jetzt einspielen? Deine Daten bleiben erhalten." onclick="return confirm(this.dataset.frage)">Jetzt aktualisieren auf {{ version_de(v.update_neu) }}</button>{% endif %}
  </form>
  <form class="box" id="zurueck" method="post" style="display:flex;flex-direction:column;gap:10px"
        onsubmit="var s=this.sicherung; return s.value && confirm('Sicherung „' + s.options[s.selectedIndex].text + '“ zurückspielen?\\n\\nAlles, was seitdem eingetragen wurde, ist danach weg. Der jetzige Stand wird vorher automatisch gesichert und kann wieder zurückgeholt werden.')">
    <input type="hidden" name="art" value="zurueck">
    <h2>Sicherung zurückspielen</h2>
    {% if sicherungen %}
    <div class="muted">Holt einen älteren Stand der Daten zurück. Vorher wird der jetzige Stand automatisch auf dem Pi gesichert – den findest du danach hier als „Stand vor dem Zurückspielen“.</div>
    <label class="f">Welche Sicherung?<select name="sicherung"><option value="">Bitte auswählen …</option>
      {% for k, t, _ in sicherungen %}<option value="{{k}}">{{t}}</option>{% endfor %}</select></label>
    <button class="btn dark">Zurückspielen</button>
    {% else %}<div class="muted">Keine Sicherung gefunden. Steckt der USB-Stick, und wurde schon einmal gesichert?</div>{% endif %}
    {{ hinweis('zurueck') }}
  </form>
  <form method="post" id="f-update"><input type="hidden" name="art" value="update_jetzt"></form>
  <form method="post" id="f-test"><input type="hidden" name="art" value="test"></form>
  <form method="post" id="f-ntfytest"><input type="hidden" name="art" value="ntfytest"></form>
  <form method="post" id="f-mailtest"><input type="hidden" name="art" value="mailtest"></form>
  <form method="post" id="f-sichern"><input type="hidden" name="art" value="sichern"></form>
  <script>
  document.querySelectorAll('.schalter input').forEach(function(c){
    c.addEventListener('change', function(){ document.getElementById('teil-' + c.dataset.teil).hidden = !c.checked; });
  });
  </script>
</main>""", meldung=meldung, z=zert_info(), zhost=app_host(), zbefehle=(zert_befehle(app_host()) if app_host() else ""), heute=datetime.date.today(), sicherungen=sicherungen_liste(), version=VERSION, version_de=version_de, version_zahl=version_zahl, v=dict({k: meta_get(k) for k in ("betrieb", "update_url", "update_neu", "po_user", "backup_pfad", "app_url", "backup_status",
                                         "mail_server", "mail_port", "mail_user", "mail_von", "mail_an")},
                     mail_pw_da=bool(meta_get("mail_pw")), po_token_da=bool(meta_get("po_token")), po_wann=rhythmus("po"), mail_wann=rhythmus("mail"), ntfy_wann=rhythmus("ntfy"), ntfy_aktiv=aktiv("ntfy"),
                     ntfy_stunde=stunde("ntfy"), ntfy_kanal=meta_get("ntfy_kanal"), ntfy_server=meta_get("ntfy_server"),
                     po_aktiv=aktiv("po"), mail_aktiv=aktiv("mail"), usb_aktiv=aktiv("usb"),
                     po_stunde=stunde("po"), mail_stunde=stunde("mail"), stand_aktiv=aktiv("stand"),
                     stand_rhythmus=meta_get("stand_rhythmus") or "jahr", stand_vorlauf=meta_get("stand_vorlauf") or "7", stand_push=meta_get("stand_push") == "1", stand_mail=meta_get("stand_mail") == "1", selbst_eintragen=meta_get("selbst_eintragen", "1") != "0",
                     auto_update=meta_get("auto_update", "1") != "0"),
                stand_rhythmen=STAND_RHYTHMEN)


def zeitplan_starten():
    """Prüft alle 5 Minuten, ob Sicherung, Pushover oder Mail dran sind – auch ohne systemd-Timer.
    Eine Sperrdatei sorgt dafür, dass bei mehreren Gunicorn-Prozessen nur einer arbeitet."""
    import threading, fcntl
    def schleife():
        time.sleep(60)
        while True:
            try:
                with open(os.path.join(HIER, ".zeitplan.lock"), "w") as sperre:
                    fcntl.flock(sperre, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    taeglich()
            except BlockingIOError:
                pass
            except Exception as e:
                print("Zeitplan-Fehler:", e)
            time.sleep(300)
    threading.Thread(target=schleife, daemon=True).start()

def einrichten():
    """Wird beim Laden ausgeführt – egal ob mit Gunicorn oder direkt gestartet."""
    init_db()
    app.secret_key = schluessel()
    app.permanent_session_lifetime = datetime.timedelta(days=90)     # danach neu anmelden
    https = os.path.exists(CERT) and os.path.exists(KEY)
    app.config["SESSION_COOKIE_SECURE"] = https
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    return https

HTTPS = einrichten()
import sys as _sys
if "--taeglich" not in _sys.argv and os.environ.get("MASCHINEN_KEIN_ZEITPLAN") != "1":
    zeitplan_starten()

# Start: am besten mit Gunicorn (siehe Anleitung). Direkt geht es zum Testen auch:
if __name__ == "__main__":
    import sys
    if "--taeglich" in sys.argv:          # vom systemd-Timer jeden Morgen aufgerufen
        taeglich()
        sys.exit(0)
    if "--passwort" in sys.argv:          # Notfall: Passwort am Rechner selbst neu setzen (python3 maschinen.py --passwort NAME)
        import getpass
        name = sys.argv[sys.argv.index("--passwort") + 1] if len(sys.argv) > sys.argv.index("--passwort") + 1 else input("Benutzername: ")
        c = sqlite3.connect(DB)
        if not c.execute("SELECT 1 FROM benutzer WHERE name=?", (name,)).fetchone():
            sys.exit(f"Benutzer „{name}“ gibt es nicht.")
        pw = getpass.getpass("Neues Passwort (mind. 8 Zeichen): ")
        if len(pw) < 8 or pw != getpass.getpass("Noch einmal: "):
            sys.exit("Zu kurz oder nicht gleich – nichts geändert.")
        c.execute("UPDATE benutzer SET pw_hash=?, sitzung=COALESCE(sitzung,0)+1 WHERE name=?", (pw_hash(pw), name))
        c.execute("DELETE FROM login_fehler WHERE name=?", (name.lower(),))
        c.commit()
        print("Passwort gesetzt, alle Geräte dieses Benutzers sind abgemeldet.")
        sys.exit(0)
    app.run(host="0.0.0.0", port=5000, threaded=True, ssl_context=(CERT, KEY) if HTTPS else None)
