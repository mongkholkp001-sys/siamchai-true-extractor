import os
import sys
import time
import socket
import json
import asyncio
import threading
from typing import List, Optional
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Depends, UploadFile, File, Response, Request
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from backend.storage import (
    BUNDLE_DIR, BASE_DIR, DATA_DIR, RESULTS_DIR, load_config, save_config,
    parse_excel_cids, parse_cids_from_text,
    load_users, save_users, get_user, add_user, update_user_password, delete_user,
    reset_user_devices, update_user_details, set_user_disabled, record_local_user_usage
)
from backend.auth import (
    authenticate_user, create_session_token, get_current_user,
    get_current_user_info, require_admin, COOKIE_NAME,
    verify_session_token
)
import requests
from backend.unified_engine import job_manager, UnifiedJobState
from backend.license_manager import (
    get_machine_id,
    get_mac_address,
    get_client_fingerprint,
    get_current_license_status,
    save_and_activate_license,
    generate_license_key,
    CONTACT_EMAIL,
    CENTRAL_SERVER_URL,
    MASTER_SIGNING_SECRET,
    LIFETIME_DAYS,
    LIFETIME_EXPIRE_DATE,
    is_lifetime_expire,
    check_customer_quota,
    check_user_quota,
    create_approval_token,
    verify_approval_token,
    record_approval,
    get_online_activation,
    record_customer_telemetry,
    list_all_online_customers,
    set_customer_disabled,
    update_customer_license_admin,
    reset_customer_devices,
    delete_online_customer,
    load_pending_requests,
    add_pending_request,
    remove_pending_request
)

app = FastAPI(title="Siamchai & TrueCorp Unified Extractor")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def add_no_cache_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static") or request.url.path in ["/", "/login"]:
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

STATIC_DIR = os.path.join(BUNDLE_DIR, "static")
if os.path.isfile(STATIC_DIR):
    try:
        os.remove(STATIC_DIR)
    except Exception:
        pass
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

active_websockets: List[WebSocket] = []

def get_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

# ------------------ Request Models ------------------
class LoginRequest(BaseModel):
    username: str
    password: str
    device_id: Optional[str] = ""

class StartRequest(BaseModel):
    cids: List[str]
    mode: str = "both" # "both", "siamchai", "true"
    job_name: str = "unified_search"
    headless: bool = True

class StopRequest(BaseModel):
    job_id: Optional[str] = None

class JobResetRequest(BaseModel):
    job_id: Optional[str] = None
    user: Optional[str] = None

class ConfigUpdateRequest(BaseModel):
    web_username: Optional[str] = None
    web_password: Optional[str] = None
    siamchai_username: Optional[str] = None
    siamchai_password: Optional[str] = None
    true_username: Optional[str] = None
    true_password: Optional[str] = None
    headless: Optional[bool] = None

class CreateUserRequest(BaseModel):
    username: str
    password: str
    role: str = "member"
    name: Optional[str] = ""
    expire_date: Optional[str] = ""
    max_devices: Optional[int] = 2

class UpdateUserRequest(BaseModel):
    name: Optional[str] = None
    expire_date: Optional[str] = None
    max_devices: Optional[int] = None

class ResetPasswordRequest(BaseModel):
    password: str

class LicenseActivateRequest(BaseModel):
    license_key: str

class LicenseGenerateRequest(BaseModel):
    customer: str
    expire_date: str # YYYY-MM-DD
    machines: List[str]
    max_machines: Optional[int] = 3

class LicenseEmailRequest(BaseModel):
    username: str
    password: str
    customer_name: Optional[str] = ""
    phone: Optional[str] = ""
    email: Optional[str] = ""
    machine_id: str
    mac_address: Optional[str] = ""
    lan_ip: Optional[str] = ""
    note: Optional[str] = ""

class ToggleStatusRequest(BaseModel):
    disabled: bool

class AdminCustomerUpdateRequest(BaseModel):
    customer_name: Optional[str] = None
    name: Optional[str] = None
    days: Optional[int] = None
    expire_date: Optional[str] = None
    max_machines: Optional[int] = None
    max_devices: Optional[int] = None

class TelemetryRequest(BaseModel):
    username: Optional[str] = ""
    machine_id: Optional[str] = ""
    mac_address: Optional[str] = ""
    lan_ip: Optional[str] = ""
    event: str = "login"
    count: Optional[int] = 1

_live_status_cache = {"ts": 0.0, "data": None}

def _is_central_server(request: Optional[Request] = None) -> bool:
    host_hdr = ((request.headers.get("host") or "") if request else "").lower()
    url_str = (str(request.url) if request else "").lower()
    return (
        "119.10.137.52" in host_hdr
        or "119.10.137.52" in get_lan_ip()
        or os.path.exists("/root/siamchai-true-extractor")
        or os.environ.get("IS_CENTRAL_SERVER") == "1"
        or CENTRAL_SERVER_URL.lower().rstrip('/') in url_str
    )

def _has_admin_secret(request: Request) -> bool:
    hdr = (request.headers.get("x-admin-secret") or "").strip()
    return bool(hdr) and hdr == MASTER_SIGNING_SECRET

def _send_telemetry_async(username: str, event: str = "login", count: int = 1, is_central: bool = False):
    """Non-blocking telemetry reporter to local DB and Central VPS Server."""
    def _worker():
        fp = get_client_fingerprint()
        clean_u = (username or "").strip()
        try:
            record_local_user_usage(clean_u, event=event, count=count)
        except Exception:
            pass
        try:
            record_customer_telemetry(
                username=clean_u,
                machine_id=fp["machine_id"],
                mac_address=fp["mac_address"],
                lan_ip=fp["lan_ip"],
                event=event,
                count=count
            )
        except Exception:
            pass
        if not is_central:
            try:
                requests.post(
                    f"{CENTRAL_SERVER_URL}/api/license/telemetry",
                    json={
                        "username": clean_u,
                        "machine_id": fp["machine_id"],
                        "mac_address": fp["mac_address"],
                        "lan_ip": fp["lan_ip"],
                        "event": event,
                        "count": count
                    },
                    timeout=3
                )
            except Exception:
                pass
    threading.Thread(target=_worker, daemon=True).start()

def _get_live_verified_license_status(request: Optional[Request] = None, force_refresh: bool = False) -> dict:
    """
    Checks persistent license paths AND syncs live with Central VPS Server:
    1. If local license is missing (e.g. customer ran updated .exe in new folder), auto-recovers from Central Server!
    2. If local license exists, verifies user was NOT disabled/revoked by Admin, and updates key if extended!
    """
    lic = get_current_license_status()
    if _is_central_server(request):
        return lic

    now = time.time()
    # Short cache (30s) when valid & not forced, to keep UI snappy
    if not force_refresh and lic.get("valid") and _live_status_cache["data"] and (now - _live_status_cache["ts"] < 30):
        return _live_status_cache["data"]

    fp = get_client_fingerprint()
    cust = lic.get("customer", "")
    try:
        r = requests.get(
            f"{CENTRAL_SERVER_URL}/api/license/check-online",
            params={
                "mch": fp["machine_id"],
                "mac": fp["mac_address"],
                "lan_ip": fp["lan_ip"],
                "u": cust
            },
            timeout=3
        )
        if r.status_code == 200:
            data = r.json()
            resp_user = str(data.get("username") or data.get("customer") or "").strip().lower()
            local_cust = str(cust or "").strip().lower()
            same_user = (not local_cust) or (not resp_user) or (resp_user == local_cust)

            # 1. Admin disabled/revoked this user -> IMMEDIATELY BLOCK!
            if (data.get("revoked") or data.get("disabled")) and same_user:
                revoked_res = {
                    "valid": False,
                    "status": "REVOKED",
                    "disabled": True,
                    "customer": data.get("customer") or cust,
                    "username": data.get("username") or cust,
                    "message": data.get("message") or "⛔ บัญชีผู้ใช้นี้ถูกปิดสิทธิ์การใช้งานโดยผู้ดูแลระบบ กรุณาติดต่อผู้ดูแลระบบ",
                    "current_machine": fp["machine_id"],
                    "mac_address": fp["mac_address"],
                    "lan_ip": fp["lan_ip"],
                    "contact_email": CONTACT_EMAIL
                }
                _live_status_cache["ts"] = now
                _live_status_cache["data"] = revoked_res
                return revoked_res

            # 2. Central server approved:
            #    - If local license is missing/invalid -> auto-recover seamlessly!
            #    - If local license is already valid -> only overwrite if same user (never replace Admin key with old test user)
            if data.get("approved") and data.get("license_key"):
                if (not lic.get("valid")) or same_user:
                    saved = save_and_activate_license(data["license_key"])
                    if saved.get("valid"):
                        _live_status_cache["ts"] = now
                        _live_status_cache["data"] = saved
                        return saved
    except Exception:
        pass

    if lic.get("valid"):
        _live_status_cache["ts"] = now
        _live_status_cache["data"] = lic
    return lic

