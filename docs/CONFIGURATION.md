# Comexio — Configuration Guide

🌍 *[🇩🇪 Auf Deutsch lesen (Read this in German)](#-deutsch)*

---

## Table of Contents

1. [Initial Setup](#1-initial-setup)
2. [Integration Overview](#2-integration-overview)
3. [Settings](#3-settings)
4. [Reconfigure Connection](#4-reconfigure-connection)
5. [WebIO Sync](#5-webio-sync)
6. [Initial Repair](#6-initial-repair)

---

## 1. Initial Setup

Navigate to **Settings → Devices & Services → Add Integration** and search for **Comexio**.

<img src="assets/ui/0_setup_dialog-1_en.png" width="320">

| Field | Description |
|-------|-------------|
| **① Instance Name** | Unique prefix for all entity IDs (e.g. `iosrv1`). Cannot be changed after setup. |
| **② Host / IP** | IP address or hostname of your Comexio IO-Server, optionally with a port (`comexio.local:8443`). Pre-filled with the address of the first `comexio.<domain>` that resolves and is not set up yet, otherwise `192.168.1.100`. A server that is already set up — same host or same address — is refused. |
| **③ Username** | Admin UI username (default: `admin`). |
| **④ Password** | Admin UI password. |
| **⑤ API Username** | Basic Auth username for fast value writes (optional). Only the digital outputs `Q*` and `DG*` use it. Every other IO, the analog outputs AO1–AO4 among them, is written over the admin login instead: Comexio refuses those over the API. |
| **⑥ API Password** | Basic Auth password (optional). |
| **⑦ Create marker entities** | Import Comexio Markers as HA entities. |
| **⑧ Create IO entities** | Import physical IOs as HA entities. |
| **⑨ Device class name** | Name of the Web-IO device class created in Comexio (default: `HomeAssistant`). |
| **⑩ Polling interval** | Background polling interval in minutes. |

#### Comexio API settings (fields ⑤ and ⑥)

The API user and password must match the Comexio **Api** page (in the Comexio Studio). Writes over the API fail with the message “Forbidden” or a timeout if that page does not allow them, so set it up like this:

<img src="assets/ui/api_config_comexio_de.png" width="640">

| Setting on the Comexio page | Value for Home Assistant |
|---|---|
| **Apizugriff** | **Aktiv**. With **Inaktiv** Comexio does not answer `/api/` at all: a write waits 120 s and then fails with a timeout. |
| **Verwende Login** | On, with the user and password from fields ⑤ and ⑥. |
| **Ein- und Ausgänge** | **Lesen und Schreiben**, otherwise digital outputs `Q*` and `DG*` cannot be written. |
| **Merker** | **Lesen und Schreiben**. With **Lesen** only, Comexio answers every write with “Forbidden”. **Einzelauswahl** allows only the markers listed. |
| **1-Wire** | **Lesen** is enough: 1-Wire values reach Home Assistant by push, not by the API. |
| **TCP-Schnittstelle / Port** | Leave as it is (default 1574). Changing the port did not change the behaviour of `/api/` in our tests. |

If a write fails, the log line names the cause when Comexio can be asked: the API inactive, or the access level of the data type. A failure with HTTP 503 (“Service Unavailable”) means Comexio itself did not answer correctly; the integration does not repeat that write, because it cannot tell whether Comexio already executed it.

After a successful login test, a second step asks for the **ignore lists** of every category whose import is on (Markers, KNX objects): the IDs listed there get no entity, no Web-IO command and no function plan connection. Leave the fields empty to import everything — the lists can be changed later in the [Settings](#3-settings), where each field only shows while its import is on. The same step has the field **IO types that are not imported** (while IO import is on), pre-filled with `QI, TL, UL`: these three types report so many value changes that Comexio cannot work them off and the bus load builds up, see [Supported Hardware](SUPPORTED_HARDWARE.md). Without Marker, KNX and IO import this step is skipped.

The field for the IO types (the same field is in the [Settings](#3-settings)):

<img src="assets/ui/ignored_io_types_en.png" width="480">

HA then confirms the new device:

<img src="assets/ui/0_setup_dialog-2_en.png" width="320">

---

## 2. Integration Overview

After setup the integration appears under **Settings → Devices & Services → Comexio**.

<img src="assets/ui/1_integration_device-1_en.png" width="560">

The entry shows the instance name, IP address, device count, and entity count. The ⚙️ icon opens [Settings](#3-settings); the ⋮ menu contains **Reconfigure** and **Reload**.

---

## 3. Settings

Open via the **⚙️ icon** on the integration entry. Contains non-credential options only — connection details are managed separately via [Reconfigure](#4-reconfigure-connection).

<img src="assets/ui/2_integration_conf-1_en.png" width="320">

| Field | Description |
|-------|-------------|
| **Naming schema — Markers** | Template for entity names. Variables: `{MarkerId}`, `{MarkerTitle}` |
| **Naming schema — IOs** | Template for entity names. Variables: `{ExtName}`, `{IoId}`, `{IoTitle}`. Default `{IoId} {IoTitle}` — the extension already appears via the device name. An IO without a description gets the title `#nn`. Entity IDs never depend on the schema. |
| **Naming schema — KNX objects** | Template for entity names. Variables: `{KnxId}`, `{KnxTitle}`. See the [KNX Objects guide](KNX.md). |
| **Create marker entities** | Enable/disable Marker import. |
| **Create IO entities** | Enable/disable IO import. |
| **IO types that are not imported** | IO types (the letters of an IO identifier: `QI4` is type `QI`) that get no entity and no Web-IO command. Any type can be added, each only once. New installations start with `QI, TL, UL`: these report so many value changes that Comexio cannot work them off and the bus load builds up (see [Supported Hardware](SUPPORTED_HARDWARE.md)). An installation set up before this option imports everything until you fill it. Run the sync button after a change: it removes the Web-IO commands of the left-out IOs, and their entities disappear. The field stays editable while IO import is off; the list then takes effect once the import is switched on. |
| **Create KNX object entities** | Enable/disable KNX import (off by default), see the [KNX Objects guide](KNX.md). |
| **Create Quickbus device entities** | Enable/disable the read-only Quickbus entities (on by default). |
| **Create entities for 1-Wire sensors** | Enable/disable the read-only 1-Wire sensors and the 1-Wire problem sensor (on by default). Values arrive by push, see [1-Wire sensors](../README.md#-1-wire-sensors). |
| **Polling interval** | Dropdown (1 – 1440 min). Prefer longer intervals — live values arrive via webhook. |
| **Webhook address** | Where Comexio pushes live values. *Automatic*: HA's local address. *External HA URL*: host and port of the external URL from HA's network settings (`https` without a port means 443). *Custom address*: a URL entered in a second step (`http(s)://host[:port]`, no path). With an external or custom address the push leaves your network and goes over the internet. A plain `http://` address is therefore only accepted inside the local network (private IPs, single-label names, local domains such as `fritz.box` or `.local`); elsewhere use `https://`. If the external URL is missing or unusable, the integration falls back to the automatic address, logs a warning, and the Repair issue says that its fix writes the automatic address. After a change the Repair issue offers **Update HA Server Address (IP:Port)**, which rewrites only the address of the Web-IO devices. The Web-IO commands stay unchanged on HTTP, also for an `https://` address: Comexio picks HTTP or HTTPS itself. |
| **Show sync notifications** | Display pop-up progress messages during WebIO sync. |
| **Ignore Web-IO warnings** | Suppress the Repair issue when the Web-IO class is out of sync. |
| **Show offline extension entities** | Show entities of offline modules as *Unavailable* instead of hiding them. |
| **Cover detection keywords** | Comma-separated keywords; an analog marker whose name contains one becomes a 0–100 % number/sensor (default `rollo, jalousie, blind, markise, awning`). A marker name with `temp`, `setpoint`, `°C` or the word `Grad` becomes a °C temperature (−273 to 10,000); a bare `Soll` does not. |
| **Name prefix for managed function plans** | Prefix of the cluster plans the integration creates and manages (default `HA`, e.g. `HA - Marker [1-100]`). |
| **Max. pairs per managed function plan** | Web-IO + marker pairs per cluster plan before a new one is started. For IO and Quickbus plans 50 / 100 / 150 mean 1 / 2 / 3 columns. KNX plans always hold 50. |
| **Extensions managed as IO cluster plans** | Extensions whose IOs are wired into a managed plan `HA - IO [<ext>,...]`, one column per extension. Offline extensions are not offered. Only these extensions get Web-IO commands, so only their IOs push values to Home Assistant; the others are read by the poll interval alone. For a **Doorstation**, tick its extension here and run the sync: without it the doorbell event (`DI1`-`DI3`) never rings and the **Last bell picture** / **Last motion picture** are read only by the 5-minute timer instead of about 5 seconds after the push (not yet verified against a real Doorstation). Camera and pictures work either way. The repair **Doorstation without function plan assignment** names the extensions still missing here. |
| **Quickbus devices managed as QB cluster plans** | Quickbus devices whose IOs are wired into a managed plan `HA - QB [<device id>,...]`; only these get Web-IO commands and report values. All devices until you change it. |
| **Marker IDs / KNX object IDs to exclude** | IDs and ranges (`123, 456`, `M123`, `8-12`) that get no entity and no function plan wiring. Only described objects can be ignored. An ignored `[TRIG]` source also loses its trigger pair. A range stays as written and covers IDs created later; a single ID whose source is gone is removed, and so is a KNX bridge marker — those cannot be ignored. A category with no objects on the server and its import off hides its list; the saved list is kept. |
| **Orphaned backup retention** | Months after which a repair asks whether to keep or delete the backups of a plan deleted in Comexio. Nothing is deleted without your confirmation. See the [Backup guide](BACKUPS.md). |
| **Configuration backup directory** | Where the "Backup" option of the Comexio OS update (update entity "Comexio OS") saves Comexio's configuration, on the Home Assistant server. Default: `comexio_backups` in the config directory; the config directory and `allowlist_external_dirs` are allowed, but never the `www` folder (it is served without a login). The file is named `Konfiguration_<server>_<OS version>_<date_time>.cfg` and only the owner can access it (file 0600, directory 0700). It holds the installation's passwords; restoring is done in the Comexio Studio. If the backup fails, the update is not started. |
| **Configuration backups to keep** | How many backups of this Comexio stay in the directory (default 3). Writing a new one deletes the oldest beyond that; only files with this integration's name pattern for this Comexio are touched. The "Last configuration backup" sensor shows time and path of the last one. |
| **Enable Bus-Load Watchdog** / **Allow automatic Comexio reboot** | On a sustained bus-load rise, restart the HA-managed cluster plans. The reboot option (off by default) reboots Comexio without asking when the load averages above 90 % for 5 minutes. |
| **Function plan watchdog: push to** | Notify services that get a push when a watched plan stops or is deleted, and an urgent push when Comexio presents another TLS certificate. See [Function plan watchdog](../README.md#function-plan-watchdog). |
| **Function plan watchdog: also watch user plans** | User plans that should always run; they get the same repair, problem sensor and push as the HA plans. |

The sensor "Last configuration backup" (diagnostic) shows the time of the last backup; its attributes hold the path, the size and the Comexio OS version the backup was taken from:

<img src="assets/ui/config_backup_sensor_de.png" width="420">

---

## 4. Reconfigure Connection

Open via **⋮ → Reconfigure** on the integration entry. Allows updating host, username, and passwords without re-adding the integration. A new host that another entry already uses is refused.

<img src="assets/ui/2_integration_reconf-1_en.png" width="320">

> **Tip:** Leave password fields blank to keep the existing password. The integration runs a connection test before saving and reloads automatically on success.

> **Rejected credentials:** If Comexio refuses the stored admin credentials (when the integration starts or on a poll), HA starts a *Re-authenticate Comexio* flow instead — enter the current username and password there. Until the credentials are updated, the configuration poll stops and the integration does not try the refused credentials again — only a Home Assistant restart or a reload of the entry tries them once more, and starts the reauth flow again if Comexio still refuses them. While the integration is first being added, refused credentials show an error in the setup form instead.

---

## 5. WebIO Sync

The integration creates and manages a *Web-IO* device class in Comexio automatically. The sync controls are exposed as diagnostic entities on the hub device.

**Idle state — ready to sync:**

<img src="assets/ui/2_integration_diagnostic-1_en.png" width="300">

**Active state — sync in progress:**

<img src="assets/ui/2_integration_diagnostic-2_en.png" width="300">

| Entity | Description |
|--------|-------------|
| **WebIO Sync Start** | Triggers a delta or full-recreate sync. Unavailable while a sync is running. |
| **WebIO Sync Cancel** | Cancels an in-progress sync. Only active during a running sync. The step already running finishes; no further Web-IO command, Web-IO class or function plan wiring stage starts. What already ran stays in place. The result opens with *Sync cancelled by user* and names what was left out: *Not synced* lists the Web-IO classes, *Not started* the wiring stages. The status sensor then shows `partial`. |
| **WebIO Sync Status** | Sensor reporting `idle`, `syncing`, `partial` (shown as *Incomplete*: the run finished or was cancelled, but not everything was written) or `error` (the run aborted). |

**Entity state details (developer tools):**

<img src="assets/ui/2_integration_webiosync-1_en.png" width="640">

<img src="assets/ui/2_integration_webiosync-2_en.png" width="640">

---

## 6. Initial Repair

When the integration starts for the first time — or the Web-IO class is missing in Comexio — a **Repair issue** appears automatically:

<img src="assets/ui/3_initialrepair_dialog-1_en.png" width="360">

Confirming the repair creates the Web-IO device class and all webhook commands in Comexio. A notification tracks progress:

<img src="assets/ui/3_initialrepair_notification-1_en.png" width="300">

A final notification confirms success with the elapsed time:

<img src="assets/ui/3_initialrepair_notification-2_en.png" width="300">

---

*[← Back to README](../README.md)*

---

# 🇩🇪 Deutsch

🌍 *[🇬🇧 Read this in English](#comexio--configuration-guide)*

---

## Inhaltsverzeichnis

1. [Ersteinrichtung](#1-ersteinrichtung)
2. [Integrationsübersicht](#2-integrationsübersicht)
3. [Einstellungen](#3-einstellungen)
4. [Verbindung neu konfigurieren](#4-verbindung-neu-konfigurieren)
5. [WebIO Sync](#5-webio-sync-1)
6. [Ersteinrichtung (Reparatur)](#6-ersteinrichtung-reparatur)

---

## 1. Ersteinrichtung

Navigiere zu **Einstellungen → Geräte & Dienste → Integration hinzufügen** und suche nach **Comexio**.

<img src="assets/ui/0_setup_dialog-1_de.png" width="320">

| Feld | Beschreibung |
|------|--------------|
| **① Instanz Name** | Eindeutiger Präfix für alle Entity-IDs (z. B. `iosrv1`). Kann nach dem Setup nicht geändert werden. |
| **② Host / IP-Adresse** | IP-Adresse oder Hostname des Comexio IO-Servers, optional mit Port (`comexio.local:8443`). Vorbelegt mit der Adresse des ersten auflösbaren `comexio.<domain>`, der noch nicht eingerichtet ist, sonst `192.168.1.100`. Ein bereits eingerichteter Server — gleicher Host oder gleiche Adresse — wird abgewiesen. |
| **③ Benutzername** | Benutzername für die Admin-Oberfläche (Standard: `admin`). |
| **④ Passwort** | Passwort für die Admin-Oberfläche. |
| **⑤ API Benutzername** | Basic-Auth-Benutzername für schnelle API-Schreibzugriffe (optional). |
| **⑥ API Passwort** | Basic-Auth-Passwort (optional). |
| **⑦ Merker als Entitäten anlegen** | Comexio-Merker als HA-Entitäten importieren. |
| **⑧ Ein- und Ausgänge anlegen** | Physische IOs als HA-Entitäten importieren. |
| **⑨ Name der Geräteklasse** | Name der Web-IO-Geräteklasse in Comexio (Standard: `HomeAssistant`). |
| **⑩ Abfrageintervall** | Hintergrund-Polling-Intervall in Minuten. |

#### Comexio-API-Einstellungen (Felder ⑤ und ⑥)

Benutzer und Passwort müssen zur Seite **Api** in der Comexio Studio passen. Schreibzugriffe über die API schlagen mit „Forbidden“ oder einem Timeout fehl, wenn diese Seite sie nicht erlaubt. So ist sie einzurichten:

<img src="assets/ui/api_config_comexio_de.png" width="640">

| Einstellung in Comexio | Wert für Home Assistant |
|---|---|
| **Apizugriff** | **Aktiv**. Bei **Inaktiv** antwortet Comexio auf `/api/` gar nicht: ein Schreibzugriff wartet 120 s und scheitert dann mit einem Timeout. |
| **Verwende Login** | An, mit Benutzer und Passwort aus den Feldern ⑤ und ⑥. |
| **Ein- und Ausgänge** | **Lesen und Schreiben**, sonst lassen sich die digitalen Ausgänge `Q*` und `DG*` nicht schreiben. |
| **Merker** | **Lesen und Schreiben**. Bei **Lesen** allein beantwortet Comexio jeden Schreibzugriff mit „Forbidden“. **Einzelauswahl** erlaubt nur die markierten Merker. |
| **1-Wire** | **Lesen** genügt: 1-Wire-Werte kommen per Push, nicht über die API. |
| **TCP-Schnittstelle / Port** | So lassen (Standard 1574). Ein geänderter Port hat das Verhalten von `/api/` in unseren Tests nicht verändert. |

Ein Fehler mit HTTP 503 („Service Unavailable“) heißt, dass Comexio selbst nicht korrekt geantwortet hat. Die Integration wiederholt diesen Schreibzugriff nicht, weil nicht feststellbar ist, ob Comexio ihn bereits ausgeführt hat.

Nach erfolgreichem Login-Test fragt ein zweiter Schritt nach den **Ignorier-Listen** jeder Kategorie, deren Import eingeschaltet ist (Merker, KNX-Objekte): Die dort eingetragenen IDs bekommen keine Entität, keinen Web-IO-Befehl und keine Logikplan-Verbindung. Leer lassen, um alles zu importieren — die Listen lassen sich später in den [Einstellungen](#3-einstellungen) ändern; dort erscheint jedes Feld nur, solange sein Import eingeschaltet ist. Im selben Schritt steht das Feld **IO-Typen, die nicht importiert werden** (solange der IO-Import an ist), vorbelegt mit `QI, TL, UL`: Diese drei Typen melden so viele Wertänderungen, dass Comexio sie nicht abführen kann und sich die Bus-Last aufschaukelt, siehe [Unterstützte Hardware](SUPPORTED_HARDWARE.md). Ohne Merker-, KNX- und IO-Import entfällt dieser Schritt.

Das Feld für die IO-Typen (dasselbe Feld steht in den [Einstellungen](#3-einstellungen)):

<img src="assets/ui/ignored_io_types_de.png" width="480">

Danach bestätigt HA die Anlage des neuen Geräts:

<img src="assets/ui/0_setup_dialog-2_de.png" width="320">

---

## 2. Integrationsübersicht

Nach dem Setup erscheint die Integration unter **Einstellungen → Geräte & Dienste → Comexio**.

<img src="assets/ui/1_integration_device-1_de.png" width="560">

Der Eintrag zeigt Instanzname, IP-Adresse, Geräteanzahl und Entitätenanzahl. Das ⚙️-Icon öffnet die [Einstellungen](#3-einstellungen); das ⋮-Menü enthält **Neu konfigurieren** und **Neu laden**.

---

## 3. Einstellungen

Öffnen über das **⚙️-Icon** am Integrationseintrag. Enthält ausschließlich nicht-sicherheitskritische Optionen — Verbindungsdaten werden separat über [Neu konfigurieren](#4-verbindung-neu-konfigurieren) verwaltet.

<img src="assets/ui/2_integration_conf-1_de.png" width="320">

| Feld | Beschreibung |
|------|--------------|
| **Namensschema — Merker** | Vorlage für Entity-Namen. Variablen: `{MarkerId}`, `{MarkerTitle}` |
| **Namensschema — IOs** | Vorlage für Entity-Namen. Variablen: `{ExtName}`, `{IoId}`, `{IoTitle}`. Standard `{IoId} {IoTitle}` — die Extension steht bereits im Gerätenamen. Ein IO ohne Beschreibung erhält den Titel `#nn`. Entity-IDs hängen nie vom Schema ab. |
| **Namensschema — KNX-Objekte** | Vorlage für Entity-Namen. Variablen: `{KnxId}`, `{KnxTitle}`. Siehe [KNX-Leitfaden](KNX.md). |
| **Merker als Entitäten anlegen** | Merker-Import aktivieren/deaktivieren. |
| **Ein- und Ausgänge anlegen** | IO-Import aktivieren/deaktivieren. |
| **IO-Typen, die nicht importiert werden** | IO-Typen (die Buchstaben eines IO-Bezeichners: `QI4` ist Typ `QI`), die weder Entität noch Web-IO-Befehl bekommen. Jeder Typ kann hinzugefügt werden, jeder nur einmal. Neue Installationen starten mit `QI, TL, UL`: Diese melden so viele Wertänderungen, dass Comexio sie nicht abführen kann und sich die Bus-Last aufschaukelt (siehe [Unterstützte Hardware](SUPPORTED_HARDWARE.md)). Eine vor dieser Option eingerichtete Installation importiert weiter alles, bis du das Feld füllst. Nach einer Änderung den Sync-Button drücken: Er entfernt die Web-IO-Befehle der weggelassenen IOs, ihre Entitäten verschwinden. Das Feld bleibt auch bei ausgeschaltetem IO-Import bearbeitbar; die Liste wirkt dann, sobald der Import eingeschaltet wird. |
| **KNX-Objekte als Entitäten anlegen** | KNX-Import aktivieren/deaktivieren (Standard aus), siehe [KNX-Leitfaden](KNX.md). |
| **Quickbus-Geräte als Entitäten anlegen** | Die Nur-Lese-Entitäten der Quickbus-Geräte aktivieren/deaktivieren (Standard an). |
| **1-Wire-Sensoren (Temperatur, Feuchte, ...) als Entitäten anlegen** | Die Nur-Lese-Entitäten der 1-Wire-Sensoren und den Sensor 1-Wire-Problem aktivieren/deaktivieren (Standard an). Die Werte kommen per Push, siehe [1-Wire-Sensoren](../README.md#-1-wire-sensoren). |
| **Abfrageintervall** | Dropdown (1 – 1440 min). Längere Intervalle bevorzugen — Live-Werte kommen per Webhook. |
| **Webhook-Adresse** | Wohin Comexio die Live-Werte pusht. *Automatisch*: die lokale Adresse von HA. *Externe HA-URL*: Host und Port der externen URL aus den HA-Netzwerkeinstellungen (`https` ohne Port bedeutet 443). *Eigene Adresse*: eine URL, die in einem zweiten Schritt eingegeben wird (`http(s)://host[:port]`, ohne Pfad). Mit externer oder eigener Adresse verlässt der Push dein Netzwerk und läuft über das Internet. Eine reine `http://`-Adresse wird deshalb nur im lokalen Netz akzeptiert (private IPs, Namen ohne Punkt, lokale Domains wie `fritz.box` oder `.local`); sonst `https://` verwenden. Fehlt die externe URL oder ist sie nicht nutzbar, weicht die Integration auf die automatische Adresse aus, schreibt eine Warnung ins Log, und das Reparatur-Issue sagt, dass seine Korrektur die automatische Adresse schreibt. Nach einer Änderung bietet das Reparatur-Issue **HA Server-Adresse (IP:Port) aktualisieren** an; das schreibt nur die Adresse der Web-IO-Geräte neu. Die Web-IO-Befehle bleiben unverändert auf HTTP, auch bei einer `https://`-Adresse: Comexio wählt HTTP oder HTTPS selbst. |
| **Fortschritts-Popups anzeigen** | Fortschrittsmeldungen während des WebIO-Syncs anzeigen. |
| **Web-IO-Warnung ignorieren** | Reparatur-Issue unterdrücken, wenn die Web-IO-Klasse nicht synchron ist. |
| **Offline-Extensions anzeigen** | Entitäten offline gegangener Module als *Nicht verfügbar* anzeigen statt ausblenden. |
| **Schlüsselwörter Rollladen-Erkennung** | Kommaseparierte Liste; ein analoger Merker, dessen Name eines davon enthält, wird zur 0–100-%-Zahl bzw. zum %-Sensor (Standard `rollo, jalousie, blind, markise, awning`). Ein Merkername mit `temp`, `setpoint`, `°C` oder dem Wort `Grad` wird zur °C-Temperatur (−273 bis 10 000); ein bloßes `Soll` reicht dafür nicht. |
| **Namenspräfix für verwaltete Logikpläne** | Präfix der Cluster-Pläne, die die Integration anlegt und verwaltet (Standard `HA`, z. B. `HA - Marker [1-100]`). |
| **Max. Paare pro verwaltetem Logikplan** | Web-IO- + Merker-Paare pro Cluster-Plan, bevor ein neuer begonnen wird. Bei IO- und Quickbus-Plänen bedeuten 50 / 100 / 150 eine / zwei / drei Spalten. KNX-Pläne fassen immer 50. |
| **Als IO-Cluster-Pläne verwaltete Erweiterungen** | Erweiterungen, deren IOs in einen verwalteten Plan `HA - IO [<Ext>,...]` verdrahtet werden, eine Spalte pro Erweiterung. Offline-Erweiterungen werden nicht angeboten. Nur diese Erweiterungen erhalten Web-IO-Befehle, nur deren IOs pushen also Werte an Home Assistant; die übrigen werden allein über das Poll-Intervall gelesen. Bei einer **Doorstation** hake ihre Erweiterung hier an und starte den Sync: Ohne Haken klingelt das Klingel-Ereignis (`DI1`-`DI3`) nie, und **Letztes Klingelbild** / **Letztes Bewegungsbild** werden nur vom 5-Minuten-Timer statt etwa 5 Sekunden nach dem Push gelesen (an einer echten Doorstation noch nicht geprüft). Kamera und Bilder funktionieren in beiden Fällen. Die Reparatur **Doorstation ohne Logikplan-Zuweisung** nennt die Erweiterungen, die hier noch fehlen. |
| **Als QB-Cluster-Pläne verwaltete Quickbus-Geräte** | Quickbus-Geräte, deren IOs in einen verwalteten Plan `HA - QB [<Geräte-ID>,...]` verdrahtet werden; nur diese erhalten Web-IO-Befehle und melden Werte. Alle Geräte, bis du es änderst. |
| **Merker-IDs / KNX-Objekt-IDs ausschließen** | IDs und Bereiche (`123, 456`, `M123`, `8-12`), die keine Entität und keine Logikplan-Verdrahtung erhalten. Nur Objekte mit Beschreibung lassen sich ignorieren. Eine ignorierte `[TRIG]`-Quelle verliert auch ihr Trigger-Paar. Ein Bereich bleibt wie eingegeben und erfasst auch später angelegte IDs; eine einzelne ID, deren Quelle verschwunden ist, wird entfernt, ebenso ein KNX-Brückenmerker — diese lassen sich nicht ignorieren. Eine Kategorie ohne Objekte auf dem Server und mit abgeschaltetem Import blendet ihre Liste aus; die gespeicherte Liste bleibt erhalten. |
| **Aufbewahrung verwaister Backups** | Monate, nach denen eine Reparatur fragt, ob die Backups eines in Comexio gelöschten Plans behalten oder gelöscht werden. Ohne deine Bestätigung wird nichts gelöscht. Siehe [Backup-Leitfaden](BACKUPS.md). |
| **Verzeichnis für Konfigurations-Backups** | Wohin die Option „Backup“ beim Comexio-OS-Update (Update-Entität „Comexio OS“) die Konfiguration von Comexio auf dem Home-Assistant-Server speichert. Standard: `comexio_backups` im Konfigurationsverzeichnis; erlaubt sind das Konfigurationsverzeichnis und `allowlist_external_dirs`, nie der Ordner `www` (er wird ohne Login ausgeliefert). Die Datei heißt `Konfiguration_<Server>_<OS-Version>_<Datum_Zeit>.cfg`, nur der Besitzer hat Zugriff (Datei 0600, Ordner 0700). Sie enthält die Passwörter der Installation; wiederhergestellt wird im Comexio Studio. Schlägt das Backup fehl, wird das Update nicht gestartet. |
| **Konfigurations-Backups behalten** | Wie viele Backups dieses Comexio im Verzeichnis bleiben (Standard 3). Beim Schreiben eines neuen wird das älteste darüber gelöscht; nur Dateien mit dem Namensmuster dieser Integration für diesen Comexio werden angefasst. Der Sensor „Letztes Konfigurations-Backup“ zeigt Zeitpunkt und Pfad des letzten. |
| **Bus-Auslastungs-Watchdog aktivieren** / **Automatischen Comexio-Neustart erlauben** | Bei anhaltend steigender Busauslastung die von HA verwalteten Cluster-Pläne neu starten. Die Neustart-Option (Standard aus) startet Comexio ohne Rückfrage neu, wenn die Auslastung 5 Minuten lang im Mittel über 90 % liegt. |
| **Logikplan-Watchdog: Push an** | Benachrichtigungsdienste, die einen Push erhalten, wenn ein überwachter Plan stoppt oder gelöscht wird, und einen dringenden Push, wenn Comexio ein anderes TLS-Zertifikat vorlegt. Siehe [Logikplan-Watchdog](../README.md#logikplan-watchdog). |
| **Logikplan-Watchdog: zusätzlich überwachte Pläne** | Benutzerpläne, die immer laufen sollen; sie erhalten dieselbe Reparatur, denselben Problem-Sensor und denselben Push wie die HA-Pläne. |

Der Sensor „Letztes Konfigurations-Backup“ (Diagnose) zeigt den Zeitpunkt des letzten Backups; seine Attribute enthalten Pfad, Größe und die Comexio-OS-Version, von der das Backup stammt:

<img src="assets/ui/config_backup_sensor_de.png" width="420">

---

## 4. Verbindung neu konfigurieren

Öffnen über **⋮ → Neu konfigurieren** am Integrationseintrag. Erlaubt das Ändern von Host, Benutzername und Passwörtern ohne Neueinrichtung der Integration. Ein neuer Host, den bereits ein anderer Eintrag nutzt, wird abgewiesen.

<img src="assets/ui/2_integration_reconf-1_de.png" width="320">

> **Tipp:** Passwortfelder leer lassen bedeutet "bestehendes Passwort beibehalten". Die Integration führt vor dem Speichern einen Verbindungstest durch und lädt sich bei Erfolg automatisch neu.

> **Abgelehnte Zugangsdaten:** Lehnt Comexio die gespeicherten Admin-Zugangsdaten ab (beim Start der Integration oder bei einer Abfrage), startet HA stattdessen den Ablauf *Comexio erneut anmelden* — dort den aktuellen Benutzernamen und das Passwort eingeben. Bis die Zugangsdaten aktualisiert sind, ruht die Konfigurationsabfrage, und die Integration versucht die abgelehnten Zugangsdaten nicht erneut — nur ein Neustart von Home Assistant oder ein Neuladen der Integration versucht sie noch einmal und startet erneut den Ablauf *Comexio erneut anmelden*, wenn Comexio sie weiter ablehnt. Beim erstmaligen Hinzufügen der Integration erscheint bei abgelehnten Zugangsdaten stattdessen eine Fehlermeldung im Einrichtungsformular.

---

## 5. WebIO Sync

Die Integration erstellt und verwaltet eine *Web-IO*-Geräteklasse in Comexio vollautomatisch. Die Sync-Steuerung ist über Diagnose-Entitäten am Hub-Gerät zugänglich.

**Ruhezustand — bereit:**

<img src="assets/ui/2_integration_diagnostic-1_de.png" width="300">

**Aktiver Sync:**

<img src="assets/ui/2_integration_diagnostic-2_de.png" width="300">

| Entität | Beschreibung |
|---------|--------------|
| **WebIO Sync Start** | Startet einen Delta- oder Full-Recreate-Sync. Während des Syncs nicht verfügbar. |
| **WebIO Sync Abbruch** | Bricht einen laufenden Sync ab. Nur während eines aktiven Syncs verfügbar. Der gerade laufende Schritt läuft noch zu Ende; danach startet kein weiterer Web-IO-Befehl, keine weitere Web-IO-Klasse und keine weitere Verdrahtungsstufe der Logikpläne. Was schon gelaufen ist, bleibt bestehen. Das Ergebnis beginnt mit *Sync cancelled by user* und nennt, was ausgelassen wurde: *Not synced* die Web-IO-Klassen, *Not started* die Verdrahtungsstufen. Der Status-Sensor steht danach auf `partial`. |
| **WebIO Sync Status** | Sensor mit den Zuständen `idle`, `syncing`, `partial` (angezeigt als *Unvollständig*: der Lauf ist fertig oder wurde abgebrochen, aber nicht alles wurde geschrieben) oder `error` (der Lauf brach ab). |

**Entitätszustände (Entwickler-Werkzeuge):**

<img src="assets/ui/2_integration_webiosync-1_de.png" width="640">

<img src="assets/ui/2_integration_webiosync-2_de.png" width="640">

---

## 6. Ersteinrichtung (Reparatur)

Wenn die Integration zum ersten Mal startet — oder die Web-IO-Klasse in Comexio fehlt — wird automatisch ein **Reparatur-Issue** erstellt:

<img src="assets/ui/3_initialrepair_dialog-1_de.png" width="360">

Nach Bestätigung wird die Web-IO-Geräteklasse samt aller Webhook-Befehle in Comexio angelegt. Eine Benachrichtigung zeigt den Fortschritt:

<img src="assets/ui/3_initialrepair_notification-1_de.png" width="300">

Eine abschließende Meldung bestätigt den Erfolg mit der benötigten Zeit:

<img src="assets/ui/3_initialrepair_notification-2_de.png" width="300">

---

*[← Zurück zur README](../README.md)*
