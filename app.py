"""CoCoMotion — live HTML wallpaper library for Windows.

    python app.py                          (opens the CoCoMotion library)
    python app.py "Eye - CollinBeurskens"  (launches directly)
    python app.py "Eye - CollinBeurskens" color=#ff0000 shape=round nervousness=5

Quit a running wallpaper with Ctrl+Alt+Q.
The library stays open after launching. "Start with Windows" is in Settings.
"""
import base64
import ctypes
import functools
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from ctypes import wintypes
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

if sys.platform != "win32":
    sys.exit("CoCoMotion only works on Windows.")

try:
    import webview
except ImportError:
    if sys.stdout:
        print("First run: installing pywebview...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "pywebview"])
    import webview

import winreg

FROZEN = getattr(sys, "frozen", False)  # True when running as a PyInstaller exe
APP_FILE = Path(sys.executable if FROZEN else __file__).resolve()
APP_DIR = APP_FILE.parent  # folder of the exe / app.py
# wallpapers and settings: writable without admin rights, unlike Program Files
DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "CoCoMotion"
RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))  # files packed into the exe
SETTINGS_FILE = DATA_DIR / "settings.json"
RUNNING_FILE = DATA_DIR / "running.txt"  # which wallpaper process is the newest
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

# --- Win32 setup ---
user32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

H = wintypes.HWND
user32.FindWindowW.restype = user32.FindWindowExW.restype = H
user32.FindWindowExW.argtypes = [H, H, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.SetParent.argtypes = [H, H]
user32.SetWindowPos.argtypes = [H, H] + [ctypes.c_int] * 4 + [wintypes.UINT]
user32.SendMessageTimeoutW.argtypes = [H, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                       wintypes.UINT, wintypes.UINT, ctypes.c_void_p]


def desktop_layer():
    progman = user32.FindWindowW("Progman", None)
    user32.SendMessageTimeoutW(progman, 0x052C, 0xD, 1, 0, 1000, None)
    time.sleep(0.3)
    worker = user32.FindWindowExW(progman, None, "WorkerW", None)
    if worker:
        return worker
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, H, wintypes.LPARAM)
    def check(hwnd, _):
        if user32.FindWindowExW(hwnd, None, "SHELLDLL_DefView", None):
            found.append(user32.FindWindowExW(None, hwnd, "WorkerW", None))
        return True

    user32.EnumWindows(check, 0)
    return found[0] if found and found[0] else progman


def pythonw():
    """The Python without a console window, if it exists."""
    exe = Path(sys.executable).with_name("pythonw.exe")
    return str(exe if exe.exists() else sys.executable)


