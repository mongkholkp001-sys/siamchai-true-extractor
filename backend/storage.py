import os
import json
import re
import time
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

import sys
import shutil

if getattr(sys, "frozen", False):
    default_bundle = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    ext_code = os.environ.get("CDH_USE_EXTERNAL_CODE", "").strip()
    if ext_code and os.path.exists(os.path.join(ext_code, "static")):
        BUNDLE_DIR = ext_code
    else:
        BUNDLE_DIR = default_bundle
    desktop_dir = os.path.join(os.path.expanduser("~"), "Desktop")
    if os.path.abspath(exe_dir).lower() == os.path.abspath(desktop_dir).lower():
        BASE_DIR = r"C:\Siamchai_True_Hub"
    else:
        BASE_DIR = exe_dir
else:
    BUNDLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    BASE_DIR = BUNDLE_DIR

DATA_DIR = os.path.join(BASE_DIR, "data")
RESULTS_DIR = os.path.join(BASE_DIR, "results")
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
USERS_FILE = os.path.join(DATA_DIR, "users.json")
JOBS_FILE = os.path.join(DATA_DIR, "jobs_history.json")

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(RESULTS_DIR, exist_ok=True)

# Pre-populate default data from bundle if not existing
bundle_data = os.path.join(BUNDLE_DIR, "data")
if os.path.exists(bundle_data):
    if not os.path.exists(CONFIG_FILE) and os.path.exists(os.path.join(bundle_data, "config.json")):
        try:
            shutil.copy2(os.path.join(bundle_data, "config.json"), CONFIG_FILE)
        except Exception:
            pass
    if not os.path.exists(USERS_FILE) and os.path.exists(os.path.join(bundle_data, "users.json")):
        try:
            shutil.copy2(os.path.join(bundle_data, "users.json"), USERS_FILE)
        except Exception:
            pass

# Ensure fresh static files exist in BASE_DIR and C:\Siamchai_True_Hub
bundle_static = os.path.join(BUNDLE_DIR, "static")
for target_static_dir in [os.path.join(BASE_DIR, "static"), r"C:\Siamchai_True_Hub\static"]:
    try:
        os.makedirs(target_static_dir, exist_ok=True)
        if os.path.exists(bundle_static):
            for item in os.listdir(bundle_static):
                s_file = os.path.join(bundle_static, item)
                d_file = os.path.join(target_static_dir, item)
                if os.path.isfile(s_file):
                    if not os.path.exists(d_file) or os.path.getsize(s_file) != os.path.getsize(d_file) or os.path.getmtime(s_file) > os.path.getmtime(d_file):
                        shutil.copy2(s_file, d_file)
    except Exception:
        pass

DEFAULT_CONFIG = {
    # Web Dashboard Auth
    "web_username": "admin",
    "web_password": "password123",
    "auth_secret_token": "siamchai_true_secret_token_2026",
    
    # Siamchai Credentials
    "siamchai_username": "21015",
    "siamchai_password": "8777",
    
    # TrueCorp Credentials
    "true_username": "71114525",
    "true_password": "Slumzick999",
    
    # Crawler Settings
    "headless": True,
    "concurrency": True,
    "default_mode": "both", # "both", "siamchai", "true"
}

_CRED_SYNC_CACHE = {"ts": 0.0, "data": None}


def _get_cred_sync_key() -> str:
    import hashlib
    from backend.license_manager import MASTER_SIGNING_SECRET
    return hashlib.sha256(f"{MASTER_SIGNING_SECRET}:CRED_SYNC".encode("utf-8")).hexdigest()


def sync_credentials_from_central(force: bool = False) -> dict:
    """
    Pulls latest Siamchai & TrueCorp credentials from Central VPS (119.10.137.52:8000)
    so when Admin updates a password ONCE on their machine, ALL customer PCs update automatically!
    """
    # Only client PCs (Windows) pull from Central VPS; Central VPS (Linux) is the source of truth
    if os.name != "nt":
        return {}

    now = time.time()
    if not force and _CRED_SYNC_CACHE["data"] is not None and (now - _CRED_SYNC_CACHE["ts"] < 15.0):
        return _CRED_SYNC_CACHE["data"]

    try:
        import requests
        from backend.license_manager import CENTRAL_SERVER_URL
        r = requests.get(
            f"{CENTRAL_SERVER_URL}/api/client/credentials",
            headers={"X-Client-Key": _get_cred_sync_key()},
            timeout=2.5
        )
        if r.status_code == 200:
            d = r.json()
            if isinstance(d, dict) and d.get("status") == "ok":
                creds = {
                    "siamchai_username": str(d.get("siamchai_username") or "").strip(),
                    "siamchai_password": str(d.get("siamchai_password") or "").strip(),
                    "true_username": str(d.get("true_username") or "").strip(),
                    "true_password": str(d.get("true_password") or "").strip(),
                    "credentials_updated_at": str(d.get("updated_at") or "").strip(),
                }
                _CRED_SYNC_CACHE["ts"] = now
                _CRED_SYNC_CACHE["data"] = creds
                return creds
    except Exception:
        pass

    return _CRED_SYNC_CACHE["data"] or {}


