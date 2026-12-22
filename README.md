# <img src="icon.png" width="40" align="center"> Comexio Integration für Home Assistant

🌍 *[🇬🇧 Read this in English](#-english)*

[![GitHub release (latest by date)](https://img.shields.io/github/v/release/kayl-codes/homeassistant-comexio?style=plastic)](https://github.com/kayl-codes/homeassistant-comexio/releases)
[![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=plastic)](https://github.com/hacs/integration)
[![Project Stage](https://img.shields.io/badge/project%20stage-development-yellow.svg?style=plastic)](#)
[![GitHub all releases](https://img.shields.io/github/downloads/kayl-codes/homeassistant-comexio/total?style=plastic)](https://github.com/kayl-codes/homeassistant-comexio/releases)

[![GitHub commits since latest release](https://img.shields.io/github/commits-since/kayl-codes/homeassistant-comexio/latest?style=plastic)](https://github.com/kayl-codes/homeassistant-comexio/commits/master)
[![GitHub commit activity](https://img.shields.io/github/commit-activity/m/kayl-codes/homeassistant-comexio?style=plastic)](https://github.com/kayl-codes/homeassistant-comexio/graphs/commit-activity)
[![GitHub Workflow Status](https://img.shields.io/github/actions/workflow/status/kayl-codes/homeassistant-comexio/ci.yml?style=plastic)](https://github.com/kayl-codes/homeassistant-comexio/actions)

Diese Custom Integration bindet **Comexio IO-Server** nahtlos und lokal in Home Assistant ein. Sie wurde entwickelt, um eine performante, echtzeitfähige Brücke zwischen der Comexio-Logikwelt und Home Assistant zu schlagen. Der Fokus liegt auf rasanter Geschwindigkeit (Local Push) und einer vollständig automatisierten, intelligenten Verwaltung der Schnittstelle.

## ❤️ Support
Diese Integration wird aktiv in meiner Freizeit gewartet und weiterentwickelt.

Wenn sie dir geholfen hat, freue ich mich über deine Unterstützung für laufende Entwicklung, Bugfixes, Kompatibilitätsupdates und neue Features:

- ❤️ GitHub Sponsors: https://github.com/sponsors/kayl-codes
- ☕ Buy Me a Coffee: https://buymeacoffee.com/kayl74

Jede Unterstützung wird sehr geschätzt. Danke!

## ✨ Kern-Features

- ⚡ **Echtzeit-Status (Local Push):** Nutzt Home Assistant Webhooks und dynamisch generierte LUA-Skripte in Comexio. Statusänderungen von Ein-/Ausgängen und Merkern werden ohne Verzögerung (Polling) an Home Assistant gepusht.
- 🤖 **Smartes Web-IO Lifecycle Management:** Erkennt fehlende Webhooks in Comexio automatisch und bietet im HA-Dashboard an, diese anzulegen, zu reparieren oder zu bereinigen.
- 🔄 **Deep Delta-Sync:** Ändert sich ein Name oder Typ in Comexio, aktualisiert ein intelligenter Abgleich *nur* die betroffenen Befehle (Delta), ohne bestehende Logikpläne zu zerstören.
- 🛠️ **Integrierte Reparatur-Dialoge (HA Repairs):** Bei Unstimmigkeiten zwischen HA und Comexio erstellt die Integration interaktive Reparatur-Vorschläge direkt im HA-Dashboard.
- 📴 **Offline-Extension-Erkennung:** Geht ein Comexio-Erweiterungsmodul offline, werden alle zugehörigen Entitäten und das Sub-Device automatisch aus der HA-Geräteliste entfernt. Ein Diagnose-Sensor am Hub-Device zeigt, welche Module gerade offline sind.
- 🧩 **Funktionsplan-Verwaltung & Backups:** Comexio-Funktionspläne (Logikpläne) direkt aus HA verwalten — Merker mit Web-IO-Befehlen verdrahten, Plan-Layouts sortieren und jeden Plan auf einen automatisch erfassten Backup-Snapshot zurücksetzen (Versionierung je Plan wie in SharePoint).
- 🖼️ **Live-Logikplan-Vorschau:** Ein interaktives SVG-Diagramm jedes Funktionsplans im Original-Layout von Comexio Studio, mit Live-Drahtfarben, Suche und Debug-Konsole — dazu ein experimenteller Verdrahtungs-Check und ein Signalfluss-Diagramm.
- 🔐 **Nur-Lese- & Trigger-Merker:** Markiere einen Merker mit `[RO]`, um ihn als reinen Nur-Lese-Sensor statt als beschreibbaren Switch/Number bereitzustellen — schützt sicherheitskritische Werte vor versehentlichem Überschreiben, durchgesetzt sowohl auf Entitäts-Ebene als auch im `set_value`-Service. Mit `[TRIG]` (oder dem Legacy-Alias `[TP]`) wird daraus stattdessen eine einmalig auslösende „virtuelle Taster"-Entität; der Merker setzt sich selbst über einen dediziert automatisch verwalteten `HA - TRIGGER`-Funktionsplan zurück, keine manuelle Verdrahtung nötig.
- 🩺 **Web-IO Bereichs-Wächter:** Eine nächtliche Prüfung (plus ein Button zum manuellen Auslösen) gleicht Min/Max aller passend zuordenbaren analogen Web-IO-Befehle mit der Live-Konfiguration von Comexio ab und korrigiert automatisch jede Abweichung, inklusive Zusammenfassungs-Benachrichtigung über geprüfte/korrigierte/fehlgeschlagene/ausgeschlossene Befehle.
- 🏷️ **Stabile Entity-IDs:** Entity-IDs werden aus der technischen Adresse gebildet (`switch.iosrv1_m12`, `binary_sensor.iosrv1_iox1_ai7`), eine Umbenennung eines Merkers oder IOs in Comexio ändert also nur den Anzeigenamen. Bestehende Installationen können per Reparatur-Issue oder Button **Entity-IDs korrigieren** umstellen — Verlauf und Statistiken bleiben erhalten.
- 🔒 **Sichere Authentifizierung:** Volle Unterstützung für das moderne RSA-Login-Verfahren (v11) für administrative Aufgaben sowie Basic Auth für Standard-API-Aufrufe.

## 📦 Unterstützte Entitäten

| Plattform | Comexio Quelle | Features |
| :--- | :--- | :--- |
| `sensor` | Analoge IOs (QI, TL, AI), Smart-Meter-Messwerte | Automatische Erkennung von Temperatur (°C), Leistung (W), Strom (A), etc. via `$ioTypes`. Messwerte der Smart Meter (Gen1/Gen2) werden Sensoren für Energie (Wh, kWh; State-Class `total`, direkt im Energie-Dashboard nutzbar), Scheinleistung (VA) und Blindleistung (var), sofern Comexio sie als nie beschrieben markiert (`IntIsOutput` 0); bei Firmware, deren IO-Zeilen kein `IntIsOutput` liefern, bleiben sie in der Reparatur **IOs ohne Entität** (#196). |
| `binary_sensor` | Digitale Eingänge | Auto-Erkennung von Bewegungsmeldern, Fenster- und Türkontakten anhand des Namens. |
| `switch` | Digitale Ausgänge (Q) & Merker | Schaltet physische Relais (als Steckdose/Outlet klassifiziert) und digitale Merker. Ein IO, den Comexio als nie beschrieben markiert (`IntIsOutput` 0: Smart-Meter-Messwerte, PIR, Panik), ist immer nur lesbar, egal was sein Kennzeichen sagt — Q1–Q3 des Smart Meters sind Blindleistung, keine Relais. |
| `number` | Analoge Merker | Setzt Sollwerte (Setpoints) mit automatischer Bereichsprüfung (z. B. Temp-Soll). |
| `sensor` / `binary_sensor` | Nur-Lese-Merker (`[RO]`) | Analoge/digitale Merker mit `[RO]`-Tag werden als reine Nur-Lese-Sensoren statt als beschreibbare `number`/`switch`-Entitäten bereitgestellt. |
| `sensor` / `binary_sensor` | Quickbus-Geräte (Multitouch, Bewegungsmelder, ...) | Jeder IO eines Quickbus-Geräts (Gesten, Taster, Helligkeit, LED-Kanäle, ...) als Nur-Lese-Entität an einem eigenen HA-Gerät (`<Instanz> QB - <Gerät>`, verbunden über seine Host-Extension). Die unter **Als QB-Cluster-Pläne verwaltete Quickbus-Geräte** (Optionen; bis zur ersten Änderung alle Geräte) gewählten Geräte erhalten ihre Web-IO-Befehle in der Klasse `<Name> [QB]`, verdrahtet in verwaltete Logikpläne `<Präfix> - QB [<Geräte-ID>,...]` — Geräte stapeln sich in einer Spalte (mit einer Leerzeile Abstand), solange sie hineinpassen; ein Plan hat so viele Spalten, wie die Einstellung Paare pro Plan erlaubt (50/100/150 → 1/2/3), mit Audit und Reparatur wie bei den IO-Cluster-Plänen. Ein nicht gewähltes Gerät erhält keinen Web-IO-Befehl und meldet keine Werte; ist kein Gerät gewählt, entfällt auch die Klasse `[QB]`. Standardmäßig an (**Quickbus-Geräte (Multitouch, Bewegungsmelder, ...) als Entitäten anlegen**); nur lesend: die Comexio-API lehnt Schreibzugriffe auf Quickbus-IOs ab — um einen Quickbus-Eingang aus HA zu steuern, in Comexio einen Merker daran verdrahten. |
| `event` | Doorstation | Ein Klingel-Ereignis je Klingeltaster `DI1`–`DI3` am Gerät der Erweiterung der Doorstation, neben dem Binärsensor des Tasters. Es klingelt (`ring`) bei jedem Webhook-Push, der den Taster als gedrückt meldet; ein Poll oder ein eigener Schreibvorgang von HA klingelt nie. |
| `image` | Doorstation | Zwei Bilder je Doorstation am Gerät ihrer Erweiterung: **Letztes Klingelbild** und **Letztes Bewegungsbild**, das neueste Bild, das die Doorstation bei einem Klingeln (`DI1`–`DI3`) oder bei Bewegung (`PIR1`) gespeichert hat. Der Zustand ist der Zeitpunkt des Bildes (aus dem Dateinamen, gelesen als Ortszeit der Home-Assistant-Installation), sodass eine Automatisierung auf ein neues Bild reagieren und eine Karte es zeigen kann; ohne gespeichertes Bild ist der Zustand unbekannt. Die Liste der gespeicherten Bilder wird beim Start der Integration gelesen, alle 5 Minuten und etwa 5 Sekunden nach einem Klingel- oder Bewegungs-Push (erneut alle 10 Sekunden, insgesamt dreimal, solange das neue Bild dieser Art noch nicht gelistet ist; der Push setzt die Klingeltaste bzw. den Bewegungsmelder als importierten IO voraus, sonst findet das 5-Minuten-Lesen das Bild); solange die Erweiterung offline ist, wird nichts gelesen. Ein Bild wird einmal gelesen und behalten, bis ein neueres gelistet ist. An einer echten Doorstation noch nicht geprüft: wie lange sie nach dem Ereignis zum Speichern des Bildes braucht und ob ihre Uhr die Ortszeit zeigt.
| `media source` | Doorstation | **Doorstation pictures** im Medienbrowser (**Medien** > **Medien durchsuchen**): ein Ordner je Doorstation (`<Erweiterung> (<Instanz>)`), angeboten, solange die Doorstation bekannt und ihre Erweiterung online ist, mit ihren 20 neuesten Klingel- und Bewegungsbildern, das neueste zuerst, je mit Vorschaubild. Home Assistant behält nichts: Die Liste und jedes Bild werden beim Durchsuchen von der Doorstation gelesen. Diese Zugriffe laufen je Integrationseintrag nacheinander, zusammen mit denen der Kamera und der Bild-Entities (Comexio bedient immer nur eine Anfrage), die Vorschaubilder eines Ordners laden also nacheinander, und ein Vorschaubild kann hinter den vorderen warten; eine Anfrage, vor der schon 40 andere warten, wird sofort abgewiesen („Too many gallery reads already wait for a place“), und ein Ordner, der nicht binnen 20 Sekunden gelistet ist, zeigt einen Fehler (erneut öffnen). Die Links der Vorschaubilder sind für die durchsuchende Verbindung signiert und eine Stunde gültig: Wer einen solchen Link hat, kann dieses eine Bild bis zum Ablauf laden. An einer echten Doorstation noch nicht geprüft: Die Zeitgrenzen (20 Sekunden je Ordner, 30 Sekunden je Vorschaubild) sind Schätzwerte, ebenso wie viele Bilder die Doorstation gleichzeitig ausliefert.
| `camera` | Doorstation | Eine Kamera je Doorstation am Gerät ihrer Erweiterung (`<Instanz> EXT - <Erweiterung>`), neben deren IOs. Sie liest den Stream direkt von der Doorstation (`http://<Doorstation-IP>/proxy/cam/1/`, ohne Login; die IP stammt aus den Einstellungen der Erweiterung am IO-Server) und reicht ihn als Live-Bild weiter; das Standbild ist das erste Bild desselben Streams. Solange ein Live-Bild offen ist, kommen Standbilder (Snapshot-Dienst, Benachrichtigungen) über den IO-Server, wie beim zweiten Betrachter. Ohne verwertbare IP (`local`, ein Hostname, leer) oder solange die Doorstation nicht antwortet, fällt sie auf Standbilder über den IO-Server zurück (dort erstes Bild des Streams, kein Live-Bild). Bekannt aus dem Konfigurations-Poll: Ein fehlgeschlagenes Lesen oder eine Seite ohne Doorstation behält die bekannten Kameras (nach 3 leeren Polls in Folge nicht verfügbar). |
| `sensor` / `binary_sensor` | 1-Wire-Sensoren (Temperatur, Feuchte, ...) | Aktive 1-Wire-Sensoren als Nur-Lese-Entitäten am Gerät `<Instanz> 1-Wire`, benannt nach Adresse und Comexio-Namen (`OT1 Küche`). Werte kommen nur per Push; welche Sensoren ausgelassen werden, siehe [1-Wire-Sensoren](#-1-wire-sensoren). Standardmäßig an (**1-Wire-Sensoren (Temperatur, Feuchte, ...) als Entitäten anlegen**). |
| `binary_sensor` (Diagnose, Problem) | Integration | `1-Wire-Problem` (Gerät 1-Wire) — an, solange ein 1-Wire-Sensor einen Lesefehler meldet, am Bus nicht gefunden wird oder im 1-Wire-Monitor fehlt; die Adressen je Art (`read_error`, `not_found`, `missing`) als Attribute. Aktualisiert mit dem Konfigurations-Poll (Scan-Intervall). |
| `switch`/`number`/`sensor`/`binary_sensor`/`cover`/`light` | KNX-Objekte (Opt-in) | Siehe die **[Anleitung KNX-Objekte](docs/KNX.md#-deutsch)** — automatische Einheiten-/Device-Class-Erkennung, Dimmer-/Jalousie-Unterstützung (`cover`/`light`) und DPT-basierte Klassifizierung. |
| `button` | Trigger-Merker (`[TRIG]` / `[TP]`) | Einmalig auslösende „virtuelle Taster"-Entität für Trigger-markierte Merker; der Merker setzt sich selbst über einen dediziert automatisch verwalteten `HA - TRIGGER`-Funktionsplan zurück. |
| `button` | Tastendruck-IOs | Ein beschreibbarer IO-Ausgang (kein Quickbus-IO), den Comexio direkt nach einer 1 selbst auf 0 zurücksetzt, ist ein Tastendruck und kein Schalter: `Next1`, `Prev1`, `Play1`, `Pause1`, `Toggle1` des Multiroom-Servers, `DisplayOn1` eines Touchpanels und `Screenshot1` einer Doorstation. Das Drücken schreibt genau eine 1; das Zurücksetzen übernimmt Comexio selbst, ein Eintrag im Funktionsplan ist nicht nötig. Der Button hat keinen eigenen Zustand. Ein früherer `switch` eines solchen IOs wird beim nächsten Start entfernt, Automationen, die ihn nutzten, müssen stattdessen `button.press` aufrufen. |
| `button` | System-Funktionen | Manueller "Smart-Sync" Abgleich und Abbruch direkt aus der HA-Geräteansicht. **Werte aktualisieren** liest die Live-Werte von Merkern, KNX-Objekten und IOs einmal ohne den vollständigen Poll (etwa 2 s); die Taste ist während des Lesens nicht verfügbar, und das Aktivitätsprotokoll hält das Ende mit Dauer und Anzahlen fest. |
| `select` | Funktionspläne | Listet alle Comexio-Funktionspläne; dient als Standard-Ziel für die Funktionsplan-Actions. |
| `sensor` (Diagnose) | Integration | `Offline Extensions` — zeigt, wie viele Erweiterungsmodule gerade offline sind, und listet deren Namen als State-Attribut. |
| `sensor` (Diagnose) | Integration | `Backups` (Gerät „Function plans“) — Gesamtzahl der gespeicherten Plan-Snapshots, Details je Plan als State-Attribute. |
| `sensor` (Diagnose) | Integration | `Backups (gelöschter Pläne)` (Gerät „Function plans“) — Anzahl der Snapshots, deren Plan es in Comexio nicht mehr gibt (gelöscht oder umbenannt), die Pläne als State-Attribut. |
| `sensor` | Funktionspläne | Je Plan einer (`sensor.iosrv1_fub19`, benannt nach dem Plan) — Laufzustand `Läuft` / `Gestoppt`, bzw. `Startet…` / `Stoppt…`, solange HA den Plan selbst startet oder stoppt. |
| `binary_sensor` (Diagnose) | Integration | `Problem verwaltete Pläne` (Gerät „Function plans“) — an, solange ein überwachter Logikplan nicht läuft; die gestoppten Pläne (mit `auto_start_suspended`) und der Zeitpunkt der letzten Watchdog-Prüfung (`last_check`) als State-Attribute. Siehe [Logikplan-Watchdog](#logikplan-watchdog). |
| `switch` (Konfiguration) | Integration | `Plan Auto-Start (HA-Pläne)` / `(User-Pläne)` (Gerät „Function plans“) — starten einen gestoppten überwachten Plan selbst wieder. |
| `sensor` (Diagnose) | Integration | `Bus Workload` — interne Comexio Bus-/CPU-Auslastung in %, unabhängig alle 10 s abgefragt. |
| `binary_sensor` (Diagnose) | Integration | `SD Card Present` — ob der Comexio-Server aktuell eine SD-Karte meldet. |
| `sensor` (Diagnose) | Integration | `Freier Speicher` — freier Platz im internen Speicher des Comexio in %, mit der Konfigurationsabfrage (Abfrageintervall) aktualisiert. |
| `sensor` (Diagnose) | Integration | `Letzter Start` — wann das Comexio-System zuletzt gestartet ist (aus seiner Laufzeit), alle 5 min abgefragt. |
| `sensor` (Diagnose) | Integration | `Verbindung` — Zustände `https`, `http`, `certificate_changed`, angezeigt als `HTTPS` (verschlüsselt, das gepinnte Zertifikat), `HTTP` (Comexio bietet kein HTTPS an: unverschlüsselt) oder `Zertifikat geändert` (Comexio zeigt ein anderes als das gepinnte Zertifikat; bis du in der Reparatur entscheidest, wird nichts gesendet). Der gepinnte und, solange die Reparatur offen ist, der angebotene SHA-256-Fingerabdruck als Attribute. Nicht verfügbar, solange die Integration nicht geladen ist — etwa nach einem Neustart, der auf ein geändertes Zertifikat traf. Siehe [Verschlüsselte Verbindung](#-verschlüsselte-verbindung-https). |
| `sensor` (Diagnose) | Integration | `API-Schreibfehler` — zählt die Werte, die HA seit dem Start von HA oder dem Neuladen der Integration nicht an Comexio schreiben konnte (Marker, KNX-Objekte, Ausgänge; gleich auf welchem Weg, `/api/` oder Admin-Sitzung); der Zähler beginnt danach wieder bei 0. Das Attribut `last_failures` nennt Zeitpunkt, Ziel und Fehlerklasse (etwa `ComexioConnectionError (ServerDisconnectedError)`: Comexio hat die Verbindung geschlossen) der letzten drei. Einen Schreibbefehl über `/api/`, den Comexio binnen einer halben Sekunde durch Schließen der Verbindung verworfen hat, sendet HA bis zu dreimal erneut, solange sich HAs Wert des Ziels inzwischen nicht geändert hat und die Verbindungseinstellungen gleich geblieben sind; ein Schreibbefehl, der umschaltet, auslöst oder relativ bewegt (Trigger-Marker, Taster, KNX-Bewegungsschritt), wird nur einmal gesendet. `retries` zählt diese zusätzlichen Sendungen, `recovered_by_retry` die dadurch geretteten Schreibbefehle (ein geretteter Schreibbefehl ist kein Fehler und wird nicht gezählt). |
| `binary_sensor` (Diagnose, Problem) | Integration | `Zeitserver-Setting` — an, solange Comexio seine Uhr nicht von einem Zeitserver stellt (deaktiviert oder kein Server eingetragen); eine falsche Uhr bringt Zeitglieder und Zeitpläne in den Logikplänen durcheinander. Aus heißt nur, dass ein Server eingetragen ist, nicht dass Comexio ihn erreicht. Wird mit der Konfigurationsabfrage (Abfrageintervall) aktualisiert. |
| `update` (Diagnose) | Integration | `Firmware` — je eine pro Erweiterungsmodul plus für den IO-Server-Grundbaustein, zeigt installierte/verfügbare Firmware-Version. Reine Anzeige (kein Install-Button). |
| `update` | Integration | `Comexio OS` (Hub-Gerät) — installierte und angebotene Comexio-OS-Version mit den Release Notes; installiert auf Wunsch, optional nach einem Konfigurations-Backup. Siehe [Comexio-OS-Updates](#comexio-os-updates). |
| `sensor` (Diagnose) | Integration | `Letztes Konfigurations-Backup` — Zeitpunkt des letzten Konfigurations-Backups vor einem Comexio-OS-Update; die Attribute nennen Pfad, Größe und OS-Version. |
| `button` (Konfiguration) | Integration | `Web-IO Range Check` — löst die nächtliche Analog-Min/Max-Bereichsprüfung manuell auf Abruf aus. |
| `button` (Konfiguration) | Integration | `Entity-IDs korrigieren` — stellt bestehende Entitäten auf die stabilen, adressbasierten Entity-IDs um. Verlauf und Statistiken ziehen mit um; Automationen, Skripte und Dashboards werden nicht umgeschrieben. |
| `button` (Konfiguration, standardmäßig deaktiviert) | Integration | `Deinstallations-Bereinigung` — legt ein Reparatur-Issue an, das entfernt, was die Integration in Comexio angelegt hat: alles oder nur den Merker-/IO-/KNX-/Quickbus-/1-Wire-Teil (verwaltete Logikpläne, Web-IO-Geräte und -Klassen). KNX setzt zusätzlich die Titel der KNX-Brücken-Merker zurück, sodass sie wieder frei sind; der gemeinsame `HA - TRIGGER`-Plan wird nur komplett entfernt, wenn er keine Trigger-Paare einer anderen Kategorie enthält. Gelöscht wird erst nach Bestätigung im Reparatur-Dialog; Fortschritt und Zusammenfassung erscheinen als Benachrichtigungen. |

📖 **[Unterstützte Hardware →](docs/SUPPORTED_HARDWARE.md#-deutsch)** — welche Erweiterungen und Quickbus-Geräte getestet sind und was noch nicht funktioniert.

<!-- ha-marketplace:exclude-start -->

## 🚀 Installation

### Option 1: Marketplace / HACS (Empfohlen)
Die Integration ist im Standard-Katalog des Marketplace (Home Assistant 2026.11 und neuer) und von HACS (2026.10; ältere Home-Assistant-Versionen werden nicht unterstützt).

[![Öffne deine Home-Assistant-Instanz und dieses Repository im Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=kayl-codes&repository=homeassistant-comexio&category=integration)

Oder von Hand:
1. Gehe zu **Einstellungen** > **Marketplace** (unter 2026.10: **HACS** > **Integrationen**).
2. Suche nach **Comexio** und öffne die Seite.
3. Lade sie herunter und starte Home Assistant neu.

Hast du sie früher als benutzerdefiniertes Repository hinzugefügt, musst du nichts ändern: Updates kommen weiter auf demselben Weg.

### Option 2: Manuell
1. Lade dir das Repository als ZIP herunter.
2. Kopiere den Ordner `comexio` in dein `custom_components` Verzeichnis von Home Assistant.
3. Starte Home Assistant neu.

<!-- ha-marketplace:exclude-end -->

## ⚙️ Konfiguration (Setup)

1. Gehe in Home Assistant zu **Einstellungen > Geräte & Dienste**.
2. Klicke unten rechts auf **Integration hinzufügen** und suche nach **Comexio**.
3. Fülle die Verbindungsdaten aus:
   - **Host:** IP-Adresse oder Hostname deines Comexio-Servers. Vorbelegt mit einem als `comexio.<domain>` gefundenen Server, der noch nicht eingerichtet ist; ein bereits eingerichteter Server wird abgewiesen.
   - **Benutzername / Passwort:** Deine Zugangsdaten für die Weboberfläche (Admin).
   - **API User / Pass (Optional):** Für schnellere API-Aufrufe via Basic Auth.
4. **Ignore-Listen (optional):** Ist der Import von Markern oder KNX-Objekten eingeschaltet, fragt ein zweiter Schritt, welche Marker- bzw. KNX-Objekt-IDs ausgelassen werden — keine Entität, kein Web-IO-Command, keine Logikplan-Verbindung. Felder leer lassen, um alles zu importieren; die Listen lassen sich später in den Optionen ändern.
5. Nach dem Setup meldet sich die Integration in Comexio an und lädt die Konfiguration herunter.

> [!TIP]
> **Verbindungsdaten nachträglich ändern:** Wenn sich IP-Adresse oder Passwörter ändern, musst du die Integration **nicht** neu einrichten. Öffne die Integration unter *Einstellungen → Geräte & Dienste → Comexio → ⋮ → Neu konfigurieren* und passe Host, Benutzername und Passwörter direkt an. Felder für Passwörter leer lassen bedeutet "bestehendes Passwort beibehalten".
>
> **Admin-Passwort in Comexio geändert:** Lehnt Comexio die gespeicherten Admin-Zugangsdaten einer bestehenden Integration ab — beim Start der Integration oder bei einer Abfrage —, zeigt Home Assistant unter *Einstellungen → Geräte & Dienste* die Aufforderung *Comexio erneut anmelden*. Dort den aktuellen Benutzernamen und das Passwort eingeben. Bis dahin ruht die Konfigurationsabfrage, und die Integration versucht die abgelehnten Zugangsdaten nicht erneut — nur ein Neustart von Home Assistant oder ein Neuladen der Integration versucht sie noch einmal und fordert erneut zur Anmeldung auf, wenn Comexio sie weiter ablehnt. Beim erstmaligen Hinzufügen der Integration erscheint bei abgelehnten Zugangsdaten stattdessen eine Fehlermeldung im Einrichtungsformular.

> [!NOTE]
> **Einstellungen (⚙️)** — Über das Zahnrad-Icon der Integration erreichst du nicht-sicherheitskritische Optionen: Namensschemas für Entities, Import-Flags, Poll-Intervall, Webhook-Adresse, Benachrichtigungen, Rollladen-Schlüsselwörter, verwaltete Logikpläne (Präfix, Größe, IO-Erweiterungen, Quickbus-Geräte), Ignorier-Listen, Aufbewahrung verwaister Backups sowie Busauslastungs- und Logikplan-Watchdog.

📖 **[Vollständige Konfigurationsanleitung mit Screenshots →](docs/CONFIGURATION.md)**

> [!TIP]
> **Initial Setup:** Wenn die Integration das erste Mal startet, wird sie im Home Assistant Reparatur-Menü ("Repairs") vorschlagen, die Web-IO Geräteklasse in Comexio automatisch anzulegen. Bestätige dies, um die volle Webhook-Funktionalität zu aktivieren!

## 🧠 Smart Lifecycle Management (Wie es funktioniert)

Die Integration verwaltet die Schnittstelle zu Comexio komplett autonom. Das System besteht aus drei Phasen:

### 1️⃣ Periodischer Audit (Konsistenzprüfung)
Der *Data Update Coordinator* prüft im Hintergrund regelmäßig, ob die Konfiguration in HA noch zu 100 % mit den angelegten Web-IO Befehlen in Comexio übereinstimmt.

### 2️⃣ Erkennung von Abweichungen (Mismatches)
Wenn du in Comexio Logik anpasst, erkennt HA das sofort und klassifiziert den Fehler:
- ➕ **Missing:** Ein IO/Merker existiert, hat aber noch keinen Webhook in Comexio.
- ✏️ **Rename:** Ein Name wurde in Comexio geändert, aber der Webhook heißt noch alt.
- 🔧 **Type Mismatch:** Ein Typ (Digital/Analog) hat sich geändert.
- 🗑️ **Orphan:** Ein Webhook verweist auf ein Gerät, das längst gelöscht wurde.
- 🌐 **IP Mismatch:** Die IP deines HA-Servers hat sich geändert.

### 3️⃣ Manuelle Reparatur (Delta Sync)
Anstatt blind alles zu überschreiben (und dabei womöglich deine Comexio-Logik zu beschädigen), erstellt HA ein **Reparatur-Issue**.
Du kannst dann per Klick entscheiden, ob du einen **Full Sync** oder einen **gezielten Delta-Sync** (z.B. "Nur Waisen löschen") durchführen möchtest. Die Integration pausiert zwischen den Schreibvorgängen (`asyncio.sleep`), um den Comexio-Server nicht zu überlasten.

### Start in zwei Stufen
Home Assistant wartet nicht auf den vollständigen Konfigurations-Poll, der gegen einen langsamen Comexio etwa 20 s dauert. Die erste Stufe meldet sich an, lädt die Konfiguration, die Comexio zuletzt geliefert hat, und liest die Live-Werte von Merkern, KNX-Objekten und IOs einmal, sodass die Entitäten mit Werten erscheinen (gemessen: Home-Assistant-Start 21,4 s → etwa 6 s). Der vollständige Poll folgt im Hintergrund. Bis er die Konfiguration gelesen hat, verweigern der Sync, Restores und die Dienste, die auf den Funktionsplänen arbeiten, mit einer Meldung; die Entitäten zeigen die gespeicherten Werte und nehmen Webhook-Pushes an. Hat sich die Konfiguration seit dem Speichern geändert, lädt der Eintrag einmal neu, diesmal mit dem Poll vorweg. Ohne gespeicherte Konfiguration und nach einem Neuladen, das die Integration selbst auslöst (Sync, Restore, geänderte Optionen), läuft der vollständige Poll wie bisher vorweg. Die Taste **Werte aktualisieren** liest die Live-Werte jederzeit erneut, ohne den vollständigen Poll.

## 📴 Offline-Extension-Erkennung

Wenn ein Comexio-Erweiterungsmodul (z. B. ein RC- oder UD-Bus-Gerät) offline oder nicht erreichbar ist, erkennt die Integration das automatisch beim nächsten Coordinator-Poll und handelt wie folgt:

1. **Entitäten entfernt:** Alle Sensoren, Schalter und Binär-Sensoren des Moduls werden aus der HA Entity Registry entfernt.
2. **Sub-Device entfernt:** Das Sub-Device des Moduls verschwindet aus der HA-Geräteliste — keine veraltete "Nicht verfügbar"-Karte.
3. **Diagnose-Sensor aktualisiert:** Der `Offline Extensions`-Sensor am Hub-Device erhöht seinen Zähler und listet die Namen der Offline-Module im `extensions`-Attribut.

Kommt das Modul wieder online, stellt ein Reload der Integration (*Einstellungen → Geräte & Dienste → Comexio → ⋮ → Neu laden*) alle Entitäten und das Sub-Device automatisch wieder her.

> [!NOTE]
> Die Erkennung basiert auf dem `Identifier`-Feld der Comexio-API. Ein Online-Modul liefert eine Seriennummer (z. B. `8505-2057-2326`), ein Offline-Modul nur den Geräte-Code ohne Bindestriche (z. B. `5010`).

**Eine Umbenennung eines Erweiterungsmoduls** in Comexio wird ebenfalls automatisch nachgezogen: dieselbe stabile Seriennummer erkennt die Umbenennung beim nächsten HA-Neustart, und die `unique_id`s der betroffenen Entitäten sowie Geräte-Identifier/-Name werden direkt angepasst — `entity_id`s und Statistik-Historie bleiben erhalten, statt neue, verwaiste Entitäten anzulegen.

## 📊 Busauslastungs-Überwachung

Die Integration fragt die interne Comexio Bus-/CPU-Auslastung (`Bus Workload`-Sensor, in %) und den SD-Karten-Status (`SD Card Present`) unabhängig vom Haupt-Coordinator alle 10 Sekunden ab — schnell genug, um kurze Lastspitzen zu erfassen, ohne auf das reguläre Audit-Intervall zu warten.

Die Integration liefert bewusst nur den Rohwert; eine "überlastet"-Schwelle oder Alarmlogik ist nicht fest einprogrammiert. Dafür sind Home Assistants eigene Bordmittel gedacht — sie behandeln Entprellung/Hysterese bereits korrekt:

- **Alarm bei anhaltender Überlast** — ein `numeric_state`-Trigger mit `for:`-Dauer auf `sensor.comexio_<server>_bus_workload`:
  ```yaml
  trigger:
    - trigger: numeric_state
      entity_id: sensor.comexio_<server>_bus_workload
      above: 80
      for: "00:01:00"
  action:
    - action: notify.persistent_notification
      data:
        title: "Comexio Busüberlastung"
        message: "Die Busauslastung liegt seit über einer Minute über 80 %."
  ```
- **Schwellwert ohne Zeitkomponente** — ein `Schwellenwert`-Helper (*Einstellungen → Geräte & Dienste → Helfer → Helfer erstellen → Schwellenwert*), der auf den Sensor zeigt, liefert einen fertigen `binary_sensor` mit eingebauter Hysterese.

## 🔧 Firmware-Updates der Erweiterungen

Comexio kann jedes Erweiterungsmodul am lokalen Bus auf verfügbare Firmware-Updates prüfen — warnt aber, dass dieser Check kurzzeitig die Ausgänge der Module unterbrechen kann. Die Integration fragt ihn deshalb nie nach einem festen Zeitplan ab. Stattdessen wird die bereits getrackte IO-Server-Softwareversion genutzt (`Version`-Diagnose-Sensor): Ändert sich diese Version, läuft der Erweiterungs-Firmware-Check genau einmal, beim nächsten nächtlichen Zeitfenster (04:00) — ein Update des Grundbausteins macht ein passendes Firmware-Update der Erweiterungen wahrscheinlich, damit wird das ohne unbeaufsichtigtes Risiko im Normalbetrieb erfasst.

Die Ergebnisse erscheinen als je eine `update.*`-Entität pro Erweiterungsmodul (im jeweiligen Erweiterungs-Device) sowie eine für den IO-Server-Grundbaustein selbst, jeweils mit installierter/verfügbarer Firmware-Version über die HA-Standard-`update`-Entität (sichtbar in *Einstellungen → Verfügbare Updates*). Diese sind reine Anzeige — der Install-Aufruf von Comexio ist nicht angebunden, ein gefundenes Update wird weiterhin über die Comexio-Admin-Oberfläche eingespielt.

Ein Konfigurations-Button **„Firmware jetzt prüfen“** erzwingt die Prüfung sofort, unabhängig vom Versions-Gate (das zugrunde liegende Risiko bleibt aber bestehen — dieselbe kurze Ausgangs-Unterbrechung, vor der Comexio warnt). Damit lassen sich die `update.*`-Entitäten sofort testen, statt auf Versionswechsel und Nachtfenster zu warten.

### Comexio-OS-Updates

Die Integration fragt Comexio montags bis freitags um 08:00, 12:00, 16:00 und 20:00 Uhr sowie einmal fünf Minuten nach dem Start nach der angebotenen OS-Version. Beta-Versionen und ältere Versionen werden ignoriert. Das Ergebnis ist die `update`-Entität **Comexio OS** am Hub-Gerät (sichtbar unter *Einstellungen → Updates*): Sie zeigt die installierte und die angebotene Version und die Release Notes der Comexio-[Download-Seite](https://www.comexio.com/firmware-download/), oder „No Update Infos“, wenn diese nicht lesbar sind. Bis die erste Prüfung gelaufen ist, ist die angebotene Version unbekannt.

Die Entität kann die Version auch installieren; das geschieht genau einmal und nur, wenn du die Installation wählst. Setze im Installations-Dialog den Haken **Backup**, um vorher die Konfiguration von Comexio zu sichern (siehe unten). Die Erweiterungsmodule werden dabei nicht mit aktualisiert. Während Comexio installiert, zeigt die Entität den Fortschritt:

| Fortschritt | Bedeutung |
|---|---|
| 25 % | Comexio hat den Auftrag angenommen und installiert |
| 26–74 % | Comexio meldet einen neuen Fortschrittstext: Jeder rückt den Balken um einen Teil des Rests vor (eine Schätzung, die Zahl der Schritte ist nicht bekannt; nie über 74 %) |
| 75 % | Comexio antwortet nicht: Es startet neu |
| 99 % | Comexio antwortet wieder; die Version ist noch zu prüfen |
| 100 % | Comexio antwortet mit der neuen Version; die Entität zeigt sie als installiert, eine Benachrichtigung bestätigt es |

Mit gesetztem **Backup** lädt die Integration zuerst die Konfiguration von Comexio herunter und speichert sie als `Konfiguration_<Server>_<OS-Version>_<Datum_Uhrzeit>.cfg` in einem Verzeichnis auf dem Home-Assistant-Server (Optionen *Verzeichnis für Konfigurations-Backups*, Standard `comexio_backups` im Konfigurationsverzeichnis, und *Konfigurations-Backups behalten*, Standard 3; siehe die [Konfigurationsanleitung](docs/CONFIGURATION.md)). Schlägt das Backup fehl, wird das Update nicht gestartet. Die Datei enthält die Passwörter der Installation und ist nur für ihren Besitzer lesbar; eingespielt wird sie im Comexio Studio. Der Diagnose-Sensor `Letztes Konfigurations-Backup` zeigt, wann das letzte entstanden ist. Während Comexio installiert, erscheint der Text, den Comexio selbst meldet (wo es einen nennt), als Attribut `installation_message` der Entität.

Syncs, Restores und Neustarts von Funktionsplänen warten, bis das Update vorbei ist; der Buslast-Watchdog startet Comexio solange nicht neu. Erscheint die neue Version nicht (Comexio installiert 5 Minuten lang nichts, 30 Minuten vergehen, es lehnt den Login ab, oder das Zertifikat, das es zeigt, bleibt unbestätigt), meldet das eine Benachrichtigung und die Entität bietet die Version erneut an; prüfe vor einem zweiten Start das Comexio-Webinterface. Ein fertiges Update bringt meist ein neues Zertifikat: Das Update wartet dann, bis die Integration es übernommen hat (siehe [Firmware, die ihr Zertifikat selbst austauscht](#firmware-die-ihr-zertifikat-selbst-austauscht)). Ein Neustart oder Reload von Home Assistant während eines Updates hält es nicht auf: Die nächste Prüfung, die Comexio noch beim Installieren antrifft, verfolgt es weiter, ohne es ein zweites Mal zu starten. Das gilt auch für ein Update, das du im Comexio-Webinterface gestartet hast. Bis eine Prüfung es übernommen hat, werden Syncs nicht zurückgehalten, starte also solange keinen von Hand; der Buslast-Watchdog fragt Comexio, bevor er etwas neu startet.

## 🧩 Funktionsplan-Verwaltung (Logikplan)

Die Integration kann Comexio-**Funktionspläne** direkt aus Home Assistant verwalten. Alle Actions findest du unter *Entwicklerwerkzeuge → Aktionen* (oder in Automationen); sie benötigen die Admin-Zugangsdaten (RSA). Aktive Pläne werden automatisch gestoppt, bearbeitet und wieder aktiviert.

| Action | Funktion |
| :--- | :--- |
| `comexio.function_plan_connect` | Verdrahtet Merker mit ihren Web-IO-Befehlen im Plan (einzelne IDs, Listen oder `*` für alle). |
| `comexio.function_plan_sort` | Sortiert alle Plan-Elemente nach Merker-/KNX-ID und richtet sie exakt am Raster aus. |
| `comexio.function_plan_visualize` | Zeigt eine Text-Übersicht aller Verbindungen und unverbundenen Elemente. |
| `comexio.function_plan_stop` / `..._activate` | Manuelle Lifecycle-Steuerung (Stoppen / Speichern + Aktivieren). |
| `comexio.function_plan_restore` | Setzt einen Plan auf einen gespeicherten Backup-Snapshot zurück — optional als unabhängige Kopie statt Überschreiben des Original-Plans. |
| `comexio.function_plan_list_backups` | Liefert alle Snapshots als strukturierte Service-Response — filterbar nach Plan, Name, Backup-Typ, Slot und Alter; sortierbar nach Zeitstempel, Plan oder Slot. |
| `comexio.function_plan_delete_backups` / `..._purge_orphaned_backups` | Löscht einen Snapshot, alle Snapshots eines Plans oder sämtliche Backups — bzw. beim Purge die Snapshots gelöschter Pläne nach Ablauf der Aufbewahrung (außer behaltenen). |
| `comexio.function_plan_search` | Findet Pläne mit Elementen, die zu einem Suchtext passen (gleiche Platzhalter-Syntax wie die Suchleiste der Vorschau-Karte). |
| `comexio.function_plan_analyze` / `..._flow_diagram` | *Experimentell:* markiert wahrscheinliche Verdrahtungsfehler bzw. ordnet einen Plan nach Signalfluss statt nach physischer Position an. |
| `comexio.marker_delete` | Löscht dauerhaft Merker mit CategoryId 1 — angelegt über die Admin-API (z. B. übrig gebliebene KNX-Brücken-Merker) oder per „Neuer Merker“ im Planeditor von Comexio Studio. Merker, die in einem Logikplan platziert sind, werden nie gelöscht — erst aus dem Plan entfernen; lässt sich ein Plan nicht lesen, wird nichts gelöscht. Ein nicht platzierter Merker mit CategoryId 1 wird ohne `force` gelöscht, auch wenn er im Planeditor entstand. Merker mit CategoryId 0 (werksseitig oder aus der Merkerliste von Studio) sind unabhängig von der ID geschützt. Geschützte Merker werden übersprungen und mit Grund als `protected` gemeldet, der Rest wird trotzdem gelöscht. Mit `force: true` werden auch nicht platzierte Merker mit CategoryId 0 gelöscht, sofern sie keinen Namen haben. Akzeptiert eine einzelne ID, eine Komma-Liste oder einen Bereich `von-bis`; erfordert `confirm: true`. |

### Logikplan-Watchdog

Merker, IOs, KNX-Objekte und Trigger von HA funktionieren nur, solange die von der Integration verwalteten Logikpläne in Comexio laufen. Ihr Laufzustand wird etwa alle 60 s gelesen (bei offener Plan-Karte öfter), sodass auch ein in Comexio Studio gestoppter Plan ohne Webhook auffällt. Läuft ein überwachter Plan nicht:

- bietet eine **Reparaturmeldung** an, ihn sofort zu starten, und der Sensor **Problem verwaltete Pläne** geht an. Die Reparaturmeldung kann den Stopp auch **ignorieren**: Meldung und Push verschwinden, der Plan bleibt überwacht (der Sensor bleibt an), und sein nächster Stopp, nachdem er wieder lief, wird neu gemeldet. Bei einem User-Plan kann sie ihn auch **aus der Überwachung nehmen**;
- die in den Optionen eingetragenen Benachrichtigungsdienste (**Logikplan-Watchdog: Push an**) bekommen eine Push-Meldung mit einem Knopf **Plan starten**, die wieder verschwindet, sobald der Plan läuft;
- ist **Plan Auto-Start (HA-Pläne)** an (Standard), startet die Integration ihn selbst wieder. Wird der Start abgelehnt oder stoppt der Plan innerhalb von 10 Minuten erneut, zählt das als Fehlversuch: Nach **2 Fehlversuchen** (ein abgelehnter Start wird höchstens einmal pro Minute wiederholt) gibt Auto-Start den Plan auf — vermutlich steckt ein Fehler im Plan — und meldet per Reparaturmeldung **Logikplan prüfen** plus Alarm-Push. Die Reparaturmeldung zeigt, wann der letzte Fehlversuch war und wann der Watchdog zuletzt geprüft hat. Auto-Start greift für den Plan erst wieder, wenn er einmal als laufend erkannt wurde (z. B. nachdem du ihn korrigiert und über die Reparaturmeldung oder den Push gestartet hast).

Eigene Pläne, die immer laufen sollen, lassen sich in den Optionen hinzufügen (**Logikplan-Watchdog: zusätzlich überwachte Pläne**). Sie bekommen dieselbe Reparaturmeldung, denselben Sensor und Push; **Plan Auto-Start (User-Pläne)** ist standardmäßig aus. Einen Plan, den HA selbst gerade gestoppt hat (Sortieren, Verdrahten, Restore, Buslast-Kaskade), bewertet der Watchdog 5 Minuten lang nicht. War Comexio nicht erreichbar (fehlgeschlagener Setup-Versuch, fehlgeschlagener Abruf der Konfiguration oder der Laufzustände, oder Notfall-Neustart durch den Buslast-Watchdog), meldet und startet der Watchdog keine gestoppten Pläne, bis Comexio wieder antwortet, und danach ab dem ersten erfolgreichen Abruf noch 10 Minuten lang — ein neu startender Comexio startet seine Pläne selbst; ein wieder laufender Plan hebt seine Meldung trotzdem auf.

Findet Comexio einen gewählten User-Plan unter seiner ID und seinem Namen nicht mehr, gibt es eine Reparaturmeldung und einen Alarm-Push. Trägt seine ID inzwischen einen anderen Plan — der Plan wurde umbenannt, oder er wurde gelöscht und Comexio hat seine ID neu vergeben —, nennen beide diesen Plan, und die Reparaturmeldung bietet an, **stattdessen ihn zu überwachen**. Ein umbenannter Plan mit unverändertem Inhalt (gleiche ID, gleicher Inhalt wie sein letztes Backup) wird von selbst übernommen, überwacht oder nicht: Seine Backups laufen unter dem neuen Namen weiter, statt zu verwaisten Backups zu werden, und eine Watchdog-Auswahl übernimmt den neuen Namen — kein Alarm, keine Reparaturmeldung. **Umbenennung übernehmen** bietet die Reparaturmeldung nur an, wenn das fehlschlug. Eine Umbenennung zusammen mit einer Inhaltsänderung wird nicht als solche erkannt.

Für einen gelöschten Plan bieten Reparaturmeldung und Push **Restore** an: Der Plan wird aus seinem neuesten Backup als neuer Plan aufgebaut und gestartet, die Watchdog-Auswahl folgt ihm auf seine neue ID. Vorher wird die Planliste frisch aus Comexio gelesen. Trägt die ID inzwischen einen Plan mit dem Inhalt des gelöschten — höchstwahrscheinlich der umbenannte Plan —, wird der Restore verweigert, damit keine Kopie daneben entsteht; übernimm dann stattdessen die Umbenennung in der Reparaturmeldung. Lässt sich die Planliste nicht lesen, schlägt der Restore fehl, und seine Benachrichtigung nennt die Ursache.

📖 **[Logikplan-Vorschau — Anleitung →](docs/FUNCTION_PLAN_PREVIEW.md)** — Live-SVG-Diagramm, Dashboard-Karte, Suche und Debug-Box.

### 🗂️ Automatische Backups & Restore

Funktionspläne werden automatisch gesichert — ganz ohne Konfiguration:

- **Auto-Backups:** bei jedem Poll, aber nur wenn sich der Inhalt eines Plans geändert hat — die **3 neuesten je Plan**. **Change-Backups:** unmittelbar bevor die Integration einen Plan ändert — die **10 neuesten je Plan**.
- Die Snapshots liegen im `.storage`-Ordner von HA und sind damit in regulären Home-Assistant-Backups enthalten.
- Der **Restore** (`function_plan_restore`) stellt Struktur, Positionen und Zeichenflächen-Einstellungen wieder her oder baut einen gelöschten Plan als neuen Plan auf.
- **Gelöschte Pläne:** Ihre Backups werden nie automatisch gelöscht. Nach Ablauf der **Aufbewahrung verwaister Backups** fragt eine Reparaturmeldung, ob sie **behalten** oder **gelöscht** werden.

📖 **[Backup-Anleitung →](docs/BACKUPS.md#-deutsch)** — Backup-Typen, Snapshot ansehen und wiederherstellen, Backups gelöschter Pläne.

### 🧱 Verwaltete Cluster-Pläne

Für große Installationen können Merker/Web-IO-Paare auf automatisch verwaltete Pläne mit Namen wie `HA - Marker [1-100]` verteilt werden. Präfix und maximale Paar-Anzahl je Plan sind in den Integrations-Optionen einstellbar. Verwaltete Pläne werden in Comexio mit einem Kommentar-Element gekennzeichnet und sind so leicht erkennbar.

Dasselbe gilt für IOs und Quickbus-Geräte: Jede unter **Als IO-Cluster-Pläne verwaltete Erweiterungen** gewählte Erweiterung erhält eine Spalte in einem Plan `HA - IO [<Ext>,...]`, und die unter **Als QB-Cluster-Pläne verwaltete Quickbus-Geräte** gewählten Geräte stapeln sich in den Spalten eines Plans `HA - QB [<Geräte-ID>,...]`. Die Einstellung Paare pro Plan bestimmt die Spaltenzahl (50 / 100 / 150 → 1 / 2 / 3). KNX-Objekte erhalten eigene Pläne (`HA - KNX [...]`, immer 50 Paare), ebenso 1-Wire-Sensoren (`HA - 1Wire [1-100]`, nach Comexio-Konfigurations-ID wie bei den Merkern). In den Ignorier-Listen der Optionen eingetragene Merker- und KNX-Objekt-IDs erhalten keine Entität und keine Verdrahtung, siehe [CONFIGURATION.md](docs/CONFIGURATION.md#3-einstellungen).

## 🔗 1-Wire-Sensoren

Die Sensoren des 1-Wire-Busses von Comexio (Temperatur, Feuchte, Luftdruck, Helligkeit, ...) werden zu Nur-Lese-Entitäten am Gerät `<Instanz> 1-Wire` — ein digitaler Sensor als `binary_sensor`, jeder andere als `sensor`. Die Entität heißt nach Adresse und Comexio-Name (`OT1 vTS1`); ihre ID (`sensor.iosrv1_onewire_ot1`) trägt nur die Adresse, ein Umbenennen in Comexio lässt die Entität bestehen, ihr Name folgt mit dem nächsten Konfigurations-Poll. Das Präfix `OT` ergibt eine Temperatur in °C, `OH` eine Feuchte in %; jedes andere Präfix (`OP`, `OILL`, `OVDD`, ...) zeigt die nackte Zahl. Abwählbar über **1-Wire-Sensoren (Temperatur, Feuchte, ...) als Entitäten anlegen** in den Integrations-Optionen (Standard an); die Schaltfläche **Deinstallations-Bereinigung** bietet *Nur 1-Wire* an.

![1-Wire-Gerät in Home Assistant](docs/assets/ui/onewire_device_de.png)

- **Nur per Push:** Werte werden nie gepollt. Der Sync legt eine Web-IO-Klasse `<Name> [1Wire]` mit einem Befehl je Sensor an und verdrahtet sie in verwaltete Logikpläne `HA - 1Wire [1-100]` (die Sensor-IDs bestimmen den Bereich, wie bei den Merker-Plänen); Comexio meldet jede Änderung an HA. Nach einem Neustart zeigt eine Entität ihren letzten Wert bis zum nächsten Push.
- **Erste Werte:** Ein neuer Sensor bekommt seine Entität nach dem nächsten Sync, seinen Wert erst, wenn Comexio ihn pusht; dafür braucht es den Web-IO-Sync und einen **Neustart des Comexio-Servers**, wie bei jedem geänderten Command. Bis dahin steht der Zustand auf *Unbekannt*.
- **Status mit dem Konfigurations-Poll:** Der Status des 1-Wire-Monitors (Lesefehler, nicht gefunden) wird mit dem Konfigurations-Poll (Scan-Intervall) gelesen. Ein Sensor mit Problem wird unavailable, der Diagnose-Sensor `1-Wire-Problem` listet ihn (`read_error`, `not_found`, `missing`). Im Screenshot ist `OIB10` nicht lesbar.
- **Audit und Reparatur** wie bei den Merkern: Ein fehlender, umbenannter oder überzähliger 1-Wire-Befehl erscheint im Sync-Status und wird vom Sync behoben.
- **Nicht angezeigt:** Ein Sensor, dessen Typ Comexio weder als digital noch als analog meldet, und ein Sensor, dessen Id schon ein anderer trägt (ein Logikplan-Element nennt seinen Sensor nur über die Id), bekommen keinen Web-IO-Befehl und keine Entität. Das Log nennt sie mit einer Warnung.

## 🔌 KNX-Objekte

Comexios KNX/EIB-Gateway-Objekte ("K-Elemente") lassen sich wie Merker und IOs als HA-Entitäten importieren — Opt-in über **KNX-Objekte als Entitäten anlegen** in den Integrations-Optionen (standardmäßig aus). Digitale Objekte werden automatisch anhand ihres KNX-Datenpunkttyps klassifiziert, für echte mehrdeutige DPTs gibt es einen Repair-Issue-gestützten Flow.

📖 **[Anleitung KNX-Objekte →](docs/KNX.md#-deutsch)** — Benennung, automatische Einheiten-/Device-Class-Erkennung, Dimmer- & Jalousie-Unterstützung (`cover`/`light`), DPT-Klassifizierung, der Klassifizierungs-Reparatur-Flow und bekannte Einschränkungen.

## 🔒 Verschlüsselte Verbindung (HTTPS)

Bietet Comexio HTTPS an, verbindet sich die Integration verschlüsselt und pinnt das Zertifikat des Comexio: bei der Einrichtung, bestehende Einträge beim nächsten Start. Comexio signiert sein Zertifikat selbst, darum merkt sich die Integration statt einer Zertifizierungsstelle dessen SHA-256-Fingerabdruck (Trust on First Use) und meldet die Umstellung in einer Benachrichtigung. Der Fingerabdruck ist der SHA-256-Wert, den die Admin-Seite des Comexio unter seinen Zertifikats-Hashes anzeigt. Ohne HTTPS bleibt die Verbindung auf HTTP — unverschlüsselt, auch der Admin-Login — und jeder Start versucht die Umstellung erneut. *Neu konfigurieren* zeigt, welche der beiden genutzt wird, und den gepinnten Fingerabdruck.

### Wenn sich das Zertifikat ändert

Ein anderes als das gepinnte Zertifikat wird von selbst nur nach der Regel für Firmware übernommen, die ihr Zertifikat selbst austauscht (nächster Abschnitt). Sonst — etwa nachdem Comexio ein neues mit anderem Aussteller erzeugt hat — passiert Folgendes:

1. **An Comexio geht nichts mehr** — kein Login, kein Schreiben —, bis du entschieden hast. Solange Home Assistant läuft, behalten die Entitäten ihre letzten Werte, und Comexios Webhook-Pushes aktualisieren sie weiter; Schalten oder Setzen scheitert mit einem Hinweis auf das Zertifikat. Nach einem Neustart richtet sich die Integration aus der Konfiguration ein, die Comexio zuletzt geliefert hat: Die Entitäten bleiben, zeigen aber „unbekannt“, bis Comexio einen Wert pusht, und die Plan-, Busauslastungs-, System- und Firmware-Prüfungen warten, bis das Zertifikat übernommen ist. Nur ohne eine solche gespeicherte Konfiguration (sie wird bei jedem erfolgreichen Abruf geschrieben) lädt die Integration nicht.
2. **Eine Reparatur zeigt beide Fingerabdrücke**, den gepinnten und den neuen.
3. **Ein dringender Push** geht an die unter **Logikplan-Watchdog: Push an** eingetragenen Benachrichtigungsdienste (iOS: kritische Mitteilung, Android: Alarm-Kanal — beide auch bei „Nicht stören“). Ein Tipp öffnet die Reparaturen; der Knopf **Zertifikat übernehmen** übernimmt das neue Zertifikat direkt aus der Mitteilung (iOS verlangt vorher das Entsperren). Ein noch nicht erreichbarer Dienst, etwa direkt nach einem Neustart, wird bei der nächsten Prüfung erneut versucht.
4. **Fingerabdruck prüfen:** Vergleiche den neuen mit dem SHA-256-Wert auf der Admin-Seite des Comexio.
5. **Bestätigen** — in der Reparatur oder mit dem Knopf. Die Integration liest das Zertifikat neu, pinnt es nur, wenn es das dir gezeigte ist, und verbindet sich wieder, ohne Neustart. Der Push verschwindet vom Handy, so wie wenn das gepinnte Zertifikat von selbst zurückkommt.

Legt Comexio inzwischen ein wieder anderes Zertifikat vor, wird nichts gepinnt, und dieses bekommt eine eigene Reparatur und einen eigenen Push. Antwortet Comexio beim Tipp auf den Knopf nicht, kommt der Push erneut, damit du es noch einmal versuchen kannst.

### Firmware, die ihr Zertifikat selbst austauscht

Comexio-Firmware bis 11.1.5 tauscht ihr Zertifikat von selbst aus, immer wieder (#294). Die Integration übernimmt das neue Zertifikat dann ungefragt, wenn alles Folgende zutrifft:

- **Gleicher Aussteller:** Das neue Zertifikat nennt denselben Aussteller und dieselbe Aussteller-Schlüssel-ID (Authority Key Identifier) wie das gepinnte. Beides liest die Integration selbst aus dem gepinnten Zertifikat, beim ersten Start, der Comexio damit erreicht — einzutragen ist nichts.
- **Bekannte Firmware:** Die Firmware, die Comexio zuletzt gemeldet hat (vom letzten Abruf, über Neustarts gemerkt), ist höchstens 11.1.5. Unbekannte oder neuere Firmware: Du entscheidest, wie oben.
- **Stabil:** Das neue Zertifikat wird nach einer Minute erneut gelesen und muss dasselbe sein; eines, das sich weiter ändert, geht an dich.
- **Noch nicht bei dir:** Keine Zertifikats-Reparatur ist offen, und die Regel hat dieses Zertifikat nicht schon einmal abgelehnt.

Es wird dann so gepinnt, wie die Reparatur es pinnen würde, und du erfährst es aus einer Benachrichtigung und, auf den unter **Logikplan-Watchdog: Push an** eingestellten Benachrichtigungsdiensten, einem dringenden Push (ohne Knopf: Es ist nichts mehr zu entscheiden), beide mit altem und neuem Fingerabdruck und dem Aussteller. Vergleiche den neuen Fingerabdruck trotzdem mit der Admin-Seite des Comexio; weicht er ab, konfiguriere den Eintrag neu. Trifft eine Bedingung nicht zu, läuft alles wie oben beschrieben.

Entfernst du den Eintrag, verschwindet die Benachrichtigung wieder, und auch der Push: von den Companion-Apps, an die er seit dem letzten Start von Home Assistant ging, und, solange der Eintrag noch ein gepinntes Zertifikat hat, von den Companion-Apps unter **Logikplan-Watchdog: Push an**. Eine Benachrichtigungsgruppe, eine nicht mehr registrierte Companion-App und ein Push von vor einem Neustart bei einem Eintrag ohne gepinntes Zertifikat bekommen keine Löschung; dieser Push bleibt, bis du ihn wegwischst.

### Warum es so läuft

- **Ein Pin statt einer Zertifizierungsstelle:** Comexio signiert sein Zertifikat selbst, keine Zertifizierungsstelle bürgt dafür. Der gepinnte Fingerabdruck ist der einzige Beweis, dass Home Assistant mit deinem Comexio spricht und nicht mit einem Gerät, das dessen Adresse übernommen hat.
- **Automatisch übernommen nur nach der Aussteller-Regel:** Ein Gerät, das an Comexios Stelle antwortet, legt ebenfalls ein anderes Zertifikat vor. Es ungefragt zu übernehmen, gäbe ihm den Admin-Login, den die Integration als Nächstes sendet. Darum verstummt die Integration und fragt — eine Unterbrechung, aber keine abgeflossenen Zugangsdaten. Die Aussteller-Regel engt das ein, hebt es aber nicht auf: Aussteller und Schlüssel-ID stehen im Zertifikat selbst und lassen sich in ein gefälschtes kopieren. Sie erspart dir nur die Frage bei den Zertifikatswechseln, die diese Firmware bekanntermaßen macht.
- **Keine Prüfung über Seriennummer oder Hardware und kein frisches Lesen der Firmware:** Um sie zu lesen, müsste sich die Integration anmelden und gäbe die Admin-Zugangsdaten schon dem, der antwortet. Die Regel nutzt die Firmware-Version, die vorher über die gepinnte Verbindung gelesen wurde.
- **Nur das gezeigte Zertifikat:** Knopf und Reparatur lesen das Zertifikat neu und pinnen es nur, wenn es dem geprüften entspricht; ein älterer Push kann kein später aufgetauchtes Zertifikat pinnen.
- **Nur ein Administrator:** Der Knopf zählt nur, wenn die Companion-App einem Home-Assistant-Administrator gehört, so wie die Reparatur einen Administrator verlangt.
- **Nichts Geheimes im Push:** Die Fingerabdrücke sind Hashes eines öffentlichen Zertifikats.

*Neu konfigurieren* fragt nach, bevor es das Pinning ändert: Bietet der Host eines verschlüsselten Eintrags kein HTTPS an, fragt es, ob auf unverschlüsseltes HTTP gewechselt werden soll; legt ein neuer Host ein anderes Zertifikat vor, zeigt es den gepinnten und den vorgelegten Fingerabdruck und fragt, ob ihm vertraut werden soll. Bis auf den TLS-Handshake, der das Zertifikat ausliest, wird vor deiner Bestätigung nichts gesendet — auch nicht der Login-Test.

Der Diagnose-Sensor `Verbindung` (`sensor.<server>_connection`) zeigt den Zustand — `https`, `http` oder `certificate_changed` —, eine Automation kann ihn also überwachen. Er folgt der Reparatur, solange die Integration geladen ist, auch nach einem Neustart, der auf ein geändertes Zertifikat traf, und zeigt `certificate_changed` auch, solange die Integration ein geändertes Zertifikat prüft, bevor sie es selbst übernimmt (auch während dieser Prüfung sendet Home Assistant nichts an Comexio); nur wenn ein solcher Neustart keine gespeicherte Konfiguration findet, lädt die Integration nicht, der Sensor ist dann `unavailable` und nur die Reparatur nennt den Grund. Ein Trigger `from: https` erfasst beides:

```yaml
triggers:
  - trigger: state
    entity_id: sensor.iosrv1_connection
    from: https
actions:
  - action: notify.persistent_notification
    data:
      title: "Comexio-Verbindung"
      message: "Die Verbindung zu Comexio ist nicht mehr HTTPS mit dem gepinnten Zertifikat: {{ states('sensor.iosrv1_connection') }}"
```

Seine Attribute nennen den gepinnten Fingerabdruck und `pinned_at`, wann er gepinnt wurde (leer bei einem Zertifikat, das gepinnt wurde, bevor das erfasst wurde); `presented_fingerprint` erscheint nur, solange die Reparatur offen ist oder eine solche Prüfung läuft. HAs eigene „Letzte Änderung“ kann den Zeitpunkt des Pinnings nicht zeigen: Sie beginnt mit jedem Neustart neu.

Der Diagnose-Sensor `Zertifikat gültig bis` (`sensor.<server>_certificate_expiry`, nur bei einem verschlüsselten Eintrag) zeigt, wann das gepinnte Zertifikat abläuft; das Attribut `valid_from` sagt, seit wann es gilt. Er liest das Zertifikat über einen reinen TLS-Handshake — keine Anfrage, keine Zugangsdaten — beim Start und einmal täglich und übernimmt die Daten nur vom gepinnten Zertifikat: Ein anderes Zertifikat ist Sache der Reparatur und ändert hier nichts. Ein fehlgeschlagener Lesevorgang behält das letzte Datum, auch über Neustarts; `unknown` heißt noch nicht gelesen oder ein Zertifikat ohne lesbare Daten, nie eines, das nicht abläuft. Eine Automation kann rechtzeitig warnen, zum Beispiel 30 Tage vorher:

```yaml
triggers:
  - trigger: template
    value_template: "{{ states('sensor.iosrv1_certificate_expiry') | as_datetime(None) is not none and states('sensor.iosrv1_certificate_expiry') | as_datetime < now() + timedelta(days=30) }}"
actions:
  - action: notify.persistent_notification
    data:
      title: "Comexio-Zertifikat"
      message: "Das Zertifikat der Comexio läuft am {{ states('sensor.iosrv1_certificate_expiry') | as_datetime | as_local }} ab"
```

## 🔐 Webhook-Absicherung

Comexio schickt Live-Werte über Webhooks an Home Assistant, und dieser Endpunkt verlangt keinen Login. Deshalb pusht jedes Web-IO-Command an eine **eigene Webhook-ID**, die aus einem in Home Assistant verbleibenden Geheimnis abgeleitet wird, und eine Anfrage wird nur angenommen, wenn ID und Inhalt zusammenpassen. Die Commands werden nachts automatisch umgeschrieben; **danach muss der Comexio-Server einmal neu gestartet werden** (eine Benachrichtigung sagt, wann). Dazwischen geht nichts verloren: Alte und neue IDs funktionieren nebeneinander, bis die Umstellung geprüft ist.

📖 **[Anleitung Webhook-Absicherung →](docs/WEBHOOK_SECURITY.md#-deutsch)** — warum das nötig war, wie die Umstellung abläuft und warum der Neustart wichtig ist.

## 🐛 Fehlerbehebung (Troubleshooting)

- **Benachrichtigung „Comexio: restart needed“:** Alle Web-IO-Commands haben jetzt eine eigene Webhook-ID, aber Comexio sendet ein geändertes Command erst nach einem Neustart. Starte den Comexio-Server neu; die alte ID wird beim nächsten Nachtlauf danach abgeschaltet. Siehe die [Anleitung Webhook-Absicherung](docs/WEBHOOK_SECURITY.md#-deutsch).

- **"Web-IO Gerät ist blockiert (in use)":** Du versuchst, einen *Full Sync* zu machen, aber das Web-IO Gerät ist in Comexio bereits in einem Logikplan verbunden. Die Integration erkennt das und fällt automatisch und sicher auf den *Delta-Sync* zurück, um nur die Einzelbefehle zu patchen.
- **Keine Updates in HA (Webhooks kommen nicht an):** Stelle sicher, dass die in Comexio hinterlegte IP-Adresse mit HA übereinstimmt. Falls sich die HA-IP geändert hat, wird dir im Reparatur-Menü die Option "Update IP" angeboten. Für einen Push über HTTPS (z. B. an einen Reverse-Proxy) wähle in den Einstellungen unter **Webhook-Adresse** *Externe HA-URL* oder *Eigene Adresse*, siehe [CONFIGURATION.md](docs/CONFIGURATION.md#3-einstellungen).
- **Extension-Entitäten erscheinen nach Wiederherstellung nicht:** Lade die Integration über *Einstellungen → Geräte & Dienste → Comexio → ⋮ → Neu laden* neu. Der Coordinator erkennt das Modul als online und legt alle Entitäten neu an.
- **KNX-Analogwerte oberhalb von ca. 1.000.000 werden gerundet/verfälscht:** Siehe die [Anleitung KNX-Objekte](docs/KNX.md#9-bekannte-einschränkungen) — das ist ein Comexio-Firmware-Bug, kein Integrations-Problem.
- **„Entity-IDs entsprechen nicht dem Comexio-Schema" nach dem Update:** Vor v0.11.0 angelegte Entitäten behalten ihre alten, namensbasierten Entity-IDs. Das Reparatur-Issue (oder der Button **Entity-IDs korrigieren**) benennt sie auf das stabile Schema um; Verlauf und Statistiken ziehen mit um. Automationen, Skripte und Dashboards werden **nicht** umgeschrieben — das Reparatur-Issue zeigt, wie viele Automationen/Skripte noch die alten IDs verwenden, diese danach anpassen. Das Issue kann auch ignoriert werden, dann bleiben die alten IDs.
- **Update von einer KNX-Vorabversion (v0.10.0-rc1 … rc3):** Diese Versionen haben KNX-Logikpläne, Web-IO-Gerät/-Klasse und Brücken-Merker in einem Layout angelegt, das die finale Version nicht mehr verwendet. Nach dem Update erscheint einmalig ein Reparatur-Issue **Überreste der KNX-Vorabversionen bereinigen** (mit vorausgewähltem „Nur KNX“), falls solche Reste existieren — bestätigen und danach synchronisieren, um den KNX-Teil sauber neu aufzubauen. Merker- und IO-Pläne bleiben unberührt.

## 🤝 Mitwirken
Pull Requests sind herzlich willkommen! Wenn du Fehler findest oder Feature-Wünsche hast, erstelle bitte ein Issue im GitHub Repository.

## 📄 Lizenz
Dieses Projekt steht unter der MIT-Lizenz.

---

# 🇬🇧 English

🌍 *[🇩🇪 Read this in German](#-comexio-integration-für-home-assistant)*

# <img src="icon.png" width="40" align="center"> Comexio Integration for Home Assistant

[![GitHub release (latest by date)](https://img.shields.io/github/v/release/kayl-codes/homeassistant-comexio?style=plastic)](https://github.com/kayl-codes/homeassistant-comexio/releases)
[![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=plastic)](https://github.com/hacs/integration)
[![Project Stage](https://img.shields.io/badge/project%20stage-development-yellow.svg?style=plastic)](#)
[![GitHub all releases](https://img.shields.io/github/downloads/kayl-codes/homeassistant-comexio/total?style=plastic)](https://github.com/kayl-codes/homeassistant-comexio/releases)

[![GitHub commits since latest release](https://img.shields.io/github/commits-since/kayl-codes/homeassistant-comexio/latest?style=plastic)](https://github.com/kayl-codes/homeassistant-comexio/commits/master)
[![GitHub commit activity](https://img.shields.io/github/commit-activity/m/kayl-codes/homeassistant-comexio?style=plastic)](https://github.com/kayl-codes/homeassistant-comexio/graphs/commit-activity)
[![GitHub Workflow Status](https://img.shields.io/github/actions/workflow/status/kayl-codes/homeassistant-comexio/ci.yml?style=plastic)](https://github.com/kayl-codes/homeassistant-comexio/actions)

This custom integration seamlessly and locally connects **Comexio IO-Servers** to Home Assistant. It was designed to build a high-performance, real-time bridge between the Comexio logic world and Home Assistant. The focus is on blazing-fast speed (Local Push) and fully automated, intelligent interface management.

## ❤️ Support
This integration is actively maintained and updated in my spare time.

If it has helped you, consider supporting ongoing development, bug fixes, compatibility updates, and future enhancements:

- ❤️ GitHub Sponsors: https://github.com/sponsors/kayl-codes
- ☕ Buy Me a Coffee: https://buymeacoffee.com/kayl74

Every contribution is greatly appreciated. Thank you for your support!

## ✨ Core Features

- ⚡ **Real-Time Status (Local Push):** Uses Home Assistant Webhooks and dynamically generated LUA scripts in Comexio. Status changes of inputs/outputs and markers are pushed to Home Assistant without delay (no polling).
- 🤖 **Smart Web-IO Lifecycle Management:** Automatically detects missing webhooks in Comexio and offers to create, repair, or clean them up directly via the HA dashboard.
- 🔄 **Deep Delta-Sync:** If a name or type changes in Comexio, an intelligent comparison updates *only* the affected commands (delta), without breaking existing function plans.
- 🛠️ **Integrated Repair Dialogs (HA Repairs):** In case of inconsistencies between HA and Comexio, the integration creates interactive repair suggestions directly in the HA dashboard.
- 📴 **Offline Extension Handling:** When a Comexio extension module goes offline, all its entities and its sub-device are automatically removed from the HA device list. A diagnostic sensor on the hub device shows which extensions are currently offline.
- 🧩 **Function Plan Management & Backups:** Manage Comexio function plans directly from HA — wire markers to Web-IO commands, sort plan layouts, and roll back any plan to an automatically captured backup snapshot (SharePoint-style per-plan versioning).
- 🖼️ **Live Function Plan Preview:** An interactive SVG diagram of any function plan, rendered at Comexio Studio's own layout, with live wire colors, search, and a debug console — plus an experimental wiring health-check and a signal-flow diagram.
- 🔐 **Read-Only & Trigger Markers:** Tag a marker `[RO]` to expose it as a read-only sensor instead of a writable switch/number — protects security-critical values from accidental overwrites, enforced both at the entity level and in the `set_value` service. Tag it `[TRIG]` (or the legacy `[TP]` alias) to get a one-shot "virtual button" entity instead; the marker resets itself via a dedicated, auto-managed `HA - TRIGGER` function plan, no manual wiring needed.
- 🩺 **Web-IO Range Guard:** A nightly check (plus an on-demand trigger button) verifies and automatically corrects Min/Max drift for eligible analog Web-IO commands against Comexio's live config, with a summary notification of checked/fixed/failed/excluded commands.
- 🏷️ **Stable Entity IDs:** Entity IDs are built from the technical address (`switch.iosrv1_m12`, `binary_sensor.iosrv1_iox1_ai7`), so renaming a marker or IO in Comexio only changes the display name. Existing installations can migrate via a Repair issue or the **Fix Entity IDs** button — history and statistics are kept.
- 🔒 **Secure Authentication:** Full support for the modern RSA login method (v11) for administrative tasks as well as Basic Auth for standard API calls.

## 📦 Supported Entities

| Platform | Comexio Source | Features |
| :--- | :--- | :--- |
| `sensor` | Analog IOs (QI, TL, AI), Smart Meter readings | Automatic detection of temperature (°C), power (W), current (A), etc. via `$ioTypes`. Smart Meter (Gen1/Gen2) readings become energy (Wh, kWh; state class `total`, ready for the Energy dashboard), apparent power (VA) and reactive power (var) sensors when Comexio marks them as never written (`IntIsOutput` 0); on firmware whose IO rows lack `IntIsOutput` they stay in the **IOs without an entity** repair (#196). |
| `binary_sensor` | Digital Inputs | Auto-detection of motion detectors, window and door contacts based on the name. |
| `switch` | Digital Outputs (Q) & Markers | Switches physical relays (classified as outlets) and digital markers. An IO that Comexio marks as never written (`IntIsOutput` 0: Smart Meter readings, PIR, Panic) is always read-only, whatever its identifier — the Smart Meter's Q1–Q3 are reactive power, not relays. |
| `number` | Analog Markers | Sets setpoints with automatic range checking (e.g., target temperature). |
| `sensor` / `binary_sensor` | Read-Only Markers (`[RO]`) | Analog/digital markers tagged `[RO]` are exposed as read-only sensors instead of writable `number`/`switch` entities. |
| `sensor` / `binary_sensor` | Quickbus devices (multitouch, motion detectors, ...) | Every IO of a Quickbus device (gestures, buttons, brightness, LED channels, ...) as a read-only entity on its own HA device (`<instance> QB - <device>`, connected via its host extension). The devices picked under **Quickbus devices managed as QB cluster plans** (options; all devices until you change it) get their Web-IO commands in the class `<name> [QB]`, wired into managed function plans `<prefix> - QB [<device id>,...]` — devices stack in a column (one blank row apart) while they fit, a plan has as many columns as the pairs-per-plan setting allows (50/100/150 → 1/2/3), audited and repaired like the IO cluster plans. A device not picked gets no Web-IO command and reports no value; with no device picked there is no `[QB]` class either. On by default (**Create entities for Quickbus devices**); read-only: the Comexio API refuses writes to Quickbus IOs — to drive a Quickbus input from HA, wire a marker to it in Comexio. |
| `event` | Doorstation | One doorbell event per bell button `DI1`–`DI3`, on the device of the Doorstation's extension, next to the binary sensor of the button. It rings (`ring`) for every webhook push that reports the button down; a poll or HA's own write never rings. |
| `image` | Doorstation | Two pictures per Doorstation on the device of its extension: **Last bell picture** and **Last motion picture**, the newest picture the Doorstation stored for a bell press (`DI1`–`DI3`) or for motion (`PIR1`). The state is the moment of the picture (taken from its file name, read as the local time of the Home Assistant installation), so an automation triggers on a new picture and a card shows it; no picture stored yet is an unknown state. The list of stored pictures is read when the integration starts, every 5 minutes, and about 5 seconds after a bell or motion push (read again every 10 seconds, three reads in all, while the new picture of that kind is not listed yet; the push needs the bell button or the motion sensor as an imported IO, otherwise the 5-minute read finds the picture); nothing is read while the extension is offline. A picture is read once and kept until a newer one is listed. Not yet verified against a real Doorstation: how long it takes to store a picture after the event, and whether its clock shows the local time. |
| `media source` | Doorstation | **Doorstation pictures** in the media browser (**Media** > **Browse media**): one folder per Doorstation (`<extension> (<instance>)`), offered while the Doorstation is known and its extension is online, with its 20 newest bell and motion pictures, newest first, each with a thumbnail. Home Assistant keeps nothing: the list and every picture are read from the Doorstation when you browse. Those reads go one at a time per integration entry, in line with the camera's and the picture entities' reads (Comexio serves one request at a time), so the thumbnails of a folder load one after the other and a thumbnail can wait behind the ones ahead of it; a request that finds 40 others already waiting is refused at once ("Too many gallery reads already wait for a place"), and a folder that is not listed within 20 seconds shows an error (open it again). The thumbnail links are signed for the connection that browses and valid for one hour: whoever holds such a link can load that one picture until it expires. Not yet verified against a real Doorstation: the time limits (20 seconds for a folder, 30 seconds per thumbnail) are estimates, and so is how many pictures the Doorstation serves at a time. |
| `camera` | Doorstation | One camera per Doorstation on the device of its extension (`<instance> EXT - <extension>`), next to its IOs. It reads the stream from the Doorstation itself (`http://<Doorstation IP>/proxy/cam/1/`, no login; the IP comes from the extension's settings on the IO-Server) and passes it on as a live picture; the still image is the first frame of that stream. While a live picture is open, still images (snapshot service, notifications) come over the IO-Server, as for a second viewer. Without a usable IP (`local`, a host name, empty) or while the Doorstation does not answer, it falls back to still images over the IO-Server (first frame of the stream there, no live picture). Known from the configuration poll: a failed read or a page without Doorstation keeps the known cameras (unavailable after 3 empty polls in a row). |
| `sensor` / `binary_sensor` | 1-Wire sensors (temperature, humidity, ...) | Active 1-Wire sensors as read-only entities on the device `<instance> 1-Wire`, named by address and Comexio name (`OT1 Kitchen`). Values arrive by push only; which sensors are left out, see [1-Wire Sensors](#-1-wire-sensors). On by default (**Create entities for 1-Wire sensors**). |
| `binary_sensor` (diagnostic, problem) | Integration | `1-Wire problem` (1-Wire device) — on while a 1-Wire sensor reports a read error, is not found on the bus or is missing from the 1-Wire monitor; the addresses per kind (`read_error`, `not_found`, `missing`) as state attributes. Refreshed with the configuration poll (scan interval). |
| `switch`/`number`/`sensor`/`binary_sensor`/`cover`/`light` | KNX Objects (opt-in) | See the **[KNX Objects guide](docs/KNX.md)** — automatic unit/device-class detection, dimmer/blind (`cover`/`light`) support, and DPT-based classification. |
| `button` | Trigger Markers (`[TRIG]` / `[TP]`) | One-shot "virtual button" entity for trigger-tagged markers; the marker resets itself via a dedicated, auto-managed `HA - TRIGGER` function plan. |
| `button` | Key-press IOs | A writable IO output (not a Quickbus IO) that Comexio resets to 0 by itself right after a 1 is a key press, not a switch: the Multiroom-Server's `Next1`, `Prev1`, `Play1`, `Pause1`, `Toggle1`, a Touchpanel's `DisplayOn1` and a Doorstation's `Screenshot1`. Pressing writes a single 1; the reset runs inside Comexio, so no function plan wiring is needed. The button has no state. An earlier `switch` of such an IO is removed on the next start, so automations that used it must call `button.press` instead. |
| `button` | System Functions | Manual "Smart-Sync" trigger and cancel button directly from the HA device view. **Update values** reads the live values of markers, KNX objects and IOs once, without the full poll (about 2 s); it is unavailable while it reads, and the activity log notes the end with the duration and the counts. |
| `select` | Function Plans | Lists all Comexio function plans; used as the default target for the function-plan services. |
| `sensor` (diagnostic) | Integration | `Offline Extensions` — shows how many extension modules are currently offline and lists their names as a state attribute. |
| `sensor` (diagnostic) | Integration | `Backups` (Function plans device) — total number of stored plan snapshots, per-plan details as state attributes. |
| `sensor` (diagnostic) | Integration | `Backups (deleted plans)` (Function plans device) — number of stored snapshots whose plan no longer exists in Comexio (deleted or renamed), the plans as a state attribute. |
| `sensor` | Function Plans | One per plan (`sensor.iosrv1_fub19`, named after the plan) — run state `Running` / `Stopped`, or `Starting…` / `Stopping…` while HA itself starts or stops it. |
| `binary_sensor` (diagnostic) | Integration | `Managed Plans Problem` (Function plans device) — on while a watched function plan does not run; the stopped plans (with `auto_start_suspended`) and the time of the watchdog's last check (`last_check`) as state attributes. See [Function plan watchdog](#function-plan-watchdog). |
| `switch` (config) | Integration | `Plan Auto-Start (HA plans)` / `(user plans)` (Function plans device) — start a stopped watched plan again on their own. |
| `sensor` (diagnostic) | Integration | `Bus Workload` — internal Comexio bus/CPU load in %, polled independently every 10 s. |
| `binary_sensor` (diagnostic) | Integration | `SD Card Present` — whether the Comexio server currently reports an SD card. |
| `sensor` (diagnostic) | Integration | `Free storage` — free space of the Comexio's internal storage in %, refreshed with the configuration poll (scan interval). |
| `sensor` (diagnostic) | Integration | `Last boot` — when the Comexio system last started (from its uptime), polled every 5 min. |
| `sensor` (diagnostic) | Integration | `Connection` — states `https`, `http`, `certificate_changed`, shown as `HTTPS` (encrypted, the pinned certificate), `HTTP` (Comexio serves no HTTPS: not encrypted) or `Certificate changed` (Comexio presents another certificate than the pinned one; nothing is sent until you decide in the repair). The pinned and, while the repair is open, the presented certificate's SHA-256 fingerprint as state attributes. Unavailable while the integration is not loaded — for example after a restart that met a changed certificate. See [Encrypted Connection](#-encrypted-connection-https). |
| `sensor` (diagnostic) | Integration | `API write errors` — counts the values HA could not write to Comexio (markers, KNX objects, outputs; whichever way the write goes, `/api/` or the admin session) since HA started or the integration was reloaded; the count restarts at 0. The attribute `last_failures` names time, target and error class (for example `ComexioConnectionError (ServerDisconnectedError)`: Comexio closed the connection) of the latest three. A write over `/api/` that Comexio dropped by closing the connection within half a second is sent again up to three times, as long as HA's value of the target has not changed meanwhile and the connection settings are the same; a write that toggles, triggers or moves relatively (a trigger marker, a button, a KNX move step) is sent only once. `retries` counts those extra sends and `recovered_by_retry` the writes they saved (a saved write is no error and is not counted). |
| `binary_sensor` (diagnostic, problem) | Integration | `Time server setting` — on while Comexio does not set its clock from a time server (disabled or no server entered); a wrong clock breaks timers and schedules in the function plans. Off only means a server is configured, not that Comexio reaches it. Refreshed with the configuration poll (scan interval). |
| `update` (diagnostic) | Integration | `Firmware` — one per extension module plus the IO-Server base, showing installed/available firmware version. Read-only (no install action). |
| `update` | Integration | `Comexio OS` (hub device) — the installed and the offered Comexio OS version with the release notes; installs on request, optionally after a configuration backup. See [Comexio OS updates](#comexio-os-updates-1). |
| `sensor` (diagnostic) | Integration | `Last configuration backup` — time of the last configuration backup taken before a Comexio OS update; the attributes hold the path, the size and the OS version. |
| `button` (configuration) | Integration | `Web-IO Range Check` — manually triggers the nightly analog Min/Max range guard on demand. |
| `button` (configuration) | Integration | `Fix Entity IDs` — moves existing entities to the stable, address-based entity IDs. History and statistics move along; automations, scripts and dashboards are not rewritten. |
| `button` (configuration, disabled by default) | Integration | `Uninstall Cleanup` — raises a Repair issue that removes what the integration created in Comexio: everything, or only the Markers / IOs / KNX / Quickbus / 1-Wire part (managed Function Plans, Web-IO devices and classes). KNX also resets the titles of the KNX bridge markers so they become free markers again; the shared `HA - TRIGGER` plan is only removed as a whole if it holds no other category's trigger pairs. Nothing is deleted until the Repair dialog is confirmed; progress and a result summary are shown as notifications. |

📖 **[Supported hardware →](docs/SUPPORTED_HARDWARE.md)** — which extensions and Quickbus devices are tested, and what does not work yet.

<!-- ha-marketplace:exclude-start -->

## 🚀 Installation

### Option 1: Marketplace / HACS (Recommended)
The integration is in the default catalog of the Marketplace (Home Assistant 2026.11 and newer) and of HACS (2026.10; earlier Home Assistant versions are not supported).

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=kayl-codes&repository=homeassistant-comexio&category=integration)

Or by hand:
1. Go to **Settings** > **Marketplace** (on 2026.10: **HACS** > **Integrations**).
2. Search for **Comexio** and open its page.
3. Download it and restart Home Assistant.

If you added it earlier as a custom repository, you don't have to change anything: updates keep coming in the same way.

### Option 2: Manual
1. Download this repository as a ZIP file.
2. Copy the `comexio` folder into your `custom_components` directory of Home Assistant.
3. Restart Home Assistant.

<!-- ha-marketplace:exclude-end -->

## ⚙️ Configuration (Setup)

1. In Home Assistant, go to **Settings > Devices & Services**.
2. Click **Add Integration** in the bottom right corner and search for **Comexio**.
3. Fill in your connection details:
   - **Host:** IP address or hostname of your Comexio server. Pre-filled with a server found as `comexio.<domain>` that is not set up yet; a server already set up is refused.
   - **Username / Password:** Your credentials for the web interface (Admin).
   - **API User / Pass (Optional):** For faster API calls via Basic Auth.
4. **Ignore lists (optional):** with marker or KNX import on, a second step asks which marker or KNX object IDs to leave out — no entity, no Web-IO command, no function plan connection. Leave the fields empty to import everything; the lists can be changed later in the options.
5. After the setup, the integration logs into Comexio and downloads the configuration.

> [!TIP]
> **Initial Setup:** When the integration starts for the first time, it will propose to automatically create the Web-IO device class in Comexio via the Home Assistant "Repairs" menu. Confirm this to activate full webhook functionality!

> [!TIP]
> **Changing connection details later:** If your Comexio IP address or passwords change, you do **not** need to re-add the integration. Open *Settings → Devices & Services → Comexio → ⋮ → Reconfigure* and update host, username, and passwords directly. Leave password fields blank to keep the existing password.
>
> **Admin password changed in Comexio:** If Comexio rejects the stored admin credentials of an existing entry — when the integration starts or on a poll — Home Assistant shows a *Re-authenticate Comexio* prompt under *Settings → Devices & Services*. Enter the current username and password there. Until then, the configuration poll stops and the integration does not try the rejected credentials again — only a Home Assistant restart or a reload of the entry tries them once more, and asks for reauth again if Comexio still refuses them. While you are first adding the integration, rejected credentials show an error in the setup form instead.

> [!NOTE]
> **Settings (⚙️)** — The gear icon opens non-security options: entity naming schemas, import flags, polling interval, webhook address, notifications, cover detection keywords, managed function plans (prefix, size, IO extensions, Quickbus devices), ignore lists, backup retention, and the bus-load and function plan watchdogs.

📖 **[Full configuration guide with screenshots →](docs/CONFIGURATION.md)**

## 🧠 Smart Lifecycle Management (How it works)

The integration manages the interface to Comexio completely autonomously. The system consists of three phases:

### 1️⃣ Periodic Audit (Consistency Check)
The *Data Update Coordinator* regularly checks in the background whether the configuration in HA still matches the Web-IO commands created in Comexio 100%.

### 2️⃣ Detection of Mismatches
If you adjust the logic in Comexio, HA detects this immediately and classifies the issue:
- ➕ **Missing:** An IO/Marker exists but doesn't have a webhook in Comexio yet.
- ✏️ **Rename:** A name was changed in Comexio, but the webhook still has the old name.
- 🔧 **Type Mismatch:** A type (Digital/Analog) has changed.
- 🗑️ **Orphan:** A webhook refers to a device that has long been deleted.
- 🌐 **IP Mismatch:** The IP of your HA server has changed.

### 3️⃣ Manual Repair (Delta Sync)
Instead of blindly overwriting everything (which might break your Comexio logic), HA creates a **Repair Issue**.
You can then decide via click whether you want to perform a **Full Sync** or a targeted **Delta-Sync** (e.g., "Only delete orphans"). The integration pauses between write operations (`asyncio.sleep`) to avoid overloading the Comexio server.

### Start in two stages
Home Assistant does not wait for the full config poll, which takes about 20 s against a slow Comexio. The first stage logs in, loads the config Comexio last sent and reads the live values of markers, KNX objects and IOs once, so the entities appear with values (measured: Home Assistant start 21.4 s → about 6 s). The full poll follows in the background. Until it has read the config, the sync, restores and the services that work on the function plans refuse with a message, and the entities show the saved values and take webhook pushes. If the config changed since it was saved, the entry reloads once with the poll up front. Without a saved config, and after a reload the integration triggers itself (sync, restore, changed options), the full poll runs up front as before. The button **Update values** reads the live values again at any time without the full poll.

## 📴 Offline Extension Handling

If a Comexio extension module (e.g. an RC or UD bus device) is offline or not reachable, the integration detects this automatically during the next coordinator poll and takes the following actions:

1. **Entities removed:** All sensors, switches, and binary sensors belonging to the offline extension are removed from the HA entity registry.
2. **Sub-device removed:** The extension's sub-device is deleted from the HA device list so no stale "Unavailable" card remains.
3. **Diagnostic sensor updated:** The `Offline Extensions` sensor on the hub device increments its count and lists the offline extension names in its `extensions` attribute.

When the extension comes back online, a full HA restart or integration reload will re-create all its entities and sub-device automatically.

> [!NOTE]
> Detection works by checking the `Identifier` field returned by the Comexio API. An online extension returns a serial number (e.g. `8505-2057-2326`), while an offline one only returns its model code (e.g. `5010`) without dashes.

**Renaming an extension in Comexio** is also handled automatically: the same stable serial number is used to detect the rename at the next HA restart, and the affected entities' `unique_id`s plus the device identifier/name are rewritten in place — `entity_id`s and statistics history are preserved instead of new, orphaned entities being created.

## 📊 Bus Workload Monitoring

The integration polls Comexio's internal bus/CPU workload (`Bus Workload` sensor, in %) and SD card presence (`SD Card Present`) independently of the main coordinator, every 10 seconds — fast enough to catch short spikes without waiting for the regular audit interval.

The integration only exposes the raw reading; it does not hard-code an "overloaded" threshold or alerting logic. Use Home Assistant's own tools for that — they already handle debounce/hysteresis correctly:

- **Sustained overload alert** — a `numeric_state` trigger with a `for:` duration on `sensor.comexio_<server>_bus_workload`:
  ```yaml
  trigger:
    - trigger: numeric_state
      entity_id: sensor.comexio_<server>_bus_workload
      above: 80
      for: "00:01:00"
  action:
    - action: notify.persistent_notification
      data:
        title: "Comexio bus overload"
        message: "Bus workload has been above 80% for over a minute."
  ```
- **Value-crossing without duration** — add a `threshold` helper (*Settings → Devices & Services → Helpers → Create Helper → Threshold*) pointing at the sensor for a ready-made `binary_sensor` with built-in hysteresis.

## 🔧 Extension Firmware Updates

Comexio can check every extension module on the local bus for available firmware updates — but it warns that running this check can briefly interrupt extension outputs. The integration therefore never polls it on a schedule. Instead, it piggybacks on the IO-Server software version it already tracks (`Version` diagnostic sensor): whenever that version changes, the extension firmware check runs once, at the next nightly window (04:00) — a base update makes a matching extension firmware update likely, so this catches it without any unattended risk on a normal day.

Results show up as one `update.*` entity per extension module (in that extension's device) plus one for the IO-Server base itself, each reporting installed/available firmware version through HA's standard `update` entity (visible in the Settings → *Updates available* overview). These are read-only — Comexio's install trigger isn't wired up, so use the Comexio admin UI to actually apply an update once one is found.

A configuration **"Check Firmware Now"** button forces the check on demand, bypassing the version gate (but not the underlying risk — the same brief output interruption Comexio warns about applies). Use it to test the `update.*` entities right away instead of waiting for both a version change and the nightly window.

### Comexio OS updates

The integration asks Comexio for the offered OS release on Monday to Friday at 08:00, 12:00, 16:00 and 20:00, and once five minutes after it starts. Beta releases and older versions are ignored. The result is the `update` entity **Comexio OS** on the hub device (visible in *Settings → Updates*): it shows the installed and the offered version and the release notes of Comexio's [download page](https://www.comexio.com/firmware-download/), or "No Update Infos" where they cannot be read. Until the first check has run, the offered version is unknown.

The entity can also install the release; it is sent once, and only when you choose to install. Tick **Backup** in the install dialog to save Comexio's configuration first (see below). The extension modules are not updated with it. While Comexio installs, the entity shows the progress:

| Progress | Meaning |
|---|---|
| 25 % | Comexio took the job and is installing |
| 26–74 % | Comexio reports a new progress text: each one moves the bar on by a part of what is left (an estimate, the number of steps is not known; never beyond 74 %) |
| 75 % | Comexio does not answer: it restarts |
| 99 % | Comexio answers again; the version is still to be checked |
| 100 % | Comexio answers with the new version; the entity shows it as installed and a notification says so |

With **Backup** ticked, the integration first downloads Comexio's configuration and saves it as `Konfiguration_<server>_<OS version>_<date_time>.cfg` in a directory on the Home Assistant server (options *Configuration backup directory*, default `comexio_backups` in the config directory, and *Configuration backups to keep*, default 3; see the [Configuration guide](docs/CONFIGURATION.md)). If the backup fails, the update is not started. The file holds the installation's passwords and is readable only by its owner; restoring it is done in the Comexio Studio. The diagnostic sensor `Last configuration backup` shows when the last one was taken. While Comexio installs, the text it reports itself appears, where it gives one, as the attribute `installation_message` of the entity.

Syncs, restores and function plan restarts wait until the update is over; the bus load watchdog does not restart Comexio meanwhile. If the new version does not show up (Comexio installs nothing for 5 minutes, 30 minutes pass, it refuses the login, or the certificate it presents stays unaccepted), a notification says so and the entity offers the release again; check the Comexio web interface before you start it a second time. A finished update usually brings a new certificate: the update then waits until the integration has accepted it (see [Firmware that replaces its certificate itself](#firmware-that-replaces-its-certificate-itself)). A restart or reload of Home Assistant during an update does not stop it: the next check that finds Comexio still installing follows it again, without starting it a second time. The same applies to an update you started in the Comexio web interface. Until a check has picked it up, syncs are not held back, so do not start one by hand meanwhile; the bus load watchdog asks Comexio before it restarts anything.

## 🧩 Function Plan Management

The integration can manage Comexio **function plans** directly from Home Assistant. All actions are available under *Developer Tools → Actions* (or in automations) and require the admin (RSA) credentials. Active plans are stopped, edited, and re-activated automatically.

| Action | What it does |
| :--- | :--- |
| `comexio.function_plan_connect` | Wires markers to their Web-IO commands in a plan (single IDs, lists, or `*` for all). |
| `comexio.function_plan_sort` | Sorts all plan elements by marker/KNX ID and snaps them to exact grid positions. |
| `comexio.function_plan_visualize` | Shows a text overview of all connections and unconnected elements. |
| `comexio.function_plan_stop` / `..._activate` | Manual plan lifecycle control (stop / save + activate). |
| `comexio.function_plan_restore` | Rolls a plan back to a stored backup snapshot — optionally as an independent copy instead of overwriting the source. |
| `comexio.function_plan_list_backups` | Returns all stored snapshots as a structured service response — filterable by plan, name, backup type, slot, and age; sortable by timestamp, plan, or slot. |
| `comexio.function_plan_delete_backups` / `..._purge_orphaned_backups` | Deletes one snapshot, all snapshots of a plan, or every stored backup — or, for purge, the snapshots of deleted plans past the retention period (kept ones excepted). |
| `comexio.function_plan_search` | Finds which plans contain elements matching a text query (same wildcard syntax as the preview card's search bar). |
| `comexio.function_plan_analyze` / `..._flow_diagram` | *Experimental:* flags likely wiring mistakes, and lays a plan out by signal-flow topology instead of its physical position. |
| `comexio.marker_delete` | Permanently deletes Markers with CategoryId 1 — created via the admin API (e.g. leftover KNX bridge markers) or with the Studio plan editor's "new marker". Markers placed in a function plan are never deleted — remove them from the plan first; if any plan cannot be read, nothing is deleted. An unplaced CategoryId 1 Marker is deleted without `force`, including one made in the plan editor. CategoryId 0 Markers (factory-provisioned or from Studio's marker list) are protected regardless of ID. Protected Markers are skipped and listed as `protected` with their reason, the rest is still deleted. With `force: true`, unplaced CategoryId 0 Markers are deleted too if they have no name. Accepts a single ID, a comma-separated list, or a `from-to` range; requires `confirm: true`. |

### Function plan watchdog

HA's markers, IOs, KNX objects and triggers only work while the function plans the integration manages run in Comexio. Their run state is read about every 60 s (more often while the plan card is open), so a plan stopped in Comexio Studio is noticed without a webhook. When a watched plan does not run:

- a **repair** offers to start it right away, and the **Managed Plans Problem** sensor turns on. The repair can also **ignore** the stop: repair and push go away while the plan stays watched (the sensor stays on), and its next stop after it has run again is reported anew. For a user plan it can also **stop watching** it;
- the notify services set in the options (**Function plan watchdog: push to**) get a push with a **Start plan** button, which disappears again once the plan runs;
- with **Plan Auto-Start (HA plans)** on (the default), the integration starts it again on its own. If the start is refused, or the plan stops again within 10 minutes, that counts as a failed attempt: after **2 failed attempts** (a refused start is retried at most once a minute) Auto-Start gives up on the plan — most likely the plan itself has an error — and raises a **Check function plan** repair plus an alarm push. The repair shows when the last attempt failed and when the watchdog last checked. Auto-Start resumes for that plan once it is seen running again (e.g. after you fixed it and started it from the repair or the push).

User plans that should always run can be added in the options (**Function plan watchdog: also watch user plans**). They get the same repair, sensor and push; **Plan Auto-Start (user plans)** is off by default. A plan HA itself just stopped (sort, connect, restore, bus-load cascade) is not judged for 5 minutes. After Comexio was unreachable (a failed setup attempt, poll or run-state fetch, or an emergency reboot by the bus-load watchdog) the watchdog neither reports nor starts stopped plans until it answers again and for 10 minutes from the first successful read — a rebooting Comexio starts its plans itself; a plan seen running still clears its report.

A picked user plan Comexio no longer has under its ID and name raises a repair and an alarm push. If its ID now holds another plan — the plan was renamed, or deleted and Comexio gave its ID to a new plan — both name that plan, and the repair offers to **watch it instead**. A plan renamed with its content unchanged (same ID, same content as its last backup) is followed on its own, watched or not: its backups continue under the new name instead of turning into orphaned backups, and a watchdog pick takes the new name — no alarm, no repair. The repair offers **take over the rename** only when that failed. A rename together with a content change is not recognised as one.

For a deleted plan, repair and push offer **Restore**: it rebuilds the plan from its newest backup as a new plan and starts it, and the pick follows it to its new ID. Before that, Comexio's plan list is read afresh. If the ID meanwhile holds a plan with the deleted plan's content — most likely the plan renamed — the Restore is refused, so no copy is built beside it; take the rename over in the repair instead. If the plan list cannot be read, the Restore fails and its notification names the cause.

📖 **[Function Plan Preview guide →](docs/FUNCTION_PLAN_PREVIEW.md)** — live SVG diagram, dashboard card, search, and debug box.

### 🗂️ Automatic Backups & Restore

Function plans are backed up automatically — no configuration needed:

- **Auto backups:** on every poll, but only when a plan's content changed — the **3 newest per plan**. **Change backups:** right before the integration modifies a plan — the **10 newest per plan**.
- Snapshots live in HA's `.storage` folder, so regular Home Assistant backups include them.
- **Restore** (`function_plan_restore`) brings back structure, positions and canvas settings, or rebuilds a deleted plan as a new one.
- **Deleted plans:** their backups are never deleted automatically. Once the **Orphaned backup retention** has passed, a repair asks whether to **keep** or **delete** them.

📖 **[Backup guide →](docs/BACKUPS.md)** — backup types, viewing and restoring a snapshot, backups of deleted plans.

### 🧱 Managed Cluster Plans

For large installations, marker/Web-IO pairs can be distributed across auto-managed plans named like `HA - Marker [1-100]`. The plan name prefix and the maximum number of marker pairs per plan are configurable in the integration options. Managed plans are labelled with a comment element inside Comexio so they are easy to recognise.

The same applies to IOs and Quickbus devices: each extension picked under **Extensions managed as IO cluster plans** gets a column in a plan `HA - IO [<ext>,...]`, and the devices picked under **Quickbus devices managed as QB cluster plans** stack in the columns of a plan `HA - QB [<device id>,...]`. The pairs-per-plan setting gives the column count (50 / 100 / 150 → 1 / 2 / 3). KNX objects get plans of their own (`HA - KNX [...]`, always 50 pairs), and so do 1-Wire sensors (`HA - 1Wire [1-100]`, by Comexio config id like the markers). Marker and KNX object IDs listed in the options' ignore lists get no entity and no wiring, see [CONFIGURATION.md](docs/CONFIGURATION.md#3-settings).

## 🔗 1-Wire Sensors

The sensors of Comexio's 1-Wire bus (temperature, humidity, air pressure, brightness, ...) become read-only entities on the device `<instance> 1-Wire` — a digital sensor as `binary_sensor`, every other one as `sensor`. The entity is named after the address and Comexio's name (`OT1 vTS1`); its id (`sensor.iosrv1_onewire_ot1`) carries only the address, so renaming a sensor in Comexio keeps the entity and its name follows with the next configuration poll. The prefix `OT` gives a temperature in °C, `OH` a humidity in %; every other prefix (`OP`, `OILL`, `OVDD`, ...) shows the bare number. Opt out via **Create entities for 1-Wire sensors** in the integration options (on by default); the **Uninstall Cleanup** button offers *1-Wire only*.

![1-Wire device in Home Assistant](docs/assets/ui/onewire_device_de.png)

- **Push only:** values are never polled. The sync creates a Web-IO class `<name> [1Wire]` with one command per sensor and wires it into managed plans `HA - 1Wire [1-100]` (the sensor ids give the range, like the marker plans); Comexio pushes each change to HA. After a restart an entity shows its last value until the next push.
- **First values:** a new sensor gets its entity after the next sync, and its value only once Comexio pushes it, which needs the Web-IO sync and one **restart of the Comexio server**, like every changed command. Until then the state is *unknown*.
- **Status with the configuration poll:** the 1-Wire monitor's status (read error, not found) is read with the configuration poll (scan interval). A sensor with a problem becomes unavailable, and the diagnostic `1-Wire problem` sensor lists it (`read_error`, `not_found`, `missing`). In the screenshot `OIB10` cannot be read.
- **Audit and repair** work like for the markers: a missing, renamed or extra 1-Wire command shows up in the sync status and is fixed by the sync.
- **Not shown:** a sensor whose type Comexio reports as neither digital nor analog, and a sensor whose Id another one already has (a function plan element names its sensor by the Id alone), get no Web-IO command and no entity. The log names them with a warning.

## 🔌 KNX Objects

Comexio's KNX/EIB gateway objects ("K-Elements") can be imported as HA entities like Markers and IOs — opt in via **Create entities for KNX objects** in the integration options (off by default). Digital objects are automatically classified by their KNX datapoint type, with a Repair-issue-driven flow for genuinely ambiguous DPTs.

📖 **[KNX Objects guide →](docs/KNX.md)** — naming, automatic unit/device-class detection, dimmer & blind (`cover`/`light`) support, DPT classification, the classification Repair flow, and known limitations.

## 🔒 Encrypted Connection (HTTPS)

When Comexio serves HTTPS, the integration connects encrypted and pins Comexio's certificate: at setup, and for existing entries at their next start. Comexio signs its certificate itself, so instead of a certificate authority the integration remembers its SHA-256 fingerprint (trust on first use) and announces the switch in a notification. The fingerprint is the SHA-256 value Comexio's admin page lists under its certificate hashes. Without HTTPS the connection stays on plain HTTP — unencrypted, including the admin login — and every start tries the switch again. *Reconfigure* shows which of the two is in use, and the pinned fingerprint.

### When the certificate changes

A certificate other than the pinned one is accepted on its own only under the rule for firmware that replaces its certificate itself (next section). Otherwise — for example after Comexio generated a new one with another issuer — what happens is:

1. **Nothing more goes to Comexio** — no login, no write — until you decide. While Home Assistant runs, the entities keep their last values and Comexio's webhook pushes keep updating them; switching or setting a value fails with a note about the certificate. After a restart the integration sets up from the config Comexio last sent: the entities stay but show unknown until Comexio pushes a value, and the plan, bus load, system and firmware checks wait until the certificate is accepted. Only without such a saved config (it is written at every successful poll) does the integration not load.
2. **A repair shows both fingerprints**, the pinned and the new one.
3. **An urgent push** goes to the notify services set under **Function plan watchdog: push to** (iOS: critical alert, Android: alarm stream — both through Do Not Disturb). A tap opens the repairs; its **Accept certificate** button accepts the new certificate right from the notification (iOS asks to unlock the phone first). A notify service not reachable yet, for example right after a restart, is retried at the next check.
4. **Check the fingerprint:** compare the new one with the SHA-256 value on Comexio's admin page.
5. **Confirm** — in the repair or with the button. The integration reads the certificate again, pins it only if it is the one you were shown and connects again, without a restart. The push disappears from the phone, as it does when the pinned certificate comes back on its own.

Should Comexio present yet another certificate meanwhile, nothing is pinned and that one gets a repair and push of its own. Should Comexio not answer when you tap the button, the push comes back so you can try again.

### Firmware that replaces its certificate itself

Comexio firmware up to 11.1.5 replaces its certificate on its own, again and again (#294). The integration then takes the new certificate over without asking when all of this holds:

- **Same issuer:** the new certificate names the same issuer and the same authority key identifier as the pinned one. The integration reads both from the pinned certificate by itself, at the first start that reaches Comexio with it — nothing to enter.
- **Known firmware:** the firmware Comexio last reported (from the last poll, kept across restarts) is at most 11.1.5. Unknown or newer firmware: you decide, as above.
- **Settled:** the new certificate is read again after a minute and has to be the same; one that keeps changing goes to you.
- **Not yet in your hands:** no certificate repair is open, and the rule has not turned this certificate down before.

It is then pinned as the repair would pin it, and you learn it from a notification and, on the notify services set under **Function plan watchdog: push to**, an urgent push (no button: nothing left to decide), both with the old and new fingerprint and the issuer. Compare the new fingerprint with Comexio's admin page anyway; if it differs, reconfigure the entry. If any condition fails, everything runs as described above.

Removing the entry takes the notification off again, and the push too, from the Companion apps it went to since the last start of Home Assistant and, while the entry still has a pinned certificate, from the Companion apps set under **Function plan watchdog: push to**. A notify group, a Companion app no longer registered and a push from before a restart of an entry without a pinned certificate get no removal; that push stays until you swipe it away.

### Why it works this way

- **A pin instead of a certificate authority:** Comexio signs its certificate itself, so no authority vouches for it. The pinned fingerprint is the only proof that Home Assistant talks to your Comexio and not to a device that took over its address.
- **Accepted automatically only under the issuer rule:** a device answering in Comexio's place presents another certificate too. Accepting it without asking would hand it the admin login the integration sends next. So the integration goes quiet and asks — an interruption, but no leaked credentials. The issuer rule narrows that, it does not lift it: issuer and key identifier are part of the certificate and can be copied into a forged one. It only spares you the question for the certificate changes this firmware is known to make.
- **No check by serial number or hardware, and no fresh firmware read:** reading them needs a login, which would already hand the admin credentials to whoever answers. The rule uses the firmware version read earlier, over the pinned connection.
- **Only the certificate you were shown:** the button and the repair read the certificate again and pin it only if it matches the one you checked; an older push cannot pin a certificate that came up later.
- **Only an administrator:** the button counts only when the companion app belongs to a Home Assistant administrator, as the repair needs an administrator too.
- **Nothing secret in the push:** the fingerprints are hashes of a public certificate.

*Reconfigure* asks before it touches the pin: when the host of an encrypted entry answers no HTTPS, it asks whether to switch to unencrypted HTTP; when a new host presents another certificate, it shows the pinned and the presented fingerprint and asks whether to trust it. Apart from the TLS handshake that reads the certificate, nothing — not even the login test — is sent before you confirm.

The diagnostic `Connection` sensor (`sensor.<server>_connection`) shows the state — `https`, `http` or `certificate_changed` — so an automation can watch it. It follows the repair while the integration is loaded, also after a restart that met a changed certificate, and shows `certificate_changed` too while the integration checks a changed certificate before taking it over on its own (Home Assistant sends nothing to Comexio during that check either); only when such a restart finds no saved config does the integration not load, so the sensor is `unavailable` and the repair alone tells why. A trigger `from: https` catches both:

```yaml
triggers:
  - trigger: state
    entity_id: sensor.iosrv1_connection
    from: https
actions:
  - action: notify.persistent_notification
    data:
      title: "Comexio connection"
      message: "The connection to Comexio is no longer HTTPS with the pinned certificate: {{ states('sensor.iosrv1_connection') }}"
```

Its attributes name the pinned fingerprint and `pinned_at`, when it was pinned (empty for a certificate pinned before this was recorded); `presented_fingerprint` appears only while the repair is open or such a check runs. HA's own "last changed" cannot tell when the pin was made: it restarts with every restart.

The diagnostic `Certificate valid until` sensor (`sensor.<server>_certificate_expiry`, only on an encrypted entry) shows when the pinned certificate expires; the attribute `valid_from` says when it started. It reads the certificate from a bare TLS handshake — no request, no credentials — at startup and once a day, and takes the dates only from the pinned certificate: another certificate is the repair's business and changes nothing here. A failed read keeps the last date, across restarts as well; `unknown` means not read yet or a certificate without readable dates, never one that does not expire. An automation can warn ahead of time, for example 30 days before:

```yaml
triggers:
  - trigger: template
    value_template: "{{ states('sensor.iosrv1_certificate_expiry') | as_datetime(None) is not none and states('sensor.iosrv1_certificate_expiry') | as_datetime < now() + timedelta(days=30) }}"
actions:
  - action: notify.persistent_notification
    data:
      title: "Comexio certificate"
      message: "Comexio's certificate expires on {{ states('sensor.iosrv1_certificate_expiry') | as_datetime | as_local }}"
```

## 🔐 Webhook Security

Comexio pushes live values to Home Assistant through webhooks, and that endpoint takes no login. Every Web-IO command therefore pushes to a **webhook ID of its own**, derived from a secret that stays in Home Assistant, and a request is only accepted if its ID and its content belong together. The commands are rewritten automatically at night; **afterwards the Comexio server has to be restarted once** (a notification tells you when). Nothing is lost in the meantime: the old and the new IDs work side by side until the switch-over is verified.

📖 **[Webhook security guide →](docs/WEBHOOK_SECURITY.md)** — why this was necessary, how the switch-over runs and why the restart matters.

## 🐛 Troubleshooting

- **Notification "Comexio: restart needed":** All Web-IO commands now have their own webhook ID, but Comexio only sends a changed command after a restart. Restart the Comexio server; the old ID is switched off at the next nightly run after that. See the [Webhook security guide](docs/WEBHOOK_SECURITY.md).

- **"Web-IO device is blocked (in use)":** You are trying to do a *Full Sync*, but the Web-IO device is already connected in a function plan in Comexio. The integration detects this and falls back automatically and safely to the *Delta-Sync* to patch only individual commands.
- **No updates in HA (Webhooks don't arrive):** Make sure that the IP address stored in Comexio matches HA. If the HA IP has changed, you will be offered the "Update IP" option in the repair menu. To push over HTTPS (e.g. to a reverse proxy), pick *External HA URL* or *Custom address* under **Webhook address** in the settings, see [CONFIGURATION.md](docs/CONFIGURATION.md#3-settings).
- **Extension entities don't reappear after coming back online:** Reload the integration via *Settings → Devices & Services → Comexio → ⋮ → Reload*. The coordinator will re-detect the extension as online and restore all its entities.
- **KNX analog values above ~1,000,000 get rounded/corrupted:** See the [KNX Objects guide](docs/KNX.md#9-known-limitations) — this is a Comexio firmware bug, not an integration issue.
- **"Entity IDs not following the Comexio scheme" after updating:** Entities created before v0.11.0 keep their old, name-based entity IDs. The Repair issue (or the **Fix Entity IDs** button) renames them to the stable scheme; history and statistics move along. Automations, scripts and dashboards are **not** rewritten — the Repair issue shows how many automations/scripts still use the old IDs, so update those afterwards. You can also ignore the issue and keep the old IDs.
- **Updating from a KNX pre-release (v0.10.0-rc1 … rc3):** Those versions built the KNX Function Plans, Web-IO device/class and bridge markers in a layout the final release no longer uses. After the update, a one-time **Clean up KNX pre-release leftovers** Repair issue appears (with "KNX only" preselected) if such leftovers exist — confirm it, then run a sync to rebuild the KNX part cleanly. Marker and IO plans are not touched.

## 🤝 Contributing
Pull Requests are highly welcome! If you find bugs or have feature requests, please create an issue in the GitHub repository.

## 📄 License
This project is licensed under the MIT License.
