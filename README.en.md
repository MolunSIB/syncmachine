# SyncMachine

[Русская версия](README.md)

A universal folder synchronizer for multiple computers. Files are transferred by
**Syncthing**, while the application manages folders, peers, trust and
extensions. Minecraft is the first plugin, not part of the core.

> Status: **version 0.1.11** — the Windows `.exe` is ready; the Linux build is
> not published in this release, but the build tools are preserved. Notifications
> live on a dedicated page and their count is shown next to the section name:
> messages no longer cover the settings and stay until cleared. The built-in
> translations are copied to the data directory, where they can be edited
> without rebuilding, and a new language is added as a single file with its own
> name in the `name` field. An unneeded peer
> can be removed together with its Syncthing device. Table columns fit their
> content and can be resized manually. A selected folder gets a single tabbed
> area with “Checks”, “Action”, “Results”, “Version list”, “Peers” and “Plugins”;
> the Peers tab shows exchange speed and transferred-file counters, and versions
> open in the full history. The Sync
> page shows speed, progress and current files, and synchronization can be paused
> globally or per folder; the open page refreshes itself at least every two
> seconds. The Peers page accepts incoming device and folder
> invitations, shows which peer added you and lets you answer with trust right
> away. The folder dialog shows exactly whom access is granted to, and peer
> nicknames also appear in Sync panel tooltips, while the log adds folder names
> and peer names next to their IDs. The data
> directory can be chosen in settings or switched to portable mode next to the
> program; missing files and managed Syncthing are restored automatically at
> startup. On launch the application waits for Syncthing to become ready and
> shows its state; start and stop buttons sit next to the status, and the process
> started by the application is stopped on exit. The window can be closed to the
> tray: settings choose between quitting, hiding to the tray, or asking every
> time. Folders have local “two-way”, “send only” and “receive only” modes, file
> versioning, version history with restore, and conflict copy resolution
> provided by Syncthing.

## Contents