def prepare_data_dir():
    """Create the data folder and copy wallpapers from the old place, once."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    old, new = APP_DIR / "wallpapers", DATA_DIR / "wallpapers"
    if old.is_dir() and not new.exists():
        shutil.copytree(old, new, ignore=shutil.ignore_patterns(".trash"))
    old_settings = APP_DIR / "settings.json"
    if old_settings.is_file() and not SETTINGS_FILE.exists():
        shutil.copy(old_settings, SETTINGS_FILE)


def self_command(*args):
    """Command that starts CoCoMotion again."""
    start = [str(APP_FILE)] if FROZEN else [pythonw(), str(APP_FILE)]
    return [*start, *args]


def load_settings():
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(data):
    SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, "CoCoMotion")
        return True
    except OSError:
        return False


def set_autostart_entry(enabled):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            command = subprocess.list2cmdline(self_command("--startup"))
            winreg.SetValueEx(key, "CoCoMotion", 0, winreg.REG_SZ, command)
        elif autostart_enabled():
            winreg.DeleteValue(key, "CoCoMotion")


def apply_autostart_default():
    """On by default. Also rewrites the path, in case the app folder was moved."""
    try:
        settings = load_settings()
        if settings.get("autostart", True):
            set_autostart_entry(True)
    except Exception as e:
        if sys.stdout:
            print(f"Could not enable Start with Windows: {e}")


def newest_launch():
    try:
        return int(RUNNING_FILE.read_text())
    except (OSError, ValueError):
        return 0


def serve(folder):
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def end_headers(self):
            if self.path.lower().endswith(".ttf"):  # the library page is another origin
                self.send_header("Access-Control-Allow-Origin", "*")
            super().end_headers()
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


def restore_wallpaper():
    current = ctypes.create_unicode_buffer(520)
    user32.SystemParametersInfoW(0x0073, 520, current, 0)
    user32.SystemParametersInfoW(0x0014, 0, current, 3)


def run_wallpaper(window, started, state):
    window.events.loaded.wait()
    if newest_launch() > started:  # a newer wallpaper was launched meanwhile
        state["replaced"] = True
        window.destroy()
        return
    hwnd = window.native.Handle.ToInt64()
    user32.SetParent(hwnd, desktop_layer())
    width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    user32.SetWindowPos(hwnd, None, -left, -top, width, height, 0x0010 | 0x0040)
    RUNNING_FILE.write_text(str(started))  # tells the previous wallpaper to stop
    if sys.stdout:
        print("CoCoMotion wallpaper is live! Press Ctrl+Alt+Q to quit.")
    point, last, tick = wintypes.POINT(), None, 0
    while not all(user32.GetAsyncKeyState(k) & 0x8000 for k in (0x11, 0x12, 0x51)):
        tick += 1
        if tick % 15 == 0 and newest_launch() > started:
            state["replaced"] = True
            break
        user32.GetCursorPos(ctypes.byref(point))
        if (point.x, point.y) != last:
            last = (point.x, point.y)
            window.evaluate_js(
                "window.dispatchEvent(new PointerEvent('pointermove',"
                f"{{clientX:{point.x}/devicePixelRatio,clientY:{point.y}/devicePixelRatio}}))")
        time.sleep(1 / 30)
    window.destroy()


def safe_name(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '', name).strip(' .') or 'wallpaper'


class ConfigApi:
    def __init__(self):
        self._window = None
        self.wallpapers_dir = DATA_DIR / "wallpapers"
        self.wallpapers_dir.mkdir(exist_ok=True)
        self.preview_port = None

    def bind_window(self, window):
        self._window = window

    def get_preview_url(self):
        if self.preview_port is None:
            self.preview_port = serve(self.wallpapers_dir)
        return f"http://127.0.0.1:{self.preview_port}"

    def get_root_path(self):
        return str(self.wallpapers_dir.resolve())

    def list_wallpapers(self):
        out = []
        if not self.wallpapers_dir.exists():
            return out
        for folder in sorted(self.wallpapers_dir.iterdir()):
            if folder.is_dir() and not folder.name.startswith('.') and (folder / "index.html").exists():
                out.append({"name": folder.name,
                            "has_queries": (folder / "query.json").exists(),
                            "mtime": int(folder.stat().st_mtime)})
        return out

    def get_query_schema(self, wallpaper_name):
        qf = self.wallpapers_dir / wallpaper_name / "query.json"
        if not qf.exists():
            return {"queries": {}}
        try:
            return json.loads(qf.read_text(encoding="utf-8"))
        except Exception:
            return {"queries": {}}

    def get_diagnostics(self):
        info = {"path": str(self.wallpapers_dir.resolve()),
                "exists": self.wallpapers_dir.exists(), "items": [], "trash": 0}
        if self.wallpapers_dir.exists():
            for item in sorted(self.wallpapers_dir.iterdir()):
                if item.name.startswith('.'):
                    if item.name == '.trash' and item.is_dir():
                        info["trash"] = len(list(item.iterdir()))
                    continue
                info["items"].append({"name": item.name, "is_dir": item.is_dir(),
                                      "has_index": (item / "index.html").exists() if item.is_dir() else False})
        return info

    # --- zip import ---
    def _install_bytes(self, raw, suggested):
        tmp = Path(tempfile.mkdtemp(prefix="cocomotion-"))
        installed, errors = [], []
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                root_resolved = tmp.resolve()
                for m in z.infolist():
                    target = (tmp / m.filename).resolve()
                    if not str(target).startswith(str(root_resolved)):
                        raise ValueError("zip contains unsafe paths")
                z.extractall(tmp)
            parents = sorted({p.parent for p in tmp.rglob("index.html")
                              if '__MACOSX' not in p.parts and not p.parent.name.startswith('.')})
            if not parents:
                errors.append("No index.html found inside the zip.")
            for parent in parents:
                base = safe_name(suggested if parent == tmp else parent.name)
                dest = self.wallpapers_dir / base
                n = 2
                while dest.exists():
                    dest = self.wallpapers_dir / f"{base} ({n})"
                    n += 1
                shutil.move(str(parent), str(dest))
                installed.append(dest.name)
        except zipfile.BadZipFile:
            errors.append("That file is not a valid zip archive.")
        except Exception as e:
            errors.append(str(e))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return {"installed": installed, "errors": errors}

    def install_zip_dialog(self):
        try:
            res = self._window.create_file_dialog(
                webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=('Zip archives (*.zip)',))
            if not res:
                return {"installed": [], "errors": [], "cancelled": True}
            path = Path(res[0] if isinstance(res, (list, tuple)) else res)
            return self._install_bytes(path.read_bytes(), path.stem)
        except Exception as e:
            return {"installed": [], "errors": [str(e)]}

    def install_zip_b64(self, filename, data_b64):
        try:
            raw = base64.b64decode(data_b64)
            return self._install_bytes(raw, Path(filename).stem)
        except Exception as e:
            return {"installed": [], "errors": [str(e)]}

    # --- delete / undo ---
    def delete_wallpaper(self, name):
        src = self.wallpapers_dir / name
        if not src.exists():
            return {"error": "not found"}
        trash = self.wallpapers_dir / ".trash"
        trash.mkdir(exist_ok=True)
        token = f"{safe_name(name)}-{int(time.time() * 1000)}"
        shutil.move(str(src), str(trash / token))
        return {"token": token, "name": name}

    def undo_delete(self, token, name):
        src = self.wallpapers_dir / ".trash" / token
        if not src.exists():
            return {"error": "nothing to restore"}
        dest = self.wallpapers_dir / safe_name(name)
        n = 2
        while dest.exists():
            dest = self.wallpapers_dir / f"{safe_name(name)} ({n})"
            n += 1
        shutil.move(str(src), str(dest))
        return {"restored": dest.name}

    def launch(self, wallpaper_name, queries):
        """Start the wallpaper in its own process, so the library stays open."""
        if not (self.wallpapers_dir / wallpaper_name / "index.html").is_file():
            return {"error": "not found"}
        queries = {k: str(v) for k, v in (queries or {}).items()
                   if v is not None and v != ""}
        try:
            args = [f"{k}={v}" for k, v in queries.items()]
            # the new exe must unpack itself, so it survives the library closing
            env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
            subprocess.Popen(self_command(wallpaper_name, *args), env=env)
            settings = load_settings()
            settings["last"] = {"name": wallpaper_name, "queries": queries}
            save_settings(settings)
        except Exception as e:
            return {"error": str(e)}
        return {"ok": True}

    # --- settings ---
    def get_settings(self):
        last = load_settings().get("last") or {}
        return {"autostart": autostart_enabled(), "last": last.get("name")}

    def set_autostart(self, enabled):
        try:
            set_autostart_entry(bool(enabled))
            settings = load_settings()
            settings["autostart"] = bool(enabled)
            save_settings(settings)
        except Exception as e:
            return {"error": str(e)}
        return self.get_settings()


CONFIG_HTML = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>CoCoMotion</title>
<style>
  :root{
    --bg:#131315; --bg2:#1a1a1d; --surface:#212124; --surface2:#2a2a2e;
    --line:#38383d; --line2:#4b4b52;
    --txt:#f5f2ec; --txt2:#a8a49c; --txt3:#75716a;
    --accent:#4f8fe5; --accent2:#47a8ff;
    --ok:#5bd08a; --warn:#f2c14e; --bad:#f26d5f; --info:#8fb8d8;
  }
  *{box-sizing:border-box;margin:0;padding:0;}
  html,body{height:100%;}
  input,select,button,pre{font-family:inherit;}
  body{font-synthesis:none;}
  body{background:var(--bg);color:var(--txt);overflow:hidden;
    font:14px/1.45 "GeistPixel",system-ui,-apple-system,"Segoe UI",sans-serif;display:flex;flex-direction:column;}
  body::before{content:"";position:fixed;inset:-20%;z-index:0;pointer-events:none;
    background:radial-gradient(38% 42% at 20% 14%,rgba(79,143,229,.07),transparent 70%),
               radial-gradient(46% 50% at 84% 88%,rgba(71,168,255,.05),transparent 70%);
    animation:drift 26s ease-in-out infinite alternate;}
  body::after{content:"";position:fixed;inset:0;z-index:0;pointer-events:none;opacity:.05;
    background-image:url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='140' height='140'><filter id='n'><feTurbulence type='fractalNoise' baseFrequency='.9' numOctaves='2'/></filter><rect width='140' height='140' filter='url(%23n)' opacity='.6'/></svg>");}
  @keyframes drift{from{transform:translate3d(-2%,-1%,0) scale(1);}to{transform:translate3d(2%,2%,0) scale(1.06);}}
  header,main,footer{position:relative;z-index:1;}
  ::-webkit-scrollbar{width:10px;height:10px;}
  ::-webkit-scrollbar-track{background:var(--bg);}
  ::-webkit-scrollbar-thumb{background:var(--line);border-radius:8px;border:2px solid var(--bg);}
  ::-webkit-scrollbar-thumb:hover{background:var(--accent);}

  header{display:flex;align-items:center;gap:12px;padding:12px 20px;border-bottom:1px solid var(--line);
    background:rgba(19,19,21,.85);backdrop-filter:blur(10px);}
  h1{font-size:17px;font-weight:800;letter-spacing:.3px;}
  h1 span{color:var(--accent);}
  .spacer{flex:1;}
  .download{display:flex;align-items:center;gap:8px;background:var(--accent);color:#071120;border:1px solid var(--accent);
    border-radius:10px;padding:8px 14px;font-weight:700;font-size:13px;cursor:pointer;transition:filter .15s,transform .1s;}
  .download:hover{filter:brightness(1.1);}
  .download:active{transform:scale(.97);}
  .download svg{width:15px;height:15px;}
  #settings-btn{display:flex;align-items:center;gap:8px;padding:8px 14px;}
  #settings-btn svg{width:15px;height:15px;}

  main{flex:1;display:flex;min-height:0;}
  .library{flex:1;min-width:0;overflow-y:auto;}
  .toolbar{position:sticky;top:0;z-index:2;display:flex;align-items:center;gap:10px;flex-wrap:wrap;
    padding:12px 20px;background:rgba(19,19,21,.88);backdrop-filter:blur(10px);border-bottom:1px solid var(--line);}
  .search{position:relative;flex:1;min-width:150px;}
  .search svg{position:absolute;left:10px;top:50%;transform:translateY(-50%);width:14px;height:14px;color:var(--txt3);}
  .search input[type=text]{width:100%;background:var(--bg2);border:1px solid var(--line);color:var(--txt);
    border-radius:9px;padding:8px 10px 8px 33px;font-size:13px;}
  select{background:var(--bg2);border:1px solid var(--line);color:var(--txt);border-radius:9px;
    padding:8px 9px;font-size:12px;cursor:pointer;}
  input:focus,select:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px rgba(79,143,229,.15);}

  .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px;padding:16px 20px 22px;}
  .card{position:relative;border:1px solid var(--line);border-radius:14px;overflow:hidden;cursor:pointer;
    background:var(--surface);transition:transform .16s,border-color .16s,box-shadow .16s;animation:enter .3s ease both;}
  @keyframes enter{from{opacity:0;transform:translateY(6px) scale(.98);}to{opacity:1;transform:none;}}
  .card:hover{transform:translateY(-3px);border-color:var(--line2);box-shadow:0 14px 34px -18px rgba(0,0,0,.9);}
  .card.selected{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent),0 14px 34px -18px rgba(0,0,0,.9);}
  .card.hidden{display:none;}
  .preview{position:relative;aspect-ratio:16/9;background:#0c0c0e;overflow:hidden;}
  .preview iframe{width:100%;height:100%;border:0;pointer-events:none;display:block;}
  .card-title{position:absolute;left:0;bottom:0;right:0;padding:26px 12px 9px;text-align:left;
    background:linear-gradient(to top,rgba(0,0,0,.92),rgba(0,0,0,0));
    font-size:13px;font-weight:600;color:var(--txt);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;pointer-events:none;}
  .chip{position:absolute;top:8px;left:8px;width:28px;height:28px;display:grid;place-items:center;color:var(--accent);
    background:rgba(0,0,0,.55);border:1px solid rgba(79,143,229,.4);border-radius:8px;pointer-events:none;}
  .chip svg{width:15px;height:15px;}
  .play{position:absolute;right:8px;bottom:8px;width:32px;height:32px;border-radius:50%;border:1px solid var(--accent);
    background:var(--accent);color:#071120;display:grid;place-items:center;cursor:pointer;
    opacity:0;transform:translateY(4px);transition:opacity .15s,transform .15s;}
  .card:hover .play{opacity:1;transform:none;}
  .play svg{width:13px;height:13px;}
  .state{margin:16px 20px;border:1px dashed var(--line);border-radius:14px;padding:40px 20px;text-align:center;color:var(--txt3);}
  .state .big{font-size:30px;margin-bottom:8px;}
  .state code{display:inline-block;margin-top:10px;font-size:11px;color:var(--txt2);
    background:var(--surface);border:1px solid var(--line);padding:4px 9px;border-radius:7px;}
  .state button{margin-top:12px;}
  .hidden{display:none;}
  main.hidden{display:none;}
  .settings{position:relative;z-index:1;flex:1;overflow-y:auto;padding:24px 20px;}
  .settings.hidden{display:none;}
  .settings .panel{max-width:620px;margin:0 auto;}
  .settings h2{font-size:18px;margin-bottom:16px;}
  .row{display:flex;align-items:center;gap:18px;padding:16px 18px;background:var(--surface);
    border:1px solid var(--line);border-radius:14px;cursor:pointer;}
  .row .txt{flex:1;}
  .row small{display:block;color:var(--txt3);font-size:12px;margin-top:3px;}
  .row input{appearance:none;flex:none;width:42px;height:24px;border-radius:999px;background:var(--line);
    position:relative;cursor:pointer;transition:background .15s;}
  .row input::after{content:"";position:absolute;top:3px;left:3px;width:18px;height:18px;border-radius:50%;
    background:var(--txt);transition:transform .15s;}
  .row input:checked{background:var(--accent);}
  .row input:checked::after{transform:translateX(18px);}

  .inspector{width:320px;flex:none;border-left:1px solid var(--line);background:rgba(26,26,29,.75);
    display:flex;flex-direction:column;min-height:0;}
  .insp-head{padding:14px 18px;border-bottom:1px solid var(--line);display:flex;align-items:flex-start;gap:10px;}
  .insp-head .txt{flex:1;min-width:0;}
  .insp-title{font-size:15px;font-weight:700;word-break:break-word;}
  .insp-sub{font-size:12px;color:var(--txt3);margin-top:3px;}
  .iconbtn{padding:0;flex:none;width:30px;height:30px;border-radius:8px;border:1px solid var(--line);background:var(--surface2);
    color:var(--txt2);display:grid;place-items:center;cursor:pointer;transition:color .15s,border-color .15s;}
  .iconbtn:hover{color:var(--bad);border-color:var(--bad);}
  .iconbtn svg{width:14px;height:14px;}
  .insp-body{flex:1;overflow-y:auto;padding:16px 18px;}
  .hint{color:var(--txt3);font-size:13px;text-align:center;padding:36px 10px;}
  .group-label{font-size:10px;font-weight:800;letter-spacing:.14em;text-transform:uppercase;color:var(--txt3);
    margin:4px 0 12px;display:flex;align-items:center;gap:8px;}
  .group-label::after{content:"";flex:1;height:1px;background:var(--line);}
  .field{margin-bottom:16px;}
  .field label{display:flex;justify-content:space-between;align-items:baseline;
    font-size:11px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;color:var(--txt2);margin-bottom:7px;}
  .field label .val{color:var(--accent);font-weight:600;letter-spacing:0;text-transform:none;font-size:12px;}
  .field .desc{font-size:11px;color:var(--txt3);margin-top:6px;}
  input[type=text]{width:100%;background:var(--bg2);border:1px solid var(--line);color:var(--txt);
    border-radius:9px;padding:9px 11px;font-size:13px;}
  input[type=range]{width:100%;accent-color:var(--accent);height:22px;}
  input[type=color]{width:100%;height:38px;border:1px solid var(--line);border-radius:9px;background:var(--bg2);padding:3px;cursor:pointer;}
  .seg{display:flex;gap:6px;flex-wrap:wrap;}
  .seg button{flex:1;min-width:64px;background:var(--bg2);border:1px solid var(--line);color:var(--txt2);
    border-radius:9px;padding:8px 10px;font-size:12px;font-weight:600;cursor:pointer;transition:all .15s;}
  .seg button:hover{border-color:var(--line2);color:var(--txt);}
  .seg button.on{background:var(--accent);border-color:var(--accent);color:#071120;}
  .insp-foot{padding:14px 18px;border-top:1px solid var(--line);display:flex;gap:8px;}
  button{font:inherit;cursor:pointer;border-radius:10px;border:1px solid var(--line);
    background:var(--surface2);color:var(--txt);padding:10px 12px;font-weight:600;font-size:13px;
    transition:filter .15s,transform .1s;}
  button:hover{filter:brightness(1.15);}
  button:active{transform:scale(.98);}
  button:disabled{opacity:.45;cursor:not-allowed;}
  .primary{flex:1;background:var(--accent);color:#071120;border-color:var(--accent);}
  .primary:hover{filter:brightness(1.1);}

  footer{display:flex;align-items:center;gap:10px;padding:8px 20px;border-top:1px solid var(--line);
    font-size:11px;color:var(--txt3);background:rgba(19,19,21,.85);}
  footer .brand{color:var(--txt2);font-weight:700;}
  footer .brand span{color:var(--accent);}
  details summary{cursor:pointer;list-style:none;color:var(--txt3);}
  details summary::-webkit-details-marker{display:none;}
  details pre{margin-top:8px;max-height:120px;overflow:auto;background:var(--bg2);border:1px solid var(--line);
    border-radius:8px;padding:8px;font-size:10px;color:var(--txt2);}
  .toast{position:fixed;left:50%;bottom:52px;transform:translateX(-50%) translateY(8px);z-index:6;
    display:flex;align-items:center;gap:12px;background:var(--surface2);border:1px solid var(--line2);color:var(--txt);
    padding:9px 16px;border-radius:999px;font-size:12px;opacity:0;pointer-events:none;transition:opacity .2s,transform .2s;}
  .toast.show{opacity:1;transform:translateX(-50%) translateY(0);pointer-events:auto;}
  .toast button{padding:4px 12px;font-size:11px;border-radius:999px;background:var(--accent);color:#071120;border-color:var(--accent);}
  .dropzone{position:fixed;inset:0;z-index:8;display:none;place-items:center;background:rgba(19,19,21,.8);backdrop-filter:blur(4px);}
  .dropzone.on{display:grid;}
  .dropzone .box{border:2px dashed var(--accent);border-radius:20px;padding:48px 64px;text-align:center;color:var(--accent);
    font-size:18px;font-weight:700;background:rgba(79,143,229,.06);}
  .dropzone .box small{display:block;margin-top:6px;font-size:12px;font-weight:500;color:var(--txt2);}
</style>
</head>
<body>
<header>
  <h1>CoCo<span>Motion</span></h1>
  <div class="spacer"></div>
  <button id="settings-btn"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.659 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a2.34 2.34 0 0 0 3.319-1.915"/><circle cx="12" cy="12" r="3"/></svg><span id="settings-label">Settings</span></button>
  <button class="download" id="download" title="Import a wallpaper .zip into the library">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 15V3"/><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/></svg>
    Download Wallpaper
  </button>
</header>

<main id="main">
  <section class="library" id="library">
    <div class="toolbar">
      <div class="search">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
        <input id="search" type="text" placeholder="Search wallpapers…  ( / )" autocomplete="off">
      </div>
      <select id="sort" title="Sort library">
        <option value="name-asc">Name A–Z</option>
        <option value="name-desc">Name Z–A</option>
        <option value="newest">Newest first</option>
      </select>
    </div>
    <div class="grid" id="grid"></div>
    <div class="state hidden" id="empty">
      <div class="big">🗂</div>
      No wallpapers installed yet.<br>
      Use <b>Download Wallpaper</b> (top right) or drop a .zip anywhere,<br>or add a folder containing <b>index.html</b> to:
      <br><code id="rootpath"></code>
    </div>
    <div class="state hidden" id="nomatch">
      <div class="big">🔍</div>
      No wallpapers match your search.<br>
      <button id="clearsearch">Clear search</button>
    </div>
  </section>

  <aside class="inspector">
    <div class="insp-head">
      <div class="txt">
        <div class="insp-title" id="insp-title">Nothing selected</div>
        <div class="insp-sub" id="insp-sub">Pick a wallpaper to tune it live</div>
      </div>
      <button class="iconbtn hidden" id="delete" title="Delete wallpaper (undo available)">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 11v6"/><path d="M14 11v6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
    </button>
    </div>
    <div class="insp-body" id="insp-body">
      <div class="hint">Select a wallpaper on the left.<br>Its controls appear here and update the preview instantly.</div>
    </div>
    <div class="insp-foot">
      <button id="reset" disabled title="Restore defaults">Reset</button>
      <button id="random" disabled title="Randomize all queries">Random</button>
      <button id="launch" class="primary" disabled>Launch wallpaper</button>
    </div>
  </aside>
</main>

<section class="settings hidden" id="settings">
  <div class="panel">
    <h2>Settings</h2>
    <label class="row">
      <span class="txt">Start with Windows
        <small id="startup-info"></small>
      </span>
      <input type="checkbox" id="autostart">
    </label>
  </div>
</section>

<footer>
  <span class="brand">CoCo<span>Motion</span> 1.0</span>
  <span>Ctrl+Alt+Q quits a running wallpaper · Enter launches selection</span>
  <div class="spacer"></div>
  <details id="diag">
    <summary>Diagnostics</summary>
    <pre id="diag-pre">open to load…</pre>
  </details>
</footer>

<div class="toast" id="toast"><span id="toast-msg"></span><button id="toast-action" class="hidden"></button></div>
<div class="dropzone" id="dropzone"><div class="box">Drop .zip to install<small>It will be unzipped straight into your library</small></div></div>

<script>
  let base = '', all = [], selected = null, schema = null, signature = '';
  let previewTimer = null, booted = false;
  const cards = new Map();
  const $ = id => document.getElementById(id);
  const grid = $('grid');
  const api = () => window.pywebview.api;

  /* ---------- toast ---------- */
  let toastTimer = null;
  function toast(msg, action){
    $('toast-msg').textContent = msg;
    const btn = $('toast-action');
    if (action){
      btn.textContent = action.label;
      btn.classList.remove('hidden');
      btn.onclick = () => { hideToast(); action.fn(); };
    } else btn.classList.add('hidden');
    $('toast').classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(hideToast, action ? 6000 : 2200);
  }
  function hideToast(){ $('toast').classList.remove('show'); }

  /* ---------- schema helpers ---------- */
  function defaultsFor(cfg){
    if (cfg.default !== undefined) return cfg.default;
    if (cfg.options && cfg.options.length) return cfg.options[0];
    if (cfg.type === 'hex') return '#00ffcc';
    if (cfg.type === 'integer') return (cfg.min !== undefined ? cfg.min : 0);
    return '';
  }
  function optionsFor(cfg){ return cfg.options || cfg.choices || cfg.enum || null; }
  function buildQuery(){
    const q = {};
    document.querySelectorAll('#insp-body [data-key]').forEach(el => { q[el.dataset.key] = el.value; });
    return q;
  }
  function querystring(q){
    return Object.entries(q).filter(([, v]) => v !== '' && v != null)
      .map(([k, v]) => encodeURIComponent(k) + '=' + encodeURIComponent(v)).join('&');
  }
  function defaultsQuery(sc){
    const q = {};
    Object.entries((sc && sc.queries) || {}).forEach(([k, c]) => { q[k] = defaultsFor(c); });
    return q;
  }

  /* ---------- previews ---------- */
  function frameFor(name){
    const c = cards.get(name);
    return c ? c.querySelector('iframe') : null;
  }
  function setSrc(name, queries){
    const f = frameFor(name);
    if (!f) return;
    const item = all.find(w => w.name === name);
    const qs = querystring(queries || {});
    f.src = base + '/' + encodeURIComponent(name) + '/index.html' +
            (qs ? '?' + qs : '') + (item ? '&_v=' + item.mtime : '');
  }
  function updatePreview(){ if (selected) setSrc(selected, buildQuery()); }
  function schedulePreview(){ clearTimeout(previewTimer); previewTimer = setTimeout(updatePreview, 140); }
  /* ---------- inspector fields ---------- */
  function syncVal(wrap, cfg, input){
    const val = wrap.querySelector('.val');
    if (val) val.textContent = (cfg.type === 'hex' || cfg.type === 'integer') ? input.value : '';
  }
  function field(key, cfg){
    const wrap = document.createElement('div');
    wrap.className = 'field';
    const label = document.createElement('label');
    const nm = document.createElement('span'); nm.textContent = key;
    const val = document.createElement('span'); val.className = 'val';
    label.append(nm, val);
    wrap.appendChild(label);

    const opts = optionsFor(cfg);
    let input;
    if (opts){
      const seg = document.createElement('div');
      seg.className = 'seg';
      input = document.createElement('input');
      input.type = 'hidden';
      input.dataset.key = key;
      input.value = defaultsFor(cfg);
      opts.forEach(o => {
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = o;
        b.classList.toggle('on', String(o) === String(input.value));
        b.addEventListener('click', () => {
          input.value = o;
          seg.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
          schedulePreview();
        });
        seg.appendChild(b);
      });
      wrap.appendChild(seg);
      wrap.appendChild(input);
    } else if (cfg.type === 'hex'){
      input = document.createElement('input');
      input.type = 'color';
      input.value = defaultsFor(cfg);
      input.dataset.key = key;
      wrap.appendChild(input);
    } else if (cfg.type === 'integer'){
      input = document.createElement('input');
      input.type = 'range';
      input.min = cfg.min !== undefined ? cfg.min : 0;
      input.max = cfg.max !== undefined ? cfg.max : 10;
      input.step = 1;
      input.value = defaultsFor(cfg);
      input.dataset.key = key;
      wrap.appendChild(input);
    } else {
      input = document.createElement('input');
      input.type = 'text';
      input.value = defaultsFor(cfg);
      input.placeholder = cfg.type || 'value';
      input.dataset.key = key;
      wrap.appendChild(input);
    }
    input.addEventListener('input', () => { syncVal(wrap, cfg, input); schedulePreview(); });
    syncVal(wrap, cfg, input);
    if (cfg.definition){
      const d = document.createElement('div');
      d.className = 'desc';
      d.textContent = cfg.definition;
      wrap.appendChild(d);
    }
    return wrap;
  }
  function renderInspector(){
    const body = $('insp-body');
    body.innerHTML = '';
    const queries = (schema && schema.queries) || {};
    const keys = Object.keys(queries);
    if (!keys.length){
      body.innerHTML = '<div class="hint">This wallpaper has no tunable queries.<br>Launch it as-is.</div>';
    } else {
      const gl = document.createElement('div');
      gl.className = 'group-label';
      gl.textContent = 'Live queries';
      body.appendChild(gl);
      keys.forEach(k => body.appendChild(field(k, queries[k])));
    }
    $('reset').disabled = false;
    $('random').disabled = false;
    $('launch').disabled = false;
    $('delete').classList.remove('hidden');
    updatePreview();
  }
  function clearInspector(){
    selected = null; schema = null;
    $('insp-title').textContent = 'Nothing selected';
    $('insp-sub').textContent = 'Pick a wallpaper to tune it live';
    $('insp-body').innerHTML = '<div class="hint">Select a wallpaper on the left.<br>Its controls appear here and update the preview instantly.</div>';
    $('reset').disabled = true; $('random').disabled = true; $('launch').disabled = true;
    $('delete').classList.add('hidden');
    cards.forEach(c => c.classList.remove('selected'));
  }
  async function select(name){
    selected = name;
    cards.forEach((c, n) => c.classList.toggle('selected', n === name));
    $('insp-title').textContent = name;
    schema = await api().get_query_schema(name);
    const n = Object.keys((schema && schema.queries) || {}).length;
    $('insp-sub').textContent = n ? n + ' live control' + (n === 1 ? '' : 's') : 'No queries defined';
    renderInspector();
  }

  /* ---------- library rendering (keyed, no iframe reloads) ---------- */
  function makeCard(wp){
    const card = document.createElement('div');
    card.className = 'card';
    card.dataset.name = wp.name;
    card.dataset.mtime = wp.mtime;
    const pv = document.createElement('div');
    pv.className = 'preview';
    const f = document.createElement('iframe');
    f.loading = 'lazy';
    f.src = base + '/' + encodeURIComponent(wp.name) + '/index.html?_v=' + wp.mtime;
    pv.appendChild(f);
    card.appendChild(pv);
    if (wp.has_queries){
      const chip = document.createElement('div');
      chip.className = 'chip';
      chip.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 17H5"/><path d="M19 7h-9"/><circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/></svg>';
      card.appendChild(chip);
    }
    const title = document.createElement('div');
    title.className = 'card-title';
    title.textContent = wp.name;
    card.appendChild(title);
    const play = document.createElement('button');
    play.className = 'play';
    play.title = 'Launch now';
    play.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z"/></svg>';
    play.addEventListener('click', e => { e.stopPropagation(); quickLaunch(wp.name); });
    card.appendChild(play);
    card.addEventListener('click', () => select(wp.name));
    return card;
  }
  function render(){
    const q = $('search').value.trim().toLowerCase();
    const mode = $('sort').value;
    let list = all.slice();
    if (mode === 'name-asc') list.sort((a, b) => a.name.localeCompare(b.name));
    if (mode === 'name-desc') list.sort((a, b) => b.name.localeCompare(a.name));
    if (mode === 'newest') list.sort((a, b) => b.mtime - a.mtime);
    const shown = list.filter(w => w.name.toLowerCase().includes(q));

    const wanted = new Set(shown.map(w => w.name));
    cards.forEach((c, n) => { if (!wanted.has(n)){ c.remove(); cards.delete(n); } });
    shown.forEach((wp, i) => {
      let c = cards.get(wp.name);
      if (!c){ c = makeCard(wp); cards.set(wp.name, c); grid.appendChild(c); }
      else if (Number(c.dataset.mtime) !== wp.mtime){
        c.dataset.mtime = wp.mtime;
        setSrc(wp.name, selected === wp.name ? buildQuery() : null);
      }
      c.style.order = i;
      c.classList.toggle('selected', selected === wp.name);
    });

    $('empty').classList.toggle('hidden', all.length !== 0);
    $('nomatch').classList.toggle('hidden', !(all.length && !shown.length));
    grid.classList.toggle('hidden', !shown.length);
    if (selected && !all.some(w => w.name === selected)) clearInspector();
  }
  async function load(force){
    const list = await api().list_wallpapers();
    const s = JSON.stringify(list.map(w => w.name + ':' + w.has_queries + ':' + w.mtime));
    all = list;
    if (force || s !== signature){ signature = s; render(); }
    else render();
  }

  /* ---------- settings ---------- */
  function showSettings(s){
    $('autostart').checked = s.autostart;
    $('startup-info').textContent = s.last
      ? 'Sets your last launched wallpaper when you sign in: ' + s.last
      : 'Sets your last launched wallpaper when you sign in. Launch one first.';
  }
  const settingsOpen = () => !$('settings').classList.contains('hidden');
  async function toggleSettings(open){
    if (open) showSettings(await api().get_settings());
    $('settings').classList.toggle('hidden', !open);
    $('main').classList.toggle('hidden', open);
    $('settings-btn').querySelector('svg').style.display = open ? 'none' : '';
    $('settings-label').textContent = open ? '← Library' : 'Settings';
  }
  $('settings-btn').addEventListener('click', () => toggleSettings(!settingsOpen()));
  $('autostart').addEventListener('change', async () => {
    const r = await api().set_autostart($('autostart').checked);
    if (r.error){ toast('Could not save: ' + r.error); showSettings(await api().get_settings()); }
    else { showSettings(r); toast(r.autostart ? 'Starts with Windows' : 'No longer starts with Windows'); }
  });

  /* ---------- launch ---------- */
  async function quickLaunch(name){
    let queries;
    if (selected === name) queries = buildQuery();
    else queries = defaultsQuery(await api().get_query_schema(name));
    toast('Launching ' + name + '…');
    const r = await api().launch(name, queries);
    if (r.error) toast('Launch failed: ' + r.error);
  }
  $('launch').addEventListener('click', () => { if (selected) quickLaunch(selected); });

  /* ---------- reset / random ---------- */
  $('reset').addEventListener('click', () => { if (selected){ renderInspector(); toast('Reset to defaults'); } });
  $('random').addEventListener('click', () => {
    if (!selected) return;
    const queries = (schema && schema.queries) || {};
    document.querySelectorAll('#insp-body [data-key]').forEach(el => {
      const cfg = queries[el.dataset.key] || {};
      const opts = optionsFor(cfg);
      if (opts) el.value = opts[Math.floor(Math.random() * opts.length)];
      else if (cfg.type === 'hex') el.value = '#' + Math.floor(Math.random() * 0xffffff).toString(16).padStart(6, '0');
      else if (cfg.type === 'integer'){
        const mn = cfg.min !== undefined ? cfg.min : 0, mx = cfg.max !== undefined ? cfg.max : 10;
        el.value = Math.floor(mn + Math.random() * (mx - mn + 1));
      }
      el.dispatchEvent(new Event('input'));
      const seg = el.parentElement.querySelector('.seg');
      if (seg) seg.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.textContent === String(el.value)));
    });
    toast('Randomized');
  });

  /* ---------- delete + undo ---------- */
  $('delete').addEventListener('click', async () => {
    if (!selected) return;
    const name = selected;
    const r = await api().delete_wallpaper(name);
    if (r.error){ toast('Delete failed: ' + r.error); return; }
    clearInspector();
    await load(true);
    toast('Deleted "' + name + '"', { label: 'Undo', fn: async () => {
      const u = await api().undo_delete(r.token, r.name);
      if (u.error) toast('Restore failed: ' + u.error);
      else { toast('Restored "' + u.restored + '"'); await load(true); }
    }});
  });

  /* ---------- zip import ---------- */
  function handleInstall(r){
    if (r.cancelled) return;
    if (r.errors && r.errors.length) toast('Import failed: ' + r.errors[0]);
    if (r.installed && r.installed.length){
      toast('Installed ' + r.installed.length + ' wallpaper' + (r.installed.length === 1 ? '' : 's'));
      load(true);
    }
    refreshDiag();
  }
  $('download').addEventListener('click', async () => handleInstall(await api().install_zip_dialog()));

  let dragDepth = 0;
  window.addEventListener('dragenter', e => {
    if (![...e.dataTransfer.types].includes('Files')) return;
    e.preventDefault(); dragDepth++; $('dropzone').classList.add('on');
  });
  window.addEventListener('dragover', e => e.preventDefault());
  window.addEventListener('dragleave', () => { if (--dragDepth <= 0){ dragDepth = 0; $('dropzone').classList.remove('on'); } });
  window.addEventListener('drop', async e => {
    e.preventDefault(); dragDepth = 0; $('dropzone').classList.remove('on');
    const file = [...e.dataTransfer.files].find(f => /\.zip$/i.test(f.name));
    if (!file){ toast('Drop a .zip archive to install a wallpaper'); return; }
    toast('Installing ' + file.name + '…');
    const buf = new Uint8Array(await file.arrayBuffer());
    let bin = ''; const CH = 0x8000;
    for (let i = 0; i < buf.length; i += CH) bin += String.fromCharCode.apply(null, buf.subarray(i, i + CH));
    handleInstall(await api().install_zip_b64(file.name, btoa(bin)));
  });

  /* ---------- toolbar ---------- */
  $('search').addEventListener('input', render);
  $('sort').addEventListener('change', render);
  $('clearsearch').addEventListener('click', () => { $('search').value = ''; render(); });
  /* ---------- keyboard ---------- */
  document.addEventListener('keydown', e => {
    if (settingsOpen()){ if (e.key === 'Escape') toggleSettings(false); return; }
    const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName);
    if (e.key === '/' && !typing){ e.preventDefault(); $('search').focus(); }
    else if (e.key === 'Escape'){
      if (document.activeElement === $('search')){ $('search').value = ''; render(); $('search').blur(); }
      else clearInspector();
    }
    else if (e.key === 'Enter' && !typing && selected) quickLaunch(selected);
  });

  /* ---------- diagnostics ---------- */
  async function refreshDiag(){
    if ($('diag').open) $('diag-pre').textContent = JSON.stringify(await api().get_diagnostics(), null, 2);
  }
  $('diag').addEventListener('toggle', refreshDiag);

  /* ---------- boot (wait for pywebview bridge) ---------- */
  async function boot(){
    if (booted) return;
    booted = true;
    base = await api().get_preview_url();
    $('rootpath').textContent = await api().get_root_path();
    await load(true);
    setInterval(() => { load(false).catch(() => {}); }, 1500);
  }
  if (window.pywebview && window.pywebview.api) boot();
  else window.addEventListener('pywebviewready', boot, { once: true });
  setTimeout(() => { if (window.pywebview && window.pywebview.api) boot(); }, 600);
</script>
</body>
</html>
"""


