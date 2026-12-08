#!/usr/bin/env python3
"""Money Love Me Studio — local-first Mac app with Gemini Web and Cartoon Story Pack."""
from __future__ import annotations

import json
import mimetypes
import hashlib
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
PACK = ROOT / "resources" / "cartoon-story-pack"
DATA = BASE / "data"
PROJECTS = DATA / "projects"
SETTINGS = DATA / "settings"
UI = BASE / "ui" / "index.html"
HOST = "127.0.0.1"
PORT = int(os.environ.get("MLMS_PORT", "8765"))
MAX_JSON = 8 * 1024 * 1024
MAX_AUDIO = 350 * 1024 * 1024
YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly", "https://www.googleapis.com/auth/yt-analytics.readonly"]

for d in (PROJECTS, SETTINGS):
    d.mkdir(parents=True, exist_ok=True)

JOBS: dict[str, dict] = {}
JOB_LOCK = threading.RLock()
TOPIC_LOCK = threading.RLock()
CONTENT_LOCK = threading.RLock()
UPLOAD_LOCK = threading.RLock()
CONTENT_REGISTRY_FILE = SETTINGS / "content_history.json"
UPLOAD_RESERVATIONS_FILE = SETTINGS / "upload_reservations.json"

# Persistent assistant memory and deterministic, local command handling.
ASSISTANT_STATE_FILE = SETTINGS / "assistant_state.json"
ASSISTANT_STATE_LOCK = threading.RLock()
DEFAULT_ASSISTANT_STATE = {
    "schedule": {"enabled": False, "daily_count": 1, "publish_time": "18:00", "mode": "review"},
    "topics": ["ตำนานผีกะ", "ปริศนาสามเหลี่ยมเบอร์มิวดา", "ตำนานแอตแลนติส"],
    "topic_status": {},
    "categories": ["ตำนานไทย", "ตำนานทั่วโลก", "เรื่องลึกลับ", "ประวัติศาสตร์"],
    "messages": []
}


def load_assistant_state() -> dict:
    try:
        current = json.loads(ASSISTANT_STATE_FILE.read_text(encoding="utf-8"))
        state = {**DEFAULT_ASSISTANT_STATE, **current}
        state["schedule"] = {**DEFAULT_ASSISTANT_STATE["schedule"], **(current.get("schedule") or {})}
        state["topic_status"] = current.get("topic_status") or {}
        # Migrate legacy duplicate topic labels while preserving the first status.
        unique_topics = []
        seen_topics = set()
        for topic in state.get("topics", []):
            key = normalize_topic(topic)
            if key and key not in seen_topics:
                unique_topics.append(topic); seen_topics.add(key)
        state["topics"] = unique_topics
        for topic in state["topics"]:
            state["topic_status"].setdefault(topic, {"stage": "queued", "project": None, "updated": None})
        return state
    except Exception:
        return json.loads(json.dumps(DEFAULT_ASSISTANT_STATE, ensure_ascii=False))


