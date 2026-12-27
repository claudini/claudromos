#!/usr/bin/env python3
"""Claudromos updates: notice a new version, and install it only when the runner asks.

Used by sync.py (daily check, requested updates) and by both installers (`install-files`). Standard library only.

Files in <data>/.claudromos/:
  VERSION          the installed version
  channel          "main" (default), "dev", or "off" for no checks
  update.json      result of the last check, or why the last update failed
  update-request   created to approve an update; the next sync removes it and installs the update
  previous/        the engine files the last update replaced

Usage: python3 update.py install-files --src <repo folder> --root <data folder>
"""
import datetime as dt
import io
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile

REPO = "claudini/claudromos"
RAW_URL = "https://raw.githubusercontent.com/{repo}/{channel}/{path}"
ZIP_URL = "https://codeload.github.com/{repo}/zip/refs/heads/{channel}"
CHANNELS = ("main", "dev")
CHECK_HOURS = 20
MAX_NOTES = 8
UNKNOWN = "0"                   # installs from before versions existed
GENERATED = "claudromos:generated"
# What an update replaces, relative to .claudromos/. Data, config, key, venv and schedule are never touched.
ENGINE_ITEMS = ("sync.py", "update.py", "VERSION", "install.sh", "install.ps1", "tools", "dashboards", "coach")


class UpdateError(Exception):
    pass


def _eng(root, *parts):
    return os.path.join(root, ".claudromos", *parts)


def _read(path, default=""):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read()
    except OSError:
        return default


def _write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def parse_version(s):
    """'1.2.0' -> (1, 2, 0); None if it isn't a version."""
    s = (s or "").strip()
    return tuple(int(x) for x in s.split(".")) if re.fullmatch(r"\d+(\.\d+){0,3}", s) else None


def installed_version(root):
    v = _read(_eng(root, "VERSION")).strip()
    return v if parse_version(v) else UNKNOWN


def channel(root):
    c = _read(_eng(root, "channel")).strip()
    return c if c in CHANNELS + ("off",) else "main"


def set_channel(root, name):
    if name not in CHANNELS + ("off",):
        raise UpdateError("Usage: channel main|dev|off")
    _write(_eng(root, "channel"), name + "\n")
    try:
        os.remove(_eng(root, "update.json"))        # what the old channel offered no longer applies
    except FileNotFoundError:
        pass


def load_info(root):
    try:
        info = json.loads(_read(_eng(root, "update.json"), "{}"))
    except ValueError:
        return {}
    return info if isinstance(info, dict) else {}


def save_info(root, info):
    _write(_eng(root, "update.json"), json.dumps(info, indent=2, ensure_ascii=False))


def notes_since(changelog, current):
    """Bullets of every version newer than `current`, newest first."""
    cur, out, take = parse_version(current) or (0,), [], False
    for line in changelog.splitlines():
        m = re.match(r"##\s+v?(\d+(?:\.\d+)+)\b", line)
        if m:
            take = parse_version(m.group(1)) > cur
        elif line.startswith("## "):
            take = False
        elif take and re.match(r"[-*]\s+", line):
            out.append(re.sub(r"^[-*]\s+", "", line).strip())
        elif take and out and line.startswith("  ") and line.strip():
            out[-1] += " " + line.strip()
    return out[:MAX_NOTES]


def pending(root):
    """The version on offer, or None."""
    latest = load_info(root).get("latest")
    lv, cv = parse_version(latest), parse_version(installed_version(root))
    return latest if lv and lv > cv else None


def notice(root):
    """What the dashboard, status.json and the coach show; None when there's nothing to say."""
    info, new = load_info(root), pending(root)
    if new:
        return {k: v for k, v in {"available": new, "installed": installed_version(root),
                                  "notes": info.get("notes") or [], "failed": info.get("failed")}.items() if v}
    return None


def _get(http, url):
    code, body, _ = http(url)
    if code != 200:
        raise UpdateError(f"GitHub answered HTTP {code} for {url}")
    return body


