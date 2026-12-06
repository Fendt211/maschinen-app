# maschinen.py – Maschinenverwaltung (Flask + SQLite)
# Start:  sudo apt install python3-flask   &&   python3 maschinen.py
# Dann im Browser:  http(s)://<IP-vom-Pi>:5000
# HTTPS: liegen cert.pem und key.pem neben dieser Datei, läuft die App automatisch verschlüsselt.
import sqlite3, datetime, os, secrets, time
from flask import Flask, request, redirect, render_template_string, g, abort, session, send_file, jsonify
from werkzeug.security import generate_password_hash, check_password_hash

VERSION = "2026.12.06-30"   # Datum, dahinter fortlaufende Nummer aller Versionen (zählt immer weiter, auch über Tage)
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
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">
<link rel="icon" type="image/png" href="/apple-touch-icon.png">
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

def page(tpl, **kw):
    kw.setdefault("icon", icon)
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
    'logo': base64.b64decode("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eVoenf/p9/zMH/72BwCk062i3WnsXMsmTY1B6RQaOCOOTQ4xg37+xMlX7W398Y9ct2m6jeOP+uUFD1d4HqiSGEESFP8SKgpJlMREgW4ihbVs62PNdVsODVb82ke//ndfn0m2bEyaDcuaREWrqk9AuS8GRTE4cxZninN41ZsbtfGJepqNyo1pIWCnMDQqOsI0ujhApMHeO7ipBa0dHqqfEFPhPBj9fj/vtMenp1ShIsamRgkgp0IC47VwA68qzMZI5/5Tjc2TncPz562MykegavuFzLB50SYbBM0VSpxaUpWg5pCryKBgDxhanp211jbGWsLGpIklLby3Ndq5b2eRu7zoBT/rsjYdVd6Mk/SBBRaYbWbV3o1PVYuMwv2VsgOQWMuqh584WhQe8/2vfPFLiU3e/cu/cMsXvjpx4WawpNaUkrfhGxqB5IVDv5s/dvqXXrTpL9513UT3sf6hBzHoetGBUq4klAg4mhWSOuHgQBNk9V050C15R5dnVtXy17zoyomUPnfjE0UrRZIQsS2VA8KVMzEUdqxZnF666YHbfuANbwPw0KFHHrzpnnTdFLEp1fUqoYCoNuljSCeKakMRto26FhE1oiiwFCiDgBcZFANR3z541C+3a82JzoGTuetmk+MejmAlOBsXDl5yld7SontivjjTBvAjb/+h737Jd58jkTNCKKmCx3/c9KXjTxwtTi0NlhYGCaVZJnDeicKIar/InRuo0+7pk/nRJa6n/kxncLZtVzSFlBNrrBn0+51ee+3aVa5QXxrTKEnZaNVzBB+jICeBlC587dXDEeo4jE+lrX0IoaqERlqfOzN75PgpOTK7affOI/cejF9g+2RrfCxNUtKoFxaWogMPnPCg3zt48ldft+033nghnrwz7yw4VVUSNQU5hS2lc61ExEirfnfl70LwFtSyql642artvOZvbzzxg39xF7atq41N1KGsDiOjFAIMBv28GPiHZ+596L79ey6+/Ru3XfuMZ2b71qWZsWy18rkTIuigX0CFSgMSMkykYA65vDAZkqhRoCYOIagSUeGL/qBnjekdOFPbMHbm4ImxeutP/+r/+cmf/DH0gY3N5sop53MiS873Dp1GFwC2Xrr7B97y1le//DWX7rvo2whjjiYfX/rqjf/wiY/88799ont8HgBWmvq6dVARV6hQ3m3jWBfAL//O+37rl97b7vfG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"),
    'traktor': base64.b64decode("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"),
    'transporter': base64.b64decode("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"),
    'anhaenger': base64.b64decode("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"),
    'anbau': base64.b64decode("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"),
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
  <div class="row between" style="align-items:center"><div>{% if betrieb %}<div style="font-size:15px;font-weight:600;opacity:.8;margin-bottom:-6px">{{ betrieb }}</div>{% endif %}<h1 style="margin:0;line-height:52px">Maschinen</h1></div><a href="/neu" aria-label="Neue Maschine" style="display:flex;align-items:center;justify-content:center;width:52px;height:52px;flex:none"><img src="/bild/neu.png" alt="" style="width:52px;height:52px;display:block"></a></div>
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
  <a class="hint warn" href="/m/{{m.id}}" style="padding-left:60px;position:relative"><img src="/bild/wartung.png" alt="" style="position:absolute;left:8px;top:50%;transform:translateY(-50%);width:42px;height:42px"><b>Kundendienst fällig</b><span>{{m.name}} · {% if ww.faellig_std %}fällig bei {{ std(ww.naechster) }}{{ ' km' if m.kategorie=='fzg' else ' Std.' }}, Stand jetzt {{ std(ww.aktuell) }}{% elif ww.tage_rest == 0 %}fällig heute ({{ ww.datum_faellig.isoformat()|datum }}){% else %}fällig seit {{ ww.datum_faellig.isoformat()|datum }}{% endif %}</span></a>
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
      <img class="bild" src="/bild/{{ {'selbst':'traktor','fzg':'transporter','anh':'anhaenger','anbau':'anbau'}.get(m.kategorie,'traktor') }}.png" alt="">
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
    <a class="btn dark grow" href="/teile" style="flex:1 1 0;min-width:0"><img src="/bild/teile.png" alt="" style="width:34px;height:34px;margin-left:-6px"> Offene Teile ({{offen_gesamt}})</a>
    <a class="btn dark grow" href="/arbeiten" style="flex:1 1 0;min-width:0"><img src="/bild/wartung.png" alt="" style="width:34px;height:34px;margin-left:-6px"> Offene Arbeiten ({{arbeiten_offen}})</a>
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
  <div class="f" style="font-size:14px;font-weight:600">Kategorie</div>
  <div class="seg">
    <label><input type="radio" name="kategorie" value="selbst" {% if kat=='selbst' %}checked{% endif %} onchange="umschalten()"><span>Selbstfahrend</span></label>
    <label><input type="radio" name="kategorie" value="fzg" {% if kat=='fzg' %}checked{% endif %} onchange="umschalten()"><span>PKW/LKW</span></label>
    <label><input type="radio" name="kategorie" value="anh" {% if kat=='anh' %}checked{% endif %} onchange="umschalten()"><span>Anhänger</span></label>
    <label><input type="radio" name="kategorie" value="anbau" {% if kat=='anbau' %}checked{% endif %} onchange="umschalten()"><span>Anbaugerät</span></label>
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
  var k = document.querySelector('input[name=kategorie]:checked').value;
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
    return page(FORM, m=None, kat="selbst", titel="Neue Maschine", zurueck="/", oel=None)

@app.route("/m/<int:mid>/bearbeiten", methods=["GET", "POST"])
def bearbeiten(mid):
    m = db().execute("SELECT * FROM maschine WHERE id=?", (mid,)).fetchone() or abort(404)
    if request.method == "POST":
        db().execute("UPDATE maschine SET name=?,kategorie=?,kennzeichen=?,nummer=?,typ=?,notiz=?,kd_intervall=?,kd_monate=?,kd_datum=?,tuev=? WHERE id=?",
                     form_daten() + intervall_daten() + (mid,))
        oel_speichern(mid, form_daten()[1])
        db().commit()
        return redirect(f"/m/{mid}")
    return page(FORM, m=m, kat=m["kategorie"], titel="Bearbeiten", zurueck=f"/m/{mid}", oel=oel_zeile(mid))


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
  <img src="/apple-touch-icon.png" alt="">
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
      <img src="/bild/kd_faellig.png" alt="" style="position:absolute;left:8px;top:10px;width:42px;height:42px">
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
    <h2 class="row" style="gap:8px"><img src="/bild/wartung_maschinen.png" alt="" style="width:34px;height:34px">Wechsel</h2>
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
