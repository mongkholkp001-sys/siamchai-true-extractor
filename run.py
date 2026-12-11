"""
Customer Data Hub - Siamchai & True Unified Extractor
Main Server Entry Point
"""

import sys
import os
import re
import socket
import shutil
import subprocess
import webbrowser
import threading
import time
import uvicorn

# Ensure utf-8 output on Windows
try:
    if sys.stdout and getattr(sys.stdout, "encoding", None) != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

EXE_VERSION = "2026.12.11.1"
PORT = int(os.environ.get("PORT", 8088))


def _parse_version(ver_str: str):
    """Safely parses version string (stripping UTF-8 BOM/whitespace) into numeric tuple for reliable comparison."""
    clean = str(ver_str or "").lstrip("\ufeff").strip()
    nums = re.findall(r"\d+", clean)
    if not nums:
        return (0,)
    return tuple(int(n) for n in nums)


def _is_port_in_use(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.8)
            return s.connect_ex(("127.0.0.1", port)) == 0
    except Exception:
        return False


def _get_running_local_version(port: int) -> str:
    try:
        import urllib.request
        import json
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/client/version", timeout=2.0) as r:
            if r.status == 200:
                data = json.loads(r.read().decode("utf-8"))
                return str(data.get("version") or "").strip()
    except Exception:
        pass
    return ""


def _kill_port_listener_windows(port: int):
    """Kills an older process listening on the target port on Windows (excluding current PID and parent bootloader PID)."""
    if os.name != "nt":
        return
    try:
        my_pid = os.getpid()
        parent_pid = os.getppid()
        out = subprocess.check_output(f'netstat -ano | findstr ":{port} "', shell=True, text=True, errors="ignore")
        pids = set()
        for line in out.splitlines():
            if "LISTENING" in line.upper():
                parts = line.split()
                if parts and parts[-1].isdigit():
                    pid = int(parts[-1])
                    if pid not in (0, my_pid, parent_pid):
                        pids.add(pid)
        for pid in pids:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if pids:
            time.sleep(1.2)
    except Exception:
        pass


def handle_existing_instance():
    """
    If port 8088 is already listening:
    - If same or newer version is already running -> open browser immediately to http://localhost:8088 (never crash/vanish!)
    - If an older version is running -> cleanly stop old instance so this new version takes over!
    Returns True if we should exit (because latest instance is already running and browser was opened).
    """
    if os.name != "nt" or os.environ.get("RENDER"):
        return False

    if not _is_port_in_use(PORT):
        return False

    running_ver = _get_running_local_version(PORT)
    if running_ver and _parse_version(running_ver) >= _parse_version(EXE_VERSION):
        url = f"http://localhost:{PORT}"
        print(f"[OK] ระบบเวอร์ชันล่าสุด (v{running_ver}) กำลังทำงานอยู่แล้วที่ {url}")
        print(f"[+] กำลังเปิดหน้าเว็บเบราว์เซอร์ให้ทันที: {url}")
        try:
            webbrowser.open(url)
        except Exception:
            pass
        time.sleep(2.5)
        return True

    # Older version (or hung server) is occupying port 8088 -> replace cleanly
    print(f"[*] พบโปรแกรมเวอร์ชันเก่ากำลังใช้งานพอร์ต {PORT} -> กำลังอัปเกรดเป็น v{EXE_VERSION}...")
    _kill_port_listener_windows(PORT)
    return False


def sync_code_from_cloud():
    """Checks central VPS for genuinely NEWER code bundle on startup and auto-updates."""
    if os.name != "nt":
        return
    try:
        import urllib.request
        import json
        import zipfile
        import io

        cloud_host = "http://119.10.137.52:8000"
        v_url = f"{cloud_host}/api/client/version"
        req = urllib.request.Request(v_url, headers={"User-Agent": "HubClient/2.0"})
        with urllib.request.urlopen(req, timeout=2.5) as r:
            if r.status != 200:
                return
            data = json.loads(r.read().decode("utf-8"))
            server_ver = str(data.get("version") or "").lstrip("\ufeff").strip()

        if not server_ver:
            return

        if _parse_version(server_ver) <= _parse_version(EXE_VERSION):
            return

        code_dir = r"C:\Siamchai_True_Hub\code"
        v_file = os.path.join(code_dir, "version.txt")
        local_ver = ""
        if os.path.exists(v_file):
            try:
                with open(v_file, "r", encoding="utf-8-sig") as f:
                    local_ver = f.read().strip()
            except Exception:
                pass

        if _parse_version(server_ver) > _parse_version(local_ver):
            print(f"[*] ตรวจพบการอัปเดตระบบอัตโนมัติจากคลาวด์ (v{server_ver})...")
            dl_url = f"{cloud_host}/api/client/download-code"
            req_dl = urllib.request.Request(dl_url, headers={"User-Agent": "HubClient/2.0"})
            with urllib.request.urlopen(req_dl, timeout=8) as dl_resp:
                if dl_resp.status == 200:
                    zdata = io.BytesIO(dl_resp.read())
                    os.makedirs(code_dir, exist_ok=True)
                    with zipfile.ZipFile(zdata) as z:
                        z.extractall(code_dir)
                    with open(v_file, "w", encoding="utf-8") as f:
                        f.write(server_ver)
                    print(f"[✓] อัปเดตระบบล่าสุดเรียบร้อยแล้ว (v{server_ver})")
    except Exception:
        pass


