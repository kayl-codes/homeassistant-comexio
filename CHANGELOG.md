# Changelog

All notable changes to this project are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/); versions follow [Semantic Versioning](https://semver.org/).

---

## [Unreleased]

### ✨ New Features
- **Finer progress of a Comexio OS update (#374):** the update entity "Comexio OS" now moves the bar with every progress text Comexio reports, from 25 % up to 74 % (each text moves it by a smaller part of what is left; an estimate, as Comexio does not say how many steps there are). A restart shows 75 %, Comexio answering again 99 %, and the new version 100 %. The bar never goes back within one installation. Comexio's progress text is shown only while its installation runs (#377). Not yet verified against a real installation run.
### 🐛 Bug Fixes & Refactoring
- **The extension firmware check no longer runs on its own (#378):** after a Comexio OS update the integration ran the check once at 04:00 of the next night. Comexio warns that the check can interrupt extension outputs, and on one installation it switched off all outputs of an actuator module at 04:05, so a floor heating stayed off for 17 hours. The check now runs only when you press "Check Firmware Now". The `update.*` entities keep the result of the last check until then.
>
---

## [0.50.0] — 2026-12-19

Covers everything since v0.43.0, including the pre-releases v0.50.0-rc1, v0.50.0-rc2 and v0.50.0-rc3.

### ✨ New Features
- **Faster start in two stages:** the integration no longer waits for the full config poll, which takes about 20 s against a slow Comexio. The first stage logs in, loads the config Comexio last sent and reads the live values of markers, KNX objects and IOs once, so the entities appear with values (measured: Home Assistant start 21.4 s → about 6 s). The full poll follows in the background; until it has read the config, the sync, restores and the services that work on the function plans refuse with a message, and the entities show the saved values and take webhook pushes. If the config changed since it was saved, the entry reloads once with the poll up front. A reload the integration triggers itself (after a sync, a restore or changed options) runs the full poll up front as before, because the result has to be in the entities when it is done; a reload by the user ("Reload" on the entry) takes the fast path (measured 5.6 s). Without a saved config, with a changed certificate, or when Comexio gives no live values, the start works as before.
- **"Update values" button:** reads the live values of markers, KNX objects and IOs once, without the full poll (about 2 s). The button is unavailable while it reads, and the activity log gets an entry with the duration and the counts when it ends (or "Update values failed" with the reason). It refuses while a sync, a restore or a full poll runs. A poll that starts during a read waits for it. A lapsed admin session is logged in again once; if Comexio answers only in part, that part is applied and the button reports the failure.
- **Update entity for a new Comexio OS, with install:** the integration asks Comexio on Monday to Friday at 08:00, 12:00, 16:00 and 20:00 (and five minutes after a start) for the offered OS release; beta and older versions are ignored. The hub device gets an `update` entity "Comexio OS" that shows the installed and the offered version and lists the release notes of Comexio's download page ("No Update Infos" where they cannot be read), so it also appears in Settings → Updates. Its install starts the update, only on your choice and only once. The entity then shows the progress (25 % started, 50 % Comexio restarts) until Comexio answers with the new version; an update that is not confirmed within 30 minutes is reported by a notification and offered again. Syncs, restores and plan restarts wait while it installs, and an update that already runs (after a restart of Home Assistant, or started in Comexio) is followed without a second start. Tick "Backup" in the install dialog to save the configuration first (see below). Not yet verified against a real installation run.
- **Configuration backup before a Comexio OS update (#370):** the install dialog of the update entity "Comexio OS" gets a "Backup" box. With it ticked, the integration downloads Comexio's configuration and writes it to a directory on the Home Assistant server before the update starts; if the backup fails, the update is not started. The directory (default `comexio_backups` in the config directory, never its `www` folder) and the number of backups to keep (default 3, the oldest are deleted) are options. The file is readable only by its owner and holds the installation's passwords; restoring it is done in the Comexio Studio. The diagnostic sensor "Last configuration backup" shows the time, path, size and OS version of the last one.
- **Comexio's own progress text during an OS update (#372):** the text Comexio reports while it installs is shown as the attribute `installation_message` of the "Comexio OS" update entity and logged at INFO when it changes (the first 20 changes of one installation, then at debug). It is display only: the end of the update is still decided by the running flag and the version.

### 🐛 Bug Fixes & Refactoring
- **The HTTPS notice explains how to check an uploaded certificate:** the notice that Home Assistant now connects over HTTPS only said that the SHA-256 is listed on Comexio's admin page under its certificate hashes. For an uploaded certificate those fields stay empty, so the notice now says to compare the hash of the certificate file instead (text only, no change in behaviour).
- **A new certificate after a Comexio OS update no longer ends the update as failed (#370):** a finished update usually brings a new certificate, and the integration took the mismatch for the end of the update although it had worked. It now waits until the certificate rule pins the certificate and reloads the entry (the following then ends quietly) or the version is read again. Only a certificate that stays unaccepted until the 30 minutes are up ends the update as not confirmed.
- **The block catalog no longer stays unverified after Comexio dropped blocks on unchanged firmware:** while Comexio reported fewer blocks than the cached catalog, the integration took the shorter list for a half-read admin page and kept the old catalog, marked as not verified. As long as it stayed that way, backups showed "Comexio's block catalog could not be verified", the check for blocks Comexio no longer has did not run, and backups taken meanwhile stored no block keys. A shorter list is now accepted when all that is gone are blocks you built yourself (in-app blocks) and one-input entries of blocks that can grow (such as a one-input Oder or Und) whose block is still listed (an entry Comexio still lists but without its name or text does not count as gone); on unchanged firmware any other missing block or block type still keeps the old catalog, and the log names the missing blocks (as before, a changed firmware version, or one that cannot be compared, lets any shorter list through). Also new: on unchanged firmware a block that is in the integration's reference list of firmware blocks and disappears from Comexio now keeps the old catalog even when the new list is no shorter, because another block took its place. A backup that uses a block gone this way reports it as missing. Backups taken while the catalog was blocked receive their block keys later, from the catalog as it is by then: a block deleted in the meantime gets none, or, where another block has taken its id, that block's key — such a backup is marked as only plausible or unverified, so check the restored plan.

### ⚠️ Requirements & Notes
- **aiocomexio 0.19.0 (#366, #369):** the integration pins aiocomexio 0.19.0 (was 0.17.0) in `manifest.json` and in the requirements files. Home Assistant installs the new library version with the update.

---

## [0.50.0-rc3] — 2026-12-01

Covers everything since v0.50.0-rc2.

### ✨ New Features
- **Repair for a Doorstation outside the function plan (#358):** a Doorstation whose bell buttons sit on an extension that is not ticked under **Extensions managed as IO cluster plans** gets no bell push, so its doorbell event stays silent. The repair **Doorstation without function plan assignment** (warning, not fixable) names those extensions. It clears itself once they are ticked, the IO import is switched off, or none is left; offline extensions are not named. Not yet verified against a real Doorstation: that the bell rings after ticking the extension and running the sync.
- **Key-press IOs are buttons (#180):** a writable IO output (not a Quickbus IO) that Comexio resets to 0 by itself right after a 1 now becomes a `button` instead of a `switch`: the Multiroom-Server's `Next1`, `Prev1`, `Play1`, `Pause1` and `Toggle1`, a Touchpanel's `DisplayOn1` and a Doorstation's `Screenshot1` (taking a screenshot). Pressing writes a single 1 and is never repeated, because a second write would be a second key press; the reset runs inside Comexio, so nothing is added to the `HA - TRIGGER` function plan. The rule follows the `momentary` flag aiocomexio sets, plus a list in `const.py` (`MOMENTARY_IO_EXCEPTIONS`) for IOs the flag does not cover yet; today that is `Screenshot1`.

### 🐛 Bug Fixes & Refactoring
- **Web-IO repair presses the sync button only when the entry can take it (#359):** the sync repair raised while an entry was still loading could be clicked before the entry was set up; the click then failed with a `KeyError` and was reported as "sync failed". The repair now refuses with a message and presses nothing while the entry is not loaded, while a sync, a restore or a function plan edit blocks the sync button, or while that button is missing or disabled. Its dialog says "started", since the sync runs in the background; a failing refresh after the press is logged and no longer reported as a failed sync.
- **French and Spanish translations use "function plan" (#360):** the repair, option and notification texts of `fr` and `es` said "plan de fonctions" / "plan de funciones"; they now use "function plan" as the project's terminology requires (SH-433). Only the term changes; the function-block wording stays as it was.

### ⚠️ Requirements & Notes
- **Switches of key-press IOs are replaced:** the former `switch` entities of the IOs listed under "Key-press IOs are buttons" are removed at the next start and a `button` with the same address-based name takes over (`button.<server>_<extension>_<identifier>`). Automations, scripts and dashboards that used the switch must call `button.press` on it instead; the recorded history of the old switch is not carried over.

---

## [0.50.0-rc2] — 2026-11-27

Covers everything since v0.50.0-rc1.

### ✨ New Features
- **Doorstation pictures in the media browser (#180):** **Media** > **Browse media** now offers **Doorstation pictures**: one folder per Doorstation (`<extension> (<instance>)`) with its 20 newest bell and motion pictures, newest first, each with a thumbnail. Nothing is stored in Home Assistant; the list and every picture are read from the Doorstation when you browse, one read at a time per entry together with the camera and the picture entities (the thumbnails of a folder therefore load one after the other). A folder that is not listed within 20 seconds, or a request that finds 40 others already waiting, shows an error instead of hanging. The thumbnail links are signed for the browsing connection and valid for one hour. Not yet verified against a real Doorstation: the time limits are estimates.
- **A certificate Comexio replaced on its own is taken over when the issuer matches (#294):** Comexio firmware up to 11.1.5 replaces its TLS certificate on its own, and each time the integration stopped and waited for the user. It now takes the new certificate over without asking when it names the same issuer and authority key identifier as the pinned one, the firmware Comexio last reported is at most 11.1.5, the certificate is still the same when read again a minute later, and no certificate repair is open. Issuer and key identifier are read from the pinned certificate by the integration itself, at the first start that reaches Comexio with it. You learn of every automatic take-over from a notification and an urgent push without a button, with both fingerprints and the issuer. Anything else (another issuer, newer or unknown firmware, a certificate that keeps changing) goes to the repair and push as before. Issuer and key identifier are copied from the certificate, so the rule narrows the trust on first use the pin rests on, it does not replace it. The firmware version is now kept in the saved config, so the rule also works at a start right after a restart. While the rule checks a certificate, the `Connection` sensor shows `certificate_changed` with `presented_fingerprint`, as for the repair: Home Assistant sends nothing to Comexio during that minute either. A certificate change that comes in while the push of an accepted certificate is still being sent no longer cuts that push off, and the pushes of one entry go out one after the other (#350). If no notify target accepts the push, a warning says so and names the targets (#355).

### 🐛 Bug Fixes & Refactoring
- **Gallery warnings survive a reload of the entry (#346):** the refusal streak of the Doorstation gallery now belongs to the running entry, so reloading the entry no longer starts a new streak that warns again at once, and a removed entry leaves no state behind. A reader that has waited a long time for a gallery place logs one warning once it has waited for a set time, so a busy queue shows in the log before the wait ends. A browse that gets its place ends such a stall, as a thumbnail does.
- **Acceptance push removed when the entry is removed (#347):** removing the entry takes the push of an automatically accepted certificate off the companion apps it was sent to (`clear_notification` with its tag, only to registered `mobile_app` services). The phones the push went to are remembered before the send, so the clear does not depend on the notify option at removal time; it waits a few seconds at most for a send still in progress. A push that may still show on a phone is logged as a warning.
- **`/extend` accepts whole minutes only (#353):** the `minutes` value of `function_plan_preview_extend` is no longer truncated. `1.9` and `15.5` used to extend the preview window by `1` and `15`, and `true` by `1`; they are now refused with an error that asks for a whole number. Whole numbers, whole-valued numbers such as `15.0` and numeric text such as `"15"` keep working, and the range of 1 to 1440 minutes is unchanged. The minutes field of the service in Home Assistant counts in whole minutes as well (#354).

### ⚠️ Requirements & Notes
- **Restart required** after updating.
- **aiocomexio 0.17.0 (#344):** the integration pins aiocomexio 0.17.0 (was 0.16.0) in `manifest.json` and in the requirements files. Home Assistant installs the new library version with the update.

---

## [0.50.0-rc1] — 2026-11-25

Covers everything since v0.43.0.

### ✨ New Features
- **Web-IO push over HTTPS (#165):** the Web-IO commands now carry the protocol Home Assistant is reached with at the address given to Comexio: HTTPS if Home Assistant answers with TLS there (external URL, custom address or automatic address), otherwise HTTP. Until now every command stayed on HTTP, and Comexio does not pick the protocol from the address. The nightly webhook migration (01:30) moves the commands to the new protocol like it moves them to their own webhook ids: it remembers per command which protocol it was last written with, rewrites the ones that differ and asks for a **restart of the Comexio server**, because Comexio only sends a changed command after one. After the restart it reads every command back and checks its protocol along with its path; a command that still holds the old protocol goes back into the next run. The old webhook id is switched off only after that check. The address sync of a Web-IO device still changes only the IP, never the protocol. `press_action` with `webhook_migration` on the sync button starts the migration right away instead of waiting for the night; the result comes as a notification and in the log. The restart repair now also covers a pending protocol change. Details in [Webhook Security](docs/WEBHOOK_SECURITY.md#the-protocol-of-the-commands).
- **Doorstation camera: still image straight from the Doorstation (#180):** the Doorstation serves its camera under its own address (`http://<Doorstation IP>/proxy/cam/1/`, no login), so the still image no longer has to go through the IO-Server. The integration reads the IP from the settings of the Doorstation's extension (field "IP-Adresse (optional)") and takes the first frame of the Doorstation's stream as the image (cards, `camera.snapshot`). Without a usable address (the field says `local`, holds a host name or is empty), or while the Doorstation does not answer, the camera works as before: still images over the IO-Server (one warning per failure; the direct way is tried again after 5 minutes, the address is then read afresh). The extension's address is looked up again every 10 minutes, so an address that was set later, or changed, is noticed. Address lookup and read together get 5 seconds, so the IO-Server fallback still answers inside Home Assistant's own image timeout. The picture size and frame rate are the ones set on the Doorstation (IO-Server: devices → Doorstation → camera); the reporter saw no data at all at 1280x720 with 15 frames per second, while 8 frames per second ran fine.
- **Doorstation camera: live picture straight from the Doorstation (#180):** when you open the camera, the MJPEG stream of the Doorstation (`http://<Doorstation IP>/proxy/cam/1/`, no login) is passed on to the frontend as a live picture, instead of still images polled every few seconds. The stream is only passed on once it has delivered a whole picture and comes as `multipart/x-mixed-replace`; with anything else (no answer, an error status, an empty stream, another content type) the camera works as before over the IO-Server, with the same pause and one warning per failure as for the still image. A second viewer of the same camera gets still images over the IO-Server instead of a second connection to the Doorstation, and so does every still image (snapshot service, notifications) while a live picture is open; a still read never overlaps the start of a live stream. The stream is passed on as it comes (with `nosniff` and `sandbox` headers and a content type rebuilt from a plain boundary), so picture size and frame rate are the ones set on the Doorstation (IO-Server: devices → Doorstation → camera). A stream the Doorstation cuts off or lets stall after only a few seconds of data counts as a failure like a refused request (pause, one warning per failure streak), so such a device does not make the frontend reconnect in a loop unseen; a viewer that stays connected but stops reading ends its stream after 10 s instead of holding the connection to the Doorstation, and a viewer that leaves after a moment neither pauses the direct way nor ends a failure streak. Whether the Doorstation limits the number of simultaneous viewers is not known.
- **Restore a backup without the logic blocks Comexio no longer has:** block numbers shift when an app is installed or removed and with firmware updates, so a backup could contain a block that no longer exists (or can no longer be told apart) and was refused as a whole. As a copy it can now be restored without those blocks: `function_plan_restore` takes `omit_unresolved_blocks: true` together with `as_copy: true`. The copy is built without the missing blocks and the connections that ended at them; elements that lose an input stay unfed. The log names every omitted block and the elements that lost an input; a notification lists the first ten and says how many more the log has, and the result message says how many were left out. The original plan is never touched, and the option is refused without `as_copy`. A block that is merely unknown to the block catalog stays and still needs `accept_unverified_blocks`.
- **A copy without blocks is not started on its own:** a call that does not pass `auto_start` leaves the copy stopped, so a plan with unfed elements does not run against the building before anyone has read the notice. Passing `auto_start: true` explicitly starts it anyway.
- **How long the pinned certificate is valid:** an encrypted entry gets the diagnostic sensor **Certificate valid until** (`sensor.<instance>_certificate_expiry`, attribute `valid_from`). It reads the certificate from a bare TLS handshake (no request, no credentials) at startup and once a day and takes the dates only from the pinned certificate; a certificate Comexio now presents instead is left to the repair. A failed read keeps the last date, across restarts as well; `unknown` means not read yet or no readable dates, never a certificate that does not expire. The README has an automation that warns 30 days ahead.
- **When the certificate was pinned:** the `Connection` sensor gets the attribute `pinned_at`, written whenever a certificate is pinned (setup, reconfigure, accepting a changed certificate, reauthentication). HA's own "last changed" restarts with every restart and could not show it. A certificate pinned before this update has no date until it is pinned again. `presented_fingerprint` is now shown only while the repair for a changed certificate is open.
- **Plan card:** the restore dialog of a backup with missing blocks offers **Restore without these blocks as a copy**. It lists the blocks and what their connections cost, turns the copy option on (with a name for the copy) and **Start automatically** off. The card needs the updated `comexio-plan-card.js` (card 0.9.60) in `config/www`.
- **Doorstation pictures (#180):** every Doorstation gets two `image` entities on the device of its extension, **Last bell picture** and **Last motion picture** (`image.<instance>_doorstation<extension id>_bell_picture` / `..._motion_picture`): the newest picture the Doorstation stored for a bell press (`DI1`–`DI3`) or for motion (`PIR1`). The state is the moment of the picture, taken from its file name and read as the local time of the Home Assistant installation, so an automation triggers on a new picture and a card shows it; no picture stored yet is an unknown state. The list of stored pictures is read when the integration starts, every 5 minutes on a timer of its own (whatever the poll interval is) and about 5 seconds after a bell or motion push; a push whose read lists nothing new of its kind (a new picture of the other kind does not count) is read again (every 10 seconds, three reads in all), since the Doorstation needs a moment to store the picture. A push that comes while those reads are under way does not renew them (a forged or repeated push would keep the reads going); one for another kind gets its own reads afterwards. The push needs the bell button or the motion sensor as an imported IO (that is what gets a Web-IO command); without it the 5-minute timer finds the picture. The list read holds the Doorstation lock for 10 seconds at most, so a stalled list cannot hold up the camera for the HTTP timeout. Nothing is read while the Doorstation is unknown or its extension is offline. A picture is read once and kept until a newer one is listed; one that fails is not asked for again for a minute (a newer one at once), and none takes longer than 8 seconds. Reads go one after the other with the camera's reads (Comexio serves one request at a time), one warning per failure streak. Not yet verified against a real Doorstation: how long it takes to store a picture after the event, and whether its clock shows the local time.

### 🐛 Bug Fixes & Refactoring
- **Renaming, changing the type and rewiring a marker go through in one sync (#332):** Comexio cuts the connection of a marker or IO whose type changed (an analog marker cannot hang on a digital input, nor the other way round). After renaming markers and changing their type in Comexio, the sync therefore left them unconnected in their plan, and it took a second and a third sync to rename and rewire them. The sync now does it in one run: the one unconnected element of a source whose Web-IO command still has to be wired is not taken for leftover debris any more, and a command that still waits for its rename is wired by the full sync, after the rename. A source that has several unconnected elements (a duplicate) stays debris and is cleaned up as before. The rule holds for markers, KNX objects, 1-Wire sensors, IOs and Quickbus IOs. Confirmed live with three renamed markers (`Cluster plan wiring done: added=3, errors=0`, no audit mismatch after the reload); IOs and Quickbus IOs are covered by unit tests only.
- **Stopping Home Assistant no longer logs `Session is closed`:** when Home Assistant stops, it closes the connections to Comexio while the periodic reads (bus load every 10 s, uptime, function plan run states, the preview connection-value poll) can still fire. A tick that hit that moment ended with an uncaught `RuntimeError: Session is closed` ("Task exception was never retrieved"). Now such a tick is skipped once the connections are closed, and a read that ends with the closed session counts as no failure: no warning, no "Comexio unreachable" state, no failed bus-load or storage reading. Any other error is still counted and logged as before. A regular refresh that meets the closed session keeps the data it has instead of logging "Unexpected error fetching".
- **No KNX check in the sync when KNX is not imported:** the wiring pass at the end of a sync no longer shows "Checking KNX write path and wiring..." and no longer runs that step with the KNX import switched off, and a cancel does not list it as not started. The step stays in the run when the sync itself created KNX commands, so their read path is still wired; it then takes only the gaps of those commands. Whether the step belongs to a run is decided once when the wiring pass starts, which gaps it takes when the step begins, so switching the import while a sync runs cannot hand it gaps chosen under the old setting (#333).
- **No "Comexio: restart needed" notice for a new or renamed command:** every command the sync saved moved the stamp the notice and the switch-off of the old webhook id wait for, so a plain rename or a new marker raised the notice again after every sync, although Comexio pushes both within seconds without a restart (measured on a live installation: renamed marker and new marker, each synced, each pushed at once). Now only a change of path, server field or protocol of an existing command asks for a restart; a new command and a plain rename of a command that is already switched over do not. The nightly rewrite, a type fix, a range correction and an uploaded class still do. The ledger remembers that no restart is due, so a Home Assistant restart does not bring the notice back (#335).

### ⚠️ Requirements & Notes
- **Restart required** after updating.
- **In the default catalog:** the integration is now listed in the Marketplace (Home Assistant 2026.11 and newer) and in HACS without adding it as a custom repository. The README has a My Home Assistant button that opens its page directly.
- **Marketplace category:** the manifest now names the category `hubs_protocols.building_automation`, so the integration is sorted under building automation in the Home Assistant Marketplace. This also silences the HACS check's "manifest has no categories" warning. Nothing changes in how the integration runs.
- **Dependency:** `aiocomexio==0.16.0` (was 0.14.1), installed automatically by Home Assistant. It also finds a Doorstation on Comexio OS 11.1.5, whose camera tile names no ids (#180).

---

## [0.43.0] — 2026-11-18

Covers everything since v0.42.0.

### ✨ New Features
- **IO types that are not imported (#317):** a new field in the setup step and in the settings lists IO types (the letters of the identifier, `QI4` is `QI`) that get no entity, no Web-IO command and no function plan wiring. A new installation starts with `QI, TL, UL`: these three types report so many value changes that Comexio cannot work them off and the bus load builds up. Any other type can be added, each only once; the field explains the reason. An installation set up before keeps importing everything until the field is filled, so no entity or history disappears on update. After a change the sync button removes the Web-IO commands of the left-out IOs from Comexio. Leaving out `DI` also stops the Doorstation doorbell: the bell buttons `DI1`–`DI3` get no Web-IO command and so push nothing, and their doorbell `event` entities are removed with the next reload. The Supported Hardware and Configuration guides carry the same note.
- **Doorstation doorbell:** the bell buttons `DI1`–`DI3` of every Doorstation get an `event` entity of the device class `doorbell` (`event.<instance>_doorstation<extension id>_di<n>_doorbell`) on the device of its extension, next to the binary sensor of the same button. It rings (event type `ring`) once for every webhook push that reports the button down, so an automation gets the press itself, also when it ends between two reads of the binary sensor. A poll or HA's own write never rings. Comexio pushes an IO when its value changes, so a duplicate push of the value 1 would ring twice. Not yet confirmed on a real doorbell. The entity is unavailable with its extension (offline) or a Doorstation the polls no longer report.
- **Doorstation camera:** every Doorstation of the IO-Server gets a `camera` entity (`camera.<instance>_doorstation<extension id>_camera`) on the device of its extension, next to its IOs (`PIR1`, `DI1`–`DI3`, ...). It shows a still image: the first frame of the camera's stream, read with the admin session and handed out again for 5 s, so several viewers cost one read. There is no live stream. The Doorstations are read from the IO home page with the configuration poll; a failed read or a page that shows none keeps the known cameras (unavailable after 3 empty polls in a row, never removed).

### 🐛 Bug Fixes & Refactoring
- **Web-IO devices of your own no longer keep the old webhook id open:** the check whether a Comexio still holds Web-IO commands that could push to the old webhook id `comexio_<server_id>` counted every Web-IO device on the server. A device you made yourself (a garage light, a third-party integration) therefore kept the old id on although none of its commands ever pushed to this integration. Now only the devices this integration creates count: `<class name> [M]`, `[IO]`, `[KNX]`, `[QB]`, `[1Wire]` (under any class name, blanks and case ignored) and the old single device named exactly like the class. A device list with an entry that has no readable name decides nothing. The KNX loopback device does not count either, it writes to the Comexio API.
- **The switch-over to per-command webhook ids no longer ends nowhere:** an entry that never synced, on a Comexio that showed no Web-IO device at all in the last read, now has the old webhook id switched off at the nightly run instead of re-checking it every night for ever. The two cases that still keep it on now raise a repair instead of a log line only: **"Comexio: Web-IO commands cannot be moved to their own webhook ID"** (commands the run cannot rewrite because Comexio gave no command or device ID, named in the repair) and **"Comexio: restart the Comexio server"** (shown beside the existing notification). Both disappear on their own once the cause is gone or the old id is off.
- **The two repairs of the webhook switch-over come back after a Home Assistant restart:** they are not stored, so a restart dropped them until the next nightly run (01:30) although the old webhook id stayed on. With the uptime readings after the start the integration now raises again whichever of them is still due, and the restart notification with the restart repair, from the same stocktake as the nightly run. The repair for commands that cannot be rewritten does not need Comexio's boot time and comes as soon as the stocktake is readable; only the restart request waits for it. It only reports: rewriting and switching off stay with the nightly run.
- **Fresh install without a Web-IO device no longer leaves the old webhook id open:** the old webhook id `comexio_<server_id>` is now switched off at the first poll of a new entry whose Comexio has no Web-IO device at all, so it no longer accepts marker or IO values on a guessable path until the first sync. An entry that has polled before, a Comexio that already holds Web-IO devices, and an entry whose stored Comexio host changed keep the old id for the nightly migration as before (#307).

### ⚠️ Requirements & Notes
- **Restart required** after updating.
- **Dependency:** `aiocomexio==0.14.1` (was 0.14.0), installed automatically by Home Assistant.

---

## [0.42.0] — 2026-11-16

Covers everything since v0.41.0.

### ✨ New Features
- **A failed `/api/` write names the setting behind it:** the error log line and the `set_value` notification say what Comexio's API settings explain, for example the API being switched off, a marker or IO being read only or forbidden, or a login user or password that differs. The integration reads Comexio's API page once after the last failed attempt; a write that cannot be explained keeps the plain error (#303).

### 🛠️ Core & Stability Improvements
- **Dependency:** `aiocomexio==0.14.0` (was 0.13.0). It carries the 3 s keep-alive that the integration's own connections use (#303).

### 🐛 Bug Fixes & Refactoring
- **Webhook push without a value is refused:** a push without a `value` field is refused with one throttled log line per kind, and the last value is kept. Before, the entity's value was silently replaced by "unknown". An explicit `null` still goes through and shows the entity as unknown (#298).
- **Write that meets a Home Assistant stop:** a write that is cut short by Home Assistant stopping is reported as a failed write instead of raising an error (#300).

### ⚠️ Requirements & Notes
- **Restart required** after updating.
- **Dependency:** `aiocomexio==0.14.0` (was 0.13.0), installed automatically by Home Assistant (#303).

---

## [0.41.0] — 2026-11-13

Covers everything since v0.40.0.

### ✨ New Features
- **Diagnostic "API write errors" sensor:** counts every write to Comexio that failed since Home Assistant last started or the integration was reloaded, and names the last three failures with their time, target and error class. A dropped connection is told apart from a refusal (#290).
- **Writes are sent again when Comexio drops the connection:** a write over `/api/` (markers, KNX objects, `Q*` and `DG*` outputs) that Comexio closed before it answered is sent again, up to three times. Only a drop that comes back within 0.5 s is repeated, only while Home Assistant does not already show the wanted value, and never for a trigger marker or a toggle, which could act twice. Rescued writes are counted in the sensor (#289, #291, #293).

### 🛠️ Core & Stability Improvements
- **Connections to Comexio are kept for 3 s only:** Comexio closes an idle connection after about 6 s, while Home Assistant kept one for 15 s, so a request sent in between met the closed connection ("Server disconnected"). In the measurement of 2026-11-11, 6.6 % of the POSTs met one; with the 3 s keep-alive none did (#289, #295).
- **Dimmers stop when a move is cancelled:** a shutdown or reload during a dimmer move now sends the stop to the server the move went to, and logs a warning when that stop does not get through. The brightness estimate stays where the move got (#289).

### 🐛 Bug Fixes & Refactoring
- **Covers no longer interleave commands:** overlapping open and close commands of a cover run one after the other, so their direction and move telegrams cannot mix. A stop cancels an open or close issued before it (#289).
- **Analog output write during unload:** a write to `AO*` that was under way when the entry unloaded is reported as a failed write, instead of raising an error (#289).

### ⚠️ Requirements & Notes
- **Restart required** after updating.
- **Dependency:** `aiocomexio==0.13.0` (was 0.11.0, installed automatically by Home Assistant) (#292).
- **New diagnostic entity:** the "API write errors" sensor appears after the restart; its counts start at zero after a restart or a reload of the integration and are not kept across them.
- **3 s keep-alive depends on a Home Assistant internal:** Home Assistant has no public way to hand its DNS resolver (for `.local` names) to a session of the integration, so the 3 s keep-alive reads its resolver through an internal function. If a Home Assistant update removes or changes that function, the integration falls back to Home Assistant's shared connections (15 s keep-alive), logs one warning saying so, and the old dropped-connection behaviour returns; the write retry still covers a dropped write over `/api/`. A unit test fails on such a change as soon as the tests run against that Home Assistant version.

---

## [0.40.0] — 2026-11-10

Covers everything since v0.32.0.

### ✨ New Features
- **1-Wire sensors as entities, by push:** the sensors of Comexio's 1-Wire bus (temperature `OT`, humidity `OH`, air pressure, brightness, ...) become read-only `sensor` / `binary_sensor` entities on a device `<instance> 1-Wire`. Their values are pushed through the new Web-IO class `<name> [1Wire]`, wired into managed function plans `HA - 1Wire [1-100]`, and are never polled; a sensor that cannot be read is unavailable, and the diagnostic **1-Wire problem** sensor lists read errors, sensors not found and sensors missing from Comexio's monitor. On by default (**Create entities for 1-Wire sensors**), the Uninstall Cleanup offers *1-Wire only*. After the update run the Web-IO sync once; the values appear after the next **Comexio restart**. See [1-Wire sensors](README.md#-1-wire-sensors) (#284).

### 🛠️ Core & Stability Improvements
- **Every Web-IO command pushes to a webhook ID of its own:** the single, guessable `comexio_<server>` webhook ID let anybody who reached Home Assistant set the value of any marker or IO. Each command now has an ID derived (HMAC) from a secret that stays in Home Assistant, a push is accepted only if its ID and its content belong together, and the payload names the server. A nightly run (01:30) rewrites the commands; the old ID stays on until every command is rewritten, **Comexio has been restarted** and every command has been read back. See [docs/WEBHOOK_SECURITY.md](docs/WEBHOOK_SECURITY.md) (#279).
- **Guides moved to `docs/`:** the backup, configuration, function plan preview, KNX and supported hardware guides now sit next to their screenshots; the README stays where HACS expects it. Links to the old file locations on GitHub no longer resolve.
- **Type check against the real Home Assistant:** the non-blocking CI job "Type check - mypy" now installs the full Home Assistant package (Python 3.14, mypy 2.3.1, same pins as the unit tests) instead of `homeassistant-stubs`, so it checks against the exact version the tests run on. It reports its errors in the job summary and does not gate merges yet (#286).
- **Repairs go away with their config entry:** removing the integration used to leave its repairs in Settings → Repairs until each was dismissed. They are now raised through one wrapper that links them to their config entry (Home Assistant 2026.11 removes a linked issue together with its entry) and does not raise one at all once the entry is gone, e.g. when a poll finishes after the removal. Before 2026.11 they are created unlinked as before, and removing the entry also deletes the KNX pre-release cleanup repair, the one that survives restarts (#277).
- **Entity ids use Home Assistant's new hook:** the integration now sets the entity id of its entities in `async_prepare_to_add_to_hass`, the hook Home Assistant 2026.10 added for this, instead of overriding `add_to_platform_start`. Ids and names of existing and new entities stay exactly as they were (#281).
- **Install instructions for the Marketplace:** the README now describes how to add the integration from its repository link in the Marketplace that replaces HACS in Home Assistant 2026.11, and how an existing HACS setup carries over.
- **Tests and guards:** the Home Assistant integration tests run on Home Assistant 2026.10.4 and the OSV ignores that the newer pins made obsolete are gone (#276). Two source scans fail the build on a scan of a whole Home Assistant registry (#271) and on a log line, notification or exception that carries a webhook ID or the secret (#282). `aiocomexio` moves from 0.8.3 to 0.11.0 (#278, #283, #285).

### 🐛 Bug Fixes & Refactoring
- **The plan preview is no longer public:** the rendered preview of a function plan (marker names, wiring, live values) was written to `config/www`, which Home Assistant serves under `/local/` without a login. It now lives in `.storage` and is served only through Home Assistant's authenticated image proxy; the copy older versions left in `config/www` is deleted at the first start (and when the entry is removed). `comexio.function_plan_visualize` returns the proxy path as `url` (none while the Preview image entity is disabled). A plan card fed by the Plan Preview sensor now follows the preview image on the sensor's device (#272).
- **System info no longer delays other requests:** the dashboard page behind *free storage* and *time server* takes about 2.5 s on the IO-Server, which handles one request at a time, so reading it every 5 minutes queued other requests, markers pushed back to Comexio among them, behind it. The storage part is now read with the configuration poll at the scan interval, the uptime keeps its own 5-minute tick and fetches only its own request. Free storage and time server are at most one scan interval old. Reported by **@BergNerd**, fixed by **@kayl-codes** (#274, #275).
- **The marker/KNX cleanup only touches this integration's entities:** the sync button's cleanup looked up markers in the whole entity registry by unique ID, so an entity of another integration with a matching unique ID could have been removed. The lookup is limited to the entities of this config entry (#270).
- **Coordinator and entities are typed for mypy:** the coordinator and every entity base class now carry their Home Assistant types, which takes the mypy job from 436 to 61 reported errors. Behaviour does not change, with one exception: `offline_extensions` is `None` until the first poll, and the four places that read it now treat `None` as empty instead of raising a `TypeError` (#287).

### ⚠️ Requirements & Notes
- **Restart required** after updating.
- **Restart the Comexio server once after the update:** when the nightly run has rewritten all Web-IO commands, the notification "Comexio: restart needed" appears. Comexio only sends a changed command after a restart, and the old webhook ID is switched off only after that (#279).
- **Home Assistant 2026.10.0 or newer is required** (before: 2026.8.0). HACS will not offer this version on an older Home Assistant (#281).
- **Dependency:** `aiocomexio==0.11.0` (installed automatically by Home Assistant).
- **Plan preview address changed:** a dashboard, automation or notification that loads `/local/comexio_<server>_plan_preview.svg` stops working, because that file is deleted. Use the Preview image entity or the `url` of `comexio.function_plan_visualize` instead. A plan card fed by the Plan Preview sensor needs the updated `comexio-plan-card.js` (card 0.9.59) in `config/www` (#272).

---

## [0.32.0] — 2026-11-05

Covers everything since v0.31.0.

### ✨ New Features
- **Analog outputs can be written:** `AO1`–`AO4` of an extension (0–10 V) can be set from Home Assistant and with `comexio.set_value`. The Comexio API refuses them with `Forbidden`, so the integration writes them over the admin session, like Comexio's own IO page, and logs in again once if that session lapsed. They step by 0.1 and show one decimal, like Comexio. They replace the read-only sensors these outputs had: the old sensor's recorded history stays under its former entity id, and the orphaned-statistics repair offers to remove it (#259, #266).
- **Supported hardware list:** the new [SUPPORTED_HARDWARE.md](docs/SUPPORTED_HARDWARE.md) (English and German, linked from the README) lists which extensions and Quickbus devices are tested, which entities they get, and what does not work yet (#265).

### 🛠️ Core & Stability Improvements
- **A refused write is an error:** a `Forbidden` answer of the Comexio API now fails the action instead of looking like a success (#259, #266).
- **Statistics unit fix retries:** a recorder that is not ready yet, or a sensor without its first state, no longer leaves a statistics label unfixed until the next restart. The check runs up to three times, a minute apart, and logs a warning naming what is still missing. A lookup the recorder does not answer within two minutes ends the retries with that warning, and a reload waits for that same lookup, so stuck lookups never pile up (#267, #268).

### 🐛 Bug Fixes & Refactoring
- **Percentage sensors are no longer all humidity:** only an IO whose identifier starts with `HUM` gets the humidity device class. Dimmer current inputs (`QI`), panel settings, RGB channels and volumes keep their % value and history, without a device class. So does a humidity probe on an IO with another identifier, for example `AI3` (#265).
- **Lux sensors are recognized:** Comexio's `lux` now becomes `lx` with the illuminance device class. Existing statistics move to the new unit by themselves, with their values and without a repair (#265).
- **`comexio.set_value` takes extension names with spaces:** a target like `IO-Extension A2#AO4` was rejected as `Invalid target`, and the plan card's debug input refused it as an invalid command. Blanks around the name and the `#` are dropped too (#259, #266).

### ⚠️ Requirements & Notes
- **Restart required** after updating.
- **Dependency:** `aiocomexio==0.8.3` (installed automatically by Home Assistant).
- **Analog outputs become `number` entities:** the read-only `sensor` of `AO1`–`AO4` goes away (the *Digital 10V* type becomes a `switch`). Automations or dashboards using the old sensor must switch to the new entity (#259).
- **Fewer humidity sensors:** a `%` IO that does not start with `HUM` loses the humidity device class; its value and history stay (#265).

---

## [0.31.0] — 2026-11-04

Covers everything since v0.30.0, including the pre-release v0.30.1-rc1.

### ✨ New Features
- **Accept a changed certificate from the push:** the urgent push for a changed Comexio certificate carries an **Accept certificate** button. Like confirming the repair, it reads the certificate again and pins it only if it is the one the push showed, and only for an administrator's companion app; the integration then connects again without a restart. The README explains the steps and why a changed certificate is never accepted on its own. Reported by **@mexpert71** (#250, #256).
- **Smart Meter readings as sensors:** the IOs of the Smart Meter extension (Gen1 and Gen2) become sensors instead of a "Comexio IOs without an entity" repair. Energy counters (Wh/kWh) are `energy` sensors with state class `total`, so they work in the Energy dashboard and may also count down for net energy. Apparent power (VA) is an `apparent_power` sensor and reactive power (var) a `reactive_power` sensor. The direction comes from Comexio's own flag: an IO that Comexio marks as not writable is now always read-only. This also turns the RC1 `Panic` and the vDS/vTP `PIR` IOs from switches into binary sensors, so their old switch entity goes away. The repair stays only for firmware without that flag (#249, #262).

### 🛠️ Core & Stability Improvements
- **Reading goes on while another certificate answers:** when Comexio presents another certificate than the pinned one while Home Assistant runs, the entities no longer turn unavailable at every poll. They keep their last values, Comexio's webhook pushes keep updating them, and the repair and push stay up. Nothing is written until you accept the certificate; a refused switch or value names the certificate as the cause (#250, #258).
- **A restart while another certificate answers keeps the entities:** a Home Assistant restart or an entry reload that meets another certificate no longer leaves the integration unloaded until you decide. It sets up from the config Comexio last sent (saved at every successful poll, without values): the entities stay, show unknown until Comexio's webhook pushes a value, and nothing is written or removed. The plan, bus load, system and firmware checks wait; once you accept the certificate, or the pinned one answers again, the integration sets itself up in full. Without a saved config, e.g. right after an update to this version, it still waits for your decision. The saved config is kept per config entry and removed with it (#250, #260, #263).
- **Digital markers without a value show unknown:** a marker switch or read-only binary sensor without a known value now shows unknown instead of off, as KNX objects already did (#250, #260).

### 🐛 Bug Fixes & Refactoring
- **Same-named Web-IO commands are cleaned up in one sync:** several Web-IO commands can share one name on the Comexio server, e.g. leftover `HA IO <ext> TL1` commands from before Quickbus support. The audit saw only the first command of each name, so every sync deleted just one of them and the "Web-IO mismatch" repair came back after the next poll. Every duplicate now counts as an orphan and one sync removes them all; a command still placed in a function plan is kept, and if a plan cannot be read, every command is kept. Reported by **@mexpert71** (#251, #252).
- **Pushes for an unknown IO warn once:** a stale command that keeps pushing values for an IO Home Assistant does not track logs one WARNING per IO instead of one per push; repeats go to DEBUG (#252).
- **Dimmer outputs step in whole percent:** Comexio rounds a value written to a percentage output to a whole number, yet the number entity offered a 0.1 step, so the slider sent fractions the dimmer never held and every value showed a decimal (`2.0 %`). A percentage output with whole bounds now steps in 1, and a fraction from a service call is rounded half up before the write. Other outputs (0–10 V, A, W) keep 0.1. Reported by **@mexpert71** (#253, #255).

### ⚠️ Requirements & Notes
- **Restart required** after updating.
- **Dependency:** `aiocomexio==0.8.2` (installed automatically by Home Assistant).
- **Panic and PIR become binary sensors:** the RC1 `Panic` and the vDS/vTP `PIR` IOs lose their switch entity. Automations or dashboards using it must switch to the new `binary_sensor` (#249).
- **Saved config after updating:** the read-only setup during a certificate change needs one successful poll on this version first; until then a restart that meets another certificate still waits for your decision (#250).

---

## [0.30.0] — 2026-10-29

Covers everything since v0.10.0, including the pre-releases v0.11.0-rc1/rc2 and v0.20.0-rc1 … rc3.

### ✨ New Features
- **Stable, address-based entity_ids:** new IO, Marker and KNX entities get their entity_id from the technical address (`binary_sensor.iosrv1_iox1_ai7`, `switch.iosrv1_m12`, `sensor.iosrv1_k5`) instead of the display name, so renaming something in Comexio only changes the name, never the id. Existing entities keep their entity_id (#97).
- **Opt-in entity_id migration for existing installations:** the "Entity IDs not following the Comexio scheme" repair issue and the new **Fix Entity IDs** diagnostic button move existing entities to the stable ids. History and statistics move along; automations, scripts and dashboards are not rewritten — the repair shows how many automations/scripts still reference the old ids (#98).
- **IO naming default without `{ExtName}`:** the default IO schema is now `{IoId} {IoTitle}`, since the extension already appears in the device name. Installations that never saved a schema keep the old `{ExtName} {IoId} {IoTitle}` (config entry migration), so existing names do not change (#97).
- **Quickbus devices:** every IO of a Quickbus device (multitouch panels, motion detectors, …) becomes a read-only `binary_sensor` or `sensor` on its own device `<server> QB - <device>`, linked to its host extension (option *Create entities for Quickbus devices*, on by default). The devices picked under *Quickbus devices managed as QB cluster plans* (all by default) are wired into managed plans `HA - QB [<device ids>]` through the new `<name> [QB]` Web-IO class, so Comexio pushes their values. Requested by **@fabbrab** (#86, #202, #208, #220).
- **Function plan watchdog with Plan Auto-Start:** HA watches the plans it manages and any user plans picked in the options. A stopped plan raises a repair (start / ignore / stop watching), turns the *Managed Plans Problem* sensor on and sends a push with a **Start plan** button; Plan Auto-Start restarts it on its own (on for HA plans, opt-in for user plans) and gives up after 2 failed attempts with a *Check function plan* repair. A deleted watched plan offers **Restore** from its newest backup; a plan whose ID another plan now holds is named, and a rename with unchanged content is followed on its own, backups included. The watchdog waits 10 minutes after a Comexio outage before judging plans (#132, #139, #167, #168, #181, #185, #187, #188, #189, #216).
- **Run-state sensor per plan:** `sensor.<server>_fub<id>` shows running / stopped / starting / stopping; plans started or stopped in Comexio Studio are noticed within 60 s (#126).
- **Function plan entities on their own sub-device** `<server> # Function plans`; unique_ids and entity_ids stay unchanged (#129, #131).
- **Re-authentication:** when Comexio refuses the stored admin credentials at startup or on a poll, HA shows *Re-authenticate Comexio*. Until then no poll sends the refused credentials again; a restart or reload tries them once more (#207, #213).
- **HTTPS to Comexio with a pinned certificate:** when Comexio serves HTTPS, the integration connects encrypted and pins the certificate's SHA-256 fingerprint on first use (existing entries at their next start). Another certificate is never accepted on its own: the integration stops talking to Comexio and raises a repair showing both fingerprints, plus an urgent push to the watchdog's notify services. A new `Connection` diagnostic sensor shows `https` / `http` / `certificate_changed` (#214).
- **Webhook address mode:** *Automatic*, *External HA URL* or *Custom address* decide where Comexio pushes live values, e.g. through a reverse proxy over HTTPS. A plain `http://` address is only accepted inside the local network. A changed address rewrites only the Web-IO devices; the protocol of the commands follows how Home Assistant is reached (#222, #235, #165).
- **Server diagnostics:** *Free storage*, *Last boot* and a *Time server setting* problem sensor on the hub device, read every 5 minutes (#204).
- **Backups keep more of a plan:** block settings (values from a block's settings dialog, #146, #147, #154), the paper format (#176) and the configs of scene blocks and Quantum modules (#199, #221) are stored and written back on every restore. Backups freeze each block's stable key, so they stay correct after Comexio renumbers its logic blocks (#144, #145).
- **Backups of deleted plans:** never purged silently — a repair per deleted plan asks **Keep** / **Delete** once the retention has passed, and the plan card's **Orphaned plans** view previews, restores, deletes or keeps them (#120, #121, #123). Its buttons warn when the preview on screen shows another backup than the selected row, also in trigger-only cards (#232, #233).
- **Block settings in the plan preview:** hovering a block lists its settings as "Name: Value" lines, e.g. `t1: 0,5 Sek.`. A live preview shows the current settings; a backup preview, also of a deleted plan, shows the settings as they were when the backup was taken (#242).
- **Repair for switched-off imports:** with `import_markers`, `import_ios` or `import_knx` off, its Web-IO commands no longer count as orphans; a repair offers **Clean up**, **Ignore** or **Switch import on** (#160).
- **Ignore lists during the initial setup:** with marker or KNX import on, the setup asks for the marker and KNX ignore lists in a second step, so unwanted IDs never get entities or Web-IO commands. The options dialog shows an ignore list only while its category is imported and keeps the hidden list unchanged; an invalid list shows a translated error (#243).
- **Unsupported IO types are reported:** an IO whose type Home Assistant cannot map (e.g. Smart Meter readings) gets no entity instead of a wrongly typed one. The repair *Unsupported IO types* lists those IOs and links to a prefilled GitHub issue. A new diagnostics download holds Comexio's raw IO and type-table data of the last poll, without credentials, host, descriptions, values or serials (#196, #245).

### 🛠️ Core & Stability Improvements
- **All Comexio communication through aiocomexio:** parsing, scraping, Web-IO building, login, reads and writes run through the [aiocomexio](https://github.com/kayl-codes/aiocomexio) library. A valid session is reused, concurrent logins collapse into one, and a lapsed session is no longer read as "Web-IO class absent" (#107, #108, #110, #111, #112, #114, #143, #200, #236, #242).
- **Periodic poll runs again while webhooks are active:** every push restarted the poll timer, so with frequent pushes the poll — and all audits — never ran. Reported by **@fabbrab** (#122, #148).
- **Incomplete syncs are visible:** the sync status sensor has a state **Incomplete** (`partial`) with a `failed_writes` attribute for failed Web-IO writes, plan wiring, cleanup, sort steps and a user cancel; it survives the closing reload and a restart (#113, #117, #118, #119). A cancel now stops before the next Web-IO class instead of letting it run its Fast-Track delete (#234).
- **Trigger pairs on every server:** the Flanke block id is resolved per server through a reference catalog instead of a fixed id; a server where it cannot be resolved gets a repair instead of a wrong block (#128, #130, #143, #173).
- **Restores are protected:** reloads and options changes wait for a running restore, an in-place restore with an unreadable plan list aborts instead of building a second plan, and no auto backup is taken meanwhile (#158, #166, #168, #176).
- **Plan list read strictly:** an unreadable `$Fubs` entry is skipped and makes the plan list *unknown* — never "deleted", never "in sync" (#217); a partial plan cache no longer counts as the full snapshot (#170); the audit summary counts every category (#153, #157).
- **No double reload:** reconfigure and reauth reload the entry once instead of twice (#219); an older config fetch no longer overwrites newer block settings, and an internal options write leaves no stale reload skip (#163, #172).
- **Faster, more robust HA address resolution:** the `homeassistant.<domain>` candidates are looked up in parallel with a 5 s cap, the search stops at the already known name, and definite misses are cached. A DNS timeout never replaces a known name with the IP fallback (#104). The address a Web-IO device already stores now comes first, then `internal_url`, the local IP and the guessed names; a loopback address is never written. Reported by **@mexpert71** (#177, #192).
- **Quicker sync wiring checks:** the KNX and trigger re-checks at the end of a sync share one config and plan fetch when nothing was written in between. The status shows each wiring step, and the result says "no changes needed" instead of `+0 … -0` (#104).
- **KNX Web-IO bulk prestage:** all KNX bridge Markers are allocated and the API-Loopback Web-IO class is created with all its commands before the first KNX plan is wired (#103).
- **Skipped sync checks are reported:** a trigger or KNX bridge/loopback re-check that could not read Comexio's current state adds a warning line to the sync result (#105).
- **Faster startup with ignore lists:** the startup check of ignored markers and KNX objects loads all managed plans in one bulk request instead of one request per plan and category — on a test installation about 2 s instead of 23 s (#247).
- **Plan preview retries failed loads** with backoff (2 s up to 60 s), one fetch in flight at a time (#102).
- **Tests and review guards:** Home Assistant integration tests in their own CI job, a stable-entity_id check for every entity class, a local cognitive-complexity guard, and a review checklist that catches more bug classes before review (#134, #135, #223, #225–#231, #241 and the checklist PRs).

### 🐛 Bug Fixes & Refactoring
- **Switched-on outputs shown as off after a poll:** IO and Quickbus IO values came from the config page, which only holds a placeholder `0`, so a poll could reset a real reading to 0/off. They now come from Comexio's live refresh. An IO without a known reading yet shows *unknown* instead of off, and a failed live fetch keeps the last real values (from the live refresh or a webhook push). Reported by **@mexpert71** (#175, #239).
- **`marker_delete` never deletes a placed marker**, not even with `force`; if a plan cannot be read, nothing is deleted (#186).
- **Ignore lists:** the ignored-source cleanup searches every managed plan (#141); an ignored `[TRIG]` source loses its trigger pair and KNX bridge markers can no longer be ignored (#152, #164); ranges like `300-399` are kept as written and also cover IDs created later (#198). The cleanup now handles every element of an ignored source, removes only the Web-IO elements it feeds while other logic stays wired, deletes leftover commands without a plan element, and keeps everything when a plan cannot be read (#244).
- **Web-IO audit counted IOs without an entity:** IOs on an offline extension (with *include offline extensions* off) or of an unsupported type were reported as missing commands, and a sync would have created commands that push into no entity. Their existing commands are now kept and neither checked nor deleted (#246).
- **Number platform failed on an IO type without a range:** one such IO took down every number entity, so only part of the markers appeared (#245).
- **Temperature markers** accept −273 to 10,000 °C on the 0.1 grid, a bare "Soll" no longer counts as a temperature, and `markise` / `awning` join the cover keywords. Reported by **@mexpert71** (#179, #191, #218).
- **Sync failing with `bad operand type for abs(): 'str'`** on an IO type with an unusable min/max (fixed in aiocomexio 0.7.0). Reported by **@Segelbootsfan** (#196).
- **"Add missing pairs" for unnamed wired markers** no longer fails with `not found in fresh config`. Reported by **@fabbrab** (#161, #197).
- **False write warning on firmware 11.1.5:** a stored write answered with `0` no longer logs "Comexio answered … instead of …" (aiocomexio 0.8.1, #236).
- **Adding a second server:** the setup dialog no longer suggests a server that is already set up, and a host an existing entry already reaches — by name or resolved address, on the same port — is refused instead of creating a duplicate entry; *Reconfigure* refuses another entry's host (#240).
- **Plan card resumes live values** within 30 s of a config entry reload (#171).
- **`function_plan_visualize`:** `format: text` returns the diagram instead of failing with HTTP 500, and an unknown plan id is rejected (#118, #119).
- **Naming schemas are validated** on save (#108); every repair abort reason is translated (#159, #162); the options dialog labels the import switches instead of showing their raw keys.
- **Device names grouped by kind:** `<server> BASE`, `<server> EXT - <ext>`, `<server> QB - <device>` (#208).
- **Doubled IO names:** an IO without a description rendered as e.g. `IOX1 I6 I6`; its title is now `#nn`, like unnamed Markers (#96).
- **Sync failing with `Session is closed`:** a reload requested during a sync is left to the sync's own closing reload, and repair flows refuse to start while a sync is running (#103).
- **KNX trigger pairs** resolve their bridge Markers from a fresh config instead of the snapshot frozen during a sync (#103).
- **Trigger re-check on stale plan data:** when the forced plan refetch fails, the trigger re-check is skipped instead of auditing a stale plan (#104).
- **Statistics helpers inactive on current installations:** the unit-label fix and the orphaned-statistics detection only matched the `sensor.comexio_<server>_` prefix (#99).
- **Flow diagram changed on every restart:** the flow diagram and the self-reset analysis depended on `PYTHONHASHSEED` (#100).
- **Plan preview jumped back to the start** on every live refresh when scrolled (#101).

### ⚠️ Requirements & Notes
- **Restart required** after updating.
- **Dependency:** `aiocomexio==0.8.1` (installed automatically by Home Assistant).
- **The entity_id migration is opt-in.** Before confirming it, check the number of automations/scripts the repair lists — they, and dashboards, must be updated to the new ids manually.
- **Run a Web-IO sync after updating** if you have Quickbus devices: until the `[QB]` class exists, a "Web-IO class missing" repair is shown.
- **Device names change:** the friendly names of IO entities follow the new device names; entity IDs and unique IDs stay the same.
- **HTTPS switch:** an existing entry switches to HTTPS at its next start when Comexio serves it; a notification names the pinned fingerprint.
- **Home Assistant address:** a configured `internal_url` now outranks a guessed `homeassistant.<domain>` name. Behind NAT or a Docker bridge, set `internal_url` to the address Comexio reaches Home Assistant under.
- **Markers named only "Soll …"** lose their °C unit; Home Assistant raises its own "units changed" repair for their statistics.
- **Meter readings Comexio marks as outputs** (units Wh, kWh, VA, var) no longer get a writable number entity; an existing one is removed as orphaned (#245).
- **Plan card:** the bundled card was updated; if its help dialog still shows an old version, clear the browser cache.

---

## [0.10.0] — 2026-09-25

### ✨ New Features
- **Comexio KNX objects as an opt-in entity category:** KNX objects (`$FubModules["11"]`) show up as sensor/switch/number/binary_sensor entities, with their own `[KNX]` Web-IO device/class, `HA - KNX [1-100]` function plan cluster pages and full audit/repair/sync/trigger-pair parity with Markers. Disabled by default via the new `import_knx` option; the option (and its naming schema / ignore list fields) only appears once the server actually reports KNX objects (#83, #84).
- **KNX write path via a Marker bridge:** a KNX object can be written through a dedicated bridge Marker wired into its cluster plan, including the API-loopback fan-out that keeps the bridge in sync after a bus-side value change (#88).
- **KNX unit/device_class detection:** analog KNX objects get unit, range, step and device_class derived from their datapoint type (e.g. DPT 9.001 → `temperature` / `°C`). Unambiguous digital datapoints (alarm, presence, window/door) become read-only binary sensors; the ambiguous digital types are classified individually via a new Repair flow (switch / read-only / trigger) (#88).
- **KNX dimmer and blind entities:** DPT 3.007 / 3.008 group-address pairs are exposed as a single `light` (dimmer, best-effort brightness, restored across restarts) or `cover` (open/close/stop) instead of two separate switches. New `KNX.md` documents naming, detection and the full DPT-to-entity table (#88).
- **New `comexio.marker_delete` service:** permanently deletes integration-created Markers by single ID, list or range (max. 200 per call, `confirm: true` required). Protected Markers (factory M1–M3, anything created in Comexio Studio) are skipped and listed under `protected` instead of aborting the whole call; the optional `force` flag additionally deletes unnamed Markers that are not placed in any function plan, and fails closed if any plan cannot be read (#87, #94).
- **Selective uninstall cleanup:** the cleanup repair dialog offers **Everything / Markers only / IOs only / KNX only**, each listing the plans, Web-IO devices and classes it will delete. The shared `HA - TRIGGER` plan is kept whenever it still holds trigger pairs of another scope. Progress and a final summary are posted as notifications; an incomplete run re-raises the issue for a retry (#93).
- **One-time KNX pre-release cleanup:** installations updated from v0.10.0-rc1 … rc3 get a persistent "Clean up KNX pre-release leftovers" repair issue (KNX scope preselected) if KNX plans, the KNX Web-IO device or bridge markers from the old layout exist (#93).
- **Function plan preview: KNX pills and ID-based search:** KNX elements render in the Studio layout (`K51 | 13.011 … | value`) with live values. Search (card and `function_plan_search`) now matches object IDs (`M…`, `K…`, `T…`, `C…`, `EXT#IO`) by default, and full label text when the query is in double quotes (#91).
- **Webhook debug logging:** each webhook push logs the Marker/IO name and value at debug level, e.g. `Webhook marker push: Rollo Küche = 1 (prev 0)` (#81).

### 🛠️ Core & Stability Improvements
- **Unit test suite:** 135+ pure-logic pytest tests (parsers, Web-IO command builders, KNX DPT handling, plan diff/render/analysis) with syrupy characterization snapshots, run by a new pre-commit hook and CI job (#90).
- **No more duplicate Web-IO classes after a transient HTTP error:** `get_webio_base_info` and the Web-IO device existence check now raise on a failed fetch instead of reporting "absent", so sync and `generate_web_io` no longer upload a second class next to one that still exists (#84, #89).
- **CI hardening:** Ruff/Bandit CI installs pinned to wheel-only exact versions (#82); a YAML parse error that had silently disabled the Ruff/Bandit/mypy/hassfest jobs is fixed (#88).
- **Source-neutral internals:** function plan helpers shared by Markers and KNX objects were renamed to source-neutral names, and hardcoded Marker/KNX branches were replaced with registry lookups. No behaviour change (#84, #89).

### 🐛 Bug Fixes & Refactoring
- **Setup crash on gap-free Web-IO command groups:** Comexio serializes a sequentially-numbered Web-IO command group as a JSON array instead of an object, which crashed setup with `'list' object has no attribute 'items'` (#85).
- **Orphaned statistics with device-name-based entity_ids:** statistics of deleted entities whose entity_id was derived from the device name were never flagged. Ownership is now determined via the entity registry's deleted entities, offline extensions stay protected across restarts, and a startup race is closed (#92).
- **Uninstall never deleted Web-IO classes:** the class ID was read from `BaseId` (only present in upload payloads) instead of `WebDeviceBaseId`, so classes were never found for deletion (#93).
- **Empty JS arrays in scraped admin pages:** `var $X = [];` (e.g. `$Fubs` with no plan left) no longer picks up the next variable's object literal (#93).
- **`function_plan_search` plan selector:** a single hit now actually selects the plan — the option lookup used the bare plan name, which never matches the `<name> (ID n)` options (#91).
- **`marker_delete` response crash:** every early exit returned `None`, which Home Assistant rejects when a response is requested (e.g. from Developer Tools); all paths now return a dict with the reason in `error` (#94).
- **Webhook push for an untracked IO** now logs a warning instead of being dropped silently (#81).

### ⚠️ Requirements & Notes
- **KNX support is not yet verified against real KNX hardware.** Leave `import_knx` off unless you want to help verify it; nothing else is affected.
- **Updating from v0.10.0-rc1 … rc3 with KNX enabled:** confirm the "Clean up KNX pre-release leftovers" repair issue, then run a sync to rebuild the KNX part in the final layout.
- **Behaviour change in `function_plan_search`:** an unquoted query now matches object IDs only; to search label text use double quotes (`"Küche"`).
- **Restart required** after updating.

---

## [0.9.5] — 2026-09-09

### 🐛 Bug Fixes & Refactoring
- **Trigger markers no longer false-flagged as unwired by the audit:** `[TRIG]`/`[TP]` markers were reported as missing their Web-IO pair-partner connection even though it was correctly wired in the Marker Plan. Root cause: the check ran against a bulk function-plan snapshot that can be non-empty overall while the specific plan relevant to that marker (the dedicated trigger plan, or a managed marker-cluster plan) hadn't landed in it yet — a normal race right after startup/reload — and the unloaded plan was misread as "empty" instead of "not ready yet". The check now explicitly defers to the next poll cycle in that case, closing the same partial-snapshot race for the generic Web-IO pair audit as well. Genuine missing Web-IO pairs are still reported — only check timing was fixed, not completeness (#78).
- **Function Plan Preview: silent connection failures no longer bypass the circuit breaker:** `get_function_plan_connection_values` swallowed network/HTTP errors instead of letting them propagate, so a genuinely broken connection to Comexio never tripped the coordinator's 5-failure circuit breaker — the live preview just silently stopped updating instead of disarming with a clear system event (#75).
- **Function Plan Preview: live poll no longer freezes on an ordinary Lovelace view switch:** The plan card's `disconnectedCallback()` now waits a short grace period before calling the new `function_plan_preview_stop` service, and a new `connectedCallback()` cancels that pending stop if the card reattaches within the window — Lovelace detaches and immediately reattaches cards on every view switch and edit-mode toggle, which previously froze the live preview until "Generate Preview" was clicked again (#75).
- **Release notes no longer silently overwritten after publish:** The `releasenotes` CI job ran on every `release: published` event and unconditionally replaced the manually curated release body with a generic commit-list summary, clobbering issue references and contributor credit right after publish. Removed the job and its now-orphaned generator script (#73).

---

## [0.9.4] — 2026-09-07

### 🐛 Bug Fixes & Refactoring
- **`server_id` slugified consistently everywhere it feeds an `entity_id`/`statistic_id`:** Home Assistant auto-generates entity/statistic IDs via `slugify()`, which normalizes hyphens (and other non-`[a-z0-9_]` characters) to underscores — but several internal lookups still built their comparison prefix with a plain `.lower()`, which leaves hyphens untouched. Any `server_id` containing a hyphen therefore silently failed to match the real HA-generated IDs in the entity-ID-mismatch audit, orphaned-statistics detection, the statistics-unit fix, and the repair flow's sync-button fallback lookup (#71).
- **Web-IO Range Check button `entity_id` slugified:** The same hyphen issue produced an invalid `entity_id` for the diagnostic Web-IO Range Check button, both on initial creation and in the one-time migration that repoints pre-existing registrations; the formula is now centralized in `const.webio_range_check_entity_id()` so both call sites can't drift apart. The config-flow Server-ID-uniqueness check now also compares slugified forms, since two distinct raw IDs (e.g. `my-server` / `my_server`) would otherwise collide undetected on this shared entity_id (#70, reported in #68).
- **Session cleanup no longer a silent no-op:** `ComexioAPI.close()` and the preview-session login-failure cleanup called `session.close()`, which Home Assistant replaces on its own sessions with a warn-only stub that only logs a deprecation notice and never actually releases anything. Switched to `session.detach()` — what HA's own cleanup does — to actually unlink the session from the shared, hass-scoped connector pool (#70).
- **Backup-lock startup log downgraded:** The "Function Plan backup cycle: NOT spawned — lock already held" message fired on nearly every HA start, since the lock is briefly held during normal coordinator startup timing, not just when genuinely stuck. Downgraded from WARNING to DEBUG; an actually-stuck lock still surfaces its own WARNING via the existing timeout in the locked backup-cycle body (#70).

---

## [0.9.3] — 2026-09-05

### 🛠️ Core & Stability Improvements
- **`build_device_info()` hardened:** Now returns Home Assistant's own `DeviceInfo` type instead of a generic dict, closing 4 pre-existing mypy Liskov-substitution errors, and its `identifiers`/`name`/`model` parameters are keyword-only to rule out an accidental positional mix-up between same-typed arguments. No functional change — verified live against the hub/sub-device `via_device_id` linkage.

### 🐛 Bug Fixes & Refactoring
- **`cryptography` requirement floor lowered back to `>=42.0.0`:** The `>=50.0.1` floor introduced in 0.9.2 conflicts with Home Assistant's own exact-pinned `cryptography` version on some HA releases (e.g. `==48.0.1` on HA 2026.9.0), causing the integration's requirement install to fail outright and the integration to never load for affected users (#61). Restored to the last verified-compatible floor.

---

## [0.9.2] — 2026-09-03

### ✨ New Features
- **Read-Only Markers (`[RO]`):** Tag a marker's title with `[RO]` to expose it as a read-only `sensor`/`binary_sensor` instead of a writable `number`/`switch` — protects security-critical values from accidental overwrites from the HA side. Enforced both at the entity level and in the `set_value` service, so a direct service call can't bypass it either.
- **Trigger Markers (`[TRIG]` / `[TP]`):** Tag a marker with `[TRIG]` (or the legacy `[TP]` alias) to get a one-shot "virtual button" `button` entity instead of a persistent switch. The marker resets itself automatically via a dedicated, auto-managed `HA - TRIGGER` function plan — no manual wiring in Comexio Studio required.
- **Web-IO Range Guard:** A nightly check (04:20 window) verifies and automatically corrects drift in the Min/Max values of eligible analog Web-IO commands with matching targets, command IDs, and device IDs. A new diagnostic `Web-IO Range Check` button lets you force the check on demand. Both paths post a summary notification of checked/fixed/failed commands, with excluded commands reported separately.

### 🛠️ Core & Stability Improvements
- **CI: mypy type-checking job:** A new, initially non-blocking `mypy` CI job (`continue-on-error`) using `homeassistant-stubs` reports type errors in the job summary without gating merges yet, to build up type coverage incrementally.
- **CI: OSV-Scanner dependency vulnerability scanning:** A new CI job scans `requirements.txt` (auto-generated and synced from `manifest.json` via `scripts/generate_requirements.py`, enforced both by a pre-commit hook and a CI sync check) for known vulnerabilities in project dependencies. As part of this, the `cryptography` requirement floor was raised from `>=42.0.0` to `>=50.0.1` to clear a batch of advisories the scanner reports against the old floor version.
  - **Correction (0.9.3):** this bump conflicted with Home Assistant's own exact-pinned `cryptography` version on some HA releases and broke installation for affected users — see [Unreleased].

### 🐛 Bug Fixes & Refactoring
- **Web-IO default-max computation simplified:** Extracted a nested conditional in the IO default-max range calculation into a clearer, flatter form (SonarQube S3358), no behavior change.

## [0.9.1] — 2026-08-28

### ✨ New Features
- **Self-healing bus-load watchdog:** Detects a sustained rise in Comexio bus workload over a fixed six-hour window with a fixed 10-percentage-point threshold and cascades a stop/restart across the managed cluster function plans from last to first — the same manual recovery previously done by hand. This cascade-restart path is **on by default** (HA-managed plans only; the watchdog attempts to restore each plan, but a failed restart can leave it stopped); a separate, default-**off** option can additionally trigger an unconditional emergency Comexio reboot if the five-minute average load exceeds 90%.
- **Watchdog diagnostic sensors:** Five new diagnostic sensors (extension/marker/plan/Web-IO-command counts plus the latest watchdog event), with event history persisted across restarts.

### 🛠️ Core & Stability Improvements
- **BASE extension grouped correctly:** Comexio's own `"BASE"` extension (the IO-Server's onboard IOs) is now grouped as its own extension sub-device (IOs + firmware), like any other extension, while the hub device keeps only integration/diagnostic entities — without colliding with the existing base firmware update entity.
- **Extension names with spaces resolved correctly:** Audit and sync name resolution no longer mis-parses Web-IO command names for extensions whose name contains a space; both call sites now do an exact reverse-lookup against known `(extension name, identifier)` pairs first, falling back to the old heuristic only for genuinely unknown/orphaned command names.

### 🐛 Bug Fixes & Refactoring
- **Watchdog sensors survived restarts correctly:** The entity-cleanup whitelist was missing the 5 new watchdog sensor unique IDs, which silently removed them again on every restart.
- **Store-write failures no longer swallow the recovery action:** An unhandled exception while persisting watchdog history could previously skip the actual cascade-restart or emergency-reboot call, not just the history entry — now handled defensively so the recovery action always runs.
- **Malformed cluster-plan entries no longer cause a respawn loop:** A single invalid entry in the managed plan map is now skipped with a logged warning instead of raising, so the watchdog task can no longer be forced into an immediate 10-second respawn loop.

## [0.9.0] — 2026-08-26

### ✨ New Features
- **Function Plan Services:** Seven new services to manage Comexio function plans (Logikpläne) directly from Home Assistant: `function_plan_connect` (wire markers to their Web-IO commands), `function_plan_sort` (sort elements by marker ID and snap to grid), `function_plan_stop` / `function_plan_activate` (plan lifecycle), `function_plan_visualize` (connection overview), `function_plan_restore` (roll back a plan to a backup snapshot), and `function_plan_list_backups` (structured service response, like a REST query).
- **Automatic Function Plan Backups:** Every coordinator poll captures a hash-delta snapshot of all function plans — per plan, SharePoint-style versioning with 3 auto slots. Before each HA-side plan modification an additional safety snapshot is stored (10 change slots per plan). Both live in HA's `.storage` and are included in normal HA backups.
- **Function Plan Restore:** Roll back structure *and* element positions of a single plan to any stored snapshot (`kind` = auto/change, `slot` = version). A pre-restore safety snapshot is taken automatically; success is verified via content hash.
- **Diagnostic Sensor — Function Plan Backups:** Shows the total number of stored snapshots; per-plan details in the state attributes.
- **Backup List as Service Response:** `function_plan_list_backups` returns all snapshots (plan, type, slot, timestamp, operation) as a response visible directly in the Actions UI — with optional filters for plan, name substring, backup type, slot, and maximum age, plus a selectable sort order (`newest` / `oldest` / `plan` / `fub_id` / `slot`).
- **Managed Cluster Plans:** Markers can be distributed automatically across managed function plans (`<prefix> - Marker [1-100]` …) with configurable plan prefix and maximum marker pairs per plan (new options). Managed plans are labelled with a comment element in Comexio.
- **Plan Selector Entity:** A `select` entity lists all function plans; services use it as the default target when no plan is specified. A dedicated `Auto (cluster plans)` option switches to cluster mode: the sync button then distributes missing markers across the managed cluster plans instead of a single fixed plan.
- **Dynamic Service Dropdowns:** Real plan names appear in the plan dropdowns of all function-plan services; the restore and list dropdowns list only plans that actually have backup snapshots. With a single Comexio instance the instance field is pre-filled automatically.
- **Ignored Markers:** Marker IDs (single values and ranges, e.g. `1-5, 12, 30-40`) can be excluded from entity creation via the options flow; entries are normalized and stale IDs are cleaned up automatically.
- **Bus Workload Monitoring:** New diagnostic `Bus Workload` sensor (%) and `SD Card Present` binary sensor, polled independently of the main coordinator every 10 seconds. The integration exposes the raw reading only — sustained-overload alerting is left to a native HA automation (`numeric_state` trigger with a `for:` duration) or a `threshold` helper, as documented in the README.
- **Extension Firmware Updates:** New read-only `update` entity per extension module (plus one for the IO-Server base) showing installed/available firmware versions. Since Comexio warns the check can briefly interrupt extension outputs, it is never polled on a schedule — it only runs once, at the next nightly 04:00 window, when the already-tracked IO-Server software version has changed since the last check. A new diagnostic "Check Firmware Now" button lets you force the check on demand (e.g. for testing), bypassing the version gate but not the underlying risk. The last checked result is persisted to survive HA restarts, so the entities don't reset to "Unknown" and the version gate doesn't spuriously re-arm just because the process restarted.
- **Function Plan Preview:** A live SVG diagram of a function plan, rendered directly in Home Assistant at the same layout Comexio Studio uses — same element positions, WebIO labels and wire routing. Wires turn red while their value is high (`1`), covering both real markers/IOs and block-internal outputs (e.g. an AND/OR gate or a timer with no marker of its own), and update live via a background poll. A stored backup snapshot can also be rendered fully offline. Ships as three entities (select/button/image) plus an optional interactive dashboard card (`comexio-plan-card`) with wildcard search, hover tooltips with net highlighting, remembered zoom level, and a debug box (live value log, direct value writes via `set_value`, command history/autocomplete, an exclude filter, pause/clear). See [FUNCTION_PLAN_PREVIEW.md](docs/FUNCTION_PLAN_PREVIEW.md).
- **Function Plan Search:** `function_plan_search` finds which plans contain elements matching a text query — same wildcard syntax as the preview card's search bar — and auto-selects the plan when exactly one match is found.
- **Function Plan Analyze (experimental):** `function_plan_analyze` is a manual, read-only wiring health-check that flags likely mistakes (conflicting writers, unwired Set/Reset pins, dead outputs, suspicious double-wiring) and recognizes the "virtual button" self-reset idiom as a benign pattern instead of a false alarm.
- **Function Plan Flow Diagram (experimental):** `function_plan_flow_diagram` lays a plan out by signal-flow topology (input → logic → output) instead of its physical Comexio Studio position. Analyze and Flow Diagram share a new "Plan Analysis (experimental)" popup on the Plan Preview card, with a Findings/Flow-Diagram tab switch, wire hover-highlight (shared-net grouping including fan-out junction dots), and click-to-jump-to-element on a finding.
- **Function Plan Toggle button:** Starts/stops whichever plan is currently selected in the "Function Plans" entity, with a matching inactive-plan marker shown in the plan selector's dropdown.
- **Restore-as-copy:** `function_plan_restore` can restore into an independent new plan instead of overwriting the source, with an optional custom name and an auto-start opt-out. An in-progress notification and a restore lock prevent a second restore from racing the first, and comment/header blocks that would otherwise crash `run_fup` are recovered automatically.
- **Function Plan debris cleanup:** Marker/IO plan elements left behind after their Web-IO counterpart was removed (e.g. directly in Comexio Studio) are now detected and offered for cleanup through the existing sync button and repair-dialog flow.
- **Function Plan backup deletion:** `function_plan_delete_backups` removes one snapshot, all snapshots of a plan, or every stored backup of every plan; `function_plan_purge_orphaned_backups` removes only snapshots whose plan no longer exists in Comexio.
- **Preview auto-stop + extend:** An open live plan preview auto-stops its background polling after 15 minutes so a forgotten browser tab doesn't poll forever. A new `function_plan_preview_extend` service and the plan card's `/extend <n>` debug command extend a running preview session on demand.
- **Compact backup-restore card mode:** The Plan Preview card can be configured with only a `backup_entity` (no `entity`) to show a minimal card containing just the Restore trigger button, for placement next to the native backup selector.
- **Extension rename migration:** A Comexio-side extension rename (detected via the extension's stable serial number) is now migrated into Home Assistant automatically — affected entity `unique_id`s and the device identifier/name are rewritten in place at the next restart, preserving `entity_id` and statistics history instead of creating brand-new, orphaned entities.

### 🛠️ Core & Stability Improvements
- **Bulk plan loading:** All function plans are fetched concurrently (semaphore-limited) in a background task after each poll — no impact on HA startup time.
- **Repair flows hardened:** Repair issue dialogs now use explicit description strings instead of `translation_key`, fixing missing texts in the Repairs UI.
- **Service context helper:** Shared resolver for instance, plan and login across all function-plan services with consistent English error notifications.
- **Multi-plan aware ignored-marker handling:** The link check and the entity cleanup now cover *all* managed plans (selected plan plus every cluster plan) instead of only the first one — markers wired in later cluster plans are detected and cleaned up correctly, with a pre-change safety snapshot per affected plan.
- **Consolidated sync notifications:** The pair-adding step updates a single progress notification (overall pair counter, elapsed time and ETA) instead of stacking one notification per plan, a "Finalizing" status bridges the gap between the last pair and the summary (activation/sort/restart phase), and the sync finishes with a detailed summary — per plan: pairs added, duration, sort/activation result.
- **More accurate pair-progress ETA, fewer notification updates:** The remaining-time estimate now uses the rate since the last update instead of the run-wide average since the sync started, so a plan's fixed setup cost (backup, stop, reload-wait) no longer skews early estimates high; the notification itself now only refreshes every 5th pair instead of every single one.
- **Realistic "Add to Function Plan" ETA:** The repair dialog estimates the function-plan add step from the actual pair count (~1 s per pair plus a fixed finalize overhead) instead of a flat 90-second guess — 25 pairs now show ~35 s instead of ~1:30 min.
- **No sort pass for freshly created cluster plans:** New cluster plans place their marker pairs directly at the final grid positions (sorted by marker ID) and are activated automatically afterwards — the separate sort run (plus its notification) only happens when pairs are added to an already existing plan.
- **Unified "function plan" terminology:** The English UI now consistently says *function plan* (Comexio's own FUP vocabulary; previously a mix of "Logikplan" and "Logicplan" across entity names, repair dialogs, notifications and option labels). The plan selector entity is named "Function Plans", the backup selector "Function Plan Backup"; the German translation keeps "Logikplan". Persisted option/storage keys and entity unique IDs are unchanged — no migration needed.
- **Sort leaves comment elements alone:** `function_plan_sort` no longer moves the "Administrated by HomeAssistant" comment (type-14 elements keep their position), and the comment element's text width is set to "Sehr Breit" via a follow-up properties save (`savefupcommentelement`) so the full text fits on one line.
- **Preview session isolation:** The live plan preview's value poll now uses its own dedicated HTTP session with its own cookie jar/login, so a stalled Comexio response can no longer queue behind or block the main coordinator poll. All Comexio sessions now carry an explicit per-request timeout, and the preview poll backs off and disarms after 5 consecutive failures instead of retrying forever.
- **Connection-problem login retry:** A login failure caused by a connection problem (as opposed to bad credentials) now raises `ConfigEntryNotReady` so Home Assistant retries setup automatically, instead of being treated as an authentication error.

### 🐛 Bug Fixes & Refactoring
- **Cluster plan creation:** `create_fup` verified the new plan against the wrong config section (`FubModules` instead of `Fubs`) and crashed, leaving a freshly created cluster plan empty and unwired. Verification now reads the plan metadata, so auto-created cluster plans are filled in the same sync run.
- **Function-plan gap detection rebuilt:** "Missing in function plan" is now derived from the actual plan wiring (bulk `loadelements` snapshot) instead of the server's `WebCommandIoId` field — that field survives plan deletion and is not updated by API wiring, so deleting a plan left all its markers looking "wired" forever (and freshly wired pairs looked missing). Deleting a plan now correctly re-flags all affected markers on the next poll.
- **Entity naming:** The plan selector entity is now named "Function Plans" (was the duplicated "Logikplan Plan").
- **Service instance detection:** Service calls without an explicit `config_entry` no longer abort silently when webhook bookkeeping entries exist alongside the coordinator.
- **Marker lookup:** Marker IDs are compared as integers when connecting plans — explicit marker lists and `*` (all) now resolve correctly.
- **`function_plan_connect` missing safety snapshot:** Unlike every other plan-mutating service, `function_plan_connect` never took a pre-change backup snapshot before wiring markers to their Web-IO commands — a failed or unwanted run had no rollback point. It now takes one, consistent with `function_plan_sort` and the restore path.
- **Missing repair-dialog abort translations:** The `sync_mismatch` and `missing_webio_class` repair flows abort with reasons (`already_in_sync`, `entry_not_found`, `missing_entry_id`, `missing_server_id`, `sync_failed`) that had no translated text in any of the 5 language files, showing a generic fallback instead. Added to all languages; a stray, incorrectly-nested `already_in_sync` key in `de.json` (outside the `issues.*.fix_flow.abort` path HA actually reads) was also corrected.
- **Single-instance service default:** With exactly one configured Comexio instance, every service's `config_entry` field is now actually pre-filled in Developer Tools > Actions, instead of always requiring a manual pick — the behaviour that the "Dynamic Service Dropdowns" feature above already claimed but never delivered.
- **Inactive IOs unresolvable in the Function Plan preview:** IOs with `Active=False` (an extension slot the user prepared but hasn't wired up) were dropped entirely during config parsing, so a plan element referencing one showed a generic "IO ref=&lt;id&gt;" instead of its real name and never rendered greyed-out like Comexio Studio does. Inactive IOs still get no HA entity/webhook (Comexio itself refuses to wire them), but are now kept in a separate unfiltered list used for plan-preview label/geometry resolution.
- **Unlabeled-but-wired markers got no entity:** A Comexio marker without a label is normally excluded from import entirely — but one already wired into a function plan needs a real entity so the plan preview can resolve its type and live value. Such markers are now imported with a synthetic "#nn" title (matching Comexio Studio's own convention) and greyed out in the preview like an inactive IO; a later real rename in Comexio, or removal from every plan, reverts them to the normal path automatically. Detected via the same bulk plan snapshot used for the Web-IO wiring audit, with a stored-backup fallback for the first poll after a restart (before that snapshot has loaded), and an immediate extra refresh whenever the wired set changes.
- **`delete_single_command`** returns `False` on failure instead of raising, so delta-sync continues with the remaining commands.
- **Options form:** `ignored_markers` field no longer loses its stored value when reopening the options dialog.
- **`ignored_markers` range parsing:** A range written with an `M` prefix on both ends (e.g. `M8-M12`) was rejected as invalid — only the first number's prefix was stripped before parsing. Both ends of a range now accept the optional prefix independently.
- **Analog marker Web-IO push stopped silently at extreme values:** The generated Web-IO command for analog markers hardcoded `Min: 0, Max: 100`; Comexio's Web-IO push mechanism validates against that range and silently stops sending updates once the live value overflows it. Analog markers have no configurable range on the Comexio side, so the command's Min/Max are now set to the full signed-32-bit span instead.
- **`function_plan_sort`'s plan dropdown offered every plan, not just HA-managed ones:** The service already refuses to sort a plan it doesn't manage at runtime, but the Actions UI dropdown listed all live plans, so picking an unmanaged one always ended in a rejection notification. The dropdown now only lists HA-managed cluster plans; the other function-plan services are unaffected.
- **`function_plan_visualize`'s text diagram mislabeled non-marker/Web-IO elements:** Blocks, time modules, calendar functions, constants and comments showed as opaque `Typ{n} ref={id}` instead of their real name — the visualize handler had its own narrower labeling logic instead of the shared resolver already used by `function_plan_search` and the backup-diff viewer. Now uses the same resolver, so all element kinds get a readable label.
- **Function Plan preview mislabeled foreign Web-IO commands:** A plan element wired to a Web-IO command outside HA's own managed classes (e.g. a Comexio-Studio-authored device) showed a generic "WebIO ref=&lt;id&gt;" instead of its real name. A read-only label lexicon is now built across all Web-IO classes on the server during config parsing and preferred for preview rendering, matching Comexio Studio's own pill labels (`{deviceId}. {commandName}`).
- **`function_plan_sort` could scramble a manually added comment/text block:** On a non-IO-cluster managed plan, a comment element other than the auto-generated managed-plan marker was treated as an ordinary orphan and repositioned into the sort grid like any unpaired marker/Web-IO element. Comment/text blocks (type 14) are now excluded from the orphan list, matching the IO-cluster sort path, which already left them untouched.
- **Remaining German-only service text translated to English:** `generate_web_io`'s Developer Tools > Actions descriptions and field labels, and the persistent-notification text of `function_plan_connect`, `function_plan_sort`, `function_plan_stop`, `function_plan_activate` and `function_plan_visualize` (including the shared plan-activation status note) were still German-only after the service rename — now English throughout, consistent with every other user-facing string in the integration.
- **Options form input normalization:** `scan_interval` and the two Function Plan numeric options were converted to `int` outside the surrounding validation try/except, so a malformed value would raise an unhandled exception instead of a form error. The conversions now run inside their own dedicated try/except block, kept separate from the `ignored_markers` validation so a numeric-field error is never misattributed to it, and a missing `ignored_markers` field on submit now logs at `warning` instead of `debug`.
- **Function Plan auto-backup starvation:** A stalled Comexio response during the live preview's value poll could hang indefinitely (see preview session isolation above) and wedge the auto-backup cycle's lock forever, silently stopping all future auto-backups for the affected instance. An outer timeout around the whole backup cycle now guarantees the lock is always released, with a warning logged when a cycle can't start because the lock is still held.
- **Ghost firmware-update entities for offline extensions:** The `update.*` entity list and the orphan-cleanup active-ID set both built their extension list without checking the offline-extension filter, so an offline extension's firmware-update entity was recreated as a "ghost" device on every poll even when `include_offline_extensions` was off. Both paths now respect the same filter as every other entity platform.
- **Wire-hover state lost on live-poll reload:** Hovering a wire net on the Plan Preview card could stop being highlighted across a background SVG reload triggered by the live-value poll; the hover state now survives the reload.

### ⚠️ Requirements & Notes
- After updating, a **full HA restart** is required (new platform files and translation keys).
- Function-plan services require admin (RSA) credentials; they stop/re-activate active plans automatically during edits.
- **Breaking: five services renamed to drop the last `logikplan_*` names:** `logikplan_connect_poc` → `function_plan_connect`, `logikplan_visualize` → `function_plan_visualize`, `logikplan_sort` → `function_plan_sort`, `logikplan_stop` → `function_plan_stop`, `logikplan_activate` → `function_plan_activate`. Automations, scripts or dashboards calling the old names must be updated to the new ones — there is no compatibility alias. Their Developer Tools > Actions descriptions and field labels are now in English (previously German only). Persisted option keys, storage keys and entity unique IDs are untouched (see `CLAUDE.md`'s terminology section) — only the callable service names changed.

---

## [0.8.1] — 2026-06-19

### ✨ New Features
- **Extension Offline Repair Issue:** When an extension module goes offline *during runtime*, a HA Repair notification is created listing the affected module(s). It auto-resolves when all modules return online. Modules that are already offline at startup are logged at INFO level only — no spurious alert for intentionally decommissioned hardware. (#11)

### 🛠️ Core & Stability Improvements
- **Statistics unit migration reliability:** Detection now uses the correct `statistics_unit_of_measurement` key (HA 2024+) and the guard condition is tightened to `not stored_unit`, preventing the "Fixed 93 mismatches" message from firing on every restart once the migration has already run. (#9)
- **Bootstrap deadlock eliminated:** `async_block_till_done()` replaced with `asyncio.sleep()` in the background statistics-fix task — HA startup no longer hangs up to 5 minutes when the recorder queue is active. (#9)
- **Offline extension orphan guard:** Entity IDs of offline extension IOs are snapshotted before the cleanup loop and excluded from orphaned-statistics detection, preventing false Repair issues from reappearing after every restart. (#9)
- **aiohttp session warning suppressed:** `ComexioAPI.close()` is now a no-op since `async_create_clientsession` manages the session lifecycle — HA no longer warns about the integration closing a managed session on full restart. (#10)

### 🐛 Bug Fixes & Refactoring
- **`unit_class` deprecation warning resolved:** `async_update_statistics_metadata` now passes `new_unit_class=None` (universally valid), eliminating the 2026.11 deprecation warning. (#9)
- **`max=0` silently replaced with `100.0`:** Falsy-check bug in `number.py` caused a valid `max` of `0` on analog IO outputs to be overridden. Fixed by checking `is not None` instead. (#9)

### ⚠️ Requirements & Notes
- After updating, a full HA restart is recommended (coordinator behaviour change for extension offline handling).

---

## [0.8.0] — 2026-06-16

### ✨ New Features
- **Reconfigure Flow:** Connection credentials (host, username, admin password, API user/pass) are now editable via **⋮ → Reconfigure** without re-adding the integration. Blank password fields preserve the existing stored value; a login test runs before saving.
- **Polling Interval Dropdown:** The free-range slider (1–1440 min) is replaced by a curated dropdown: 1 / 5 / 10 / 15 / 30 / 45 / 60 / 120 / 300 / 600 / 1440 min.
- **Offline Extension Detection:** Extension modules that are offline (no dash-separated serial in the `Identifier` field) are now detected automatically on every coordinator poll.
- **Sub-device Auto-Removal:** When an extension module goes offline, all its entities are removed from the HA entity registry and the corresponding sub-device disappears from the device list — no stale "unavailable" entries.
- **Diagnostic Sensor — Offline Extensions:** A new `Offline Extensions` sensor on the hub device shows the count of offline extensions and lists them via the `extensions` state attribute.
- **Orphaned Statistics Repair on Startup:** After entity cleanup, orphaned-statistics detection now runs immediately so the HA Repair issue appears right away.

### 🛠️ Core & Stability Improvements
- **Options flow cleanup:** Credential fields removed from the options form — connection details live exclusively in `config_entry.data` and are managed via the new reconfigure flow.
- **Coordinator credential source:** `async_config_entry_updated` now reads credentials directly from `entry.data`, preventing stale options values from overriding a reconfigure.
- `state_class` returns `None` for sensors of offline extensions, preventing recorder unit-mismatch warnings.
- Transition logging: coordinator logs which extensions went offline / came back online on each state change.
- `async_migrate_entity_ids()` extracted to coordinator as a shared helper, reducing cognitive complexity.

### 📖 Documentation
- New `CONFIGURATION.md` — bilingual (EN + DE) guide with all UI screenshots and field descriptions.
- README updated with reconfigure tip, options note, and link to the new configuration guide.

### ⚠️ Requirements & Notes
- After updating, a **full HA restart** is required (new translation keys).
- Existing entries: credentials stored in `config_entry.options` from the old options flow are automatically cleaned up the first time you save via Reconfigure.

---

## [0.7.5] — 2026-05-22

### ✨ New Features
- **Sub-Device Grouping:** Physical extension modules (e.g. `iosrv1 RC1`) are now registered as individual sub-devices in Home Assistant, making the device page much cleaner.
- **Server-ID Prefix for Sub-Devices:** All sub-device names are prefixed with the server ID to ensure consistent and predictable sorting across multiple servers.
- **Entity-ID Migration:** A `Fix Entity IDs` button and a HA Repair issue detect and auto-correct duplicated server-ID prefixes in entity IDs left behind by older versions.
- **Orphaned Statistics Cleanup:** A `Clean Up Statistics` button and a HA Repair issue detect and remove long-term statistics entries that no longer have a matching entity (e.g. after a rename or removal).
- **CI / Quality Gate:** Added GitHub Actions workflows for `hassfest`, `HACS`, Bandit, CodeQL, and SonarCloud. Quality Gate must pass before merging.
- **Dynamic README Badges:** All shield badges now use shields.io dynamic sources (release, downloads, commit activity, CI status).

### 🛠️ Core & Stability Improvements
- SonarCloud code-quality findings resolved; false-positive `S7503` and `S7637` hotspots marked appropriately.
- Orphaned-statistics detection extended to cover legacy naming pattern (`sensor.comexio_server_{id}_...`).
- `async_clear_statistics` correctly awaited in both repair flow and cleanup button.

---

## [0.7.1] — 2026-05-14

### ✨ New Features
- **Custom Naming Schemas:** Define your own naming patterns for IOs and Markers in the options menu (e.g. `{ExtName} {IoId} {IoTitle}`). Uses `SafeDict` so unknown placeholders are left unchanged instead of causing a crash.
- **Core-Compliant Entity IDs:** Server alias removed from the default naming schema to leverage HA's native device-name prefixing (`has_entity_name = True`), preventing duplicate server names in `entity_id`.
- **Stable Unique IDs:** Standardised unique-ID generation across all platforms (e.g. `comexio_iosrv1_ud1_q4`) for long-term database stability.

---

## [0.7.0] — 2026-05-12

### 🐛 Bug Fixes
- **Web-IO Device Creation:** Complete overhaul of the API payload for creating Web-IO devices to strictly match Comexio requirements. Fixed missing identifiers and authentication bugs.
- **Authentication Flag:** `form_login` now correctly set to `2` ("Never") to prevent Comexio from blocking webhook execution.
- **Sync Error Handling:** Dedicated `sync_error` state; the UI button and sync sensor now reliably display an error state if Delta-Sync or upload fails.

---

## [0.6.4] — 2026-05-07

### ✨ New Features
- **Sync Status Sensor:** New `Web-IO Sync Status` sensor shows current sync mode, progress (%), and active step — visible on the device page and dashboards.
- **Diagnostic Grouping:** System-level entities (sync buttons, status sensor) grouped under the `Diagnostic` section on the HA device page.

### 🛠️ Core & Stability Improvements
- All platforms now strictly adhere to `has_entity_name = True` for clean, predictable `entity_id` generation.
- Backend UI pop-ups standardised to English to bypass HA Core's global localisation limitations.

### 🐛 Bug Fixes
- Fixed a string termination syntax error in `sensor.py`.

---

## [0.6.3] — 2026-05-06

### ✨ New Features
- **Smart Auto-Discovery:** During setup, the integration scans for known Comexio DNS hostnames (`comexio`, `comexio.local`, `comexio.fritz.box`, etc.) and pre-fills the IP address if found.
- **Dynamic Host / IP Updates:** Change the host/IP address via *Settings → Devices & Services → Comexio → Configure* without reinstalling the integration.

### 🐛 Bug Fixes
- Fixed a minor evaluation bug in the `config_flow` initialisation step.
- Extracted hardcoded fallback IPs into a centralised `DEFAULT_HOST` constant.

---

## [0.6.2] — 2026-05-06

### 🛠️ Core & Stability Improvements
- Added comprehensive static type hints across all entity platforms (`sensor`, `binary_sensor`, `switch`, `number`, `button`) for better IDE support and HA Core compliance.

---

## [0.6.1] — 2026-05-05

### 🛠️ Core & Stability Improvements
- Added local brand images (`brand/icon.png`, `brand/logo.png`) inside the integration folder. HA 2025.3+ serves these directly without an external brands proxy.

---

## [0.6.0] — 2026-05-05

### 🎉 Initial Public Release
- First HACS-compatible release. Restructured into `custom_components/comexio/` with `hacs.json`.
- Removed hardcoded default credentials from `config_flow.py`.
- Enforced Unix (LF) line endings for native Linux/HA compatibility.
- Added bilingual README (English & German) with step-by-step installation guide.

[Unreleased]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.50.0...HEAD
[0.50.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.43.0...v0.50.0
[0.50.0-rc3]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.50.0-rc2...v0.50.0-rc3
[0.50.0-rc2]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.50.0-rc1...v0.50.0-rc2
[0.50.0-rc1]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.43.0...v0.50.0-rc1
[0.43.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.42.0...v0.43.0
[0.42.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.41.0...v0.42.0
[0.41.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.40.0...v0.41.0
[0.40.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.32.0...v0.40.0
[0.32.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.31.0...v0.32.0
[0.31.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.30.0...v0.31.0
[0.30.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.10.0...v0.30.0
[0.10.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.9.5...v0.10.0
[0.9.5]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.9.4...v0.9.5
[0.9.4]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.9.3...v0.9.4
[0.9.3]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.9.2...v0.9.3
[0.9.2]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.9.1...v0.9.2
[0.9.1]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.8.1...v0.9.0
[0.8.1]: https://github.com/kayl-codes/homeassistant-comexio/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/0.7.5...v0.8.0
[0.7.5]: https://github.com/kayl-codes/homeassistant-comexio/compare/0.7.1...0.7.5
[0.7.1]: https://github.com/kayl-codes/homeassistant-comexio/compare/0.7.0...0.7.1
[0.7.0]: https://github.com/kayl-codes/homeassistant-comexio/compare/0.6.4...0.7.0
[0.6.4]: https://github.com/kayl-codes/homeassistant-comexio/compare/0.6.3...0.6.4
[0.6.3]: https://github.com/kayl-codes/homeassistant-comexio/compare/0.6.2...0.6.3
[0.6.2]: https://github.com/kayl-codes/homeassistant-comexio/compare/0.6.1...0.6.2
[0.6.1]: https://github.com/kayl-codes/homeassistant-comexio/compare/0.6.0...0.6.1
[0.6.0]: https://github.com/kayl-codes/homeassistant-comexio/releases/tag/0.6.0