def find_static_file(filename: str) -> Optional[str]:
    candidates = [
        os.path.join(STATIC_DIR, filename),
        os.path.join(BUNDLE_DIR, "static", filename),
        os.path.join(BASE_DIR, "static", filename),
        os.path.join(r"C:\Siamchai_True_Hub", "static", filename),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", filename),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return None

# ------------------ Page Routes ------------------
@app.get("/", response_class=HTMLResponse)
async def serve_index(request: Request):
    # Check if user is logged in
    token = request.cookies.get(COOKIE_NAME)
    is_authenticated = False
    if token:
        try:
            verify_session_token(token)
            is_authenticated = True
        except Exception:
            pass

    # If license is not active on this machine or user wants to activate, allow index.html to show activation modal directly
    lic_status = _get_live_verified_license_status(request)
    if not lic_status.get("valid") or request.query_params.get("activate") == "1":
        index_path = find_static_file("index.html")
        if index_path and os.path.exists(index_path):
            with open(index_path, "r", encoding="utf-8") as f:
                return HTMLResponse(content=f.read())

    if not is_authenticated:
        return HTMLResponse("<script>window.location.href='/login';</script>")

    index_path = find_static_file("index.html")
    if index_path and os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse("<h1>Unified Extractor Ready</h1>")

@app.get("/login", response_class=HTMLResponse)
async def serve_login():
    login_path = find_static_file("login.html")
    if login_path and os.path.exists(login_path):
        with open(login_path, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse("<h1>Login Page Missing</h1>")

# ------------------ Auth API Endpoints ------------------
@app.post("/api/auth/login")
async def api_login(req: LoginRequest, request: Request, response: Response):
    client_ip = request.client.host if request.client else ""
    fp = get_client_fingerprint()
    auth_result = authenticate_user(
        req.username,
        req.password,
        device_id=req.device_id or fp["machine_id"],
        client_ip=client_ip or fp["lan_ip"],
        mac_address=fp["mac_address"]
    )

    # Record login telemetry (non-blocking)
    _send_telemetry_async(auth_result["username"], event="login", count=1, is_central=_is_central_server(request))

    token = create_session_token(auth_result["username"])
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=False,
        max_age=30 * 86400,
        samesite="lax"
    )
    user_info = get_user(auth_result["username"]) or {}
    return {
        "status": "ok",
        "token": token,
        "username": auth_result["username"],
        "role": auth_result.get("role", "member"),
        "name": auth_result.get("name", auth_result["username"]),
        "expire_date": user_info.get("expire_date", ""),
        "devices_count": len(user_info.get("devices", [])),
        "max_devices": user_info.get("max_devices", 3)
    }

@app.post("/api/auth/logout")
async def api_logout(response: Response):
    response.delete_cookie(key=COOKIE_NAME)
    return {"status": "ok"}

@app.get("/api/auth/me")
async def api_me(user_info: dict = Depends(get_current_user_info)):
    u = get_user(user_info["username"]) or {}
    return {
        "status": "ok",
        **user_info,
        "expire_date": u.get("expire_date", ""),
        "devices": u.get("devices", []),
        "max_devices": u.get("max_devices", 3)
    }

# ------------------ User Management & Admin Control Endpoints (Admin Only) ------------------
@app.get("/api/users")
async def list_users(request: Request, admin: dict = Depends(require_admin)):
    from datetime import date, datetime
    users = load_users()
    today = date.today()
    safe_users = []
    for u in users:
        exp = str(u.get("expire_date", "") or "").strip()
        lifetime = (exp == "" or is_lifetime_expire(exp))
        days_left = LIFETIME_DAYS if lifetime else 0
        is_exp = False
        if not lifetime and exp:
            try:
                days_left = (datetime.strptime(exp, "%Y-%m-%d").date() - today).days
                is_exp = days_left < 0
            except Exception:
                pass
        created_ts = u.get("created_at")
        created_str = ""
        days_used = 0
        if isinstance(created_ts, (int, float)) and created_ts > 0:
            c_date = datetime.fromtimestamp(created_ts).date()
            created_str = c_date.strftime("%Y-%m-%d")
            days_used = max(0, (today - c_date).days)
        disabled = bool(u.get("disabled", False))
        status = "disabled" if disabled else ("expired" if is_exp else "active")
        safe_users.append({
            "username": u["username"],
            "role": u.get("role", "member"),
            "name": u.get("name", u["username"]),
            "customer_name": u.get("name", u["username"]),
            "phone": u.get("phone", ""),
            "status": status,
            "disabled": disabled,
            "expire_date": LIFETIME_EXPIRE_DATE if (lifetime and exp) else exp,
            "expire_display": "ตลอดชีพ" if lifetime else exp,
            "is_lifetime": lifetime,
            "days_left": days_left,
            "days_used": days_used,
            "login_count": int(u.get("login_count", 0)),
            "search_count": int(u.get("search_count", 0)),
            "total_ids_searched": int(u.get("total_ids_searched", 0)),
            "last_login_at": u.get("last_login_at", ""),
            "last_used_at": u.get("last_used_at", ""),
            "max_devices": u.get("max_devices", 3),
            "max_machines": u.get("max_devices", 3),
            "devices_count": len(u.get("devices", [])),
            "devices": u.get("devices", []),
            "device_slots": u.get("devices", []),
            "created_at": created_str,
            "source": "local"
        })
    return {"status": "ok", "users": safe_users}

def _require_admin_or_central_secret(request: Request):
    """Allows either authenticated Admin user OR internal Central Secret header from local Admin UI."""
    if _has_admin_secret(request):
        return {"username": "admin", "role": "admin"}
    token = request.cookies.get(COOKIE_NAME)
    auth_hdr = request.headers.get("authorization", "")
    if not token and auth_hdr.lower().startswith("bearer "):
        token = auth_hdr[7:].strip()
    if not token:
        token = request.query_params.get("token", "")
    username = verify_session_token(token)
    u = get_user(username)
    role = (u.get("role", "member") if u else ("admin" if username.lower() == "admin" else "member"))
    if role != "admin":
        raise HTTPException(status_code=403, detail="ต้องใช้สิทธิ์ Admin ในการดำเนินการ")
    return {"username": username, "role": "admin"}

@app.get("/api/admin/customers")
async def api_admin_list_customers(request: Request):
    """
    Unified Admin Dashboard endpoint: returns ALL registered/approved users (from Central VPS + Local DB)
    with full stats: total users, days_used, days_left, login_count, search_count, total_ids_searched,
    disabled status, and per-slot MAC/IP details.
    """
    _require_admin_or_central_secret(request)
    is_central = _is_central_server(request)
    central_connected = is_central
    online_list = []
    pending_list = []

    if is_central:
        online_list = list_all_online_customers()
        pending_list = load_pending_requests()
    else:
        # Fetch live customers + pending requests from Central VPS Server first!
        try:
            r = requests.get(
                f"{CENTRAL_SERVER_URL}/api/admin/customers",
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=4
            )
            if r.status_code == 200:
                payload = r.json()
                online_list = payload.get("customers", [])
                pending_list = payload.get("pending_requests", [])
                central_connected = True
        except Exception:
            central_connected = False
        # Also include any local online_customers.json entries not already present
        existing_u = {str(c.get("username", "")).lower() for c in online_list}
        for c in list_all_online_customers():
            if str(c.get("username", "")).lower() not in existing_u:
                online_list.append(c)
        # Merge local pending requests if any
        seen_p = {(str(p.get("username", "")).lower(), str(p.get("machine_id", "")).upper()) for p in pending_list}
        for p in load_pending_requests():
            key_p = (str(p.get("username", "")).lower(), str(p.get("machine_id", "")).upper())
            if key_p not in seen_p:
                pending_list.append(p)
                seen_p.add(key_p)

    # Merge with local users.json (so Admin sees both online-approved clients AND locally created accounts)
    from datetime import date, datetime
    today = date.today()
    merged_map = {}
    for c in online_list:
        k = str(c.get("username", "")).strip().lower()
        if k:
            merged_map[k] = c

    for u in load_users():
        k = str(u.get("username", "")).strip().lower()
        if not k:
            continue
        if k in merged_map:
            # Merge any local usage counts if higher
            m = merged_map[k]
            m["login_count"] = max(int(m.get("login_count", 0)), int(u.get("login_count", 0)))
            m["search_count"] = max(int(m.get("search_count", 0)), int(u.get("search_count", 0)))
            m["total_ids_searched"] = max(int(m.get("total_ids_searched", 0)), int(u.get("total_ids_searched", 0)))
            continue

        exp = str(u.get("expire_date", "") or "").strip()
        lifetime = (exp == "" or is_lifetime_expire(exp))
        days_left = LIFETIME_DAYS if lifetime else 0
        is_exp = False
        if not lifetime and exp:
            try:
                days_left = (datetime.strptime(exp, "%Y-%m-%d").date() - today).days
                is_exp = days_left < 0
            except Exception:
                pass
        created_ts = u.get("created_at")
        created_str = ""
        days_used = 0
        if isinstance(created_ts, (int, float)) and created_ts > 0:
            c_date = datetime.fromtimestamp(created_ts).date()
            created_str = c_date.strftime("%Y-%m-%d")
            days_used = max(0, (today - c_date).days)
        disabled = bool(u.get("disabled", False))
        status = "disabled" if disabled else ("expired" if is_exp else "active")
        devs = u.get("devices", []) or []
        slots = [
            {
                "slot": idx,
                "username": u["username"],
                "machine_id": d.get("id", ""),
                "mac_address": d.get("mac", ""),
                "ip_address": d.get("ip", ""),
                "public_ip": "",
                "last_seen": datetime.fromtimestamp(d["last_seen"]).strftime("%Y-%m-%d %H:%M") if isinstance(d.get("last_seen"), (int, float)) else str(d.get("last_seen", "")),
                "login_count": int(d.get("login_count", 0))
            }
            for idx, d in enumerate(devs, 1)
        ]
        merged_map[k] = {
            "username": u["username"],
            "customer_name": u.get("name", u["username"]),
            "phone": u.get("phone", ""),
            "role": u.get("role", "member"),
            "status": status,
            "disabled": disabled,
            "expire_date": LIFETIME_EXPIRE_DATE if (lifetime and exp) else exp,
            "expire_display": "ตลอดชีพ" if lifetime else (exp or "ตลอดชีพ"),
            "is_lifetime": lifetime,
            "days_left": days_left,
            "days_used": days_used,
            "created_at": created_str,
            "login_count": int(u.get("login_count", 0)),
            "search_count": int(u.get("search_count", 0)),
            "total_ids_searched": int(u.get("total_ids_searched", 0)),
            "last_login_at": u.get("last_login_at", ""),
            "last_used_at": u.get("last_used_at", ""),
            "max_machines": int(u.get("max_devices", 3)),
            "devices_count": len(slots),
            "device_slots": slots,
            "source": "local"
        }

    all_customers = list(merged_map.values())
    all_customers.sort(key=lambda x: (0 if x.get("role") == "admin" else 1, x.get("last_login_at") or x.get("created_at") or ""), reverse=False)
    # Put admin at top, then newest members first
    admins = [c for c in all_customers if c.get("role") == "admin"]
    members = sorted([c for c in all_customers if c.get("role") != "admin"], key=lambda x: (x.get("last_login_at") or x.get("created_at") or ""), reverse=True)
    ordered = admins + members

    summary = {
        "total_users": len(ordered),
        "total_members": len(members),
        "active_users": sum(1 for c in ordered if c.get("status") == "active"),
        "disabled_users": sum(1 for c in ordered if c.get("status") == "disabled"),
        "expired_users": sum(1 for c in ordered if c.get("status") == "expired"),
        "total_logins": sum(int(c.get("login_count", 0)) for c in ordered),
        "total_searches": sum(int(c.get("search_count", 0)) for c in ordered),
        "total_ids_searched": sum(int(c.get("total_ids_searched", 0)) for c in ordered),
        "pending_count": len(pending_list),
        "central_connected": central_connected
    }
    return {"status": "ok", "summary": summary, "customers": ordered, "pending_requests": pending_list}


class PendingApproveRequest(BaseModel):
    username: str
    machine_id: str
    days: int
    customer_name: Optional[str] = ""
    phone: Optional[str] = ""
    password: Optional[str] = ""
    mac_address: Optional[str] = ""
    lan_ip: Optional[str] = ""
    force: Optional[bool] = False


@app.post("/api/admin/pending/approve")
async def api_admin_approve_pending(req: PendingApproveRequest, request: Request):
    """Admin approves a pending activation request directly from Admin Control Center (0.2s, no email wait!)."""
    _require_admin_or_central_secret(request)
    clean_u = (req.username or "").strip().lower()
    clean_mch = (req.machine_id or "").strip().upper()
    if not clean_u or not clean_mch:
        raise HTTPException(status_code=400, detail="ข้อมูลคำขอไม่ครบถ้วน")

    # Fill missing password/info from pending queue if available
    pwd = req.password or ""
    cust_name = req.customer_name or clean_u
    phone = req.phone or ""
    mac_addr = req.mac_address or ""
    lan_ip = req.lan_ip or ""
    for p in load_pending_requests():
        if str(p.get("username", "")).lower() == clean_u and str(p.get("machine_id", "")).upper() == clean_mch:
            if not pwd:
                pwd = p.get("password", "")
            if not req.customer_name and p.get("customer_name"):
                cust_name = p.get("customer_name")
            if not phone and p.get("phone"):
                phone = p.get("phone")
            if not mac_addr and p.get("mac_address"):
                mac_addr = p.get("mac_address")
            if not lan_ip and p.get("lan_ip"):
                lan_ip = p.get("lan_ip")
            break

    if not _is_central_server(request):
        try:
            r = requests.post(
                f"{CENTRAL_SERVER_URL}/api/admin/pending/approve",
                json={
                    "username": clean_u,
                    "machine_id": clean_mch,
                    "days": int(req.days),
                    "customer_name": cust_name,
                    "phone": phone,
                    "password": pwd,
                    "mac_address": mac_addr,
                    "lan_ip": lan_ip,
                    "force": bool(req.force)
                },
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=6
            )
            if r.status_code == 200:
                remove_pending_request(clean_u, clean_mch)
                return r.json()
            try:
                err_msg = r.json().get("detail", "อนุมัติบนเซิร์ฟเวอร์กลางไม่สำเร็จ")
            except Exception:
                err_msg = f"HTTP {r.status_code}"
            raise HTTPException(status_code=r.status_code, detail=err_msg)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"เชื่อมต่อเซิร์ฟเวอร์กลางไม่สำเร็จ: {e}")

    res = record_approval(
        machine_id=clean_mch,
        days=int(req.days),
        customer_name=cust_name,
        phone=phone,
        username=clean_u,
        password=pwd,
        mac_address=mac_addr,
        lan_ip=lan_ip,
        public_ip=request.client.host if request.client else "",
        force_add=bool(req.force)
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error", "ไม่สามารถอนุมัติสิทธิ์ได้"))
    remove_pending_request(clean_u, clean_mch)
    return {"status": "ok", "approval": res}


@app.delete("/api/admin/pending/{username}")
async def api_admin_delete_pending(username: str, request: Request, mch: Optional[str] = ""):
    """Admin dismisses/deletes a pending activation request."""
    _require_admin_or_central_secret(request)
    clean_u = (username or "").strip().lower()
    clean_mch = (mch or "").strip().upper()
    if not _is_central_server(request):
        try:
            requests.delete(
                f"{CENTRAL_SERVER_URL}/api/admin/pending/{clean_u}",
                params={"mch": clean_mch},
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=5
            )
        except Exception:
            pass
    remove_pending_request(clean_u, clean_mch)
    return {"status": "ok", "username": clean_u}

@app.post("/api/admin/customers/{username}/toggle-status")
async def api_admin_toggle_customer(username: str, req: ToggleStatusRequest, request: Request):
    """Admin instantly disables or re-enables a user's access (synced to Central Server + Local DB)."""
    _require_admin_or_central_secret(request)
    clean_u = username.strip().lower()
    if clean_u == "admin":
        raise HTTPException(status_code=400, detail="ไม่สามารถปิดสิทธิ์บัญชีผู้ดูแลระบบ (Admin) ได้")

    central_ok = False
    if not _is_central_server(request):
        try:
            r = requests.post(
                f"{CENTRAL_SERVER_URL}/api/admin/customers/{clean_u}/toggle-status",
                json={"disabled": req.disabled},
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=5
            )
            if r.status_code == 200:
                central_ok = True
        except Exception:
            pass

    local_res = set_customer_disabled(clean_u, req.disabled)
    if not local_res.get("ok") and not central_ok:
        raise HTTPException(status_code=404, detail=local_res.get("error", f"ไม่พบบัญชีผู้ใช้ '{clean_u}'"))

    _live_status_cache["ts"] = 0.0
    return {
        "status": "ok",
        "username": clean_u,
        "disabled": req.disabled,
        "central_synced": central_ok or _is_central_server(request),
        "message": f"{'🚫 ปิดสิทธิ์การใช้งาน' if req.disabled else '✅ เปิดสิทธิ์การใช้งานคืน'} สำหรับผู้ใช้ '{clean_u}' เรียบร้อยแล้ว!"
    }

@app.put("/api/admin/customers/{username}")
async def api_admin_update_customer(username: str, req: AdminCustomerUpdateRequest, request: Request):
    """Admin updates customer expiry days (7/15/30/60/90/360/Lifetime), name, or max slots."""
    _require_admin_or_central_secret(request)
    clean_u = username.strip().lower()
    eff_name = req.customer_name if req.customer_name is not None else req.name
    eff_max = req.max_machines if req.max_machines is not None else req.max_devices

    central_ok = False
    if not _is_central_server(request):
        try:
            r = requests.put(
                f"{CENTRAL_SERVER_URL}/api/admin/customers/{clean_u}",
                json={
                    "customer_name": eff_name,
                    "days": req.days,
                    "expire_date": req.expire_date,
                    "max_machines": eff_max
                },
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=5
            )
            if r.status_code == 200:
                central_ok = True
        except Exception:
            pass

    online_res = update_customer_license_admin(
        clean_u,
        days=req.days,
        expire_date=req.expire_date,
        max_machines=eff_max,
        customer_name=eff_name
    )

    # Also update local users.json if exists
    eff_exp = req.expire_date
    if req.days is not None:
        from datetime import date, timedelta
        eff_exp = "" if int(req.days) >= LIFETIME_DAYS else (date.today() + timedelta(days=int(req.days))).strftime("%Y-%m-%d")
    elif eff_exp and is_lifetime_expire(eff_exp):
        eff_exp = ""
    local_ok = update_user_details(clean_u, name=eff_name, expire_date=eff_exp, max_devices=eff_max)

    if not online_res.get("ok") and not local_ok and not central_ok:
        raise HTTPException(status_code=404, detail=f"ไม่พบผู้ใช้ '{clean_u}'")

    return {"status": "ok", "message": f"อัปเดตสิทธิ์ผู้ใช้ '{clean_u}' เรียบร้อยแล้ว"}

@app.post("/api/admin/customers/{username}/reset-devices")
async def api_admin_reset_customer_devices(username: str, request: Request):
    """Resets MAC/IP slots on Central Server + Local DB."""
    _require_admin_or_central_secret(request)
    clean_u = username.strip().lower()
    central_ok = False
    if not _is_central_server(request):
        try:
            r = requests.post(
                f"{CENTRAL_SERVER_URL}/api/admin/customers/{clean_u}/reset-devices",
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=5
            )
            if r.status_code == 200:
                central_ok = True
        except Exception:
            pass
    r1 = reset_customer_devices(clean_u)
    r2 = reset_user_devices(clean_u)
    if not r1.get("ok") and not r2 and not central_ok:
        raise HTTPException(status_code=404, detail=f"ไม่พบผู้ใช้ '{clean_u}'")
    return {"status": "ok", "message": f"ล้างสิทธิ์เครื่อง (MAC/IP) สำหรับ '{clean_u}' เรียบร้อยแล้ว"}

@app.delete("/api/admin/customers/{username}")
async def api_admin_delete_customer(username: str, request: Request):
    """Deletes user from Central Server + Local DB."""
    admin = _require_admin_or_central_secret(request)
    clean_u = username.strip().lower()
    if clean_u == "admin" or clean_u == admin["username"].lower():
        raise HTTPException(status_code=400, detail="ไม่สามารถลบบัญชี Admin ได้")
    central_ok = False
    if not _is_central_server(request):
        try:
            r = requests.delete(
                f"{CENTRAL_SERVER_URL}/api/admin/customers/{clean_u}",
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=5
            )
            if r.status_code == 200:
                central_ok = True
        except Exception:
            pass
    r1 = delete_online_customer(clean_u)
    try:
        remove_pending_request(clean_u)
    except Exception:
        pass
    local_ok = False
    try:
        delete_user(clean_u, current_admin=admin["username"])
        local_ok = True
    except Exception:
        pass
    if not r1.get("ok") and not local_ok and not central_ok:
        raise HTTPException(status_code=404, detail=f"ไม่พบผู้ใช้ '{clean_u}'")
    return {"status": "ok", "message": f"ลบบัญชีผู้ใช้ '{clean_u}' เรียบร้อยแล้ว"}

@app.post("/api/users")
async def create_new_user(req: CreateUserRequest, admin: dict = Depends(require_admin)):
    try:
        new_u = add_user(
            req.username,
            req.password,
            role=req.role,
            name=req.name or "",
            expire_date=req.expire_date or "",
            max_devices=req.max_devices or 3
        )
        return {
            "status": "ok",
            "user": {
                "username": new_u["username"],
                "role": new_u["role"],
                "name": new_u["name"],
                "expire_date": new_u.get("expire_date", ""),
                "max_devices": new_u.get("max_devices", 3),
                "created_at": new_u["created_at"]
            }
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.put("/api/users/{username}")
async def edit_user(username: str, req: UpdateUserRequest, admin: dict = Depends(require_admin)):
    ok = update_user_details(username, name=req.name, expire_date=req.expire_date, max_devices=req.max_devices)
    if not ok:
        raise HTTPException(status_code=404, detail=f"ไม่พบผู้ใช้ '{username}'")
    return {"status": "ok", "message": f"อัปเดตข้อมูลผู้ใช้ '{username}' สำเร็จ"}

@app.post("/api/users/{username}/reset-devices")
async def reset_devices(username: str, admin: dict = Depends(require_admin)):
    ok = reset_user_devices(username)
    if not ok:
        raise HTTPException(status_code=404, detail=f"ไม่พบผู้ใช้ '{username}'")
    return {"status": "ok", "message": f"รีเซ็ตสิทธิ์อุปกรณ์สำหรับผู้ใช้ '{username}' เรียบร้อยแล้ว (สามารถผูกเครื่องใหม่ได้)"}

@app.put("/api/users/{username}/password")
async def change_user_password(username: str, req: ResetPasswordRequest, admin: dict = Depends(require_admin)):
    try:
        update_user_password(username, req.password)
        return {"status": "ok", "message": f"เปลี่ยนรหัสผ่านสำหรับผู้ใช้ '{username}' สำเร็จ"}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.delete("/api/users/{username}")
async def remove_existing_user(username: str, admin: dict = Depends(require_admin)):
    try:
        delete_user(username, current_admin=admin["username"])
        return {"status": "ok", "message": f"ลบผู้ใช้ '{username}' สำเร็จ"}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

# ------------------ Process & Control Endpoints ------------------
@app.get("/api/license/status")
async def api_license_status(request: Request):
    """Returns live-verified license status (auto-recovers on .exe update & enforces Admin disable)."""
    return _get_live_verified_license_status(request)

@app.post("/api/license/telemetry")
async def api_license_telemetry(req: TelemetryRequest, request: Request):
    """Records user login/search count and 2-condition MAC+IP binding."""
    pub_ip = request.client.host if request.client else ""
    fp = get_client_fingerprint()
    mch = (req.machine_id or "").strip() or fp["machine_id"]
    mac = (req.mac_address or "").strip() or fp["mac_address"]
    lan = (req.lan_ip or "").strip() or fp["lan_ip"]

    if not _is_central_server(request):
        try:
            r = requests.post(
                f"{CENTRAL_SERVER_URL}/api/license/telemetry",
                json={
                    "username": req.username,
                    "machine_id": mch,
                    "mac_address": mac,
                    "lan_ip": lan,
                    "event": req.event,
                    "count": req.count or 1
                },
                timeout=3
            )
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass

    return record_customer_telemetry(
        username=req.username or "",
        machine_id=mch,
        mac_address=mac,
        lan_ip=lan,
        public_ip=pub_ip,
        event=req.event or "login",
        count=req.count or 1
    )

@app.get("/api/license/check-user-quota")
async def api_license_check_user_quota(
    u: str,
    p: str,
    mch: str,
    request: Request,
    mac: Optional[str] = "",
    lan_ip: Optional[str] = ""
):
    """
    Checks user credentials and 2-condition quota (Username + MAC/IP) against central or local DB.
    """
    clean_u = (u or "").strip().lower()
    clean_p = (p or "").strip()
    clean_mch = (mch or "").strip().upper()
    pub_ip = request.client.host if request.client else ""
    fp = get_client_fingerprint()
    eff_mac = (mac or "").strip().upper() or fp["mac_address"]
    eff_lan = (lan_ip or "").strip() or fp["lan_ip"]

    if not _is_central_server(request):
        try:
            params = {"u": clean_u, "p": clean_p, "mch": clean_mch, "mac": eff_mac, "lan_ip": eff_lan}
            r = requests.get(f"{CENTRAL_SERVER_URL}/api/license/check-user-quota", params=params, timeout=5)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass

    return check_user_quota(clean_u, clean_p, clean_mch, mac_address=eff_mac, lan_ip=eff_lan, public_ip=pub_ip)

def _load_smtp_config() -> dict:
    """Loads optional direct Gmail SMTP config from env or data/smtp_config.json for 1-second email delivery."""
    env_email = os.environ.get("SMTP_EMAIL", "").strip()
    env_pass = os.environ.get("SMTP_APP_PASSWORD", "").strip().replace(" ", "")
    if env_email and env_pass:
        return {"email": env_email, "app_password": env_pass}
    try:
        from backend.storage import DATA_DIR
        cfg_path = os.path.join(DATA_DIR, "smtp_config.json")
        if os.path.exists(cfg_path):
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            em = str(data.get("email", "")).strip()
            pw = str(data.get("app_password", "")).strip().replace(" ", "")
            if em and pw:
                return {"email": em, "app_password": pw}
    except Exception:
        pass
    return {}


def _save_smtp_config(email: str, app_password: str):
    from backend.storage import DATA_DIR
    os.makedirs(DATA_DIR, exist_ok=True)
    cfg_path = os.path.join(DATA_DIR, "smtp_config.json")
    clean_em = (email or "").strip() or CONTACT_EMAIL
    clean_pw = (app_password or "").strip().replace(" ", "")
    tmp = cfg_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"email": clean_em, "app_password": clean_pw}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, cfg_path)


