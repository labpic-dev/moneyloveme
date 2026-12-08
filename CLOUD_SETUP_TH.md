# Money Love Me Studio 1.5 · Cloud Setup (ต่อจาก Worker ที่ Deploy แล้ว)

## สถานะโครงสร้างที่มีอยู่
- R2 bucket: `moneyloveme999` (private, Asia Pacific)
- Worker: `money-love-me-storage`
- R2 binding: `MEDIA` → `moneyloveme999`
- Worker secret: `UPLOAD_TOKEN` (ตั้งแล้ว)
- Worker endpoint: `https://money-love-me-storage.labpic555.workers.dev`

Worker มี `/health`, `PUT /upload?key=...` และ `GET /object?key=...` โดย endpoint upload/object ต้องใช้ `Authorization: Bearer <token>`; ไม่เปิด public bucket

## สิ่งที่ต้องทำใน GitHub (จำเป็นต้องมี repository)
1. สร้าง **Private repository** ใหม่ชื่อ `money-love-me-studio` หรือใช้ repo เดิม
2. อัปโหลดไฟล์ทั้งหมดภายในโฟลเดอร์ `Money_Love_Me_Studio_1.5` ขึ้น root ของ repo (รวม `.github`)
3. ที่ Settings → Secrets and variables → Actions → New repository secret เพิ่ม:
   - `GOOGLE_CLOUD_TTS_API_KEY`: Google Cloud API key ที่จำกัด API ให้เหลือ Cloud Text-to-Speech
   - `R2_WORKER_UPLOAD_TOKEN`: ค่าเดียวกับ Worker secret `UPLOAD_TOKEN` (หากไม่มีสำเนา ให้ rotate secret ใน Cloudflare แล้วนำค่าใหม่มาตั้งทั้ง Worker และ GitHub)
4. ที่ Variables เพิ่ม `R2_WORKER_URL` = `https://money-love-me-storage.labpic555.workers.dev`
5. เปิด Actions และกด workflow `Money Love Me Studio Cloud Render` → Run workflow เพื่อทดสอบ

## ตั้งค่าเสียง
- ค่าเริ่มต้น: `th-TH-Standard-A`
- เปลี่ยนได้ด้วย repository variable `GOOGLE_CLOUD_TTS_VOICE`
- API ต้องเปิด Cloud Text-to-Speech และ Billing; ตั้ง Budget Alert ด้วย
- ไม่ส่ง API key เข้า source code

## ตั้งเวลา
GitHub Actions schedule ใน workflow ตั้งไว้ทุกวัน 18:00 น. เวลาไทย (11:00 UTC) โดยต้องมี `queue/daily.json` อยู่ใน repo
หมายเหตุ: GitHub schedule อาจเริ่มช้ากว่าเวลาที่ตั้งไว้ และ scheduled workflow ทำงานจาก default branch

## ข้อจำกัดที่ยังเหลือ
- Workflow รับ Story JSON ที่มีอยู่แล้ว ไม่ได้สร้างเรื่องใหม่จาก Gemini Web อัตโนมัติ เพราะ Gemini Web session ไม่สามารถย้ายจาก Mac โดยเดา/คัดลอก cookie ได้
- ยังไม่เปิด YouTube auto-publish; ต้องตั้ง YouTube OAuth refresh token อย่างปลอดภัยและทดสอบเป็น Private ก่อน
- R2 Worker upload endpoint จำกัดไฟล์ต่อคำขอตามข้อจำกัด request body ของ Worker; สำหรับ MP4 ใหญ่ควรเปลี่ยนเป็น multipart S3 API หรือ presigned multipart upload
- การสร้าง R2 Worker upload token ใหม่ต้องทำทั้ง Cloudflare Worker secret และ GitHub repository secret ให้ตรงกัน
