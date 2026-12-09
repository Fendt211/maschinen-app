# maschinen.py – Maschinenverwaltung (Flask + SQLite)
# Start:  sudo apt install python3-flask   &&   python3 maschinen.py
# Dann im Browser:  http(s)://<IP-vom-Pi>:5000
# HTTPS: liegen cert.pem und key.pem neben dieser Datei, läuft die App automatisch verschlüsselt.
import sqlite3, datetime, os, secrets, time
from flask import Flask, request, redirect, render_template_string, g, abort, session, send_file, jsonify
from werkzeug.security import generate_password_hash, check_password_hash

VERSION = "2026.12.08-43"   # Datum, dahinter fortlaufende Nummer aller Versionen (zählt immer weiter, auch über Tage)
UPDATE_QUELLE = "https://raw.githubusercontent.com/Fendt211/maschinen-app/main"   # hier liegen neue Versionen    # bei jeder neuen Version hochzählen – daran erkennt „Nach Update suchen“ neue Versionen
HIER = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 15 * 1024 * 1024     # Fotos (werden im Handy schon verkleinert)
DB = os.path.join(HIER, "maschinen.db")
CERT, KEY = os.path.join(HIER, "cert.pem"), os.path.join(HIER, "key.pem")
STATUS = ["benötigt", "bestellt", "erhalten"]
WECHSEL_STANDARD = ["Motoröl", "Motorluftfilter", "Kabinenluftfilter", "Hydrauliköl", "Batterie"]
WECHSEL_FAHRZEUG = ["Motoröl", "Batterie"]          # PKW / LKW
KATEGORIEN = {"selbst": "Selbstfahrend", "fzg": "PKW / LKW", "anh": "Anhänger", "anbau": "Anbaugerät"}
SELBST_ARTEN = {"traktor": "Traktor", "traktor_gross": "Großer Traktor", "traktor_schmal": "Schmalspurtraktor",
                "ernte": "Erntemaschine", "bagger": "Bagger", "radlader": "Radlader", "quad": "Quad", "stapler": "Stapler"}   # Unterart bei „Selbstfahrend“