def _send_gmail_smtp(subject: str, info_rows: list, approve_links: list, override_cfg: Optional[dict] = None):
    """
    Sends rich HTML approval email directly via Google Gmail SMTP (465 SSL -> 587 STARTTLS fallback).
    Lands in Primary Inbox in ~1-2s (never Spam!) with valid Google DKIM/SPF.
    Returns (ok: bool, error_message: str).
    """
    cfg = override_cfg if override_cfg else _load_smtp_config()
    if not cfg or not cfg.get("email") or not cfg.get("app_password"):
        return False, "ยังไม่ได้ตั้งค่า Gmail App Password"
    try:
        import smtplib
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        from html import escape

        rows_html = "".join(
            f"<tr><td style='padding:8px 12px;border-bottom:1px solid #e2e8f0;color:#475569;font-weight:600;width:38%;'>{escape(k)}</td>"
            f"<td style='padding:8px 12px;border-bottom:1px solid #e2e8f0;color:#0f172a;font-family:monospace;'>{escape(str(v))}</td></tr>"
            for k, v in info_rows
        )
        btns_html = "".join(
            f"<a href='{escape(url)}' style='display:inline-block;margin:5px 6px 5px 0;padding:10px 16px;"
            f"background:{color};color:#ffffff;text-decoration:none;border-radius:8px;font-weight:700;font-size:13px;'>"
            f"{escape(label)}</a>"
            for label, url, color in approve_links
        )
        html_body = f"""
        <div style="font-family:'Segoe UI',Tahoma,sans-serif;max-width:640px;margin:0 auto;background:#ffffff;border:1px solid #cbd5e1;border-radius:12px;overflow:hidden;">
          <div style="background:#1e293b;color:#ffffff;padding:18px 22px;">
            <h2 style="margin:0;font-size:18px;">🔐 คำขอเปิดใช้งาน Customer Data Hub</h2>
          </div>
          <div style="padding:18px 22px;">
            <table style="width:100%;border-collapse:collapse;font-size:13px;">{rows_html}</table>
            <div style="margin-top:20px;padding-top:16px;border-top:2px solid #e2e8f0;">
              <div style="font-size:14px;font-weight:700;color:#0f172a;margin-bottom:10px;">⚡ คลิกปุ่มเพื่ออนุมัติทันที (1-Click Approval):</div>
              <div>{btns_html}</div>
            </div>
          </div>
        </div>
        """
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"Customer Data Hub <{cfg['email']}>"
        msg["To"] = CONTACT_EMAIL
        msg.attach(MIMEText(html_body, "html", "utf-8"))

        last_err = ""
        # Try Port 465 (SSL) first
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=12) as server:
                server.login(cfg["email"], cfg["app_password"])
                server.sendmail(cfg["email"], [CONTACT_EMAIL], msg.as_string())
            return True, ""
        except Exception as e465:
            last_err = str(e465)

        # Fallback to Port 587 (STARTTLS)
        try:
            with smtplib.SMTP("smtp.gmail.com", 587, timeout=12) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(cfg["email"], cfg["app_password"])
                server.sendmail(cfg["email"], [CONTACT_EMAIL], msg.as_string())
            return True, ""
        except Exception as e587:
            last_err = str(e587)

        print(f"[Email-SMTP] error: {last_err}", flush=True)
        return False, last_err
    except Exception as e:
        print(f"[Email-SMTP] fallback due to: {e}", flush=True)
        return False, str(e)