def load_config(sync_central: bool = False):
    cfg = DEFAULT_CONFIG.copy()
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
                cfg.update(saved)
        except Exception:
            pass

    # 1. Auto-sync latest Siamchai/True credentials from Central VPS (if available)
    cloud_creds = sync_credentials_from_central(force=sync_central)
    changed_by_cloud = False
    if cloud_creds:
        if cloud_creds.get("siamchai_username") and cloud_creds.get("siamchai_password"):
            if cfg.get("siamchai_username") != cloud_creds["siamchai_username"] or cfg.get("siamchai_password") != cloud_creds["siamchai_password"]:
                cfg["siamchai_username"] = cloud_creds["siamchai_username"]
                cfg["siamchai_password"] = cloud_creds["siamchai_password"]
                cfg["siamchai_custom_override"] = True
                changed_by_cloud = True
        if cloud_creds.get("true_username") and cloud_creds.get("true_password"):
            if cfg.get("true_username") != cloud_creds["true_username"] or cfg.get("true_password") != cloud_creds["true_password"]:
                cfg["true_username"] = cloud_creds["true_username"]
                cfg["true_password"] = cloud_creds["true_password"]
                changed_by_cloud = True
        if changed_by_cloud:
            cfg["credentials_source"] = "central"
            if cloud_creds.get("credentials_updated_at"):
                cfg["credentials_updated_at"] = cloud_creds["credentials_updated_at"]
            try:
                with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, indent=2, ensure_ascii=False)
            except Exception:
                pass

    # 2. Legacy fallback ONLY if still stuck on very old hardcoded IDs (81151 / 21014 / empty) and cloud didn't supply newer creds
    sc_u_cur = str(cfg.get("siamchai_username") or "").strip()
    if not changed_by_cloud and sc_u_cur in ["81151", "21014", ""]:
        cfg["siamchai_username"] = DEFAULT_CONFIG["siamchai_username"]
        cfg["siamchai_password"] = DEFAULT_CONFIG["siamchai_password"]
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    # Read from environment variables if present (useful for Render / Docker / Cloud)
    for k in [
        "web_username", "web_password",
        "siamchai_username", "siamchai_password",
        "true_username", "true_password"
    ]:
        env_val = os.environ.get(k.upper()) or os.environ.get(k)
        if env_val:
            cfg[k] = env_val

    return cfg

def save_config(cfg):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        return True
    except Exception:
        return False

# ------------------ Multi-User Storage ------------------
def load_users():
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list) and len(data) > 0:
                    return data
        except Exception:
            pass

    # If users.json doesn't exist, initialize with default admin
    cfg = load_config()
    default_admin = {
        "username": cfg.get("web_username", "admin").strip(),
        "password": cfg.get("web_password", "password123").strip(),
        "role": "admin",
        "name": "ผู้ดูแลระบบ (Admin)",
        "created_at": int(time.time())
    }
    save_users([default_admin])
    return [default_admin]

def save_users(users_list):
    try:
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(users_list, f, indent=2, ensure_ascii=False)
        return True
    except Exception:
        return False

def get_user(username: str):
    users = load_users()
    for u in users:
        if u.get("username", "").strip().lower() == username.strip().lower():
            return u
    return None

def add_user(username: str, password: str, role: str = "member", name: str = "", expire_date: str = "", max_devices: int = 3):
    users = load_users()
    clean_u = username.strip()
    if not clean_u:
        raise ValueError("ชื่อผู้ใช้ต้องไม่ว่างเปล่า")
    if get_user(clean_u):
        raise ValueError(f"ชื่อผู้ใช้ '{clean_u}' มีอยู่ในระบบแล้ว")
    
    new_user = {
        "username": clean_u,
        "password": password.strip(),
        "role": role if role in ["admin", "member"] else "member",
        "name": name.strip() or clean_u,
        "expire_date": expire_date.strip() if expire_date else "", # YYYY-MM-DD or "" / "9999-12-31"
        "max_devices": max(1, int(max_devices or 3)),
        "disabled": False,
        "login_count": 0,
        "search_count": 0,
        "total_ids_searched": 0,
        "last_login_at": "",
        "last_used_at": "",
        "devices": [], # [{id, mac, ip, first_seen, last_seen, login_count}]
        "created_at": int(time.time())
    }
    users.append(new_user)
    save_users(users)
    return new_user

