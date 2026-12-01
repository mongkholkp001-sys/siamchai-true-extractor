import os
import sys
import json
import time
import uuid
import socket
import base64
import hmac
import hashlib
import platform
from datetime import datetime, date, timedelta
from typing import Dict, Any, List, Optional, Tuple

# Contact info for license requests
CONTACT_EMAIL = "mongkholkp001@gmail.com"

# Master signing secret - KEEP CONFIDENTIAL
MASTER_SIGNING_SECRET = "CDH_MASTER_SECRET_KEY_MONGKHOL_2026_SECURE_AUTH"

# Supported approval duration options (days). 99999 = Lifetime
LIFETIME_DAYS = 99999
LIFETIME_EXPIRE_DATE = "9999-12-31"
APPROVAL_DAY_OPTIONS = [7, 15, 30, 60, 90, 360, LIFETIME_DAYS]


def is_lifetime_expire(expire_str: str) -> bool:
    s = str(expire_str or "").strip().upper()
    if s in ("LIFETIME", "UNLIMITED", "9999-12-31"):
        return True
    try:
        y = int(s.split("-")[0])
        if y >= 2099:
            return True
    except Exception:
        pass
    return False


def get_mac_address() -> str:
    """Returns hardware MAC address formatted as AA:BB:CC:DD:EE:FF."""
    try:
        node = uuid.getnode()
        mac_hex = f"{node:012X}"
        return ":".join(mac_hex[i:i+2] for i in range(0, 12, 2))
    except Exception:
        return "UNKNOWN"