def check(root, http, force=False):
    """Ask GitHub for the newest version, at most once a day. Sends nothing about the runner."""
    ch = channel(root)
    if ch == "off":
        return None
    info, now = load_info(root), dt.datetime.now(dt.timezone.utc)
    try:
        age = now - dt.datetime.fromisoformat(info["checked"])
        if not force and dt.timedelta(0) <= age < dt.timedelta(hours=CHECK_HOURS):
            return pending(root)
    except (KeyError, TypeError, ValueError):
        pass
    latest = _get(http, RAW_URL.format(repo=REPO, channel=ch, path="engine/VERSION")).decode("utf-8", "replace").strip()
    if not parse_version(latest):
        raise UpdateError("GitHub's version file isn't readable")
    new = {"checked": now.isoformat(timespec="seconds"), "channel": ch, "latest": latest}
    current = installed_version(root)
    if parse_version(latest) > parse_version(current):
        log_md = _get(http, RAW_URL.format(repo=REPO, channel=ch, path="CHANGELOG.md")).decode("utf-8", "replace")
        new["notes"] = notes_since(log_md, current)
        if (info.get("failed") or {}).get("version") == latest:
            new["failed"] = info["failed"]
    save_info(root, new)
    return pending(root)


# ---------------------------------------------------------------- installing

def _replace_file(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst + ".tmp")
    os.replace(dst + ".tmp", dst)                   # a script that is running keeps its old file


def _repo_files(src):
    """{path under .claudromos: file in the repo folder}"""
    out = {"sync.py": "engine/sync.py", "update.py": "engine/update.py", "VERSION": "engine/VERSION",
           "install.sh": "install.sh", "install.ps1": "install.ps1",
           "dashboards/claudromos.template.html": "engine/dashboards/claudromos.template.html"}
    for f in os.listdir(os.path.join(src, "engine", "tools")):
        if f.endswith(".py"):
            out["tools/" + f] = "engine/tools/" + f
    for base, _, files in os.walk(os.path.join(src, "coach", "claudromos-coach")):
        for f in files:
            rel = os.path.relpath(os.path.join(base, f), src).replace(os.sep, "/")
            out[rel] = rel
    return {k: os.path.join(src, *v.split("/")) for k, v in out.items()}


def verify_release(src):
    """Raise unless `src` is a complete Claudromos whose Python files compile here. Returns its version."""
    try:
        files = _repo_files(src)
    except OSError as e:
        raise UpdateError(f"not a complete Claudromos download: {e}")
    must = set(files) | {"tools/build.py", "tools/history.py", "tools/review.py", "coach/claudromos-coach/SKILL.md"}
    missing = sorted(k for k in must if k not in files or not os.path.isfile(files[k]) or not os.path.getsize(files[k]))
    if missing:
        raise UpdateError("the download is incomplete: " + ", ".join(missing))
    for k, p in files.items():
        if k.endswith(".py"):
            try:
                compile(_read(p), k, "exec")
            except (SyntaxError, ValueError) as e:
                raise UpdateError(f"{k} doesn't run on this computer's Python: {e}")
    version = _read(files["VERSION"]).strip()
    if not parse_version(version):
        raise UpdateError("the download has no version number")
    return version


def install_engine(src, root):
    """Copy the engine and drop tools and coach files the new version no longer has."""
    files = _repo_files(src)
    for rel in sorted(files, key=lambda k: k == "VERSION"):      # VERSION last: it says the copy finished
        _replace_file(files[rel], _eng(root, *rel.split("/")))
    for top in ("tools", "coach"):
        for base, _, names in os.walk(_eng(root, top)):
            for n in names:
                rel = os.path.relpath(os.path.join(base, n), _eng(root)).replace(os.sep, "/")
                if rel not in files and "__pycache__" not in rel:
                    os.remove(os.path.join(base, n))


