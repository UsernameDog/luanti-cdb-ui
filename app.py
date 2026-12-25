import html
import io
import json
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODS_DIR = os.environ.get("LUANTI_MODS_DIR", "/opt/luanti/mods")
WORLD_DIR = os.environ.get("LUANTI_WORLD_DIR", "/opt/luanti/data/.minetest/worlds/world")
WORLD_MT = os.path.join(WORLD_DIR, "world.mt")
WORLDMODS_DIR = os.path.join(WORLD_DIR, "worldmods")
GAME_MODS_DIR = os.environ.get("LUANTI_GAME_MODS_DIR", "/opt/luanti/games/mineclone2/mods")
CONTAINER_NAME = os.environ.get("LUANTI_CONTAINER_NAME", "luanti_server")
PORT = int(os.environ.get("PORT", "8081"))
CDB_API = "https://content.luanti.org/api"
UA = "Luanti-CDB-UI/1.0"


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def get_builtin_mods():
    mods = set()
    if os.path.isdir(GAME_MODS_DIR):
        for root, dirs, files in os.walk(GAME_MODS_DIR):
            if "mod.conf" in files or "init.lua" in files:
                name = os.path.basename(root)
                if "mod.conf" in files:
                    try:
                        with open(os.path.join(root, "mod.conf"), "r", encoding="utf-8", errors="ignore") as f:
                            for line in f:
                                if line.strip().startswith("name"):
                                    parts = line.split("=", 1)
                                    if len(parts) == 2 and parts[1].strip():
                                        name = parts[1].strip()
                                        break
                    except Exception:
                        pass
                mods.add(name)
    return mods


