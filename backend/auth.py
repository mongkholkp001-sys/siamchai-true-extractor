import hmac
import hashlib
import time
import secrets
from fastapi import Request, HTTPException, Depends
from fastapi.security import APIKeyCookie, HTTPBearer, HTTPAuthorizationCredentials
from backend.storage import load_config

COOKIE_NAME = "auth_session"
cookie_sec = APIKeyCookie(name=COOKIE_NAME, auto_error=False)
bearer_sec = HTTPBearer(auto_error=False)

def hash_password(password: str) -> str:
    cfg = load_config()
    secret = cfg.get("auth_secret_token", "default_secret")
    return hmac.new(secret.encode(), password.encode(), hashlib.sha256).hexdigest()

def create_session_token(username: str) -> str:
    cfg = load_config()
    secret = cfg.get("auth_secret_token", "default_secret")
    expires = int(time.time()) + (30 * 86400) # 30 days
    payload = f"{username}:{expires}"
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"

def verify_session_token(token: str) -> str:
    """Returns username if valid, otherwise raises HTTPException"""
    if not token or str(token).strip() in ["", "undefined", "null", "None"]:
        raise HTTPException(status_code=401, detail="Missing authentication token")
    parts = token.split(":")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Malformed token")
    username, expires_str, sig = parts
    try:
        expires = int(expires_str)
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid token expiry")
    if time.time() > expires:
        raise HTTPException(status_code=401, detail="Token expired")
    cfg = load_config()
    secret = cfg.get("auth_secret_token", "default_secret")
    expected_sig = hmac.new(secret.encode(), f"{username}:{expires}".encode(), hashlib.sha256).hexdigest()
    if not secrets.compare_digest(sig, expected_sig):
        raise HTTPException(status_code=401, detail="Invalid token signature")
    return username

async def get_current_user(
    request: Request,
    cookie_token: str = Depends(cookie_sec),
    auth_header: HTTPAuthorizationCredentials = Depends(bearer_sec)
) -> str:
    # 1. Prefer session cookie if valid
    if cookie_token and cookie_token not in ["undefined", "null", ""]:
        try:
            return verify_session_token(cookie_token)
        except Exception:
            pass

    # 2. Check Bearer token from header
    if auth_header and auth_header.credentials and auth_header.credentials not in ["undefined", "null", ""]:
        try:
            return verify_session_token(auth_header.credentials)
        except Exception:
            pass

    # 3. Check query param fallback
    token = request.query_params.get("token")
    if token and token not in ["undefined", "null", ""]:
        try:
            return verify_session_token(token)
        except Exception:
            pass

    raise HTTPException(status_code=401, detail="Not authenticated")