FZG_ARTEN = {"transporter": "Transporter", "auto": "Auto", "lkw": "LKW"}                                  # Unterart bei „PKW/LKW“
ARTEN = {"selbst": SELBST_ARTEN, "fzg": FZG_ARTEN}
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
    if "wechsel_id" not in rcols:
        c.execute("ALTER TABLE reparatur ADD COLUMN wechsel_id INT")
    # Standard-Zeilen einmalig für bestehende selbstfahrende Maschinen
    c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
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
    if "empf" not in bcols:
        c.execute("ALTER TABLE benutzer ADD COLUMN empf TEXT DEFAULT 'alles'")   # alles | faellig | direkt
    if "mail" not in bcols:
        c.execute("ALTER TABLE benutzer ADD COLUMN mail TEXT")       # eigene Mailadresse (optional)
    if "drucken" not in [r[1] for r in c.execute("PRAGMA table_info(benutzer)")]:
        c.execute("ALTER TABLE benutzer ADD COLUMN drucken INT DEFAULT 1")    # darf Arbeitsliste drucken (Standard: ja)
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
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v=12">
<link rel="icon" type="image/png" href="/apple-touch-icon.png?v=12">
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
form.box{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;display:flex;flex-direction:column;gap:10px}
label.f{display:flex;flex-direction:column;gap:5px;font-size:14px;font-weight:600}
.btn{display:flex;align-items:center;justify-content:center;height:48px;border-radius:12px;border:none;background:#24452E;color:#fff;font:inherit;font-weight:600;font-size:16px;cursor:pointer;padding:0 16px}
.btn.dark{background:var(--dunkelknopf)}
.btn.plus{background:#E8A33D;color:var(--fg);width:46px;height:46px;font-size:24px;padding:0;border-radius:50%}
.bild{width:50px;height:50px;flex-shrink:0;display:block}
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
    if (location.hash) { var z = document.querySelector(location.hash); if (z) z.scrollIntoView(); return; }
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

LOESCH_AKTIONEN = {"teil_del", "rep_del", "stunden_del", "wechsel_del", "del", "foto_del"}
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
    return db().execute("SELECT * FROM benutzer WHERE id=?", (session["uid"],)).fetchone()

def anmelden(u):
    session.clear()
    session.permanent = True            # Handy bleibt ein Jahr angemeldet
    session["uid"], session["name"] = u["id"], u["name"]

def pw_pruefen(pw, pw2):
    if len(pw) < 6:
        return "Bitte mindestens 6 Zeichen."
    if pw != pw2:
        return "Die Passwörter sind nicht gleich."
    return None

@app.before_request
def anmeldung_pruefen():
    if request.endpoint in ("login", "static", "symbol", "zertifikat", "manifest"):
        return
    g.user = benutzer_aktuell()
    if not g.user:
        session.clear()
        return redirect("/login")
    session["name"] = g.user["name"]

# ---------- App-Symbol für den Homescreen (Traktor auf Grün) ----------
import base64
# Deine Symbole (Logo für den Homescreen + Bilder in der App)
BILDER = {
    'logo': base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAALQAAAC0CAMAAAAKE/YAAAADAFBMVEX///////7+/////v/+/v/+/v7///3+//r//vz+/v3+/vv9//39/v37//39/vr7//r5//v4//j1//bv//L9/f38/fr7/fr5/fn5/Pbz/PT5+/b1+vTw+vHr9uzf8ePU5tfPwZDZoEflmTXTmkLzlCTwlCXqlCnflDO70L6swa+crph+o4GZl2ppmGphmmFhlmBemF5cll1blVxblFtYlFhbk1tYk1hXk1hXk1dXk1ZWk1lWk1dWk1bykiLVkjVdkl5YklhXklhXkldXklZWklhWkldWklZWklVWklRVkldVklZUklZVklX0kB/ykCDukCO2kE1jkGVakF1ZkFxaj11ZkFhYkVdYj1dXkVhXkVdXkFhXkVZXkFZWkVhWkVdWkVZWkFdWkFZWkVVWkFVWj1ZVkVdVkVZVkFhVkFZUkVZVkVVVkFVUkFVVj1dVj1VUj1dUj1VUkFRVj1RTj1PtjiG1ijmRiFKIcitui3Vkimdpdk1cjGFZjV5ajVpdiWJdcE9WjldXjFdUjlVTjVNSjVNSi1NSh1RNgE9PblZOViFFe0c/dUM8cUBEakw3aztCZEU5ZD42ZT02Yj0zZDkzYTo/Xjc5XTM2XjYzXzgzXDY8WCw0WDM+UB1ASRAwZjYvZDYvYzctYzQuYjguYjMvYTgtYTcuYTMvYDgtYDYvYDIsYDIwXzctXzcsXzcsXzYsXzUvXzIsXzQsXzIwXjgtXjYsXjYvXjItXjIsXjMvXTguXTUvWzctXTUtXDUuXDMtXDMuXC8sXDEvWTcsWTYtWTEuVjYtVjIuUTMtTDIqYjMrYDUqYDUqYDErXzYrXzUqXzUrXzQpXzUrXzIqXzMrXzApXy8rXjYrXjUrXjQrXjMrXjIqXjUqXjMpXjQqXjEpXjArXTcqXTYqXTUrXTQqXTQqXDUrXTMqXTMqXTIqXTArXDEpXDIoWzIoXC4mXCwqWTMqWDMpWS4qVjQpVi8lWSsiWSomVisiVigpUjAjUykpTS8kTCwnSC0jSCkiRCgePiSMSRmXAABflElEQVR42o19B1yT99p2pBVLURkKqCh8nYfx1i2NxR6GJSiH0yGiBjAhghDDELCnhbfqQSyjDkbIadG2OABZCiJ7yRKxKEJZCaJIEQFFllhFlt91P0+w9pz3e3/fX4jZuZ77ue59/wOH9+/LnmcRiBV08ODB/fv3O+y32LJ169b9+/GDi60WW2nhyhblFfxz2O+w9QBuOGBt2bplP13b4qBc+5l76N/Wrd98sx9P2Lr/G7x8i/It2CtbHJTvRTfoww4c2H/wYFBg4AcWXPv/gMj5801re94XLOL9eJ3Tzt0+Tjs9XX12eu712Rvs5OPj5LTX1cfVc6/n3p2envjxDPHxpLXb28fTx3P3Hk/xXs+dO1099+zZs3v3Xlzs3L13t6snXhGyFy8Opuc77aWrTjvxcrxor2uIz24fn7179wbv9fHBHSG46uPj6kMHvB+4gyx49jb/C2hre3uSMoPY1cfJV+Lv7bHH29tL6CcQ+4nFIl/Bbm8/P6G/t/ce+ifes8/Pz9vPe89mPMlD4iXBU8Vi4PXd/Tfvzfh/j52fH/3nR88W+In9fDx4/rjrb3v8/MTMy0L2fMQ80Rvv7yf2FPpLxPu89/jt9fL2C/EL2YvD3B8UFGRh+2fYr4K2sbf6AEIGJ5w8xW4S202bNkl4dnabbHm7eLaS9Tb2Ald6mkCAC+Eu5iUSntiL/rfj8pz5dBuLx+Ny8cvbaG7H420UYPEktnYeVvRs3C3BLZ7E2tWaRw/ZS1w98HK8XrLL3p7rvIvegycUSuwkPJs9Ht6eTuBJ0Bdmf0L9KmgSMyBv3SHe7e0tlNj7+0sk+Fx7W1tbuvSwYz6WIPKchW7WQq9dvF1uHrjLTuJtx7N0s5M40yfi6G1t7ezseHbmu8xt7AQ7rXnCjXZ2AkLME/DW8+jtrG2EEg8PoYcHPkjClfC4thLJhk28Xbt2WdPzBLwNXC73E2uem5sTwxIL+/8RtJ0txAwp7xDv8vbe5wFq7PGGoAki1xyg7a3teErUdnbOXCFf4OzMM3Omj+DSk3Bp7ax8r00MaLobYOnEbPRmQAMNfiU2zLng2dIZE9sKeRK8BVdis94WL3Gjx8zEQnyU0MdD4ubM89vpQMLeYPcfoK3trKF/B/Y7eQrE5gJQVeJis8fVg2tnzmX5wBPsJMSb9zCSZmkiYP/nWW+j/80ZEeE+2010J3M0OBA6UttNduxruFz2CnOg9IMDF1jxuBJru79xrXmf2G00d3HeYO3u6yMS+fL5IhHfGp+624lQW9lZ/7ukHUGNQwdc/bzF4r9JcOboszbzmFPJs+bi5maBkLeBB546M4gInTVXKOCZg23WjPjpoAQCrr29PY8VOR7l4gg38nCb3ohYb25HWLksz3jrBdYbbAR4zFNIB2Ozgc6ltcjXz9NP7BYAzL4SiUgo9HHY8k1QoOWfJW1jZ0l0PuC2S+ItEEIHGElAdpJNtqxgCPRGIXPV2ZnOtHBGzHbm7DMYEXIFHiAS6LCB+5J2BBrkU4qfpQ1DNLBkg81O3LvL1pr4QNptB6VwcRcJRAKxyE3ESBryFrk6bf0mKGid/aug7a3Ajf0O23dt2mTrJaZ3nTkTdN3ZmcuKluEDHYZAwJ5tb28G6S5nxn7Qk9eTGLk4JWQnYH9sed525pC9vTmPa+Mp8PSw3SgiFlnt2O0t3mFtvfkjwQZzfJjAzl4S4C4SuzqJRNtdwA0RLV9fXwGs7R6x2MdpK4yfpd2r9CDjvNXSV7TedreQx7WDjM1Z7kpmlI8xUALeK+hnaMrK024DmRFz9iaXy96L4+NuEPKFIqEH31rkJXIHGIEnQ2kCaiORmPMsmadaioS8Xc58gZgvgmQFIuXi+/J9fWHCvMSeng6QtfVL0Nb2ZDcOOIpDvHkSDwbGh+YboB12LHYW9n+C5iktL37tJHbWXOITd+b8vKSHkDm99Mv3dXcHDlexUCiEFeSKrXFCJRuFQpwovo+IK3QT+YoJKvwYKaFS3CIh1Fmwe+/eLfsPfsEoI4G2/wIu5YCjs2jPbmgBdz0EZc4S0c7OW/KHpRC8Qg+6k6ENlzESODbnjVxz842MjrFyluA/e6GTr5PI2RlYwUuRePdukcjZXeTk5uLk5kZ38nn2Ind3191isYDn7MLHueD7isS+vgw18CsS8/leXK6NlcB/Twhk/YU9C9p+CymhQzBcsKvQDgrhvItAwHNB2BIPMWtBlEgEPPhJJeiX7GDkbWst4CrveCllZzwiFtru4okZCfq6ObsyTMVBiNx8ARnMAT4h4IMRbjzRfy5IXGhPGu737bdOWw8yysiB+2Ix+4T4eYhIgySkVjyhF1ALJTZeHpINLyETaFtbBjR7W8hQgzfzmOTVCAEvcfHnWQtthFxrYHYBPJIunXU3RpIgDBjry5JAKHLx4L1kBJ/95dMdfGgZwgXvw147HGGv8cEcGyLHIYdgV4Rqf+Ot5flLeOQqnKHB/AAXkRgct/FY/4fGsfIWbFxrDm1zJlNnrjwmroAOmfeKoHlOsLISoRNX6CRy2S4S+QS48RnK4pJ4IhT8ARHHI5TwZ2yG6A9G+wqZ6EYMw8R32kIEseFY7wgM/GavJ1kWgWDz+g0eM5EJ+5I/MOAZNn+WI3ctgiIuS2qe+QabHVzunyAzzMGnIoiCoLfzScvcJEJ8lidjpgU8oZWNxJO30ZmJvjzZ80A4xTNXmEsmnhF4mFtbCRy3Hgw043EYQe/dwxMLPIQ2myUSN2trCrKEEoha4MO3Z844oZUwRIZbxMd5KIkArCRiDy75FqGAUcJXINOT+NaIiHhiFxeoobu1l7u9vUAMrZMIhR5iib/QQyi2EToheJJIPEUBIkYDRWLxn0gNotpJAPpDDyunLfshao4DGB0Wutle4m/Pk3iTSeALnOggYeL3iES7rAWMGyKDxkgabsxaDOdiDvO2UXkObBiLbePK/bczwegowg1zCTkMscBJwoPYxBKxu6cA9PD0ELoQW/wEPrAaUFO3f9dCX2KOk5Ccv92ezZvN7XYgdgpcx4Gg94eEiv5G3lVibwPvyRe5OQsYLXDd7s53dmOE+VKE6+HAQXQbhsV25hQ0Cz40Z4IN+GOXV/jBsIbiDXwowLkIXLYJrQmjmGTtBgKKSaSwWTggN19E8BI6BCVBPMUv+WEJf2luv4u3GZ50m8PBwC84FCe5frt7j/l6CkTFfIlQ5OcF0Hyg3+HuInLn47PXc73ZUASu2cPLw3uPhFRzI3ghsbFBcGUuEEp4HkIhyAOcG+2YYBOxtdCD58zlgh+7vLxw5t3dvNzFMBii3R6IM7xEAgFBBj8gZC+B0AYmy8vDS+Qk8sISeMGkCIXW1nz4Fon5enseORBrx/1BgRzTwP3rePuQGYE3PE98uBfOI+OWyHKSayIb7EExEoHm2YAke/YgtKNY23M3z0oghjMW2CBCQpaym0BTIGeNUwJnyDXbxgh78wahn5i/w83Nld7WV8TzgFTFQjHRl2vvCWla8sXWEnvGvPKtuRt4kt1CZ75wAwySs/K8STbZ220QOm0l0EEHHCV+fvZ2XK69P2wRmSNGEfDuAoELnmyzliJiOtXWfiFiby9/pG9IVSTef5N8RHmLvbe3xH6XyENiJ97j6wf1ktj5S9w2euzFx3vYCGxY52O+2VzoxBd4IgyESYEqitzBJSIjeOLuthboKGHhucJpCxCEWgvEVtuc+DbrN+EqOWdzc/O15vYerhYHgzigtGjfPoEdjgvmAmGBtYi1lnhfOysbrv2G9RTmM9ZO6Oe9N8RaECz28hJC3YV8O4kXSOHtyqfE1Mt7tzhY7Irc28fLmu/lutfH1V0sDPFa/aFE4sy12+NtJxS5wl3BzfJt6PzAaHiK3EjPJIjYwQ4eLCAT4ZCJ4gk9rHlm5gi6PoTym5sTbDuBlfW2bwD64BYP/xBwzxmq6gWfO6O5yO0kCAjWE+j1wp0QVoDfKqw1qy1Wr16Fn1W4XKVcq1fPXF25YuVK+o/5xdXVZn5wn27WPDuEsSJKrZATbtso3IGQHMmWxNKZ1V2hyI4JuK0EHmI23pKsJ/PPRgnmZKxgh+AsRAcOcgK/cfTe87fNlC5IELyI/ER/SJpx1zhI8807Pew3cC3XhR09Rivy2P//Cnda57527W5yacyRU8DKhb8F0d2dXcT2iE22EW6hCKn/Dvy/YYOAMTu2M8ZzhzXSXgQ85AvsPMTiLQc5Qd+IJHv2iBHSuIvgM8Q+PmLGxIPTYibRRni/1nwzb4O/1ZZjT57NrCe///77kyd0+cp68u//Pxl8MhgZbMldK+QiqbLhsyIU2pjtst4h5JnxyK2IhRvZMBIoXcno2wgo/OSSV7CxgiW2pgKDrS13MxtoirZ8wwk64O7hLfaWiMW+foJddkLfGXeE/yRM0GzHtbEzX2sjtIx81nF3oO/uo5GB/t7+/v6m9tra2rRfapPOnDlzOinp7JkzSUm1tbjRdObM9dpfajObarPaOm48iXcyI6hwo7t2kdG0FyDV3xe6j+fv7yWCmGzYIIFSdBYW6SqPa8Xc+zcPNtuQ8ASbkZLtdBWLHAi0k9jfS0BhmK94L1cS4AbnBJIgChcqfbXZTnM7b9HqI8/udvT//lwpauZ/yJL5YcXO3MDFM7rjGZ2V5yP9A2lPjqxkshNb8tV/8/ZGqeawjd2+fX7fCswCYOJtSLCbN3DtBVYCwQ4Bw2zX3R9thAOz27CeBGe30TnAGS/3sP8bz9aXAc139ud9KIAJhSvkWbkpAy0Kryi22IyU3Hqtt7fVisjfGx/9fuMlWY8eZS6wjh1V3n55Y4b6RxOeNDU+iVy+2gony57UCVIT2G0wA8VDPlonMJNstOQiSULebsOzFTLJkWCnkwAllt1MhcQO/kBgg+RiozMesdmAQxY77AfobdbwTwJnt93kTMQUkStDXMpA7TZvhip+9InHmjWRg2cGnoUtt7CwmLESK1csX76c/Q+XuMA/rBUr6HcFnmgRNjB4YzB+1SorfLC5t7kdVcr27rOTfOu32vNIuGWo0HLjeugYj4ofPIQHAoGrYKcPTAAsOjTMzg72xkZoY267kQ+v4WFnv4HnuW4/5+ABF9dPRGIXsRCmw0mASIyrJLW7SBmofbhjI3ft2lWRLfF3n4St2L5u+7Ztjk5MHXf1mjVrsczWmVmarV2zZo3ZujWWDo6OjuvWrXN0OIByrUX8YONgwurVZh+ar92wyY44IhT6fbt9VejRM8+Org0VbeDaOjsjJOPDp/DsPxHwXTf/TeC9G9GIK4/r6uHtimKLiNyxyBp5AAVmLKfhtgJAXyTGQjAf16yggl6IWawErLbbeJiDbcuPtcTXPjlmsUK5SJjL/3OxjzD/r7BYEf5k4MyTyFVrzMhy2iFv3iv28wxxcghPeDb4LHzV4W3wUhRDwp/wXfhWu4ken3y0UwyxSvwRQ9uJPIU8DypPWHmLd3pJUHp1Z6yHpYdAxPh3xL1MHvWhgG/PZ06HkPshUw+y22MlXBk+eOZU2mBsJNZLU80SWcnto0dfEj6SXbEjT86kPTuykrd2LUDzzD3Ee/d4fhvicPTJQPPAs3ALgZWQqeAgtBH6ulNYAp/sulMgdsGHe/PEn8CbQMTmKLAIxAJXD4lgr+s2C9jprTugtTD1G14JhoU8az6fSceZEoKNuYeZjXBV5OCphISBJyNPnzx9it8RmOGRBwMDLS0Dd2FXmm+k3bjRPzAyOvp0dHTk6dNRPOn5ozN3f4+0NpOs5a7FSVu/1+dwqN9eYB7saGp8Fr7S1UZCETyZKG+xm0DAd7EipyamNIGWDRdWzA1Oz4MN4kRizx0uWw+SpC0lfD4qahDzDhuyjQit1gsFn/CdJUIxnMsu8AOFZO+Vq48NDJxJSztXVlpUdbmirLS0LCPxfFL8qVOnY+NjE2NjY2WJidmFxZXFxaVVpcVVwyMlOf1PBo+tW7V2jRkwm5tz7VErD3EIHxy4PlALSa8UOzG2mdIisTjYVeTkAz+NYFVsBVbYED0B2tnNWewq8vB1d92LyrurC0MPR5G9kG+PM4SKiFBZ06BauLNEYiMwt7OhMqOPeK2NzcqV4fEtCU296YWVtKqBLjv5dO2Z07HR0VL8SKWyuMLKEyeqKyuLKysLiypGRwYiw1auNVu12hr8QK3WAwlAqEPk7/2Pzvz++xGHj8TbrNkCH0+ATMxXFOwpJtQwe57CXbCA1lxLKpoIXEV+PMEOT0+xldh12xYyeQ58CnxnSvxs+LKNrSGhss1cEQusyEqs/SC8JSFBVjkxOTk5jlUzPlF4OuV08tj4+LVr12pqcDF57Rp7dWLi6uWKkbQtK9euXk0GxmztekSJ3wq+3bH3zMDgwLPBsOUOnlZ8scCZKbXiQ3x9XYNFDCtcwWSAtQRD+aIAX1dPF8Ee3OUq9hX7+G5nJL0dqTvf3pbNNtgi6p6X7OYTaC4iPhi9tebLjwwknJaNmxrNLNOrsYnJE4EvbxsZvlymE8WlFwfCV65eDbMIk0hecfe3/ofXhQ4MDPQ/P7oiJMTKypcxZ1w+SiYS5Aa+fA8rVtQsp3lcBPgI4JxQ+YVBDvbliV0dGUlvd9kAa27Lg+1Zi8IalqcNY6GRRiHFRq2FZ2NpbS7xMF+9/NiNhHOVJwznaapraMybpzXPqLJYVjxhzJnHoTVrlvq8eZr4wVIxjLqanjZ4dPkqEjTfDHXi9bYe3wYI1oW1NHY8fRK2Ndhhh4BSJYjKQ+CxSyBBuWm9vWAGMNBbWds4UYDBd7L0Ffq4uPrwed6IPQi00y5wAC/Fs7h8K4GVFUmXS+YPZXvSbgjcbCPCtLWrV8bfOBNbFbFUS2MRLX1tox+LsysnjGfr66rNXagzX1ePlhY9tFgraEKa3xy/chUEbY2Y027TLuddwh2C1WE3zlwfeRK+5ZClq5cr5fko1QlsqKzpKkbWAvegBI6mBJ8qZnz3YCeqt+JC4iFgFdEKqaf1eoFgPXt0AivqQHF5VAQ3Z+ygM1O7tbZau9op4UxC7FiQ1ryFqmpqc+cvUTeqqSytmjLm6C+czeHMVlNbOJ8WPajLMRmXxaambV9puWaNNeJpge0uFz+zzSHLw9I6uh89izzgEGyFMJ+Ljzejyi+Xu3kzkPIFM5ipULGZKxFSMxDC3uvni4aG2DeYtR5CoZgCLSAWUuhCgS35VLgpD2+8eLcN19zKeQPXbP3K0JYzv8RMmc7TmaWqOutNnSUaAF18ddqEoz9/IUdl7sKF6m+qLVSfq6aqw1moYvhD3OmEwfCV8O4CsZ0HWm/uIR771uyN74hNPv/o+bFDYTs9yFoxNVeSjsceJTM8bMSfeKC3ulMgMPOyAWp3vi/1TYn1vsFbGUXke4qoebCDMRTrheTSqWCwW8DzYoSPUwuDyF1rvTK8Jf5MDASro6r2pqrafAZ0FQN67uzZKrNnz547d+Fr6iqvzZ7NmaW++PiJ9NODR5abmfF8BJu9USw57Beyc1XkQPLY1NTj4edHHUIQnlG2whbBURtnMe+wMRds3gzMnlb0BNRwnHzE7q6+wT6oFDhtZ5yLs9DKl8+zsiL/wkTjEt4f5U+2OkcBKnftmuVHb5w6LbtmyJkLSc9eOGeRhtG1yqtXp0EPHbWFC9XUZoMiqqqqr81+ncOZqxJYE3M6LXLFGu6HdIoF3mjuHnYIbckqPmgadO3x89RDoe5Wr9bfxa5KZriyV8ROAgG6QNQbEKN6xHfyQcvYiTV5ll4e8PlWxGmStw33j8rnBt4nNsoOC0i9dnnkL2dii6MMOAs5wKf2JgN6eAyiX6yhqvrGm2+oLZy9cPasWZxZYPhckDo6JT4heDUk4LfH28v7cIgw1CE8bfT4snnaphNFz8KcQvhMasVXJi+sDrJLDHJQoi4UonDpQjbE19VHRJxm6OEo4FFRW7DehqIlmw22SsgS6haxwqeQ0E64bl38L0kxYxHLOGoc1VkcVZI06PGYFFGHQEPUIAapJP1yjK5JE+MHw1ft4nnsRW1EEhDiDx8+gDdYrGUYN3o3bJ2faIcVtXGZLu1OwZ8WbhJoKmwg2YakQ4LdqQqsBM3nufGdnSy3rVeWxZk2j0RZ0eduxMt5ztskAp/VYc1nUqInAjXnq81eCLP8Kuj5c1RV56sufF1FhcOg5nBe5xhEnYg5NXDMwoVrjf6knf++EL/DTkdGHkcs09YyjBrrD7MUfwKzRSeUS6aWvIm97UvrIeQ5Obu4IvTwEBNovigYhVG/PQzo/Y5e/i7bN+7kSzYw9GL6nsruEGJaO3MYIuroi0NWITg9LZ0y4eiqARJHTXXRfNCjamzSWEV/zptqqrAcbxBcWrNnv6ayOGgsOv9BmoOr/4eofvshc/YKdTjyaCxigaa6YdTjvrBgn51/lOkZcqL085IiKEkJqBAqEvKp68Xnb3f3wjVHVtK+Xi6O1uAGlXO56wXKfHZGP+w2C8S8XRI7r5BVR5+cOhd3zZijC9YC9JyXnFbRn/+m2ps6ampvsMRgUOtwTKZiKh4OggVcK1SgRL6Hvb51ONI3AzorDOZjRuFZ0LAFAqEyLIUBQRbAF3tRyITI1Fe0fTs6NL7bGdDBSMRddhJ3BK+AZSv8PLddPKiynb87xZSRT86lV/1oyNElPzKbo/oH6MUa8998Q2f2QiL1bJgWtdkqr+tyjGqkpSVPj1rsXWsrdncTYVQEoG8BtJ6KQdTwgzAH1z8aTtA8xp9LPD15DGJU6DFjIbDx90UiSC5H5OKKrp7I/QBAfxMcEBDgtvGVNufLvpCEqfNYwWKiA7lP7PnL4KX0sSgDVRBaVQ30gJ0erxxlJK0xR+2NOWpqqsRpikLwq8sx/KGysOJpggNqtzxrdDG8vUGPcwA9F3wfHQhzCOaTg1i/yRZBgysJiSkrsUbEzp4n8OZRaxu+m8kLRD7ojfkqOR0Q4sakW5jEeNnFmvkflX9rTP+EhPD8BWGDAwXFExEaujAVqrPUVOfAjb+U9BzcVlVT5bCgOfCIC9WWRkwUXkFs5BAgpBEdib9HiCUDWhegrzQDtCWP+iNoTXIFHjM9Xh5LDzueLe5zZiZBGEnvcAkORvfRneU0tZY8hUQGejWVG5QFYapM7xaAVuhGkrV6cmmoeCqQs2QOlpranDmL1JWKyFoPYH6DkTFnoa4KR3ehHsd0qhiZ1xGHEE8vDx+x2N7MZ/WRhLGIxfMIdFrYGjfLDZI/NcTMQUZqqInh4mzXQ4ru1jx/W56Lm8gSirjddbvIJYDoccDBnWn2c1/23F72H4jXODEYshGFhBzecuRZ/lDllInKovlz2LWEsR5Xx405enNVGSqrkhrOhvNR1+fo6KsbX6scHXkeuSVY7CES22zeY+a6OvzUYwb0cUh6tRVrXZWo2RBaSVEJG50qBwu8+JZi9B2RJGxTSppqM3A9lKczL0cB3YbFTKMwAg+UyyWHA0K2HHteMXR10kgTXKBYbs4c/TlG17KLqwB6yaw3EG6ozppFDlwFmAL/aagCF/LD1aErz+MPBPuIEdnYbF67e1X46dEIbZL08ABA23BtGJS2VEvdbcPE/UwjWyIRWMOSCDawquXNdB9d3dHYYEoIh7ZDralqymP9Hyi2nmtlsxklIXMbdAGsNgj87AR8p0MHYkfKSsd+MNTWXqRPC0Ez6CHLLmZAKy0dXepxjKJeTF8zmrvYIGrsyujISJiD00fkozd/9MnK8FOjMHkE+kb4OozweFKbYNMmO1DXnDnFaD691ClbpcP4BHIVCOAOnTz83anUeyDYV4yASSz4o3PJXWvFtKbWW+/gbsSgkpV/SEDIoQN5I2VFE8cNDJYtWKytrqq1eOlSeERZciFA6yp9CsyzCkzdiXHp5I+GGku1gyYrhx8+DV+B8joqZ6tWrlkefnoIJg92eqglfHUIbEKArx9h24xQz3onzTEpiwpsN0PgxduAzFbs6c4X+lKLkZX0/mDMCznxmBCPizYFFZA/RGBO5LAy+wjNQmu3w4BsEVZ+5crl0cqIiIOY3TMxNlymtVjLuEaamE2gESUxOjh7vibMc0305DUj9aX6GiZTcUNDV1JRijxyJDwsxMlpeVjSKOtcRgfCg0N9vHzdRdY0HLRnj0ToDMHZ80QYdGM7lNbkn2EQrBEzuaMWAzfO37adFHG/k6uIL5zRBTGPiZzs0QhDfYWLVGmNjeXKlevCjsRcGS0qKyuuGhsbm5qYmh7/McLU2MCoWhZL9NCFCs5ShXOfO0/d5Fq1dKwG1F+kr2U0WT00lD4ycndg4MaNtDNn4o9Fnh46bmRoYBj19GG4hUNwyOHDIYf3+YMV3gwzMeVGYrYR/OEq0CqjYRUU9awR7zlup1oehh0lpIjcl2NgVDbgo6iAshBS/9Wr0LVIRbno6fBQaVFZqTS7WCaLi8uuHhuviYqIkyXKxo1nw8RxZqnB1nH0TacLpdkvTOYtRaaobfivsctFpYmx6bG0kmpPZWXGyrIro6OiiodGIiH8Q4cc1+3wQQTohU4uj+u/yc4STpuHkE+pYjTzsMPViU8Rnxf13ZRu3Nnfl880YCU00EatN2urHWZUM7ARr1q+5Uj8wLOnI0NDo8NXKsqK0iHuorKiqqrsuLgTxcOymMRsZOP6czlqs2bNnctZFjQljc6WTUQZakFTFy+LmLg8lJ2dLYuTSWXS6JiYGPxKpcVVo0NVQ0+fo6QXH3n0SNihHessXcTf7vP3X2+DLikqADuoDwkb4iHZJREKnFwxTATaOlnNxB6OIkw0cJWaq3SDQlTguUL/VcvDjqU9GUhNTc1/+OgpVeiohjcy8nSkrKzichHJL/G0bCzCiKOiqzObM1/dIGIySjZRWVU5fdxAS3/J4qUHp+JGs6uqUcdBcWdyHNxC/akyW1ZYPFxZNTQy+vT5UzRwmoE8dNuadXwv729DrMyYwq4yJPGggSKkMATaiw9VDGbSLUcx3CQCAMD0Zqd4vHyJSsI1K0MjnwxcOnPmXGr+CIqOFadjI9lKaWRkavnI04fnUBGLPZsYM3bC1ICjgSBJK2LyeE3NwfHHjytfBC3VX7p42cGp7PvDlcZGxsYmJiam6GlHHI+qnpqefjE9MfZ4uKwwO70i/8HgwODgk5b4Y0fCLFevcQoI8eDu8xC6UtJLLBHYcV3FTBMXYeonAh+2wgTfgr7TenS07bhs5VUk4Zp5r7I8OjiYAO1pHhhIYPi3hSnvr6CfA4fCj0TGN6edPhUfezYmbjrCWENDd66uyeR0lLG26Yvqq9UvTLUJ9ERpaVWcoYo6E5OozNNeZmBohAMIDIqIujb94sXE2JXiotjYcyktLYO/A/jRcIc17qHf+th4kW2gGjACPRoJgMsWovAhdHZiSwiInSjfsaNpReZ8eHhJ/D5C6v17QnxawuDvzUdDV3zwwfLlqy0dHQ9hBR/avn2dBWrnq0KPRN5oOYOqaXTldOAyjp46xyTQQGWxdiCD2kRr6bKD47JHpVJDDS11dXUNdU2UcjTnqaioay9YQOhNTIMifpycmpoaK445fSohrXnwyZPmo2ErV7t7UfsezgVuXSBkZ414fHcnsdDZnaUHBg6tqMftYYVSwW50mnle+3Y4HHs2mJCQNjgYGb4SgFesXOdg5rhuy5Z1WyzQm2DWauqwhB395Zf40ynR0kkwW1tfhaOxeDGo/KJ6bGzaWJNAd5fGmRgbU5nPYJm2xjxNLe3FC5ilra2tpb2AoB+MqpmaGk2H7lSMjDzDR27f4QljstOavLiYv40cn3CnyEOA5MtXWepF4Q8Pos6L7NNN7M3zOrzDIf5ZS0tay+/xYcs/WL5yJduZWHfgUBjWoQPgCTWS1+Bi+fLQyJaE+NPp0okaY62li/QW6S3RX2QQ8aLy6vi40YKIMen5kqIwzOofDAoKNDU1MVHCZ3EvXrpAW5PD0TYwMgk8Pjk1diU9Lq7o4bNnxxx2iPwpAnJej940d+dGN76bqzszaqaMp/loi2PoxM8L9ADokIDQdaEtz1rONf/eEk7tKwK88tCRo/FpzQODI4ODI82pkUfDD9H91P9evvxIc0t8an40IsB5i5fo6SxZoq9lKB2vjhurNgLonNv533xAPZgvDoBbYWEHDh384gPANybwCxZoaWjpaalzOFrLDE3+WT01dVV6oujBs2Prghl75my7HqUpgZCZ2EK26OvHZuNOTqiNWtrwdtrwdgkEIWLf0HXBLc86Bp48ObbmAwbyjvBjCS0DUPGBgUdYAwNPnsJMxR8LX63sxTlGgkqPZJXTJppLlyzSgYHWMrpWU4nyujQ7tu5e2tYVq1ajw7Rm1SoLi3UW6xwOHDqAM3aAwBP2ZdqaGpqa0FVNQ5OD16aqSitGnh1ZhxkNIW/brvWYNsLEj6e1/Xp7ezd/92ALBrTIVsL9kDRV8BEmEYNDLB0Gnt0dfDYYvnzlOvA5DIhbbqQ1pvW39w4NlZYO9VSMVKQlJODe+KOhgL1qFQm7o7avCsqnuXTREsh6sbrxdKVMWjUae7a344bDSrM1pAmWIS7bg0PW7HBcseKD5esg/K0g28EvAgm6wbKli7XAFMPAq5XZD57Gb9kbAFq77NqElhFiEQ83kcDDVuTqyhYgMabogRog6rpo4InFIcFb0C8beNZyaIXjoeXLw+MHW5oTqPt9VpZdWPUYJrg0Oy49XQZjFx9/oyUyDCRZsxLl9sGHQ1WkfCRr3SVL1U2mpYUxyedT0pqbnVauXrVm3Zp1lodXH21pObbS4hhO00rLvQ5bmNbd1gNffBHEIGeK8iYTQzkVz8LXfAuLIdooEXhj5EViK0Qa4cF392FBu2H0RozJCBs0+vzEmEONfD4w+Kw5zCI0YEV4/FP0hs4lxp4trJqYmhqvqa6uqRmfmpq4GgenHAvYv7REhi5fucZxedjISNlY5fg1Iy19HR0dXR1tTdPJaNn95KTG5pZDq9ascVy/0doyFInmCDoXR54/S1ix8uiTlmPL16wBwcKOYIUfP348Kio6Knq4M6fk2dHV3zLTmHZWAlc+M09o74EtKTRJTc1PFBqEGGrBiJK3QBS65eizhyPP7gKz46Fjz5/njTwsksWNTdREBJoas90JOIfACGnN2AkG9hmIzhEnZUXY09HhseqpKAPtJTo6C+fqaGgGTkaXJiY1PrgRvMoSNt7SmrfPa108bMMKi9RmsM/izO+DO5bjJCw/8uwJnOLTy5evXLk6OlaY019AoDGLJ6CqOhIUf+p/Y4DLVxkwOe1FfcTe2gYjvCjofBT+bKTs6WDYikMWh9Kej44MD2dXTo1HmBgtnadBzQktbS0sTW1D48CoicqY06fj0d5sCSfU4Wggjp14EbRYXwcVVLQGlh6clCbXZlY8OLTOxdHRxWVbgGWoI/ANhK048gQt8w/CBwch6pVrVq2O/yW+Mfb7kydP/nTy5I/lFQ97nh1b7eXjYSfGjCo1FN2oAimUYEqVoYeDqx8NXq2nzN3+cOi6+OcPHz59mnrEIvzZ87LR0eKx6ZpAo6UcFb1FaLOoq6OdoqWppbVYk6NiaHJ8olCWcrup9u6zSAsLoH5+ZXSs8oXJLNQjkSsuVEe6JctQPBzALOt2F+dNji5rDoc4JAw+Obp8DfQYih452BK6fO2q1cuP/H4mrfzkd9999zPWT+VlD58dW4M5IgmfmQNDLoNBDnRFBTyx0uQJXES70VUW883814QcCkt9PlIx8vxp7PPno2NjaL8FGWpxtPTVyQWAGkwHaxnUXE9/noqBafREpUze34uUe7/FgS+OPr/yuHr8XwZzdWZTGqOnYnSiOLF3ZOSQg2/Adjdnx23OAYfXQMjNouVHbiRErvwgDB53+Zq1q1ftvdGS8PS7//qc1lf//dOV/GdH13zLs99k6ayceCVP7kkXrCJa0kgf1UPQojUThQaHRT5/+rAMMSNO9tj0cWNt7cXaHA75rIioauoYIvYPNDFaDIetpWkYODmW/Si3p+L56f0wAnHPqx7HTQfO032diY8WLY0Ykz26MhLm6O6Ctc0yIMDa91DCjZYjy1fHJ0DIq+JbBkNXujgGrDj2BIL+/J2/Yr311c/lFc+OrvrWw3+XOwbB+W6kh7vEYi+h0Ja3lwHNzOHzaP7Hlyv24h8OtQgvfz4y8nD0+djUC1MDbZj+ZSBwzeREdZyUWdnV45PVESaGizW1F2gbR73IHuopHX6adwC2q2K0tPSHSSPO3NdQIFPTWHpwTDY0ghrToW2+bkISmhWKrzfiEyw+CE9IiFz+QWhzSySMzzrHsJGn5T9/9dZf//L+X94h0E+OrgpAtQyURpDEt0Y64CcWuqEx4AnQBw/waQSbjyIT7Srje20/FOoAYT8fff54atJkwYKlWoYmUePjV09Io5FmyWSJyTKpNFoqq66WHjQ2WLxU2/DgdOXw0PDQ01iLA6B1dpV0IkgTjcXXVOerLw6ayB4ZAj1C0IJ1w0QGBvPMLCLTmo9sDce0E9Ld+JaWI+Hh2w9sjXxe/tPXDOi3/vFz+cUnR9fsc9nFRcVxN9qfxGkajsbQ5F4GtCMmlpxQQ3WjsUQ3L6fth0NDtx7Je1o1VW2kvWzBMpN/TdfExcnSk88mnk1OTj8rw0pOliJrGh+PMF62bOmCwBeFw1VlZc8jLbZ+ETmaLsuuMXpNbyHsnu7SoIm4oVHQw9fNV+jsLPTfa7eBtzI8IT6+5Qb5pua0+PhTMHYDYRZhI6MnfybUBPpkKkAHbLL9kB23Q93OBQMhLgJ3sR/LaRdfZhYPg/p8Fzc3GoQ8fDhsxf5RBrOm0fHpsbjiK/CBSWfPnk1KTAbys4nJZ89i4kAaPTYZaLhg2QLTF8XDo1VDz499seLQSLpMOhakqamKCBqSHkseJdCHfQ/5e7kFeIn9zXlmKzHvAn96Kin2dPz106cTmiuen9q/9ejzqz/9/PXnb70DepyEpFcdRkztxo4m8V1FNF9LGxuC9xPobb4Sex5KChJXVyucBwxZbzu83SJ26oWx9rJlppOTJ4qvVFy+nJ6eeBqoz55WrlOnT59LL5JVjh83BurA6ezHj4ZQS/oAAzhnY2U1xssMlmEZRIwlD40OHHIM8d0eEBDi5SvysNtptjwsIT72dCzSXBl+Y2MfXhl5Hr41LPbp1ZM/f/fV52/910/lCQNHVgQIbdcjIhJjmJY44I4BOcwosaD5mE0USSz5G11d0TuwtBRyHQ+vODbxwhTJRdCL6uIrV/KwLp9LTUg4h5wwlhFSPK40nztdURQ9VgPUyyKmpaPDRSOnVnwQ1hybLKuURjDreGV2Tn//yIEtwSEBAYcPB/v4+HqZWa5egTeIkY1NjE9MjOEH5YTnxw6EHcp//uPJn37+7r//eTL11OCRlV5rbdc7u2G+GWZP4IQZfC7ROpiZYXL184eY3dyETk6WAoEl38zMZXn40+l/LliAUP7E5bKivHJmpX6PBZ91kv4/lRB7OuVcKoQtPTGNwzOMnigcepQ+cvSDDyLTzibHVD2++vhq9eOq5OT6m909B7YeoEQtJDg09LCPs2j5gfhTMelSZASmWIFRY5Wjz8sPhB0Iu/j8CmD/dPL71FMDR5ZjLHW9paUzhpWYzgsq2RK+m7sPAxrkpiqZyA8lERcXvqUZ19IidexHQ8IsLb1yuazs8mXgBt6ffv4ZPuu7n+htYy9eTElKT89OL4r7Ydp0mbbxdHbVo9KLqbBlLbFJmTRnEyuLiT1b25R0/+z+Q0zKg9LMdmB3pKfEjJly1JEtIpA2mrqKGSJgDjsUM1KWFxeXmnoGoFdYc73NceY9vdxopl3MtBLdRKwiBoslzCieT7C7l4uLSLjWcsWxPITzMArSqtKysisIY8oJ8Xdff/0P8lj/+Prr7wD7+7xz5wA6vTgOYfSCBYETcZ2JSc3HPvggIetUknLVQgeuy1NizuU3333w4OG5yPBDWy1WhKWeiZHWGM3WnTd3vr6+tsHx8aGh55FbDxz64uhIUm3DnRtZSfGQ9OG1GPYR8l2ZaV0WNYDudSCT5yO296Kbru7ugM5fu2uVY+rTiGWaJi8qi6+Ukpxxzn7++et/vPMW1tt08dbnX3/33cnvy/Ny0hPTi8uklZPGmobV2bLziacGwj+IvH26Ninpl9raTKAGiKSUR5hmait7OPRoYKQi8sixgdSE2EI0ftU4Kmo6SxaTyRwtfR4Xtj/yaVZSCgZWTyc1N4cvD9jIlbDzVojz0KgW01imO1NCOOQklqDPjz1svqI94k+4a7etOhqDSpdhtTT7yuW8y+WXyyHlr//x1lt/+cv77Hr77bffeoekXX45PTm7sCg9u+a4ATrHMecTTycWpacnp6Rk3a5tk8szCPaZWpJ4cgkeKJG3Y5psKF2WGFMdsVgd9eGFb+osnWcyXTw6Ovx89OFo0dnE88mJKbUpaQMAvR7jnbv9dhOj3X39xMzGnt2ebLEmBGG0V7C7M7NFA6OOoacrIwzgFqKLii4XETWAGZDff/89rHfffReX75Pf+u7nn368XERgCqMnTTUNowqTk06fTsxKT5f39JTeu1fRU5dVW5tyFuJOSkqMkQ0XSpNbk2XJ2bKY6OgXgepzZ3PewGSLPhp74zLMlw2VJSf/lgwrJEvMih84ttzSei0XGyfQucfIVXAwuxdD7MkoIm3g4Yt83NkTsXrt8iPp6AYZT0ZfLrqYV3H5CjD/A5Df+/jjj99lFv33HlC/8/XPJ4EahwZ/gngjcDwm+TRg52Rn3BsC7Iqe9rYUnO4k3Hc+5mp1RPWUVHb+vCxaOjb9rwgjlYWz1d54U0dn0WJt08kXE1WVssLSZCmqgMen4hJPx4MfQm+zTWjMifmenr4Empkl9WQ6AfCRNGwDw88X+3nzLNdFxo0ba0dUSy9fTL2Yd+V7FvPHH3/66cfvffbeuyRsHAAjbAb15Zz0uHRpddA8o2vRsWdOp8hzqbCIhUJlf2Z3yumUsxeSo8ejjJcZBU1XI9yamIwwNdJS0QE11NC7weiQtpFp1IupagQ1E5OmBgaBk9KY1FMJocuFaIDykJOTjInSvgGiHU5MhUkkgoMlyfOtQjbv27cqNDVOusy4Jjou9eLFvPIfKSAgOX/68btffqkk9fvvvUuwGdRXwOl0hH8njLSjKmNrAbo3NoZ8EH5jIiNjcnLOns2Oro4w5GhztE2iMAAXZLSMw5k3d6Hqm2++qTMHCeUSfU1NA+ODmI+bxgnQ1Jxncu1ETExqQthyf9u1khCPXW7szL+Lu6/L9gMWTFlM5A1LSDue+SEfeQesPJI2FqEdVCMtSr2YCiVkMH9MC7JlbMdfoJHvvQexA/V3P3+ffjEdyXl0jem8wKmYxJSUtidhX2xFeYOtVX5RNHQecj5uwFmiq6vBWWZiaoSSkq7uwrkaeosWLVm0ZImu3pJFS5dqqWsZmgYZL+bo6enoqRiPS+NiB1IPrfaytsaoeACzbVHkvk20zfEAI2kHd4w0MTaQ77d5j9fqY2XTpobSONm5c5D09z999/nbkPPfGcG+BRP9NWNI3v8MR/HZ+xSQ5aXGpZ9LjDkRZWA0FS1LyTo3EL7CwtFx+/btjof2f3BkJLlUWn2cGuqvL9RBiZLDgQbOVtNFWUmDYioNDS2mVbYE3QRUAvVU57yho8cxri5KSC1P2GLps5PrJ95gzWyJogEsPivp7U6ufiC0yMeX7yfwtt2ScOWFMdQw7uLFi6nfnwShX5LhH0wGB7f49Tt/xYG8+/F7RJDvL0LUibHRk8aG1xBtp2PImp35ppLGF3mj6elwJBw9NEUxBqCrp7sQPf/58zkqCwzY5A1lSaRzGN3SYR97bdZCNT0V0/GY/HJUx6z3ibCF3Hc3mAAxuG9zdGBBw6u4u3v5YMDQj3/YzKFieMoocALsyLt4EYJ+6+33YS+AGcbiJwo9EBz8jMTo/fegmO+//fl3J/MuwsolxUwEGkofy3KLGgcjj0UqR++PxDytKM2eCNRezPRyX5vFmb3w9blz1akAFoQC9fjkJCVvxoaamvqYbcCkwGuvLXyNw3lTb1nEWFH+SLOjpR88C3ZXuIrcHV3ctztud1JO1ohxC/t2fUQholDLsIHRaqPjlbKc9It5eSTotyHod99/+53vfj7JBE4jIyD6d++8TUQnUf/0/cVz506flsVFGUY8luZeTruE/JLmkGldKSoblV6NMNDVVWE70JgT0eVoGwdVTk+PXa2qriy8OjY+Pf1joKHmvCWzafaFM1tl7iwNDQxQZlc8j1x3eAeZZID2EaENB2Ef+IZRxO3bAxizjQa4OHRd+MjTEyaPZdnpFy8iSCJGv6vkwcnyinL8VOAS6vnOX5iDYdKM1NRzpxJBgoNjMenpjWkJiQ8Luvsf9ZSVXH44VFZaJZ00UV1Ew1hqb7yGKTIVo6Br45WyE1eKSofLSq+UZccVX52sCTTg6KrS7Ivaa3Pn6y3953h0GZUhQwGa5ms8PflOO0WO2x2VoN1d3H0ItW+Irx/a9k/HpKYTcUXpqQDNsuNdCJo0biQvH5AryvLLy2G88cCn7zL8APsvJqZLx00OPof5aDpzrrGj/9HAg5GRCgRbl4sqCyuvIdWlGbLZs3U5S02vXZPGZSOqGXlYVTZ0pWyoqjQbAW6Uscb8ubNex0zG/EXqphPR2UVPUxGHu7LbyH12kKS3uW8PZjhtKcAuMUY7fQP8Qh2OAvTBieyidLiW75Fqksa99z4JOu8BZEyoIWuyhMwjb7/13U8/kNFLjxn7AKALzp1JGBlEnfjJM5CEeDJaVhw3FrFUg8beVHQ4BhHTP0izs4tLh4YvF2UXZmcXlg4V5RTloANiqqKhg9mX+UswaIYs+uGT8O2hqBFg6NqD4cY26KKjo7LUK2LiaezO8fMJ/ejo09HsiLH0opSGc3l/QHvnu5++L6/IywPmsoqHZQyr3yff+D6ROi81PT0lduj48aHYS9g3cJTKiaSGR+kyb/RyVdykCYcGzOZyDI9PRkuzC9OLi4srx9Dmmp4aKy3KRISSKMOM82Jdjfm6S9CEro45HzsSueXwYd+NaKCLdhND3Fz4fEdHpj69fzttiqeJtwCfEE/M6zwrLS0uvVyRknTuotLgsaDz8nPKkHZdxmT9ZfADqvgZWUICjQwyJyUxMfd+MrKZtFQUn6lLw2zAsPjiyNMr2dmTppi14ejONQBm9EJLC+OuQv3+iYZGUPTjQmyiOpt0QRb9wlRTX2/JEg3Df1XLYs52hDkcFoRgi5k3u4uVNsRvc1SWxdx9WVH7hoTsDQWnC3C+isrqMlNSXwV9Mi8npyivCE3PsqEKFvR7736qlHRRUU5GRkpiSkbKuXNp8etWoLLruM7RPQB5yoGjo6WF1dWGKnM5CxcuDkIhNTm5NA5FzSDMBKBXtMDg4Fjs2QvXr18A6kkU5fUXUW075uxplDVFmHJzFmJezR3+GsJ23749eGYciGV0SMi3waGHwp88LL0H0K0p6Sw9KKb7CyT9Q05JSdHl0tKSsof5pKJED6Wk89KL0jPO56QkZaVknbobv5yRNLutCDWFkWFUytR11d7QUzGBnAuBuXoqyFBbUxPTF4sXmERnnz17/Tqi1+SiE9eM5i1dvBgGrzIxtiU+bNW61et8XM1o/BHfguTjth2mmR1ScaH9k9gBHYzxGQyDYqrjct7FsobklLzvGdBKRSR5ghyXSysq8pWK+O7HFH6wki4oKcy42ZZyKSHt1JHwI/TDrtinQ8PV40bzdHU0VDA9JMtJvi+tuWaiqYI22BJ97aWBL6pkZ5OAOSklMz1uEjOd+mjZBE7E1CY9SjgaHuxgscLd10yMuMPVyRm6yHZsKeCDpH0CQnxDQlESG6gAdYsKGhPTU8l6/GGOyysQYOflleXPmLyPP2VcIkDnl5XkE0UUWReLTiUMDJYPomw0SPthno6WPi5+cXCpvu58fb2gSZi6Ktm1H404uprqOghF0DyPPnu9Pun69espSQ0VpdJpE63F+vqaRteqEmsTz9/tSIs8Fm7hSlHHDsxuOm7jsx1bhKuoQNIXUxz+9ts9ew+lAXVqUUlByjkKl95h7PRnf2EcIiCXl9Mv61wINBMyXWROAUxyWXl6Xnlq3A+pqQmp5HLKytLRGgcSdf1F+jBkJyqLq4orKRSZq6LO0dVAG1p6to4Qn6FssiK9eBydBIh6AfxUbtLZlMyE5icthyxCzFx8LK22uTi7bGNzRCG+XoFPFjzksCTk21CH+MGHBVn5F7PSEi6y8dK7jBP5ByKPcuVCMgNP+dmnH3/GREzlyF6K8ssuF1WUozKCWsP3VBtJzcPwgiwuu7L6RY2hBoBoBk7HVRZWVcL86S18bTZHdx76/VFnL4AcdUlJt+uSc9LLSiunjbXoucYvHhdnx8gSTyedwbS7z5qdvvxtlnxLbHUjRTyEMi/MnZ+fu98+iV9oiMXRwTO1WWn5aedS4V0omkaewor055MEGyHTz5TMfPbppxRGETsul6Wnw6zk51EwxSzURr6HqOOuTryYro4whvCWaBlEjRcPDxdORizV051Ng8HLIqaiE88SNSDTWBm6Z0XDhROBWosx3rIsMKpyfOqxLLH2FNph7h95+qLYJPZBEsDQw8lf4i4KCAkJwIyI+DDtUjp1KqE5LeHcxVQKTZng41MYECaTpVoNlRMoov70S6YsezIvvQx+vPxi3sj3P/33V4i3Ker+6r8h7R9+/NdBU2NDLch5CUbLJqsrh4dPTBvPW6KDOXxdg6BJqayu9tfr139JSiqVjY1Ji0uLKseOL9NepKu/WHOZkbFpxFhc7Jkbkato9wv2dpPBOMR2t7AxXoi4wz9g375d3gHi4ISW+Pjm1IR8EjWbuLz7KQiCTPYfX1OFCZDfBuYv3/2MtR2XL8La5OWdI5vy+VszCzHJ9z/8YLSUWvz6ujqLlmiYvDhRPUyk1dJVI0GbTEd1nj37y3Vw+o4c6blpTSHmLK7+aKi1SFdPXx8Jg8oy07HYU7/Er7byXosZaz4zpMJszuELvf33+QYA9OFvJZJ9wjXHnsQyaoR0K6/8JJPWEmomdXkHiyC/9+WXn7FJ4vfl5/IvI8fJP51PHodqI58hMXuHAR1lgBLSIl3UqnX0MQYSN0omewF2EDCgr0mTYaDr6q7XJUpfHFxmeCK7bGi4chwzW7pony5ZoqfPMZ6Iib8Rv26Nv9mHPEs++gIiJ2Zzjkiwx++wv78/oPtvWr/JeUV4eeq5fMJ8MY8J9D4ns0e5OFuneZspgHz55XssOX7Iy8xCupB/KauCNd4wKu+y0d/3P0QsQ41gLnYK6OouQj34BBp8L0zn6eu8qQM1NJRWZidh43NtXa5sKgh9koiayuGq7EkT9cU683XefFNNRXe28XjMqTPx69Z6M7uGsNHSmdlwdkjk5eftDdC7JJKN+BYdR8cVJ09CyMB8Mb+M4rnv3nqHcsJPyTV+9t5nn6GIgAsqIZCNHoGpKSrKK3jQn0oKgOdhvfvZ2/9gQc9Xe/11yFVHQ3tpxFTccFXhC5i/hQvnvqaqNw/1oLpfk842XYieDlqmuXgBzPhwFYqw2GKgM3/hG2o6Ohyjsdgzv0SuWruea2m2Dd+P4Obsvo5AB+w7fPhwgHNAABAHODr+93//11ek+Xn5AF1RcZEJ6KiI8N6nX37KVGo+/ozJxP9KmE+WA3RBXlFWZvtDxhUhiPr073//+EtyOpE//HPpfB0kWcgO9SDIibjLM6Bnq6jpzTK8VhOddFaRKJ0OXIrZFu3A8ROVVcUEGsn663ORUWIwMfbUjcjVG7CVyswSgYiIz1RNDwXQ2kTJsyNBRiWeBJh6Mf9ySlkFcBPqz99iygYwfl9+TOIm0qJzBjnnFZX03rpYVnChN+/kd/CS7wEy1pcUYv3rx38u1UAmQimtziI4v+Kh4rgXJqrgNEcdGx8wkzr9uFgqhZzVtTBkc3C8cHg4DpsO0PKduxBzT7qoJcTEN0euwq4jM0tnSzcefzsV1f/7T+trqo3+lbFj5ZfL8piYn3zJd+iFvD1Tf3yfgfz514zZzqvILym7fDE/5QGbMYD8DOj3yYD/+M8F2nMxGImURWfRgqApdBVOvDDVAKexh2f+kiUcA5OI6msvApeqa8zX0F52fKy48vEJGseeqwbU8/UW6xpPQRGPrTTbwIOksdnXxWUHQP/X5/94dYEIf0FNlBLC/IuY66iouNRcPgJzTbDf+Qu7/kqQ4da/B2b6Byblk+kgRhOlX4L+IcqQo64+l1rlby7SNp0+AdDTQYv1YKaxkUpXZ4kqZ7GRibGWug5n7iIMLldWX62snDRSXzJfR01vCUacVEwmYhOaj60SruXy0ViReAkDBAD9+TtKKG+zi0wDeb+fyssvVzwszW9u7n/ACBuw//E5Y/HeQVmdhYw0koF8kQlH4PEZLfwDdOyJKLRI1TmqOvPnYwR8+kTZY+kLZF662N+FqXZ0/XXmIp/RmK/G0VmkYnItrnj4RPWPBvN035yvNU9jgYFRoLQw4UzL0eWStVZCMzP6dkU3MTj9OQzDZ3+cd7aWy+beo+UVKH52dHSk3Wgm2OQO2YX+xcmLzfkVeeXkCHt6SF1BDgj6738n0J8CNBPM/vBjzb9QbVymoYfgKGii+Grl1I9GWlrz5qlwVFWZesHshQtpW6CKjgYsnqyyOO5aBOI/NY3FVBipwQjZuQRqSq/lgh6Wu5yxEwOSfocxUh//aSmrHCMjeWUVPf13LzU3J6SlpVIw9BMtBEQXy+8OdKTlF/Rcau7ouXP24YgyHiQhk6RRq6TjhiP/4Yer45MRBnrqBv+cirsSNx1lqII5t3lzaUfdbNTBZjOT16+r63FMJqWFhXG0+UdHbS4sywsMj12+XI6QInTlauw8t964cZebm8CHBQ3BEGzUvpTgEQj9lUENZax4cKk5Py2tuQWoqcVF5YLygQcdTW1tBZfabje03Oh/dLqCqWG/T4KmBdSffomwkCpSwB0djX10hsfHpZXghoGGPja0zlPH9r+5sxGevsaOt9N+jMcyWaG0ssYQs7a6yHGiKkvLUBoafBa52nY1j7cas9H0RW/UCSDQf58R9bsfM8DJZcPugSHQxPz8fHia5kvnkLI23u6429LR+EtTbeP12sbGWwVZDY03brQMlLOY3/1UiRn/vkQwC+YDN1BPmBj9WB1dLJ2EbdPHrIv669iziLqdijrmrlVVOXMXcpYeHJeiSxA9Gag3V22W+rLj1TIM0D5/PpIQGUpyXv2hFe2X53J3kqT/woL+lLzGS9zvMu6O6mAXL126lA+jfa4xLe1SSmNm1qXGxqy2xsaG2xB/Y21j092WcrZX8OXHLDkYRfz0y8/AsX+wGht9JSq6UlocPRW4VEXvTVRKGSYvVMN+mTlzVF9TQwnYIGhcWhSLqvq/DDnYmcQxviZLl408RTfswDrMBa3ahFFuDHNjF4m1BSPpT//+B50/ffdj5gg+Y0Ken2k051xa88W8LCBMy2prb83IupTW1tfWdqn3RnNzy42mNLIb37Hh9adKMbPYUYJ/m432fpCOFmIj/LSptvpcjIYDNDy07iIq8C6incQcTaOo8ejs5HRZFAo2erPnztMKGouRjZw7YGHh4H7YX7Jx/XpzM3y3hRm2DFgCNGNbX2ogCxw/X37GNlVQormY0JB1rq22tqkts7WzU96myMpSKG7UZjU2NqedakZERV34v3zJUmNmkQn59LMvGcf5U/m5uHTZCQRCqqh9cFRmz1VH12KJlso8moZS52gZBV6rxqS4LFta889loIous5Ux8UH4imB3zKX4b/Lft/5D2/WWG7Fh3owF/T5ioM8++/hLXNAvXf/0M4qI8IGE+uLFc2lZmXWZjW1tCnludxuzGnGrsXag+Yfvla2vdz99dX355ZeIVHC+3v8rSgw/VChiT1wz4YCszBYN9Gn1MCeC8RyMFhmZHKwZj0bWkpwdXQNntJAze65e4ER04un8QxbBlh5cQMa3gOL7oMxs14MhjhZfcD7/6x/e+cv3/7yYmOjnn344ldaYkqFQAOsthRwXfbfAj6y+hrR8Ni7561/xWizmQrmU9+AdMAcxlH0VOwL1VKBzzFLVW6ZtGPVicpK+gGBqIk4qk0mTC6OuAbPeLMA2qJHKYmMxVOazEwkVs+w34KtLNlmaCdeRpKkL+3IhwHhnxjlSyP/WW//nq3+dLD93JuV8RjeQNink15vS2kDnGx0td9Munvzuq/9DT3ubXvSXlxdvK/093CeCr/JR2VQlEnAlYs7raqqQs3QquriyuroS8y+FoAZ0cBxNjiVvoki9EFFsdHLsjWNbVuE7WSy3WVpy8V0Ka/BlVZhWXfHFF5yvvvrH/7I+/+qr//rgSHl+WpZc3gtJN91ua2po7Gu71dMIW9c88q+v/uurzz//X17/NbLh0cppRoS0PYPZ9/eGvoZB1HTx2OOq4eHiqlJZNrVDKyf/icaM2mx2U2BlpfTsqZajYeH/tpi5Wo6yjfL/WuQByy+ey+pGy7itv6+jsQ1epa+tD6AxQ3rxZfb9/36Dk6NXX0QYquircmYrRT13kYrB8akTj6uKrw4XP66qgqCllVNRJtrquvAzMN/YSGU8herBLy0D9A1Jyq+rGqSFb0BJvcr518n/fZETzLt8T15WADa31QJ0B6OJvb0k6nK2pPC/rCvjV18cNNBYNIfZi8b0L/TmGkRMnbh69So2YsRhK0ZlZc1klIkBB/mCGu3NxGFpzAscj75bi6ksON+7dx8O3AUhExJ+SaDvNSjmRF8pL28p/2M9ePCAgZKHUkvzSPnF5ua0Sw/6Mtt6FGQ3mhrkTQxmRWPzjbt3W5qbU5uby/FM5iWp5Onz/nivkfIrT6/+iHBZG/vKX5816zVVNRSpddUxh4NhM9qCgYXvCokKAmSGGrNnqWBj0iy12fMMo2Wnmxpv3Gnqf9DX96i//27H3eYbv6Rhna7kRA2lDbQ0p93oaGzs6clqrL3z6/Wsxvw8hBsdl85dupXUmNaUlQKroVBkAGtHbzcYAjG3NUIAjTcQAt5obGzKBFkaGzLTGi/BODamIZ5N6+gpe1g2NHq5+kXgAmCeM4eabWqqsxYuUVkWMSmNqxk3MWIGazB2a6ClrrJQ5w18mQLMIYQ9V1VPa0HEcEzD3campv5Hj7r70MGhT/olLaHxRmwlRzp8aaAFD97uu4Xz3lR7p76+r6evrOD27ba2/KLS/u47vd33bkEP5XJIu6+bbEhbt7ytr6/jRsfdxv6mjiYQpqm2qalN3lbQi+8Tw09aWkNP31DP8OiVqyRnlDDmzJnFNhKX0Aae6GzpuPE8TXZrK3wMigyoXoPROrDS+BoIbBo0GZN1/PLLjRu3Hvb09j98CNj9zZcamtPSGhOLOdL7zS0t/XIiqzwTeOTy7us3ib5yRV+BQt4tb5fX3yHE0L9bzQwzsjoas5oaavsaarN6brVltfU0dGTIu9sammobsrLy85sasprSbmQVPOwZRkYYuGDxImbHJS1VnSXgxlRUtnQShQTlWqS/SE9nIUFetowzDxuTXtfV1zYZL47FmEtalkIOWD23muT9t+Ab0s4VNILT0qG0loH+tsyG3oYMOfxz9z1FO/xIQ59cwRxCa2tu3U1Fr6ItK6vtFkKltj5FFpA2NdS1tddlFSgUmQpFQ4O8S97XeLu9ATFJQQPFU5f6UrJGaU5IW3vJDOT5czT0EepPR8tiakwX6+lhAAGlgvmLFuErTjQwzWocgdlEqKmunrrpC2kyJiRrG2szMzMhl4bb9xSMI87KSiNJD3f19z3q64FM6UfehRNPRk25gLqTETMjY7og3P2IQJQ/GUScVnlrLo7qfO6lLKwUKEFbSkGF7OqkiZY2duTOn/MmcGtozF+stQwj1dkxj48bzNNQnY8Zyfk6QK6vrbHMyPT4+AnptQgjzXkaWqaTsoLaX84kZd6ubSAydt/vlvf2dePzezuaZcTpe/13HvW1KfBQN0AQcgLXS9dw5RYLlYWb1cYeT68SMZ4C0BRFZWYALWSMp1w8V9SbfPZOr6ymxlgd3Jij9ubCNyBQDF0vXhb0Av0LbO6LMtEE5tkLZ+li24O+gUnU5GQ1fSlSZXWQkVFQTVxSE76Mr1bRk5SpyJTL2+/cqW8HvLZb93or4gg0NBOguzoV9wG3qxt2opekDUoArgLXXoq96XYHvGFDU1NmBhADM9gkb+0C7dsUXW1tUImsS1mK/IKi/kcXHsWM/wt7g5foQAUXLlSZg0EJwjwtHS5KbE+WVeNbQnTwgDqGJ/QXB74YQ0NRlpsYC2deWTkRndN0BvNX9bWZtRkXcru673c13KyTd99W9Pb3VKRXMvR49Ki/T3GfyCFnxcwsBquio6Pt5WpqIiMN0KyYQZvMVnlnKyv4PtxJugJqZBWklMSMkxvEOMeiNzlvvKE6f77W0gWQ84nsoXt3kq7fj5o0wW54VXVdDQyPG12LwyTiUM7ZppvnS6Nl0pj75zNpWqu2rra2vTMnN6MT8uxmVm//AwL9mCTdjo+EjOlMK9peoTT0trHt1dVH8Wlbb2ubolOuXN2MqcEPmNQlz7wEcndkYhrMgKOvQV+o8SbM8xx0u7H77IV0+H7dzet3LlzIxiAMPOBsaN1SFRPMMifnlKRktKXU5uQknn90NqOW5JzRXl9bX0+K1v7br73dnfe7+zqa+s5XAfR9bBLqAad7+9Kgd729fX2kilks9L4/KD2zwBqF/FZuZ8YMauXRZOH5dAC1WZn9OcWVhhx9TQMTUxODOWqzZmNocOnSoBey0vv93f2Zivbc5EqpAb6YZzYK0YuXBqEyOXS/B0eOKa3TbQUXLmTIIeT6jJv1GbVJdQ0NCnk7WNjKCLojWQl65KEiQ97W2NzYmzUjT4KepQyg/2PhTjkkTbC7WdC9zMv6uvCShqyHj2RjgZqLyY3UTP9zGfIVdX3URF8U01nuv9/W1iWXw7twMK48T0ND3SB6rOghKNqdVZCVCfMm78zNyMglGdfX3wP4BtBR3qmkR0dHKYEegqT7W1sVvbegZX1ISfpmrF4fK9c+pe3Aam5uVuLOJMyK7m4CrrhFAs+ECVdk0Uv7u2UTxvP0qQwQjYEbRBUgAexG1aOMjNs9pV1due3npVcPGiwFZQwMDEwmiod7iLO5JVlZ8qbaS+11KXJ5bUZuYR1xoxYGlTmht/r6Sh/2PUyvZiQ98Oj+ffLPcnlW24NLL+nL2o0CCjZwnRKstlu3bjG5FliT0ZvZdZ+1kGRouvt7yWi39ZS2pWQ+Amh1bCmqOZYejTRLd4mWNuxGVen9O/3y+zhFmRnyHNnYcWZYGdtXK5Np9rCr/3bBpb4MRW93T05rbgbw5tbVZ8Co1td3tnbDf8Cqldzr72fp0T/wqFPRrbgERSTz3ZbFSPelMjZ3MLca/zAjtzr6+jLJzP3WyoAmCwiid3fjzntFbVld3ckT2MMFBYs+Fo0pwyV6mhi2LR3qbO3vvf/ofob8dneK/H722MTjsbGrVyeuZHfJC+X3Sm5TDgdd7m4rgEf7tb1bXl9LIgZoxqrJM3GWuu8xoIeGKoY6M9ouZYHDJOtLZM665BTMdXfRYbBEaWxuUJDVq8ddjB3s7ZXn4nGy/fRqiLm/rw1t26yGrgcYW9JcqofRjvHpwMV6SzRNp6Wl3fX3u7rqf7tfeq/u15sZ3Zkl6cwkMzZ1D5HbbZPnlpQW9Pc1Nsnb2yGLzq5uCKSztb2+rlue2XgToDPk9++XlhUSPUr6Hz7C4THoentvdXff6u3GARfgDf5DA5th1qCFHTfYPECBxLEXxILFaestKAHBCjKJ5I9yqisNtZbCemA/DOpgJtOF2ReSauvq2rtbu0rvyW+298rrcktycwsyewrKygpKyHIoMOmZexvRY1d7LW52MVGFvPN+Kxh9rySnp6/iHnhfUppdyYl+nDPQ108nmdE/XO3GLxDk9N3+N9CNtwg0MaHxUgc9uRfHBtC3+x4w/C9gnHkmWHKnXzpxcAF2yMxTp3Kj6WRcYsYFNDlr27t675X0tHfJe7q7ukrvd8HJKXoq8st68Ka9/X0lCMD6+hQNBLqb0XTFb52drXLFvZKStv6KHsSn3eTGox7f6+vrb+rqJqPVp4A6XoJjk5fkZHTlyuX/g727zYq8kd61r5fEgVgcPGxqaOunkDoPgV7to/sxU4EGmguoLr4sEFW6lBTycJd6uhSKOnlJSUmpopNd8vaysgZG06FNlytut/e2XWpqIlvaTbl0V3cGJE2f2NHXRTSQP5RWco4/7ult70VU30xSJAsib1d0/Xozt7WzlPFzfzbPM4blAX6RgPXK+3qI4XSeCso6FK0dAJ3VkQJzVDx13MTQwMDQBHnK+YzkjAxoOkXHdJgl8tzOLvlvXQD9G+ue5N1Zl5rbcuGS29pYr0Xk6EWArKBQU9Fc1kPBsrz30sO4E5yIsdKH/Y/wukbWPCjofVvv3My80NnZ3vYStELpC2d8JClnLxNvtCn6e3pII9rK+nvlHQVFiqxLAw1JuaVx2F93Irpmqlqa3H0+MzPlUltBVu9v5Ni6MPwNPfsN2gYNpGAduNouNfY1KFoBurP1PMKwLiVo+ii5ArkgBfLyjBKiR1BNcc+jR7WZigJGhGSl4ZG6c+UprZ33+mdAv+oXu2eut/6GQ8dD+WVFFKX09XV3KW5dKuorQDj46Oy9IczbjQ1XypLvn03KKUBEAnenYOJzRQmZhZvXyZw1dIGNfZSEwmp1wB3ifXOL5DgJrJkjr9zH2jA8D6CL4qI5gZWVpf398izGa7CaV59bIs/IzckpKSopYeMhFjTjIElj6T2Yj0fE3UcKSJRsYgsiinswULW1XV2wxP2lxcm5vfXoyIKWjW230mDau7suIDLsBkPkN+Xy63DWJJasS0raMRwguEQauk6Kpgw9C3ra5DdziqqPcwKPj+V0X+/Pau6gEKmvo6+3vb60pDXlfFFhEUC3y+W3Xkq6j6KG3qy+fuh2K8xobzecVNut3ttQ/LaGxsbbTAwI3bmtIKvWnZt7L7crs6FdTl4IXrSxD0aj8zeoSxc5UwRADfX19b1t4IeCta/wqgzvuxhHJ1dkdfUSdXoVBfltfRU9fbd7SmRjBzmYTii8038b2tQDVM3NOK66kpKb1zNzCotLSyg1aXsFtJzycLoKFeruZw4jCzkODAgdMHxPFpPOAFztzV5552/dCopyoE2dpKqIX+S/XegsKYGS3UcO1aUouFmPlKSLSTaUJ/LlUrQpDQE+s6fsYkFbxcO2jh58Eyz9cYPqqi4EWIyrZl6pkOfkyDNaLxQVlZIykC6/zAjpp49yMDJWzAF0d5Erp1ztVhtLPUV3e0lJZ31da319yf37lFv8VpebgWSpD9samhTYqQzsuXhv6KK8vv03hoC3GKPXxAqnpwzvREGSEhITQzT23erpVfTIrh435QSaRj1OfkQ5L5JtPNjTey8lN+eCPLc1p6gotz4jQ44fFi7yhF4FThxKNfDgnUwy2QeV6Vbck2eALZSr9ebmkkm715nR2n69/l43RWKKVjquDEX3JUVD0+3ert6+S6COHDFC173udsScHbdguxphnJoUCMlQk+jBc+gM9eKj+kCeno4HBYQ/K6sgvfqgKecL06DqwkdkyRvSmlHZuKVorSvJrUvJuEkOpi6DkfXLNJb9RdDVLWfiRQVVceBau2csqxzWXS4vzbkpb6ewsg0cYDJfOmEKRqOIrD3dlF8rMnJL2IAc6gQr/YqJgluBG4AhzehWMOXatrKCNgX8WvpVaeAH+NMoEHXJzQz5TdRr2m43Nd+i0BbFl9xX6cVcZuDDKWiWt84kLTP/E0fx2074umfuIz/MMBoeMLeuDnfl1tahjoIAv+iPl8rbS5TlQcZ4ML6gj4iG9AP2BW/XChLczC4qKyjLL6jIfhxhasmxDzI9+FjWWfdbO6L/Ww04olwglmc1pNyU1ysFmCFXImllEkkQ/rff4BagZ91sXaRdXocqVMa9EnldXSbuq0NZ6mYu81IIoC43t4sqAIjnrwP0b/J7uS99HnmQ3ibKmHuUXuwS4WbOCHPcXagGIT9DANiQX5afXglB+3M2WgaaHn9c2NmZC8bgySjpAiSmApNS5PV1SoG+FAurcmDq/U76x7xrJ3MvyJABJtTW0Wm4Wa8EzTwbv/fa2xGU3buDO7tIN9nciX3Lvj4CXVYGxKy1biV3nUUPU35FZhu61N3b2P/wcnbNQVNXa461/RcwIIUXerIKGjJBHCgNiiQklJvd8rrrDAe6MzJmuEBq1QV1hPW439kqV56K7jv19Gh9ewY9rSSHkqT2rm4lNPololBaydxmXpahrGmV9nQwgi5jI182syNj18V8XHsXQupueVdJQVr/o7jqqMAv/G3wJ6zsAslWF8ESnssvQEyfgc7bzev17WQHwPWZsyhnFKr1/n24N6BuxdG9PAHKZ7XXsU+ms19/p1WpuN1KDe2SX7jJpsN/vGO7oq2EXDj5O8bwsX0zCpFQOIJUKDgF+vaGkp60nNLiysBAfxvlHwuDLsZVYHqqIldO+UFnJ4Sdm9vJ4lHm3Djqzk42vIU+y9mzy+S1r4Kvm7mZUseYGBIxI9JWJpzr7lQeh3LVMyFZl0JZAyD/0tiMUiy9CY6wlYmZsLKyeh/m3C8eO2i6hfljYfhTnyBIVHXcw7J0aFluQxOsxHXswELM1P5SYZiPxs1MJu9m6NY1Y1/aYZHrSLwZSOcoH2VUGcfM0ApUrsstonJb628Z7Ou7Z05N7nWAboDx6Glrut73SumzMf9yV0lRuzwzFzzpRtp7u62/CN9SZQpyKP8A3oZAU8RN2UVF51DBa4eJbb3ZzkhyRsjyDOXnUNaWS0akszNDwRKTfApCn4xaxtagwlJ/kzmUrtaXJMi5V3KPjIySUC8x37l5E+EZ7DSiAHg8xuhRMtLYjJgTh9SZ21oLG4aMZqggZSSu8rhpoL/1K39qEKirZQ/TGrMaKXz7Td7Vdac944/zrgROsAFawUBXBgq9bTeZ59XfvHmBnpULYf9BWuZayb1SJkKStyuVT/m+9fUQJAO6SZk99zH13MbmXiYbAT2u38xs6GjKfFhREVcTZRooeeXvI26wAuoTKD/cympSZFz/rTPr/v16qCPDyJeag1ihC0aznQwQ6K2UvOISVd1A7rrriEGx6olUdRns6+7RuWjvLu38DUWK7jt3GDnT4f+Kx9kKgZLQWUypFuleH9QRGtqJClr9r71ZTR0NF/pGLp6oOR4YuM3+1T/qaAfHGCitzk5p67ndgLhD0doNCdQr/Rpj8QALxUucBDjmDKU9YiRL5hzOVt5+s7YepZhM2L+bNxm+97NeEs/EeUMmK2eqiYyYb16HFuBmbftvbSjQUFjc1HEX1IBBBkM67pWU3kOuUMf6cHw7E2F2srP+8x8qhY/BBu7sor6GrJsX6m5mZBCbkDZ35bYqvbLiZmdnZm4nMtKuGTvYStgybt5UoFIBNwjQv7WiWFiPm11y+Yz7YE04Qun2+nZlVNCN8y6/R/Xn+s6225kK2LmODrACATs5lN4eRcn931pzcuUZWW2ZfQXZlTURpoE7/qc/CWsaGFHzuDSnv6M3IyWTDEIbnNd92LiMjJu/1vX2MNhz5SWlpbk3Zww3qi7I7tpqU27WJ/1a29CHWueFOvm9e+ASmVcUYO4R0Nz2noq+7l/vd+JGa9al7vr62usNqDEWNNWiqtuWVdvUSBmQnNpn3R13unJ6b3eiTtp7qbehp+R8yWOEdoF8nvX/8Md3g0xND0ofF5f2ZN3uH7hTf6e2EYkFzjVbUO+obaq9cLuXSQgYw5WluJCZm3uhS8FUTerv3GlHxMrUK2A67jNRFvJ/xgu2AmtXd/2ddqDu6JCTByWhNzSBWp0N9fKG2gY84XaTnIlIcYK6evsRxpy/Xd99r7Cwqvp4oOkHErv/+c8cf0PCrqypKslpf9RwZ/AuEriG6/VoEzYoFI0dTQ0p1C1sVNQBtILaABdS6s7X1d3Bav/1V8BoU9xsu93d3l5HJrlBcVtRd7Ous45KirW18pt36n+t62pt6uigp9xBPaau4YYi8yZFV7VN5PpudzBOHklEN1Kp7ke9jx4loz1THQVpfmH///yD0tsCCbb08eOq7JwUzLy2w1nU1zZcR53letP11txfKbS5c/PX6/UNTdcbaoECm2qu37l+55fr15tqr3cgimj/DTfR1+nuv9PQ9OuvtyHf3o7+O3c6cOevdxruNHWgml9/p6G+oaH++o2mNkV97Z3rDU2oVtzu6ACbu9GYwF9t6n90v7SUhFx9HJADd9hb/+9/uts0MOi4tPrxcFFRoYz9Io/k5OREWnSZksTcRZdYmOg/Sz9nmUuU8c+eLTx//nwSttqipISX0VeBpJzHK1PO016nsylna9FNwcvx+gv0iqREepeUlOR0PCU56Xxyckby+Xu5FzCyfnWsWopvfzIN3Cr5E+b/+Y+k43lBEcfRHquuhtAx3FD1eLiKXcP4oi5MadB9w0P0wBAW3fF4iJ7FPEzPqFI+iVnMFTz4GP+q6OKx8m1fXfiKCvaj6A0e01dFRkXQl9UFfmH/Z8j/ARqw/XnfEGxT+gPvES/XcVrs5f/noidHRPzbO7zy2B/vNvPmrz6b+cZXAvGN7b9D5vH+LzPI9Pt+RLcvAAAAAElFTkSuQmCC"),
    'traktor': base64.b64decode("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"),
    'transporter': base64.b64decode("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"),
    'anhaenger': base64.b64decode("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"),
    'ernte': base64.b64decode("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"),
    'bagger': base64.b64decode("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"),
    'radlader': base64.b64decode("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"),
    'auto': base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAMAAABlApw1AAADAFBMVEUhLDAAAABZllhiemQeKS0kNTJngWlNiE4rRzd3fncxVjo8a0JRZlZIdks3Yj45SUNGWE1VqlVkfGZjfGVjfGVjfGU+cUNkfWY/fz9VVVVedWFkfWYA/wBqhmr///9ZfW8/f39aeFpmZmZ/fwBkg2xmgGhngGhmmWYfMC5eoFwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADANIVwAAABAHRSTlP/AP/8///+//8J/////////wNRjs+t/zAEA/9rARUBDwQQBQIhfY0F//8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAskML7AAADUdJREFUeNrdXWmDnKoSxRFacWl7sbfpJcl9SW7u//+Dj00FpRTUmdHwIZmZtqEOdaooikUUzFTolT7kD/RyuB9Pp7IM61KWp9PxfrhQKh55sIfnahfNUcnjdpWyX5jkXO7NZhO2ivxTyXBcpPDX22MZAF7XG//vcjiWVsktOMrj4cK/c7u+vhrAY8+lf3LhTdlbSLofMhBPjmH/+EIAdM//OZxCTTz203ueZbtdURQxESVmP+52WZa/i49rFOHpwNm0p18EoCM9+59JXhCCsLUgQgqGo0HRYPh8AC/e5uVYS78J37NdLEVHYJEw4l32XoFg3z9ye9i/PhUA5w69lw0huPD9spsoOIiGdOWdjmYSGin+81fV+ZswK4ij7AYKUmSqB1hNv54jIfgDeDCf//N3OEV6G4bw9082Njw+HsBeUl9qP98B0gvvA/5qYNjlFZO4Mew/GADz+s9a/KxAXentksIfshqKrIbwFE18GIDXLfjnLsXfhLzz2/K5cYd0MJBdVev9n+D2+igATL2HEhZ/QtEglAc/HrkDYJEkPSnP1xafjJGadCDIcqIBpfMDYL5HsSfMTPHJ+J4nJoRMmcJdNDcvgD3rfqnjLJ5L/C6EOJNtMCXsZwXANHqQ3f/OPA/6sMI80rtUwkE0OheAa/DjWLMHfWipeXT84UYj5CT/pVTdjz9Yfs4jpYTy4oRgGMCLMvp8TvebSmA0oq/pABgTFX2KTxFfQCgUjRwMAQ3GDt+E99l8UvfXShCNnr4NRhZoiP5U0H+zQ58oP3dHO9FsSYcMAQ3wR5lv8aniNzTipkzHA2DyS3OKP11+hiCWbQ8gQL38ke4nJ18gPzeEXDmj6zgAlfvMvkb+xp8e+nSAhvp/k6Evkp+bsoyN+nSABuX/MvEFhEEEEIDv0n43uy+VnyEQ7pRZ8nc/ALeFyK8huPkAYHOi8uv5o7OIjWjUHcCDyvF3CfJzBHJMpg9nAPtAxD8ZWkgRCE72SRqyEkjEnznBy5BfjmgsNqVuAPbBQdjNUuTnCIRHOdh0gMAAKF6M/HVcZAuLugBuT+GAigXJz2NT4Yqet2EA0gAWMABYhgObGSC7AWRocSWzm0ELAH3QcFkGbBpyyATsBSBHgIUZgGYG3dEAWQm0QPmrEblNIgMAfX0T+SuCFlmIyHh9e1EQgAohCrxMAGKe3yYRMgkULpZANYlCk0Q6APpvKQi0XACCROW/1A5gH9yX6oFMT3TXVYDaFpyhRZesbcdIU4AIomO8ZPlFVMciin0XAA2ey7Zg3Y6fTUyEWgogSwdAWipAhgIWF4RCWYpGBWhdCuiqQAH4X0DXoYBKBZSJrAP4LsaAFSigUsG9StXVNiB2EKxAfq4CMTEwKERlGE3WAYDIsJpqAF4Bz8Rlq5BfjgWbMng1AFQqt1gLgEJL96LGh+ZoNSVvPCmqTXizw2uRv/KkFYDrmkxYN+OrAnATM0llwmTZspPGjE/CCBiAR/Bj5lwidigzZBp/MNE5AMkgNZOcrgC2tTLZDpakd3vmkArE3FJyCLUYNEMuP4reHEoU5RPmTg2HuA0852MQTpykV2VLpnHoKWxAJVNmYRBO3rzKmYzmUJVgQSqfPguDfOV/e0vxFA7xbDujEF9RnWcUI5EvgLcETxjL2NprgNSK0hzJCJx6y/8WkSmLTmzNCX1XTnSOlIfhZJoC/WUSiZQj/Y7mMwGdQFtSlz9xpMjS/E3zVaNVoIwAPYKZTEC3YJ3ZuAagjxYNgpxMMILggeRkMp7uRDWZWGf3AyA63bztmDRGwL3QZZ41MZICrKgAtNxEPpFEciS4MAA8HZHNSyDkAEBT2Eg7zkRyAs1kwzCpAQCQyfhaMeKRnLLhKSagEShGLgB0yL4kIpUVs3gOfSvr6TyZZQhIkRsANF4FpJ7al98QncOGSQ4qAAZARtuxFs9RdJlhWazXKYIA9G+NGAzkgtkF8Vg6n8+Cu30JAtANp+W5nJMr4QHdpzshPYjrsrkHAJkUUQg3dEeNFx1tw5o1nm38AgGMdqWk8aOo8aIfQqBeAMZX4zHR0OaETuHEYUDvxi32A6B/18eO64EgPKGyntCPBBAPELkPACLnUSQi9cS+ROHEcQznAyL0Ahhpx81IFqKJeXWdBHYJ+gHgrUYiPCLLjiZOiPVpmJ0D/QAcKuifFqNpkYQ+BABRsW1CA9nxH/8ZwUQAhgXbC7bMiY3P05EqmAOAbsFReraWNJcAohz6XKvDh8zOAMRFFlb6+mfihgobDIhWf/81IU4A+CUcSbI9p9YSvc2OQKv9nCRJDMvmBADH2/mF9EME2oUGAGSe7qW/rEBJeM2NQgPZmGTnRygBDw1kUCixDPktsx09lICDOSNZ+6WlE6PowRwcTmuT7ok+paeiaPgRHob0hNPwhGa6ApJqTRVcOWPTmKFHwChFTWjAKeV0C67HVQwu3eRypMIgX3NeOpMdfUoJTurxdAZFiSpwVfmWEwh8JJHXpCUEntSDaRUHE+gst4xC2VOFog7uS6uAia2BFbvoHFfXyI0eraM0rkqSR56LmFViC0wt9gKImPBVoCVuXhvBt7O81a26qspWRzoYy1E4udsDIEraiLE3hDxGnTo6hhCxdsSlbgRO7oLpdRhAWouvxbuY+OwyiGqRsFlHuynBrzQicHodXOCAAEQJbiJtXioBsLsSKgfLvhmbdXR6Qdi4NWFWLXBAS0wAANU2u8wokdOBiHlBpRLXsVudk2Udnp6rOtS1SziOXJfDqyUmaJHPDqCSPzEmM1XQ7oZAiYNNyqcxjMACoFnkg5ZZ7QBUK51RWjUfR678wV2wKYF2jJgAzGVWcKGbwI6ZpKBYDrNk+aANag7VYdNAtdANbjUgoCoBosjWU6cdNnaqq17otmwDUG01ADd72ACIsBaf+7p2aMuNlAWimvrUAYC22QPYbmORRNQD97H8OHFQwJ+892OSDwJottuAG54sAOKWgDyK1N1ROqyCNsioVYcgUSe2tgCoNzyBW84AJjZRdq4mI2RrrLKQ80DmSq96qy65bfq89QAIoNlyBm366wLgbq7pPOH0MDYmzykemkrzAaNJ1ojhQ9TRBBFCBQkMoLPpD9p22QUgqk71BXmWtIt1BBEZ4JCpRL4ixRN/RsVbSyd0NKBvu4Q2vnaNNdali6vhgGuiZgDv0j4AgiCVC8rrb261miPS9VKdsNrY+AptPbZZUu2/uQLS/6q/1z0mAOT9AGp+JJz7/6nMT50pFmbcAhD3bj2GNn+384qR3jhrJdaYXHVfivvzkalWLwdec13rhLijxc7ip7n5G9x+T7Y5DEBrnOfEczcrTjUT4PWlWvKt6vW2FvMt6d9+Dx+AwMY+dH0UMHqPeU8dAAMOltgE0HR0TgwaanUkNrnMAxA9R1DaO/6tGkiRQaG+8wO6d+AaOGs01DWg1zF8BMXjEJBhA1HXHly2v+lajN+6HeKwzNQ+BORxDEtzgVXrzI/Wdpt4AOAPV9pIGtoPr5N1j2F5HISrQ9GYrZux2TbPUGg+PPbZ38U5JDIRaaztJB1esO8ehPM4ilh3XyQejsUaVu0z3Nba65FY+Cwi6mjSp1s84iiix2HQuiE1BTMmh27rvI35nzl8jI0JzjCDLIdBPY7jahFGGrd2crvumGkQR4moI96674K1H8f1OBCtD5LR+RyN2OtgBJu5Sq04W4D1QLTHkXR4yuW+hRie1cV43JF0r0sB7LHOfz67ZaCAb9CCwUsBfG4FsEdrfls/7Qgc5IeuZfC7GMOSx/Xdgm7LLTnYEHwxhtfVJJ08buS/AR23k+m5i/zw1SR+l8PwXH6TSciTMRt2jPUAVofTAdGey2E8r+cR6WlRknjs2VQ2Cm+96ui9nsf/gqQZjtb6VTFwQdL6r6ha/SVh67+mbfUX5a3/qsL1Xxa5+us6139h6vqvrF3/pcGrv7Z5/Rdnr//q8vVfHr/66/vX/wKF9b/CYv0vEVn/a1zW/yKd9b/KaP0vk1r/67zW/0K19b/Sbv0vFVz/ax3X/2LNv+DVput/uez6X+/7F7xgef2vuF7/S8b/gte8i8gieB6VKYRZgbpq6L/Itfspq6FQA9cmPD6DwdhhGgCh3ksNIedqwPZ7a3VZW7/qa3xkl9fiX/zYMw5A8GAO4udvBWHD1EBGrlNy6VnnVxX9/sl8zyP4eADMH7Fuev4KN1MwmNJvwl+MPHs6QpgxACQEei8rJjFz2MXEdblXbNmPd1n13U1Y3ulI8ccCYA6Jk5Ubw6aS4p2DQAN3WYizAkz49wr7RlI/2L9GCjIWgDTngB5ONQYuU5btCkKAna/MlotdloW14tg3TwcajDDdWQBIJpkYhHDvOcOxK4qiOq/LftwxyfP3RnZdejpFhkkAmEvac7f9PByZPWgowtZvlg/L44GfX7jtH9MkmAiAW8NVDD0XDqItd7eIB5jwFzEsXl+Tm58OgOvhJoNHerkfT2VoxSH/VJ6O94ukzPX2mKPtWQAI4a9qAYLSy4HhOJVlI31Znpjkh4uKMh/s4bna/T+l5/1cNgC2VgAAAABJRU5ErkJggg=="),
    'lkw': base64.b64decode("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"),
    'traktor_gross': base64.b64decode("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"),
    'traktor_schmal': base64.b64decode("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"),
    'quad': base64.b64decode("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"),
    'stapler': base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAMAAABlApw1AAADAFBMVEUgLDAAAAAtNjljemYdKS47Q0dNVFY2PUJESk5ngWnSRCtZZGe1yMh1fnZWXWFRZlaxmXQ4RDpGSzzH19exOieIlpZjam1VqlV5hohje2VjfGW5ontjfGV0Zk5jfGWYhWZjfGVPODWVp6eMdlm90dBVVVWPOCqmt7ZjfWblUzVacV5pWkYA/wA/fz9tNi2Ei40/f39nh2r////CqoRHUT6ji2rT4+NuKyR1foGRRzWHWEe8pYLlZktedWKzRTHMtY+LfGbFPilNKydceW1mmWZzJRyCalDSY0vhSi1vRTmMKx3aUzhrSUTApn6qq6qILCGuXUvYwpsA//9Vf1VmZmZ/fwB6cFlngGeHUz2Nn6CesLC2m5nGwrb//wCMoJ6oi4itwL/VWUHEzMtIPUB+kZKJTUOYgF2lMh7oXkEUGyRDHiR5VD2fkGu1UTzCn5jXt7PudFIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABqxHYFAAABAHRSTlP/AP/8///////+////Cv///////////wP/UY7/zv+u/zD/////A///bf///wEE//8EEgH/////////////////////EQX/////////////////AQwFAv9b//////8B/////////////////////////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAGgBkAAAGr1JREFUeNrdnelfGsnWgMvq2rABgdCIAiJg0Giio8Yxmj2Tm0wyySx3mzv73Zd3//8/veecql5olm6ISeTWzE+NopynzlqnqrvZyhWN0p3SbfrieWl7Y29za6vtJUZ7a2tzb2O79JxechtefFXvy67ij9y++Ql9Pt4GyVHwQqHgpYb9Vhs4to/pxZ/cvH09AE7Wb+Kn7Y3N9kTJJ3C0Nze28Xdurp98bIDbJH0JhU/JPvtfBYQoEcPtjwhQWke7+XYrKR9+tb+2ppSUslrlMKpV+FKptbV99+OIaetbtKb10kcCWKe5T0hfQNGV5JwxMWEwxrlUiFFIMJAe1j88wMkdtPvNSPqC9xBlZ07UycP+ECkehhDw+5voD3dOPigA2s7xXjuSwltTVT5L9DQGr6q1+Lfbe8cLWxJbUPzSXttNPkhPM8/mGqSJkKFQaO+VFkRgCwQeazux9GJe6SNNJBjIkhYISWwB143E9/bVotLHDGrfSyK8ZwCI+seR+GuSvYv0kS2BGkKEY3qL9wZwsr7y271IfP7u0ocMPELY++3KfOmZzWc9G20nvroy8R2CcgjtjfnsKD9AqbRS2vLeh/ijCN5WCd/rygFgVkLrWbty8UcMCexoDiWw3N5b2iLxC2vyfYhvEeSafQ9Qws0rBQCNbrjpV+w9iU8ITDklbNCbXhXAnZXSZmQ97L2OyI42Syt3rgrgzsq2DT4P35v1jNjRQxuOtnMRZAOclJz5FN779EdKKDgzKp28OwBYojOfDzD9kRKcGeVwBJYZPX9jo88Hmv4RTyhs/SYznrJM921b82EfUH4MR9aM2pmuzDLsx7mv+qDiE4IKXbm0OADIb7N79YPLDwRV+94ZBGym/Bu26ucfQX50BLtS2JhJwLLlX/s48sdJbSYBy5affST5yZUzCViG/BB+Puqw1d0MAja9fLDyi48LICzB9LKCTauer4f8CYKb8wCUVj67JvJHBJ9NsaKJALdLn1H+WmPXYqxRRvusdDs3wJ2VrWskvyPYmuwGbKIBUf25z8X1kN9mNKhNS/kA1lc2yOqui/xIQB65Mak0ZVMLIHlt5AcCObUsYuMbdsfowAV1jeTH2hRlah+PbwyOAXxiHWDtWsmPwdS6wSdZAM4B9tm1G/uT3SAFULpd8q6XA486sgcCzgRYpwxQkOL6aUDIAmWD9VkAzoDWrqH8oRukjYiNNqCPqX/1zgb0XhowglPH63i0dc3GDegKMgDn8XYrfrb/jXEJYfcs58kGaSNiIzX0VRgQiKobxmjtKIQjoI+TAWIG+mIqUWhEN6cAlJ633zkCwT6F4dLXZWOk9OFrGEKqZmDVKtKso/KncCZHovbz0mSA9ZW9uVPwiKXYbXhfcd1AAO0FRgGGlF4j8DwxiUAk/wT+M4OAEvJe0ohigJOTkjdvDS3gYITmVjA4CGGUUqasuGxoJf0g8OA//NI0mg3Pl5G9xxMe/8OihBTWkaZU1l7p5GQCwLqtIebwYHgnpaWPZiLhAAQOMByFABJxjN84CproDOaocc/zjJKaT5tgkTpmIWb48WZCBSyVg/N7MHklCFuWXGupafqBAACYBgCYQBTdfuDlI8WdiqTRk45ViFQ8EjP8OJmPWUoB+Tw4NAQEAA1oRABrB2EZWD9XvpQoO9o/6ISHvHTghlQ1DiFmyj3qx0kVsGgVUMrdxBWRmSYANLNyat9oBNBkRDBgzlNicR5CTMwMs5Vgm76laGXA5laAM1UH4HwAhrGfpQXQYFgkf6yA0MbxVWhgZE/jYmaoIq0CB/C7ORSQ+NsCow5qAKdb0lmtFIAOTzmRRVkk42yIwbeU0pPDv5jqBU4FvxsB+IRyQA4FiDSAJADN0NidCfEIQEmSMhQcvQSH8ZQqg7uX/QYM3/fLeMSO54pDTgV74dIm8oH8ISgZKmIA8E4urAZiAINOSwPltl9hagMFaN2gsAtYpJMycCg8tObS2fSKwgWiERP6xFZBcxcRBCAtADdoQVyPmBBH0SXJ1/C8e03PQzkJRGGy0DEevQ4wlIFJ5jMOsFkVbDgVMBeDcCG/JuaY/DQAYwp9k1kTAmkwBWiMN76HojePAhhoLz4ggh7Kjci0QAOkCswZFGbh54ERsxYGhbaLQyzRys2ThMUYgA9ZGDVgAUSYB1AYUItqeM3oqGjTt6ZiML35viSZIwpnUBDO4C/JHxvOkqY1WVy7l9lWIsbQ/UW6HZEGNADgOgAAKA+gYcAPFNYQoAFLIMMBP2koTcYjdfRdwgDloCJ2XUQUUxb4EEnvxCaEvehFOkERAGeSIwAbBVDcgOwgPWih++SoYWQ8wAXglRCMpELDx6Qg0eQACLOicZlGTCtKoV8dAizqwkkAkDUCIBNCOaTifnDUhEEGdI8iqQtEpoFhyUe5lWz+VQX9oAnewglcspnrtKQbM3KBrcJiC7EojGI9mtIAuLHXZ7uf3iiCBkA8qK5VqAEFKwUffqm564PNKN4vlos7xZ2mt1OGhCK5TpbV09x4i5wAAH6iJJCvlSLENACYdzo07QBw/vlRn//5xo0bxd3gz5/S513nBV5R+gAgizd8LMB5UCzvFos7gV9sCu0AmAMQ01oskAp+IoDFLSgBwNDgeawBDOv8qGlu4Pi0X4SPOyBikXKA3wwgjWnt7xTLMOEmARAI+8eE6wJMiUOxDbHFLEiMAYAGbDVqfQANnEPY/5QIAvxQxIEq0M3Alx4EGw+B0P/7FqDv734nDOZALlIr1qk2xFwZMW8zLiynkwChBlwekLypvBhgJwYIAm0gjcngRlFhsnMARQDYZagRzkW4YJ7RpqNygoXdOP4eAFS5eSMCIPl3mmhCQR/yA3zu7+xAoAWb3y36CLDrN5sYhpIAYmYcWgcA209fW7BtHwHI2IltMQdySNP8dBSg2KQY1OdlBaVSsXijiWv38k7R/94B4G9iYhRxp2Pavhl128GETtp5spiY9M8JADz0AdDAPRMQQDEI5d8J0IcBAOshH7/zZdAM4JPfx3/4wc+Ku0TAxppGY7msDc0J5taSmQdqpqREApATNGB9IAKwHlDse1iGgqHgKzyk2rHe4ffxo9fslzmWUYZnAVTdyhIA0AUecjZ3JUpdiYQG7MUzbkGDlpAEsPJDRgAAKOqgd6d59N0YIAgkAkBqiHqMU2YWO73gBAiwmS+ITgWwc28/wnm98jjAbiTqjT5YEBR1kIel7u+MAUCAZQAAfi0yGt3COkGJ/RqXAnkKOTHBqCyAvhcDMBPWQgRwZAH60Vx/D1WcB51HNPXdYhqg2QzuCWLXmQDgBLAo+DVbOV5wT1VExZz2ojAKvV0VVaMxQBAJuqtgTe5rbKAqcICdMQ00GZYhtpiYuTSmRcExRKHteTvS6TUxlDYxADRL7IrMOrEF6Ac7MQBYkIL+OxQSxX6/v1vciQEgjAZN7lYSYnafy3aqtwFgL99aRswop6MoxAWUZnEecACfBs0I4I8+rWswjRm/XC775aYF+A5e0m960EuNAcTMrZ59ak6wvD6cZ0EDUUhpCyB/+cFjIUDzr7G7ksEaX9M6Bock9fjwcTf4+eF3gWVHgIxWu/VihpVchg8LkbmoDwFwXUMA5pdfEMBmYo9kxHIN/BRcAGoMCDRlB+BZAMjX/b7fD4wtJrRwCpi1VwD1HKNdmZk+LCbtDk0BgNYzRSEtf/jhSQIABMcdmwCKIehkcR8KCek7gCaGKP+o/11zZxcAVAwwS37rxe3nrJTHh6cn9BQAlJIIABP85f8eOQAwm/7OLleBVzYK143kwwkA1EADDMrrH/n9n1UYhjK2/6wXl1iOIDS945cG4Lg9YAGOzhohwI63C4W/3u03YVVZ9j0DtTR0U1D6cgjgK2x5+Y0At9i0TCwJMsIQ28g+GTFrzyrVlYgA5A//84QFZXDi4vdgGLv9gFqLQaD8BlRD2jmx8svGh3roe1UGAEhxPm7w0GZD9jWCeHpig+1l19IT/lJiRaYSANjHtQAaQXxYEHiKuhBYJMN3DM6zLJc59k4IALpZuN53zTn8BN0WaashkXkSrbDHckRRIablhHEAEwJQM9fzG5SUaeeJdAOtOXABmmVpm7u0F6JtfxTbkcCrcZ0pswBsHGW4HlZiAQe2W0wJAFqJRACYjuCHoACFXUNqiiqDzV30YZzlRFdXhptRtKWGGoBu94zoF20UFLbYVvZqZkoEGgXADReDUxhpADI0eKoVzsesW5a4N+HbphwJHzUU3f6BJtNCAG7XNLMBYO63WDt7QS8m0oTltAPg2EwAy+UJACj7odxR0HGBcFP2USF9CKKQh3XYisZ5xzUwSY5GpCOAzNiOC/s2y6xFxRRdRACuLwQimUYjKiWomGvcwwzcDyM+LAWamIehFIVEAHq33V0DobWJHWs7bBiN4mjGScBsgJHqcxKA7Y3iZgZWoa4aJYB7wZGtf9CCUAHkCFhLSwQAO9e4d2zpdNy5tu48B0BVzFuGTgAAu4adiQQA7oWh7zYaFIHAlylVKQk+LI12bgIe/sc/7u7u+tx5NUYCSVvkIs81KizvJTKJIxmjCxoLgKtASbZRjsOoKBv4JYPZCYcPXV4Iq5CHua2Y3VYyFHFQxvEwJGn66VwAM5QlpptTCGAsgCYz0jIG0AwuPAZBcfeuDBuRbhvP0M4AD/OAcfsaWsdOYN061zFANt96bAYAt1FcJwA4mrh0G5VuP5zTeg3NzMlvc9wIAP495ppbVwyQMqgEAO5tCYxGKgGASjHSyk2ZDisNWNBj48SFUONOiVC1YdMxbYDoTC+eEyBZG0YrpSQAlNIcrjYeAdA63vrCIEXe7Nt6MxqRAshu6NiIxixu8gNU59yenASgCcCMAEDApMzqTB02xNBq0Id5LL+xBz9iVir9MKRlAcwXhUZPMYRn+SIATgBoLaMmhFZhzOWbgzcH7kCRoX1ZaWIAE0se7uujQZr8AHm7QolzNiMApHvcqYeqYQSAIiIId2kuLw/A+GlLz7dlUiiqGZWddpgl5uWsWiJ3Jp64MpgMYMYAMJ2FpZo9PFTG/WHurF/GwocxCL80/PJPjx5d5AJo59ydSbrvqA/IUQ2UR0xIh3OM4sLpG4WnGq0PG0wLRutkVW3ImKTuPVhd/fzR7Djqirmtuba4w9NOkwGYTJbT4ZE5CpeGeze+RB3ZIES1BclPATNyAru84b2XqzgyAGw5nWNBkw4/YkIeIIBG06dTi1Emxm9zW2rw4M+7tOxHH9Y2/BsqnLVNCI6Y91797eLlrVwAtKDJWFKKEYjoZPCIBnAVgP7Kj77EPVYAUK6ooW9Txal448sA7IUBnIuilMW0bYWSrXFee/P1y5f/vFVfteOZyLGkzFjUizEDSu6b2K5EeFoONCBVDECJjHNanFANREUmFnzSrmQ0rmVkdOTxzeXXL2/R1DuAL3oix6J+I+cFJ6k7liUBqMzRlAT4KAB3m/igAu79SCaELmAB8H9MFAaXor3Llw9uuYnPC2DbKnm768mT6KPbrCEA+ILiJg1g6yRy4h/xHFCDADjFJvyBQgqwnEj6vABhYyu7tRgeaRbjm27OByIAM64Bu7pCL4WzxxCn7GJAuvCPasPJ/3x1dRzg1mGe1mJmc3fsfnciUVGMAvBJAHgCCKOrpBOjqmw92HUkGO99/eCfq6lRf2oBZmaysLmb2V4fv2FfdOI+CcCnAHB7jkwru1zEHyXKBhD/1uqEcesBjv/OSgPYXs/c4Jh408FJABIB0j5AKwIaVFLQ1QWx/Pzi1tO07F88ePDy5f89ePCnL1ZnpuJogyNzi8lFnUlOIMAFywkNyCSAWxgamQRoGAeAdOzwi1jwzz8PJ/5P1gmezgaItpgyw9A0BdB9sUBgHWtA416fA+DYH3QHjpWr5WBBb7iVnQ5RD29Fsj8aDg8PX35BRE+dFz/KtcmXtc06UvuMIlCRo9yakVFMkWkAN5xNwcqMOeFxHN5ywh/2yF/qo2HoUWYtCtussze6EyeB40UAd6ecBZ21VcraOhZoyqZaB8AjAOn60Jh+efxt1AAI/8ydr5avnPyhBoYZnVHa6J591ICHW/KJhaQw0GSDLQxYBRsrNQrFcL2C+62xD4SSUnsaG+tl6v4mEFivZ9Gpq27qSYDh+bPsSijXYQ+RWgkLuwynk/fGTjutvQgAjrETgAw9Ay5pavjYFSrDroCLCDxhWiA4HJ1oYCwDsevEgB/P/2N2bzpx2CPruI1IlxIhAK1wCYDODSvSADgBrqhQMmfs9vg9vKB20Ok86agaOL+zOuqHHR159/AUy3A1AXDY680MQfFxm+wDT6kwigBGjgJI95VEe8HcoPBMrrbLE7z52kGtVlOdQaX7tlKpHBhHgIWoCb48Cu7BtuVhIhPXDw8GZ92DGZtk8YGnHEfOxgHQ5KcBpAbIzzudwWDQ7XafnN5vAcDb+1zYyAT/Kzg5Cp6ge48SAOe1M3hdqyNm19L2yFnuQ38JANzEtZe9OROKAcyo/FC/8dbp6X0Qv3JaQfFBsPuVmghdgPcO3/ztjenVk7XQsw69sMJFxuHj9fmOXYYABqe1q+QkDZi0BsRBt/L4MSAMTkH20/v3QQun3X8xTZfNgb+86f1Fjsi/Oqydob663akqSB67nPvgq8AIL6pPOoybWQCG1u7c3K+0Hn/zIyCA/BXUBOpBwRzC9ip17vSo/E/BAzqdg16v1lGzroeLDr7Oe/RY2NOJcKmI6jAKo0CS9gG8+gpODwFA55vHjytPnnRPW5XWWefi4uKyC19V4GALui7J/5dhUn4AGHTQzZg9P5p59PinuY/u4h/vPFGs0+UWAA9/Rhqwa1+6DhcBDBlQZdCq3K/85/Crr4b1C/i6gpvKriEK8z9ak77qdg+eTbscdPzw97w2JOhCtm7rCVddl8gwVloAetcwSwlqEnVPv/nmG3DcVuXF8FcwXtdfVSqnvxeuHfQqOf2f34JRP2hVXj2DMV0DI8fv57Uh8gHWOatUzYFvAWAfW0UAcPRSJwEqEITOQPzW4OL1+flrIBgOWve7MA+1VxeUuZ5GskN1+qj+FQLo3q/Oe1Ma1OkLIOa8BAXOxcEkgyN2uG2Ow/UwR0dN6tzClYgN7KmPmlClOxjA6/9wfn54/uwZqOCSNHBYDy3HyY4pDMZ5p3J2aHq/ev2qW5t+bDdxCcqcFwFRIgOAs4GiNv4IgIGd4MAkNVA7e/z4MSawwfAcMtYzMKP6BSiEC8y9X5Dsn4eyW4BB5azHh/X6ZWvKtVjpi4DmuAwrBBCdLsTqDrMAcNrwqGwB7h2ppuJpgBbkgBeH56Cy3uH56+FFtwXZuBdO/NNQdFjU9AAS1HV4flh/NGhxkesyrNwXwiUBoCyDlpwFsJem0lGZZiC1TGrAnFkLal2eM1wm9M5f/+Oi+7YLDYnEvON6DCsKfEWt24IXf7V6MSUVj18IN58bC7oUMrwAz0UhWJApQ3mgoflIFAKAszMCGPZwkTCsv66DBiCO9hLTHh804PygU2l1wYIGjweCVXNdipj7YlB7QbBMl9MadxnjMMpGALqtt5iDwYex+OSHr+sEABqox9Me9jAYiN8BgNbgctA6hXw9XudPuhg07+W4AgOz0GG5YBIA4XrAdtx0EgAy8BkCDA/RB4Zf1cE43nbgb/WSotunXVQB4OCgA0G31Xr7BOQfSwWTL8fNeUE0ahSWI9TZTGkgXU5HpYQZDF50XoBAl2QqYBpPH11iqWyvFh0fqIIu1n2VGld3q/kuiM57SbqdEvdEDSPDPCATGgiVA/+wUQiXAmeQiAeH50Ow92F99ZG1jmkDdABpstJV/G5NVfNdkp73pgCoZWvj8FlBtSjHTCjhHXhYjgCglAOBXg3rw9UhZK8/VCAIjSyNx0YNdFdVuI7jItdNAfKpAN60igP+vLoLsh3QkQdN1Y+euCIjgAHZBJRCEHP+UV8ddlun3Rni0zvA/7Xa3VqV57wtQ94bY8Cfr92Fv1u1bcMyHoKz4UPbMBreIcN5gmQ1lL/TxUXAZR1Ln+ELWNF0psleo3G3dleh9GO3qZ9+Y4yctyax74KtqjJez19WVDsjjmmQBoS950J4hEDyWucFuDECtP7r8gJ2f6GYfvt7K25adgVzY+WnKZpw/4/ptybJf3MYlN4PRY8GXFkC9C6Wu9UI9VbU4MULiIwDDIyQk3FB1mrVwolIzLuCWQftWvVOO+054+YwuW/Pk1Y79hcbeK7M6ClBpYMAKD9C4HLsgKRWCZtBAPArVeVW+AVuzzP/DZJIdrw1hJ/SxgQC8IJuq2V7ElhKc3yUjqolBgBVM57Gk3GDpDlvUeVuVjNb9gTBQbdFzZ7Tsw7N/N21EEDV7OObqAeW5z5nN6/kJmFZUldjH2Ucu4ovBn+v/L0yeKKc3YC5G+utLLp6+N1uErbwbdomxMEaemS1Wk1lp9pBDWwHjJ1sJjR4kevO0Dlu07bojfLcPCf+gblIjRg4De4+2ZfPvMZnoRvlXcWtCpObOJMsa+Ylnu98q8Irvlnk1P3N93ezyKW/Xefy3zB1+W9Zu/Q3DV7+2zYv/42zl//W5ct/8/ilv33/8j9AYfkfYbH8DxFZ/se4LP+DdJb/UUbL/zCp5X+c1/I/UG35H2m3/A8VXP7HOi7/gzX/DR5tuvwPl13+x/v+Gzxgefkfcb38Dxn/N3jMO/nyyvFmhCCv4IEz8BdkJP7m8Upu710MgNS7HSHsK/5uPXO0nf1I/O35rGcxgJXbSYQCqGFRBpQeJr+QFP/2yvsHgHgECKW9diHBMLct0RNfIukL7T2IO+ulBYRZBMAiHO+1Q0sCBpWxxZvat8Fd4vi323vHC4q/KAAEJCxU0JIiKR6uqbFnIEw8/Q4nFdYeRtJb21m5c7KgIIsCWHdeKW1sRQwo0/6akvEGZHp/DE9ZrO17XvQLBW9ro7SygOteCYC1pJXjbxMMVrh92ITHW4/YDdVqlW5gsLa278WyW+m/PV5Z2HauAgBD0k3Swyb4Q4LCyjfjX2D3mzT3NxcIPFcJQOmZUs82QqQpxge9AITfprS4fvLOb//uALQxaDcPj7f3Nrfa3kQO+6321ube9rHdDr15+yre+0oAyB/uuA2I56XtDeAgkGi0t0Dyje3Sc7eBcqd0Ve/7/xsbiqAaymXCAAAAAElFTkSuQmCC"),
    'anbau': base64.b64decode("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"),
    'wartung': base64.b64decode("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"),
    'kd_faellig': base64.b64decode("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"),
    'neu': base64.b64decode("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"),
    'wartung_maschinen': base64.b64decode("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"),
    'teile': base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAMAAABlApw1AAADAFBMVEUtNTcAAACtZAXrlyySWRCoXQE4KBKTZir++9VDKw3ppUxNNBKFXCindTI3OjrJdxErNDdUVVXSmE6aYhj+/uVsRxcrNDcqNDfs2Kv45bcrNDYrNDeyh0zXgxvUuIkrNTfNqHAwLif36sfmyZXzoTYAVVXViSrbxJZ+fn53VSakbCTboVaccTXjjiMAf39lOQo8MBy1l2dCNyckLDC5k1gjKi8nJzCVd0ninUS4gjlrSyJ5UhyofEPYtXjr05n///8UJiwCOjrGjURaQBnAbQolLTHby6kkLTElLTDZkznjjB4cKCsAAH8xRUXizaEAAFUdHR0bGy8zHQQ1OUs5OXI6REc/f39FTFHHrYPkrGUA//8zO0M7REhiaG63cBTBnmXpkh7gtnUnLjQyPUA2QEE4QkVMVVhOWVpZXGZ/AABgLACdglSZmZmkjGa7oHSjo7b/8LsAAD8AAP8bJy8fPx8AVQAzPUE4PkQ1PUM2PkQyQTw5UVFGQDBGT09GTlVTXmFdeHh/fwByjH9/mZl/v7+EjY2/rYuqqv/MzMzf0KvwsV8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAC98ARNAAABAHRSTlP+AP///////////////wn/0AP/////bK///y+R////Tv/9////A///A///////Av////9M/zMQ//////////8BEgT///+N/7Fr//8rAhH/AwoN/xEESwQw//8BKzQV/////9jucI8sTSYC//8M//8O/wQBQAgDRnqAuzMW/x1lVhMCFAoEG/8DBf//AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA/pGBKwAAEj1JREFUeNrVXedj6kiSb4EiIEAIEMkGk4zB9sPhOT6Hl8PMvMk7Mzd5023evZxvL+7e3V991S0JZZBEC9j+YAwIqF9Xrmp1IyapMRgMfP6lPhDdr1OU5a9YG4B83nxsNNrVarOpFY2hNbVmtd1ofJx3XrlJAA51yr5sV4FsFDQASrVBk3wqAAY6QY02TDkKMQgKAjivbAAAQkO+3QxFuw1Fs03IV9YL4N07PPXVqNQbQ6s21suBPJl7DS0xilXyJYfrAKAQyUFLD62dXwMHBjBn+aqGqIwiEaXBCgEcwo81Ygq+/2jGhhAHwAiTjygPrbEqDjxOgnxdGbBdSxoAsPnjRMg3uZBPFsAIVBclOJpfJsoBmJ12ESU6itVPojEBRYrXGhpKfGA5UpIAAF9aRSsZzbNkOLCK6TfkqEEdwGhl028wIU8XAChWE610gCbk6QH4AdMoolWPNvPvtACMVis+NjFSaAAATjbRWoaWx3HLsgAUJq+hNY1iCEVAC+d/DeJvjcUI0EbTj1U5vwwAhXmI1jxOFiBA8+e/jdY+qvE5oGwC/Qi9mmtN0Vz6f7QJAIAH+TgAPtmM+V+EAAXnjo0fbQqAebYIBervQ7RBox3ok1Fg7lvcJADg0ZRoAO4D44ednR3jn5VGFflIHFD84zd+NiS/4fOy/4XW1bz5PzzDLxhfv+OHQDkMDeBrv/iZ57NPr/b2csmPvausD4amvxqgkA5sKj3dEwR5nIKhppIZY+NhLAgCYNjxGFMlHIARBHCuDx9L2Zwsp1Y3xrKwl+XDKDLySyA1t4JK1yslX8cgVPgQiox8BMitAFOY/tTqx3i/IrlSNJ8KPPIKkMeDScI66Ich7/ELYwoPAMXtwXjJf/65dSBoLOSA1wPwlbH/t1NBsOBL9l16oHm65GhRCsZnA+SH4ziLCM75yvzBspz+wLKLLlUFly2qutXABeDw3h0C8YL9l1mVNYaDWpb4htZpKwT5aqvTeZL6hjzK7CIWeIRoPgc+8VggECDLb01uOrMhc8ZvwyNbur1JqXJdvF3s49RtUYTrWKEHj9+z3AIEHhY0XSxArhzAHbnxgk0D6vCbZVEfJTx5nC42bE+syywA6C0EwHZEsd4rqSzgqPVaLJmAeRjGbha4cgO0QIOzNglK3dz2XtREsbu7u7st2+SXPb3twFzVy74AHPQJtXK3JYzHgLYmgA4sVBtVcDmD4gejIAAjDwMQf2UHoKqqcN4Vtyu6/hFdUGf6CAB2dQCgKaplZjibvrIA4MWeMGaFbnn7mjU/y86QejXbLUOumMgB4H3NI0E5lw1V9wEAS9jOsq2jTkvASOTTFki1IUKqfNr5VlYtE8XC+53TS/yKfNQt137d2pd/0y3vnsug/axw2jmSWfWbVOqyJcCTTkudL0PFswAO/IA58SQvDgki87VfxwAw/fIt1oUayDH7PdYBoSZiDrDfYlURt1VzVllhG7/yu20Ba0C5DFrU6hFlgg+xR+TqXfidy7rYeYuf3Dh5ILjjUoc/tgE4/EALDwALg9it1TAVKnsj1vcxB3YBzJFY7v5vFxCwpvwAtfVdoLOnsqe1brn7oieTx7e9MVwt1nbhW3qC2iLzAf+LLdYpQzueoO7QB4BfGY5/6gEgmAC2RdBG4TeYUvgfAwAOsFiVa+fC+YtyV7bsznaOFXZF8RTeBh3IgZwTHSBiVxNywm4ZiG4B8lZO6OjY5wBweDMLwB2j+QDY9wWAv7Ze/kNFyO29KIM1mQEQ2FNRPK8I1+ei2NHJUGvY3qR0BmEAb3PwDFSpwxIG6FeXP8cAttmxilVpAQDkJ0IjvzpWEAfgEf9c6+jolzqAclcHkMP/HrWOWr/ulju6gZJ1yUoBC2oqBtADN87KGECKXI0H8IN9JJbxS/A1PZabD8DGAhsAvzpENhDAqa6O8Acm3wZgt2y+bgiCbIgEsAmgEgDcDECvbI5dBwAnB7wZ/sceDgQUsuYCqG1v727v1nqyJUKEA/AyjF5JJ+ORFwCQKesiBABe4Ivf1jrsIx2TFwA/r9hoAWhGAwAidARpvpDLgVuy6QDoNmglvG76MhkcNHxAzb0FETIAsJYIief61YIaAGCc433bZ24R8q8k8u5kxq7ENShTsPvgdywAKgATPwdgbMu0hWpP7J6zAnuODTw704E6oRb4+Pk1zIAMriwIwBXvW6kbOAAozCt/ABUfAMTRYOv44ui8VRNvVBsAFax+d/uX50f1310aVqiFvd3+UQ37rRQhzwCgktBI/Pwcrq63TKa4AfioAAlK3RwIKIW6ZYgdGwDwtOuRaccGgCWeTuyCI6vJtgBUhBe6p/CueivqOkA4QB7Jm3o06wNg7KcCNkuqA3jfG0WYLNiTXSlg73ZiTO232A/v4lCiUwenmurVbzBtwnatXq91LOTq6W1XrG9jmWLVm9oNGEl23Lst6VYWxxm1DrhzGV7CEHu339vMqFzh5/YMkKHCz4Oqqh4W2MVJbsEPW0W1MUEIgi7Lgl0KWFWW8YWcmbvZ63vW1RDsesLrsTuatkosDhG6Dyyme7QgOICfZZlcig3M3uckzuan7W5MfsoHFtwHMwBzu5FSbk1VIUL/Fb+g74R0LzxnNcQ0K4zXRr/AB3cMHttE6GxeO4ZfGwI5SAHIeDgDoHhTSTcCmVqpKgr9uSw/t3c5mAFYsJ6Gz+YS54EHtwwlIX7uapwZB/6SWdjQ4yuJF3g5F/nCU34BUaYSj8J0VKdZgJAUBrD/qoN4eT/3lOdDdY8RNqInYfqE0+zTa2GJMStKsp63jN7Y7PleJbuYfBwPmQCeh2t1TqGPmI07JOkXD/TxC0myv0wGfrReDEO9GVMjnAzH7mlDyzhct3gq5R4NjfFEzkrH1lcsuT4WK/E7yfep+b3MRdocmVI2S2kBggIAVrIqSGplDg4sBAKPaK2FQj5NvQQY8KCUto1MS6KzshQKXGh+IEQLQC6TTr/RjWQBEEweUGFB8UOiA3+d/LoUXu6n01uGq8IssCXqy6wZOSMAzhIh2b7agZeGQHXB8FNb/XRGttsh38UdIRfhMOhuQSQXj3zpau9qZs35jyrYBKUsAP3SA/7YfDN7dZXl45qhQ6SE88PR6M+2JpNJS1+vAatcBKzCByaAQh9b0oqkvysJpdKkVOHjLqZDQQWV5WxOhpj7Pbz+JyvjZ2/ShVm0lsYIMq0KvPnR9RN86cVkj49nhgZIoW6E+AqhH0OQH1Rk84kVbhYwAoBwmavIE+NdQHAc/acgokYDRkuKfsyEC+P/LXu4XBjq78KwfEMuBg+KxAppSdBfIPbeHAVnuYTjntnePdAvjYMAejWIYYoJyD8xmVsW+Y5uK0ee6BD6fewensVFgAF8WKQc9GCSdWILWwcHW4WA9EuHsPWMPAcEB+lJdFvUAAD3dKPOSVr3uVzE5B4QlFp89MX5iQAIvW7FxhJgx+tSNg4HqGYDO9mSJUEROZDOPOKju2JE2RHzAtaBZ5ERYAZMrvjorhhRXeS9A6EB0eIY9IPbix7U0QZA/EAmbYXOEQQo3ZJ4tAEAkCQHsYAzhj8DXsdJchIB8OC1HwBMdwGGr4HFAC6l452NAMA7gn+LfNMvp4cFTyEUAyhlY3Lgr2hzANuhLYfXBfL18O2778zgwqsDF5WYAN6hncxgT/DMOf16AJ12hHeOK4bECMVJyRDllPjYwwCgf6uvR8+lJ09KpUzfi4AjMhRDi6nHQv+c1V2xa/5JaiBUslD/fMBe6hCcCKDqdWHP9CNwgF40enwMN5GwLiNq0i9DyXYKF0EZ18h4Crb4WmdBBe5BmUbmALV8ICs9YOXLC5cb44iTmuSsijPcTUFchQMmueq1LOQqkdzZGQbwkpL1wemvniPazSSHzWfpmndWXS4zrpjP4FPmoiRXpEgZmUIJAATSZoJbcDPAU8zlJSJFNqAc1gJS/810wlcocE4cur2xMI7OzPyUUwPepJ94xEKPmEykum8uRC/9aqSw9Ypi/RknkI70HTzYgV+yS4LWIaGcM9bvQ445JDwIn9fodaE2nQBiMqs/O5XzAAia+ter0xznXludOogSVODKHEOnNgrVlHTfHUQT8/imfykFRkycu8GKdT58obGtV6d3qAHwS3XfQCnar/xbMgA4l99jAOGrEw0C4P4lJQA+uTDQczAHQIEzVCAmgLzeYmrS0gFfAOk5AJ75fiA0gOJ79HpkOgDfaknmiRRktVKeO1AiAWhCfwzBko8TWiLkqwOAoBJkhfSao321FrZCoQFUSZuVTp+YcID4Ac45qwFdVV6e+QHTkoIf2CJ5zySsGW3oAO4eazQ8cYd44j4upHOuVMXrCExPPONAirM8cVhHBpHQuxjAYyrBBC984RsLkYaSmwVTo3pkK1FwQyNpy3wRtg2uGQue8nSKc3zlkRmNfuOSoXTGGY1OSenF4fdI0IpbHpNW6FjOXK1CyRfjbl5FIPnA0B0n9yesbQUKL8nOqJszgtYSvg06fD7QngGgltPAehxiXZ6lXEKkZ2Q8WbMjVUhjr++QNJw2484lHyGdec9a9EdvtQRIt0s4dOJmOXH2WtblrOBOyCBoPY7Y4TMAHNLsdfPXnsqiLt+4KjGEsoTR2PNWJZ5kpxFrQu+HWzcauS4EnfhCypPXf7eoLhR1DU7DWvhKtVcsjbGLCiwsepuuhqmK2q3XbKvX8zS7HFLFK0OkKzkMJJ9waBixum5fO83c3RcpVqcv3CUT/bZdvTyd8itPb5HqdLT+hrHLxML7B+IVdw/mtAcC+gMRRUgz7mlFxl6oDaodmn4hYovpgBQj+EgSNAh1D00MIxS7RyZ8hKL06F13MVVpLS7L+NX/F7aJt6KE0UYu4+QAHVegpwVbqcT7xA1zh2o0uxv6ObXlic72RpROfWg7pH3svo9sQKdTAyt07QkBF37NwRtoELT46NueIWtHg5e0V6tg57VVSNnSLrfqWnVUrAOZ0JmA7bZ62+24VLzxVLdCBRziG+EDrKjhfGqOha201anZitapt21sYL+j+yXNFVt6y8KMHfzWCpl9v6GRtYVv8tn3NUC2Xe1PaK7Z2sJLmPoZo6U3dPYMjMnv65G13haI4Mf876lnlLOXtFctDlnB25U0eZPJDIXLjNUUCM+A9w5/7guAVkwKzuAiPUxflARIcGHVa0bPIF0Z2qQFGSQse81EpT9wXwnm57TaZZgHkH9VcII7JRAAwNDOgH5Gxt284ylZF5v54pE0jdAYOwzYmmRALaQDooU9Y06PzSqEHYAOzqhl5PYjrdttMxF2t1li8bq9r1qxdb9JvffS1tPmI5UikKbM218oj5IYxzhPnhnT4XL3oLi2y0ML9pijtIBCNhZQ4NAinY6zQtQKQ5V5e2yNGC2xW1CgdE0G6UPGbmu9N3+XsxHzVSIscNwENIy1ssbU4Pm7nIE/TkSIpEf/ZwF4/cVeXAAas2CfOeZwNErinqDp09YkY46SEPcuLGiKjRZuVch8logWSJUr2GxVIPuhxr7ppx1ir8XEboyz9rulZoEC9htV/qiteEfg0DHEIOSeu8oP0SaORvg9d7/aRAa0w+65iyuNP948+pv+W2ejgI3Lm5tGv5b/m0h7r99pm6bAUfdeH23U3uvFLz0ebAEHFObr4p/C3vHB5w+AR/7hn/L5A1iRv9oc+v8izhkc+U05wyLmGRwbcwpKNf45NArz6SbQ/zj+SUB55rPi5upvuLOYflpcs/3ML3ca1oD5jzX65BCnC6LF56n9Z3N98c/y55FhTb77uzXFn2chzrQLcSbfnzHM7zfwGKxo51L+7B9WLv5t5o4eAIX57U9WLv4K5ZNB/7y40jPIwp6RG+Fs1q+1ndUdC5rM6bgrCiyqZxHO90WRzhb/75+sZPrvBgmdEK0krwlgfKIcrxz1jG5wCb/61yQhVD9YwSnpv/37xFzvw4jTH+uceuhx/uzHSZF/yDCJA4D7DWCemrRNarPBMIPoxMQBQOwRM6pS1IUiJn8Uh5R4AHRd+LdPNVpn0+ejy/6yAPT5+mmzuPzkn8AabmXArBqAMX7VXgqD1r5fkoDlABziiOufPo2HofjyBH9cGa0RALg2EjT+z2dVLRoIrXnyoXECOLNWAJY+/Es7JIiiVm2/Y3iU5QcVAABBn8l842+rzWAYRa1ZbTfuGSpTTxcAjHdnhvC/lH9sn7x6/vy5Zoxms1l9dfLw3gx0DhVqv0oRgC1kjflmrPH/JKnYOZ8N51kAAAAASUVORK5CYII="),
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
                db().execute("INSERT INTO benutzer(name,pw_hash,admin) VALUES(?,?,1)", (name, generate_password_hash(pw)))
                db().execute("DELETE FROM meta WHERE k='pw_hash'")      # altes gemeinsames Passwort entfällt
                db().commit()
                anmelden(db().execute("SELECT * FROM benutzer WHERE name=?", (name,)).fetchone())
                return redirect("/")
        else:
            u = db().execute("SELECT * FROM benutzer WHERE name=?", (name,)).fetchone()
            if u and check_password_hash(u["pw_hash"], pw):
                anmelden(u)
                return redirect("/")
            time.sleep(1.5)                 # bremst Passwort-Raten
            fehler = "Name oder Passwort falsch."
    return page(LOGIN, neu=neu, fehler=fehler, name=name)

PW_FORM = """
<header><a class="back" href="/">‹ Alle Maschinen</a><h1>Mein Konto</h1></header>
<main>
{% if (po_an or mail_an) and selbst %}<form class="box" method="post" autocomplete="off"><input type="hidden" name="art" value="benachrichtigung">
  <h2>Benachrichtigungen für mich</h2>
  <div class="muted">Trag ein, worüber du Fällige Kundendienste, TÜV und die Übersicht bekommen willst. Leer lassen = nichts bekommen.</div>
  {% if po_an %}<label class="f">Mein Pushover User Key <span class="muted">(aus der Pushover-App bzw. pushover.net)</span><input name="po_key" value="{{ g.user.po_key or '' }}" autocapitalize="off" autocorrect="off" spellcheck="false" data-1p-ignore data-lpignore="true"></label>{% endif %}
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
        return page(PW_FORM, fehler=None, ok="b", po_an=aktiv("po"), mail_an=aktiv("mail"), selbst=True)
    if request.method == "POST":
        f = request.form
        if not check_password_hash(g.user["pw_hash"], f.get("alt", "")):
            time.sleep(1.5)
            fehler = "Altes Passwort ist falsch."
        else:
            fehler = pw_pruefen(f.get("pw", ""), f.get("pw2"))
            if not fehler:
                db().execute("UPDATE benutzer SET pw_hash=? WHERE id=?", (generate_password_hash(f["pw"]), g.user["id"]))
                db().commit()
                ok = True
    return page(PW_FORM, fehler=fehler, ok=ok, po_an=aktiv("po"), mail_an=aktiv("mail"),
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
        {% if po_an or mail_an %}<form method="post" class="list" style="margin-top:10px" autocomplete="off"><input type="hidden" name="art" value="benachrichtigung"><input type="hidden" name="uid" value="{{u.id}}">
          {% if po_an %}<label class="f">Pushover User Key von {{u.name}}<input name="po_key" value="{{ u.po_key or '' }}" autocapitalize="off" spellcheck="false" data-1p-ignore data-lpignore="true"></label>{% endif %}
          {% if mail_an %}<label class="f">E-Mail von {{u.name}}<input name="mail" value="{{ u.mail or '' }}" inputmode="email" autocapitalize="off" spellcheck="false" data-1p-ignore data-lpignore="true"></label>{% endif %}
          <label class="f">Was bekommt {{u.name}} automatisch?<select name="empf">{% for k, t in empf_arten %}<option value="{{k}}" {% if (u.empf or 'alles') == k %}selected{% endif %}>{{t}}</option>{% endfor %}</select></label>
          <button class="btn dark">Benachrichtigungen speichern</button></form>
        {% if (po_an and u.po_key) or (mail_an and u.mail) %}<form class="senden" style="display:flex;flex-direction:column;gap:6px;margin-top:8px"><input type="hidden" name="was" value="uebersicht"><input type="hidden" name="uid" value="{{u.id}}">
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
        <form method="post" onsubmit="return confirm('{{u.name}} löschen? Die Einträge bleiben erhalten.')"><input type="hidden" name="art" value="del"><input type="hidden" name="uid" value="{{u.id}}">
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
            fehler = "Bitte einen Namen eingeben." if not name else pw_pruefen(f.get("pw", ""), f.get("pw", ""))
            if not fehler and db().execute("SELECT 1 FROM benutzer WHERE name=?", (name,)).fetchone():
                fehler = f"„{name}“ gibt es schon."
            if not fehler:
                db().execute("INSERT INTO benutzer(name,pw_hash,admin,loeschen,vorlagen,drucken) VALUES(?,?,?,?,?,?)",
                             (name, generate_password_hash(f["pw"]), 1 if f.get("admin") else 0,
                              1 if f.get("loeschen") else 0, 1 if f.get("vorlagen") else 0, 1 if f.get("drucken") else 0))
                ok = f"{name} angelegt."
        elif f["art"] == "pw":
            fehler = pw_pruefen(f.get("pw", ""), f.get("pw", ""))
            if not fehler:
                db().execute("UPDATE benutzer SET pw_hash=? WHERE id=?", (generate_password_hash(f["pw"]), f["uid"]))
                ok = "Passwort gesetzt."
        elif f["art"] == "admin" and str(g.user["id"]) != f["uid"]:   # sich selbst nicht entziehen -> immer ein Admin
            db().execute("UPDATE benutzer SET admin = 1 - COALESCE(admin,0) WHERE id=?", (f["uid"],))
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
    return page(BENUTZER, liste=liste, fehler=fehler, ok=ok, po_an=aktiv("po"), mail_an=aktiv("mail"), empf_arten=EMPF_ARTEN)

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

    return page("""
<header>
  {% if update_da %}<a href="/einstellungen#updates" title="Version {{update_da}}" style="align-self:flex-start;display:inline-block;background:#F5C518;color:#3A2E00;font-size:13px;font-weight:600;border-radius:999px;padding:3px 12px;text-decoration:none;margin-bottom:2px">⬆︎ Update verfügbar</a>{% endif %}
  <div class="row between" style="align-items:center"><div>{% if betrieb %}<div style="font-size:15px;font-weight:600;opacity:.8;margin-bottom:-6px">{{ betrieb }}</div>{% endif %}<h1 style="margin:0;line-height:52px">Maschinen</h1></div><a href="/neu" aria-label="Neue Maschine" style="display:flex;align-items:center;justify-content:center;width:52px;height:52px;flex:none"><img src="/bild/neu.png?v=12" alt="" style="width:52px;height:52px;display:block"></a></div>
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
  {% for m, ww in faellig %}
  <a class="hint warn" href="/m/{{m.id}}" style="padding-left:60px;position:relative"><img src="/bild/wartung.png?v=12" alt="" style="position:absolute;left:8px;top:50%;transform:translateY(-50%);width:42px;height:42px"><b>Kundendienst fällig</b><span>{{m.name}} · {% if ww.faellig_std %}fällig bei {{ std(ww.naechster) }}{{ ' km' if m.kategorie=='fzg' else ' Std.' }}, Stand jetzt {{ std(ww.aktuell) }}{% elif ww.tage_rest == 0 %}fällig heute ({{ ww.datum_faellig.isoformat()|datum }}){% else %}fällig seit {{ ww.datum_faellig.isoformat()|datum }}{% endif %}</span></a>
  {% endfor %}
  {% for m, t in tuev_liste %}
  <a class="hint {{ t.klasse }}" href="/m/{{m.id}}#tuev"><b>{{ t.titel }}</b><span>{{m.name}}{% if m.kennzeichen %} · {{m.kennzeichen}}{% endif %} · {{ t.text }}</span></a>
  {% endfor %}
  {% if januar_offen %}
  <div class="hint {{ 'rot' if erinnerung == 'rot' else 'info' }}"><b>{{jahr_vorher}} eintragen{% if erinnerung == 'rot' %} – überfällig{% endif %}</b>
    <span>Noch offen: {% for m in januar_offen %}<a href="/m/{{m.id}}#stunden" style="text-decoration:underline">{{m.name}}</a>{{ ", " if not loop.last }}{% endfor %}</span></div>
  {% endif %}
  {% for titel, liste in gruppen %}{% if liste %}
  <div class="list">
    <div class="label">{{titel}} ({{liste|length}})</div>
    {% for m in liste %}
    <a class="card" href="/m/{{m.id}}">
      <img class="bild" src="/bild/{{ bild_name(m) }}.png?v=12" alt="">
      <div class="grow">
        <div class="t">{{m.name}}</div>
        <div class="s">{{ untertitel(m, w[m.id]) }}</div>
      </div>
      {% if m.offen or m.arb_offen %}<div style="display:flex;flex-direction:column;align-items:flex-end;gap:4px;flex:none">
        {% if m.offen %}<span class="badge bestellt">{{m.offen}} {{ 'Teil' if m.offen==1 else 'Teile' }} offen</span>{% endif %}
        {% if m.arb_offen %}<span class="badge bestellt">{{m.arb_offen}} {{ 'Arbeit' if m.arb_offen==1 else 'Arbeiten' }} offen</span>{% endif %}
      </div>{% endif %}
    </a>
    {% endfor %}
  </div>
  {% endif %}{% endfor %}
  {% if treffer_arb %}<div class="list"><div class="label">Arbeiten mit „{{q}}“ ({{treffer_arb|length}})</div>
    {% for r in treffer_arb %}<a class="card" href="/m/{{r.maschine_id}}"><div class="grow"><div class="t" style="font-size:15px">{{r.beschreibung}}</div>
      <div class="s">{{r.mname}} · {% if r.erledigt %}erledigt {{r.datum|datum}}{% else %}offen{% endif %}</div></div></a>{% endfor %}</div>{% endif %}
  {% if treffer_teil %}<div class="list"><div class="label">Teile mit „{{q}}“ ({{treffer_teil|length}})</div>
    {% for t in treffer_teil %}<a class="card" href="/m/{{t.maschine_id}}"><div class="grow"><div class="t" style="font-size:15px">{{t.name}}</div>
      <div class="s">{{t.mname}}{% if t.nummer %} · Nr. {{t.nummer}}{% endif %}{% if t.lieferant %} · {{t.lieferant}}{% endif %}</div></div>
      <span class="badge {{t.status}}">{{t.status}}</span></a>{% endfor %}</div>{% endif %}
  {% if q and not rows and not treffer_arb and not treffer_teil %}<p>Nichts gefunden zu „{{q}}“.</p>
  {% elif not rows and not q %}<p>Noch keine Maschinen. Tipp oben auf „+“.</p>{% endif %}
  <div class="row" style="gap:10px;align-items:stretch">
    <a class="btn dark grow" href="/teile" style="flex:1 1 0;min-width:0"><img src="/bild/teile.png?v=12" alt="" style="width:34px;height:34px;margin-left:-6px"> Offene Teile ({{offen_gesamt}})</a>
    <a class="btn dark grow" href="/arbeiten" style="flex:1 1 0;min-width:0"><img src="/bild/wartung.png?v=12" alt="" style="width:34px;height:34px;margin-left:-6px"> Offene Arbeiten ({{arbeiten_offen}})</a>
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
                w=w, faellig=faellig, tuev_liste=tuev_liste, arbeiten_offen=arbeiten_offen, untertitel=untertitel, januar_offen=januar_offen, jahr_vorher=jahr_vorher, erinnerung=erinnerung, std=std,
                update_da=(version_de(meta_get("update_neu")) if g.user["admin"] and meta_get("update_neu")
                           and version_zahl(meta_get("update_neu")) > version_zahl(VERSION) else ""))


# ---------- Neue Maschine / Bearbeiten ----------
FORM = """
<header><a class="back" href="{{zurueck}}">‹ Abbrechen</a><h1>{{titel}}</h1></header>
<main>
<form class="box" method="post">
  <div class="f" style="font-size:14px;font-weight:600">Kategorie: <span id="kat-name" style="font-weight:600;color:var(--accent)"></span></div>
  <div class="seg symbole">
    {% for k, t in kategorien.items() %}<label title="{{t}}"><input type="radio" name="kategorie" value="{{k}}" data-name="{{t}}" {% if kat==k %}checked{% endif %} onchange="umschalten()"><span><img src="/bild/{{ kat_bild[k] }}.png?v=12" alt="{{t}}"></span></label>{% endfor %}
  </div>
  {% for kk, liste in arten.items() %}<div class="f-art" data-kat="{{kk}}">
    <div class="f" style="font-size:14px;font-weight:600;margin-top:10px">Art: <span class="art-name" style="font-weight:600;color:var(--accent)"></span></div>
    <div class="seg symbole" style="grid-template-columns:repeat({{ [liste|length, 4]|min }},minmax(0,1fr))">
      {% set gew = art if kat == kk and art in liste else (liste|list)[0] %}
      {% for k, t in liste.items() %}<label title="{{t}}"><input type="radio" name="art_{{kk}}" value="{{k}}" data-name="{{t}}" {% if gew==k %}checked{% endif %} onchange="umschalten()"><span><img src="/bild/{{k}}.png?v=12" alt="{{t}}"></span></label>{% endfor %}
    </div>
  </div>{% endfor %}
  </div>
  <label class="f">Name<input name="name" required value="{{m.name if m else ''}}"></label>
  <label class="f" id="f-kz">Kennzeichen<input name="kennzeichen" value="{{m.kennzeichen if m else ''}}" placeholder="z. B. BKS-AB 123" autocapitalize="characters" autocomplete="off" style="text-transform:uppercase"></label>
  {% if not m %}<div class="row" id="f-stand">
    <label class="f grow"><span id="f-stand-t">Aktueller Stundenstand</span><input name="stand" inputmode="decimal" placeholder="z. B. 4950"></label>
    <label class="f grow" id="f-km0">Kilometer (optional)<input name="km" inputmode="decimal" placeholder="z. B. 12500"></label></div>{% endif %}
  <label class="f" id="f-nr">Serien- oder Inventarnummer<input name="nummer" value="{{m.nummer if m else ''}}" placeholder="z. B. AG-03"></label>
  <label class="f">Typ<input name="typ" value="{{m.typ if m else ''}}" placeholder="z. B. Traktor, Stapler, Mulcher"></label>
  <label class="f" id="f-tuev">Nächster TÜV – Monat und Jahr <span class="muted">(leer lassen = keine Erinnerung)</span><input type="month" name="tuev" value="{{ m.tuev[:7] if m and m.tuev else '' }}"></label>
  <div style="background:var(--bg);border:1px solid var(--line);border-radius:12px;padding:12px;display:flex;flex-direction:column;gap:8px">
    <div style="font-size:15px;font-weight:600">Kundendienst-Erinnerung <span class="muted">(leer lassen = keine)</span></div>
    <div class="row">
      <label class="f grow" id="f-iv"><span id="f-iv-t">Alle … Stunden</span><input name="kd_intervall" inputmode="decimal" value="{{ std(m.kd_intervall) if m and m.kd_intervall else '' }}" placeholder="z. B. 500"></label>
      <label class="f grow">Alle … Monate<input name="kd_monate" inputmode="numeric" value="{{ m.kd_monate if m and m.kd_monate else '' }}" placeholder="z. B. 12"></label>
    </div>
    <label class="f">Oder fester Termin: nächster Kundendienst am<input type="date" name="kd_datum" value="{{ m.kd_datum if m and m.kd_datum else '' }}"></label>
    <div class="muted" id="f-iv-h">Stunden/km: fällig bei festen Marken, z. B. bei 500: 500, 1.000, 1.500 … Monate zählen ab dem letzten Kundendienst. Der feste Termin springt nach dem Kundendienst ein Jahr weiter. Was zuerst erreicht ist, zählt.</div>
  </div>
  <div id="f-oel" style="background:var(--bg);border:1px solid var(--line);border-radius:12px;padding:12px;display:flex;flex-direction:column;gap:8px">
    <label class="row" style="font-size:15px;font-weight:600;min-height:40px"><input type="checkbox" name="oel" {% if oel %}checked{% endif %} style="width:24px;height:24px;height:24px"> Hat Öl – Ölwechsel eintragen</label>
    <label class="f">Welches Öl?<input name="oelname" value="{{ oel.name if oel else 'Getriebeöl' }}"></label>
  </div>
  <label class="f">Notiz<textarea name="notiz" placeholder="z. B. Baujahr, Ölsorte, Reifengröße">{{m.notiz if m else ''}}</textarea></label>
  <button class="btn">Speichern</button>
</form>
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
        db().commit()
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
  <img src="/apple-touch-icon.png?v=12" alt="">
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
            db().execute("UPDATE punkt SET erledigt=1, datum=COALESCE(datum,?), von=COALESCE(von,wer()) WHERE rep_id=? AND erledigt=0",
                         (f.get("datum") or heute, f["rid"]))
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
        elif art == "wechsel_neu":
            if f.get("name", "").strip():
                db().execute("INSERT INTO wechsel(maschine_id,name) VALUES(?,?)", (mid, f["name"].strip()))
        elif art == "wechsel_del":
            db().execute("DELETE FROM wechsel WHERE id=? AND maschine_id=?", (f["wid"], mid))
            db().execute("UPDATE reparatur SET wechsel_id=NULL WHERE wechsel_id=?", (f["wid"],))
        elif art == "stunden_del":
            db().execute("DELETE FROM stunden WHERE id=? AND maschine_id=?", (f["sid"], mid))
        elif art == "teil":
            rid = f.get("rep_id") or None
            if rid and not db().execute("SELECT 1 FROM reparatur WHERE id=? AND maschine_id=?", (rid, mid)).fetchone():
                rid = None
            db().execute("INSERT INTO teil(maschine_id,name,nummer,lieferant,status,rep_id) VALUES(?,?,?,?,?,?)",
                         (mid, f["name"], f.get("nummer", ""), f.get("lieferant", ""), f.get("status") or "benötigt", rid))
        elif art == "status":
            alt = db().execute("SELECT status FROM teil WHERE id=?", (f["tid"],)).fetchone()
            if alt:
                neu_status = STATUS[(STATUS.index(alt["status"]) + 1) % 3] if alt["status"] in STATUS else STATUS[0]
                db().execute("UPDATE teil SET status=? WHERE id=?", (neu_status, f["tid"]))
        elif art == "teil_zuordnen":    # vorhandenes Teil einer Arbeit zuordnen (oder lösen)
            rid = f.get("rep_id") or None
            if rid and not db().execute("SELECT 1 FROM reparatur WHERE id=? AND maschine_id=?", (rid, mid)).fetchone():
                rid = None
            db().execute("UPDATE teil SET rep_id=? WHERE id=? AND maschine_id=?", (rid, f["tid"], mid))
        elif art == "teil_del":
            db().execute("DELETE FROM teil WHERE id=? AND maschine_id=?", (f["tid"], mid))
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
        wl.append({"id": x["id"], "name": x["name"], "last": last, "stand": ls,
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
    teile = db().execute("""SELECT t.*, r.beschreibung AS fuer FROM teil t LEFT JOIN reparatur r ON r.id=t.rep_id
        WHERE t.maschine_id=?
        ORDER BY CASE t.status WHEN 'benötigt' THEN 0 WHEN 'bestellt' THEN 1 ELSE 2 END, t.name""", (mid,)).fetchall()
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
        {% for x in wl %}<label class="row" style="min-height:40px;font-size:15px"><input type="checkbox" name="w" value="{{x.id}}" style="width:22px;height:22px" {% if x.name == 'Motoröl' %}checked{% endif %}> {{x.name}}</label>{% endfor %}{% endif %}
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
    {% if zaehler %}<div class="row between" style="align-items:flex-end">
      <div><div class="label">Aktueller Stand</div><div style="font-size:26px;font-weight:700">{{ std(w.aktuell) }} {{U}}</div>
        {% if km_akt %}<div style="font-size:17px;font-weight:600;color:var(--muted)">{{ std(km_akt.km) }} km <span class="muted">({{ km_akt.datum|datum }})</span></div>{% endif %}</div>
    </div>{% endif %}
    {% if fehler == 'kd' %}<div class="hint" style="background:var(--rot-bg);color:var(--rot)"><b>Kundendienst nicht gespeichert</b><span>Bitte den {{SL}} eintragen.</span></div>{% endif %}
    {% if w.kd or w.plan %}
    <div class="hint {{ 'warn' if w.faellig else 'ok' }}" style="padding-left:60px;position:relative">
      <img src="/bild/kd_faellig.png?v=12" alt="" style="position:absolute;left:8px;top:10px;width:42px;height:42px">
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

  {% if wl or zaehler %}
  <div class="list">
    <h2 class="row" style="gap:8px"><img src="/bild/{{ bild_name(m) }}.png?v=12" alt="" style="width:34px;height:34px">Wechsel</h2>
    <div class="rep">
      {% for x in wl %}<div class="e">
        <details class="tick"><summary class="row">
          <div class="grow"><div class="t" style="font-size:15px">{{x.name}}</div>
            <div class="s">{% if x.last and x.stand is not none %}gewechselt bei {{ std(x.stand) }} {{U}} · {{ x.last.datum|datum }}{% if x.last.erledigt_von %} · {{x.last.erledigt_von}}{% endif %}{% elif x.last %}gewechselt am {{ x.last.datum|datum }}{% if x.last.erledigt_von %} · {{x.last.erledigt_von}}{% endif %}{% else %}noch nicht eingetragen{% endif %}</div></div>
          {% if x.her is not none %}<div class="r"><b>{{ std(x.her) }}</b><div class="s" style="margin:0">{{U}} her</div></div>
          {% elif x.last %}<div class="r"><b>{{ alter(x.last.datum) }}</b></div>{% endif %}
        </summary>
        <form method="post" class="list" style="margin-top:10px"><input type="hidden" name="art" value="wechsel"><input type="hidden" name="wid" value="{{x.id}}">
          <div class="row"><label class="f grow">{{SL}}{% if not zaehler %} (optional){% endif %}<input name="stand" inputmode="decimal" value="{{ w.aktuell|round|int if w.aktuell is not none else '' }}"></label>
          <label class="f grow">Datum<input type="date" name="datum" value="{{heute}}"></label></div>
          <button class="btn" style="background:#1F7A4D">✓ {{x.name}} gewechselt</button></form>
        {% if darf_loeschen %}<form method="post" onsubmit="return confirm('Zeile löschen?')"><input type="hidden" name="art" value="wechsel_del"><input type="hidden" name="wid" value="{{x.id}}"><button class="del">Zeile löschen</button></form>{% endif %}
        </details></div>{% endfor %}
    </div>
    <div class="muted">Zeile antippen, wenn gewechselt: {{ ('Kilometer' if car else 'Stunden') ~ ' und Datum' if zaehler else 'Datum' }} eintragen</div>
    <form method="post" class="row"><input type="hidden" name="art" value="wechsel_neu">
      <input name="name" required placeholder="Weitere Zeile, z. B. Kraftstofffilter"><button class="btn" style="background:var(--card);color:var(--accent);border:1px solid var(--eingabe)" aria-label="Zeile hinzufügen">+</button></form>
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
      <details class="tick"><summary class="row">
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
          <form method="post"><input type="hidden" name="art" value="status"><input type="hidden" name="tid" value="{{t.id}}">
          <button class="badge {{t.status}}" style="height:30px;min-width:84px;cursor:pointer" title="Status weiterschalten">{{t.status}}</button></form></div>{% endfor %}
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
    <div class="card">
      <div class="grow">
        <div class="t" style="font-size:15px">{{t.name}}</div>
        <div class="s">{% if t.nummer %}Nr. {{t.nummer}}{% endif %}{% if t.nummer and t.lieferant %} · {% endif %}{{t.lieferant}}</div>
        {% if t.fuer %}<div class="s">für: {{t.fuer}}</div>{% endif %}
        {% if t.status_von %}<div class="s">{{t.status}}: {{t.status_von}}</div>{% endif %}
        {% if offen or t.rep_id %}<details style="margin-top:4px"><summary class="s" style="color:var(--accent);font-weight:600;cursor:pointer">{{ 'Andere Arbeit zuordnen' if t.rep_id else 'Einer Arbeit zuordnen' }}</summary>
          <form method="post" style="margin-top:6px"><input type="hidden" name="art" value="teil_zuordnen"><input type="hidden" name="tid" value="{{t.id}}">
            <select name="rep_id" onchange="this.form.submit()"><option value="" {% if not t.rep_id %}selected{% endif %}>– keine Arbeit –</option>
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
      {% for r in reps %}<div class="e row">
        <span class="done">✓</span>
        {% set rs = zahl(r.stand) %}
        <div class="grow">{% if r.art=='kundendienst' %}<span class="kdtag" style="display:inline-block;margin-bottom:4px">Kundendienst</span>{% endif %}<div class="muted">{{r.datum|datum}}{% if rs is not none %} · bei {{ std(rs) }} {{U}}{% elif r.stand %} · {{r.stand}}{% endif %}{% if r.erledigt_von or r.von %} · {{ r.erledigt_von or r.von }}{% endif %}</div><div style="margin-top:3px">{{r.beschreibung}}</div>
          {% if punkte.get(r.id) %}<div style="font-size:14px;color:var(--gr);font-weight:600">✓ {{ punkte[r.id]|map(attribute='text')|join(' · ') }}</div>{% endif %}
          {% if r.art=='kundendienst' %}{% set kt = kd_teile(r.id) %}{% if kt %}<div style="font-size:14px;font-weight:600;color:var(--gr)">Gewechselt: {{ kt|join(', ') }}</div>{% endif %}{% endif %}
          {% if rs is not none and w.aktuell is not none %}<div class="s">seitdem {{ std(w.aktuell - rs) }} {{U}}</div>{% endif %}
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
        stunden_liste=stunden_liste, zahl=zahl, wl=wl, kd_teile=kd_teile, alter=alter, kategorien=KATEGORIEN, vorlagen=vorlagen, teile_je=teile_je, ziele=senden_ziele(), punkte_liste=punkte_liste, checklisten=checklisten, punkte=punkte, fotos=fotos,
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
    <div class="chips">{% for v in vorauswahl %}{% if darf_vorlagen %}<form method="post" style="display:inline" onsubmit="return confirm('„{{v.name}}“ aus der Vorauswahl löschen?')">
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

@app.route("/teile")
def teile():
    rows = db().execute("""SELECT t.*, m.name AS mname, m.id AS mid, r.beschreibung AS fuer FROM teil t
        JOIN maschine m ON m.id=t.maschine_id LEFT JOIN reparatur r ON r.id=t.rep_id
        WHERE t.status!='erhalten' ORDER BY m.name, t.name""").fetchall()
    gruppen = [("Benötigt – noch bestellen", "benötigt", [t for t in rows if t["status"] == "benötigt"]),
               ("Bestellt – kommt noch", "bestellt", [t for t in rows if t["status"] == "bestellt"])]
    bestell = [{"maschine": t["mname"], "name": t["name"], "nummer": t["nummer"] or "", "lieferant": (t["lieferant"] or "").strip()}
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
    <a class="card" href="/m/{{t.mid}}"><div class="grow">
      <div class="t" style="font-size:15px">{{t.name}}</div>
      <div class="s">{{t.mname}}{% if t.fuer %} · für: {{t.fuer}}{% endif %}{% if t.lieferant %} · {{t.lieferant}}{% endif %}</div></div></a>
    {% else %}<p class="s">Nichts.</p>{% endfor %}
  </div>
  {% endfor %}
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
    ma = aktiv("mail") and meta_get("mail_server").strip()
    out = []
    for u in db().execute("SELECT id, name, po_key, mail FROM benutzer ORDER BY name"):
        wege = (["Pushover"] if po and (u["po_key"] or "").strip() else []) + (["Mail"] if ma and "@" in (u["mail"] or "") else [])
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
    if aktiv("mail") and "@" in (u["mail"] or "") and meta_get("mail_server").strip():
        ok, msg = mail_senden("Maschinen – " + titel, text, an=[u["mail"].strip()], anhang=f.get("was") == "uebersicht")
        ok_irgendwo |= ok; ergebnisse.append("Mail " + ("✓" if ok else "✗ " + msg))
    if not ergebnisse:
        return jsonify(ok=False, text=f"{u['name']} hat weder Pushover noch Mail eingetragen.")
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
      <a class="card" href="/m/{{ r.mid }}" style="position:relative;margin:0;transition:transform .25s;touch-action:pan-y"><div class="grow">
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
    if (confirm('Arbeit „' + w.querySelector('.t').textContent.trim() + '“ wirklich löschen?')) w.querySelector('form.loeschen').submit();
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
    """Geheimer Schlüssel für die Anmelde-Cookies, einmal erzeugt und in der DB gespeichert."""
    c = sqlite3.connect(DB)
    r = c.execute("SELECT v FROM meta WHERE k='secret'").fetchone()
    if not r:
        r = (secrets.token_hex(32),)
        c.execute("INSERT INTO meta VALUES('secret',?)", r)
        c.commit()
    c.close()
    return r[0]

# ---------------- Einstellungen, Sicherung auf USB-Stick, Pushover ----------------
def meta_get(k, standard=""):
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
            if not ok and po_empfaenger() and aktiv("po"):
                pushover(f"⚠️ Datensicherung hat nicht geklappt: {meldung}", "Maschinen – Sicherung")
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
                        if aktiv("po") and meta_get("po_user").strip():
                            pushover(txt, "Maschinen – Update", an=[meta_get("po_user").strip()])
                        mail_an = [a for a in mail_empfaenger("uebersicht") if a in meta_get("mail_an").lower()]
                        if aktiv("mail") and mail_an:
                            mail_senden("Maschinen – Update verfügbar", txt, an=mail_an, anhang=False)
            except Exception:
                pass                                    # kein Internet o. Ä. – morgen wieder
        # Pushover
        po = rhythmus("po")
        if po_empfaenger() and po and aktiv("po") and dran("po", stunde("po")):
            gelaufen("po")
            neu = neu_keys("po_gesendet")
            ueber = ("woche" in po and montag) or ("monat" in po and heute.day == 1)
            gesendet = False
            u_an = po_empfaenger("uebersicht")
            if ueber and alles and u_an:
                titel = "Maschinen – " + ("Monatsübersicht" if heute.day == 1 and "monat" in po else "Wochenübersicht")
                gesendet |= pushover("\n".join(t for _, t in alles), titel, an=u_an)[0]
            if "neu" in po and neu:
                # wer heute schon die Übersicht bekommt, braucht „neu fällig“ nicht extra
                f_an = [k for k in po_empfaenger("faellig") if not (ueber and alles and k in u_an)]
                if f_an:
                    gesendet |= pushover("\n".join(neu), "Maschinen – neu fällig", an=f_an)[0]
            if gesendet:
                meta_set("po_gesendet", "|".join(k for k, _ in alles))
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
    return bool(meta_get({"po": "po_user", "mail": "mail_server", "usb": "backup_pfad"}[was]).strip())

def rhythmus(was):
    """Gewählte Haken: 'neu' (sobald etwas neu fällig ist), 'woche' (montags), 'monat' (am 1.)."""
    if meta_get(was + "_wann_gesetzt"):
        v = meta_get(was + "_wann")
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
    if not u.startswith("https://"):
        raise ValueError("Keine Update-Adresse eingetragen (muss mit https:// beginnen).")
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

@app.route("/einstellungen", methods=["GET", "POST"])
def einstellungen():
    if not g.user["admin"]:
        abort(403)
    meldung = None
    if request.method == "POST":
        f = request.form
        if f.get("art") == "speichern":
            for k in ("betrieb", "po_user", "po_token", "backup_pfad", "app_url",
                      "mail_server", "mail_port", "mail_von", "mail_an"):
                meta_set(k, (f.get(k) or "").strip())
            if "mail_konto" in f or "mail_user" in f:
                meta_set("mail_user", (f.get("mail_konto") or f.get("mail_user") or "").strip())
            meta_set("selbst_eintragen", "1" if f.get("selbst_eintragen") else "0")
            meta_set("auto_update", "1" if f.get("auto_update") else "0")
            for was in ("po", "mail", "usb", "stand"):
                meta_set(was + "_aktiv", "1" if f.get(was + "_aktiv") else "0")
            if f.get("stand_rhythmus") in dict(STAND_RHYTHMEN):
                meta_set("stand_rhythmus", f.get("stand_rhythmus"))
            if (f.get("stand_vorlauf") or "").strip().isdigit():
                meta_set("stand_vorlauf", str(max(1, min(30, int(f.get("stand_vorlauf"))))))
            for was in ("po", "mail"):
                if f.get(was + "_stunde", "").isdigit():
                    meta_set(was + "_stunde", f.get(was + "_stunde"))
            for was in ("po", "mail"):
                meta_set(was + "_wann", ",".join(x for x in ("neu", "woche", "monat") if x in f.getlist(was + "_wann")))
                meta_set(was + "_wann_gesetzt", "1")
            if f.get("mail_pw"):                   # leer lassen = altes Passwort behalten
                meta_set("mail_pw", f.get("mail_pw"))
            meldung = ("ok", "Gespeichert.")
        elif f.get("art") == "test":
            ok, txt = pushover("✅ Test von der Maschinen-App – Pushover funktioniert.")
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
        if meldung:                       # Meldung erscheint beim Knopf, der gedrückt wurde
            ort = {"test": "po", "faellig": "po", "update_jetzt": "update_suchen"}.get(f.get("art"), f.get("art"))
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
      <label class="f">API Token <span class="muted">(von der Anwendung „Maschinen“)</span><input name="po_token" value="{{ v.po_token }}" autocomplete="off" autocapitalize="off"></label>
      <button class="btn dark" form="f-test">Test-Nachricht</button>
      {{ hinweis('po') }}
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
  <form class="box" id="updates" method="post" style="display:flex;flex-direction:column;gap:10px"><input type="hidden" name="art" value="update_suchen">
    <h2>Updates</h2>
    <div class="muted">Installiert: Version {{ version_de(version) }}{% if v.auto_update %} · sucht jeden Tag selbst nach Updates{% endif %}</div>
    <button class="btn dark">Nach Update suchen</button>
    {{ hinweis('update_suchen') }}
    {% if v.update_neu and version_zahl(v.update_neu) > version_zahl(version) %}<button class="btn" form="f-update" onclick="return confirm('Version {{ version_de(v.update_neu) }} jetzt einspielen? Deine Daten bleiben erhalten.')">Jetzt aktualisieren auf {{ version_de(v.update_neu) }}</button>{% endif %}
  </form>
  <form method="post" id="f-update"><input type="hidden" name="art" value="update_jetzt"></form>
  <form method="post" id="f-test"><input type="hidden" name="art" value="test"></form>
  <form method="post" id="f-mailtest"><input type="hidden" name="art" value="mailtest"></form>
  <form method="post" id="f-sichern"><input type="hidden" name="art" value="sichern"></form>
  <script>
  document.querySelectorAll('.schalter input').forEach(function(c){
    c.addEventListener('change', function(){ document.getElementById('teil-' + c.dataset.teil).hidden = !c.checked; });
  });
  </script>
</main>""", meldung=meldung, version=VERSION, version_de=version_de, version_zahl=version_zahl, v=dict({k: meta_get(k) for k in ("betrieb", "update_url", "update_neu", "po_user", "po_token", "backup_pfad", "app_url", "backup_status",
                                         "mail_server", "mail_port", "mail_user", "mail_von", "mail_an")},
                     mail_pw_da=bool(meta_get("mail_pw")), po_wann=rhythmus("po"), mail_wann=rhythmus("mail"),
                     po_aktiv=aktiv("po"), mail_aktiv=aktiv("mail"), usb_aktiv=aktiv("usb"),
                     po_stunde=stunde("po"), mail_stunde=stunde("mail"), stand_aktiv=aktiv("stand"),
                     stand_rhythmus=meta_get("stand_rhythmus") or "jahr", stand_vorlauf=meta_get("stand_vorlauf") or "7", selbst_eintragen=meta_get("selbst_eintragen", "1") != "0",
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
    app.permanent_session_lifetime = datetime.timedelta(days=365)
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
    app.run(host="0.0.0.0", port=5000, threaded=True, ssl_context=(CERT, KEY) if HTTPS else None)