class SmtpConfigRequest(BaseModel):
    email: Optional[str] = CONTACT_EMAIL
    app_password: str


@app.get("/api/admin/smtp-config")
async def api_admin_get_smtp_config(request: Request):
    """Returns whether Direct Gmail SMTP is configured (syncs from Central VPS first)."""
    _require_admin_or_central_secret(request)
    if not _is_central_server(request):
        try:
            r = requests.get(
                f"{CENTRAL_SERVER_URL}/api/admin/smtp-config",
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=4
            )
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
    cfg = _load_smtp_config()
    return {
        "status": "ok",
        "configured": bool(cfg.get("email") and cfg.get("app_password")),
        "email": cfg.get("email") or CONTACT_EMAIL,
        "has_password": bool(cfg.get("app_password")),
        "source": "central" if _is_central_server(request) else "local"
    }


@app.post("/api/admin/smtp-config")
async def api_admin_save_smtp_config(req: SmtpConfigRequest, request: Request):
    """Saves Direct Gmail SMTP App Password on BOTH local PC and Central VPS (1-time setup for all clients!)."""
    _require_admin_or_central_secret(request)
    clean_em = (req.email or CONTACT_EMAIL).strip()
    clean_pw = (req.app_password or "").strip().replace(" ", "")
    if len(clean_pw) < 8:
        raise HTTPException(status_code=400, detail="กรุณากรอก Gmail App Password 16 หลักให้ถูกต้อง")

    _save_smtp_config(clean_em, clean_pw)
    synced_central = _is_central_server(request)
    if not synced_central:
        try:
            r = requests.post(
                f"{CENTRAL_SERVER_URL}/api/admin/smtp-config",
                json={"email": clean_em, "app_password": clean_pw},
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=5
            )
            if r.status_code == 200:
                synced_central = True
        except Exception:
            pass
    return {
        "status": "ok",
        "email": clean_em,
        "configured": True,
        "synced_central": synced_central,
        "message": "บันทึกการตั้งค่า Gmail SMTP สำเร็จ! อีเมลขออนุมัติจะเข้ากล่องหลัก (Inbox) ภายใน 1-2 วินาทีและไม่เข้าเมล์ขยะ"
    }


@app.post("/api/admin/smtp-test")
async def api_admin_test_smtp(request: Request):
    """Sends a real test email via Gmail SMTP immediately and reports exact latency or error."""
    _require_admin_or_central_secret(request)
    from datetime import datetime
    t0 = time.time()
    # If running on local Admin PC and Central has SMTP configured, test via Central VPS so we verify the live production path!
    if not _is_central_server(request):
        try:
            r = requests.post(
                f"{CENTRAL_SERVER_URL}/api/admin/smtp-test",
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=16
            )
            if r.status_code == 200:
                return r.json()
            if r.status_code == 400:
                d = r.json()
                raise HTTPException(status_code=400, detail=d.get("detail", "ทดสอบส่งอีเมลไม่สำเร็จ"))
        except HTTPException:
            raise
        except Exception:
            pass

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ok, err = _send_gmail_smtp(
        subject=f"[Customer Data Hub] ทดสอบแจ้งเตือนเข้า Inbox สำเร็จ ({now_str})",
        info_rows=[
            ("สถานะระบบ", "เชื่อมต่อ Gmail SMTP โดยตรงสำเร็จ 100%"),
            ("เวลาทดสอบ", now_str),
            ("ผลลัพธ์", "อีเมลขออนุมัติจากลูกค้าทุกเครื่องจะเข้ากล่องจดหมายหลัก (Inbox) ภายใน 1-2 วินาที ไม่เข้าเมล์ขยะแน่นอน"),
        ],
        approve_links=[]
    )
    elapsed_ms = int((time.time() - t0) * 1000)
    if not ok:
        raise HTTPException(status_code=400, detail=f"ส่งอีเมลไม่สำเร็จ: {err}")
    return {
        "status": "ok",
        "elapsed_ms": elapsed_ms,
        "message": f"✅ ส่งอีเมลทดสอบเข้ากล่องหลัก {CONTACT_EMAIL} สำเร็จภายใน {elapsed_ms/1000:.1f} วินาที! (ลองเช็กแจ้งเตือนใน Gmail ได้เลย)"
    }


def _dispatch_approval_email_bg(payload: dict, info_rows: list, approve_links: list, origin_url: str = "http://localhost:8088"):
    """Dispatches approval email in background thread (never blocks UI!). Prefers Direct Gmail SMTP, falls back to FormSubmit."""
    def _worker():
        # 1. Try ultra-fast Direct Gmail SMTP (1-2s straight to Primary Inbox, never Spam!)
        ok_smtp, _ = _send_gmail_smtp(payload.get("_subject", "Customer Data Hub Request"), info_rows, approve_links)
        if ok_smtp:
            print(f"[Email] Sent directly via Gmail SMTP to {CONTACT_EMAIL}", flush=True)
            return
        # 2. Fallback to FormSubmit AJAX (non-blocking with _captcha=false & 1 retry)
        fs_payload = dict(payload)
        fs_payload["_captcha"] = "false"
        headers = {
            "Accept": "application/json",
            "Origin": origin_url,
            "Referer": origin_url.rstrip("/") + "/",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
        }
        for attempt in range(2):
            try:
                r = requests.post(
                    f"https://formsubmit.co/ajax/{CONTACT_EMAIL}",
                    json=fs_payload,
                    headers=headers,
                    timeout=25
                )
                if r.status_code < 400:
                    print(f"[Email] Dispatched via FormSubmit (attempt {attempt+1}, HTTP {r.status_code})", flush=True)
                    return
            except Exception as e:
                print(f"[Email] FormSubmit attempt {attempt+1} error: {e}", flush=True)
            time.sleep(2.5)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