def parse_world_mt():
    lines = []
    enabled = {}
    if os.path.isfile(WORLD_MT):
        with open(WORLD_MT, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.read().splitlines()
        for line in lines:
            m = re.match(r"^load_mod_([a-zA-Z0-9_]+)\s*=\s*(.+)$", line.strip())
            if m:
                enabled[m.group(1)] = m.group(2).strip().lower() == "true"
    return lines, enabled


def set_world_mt_mods(mod_names, enable=True):
    lines, _ = parse_world_mt()
    keys = {f"load_mod_{n}" for n in mod_names}
    new_lines = [l for l in lines if not any(l.strip().startswith(k + " ") or l.strip().startswith(k + "=") for k in keys)]
    if enable:
        for n in sorted(mod_names):
            new_lines.append(f"load_mod_{n} = true")
    with open(WORLD_MT, "w", encoding="utf-8") as f:
        f.write("\n".join(new_lines) + "\n")
    try:
        shutil.chown(WORLD_MT, user=30000, group=30000)
    except Exception:
        pass


def get_mod_names_in_dir(mod_dir):
    if os.path.isfile(os.path.join(mod_dir, "modpack.conf")) or os.path.isfile(os.path.join(mod_dir, "modpack.txt")):
        names = []
        for entry in os.listdir(mod_dir):
            sub = os.path.join(mod_dir, entry)
            if os.path.isdir(sub) and (os.path.isfile(os.path.join(sub, "mod.conf")) or os.path.isfile(os.path.join(sub, "init.lua"))):
                names.append(entry)
        return names
    return [os.path.basename(mod_dir)]


def chown_tree(path):
    for root, dirs, files in os.walk(path):
        try:
            os.chown(root, 30000, 30000)
        except Exception:
            pass
        for d in dirs:
            try:
                os.chown(os.path.join(root, d), 30000, 30000)
            except Exception:
                pass
        for f in files:
            try:
                os.chown(os.path.join(root, f), 30000, 30000)
            except Exception:
                pass


def install_package(author, name, logs, visited=None):
    if visited is None:
        visited = set()
    pkg_id = f"{author}/{name}"
    if pkg_id in visited:
        return
    visited.add(pkg_id)

    builtin = get_builtin_mods()
    existing = set(os.listdir(MODS_DIR)) if os.path.isdir(MODS_DIR) else set()
    if os.path.isdir(WORLDMODS_DIR):
        existing.update(os.listdir(WORLDMODS_DIR))

    # 1. Check dependencies via ContentDB API
    try:
        deps_data = fetch_json(f"{CDB_API}/packages/{urllib.parse.quote(author)}/{urllib.parse.quote(name)}/dependencies/")
        pkg_deps = deps_data.get(pkg_id, []) if isinstance(deps_data, dict) else []
        for dep in pkg_deps:
            if dep.get("is_optional", False):
                continue
            dep_name = dep.get("name", "")
            if dep_name in builtin or dep_name in existing:
                continue
            choices = dep.get("packages", [])
            if not choices:
                logs.append(f"UWAGA: {pkg_id} wymaga moda '{dep_name}', którego brak w VoxeLibre i brak paczki w ContentDB (może to być mod dla Minetest Game).")
                continue
            # Prefer exact mod name match and type == mod (skip games like asuna)
            chosen = None
            for c in choices:
                if c.endswith("/" + dep_name):
                    try:
                        info = fetch_json(f"{CDB_API}/packages/{c}/")
                        if info.get("type") == "mod":
                            chosen = c
                            break
                    except Exception:
                        pass
            if not chosen:
                for c in choices:
                    try:
                        info = fetch_json(f"{CDB_API}/packages/{c}/")
                        if info.get("type") == "mod":
                            chosen = c
                            break
                    except Exception:
                        pass
            if not chosen:
                logs.append(f"UWAGA: {pkg_id} wymaga '{dep_name}' (brak kompatybilnego moda w ContentDB).")
                continue
            if "/" in chosen:
                c_auth, c_name = chosen.split("/", 1)
                logs.append(f"-> Pobieram zależność dla {pkg_id}: {chosen} ({dep_name})")
                install_package(c_auth, c_name, logs, visited)
    except Exception as e:
        logs.append(f"Ostrzeżenie przy sprawdzaniu zależności dla {pkg_id}: {e}")

    # 2. Download latest release
    releases = fetch_json(f"{CDB_API}/packages/{urllib.parse.quote(author)}/{urllib.parse.quote(name)}/releases/")
    if not releases:
        raise RuntimeError(f"Brak wydań (releases) dla {pkg_id}")
    rel = releases[0]
    zip_url = rel.get("url")
    if not zip_url:
        raise RuntimeError(f"Brak adresu ZIP dla {pkg_id}")
    if zip_url.startswith("/"):
        zip_url = "https://content.luanti.org" + zip_url

    logs.append(f"Pobieram {pkg_id} ({rel.get('title', '')})...")
    data = fetch_bytes(zip_url)

    pkg_info = fetch_json(f"{CDB_API}/packages/{urllib.parse.quote(author)}/{urllib.parse.quote(name)}/")
    if pkg_info.get("type") == "game":
        raise RuntimeError(f"{pkg_id} to cała gra (game), nie mod!")
    mod_name = pkg_info.get("name", name)
    target_dir = os.path.join(MODS_DIR, mod_name)
    if os.path.exists(target_dir):
        shutil.rmtree(target_dir)

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        members = zf.namelist()
        top_dirs = {m.split("/", 1)[0] for m in members if "/" in m}
        strip_prefix = None
        if len(top_dirs) == 1:
            only_top = next(iter(top_dirs))
            if any(m.startswith(only_top + "/") for m in members):
                strip_prefix = only_top + "/"
        os.makedirs(target_dir, exist_ok=True)
        for m in members:
            if m.endswith("/"):
                continue
            rel_path = m[len(strip_prefix):] if (strip_prefix and m.startswith(strip_prefix)) else m
            if not rel_path or ".." in rel_path.split("/"):
                continue
            dest = os.path.join(target_dir, rel_path)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with zf.open(m) as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)

    chown_tree(target_dir)
    submods = get_mod_names_in_dir(target_dir)
    set_world_mt_mods(submods, enable=True)
    logs.append(f"Zainstalowano {pkg_id} -> {target_dir} (włączono w world.mt: {', '.join(submods)})")


