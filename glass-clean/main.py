"""Glass Clean — NAI metadata remover (pywebview front-end)."""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import threading
import time
import uuid

import webview
from webview.dom import DOMEventHandler
from PIL import Image, ImageGrab

import core

APP_NAME = "Glass Clean"
SETTINGS_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "GlassClean")
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "settings.json")
DEFAULTS = {
    "out_mode": "folder", "folder_name": "cleaned", "rename": "keep",
    "stealth_mode": "auto", "keep_icc": False, "scrub_rgb_lsb": False,
    "keep_mtime": False, "theme": "auto", "recursive": True, "custom_dir": "",
}


def resource(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def load_settings() -> dict:
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return {**DEFAULTS, **json.load(f)}
    except Exception:
        return dict(DEFAULTS)


def thumb_b64(path: str, size: int = 160) -> str:
    try:
        with Image.open(path) as im:
            im.thumbnail((size, size))
            im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=78)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return ""


class Api:
    def __init__(self):
        self.window: webview.Window | None = None
        self.items: dict[str, dict] = {}     # id -> {path, report}
        self.cancel = threading.Event()
        self.busy = False
        self.last_out_dir = ""

    # ---------- helpers ----------
    def _emit(self, event: str, payload):
        if self.window:
            js = f"window.onPy && window.onPy({json.dumps(event)}, {json.dumps(payload, ensure_ascii=False)})"
            try:
                self.window.evaluate_js(js)
            except Exception:
                pass

    def _add_paths(self, paths):
        settings = load_settings()
        files = core.collect_files(paths, settings.get("recursive", True),
                                   settings.get("folder_name") or "cleaned")
        cdir = settings.get("custom_dir") or ""
        if settings.get("out_mode") == "custom" and cdir:
            # don't re-import our own output when the save folder sits inside a scanned folder
            croot = os.path.normcase(os.path.abspath(cdir)) + os.sep
            files = [f for f in files if not os.path.normcase(os.path.abspath(f)).startswith(croot)]
        known = {os.path.normcase(os.path.abspath(v["path"])) for v in self.items.values()}
        files = [f for f in files if os.path.normcase(os.path.abspath(f)) not in known]
        self._emit("scan_start", {"count": len(files)})

        def work():
            for f in files:
                rep = core.inspect(f)
                fid = uuid.uuid4().hex[:10]
                self.items[fid] = {"path": f, "report": rep}
                d = rep.to_dict()
                d["id"] = fid
                d["thumb"] = thumb_b64(f)
                d["entries"] = [{**e, "value": e["value"][:3000]} for e in d["entries"]]
                if d["stealth"]:
                    d["stealth"]["text"] = d["stealth"]["text"][:6000]
                self._emit("item", d)
            self._emit("scan_done", {"count": len(files)})
        threading.Thread(target=work, daemon=True).start()
        return len(files)

    # ---------- exposed to JS ----------
    def get_settings(self):
        return load_settings()

    def save_settings(self, s: dict):
        os.makedirs(SETTINGS_DIR, exist_ok=True)
        merged = {**load_settings(), **(s or {})}
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=1)
        return merged

    def pick_files(self):
        types = ("Images (*.png;*.jpg;*.jpeg;*.webp)", "All files (*.*)")
        res = self.window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True, file_types=types)
        return self._add_paths(list(res or []))

    def pick_folder(self):
        res = self.window.create_file_dialog(webview.FileDialog.FOLDER)
        return self._add_paths(list(res or []))

    def pick_output_dir(self):
        cur = load_settings().get("custom_dir") or ""
        res = self.window.create_file_dialog(webview.FileDialog.FOLDER,
                                             directory=cur if os.path.isdir(cur) else "")
        if not res:
            return ""
        path = res[0] if isinstance(res, (list, tuple)) else res
        self.save_settings({"custom_dir": path})
        return path

    def add_paths(self, paths):
        return self._add_paths(list(paths or []))

    def paste(self):
        """Ctrl+V: accepts copied files or a raw bitmap from the clipboard."""
        try:
            data = ImageGrab.grabclipboard()
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        if isinstance(data, list):
            n = self._add_paths(data)
            return {"ok": True, "msg": f"파일 {n}개 추가"}
        if isinstance(data, Image.Image):
            d = os.path.join(os.path.expanduser("~"), "Pictures", "GlassClean")
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, f"clipboard_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.png")
            data.save(p, "PNG")
            self._add_paths([p])
            return {"ok": True, "msg": "클립보드 이미지 추가 (원본 메타데이터는 이미 없을 수 있음)"}
        return {"ok": False, "msg": "클립보드에 이미지가 없어요"}

    def remove_item(self, fid):
        self.items.pop(fid, None)
        return True

    def clear(self):
        if not self.busy:
            self.items.clear()
        return True

    def get_full_meta(self, fid):
        it = self.items.get(fid)
        if not it:
            return None
        rep = it["report"]
        return {"entries": rep.entries, "stealth": rep.stealth,
                "prompt": rep.prompt, "negative": rep.negative, "seed": rep.seed}

    def copy_text(self, text):
        # Use WebView clipboard from JS normally; this is a fallback via Tk-free method.
        try:
            import subprocess
            p = subprocess.Popen(["clip"], stdin=subprocess.PIPE, creationflags=0x08000000)
            p.communicate(text.encode("utf-16-le"))
            return True
        except Exception:
            return False

    def start(self, ids, settings):
        if self.busy:
            return False
        settings = self.save_settings(settings)
        opt = core.CleanOptions(keep_icc=bool(settings["keep_icc"]),
                                stealth_mode=settings["stealth_mode"],
                                scrub_rgb_lsb=bool(settings["scrub_rgb_lsb"]))
        out = core.OutputOptions(mode=settings["out_mode"], folder_name=settings["folder_name"],
                                 rename=settings["rename"], keep_mtime=bool(settings["keep_mtime"]),
                                 custom_dir=settings.get("custom_dir") or "")
        if out.mode == "custom" and not os.path.isdir(out.custom_dir):
            try:
                os.makedirs(out.custom_dir, exist_ok=True)
            except Exception:
                return False
        ids = [i for i in ids if i in self.items]
        self.cancel.clear()
        self.busy = True

        def work():
            ok = fail = 0
            saved = 0
            for n, fid in enumerate(ids):
                if self.cancel.is_set():
                    break
                it = self.items[fid]
                self._emit("progress", {"id": fid, "i": n, "total": len(ids), "state": "working"})
                try:
                    res = core.clean_file(it["path"], opt, out, n)
                    self.last_out_dir = os.path.dirname(res["dst"])
                    saved += res["before"] - res["after"]
                    if res["verified"]:
                        ok += 1
                    else:
                        fail += 1
                    if out.mode == "overwrite":
                        it["path"] = res["dst"]
                    self._emit("progress", {"id": fid, "i": n + 1, "total": len(ids),
                                            "state": "done" if res["verified"] else "warn",
                                            "dst": res["dst"], "leftovers": res["leftovers"],
                                            "before": res["before"], "after": res["after"]})
                except Exception as e:  # noqa: BLE001
                    fail += 1
                    self._emit("progress", {"id": fid, "i": n + 1, "total": len(ids),
                                            "state": "error", "msg": str(e)})
            self.busy = False
            self._emit("finished", {"ok": ok, "fail": fail, "cancelled": self.cancel.is_set(),
                                    "saved": saved, "out_dir": self.last_out_dir})
        threading.Thread(target=work, daemon=True).start()
        return True

    def stop(self):
        self.cancel.set()
        return True

    def open_output(self):
        if self.last_out_dir and os.path.isdir(self.last_out_dir):
            os.startfile(self.last_out_dir)
            return True
        return False

    def reveal(self, path):
        import subprocess
        if path and os.path.exists(path):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        return True


def bind_drop(window: webview.Window, api: Api):
    def on_drop(e):
        files = e.get("dataTransfer", {}).get("files", [])
        paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
        if paths:
            api.add_paths(paths)
    window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)


def main():
    api = Api()
    window = webview.create_window(
        APP_NAME, resource(os.path.join("ui", "index.html")), js_api=api,
        width=1120, height=760, min_size=(820, 560), background_color="#0b0d12",
    )
    api.window = window
    webview.start(bind_drop, (window, api), private_mode=False,
                  storage_path=os.path.join(SETTINGS_DIR, "webview"))


if __name__ == "__main__":
    main()
