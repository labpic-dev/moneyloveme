# คิวผลิตคลิปบน Cloud

วาง Story JSON ที่ผ่านการตรวจสอบแล้วเป็น `queue/daily.json` เพื่อให้ Cloudflare Cron เรียก GitHub Actions มาสร้างเสียงและเรนเดอร์คลิปทุกวันเวลา 18:00 น. (เวลาไทย)

ไฟล์ JSON ต้องเป็น schema เดียวกับ `samples/ผีกะ_story.json` และ Cartoon Story Pack เดิม ห้ามใส่ API key, OAuth token หรือข้อมูลลับลงในไฟล์นี้

หากยังไม่มี `queue/daily.json` ระบบตั้งเวลาจะข้ามรอบนั้น ไม่เรนเดอร์ไฟล์ตัวอย่างซ้ำทุกวัน
