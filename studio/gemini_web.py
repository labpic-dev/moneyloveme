"""Background assistant using the user's authenticated web session.
The Chromium window stays hidden during normal work. A visible sign-in window is
opened only when the user explicitly chooses the one-time connection action.
"""
from __future__ import annotations
import json
import re
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

URL = "https://gemini.google.com/app"


def _extract_json(text: str):
    cleaned = re.sub(r"```(?:json)?", "", text, flags=re.I).replace("```", "").strip()
    decoder = json.JSONDecoder()
    for i, ch in enumerate(cleaned):
        if ch == "{":
            try:
                obj, _ = decoder.raw_decode(cleaned[i:])
                if isinstance(obj, dict) and "shots" in obj and "cast" in obj:
                    return obj
            except json.JSONDecodeError:
                continue
    raise ValueError("คำตอบที่ได้ยังไม่อยู่ในรูปแบบบทที่ระบบใช้ได้ ลองสั่งใหม่อีกครั้ง")


def _visible_editor(page, deadline: float):
    while time.time() < deadline:
        candidates = page.locator('[contenteditable="true"], textarea')
        for i in range(candidates.count()):
            item = candidates.nth(i)
            try:
                if item.is_visible():
                    return item
            except Exception:
                pass
        page.wait_for_timeout(1000)
    return None


def _is_login_page(page) -> bool:
    url = (page.url or "").lower()
    if "accounts.google.com" in url or "signin" in url:
        return True
    for selector in ('input[type="email"]', '#identifierId', 'input[name="Passwd"]'):
        try:
            if page.locator(selector).count():
                return True
        except Exception:
            pass
    return False


def _launch_context(p, profile: Path, *, visible: bool):
    profile.mkdir(parents=True, exist_ok=True)
    return p.chromium.launch_persistent_context(
        user_data_dir=str(profile),
        headless=not visible,
        viewport={"width": 1440, "height": 950},
        args=["--disable-notifications", "--disable-popup-blocking", "--no-first-run"],
    )


def connect(profile: Path, log) -> None:
    """Explicit one-time sign-in. This is the only normal path that shows a window."""
    with sync_playwright() as p:
        context = _launch_context(p, profile, visible=True)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(URL, wait_until="domcontentloaded", timeout=60000)
            log("เปิดหน้าต่างเชื่อมต่อบัญชีครั้งแรก")
            editor = _visible_editor(page, time.time() + 300)
            if not editor:
                raise TimeoutError("ยังเชื่อมต่อไม่สำเร็จ กรุณาตรวจการลงชื่อเข้าใช้แล้วลองอีกครั้ง")
            log("เชื่อมต่อบัญชีสำเร็จ ต่อจากนี้ผู้ช่วยจะทำงานเบื้องหลัง")
        finally:
            context.close()


def ask(prompt: str, profile: Path, log, timeout: int = 600) -> str:
    """Submit and read one turn with a headless persistent browser session."""
    with sync_playwright() as p:
        context = _launch_context(p, profile, visible=False)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(URL, wait_until="domcontentloaded", timeout=60000)
            editor = _visible_editor(page, time.time() + 35)
            if not editor:
                if _is_login_page(page):
                    raise RuntimeError("ยังไม่ได้เชื่อมต่อบัญชีผู้ช่วยครั้งแรก กด ‘เชื่อมต่อผู้ช่วย’ หนึ่งครั้ง แล้วกลับมาคุยได้ตามปกติ")
                raise RuntimeError("ผู้ช่วยยังไม่พร้อมใช้งาน ลองใหม่อีกครั้ง หรือเชื่อมต่อบัญชีผู้ช่วยในตั้งค่า")

            selectors = [".model-response-text", "message-content", '[data-message-author-role="model"]', "model-response", ".markdown-main-panel"]
            baseline_count = 0
            baseline_text = ""
            for selector in selectors:
                loc = page.locator(selector)
                try:
                    if loc.count():
                        baseline_count = max(baseline_count, loc.count())
                        candidate = loc.last.inner_text(timeout=1000).strip()
                        if candidate:
                            baseline_text = candidate
                except Exception:
                    pass

            log("กำลังคิดคำตอบ...")
            editor.click()
            editor.fill(prompt)
            page.wait_for_timeout(400)
            send = page.locator('button[aria-label*="Send"], button[aria-label*="ส่ง"], button[data-testid*="send"]')
            if send.count() and send.last.is_visible():
                send.last.click()
            else:
                import sys
                editor.press("Meta+Enter" if sys.platform == "darwin" else "Control+Enter")

            last_text = ""
            last_change = time.time()
            deadline = time.time() + timeout
            while time.time() < deadline:
                page.wait_for_timeout(1400)
                for selector in selectors:
                    loc = page.locator(selector)
                    try:
                        if loc.count():
                            candidate = loc.last.inner_text(timeout=1800).strip()
                            if candidate and (candidate != baseline_text or loc.count() > baseline_count):
                                if candidate != last_text:
                                    last_text = candidate
                                    last_change = time.time()
                                break
                    except Exception:
                        pass
                if last_text and time.time() - last_change > 5:
                    log("ได้คำตอบแล้ว")
                    return last_text
            if last_text:
                log("ได้คำตอบแล้ว")
                return last_text
            raise TimeoutError("ใช้เวลาคิดนานกว่าปกติ ลองส่งคำสั่งอีกครั้ง")
        finally:
            context.close()


def generate(prompt: str, profile: Path, log):
    answer = ask(prompt, profile, log, timeout=600)
    story = _extract_json(answer)
    log("ตรวจรูปแบบบทเบื้องต้นแล้ว")
    return story