def _build_approval_email_artifacts(
    clean_u: str,
    clean_p: str,
    cust_name: str,
    phone: str,
    clean_machine: str,
    clean_mac: str,
    clean_lan: str,
    user_status_label: str,
    quota_desc: str
):
    from datetime import datetime
    import urllib.parse
    import base64

    cust_encoded = urllib.parse.quote(cust_name)
    mac_encoded = urllib.parse.quote(clean_mac)
    lan_encoded = urllib.parse.quote(clean_lan)
    pwd_b64 = base64.urlsafe_b64encode(clean_p.encode("utf-8")).decode("ascii")

    base_link = (
        f"{CENTRAL_SERVER_URL}/api/license/approve"
        f"?mch={clean_machine}&user={clean_u}&name={cust_encoded}&phone={phone}"
        f"&pwd={pwd_b64}&mac={mac_encoded}&lan_ip={lan_encoded}"
    )

    def _mk_link(d: int) -> str:
        tok = create_approval_token(clean_machine, d, clean_u)
        return f"{base_link}&days={d}&token={tok}"

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    subject = f"[Customer Data Hub] ขอเปิดใช้งาน: User {clean_u} ({quota_desc})"
    info_rows = [
        ("1. ชื่อผู้ใช้ (Username)", clean_u),
        ("2. ประเภทบัญชี", user_status_label),
        ("3. ชื่อลูกค้า / บริษัท", cust_name),
        ("4. เบอร์โทรติดต่อ", phone),
        ("5. รหัสประจำเครื่อง (Machine ID)", clean_machine),
        ("6. MAC Address / LAN IP", f"{clean_mac} / {clean_lan}"),
        ("7. ลำดับโควต้าสิทธิ์ (Username+MAC/IP)", quota_desc),
        ("8. วันเวลาที่ส่งคำขอ", now_str),
    ]
    approve_links = [
        ("✅ อนุมัติ 7 วัน", _mk_link(7), "#0284c7"),
        ("✅ อนุมัติ 15 วัน", _mk_link(15), "#0284c7"),
        ("✅ อนุมัติ 30 วัน", _mk_link(30), "#059669"),
        ("✅ อนุมัติ 60 วัน", _mk_link(60), "#059669"),
        ("✅ อนุมัติ 90 วัน", _mk_link(90), "#4f46e5"),
        ("✅ อนุมัติ 360 วัน", _mk_link(360), "#7c3aed"),
        ("♾️ อนุมัติ ตลอดชีพ", _mk_link(LIFETIME_DAYS), "#d97706"),
    ]
    payload = {
        "_subject": subject,
        "_template": "table",
        "_captcha": "false",
        "1. ชื่อผู้ใช้ (Username)": clean_u,
        "2. ประเภทบัญชี": user_status_label,
        "3. ชื่อลูกค้า / บริษัท": cust_name,
        "4. เบอร์โทรติดต่อ": phone,
        "5. รหัสประจำเครื่อง (Machine ID)": clean_machine,
        "6. MAC Address / LAN IP": f"{clean_mac} / {clean_lan}",
        "7. ลำดับโควต้าสิทธิ์ (Username+MAC/IP)": quota_desc,
        "8. วันเวลาที่ส่งคำขอ": now_str,
        "👉 [1. คลิกอนุมัติ 7 วัน]": approve_links[0][1],
        "👉 [2. คลิกอนุมัติ 15 วัน]": approve_links[1][1],
        "👉 [3. คลิกอนุมัติ 30 วัน (1 เดือน)]": approve_links[2][1],
        "👉 [4. คลิกอนุมัติ 60 วัน (2 เดือน)]": approve_links[3][1],
        "👉 [5. คลิกอนุมัติ 90 วัน (3 เดือน)]": approve_links[4][1],
        "👉 [6. คลิกอนุมัติ 360 วัน (1 ปี)]": approve_links[5][1],
        "👉 [7. คลิกอนุมัติ ตลอดชีพ (Lifetime)]": approve_links[6][1],
    }
    return payload, info_rows, approve_links


@app.post("/api/license/pending-request")
async def api_license_pending_request(req: LicenseEmailRequest, request: Request):
    """
    Central VPS instant queue endpoint (~0.03s):
    1) Validates quota & stores pending request immediately for Admin Control Center 1-Click approval.
    2) Dispatches email to mongkholkp001@gmail.com asynchronously (never blocks customer UI!).
    """
    clean_u = (req.username or "").strip().lower()
    clean_p = (req.password or "").strip()
    clean_machine = (req.machine_id or "").strip().upper()
    clean_mac = (req.mac_address or "").strip().upper()
    clean_lan = (req.lan_ip or "").strip()
    pub_ip = request.client.host if request.client else ""
    cust_name = (req.customer_name or "").strip() or clean_u
    phone = (req.phone or "").strip() or "-"

    if not clean_u or len(clean_u) < 3:
        raise HTTPException(status_code=400, detail="กรุณาระบุชื่อผู้ใช้ (Username) อย่างน้อย 3 ตัวอักษร")
    if not clean_p or len(clean_p) < 4:
        raise HTTPException(status_code=400, detail="กรุณากำหนดรหัสผ่าน (Password) อย่างน้อย 4 ตัวอักษร")

    quota = check_user_quota(clean_u, clean_p, clean_machine, mac_address=clean_mac, lan_ip=clean_lan, public_ip=pub_ip)
    if not quota.get("ok"):
        raise HTTPException(status_code=400, detail=quota.get("error", "การตรวจสอบชื่อผู้ใช้และรหัสผ่านไม่ผ่าน"))

    is_new = quota.get("is_new", True)
    user_status_label = "บัญชีผู้ใช้ใหม่ (เพิ่งลงทะเบียน)" if is_new else "บัญชีเดิมที่มีอยู่แล้ว"
    quota_desc = f"สิทธิ์ที่ {quota['slot_for_this_machine']} จากทั้งหมด {quota['max_machines']} สิทธิ์ (ปัจจุบันผูกแล้ว {quota['machine_count']} สิทธิ์)"
    if quota.get("quota_exceeded"):
        quota_desc = f"⚠️ แจ้งเตือน: ผู้ใช้ '{clean_u}' ใช้โควต้าครบ {quota['max_machines']} สิทธิ์แล้ว! (เครื่องเดิม: {', '.join(quota.get('current_machines', []))})"

    add_pending_request(
        username=clean_u,
        password=clean_p,
        customer_name=cust_name,
        phone=phone,
        machine_id=clean_machine,
        mac_address=clean_mac,
        lan_ip=clean_lan,
        public_ip=pub_ip,
        quota_desc=quota_desc,
        is_new=is_new
    )

    payload, info_rows, approve_links = _build_approval_email_artifacts(
        clean_u, clean_p, cust_name, phone, clean_machine, clean_mac, clean_lan, user_status_label, quota_desc
    )
    _dispatch_approval_email_bg(payload, info_rows, approve_links, origin_url=CENTRAL_SERVER_URL)

    return {
        "status": "ok",
        "queued_instantly": True,
        "email_dispatched_by": "central",
        "username": clean_u,
        "machine_id": clean_machine,
        "quota": quota
    }


@app.post("/api/license/request")
async def api_license_request_email(req: LicenseEmailRequest, request: Request):
    """
    Instant non-blocking activation request (<0.3s response!):
    1) Registers immediately in Central VPS Pending Queue (Admin sees it instantly in 'จัดการผู้ใช้').
    2) Dispatches approval email with ALL 7 links (7/15/30/60/90/360/Lifetime) asynchronously in background
       to mongkholkp001@gmail.com (prefers Direct Gmail SMTP if configured, else FormSubmit).
    """
    fp = get_client_fingerprint()
    clean_u = (req.username or "").strip().lower()
    clean_p = (req.password or "").strip()
    clean_machine = (req.machine_id or "").strip().upper() or fp["machine_id"]
    clean_mac = (req.mac_address or "").strip().upper() or fp["mac_address"]
    clean_lan = (req.lan_ip or "").strip() or fp["lan_ip"]
    pub_ip = request.client.host if request.client else ""
    cust_name = (req.customer_name or "").strip() or clean_u
    phone = (req.phone or "").strip() or "-"

    if not clean_u or len(clean_u) < 3:
        raise HTTPException(status_code=400, detail="กรุณาระบุชื่อผู้ใช้ (Username) อย่างน้อย 3 ตัวอักษร")
    if not clean_p or len(clean_p) < 4:
        raise HTTPException(status_code=400, detail="กรุณากำหนดรหัสผ่าน (Password) อย่างน้อย 4 ตัวอักษร")

    # Fast Path: Submit directly to Central VPS (~0.03s) which queues for Admin Panel + sends email in background!
    if not _is_central_server(request):
        try:
            r = requests.post(
                f"{CENTRAL_SERVER_URL}/api/license/pending-request",
                json={
                    "username": clean_u,
                    "password": clean_p,
                    "customer_name": cust_name,
                    "phone": phone,
                    "machine_id": clean_machine,
                    "mac_address": clean_mac,
                    "lan_ip": clean_lan
                },
                timeout=4
            )
            if r.status_code == 200:
                c_data = r.json()
                return {
                    "status": "ok",
                    "queued_instantly": True,
                    "message": f"ส่งคำขอสำเร็จทันที! แจ้งเตือนขึ้นหน้าแอดมินและส่งเข้าอีเมล {CONTACT_EMAIL} แล้ว (ผู้ดูแลระบบสามารถกดอนุมัติ 7/15/30/60/90/360 วัน หรือตลอดชีพ ได้ทันที)",
                    "username": clean_u,
                    "machine_id": clean_machine,
                    "mac_address": clean_mac,
                    "lan_ip": clean_lan,
                    "quota": c_data.get("quota")
                }
            elif r.status_code == 400:
                try:
                    detail = r.json().get("detail", "การตรวจสอบชื่อผู้ใช้และรหัสผ่านไม่ผ่าน")
                except Exception:
                    detail = "การตรวจสอบชื่อผู้ใช้และรหัสผ่านไม่ผ่าน"
                raise HTTPException(status_code=400, detail=detail)
        except HTTPException:
            raise
        except Exception:
            pass

    # Fallback / Direct Central Server Path: validate locally, queue locally, dispatch email in background (<0.2s)
    quota = None
    if not _is_central_server(request):
        try:
            params = {"u": clean_u, "p": clean_p, "mch": clean_machine, "mac": clean_mac, "lan_ip": clean_lan}
            r = requests.get(f"{CENTRAL_SERVER_URL}/api/license/check-user-quota", params=params, timeout=3)
            if r.status_code == 200:
                quota = r.json()
        except Exception:
            pass

    if not quota:
        quota = check_user_quota(clean_u, clean_p, clean_machine, mac_address=clean_mac, lan_ip=clean_lan, public_ip=pub_ip)

    if not quota.get("ok"):
        raise HTTPException(status_code=400, detail=quota.get("error", "การตรวจสอบชื่อผู้ใช้และรหัสผ่านไม่ผ่าน"))

    is_new = quota.get("is_new", True)
    user_status_label = "บัญชีผู้ใช้ใหม่ (เพิ่งลงทะเบียน)" if is_new else "บัญชีเดิมที่มีอยู่แล้ว"
    quota_desc = f"สิทธิ์ที่ {quota['slot_for_this_machine']} จากทั้งหมด {quota['max_machines']} สิทธิ์ (ปัจจุบันผูกแล้ว {quota['machine_count']} สิทธิ์)"
    if quota.get("quota_exceeded"):
        quota_desc = f"⚠️ แจ้งเตือน: ผู้ใช้ '{clean_u}' ใช้โควต้าครบ {quota['max_machines']} สิทธิ์แล้ว! (เครื่องเดิม: {', '.join(quota.get('current_machines', []))})"

    add_pending_request(
        username=clean_u,
        password=clean_p,
        customer_name=cust_name,
        phone=phone,
        machine_id=clean_machine,
        mac_address=clean_mac,
        lan_ip=clean_lan,
        public_ip=pub_ip,
        quota_desc=quota_desc,
        is_new=is_new
    )

    payload, info_rows, approve_links = _build_approval_email_artifacts(
        clean_u, clean_p, cust_name, phone, clean_machine, clean_mac, clean_lan, user_status_label, quota_desc
    )
    _dispatch_approval_email_bg(payload, info_rows, approve_links, origin_url="http://localhost:8088")

    return {
        "status": "ok",
        "queued_instantly": True,
        "message": f"ระบบได้ส่งคำขอพร้อมรหัสเครื่องและ MAC/IP ไปยังอีเมล {CONTACT_EMAIL} เรียบร้อยแล้ว! (ผู้ดูแลระบบสามารถกดอนุมัติ 7/15/30/60/90/360 วัน หรือตลอดชีพ ได้ทันที)",
        "username": clean_u,
        "machine_id": clean_machine,
        "mac_address": clean_mac,
        "lan_ip": clean_lan,
        "quota": quota
    }