def get_lan_ip() -> str:
    """Returns local machine LAN IPv4 address."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(1.0)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def get_machine_id() -> str:
    """
    Generates a persistent, unique, and human-friendly Machine ID for the current computer.
    Uses Windows MachineGuid if available, falling back to system hardware identifiers.
    Format: CDH-XXXX-XXXX-XXXX-XXXX
    """
    raw_id = ""

    # 1. Try Windows Registry MachineGuid (Most stable & unique on Windows)
    if platform.system() == "Windows":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY
            ) as key:
                guid, _ = winreg.QueryValueEx(key, "MachineGuid")
                if guid:
                    raw_id = str(guid).strip()
        except Exception:
            pass

    # 2. Fallback to Linux /etc/machine-id
    if not raw_id and os.path.exists("/etc/machine-id"):
        try:
            with open("/etc/machine-id", "r") as f:
                raw_id = f.read().strip()
        except Exception:
            pass

    # 3. Fallback to UUID node + platform
    if not raw_id:
        raw_id = f"{uuid.getnode()}-{platform.node()}-{platform.processor()}"

    # Hash with fixed salt and format as CDH-XXXX-XXXX-XXXX-XXXX
    digest = hashlib.sha256(f"CDH-HWID-{raw_id}".encode("utf-8")).hexdigest().upper()
    part1 = digest[0:4]
    part2 = digest[4:8]
    part3 = digest[8:12]
    part4 = digest[12:16]
    return f"CDH-{part1}-{part2}-{part3}-{part4}"


def get_client_fingerprint() -> Dict[str, str]:
    """Returns full client machine fingerprint: Machine ID, MAC Address, and LAN IP."""
    return {
        "machine_id": get_machine_id(),
        "mac_address": get_mac_address(),
        "lan_ip": get_lan_ip(),
    }


def generate_license_key(
    customer: str,
    expire_date: str,
    machines: List[str],
    max_machines: int = 3
) -> str:
    """
    Generates a cryptographically signed license key string.
    customer: Name or username
    expire_date: YYYY-MM-DD or '9999-12-31' / 'LIFETIME'
    machines: List of allowed Machine IDs (e.g. ['CDH-A1B2-C3D4-E5F6-0001'])
    max_machines: Max allowed machines (default 3)
    """
    clean_machines = [m.strip().upper() for m in machines if m.strip()]
    if len(clean_machines) > max_machines:
        clean_machines = clean_machines[:max_machines]

    clean_exp = expire_date.strip()
    if is_lifetime_expire(clean_exp):
        clean_exp = LIFETIME_EXPIRE_DATE

    payload = {
        "customer": customer.strip(),
        "expire_date": clean_exp,
        "max_machines": int(max_machines),
        "machines": clean_machines,
        "issued_at": datetime.now().strftime("%Y-%m-%d")
    }

    payload_json = json.dumps(payload, separators=(',', ':'), sort_keys=True)
    payload_b64 = base64.urlsafe_b64encode(payload_json.encode("utf-8")).decode("ascii")

    # Generate HMAC-SHA256 signature
    sig = hmac.new(
        MASTER_SIGNING_SECRET.encode("utf-8"),
        payload_b64.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()

    return f"CDHLIC.{payload_b64}.{sig}"


def verify_license_string(license_str: str, current_machine_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Verifies a license string against signature, expiration date (including Lifetime), and current machine ID.
    """
    if not current_machine_id:
        current_machine_id = get_machine_id()
    current_machine_id = current_machine_id.strip().upper()
    mac_addr = get_mac_address()
    lan_ip = get_lan_ip()

    if not license_str or not isinstance(license_str, str):
        return {
            "valid": False,
            "status": "NO_LICENSE",
            "message": "ยังไม่มีรหัสเปิดใช้งานระบบ",
            "current_machine": current_machine_id,
            "mac_address": mac_addr,
            "lan_ip": lan_ip,
            "contact_email": CONTACT_EMAIL
        }

    clean_str = license_str.strip()
    if not clean_str.startswith("CDHLIC."):
        return {
            "valid": False,
            "status": "INVALID_FORMAT",
            "message": "รูปแบบรหัสเปิดใช้งานไม่ถูกต้อง",
            "current_machine": current_machine_id,
            "mac_address": mac_addr,
            "lan_ip": lan_ip,
            "contact_email": CONTACT_EMAIL
        }

    parts = clean_str.split(".")
    if len(parts) != 3:
        return {
            "valid": False,
            "status": "INVALID_FORMAT",
            "message": "ส่วนประกอบของรหัสเปิดใช้งานไม่สมบูรณ์",
            "current_machine": current_machine_id,
            "mac_address": mac_addr,
            "lan_ip": lan_ip,
            "contact_email": CONTACT_EMAIL
        }

    _, payload_b64, sig = parts

    # 1. Verify Signature
    expected_sig = hmac.new(
        MASTER_SIGNING_SECRET.encode("utf-8"),
        payload_b64.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(sig.lower(), expected_sig.lower()):
        return {
            "valid": False,
            "status": "INVALID_SIGNATURE",
            "message": "รหัสเปิดใช้งานไม่ถูกต้องหรือถูกแก้ไขโดยไม่ได้รับอนุญาต",
            "current_machine": current_machine_id,
            "mac_address": mac_addr,
            "lan_ip": lan_ip,
            "contact_email": CONTACT_EMAIL
        }

    # 2. Decode payload
    try:
        payload_str = base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8")
        payload = json.loads(payload_str)
    except Exception as e:
        return {
            "valid": False,
            "status": "DECODE_ERROR",
            "message": f"ไม่สามารถอ่านข้อมูลใบอนุญาตได้: {e}",
            "current_machine": current_machine_id,
            "mac_address": mac_addr,
            "lan_ip": lan_ip,
            "contact_email": CONTACT_EMAIL
        }

    customer = payload.get("customer", "Unknown")
    expire_str = payload.get("expire_date", "")
    max_machines = int(payload.get("max_machines", 3))
    allowed_machines = [m.strip().upper() for m in payload.get("machines", [])]
    issued_at = payload.get("issued_at", "")
    lifetime = is_lifetime_expire(expire_str)

    # 3. Check Expiration Date
    days_left = LIFETIME_DAYS if lifetime else 0
    if not lifetime:
        try:
            exp_date = datetime.strptime(expire_str, "%Y-%m-%d").date()
            today = date.today()
            days_left = (exp_date - today).days
            if days_left < 0:
                return {
                    "valid": False,
                    "status": "EXPIRED",
                    "message": f"ใบอนุญาตหมดอายุแล้ว (หมดอายุเมื่อ: {expire_str})",
                    "customer": customer,
                    "expire_date": expire_str,
                    "is_lifetime": False,
                    "days_left": days_left,
                    "current_machine": current_machine_id,
                    "mac_address": mac_addr,
                    "lan_ip": lan_ip,
                    "contact_email": CONTACT_EMAIL
                }
        except Exception:
            return {
                "valid": False,
                "status": "INVALID_EXPIRY",
                "message": "รูปแบบวันหมดอายุในใบอนุญาตไม่ถูกต้อง",
                "current_machine": current_machine_id,
                "mac_address": mac_addr,
                "lan_ip": lan_ip,
                "contact_email": CONTACT_EMAIL
            }

    # 4. Check Machine Hardware ID Authorization
    if current_machine_id not in allowed_machines:
        if len(allowed_machines) >= max_machines:
            return {
                "valid": False,
                "status": "MACHINE_LIMIT_REACHED",
                "message": f"สิทธิ์นี้ลงทะเบียนใช้งานครบกำหนด {max_machines} เครื่องแล้ว ไม่สามารถใช้กับเครื่องนี้ได้",
                "customer": customer,
                "expire_date": expire_str,
                "is_lifetime": lifetime,
                "max_machines": max_machines,
                "registered_count": len(allowed_machines),
                "current_machine": current_machine_id,
                "mac_address": mac_addr,
                "lan_ip": lan_ip,
                "contact_email": CONTACT_EMAIL
            }
        else:
            return {
                "valid": False,
                "status": "UNAUTHORIZED_MACHINE",
                "message": f"เครื่องนี้ยังไม่ได้รับการอนุมัติ (ใช้ไปแล้ว {len(allowed_machines)}/{max_machines} เครื่อง)",
                "customer": customer,
                "expire_date": expire_str,
                "is_lifetime": lifetime,
                "max_machines": max_machines,
                "registered_count": len(allowed_machines),
                "current_machine": current_machine_id,
                "mac_address": mac_addr,
                "lan_ip": lan_ip,
                "contact_email": CONTACT_EMAIL
            }

    machine_index = allowed_machines.index(current_machine_id) + 1

    return {
        "valid": True,
        "status": "ACTIVE",
        "message": "ใบอนุญาตใช้งานถูกต้อง",
        "customer": customer,
        "expire_date": "ตลอดชีพ" if lifetime else expire_str,
        "raw_expire_date": expire_str,
        "is_lifetime": lifetime,
        "days_left": days_left,
        "max_machines": max_machines,
        "machine_slot": machine_index,
        "total_active_machines": len(allowed_machines),
        "current_machine": current_machine_id,
        "mac_address": mac_addr,
        "lan_ip": lan_ip,
        "issued_at": issued_at,
        "contact_email": CONTACT_EMAIL
    }


def get_persistent_license_paths() -> List[str]:
    """
    Returns ordered list of persistent license.key locations.
    Storing in %LOCALAPPDATA%/SiamchaiTrueHub guarantees updates (.exe in a new folder)
    NEVER lose the customer's existing license!
    """
    from backend.storage import DATA_DIR
    paths = []

    def add_path(p: str):
        if p and p not in paths:
            paths.append(p)

    # 1. Global per-user persistent folder (survives exe folder moves & updates)
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        add_path(os.path.join(local_app, "SiamchaiTrueHub", "license.key"))

    # 2. Current app DATA_DIR
    add_path(os.path.join(DATA_DIR, "license.key"))

    # 3. Standard legacy install folder & ProgramData on Windows
    if os.name == "nt":
        add_path(r"C:\Siamchai_True_Hub\data\license.key")
        prog_data = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        add_path(os.path.join(prog_data, "SiamchaiTrueHub", "license.key"))

    return paths


def get_license_file_path() -> str:
    from backend.storage import DATA_DIR
    return os.path.join(DATA_DIR, "license.key")


def _mirror_license_key(license_key_str: str):
    """Saves license_key_str to all writable persistent paths so updates never lose it."""
    clean = license_key_str.strip()
    for p in get_persistent_license_paths():
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(clean)
        except Exception:
            pass


def get_current_license_status() -> Dict[str, Any]:
    """Reads license file from any persistent location on disk and checks validity."""
    found_path = None
    best_invalid = None

    for p in get_persistent_license_paths():
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    lic_str = f.read().strip()
                if not lic_str:
                    continue
                res = verify_license_string(lic_str)
                if res.get("valid"):
                    found_path = p
                    # Ensure mirrored to all persistent locations (auto-migrate on update!)
                    _mirror_license_key(lic_str)
                    return res
                elif best_invalid is None:
                    best_invalid = res
            except Exception:
                pass

    if best_invalid is not None:
        return best_invalid

    fp = get_client_fingerprint()
    return {
        "valid": False,
        "status": "NO_LICENSE",
        "message": "ยังไม่ได้เปิดใช้งานใบอนุญาตบนเครื่องนี้",
        "current_machine": fp["machine_id"],
        "mac_address": fp["mac_address"],
        "lan_ip": fp["lan_ip"],
        "contact_email": CONTACT_EMAIL
    }


def save_and_activate_license(license_key_str: str) -> Dict[str, Any]:
    """Validates and saves the license key to persistent storage and DATA_DIR."""
    check_result = verify_license_string(license_key_str)
    if not check_result.get("valid"):
        return check_result

    saved_any = False
    for p in get_persistent_license_paths():
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(license_key_str.strip())
            saved_any = True
        except Exception:
            pass

    if saved_any:
        check_result["saved"] = True
        check_result["message"] = "เปิดใช้งานใบอนุญาตสำเร็จเรียบร้อยแล้ว!"
        return check_result

    return {
        "valid": False,
        "status": "SAVE_ERROR",
        "message": "เกิดข้อผิดพลาดในการบันทึกไฟล์ใบอนุญาต",
        "current_machine": get_machine_id(),
        "contact_email": CONTACT_EMAIL
    }


# ==========================================================================
# 🌐 ONLINE ACTIVATION, 2-CONDITION SLOT BINDING & ADMIN TELEMETRY ENGINE
# ==========================================================================
CENTRAL_SERVER_URL = "http://119.10.137.52:8000"


def get_customers_db_path() -> str:
    from backend.storage import DATA_DIR
    return os.path.join(DATA_DIR, "online_customers.json")


def load_online_customers() -> Dict[str, Any]:
    path = get_customers_db_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_online_customers(data: Dict[str, Any]) -> bool:
    path = get_customers_db_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return True
    except Exception:
        return False


def hash_user_password(password: str) -> str:
    """Generates salted SHA256 hash for customer user passwords."""
    salt = MASTER_SIGNING_SECRET[:12]
    return hashlib.sha256((salt + password).encode("utf-8")).hexdigest()


def verify_user_password(password: str, hashed: str) -> bool:
    """Verifies customer user password."""
    if not password or not hashed:
        return False
    return hmac.compare_digest(hash_user_password(password), hashed)


def _normalize_device_slots(rec: Dict[str, Any], clean_u: str) -> List[Dict[str, Any]]:
    """Ensures rec has structured device_slots synced with legacy machines list."""
    slots = rec.get("device_slots")
    if not isinstance(slots, list):
        slots = []

    existing_mchs = {s.get("machine_id", "").strip().upper() for s in slots if isinstance(s, dict)}
    for m in rec.get("machines", []):
        cm = str(m).strip().upper()
        if cm and cm not in existing_mchs:
            slots.append({
                "slot": len(slots) + 1,
                "username": clean_u,
                "machine_id": cm,
                "mac_address": "",
                "ip_address": "",
                "public_ip": "",
                "first_seen": rec.get("created_at", datetime.now().strftime("%Y-%m-%d")),
                "last_seen": rec.get("last_login_at") or rec.get("last_approved", ""),
                "login_count": 0
            })
            existing_mchs.add(cm)

    # Ensure sequential 1-based slot numbers
    for idx, s in enumerate(slots, 1):
        s["slot"] = idx
        if not s.get("username"):
            s["username"] = clean_u
    return slots


def _find_matching_slot_index(
    slots: List[Dict[str, Any]],
    username: str,
    machine_id: str,
    mac_address: str = "",
    lan_ip: str = "",
    public_ip: str = ""
) -> int:
    """
    2-Condition Machine Counting Rule:
    Condition 1: Username matches
    Condition 2: MAC/IP matches (same MAC AND matching IP [LAN or Public])
    - If both Condition 1 AND Condition 2 match -> returns existing slot index (counts as Slot 1 / existing slot).
    - Legacy fallback: if slot has no MAC stored yet and machine_id matches -> matches and backfills MAC/IP.
    - Otherwise -> returns -1 (counts as a NEW slot, e.g. Slot 2!).
    """
    clean_u = (username or "").strip().lower()
    clean_mch = (machine_id or "").strip().upper()
    clean_mac = (mac_address or "").strip().upper()
    clean_lan = (lan_ip or "").strip()
    clean_pub = (public_ip or "").strip()

    for idx, s in enumerate(slots):
        s_user = str(s.get("username", clean_u)).strip().lower()
        s_mch = str(s.get("machine_id", "")).strip().upper()
        s_mac = str(s.get("mac_address", "")).strip().upper()
        s_lan = str(s.get("ip_address", "")).strip()
        s_pub = str(s.get("public_ip", "")).strip()

        # Condition 1: Username must match
        if s_user != clean_u:
            continue

        # Condition 2: MAC + IP check
        if clean_mac and s_mac:
            mac_match = (clean_mac == s_mac)
            # IP matches if either LAN IP or Public IP matches (or neither IP was recorded yet)
            ip_match = False
            if not s_lan and not s_pub:
                ip_match = True
            elif clean_lan and s_lan and clean_lan == s_lan:
                ip_match = True
            elif clean_pub and s_pub and clean_pub == s_pub:
                ip_match = True
            elif not clean_lan and not clean_pub:
                ip_match = True

            if mac_match and ip_match:
                return idx
        else:
            # Backwards compatibility when legacy slot had only machine_id (before MAC/IP tracking)
            if clean_mch and s_mch and clean_mch == s_mch:
                return idx

    return -1


def check_user_quota(
    username: str,
    password: str,
    machine_id: str,
    mac_address: str = "",
    lan_ip: str = "",
    public_ip: str = ""
) -> Dict[str, Any]:
    """
    Checks user's credentials, disabled status, and 2-condition slot quota (Username + MAC/IP).
    """
    customers = load_online_customers()
    clean_u = (username or "").strip().lower()
    clean_p = (password or "").strip()
    clean_mch = (machine_id or "").strip().upper()

    if not clean_u:
        return {"ok": False, "error": "กรุณาระบุชื่อผู้ใช้ (Username)"}

    rec = customers.get(clean_u)
    if not rec:
        return {
            "ok": True,
            "is_new": True,
            "username": clean_u,
            "customer_name": clean_u,
            "machine_count": 0,
            "max_machines": 3,
            "slot_for_this_machine": 1,
            "quota_exceeded": False,
            "current_machines": [],
            "device_slots": []
        }

    if rec.get("disabled"):
        return {
            "ok": False,
            "error": f"⛔ บัญชีผู้ใช้ '{clean_u}' ถูกปิดสิทธิ์การใช้งานโดยผู้ดูแลระบบ กรุณาติดต่อผู้ดูแลระบบ"
        }

    stored_hash = rec.get("password_hash", "")
    if stored_hash and clean_p:
        if not verify_user_password(clean_p, stored_hash):
            return {
                "ok": False,
                "error": f"ชื่อผู้ใช้ '{clean_u}' นี้ถูกลงทะเบียนไว้แล้ว และรหัสผ่านไม่ถูกต้อง (หากเป็นบัญชีของคุณ กรุณากรอกรหัสผ่านเดิมให้ถูกต้อง หรือเปลี่ยนไปใช้ Username อื่น)"
            }

    slots = _normalize_device_slots(rec, clean_u)
    max_machines = int(rec.get("max_machines", 3))
    matched_idx = _find_matching_slot_index(slots, clean_u, clean_mch, mac_address, lan_ip, public_ip)

    if matched_idx >= 0:
        slot = matched_idx + 1
        return {
            "ok": True,
            "is_new": False,
            "username": clean_u,
            "customer_name": rec.get("customer_name", clean_u),
            "phone": rec.get("phone", ""),
            "machine_count": len(slots),
            "max_machines": max_machines,
            "slot_for_this_machine": slot,
            "quota_exceeded": False,
            "current_machines": [s.get("machine_id", "") for s in slots],
            "device_slots": slots,
            "expire_date": rec.get("expire_date", "")
        }

    quota_exceeded = len(slots) >= max_machines
    return {
        "ok": True,
        "is_new": False,
        "username": clean_u,
        "customer_name": rec.get("customer_name", clean_u),
        "phone": rec.get("phone", ""),
        "machine_count": len(slots),
        "max_machines": max_machines,
        "slot_for_this_machine": len(slots) + 1,
        "quota_exceeded": quota_exceeded,
        "current_machines": [s.get("machine_id", "") for s in slots],
        "device_slots": slots,
        "expire_date": rec.get("expire_date", "")
    }


def check_customer_quota(customer_name: str, machine_id: str) -> Dict[str, Any]:
    """Backwards compatible wrapper."""
    return check_user_quota(username=customer_name, password="", machine_id=machine_id)


def create_approval_token(machine_id: str, days: int, customer_name: str) -> str:
    clean_mch = machine_id.strip().upper()
    clean_cust = customer_name.strip().lower()
    raw = f"{clean_mch}:{days}:{clean_cust}"
    return hmac.new(MASTER_SIGNING_SECRET.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def verify_approval_token(machine_id: str, days: int, customer_name: str, token: str) -> bool:
    expected = create_approval_token(machine_id, days, customer_name)
    return hmac.compare_digest(token.lower(), expected.lower())


def record_approval(
    customer_name: str,
    machine_id: str,
    days: int,
    phone: str = "",
    password: str = "",
    username: str = "",
    mac_address: str = "",
    lan_ip: str = "",
    public_ip: str = "",
    force_add: bool = False
) -> Dict[str, Any]:
    """
    Approves a machine for a customer/user using 2-condition slot counting (Username + MAC/IP),
    supports 7, 15, 30, 60, 90, 360 days and Lifetime (99999), and creates a signed license key.
    """
    customers = load_online_customers()
    clean_u = (username or customer_name).strip().lower()
    clean_name = (customer_name or username).strip()
    clean_mch = machine_id.strip().upper()
    clean_mac = (mac_address or "").strip().upper()
    clean_lan = (lan_ip or "").strip()
    clean_pub = (public_ip or "").strip()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today_str = date.today().strftime("%Y-%m-%d")

    rec = customers.get(clean_u, {
        "username": clean_u,
        "customer_name": clean_name,
        "phone": phone.strip(),
        "role": "member",
        "disabled": False,
        "max_machines": 3,
        "machines": [],
        "device_slots": [],
        "login_count": 0,
        "search_count": 0,
        "total_ids_searched": 0,
        "created_at": today_str,
        "first_used_at": now_str,
        "last_login_at": "",
        "last_used_at": ""
    })

    if password:
        rec["password_hash"] = hash_user_password(password)

    slots = _normalize_device_slots(rec, clean_u)
    max_machines = int(rec.get("max_machines", 3))

    matched_idx = _find_matching_slot_index(slots, clean_u, clean_mch, clean_mac, clean_lan, clean_pub)
    if matched_idx >= 0:
        # Update existing slot info (backfill MAC/IP if needed)
        slot_obj = slots[matched_idx]
        if clean_mch:
            slot_obj["machine_id"] = clean_mch
        if clean_mac:
            slot_obj["mac_address"] = clean_mac
        if clean_lan:
            slot_obj["ip_address"] = clean_lan
        if clean_pub:
            slot_obj["public_ip"] = clean_pub
        slot_obj["last_seen"] = now_str
        slot_num = matched_idx + 1
    else:
        if len(slots) >= max_machines and not force_add:
            slot_summary = ", ".join(
                f"สิทธิ์ {s.get('slot')}: {s.get('mac_address') or s.get('machine_id')} ({s.get('ip_address') or s.get('public_ip') or '-'})"
                for s in slots
            )
            return {
                "ok": False,
                "error": f"ผู้ใช้ '{clean_u}' ใช้โควต้าครบ {max_machines} สิทธิ์แล้ว ({slot_summary}) ไม่สามารถเพิ่มสิทธิ์ที่ {len(slots)+1} ได้"
            }
        slot_num = len(slots) + 1
        slots.append({
            "slot": slot_num,
            "username": clean_u,
            "machine_id": clean_mch,
            "mac_address": clean_mac,
            "ip_address": clean_lan,
            "public_ip": clean_pub,
            "first_seen": now_str,
            "last_seen": now_str,
            "login_count": 0
        })
        if force_add and len(slots) > max_machines:
            max_machines = len(slots)

    # Sync flat machines list for signed license verification
    machines = []
    for s in slots:
        m = str(s.get("machine_id", "")).strip().upper()
        if m and m not in machines:
            machines.append(m)

    is_lifetime = int(days) >= LIFETIME_DAYS
    exp_date = LIFETIME_EXPIRE_DATE if is_lifetime else (date.today() + timedelta(days=int(days))).strftime("%Y-%m-%d")

    rec["username"] = clean_u
    rec["customer_name"] = clean_name
    rec["machines"] = machines
    rec["device_slots"] = slots
    rec["max_machines"] = max_machines
    rec["expire_date"] = exp_date
    rec["is_lifetime"] = is_lifetime
    rec["disabled"] = False
    rec["role"] = "member"
    rec["last_approved"] = today_str
    rec["days_approved"] = int(days)
    if not rec.get("created_at"):
        rec["created_at"] = today_str
    if phone:
        rec["phone"] = phone.strip()

    # Generate signed key for these machines
    license_key = generate_license_key(
        customer=clean_u,
        expire_date=exp_date,
        machines=machines,
        max_machines=max_machines
    )
    rec["license_key"] = license_key

    customers[clean_u] = rec
    save_online_customers(customers)

    # Auto-clear any matching pending approval request
    try:
        remove_pending_request(clean_u, clean_mch)
    except Exception:
        pass

    # Sync to local users.json as member
    try:
        from backend.storage import load_users, save_users
        users = load_users()
        existing_u = next((u for u in users if u.get("username", "").strip().lower() == clean_u), None)
        if existing_u:
            existing_u["expire_date"] = "" if is_lifetime else exp_date
            existing_u["max_devices"] = max_machines
            existing_u["role"] = "member"
            existing_u["disabled"] = False
            if password:
                existing_u["password"] = password
            save_users(users)
        else:
            users.append({
                "username": clean_u,
                "password": password or "1234",
                "role": "member",
                "name": clean_name,
                "expire_date": "" if is_lifetime else exp_date,
                "max_devices": max_machines,
                "disabled": False,
                "created_at": int(time.time()),
                "devices": [{
                    "id": clean_mch,
                    "mac": clean_mac,
                    "ip": clean_lan or clean_pub,
                    "first_seen": int(time.time()),
                    "last_seen": int(time.time())
                }]
            })
            save_users(users)
    except Exception:
        pass

    return {
        "ok": True,
        "username": clean_u,
        "customer": clean_name,
        "machine_id": clean_mch,
        "mac_address": clean_mac,
        "lan_ip": clean_lan,
        "public_ip": clean_pub,
        "machine_slot": slot_num,
        "max_machines": max_machines,
        "total_machines": len(slots),
        "machines": machines,
        "device_slots": slots,
        "expire_date": "ตลอดชีพ" if is_lifetime else exp_date,
        "raw_expire_date": exp_date,
        "is_lifetime": is_lifetime,
        "days": days,
        "role": "member",
        "license_key": license_key
    }


def get_online_activation(
    machine_id: str,
    mac_address: str = "",
    lan_ip: str = "",
    public_ip: str = "",
    username: str = ""
) -> Dict[str, Any]:
    """Checks if this machine/user has an approved, active (non-disabled) license in the online database."""
    clean_mch = (machine_id or "").strip().upper()
    clean_mac = (mac_address or "").strip().upper()
    clean_u = (username or "").strip().lower()
    customers = load_online_customers()
    today = date.today()

    # Check matching username first if provided, otherwise scan all customers
    keys_to_check = [clean_u] if (clean_u and clean_u in customers) else list(customers.keys())

    for key in keys_to_check:
        rec = customers.get(key)
        if not isinstance(rec, dict):
            continue
        slots = _normalize_device_slots(rec, key)
        machines = [m.strip().upper() for m in rec.get("machines", [])]

        matched_idx = _find_matching_slot_index(slots, key, clean_mch, clean_mac, lan_ip, public_ip)
        if matched_idx < 0 and clean_mch in machines:
            # Backwards compatible match by machine_id
            matched_idx = next((i for i, s in enumerate(slots) if s.get("machine_id", "").upper() == clean_mch), 0)

        if matched_idx >= 0:
            # Check if disabled by Admin!
            if rec.get("disabled"):
                return {
                    "approved": False,
                    "revoked": True,
                    "disabled": True,
                    "username": rec.get("username", key),
                    "customer": rec.get("customer_name", key),
                    "machine_id": clean_mch,
                    "message": "⛔ บัญชีผู้ใช้นี้ถูกปิดสิทธิ์การใช้งานโดยผู้ดูแลระบบ กรุณาติดต่อผู้ดูแลระบบ"
                }

            exp_str = rec.get("expire_date", "")
            lifetime = is_lifetime_expire(exp_str)
            days_left = LIFETIME_DAYS if lifetime else -1
            if not lifetime:
                try:
                    exp_d = datetime.strptime(exp_str, "%Y-%m-%d").date()
                    days_left = (exp_d - today).days
                except Exception:
                    days_left = -1

            if lifetime or days_left >= 0:
                return {
                    "approved": True,
                    "disabled": False,
                    "username": rec.get("username", key),
                    "customer": rec.get("customer_name", key),
                    "role": rec.get("role", "member"),
                    "expire_date": "ตลอดชีพ" if lifetime else exp_str,
                    "raw_expire_date": exp_str,
                    "is_lifetime": lifetime,
                    "days_left": days_left,
                    "machine_id": clean_mch,
                    "machine_slot": matched_idx + 1,
                    "total_machines": len(slots),
                    "max_machines": int(rec.get("max_machines", 3)),
                    "license_key": rec.get("license_key", "")
                }
            else:
                return {
                    "approved": False,
                    "expired": True,
                    "username": rec.get("username", key),
                    "customer": rec.get("customer_name", key),
                    "expire_date": exp_str,
                    "machine_id": clean_mch,
                    "message": f"ใบอนุญาตหมดอายุแล้ว (หมดอายุเมื่อ: {exp_str})"
                }

    return {"approved": False, "machine_id": clean_mch}


def record_customer_telemetry(
    username: str = "",
    machine_id: str = "",
    mac_address: str = "",
    lan_ip: str = "",
    public_ip: str = "",
    event: str = "login",
    count: int = 1
) -> Dict[str, Any]:
    """
    Records user login count, search usage, and verifies 2-condition slot binding & disabled status.
    """
    customers = load_online_customers()
    clean_u = (username or "").strip().lower()
    clean_mch = (machine_id or "").strip().upper()
    clean_mac = (mac_address or "").strip().upper()
    clean_lan = (lan_ip or "").strip()
    clean_pub = (public_ip or "").strip()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    target_key = None
    if clean_u and clean_u in customers:
        target_key = clean_u
    elif clean_mch:
        for k, rec in customers.items():
            if clean_mch in [m.strip().upper() for m in rec.get("machines", [])]:
                target_key = k
                break

    if not target_key:
        return {"ok": True, "tracked": False}

    rec = customers[target_key]
    if rec.get("disabled"):
        return {
            "ok": False,
            "disabled": True,
            "revoked": True,
            "message": "⛔ บัญชีผู้ใช้นี้ถูกปิดสิทธิ์การใช้งานโดยผู้ดูแลระบบ กรุณาติดต่อผู้ดูแลระบบ"
        }

    slots = _normalize_device_slots(rec, target_key)
    matched_idx = _find_matching_slot_index(slots, target_key, clean_mch, clean_mac, clean_lan, clean_pub)
    max_machines = int(rec.get("max_machines", 3))
    slot_exceeded = False

    if matched_idx >= 0:
        s = slots[matched_idx]
        if clean_mch:
            s["machine_id"] = clean_mch
        if clean_mac:
            s["mac_address"] = clean_mac
        if clean_lan:
            s["ip_address"] = clean_lan
        if clean_pub:
            s["public_ip"] = clean_pub
        s["last_seen"] = now_str
        if event == "login":
            s["login_count"] = int(s.get("login_count", 0)) + 1
    elif clean_mch or clean_mac:
        # Does not match both Condition 1 (Username) + Condition 2 (MAC/IP) -> counts as next slot!
        if len(slots) < max_machines:
            slots.append({
                "slot": len(slots) + 1,
                "username": target_key,
                "machine_id": clean_mch,
                "mac_address": clean_mac,
                "ip_address": clean_lan,
                "public_ip": clean_pub,
                "first_seen": now_str,
                "last_seen": now_str,
                "login_count": 1 if event == "login" else 0
            })
            if clean_mch and clean_mch not in rec.get("machines", []):
                rec.setdefault("machines", []).append(clean_mch)
        else:
            slot_exceeded = True

    rec["device_slots"] = slots
    if not rec.get("first_used_at"):
        rec["first_used_at"] = now_str

    if event == "login":
        rec["login_count"] = int(rec.get("login_count", 0)) + 1
        rec["last_login_at"] = now_str
    elif event == "search":
        rec["search_count"] = int(rec.get("search_count", 0)) + 1
        rec["total_ids_searched"] = int(rec.get("total_ids_searched", 0)) + max(0, int(count))
        rec["last_used_at"] = now_str

    customers[target_key] = rec
    save_online_customers(customers)

    return {
        "ok": True,
        "tracked": True,
        "disabled": False,
        "slot_exceeded": slot_exceeded,
        "username": target_key,
        "login_count": rec.get("login_count", 0),
        "search_count": rec.get("search_count", 0),
        "total_ids_searched": rec.get("total_ids_searched", 0),
        "license_key": rec.get("license_key", "")
    }


def list_all_online_customers() -> List[Dict[str, Any]]:
    """
    Returns enriched list of all registered/approved online customers for the Admin Dashboard:
    includes days_used, days_left, login_count, search_count, total_ids_searched,
    disabled status, and per-slot MAC/IP details.
    """
    customers = load_online_customers()
    today = date.today()
    result = []

    for key, rec in customers.items():
        if not isinstance(rec, dict):
            continue
        clean_u = rec.get("username", key)
        slots = _normalize_device_slots(rec, clean_u)
        exp_str = str(rec.get("expire_date", "")).strip()
        lifetime = is_lifetime_expire(exp_str)
        disabled = bool(rec.get("disabled", False))

        # Calculate days_left
        days_left = LIFETIME_DAYS if lifetime else 0
        is_expired = False
        if not lifetime and exp_str:
            try:
                exp_d = datetime.strptime(exp_str, "%Y-%m-%d").date()
                days_left = (exp_d - today).days
                if days_left < 0:
                    is_expired = True
            except Exception:
                pass

        # Calculate days_used (from created_at / first_used_at / last_approved)
        days_used = 0
        start_str = str(rec.get("created_at") or rec.get("last_approved") or "").strip()[:10]
        if start_str:
            try:
                st_d = datetime.strptime(start_str, "%Y-%m-%d").date()
                days_used = max(0, (today - st_d).days)
            except Exception:
                pass

        if disabled:
            status = "disabled"
        elif is_expired:
            status = "expired"
        else:
            status = "active"

        result.append({
            "username": clean_u,
            "customer_name": rec.get("customer_name", clean_u),
            "phone": rec.get("phone", ""),
            "role": rec.get("role", "member"),
            "status": status,
            "disabled": disabled,
            "expire_date": LIFETIME_EXPIRE_DATE if lifetime else exp_str,
            "expire_display": "ตลอดชีพ" if lifetime else (exp_str or "ไม่จำกัด"),
            "is_lifetime": lifetime,
            "days_left": days_left,
            "days_used": days_used,
            "days_approved": int(rec.get("days_approved", 0)),
            "created_at": start_str,
            "last_approved": rec.get("last_approved", ""),
            "login_count": int(rec.get("login_count", 0)),
            "search_count": int(rec.get("search_count", 0)),
            "total_ids_searched": int(rec.get("total_ids_searched", 0)),
            "last_login_at": rec.get("last_login_at", ""),
            "last_used_at": rec.get("last_used_at", ""),
            "max_machines": int(rec.get("max_machines", 3)),
            "devices_count": len(slots),
            "machines": rec.get("machines", []),
            "device_slots": slots,
            "source": "online"
        })

    # Sort newest/most recently active first
    result.sort(key=lambda x: (x.get("last_login_at") or x.get("created_at") or ""), reverse=True)
    return result


def set_customer_disabled(username: str, disabled: bool) -> Dict[str, Any]:
    """Enables or disables a customer's access immediately."""
    customers = load_online_customers()
    clean_u = (username or "").strip().lower()
    updated_online = False

    if clean_u in customers:
        customers[clean_u]["disabled"] = bool(disabled)
        customers[clean_u]["disabled_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if disabled else ""
        save_online_customers(customers)
        updated_online = True

    # Also mirror to local users.json if present
    updated_local = False
    try:
        from backend.storage import load_users, save_users
        users = load_users()
        for u in users:
            if u.get("username", "").strip().lower() == clean_u:
                if u.get("role") == "admin":
                    return {"ok": False, "error": "ไม่สามารถปิดสิทธิ์บัญชีผู้ดูแลระบบ (Admin) ได้"}
                u["disabled"] = bool(disabled)
                save_users(users)
                updated_local = True
                break
    except Exception:
        pass

    if not updated_online and not updated_local:
        return {"ok": False, "error": f"ไม่พบบัญชีผู้ใช้ '{clean_u}'"}

    return {
        "ok": True,
        "username": clean_u,
        "disabled": bool(disabled),
        "message": f"{'🚫 ปิดสิทธิ์' if disabled else '✅ เปิดสิทธิ์'} ผู้ใช้ '{clean_u}' เรียบร้อยแล้ว"
    }


def update_customer_license_admin(
    username: str,
    days: Optional[int] = None,
    expire_date: Optional[str] = None,
    max_machines: Optional[int] = None,
    customer_name: Optional[str] = None
) -> Dict[str, Any]:
    """Admin updates customer expiry days (7/15/30/60/90/360/Lifetime), quota, or name and regenerates signed key."""
    customers = load_online_customers()
    clean_u = (username or "").strip().lower()
    if clean_u not in customers:
        return {"ok": False, "error": f"ไม่พบผู้ใช้ '{clean_u}' ในระบบออนไลน์"}

    rec = customers[clean_u]
    if customer_name is not None and customer_name.strip():
        rec["customer_name"] = customer_name.strip()
    if max_machines is not None:
        rec["max_machines"] = max(1, int(max_machines))

    if days is not None:
        if int(days) >= LIFETIME_DAYS:
            rec["expire_date"] = LIFETIME_EXPIRE_DATE
            rec["is_lifetime"] = True
            rec["days_approved"] = LIFETIME_DAYS
        else:
            rec["expire_date"] = (date.today() + timedelta(days=int(days))).strftime("%Y-%m-%d")
            rec["is_lifetime"] = False
            rec["days_approved"] = int(days)
    elif expire_date is not None:
        if expire_date.strip() == "" or is_lifetime_expire(expire_date):
            rec["expire_date"] = LIFETIME_EXPIRE_DATE
            rec["is_lifetime"] = True
        else:
            rec["expire_date"] = expire_date.strip()
            rec["is_lifetime"] = False

    machines = rec.get("machines", [])
    max_m = int(rec.get("max_machines", 3))
    rec["license_key"] = generate_license_key(
        customer=clean_u,
        expire_date=rec.get("expire_date", LIFETIME_EXPIRE_DATE),
        machines=machines,
        max_machines=max_m
    )

    customers[clean_u] = rec
    save_online_customers(customers)
    return {
        "ok": True,
        "username": clean_u,
        "expire_date": rec["expire_date"],
        "is_lifetime": rec.get("is_lifetime", False),
        "max_machines": max_m
    }


def reset_customer_devices(username: str) -> Dict[str, Any]:
    """Clears all bound MAC/IP device slots for an online customer."""
    customers = load_online_customers()
    clean_u = (username or "").strip().lower()
    if clean_u in customers:
        customers[clean_u]["machines"] = []
        customers[clean_u]["device_slots"] = []
        save_online_customers(customers)
        return {"ok": True, "username": clean_u}
    return {"ok": False, "error": f"ไม่พบผู้ใช้ '{clean_u}'"}


def delete_online_customer(username: str) -> Dict[str, Any]:
    """Deletes an online customer record."""
    customers = load_online_customers()
    clean_u = (username or "").strip().lower()
    if clean_u in customers:
        del customers[clean_u]
        save_online_customers(customers)
        return {"ok": True, "username": clean_u}
    return {"ok": False, "error": f"ไม่พบผู้ใช้ '{clean_u}'"}


# ==========================================================================
# 🔔 INSTANT PENDING APPROVAL QUEUE (Central VPS <-> Admin Panel)
# ==========================================================================
def get_pending_requests_path() -> str:
    from backend.storage import DATA_DIR
    return os.path.join(DATA_DIR, "pending_requests.json")


def load_pending_requests() -> List[Dict[str, Any]]:
    path = get_pending_requests_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception:
            pass
    return []


def save_pending_requests(items: List[Dict[str, Any]]):
    path = get_pending_requests_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def add_pending_request(
    username: str,
    password: str,
    customer_name: str,
    phone: str,
    machine_id: str,
    mac_address: str = "",
    lan_ip: str = "",
    public_ip: str = "",
    quota_desc: str = "",
    is_new: bool = True
) -> Dict[str, Any]:
    clean_u = (username or "").strip().lower()
    clean_mch = (machine_id or "").strip().upper()
    clean_mac = (mac_address or "").strip().upper()
    clean_lan = (lan_ip or "").strip()
    clean_pub = (public_ip or "").strip()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    items = load_pending_requests()
    # Deduplicate by (username, machine_id)
    items = [
        it for it in items
        if not (str(it.get("username", "")).strip().lower() == clean_u and str(it.get("machine_id", "")).strip().upper() == clean_mch)
    ]

    entry = {
        "username": clean_u,
        "password": password or "",
        "customer_name": (customer_name or "").strip() or clean_u,
        "phone": (phone or "").strip() or "-",
        "machine_id": clean_mch,
        "mac_address": clean_mac,
        "lan_ip": clean_lan,
        "public_ip": clean_pub,
        "quota_desc": quota_desc or "",
        "is_new": bool(is_new),
        "requested_at": now_str,
        "ts": int(time.time()),
    }
    items.insert(0, entry)
    if len(items) > 100:
        items = items[:100]
    save_pending_requests(items)
    return entry


def remove_pending_request(username: str, machine_id: str = "") -> bool:
    clean_u = (username or "").strip().lower()
    clean_mch = (machine_id or "").strip().upper()
    items = load_pending_requests()
    before = len(items)
    if clean_mch:
        items = [
            it for it in items
            if not (str(it.get("username", "")).strip().lower() == clean_u and str(it.get("machine_id", "")).strip().upper() == clean_mch)
        ]
    else:
        items = [it for it in items if str(it.get("username", "")).strip().lower() != clean_u]
    if len(items) != before:
        save_pending_requests(items)
        return True
    return False