def place_docs(src, root):
    """README and assistant instructions in the data folder, unless the runner made them their own."""
    for a, b in (("engine/DATA_README.md", "README.md"), ("coach/AGENTS.md", "AGENTS.md"),
                 ("coach/AGENTS.md", ".github/copilot-instructions.md")):
        dst = os.path.join(root, *b.split("/"))
        if not os.path.exists(dst) or GENERATED in (_read(dst).splitlines() or [""])[0]:
            _replace_file(os.path.join(src, *a.split("/")), dst)
    gem = os.path.join(root, ".gemini", "settings.json")
    if not os.path.exists(gem):
        os.makedirs(os.path.dirname(gem), exist_ok=True)
        _write(gem, '{\n  "context": { "fileName": ["AGENTS.md", "GEMINI.md"] }\n}\n')


def backup(root):
    prev = _eng(root, "previous")
    shutil.rmtree(prev, ignore_errors=True)
    os.makedirs(prev, exist_ok=True)
    for item in ENGINE_ITEMS:
        p, q = _eng(root, item), os.path.join(prev, item)
        if os.path.isdir(p):
            shutil.copytree(p, q, ignore=shutil.ignore_patterns("__pycache__"))
        elif os.path.exists(p):
            shutil.copyfile(p, q)


def restore(root):
    prev = _eng(root, "previous")
    for item in ENGINE_ITEMS:
        p, q = _eng(root, item), os.path.join(prev, item)
        if os.path.isdir(q):
            shutil.rmtree(p, ignore_errors=True)
            shutil.copytree(q, p)
        elif os.path.exists(q):
            _replace_file(q, p)
        elif os.path.isfile(p):
            os.remove(p)                            # new in the failed version


def unpack(blob, dest):
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            z.extractall(dest)
    except zipfile.BadZipFile:
        raise UpdateError("the download isn't a valid zip")
    tops = [d for d in os.listdir(dest) if os.path.isdir(os.path.join(dest, d))]
    if len(tops) != 1:
        raise UpdateError("the download doesn't look like Claudromos")
    return os.path.join(dest, tops[0])


def apply(root, http, rebuild, log):
    """Download, verify, install and test the version on this channel. `rebuild` returns "ok" when the new
    engine built the dashboard. Returns True if a new version was installed; on failure the old one stays."""
    if channel(root) == "off":
        raise UpdateError("Updates are off. Turn them on with the installer: channel main")
    current = installed_version(root)
    target = None
    try:
        check(root, http, force=True)
        target = load_info(root).get("latest")
        if not pending(root):
            log(f"No update: {current} is the newest version")
            return False
        with tempfile.TemporaryDirectory() as td:
            src = unpack(_get(http, ZIP_URL.format(repo=REPO, channel=channel(root))), td)
            target = verify_release(src)
            if parse_version(target) <= parse_version(current):
                raise UpdateError(f"GitHub sent version {target}, which isn't newer than {current}")
            before = load_info(root)
            backup(root)
            try:
                install_engine(src, root)
                save_info(root, {k: before[k] for k in ("checked", "channel") if k in before})
                if rebuild() != "ok":
                    raise UpdateError("the new version couldn't build the dashboard (details in logs/sync.log)")
            except BaseException:                   # Ctrl+C included: never leave a half-installed engine
                restore(root)
                save_info(root, before)
                raise
            place_docs(src, root)
    except Exception as e:
        info = load_info(root)
        info["failed"] = {"version": target or "?", "error": str(e),
                          "at": dt.datetime.now().astimezone().isoformat(timespec="minutes")}
        save_info(root, info)
        log(f"Update failed, still on {current}: {e}")
        return False
    log(f"Updated from {current} to {target}")
    return True


def take_request(root):
    """True if the runner approved an update since the last run. The request is used up either way."""
    try:
        os.remove(_eng(root, "update-request"))
        return True
    except FileNotFoundError:
        return False


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["install-files"])
    ap.add_argument("--src", required=True)
    ap.add_argument("--root", required=True)
    a = ap.parse_args()
    root = os.path.abspath(os.path.expanduser(a.root))
    version = verify_release(a.src)
    install_engine(a.src, root)
    place_docs(a.src, root)
    info = load_info(root)
    info.pop("failed", None)
    save_info(root, info)
    print(f"Claudromos {version} installed in {_eng(root)}")


if __name__ == "__main__":
    try:
        main()
    except UpdateError as e:
        sys.exit(f"Install stopped: {e}")