- [Getting started](#getting-started)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Layout](#layout)
- [Roadmap](#roadmap)
- [How Syncthing works](#how-syncthing-works)
- [Roles](#roles)
- [Porthole](#porthole)
- [Interface languages](#interface-languages)
- [Custom plugins](#custom-plugins)
- [Architecture decisions](#architecture-decisions)
- [Windows build](#windows-build)
- [Linux build](#linux-build)

## Getting started

The usual first-run flow, from installation to the first file exchange.
The screenshots use demo data.

### 1. Launch the app

Download `SyncMachine-<version>-win-x64.exe` from Releases and run it. The
first-run wizard asks you to choose:

1. the application data directory;
2. the plugins directory;
3. how Syncthing is installed — a bundled copy, an existing `syncthing.exe`,
   or a download from GitHub.

After the wizard the app starts Syncthing and connects to it by itself. If
Syncthing is not installed yet, choose the bundled copy or the download — you
do not need to look for files manually.

### 2. Install a plugin if needed

Plugins are not included in the exe. For Minecraft, download
`SyncMachine-Minecraft-plugin-1.0.0.zip` from the same release and install it
on the Plugins page with “Install from ZIP…”. After the package is checked,
activate the plugin. Skip this step if you do not need plugins.

### 3. Add a folder

Open “Folders” and click “Add folder”. Specify:

- the name and local path;
- the peers to synchronize it with;
- plugins and their settings if the folder belongs to a game;
- the mode: “two-way”, “send only” or “receive only”.

The sync summary appears right away: it explains the current state in plain
language, shows how much data remains and how many peers are online. The
button on the right suggests the next step.

![Folders page with the sync summary](docs/screenshots/folders.png)

### 4. Connect a second computer

On the Peers page click “Invite” and pass the generated code to the other
computer. There, open Peers → “Add by code”, paste the code and confirm trust.
The peer then appears in the table, and the “Network” column shows whether it
is connected.

![Peers page with trust management](docs/screenshots/peers.png)

If the other computer sends a request first, it appears with the status
“Waiting for a decision” and shows the peer name and login if you already added
it by code. “Trust” adds the device to Syncthing and grants trust immediately.
“Reject” declines the request, while “Revoke trust” removes already granted
trust and returns the peer to pending. Button tooltips explain the difference.

### 5. Watch the exchange

You do not have to refresh manually: the app polls Syncthing by itself. The
summary on the Folders page shows one of these states:

- “Checking the state” — the first data request is in progress;
- “Synchronization in progress” — files are being transferred, the remaining
  size is shown;
- “Everything is synchronized” — there are no changes;
- “Waiting for the network” — no trusted peer is connected;
- “There are synchronization errors” — see the log for details;
- “Syncthing is unavailable” — make sure Syncthing is running.

Notifications about the start and finish of an exchange can be disabled in
settings.

### 6. Settings in one place

All settings open from the “Settings” button on the left and appear in the
right drawer; pressing the button again closes it. There you can change the
language, theme, `_syncmeta` directory, data directory, portable mode,
Syncthing parameters, plugins and notifications. When changing the data
directory you can copy the current data, and the new path takes effect after a
restart. In portable mode data lives in the `SyncMachineData` folder next to
the program and paths are stored relative, so the folder can move between
computers.

![Settings drawer](docs/screenshots/settings.png)

## Requirements

- Python 3.11–3.13 to run from source: PySide6 is pinned below 6.9
- Windows 10/11 x64 is the primary platform; Linux x86_64/arm64 is secondary
- Syncthing is optional at install time: the wizard can use a bundled copy, an
  existing executable, or download the latest release from GitHub

## Quick start

```powershell
python -m pip install -r requirements.txt
python main.py
python -m pytest -q
python -m ruff check .
```

To skip the wizard, set `SYNCMACHINE_HOME`: the application will keep its data
in that directory (portable mode and tests).

## Layout

```
main.py          entry point
core/            core: identity, peers, config, Syncthing, plugins, metadata
locales/         UI messages: ru.json and en.json
plugins/         extensions; plugins/minecraft is the required example
assets/          application icon
licenses/        license texts and third-party notices
packaging/       .desktop file and Linux install script
tools/           exe, tar.gz and Arch environment builds, Syncthing download,
                 plugin zip signing
ui/              PySide6 user interface
tests/           pytest; tests/fakes contain a fake Syncthing API and package factory
SyncMachine.spec PyInstaller: a single file with bundled Syncthing
vendor/          Syncthing is downloaded before a build and is not in git
```

## Roadmap

| Step | Content | Status |
| --- | --- | --- |
| 1 | Project skeleton, dependencies, smoke test | done |
| 2 | `core/identity.py`, `paths`, `security`, `logging` + tests | done |
| 3 | `core/peer_store.py`, `core/jsonio.py` + tests | done |
| 4 | `core/config.py` + tests | done |
| 5 | `core/manifest.py` + tests | done |
| 6 | `core/sync_engine.py` + tests | done |
| 6a | Message localization (`ru`/`en`) | done |
| 7 | `core/plugin_base.py`, `core/plugin_registry.py` + tests | done |
| 7a | Locale discovery, English fallback, UI keys | done |
| 8 | `core/checks.py` + tests | done |
| 9 | `core/sync_meta.py` + tests | done |
| 10 | `plugins/minecraft/` + tests | done |
| 11 | Settings and peer dialogs, notifications + tests | done |
| 12 | Folder dialog with plugin fields + tests | done |
| 13 | Main window + tests | done |
| 14 | `main.py` and wiring the layers + tests | done |
| 14a-1 | Side navigation, themes, slide-out settings, QOL + tests | done |
| 14a-2 | Plugin manager: enable, disable, install from zip | done |
| 14b | Windows `.exe`, first-run wizard, Syncthing management | done |
| 14c | Linux build | done |
| 15 | README: Syncthing, Porthole, roles, custom plugins | done |
| 16 | Local folder modes (`0.1.1`) | done |
| 17 | File versioning (`0.1.2`) | done |
| 18 | Conflict copy resolution (`0.1.3`) | done |
| 19 | Version history and restore (`0.1.4`) | done |
| 20 | Syncthing 2.x compatibility (`0.1.5`) | done |
| 21 | Sync overview, peer management on the Peers page, single settings entry (`0.1.6`) | done |
| 22 | Compact notifications, stable tables, pause and sync details, incoming invitations (`0.1.7`) | done |
| 23 | Data directory and portable mode, file and Syncthing recovery, peer names in the log, trust reply to requests (`0.1.8`) | done |
| 24 | Peer names in the folder dialog, Syncthing startup wait and controls, tray, sync auto-refresh (`0.1.9`) | done |
| 25 | Peer removal, notifications page with a counter, resizable columns, selected-folder tabs (`0.1.10`) | done |
| 26 | Editable language files in the data directory, a language name in its own file, automatic catalog discovery (`0.1.11`) | done |

## How Syncthing works

SyncMachine does not transfer files itself. The transport is **Syncthing**, and
the application manages its configuration, processes and folder metadata.

### Startup and configuration

The first run shows a wizard that chooses the data directory, the plugins
directory and how Syncthing is installed:

- the bundled copy from the distribution;
- an existing `syncthing.exe`;
- a GitHub release download verified by SHA-256 against the signed
  `sha256sum.txt.asc`.

The Syncthing version is pinned in `tools/fetch_syncthing.py` (2.1.7), so builds
are reproducible. The configuration is created with
`syncthing generate --home=<directory>`; the GUI address and API key are read
from `config.xml`. The process runs with `--no-browser` and stops together with
the application. All communication goes through the local REST API, so there is
no need to open the Syncthing web UI manually.

### Devices and invitations

Every node has its own device ID. Pairing starts with an `SM1.…` invite code that
contains the device ID, login, public key and computer name. The login is derived
as `SHA-256(public_key)[:16]`, so the code cannot be forged without the private
key. A peer is added to Syncthing only after explicit trust; pending and rejected
devices are visible in the UI but do not take part in synchronization.

### Folders and metadata

A logical folder is identified by a `folder_id` (UUID), not by a path: the path
is local to each machine and is never synchronized. Every logical folder becomes
a separate Syncthing folder shared with all trusted peers.

The service folder `_syncmeta` lives in the data directory and has the
`sendreceive` type. It stores one file per peer:

```
_syncmeta/peers/<login>/folders/<folder_id>.json
```

The file contains the version, `folder_id`, owner login, timestamp and plugin
sections. Local paths (`java_path`, `porthole_path` and similar) never go there.
Different metadata versions do not create `sync-conflict` copies: differences
are shown in the UI and resolved explicitly.

### Folder modes

The mode is chosen for each folder on each device separately and never goes into
`_syncmeta`: it describes the direction of exchange, not the content.

- **Two-way** (`sendreceive`) — ordinary synchronization in both directions.
- **Send only** (`sendonly`) — useful for the main computer: local changes go to
  other devices, but their edits are not accepted. The “Send local changes”
  action publishes what has accumulated.
- **Receive only** (`receiveonly`) — suitable for a backup: local edits do not go
  to other devices, and “Revert local changes” restores the version from them.

Pending changes are visible in the folder status. The `_syncmeta` service folder
always stays two-way, otherwise metadata would stop converging between peers.

### File versioning

Each folder can enable Syncthing's built-in versioning. It keeps previous versions
of changed files on this device and is not shared through `_syncmeta`: every peer
has its own policy. Versioning is disabled by default.

- **Off** (`none`) — previous versions are not kept.
- **Trashcan** (`trashcan`) — replaced and deleted files go to `.stversions` and
  are cleaned up on schedule.
- **Simple copies** (`simple`) — keeps a configured number of recent versions of
  each file.
- **Staggered** (`staggered`) — keeps versions for a configured number of days
  and gradually thins them out.

The folder settings control the version count, retention period and cleanup
interval. The `_syncmeta` service folder always runs without versioning, and the
`.stversions` directory is excluded from the plugin manifest and is not treated
as world content.

### Version history

The “History” button searches saved versions in all folders, while the
context-menu action checks only the selected folder. The dialog groups versions
by original file and shows the time, size, version file name and type. It
supports both `~YYYYMMDD-HHMMSS` tags used by the simple and staggered policies
and untagged trash-can files.

Restoring replaces the current file with the selected version while keeping the
previous contents as a new version, so the rollback can itself be rolled back.
If the current file is missing, it is created. A single version can be deleted
to free space. The scan and file operations run in the background; the history
is stored on this device only and is not synchronized with peers.

### Conflict copies

When the same file changes on several devices, Syncthing creates a copy named
`name.sync-conflict-…` next to the current file. The “Conflicts” button searches
all folders, while the context-menu action checks only the selected folder. For
each copy the dialog shows the folder, current file, copy name, size and
modification time; the directory can be opened in the file manager.

Resolution is explicit:

- **Keep current** — deletes the conflict copy;
- **Take copy** — replaces the current file with the copy; if the current file
  is missing, the copy becomes the main file.

The `.stversions` and `.stfolder` service directories are skipped, and both the
scan and file operations run in the background.

## Roles

### Minecraft folder roles

The Minecraft plugin has two roles:

- **host** — the machine runs the server. Only it can start, stop and restart
  the server, and the Java, files, `server.properties` and port checks are
  actually performed.
- **receiver** — the machine only receives the world. Server actions are
  unavailable and host checks are skipped.

The role is stored in the folder settings and shared with other peers through
`_syncmeta`. Local paths and machine-specific settings stay local.

A user folder gets its Syncthing type from its local mode (`sendreceive`,
`sendonly` or `receiveonly`), while `_syncmeta` always stays `sendreceive`. The
`host`/`receiver` restriction is enforced by the plugin, not by the Syncthing
folder type.

### Peer statuses

- **pending** — the peer is known but trust has not been granted yet;
- **trusted** — the peer may join folders and receive metadata;
- **rejected** — the peer is rejected and unused.

Changing the key or reinstalling produces a new login and a new peer: trust is
never transferred automatically by computer name.

## Porthole

Porthole is an external utility that exposes a Minecraft server to the internet.
SyncMachine does not include, download or synchronize it. The folder settings
can point to the local executable (`porthole_path`); the path stays local to each
machine and never goes into `_syncmeta`.

The application is responsible for world files and starting the server, while
port forwarding is configured separately. Leave the field empty if Porthole is
not needed.

## Interface languages

The built-in catalogs (`locales/ru.json` and `locales/en.json`) are embedded
in the build. At startup the application copies them to the data directory:
`<data directory>/locales`, or `SyncMachineData/locales` in portable mode.
The settings window has an “Open folder” button for these files, so they can
be edited without GitHub or rebuilding.

File format:

```json
{
  "locale": "de",
  "name": "Deutsch",
  "messages": {
    "ui.common.ok": "OK"
  }
}
```

`name` is the language name shown to users. `locale` is the language code and
must match the file name. To add a language, copy `en.json` to a file with the
desired code (for example, `de.json`), translate `messages` and put your own
name into `name`. After a restart the language appears in settings and in the
first-run wizard.

A user catalog is layered over the built-in one: edits survive application
updates, while keys that are not translated yet fall back to the built-in
catalog and then to English. There is no hard-coded language list in the
translations: the application discovers every catalog file in the directory.

## Custom plugins

The core knows nothing about specific games. Everything game-specific lives in
`plugins/<id>/`, and Minecraft in `plugins/minecraft` is a working example.

### Directory and loading

```
plugins/<plugin_id>/
    plugin.py      entry point
    ...            plugin modules and resources
```

The loader skips directories whose names start with `.` or `_`. `plugin.py` must
provide either a `PLUGIN` object or a `create_plugin()` function that returns a
`FolderPlugin` instance. The module is loaded as a package, so internal imports
use `from .checks import ...`.

The plugin directory is selected in this order:

1. the `SYNCMACHINE_PLUGINS` environment variable;
2. `plugins/` next to the executable of a built application;
3. the bundled `plugins/` next to the package.

Disabled plugins live in `plugins/_disabled`, verified packages in
`plugins/_quarantine`, and backups of previous versions in `plugins/_backup`.

### Minimal plugin

```python
from collections.abc import Sequence

from core.i18n import tr
from core.plugin_base import FieldKind, FieldSpec, FolderPlugin


class MyGamePlugin(FolderPlugin):
    plugin_id = "my_game"
    title = "My Game"

    def folder_schema(self) -> Sequence[FieldSpec]:
        return (
            FieldSpec(
                "save_dir",
                tr("plugin.my_game.field.save_dir.title"),
                kind=FieldKind.PATH,
                hint=tr("plugin.my_game.field.save_dir.hint"),
            ),
        )


PLUGIN = MyGamePlugin()
```

The plugin ID matches `^[a-z][a-z0-9_]{1,31}$`; field, check and action keys
match `^[a-z][a-z0-9_]{0,31}$`. Importing the module must stay quick: it happens
during application startup.

### What a plugin can do

| Method | Purpose |
| --- | --- |
| `folder_schema()` | required: settings fields shown in the folder dialog |
| `default_excludes()` | glob patterns excluded from the manifest (`logs/*`, `session.lock`) |
| `register_checks()` | pre-action checks; return `CheckResult(ok, message)` |
| `register_actions()` | action buttons; return journal text or `None` |
| `validate_settings()` | extra validation after type checking |
| `serialize_meta()` / `deserialize_meta()` | what goes into `_syncmeta` and how it is validated |
| `on_folder_added()` / `on_folder_removed()` | react to configuration changes |

`PluginContext` provides `folder_id`, `folder_path`, `folder_settings` and
`app_settings`. All checks run in sequence, and an exception inside a check is
treated as a failed check rather than an application crash. Actions that require
successful checks call `require_checks()`.

Local paths and machine-specific settings must not go into `serialize_meta()`,
otherwise they would be sent to other peers and be wrong there.

### Localization

All plugin strings shown to users go through `core.i18n.tr`, and the keys are
added to `locales/ru.json` and `locales/en.json`. If a plugin ships its own
catalog, it may select the language with `get_locale()` and return an already
translated string — the UI accepts plain strings.

### Packaging and installation

```powershell
python tools/pack_plugin.py plugins/my_game --version 1.0.0
```

`pack_plugin.py` builds a zip with `plugin.json`: the package schema, API
version, entry point and SHA-256 of every file. The Ed25519 signature is created
with `%USERPROFILE%\.syncmachine\plugin_signing.key`; `--unsigned` produces an
unsigned package for local development.

Installation happens in “Plugins” → “Install from ZIP”. The package is verified,
unpacked into quarantine and activated only manually. An unsigned package
requires explicit confirmation, and the publisher is remembered by key
fingerprint (TOFU). The previous version is kept in `_backup` during an update.

## Architecture decisions

1. **Self-certifying login.** `login = SHA-256(public_key)[:16]`. Any peer can
   verify that the login matches the key, so identity spoofing is impossible.
   The MAC address is not used at all: it is not needed to derive the login, and
   reading it would leak hardware details.
2. **One metadata file per peer.** `_syncmeta/peers/<login>/folders/<folder_id>.json`.
   Syncthing does not create `sync-conflict` copies; version differences are
   resolved in the UI. The file contains the version, `folder_id`, owner login,
   timestamp and plugin sections; the local folder path is not synchronized.
3. **A logical folder is a `folder_id` (UUID), not a path.** The path is local to
   each machine and is not synchronized.
4. **Pairing via an invite code** (`device_id` + `login` + `public_key` +
   `hostname`). Syncthing does not transfer arbitrary metadata, so peers are
   introduced through an explicit code exchange.
5. **Plugins are signed zip packages** with `plugin.json` (version,
   `api_version`, file hashes). Acceptance: signature and trust verification →
   quarantine → manual activation.
6. **The folder manifest** is built with excludes supplied by the plugin
   (`session.lock`, `logs/`, `crash-reports/` for Minecraft) and cached by
   `(size, mtime)`; hashing happens only while the server is stopped.
7. **Plugin roles and folder mode.** Minecraft distinguishes `host` (manages the
   server) and `receiver` (only receives the world). A user folder gets its
   Syncthing type from its local mode (`sendreceive`, `sendonly` or
   `receiveonly`), while `_syncmeta` always stays `sendreceive`. The mode is not
   synchronized, and the role restrictions are enforced by the plugin.
8. **Data isolation.** `SYNCMACHINE_HOME` overrides the data directory and is used
   by tests.
9. **Changing the key means a new peer.** The login is derived from the key, so a
   reinstall produces a new login. The application shows the computer name so the
   user can recognize the machine, but trust and access are granted again:
   trust is never transferred automatically by hostname because it is too easy to
   spoof.
10. **Localization.** User-facing messages are not stored in code: the code refers
    to keys and the texts live in `locales/<lang>.json`. At startup the built-in
    catalogs are copied to `<data>/locales`; that directory can be edited, and
    its messages are layered over the built-in ones. Each language stores its
    display name in its own `name` field, so the language list is discovered
    automatically from the files. Missing keys fall back to English. The language
    is set through `SYNCMACHINE_LANG` (default `ru`), and UI keys start with `ui.`.
11. **Checks before actions.** A plugin declares checks; the core runs all of them
    in sequence without stopping at the first failure so the UI can show the full
    picture. An exception inside a check counts as a failure, not an application
    crash; `require_checks` blocks an action on any failure.
12. **The Minecraft port is read from the server folder.** The plugin takes
    `server-port` from `server.properties`, which the server itself creates; the
    `port` setting is only a fallback while the file does not exist. Local paths
    (`java_path`, `porthole_path`) are not synchronized.
13. **The server may start through a script.** When `start_script` is set
    (`.bat`, `.cmd` or `.sh`), the plugin runs it instead of `java -jar`; the
    script must be inside the server folder. Stopping sends `stop` to stdin, and
    a hung process is terminated together with its children.
14. **Plugins are found after packaging too.** `SYNCMACHINE_PLUGINS` sets the
    directory explicitly; a built application first looks for `plugins/` next to
    the executable (so they can be updated without rebuilding) and otherwise uses
    the bundled copy.
15. **Long operations stay off the main thread.** Syncthing checks, device ID
    retrieval and peer store writes go through `QThreadPool`; the result or error
    comes back through a signal. Core errors are already localized, and unexpected
    exceptions are shown as a separate message.
16. **The invite code is self-contained.** `SM1.` + base64url(JSON) contains the
    device ID, login, public key and computer name. When parsing, the login is
    verified against the key, so identity cannot be replaced inside the code.
17. **The UI language is stored in the config.** The `locale` field is optional;
    `SYNCMACHINE_LANG` still overrides the language at startup. The selection is
    applied immediately: the main window is rebuilt from the same data, keeping
    the selected folder, filters and tabs.
18. **Folder fields are built from the plugin schema.** The dialog reads the
    selected plugin's `folder_schema()` and creates `TEXT`, `PATH`, `INTEGER` and
    `BOOLEAN` fields with hints and defaults. Settings of a disabled plugin do not
    get into a folder, and entered values are preserved when it is enabled again.
19. **Only trusted peers can be selected.** Pending and rejected peers are shown
    with their status but cannot be selected: trust is granted separately in the
    peer dialog.
20. **A folder is applied by a service, not by the window.**
    `core/folder_service.py` registers devices, creates the Syncthing folder,
    serializes plugin settings and writes
    `_syncmeta/peers/<login>/folders/<folder_id>.json`. The caller saves the
    configuration, so the order of steps is visible in one place.
21. **The `_syncmeta` service folder is created explicitly.** It is connected in
    Syncthing with all trusted peers and the `sendreceive` type; peers without a
    device ID are skipped so one bad record cannot break metadata publishing.
22. **The main window never blocks.** Syncthing status is refreshed by a timer and
    by a button; saving and removing folders, checks and plugin actions run in
    `QThreadPool`. The log is subscribed to standard `logging` through a signal
    and keeps the last 500 lines.
23. **The entry point assembles the layers in order.** `build_app()` creates the
    data directory, configures logging, reads or creates the config and identity,
    loads peers and plugins, and then builds the main window. Plugin loading errors
    are shown as notifications and do not stop the application.
24. **The language is chosen at startup and can change live.** `SYNCMACHINE_LANG`
    takes precedence over `locale` from the config; an unknown code is replaced
    with the default language and written to the log. Changing the language in
    settings rebuilds the interface without restarting the application.
25. **The configuration is reconciled at startup.** After the window is shown,
    devices and folders are restored in Syncthing in the background and missing
    metadata is published. Matching files are not overwritten, corrupted ones are
    replaced, and one folder's error does not stop the others.
26. **Appearance is separated from widgets.** Palettes and QSS are built in
    `ui/theme.py`; system, light, dark, OLED, sand, olive and high-contrast themes
    are available, along with a custom accent and a color-blind mode. The theme,
    accent, window geometry and last section are stored in the config.
27. **Settings are one form with two presentations.** `ui/settings_form.py` is used
    both in a separate window and in the right slide-out panel. The main window has
    side navigation, search, folder filtering and sorting, a context menu,
    keyboard shortcuts, a Syncthing indicator, log filtering and notifications
    with error text copying.
28. **A plugin package is verified before code is loaded.** `plugin.json` contains
    the format and API version, the entry point and the SHA-256 of every file; an
    optional Ed25519 signature confirms the publisher. The archive is unpacked
    manually: `..`, absolute paths, symbolic links, duplicates and size-limit
    violations are rejected. A verified package goes to `plugins/_quarantine` and
    is activated only by an explicit user action; the previous version is kept in
    `_backup`. Publisher trust is remembered by key fingerprint (TOFU), and
    unsigned packages are allowed by a separate setting after confirmation.
    `tools/pack_plugin.py` creates the key and signs the archive in one command.
29. **Directories are chosen on first run.** The
    `%APPDATA%\SyncMachine\bootstrap.json` pointer stores the data, plugins and
    Syncthing directories. Data contains the config, identity, logs and
    `_syncmeta`; plugins and Syncthing are kept separately. The pointer is not
    synchronized. `SYNCMACHINE_HOME` enables portable mode and skips the wizard.
30. **Syncthing is managed by the application.** On first run the wizard copies
    the bundled copy, uses the selected executable or downloads a release from
    GitHub. The download is verified by SHA-256 from the signed
    `sha256sum.txt.asc`. The configuration is created with `syncthing generate`
    in a separate directory, the GUI address and API key are read from
    `config.xml`, and the process runs with `--no-browser` and stops with the
    application.
31. **Releases are reproducible.** The Syncthing version is pinned in
    `tools/fetch_syncthing.py` (2.1.7), the application is built by PyInstaller
    from `SyncMachine.spec`, and the Minecraft plugin is packaged as a separate
    signed zip. `tools/build_release.py` prepares the application for the current
    platform, the plugin, licenses and `SHA256SUMS.txt`.

## Windows build

```powershell
python tools/make_icon.py
python tools/fetch_syncthing.py
python tools/build_windows.py
python tools/build_release.py --skip-build
```

`build_windows.py` produces `dist/SyncMachine-<version>-win-x64.exe`; Syncthing is
downloaded automatically when needed. `build_release.py` adds the signed
`SyncMachine-Minecraft-plugin-1.0.0.zip`, license texts and `SHA256SUMS.txt`. The
default plugin signing key is stored in
`%USERPROFILE%\.syncmachine\plugin_signing.key`; keep it between releases,
otherwise the publisher will look new to users.

The first launch of the exe shows the wizard: language, directories and the
Syncthing source. The bundled option works without internet, the external option
copies only the selected file, and the GitHub download verifies the checksum.
Plugins are not embedded in the exe and are installed separately through the
plugin manager.

## Linux build

```bash
python -m pip install -e ".[dev,build]"
python tools/fetch_syncthing.py
python tools/build_linux.py
python tools/build_release.py --skip-build
```

`build_linux.py` builds a one-file application and packages it as
`dist/SyncMachine-<version>-linux-<arch>.tar.gz` together with
`SyncMachine.desktop`, `install.sh`, the icon and license texts. The architecture
is detected automatically: `x64` for x86_64 and `arm64` for aarch64. Syncthing is
downloaded for the current platform and verified against the signed checksum
list. PyInstaller is part of the `build` dependency group.

### Building on Arch Linux

Arch Linux ships a Python newer than 3.13 (3.14 at the time of writing), while
PySide6 below 6.9 only supports 3.9–3.13, so the application cannot be built with
the system interpreter. The helper script creates a separate environment on a
supported Python, using `uv` from the official Arch repositories:

```bash
bash tools/build_arch.sh --install-deps   # first run: packages, Python 3.13
bash tools/build_arch.sh                  # regular build
```

`--install-deps` installs `base-devel`, `python`, `uv` and the Qt libraries
(`libxkbcommon`, `libxcb`, `xcb-util-*`, `mesa`, `fontconfig`) through `pacman`.
The script creates the `.venv-arch` environment, installs the dependencies from
`pyproject.toml` together with PyInstaller and runs `tools/build_linux.py`. The
artifact appears in `dist/`; the script prints its size and SHA-256.

The build links against the Arch glibc, so the archive targets Arch and other
recent distributions first. Verify the archive:

```bash
sha256sum dist/SyncMachine-*-linux-*.tar.gz
```

Unpack and install without root:

```bash
tar -xzf SyncMachine-0.1.3-linux-x64.tar.gz
cd SyncMachine-0.1.3-linux-x64
./install.sh
```

The script copies the application and `.desktop` file into `~/.local` (the
directory can be changed with `PREFIX`). Removal is handled by
`~/.local/share/syncmachine/uninstall.sh`. The build is also checked in GitHub
Actions on `ubuntu-latest`; the workflow runs tests, `ruff`, `mypy` and publishes
the Linux artifact. The Arch path is additionally built in an
`archlinux:latest` container on every push to `main`.
