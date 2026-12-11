import os
import re
import time
import tempfile
import shutil
import threading
import requests
from typing import Dict, List, Optional, Callable
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.action_chains import ActionChains
from backend.browser_factory import create_robust_driver

LOGIN_URL = "https://secure2021-web.siamchai.net/"
INSPECTION_URL = "https://secure2021-web.siamchai.net/#/installment/inspection"
SIAMCHAI_API_BASE = "https://secure2021-be.siamchai.net/securestock/api/installmentprint"

OUTPUT_COLUMNS = [
    "เลขบัตรที่ใช้ค้นหา", "ชื่อ-นามสกุล", "สถานะ",
    "เลขบัตรประชาชนผู้เช่าซื้อ", "ชื่อ-นามสกุลผู้เช่าซื้อ", "เบอร์โทรผู้เช่าซื้อ",
    "ที่อยู่ตามบัตรประชาชนผู้เช่าซื้อ", "ที่อยู่ปัจจุบันผู้เช่าซื้อ",
    "ที่อยู่ที่ทำงานผู้เช่าซื้อ", "เบอร์โทรที่ทำงาน", "ตำแหน่ง",
    "เลขบัตรประชาชนผู้ค้ำ", "ชื่อ-นามสกุลผู้ค้ำ", "เบอร์โทรผู้ค้ำ",
    "ความสัมพันธ์", "ที่อยู่ผู้ค้ำ", "ที่ทำงานผู้ค้ำ"
]

GLOBAL_DRIVER_LOCK = threading.Lock()