@app.get("/api/license/approve", response_class=HTMLResponse)
async def api_license_approve(
    mch: str,
    days: int,
    token: str,
    request: Request,
    user: Optional[str] = "",
    name: Optional[str] = "",
    phone: Optional[str] = "",
    pwd: Optional[str] = "",
    mac: Optional[str] = "",
    lan_ip: Optional[str] = "",
    force: Optional[int] = 0
):
    """
    1-Click Email Approval Endpoint.
    Admin clicks link in Gmail (7/15/30/60/90/360 days or Lifetime=99999),
    which calls this endpoint on the Central Server (119.10.137.52:8000).
    """
    import urllib.parse
    import base64
    clean_u = (user or name or "ลูกค้า").strip().lower()
    clean_name = urllib.parse.unquote(name or user or "ลูกค้า")
    clean_mch = mch.strip().upper()
    clean_mac = urllib.parse.unquote(mac or "").strip().upper()
    clean_lan = urllib.parse.unquote(lan_ip or "").strip()
    pub_ip = request.client.host if request.client else ""
    raw_pwd = ""
    if pwd:
        try:
            raw_pwd = base64.urlsafe_b64decode(pwd.encode("ascii")).decode("utf-8")
        except Exception:
            raw_pwd = pwd

    # 1. Verify Token
    is_valid_tok = verify_approval_token(clean_mch, days, clean_u, token) or verify_approval_token(clean_mch, days, clean_name, token)
    if not is_valid_tok:
        return HTMLResponse(
            f"""
            <!DOCTYPE html>
            <html lang="th">
            <head><meta charset="utf-8"><title>ข้อผิดพลาดการอนุมัติ</title><meta name="viewport" content="width=device-width, initial-scale=1"></head>
            <body style="font-family: sans-serif; background: #0f172a; color: #fff; padding: 2rem; display: flex; justify-content: center; align-items: center; min-height: 80vh;">
                <div style="background: #1e293b; border: 1px solid #ef4444; border-radius: 1rem; padding: 2rem; max-width: 500px; text-align: center;">
                    <h2 style="color: #ef4444; margin-top: 0;">❌ ลิงก์อนุมัติไม่ถูกต้องหรือหมดอายุ</h2>
                    <p style="color: #94a3b8;">รหัสความปลอดภัย (Security Token) ไม่ตรงกับคำขอ กรุณาตรวจสอบอีเมลล่าสุดอีกครั้ง</p>
                </div>
            </body>
            </html>
            """,
            status_code=403
        )

    # 2. Record Approval with 2-condition slot counting (Username + MAC/IP)
    res = record_approval(
        customer_name=clean_name,
        machine_id=clean_mch,
        days=days,
        phone=phone,
        password=raw_pwd,
        username=clean_u,
        mac_address=clean_mac,
        lan_ip=clean_lan,
        public_ip=pub_ip,
        force_add=(force == 1)
    )
    if not res.get("ok"):
        force_url = (
            f"/api/license/approve?mch={clean_mch}&days={days}&user={clean_u}"
            f"&name={urllib.parse.quote(clean_name)}&phone={phone}&pwd={pwd}"
            f"&mac={urllib.parse.quote(clean_mac)}&lan_ip={urllib.parse.quote(clean_lan)}&token={token}&force=1"
        )
        return HTMLResponse(
            f"""
            <!DOCTYPE html>
            <html lang="th">
            <head><meta charset="utf-8"><title>โควต้าเครื่องเต็ม</title><meta name="viewport" content="width=device-width, initial-scale=1"></head>
            <body style="font-family: sans-serif; background: #0f172a; color: #fff; padding: 2rem; display: flex; justify-content: center; align-items: center; min-height: 80vh;">
                <div style="background: #1e293b; border: 1px solid #f59e0b; border-radius: 1rem; padding: 2rem; max-width: 540px;">
                    <h2 style="color: #f59e0b; margin-top: 0;">⚠️ ผู้ใช้ '{clean_u}' ใช้โควต้าครบกำหนดแล้ว!</h2>
                    <p style="color: #cbd5e1;">ชื่อผู้ใช้: <b>{clean_u}</b> ({clean_name})</p>
                    <p style="color: #cbd5e1;">MAC / IP ใหม่นี้: <code>{clean_mac or '-'} / {clean_lan or '-'}</code></p>
                    <p style="color: #cbd5e1;">รหัสเครื่อง: <code>{clean_mch}</code></p>
                    <p style="color: #fca5a5; font-size: 0.9rem;">{res.get('error')}</p>
                    <hr style="border: 0; border-top: 1px solid #334155; margin: 1.5rem 0;">
                    <p style="color: #94a3b8; font-size: 0.85rem;">หากคุณต้องการยืนยันอนุมัติเป็นกรณีพิเศษ (เพิ่มสิทธิ์ให้ผู้ใช้รายนี้) ให้กดปุ่มด้านล่าง:</p>
                    <a href="{force_url}" style="display: block; text-align: center; background: #f59e0b; color: #000; padding: 0.75rem 1rem; border-radius: 0.5rem; text-decoration: none; font-weight: bold; margin-top: 1rem;">
                        ⚠️ ยืนยันอนุมัติพิเศษ (เพิ่มสิทธิ์นี้)
                    </a>
                </div>
            </body>
            </html>
            """
        )

    slot_num = res["machine_slot"]
    total_mch = res["total_machines"]
    max_mch = res["max_machines"]
    exp_date = res["expire_date"]
    duration_label = "♾️ ตลอดชีพ (ไม่จำกัดวัน)" if res.get("is_lifetime") else f"{days} วัน"

    return HTMLResponse(
        f"""
        <!DOCTYPE html>
        <html lang="th">
        <head>
            <meta charset="utf-8">
            <title>อนุมัติสิทธิ์สำเร็จ - Customer Data Hub</title>
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <link href="https://fonts.googleapis.com/css2?family=Prompt:wght@400;600;700&family=JetBrains+Mono:wght@500&display=swap" rel="stylesheet">
            <style>
                body {{ font-family: 'Prompt', sans-serif; background: radial-gradient(circle at 10% 10%, #0f172a 0%, #090d16 100%); color: #f8fafc; padding: 1.5rem; display: flex; justify-content: center; align-items: center; min-height: 90vh; margin: 0; }}
                .card {{ background: rgba(30, 41, 59, 0.85); backdrop-filter: blur(12px); border: 1px solid rgba(16, 185, 129, 0.4); border-radius: 1.25rem; padding: 2.25rem; max-width: 540px; width: 100%; box-shadow: 0 25px 50px -12px rgba(0, 0, 0, 0.5); }}
                .badge {{ display: inline-block; background: rgba(16, 185, 129, 0.15); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.3); border-radius: 9999px; padding: 0.25rem 0.75rem; font-size: 0.75rem; font-weight: 600; margin-bottom: 1rem; }}
                .title {{ font-size: 1.5rem; font-weight: 700; color: #fff; margin: 0 0 0.5rem 0; display: flex; align-items: center; gap: 0.5rem; }}
                .subtitle {{ color: #94a3b8; font-size: 0.875rem; margin: 0 0 1.5rem 0; }}
                .row {{ display: flex; justify-content: space-between; padding: 0.65rem 0; border-bottom: 1px solid rgba(255, 255, 255, 0.08); font-size: 0.875rem; gap: 1rem; }}
                .label {{ color: #94a3b8; white-space: nowrap; }}
                .val {{ font-weight: 600; color: #f1f5f9; text-align: right; }}
                .code {{ font-family: 'JetBrains Mono', monospace; color: #38bdf8; font-size: 0.85rem; }}
                .quota-box {{ background: rgba(15, 23, 42, 0.8); border: 1px solid rgba(255, 255, 255, 0.1); border-radius: 0.75rem; padding: 1rem; margin-top: 1.25rem; font-size: 0.85rem; text-align: center; color: #cbd5e1; }}
                .footer-notice {{ margin-top: 1.5rem; text-align: center; color: #10b981; font-size: 0.875rem; font-weight: 600; }}
            </style>
        </head>
        <body>
            <div class="card">
                <span class="badge">● ระบบอนุมัติสิทธิ์และสร้างบัญชีอัตโนมัติ</span>
                <h1 class="title">🎉 อนุมัติสิทธิ์สำเร็จ!</h1>
                <p class="subtitle">ระบบได้เปิดสิทธิ์และผูกเงื่อนไข ชื่อผู้ใช้ + MAC/IP เรียบร้อยแล้ว</p>

                <div class="row"><span class="label">ชื่อผู้ใช้ (Username):</span><span class="val" style="color: #38bdf8;">{clean_u}</span></div>
                <div class="row"><span class="label">ชื่อลูกค้า / บริษัท:</span><span class="val">{clean_name}</span></div>
                <div class="row"><span class="label">สิทธิ์การใช้งาน:</span><span class="val" style="color: #a78bfa;">User (Member) ทั่วไป</span></div>
                <div class="row"><span class="label">ระยะเวลาที่อนุมัติ:</span><span class="val" style="color: #34d399;">{duration_label}</span></div>
                <div class="row"><span class="label">ใช้งานได้ถึงวันที่:</span><span class="val" style="color: #38bdf8;">{exp_date}</span></div>
                <div class="row"><span class="label">รหัสเครื่องที่อนุมัติ:</span><span class="val code">{clean_mch}</span></div>
                <div class="row"><span class="label">MAC / LAN IP:</span><span class="val code">{clean_mac or '-'} / {clean_lan or '-'}</span></div>
                <div class="row"><span class="label">ลำดับโควต้าสิทธิ์:</span><span class="val" style="color: #fbbf24;">สิทธิ์ที่ {slot_num} จากทั้งหมด {max_mch} สิทธิ์ (ผูกแล้ว {total_mch}/{max_mch})</span></div>

                <div class="quota-box">
                    💻 <b>สถานะโควต้า</b>: ผู้ใช้ <b>{clean_u}</b> ได้รับอนุมัติเรียบร้อยแล้ว<br>
                    เครื่องของลูกค้าจะปลดล็อกและเริ่มใช้งานได้โดยอัตโนมัติทันที (และหากอัปเดตโปรแกรมในอนาคตจะไม่ต้องขอสิทธิ์ใหม่ครับ)
                </div>

                <div class="footer-notice">
                    ✅ ดำเนินการเสร็จสมบูรณ์ คุณสามารถปิดหน้านี้ได้เลยครับ
                </div>
            </div>
        </body>
        </html>
        """
    )

