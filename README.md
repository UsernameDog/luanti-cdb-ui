# Luanti ContentDB Manager (`luanti-cdb-ui`)

Lightweight, zero-dependency Python web UI for searching and installing [ContentDB](https://content.luanti.org/) mods on a self-hosted **Luanti** (formerly Minetest) server — designed as a companion to [`luanti-golang/mtui`](https://github.com/luanti-golang/mtui) after ContentDB support was removed from `mtui`.

## Features
- **Search ContentDB** directly from the browser (with optional filter for **VoxeLibre / `mineclone2`** compatibility).
- **Direct install** by `author/name` or full `content.luanti.org` package URL.
- **Automatic dependency resolution** via ContentDB `/dependencies/` API:
  - Skips built-in game mods (e.g., `mineclone2/mods`).
  - Skips `game` packages (e.g., `asuna`) and prefers exact mod name matches.
  - Warns when a mod requires missing core mods from another game (e.g., `default` from Minetest Game).
- **Automatic `world.mt` management** (enables `load_mod_<name> = true` for mods and modpacks, removes on uninstall).
- **UID/GID `30000:30000` ownership handling** for official Luanti Docker containers.
- **Server status, logs & one-click restart** for `luanti_server`.

## Quick Start (systemd)

```bash
mkdir -p /opt/luanti/cdb-ui
cp app.py /opt/luanti/cdb-ui/app.py
```

Create `/etc/systemd/system/luanti-cdb-ui.service`:

```ini
[Unit]
Description=Luanti ContentDB Mod Manager UI
After=network.target docker.service

[Service]
ExecStart=/usr/bin/python3 /opt/luanti/cdb-ui/app.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
systemctl daemon-reload
systemctl enable --now luanti-cdb-ui
```

Open `http://<server-ip>:8081`.

## Configuration (Environment Variables)

| Variable | Default | Description |
|---|---|---|
| `PORT` | `8081` | HTTP port to listen on |
| `LUANTI_MODS_DIR` | `/opt/luanti/mods` | Directory where mods are extracted |
| `LUANTI_WORLD_DIR` | `/opt/luanti/data/.minetest/worlds/world` | World directory containing `world.mt` |
| `LUANTI_GAME_MODS_DIR` | `/opt/luanti/games/mineclone2/mods` | Built-in game mods directory (skipped in dependency resolution) |
| `LUANTI_CONTAINER_NAME` | `luanti_server` | Docker container name for status/logs/restart |

## License
MIT