class SiamchaiCrawler:
    def __init__(
        self,
        username: str,
        password: str,
        headless: bool = True,
        log_callback: Optional[Callable[[str], None]] = None,
        progress_callback: Optional[Callable[[int, int, Dict], None]] = None,
    ):
        self.username = username
        self.password = password
        self.headless = headless
        self.log_callback = log_callback
        self.progress_callback = progress_callback
        self.driver: Optional[webdriver.Chrome] = None
        self.profile_dir: Optional[str] = None
        self.is_running = False
        self.stop_requested = False
        self.last_screenshot_bytes: Optional[bytes] = None
        self.lock = threading.Lock()
        self.last_draft_info = ("", "")
        self.staff_id: int = 9367
        self.shop_id: int = 1005
        self._api_cookies: Dict[str, str] = {}

    def log(self, msg: str):
        if self.log_callback:
            self.log_callback(msg)
        else:
            try:
                print(f"[Siamchai] {msg}")
            except Exception:
                safe_msg = msg.encode("ascii", errors="replace").decode("ascii")
                print(f"[Siamchai] {safe_msg}")

    def capture_screen(self):
        if not self.driver:
            return
        try:
            png = self.driver.get_screenshot_as_png()
            with self.lock:
                self.last_screenshot_bytes = png
        except Exception:
            pass

    def get_screenshot_bytes(self) -> Optional[bytes]:
        with self.lock:
            return self.last_screenshot_bytes

    def find_browser(self):
        # 1. Linux candidates (Render, Docker, VPS)
        if os.name != "nt":
            render_chrome = "/opt/render/project/.render/chrome/opt/google/chrome/google-chrome"
            if os.path.exists(render_chrome):
                return "chrome", render_chrome

            for binary in ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]:
                p = shutil.which(binary)
                if p:
                    return "chrome", p
            for p in ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium", "/usr/bin/chromium-browser"]:
                if os.path.exists(p):
                    return "chrome", p

        # 2. Windows candidates
        candidates = [
            ("chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            ("chrome", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            ("chrome", os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")),
            ("brave", r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"),
            ("edge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            ("edge", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        ]
        for name, p in candidates:
            if os.path.exists(p):
                return name, p
        return "chrome", None

    def create_driver(self):
        if self.driver:
            try:
                self.driver.quit()
            except Exception:
                pass
            self.driver = None
        if self.profile_dir and os.path.exists(self.profile_dir):
            try:
                shutil.rmtree(self.profile_dir, ignore_errors=True)
            except Exception:
                pass
            self.profile_dir = None

        self.profile_dir = tempfile.mkdtemp(prefix="siamchai_hub_profile_")
        self.driver, _ = create_robust_driver(
            headless=self.headless,
            profile_dir=self.profile_dir,
            log_fn=self.log
        )

        self.driver.set_page_load_timeout(45)
        self.driver.implicitly_wait(0)

    def is_loading_overlay_active(self) -> bool:
        if not self.driver:
            return False
        loader_selectors = [
            ".ui.dimmer.active",
            ".ui.active.loader",
            ".k-loading-mask",
            ".k-loading-image",
            ".k-loading-color",
            ".loading-spinner",
            ".spinner-border",
            ".blockOverlay",
            "div.loading",
            "div.spinner",
            "#loading-img",
            "#loading-spinner",
        ]
        for sel in loader_selectors:
            try:
                for el in self.driver.find_elements(By.CSS_SELECTOR, sel):
                    if el.is_displayed():
                        sz = el.size
                        if sz.get("width", 0) > 8 and sz.get("height", 0) > 8:
                            return True
            except Exception:
                pass
        return False

    def _reset_xhr_tracker(self):
        """Installs/resets XHR & fetch tracker with HTTP status tracking (detects 502 Bad Gateway / CORS drops!)."""
        try:
            self.driver.execute_script("""
                if (!window.__cdhXhrHookedV2) {
                    window.__cdhXhrHookedV2 = true;
                    window.__cdhPending = 0;
                    window.__cdhCompleted = 0;
                    window.__cdhOk = 0;
                    window.__cdhFail = 0;
                    const origSend = XMLHttpRequest.prototype.send;
                    XMLHttpRequest.prototype.send = function() {
                        window.__cdhPending++;
                        this.addEventListener('loadend', () => {
                            window.__cdhPending = Math.max(0, window.__cdhPending - 1);
                            window.__cdhCompleted++;
                            const st = Number(this.status || 0);
                            if (st >= 200 && st < 400) {
                                window.__cdhOk++;
                            } else if (st === 0 || st >= 500) {
                                window.__cdhFail++;
                            }
                        });
                        return origSend.apply(this, arguments);
                    };
                    if (window.fetch) {
                        const origFetch = window.fetch;
                        window.fetch = function() {
                            window.__cdhPending++;
                            return origFetch.apply(this, arguments).then((resp) => {
                                if (resp && resp.status >= 200 && resp.status < 400) {
                                    window.__cdhOk++;
                                } else {
                                    window.__cdhFail++;
                                }
                                return resp;
                            }).catch((err) => {
                                window.__cdhFail++;
                                throw err;
                            }).finally(() => {
                                window.__cdhPending = Math.max(0, window.__cdhPending - 1);
                                window.__cdhCompleted++;
                            });
                        };
                    }
                }
                window.__cdhPending = 0;
                window.__cdhCompleted = 0;
                window.__cdhOk = 0;
                window.__cdhFail = 0;
            """)
        except Exception:
            pass

    def _get_xhr_state(self):
        """Returns (pending, completed, ok_count, fail_count)."""
        try:
            res = self.driver.execute_script(
                "return [window.__cdhPending || 0, window.__cdhCompleted || 0, window.__cdhOk || 0, window.__cdhFail || 0];"
            )
            if isinstance(res, list) and len(res) == 4:
                return int(res[0]), int(res[1]), int(res[2]), int(res[3])
        except Exception:
            pass
        return 0, 0, 0, 0

    def is_session_expired_or_logged_out(self) -> bool:
        """Returns True if Siamchai shows session timeout popup, undefined header, or signin page."""
        if not self.driver:
            return True
        try:
            curr_url = self.driver.current_url.lower()
            if "signin" in curr_url or "login" in curr_url:
                return True
        except Exception:
            return True

        try:
            body_txt = self.driver.find_element(By.TAG_NAME, "body").text or ""
            if any(k in body_txt for k in [
                "ขาดการติดต่อนานเกินไป",
                "ขาดการติดต่อกับระบบ",
                "กรุณาเข้าสู่ระบบใหม่อีกครั้ง",
                "Session Timeout",
                "undefined undefined",
                "ลงชื่อเข้าใช้ระบบ"
            ]):
                return True
        except Exception:
            pass
        return False

    def recover_driver_session(self):
        self.log("🔄 กำลังรีสตาร์ทเบราว์เซอร์สยามชัยและเชื่อมต่อระบบใหม่อัตโนมัติ...")
        self.close()
        time.sleep(2)
        self.login_and_prepare()

    def recover_session_if_needed(self) -> bool:
        if not self.driver:
            self.recover_driver_session()
            return True
        try:
            _ = self.driver.current_url
        except Exception:
            self.recover_driver_session()
            return True

        if self.is_session_expired_or_logged_out():
            self.log("⚠️ เซสชันสยามชัยหมดอายุหรือถูกตัดการเชื่อมต่อ! กำลังล็อกอินใหม่ด้วยเซสชันสดอัตโนมัติ...")
            self.dismiss_popups(timeout=1.5)
            time.sleep(0.8)
            self.ensure_login_and_inspection(force_relogin=True)
            return True

        return False

    def _has_login_form(self) -> bool:
        try:
            u = self.driver.find_elements(By.CSS_SELECTOR, '#user, input#user')
            p = self.driver.find_elements(By.CSS_SELECTOR, '#pass, input#pass, input[type="password"]')
            return bool(u and p and any(el.is_displayed() for el in p))
        except Exception:
            return False

    def _wait_for_login_or_dashboard(self, timeout: float = 12.0) -> str:
        """Waits until either the login form appears ('LOGIN_FORM') or dashboard is logged in ('LOGGED_IN')."""
        end = time.time() + timeout
        while time.time() < end:
            if self.stop_requested:
                return "STOP"
            if self._has_login_form():
                return "LOGIN_FORM"
            if not self.is_session_expired_or_logged_out():
                return "LOGGED_IN"
            self.dismiss_popups(timeout=0.5)
            time.sleep(0.35)
        return "TIMEOUT"

    def ensure_login_and_inspection(self, force_relogin: bool = False):
        try:
            if not self.driver:
                self.login_and_prepare()
                return True

            if force_relogin or self.is_session_expired_or_logged_out():
                for attempt in range(1, 4):
                    if self.stop_requested:
                        return False
                    self.dismiss_popups(timeout=1.2)
                    if not force_relogin and not self.is_session_expired_or_logged_out():
                        break

                    state = self._wait_for_login_or_dashboard(timeout=5.0)
                    if state == "LOGGED_IN" and not force_relogin:
                        break
                    if state != "LOGIN_FORM":
                        self.driver.get(LOGIN_URL)
                        state = self._wait_for_login_or_dashboard(timeout=10.0)

                    if state == "LOGGED_IN":
                        break
                    if state == "LOGIN_FORM":
                        self.perform_login_step()
                        # Wait up to 12s for slow Siamchai login redirect to complete!
                        after_end = time.time() + 12.0
                        while time.time() < after_end:
                            if not self.is_session_expired_or_logged_out():
                                break
                            body_t = ""
                            try:
                                body_t = self.driver.find_element(By.TAG_NAME, "body").text or ""
                            except Exception:
                                pass
                            if "ขาดการติดต่อนานเกินไป" in body_t or "ไม่ถูกต้อง" in body_t:
                                self.dismiss_popups(timeout=1.5)
                                break
                            time.sleep(0.4)

                    if not self.is_session_expired_or_logged_out():
                        break

                    # Dismiss timeout popup so Siamchai redirects to a fresh signin token
                    self.dismiss_popups(timeout=2.0)
                    time.sleep(1.2)

            self.dismiss_popups(timeout=2.0)
            self.ensure_inspection_page()
            return True
        except Exception as e:
            self.log(f"พยายามล็อกอินใหม่อัตโนมัติ: {e} -> ทำการรีสตาร์ทเบราว์เซอร์ใหม่")
            self.recover_driver_session()
            return True

    def clear_search_input(self):
        try:
            inputs = self.driver.find_elements(By.ID, "cus_nation_id")
            if inputs:
                inp = inputs[0]
                inp.click()
                inp.send_keys(Keys.CONTROL, "a")
                inp.send_keys(Keys.BACKSPACE)
                time.sleep(0.1)
                inp.send_keys(Keys.TAB)
                self.driver.execute_script("arguments[0].dispatchEvent(new Event('change', {bubbles:true})); arguments[0].blur();", inp)
        except Exception:
            pass
        time.sleep(0.3)

    def js_click(self, el):
        try:
            self.driver.execute_script("arguments[0].click();", el)
            return True
        except Exception:
            return False

    def close_dialog_if_open(self):
        try:
            candidates = self.driver.find_elements(
                By.CSS_SELECTOR,
                '.dialog-screen.show .flaticon-close47, .dialog .close, .dialog a.flex-button, span.flaticon-close47, .flaticon-close47'
            )
            for c in candidates:
                if c.is_displayed():
                    self.js_click(c)
                    time.sleep(0.3)
                    return True
        except Exception:
            pass

        try:
            for el in self.driver.find_elements(By.XPATH, '//*[normalize-space()="ปิด"]'):
                if el.is_displayed():
                    self.js_click(el)
                    time.sleep(0.3)
                    return True
        except Exception:
            pass
        return False

    def dismiss_popups(self, timeout=3):
        end = time.time() + timeout
        while time.time() < end:
            try:
                candidates = self.driver.find_elements(
                    By.XPATH,
                    '//span[contains(@class,"label") and (contains(text(),"รับทราบ") or contains(text(),"ตกลง") or contains(text(),"ปิด"))]/ancestor::a[1] | '
                    '//*[self::a or self::button][.//*[contains(text(),"รับทราบ") or contains(text(),"ตกลง") or contains(text(),"ปิด")] or contains(text(),"รับทราบ") or contains(text(),"ตกลง") or contains(text(),"ปิด")]'
                )
                for c in candidates:
                    if c.is_displayed():
                        self.js_click(c)
                        time.sleep(0.8)
                        self.capture_screen()
                        return True
            except Exception:
                pass
            time.sleep(0.3)
        return False

    def perform_login_step(self):
        self.dismiss_popups(1.0)
        wait = WebDriverWait(self.driver, 12)
        u_in = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, '#user, input#user')))
        p_in = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, '#pass, input#pass, input[type="password"]')))

        u_in.click()
        u_in.clear()
        u_in.send_keys(str(self.username))
        time.sleep(0.15)

        p_in.click()
        p_in.clear()
        p_in.send_keys(str(self.password))
        time.sleep(0.2)
        p_in.send_keys(Keys.ENTER)  # Validates and activates the button in React
        time.sleep(0.5)

        btns = self.driver.find_elements(
            By.XPATH,
            '//span[normalize-space()="เข้าสู่ระบบ"]/ancestor::a[1] | '
            '//*[self::a or self::button][normalize-space()="เข้าสู่ระบบ"]'
        )
        if btns:
            try:
                ActionChains(self.driver).move_to_element(btns[0]).click().perform()
            except Exception:
                self.js_click(btns[0])

    def ensure_inspection_page(self):
        self.dismiss_popups(timeout=1.5)
        try:
            el = self.driver.find_element(By.ID, "cus_nation_id")
            if el.is_displayed():
                return True
        except Exception:
            pass

        # If on securestock or root, direct navigation to INSPECTION_URL is fast and reliable
        if "inspection" not in self.driver.current_url:
            try:
                self.driver.get(INSPECTION_URL)
                time.sleep(1.5)
                self.dismiss_popups(timeout=1.5)
                el = WebDriverWait(self.driver, 10).until(EC.presence_of_element_located((By.ID, "cus_nation_id")))
                if el.is_displayed():
                    return True
            except Exception:
                pass

        # 1. Open favorite/module icon
        for sel in ["div.icon.flaticon-favorite22", ".flaticon-favorite22", "#module-panel .icon"]:
            for el in self.driver.find_elements(By.CSS_SELECTOR, sel):
                if el.is_displayed():
                    self.js_click(el)
                    time.sleep(1.0)
                    break

        # 2. Click 'เงินผ่อน'
        for el in self.driver.find_elements(By.XPATH, '//*[normalize-space()="เงินผ่อน"]'):
            if el.is_displayed():
                self.js_click(el)
                time.sleep(1.2)
                break

        # 3. Click 'ตรวจสอบประวัติ'
        for el in self.driver.find_elements(By.XPATH, '//*[normalize-space()="ตรวจสอบประวัติ"]'):
            if el.is_displayed():
                self.js_click(el)
                time.sleep(1.5)
                break

        # 4. Wait for cus_nation_id
        try:
            WebDriverWait(self.driver, 8).until(EC.presence_of_element_located((By.ID, "cus_nation_id")))
            return True
        except Exception:
            pass

        # Direct navigation fallback
        try:
            self.driver.get(INSPECTION_URL)
            WebDriverWait(self.driver, 8).until(EC.presence_of_element_located((By.ID, "cus_nation_id")))
            return True
        except Exception:
            return False

    def login_and_prepare(self):
        self.create_driver()
        self.log("กำลังเปิดหน้า Login สยามชัย...")
        self.driver.get(LOGIN_URL)
        self._wait_for_login_or_dashboard(timeout=12.0)
        self.dismiss_popups(timeout=1.2)

        for attempt in range(1, 4):
            if self.stop_requested:
                return
            # Check FIRST if already logged in (prevents crashing on #pass when slow Round 1 already succeeded!)
            if not self.is_session_expired_or_logged_out():
                break

            if attempt == 1:
                self.log(f"เข้าสู่ระบบสยามชัยด้วยรหัส {self.username}...")
            else:
                self.log(f"กำลังเชื่อมต่อเซสชันสยามชัยรอบที่ {attempt}...")

            try:
                state = self._wait_for_login_or_dashboard(timeout=6.0)
                if state == "LOGGED_IN":
                    break
                if state != "LOGIN_FORM":
                    self.driver.delete_all_cookies()
                    self.driver.get(LOGIN_URL)
                    state = self._wait_for_login_or_dashboard(timeout=12.0)

                if state == "LOGGED_IN":
                    break
                if state == "LOGIN_FORM":
                    self.perform_login_step()
                    # Patiently wait up to 12s for Siamchai login redirect instead of cutting off at 3.2s!
                    after_end = time.time() + 12.0
                    while time.time() < after_end:
                        if self.stop_requested:
                            return
                        if not self.is_session_expired_or_logged_out():
                            break
                        body_t = ""
                        try:
                            body_t = self.driver.find_element(By.TAG_NAME, "body").text or ""
                        except Exception:
                            pass
                        if "ขาดการติดต่อนานเกินไป" in body_t or "ไม่ถูกต้อง" in body_t:
                            self.dismiss_popups(timeout=1.5)
                            break
                        time.sleep(0.4)
            except Exception as e:
                self.log(f"⚠️ สยามชัยล็อกอินรอบ {attempt} ล่าช้า กำลังลองเชื่อมต่อใหม่...")
                try:
                    self.dismiss_popups(timeout=1.5)
                except Exception:
                    pass

            if not self.is_session_expired_or_logged_out():
                break

            # Dismiss "ขาดการติดต่อนานเกินไป" dialog so Siamchai redirects to a fresh signin token
            self.dismiss_popups(timeout=2.0)
            time.sleep(1.5)

        if self.is_session_expired_or_logged_out():
            raise RuntimeError("ไม่สามารถเข้าสู่ระบบสยามชัยได้ (เว็บสยามชัยอาจตอบสนองช้าหรือเซสชันถูกตัด) กรุณากดเริ่มค้นหาใหม่อีกครั้ง")

        # Dismiss confidentiality notice ("ห้ามเปิดเผยข้อมูล...") and navigate to inspection page
        self.dismiss_popups(timeout=2.0)
        self.ensure_inspection_page()
        self.capture_screen()
        self.log("✅ สยามชัยเข้าสู่ระบบและพร้อมค้นหาข้อมูลแล้ว")

    def ensure_back_to_search(self):
        try:
            inputs = self.driver.find_elements(By.ID, "cus_nation_id")
            if inputs and inputs[0].is_displayed():
                self.close_dialog_if_open()
                return True
        except Exception:
            pass

        for sel in ["div.act-back", ".act-back", '//*[normalize-space()="ย้อนกลับ"]']:
            try:
                elems = self.driver.find_elements(By.XPATH if sel.startswith("//") else By.CSS_SELECTOR, sel)
                for el in elems:
                    if el.is_displayed():
                        self.js_click(el)
                        time.sleep(0.8)
                        break
            except Exception:
                pass

        for el in self.driver.find_elements(By.XPATH, '//*[self::a or self::span or self::div][normalize-space()="ตรวจสอบประวัติ"]'):
            try:
                if el.is_displayed():
                    self.js_click(el)
                    time.sleep(0.8)
                    break
            except Exception:
                pass

        self.close_dialog_if_open()
        try:
            WebDriverWait(self.driver, 10).until(EC.presence_of_element_located((By.ID, "cus_nation_id")))
            return True
        except Exception:
            pass

        try:
            self.driver.get(INSPECTION_URL)
            WebDriverWait(self.driver, 10).until(EC.presence_of_element_located((By.ID, "cus_nation_id")))
            return True
        except Exception:
            return False

    def enter_search_cid(self, cid: str):
        wait = WebDriverWait(self.driver, 12)
        inp = wait.until(EC.presence_of_element_located((By.ID, "cus_nation_id")))
        try:
            inp.click()
        except Exception:
            self.js_click(inp)
        inp.send_keys(Keys.CONTROL, "a")
        inp.send_keys(Keys.BACKSPACE)
        time.sleep(0.1)
        # Reset XHR/fetch tracker right before typing CID so we track exact API completion
        self._reset_xhr_tracker()
        inp.send_keys(str(cid))
        time.sleep(0.15)
        inp.send_keys(Keys.ENTER)
        inp.send_keys(Keys.TAB)
        try:
            self.driver.execute_script("arguments[0].dispatchEvent(new Event('input', {bubbles:true})); arguments[0].dispatchEvent(new Event('change', {bubbles:true})); arguments[0].blur();", inp)
        except Exception:
            pass
        time.sleep(0.5)

    def wait_search_result(self, timeout=20):
        start_time = time.time()
        end_time = start_time + timeout
        empty_since = None
        loader_seen = False
        self.last_draft_info = ("", "")

        while time.time() < end_time:
            if self.stop_requested:
                return "STOP"

            if self.recover_session_if_needed():
                return "RETRY"

            # Real-time XHR/fetch + Semantic UI loading dimmer detection:
            # While Siamchai's backend API is still processing, NEVER cut off early!
            pending, completed, ok_cnt, fail_cnt = self._get_xhr_state()
            if pending > 0 or self.is_loading_overlay_active():
                loader_seen = True
                empty_since = None
                time.sleep(0.2)
                continue

            # Detect Siamchai 502 Bad Gateway / CORS-dropped backend failure IMMEDIATELY
            # so search_one() automatically retries until hitting a healthy 200 OK node!
            if fail_cnt > 0 and ok_cnt == 0 and (time.time() - start_time >= 0.4):
                return "API_ERROR_502"

            # 1. Check table rows FIRST (Real customer rows in database)
            real_rows = []
            try:
                rows = self.driver.find_elements(By.CSS_SELECTOR, "table tbody tr")
                for r in rows:
                    rtxt = r.text.strip()
                    if rtxt and "ไม่พบข้อมูล" not in rtxt and "No data" not in rtxt and "กำลังโหลด" not in rtxt:
                        real_rows.append(r)
                if real_rows:
                    return "FOUND"
            except Exception:
                real_rows = []

            # 2. Check draft popup (ONLY in actual visible dialogs, not table headers)
            try:
                dialogs = self.driver.find_elements(
                    By.CSS_SELECTOR,
                    '.dialog-screen.show, .dialog.show, .k-window, .modal.show, .swal-modal'
                )
                for d in dialogs:
                    if d.is_displayed():
                        dtxt = d.text.strip()
                        if "ร่างสัญญา" in dtxt:
                            id_m = re.search(r"เลขที่บัตรประชาชน\s*[:\s]?\s*(\d{13})", dtxt)
                            nm_m = re.search(r"ชื่อ\s*[:\s]?\s*([^\n\r]+?)(?:\s*ใช่ไหม|\s*คุณต้องการ|\s*$)", dtxt)
                            d_id = id_m.group(1) if id_m else ""
                            d_name = ""
                            if nm_m:
                                clean_n = re.sub(r"(?:ใช่ไหม|\?)$", "", nm_m.group(1)).strip()
                                if len(clean_n) < 60 and "นามสกุล" not in clean_n:
                                    d_name = clean_n
                            if d_id or d_name:
                                self.last_draft_info = (d_id, d_name)
                                break
            except Exception:
                pass

            # Close any unwanted notification dialog
            self.close_dialog_if_open()

            # 3. Check not found message
            not_found_displayed = False
            try:
                nf = self.driver.find_elements(By.XPATH, '//*[contains(text(),"ไม่พบข้อมูล") or contains(text(),"No data found") or contains(text(),"ไม่พบรายการ")]')
                if any(n.is_displayed() for n in nf):
                    not_found_displayed = True
            except Exception:
                pass

            now = time.time()
            if not real_rows:
                if empty_since is None:
                    empty_since = now
                else:
                    if completed > 0:
                        # API definitively completed and pending == 0; wait 1.0s for React DOM/popup settle
                        required_wait = 1.0
                    elif loader_seen or not_found_displayed:
                        required_wait = 1.5
                    else:
                        # Fallback if XHR wasn't observed yet: wait safely 4.0s
                        required_wait = 4.0
                    if (now - empty_since >= required_wait) and (now - start_time >= 1.2):
                        if self.last_draft_info[1] or self.last_draft_info[0]:
                            return "DRAFT"
                        return "NOT_FOUND"
            else:
                empty_since = None

            time.sleep(0.2)

        if self.last_draft_info[1] or self.last_draft_info[0]:
            return "DRAFT"
        return "NOT_FOUND"

    def click_first_arrow(self):
        selectors = [
            "span.flaticon-right244, .flaticon-right244",
            "table tbody tr a.flex-icon",
            "table tbody tr td:last-child a",
            "table tbody tr td:last-child button",
            "table tbody tr td a[title*='ดู']",
            "table tbody tr td a[title*='ราย']",
            "table tbody tr td a[href*='detail']",
            "table tbody tr td a[href*='Customer']",
            "table tbody tr td a[href*='customer']",
            "table tbody tr td i[class*='chevron']",
            "table tbody tr td i[class*='arrow']",
            "table tbody tr td i[class*='angle']",
            "table tbody tr td:first-child a",
            "table tbody tr a",
            "table tbody tr button",
            "table tbody tr"
        ]
        for sel in selectors:
            try:
                arrows = self.driver.find_elements(By.CSS_SELECTOR, sel)
                for a in arrows:
                    if a.is_displayed():
                        self.js_click(a)
                        time.sleep(0.8)
                        return True
            except Exception:
                pass
        return False

    def get_val_at_index(self, elem_id: str, idx: int = 0) -> str:
        try:
            els = self.driver.find_elements(By.ID, elem_id)
            if not els:
                els = self.driver.find_elements(By.NAME, elem_id)
            if not els:
                els = self.driver.find_elements(By.XPATH, f'//*[@id="{elem_id}" or @name="{elem_id}"]')
            if len(els) > idx:
                val = (els[idx].get_attribute("value") or els[idx].text or "").strip()
                if val:
                    return val
        except Exception:
            pass
        return ""

    def get_val(self, elem_id: str) -> str:
        return self.get_val_at_index(elem_id, 0)

    def clean_join(self, vals):
        clean = []
        for v in vals:
            v_str = str(v or "").strip()
            if v_str and v_str not in ["-", "--", "None", "null", "undefined", "nan"]:
                clean.append(v_str)
        return " ".join(clean)

    def extract_details(self, cid: str) -> Dict[str, str]:
        buyer_id = self.get_val_at_index("customer.nationid", 0)
        buyer_pre = self.get_val_at_index("customer.prename", 0)
        buyer_fn = self.get_val_at_index("customer.firstname", 0)
        buyer_ln = self.get_val_at_index("customer.lastname", 0)
        buyer_name = self.clean_join([buyer_pre, buyer_fn, buyer_ln])
        buyer_mob = self.get_val_at_index("cus_mobile", 0)

        # Address buyer
        card_addr = self.clean_join([
            self.get_val_at_index("addr1", 0), self.get_val_at_index("addr2", 0),
            self.get_val_at_index("tambon", 0), self.get_val_at_index("amphur", 0),
            self.get_val_at_index("province", 0), self.get_val_at_index("zipcode", 0)
        ])
        cur_addr = self.clean_join([
            self.get_val_at_index("addr1", 1), self.get_val_at_index("addr2", 1),
            self.get_val_at_index("tambon", 1), self.get_val_at_index("amphur", 1),
            self.get_val_at_index("province", 1), self.get_val_at_index("zipcode", 1)
        ]) or card_addr

        # Work buyer
        work_comp = self.get_val_at_index("work_company", 0)
        work_addr = self.clean_join([
            work_comp,
            self.get_val_at_index("addr1", 2), self.get_val_at_index("addr2", 2),
            self.get_val_at_index("tambon", 2), self.get_val_at_index("amphur", 2),
            self.get_val_at_index("province", 2), self.get_val_at_index("zipcode", 2)
        ])
        work_tel = self.get_val_at_index("tel", 0)
        work_type = self.get_val_at_index("work_type", 0)
        work_pos = self.get_val_at_index("work_position", 0)
        work_sal = self.get_val_at_index("work_salary", 0)
        pos_parts = [p for p in [work_type, work_pos] if p]
        if work_sal:
            pos_parts.append(f"เงินเดือน {work_sal}")
        buyer_pos = " ".join(pos_parts)

        # Guarantor
        co_id = self.get_val_at_index("co.nationid", 0)
        co_pre = self.get_val_at_index("co.prename", 0)
        co_fn = self.get_val_at_index("co.firstname", 0)
        co_ln = self.get_val_at_index("co.lastname", 0)
        co_name = self.clean_join([co_pre, co_fn, co_ln])
        co_mob = self.get_val_at_index("co.mobile", 0)
        co_rel = self.get_val_at_index("co_relation", 0)

        co_addr = self.clean_join([
            self.get_val_at_index("addr1", 3), self.get_val_at_index("addr2", 3),
            self.get_val_at_index("tambon", 3), self.get_val_at_index("amphur", 3),
            self.get_val_at_index("province", 3), self.get_val_at_index("zipcode", 3)
        ])

        co_comp = self.get_val_at_index("co_work_company", 0)
        co_work = self.clean_join([
            co_comp,
            self.get_val_at_index("addr1", 5), self.get_val_at_index("addr2", 5),
            self.get_val_at_index("tambon", 5), self.get_val_at_index("amphur", 5),
            self.get_val_at_index("province", 5), self.get_val_at_index("zipcode", 5)
        ])

        status = "ผู้เช่าซื้อ"
        clean_cid = re.sub(r"\D", "", str(cid))
        if clean_cid and co_id and clean_cid in re.sub(r"\D", "", co_id):
            status = "ผู้ค้ำประกัน"

        return {
            "เลขบัตรที่ใช้ค้นหา": str(cid),
            "ชื่อ-นามสกุล": co_name if status == "ผู้ค้ำประกัน" else buyer_name,
            "สถานะ": status,
            "เลขบัตรประชาชนผู้เช่าซื้อ": buyer_id,
            "ชื่อ-นามสกุลผู้เช่าซื้อ": buyer_name,
            "เบอร์โทรผู้เช่าซื้อ": buyer_mob,
            "ที่อยู่ตามบัตรประชาชนผู้เช่าซื้อ": card_addr,
            "ที่อยู่ปัจจุบันผู้เช่าซื้อ": cur_addr,
            "ที่อยู่ที่ทำงานผู้เช่าซื้อ": work_addr,
            "เบอร์โทรที่ทำงาน": work_tel,
            "ตำแหน่ง": buyer_pos,
            "เลขบัตรประชาชนผู้ค้ำ": co_id,
            "ชื่อ-นามสกุลผู้ค้ำ": co_name,
            "เบอร์โทรผู้ค้ำ": co_mob,
            "ความสัมพันธ์": co_rel,
            "ที่อยู่ผู้ค้ำ": co_addr,
            "ที่ทำงานผู้ค้ำ": co_work,
        }

    def make_not_found(self, cid: str) -> Dict[str, str]:
        row = {col: "" for col in OUTPUT_COLUMNS}
        row["เลขบัตรที่ใช้ค้นหา"] = str(cid)
        row["ชื่อ-นามสกุล"] = "ไม่พบข้อมูล"
        row["สถานะ"] = "ไม่พบข้อมูล"
        return row

    def _fmt_addr_obj(self, a: Optional[dict]) -> str:
        if not isinstance(a, dict):
            return ""
        parts = [
            str(a.get("addr1") or "").strip(),
            str(a.get("addr2") or "").strip(),
            str(a.get("tambon") or "").strip(),
            str(a.get("amphur") or "").strip(),
            str(a.get("province") or "").strip(),
            str(a.get("zipcode") or "").strip(),
        ]
        joined = self.clean_join(parts)
        if joined:
            return joined
        return str(a.get("full_address") or "").strip()

    def _api_post_retry(self, endpoint: str, payload: dict, max_retries: int = 16):
        """
        Resilient direct HTTPS POST to Siamchai backend with Connection: close.
        Bypasses Chrome CORS preflight 502-pinning so even when Siamchai's openresty cluster
        throws 50-75% 502 Bad Gateway, retries cleanly land on a healthy 200 OK node in ~1-2s!
        """
        url = f"{SIAMCHAI_API_BASE}/{endpoint.lstrip('/')}"
        headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/json; charset=utf-8",
            "Origin": "https://secure2021-web.siamchai.net",
            "Referer": "https://secure2021-web.siamchai.net/securestock/",
            "Connection": "close",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        }
        last_status = 0
        for attempt in range(max_retries):
            if self.stop_requested:
                return None, "STOP"
            try:
                r = requests.post(url, json=payload, headers=headers, timeout=12)
                last_status = r.status_code
                if r.status_code == 200:
                    try:
                        return r.json(), "OK"
                    except Exception:
                        pass
                if r.status_code in (500, 502, 503, 504):
                    time.sleep(0.25 if attempt < 6 else 0.5)
                    continue
                # Non-retryable HTTP error (e.g. 401/403/404)
                return None, f"HTTP_{r.status_code}"
            except Exception:
                time.sleep(0.35)
        return None, f"HTTP_{last_status or 502}"

    def _search_one_direct_api(self, cid_str: str) -> Optional[Dict[str, str]]:
        """
        Fast, 502-resilient direct API search returning ALL 17 OUTPUT_COLUMNS identical to the web UI.
        Returns dict on definitive result (FOUND / DRAFT / NOT_FOUND / 502_DOWN), or None to fall back to browser UI.
        """
        clean_cid = re.sub(r"\D", "", cid_str)
        if not clean_cid:
            return self.make_not_found(cid_str)

        insp, st = self._api_post_retry(
            "inspection/inspect",
            {
                "id": clean_cid,
                "ref": "cus_nation_id",
                "inspect_acl": True,
                "inspect_acl_c": True,
                "staffid": self.staff_id,
                "shopid": self.shop_id,
            },
            max_retries=16,
        )
        if st == "STOP":
            return self.make_not_found(cid_str)
        if st != "OK" or not isinstance(insp, dict):
            if st in ("HTTP_502", "HTTP_503", "HTTP_504", "HTTP_500"):
                self.log(f"⚠️ เว็บสยามชัยล่ม ({st}) ต่อเนื่อง 16 ครั้งสำหรับเลข {cid_str}")
                row = self.make_not_found(cid_str)
                row["ชื่อ-นามสกุล"] = f"เว็บสยามชัยล่ม ({st})"
                row["สถานะ"] = f"เว็บสยามชัยล่ม ({st})"
                return row
            return None

        if not insp.get("status"):
            return self.make_not_found(cid_str)

        data = insp.get("data") or {}
        contracts = data.get("contracts") or []
        person = data.get("person") if isinstance(data.get("person"), dict) else {}
        addresses = data.get("addresses") if isinstance(data.get("addresses"), list) else []

        # Case 1: Has installment contract(s) -> fetch full 17-column details via contract/getById
        if contracts and isinstance(contracts[0], dict) and contracts[0].get("id"):
            contract_id = contracts[0]["id"]
            role_type = str(contracts[0].get("role_type") or "").strip().lower()
            det, dst = self._api_post_retry("contract/getById", {"id": contract_id}, max_retries=16)
            if dst == "OK" and isinstance(det, dict) and isinstance(det.get("contract"), dict):
                c = det["contract"]
                addr_map = c.get("address") if isinstance(c.get("address"), dict) else {}
                cust = c.get("customer") if isinstance(c.get("customer"), dict) else {}
                co = c.get("co") if isinstance(c.get("co"), dict) else {}

                buyer_id = str(cust.get("nationid") or "").strip()
                buyer_name = self.clean_join([
                    str(c.get("cus_prename") or cust.get("prename") or ""),
                    str(c.get("cus_firstname") or cust.get("firstname") or ""),
                    str(c.get("cus_lastname") or cust.get("lastname") or ""),
                ]) or str(cust.get("fullname") or "").strip()
                buyer_mob = str(c.get("cus_mobile") or cust.get("mobile") or "").strip()

                card_addr = self._fmt_addr_obj(addr_map.get("CARD"))
                cur_addr = self._fmt_addr_obj(addr_map.get("HOME"))
                work_obj = addr_map.get("WORK") if isinstance(addr_map.get("WORK"), dict) else {}
                work_comp = str(c.get("work_company") or "").strip()
                work_addr = self.clean_join([work_comp, self._fmt_addr_obj(work_obj)])
                work_tel = str(work_obj.get("tel") or "").strip()

                work_type = str(c.get("work_type") or "").strip()
                work_pos = str(c.get("work_position") or "").strip()
                work_sal = str(c.get("work_salary") or "").strip()
                if work_sal in ("0", "0.00", "None"):
                    work_sal = ""
                pos_parts = [p for p in [work_type, work_pos] if p]
                if work_sal:
                    pos_parts.append(f"เงินเดือน {work_sal}")
                buyer_pos = " ".join(pos_parts)

                co_id = str(co.get("nationid") or "").strip()
                co_name = self.clean_join([
                    str(c.get("co_prename") or co.get("prename") or ""),
                    str(c.get("co_firstname") or co.get("firstname") or ""),
                    str(c.get("co_lastname") or co.get("lastname") or ""),
                ]) or str(co.get("fullname") or "").strip()
                co_mob = str(c.get("co_mobile") or co.get("mobile") or "").strip()
                co_rel = str(c.get("co_relation") or "").strip()

                co_addr = self._fmt_addr_obj(addr_map.get("COHOME") or addr_map.get("COCARD"))
                co_comp = str(c.get("co_work_company") or "").strip()
                co_work = self.clean_join([co_comp, self._fmt_addr_obj(addr_map.get("COWORK"))])

                status = "ผู้เช่าซื้อ"
                if role_type == "co" or (clean_cid and co_id and clean_cid in re.sub(r"\D", "", co_id)):
                    status = "ผู้ค้ำประกัน"

                return {
                    "เลขบัตรที่ใช้ค้นหา": cid_str,
                    "ชื่อ-นามสกุล": co_name if status == "ผู้ค้ำประกัน" else buyer_name,
                    "สถานะ": status,
                    "เลขบัตรประชาชนผู้เช่าซื้อ": buyer_id,
                    "ชื่อ-นามสกุลผู้เช่าซื้อ": buyer_name,
                    "เบอร์โทรผู้เช่าซื้อ": buyer_mob,
                    "ที่อยู่ตามบัตรประชาชนผู้เช่าซื้อ": card_addr,
                    "ที่อยู่ปัจจุบันผู้เช่าซื้อ": cur_addr,
                    "ที่อยู่ที่ทำงานผู้เช่าซื้อ": work_addr,
                    "เบอร์โทรที่ทำงาน": work_tel,
                    "ตำแหน่ง": buyer_pos,
                    "เลขบัตรประชาชนผู้ค้ำ": co_id,
                    "ชื่อ-นามสกุลผู้ค้ำ": co_name,
                    "เบอร์โทรผู้ค้ำ": co_mob,
                    "ความสัมพันธ์": co_rel,
                    "ที่อยู่ผู้ค้ำ": co_addr,
                    "ที่ทำงานผู้ค้ำ": co_work,
                }

        # Case 2: Person exists in Siamchai DB without finalized contract (Draft / Person record)
        if person:
            p_name = self.clean_join([
                str(person.get("prename") or ""),
                str(person.get("firstname") or ""),
                str(person.get("lastname") or ""),
            ]) or str(person.get("fullname") or "").strip()
            p_id = str(person.get("nationid") or clean_cid).strip()
            p_mob = str(person.get("mobile") or "").strip()
            addr_by_type = {str(a.get("type") or "").upper(): a for a in addresses if isinstance(a, dict)}
            if p_name:
                row = self.make_not_found(cid_str)
                row["ชื่อ-นามสกุล"] = p_name
                row["สถานะ"] = "ร่างสัญญา"
                row["เลขบัตรประชาชนผู้เช่าซื้อ"] = p_id
                row["ชื่อ-นามสกุลผู้เช่าซื้อ"] = p_name
                row["เบอร์โทรผู้เช่าซื้อ"] = p_mob
                row["ที่อยู่ตามบัตรประชาชนผู้เช่าซื้อ"] = self._fmt_addr_obj(addr_by_type.get("CARD"))
                row["ที่อยู่ปัจจุบันผู้เช่าซื้อ"] = self._fmt_addr_obj(addr_by_type.get("HOME"))
                row["ที่อยู่ที่ทำงานผู้เช่าซื้อ"] = self._fmt_addr_obj(addr_by_type.get("WORK"))
                return row

        return self.make_not_found(cid_str)

    def search_one(self, cid: str) -> Dict[str, str]:
        cid_str = str(cid).strip()
        if not cid_str or self.stop_requested:
            return self.make_not_found(cid)

        # Fast 502-resilient Direct HTTPS API path (avoids Chrome CORS preflight 502 death!)
        try:
            direct_row = self._search_one_direct_api(cid_str)
            if direct_row is not None:
                return direct_row
        except Exception:
            pass

        # Fallback to Selenium browser UI if direct API returns an unexpected non-502 status
        res = "NOT_FOUND"
        max_search_attempts = 10
        for attempt in range(max_search_attempts):
            if self.stop_requested:
                return self.make_not_found(cid_str)
            self.recover_session_if_needed()
            self.ensure_back_to_search()
            self.clear_search_input()
            self.enter_search_cid(cid_str)
            res = self.wait_search_result(timeout=20)
            if res == "API_ERROR_502":
                if attempt == 0 or (attempt + 1) % 3 == 0:
                    self.log(f"⚠️ เว็บสยามชัยตอบ 502 Bad Gateway — ยิงค้นหาเลข {cid_str} ซ้ำอัตโนมัติ (รอบ {attempt + 1}/{max_search_attempts})...")
                time.sleep(0.45)
                continue
            if res == "RETRY":
                time.sleep(0.4)
                continue
            break
        self.capture_screen()

        if res == "API_ERROR_502":
            self.log(f"❌ เว็บสยามชัยตอบ 502 ต่อเนื่อง {max_search_attempts} ครั้งสำหรับเลข {cid_str}")
            row = self.make_not_found(cid_str)
            row["ชื่อ-นามสกุล"] = "เว็บสยามชัยล่ม (502)"
            row["สถานะ"] = "เว็บสยามชัยล่ม (502)"
            self.ensure_back_to_search()
            return row

        if res == "FOUND":
            # Detail API can also hit 502 intermittently; retry clicking arrow up to 5 times until fields populate!
            for d_try in range(5):
                self._reset_xhr_tracker()
                if not self.click_first_arrow():
                    break
                time.sleep(0.7)
                self.close_dialog_if_open()
                try:
                    WebDriverWait(self.driver, 12).until(
                        EC.presence_of_element_located((By.XPATH, '//*[@id="customer.nationid"] | //*[@id="cus_mobile"]'))
                    )
                except Exception:
                    time.sleep(1.0)
                # Wait for detail page XHR/dimmer to finish so all fields are fully populated
                detail_end = time.time() + 12.0
                while time.time() < detail_end:
                    p, _, _, _ = self._get_xhr_state()
                    if p == 0 and not self.is_loading_overlay_active():
                        break
                    time.sleep(0.2)
                time.sleep(0.35)
                self.close_dialog_if_open()
                row = self.extract_details(cid_str)
                _, _, d_ok, d_fail = self._get_xhr_state()
                has_real_detail = bool(row.get("ชื่อ-นามสกุลผู้เช่าซื้อ") or row.get("เบอร์โทรผู้เช่าซื้อ") or row.get("ชื่อ-นามสกุล"))
                if has_real_detail or d_fail == 0 or d_try == 4:
                    self.capture_screen()
                    self.ensure_back_to_search()
                    return row
                self.log(f"⚠️ หน้ารายละเอียดสยามชัยติด 502 — ลองโหลดซ้ำรอบ {d_try + 2}/5...")
                self.ensure_back_to_search()
                time.sleep(0.5)
            self.ensure_back_to_search()
            return self.make_not_found(cid_str)
        elif res == "DRAFT":
            d_id, d_name = self.last_draft_info
            row = self.make_not_found(cid_str)
            row["ชื่อ-นามสกุล"] = d_name or "ร่างสัญญา"
            row["สถานะ"] = "ร่างสัญญา"
            if d_id:
                row["เลขบัตรประชาชนผู้เช่าซื้อ"] = d_id
            self.close_dialog_if_open()
            self.ensure_back_to_search()
            return row

        self.ensure_back_to_search()
        return self.make_not_found(cid_str)

    def close(self):
        if self.driver:
            try:
                self.driver.quit()
            except Exception:
                pass
            self.driver = None
        if self.profile_dir and os.path.exists(self.profile_dir):
            try:
                shutil.rmtree(self.profile_dir, ignore_errors=True)
            except Exception:
                pass
            self.profile_dir = None