def open_browser():
    time.sleep(1.8)
    url = f"http://localhost:{PORT}"
    print(f"\n[+] กำลังเปิดเบราว์เซอร์อัตโนมัติ: {url}\n")
    try:
        webbrowser.open(url)
    except Exception:
        pass


class _ExternalBackendFinder:
    """
    Intercepts imports for 'backend' and 'backend.*' BEFORE PyInstaller's PyiFrozenImporter
    so cloud-synced code in C:\\Siamchai_True_Hub\\code genuinely overrides frozen EXE modules!
    """
    def __init__(self, code_root: str):
        self.code_root = os.path.abspath(code_root)

    def find_spec(self, fullname, path=None, target=None):
        if fullname == "backend" or fullname.startswith("backend."):
            import importlib.machinery
            search_paths = [self.code_root] if fullname == "backend" else [os.path.join(self.code_root, "backend")]
            return importlib.machinery.PathFinder.find_spec(fullname, search_paths, target)
        return None


if __name__ == "__main__":
    try:
        # 0. Check if already running BEFORE loading heavy backend
        if handle_existing_instance():
            sys.exit(0)

        # 1. Run cloud sync BEFORE importing backend
        sync_code_from_cloud()

        # 2. Priority path: ONLY use external dynamic code folder if strictly newer than this EXE_VERSION.
        #    Automatically remove any stale/older 'code' folder (e.g. old Nov 25 patch with BOM version.txt).
        exe_dir = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
        os.environ.pop("CDH_USE_EXTERNAL_CODE", None)
        active_code_dir = None

        for candidate_dir in [os.path.join(exe_dir, "code"), r"C:\Siamchai_True_Hub\code"]:
            if os.path.exists(candidate_dir):
                v_file = os.path.join(candidate_dir, "version.txt")
                c_ver = "0"
                if os.path.exists(v_file):
                    try:
                        with open(v_file, "r", encoding="utf-8-sig") as f:
                            c_ver = f.read().strip()
                    except Exception:
                        pass

                if _parse_version(c_ver) > _parse_version(EXE_VERSION) and os.path.exists(os.path.join(candidate_dir, "backend")):
                    os.environ["CDH_USE_EXTERNAL_CODE"] = candidate_dir
                    active_code_dir = candidate_dir
                    break
                else:
                    try:
                        shutil.rmtree(candidate_dir, ignore_errors=True)
                    except Exception:
                        pass

        BASE_DIR = os.path.dirname(os.path.abspath(__file__))
        sys.path.insert(0, BASE_DIR)

        if active_code_dir:
            # Put external code dir FIRST on sys.path AND hook sys.meta_path BEFORE PyiFrozenImporter!
            sys.path.insert(0, active_code_dir)
            sys.meta_path.insert(0, _ExternalBackendFinder(active_code_dir))

        from backend.app import app, get_lan_ip, APP_VERSION

        lan_ip = get_lan_ip()
        print("=" * 65)
        print(f"      SIAMCHAI & TRUECORP UNIFIED EXTRACTOR v{APP_VERSION}")
        print("=" * 65)
        print(f" [OK] เข้าใช้งานบนเครื่องนี้:    http://localhost:{PORT}")
        print(f" [OK] เข้าใช้งานผ่านมือถือ/LAN:  http://{lan_ip}:{PORT}")
        print("=" * 65)
        print(" * ชื่อผู้ใช้และรหัสผ่านเริ่มต้น: admin / password123")
        print(" * สามารถเปลี่ยนรหัสผ่านและบัญชีสยามชัย/ทรู ได้ที่เมนูตั้งค่า")
        print("=" * 65)

        if os.name == "nt" and not os.environ.get("RENDER"):
            threading.Thread(target=open_browser, daemon=True).start()
        uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")

    except Exception as fatal_err:
        print(f"\n[ERROR] เกิดข้อผิดพลาดขณะเปิดโปรแกรม: {fatal_err}")
        import traceback
        traceback.print_exc()
        if os.name == "nt":
            try:
                input("\nกดปุ่ม Enter เพื่อปิดหน้าต่างนี้...")
            except Exception:
                time.sleep(10)
