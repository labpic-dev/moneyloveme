# Money Love Me Studio Preview 1.5 — Cloud Migration Audit

ตรวจ source Preview 1.5 และ Cartoon Story Pack เดิม พร้อมสร้าง Cloud Preview overlay

## สิ่งที่แก้ใน Cloud Preview
- เปลี่ยน `studio/voice_studio.py` จาก VoiceStudio Local API เป็น Google Cloud Text-to-Speech โดยใช้ `th-TH-Standard-A` เป็นค่าเริ่มต้น
- คง output contract เดิม: `work/narration.wav` และ `work/timeline.json` เพื่อให้ Cartoon Story Pack เดิมรับช่วงต่อได้
- คงการ cache เสียงรายประโยคตามข้อความและรุ่นเสียง
- ปรับ UI ให้แสดง Google Cloud TTS และไม่บังคับอัปโหลดเสียงอ้างอิง/สร้าง Voice Profile
- เปลี่ยน Cloudflare Worker เป็น daily scheduler (18:00 น. ไทย) สำหรับ dispatch GitHub Actions; ไม่มีการเรียกกลับไปยัง Mac
- เพิ่ม GitHub Actions workflow สำหรับติดตั้ง FFmpeg/Chromium/Playwright, สร้างเสียง และเรนเดอร์ด้วย Cartoon Story Pack เดิม
- เพิ่ม optional upload ไป R2 เมื่อกำหนด R2 credentials/variables
- ตัด dependency `agents` และ `@google/generative-ai` ออกจาก Worker

## สถานะ Cloudflare ที่ตรวจล่าสุด
- Account: `Labpic555@gmail.com's Account`
- Workers scripts: ยังไม่มี
- R2: ยังไม่ได้ enable; API ส่ง 403 / error 10042 ให้เปิดจาก Dashboard ก่อน
- ยังไม่มีการ Deploy Worker ในการแก้รอบนี้

## ข้อจำกัดที่ยังเหลือ
- GitHub repository และ token ยังไม่ได้เชื่อม จึงยัง Deploy Worker ให้ dispatch workflow จริงไม่ได้
- Workflow รับ Story JSON ที่เตรียมไว้ใน `queue/daily.json`; ยังไม่ได้ย้าย Gemini Web persistent browser login/session ไป unattended cloud เพราะ Preview 1.5 ใช้ session ที่ผูกกับ Mac และห้ามเปลี่ยนไปใช้ Gemini API โดยพลการ
- YouTube OAuth token ยังอยู่ในเครื่องเดิม; ยังไม่ได้ย้ายเป็น unattended refresh-token secret หรือเปิด Auto Publish
- R2 upload จะทำงานเมื่อผู้ใช้เปิด R2 และตั้ง GitHub secrets/variables ตาม `CLOUD_SETUP_TH.md`
- GitHub Actions free minutes และ Google Cloud billing/quota ขึ้นกับบัญชีจริง ต้องตรวจ usage ก่อนผลิตจำนวนมาก

## ผลการตรวจโค้ด
- Python modules: `py_compile` ผ่าน
- Google TTS adapter: mock API integration ผ่าน; สร้าง `narration.wav` และ `timeline.json` ได้
- ZIP: ตรวจ archive integrity ผ่าน
- Cartoon Story Pack render: ทดสอบใน runtime นี้แล้ว browser navigation ถูก environment policy block (`ERR_BLOCKED_BY_ADMINISTRATOR`); จึงยังไม่ยืนยันผล MP4 จาก runner นี้ ต้องทดสอบบน GitHub-hosted runner ก่อนเปิดใช้งานจริง
- TypeScript syntax: parse ผ่าน; full typecheck ยังไม่ได้เพราะติดตั้ง dependencies จาก npm timeout