def save_assistant_state(state: dict) -> None:
    SETTINGS.mkdir(parents=True, exist_ok=True)
    with ASSISTANT_STATE_LOCK:
        tmp = ASSISTANT_STATE_FILE.with_name(f".assistant_state.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, ASSISTANT_STATE_FILE)
        finally:
            tmp.unlink(missing_ok=True)


def assistant_message(state: dict, role: str, content: str) -> None:
    state.setdefault("messages", []).append({"role": role, "content": str(content)[:4000], "at": datetime.now().isoformat(timespec="minutes")})
    state["messages"] = state["messages"][-80:]


def set_topic_stage(topic: str, stage: str, project: str | None = None) -> None:
    """Persist a topic's actual production stage for the topic dashboard."""
    topic = str(topic or "").strip()
    if not topic:
        return
    state = load_assistant_state()
    state.setdefault("topic_status", {})[topic] = {
        "stage": stage,
        "project": project,
        "updated": datetime.now().isoformat(timespec="minutes"),
    }
    save_assistant_state(state)



def normalize_topic(value: str) -> str:
    value = str(value or "").casefold().strip()
    value = re.sub(r"[\s\W_]+", "", value, flags=re.UNICODE)
    return value


def topic_is_duplicate(topic: str, existing: list[str]) -> str | None:
    from difflib import SequenceMatcher
    key = normalize_topic(topic)
    if not key:
        return None
    for old in existing:
        old_key = normalize_topic(old)
        if key == old_key or (min(len(key), len(old_key)) >= 8 and SequenceMatcher(None, key, old_key).ratio() >= 0.88):
            return old
    return None



def _story_script(story: dict) -> str:
    """Canonical spoken text used to detect duplicate stories across projects."""
    shots = story.get("shots") if isinstance(story, dict) else []
    parts = []
    for shot in shots or []:
        if isinstance(shot, dict):
            value = normalize_topic(shot.get("say", ""))
            if value:
                parts.append(value)
    return " ".join(parts)


def _story_fingerprint(story: dict) -> tuple[str, str]:
    script = _story_script(story)
    return (hashlib.sha256(script.encode("utf-8")).hexdigest() if script else "", script)


def _load_content_history() -> list[dict]:
    try:
        saved = json.loads(CONTENT_REGISTRY_FILE.read_text(encoding="utf-8"))
        entries = saved if isinstance(saved, list) else []
    except Exception:
        entries = []
    # Include older projects created before the persistent registry existed.
    known = {str(x.get("project_id")) for x in entries if x.get("project_id")}
    for folder in PROJECTS.iterdir():
        if not folder.is_dir() or folder.name in known:
            continue
        try:
            story_file = folder / "story.json"
            if not story_file.exists():
                continue
            story = json.loads(story_file.read_text(encoding="utf-8"))
            digest, script = _story_fingerprint(story)
            if not digest:
                continue
            meta = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            entries.append({
                "project_id": folder.name,
                "topic": str(meta.get("topic") or meta.get("name") or folder.name),
                "title": str(story.get("title") or meta.get("name") or ""),
                "fingerprint": digest, "script": script[:12000],
                "recorded_at": str(meta.get("created") or "")
            })
        except Exception:
            continue
    return entries


def known_topic_labels(state: dict | None = None) -> list[str]:
    labels = list((state or load_assistant_state()).get("topics", []))
    for folder in PROJECTS.iterdir():
        if not folder.is_dir():
            continue
        try:
            meta = json.loads((folder / "project.json").read_text(encoding="utf-8"))
            labels.extend([str(meta.get("topic") or ""), str(meta.get("name") or "")])
        except Exception:
            continue
    labels.extend(str(x.get("topic") or "") for x in _load_content_history())
    return [x for x in labels if x]


def find_story_duplicate(story: dict, topic: str = "", exclude_project: str | None = None) -> dict | None:
    """Block the same or near-identical spoken story even under a different project name."""
    from difflib import SequenceMatcher
    digest, script = _story_fingerprint(story)
    topic_key = normalize_topic(topic)
    for old in _load_content_history():
        if exclude_project and str(old.get("project_id") or "") == exclude_project:
            continue
        old_topic = str(old.get("topic") or old.get("title") or "")
        old_key = normalize_topic(old_topic)
        if topic_key and old_key and (
            topic_key == old_key or
            (min(len(topic_key), len(old_key)) >= 8 and SequenceMatcher(None, topic_key, old_key).ratio() >= 0.88)
        ):
            return {"topic": old_topic, "project_id": old.get("project_id"), "reason": "หัวข้อซ้ำ"}
        if digest and digest == old.get("fingerprint"):
            return {"topic": old_topic, "project_id": old.get("project_id"), "reason": "บทพูดซ้ำ"}
        old_script = str(old.get("script") or "")
        if script and len(script) >= 100 and len(old_script) >= 100:
            if SequenceMatcher(None, script, old_script).ratio() >= 0.94:
                return {"topic": old_topic, "project_id": old.get("project_id"), "reason": "เนื้อหาคล้ายกันมาก"}
    return None


def record_story_content(topic: str, story: dict, project_id: str) -> None:
    digest, script = _story_fingerprint(story)
    if not digest:
        return
    with CONTENT_LOCK:
        entries = _load_content_history()
        entries = [x for x in entries if str(x.get("project_id") or "") != project_id]
        entries.append({
            "project_id": project_id, "topic": str(topic or story.get("title") or ""),
            "title": str(story.get("title") or ""), "fingerprint": digest,
            "script": script[:12000], "recorded_at": datetime.now().isoformat(timespec="seconds")
        })
        CONTENT_REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONTENT_REGISTRY_FILE.with_name(f".content_history.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(entries[-2000:], ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, CONTENT_REGISTRY_FILE)
        finally:
            tmp.unlink(missing_ok=True)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_upload_reservations() -> dict:
    try:
        value = json.loads(UPLOAD_RESERVATIONS_FILE.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _save_upload_reservations(data: dict) -> None:
    UPLOAD_RESERVATIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = UPLOAD_RESERVATIONS_FILE.with_name(f".upload_reservations.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, UPLOAD_RESERVATIONS_FILE)
    finally:
        tmp.unlink(missing_ok=True)



SUGGESTION_BANK = [
    {"title":"เรือแมรีเซเลสต์ — ปริศนาเรือผีที่ไร้ลูกเรือ","category":"ประวัติศาสตร์ · คดีปริศนา","hook":"เรือยังลอยอยู่กลางทะเล แต่ลูกเรือทุกคนหายไปไหน?","angle":"เล่าเหตุการณ์จริง เรียงเบาะแสและแยกข้อเท็จจริงออกจากทฤษฎี"},
    {"title":"ห้อง  ห้องที่ไม่มีอยู่ในแผนผังโรงแรม","category":"เรื่องลึกลับ · ปริศนา","hook":"พนักงานยืนยันว่ามีห้องนี้ แต่แผนผังกลับไม่มีมัน","angle":"เรื่องเล่าแต่ง ระบุชัดว่าเป็นเรื่องสมมติ"},
    {"title":"เสียงวิทยุจากเรือที่จมหายไปแล้ว","category":"เหตุการณ์ปริศนา · ทะเล","hook":"ใครกำลังส่งสัญญาณจากเรือที่ไม่มีวันกลับขึ้นมา?","angle":"เล่าแบบสืบสวน พร้อมตรวจสอบที่มาของเรื่อง"},
    {"title":"เมืองใต้ดินที่ผู้คนสร้างไว้เพื่อหนีสงคราม","category":"ประวัติศาสตร์ · สถานที่ลับ","hook":"คนหลายพันคนเคยใช้ชีวิตอยู่ใต้พื้นดินได้อย่างไร?","angle":"สารคดีเล่าเรื่อง เน้นหลักฐานและภาพฉาก"},
    {"title":"สมุดบันทึกที่ทำนายเหตุการณ์ก่อนเกิดขึ้น","category":"เรื่องลึกลับ · จิตวิทยา","hook":"ถ้าข้อความในสมุดเกิดขึ้นจริงทีละหน้า จะทำอย่างไร?","angle":"เรื่องเล่าสมมติแนวระทึกขวัญ"},
    {"title":"การหายตัวไปของอาณานิคมโรอาโนก","category":"ประวัติศาสตร์ · คดีปริศนา","hook":"ผู้ตั้งถิ่นฐานหายไป เหลือเพียงคำเดียวที่สลักไว้","angle":"เหตุการณ์ประวัติศาสตร์ แยกหลักฐานกับข้อสันนิษฐาน"},
    {"title":"ทำไมบางสถานีรถไฟจึงถูกทิ้งร้างทั้งที่ยังใช้งานได้","category":"สถานที่ลึกลับ · ประวัติศาสตร์","hook":"สถานีที่เคยคึกคัก กลับเงียบราวกับเวลาหยุดเดิน","angle":"เล่าจากสถานที่จริงและข้อมูลที่ตรวจสอบได้"},
    {"title":"แผนที่เก่าที่พาไปยังเกาะซึ่งไม่มีใครหาเจอ","category":"การเดินทาง · ปริศนา","hook":"เกาะนี้เคยอยู่บนแผนที่ แต่วันนี้กลับหายไป","angle":"ตรวจสอบตำนานแผนที่และภูมิศาสตร์"},
    {"title":"คืนสุดท้ายของประภาคารที่ไม่มีคนเฝ้า","category":"เรื่องลึกลับ · ทะเล","hook":"แสงไฟยังส่องอยู่ แต่คนเฝ้าประภาคารหายไป","angle":"เรื่องเล่ากึ่งสารคดี ต้องตรวจแหล่งข้อมูลก่อนใช้เป็นเรื่องจริง"},
    {"title":"รหัสลับบนจดหมายที่ไม่มีใครถอดได้","category":"ประวัติศาสตร์ · รหัสลับ","hook":"จดหมายฉบับเดียวที่ทำให้นักถอดรหัสต้องใช้เวลาหลายสิบปี","angle":"เล่าปริศนารหัสและวิธีถอดอย่างเข้าใจง่าย"},
    {"title":"หมู่บ้านที่หายไปจากแผนที่หลังเขื่อนสร้างเสร็จ","category":"ประวัติศาสตร์ · วิถีชีวิต","hook":"บ้านทั้งหมู่บ้านจมหายไปพร้อมความทรงจำของผู้คน","angle":"เล่าประวัติศาสตร์ชุมชนด้วยความเคารพและข้อมูลจริง"},
    {"title":"เหตุใดนักสำรวจจึงทิ้งบันทึกไว้กลางป่า","category":"ผจญภัย · ปริศนา","hook":"บันทึกหน้าสุดท้ายเขียนไว้เพียงว่า อย่าตามมา","angle":"เรื่องแต่งแนวผจญภัยลึกลับ"}
]

def get_topic_suggestions(limit: int = 3) -> list[dict]:
    state = load_assistant_state()
    existing = known_topic_labels(state)
    recent = [m.get("content", "") for m in state.get("messages", [])[-30:] if m.get("role") == "user"]
    # Avoid recently rejected ideas and favor different categories from recent saved topics.
    rejected = [m.split("แทน",1)[-1] for m in recent if "ไม่ใช่แนวนี้" in m or "ขอหัวข้ออื่น" in m]
    used = {normalize_topic(x) for x in existing if x}
    candidates = [x for x in SUGGESTION_BANK if normalize_topic(x["title"]) not in used and not any(normalize_topic(x["title"]) in normalize_topic(r) for r in rejected)]
    # Rotate deterministically to keep refreshes changing while remaining reproducible.
    if candidates:
        seed = len(state.get("messages", [])) + len(existing)
        offset = seed % len(candidates)
        candidates = candidates[offset:] + candidates[:offset]
    return candidates[:max(1, min(6, limit))]

def local_assistant_command(message: str) -> tuple[str | None, dict | None]:
    text = message.strip()
    m = re.search(r"(?:วันละ|วันละประมาณ|ผลิตวันละ)\s*(\d+)\s*(?:คลิป|เรื่อง|วิดีโอ)?", text)
    if m:
        return "daily_count", {"daily_count": max(1, min(10, int(m.group(1))))}
    if re.search(r"หยุด\s*(?:ผลิต|ตาราง|ระบบอัตโนมัติ|auto)|ปิด\s*(?:ตาราง|auto)", text, re.I):
        return "pause", {}
    if re.search(r"เปิด\s*(?:ตาราง|ระบบอัตโนมัติ|auto)|เริ่ม\s*(?:ตาราง|ระบบอัตโนมัติ)", text, re.I):
        return "resume", {}
    m = re.search(r"(?:เพิ่มหัวข้อ|เพิ่มเรื่อง|เก็บไอเดีย)(?:ว่า|คือ|\s*[:：])?\s*(.+)$", text)
    if m:
        topic = m.group(1).strip(" \t:：ๆ")
        if topic:
            return "add_topic", {"topic": topic[:160]}
    m = re.search(r"(?:ลบหัวข้อ|ลบเรื่อง|เอาหัวข้อออก|เอาเรื่องออก)(?:ชื่อ)?\s*[:：]?\s*(.+)$", text)
    if m:
        topic = m.group(1).strip(" \t:：ๆ\"'")
        if topic:
            return "delete_topic", {"topic": topic[:160]}
    m = re.search(r"(?:เปลี่ยนแนว|เพิ่มหมวด|หมวดเนื้อหา)(?:เป็น|คือ|\s*[:：])?\s*(.+)$", text)
    if m:
        cats = [x.strip() for x in re.split(r"[,،/|、]", m.group(1)) if x.strip()]
        if cats:
            return "categories", {"categories": cats[:12]}
    if re.search(r"(?:แก้|ปรับ)(?:ไข)?(?:บท|เรื่อง|คลิป)", text):
        return "edit_story", {"instruction": text[:500]}
    if re.search(r"(?:ทำ|สร้าง|เริ่มผลิต|เริ่มทำ)\s*(?:คลิป|วิดีโอ|เรื่อง|ตอน)\s*(?:เรื่อง)?\s*[:：]?", text):
        topic = re.sub(r"^(?:ช่วย)?\s*(?:ทำ|สร้าง|เริ่มผลิต|เริ่มทำ)\s*(?:คลิป|วิดีโอ|เรื่อง|ตอน)\s*(?:เรื่อง)?\s*[:：]?\s*", "", text).strip()
        if topic:
            return "create_clip", {"topic": topic[:500]}
    return None, None





def parse_assistant_plan(answer: str) -> dict:
    """Parse and strictly validate the structured command returned by Gemini."""
    raw = re.sub(r"```(?:json)?", "", str(answer or ""), flags=re.I).replace("```", "").strip()
    decoder = json.JSONDecoder()
    plan = None
    for index, char in enumerate(raw):
        if char == "{":
            try:
                value, _ = decoder.raw_decode(raw[index:])
                if isinstance(value, dict) and value.get("action"):
                    plan = value
                    break
            except json.JSONDecodeError:
                continue
    if not plan:
        raise ValueError("AI ไม่ได้ส่งแผนคำสั่งที่อ่านได้ กรุณาลองพิมพ์ใหม่ให้ชัดเจน")
    allowed = {"edit_story", "create_clip", "daily_count", "pause", "resume", "add_topic", "delete_topic", "categories", "select_project", "rename_project", "render", "voice", "chat"}
    action = str(plan.get("action") or "").strip()
    if action not in allowed:
        raise ValueError("AI เสนอคำสั่งที่ระบบไม่อนุญาต จึงไม่ได้ดำเนินการ")
    result = {"action": action}
    for key in ("instruction", "topic", "project_id", "reply", "name"):
        value = plan.get(key)
        if value is not None:
            result[key] = str(value).strip()[:1000]
    if action == "daily_count":
        result["daily_count"] = max(1, min(10, int(plan.get("daily_count") or 1)))
    if action == "categories":
        values = plan.get("categories") or []
        if not isinstance(values, list):
            raise ValueError("รายการหมวดหมู่ไม่ถูกต้อง")
        result["categories"] = [str(x).strip()[:80] for x in values[:12] if str(x).strip()]
        if not result["categories"]:
            raise ValueError("ไม่พบหมวดหมู่ที่ต้องการตั้งค่า")
    if action in ("edit_story",) and not result.get("instruction"):
        raise ValueError("AI ไม่สามารถสรุปคำสั่งแก้บทได้")
    if action in ("create_clip", "add_topic", "delete_topic") and not result.get("topic"):
        raise ValueError("AI ไม่พบชื่อหัวข้อที่ต้องการ")
    if action == "rename_project" and not result.get("name"):
        raise ValueError("AI ไม่พบชื่อโปรเจกต์ใหม่")
    return result


def execute_assistant_plan(plan: dict, project_id: str | None = None) -> dict:
    """Execute only allowlisted actions; Gemini output is never executed as code."""
    if not isinstance(plan, dict):
        raise ValueError("ไม่พบแผนคำสั่งจาก AI")
    plan = parse_assistant_plan(json.dumps(plan, ensure_ascii=False))
    action = plan["action"]
    projects = list_projects()
    if action == "select_project":
        target = plan.get("project_id") or ""
        selected = next((x for x in projects if x["id"] == target), None)
        if not selected:
            raise ValueError("AI เลือกโปรเจกต์ที่ไม่มีอยู่ จึงไม่ได้เปลี่ยนโปรเจกต์")
        reply = f"เลือกโปรเจกต์ ‘{selected['name']}’ แล้วครับ"
        state = load_assistant_state(); assistant_message(state, "assistant", reply); save_assistant_state(state)
        return {"reply": reply, "project": selected}
    if action in ("render", "voice", "rename_project"):
        target_id = project_id or plan.get("project_id") or ""
        selected = next((x for x in projects if x["id"] == target_id), None)
        if not selected:
            raise ValueError("กรุณาเลือกโปรเจกต์ที่ต้องการก่อนสั่งงาน")
        p = project_path(target_id)
        story_file = p / "story.json"
        if action in ("render", "voice") and not story_file.exists():
            raise ValueError("โปรเจกต์นี้ยังไม่มีบท กรุณาสร้างหรือบันทึกบทก่อน")
        if action == "render":
            if not (p / "work" / "timeline.json").exists() or not (p / "work" / "narration.wav").exists():
                raise ValueError("โปรเจกต์นี้ยังไม่มีเสียงบรรยายและ Timeline ที่ตรงกับบท กรุณาสั่ง ‘สร้างเสียงใหม่’ ก่อนเรนเดอร์")
        if action == "rename_project":
            meta_file = p / "project.json"
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["name"] = plan["name"][:80]
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            selected["name"] = meta["name"]
            reply = f"เปลี่ยนชื่อโปรเจกต์เป็น ‘{meta['name']}’ แล้วครับ"
            state = load_assistant_state(); assistant_message(state, "assistant", reply); save_assistant_state(state)
            return {"reply": reply, "project": selected}
        if action == "render":
            return {"job_id": run_job("render", target_id)}
        story = json.loads(story_file.read_text(encoding="utf-8"))
        meta = json.loads((p / "project.json").read_text(encoding="utf-8"))
        topic = str(meta.get("topic") or selected["name"])
        def make_voice(log):
            from voice_studio import synthesize_story
            set_topic_stage(topic, "voice_processing", target_id)
            try:
                result = synthesize_story(p, story, log)
                set_topic_stage(topic, "voice_ready", target_id)
                saved = load_assistant_state()
                assistant_message(saved, "assistant", f"สร้างเสียงและ Timeline ของ ‘{selected['name']}’ เรียบร้อยแล้ว")
                save_assistant_state(saved)
                return result
            except Exception:
                set_topic_stage(topic, "voice_failed", target_id)
                raise
        return {"job_id": _start_callable_job("voice-align", make_voice)}
    if action == "chat":
        reply = plan.get("reply") or "พร้อมช่วยจัดการงานใน Studio ครับ ระบุสิ่งที่ต้องการแก้หรือโปรเจกต์ที่ต้องการได้เลย"
        state = load_assistant_state()
        assistant_message(state, "assistant", reply)
        save_assistant_state(state)
        return {"reply": reply}
    if action == "edit_story":
        command = "แก้บท " + plan["instruction"]
    elif action == "create_clip":
        command = "สร้างคลิปเรื่อง " + plan["topic"]
    elif action == "daily_count":
        command = f"วันละ {plan['daily_count']} คลิป"
    elif action == "pause":
        command = "หยุดตารางอัตโนมัติ"
    elif action == "resume":
        command = "เปิดตารางอัตโนมัติ"
    elif action == "add_topic":
        command = "เพิ่มหัวข้อ " + plan["topic"]
    elif action == "delete_topic":
        command = "ลบหัวข้อ " + plan["topic"]
    elif action == "categories":
        command = "เปลี่ยนแนวเป็น " + ", ".join(plan["categories"])
    elif action in ("render", "voice", "rename_project"):
        raise ValueError("คำสั่งนี้ต้องใช้โปรเจกต์ที่เลือกและดำเนินการผ่านตัวควบคุมโดยตรง")
    else:
        raise ValueError("คำสั่งนี้ยังไม่รองรับ")
    return assistant_chat(command, project_id=project_id, record_user=False)


def assistant_chat(message: str, project_id: str | None = None, record_user: bool = True) -> dict:
    text = str(message or "").strip()
    if not text or len(text) > 2000:
        raise ValueError("พิมพ์ข้อความ 1–2,000 ตัวอักษรได้เลย")
    state = load_assistant_state()
    if record_user:
        assistant_message(state, "user", text)
    intent, payload = local_assistant_command(text)
    if intent == "daily_count":
        state["schedule"]["daily_count"] = payload["daily_count"]
        reply = f"ปรับเป้าหมายเป็นวันละ {payload['daily_count']} คลิปแล้วครับ ตอนนี้บันทึกเป็นแผนใน Studio; ระบบยังไม่เริ่มผลิต/โพสต์อัตโนมัติจนกว่าจะเชื่อมเสียงและอนุมัติช่องทางเผยแพร่"
    elif intent == "pause":
        state["schedule"]["enabled"] = False
        reply = "ปิดตาราง Auto ไว้แล้วครับ งานที่กำลังเรนเดอร์อยู่จะไม่ถูกหยุดกลางคัน"
    elif intent == "resume":
        state["schedule"]["enabled"] = True
        reply = "เปิดสถานะตารางไว้แล้วครับ แต่การเริ่มผลิตตามเวลาอัตโนมัติยังรอเชื่อม VoiceStudio และตรวจสิทธิ์เผยแพร่ก่อน"
    elif intent == "add_topic":
        topic = payload["topic"]
        duplicate = topic_is_duplicate(topic, known_topic_labels(state))
        if duplicate:
            reply = f"หัวข้อนี้ใกล้เคียงกับ ‘{duplicate}’ ที่มีอยู่แล้ว จึงไม่เพิ่มซ้ำครับ"
        else:
            state["topics"].append(topic)
            state.setdefault("topic_status", {}).setdefault(topic, {"stage": "queued", "project": None, "updated": datetime.now().isoformat(timespec="minutes")})
            reply = f"เพิ่มหัวข้อ ‘{topic}’ ลงคลังไอเดียแล้วครับ"
    elif intent == "delete_topic":
        topic = payload["topic"]
        if topic not in state["topics"]:
            reply = f"ไม่พบหัวข้อ ‘{topic}’ ในคลัง จึงไม่ได้ลบข้อมูลใด ๆ ครับ"
        else:
            state["topics"].remove(topic)
            state.setdefault("topic_status", {}).pop(topic, None)
            reply = f"ลบหัวข้อ ‘{topic}’ ออกจากคลังแล้วครับ (ไฟล์โปรเจกต์และคลิปเดิมยังเก็บไว้)"
    elif intent == "categories":
        state["categories"] = payload["categories"]
        reply = "ปรับหมวดเนื้อหาเป็น " + " · ".join(payload["categories"]) + " แล้วครับ"
    elif intent == "edit_story":
        available_projects = list_projects()
        if project_id:
            selected = next((x for x in available_projects if x["id"] == project_id), None)
            latest = selected if selected and (project_path(selected["id"]) / "story.json").exists() else None
            if selected and latest is None:
                reply = f"โปรเจกต์ ‘{selected['name']}’ ยังไม่มีบทให้แก้ครับ กรุณาสร้างหรือเลือกโปรเจกต์ที่มีบทก่อน"
                assistant_message(state, "assistant", reply); save_assistant_state(state)
                return {"reply": reply, "state": state}
        else:
            latest = next((x for x in available_projects if (project_path(x["id"]) / "story.json").exists()), None)
        if not latest:
            reply = "ยังไม่พบเรื่องที่มีบทให้แก้ครับ ลองสั่ง ‘สร้างเรื่อง ตำนานผีกะ’ ก่อน"
            assistant_message(state, "assistant", reply)
            save_assistant_state(state)
            return {"reply": reply, "state": state}
        p = project_path(latest["id"])
        story_file = p / "story.json"
        original = json.loads(story_file.read_text(encoding="utf-8"))
        instruction = payload["instruction"]
        prompt = ("คุณเป็นบรรณาธิการบทและผู้กำกับ Cartoon Story Pack. ปรับ story JSON เดิมตามคำสั่ง โดยรักษา schema, cast id, scene/background และ animation fields ที่ถูกต้อง. "
                  "ตอบ JSON object เท่านั้น ห้ามใส่ Markdown หรือคำอธิบาย. ห้ามเปลี่ยน orient. ตรวจทุก who ให้ชี้ไปยัง cast ที่มีอยู่. "
                  f"คำสั่งแก้ไข: {instruction}\nบทเดิม:\n{json.dumps(original, ensure_ascii=False)}")
        profile = SETTINGS / "gemini-browser-profile"
        def work(log):
            from gemini_web import generate
            revised = generate(prompt, profile, log)
            errors = validate_story(revised)
            if revised.get("orient") != original.get("orient"):
                errors.append("ห้ามเปลี่ยน orient ของโปรเจกต์เดิม")
            if errors: raise ValueError("บทที่แก้ไม่ผ่านการตรวจ: " + "; ".join(errors[:8]))
            duplicate_story = find_story_duplicate(revised, str(latest.get("topic") or latest["name"]), exclude_project=latest["id"])
            if duplicate_story: raise RuntimeError(f"บทที่แก้ซ้ำกับ ‘{duplicate_story['topic']}’ ({duplicate_story['reason']}) จึงไม่บันทึก")
            record_story_content(str(latest.get("topic") or latest["name"]), revised, latest["id"])
            backup = p / "work" / ("story_backup_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".json")
            backup.write_text(json.dumps(original, ensure_ascii=False, indent=2), encoding="utf-8")
            story_file.write_text(json.dumps(revised, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            # Editing spoken text invalidates generated narration and timing; force a fresh voice pass.
            (p / "work" / "timeline.json").unlink(missing_ok=True)
            (p / "work" / "narration.wav").unlink(missing_ok=True)
            saved = load_assistant_state()
            assistant_message(saved, "assistant", f"แก้บท ‘{revised.get('title', latest['name'])}’ ตามคำสั่งแล้ว และเก็บสำรองบทเดิมไว้")
            save_assistant_state(saved)
            return {"project": latest, "story": revised, "shots": len(revised["shots"]), "edited": True}
        jid = _start_callable_job("assistant-edit-story", work)
        reply = f"รับคำสั่งแล้วครับ กำลังปรับเรื่อง ‘{latest['name']}’ และจะเก็บบทเดิมเป็นไฟล์สำรองก่อนบันทึก"
        save_assistant_state(state)
        return {"reply": "", "job_id": jid, "state": state, "project": latest}
    elif intent == "create_clip":
        topic = payload["topic"]
        # Serialize check + create so rapid duplicate requests cannot race.
        with TOPIC_LOCK:
            duplicate = topic_is_duplicate(topic, known_topic_labels(state))
            if duplicate:
                reply = f"พบหัวข้อ ‘{duplicate}’ อยู่ในประวัติหรือโปรเจกต์แล้วครับ จึงหยุดก่อนสร้างงานซ้ำ"
                assistant_message(state, "assistant", reply); save_assistant_state(state)
                return {"reply": reply, "state": state}
            project = create_project(topic[:60] or "เรื่องใหม่")
            state.setdefault("topics", []).append(topic)
            state.setdefault("topic_status", {})[topic] = {"stage": "writing", "project": project["id"], "updated": datetime.now().isoformat(timespec="minutes")}
            save_assistant_state(state)
        meta_file = project_path(project["id"]) / "project.json"
        meta = json.loads(meta_file.read_text(encoding="utf-8")); meta["topic"] = topic; meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        data = {"title": topic[:80], "topic": topic, "genre": "ตำนาน / เรื่องลึกลับ", "orient": "portrait", "minutes": 1.17, "tone": "เล่าเรื่องละเอียด เก็บทุกประเด็น มีจังหวะชวนติดตาม"}
        prompt = prompt_for(data)
        (project_path(project["id"]) / "prompts" / "gemini_prompt.txt").write_text(prompt, encoding="utf-8")
        profile = SETTINGS / "gemini-browser-profile"
        def work(log):
            p = project_path(project["id"])
            try:
                # Plan A: request a complete render-ready story from Gemini Web.
                from gemini_web import generate
                story = None
                last_error = None
                for attempt in range(1, 3):
                    try:
                        use_prompt = prompt if attempt == 1 else (prompt + "\n\nแก้ไขจากความผิดพลาดครั้งก่อน: ส่ง JSON ที่ parse ได้และตรง schema เท่านั้น ห้ามส่งคำอธิบาย")
                        story = generate(use_prompt, profile, log)
                        errors = validate_story(story)
                        if errors:
                            raise ValueError("บทไม่ผ่านการตรวจ: " + "; ".join(errors[:8]))
                        break
                    except Exception as exc:
                        last_error = exc
                        log(f"ตรวจบทไม่ผ่าน รอบ {attempt}/2 กำลังลองแก้ให้อัตโนมัติ")
                if story is None or (last_error and validate_story(story) if story else True):
                    raise RuntimeError(f"สร้างบทที่พร้อมผลิตไม่สำเร็จหลังลองแก้ 2 รอบ: {last_error}")
                duplicate_story = find_story_duplicate(story, topic, exclude_project=p.name)
                if duplicate_story:
                    raise RuntimeError(f"ตรวจพบเนื้อหาซ้ำกับ ‘{duplicate_story['topic']}’ ({duplicate_story['reason']}) จึงหยุดก่อนสร้างเสียง/เรนเดอร์")
                record_story_content(topic, story, p.name)
                (p / "story.json").write_text(json.dumps(story, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                set_topic_stage(topic, "script_ready", project["id"])
                log(f"บทพร้อมแล้ว {len(story['shots'])} ฉาก")

                # Automatically create a contact sheet as part of production; preview failure
                # is recorded but does not block narration/render if the pack's sheet renderer fails.
                set_topic_stage(topic, "previewing", project["id"])
                try:
                    sheet_cmd = [sys.executable, str(PACK / "scripts" / "render.py"), "sheet", "--project", str(p)]
                    sheet = subprocess.run(sheet_cmd, cwd=str(PACK), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
                    if sheet.returncode == 0:
                        set_topic_stage(topic, "preview_ready", project["id"])
                        log("สร้างภาพตัวอย่างฉากอัตโนมัติแล้ว")
                    else:
                        log("ภาพตัวอย่างยังสร้างไม่สำเร็จ ระบบจะเดินหน้าสร้างเสียงและคลิป พร้อมเก็บสาเหตุไว้ให้ตรวจภายหลัง")
                except Exception as preview_exc:
                    log(f"ภาพตัวอย่างมีปัญหา แต่ไม่หยุดการผลิตคลิป: {preview_exc}")

                # Plan B: local VoiceStudio TTS. Retry startup/transient failures; never silently substitute another voice.
                set_topic_stage(topic, "voice_processing", project["id"])
                from voice_studio import synthesize_story
                voice_result = None
                voice_error = None
                for attempt in range(1, 4):
                    try:
                        voice_result = synthesize_story(p, story, log)
                        break
                    except Exception as exc:
                        voice_error = exc
                        error_text = str(exc)
                        if "ReferenceEncodeMemoryError" in error_text or "Not enough free memory" in error_text:
                            log("หน่วยความจำไม่พอสำหรับเตรียมเสียงอ้างอิง ระบบหยุดการลองซ้ำเพื่อไม่ให้เครื่องทำงานหนักขึ้น")
                            break
                        if attempt < 3:
                            log(f"ระบบเสียงติดขัด กำลังตรวจและลองเชื่อมต่อใหม่ ({attempt}/3)")
                            time.sleep(4 * attempt)
                if voice_result is None:
                    set_topic_stage(topic, "voice_failed", project["id"])
                    raise RuntimeError(f"ระบบสร้างเสียงยังไม่พร้อมหลังลองเชื่อมต่อ 3 รอบ: {voice_error}")
                set_topic_stage(topic, "voice_ready", project["id"])
                log(f"สร้างเสียงจริงครบ {voice_result.get('lines', 0)} ประโยค และจัด Timeline แล้ว")

                # Render straight to the final MP4; contact sheets are optional diagnostics, not a user step.
                set_topic_stage(topic, "rendering", project["id"])
                video = p / "output" / "คลิป.mp4"
                video.unlink(missing_ok=True)
                base_cmd = [sys.executable, str(PACK / "scripts" / "render.py"), "video", "--budget", "0", "--workers", "1", "--chunk", "120", "--project", str(p)]
                render_error = None
                attempts = [
                    base_cmd,
                    [sys.executable, str(PACK / "scripts" / "render.py"), "video", "--budget", "0", "--workers", "1", "--chunk", "60", "--project", str(p)],
                    [sys.executable, str(PACK / "scripts" / "render.py"), "video", "--budget", "0", "--workers", "1", "--chunk", "60", "--fps", "15", "--project", str(p)],
                ]
                for attempt, cmd in enumerate(attempts, 1):
                    log("กำลังประกอบ Animation และ Render MP4" + (" (โหมดลดภาระเครื่อง)" if attempt == 2 else ""))
                    env = os.environ.copy(); env["PYTHONUTF8"] = "1"
                    proc = subprocess.Popen(cmd, cwd=str(PACK), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)
                    assert proc.stdout is not None
                    tail = []
                    for line in proc.stdout:
                        line = line.rstrip("\r\n")
                        if line:
                            tail.append(line)
                            if len(tail) > 30: tail.pop(0)
                            # Keep progress concise in the app's internal task state.
                            if any(k in line for k in ("ชิ้น ", "เฟรม", "เสร็จแล้ว", "บันทึก")):
                                log(line[:220])
                    code = proc.wait()
                    if code == 0 and video.exists() and video.stat().st_size > 100_000:
                        render_error = None
                        break
                    render_error = "\n".join(tail[-8:]) or f"Render จบด้วยรหัส {code}"
                    if attempt < len(attempts):
                        log("Render ยังไม่ผ่าน กำลังลองวิธีสำรองที่ลดภาระเครื่อง โดยคงคุณภาพเดิมก่อน")
                if render_error:
                    raise RuntimeError("เรนเดอร์ไม่สำเร็จหลังลอง 2 วิธี: " + render_error[-1200:])
                # Verify the output is a readable MP4 with a non-zero duration.
                probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(video)], capture_output=True, text=True)
                try: duration = float(probe.stdout.strip())
                except Exception: duration = 0.0
                if probe.returncode != 0 or duration <= 0:
                    raise RuntimeError("ไฟล์วิดีโอที่ Render ได้ตรวจสอบแล้วว่าเปิดไม่ได้ จึงยังไม่ส่งมอบ")
                set_topic_stage(topic, "rendered", project["id"])
                saved = load_assistant_state()
                assistant_message(saved, "assistant", f"ผลิตคลิป ‘{story.get('title', topic)}’ สำเร็จแล้ว ความยาว {duration:.1f} วินาที")
                save_assistant_state(saved)
                return {"project": project, "story": story, "shots": len(story["shots"]), "video": str(video), "duration": duration, "voice": voice_result}
            except Exception:
                current = load_assistant_state()
                stage = current.get("topic_status", {}).get(topic, {}).get("stage")
                if stage not in ("voice_failed", "rendered"):
                    set_topic_stage(topic, "render_failed" if stage in ("rendering", "voice_ready") else "voice_failed" if stage == "voice_processing" else "script_failed", project["id"])
                raise
        jid = _start_callable_job("assistant-create-clip", work)
        reply = f"รับหัวข้อ ‘{topic}’ แล้วครับ กำลังทำคลิปให้ครบทุกขั้นตอน ตั้งแต่เขียนบท สร้างเสียง ไปจนถึง Render MP4 โดยไม่ต้องกดแยกขั้นตอน"
        save_assistant_state(state)
        return {"reply": "", "job_id": jid, "state": state, "project": project}
    else:
        from gemini_web import ask
        profile = SETTINGS / "gemini-browser-profile"
        prompt = ("คุณคือผู้ช่วยในโปรแกรม Money Love Me Studio สำหรับช่อง Podcastology – The World of Stories. "
                  "ตอบเป็นภาษาไทยธรรมชาติ กระชับ ช่วยเรื่องวางแผนเนื้อหา การเล่าเรื่อง และการผลิตวิดีโอ. "
                  "ห้ามอ้างว่าคุณได้เปลี่ยนการตั้งค่าหรือทำงานในเครื่องแล้ว; Studio จะเป็นผู้ดำเนินการคำสั่งที่รองรับเท่านั้น. "
                  f"คำสั่งจากผู้ใช้: {text}\nตอบกลับโดยตรง ไม่เกิน 180 คำ")
        def work(log):
            projects = list_projects()
            project_context = next((x for x in projects if x["id"] == project_id), None) if project_id else None
            planner_prompt = (
                "คุณเป็นตัวแปลงคำสั่งสำหรับ Money Love Me Studio ไม่ใช่แชตบอตทั่วไป. "
                "อ่านคำสั่งภาษาไทยแล้วเลือกการกระทำที่ระบบรองรับเท่านั้น. ตอบเป็น JSON object เดียว ห้าม Markdown. "
                'Schema: {"action":"edit_story|create_clip|daily_count|pause|resume|add_topic|delete_topic|categories|select_project|rename_project|render|voice|chat","instruction":"...","topic":"...","name":"...","daily_count":1,"categories":[...],"project_id":"...","reply":"..."}. '
                "edit_story ใช้เมื่อผู้ใช้สั่งแก้เนื้อหาบท/ฉาก/บทพูด/โทน/ความยาว/ตัวละคร โดย instruction ต้องสรุปการแก้ให้ครบและไม่แต่งเพิ่มนอกคำสั่ง. "
                "create_clip ใช้เมื่อผู้ใช้สั่งผลิตคลิปใหม่. daily_count ใช้เมื่อปรับจำนวนคลิปต่อวัน. pause/resume ใช้เปิดปิดตาราง. "
                "add_topic/delete_topic ใช้จัดการคลังหัวข้อ. categories ใช้เปลี่ยนหมวด. select_project ใช้เมื่อผู้ใช้ต้องการเลือกโปรเจกต์. rename_project ใช้เปลี่ยนชื่อโปรเจกต์ที่เลือก. render ใช้สั่งเรนเดอร์บทที่บันทึกไว้. voice ใช้สร้างเสียงใหม่จากบทที่เลือก. "
                "ถ้าเป็นการถามทั่วไปหรือคำสั่งไม่ชัด ให้ใช้ action=chat และตอบใน reply โดยห้ามอ้างว่าดำเนินการแล้ว. "
                "ห้ามคิดคำสั่งใหม่ที่ไม่อยู่ในรายการ และห้ามส่ง project_id ที่ไม่มีในรายการ. "
                f"โปรเจกต์ที่เลือกอยู่: {json.dumps(project_context, ensure_ascii=False)}\n"
                f"โปรเจกต์ที่มี: {json.dumps(projects[:30], ensure_ascii=False)}\n"
                f"คำสั่งผู้ใช้: {text}\nส่ง JSON เท่านั้น."
            )
            answer = ask(planner_prompt, profile, log, timeout=240)
            plan = parse_assistant_plan(answer)
            return {"plan": plan}
        jid = _start_callable_job("assistant-agent-plan", work)
        save_assistant_state(state)
        return {"reply": "", "job_id": jid, "state": state}
    assistant_message(state, "assistant", reply)
    save_assistant_state(state)
    return {"reply": reply, "state": state}



def safe_id(value: str) -> str:
    value = str(value or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,80}", value):
        raise ValueError("รหัสโปรเจกต์ไม่ถูกต้อง")
    return value


def project_path(project_id: str) -> Path:
    p = (PROJECTS / safe_id(project_id)).resolve()
    if not p.is_relative_to(PROJECTS.resolve()):
        raise ValueError("เส้นทางโปรเจกต์ไม่ถูกต้อง")
    if not p.exists() or not p.is_dir():
        raise FileNotFoundError("ไม่พบโปรเจกต์นี้")
    return p


def slugify(text: str) -> str:
    # Keep internal folder IDs portable and compatible with safe_id; display names remain Unicode.
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", str(text or "project")).strip("-_").lower()
    return (s[:36] or "project")


def prompt_for(data: dict) -> str:
    title = (data.get("title") or "ช่วยคิดชื่อเรื่องให้").strip()
    topic = (data.get("topic") or "").strip()
    genre = (data.get("genre") or "ลึกลับ หักมุม").strip()
    orient = data.get("orient", "portrait")
    orient_th = "แนวนอน 16:9 สำหรับ YouTube" if orient == "landscape" else "แนวตั้ง 9:16"
    minutes = max(0.5, min(30, float(data.get("minutes", 1.17))))
    tone = (data.get("tone") or "เล่าเรื่องสนุก มีจังหวะชวนติดตาม").strip()
    cast_ids = (data.get("cast_ids") or "").strip()
    channel = "Podcastology – The World of Stories"
    cast_rule = (
        f"ใช้รหัสตัวละครเหล่านี้เท่านั้น (ค่าของ base): {cast_ids}. "
        "ห้ามคิดรหัสตัวละครขึ้นเอง หากไม่พอให้ใช้ตัวที่มีในรายการนี้ซ้ำได้โดยเปลี่ยนท่า/อารมณ์"
        if cast_ids else
        "เลือก base เป็นรหัสตัวละครที่มีจริงใน Cartoon Story Pack เท่านั้น ห้ามสร้างรหัสใหม่; ใช้ตัวละครหลัก 2–4 ตัว และรักษาตัวตนเดิมตลอดเรื่อง"
    )
    shot_target = max(12, round(minutes * (15 if orient == "landscape" else 18)))
    return f'''คุณเป็นนักเขียนบทและผู้กำกับแอนิเมชันสำหรับช่อง YouTube {channel}
หน้าที่คือเขียนเรื่องที่พร้อมนำไปเรนเดอร์ด้วย Cartoon Story Pack ที่ติดตั้งอยู่ในเครื่องผู้ใช้

ข้อมูลโจทย์
- ชื่อเรื่อง: {title}
- แนว: {genre}
- ประเด็น/พล็อตตั้งต้น: {topic or 'คิดพล็อตใหม่ที่มีจุดดึงดูดตั้งแต่ต้น'}
- อารมณ์การเล่า: {tone}
- รูปแบบ: {orient_th}
- ความยาวเป้าหมาย: ประมาณ {minutes:g} นาที (ค่าเริ่มต้นของช่องนี้คือ 1 นาที 10 วินาที; หากประเด็นสำคัญมีมาก ให้เพิ่มเวลาแทนการตัดสาระ)
- จำนวนช็อตเป้าหมาย: ประมาณ {shot_target} ช็อต (ปรับได้ตามความยาวจริง)
- เป้าหมายบทพูดสำหรับความยาวประมาณ 1 นาที 10 วินาที: ราว 140–175 คำภาษาไทยโดยประมาณ ปรับตามจังหวะและความเร็วเสียงจริง ห้ามเร่งอ่านหรือยืดด้วยคำซ้ำ; หากประเด็นสำคัญไม่พอในเวลา ให้เพิ่มความยาว
- รูปแบบเสียง: ผู้เล่าคนเดียว บทพูดทั้งหมดอยู่ใน say เพื่อให้ผู้ใช้สร้าง/อัดเสียงผู้เล่าเอง

กฎภาษาเสียงบรรยาย (สำคัญที่สุด)
- ข้อความใน say ทุกช็อตต้องเป็นภาษาไทยล้วน 100% เพราะเสียงสังเคราะห์ภาษาไทยอ่านชัดกว่า
- ห้ามมีคำภาษาอังกฤษ อักษร A-Z ตัวย่อภาษาอังกฤษ หรือประโยคภาษาอังกฤษใน say แม้แต่คำเดียว
- ชื่อเฉพาะ ชื่อสถานที่ ชื่อสิ่งของ หรือคำเทคนิคที่จำเป็น ให้เขียนเป็นคำอ่านภาษาไทย เช่น ยูทูบ, พอดแคสต์, เอไอ; ถ้าไม่จำเป็นให้ใช้คำไทยแทน
- ห้ามใส่เลขอารบิกหรือเลขไทยใน say โดยตรง ให้เขียนจำนวนเป็นคำภาษาไทยเต็มคำ เช่น 25 เป็น “ยี่สิบห้า” และ 2569 เป็น “สองพันห้าร้อยหกสิบเก้า” เมื่อจำเป็นต้องอ่านปี
- การบอกเวลาให้แปลงเป็นภาษาพูดไทยตามบริบท ไม่อ่านตัวเลขทีละหลักหรือใช้คำว่า “จุด” แทนเครื่องหมายเวลา เช่น 07:00 = “เจ็ดโมงเช้า”, 12:30 = “เที่ยงครึ่ง”, 14:30 = “บ่ายสองโมงครึ่ง”, 18:00 = “หกโมงเย็น”, 20:00 = “สองทุ่ม”, 23:15 = “ห้าทุ่มสิบห้านาที”
- วันที่ให้พูดเป็นวันและเดือนภาษาไทย เช่น “วันที่สิบหกกุมภาพันธ์” ส่วนปีให้ใช้คำอ่านปีที่เหมาะกับบริบท อย่าอ่านตัวเลขแยกทีละหลัก
- จำนวนเงินให้พูดเป็นคำไทยพร้อมหน่วย เช่น “หนึ่งพันสองร้อยบาท” ไม่อ่านเลขทีละตัว
- เปอร์เซ็นต์ให้พูดว่า “ร้อยละ...” หรือ “...เปอร์เซ็นต์” เป็นคำไทย ไม่ใส่เครื่องหมาย %
- ทศนิยม หน่วยวัด ระยะทาง อายุ และลำดับ ให้เขียนเป็นคำอ่านไทยที่คนทั่วไปพูดจริง โดยรักษาค่าตัวเลขเดิมให้ถูกต้อง ห้ามเดาค่าหรือปัดเศษเอง
- ถ้าเวลา/วันที่/จำนวนไม่จำเป็นต่อเรื่อง ให้ตัดออกแทนการแต่งข้อมูลขึ้นเอง
- ห้ามถอดเสียงสัญลักษณ์เป็นคำทับศัพท์แปลกๆ เช่น “สิบสี่จุดสามศูนย์” สำหรับ 14:30 ต้องพูดว่า “บ่ายสองโมงครึ่ง”
- คำภาษาอังกฤษอาจอยู่ใน key ของ JSON หรือรหัสเทคนิคที่ระบบต้องใช้ได้ แต่ห้ามหลุดเข้าไปในข้อความที่ผู้เล่าต้องอ่าน
- ก่อนส่ง JSON ให้ตรวจทุกค่า say ว่าไม่มีอักษรละติน หากพบให้เขียนใหม่เป็นภาษาไทย ไม่ใช่แค่ลบคำทิ้ง

แนวทางสไตล์การเล่าเรื่องที่ผู้ใช้ชอบ
ให้ใช้จังหวะการเล่าแบบตัวอย่างเรื่อง “ผีกะ…ผีเลี้ยงแห่งล้านนา” เป็นแนวทาง ไม่ต้องคัดลอกเนื้อหา:
1. เปิดด้วยคำถามหรือประโยคชวนสงสัยที่จับคนดูได้ทันที เช่น “เคยได้ยินไหม?” แล้วปูความเชื่อหรือเรื่องแปลก
2. เว้นจังหวะสร้างความอยากรู้ ก่อนเฉลยชื่อหรือประเด็นหลัก
3. เล่าที่มาและความเชื่อด้วยภาษาง่าย เป็นธรรมชาติ เหมือนคนเล่าให้ฟัง ไม่ใช่บทความวิชาการ
4. ค่อยๆ เพิ่มรายละเอียด ข้อห้าม ความเชื่อ หรือเงื่อนงำที่ทำให้เรื่องน่าติดตาม
5. ใช้ประโยคสั้นสลับประโยคยาว มีจังหวะหยุด เช่น “แต่สิ่งที่ต้องแลก…อาจน่ากลัวกว่าที่คิด”
6. แยกข้อเท็จจริงออกจากตำนานหรือความเชื่ออย่างชัดเจน ห้ามนำเรื่องเล่ามาอ้างเป็นข้อเท็จจริง
7. ปิดด้วยประโยคจำง่ายและคำถามชวนคนดูแสดงความคิดเห็น
8. น้ำเสียงลึกลับ ชวนติดตาม แต่ไม่เว่อร์ ไม่ใช้คำหลอนซ้ำๆ และไม่เร่งเล่าจนฟังไม่ทัน
9. อย่าเขียนเป็น bullet หรือหัวข้อในบทพูด ให้เป็นเรื่องเล่าต่อเนื่อง มีการเชื่อมแต่ละช่วงอย่างลื่นไหล
10. เล่ารายละเอียดให้ครบทุกประเด็นสำคัญของหัวข้อ ไม่ตัดสาระเพื่อให้คลิปสั้น: ต้องครอบคลุมที่มา/บริบท, ความเชื่อหรือหลักการสำคัญ, รายละเอียดหรือข้อปฏิบัติ, เงื่อนไขหรือข้อห้าม, เหตุการณ์/ผลที่เชื่อกัน, มุมมองหรือข้อเท็จจริงที่ช่วยให้เข้าใจ และบทสรุป หากหัวข้อนั้นมีประเด็นเหล่านี้
11. ก่อนเขียนให้วางโครงประเด็นทั้งหมด แล้วตรวจว่าทุกประเด็นสำคัญถูกเล่าในบทจริง ไม่ใช่แค่เอ่ยชื่อผ่านๆ; แต่ละประเด็นต้องมีคำอธิบายพอให้ผู้ชมเข้าใจ
12. ใช้เวลาประมาณ 1 นาที 10 วินาทีเป็นกรอบเริ่มต้น ไม่ใช่ข้ออ้างให้ตัดรายละเอียด: จัดลำดับข้อมูลให้แน่น ใช้ประโยคกระชับแต่ครบ และถ้าข้อมูลสำคัญมีมากเกินเวลาจริง ให้แจ้งว่าต้องเพิ่มความยาวแทนการตัดสาระหรือยัดคำจนฟังไม่รู้เรื่อง
13. เมื่อมีตัวเลขหรือเวลา ให้ใช้คำไทยที่คนฟังเข้าใจทันที เช่น “บ่ายสองโมงครึ่ง” ไม่ใช้รูปแบบอ่านตัวเลขหรือทับศัพท์เครื่องหมาย

ข้อกำหนดสำคัญของ Cartoon Story Pack
1. ส่งออกเป็น JSON object เท่านั้น ห้ามใส่ Markdown fence คำเกริ่น หรือคำอธิบายรอบ JSON
2. ใช้ schema ดังนี้:
{{
  "title": "ชื่อเรื่อง",
  "orient": "{orient}",
  "brand": "Podcastology – The World of Stories",
  "angles": "auto",
  "music": "mystery",
  "cast": {{"hero": {{"base": "รหัสตัวละครจริง", "name": "ชื่อเรียก"}}}},
  "cover": {{"who": "hero", "mood": "shock", "tag": "ข้อความสั้น", "big": ["คำดึงดูด", "คำหักมุม"], "bg": "red"}},
  "shots": [{{"say": "ประโยคที่ผู้เล่าพูดจริง", "bg": "haunted", "who": ["hero:shock:idle::front"], "view": "full", "move": "push", "music": "mystery", "big": "คำสั้นที่เน้น"}}],
  "caption": {{"titles": ["ชื่อคลิป"], "description": "คำอธิบาย", "question": "คำถามชวนคุย", "disclosure": "เรื่องและตัวละครสมมติ", "hashtags": ["การ์ตูนเล่าเรื่อง", "Podcastology"]}},
  "end": {{"who": ["hero"], "text": "ประโยคปิดเรื่อง"}}
}}
3. {cast_rule}
4. orient ต้องเป็น {orient}. ใช้ฉากที่มีจริง เช่น living, bedroom, office, street, hospital, temple, village, forest, river, haunted, graveyard, castle, th_sala, th_house, th_room, th_market; ห้ามสร้างชื่อฉากใหม่
5. ทุก shot ต้องมี say เป็นภาษาไทยล้วน 1–2 ประโยคสั้น กระชับ และเป็นข้อความที่ผู้เล่าจะอ่านจริง ห้ามมีอักษรละติน/คำอังกฤษ/ตัวเลขทุกชนิด ต้องเขียนตัวเลขเป็นคำอ่านไทย และห้ามใส่คำบรรยายภาพใน say
6. ใช้ who เป็น array ของ cast keys ตามด้วย :อารมณ์:ท่าทาง:ของ:มุม เช่น hero:shock:walk_in::front; อารมณ์ใช้ calm/smile/shock/worry/angry/cry/scream; ท่าใช้ idle/talk/walk_in/walk_out/walk/run/sit/sleep/eat/point/phone/call/think/facepalm/wai ตามความเหมาะสม; ไม่จำเป็นต้องมีตัวละครทุกช็อต
7. 3 วินาทีแรกต้องมี hook ที่ทำให้สงสัย; กลางเรื่องมีหลักฐานหรือปมเพิ่ม; มีจุดพลิก/เฉลยที่สมเหตุผล; จบด้วย payoff และคำถามชวนคอมเมนต์
8. เปลี่ยนภาพทุกช็อต ใช้ท่าทางให้ตรงเหตุการณ์ อย่าใช้ท่าเดิมติดกัน; มีหลายสถานที่เมื่อเรื่องเหมาะสม; อย่าทำให้ภาพเป็นแค่ตัวละครยืนเฉยๆ
9. อย่าแต่งข้อมูลอ้างอิง คดีจริง หรือบุคคลจริง ถ้าเป็นเรื่องสมมติให้ระบุใน caption.disclosure
10. title, cover.tag, cover.big, caption และ end.text ให้ใช้ภาษาไทยเป็นหลัก; คำใน big สั้นมาก อ่านทัน ไม่บังตัวละคร; ไม่ใส่ข้อความยาวลงในภาพ
11. music เลือกจาก calm, warm, happy, funny, sad, tense, mystery, scary, hype, title, none เท่านั้น
12. ไม่ใช้เครื่องมือ/ฟีเจอร์ที่ไม่มีจริง เช่น ยานพาหนะ อาวุธ การต่อสู้ หรือ 3D หมุนรอบตัว
13. ใส่ title, orient, cast, shots, caption และ end ให้ครบ; JSON ต้อง parse ได้จริง ใช้ double quote และห้ามมี comma เกิน

ก่อนส่ง ตรวจด้วยตนเองว่า key ทุกตัวใน who มีอยู่ใน cast และตัวละคร/ฉาก/ท่าใช้ได้ตาม Cartoon Story Pack
ส่งเฉพาะ JSON object ที่สมบูรณ์เท่านั้น'''


def validate_story(story: object) -> list[str]:
    errors: list[str] = []
    if not isinstance(story, dict):
        return ["ข้อมูลที่วางต้องเป็น JSON object"]
    if story.get("orient") not in ("landscape", "portrait"):
        errors.append('orient ต้องเป็น "landscape" หรือ "portrait"')
    if not str(story.get("title") or "").strip():
        errors.append("ต้องมี title")
    cast = story.get("cast")
    if not isinstance(cast, dict) or not cast:
        errors.append("ต้องมี cast อย่างน้อย 1 ตัวละคร")
    shots = story.get("shots")
    if not isinstance(shots, list) or not shots:
        errors.append("ต้องมี shots อย่างน้อย 1 ช็อต")
    else:
        for i, s in enumerate(shots, 1):
            if not isinstance(s, dict) or not str(s.get("say") or "").strip():
                errors.append(f"ช็อต {i}: ต้องมี say")
                if len(errors) > 20:
                    break
            if isinstance(s, dict):
                spoken = str(s.get("say") or "")
                if re.search(r"[A-Za-z]", spoken):
                    errors.append(f"ช็อต {i}: บทพูดต้องเป็นภาษาไทยทั้งหมด ห้ามมีคำภาษาอังกฤษหรืออักษรละติน ให้ใช้คำไทย")
                if re.search(r"[0-9๐-๙]", spoken):
                    errors.append(f"ช็อต {i}: ห้ามใช้ตัวเลขในบทพูด ให้เขียนจำนวน วันเดือนปี เวลา เงิน และเปอร์เซ็นต์เป็นคำอ่านภาษาไทยที่เป็นธรรมชาติ")
                for who in s.get("who", []) if isinstance(s.get("who", []), list) else []:
                    key = str(who).split(":", 1)[0]
                    if key not in (cast or {}):
                        errors.append(f"ช็อต {i}: who อ้างถึงตัวละคร {key} ที่ไม่มีใน cast")
    return errors


def create_project(name: str) -> dict:
    label = str(name or "โปรเจกต์ใหม่").strip()[:80]
    base = slugify(label)
    pid = f"{base}_{datetime.now().strftime('%y%m%d_%H%M%S')}_{secrets.token_hex(2)}"
    p = PROJECTS / pid
    for d in (p / "voice", p / "work", p / "output", p / "prompts"):
        d.mkdir(parents=True, exist_ok=True)
    (p / "project.json").write_text(json.dumps({"id": pid, "name": label, "created": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"id": pid, "name": label}


def list_projects() -> list[dict]:
    result = []
    seen = set()
    for p in sorted(PROJECTS.iterdir(), key=lambda x: x.stat().st_mtime if x.is_dir() else 0, reverse=True):
        if not p.is_dir():
            continue
        try:
            meta = json.loads((p / "project.json").read_text(encoding="utf-8"))
            name = meta.get("name", p.name)
            topic = meta.get("topic") or name
            key = normalize_topic(topic)
            if key and key in seen: continue
            if key: seen.add(key)
            story_exists = (p / "story.json").exists()
            video = next((p / "output" / n for n in ("คลิป.mp4", "ทดลอง.mp4") if (p / "output" / n).exists()), None)
            result.append({"id": meta.get("id", p.name), "name": name, "topic": topic, "story": story_exists, "video": bool(video)})
        except Exception:
            continue
    return result


def run_job(kind: str, project_id: str, extra: dict | None = None) -> str:
    p = project_path(project_id)
    if kind == "render":
        try:
            meta = json.loads((p / "project.json").read_text(encoding="utf-8"))
            topic = meta.get("topic") or meta.get("name")
            state = load_assistant_state()
            state.setdefault("topic_status", {})[topic] = {"stage": "rendering", "project": project_id, "updated": datetime.now().isoformat(timespec="minutes")}
            save_assistant_state(state)
        except Exception:
            pass
    if not (PACK / "scripts" / "render.py").exists():
        raise RuntimeError("หา Cartoon Story Pack ไม่พบ กรุณาตรวจการติดตั้ง")
    with JOB_LOCK:
        if any(j.get("status") == "running" for j in JOBS.values()):
            raise RuntimeError("มีงานกำลังทำอยู่ กรุณารอให้งานปัจจุบันเสร็จก่อน")
        jid = uuid.uuid4().hex[:12]
        JOBS[jid] = {"id": jid, "kind": kind, "project": project_id, "status": "running", "log": [], "started": time.time(), "result": None}

    def worker():
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        py = sys.executable
        if kind == "sheet":
            cmd = [py, str(PACK / "scripts" / "render.py"), "sheet", "--project", str(p)]
        elif kind == "align":
            voices = sorted([f for f in (p / "voice").iterdir() if f.is_file() and f.suffix.lower() in {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac", ".mp4", ".webm", ".opus"}])
            if not voices:
                with JOB_LOCK:
                    JOBS[jid].update(status="failed", log=["ไม่พบไฟล์เสียงในโฟลเดอร์ voice"])
                return
            cmd = [py, str(PACK / "scripts" / "align.py"), "--project", str(p)]
        elif kind == "render":
            cmd = [py, str(PACK / "scripts" / "render.py"), "video", "--budget", "0", "--workers", "1", "--project", str(p)]
        else:
            with JOB_LOCK:
                JOBS[jid].update(status="failed", log=["ไม่รู้จักชนิดงาน"])
            return
        try:
            proc = subprocess.Popen(cmd, cwd=str(PACK), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)
            with JOB_LOCK:
                JOBS[jid]["pid"] = proc.pid
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.rstrip("\r\n")
                with JOB_LOCK:
                    log = JOBS[jid]["log"]
                    log.append(line)
                    if len(log) > 2500:
                        del log[:500]
            code = proc.wait()
            with JOB_LOCK:
                JOBS[jid]["status"] = "done" if code == 0 else "failed"
                JOBS[jid]["exit_code"] = code
                JOBS[jid]["finished"] = time.time()
                if code == 0 and kind == "render":
                    JOBS[jid]["result"] = f"{p / 'output' / 'คลิป.mp4'}"
                try:
                    meta = json.loads((p / "project.json").read_text(encoding="utf-8"))
                    topic = meta.get("topic") or meta.get("name")
                    state = load_assistant_state()
                    if topic:
                        state.setdefault("topic_status", {})[topic] = {"stage": "rendered" if code == 0 else "render_failed", "project": project_id, "updated": datetime.now().isoformat(timespec="minutes")}
                    if kind == "render":
                        assistant_message(state, "assistant", "เรนเดอร์คลิป MP4 สำเร็จแล้ว" if code == 0 else "เรนเดอร์คลิปไม่สำเร็จ กรุณาตรวจ log")
                    save_assistant_state(state)
                except Exception:
                    pass
        except Exception as e:
            with JOB_LOCK:
                JOBS[jid]["status"] = "failed"
                JOBS[jid]["user_error"] = str(e)[:1800]
                JOBS[jid]["log"].append(f"เกิดข้อผิดพลาด: {e}")
                JOBS[jid]["finished"] = time.time()
            try:
                saved = load_assistant_state()
                assistant_message(saved, "assistant", "งานไม่สำเร็จ: " + str(e)[:1200])
                save_assistant_state(saved)
            except Exception:
                pass
    threading.Thread(target=worker, daemon=True).start()
    return jid


def youtube_status() -> dict:
    f = SETTINGS / "youtube_channel.json"
    if not f.exists():
        return {"connected": False}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        return {"connected": True, **d}
    except Exception:
        return {"connected": False}


def youtube_connect_job() -> str:
    secrets_file = SETTINGS / "youtube_client_secrets.json"
    if not secrets_file.exists():
        raise RuntimeError("ยังไม่ได้แนบไฟล์ OAuth Client JSON จาก Google Cloud")
    return _start_callable_job("youtube-connect", do_youtube_connect)


def _start_callable_job(kind: str, fn):
    with JOB_LOCK:
        if any(j.get("status") == "running" for j in JOBS.values()):
            raise RuntimeError("มีงานกำลังทำอยู่ กรุณารอให้งานปัจจุบันเสร็จก่อน")
        jid = uuid.uuid4().hex[:12]
        JOBS[jid] = {"id": jid, "kind": kind, "status": "running", "log": [], "started": time.time(), "result": None}
    def worker():
        try:
            def log(line):
                with JOB_LOCK:
                    JOBS[jid]["log"].append(str(line))
            result = fn(log)
            with JOB_LOCK:
                JOBS[jid]["status"] = "done"
                JOBS[jid]["result"] = result
                JOBS[jid]["finished"] = time.time()
        except Exception as e:
            message = str(e).strip() or "ระบบทำงานไม่สำเร็จ"
            with JOB_LOCK:
                JOBS[jid]["status"] = "failed"
                JOBS[jid]["user_error"] = message[:1800]
                JOBS[jid]["log"].append(f"ข้อผิดพลาด: {message}")
                JOBS[jid]["finished"] = time.time()
            try:
                saved = load_assistant_state()
                assistant_message(saved, "assistant", "งานไม่สำเร็จ: " + message[:1200])
                save_assistant_state(saved)
            except Exception:
                pass
    threading.Thread(target=worker, daemon=True).start()
    return jid


def do_youtube_connect(log):
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except Exception:
        raise RuntimeError("ยังไม่ได้ติดตั้งไลบรารี YouTube API ให้รัน install.command อีกครั้ง")
    client = SETTINGS / "youtube_client_secrets.json"
    data = json.loads(client.read_text(encoding="utf-8"))
    if "installed" not in data:
        raise RuntimeError("ไฟล์ OAuth ต้องเป็นประเภท Desktop app (มี key installed)")
    log("กำลังเปิดหน้าลงชื่อเข้าใช้ Google เพื่ออนุญาตอัปโหลด YouTube เท่านั้น...")
    flow = InstalledAppFlow.from_client_secrets_file(str(client), YOUTUBE_SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True, authorization_prompt_message="เปิดเบราว์เซอร์เพื่ออนุญาต Money Love Me Studio")
    token = SETTINGS / "youtube_token.json"
    token.write_text(creds.to_json(), encoding="utf-8")
    try:
        os.chmod(token, 0o600)
    except OSError:
        pass
    yt = build("youtube", "v3", credentials=creds)
    channels = yt.channels().list(part="snippet", mine=True).execute().get("items", [])
    if not channels:
        raise RuntimeError("บัญชี Google นี้ไม่พบช่อง YouTube ที่จัดการได้")
    c = channels[0]
    channel = {"name": c["snippet"].get("title", "YouTube Channel"), "id": c.get("id", ""), "url": "https://www.youtube.com/channel/" + c.get("id", "")}
    (SETTINGS / "youtube_channel.json").write_text(json.dumps(channel, ensure_ascii=False, indent=2), encoding="utf-8")
    log("เชื่อมต่อสำเร็จ: " + channel["name"])
    return channel


def _published_registry() -> dict:
    f = SETTINGS / "published_videos.json"
    try:
        value = json.loads(f.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _save_published_registry(data: dict) -> None:
    f = SETTINGS / "published_videos.json"
    tmp = f.with_name(f".published_videos.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, f)
    finally:
        tmp.unlink(missing_ok=True)


def youtube_upload_job(project_id: str, meta: dict) -> str:
    p = project_path(project_id)
    video = p / "output" / "คลิป.mp4"
    story_file = p / "story.json"
    if not video.exists():
        raise RuntimeError("ยังไม่มีไฟล์ output/คลิป.mp4 ให้เรนเดอร์ก่อน")
    if not (SETTINGS / "youtube_token.json").exists():
        raise RuntimeError("ยังไม่ได้เชื่อมต่อ YouTube")
    try:
        story = json.loads(story_file.read_text(encoding="utf-8"))
    except Exception:
        story = {}
    try:
        project_meta = json.loads((p / "project.json").read_text(encoding="utf-8"))
    except Exception:
        project_meta = {}
    topic = str(project_meta.get("topic") or project_meta.get("name") or p.name)
    video_hash = _file_sha256(video)
    story_hash, _ = _story_fingerprint(story)
    topic_key = normalize_topic(topic)
    reservation_key = video_hash

    # Reserve by actual video bytes before starting the worker.
    with UPLOAD_LOCK:
        registry = _published_registry()
        for prior_id, prior in registry.items():
            prior = prior if isinstance(prior, dict) else {}
            old_project_id = str(prior.get("project_id") or prior_id)
            old_topic_key = str(prior.get("topic_key") or "")
            old_video_hash = str(prior.get("video_sha256") or "")
            old_story_hash = str(prior.get("story_fingerprint") or "")
            if not (old_video_hash or old_story_hash or old_topic_key):
                old_path = PROJECTS / old_project_id
                try:
                    old_meta = json.loads((old_path / "project.json").read_text(encoding="utf-8"))
                    old_topic_key = normalize_topic(old_meta.get("topic") or old_meta.get("name") or "")
                    old_story = json.loads((old_path / "story.json").read_text(encoding="utf-8"))
                    old_story_hash, _ = _story_fingerprint(old_story)
                    old_video = old_path / "output" / "คลิป.mp4"
                    if old_video.exists():
                        old_video_hash = _file_sha256(old_video)
                except Exception:
                    pass
            if old_video_hash == video_hash or (story_hash and old_story_hash == story_hash) or (topic_key and old_topic_key == topic_key):
                raise RuntimeError(f"คลิปนี้ซ้ำกับประวัติที่เผยแพร่แล้ว ({prior.get('title') or prior.get('url') or old_project_id}) — หยุดก่อนอัปโหลด")

        reservations = _load_upload_reservations()
        for key, prior in reservations.items():
            if key == reservation_key or (
                (story_hash and prior.get("story_fingerprint") == story_hash) or
                (topic_key and prior.get("topic_key") == topic_key)
            ):
                raise RuntimeError(f"คลิปนี้มีประวัติการอัปโหลด/กำลังอัปโหลดอยู่แล้ว (สถานะ {prior.get('status', 'pending')}) จึงไม่ส่งซ้ำ")
        reservations[reservation_key] = {
            "project_id": project_id, "topic": topic, "topic_key": topic_key,
            "story_fingerprint": story_hash, "video_sha256": video_hash,
            "status": "pending", "reserved_at": datetime.now().isoformat(timespec="seconds")
        }
        _save_upload_reservations(reservations)

    set_topic_stage(topic, "uploading", project_id)
    def work(log):
        try:
            result = do_youtube_upload(log, video, story, meta)
            with UPLOAD_LOCK:
                registry = _published_registry()
                registry[project_id] = {
                    **result, "project_id": project_id, "topic_key": topic_key,
                    "story_fingerprint": story_hash, "video_sha256": video_hash,
                    "published_at": datetime.now().isoformat(timespec="seconds")
                }
                _save_published_registry(registry)
                reservations = _load_upload_reservations()
                reservations.pop(reservation_key, None)
                _save_upload_reservations(reservations)
            set_topic_stage(topic, "published", project_id)
            return result
        except Exception as exc:
            # A failed resumable upload can have reached YouTube; never blindly retry it.
            with UPLOAD_LOCK:
                reservations = _load_upload_reservations()
                if reservation_key in reservations:
                    reservations[reservation_key]["status"] = "uncertain"
                    reservations[reservation_key]["last_error"] = str(exc)[:500]
                    reservations[reservation_key]["updated_at"] = datetime.now().isoformat(timespec="seconds")
                    _save_upload_reservations(reservations)
            set_topic_stage(topic, "upload_uncertain", project_id)
            raise RuntimeError("อัปโหลดล้มเหลวหรือการเชื่อมต่อขาดระหว่างส่งข้อมูล ระบบล็อกคลิปไว้เพื่อกันโพสต์ซ้ำ กรุณาตรวจ YouTube Studio ก่อนลองอีกครั้ง: " + str(exc)[:400])

    try:
        return _start_callable_job("youtube-upload", work)
    except Exception:
        with UPLOAD_LOCK:
            reservations = _load_upload_reservations()
            reservations.pop(reservation_key, None)
            _save_upload_reservations(reservations)
        raise


def do_youtube_upload(log, video: Path, story: dict, meta: dict):
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
    except Exception:
        raise RuntimeError("ยังไม่ได้ติดตั้งไลบรารี YouTube API ให้รัน install.command อีกครั้ง")
    token = SETTINGS / "youtube_token.json"
    creds = Credentials.from_authorized_user_file(str(token), YOUTUBE_SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token.write_text(creds.to_json(), encoding="utf-8")
        os.chmod(token, 0o600)
    if not creds.valid:
        raise RuntimeError("สิทธิ์ YouTube หมดอายุ กรุณาเชื่อมต่อบัญชีใหม่")
    yt = build("youtube", "v3", credentials=creds)
    channel = youtube_status()
    log("ช่องปลายทาง: " + channel.get("name", "YouTube"))
    cap = story.get("caption") or {}
    titles = cap.get("titles") or [story.get("title", "Podcastology – The World of Stories")]
    title = str(meta.get("title") or titles[0])[:100]
    description = str(meta.get("description") if meta.get("description") is not None else cap.get("description", ""))
    for extra in (cap.get("question"), cap.get("disclosure")):
        if extra and extra not in description:
            description += "\n\n" + str(extra)
    tags = [str(x).lstrip("#")[:100] for x in (cap.get("hashtags") or [])]
    privacy = meta.get("privacy", "private")
    if privacy not in ("private", "unlisted", "public"):
        raise RuntimeError("privacy ต้องเป็น private, unlisted หรือ public")
    made_for_kids = bool(meta.get("made_for_kids", False))
    category = str(meta.get("category", "24"))
    body = {"snippet": {"title": title, "description": description[:5000], "tags": tags[:30], "categoryId": category},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": made_for_kids}}
    log(f"เริ่มอัปโหลด {video.name} ({video.stat().st_size / 1024 / 1024:.1f} MB) — สถานะ {privacy}")
    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    request = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            log(f"อัปโหลดแล้ว {status.progress() * 100:.0f}%")
    vid = response.get("id")
    url = f"https://www.youtube.com/watch?v={vid}"
    log("อัปโหลดเสร็จ: " + url)
    return {"video_id": vid, "url": url, "title": title, "privacy": privacy}


class Handler(BaseHTTPRequestHandler):
    server_version = "MoneyLoveMeStudio/1.0"

    def log_message(self, fmt, *args):
        # Local app: keep terminal logs short and avoid exposing prompt contents.
        print("[Studio] " + (fmt % args))

    def _headers(self, status=200, content_type="application/json; charset=utf-8", length=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def _json(self, obj, status=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._headers(status, length=len(raw))
        self.wfile.write(raw)

    def _body_json(self, max_bytes=MAX_JSON):
        n = int(self.headers.get("Content-Length", "0"))
        if n <= 0 or n > max_bytes:
            raise ValueError("ขนาดข้อมูลไม่ถูกต้องหรือใหญ่เกินกำหนด")
        raw = self.rfile.read(n)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            if not UI.exists():
                self._json({"error": "ไม่พบ UI"}, 500); return
            data = UI.read_bytes(); self._headers(200, "text/html; charset=utf-8", len(data)); self.wfile.write(data); return
        if u.path == "/characters":
            f = BASE / "ui" / "characters.html"
            if not f.exists(): self._json({"error": "ไม่พบ character picker"}, 404); return
            data = f.read_bytes(); self._headers(200, "text/html; charset=utf-8", len(data)); self.wfile.write(data); return
        if u.path == "/api/assistant/suggestions":
            self._json({"suggestions": get_topic_suggestions(3)})
            return
        if u.path == "/api/assistant/state":
            state = load_assistant_state()
            state["integrations"] = {
                "assistant": "ผู้ช่วย AI พร้อมเมื่อเชื่อมต่อบัญชีครั้งแรกแล้ว",
                "cartoon_pack": (PACK / "SKILL.md").exists(),
                "voice_studio": "สร้างเสียงอัตโนมัติผ่าน Google Cloud Text-to-Speech",
                "youtube": youtube_status().get("connected", False)
            }
            self._json(state)
            return
        if u.path == "/api/youtube/analytics":
            try:
                from google.oauth2.credentials import Credentials
                from google.auth.transport.requests import Request
                from googleapiclient.discovery import build
                token = SETTINGS / "youtube_token.json"
                if not token.exists():
                    self._json({"connected": False, "error": "ยังไม่ได้เชื่อม YouTube"}, 409); return
                creds = Credentials.from_authorized_user_file(str(token), YOUTUBE_SCOPES)
                if creds.expired and creds.refresh_token:
                    creds.refresh(Request()); token.write_text(creds.to_json(), encoding="utf-8"); os.chmod(token, 0o600)
                yt = build("youtubeAnalytics", "v2", credentials=creds)
                from datetime import date, timedelta
                end = date.today() - timedelta(days=3)
                start = end - timedelta(days=27)
                report = yt.reports().query(
                    ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
                    metrics="views,estimatedMinutesWatched,likes,subscribersGained",
                    dimensions="day", sort="day"
                ).execute()
                self._json({"connected": True, "start": start.isoformat(), "end": end.isoformat(),
                            "headers": report.get("columnHeaders", []), "rows": report.get("rows", []),
                            "note": "ข้อมูล Analytics อาจล่าช้า 48–72 ชั่วโมง และไม่ใช่ข้อมูลผู้ชมออนไลน์แบบเรียลไทม์"})
            except Exception as e:
                self._json({"connected": False, "error": "อ่าน Analytics ไม่สำเร็จ: " + str(e)[:500]}, 502)
            return
        if u.path == "/api/status":
            ch = youtube_status()
            self._json({"app": "Money Love Me Studio", "platform": platform.platform(), "python": sys.version.split()[0],
                        "ffmpeg": shutil.which("ffmpeg") or "", "ffprobe": shutil.which("ffprobe") or "",
                        "pack_ready": (PACK / "SKILL.md").exists(), "projects": list_projects(), "youtube": ch,
                        "assistant": load_assistant_state()["schedule"], "voice": __import__("voice_studio").status(), "data_dir": str(DATA)})
            return
        if u.path == "/api/story":
            q = parse_qs(u.query)
            try:
                p = project_path(q.get("project", [""])[0])
                sf = p / "story.json"
                if not sf.exists(): self._json({"exists": False}); return
                self._json({"exists": True, "story": json.loads(sf.read_text(encoding="utf-8"))})
            except Exception as e:
                self._json({"error": str(e)}, 404)
            return
        if u.path == "/api/sample/story":
            sample = ROOT / "samples" / "ผีกะ_story.json"
            if not sample.exists(): self._json({"error": "ไม่พบไฟล์ตัวอย่าง"}, 404); return
            self._json(json.loads(sample.read_text(encoding="utf-8")))
            return
        if u.path == "/api/media/list":
            q = parse_qs(u.query)
            try:
                p = project_path(q.get("project", [""])[0])
                files = []
                for folder in (p / "output", p / "work"):
                    if folder.exists():
                        for f in sorted(folder.glob("*.jpg")):
                            files.append({"name": f.name, "path": f.relative_to(p).as_posix()})
                self._json({"files": files})
            except Exception as e:
                self._json({"error": str(e)}, 404)
            return
        if u.path == "/api/job":
            jid = parse_qs(u.query).get("id", [""])[0]
            with JOB_LOCK:
                j = JOBS.get(jid)
                if not j: self._json({"error": "ไม่พบงาน"}, 404); return
                self._json(j)
            return
        if u.path in ("/api/media", "/api/download"):
            q = parse_qs(u.query)
            try:
                p = project_path(q.get("project", [""])[0])
                rel = unquote(q.get("path", [""])[0])
                target = (p / rel).resolve()
                if not target.is_relative_to(p.resolve()) or not target.is_file():
                    raise FileNotFoundError("ไม่พบไฟล์")
                if u.path == "/api/media" and not any(x in target.parts for x in ("work", "output")):
                    raise ValueError("ไม่อนุญาตให้แสดงไฟล์นี้")
                data = target.read_bytes()
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                if u.path == "/api/download":
                    self._headers(200, ctype, len(data)); self.send_header if False else None
                else:
                    self._headers(200, ctype, len(data))
                self.wfile.write(data)
            except Exception as e:
                self._json({"error": str(e)}, 404)
            return
        self._json({"error": "ไม่พบหน้า"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        origin = self.headers.get("Origin")
        allowed = {f"http://{HOST}:{PORT}", f"http://localhost:{PORT}"}
        if origin and origin not in allowed:
            self._json({"error": "ปฏิเสธคำขอจากเว็บไซต์ภายนอก"}, 403)
            return
        host = (self.headers.get("Host") or "").split(":", 1)[0]
        if host and host not in (HOST, "localhost"):
            self._json({"error": "อนุญาตเฉพาะการเชื่อมต่อภายในเครื่องนี้"}, 403)
            return
        try:
            if u.path == "/api/assistant/chat":
                d = self._body_json()
                self._json(assistant_chat(d.get("message", ""), d.get("project_id")))
                return
            if u.path == "/api/assistant/execute":
                d = self._body_json()
                self._json(execute_assistant_plan(d.get("plan") or {}, d.get("project_id")))
                return
            if u.path == "/api/assistant/connect":
                profile = SETTINGS / "gemini-browser-profile"
                def work(log):
                    from gemini_web import connect
                    connect(profile, log)
                    return {"connected": True}
                jid = _start_callable_job("assistant-connect", work)
                self._json({"job_id": jid})
                return
            if u.path == "/api/voice/reference":
                raw = self._body_bytes(MAX_AUDIO)
                if len(raw) < 16_000:
                    raise ValueError("ไฟล์เสียงสั้นหรือเล็กเกินไป กรุณาใช้เสียงพูดจริงที่ชัดเจน")
                voice_dir = SETTINGS / "voice"
                voice_dir.mkdir(parents=True, exist_ok=True)
                suffix = (parse_qs(u.query).get("filename", ["voice.wav"])[0].lower().rsplit(".", 1)[-1])
                if suffix not in ("wav", "mp3", "m4a", "flac", "ogg"):
                    suffix = "wav"
                target = voice_dir / ("my_voice_reference." + suffix)
                target.write_bytes(raw)
                self._json({"saved": True, "name": target.name, "bytes": len(raw)})
                return
            if u.path == "/api/voice/setup":
                from voice_studio import ensure_profile
                def work(log):
                    pid = ensure_profile(log)
                    return {"profile_id": pid, "ready": True}
                jid = _start_callable_job("voice-profile-setup", work)
                self._json({"job_id": jid})
                return
            if u.path == "/api/voice/auto":
                d = self._body_json()
                p = project_path(d.get("project", ""))
                story_file = p / "story.json"
                if not story_file.exists():
                    raise ValueError("โปรเจกต์นี้ยังไม่มีบท กรุณาสร้างและบันทึกบทก่อน")
                story = json.loads(story_file.read_text(encoding="utf-8"))
                meta = json.loads((p / "project.json").read_text(encoding="utf-8"))
                topic = str(meta.get("topic") or meta.get("name") or p.name)
                set_topic_stage(topic, "voice_processing", p.name)
                def work(log):
                    from voice_studio import synthesize_story
                    try:
                        result = synthesize_story(p, story, log)
                        set_topic_stage(topic, "voice_ready", p.name)
                        return result
                    except Exception:
                        set_topic_stage(topic, "voice_failed", p.name)
                        raise
                jid = _start_callable_job("voice-align", work)
                self._json({"job_id": jid})
                return
            if u.path == "/api/assistant/schedule":
                d = self._body_json()
                state = load_assistant_state()
                schedule = state["schedule"]
                if "enabled" in d: schedule["enabled"] = bool(d["enabled"])
                if "daily_count" in d: schedule["daily_count"] = max(1, min(10, int(d["daily_count"])))
                if "publish_time" in d:
                    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(d["publish_time"])): raise ValueError("เวลาไม่ถูกต้อง")
                    schedule["publish_time"] = d["publish_time"]
                if "mode" in d and d["mode"] in ("review", "auto"): schedule["mode"] = d["mode"]
                save_assistant_state(state)
                self._json({"ok": True, "schedule": schedule})
                return
            if u.path == "/api/assistant/topic":
                d = self._body_json()
                topic = str(d.get("topic", "")).strip()[:160]
                if not topic: raise ValueError("กรุณาใส่หัวข้อ")
                state = load_assistant_state()
                duplicate = topic_is_duplicate(topic, state["topics"])
                if duplicate:
                    self._json({"ok": True, "duplicate": duplicate, "topics": state["topics"]}); return
                state["topics"].append(topic)
                state.setdefault("topic_status", {}).setdefault(topic, {"stage": "queued", "project": None, "updated": datetime.now().isoformat(timespec="minutes")})
                save_assistant_state(state)
                self._json({"ok": True, "topics": state["topics"]})
                return
            if u.path == "/api/assistant/topic/delete":
                d = self._body_json()
                topic = str(d.get("topic", "")).strip()
                state = load_assistant_state()
                if topic not in state["topics"]: raise ValueError("ไม่พบหัวข้อนี้ในคลัง")
                state["topics"] = [t for t in state["topics"] if normalize_topic(t) != normalize_topic(topic)]
                for old_key in list(state.setdefault("topic_status", {})):
                    if normalize_topic(old_key) == normalize_topic(topic): state["topic_status"].pop(old_key, None)
                save_assistant_state(state)
                self._json({"ok": True, "topics": state["topics"]})
                return
            if u.path == "/api/new-project":
                d = self._body_json()
                self._json(create_project(d.get("name", "โปรเจกต์ใหม่")))
                return
            if u.path == "/api/gemini/open":
                d = self._body_json()
                p = project_path(d.get("project", ""))
                prompt = prompt_for(d)
                (p / "prompts" / "gemini_prompt.txt").write_text(prompt, encoding="utf-8")
                clipboard = False
                if sys.platform == "darwin" and shutil.which("pbcopy"):
                    cp = subprocess.run(["pbcopy"], input=prompt.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
                    clipboard = cp.returncode == 0
                    subprocess.Popen(["open", "https://gemini.google.com/app"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    webbrowser.open("https://gemini.google.com/app")
                self._json({"ok": True, "clipboard": clipboard, "prompt": prompt})
                return
            if u.path == "/api/gemini/generate":
                d = self._body_json()
                p = project_path(d.get("project", ""))
                prompt = prompt_for(d)
                (p / "prompts" / "gemini_prompt.txt").write_text(prompt, encoding="utf-8")
                from gemini_web import generate
                profile = SETTINGS / "gemini-browser-profile"
                def work(log):
                    story = generate(prompt, profile, log)
                    errors = validate_story(story)
                    if errors:
                        raise ValueError("บทที่สร้างไม่ผ่านการตรวจ: " + "; ".join(errors[:10]))
                    project_meta = json.loads((p / "project.json").read_text(encoding="utf-8"))
                    topic = str(project_meta.get("topic") or project_meta.get("name") or p.name)
                    duplicate_story = find_story_duplicate(story, topic, exclude_project=p.name)
                    if duplicate_story:
                        raise RuntimeError(f"พบเนื้อหาซ้ำกับ ‘{duplicate_story['topic']}’ ({duplicate_story['reason']}) จึงไม่บันทึกบท")
                    record_story_content(topic, story, p.name)
                    (p / "story.json").write_text(json.dumps(story, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    (p / "work" / "timeline.json").unlink(missing_ok=True)
                    (p / "work" / "narration.wav").unlink(missing_ok=True)
                    return {"story": story, "shots": len(story["shots"])}
                jid = _start_callable_job("gemini-web", work)
                self._json({"job_id": jid})
                return
            if u.path == "/api/story/save":
                d = self._body_json()
                p = project_path(d.get("project", ""))
                story = d.get("story")
                errors = validate_story(story)
                if errors:
                    self._json({"ok": False, "errors": errors}, 400); return
                project_meta = json.loads((p / "project.json").read_text(encoding="utf-8"))
                topic = str(project_meta.get("topic") or project_meta.get("name") or p.name)
                duplicate_story = find_story_duplicate(story, topic, exclude_project=p.name)
                if duplicate_story:
                    self._json({"ok": False, "duplicate": duplicate_story}, 409); return
                record_story_content(topic, story, p.name)
                (p / "story.json").write_text(json.dumps(story, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                # Story edits can invalidate the audio alignment. Keep original voice files and force re-alignment.
                (p / "work" / "timeline.json").unlink(missing_ok=True)
                (p / "work" / "narration.wav").unlink(missing_ok=True)
                self._json({"ok": True, "shots": len(story["shots"])})
                return
            if u.path == "/api/job/start":
                d = self._body_json()
                jid = run_job(str(d.get("kind")), d.get("project", ""))
                self._json({"job_id": jid})
                return
            if u.path == "/api/audio/upload":
                q = parse_qs(u.query)
                p = project_path(q.get("project", [""])[0])
                filename = Path(unquote(q.get("filename", ["voice.wav"])[0])).name
                ext = Path(filename).suffix.lower()
                if ext not in {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac", ".mp4", ".webm", ".opus"}:
                    raise ValueError("รองรับ WAV, MP3, M4A, OGG, FLAC หรือ AAC")
                n = int(self.headers.get("Content-Length", "0"))
                if n <= 0 or n > MAX_AUDIO:
                    raise ValueError("ขนาดไฟล์เสียงไม่ถูกต้อง (สูงสุด 350 MB ต่อไฟล์)")
                raw = self.rfile.read(n)
                prefix = 1
                while (p / "voice" / f"{prefix:02d}_{filename}").exists(): prefix += 1
                target = p / "voice" / f"{prefix:02d}_{filename}"
                target.write_bytes(raw)
                self._json({"ok": True, "name": target.name, "bytes": n})
                return
            if u.path == "/api/youtube/client-secrets":
                n = int(self.headers.get("Content-Length", "0"))
                if n <= 0 or n > 2 * 1024 * 1024:
                    raise ValueError("ไฟล์ OAuth JSON ไม่ถูกต้อง")
                raw = self.rfile.read(n)
                data = json.loads(raw.decode("utf-8"))
                if "installed" not in data:
                    raise ValueError("ต้องใช้ OAuth Client ID ประเภท Desktop app (JSON มี key installed)")
                target = SETTINGS / "youtube_client_secrets.json"
                target.write_text(json.dumps(data, indent=2), encoding="utf-8")
                os.chmod(target, 0o600)
                self._json({"ok": True})
                return
            if u.path == "/api/youtube/connect":
                self._body_json()
                jid = youtube_connect_job()
                self._json({"job_id": jid})
                return
            if u.path == "/api/youtube/upload":
                d = self._body_json()
                jid = youtube_upload_job(d.get("project", ""), d)
                self._json({"job_id": jid})
                return
            self._json({"error": "ไม่พบ API"}, 404)
        except FileNotFoundError as e:
            self._json({"error": str(e)}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 400)


def main():
    if not (PACK / "SKILL.md").exists():
        print("ไม่พบ Cartoon Story Pack ที่ resources/cartoon-story-pack", file=sys.stderr)
        sys.exit(2)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print("=" * 60)
    print("Money Love Me Studio พร้อมใช้งาน")
    print(f"เปิดในเบราว์เซอร์: http://{HOST}:{PORT}")
    print("เก็บโปรเจกต์ไว้ที่:", PROJECTS)
    print("กด Ctrl+C ในหน้าต่างนี้เพื่อปิดโปรแกรม")
    print("=" * 60, flush=True)
    try:
        threading.Timer(1.0, lambda: webbrowser.open(f"http://{HOST}:{PORT}")).start()
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("กำลังปิด Studio...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