def set_user_disabled(username: str, disabled: bool) -> bool:
    users = load_users()
    clean_u = username.strip().lower()
    for u in users:
        if u.get("username", "").strip().lower() == clean_u:
            if u.get("role") == "admin":
                raise ValueError("ไม่สามารถปิดสิทธิ์บัญชีผู้ดูแลระบบ (Admin) ได้")
            u["disabled"] = bool(disabled)
            save_users(users)
            return True
    return False

def record_local_user_usage(username: str, event: str = "login", count: int = 1):
    users = load_users()
    clean_u = (username or "").strip().lower()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    changed = False
    for u in users:
        if u.get("username", "").strip().lower() == clean_u:
            if event == "login":
                u["login_count"] = int(u.get("login_count", 0)) + 1
                u["last_login_at"] = now_str
            elif event == "search":
                u["search_count"] = int(u.get("search_count", 0)) + 1
                u["total_ids_searched"] = int(u.get("total_ids_searched", 0)) + max(0, int(count))
                u["last_used_at"] = now_str
            changed = True
            break
    if changed:
        save_users(users)

def reset_user_devices(username: str):
    users = load_users()
    clean_u = username.strip().lower()
    for u in users:
        if u.get("username", "").strip().lower() == clean_u:
            u["devices"] = []
            save_users(users)
            return True
    return False

def update_user_details(username: str, name: str = None, expire_date: str = None, max_devices: int = None):
    users = load_users()
    clean_u = username.strip().lower()
    for u in users:
        if u.get("username", "").strip().lower() == clean_u:
            if name is not None:
                u["name"] = name.strip()
            if expire_date is not None:
                u["expire_date"] = expire_date.strip()
            if max_devices is not None:
                u["max_devices"] = max(1, int(max_devices))
            save_users(users)
            return True
    return False

def update_user_password(username: str, new_password: str):
    users = load_users()
    clean_u = username.strip().lower()
    found = False
    for u in users:
        if u.get("username", "").strip().lower() == clean_u:
            u["password"] = new_password.strip()
            found = True
            break
    if not found:
        raise ValueError(f"ไม่พบผู้ใช้ '{username}'")
    save_users(users)
    return True

def delete_user(username: str, current_admin: str):
    clean_u = username.strip().lower()
    if clean_u == current_admin.strip().lower():
        raise ValueError("ไม่สามารถลบบัญชีตัวเองที่กำลังใช้งานอยู่ได้")
    users = load_users()
    target_u = next((u for u in users if u.get("username", "").strip().lower() == clean_u), None)
    if not target_u:
        raise ValueError(f"ไม่พบผู้ใช้ '{username}'")
    # Only enforce >=1 admin check when deleting an admin account (NEVER block deleting a member!)
    if target_u.get("role") == "admin":
        admin_count = sum(1 for u in users if u.get("role") == "admin" and u.get("username", "").strip().lower() != clean_u)
        if admin_count < 1:
            raise ValueError("ไม่สามารถลบได้ เนื่องจากต้องมี Admin อย่างน้อย 1 บัญชีในระบบ")

    new_users = [u for u in users if u.get("username", "").strip().lower() != clean_u]
    save_users(new_users)
    return True

# ------------------ Persistent Job History (Auto-retain 3 days) ------------------
import threading
from datetime import datetime

_history_lock = threading.RLock()
JOBS_BACKUP_FILE = os.path.join(DATA_DIR, "jobs_history.json.bak")