def authenticate_user(username: str, password: str, device_id: str = "", client_ip: str = "", mac_address: str = "") -> dict:
    """
    Validates username and password, checks disabled status, expiration (including Lifetime),
    enforces 2-condition device counting (Username + MAC/IP), and tracks login count.
    """
    from datetime import datetime
    from backend.storage import get_user, load_config, save_users, load_users
    from backend.license_manager import is_lifetime_expire, get_mac_address, get_lan_ip, record_customer_telemetry

    clean_u = (username or "").strip()
    clean_p = (password or "").strip()
    if not clean_u or not clean_p:
        raise HTTPException(status_code=401, detail="กรุณากรอกชื่อผู้ใช้และรหัสผ่าน")

    eff_mac = (mac_address or "").strip().upper() or get_mac_address()
    eff_ip = (client_ip or "").strip() or get_lan_ip()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    u = get_user(clean_u)
    if not u:
        # Check online customers database
        try:
            from backend.license_manager import load_online_customers, verify_user_password
            customers = load_online_customers()
            cust_rec = customers.get(clean_u.lower())
            if cust_rec:
                if cust_rec.get("disabled"):
                    raise HTTPException(
                        status_code=403,
                        detail="⛔ บัญชีผู้ใช้นี้ถูกปิดสิทธิ์การใช้งานโดยผู้ดูแลระบบ กรุณาติดต่อผู้ดูแลระบบ"
                    )
                stored_hash = cust_rec.get("password_hash", "")
                if stored_hash and verify_user_password(clean_p, stored_hash):
                    exp_str = str(cust_rec.get("expire_date", "")).strip()
                    if exp_str and not is_lifetime_expire(exp_str):
                        try:
                            exp_dt = datetime.strptime(exp_str, "%Y-%m-%d")
                            if time.time() > exp_dt.timestamp() + 86399:
                                raise HTTPException(
                                    status_code=403,
                                    detail=f"บัญชีผู้ใช้นี้หมดอายุการใช้งานแล้ว (หมดอายุเมื่อ: {exp_str}) กรุณาติดต่อผู้ดูแลระบบเพื่อต่ออายุ"
                                )
                        except ValueError:
                            pass
                    # Track login telemetry & 2-condition slot
                    tel = record_customer_telemetry(
                        username=clean_u,
                        machine_id=device_id,
                        mac_address=eff_mac,
                        lan_ip=eff_ip,
                        public_ip=client_ip,
                        event="login"
                    )
                    if tel.get("slot_exceeded"):
                        raise HTTPException(
                            status_code=403,
                            detail=f"บัญชีนี้ถูกผูกใช้งานครบโควต้า {cust_rec.get('max_machines', 3)} สิทธิ์แล้ว ไม่สามารถเข้าใช้งานจากเครื่อง/IP ใหม่ได้ กรุณาติดต่อผู้ดูแลระบบ"
                        )
                    return {
                        "ok": True,
                        "username": clean_u,
                        "role": "member",
                        "name": cust_rec.get("customer_name", clean_u)
                    }
        except HTTPException:
            raise
        except Exception:
            pass

        # Fallback to config default
        cfg = load_config()
        valid_u = cfg.get("web_username", "admin").strip()
        valid_p = cfg.get("web_password", "password123").strip()
        if secrets.compare_digest(clean_u, valid_u) and secrets.compare_digest(clean_p, valid_p):
            return {"ok": True, "username": valid_u, "role": "admin", "name": "ผู้ดูแลระบบ (Admin)"}
        raise HTTPException(status_code=401, detail="ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")

    expected_p = str(u.get("password", "")).strip()
    if not secrets.compare_digest(clean_p, expected_p):
        raise HTTPException(status_code=401, detail="ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")

    # 0. Check Disabled / Revoked status (Admin is never disabled)
    if u.get("role") != "admin" and u.get("disabled"):
        raise HTTPException(
            status_code=403,
            detail="⛔ บัญชีผู้ใช้นี้ถูกปิดสิทธิ์การใช้งานโดยผู้ดูแลระบบ กรุณาติดต่อผู้ดูแลระบบ"
        )

    # 1. Check expiration date (Admin & Lifetime are never expired)
    if u.get("role") != "admin":
        expire_str = str(u.get("expire_date", "")).strip()
        if expire_str and not is_lifetime_expire(expire_str):
            try:
                exp_dt = datetime.strptime(expire_str, "%Y-%m-%d")
                exp_ts = exp_dt.timestamp() + 86399
                if time.time() > exp_ts:
                    raise HTTPException(
                        status_code=403,
                        detail=f"บัญชีผู้ใช้นี้หมดอายุการใช้งานแล้ว (หมดอายุเมื่อ: {expire_str}) กรุณาติดต่อผู้ดูแลระบบเพื่อต่ออายุ"
                    )
            except ValueError:
                pass

    # 2. Check 2-Condition Device Rule (Username + MAC/IP) & increment login_count
    users = load_users()
    for target_u in users:
        if target_u.get("username", "").strip().lower() == clean_u.lower():
            target_u["login_count"] = int(target_u.get("login_count", 0)) + 1
            target_u["last_login_at"] = now_str

            if target_u.get("role") != "admin":
                max_dev = int(target_u.get("max_devices") or 3)
                devices = target_u.get("devices")
                if not isinstance(devices, list):
                    devices = []

                # Match Condition 1 (same user) + Condition 2 (MAC + IP)
                existing_dev = None
                for d in devices:
                    d_mac = str(d.get("mac", "")).strip().upper()
                    d_ip = str(d.get("ip", "")).strip()
                    d_id = str(d.get("id", "")).strip()
                    if d_mac and eff_mac:
                        if d_mac == eff_mac and (not d_ip or not eff_ip or d_ip == eff_ip):
                            existing_dev = d
                            break
                    elif device_id and d_id == device_id:
                        existing_dev = d
                        break

                if existing_dev:
                    existing_dev["last_seen"] = int(time.time())
                    existing_dev["mac"] = eff_mac or existing_dev.get("mac", "")
                    existing_dev["ip"] = eff_ip or existing_dev.get("ip", "")
                    existing_dev["login_count"] = int(existing_dev.get("login_count", 0)) + 1
                else:
                    if len(devices) >= max_dev:
                        raise HTTPException(
                            status_code=403,
                            detail=f"บัญชีนี้ถูกผูกใช้งานครบโควต้า {max_dev} สิทธิ์แล้ว ไม่สามารถเข้าใช้งานจากเครื่อง/IP ใหม่ได้ กรุณาติดต่อผู้ดูแลระบบเพื่อรีเซ็ตเครื่อง"
                        )
                    devices.append({
                        "id": device_id or eff_mac,
                        "mac": eff_mac,
                        "ip": eff_ip,
                        "first_seen": int(time.time()),
                        "last_seen": int(time.time()),
                        "login_count": 1
                    })
                target_u["devices"] = devices

            save_users(users)
            u = target_u
            break

    return {"ok": True, "username": u["username"], "role": u.get("role", "member"), "name": u.get("name", u["username"])}

def get_current_user_info(username: str = Depends(get_current_user)) -> dict:
    from backend.storage import get_user
    u = get_user(username)
    if u:
        return {
            "username": u["username"],
            "role": u.get("role", "member"),
            "name": u.get("name", u["username"])
        }
    return {
        "username": username,
        "role": "admin" if username.lower() == "admin" else "member",
        "name": username
    }

def require_admin(user_info: dict = Depends(get_current_user_info)) -> dict:
    if user_info.get("role") != "admin":
        raise HTTPException(status_code=403, detail="ต้องใช้สิทธิ์ Admin ในการดำเนินการ")
    return user_info