def get_server_status():
    try:
        st = subprocess.check_output(["docker", "ps", "-a", "--filter", "name=^/luanti_server$", "--format", "{{.Status}}"], text=True).strip()
        logs = subprocess.check_output(["docker", "logs", "--tail", "20", "luanti_server"], stderr=subprocess.STDOUT, text=True)
        return st or "nieznany", logs
    except Exception as e:
        return f"błąd: {e}", ""


HTML_TMPL = """<!doctype html>
<html lang="pl">
<head>
<meta charset="utf-8">
<title>Luanti ContentDB Manager</title>
<style>
  body { font-family: system-ui, sans-serif; background: #181a1b; color: #e8e6e3; max-width: 1050px; margin: 24px auto; padding: 0 16px; }
  h1, h2 { color: #fff; }
  a { color: #58a6ff; }
  .card { background: #222528; border: 1px solid #33373b; border-radius: 8px; padding: 16px; margin-bottom: 18px; }
  input[type=text] { background: #121416; color: #fff; border: 1px solid #444; border-radius: 6px; padding: 8px 12px; width: 320px; }
  button { background: #238636; color: #fff; border: none; border-radius: 6px; padding: 8px 14px; cursor: pointer; font-weight: 600; }
  button:hover { background: #2ea043; }
  button.danger { background: #da3633; }
  button.danger:hover { background: #f85149; }
  button.blue { background: #1f6feb; }
  button.blue:hover { background: #388bfd; }
  table { width: 100%; border-collapse: collapse; margin-top: 10px; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #33373b; vertical-align: top; }
  pre { background: #111315; padding: 12px; border-radius: 6px; overflow-x: auto; font-size: 12px; max-height: 260px; }
  .msg { background: #1b2838; border-left: 4px solid #58a6ff; padding: 10px 14px; margin-bottom: 16px; white-space: pre-wrap; }
  .muted { color: #9aa0a6; font-size: 13px; }
  .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
</style>
</head>
<body>
  <div class="row" style="justify-content: space-between;">
    <h1>Luanti ContentDB Manager (VoxeLibre)</h1>
    <div class="row">
      <span class="muted">mtui: <a href="http://192.168.100.16:8080" target="_blank">:8080</a></span>
      <form method="post" action="/restart" style="margin:0"><button class="blue" type="submit">Restartuj luanti_server</button></form>
    </div>
  </div>
  __MSG__
  <div class="card">
    <h2>Szukaj modów w ContentDB</h2>
    <form method="get" action="/" class="row">
      <input type="text" name="q" value="__Q__" placeholder="np. worldedit, skins, furniture...">
      <label><input type="checkbox" name="vl" value="1" __VL_CHECKED__> Tylko kompatybilne z VoxeLibre</label>
      <button type="submit">Szukaj</button>
    </form>
    <form method="post" action="/install_url" class="row" style="margin-top:10px;">
      <input type="text" name="pkg" placeholder="albo wklej link / autor/nazwa np. ElCeejo/creatura">
      <button type="submit">Instaluj bezpośrednio (+ zależności)</button>
    </form>
    __SEARCH_RESULTS__
  </div>

  <div class="card">
    <h2>Zainstalowane mody w /opt/luanti/mods</h2>
    __INSTALLED__
  </div>

  <div class="card">
    <h2>Status luanti_server: __STATUS__</h2>
    <pre>__LOGS__</pre>
  </div>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def send_html(self, body, status=200):
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def render_page(self, q="", vl=True, msg=""):
        search_html = ""
        if q:
            try:
                params = {"q": q, "type": "mod", "limit": "20"}
                if vl:
                    params["game"] = "Wuzzy/mineclone2"
                url = f"{CDB_API}/packages/?" + urllib.parse.urlencode(params)
                items = fetch_json(url)
                if not items:
                    search_html = "<p class='muted'>Brak wyników.</p>"
                else:
                    rows = []
                    for it in items:
                        author = html.escape(it.get("author", ""))
                        name = html.escape(it.get("name", ""))
                        title = html.escape(it.get("title", name))
                        desc = html.escape(it.get("short_description", ""))
                        rows.append(
                            f"<tr><td><b>{title}</b> <span class='muted'>({author}/{name})</span><br><span class='muted'>{desc}</span></td>"
                            f"<td><a href='https://content.luanti.org/packages/{author}/{name}/' target='_blank'>ContentDB</a></td>"
                            f"<td><form method='post' action='/install' style='margin:0'>"
                            f"<input type='hidden' name='author' value='{author}'>"
                            f"<input type='hidden' name='name' value='{name}'>"
                            f"<button type='submit'>Instaluj (+ zależności)</button></form></td></tr>"
                        )
                    search_html = "<table><tr><th>Mod</th><th>Link</th><th>Akcja</th></tr>" + "".join(rows) + "</table>"
            except Exception as e:
                search_html = f"<p class='muted'>Błąd zapytania ContentDB: {html.escape(str(e))}</p>"

        _, enabled_map = parse_world_mt()
        inst_rows = []
        if os.path.isdir(MODS_DIR):
            for entry in sorted(os.listdir(MODS_DIR)):
                p = os.path.join(MODS_DIR, entry)
                if not os.path.isdir(p):
                    continue
                submods = get_mod_names_in_dir(p)
                st_str = ", ".join(f"{s}: {'ON' if enabled_map.get(s) else 'OFF'}" for s in submods)
                e_esc = html.escape(entry)
                inst_rows.append(
                    f"<tr><td><b>{e_esc}</b></td><td class='muted'>{html.escape(st_str)}</td>"
                    f"<td><form method='post' action='/remove' style='margin:0'>"
                    f"<input type='hidden' name='dir' value='{e_esc}'>"
                    f"<button class='danger' type='submit'>Usuń</button></form></td></tr>"
                )
        inst_html = "<table><tr><th>Folder</th><th>Stan w world.mt</th><th>Akcja</th></tr>" + "".join(inst_rows) + "</table>" if inst_rows else "<p class='muted'>Brak modów w /opt/luanti/mods.</p>"

        st, logs = get_server_status()
        msg_html = f"<div class='msg'>{html.escape(msg)}</div>" if msg else ""
        page = (HTML_TMPL
                .replace("__MSG__", msg_html)
                .replace("__Q__", html.escape(q))
                .replace("__VL_CHECKED__", "checked" if vl else "")
                .replace("__SEARCH_RESULTS__", search_html)
                .replace("__INSTALLED__", inst_html)
                .replace("__STATUS__", html.escape(st))
                .replace("__LOGS__", html.escape(logs)))
        self.send_html(page)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        q = qs.get("q", [""])[0].strip()
        vl = "vl" in qs or not q
        msg = qs.get("msg", [""])[0]
        self.render_page(q=q, vl=vl, msg=msg)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8", errors="ignore")
        form = urllib.parse.parse_qs(body)
        logs = []
        try:
            if self.path == "/install":
                author = form.get("author", [""])[0].strip()
                name = form.get("name", [""])[0].strip()
                install_package(author, name, logs)
            elif self.path == "/install_url":
                raw = form.get("pkg", [""])[0].strip()
                m = re.search(r"packages/([^/]+)/([^/]+)", raw)
                if m:
                    author, name = m.group(1), m.group(2)
                elif "/" in raw:
                    author, name = raw.split("/", 1)
                else:
                    raise RuntimeError("Podaj autor/nazwa albo pełny link z content.luanti.org")
                install_package(author.strip(), name.strip(), logs)
            elif self.path == "/remove":
                d = form.get("dir", [""])[0].strip()
                if d and "/" not in d and ".." not in d:
                    target = os.path.join(MODS_DIR, d)
                    if os.path.isdir(target):
                        submods = get_mod_names_in_dir(target)
                        shutil.rmtree(target)
                        set_world_mt_mods(submods, enable=False)
                        logs.append(f"Usunięto {d} i wyłączono w world.mt.")
            elif self.path == "/restart":
                subprocess.check_call(["docker", "restart", CONTAINER_NAME])
                logs.append(f"Zrestartowano {CONTAINER_NAME}.")
        except Exception as e:
            logs.append(f"BŁĄD: {e}")

        msg = "\n".join(logs)
        self.send_response(303)
        self.send_header("Location", "/?" + urllib.parse.urlencode({"msg": msg}))
        self.end_headers()


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