def load_jobs_history() -> dict:
    with _history_lock:
        for target_path in [JOBS_FILE, JOBS_BACKUP_FILE]:
            if os.path.exists(target_path):
                try:
                    with open(target_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        if isinstance(data, dict) and data:
                            return data
                except Exception:
                    pass
        return {}

def save_jobs_history(jobs_dict: dict) -> bool:
    with _history_lock:
        try:
            # Prevent wiping existing jobs if incoming dict is empty
            if not jobs_dict and os.path.exists(JOBS_FILE):
                try:
                    if os.path.getsize(JOBS_FILE) > 10:
                        return False
                except Exception:
                    pass

            temp_file = JOBS_FILE + ".tmp"
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(jobs_dict, f, indent=2, ensure_ascii=False)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except Exception:
                    pass

            # Atomic replace
            os.replace(temp_file, JOBS_FILE)

            # Keep backup copy
            try:
                shutil.copy2(JOBS_FILE, JOBS_BACKUP_FILE)
            except Exception:
                pass

            return True
        except Exception as e:
            print(f"Error saving jobs history: {e}")
            return False

def recover_jobs_from_results(jobs_dict: dict, max_age_days: int = 3) -> dict:
    """
    Auto-scan RESULTS_DIR to recover all completed Excel files from today and past 3 days,
    ensuring no history is ever lost even if jobs_history.json was cleared or reset.
    """
    if not os.path.exists(RESULTS_DIR):
        return jobs_dict

    now = time.time()
    cutoff = now - (max_age_days * 86400)

    try:
        # Group result files by (user, timestamp_str)
        file_groups = {}
        for fname in os.listdir(RESULTS_DIR):
            if not fname.endswith(".xlsx") or fname.startswith("~$"):
                continue
            fpath = os.path.join(RESULTS_DIR, fname)
            if not os.path.isfile(fpath):
                continue
            try:
                mtime = os.path.getmtime(fpath)
            except Exception:
                mtime = now
            if mtime < cutoff:
                continue

            # Pattern A: combined_{user}_{YYYYMMDD_HHMMSS}.xlsx
            m = re.match(r"^(combined|siamchai|true)_(.+)_(\d{8}_\d{6})\.xlsx$", fname, re.IGNORECASE)
            if m:
                ftype = m.group(1).lower()
                user = m.group(2)
                ts_str = m.group(3)
                key = (user, ts_str)
                if key not in file_groups:
                    file_groups[key] = {"user": user, "ts_str": ts_str, "mtime": mtime}
                file_groups[key][ftype] = fpath
                continue

            # Pattern B: {prefix}_{YYYYMMDD_HHMMSS}.xlsx
            m2 = re.match(r"^([a-zA-Z0-9_\-]+)_(\d{8}_\d{6})\.xlsx$", fname)
            if m2:
                prefix = m2.group(1)
                ts_str = m2.group(2)
                user = "admin"
                low_p = prefix.lower()
                ftype = "combined" if ("combined" in low_p or "unified" in low_p) else ("siamchai" if "siamchai" in low_p else "true")
                key = (f"{prefix}_{user}", ts_str)
                if key not in file_groups:
                    file_groups[key] = {"user": user, "ts_str": ts_str, "mtime": mtime}
                file_groups[key][ftype] = fpath

        # Find existing registered paths
        existing_comb_paths = set()
        for jdata in jobs_dict.values():
            for k in ["combined_excel_path", "sc_excel_path", "tr_excel_path"]:
                p = jdata.get(k)
                if p:
                    existing_comb_paths.add(os.path.normpath(p))

        for (user, ts_str), g in file_groups.items():
            comb_path = g.get("combined")
            sc_path = g.get("siamchai")
            tr_path = g.get("true")

            # Check if any path is already known
            if any(p and os.path.normpath(p) in existing_comb_paths for p in [comb_path, sc_path, tr_path]):
                continue

            try:
                dt = datetime.strptime(ts_str, "%Y%m%d_%H%M%S")
                created_ts = dt.timestamp()
            except Exception:
                created_ts = g["mtime"]

            try:
                created_time_str = time.strftime("%d/%m/%Y %H:%M:%S", time.localtime(created_ts))
            except Exception:
                created_time_str = ts_str

            has_sc = bool(sc_path)
            has_tr = bool(tr_path)
            has_comb = bool(comb_path)
            if (has_sc and has_tr) or has_comb:
                mode = "both"
            elif has_sc:
                mode = "siamchai"
            else:
                mode = "true"

            total = 0
            check_file = comb_path or sc_path or tr_path
            if check_file and os.path.exists(check_file):
                try:
                    wb = openpyxl.load_workbook(check_file, read_only=True)
                    ws = wb.active
                    total = max(0, ws.max_row - 1)
                    wb.close()
                except Exception:
                    total = 0

            job_id = f"job_{int(created_ts)}_{user}"
            suffix = 1
            base_jid = job_id
            while job_id in jobs_dict:
                job_id = f"{base_jid}_{suffix}"
                suffix += 1

            jobs_dict[job_id] = {
                "job_id": job_id,
                "user": user,
                "job_name": f"recovered_{user}",
                "mode": mode,
                "status": "done",
                "queue_position": 0,
                "total": total,
                "cids": [],
                "headless": True,
                "sc_status": "done" if (has_sc or has_comb) else "idle",
                "sc_current_index": total,
                "sc_current_cid": "",
                "sc_results": {},
                "sc_excel_path": sc_path,
                "sc_error": None,
                "tr_status": "done" if (has_tr or has_comb) else "idle",
                "tr_current_index": total,
                "tr_current_cid": "",
                "tr_results": {},
                "tr_excel_path": tr_path,
                "tr_error": None,
                "combined_excel_path": comb_path,
                "logs": ["📁 บันทึกประวัติไฟล์งานดาวน์โหลดจากเซิร์ฟเวอร์"],
                "created_at": created_ts,
                "created_time_str": created_time_str,
                "start_time": created_ts,
                "end_time": created_ts,
                "stop_requested": False
            }
    except Exception as e:
        print(f"Error recovering jobs from results: {e}")

    return jobs_dict

def cleanup_old_jobs(jobs_dict: dict, max_age_days: int = 3) -> dict:
    """
    Purge jobs and generated Excel files strictly older than max_age_days (3 days / 72 hours).
    Never purges jobs with invalid/missing timestamps!
    """
    now = time.time()
    cutoff = now - (max_age_days * 86400)
    cleaned = {}
    changed = False

    for job_id, job_data in jobs_dict.items():
        created_at = job_data.get("created_at")
        # Only purge if created_at is a strictly positive number older than cutoff
        if isinstance(created_at, (int, float)) and created_at > 0 and created_at < cutoff:
            changed = True
            for fkey in ["sc_excel_path", "tr_excel_path", "combined_excel_path"]:
                fpath = job_data.get(fkey)
                if fpath and os.path.exists(fpath):
                    try:
                        os.remove(fpath)
                    except Exception:
                        pass
        else:
            cleaned[job_id] = job_data

    # Also clean orphaned Excel files in results folder strictly older than cutoff
    if os.path.exists(RESULTS_DIR):
        try:
            for fname in os.listdir(RESULTS_DIR):
                if fname.endswith(".xlsx") and not fname.startswith("~$"):
                    fpath = os.path.join(RESULTS_DIR, fname)
                    if os.path.isfile(fpath):
                        mtime = os.path.getmtime(fpath)
                        if mtime > 0 and mtime < cutoff:
                            try:
                                os.remove(fpath)
                            except Exception:
                                pass
        except Exception:
            pass

    if changed:
        save_jobs_history(cleaned)

    return cleaned

def parse_cids_from_text(text: str):
    """Extract 13-digit Thai national IDs or numbers from text"""
    if not text:
        return []
    lines = text.strip().splitlines()
    cids = []
    for line in lines:
        cleaned = re.sub(r"[^\d]", "", line.strip())
        if cleaned:
            cids.append(cleaned)
    return cids

def parse_excel_cids(file_path: str):
    """Read first column from Excel or CSV file"""
    cids = []
    if not os.path.exists(file_path):
        return cids

    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".csv":
        try:
            with open(file_path, "r", encoding="utf-8-sig") as f:
                for line in f:
                    parts = line.strip().split(",")
                    if parts:
                        v = re.sub(r"[^\d]", "", parts[0].strip())
                        if v and len(v) >= 10:
                            cids.append(v)
            return cids
        except Exception:
            pass

    try:
        wb = openpyxl.load_workbook(file_path, data_only=True)
        ws = wb.active
        for row in ws.iter_rows(min_row=1, max_col=1, values_only=True):
            val = row[0]
            if val is not None:
                cleaned = re.sub(r"[^\d]", "", str(val).strip())
                if cleaned and len(cleaned) >= 10:
                    cids.append(cleaned)
    except Exception as e:
        print(f"Error parsing Excel CIDs: {e}")

    return cids

def save_combined_results_to_excel(results, job_name="unified_extract"):
    """
    Save multi-platform results to a beautifully formatted Excel file with 3 sheets:
    1. สรุปรวม (Unified Summary)
    2. สยามชัย (Siamchai 17 Columns)
    3. ทรู (True Pre-Verify)
    """
    from datetime import datetime
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = re.sub(r"[^\w\-]", "_", job_name)
    filename = f"{safe_name}_{timestamp}.xlsx"
    filepath = os.path.join(RESULTS_DIR, filename)

    wb = openpyxl.Workbook()
    # Remove default sheet
    wb.remove(wb.active)

    # Styles
    header_fill_blue = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    header_fill_purple = PatternFill(start_color="6B21A8", end_color="6B21A8", fill_type="solid")
    header_fill_red = PatternFill(start_color="991B1B", end_color="991B1B", fill_type="solid")
    header_font = Font(name="Tahoma", size=10, bold=True, color="FFFFFF")
    data_font = Font(name="Tahoma", size=9)
    border_thin = Border(
        left=Side(style="thin", color="E2E8F0"),
        right=Side(style="thin", color="E2E8F0"),
        top=Side(style="thin", color="E2E8F0"),
        bottom=Side(style="thin", color="E2E8F0")
    )

    # ---------------- SHEET 1: สรุปรวม (Summary) ----------------
    ws1 = wb.create_sheet(title="สรุปรวม")
    headers1 = [
        "ลำดับ", "เลขบัตรที่ใช้ค้นหา", "ชื่อ-นามสกุล", "สถานะสยามชัย",
        "เบอร์โทรผู้เช่าซื้อ (สยามชัย)", "จำนวนเบอร์ทรูทั้งหมด", "รายการเบอร์ทรูทั้งหมดที่พบ", "เบอร์ทรูเฉพาะ Active",
        "เลขบัตรผู้ค้ำ", "ชื่อผู้ค้ำ", "เบอร์โทรผู้ค้ำ", "ที่อยู่ปัจจุบัน", "ที่ทำงาน"
    ]
    ws1.append(headers1)
    for col_idx in range(1, len(headers1) + 1):
        cell = ws1.cell(1, col_idx)
        cell.fill = header_fill_blue
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for idx, r in enumerate(results, 1):
        cid = r.get("cid", "")
        sc = r.get("siamchai", {})
        tr = r.get("true", {})

        row_vals = [
            idx,
            f"'{cid}" if cid else "",
            sc.get("ชื่อ-นามสกุล") or tr.get("name", ""),
            sc.get("สถานะ", "-"),
            sc.get("เบอร์โทรผู้เช่าซื้อ", "-"),
            tr.get("total_count", tr.get("count", 0)),
            tr.get("all_phones", "-"),
            tr.get("active_phones", "-"),
            sc.get("เลขบัตรประชาชนผู้ค้ำ", "-"),
            sc.get("ชื่อ-นามสกุลผู้ค้ำ", "-"),
            sc.get("เบอร์โทรผู้ค้ำ", "-"),
            sc.get("ที่อยู่ปัจจุบันผู้เช่าซื้อ", "-"),
            sc.get("ที่อยู่ที่ทำงานผู้เช่าซื้อ", "-"),
        ]
        ws1.append(row_vals)
        for c in range(1, len(row_vals) + 1):
            cell = ws1.cell(idx + 1, c)
            cell.font = data_font
            cell.border = border_thin
            if c in [1, 2, 4, 6]:
                cell.alignment = Alignment(horizontal="center", vertical="center")

    # ---------------- SHEET 2: สยามชัย (17 คอลัมน์) ----------------
    ws2 = wb.create_sheet(title="สยามชัย")
    headers2 = [
        "ลำดับ", "เลขบัตรที่ใช้ค้นหา", "ชื่อ-นามสกุล", "สถานะ",
        "เลขบัตรประชาชนผู้เช่าซื้อ", "ชื่อ-นามสกุลผู้เช่าซื้อ", "เบอร์โทรผู้เช่าซื้อ",
        "ที่อยู่ตามบัตรประชาชนผู้เช่าซื้อ", "ที่อยู่ปัจจุบันผู้เช่าซื้อ",
        "ที่อยู่ที่ทำงานผู้เช่าซื้อ", "เบอร์โทรที่ทำงาน", "ตำแหน่ง",
        "เลขบัตรประชาชนผู้ค้ำ", "ชื่อ-นามสกุลผู้ค้ำ", "เบอร์โทรผู้ค้ำ",
        "ความสัมพันธ์", "ที่อยู่ผู้ค้ำ", "ที่ทำงานผู้ค้ำ"
    ]
    ws2.append(headers2)
    for col_idx in range(1, len(headers2) + 1):
        cell = ws2.cell(1, col_idx)
        cell.fill = header_fill_purple
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for idx, r in enumerate(results, 1):
        sc = r.get("siamchai", {})
        cid = r.get("cid", "")
        row_vals = [
            idx,
            f"'{cid}" if cid else "",
            sc.get("ชื่อ-นามสกุล", "-"),
            sc.get("สถานะ", "-"),
            sc.get("เลขบัตรประชาชนผู้เช่าซื้อ", "-"),
            sc.get("ชื่อ-นามสกุลผู้เช่าซื้อ", "-"),
            sc.get("เบอร์โทรผู้เช่าซื้อ", "-"),
            sc.get("ที่อยู่ตามบัตรประชาชนผู้เช่าซื้อ", "-"),
            sc.get("ที่อยู่ปัจจุบันผู้เช่าซื้อ", "-"),
            sc.get("ที่อยู่ที่ทำงานผู้เช่าซื้อ", "-"),
            sc.get("เบอร์โทรที่ทำงาน", "-"),
            sc.get("ตำแหน่ง", "-"),
            sc.get("เลขบัตรประชาชนผู้ค้ำ", "-"),
            sc.get("ชื่อ-นามสกุลผู้ค้ำ", "-"),
            sc.get("เบอร์โทรผู้ค้ำ", "-"),
            sc.get("ความสัมพันธ์", "-"),
            sc.get("ที่อยู่ผู้ค้ำ", "-"),
            sc.get("ที่ทำงานผู้ค้ำ", "-"),
        ]
        ws2.append(row_vals)
        for c in range(1, len(row_vals) + 1):
            cell = ws2.cell(idx + 1, c)
            cell.font = data_font
            cell.border = border_thin
            if c in [1, 2, 4]:
                cell.alignment = Alignment(horizontal="center", vertical="center")

    # ---------------- SHEET 3: ทรู (True Pre-Verify) ----------------
    ws3 = wb.create_sheet(title="ทรู")
    headers3 = [
        "ลำดับ", "เลขบัตรที่ใช้ค้นหา", "สถานะการดึง", "จำนวนเบอร์ทั้งหมด",
        "รายการเบอร์โทรศัพท์ทั้งหมด", "เบอร์เฉพาะ Active", "รายการเบอร์โทรศัพท์ (พร้อมสถานะ)"
    ]
    ws3.append(headers3)
    for col_idx in range(1, len(headers3) + 1):
        cell = ws3.cell(1, col_idx)
        cell.fill = header_fill_red
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for idx, r in enumerate(results, 1):
        tr = r.get("true", {})
        cid = r.get("cid", "")
        row_vals = [
            idx,
            f"'{cid}" if cid else "",
            tr.get("status", "-"),
            tr.get("total_count", tr.get("count", 0)),
            tr.get("all_phones", "-"),
            tr.get("active_phones", "-"),
            tr.get("phone_details", "-"),
        ]
        ws3.append(row_vals)
        for c in range(1, len(row_vals) + 1):
            cell = ws3.cell(idx + 1, c)
            cell.font = data_font
            cell.border = border_thin
            if c in [1, 2, 3, 4]:
                cell.alignment = Alignment(horizontal="center", vertical="center")

    # Auto column width for all sheets
    for ws in [ws1, ws2, ws3]:
        for col in ws.columns:
            max_len = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                val_str = str(cell.value or "")
                if len(val_str) > max_len:
                    max_len = len(val_str)
            ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 45)

    wb.save(filepath)
    return filepath