def config_html():
    """Point the library page to fonts/GeistPixel.ttf.

    The font is served separately: embedding it makes the page too big for WebView2.
    """
    fonts = RES_DIR / "fonts"
    if not (fonts / "GeistPixel.ttf").is_file():
        if sys.stdout:
            print(f"Font not found, using the system font: {fonts / 'GeistPixel.ttf'}")
        return CONFIG_HTML
    face = ('@font-face{font-family:"GeistPixel";'
            f'src:url("http://127.0.0.1:{serve(fonts)}/GeistPixel.ttf") format("truetype");}}')
    return CONFIG_HTML.replace("<style>", "<style>\n  " + face, 1)


def main():
    try:
        args = sys.argv[1:]
        if args == ["--startup"]:
            last = load_settings().get("last")
            if not last:
                return
            for _ in range(60):  # wait until the Windows desktop exists
                if user32.FindWindowW("Progman", None):
                    break
                time.sleep(1)
            time.sleep(3)
            args = [last["name"]] + [f"{k}={v}" for k, v in last.get("queries", {}).items()]

        if not args:
            apply_autostart_default()
            window = webview.create_window(
                "CoCoMotion — Wallpaper Library",
                html=config_html(),
                js_api=api,
                width=1060,
                height=680,
                min_size=(860, 520),
                resizable=True,
                background_color="#131315",
            )
            api.bind_window(window)
            webview.start(debug=False)
            return

        started = time.time_ns()
        wallpaper_name = args[0]
        file = DATA_DIR / "wallpapers" / wallpaper_name / "index.html"
        if not file.is_file():
            sys.exit(f"Can't find wallpaper: {wallpaper_name}")
        queries = dict(arg.split('=', 1) for arg in args[1:] if '=' in arg)
        options = "&".join(f"{k}={quote(str(v))}" for k, v in queries.items())

        url = f"http://127.0.0.1:{serve(file.parent)}/{quote(file.name)}"
        if options:
            url += "?" + options

        window = webview.create_window("CoCoMotion wallpaper", url, frameless=True,
                                       background_color="#000000")
        state = {"replaced": False}
        try:
            webview.start(run_wallpaper, (window, started, state))
        finally:
            if not state["replaced"]:
                restore_wallpaper()

    except KeyboardInterrupt:
        sys.exit(0)


prepare_data_dir()
api = ConfigApi()

if __name__ == "__main__":
    main()