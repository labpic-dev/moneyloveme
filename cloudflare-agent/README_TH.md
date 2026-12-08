# Cloud Scheduler · Money Love Me Studio

Worker นี้ทำหน้าที่ตั้งเวลา (ทุกวัน 18:00 น. เวลาไทย) และสั่ง GitHub Actions ให้เริ่มงานเรนเดอร์เท่านั้น ไม่ได้เรนเดอร์ MP4 บน Workers

## Secrets ที่ต้องตั้งใน Worker
- `GITHUB_TOKEN`: GitHub fine-grained token ที่มี Actions: Read and write และ Contents: Read-only
- `GITHUB_OWNER`: เจ้าของ repository
- `GITHUB_REPO`: ชื่อ repository
- `CONTROL_TOKEN`: token สุ่มยาวสำหรับเรียก `POST /run`

## Variables
- `GITHUB_WORKFLOW=cloud-render.yml`
- `GITHUB_REF=main`

## เวลา
Cron `0 11 * * *` คือ 18:00 น. ประเทศไทย (UTC+7)

## Deploy
1. `npm install`
2. `npx wrangler secret put GITHUB_TOKEN`
3. `npx wrangler secret put GITHUB_OWNER`
4. `npx wrangler secret put GITHUB_REPO`
5. `npx wrangler secret put CONTROL_TOKEN`
6. `npm run typecheck`
7. `npm run deploy`

Worker จะไม่เรียกกลับไปยัง Mac และไม่ต้องใช้ Gemini API key หรือ Local Studio URL