def save_siamchai_results_to_excel(results, job_name="siamchai_extract"):
    """
    Save Siamchai 17-column results to a dedicated Excel file.
    """
    from datetime import datetime
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = re.sub(r"[^\w\-]", "_", job_name)
    filename = f"{safe_name}_{timestamp}.xlsx"
    filepath = os.path.join(RESULTS_DIR, filename)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "สยามชัย (17 คอลัมน์)"

    header_fill = PatternFill(start_color="6B21A8", end_color="6B21A8", fill_type="solid")
    header_font = Font(name="Tahoma", size=10, bold=True, color="FFFFFF")
    data_font = Font(name="Tahoma", size=9)
    border_thin = Border(
        left=Side(style="thin", color="E2E8F0"),
        right=Side(style="thin", color="E2E8F0"),
        top=Side(style="thin", color="E2E8F0"),
        bottom=Side(style="thin", color="E2E8F0")
    )

    headers = [
        "ลำดับ", "เลขบัตรที่ใช้ค้นหา", "ชื่อ-นามสกุล", "สถานะ",
        "เลขบัตรประชาชนผู้เช่าซื้อ", "ชื่อ-นามสกุลผู้เช่าซื้อ", "เบอร์โทรผู้เช่าซื้อ",
        "ที่อยู่ตามบัตรประชาชนผู้เช่าซื้อ", "ที่อยู่ปัจจุบันผู้เช่าซื้อ",
        "ที่อยู่ที่ทำงานผู้เช่าซื้อ", "เบอร์โทรที่ทำงาน", "ตำแหน่ง",
        "เลขบัตรประชาชนผู้ค้ำ", "ชื่อ-นามสกุลผู้ค้ำ", "เบอร์โทรผู้ค้ำ",
        "ความสัมพันธ์", "ที่อยู่ผู้ค้ำ", "ที่ทำงานผู้ค้ำ"
    ]
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(1, col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for idx, r in enumerate(results, 1):
        sc = r.get("siamchai", {})
        cid = r.get("cid", "")
        row_vals = [
            idx,
            f"'{cid}" if cid else "",
            sc.get("ชื่อ-นามสกุล", "-"),
            sc.get("สถานะ", "-"),
            sc.get("เลขบัตรประชาชนผู้เช่าซื้อ", "-"),
            sc.get("ชื่อ-นามสกุลผู้เช่าซื้อ", "-"),
            sc.get("เบอร์โทรผู้เช่าซื้อ", "-"),
            sc.get("ที่อยู่ตามบัตรประชาชนผู้เช่าซื้อ", "-"),
            sc.get("ที่อยู่ปัจจุบันผู้เช่าซื้อ", "-"),
            sc.get("ที่อยู่ที่ทำงานผู้เช่าซื้อ", "-"),
            sc.get("เบอร์โทรที่ทำงาน", "-"),
            sc.get("ตำแหน่ง", "-"),
            sc.get("เลขบัตรประชาชนผู้ค้ำ", "-"),
            sc.get("ชื่อ-นามสกุลผู้ค้ำ", "-"),
            sc.get("เบอร์โทรผู้ค้ำ", "-"),
            sc.get("ความสัมพันธ์", "-"),
            sc.get("ที่อยู่ผู้ค้ำ", "-"),
            sc.get("ที่ทำงานผู้ค้ำ", "-"),
        ]
        ws.append(row_vals)
        for c in range(1, len(row_vals) + 1):
            cell = ws.cell(idx + 1, c)
            cell.font = data_font
            cell.border = border_thin
            if c in [1, 2, 4]:
                cell.alignment = Alignment(horizontal="center", vertical="center")

    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val_str = str(cell.value or "")
            if len(val_str) > max_len:
                max_len = len(val_str)
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 45)

    wb.save(filepath)
    return filepath

