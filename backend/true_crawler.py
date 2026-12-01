import os
import re
import time
import tempfile
import shutil
import threading
from typing import Dict, List, Optional, Callable, Tuple
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from backend.siamchai_crawler import GLOBAL_DRIVER_LOCK
from selenium.webdriver.common.action_chains import ActionChains
from backend.browser_factory import create_robust_driver

TRUE_LOGIN_URL = "https://ism-shop.truecorp.co.th/login/"
TRUE_PREVERIFY_URL = "https://ism-shop.truecorp.co.th/pre-verify/"

class TrueCrawler:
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
        self.consecutive_errors: int = 0

    def log(self, msg: str):
        if self.log_callback:
            try:
                self.log_callback(msg)
            except Exception:
                pass
        else:
            try:
                print(f"[True] {msg}")
            except Exception:
                pass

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

        if not self.profile_dir or not os.path.exists(self.profile_dir):
            self.profile_dir = tempfile.mkdtemp(prefix="true_hub_profile_")

        self.driver, _ = create_robust_driver(
            headless=self.headless,
            profile_dir=self.profile_dir,
            log_fn=self.log
        )

        self.driver.set_page_load_timeout(60)
        self.driver.implicitly_wait(0)

    def _is_session_expired_text(self, txt: str) -> bool:
        low = (txt or "").lower()
        return any(k in low for k in [
            "หมดอายุ", "session", "token", "unauthorized", "401",
            "เข้าสู่ระบบใหม่", "login", "กรุณาลงชื่อเข้าใช้"
        ])

    def dismiss_true_popups(self, max_passes: int = 3) -> Tuple[bool, str]:
        """
        Universal TrueCorp popup/modal/alert hunter & dismisser
        (MUI Dialog/Modal/Backdrop, Emotion CSS, SweetAlert2, div/span/button + React Fiber onClick).
        Returns (was_dismissed: bool, captured_popup_text: str).
        """
        if not self.driver:
            return False, ""

        any_handled = False
        captured_texts: List[str] = []

        for _ in range(max_passes):
            pass_handled = False

            # 1. Native JS Alert / Confirm
            try:
                alert = self.driver.switch_to.alert
                atxt = (alert.text or "").strip()
                if atxt:
                    captured_texts.append(atxt)
                alert.accept()
                time.sleep(0.35)
                any_handled = True
                pass_handled = True
                continue
            except Exception:
                pass

            # 2. Deep JS scan: MUI Dialog/Modal/Backdrop, SweetAlert2, Role Dialog,
            #    and ANY visible button/div/span/a labeled ตกลง / OK / ปิด / ลองใหม่อีกครั้ง
            try:
                res = self.driver.execute_script("""
                    const triggerClick = (el) => {
                        if (!el) return false;
                        try { el.scrollIntoView({block: 'center', inline: 'center'}); } catch(e) {}
                        try { el.click(); } catch(e) {}
                        try {
                            el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, view: window }));
                            el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, cancelable: true, view: window }));
                            el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
                        } catch(e) {}
                        // React Fiber onClick trigger (essential for TrueCorp Next.js / MUI components)
                        for (const k in el) {
                            if (k.startsWith('__reactProps') && el[k] && typeof el[k].onClick === 'function') {
                                try {
                                    el[k].onClick({
                                        stopPropagation: () => {},
                                        preventDefault: () => {},
                                        target: el,
                                        currentTarget: el
                                    });
                                } catch(e) {}
                            }
                        }
                        return true;
                    };

                    const isVisible = (el) => {
                        if (!el) return false;
                        const style = window.getComputedStyle(el);
                        if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) return false;
                        const r = el.getBoundingClientRect();
                        return r.width > 4 && r.height > 4;
                    };

                    // A. SweetAlert2
                    const swalBtn = document.querySelector('.swal2-confirm, .swal2-actions button, button.swal2-styled');
                    if (swalBtn && isVisible(swalBtn)) {
                        const popup = document.querySelector('.swal2-popup');
                        const txt = popup ? (popup.innerText || '').trim().slice(0, 220) : 'SweetAlert Popup';
                        triggerClick(swalBtn);
                        return { handled: true, text: txt };
                    }

                    // B. Detect open modal/dialog/overlay containers (MUI / Emotion / Generic)
                    const modalSelectors = [
                        '[role="dialog"]',
                        '[role="alertdialog"]',
                        '.MuiDialog-root',
                        '.MuiModal-root',
                        '.MuiDialog-paper',
                        '[class*="modal" i]',
                        '[class*="dialog" i]',
                        '[class*="popup" i]',
                        '[role="presentation"]'
                    ];
                    const openModals = [];
                    for (const sel of modalSelectors) {
                        for (const el of document.querySelectorAll(sel)) {
                            if (isVisible(el)) {
                                const t = (el.innerText || '').trim();
                                if (t.length > 0) openModals.push(el);
                            }
                        }
                    }

                    const exactConfirmLabels = new Set([
                        'ตกลง', 'ok', 'ปิด', 'รับทราบ', 'ลองใหม่อีกครั้ง', 'ลองใหม่',
                        'ยืนยัน', 'close', 'retry', 'รับทราบ / ปิด'
                    ]);

                    const bodyText = document.body ? (document.body.innerText || '') : '';
                    const hasErrorKeywords = [
                        'ขออภัย', 'ไม่สามารถดำเนินการได้', 'ไม่สามารถดำเนินการ',
                        'กรุณาลองทำรายการใหม่อีกครั้ง', 'กรุณาลองใหม่อีกครั้ง',
                        'เกิดข้อผิดพลาด', 'ระบบขัดข้อง', 'ไม่สามารถเชื่อมต่อ',
                        'ทำรายการไม่สำเร็จ', 'หมดอายุ', 'Session', 'Error', 'error', 'timeout'
                    ].some(k => bodyText.includes(k));

                    // C. Search inside open modals FIRST (handles <button>, <div>, <span>, <a>, <p>)
                    for (const modal of openModals) {
                        const modalTxt = (modal.innerText || '').trim();
                        const clickables = Array.from(modal.querySelectorAll(
                            'button, [role="button"], a, div, span, p'
                        ));
                        for (const el of clickables) {
                            if (!isVisible(el)) continue;
                            const t = (el.innerText || el.textContent || '').trim();
                            const tLow = t.toLowerCase();
                            if (t.length > 0 && t.length <= 28 && (exactConfirmLabels.has(tLow) || t === 'ตกลง' || tLow === 'ok')) {
                                const target = el.closest('button, [role="button"], a') || el;
                                triggerClick(target);
                                return { handled: true, text: modalTxt.slice(0, 220) };
                            }
                        }
                        const actionBtn = modal.querySelector('.MuiDialogActions-root button, button[aria-label*="close" i], button[aria-label*="ปิด"], svg[data-testid="CloseIcon"]');
                        if (actionBtn && isVisible(actionBtn)) {
                            const target = actionBtn.closest('button, [role="button"]') || actionBtn;
                            triggerClick(target);
                            return { handled: true, text: modalTxt.slice(0, 220) };
                        }
                    }

                    // D. Global search when error keywords are visible on page (covers custom React portals)
                    if (hasErrorKeywords) {
                        const allEls = Array.from(document.querySelectorAll('button, [role="button"], a, div, span'));
                        for (const el of allEls) {
                            if (!isVisible(el)) continue;
                            if (el.children.length > 2) continue;
                            const t = (el.innerText || el.textContent || '').trim();
                            const tLow = t.toLowerCase();
                            if (t.length > 0 && t.length <= 24 && (exactConfirmLabels.has(tLow) || t === 'ตกลง')) {
                                const target = el.closest('button, [role="button"], a') || el;
                                triggerClick(target);
                                return { handled: true, text: bodyText.slice(0, 220) };
                            }
                        }
                    }

                    // E. Stuck MUI backdrop blocking clicks
                    const backdrop = document.querySelector('.MuiBackdrop-root');
                    if (backdrop && isVisible(backdrop)) {
                        triggerClick(backdrop);
                        return { handled: true, text: 'MuiBackdrop Overlay' };
                    }

                    return { handled: false, text: '' };
                """)
                if isinstance(res, dict) and res.get("handled"):
                    txt = str(res.get("text") or "").strip().replace("\n", " ")
                    if txt:
                        captured_texts.append(txt[:180])
                    any_handled = True
                    pass_handled = True
                    time.sleep(0.45)
                    # Press Escape as extra safety if a stubborn MUI modal remains
                    try:
                        has_still = self.driver.execute_script(
                            'return !!document.querySelector(\'[role="dialog"], .MuiDialog-root, .swal2-container\');'
                        )
                        if has_still:
                            ActionChains(self.driver).send_keys(Keys.ESCAPE).perform()
                            time.sleep(0.3)
                    except Exception:
                        pass
            except Exception:
                pass

            # 3. Selenium XPath fallback (handles native browser click requirements)
            if not pass_handled:
                try:
                    xpath = (
                        "//*[self::button or self::a or @role='button' or self::div or self::span]"
                        "[normalize-space(.)='ตกลง' or normalize-space(.)='OK' or normalize-space(.)='ลองใหม่อีกครั้ง']"
                    )
                    for el in self.driver.find_elements(By.XPATH, xpath):
                        if el.is_displayed():
                            try:
                                el.click()
                            except Exception:
                                self.driver.execute_script("arguments[0].click();", el)
                            captured_texts.append("Popup Button (ตกลง/OK)")
                            any_handled = True
                            pass_handled = True
                            time.sleep(0.45)
                            break
                except Exception:
                    pass

            if not pass_handled:
                break

        return any_handled, " | ".join(captured_texts)

    def handle_popups_and_errors(self) -> bool:
        handled, _ = self.dismiss_true_popups(max_passes=3)
        try:
            refresh_btns = self.driver.find_elements(By.XPATH, "//button[contains(., 'Refresh') or contains(., 'รีเฟรช') or .//svg[@data-testid='RefreshIcon']]")
            for r_btn in refresh_btns:
                if r_btn.is_displayed():
                    body_sub = self.driver.find_element(By.TAG_NAME, "body").text
                    if any(k in body_sub for k in ["ข้อผิดพลาด", "ไม่สามารถดึงข้อมูล", "โหลดข้อมูลไม่สำเร็จ", "กรุณาลองใหม่อีกครั้ง", "error"]):
                        self.driver.execute_script("arguments[0].click();", r_btn)
                        time.sleep(1.2)
                        handled = True
                        break
        except Exception:
            pass
        return handled

    def perform_login(self) -> bool:
        try:
            self.log(f"เข้าสู่ระบบ TrueCorp ด้วย User: {self.username}...")
            self.driver.get(TRUE_LOGIN_URL)
            time.sleep(2)

            wait = WebDriverWait(self.driver, 15)
            user_inp = wait.until(EC.presence_of_element_located((By.ID, "input_username_login")))
            pass_inp = self.driver.find_element(By.ID, "input_password_login")
            
            user_inp.clear()
            user_inp.send_keys(self.username)
            pass_inp.clear()
            pass_inp.send_keys(self.password)
            time.sleep(0.3)

            submit_div = self.driver.find_element(By.ID, "button_signin_login")
            self.driver.execute_script("arguments[0].click();", submit_div)
            time.sleep(3.5)
            self.capture_screen()

            # Handle branch selection if prompted
            for _ in range(6):
                if "branch" in self.driver.current_url:
                    self.log("กำลังยืนยันเลือกสาขา True...")
                    try:
                        branch_btn = WebDriverWait(self.driver, 8).until(
                            EC.element_to_be_clickable((By.ID, "button_select_branch_0_branchbox"))
                        )
                        self.driver.execute_script("arguments[0].click();", branch_btn)
                        time.sleep(0.8)
                        confirm_btn = self.driver.find_element(By.ID, "button_submit_select_branchbox")
                        self.driver.execute_script("arguments[0].click();", confirm_btn)
                        time.sleep(3)
                        break
                    except Exception:
                        time.sleep(1)
                else:
                    time.sleep(0.5)

            # Navigate to Pre-Verify and confirm input field exists
            self.driver.get(TRUE_PREVERIFY_URL)
            WebDriverWait(self.driver, 15).until(
                EC.presence_of_element_located((By.ID, "input_card_number"))
            )
            time.sleep(1)
            self.capture_screen()
            self.log("✅ เข้าสู่ระบบและเปิดหน้าตรวจสอบ TrueCorp เรียบร้อยแล้ว")
            return True
        except Exception as e:
            self.log(f"ข้อผิดพลาดขณะล็อกอิน True: {e}")
            return False

    def login_and_prepare(self):
        self.create_driver()
        self.log("กำลังเริ่มต้นเปิดเบราว์เซอร์ TrueCorp...")
        success = self.perform_login()
        if not success:
            raise RuntimeError("ไม่สามารถเข้าสู่ระบบ TrueCorp ได้ กรุณาตรวจสอบ Username / Password หรือการเชื่อมต่อ")

    def recover_driver_session(self):
        self.log("🔄 กำลังรีสตาร์ทเบราว์เซอร์ TrueCorp และเชื่อมต่อระบบใหม่อัตโนมัติ...")
        self.close()
        time.sleep(2)
        self.login_and_prepare()

    def recover_session_if_needed(self) -> bool:
        if not self.driver:
            self.recover_driver_session()
            return True
        try:
            curr_url = self.driver.current_url.lower()
        except Exception:
            self.recover_driver_session()
            return True

        if "login" in curr_url or "signin" in curr_url:
            self.log("⚠️ เซสชันทรูหลุดกลับหน้าล็อกอิน! กำลังเข้าสู่ระบบใหม่อัตโนมัติ...")
            success = self.perform_login()
            if not success:
                self.recover_driver_session()
            return True

        # Check if landed somewhere outside pre-verify and verify-detail
        if "pre-verify" not in curr_url and "verify-detail" not in curr_url:
            try:
                self.driver.get(TRUE_PREVERIFY_URL)
                time.sleep(1)
            except Exception:
                self.recover_driver_session()
                return True

        return False

    def wait_for_verify_detail(self, timeout=8) -> bool:
        start_time = time.time()
        while time.time() - start_time < timeout:
            self.handle_popups_and_errors()
            if "verify-detail" in self.driver.current_url:
                break
            time.sleep(0.3)

        if "verify-detail" not in self.driver.current_url:
            return False

        # Fast check: wait until either back button, table, or down arrows appear
        render_start = time.time()
        while time.time() - render_start < 4:
            has_back = len(self.driver.find_elements(By.XPATH, "//button[contains(text(), 'กลับสู่หน้าตรวจสอบ')]")) > 0
            has_tr = len(self.driver.find_elements(By.TAG_NAME, "tr")) > 1
            has_arrows = len(self.driver.find_elements(By.CSS_SELECTOR, 'svg[data-testid="KeyboardArrowDownRoundedIcon"]')) > 0
            if has_back or has_tr or has_arrows:
                time.sleep(0.3)
                return True
            time.sleep(0.3)

        return True

    def click_all_down_arrows(self):
        """
        คลิกเปิดลูกศรทุกตารางย่อยอย่างแม่นยำ (React Fiber onClick บน TD เท่านั้น ป้องกันการคลิกซ้ำหุบกลับ)
        """
        try:
            self.handle_popups_and_errors()
            self.driver.execute_script("""
                const tds = document.querySelectorAll('td.css-m4pq8k, td[class*="css-m4pq8k"]');
                tds.forEach(td => {
                    for (const k in td) {
                        if (k.startsWith('__reactProps') && td[k] && typeof td[k].onClick === 'function') {
                            try {
                                td[k].onClick({
                                    stopPropagation: () => {},
                                    preventDefault: () => {},
                                    target: td,
                                    currentTarget: td
                                });
                            } catch(e) {}
                        }
                    }
                });
            """)
            time.sleep(1.5)
        except Exception:
            pass

    def extract_phone_numbers(self, current_cid: str = "") -> Tuple[List[str], List[str], Dict[str, str]]:
        active_phones = []
        all_phones = []
        phone_status = {}
        clean_cid = str(current_cid).replace("-", "").strip()

        def add_phone(ph_str: str, is_active: bool = False, is_cancel: bool = False):
            digits = re.sub(r'\D', '', str(ph_str))
            if not digits or digits == clean_cid or digits.startswith("000") or len(digits) not in (9, 10):
                return
            if len(digits) == 10 and digits.startswith(('06', '08', '09')):
                formatted = f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
            elif len(digits) == 9 and digits.startswith(('02', '03', '04', '05', '07')):
                formatted = f"{digits[:2]}-{digits[2:5]}-{digits[5:]}"
            else:
                formatted = digits

            if formatted not in all_phones:
                all_phones.append(formatted)
            if is_active:
                phone_status[formatted] = "Active"
                if formatted not in active_phones:
                    active_phones.append(formatted)
            elif is_cancel:
                if formatted not in phone_status:
                    phone_status[formatted] = "Cancelled"
            elif formatted not in phone_status:
                phone_status[formatted] = "พบในระบบ"

        # 1. Scan rows in tables
        rows = self.driver.find_elements(By.TAG_NAME, "tr")
        for r in rows:
            text = r.text.strip()
            if not text:
                continue

            matches = re.findall(r'(?:(?<=\D)|^)(0[2-9]\d{1,2}[-.\s]?\d{3,4}[-.\s]?\d{4}|0[689]\d{8}|0[2-57]\d{7})(?=\D|$)', text)
            is_active_row = any(k in text for k in ["Active", "active", "ACTIVE", "ใช้งาน"])
            is_cancel_row = any(k in text for k in ["Cancelled", "Cancel", "ยกเลิก", "Inactive", "Suspended"])

            for ph in matches:
                add_phone(ph, is_active=is_active_row, is_cancel=is_cancel_row)

        # 2. Also scan entire page text and source for any numbers outside tr
        try:
            body_txt = self.driver.find_element(By.TAG_NAME, "body").text
            extra_matches = re.findall(r'(?:(?<=\D)|^)(0[2-9]\d{1,2}[-.\s]?\d{3,4}[-.\s]?\d{4}|0[689]\d{8}|0[2-57]\d{7})(?=\D|$)', body_txt)
            for ph in extra_matches:
                add_phone(ph, is_active="Active" in body_txt)
        except Exception:
            pass

        # Scan full HTML attributes/document icons for numbers like 0972397097
        try:
            page_src = self.driver.page_source
            html_matches = re.findall(r'(?:(?<=\D)|^)(0[689]\d{8}|0[2-57]\d{7})(?=\D|$)', page_src)
            for ph in html_matches:
                add_phone(ph, is_active="Active" in page_src)
        except Exception:
            pass

        return all_phones, active_phones, phone_status

    def _reset_xhr_tracker(self):
        """Installs/resets XHR & fetch tracker so TrueCorp verify-detail waits until APIs truly finish."""
        try:
            self.driver.execute_script("""
                if (!window.__trueXhrHooked) {
                    window.__trueXhrHooked = true;
                    window.__truePending = 0;
                    window.__trueCompleted = 0;
                    const origSend = XMLHttpRequest.prototype.send;
                    XMLHttpRequest.prototype.send = function() {
                        window.__truePending++;
                        this.addEventListener('loadend', () => {
                            window.__truePending = Math.max(0, window.__truePending - 1);
                            window.__trueCompleted++;
                        });
                        return origSend.apply(this, arguments);
                    };
                    if (window.fetch) {
                        const origFetch = window.fetch;
                        window.fetch = function() {
                            window.__truePending++;
                            return origFetch.apply(this, arguments).finally(() => {
                                window.__truePending = Math.max(0, window.__truePending - 1);
                                window.__trueCompleted++;
                            });
                        };
                    }
                }
                window.__truePending = 0;
                window.__trueCompleted = 0;
            """)
        except Exception:
            pass

    def _get_xhr_state(self) -> Tuple[int, int]:
        try:
            res = self.driver.execute_script("return [window.__truePending || 0, window.__trueCompleted || 0];")
            if isinstance(res, list) and len(res) == 2:
                return int(res[0]), int(res[1])
        except Exception:
            pass
        return 0, 0

    def _ensure_on_preverify(self, force_reload: bool = False):
        """Ensures TrueCorp browser is cleanly on /pre-verify/ with zero blocking popups."""
        dismissed, ptxt = self.dismiss_true_popups(max_passes=3)
        if dismissed:
            self.log(f"🧹 ปิด popup ค้างบนหน้าทรูก่อนค้นหา ({ptxt[:90]})")
            if self._is_session_expired_text(ptxt):
                self.perform_login()
                return

        try:
            curr = self.driver.current_url.lower()
        except Exception:
            self.recover_driver_session()
            return

        if "login" in curr or "signin" in curr:
            self.perform_login()
            return

        if not force_reload and "verify-detail" in curr:
            try:
                backs = self.driver.find_elements(By.XPATH, "//button[contains(., 'กลับสู่หน้าตรวจสอบ')]")
                if backs and backs[0].is_displayed():
                    self.driver.execute_script("arguments[0].click();", backs[0])
                    for _ in range(15):
                        u_now = self.driver.current_url.lower()
                        if "verify-detail" not in u_now and "pre-verify" in u_now:
                            break
                        time.sleep(0.2)
            except Exception:
                pass

        curr = self.driver.current_url.lower()
        if force_reload or "pre-verify" not in curr or "verify-detail" in curr:
            target_url = f"{TRUE_PREVERIFY_URL}?_r={int(time.time()*1000)}" if force_reload else TRUE_PREVERIFY_URL
            self.driver.get(target_url)
            time.sleep(0.9)
            self.dismiss_true_popups(max_passes=2)
            if "login" in self.driver.current_url.lower():
                self.perform_login()

    def search_one(self, cid: str) -> Dict[str, any]:
        cid_str = str(cid).strip()
        clean_cid = str(cid).replace("-", "").strip()
        if not clean_cid or self.stop_requested:
            return {
                "cid": cid_str,
                "status": "หยุดการทำงาน" if self.stop_requested else "ไม่พบข้อมูล",
                "total_count": 0,
                "all_phones": "-",
                "active_count": 0,
                "active_phones": "-",
                "phone_details": "-",
                "count": 0,
                "phones": "-"
            }

        self.recover_session_if_needed()

        for attempt in range(1, 4):
            if self.stop_requested:
                break
            try:
                # Checkpoint 1: Ensure cleanly on /pre-verify/ with zero popups
                self._ensure_on_preverify(force_reload=(attempt > 1))

                # 2. Wait for input & submit button
                wait = WebDriverWait(self.driver, 12)
                inp = wait.until(EC.presence_of_element_located((By.ID, "input_card_number")))
                btn = wait.until(EC.presence_of_element_located((By.ID, "button_submit_step")))

                # Dismiss any late popup right before interacting with input
                self.dismiss_true_popups(max_passes=2)

                try:
                    inp.click()
                except Exception:
                    self.dismiss_true_popups(max_passes=3)
                    self.driver.execute_script("arguments[0].focus(); arguments[0].click();", inp)

                inp.send_keys(Keys.CONTROL, "a")
                inp.send_keys(Keys.BACKSPACE)
                time.sleep(0.1)

                for ch in clean_cid:
                    inp.send_keys(ch)
                    time.sleep(0.01)
                time.sleep(0.25)

                self._reset_xhr_tracker()
                try:
                    btn.click()
                except Exception:
                    self.dismiss_true_popups(max_passes=2)
                    self.driver.execute_script("arguments[0].click();", btn)

                # Checkpoint 2: Poll for /verify-detail/ while actively hunting & closing any error popup
                reached_detail = False
                poll_end = time.time() + 12.0
                while time.time() < poll_end:
                    if self.stop_requested:
                        break
                    curr_u = self.driver.current_url.lower()
                    if "login" in curr_u or "signin" in curr_u:
                        raise RuntimeError("เซสชันทรูหลุดกลับหน้าล็อกอิน")

                    pop_hit, pop_txt = self.dismiss_true_popups(max_passes=2)
                    if pop_hit:
                        self.log(f"⚠️ เว็บทรูขึ้น popup แจ้งเตือน ({pop_txt[:110]}) -> กดปิด 'ตกลง' แล้ว กำลังค้นหาเลข {cid_str} ซ้ำ...")
                        if self._is_session_expired_text(pop_txt):
                            self.perform_login()
                        raise RuntimeError(f"พบ popup แจ้งเตือนจากเว็บทรู: {pop_txt[:100]}")

                    if "verify-detail" in curr_u:
                        reached_detail = True
                        break
                    time.sleep(0.25)

                if not reached_detail:
                    pop_hit, pop_txt = self.dismiss_true_popups(max_passes=3)
                    if pop_hit:
                        self.log(f"⚠️ เว็บทรูขึ้น popup ({pop_txt[:110]}) -> กดปิด 'ตกลง' แล้ว กำลังลองใหม่...")
                    raise RuntimeError(f"ไม่เปลี่ยนหน้าไปยังผลลัพธ์ verify-detail ({pop_txt[:80] or 'timeout'})")

                # Checkpoint 3: Wait for verify-detail API & real table rows (td.css-m4pq8k) to finish loading
                # while continuously catching any error popup that pops up during loading!
                detail_start = time.time()
                detail_ready_end = detail_start + 15.0
                empty_after_api = None
                while time.time() < detail_ready_end:
                    if self.stop_requested:
                        break
                    pop_hit, pop_txt = self.dismiss_true_popups(max_passes=2)
                    if pop_hit:
                        self.log(f"⚠️ เว็บทรูขึ้น popup ในหน้าผลลัพธ์ ({pop_txt[:110]}) -> กดปิด 'ตกลง' แล้ว กำลังค้นหาเลข {cid_str} ซ้ำ...")
                        if self._is_session_expired_text(pop_txt):
                            self.perform_login()
                        raise RuntimeError(f"พบ popup ในหน้าผลลัพธ์: {pop_txt[:100]}")

                    pending, completed = self._get_xhr_state()
                    try:
                        dom_st = self.driver.execute_script("""
                            return {
                                tds: document.querySelectorAll('td.css-m4pq8k, td[class*="css-m4pq8k"]').length,
                                trs: document.querySelectorAll('tr').length,
                                spin: document.querySelectorAll('.MuiCircularProgress-root, [role="progressbar"]').length
                            };
                        """)
                    except Exception:
                        dom_st = {"tds": 0, "trs": 0, "spin": 0}

                    tds_cnt = int(dom_st.get("tds", 0))
                    trs_cnt = int(dom_st.get("trs", 0))
                    spin_cnt = int(dom_st.get("spin", 0))

                    if pending > 0 or spin_cnt > 0:
                        empty_after_api = None
                        time.sleep(0.25)
                        continue

                    # Real data rows arrived and all API calls finished!
                    if (tds_cnt > 0 or trs_cnt > 4) and (time.time() - detail_start >= 0.8):
                        time.sleep(0.45)
                        break

                    # No data rows yet: wait safely until API definitely completed + DOM settle
                    now = time.time()
                    if empty_after_api is None:
                        empty_after_api = now
                    req_wait = 1.2 if completed > 0 else 4.5
                    if (now - empty_after_api >= req_wait) and (now - detail_start >= 2.2):
                        break
                    time.sleep(0.25)

                # Check once more for delayed popup or inline section error + Refresh button
                pop_hit, pop_txt = self.dismiss_true_popups(max_passes=2)
                if pop_hit:
                    self.log(f"⚠️ เว็บทรูขึ้น popup ระหว่างโหลดตาราง ({pop_txt[:110]}) -> กดปิด 'ตกลง' แล้ว กำลังค้นหาเลข {cid_str} ซ้ำ...")
                    raise RuntimeError(f"พบ popup ระหว่างโหลดตาราง: {pop_txt[:100]}")
                self.handle_popups_and_errors()

                # Checkpoint 4: Expand all sub-tables (React Fiber onClick) & verify no popup blocked it
                self.click_all_down_arrows()
                pop_hit_after, pop_txt_after = self.dismiss_true_popups(max_passes=2)
                if pop_hit_after:
                    self.log(f"⚠️ ปิด popup หลังขยายตารางทรู ({pop_txt_after[:100]})")
                time.sleep(1.0)
                self.capture_screen()

                # 5. Extract all phone numbers
                all_ph, active_ph, status_map = self.extract_phone_numbers(current_cid=cid_str)

                total_count = len(all_ph)
                active_count = len(active_ph)

                all_str = "; ".join(all_ph) if all_ph else "-"
                active_str = "; ".join(active_ph) if active_ph else "-"
                details_str = "; ".join([f"{k} ({v})" for k, v in status_map.items()]) if status_map else "-"

                status_desc = "สำเร็จ" if total_count > 0 else "ไม่พบข้อมูล"

                # Checkpoint 5: Clean success -> reset consecutive error counter & navigate back cleanly
                self.consecutive_errors = 0
                try:
                    back = self.driver.find_elements(By.XPATH, "//button[contains(., 'กลับสู่หน้าตรวจสอบ')]")
                    if back and back[0].is_displayed():
                        self.driver.execute_script("arguments[0].click();", back[0])
                        for _ in range(12):
                            if "verify-detail" not in self.driver.current_url.lower():
                                break
                            time.sleep(0.2)
                except Exception:
                    pass

                return {
                    "cid": cid_str,
                    "status": status_desc,
                    "total_count": total_count,
                    "all_phones": all_str,
                    "active_count": active_count,
                    "active_phones": active_str,
                    "phone_details": details_str,
                    # Backward compatibility
                    "count": total_count,
                    "phones": all_str
                }
            except Exception as e:
                self.log(f"⚠️ ข้อผิดพลาดตรวจสอบทรู เลข {cid_str} (รอบ {attempt}/3): {e}")
                try:
                    self.dismiss_true_popups(max_passes=3)
                except Exception:
                    pass

                if attempt < 3:
                    try:
                        curr_err_url = (self.driver.current_url or "").lower() if self.driver else ""
                        if attempt == 2 or self.consecutive_errors >= 1 or "login" in curr_err_url:
                            self.log("🔄 ปิด popup และล็อกอิน TrueCorp ใหม่อัตโนมัติเพื่อล้างสถานะที่ค้าง...")
                            if not self.perform_login():
                                self.recover_driver_session()
                        else:
                            self._ensure_on_preverify(force_reload=True)
                        time.sleep(1.0)
                    except Exception:
                        try:
                            self.recover_driver_session()
                        except Exception:
                            pass
                else:
                    self.consecutive_errors += 1
                    if self.consecutive_errors >= 2:
                        self.log("🔄 เว็บทรูเกิดข้อผิดพลาดต่อเนื่อง — รีสตาร์ทเบราว์เซอร์และเชื่อมต่อใหม่สำหรับเลขถัดไป!")
                        try:
                            self.recover_driver_session()
                        except Exception:
                            pass
                        self.consecutive_errors = 0
                    else:
                        try:
                            self._ensure_on_preverify(force_reload=True)
                        except Exception:
                            pass
                    return {
                        "cid": cid_str,
                        "status": "ไม่พบข้อมูล",
                        "total_count": 0,
                        "all_phones": "-",
                        "active_count": 0,
                        "active_phones": "-",
                        "phone_details": "-",
                        "count": 0,
                        "phones": "-"
                    }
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