@app.get("/api/license/check-online")
async def api_license_check_online(
    mch: str,
    request: Request,
    response: Response,
    mac: Optional[str] = "",
    lan_ip: Optional[str] = "",
    u: Optional[str] = ""
):
    """
    Called by client machines (localhost:8088) to check if admin approved or disabled their machine.
    Queries local DB first; if not on Central Server, queries Central VPS Server (119.10.137.52:8000).
    """
    clean_mch = (mch or "").strip().upper()
    clean_mac = (mac or "").strip().upper()
    clean_lan = (lan_ip or "").strip()
    clean_u = (u or "").strip().lower()
    pub_ip = request.client.host if request.client else ""

    if _is_central_server(request):
        rec = get_online_activation(clean_mch, mac_address=clean_mac, lan_ip=clean_lan, public_ip=pub_ip, username=clean_u)
        if rec.get("approved"):
            username = rec.get("username", "member")
            try:
                token = create_session_token(username)
                response.set_cookie(key=COOKIE_NAME, value=token, max_age=30*86400, httponly=True, samesite="lax")
                rec["auth_token"] = token
            except Exception:
                pass
        return rec

    # On client PC: query Central Server first so Admin disable/enable & updates take effect immediately!
    fp = get_client_fingerprint()
    eff_mac = clean_mac or fp["mac_address"]
    eff_lan = clean_lan or fp["lan_ip"]
    try:
        r = requests.get(
            f"{CENTRAL_SERVER_URL}/api/license/check-online",
            params={"mch": clean_mch, "mac": eff_mac, "lan_ip": eff_lan, "u": clean_u},
            timeout=3
        )
        if r.status_code == 200:
            data = r.json()
            if data.get("revoked") or data.get("disabled"):
                return data
            if data.get("approved") and data.get("license_key"):
                save_and_activate_license(data["license_key"])
                username = data.get("username", "member")
                try:
                    token = create_session_token(username)
                    response.set_cookie(key=COOKIE_NAME, value=token, max_age=30*86400, httponly=True, samesite="lax")
                    data["auth_token"] = token
                except Exception:
                    pass
                return data
    except Exception:
        pass

    # Fallback to local DB if Central Server unreachable
    local_rec = get_online_activation(clean_mch, mac_address=eff_mac, lan_ip=eff_lan, public_ip=pub_ip, username=clean_u)
    if local_rec.get("approved"):
        username = local_rec.get("username", "member")
        try:
            token = create_session_token(username)
            response.set_cookie(key=COOKIE_NAME, value=token, max_age=30*86400, httponly=True, samesite="lax")
            local_rec["auth_token"] = token
        except Exception:
            pass
        return local_rec

    return {"approved": False, "machine_id": clean_mch}

@app.post("/api/license/activate")
async def api_license_activate(req: LicenseActivateRequest):
    """Activates the system using provided license key."""
    res = save_and_activate_license(req.license_key)
    if not res.get("valid"):
        raise HTTPException(status_code=400, detail=res.get("message", "รหัสเปิดใช้งานไม่ถูกต้อง"))
    _live_status_cache["ts"] = 0.0
    return res

@app.post("/api/license/generate")
async def api_license_generate(req: LicenseGenerateRequest, admin: dict = Depends(require_admin)):
    """Admin endpoint to generate a license key directly from dashboard."""
    key = generate_license_key(
        customer=req.customer,
        expire_date=req.expire_date,
        machines=req.machines,
        max_machines=req.max_machines or 3
    )
    return {
        "status": "ok",
        "license_key": key,
        "customer": req.customer,
        "expire_date": "ตลอดชีพ" if is_lifetime_expire(req.expire_date) else req.expire_date,
        "machines": req.machines
    }

@app.get("/api/status")
async def get_status(job_id: Optional[str] = None, user: str = Depends(get_current_user)):
    if job_id:
        job = job_manager.get_job_by_id(job_id)
        if job:
            return job.to_dict()
    job = job_manager.get_user_current_job(user)
    return job.to_dict()