def save_true_results_to_excel(results, job_name="true_extract"):
    """
    Save TrueCorp Active Number results to a dedicated Excel file.
    """
    from datetime import datetime
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = re.sub(r"[^\w\-]", "_", job_name)
    filename = f"{safe_name}_{timestamp}.xlsx"
    filepath = os.path.join(RESULTS_DIR, filename)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ทรู (เบอร์โทรทั้งหมด)"

    header_fill = PatternFill(start_color="991B1B", end_color="991B1B", fill_type="solid")
    header_font = Font(name="Tahoma", size=10, bold=True, color="FFFFFF")
    data_font = Font(name="Tahoma", size=9)
    border_thin = Border(
        left=Side(style="thin", color="E2E8F0"),
        right=Side(style="thin", color="E2E8F0"),
        top=Side(style="thin", color="E2E8F0"),
        bottom=Side(style="thin", color="E2E8F0")
    )

    headers = [
        "ลำดับ", "เลขบัตรที่ใช้ค้นหา", "สถานะการดึง", "จำนวนเบอร์ทั้งหมด",
        "รายการเบอร์โทรศัพท์ทั้งหมด", "เบอร์เฉพาะ Active", "รายการเบอร์โทรศัพท์ (พร้อมสถานะ)"
    ]
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(1, col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for idx, r in enumerate(results, 1):
        tr = r.get("true", {})
        cid = r.get("cid", "")
        row_vals = [
            idx,
            f"'{cid}" if cid else "",
            tr.get("status", "-"),
            tr.get("total_count", tr.get("count", 0)),
            tr.get("all_phones", "-"),
            tr.get("active_phones", "-"),
            tr.get("phone_details", "-"),
        ]
        ws.append(row_vals)
        for c in range(1, len(row_vals) + 1):
            cell = ws.cell(idx + 1, c)
            cell.font = data_font
            cell.border = border_thin
            if c in [1, 2, 3, 4]:
                cell.alignment = Alignment(horizontal="center", vertical="center")

    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val_str = str(cell.value or "")
            if len(val_str) > max_len:
                max_len = len(val_str)
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 45)

    wb.save(filepath)
    return filepath

