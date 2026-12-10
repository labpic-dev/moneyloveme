"""Conservative, reversible project diagnostics and repairs for Studio."""
from __future__ import annotations
import json
import os
import shutil
import time
from pathlib import Path

def inspect_project(project: Path) -> dict:
    story_path = project / "story.json"
    checks = []
    if not story_path.exists():
        checks.append({"id":"story_missing","status":"warning","detail":"ยังไม่มี story.json"})
        return {"healthy":False,"checks":checks,"repairable":[]}
    try:
        story=json.loads(story_path.read_text(encoding="utf-8"))
    except Exception as exc:
        checks.append({"id":"story_json_invalid","status":"error","detail":str(exc)[:300]})
        return {"healthy":False,"checks":checks,"repairable":[]}
    if not isinstance(story,dict):
        checks.append({"id":"story_root_invalid","status":"error","detail":"Story root ต้องเป็น object"})
        return {"healthy":False,"checks":checks,"repairable":[]}
    shots=story.get("shots")
    if not isinstance(shots,list) or not shots:
        checks.append({"id":"shots_invalid","status":"error","detail":"story.shots ต้องเป็น array ที่ไม่ว่าง"})
        return {"healthy":False,"checks":checks,"repairable":[]}
    pose_hits=[]
    for si,shot in enumerate(shots,1):
        if not isinstance(shot,dict) or not isinstance(shot.get("who"),list):
            continue
        for ai,actor in enumerate(shot["who"]):
            parts=str(actor or "").split(":")
            if len(parts)>=5 and parts[2] in {"type","write"} and parts[4]=="front":
                pose_hits.append({"shot":si,"actor_index":ai})
    checks.append({"id":"story_json","status":"ok","detail":f"อ่านบทได้ · {len(shots)} ฉาก"})
    checks.append({"id":"known_pose_compatibility","status":"warning" if pose_hits else "ok",
                   "detail":f"พบจุดที่ซ่อมได้ {len(pose_hits)} จุด" if pose_hits else "ไม่พบ pose ที่ทราบว่าไม่รองรับ"})
    return {"healthy":not pose_hits,"checks":checks,"repairable":["known_pose_compatibility"] if pose_hits else []}

def repair_project(project: Path) -> dict:
    """Only repairs a documented Story Pack incompatibility; never guesses schema."""
    before=inspect_project(project)
    if any(c["status"]=="error" for c in before["checks"]):
        raise RuntimeError("Self-Healing หยุด: โครงสร้างบทมีข้อผิดพลาดที่ไม่สามารถซ่อมแบบปลอดภัยได้")
    if not (project/"story.json").exists():
        raise RuntimeError("ยังไม่มี story.json จึงไม่มีข้อมูลให้ซ่อม")
    story_path=project/"story.json"
    story=json.loads(story_path.read_text(encoding="utf-8"))
    repairs=[]
    for si,shot in enumerate(story["shots"],1):
        if not isinstance(shot,dict) or not isinstance(shot.get("who"),list):
            continue
        for ai,actor in enumerate(shot["who"]):
            parts=str(actor or "").split(":")
            if len(parts)>=5 and parts[2] in {"type","write"} and parts[4]=="front":
                old=":".join(parts); parts[4]=""; new=":".join(parts)
                shot["who"][ai]=new
                repairs.append({"shot":si,"actor_index":ai,"before":old,"after":new,"rule":"unsupported_front_pose"})
    if repairs:
        stamp=time.strftime("%Y%m%d-%H%M%S")
        backup=project/"work"/f"story-before-self-heal-{stamp}.json"
        backup.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(story_path,backup)
        tmp=story_path.with_suffix(".json.self-heal.tmp")
        tmp.write_text(json.dumps(story,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        os.replace(tmp,story_path)
    after=inspect_project(project)
    report={"version":1,"checked_at":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),
            "repair_count":len(repairs),"repairs":repairs,"before":before,"after":after,
            "backup_created":bool(repairs)}
    report_path=project/"work"/"self-healing-report.json"
    report_path.parent.mkdir(parents=True,exist_ok=True)
    report_path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    if not after["healthy"]:
        raise RuntimeError("Self-Healing ตรวจซ้ำแล้ว ยังพบปัญหาเดิม จึงไม่ดำเนินงานต่อ")
    return report