@app.post("/api/start")
async def start_crawl(req: StartRequest, request: Request, user: str = Depends(get_current_user)):
    # Verify Machine Hardware ID, License validity, and live Admin Revoke/Disable status!
    lic = _get_live_verified_license_status(request, force_refresh=True)
    if not lic.get("valid"):
        raise HTTPException(
            status_code=403,
            detail=lic.get("message", "ระบบยังไม่ได้รับการเปิดใช้งาน หรือใบอนุญาตถูกปิดสิทธิ์/หมดอายุ กรุณาติดต่อผู้ดูแลระบบ")
        )

    # Also check local disabled flag for non-admin users
    u_rec = get_user(user)
    if u_rec and u_rec.get("role") != "admin" and u_rec.get("disabled"):
        raise HTTPException(
            status_code=403,
            detail="⛔ บัญชีผู้ใช้นี้ถูกปิดสิทธิ์การใช้งานโดยผู้ดูแลระบบ กรุณาติดต่อผู้ดูแลระบบ"
        )

    if not req.cids:
        raise HTTPException(status_code=400, detail="กรุณาระบุเลขค้นหาอย่างน้อย 1 รายการ")

    # Record search usage telemetry (non-blocking)
    eff_user = lic.get("customer") if (user == "admin" and lic.get("customer") and lic.get("customer") != "jing") else user
    _send_telemetry_async(eff_user, event="search", count=len(req.cids), is_central=_is_central_server(request))

    try:
        job = job_manager.submit_job(
            user=user,
            cids=req.cids,
            mode=req.mode,
            job_name=req.job_name,
            headless=req.headless
        )
        return {
            "status": "started",
            "job_id": job.job_id,
            "total": len(req.cids),
            "mode": req.mode
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/stop")
async def stop_crawl(
    req: Optional[StopRequest] = None,
    job_id: Optional[str] = None,
    user: str = Depends(get_current_user)
):
    target_id = None
    if req and req.job_id:
        target_id = req.job_id
    elif job_id:
        target_id = job_id

    stopped = job_manager.stop_job(user=user, job_id=target_id)
    if stopped:
        return {"status": "stopping", "job_id": target_id}
    return {"status": "not_running_or_not_found"}

@app.post("/api/job/reset")
async def reset_single_job(
    req: Optional[JobResetRequest] = None,
    user: str = Depends(get_current_user)
):
    target_user = (req.user if req and req.user else user)
    target_job_id = (req.job_id if req and req.job_id else None)
    
    # Regular users can only reset their own jobs, Admin can reset any user's job
    if user.strip().lower() != "admin" and target_user.strip().lower() != user.strip().lower():
        raise HTTPException(status_code=403, detail="คุณสามารถรีเซ็ตเฉพาะงานของตนเองได้")

    cnt = job_manager.reset_user_job(user=target_user, job_id=target_job_id)
    return {
        "status": "ok",
        "message": f"รีเซ็ตและปลดล็อคสถานะงานสำเร็จ ({cnt} งาน)",
        "reset_count": cnt
    }

@app.post("/api/force-reset")
async def api_force_reset():
    """
    Emergency Force-Reset endpoint:
    Unconditionally stops all jobs, kills orphan webdriver processes, clears queue,
    resets memory & disk states to idle, and immediately unblocks the UI.
    """
    cnt = job_manager.force_reset_all(admin_user="system_emergency")
    if os.name == "nt":
        import subprocess
        try:
            subprocess.run("taskkill /F /IM chromedriver.exe /T", shell=True, capture_output=True)
            subprocess.run("taskkill /F /IM msedgedriver.exe /T", shell=True, capture_output=True)
        except Exception:
            pass

    return {
        "status": "ok",
        "message": f"รีเซ็ตระบบและบังคับปลดล็อคสถานะสำเร็จ ({cnt} งาน)",
        "stopped_count": cnt
    }

APP_VERSION = "2026.12.11.1"

@app.get("/api/client/version")
async def api_client_version():
    """Returns the current code bundle version for auto-sync."""
    return {"version": APP_VERSION, "name": "Customer Data Hub"}

@app.get("/api/client/download-code")
async def api_client_download_code():
    """Creates and streams a zip archive of backend/ and static/ for client auto-update."""
    import io
    import zipfile
    from fastapi.responses import Response

    buf = io.BytesIO()
    app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for folder in ["backend", "static"]:
            fpath = os.path.join(app_root, folder)
            if os.path.exists(fpath):
                for dirpath, _, filenames in os.walk(fpath):
                    if "__pycache__" in dirpath:
                        continue
                    for fn in filenames:
                        full = os.path.join(dirpath, fn)
                        rel = os.path.relpath(full, app_root)
                        z.write(full, rel)

    val = buf.getvalue()
    return Response(content=val, media_type="application/zip", headers={
        "Content-Disposition": 'attachment; filename="code_bundle.zip"'
    })

@app.post("/api/admin/reset-system")
async def admin_reset_system(admin: dict = Depends(require_admin)):
    cnt = job_manager.force_reset_all(admin_user=admin.get("username", "admin"))
    return {
        "status": "ok", 
        "message": f"รีเซ็ตระบบและสั่งหยุดงานที่ค้างสำเร็จ ({cnt} งาน)",
        "stopped_count": cnt
    }

@app.get("/api/jobs")
async def get_jobs_history(user: str = Depends(get_current_user)):
    history = job_manager.get_user_jobs_history(user=user)
    return {"status": "ok", "jobs": history}

# ------------------ Upload & Download ------------------
@app.post("/api/upload_excel")
async def upload_excel(file: UploadFile = File(...), user: str = Depends(get_current_user)):
    ext = os.path.splitext(file.filename)[1].lower()
    temp_path = os.path.join(DATA_DIR, f"upload_{int(time.time())}{ext}")
    with open(temp_path, "wb") as f:
        content = await file.read()
        f.write(content)

    cids = parse_excel_cids(temp_path)
    try:
        os.remove(temp_path)
    except Exception:
        pass

    if not cids:
        raise HTTPException(status_code=400, detail="ไม่พบเลขบัตรประชาชนในคอลัมน์แรกของไฟล์")

    return {
        "status": "ok",
        "filename": file.filename,
        "count": len(cids),
        "cids": cids[:5000],
        "preview": cids[:10]
    }

@app.get("/api/download")
async def download_excel(
    type: str = "combined",
    job_id: Optional[str] = None,
    token: Optional[str] = None,
    request: Request = None
):
    # Verify token from query or cookie
    auth_t = token or (request.cookies.get(COOKIE_NAME) if request else None)
    current_username = "admin"
    if auth_t:
        try:
            current_username = verify_session_token(auth_t)
        except Exception:
            raise HTTPException(status_code=401, detail="Unauthorized")

    target_job = None
    if job_id:
        target_job = job_manager.get_job_by_id(job_id)
    if not target_job:
        target_job = job_manager.get_user_current_job(current_username)

    target_path = None
    if target_job:
        if type == "siamchai":
            target_path = target_job.sc_excel_path
        elif type == "true":
            target_path = target_job.tr_excel_path
        else: # combined
            target_path = target_job.combined_excel_path or target_job.sc_excel_path or target_job.tr_excel_path

    # Resilient fallback: Find the latest generated Excel file if target_job is missing (e.g. after restart)
    if not target_path or not os.path.exists(target_path):
        candidates = []
        search_dirs = [RESULTS_DIR]
        if os.name == "nt":
            for extra in [r"C:\Siamchai_True_Hub\results", os.path.join(os.path.dirname(sys.executable if getattr(sys, "frozen", False) else __file__), "results")]:
                if os.path.exists(extra) and extra not in search_dirs:
                    search_dirs.append(extra)

        for r_dir in search_dirs:
            if os.path.exists(r_dir):
                for fname in os.listdir(r_dir):
                    if fname.endswith(".xlsx"):
                        full_p = os.path.join(r_dir, fname)
                        if type == "siamchai" and "siamchai" in fname:
                            candidates.append((os.path.getmtime(full_p), full_p))
                        elif type == "true" and "true" in fname:
                            candidates.append((os.path.getmtime(full_p), full_p))
                        elif type == "combined" and "combined" in fname:
                            candidates.append((os.path.getmtime(full_p), full_p))
                if not candidates and type == "combined":
                    for fname in os.listdir(r_dir):
                        if fname.endswith(".xlsx"):
                            full_p = os.path.join(r_dir, fname)
                            candidates.append((os.path.getmtime(full_p), full_p))
        if candidates:
            candidates.sort(reverse=True)
            target_path = candidates[0][1]

    if not target_path or not os.path.exists(target_path):
        raise HTTPException(status_code=404, detail="ยังไม่มีไฟล์ Excel ให้ดาวน์โหลดสำหรับส่วนนี้")

    return FileResponse(
        path=target_path,
        filename=os.path.basename(target_path),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

@app.get("/api/download/siamchai")
async def download_siamchai_excel(job_id: Optional[str] = None, token: Optional[str] = None, request: Request = None):
    return await download_excel(type="siamchai", job_id=job_id, token=token, request=request)

@app.get("/api/download/true")
async def download_true_excel(job_id: Optional[str] = None, token: Optional[str] = None, request: Request = None):
    return await download_excel(type="true", job_id=job_id, token=token, request=request)

@app.get("/api/download/combined")
async def download_combined_excel(job_id: Optional[str] = None, token: Optional[str] = None, request: Request = None):
    return await download_excel(type="combined", job_id=job_id, token=token, request=request)

# ------------------ Config & Central Credential Sync Endpoints ------------------
def _get_cred_sync_key() -> str:
    import hashlib
    return hashlib.sha256(f"{MASTER_SIGNING_SECRET}:CRED_SYNC".encode("utf-8")).hexdigest()


def _central_creds_path() -> str:
    return os.path.join(DATA_DIR, "central_credentials.json")


def _load_central_credentials() -> dict:
    p = _central_creds_path()
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    return d
        except Exception:
            pass
    cfg = load_config(sync_central=False)
    return {
        "siamchai_username": cfg.get("siamchai_username", ""),
        "siamchai_password": cfg.get("siamchai_password", ""),
        "true_username": cfg.get("true_username", ""),
        "true_password": cfg.get("true_password", ""),
        "updated_at": cfg.get("credentials_updated_at", ""),
    }


def _save_central_credentials(creds: dict):
    from datetime import datetime
    p = _central_creds_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    payload = {
        "siamchai_username": str(creds.get("siamchai_username") or "").strip(),
        "siamchai_password": str(creds.get("siamchai_password") or "").strip(),
        "true_username": str(creds.get("true_username") or "").strip(),
        "true_password": str(creds.get("true_password") or "").strip(),
        "updated_at": creds.get("updated_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp, p)
    return payload


class CentralCredentialsRequest(BaseModel):
    siamchai_username: Optional[str] = None
    siamchai_password: Optional[str] = None
    true_username: Optional[str] = None
    true_password: Optional[str] = None


@app.get("/api/client/credentials")
async def api_client_get_credentials(request: Request):
    """
    Authenticated endpoint for customer PCs to automatically pull the latest Siamchai & TrueCorp
    credentials from Central VPS whenever Admin updates them once on their own PC.
    """
    client_key = (request.headers.get("X-Client-Key") or "").strip()
    admin_sec = (request.headers.get("X-Admin-Secret") or "").strip()
    if client_key != _get_cred_sync_key() and admin_sec != MASTER_SIGNING_SECRET:
        raise HTTPException(status_code=403, detail="Unauthorized credential sync request")
    creds = _load_central_credentials()
    return {
        "status": "ok",
        "siamchai_username": creds.get("siamchai_username", ""),
        "siamchai_password": creds.get("siamchai_password", ""),
        "true_username": creds.get("true_username", ""),
        "true_password": creds.get("true_password", ""),
        "updated_at": creds.get("updated_at", ""),
    }


@app.post("/api/admin/sync-credentials")
async def api_admin_sync_credentials(req: CentralCredentialsRequest, request: Request):
    """
    Receives updated Siamchai/True credentials from Admin's PC and stores them on Central VPS
    so ALL customer PCs automatically pick them up on their next search!
    """
    _require_admin_or_central_secret(request)
    cur = _load_central_credentials()
    if req.siamchai_username is not None and req.siamchai_username.strip():
        cur["siamchai_username"] = req.siamchai_username.strip()
    if req.siamchai_password is not None and req.siamchai_password.strip() and "••••" not in req.siamchai_password:
        cur["siamchai_password"] = req.siamchai_password.strip()
    if req.true_username is not None and req.true_username.strip():
        cur["true_username"] = req.true_username.strip()
    if req.true_password is not None and req.true_password.strip() and "••••" not in req.true_password:
        cur["true_password"] = req.true_password.strip()

    from datetime import datetime
    cur["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    saved = _save_central_credentials(cur)

    # Also update local config.json on this server
    cfg = load_config(sync_central=False)
    if saved["siamchai_username"]:
        cfg["siamchai_username"] = saved["siamchai_username"]
        cfg["siamchai_custom_override"] = True
    if saved["siamchai_password"]:
        cfg["siamchai_password"] = saved["siamchai_password"]
    if saved["true_username"]:
        cfg["true_username"] = saved["true_username"]
    if saved["true_password"]:
        cfg["true_password"] = saved["true_password"]
    cfg["credentials_updated_at"] = saved["updated_at"]
    save_config(cfg)

    return {"status": "ok", "updated_at": saved["updated_at"], "siamchai_username": saved["siamchai_username"], "true_username": saved["true_username"]}


@app.get("/api/config")
async def get_config_endpoint(admin: dict = Depends(require_admin)):
    cfg = load_config(sync_central=True)
    # Mask passwords
    masked = cfg.copy()
    if masked.get("web_password"):
        masked["web_password"] = "••••••••"
    if masked.get("siamchai_password"):
        masked["siamchai_password"] = "••••••••"
    if masked.get("true_password"):
        masked["true_password"] = "••••••••"
    return masked

@app.post("/api/config")
async def update_config_endpoint(req: ConfigUpdateRequest, request: Request, admin: dict = Depends(require_admin)):
    from backend.storage import _CRED_SYNC_CACHE
    cfg = load_config(sync_central=False)
    if req.web_username is not None and req.web_username.strip():
        cfg["web_username"] = req.web_username.strip()
    if req.web_password is not None and req.web_password.strip() and "••••" not in req.web_password:
        cfg["web_password"] = req.web_password.strip()

    if req.siamchai_username is not None and req.siamchai_username.strip():
        cfg["siamchai_username"] = req.siamchai_username.strip()
        cfg["siamchai_custom_override"] = True
    if req.siamchai_password is not None and req.siamchai_password.strip() and "••••" not in req.siamchai_password:
        cfg["siamchai_password"] = req.siamchai_password.strip()
        cfg["siamchai_custom_override"] = True

    if req.true_username is not None and req.true_username.strip():
        cfg["true_username"] = req.true_username.strip()
    if req.true_password is not None and req.true_password.strip() and "••••" not in req.true_password:
        cfg["true_password"] = req.true_password.strip()

    if req.headless is not None:
        cfg["headless"] = req.headless

    save_config(cfg)
    _CRED_SYNC_CACHE["ts"] = 0.0
    _CRED_SYNC_CACHE["data"] = None

    # Automatically push Siamchai & True credentials to Central VPS so ALL customer PCs update instantly!
    synced_central = False
    if _is_central_server(request):
        _save_central_credentials(cfg)
        synced_central = True
    else:
        try:
            r = requests.post(
                f"{CENTRAL_SERVER_URL}/api/admin/sync-credentials",
                json={
                    "siamchai_username": cfg.get("siamchai_username", ""),
                    "siamchai_password": cfg.get("siamchai_password", ""),
                    "true_username": cfg.get("true_username", ""),
                    "true_password": cfg.get("true_password", ""),
                },
                headers={"X-Admin-Secret": MASTER_SIGNING_SECRET},
                timeout=5
            )
            if r.status_code == 200:
                synced_central = True
        except Exception:
            pass

    return {
        "status": "ok",
        "synced_central": synced_central,
        "message": (
            "✅ บันทึกและซิงก์รหัสสยามชัย/ทรูขึ้นเซิร์ฟเวอร์กลางสำเร็จ! เครื่องลูกค้าทุกเครื่องจะอัปเดตตามอัตโนมัติทันที"
            if synced_central
            else "✅ บันทึกบนเครื่องนี้สำเร็จ (ยังไม่ได้ซิงก์ขึ้นเซิร์ฟเวอร์กลาง — กรุณาอัปเดต VPS ก่อน)"
        )
    }

# ------------------ WebSocket ------------------
@app.websocket("/ws/status")
async def websocket_status(websocket: WebSocket, token: Optional[str] = None, job_id: Optional[str] = None):
    await websocket.accept()
    active_websockets.append(websocket)
    user = "admin"
    if token:
        try:
            user = verify_session_token(token)
        except Exception:
            pass
    try:
        while True:
            if job_id:
                job = job_manager.get_job_by_id(job_id)
                if not job:
                    job = job_manager.get_user_current_job(user)
            else:
                job = job_manager.get_user_current_job(user)
            data = job.to_dict()
            await websocket.send_json(data)
            await asyncio.sleep(0.7)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        if websocket in active_websockets:
            active_websockets.remove(websocket)
