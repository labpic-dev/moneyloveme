# Nano-vLLM + GitHub Actions: ข้อจำกัดและวิธีตรวจ Backend

เอกสารนี้ใช้กับ Branch ทดสอบ `feat/voxcpm2-zerogpu-myvoice-test-20261223` เท่านั้น

## สิ่งที่ GitHub Actions ทำได้

Workflow `.github/workflows/nanovllm-backend-check.yml` ตรวจว่า GitHub Actions ติดต่อ Backend ที่กำหนดได้หรือไม่ โดยใช้ HTTP GET แบบ read-only กับเส้นทางทั่วไป เช่น `/health`, `/info`, `/v1/models` และ `/openapi.json`

Workflow นี้ **ไม่ได้ติดตั้งหรือโฮสต์ Nano-vLLM** และไม่ได้สร้างเสียง

## ทำไมจึงใช้ GitHub Actions เป็นเซิร์ฟเวอร์ 24/7 ไม่ได้

- GitHub-hosted job มีเวลาทำงานสูงสุด 6 ชั่วโมง จากนั้น Runner จะถูกยุติ
- Runner มาตรฐานเป็น VM ชั่วคราวและไม่มี NVIDIA GPU
- Nano-vLLM-VoxCPM สำหรับ VoxCPM2 ต้องใช้ Linux + NVIDIA GPU + CUDA และไม่รองรับ CPU-only

แหล่งอ้างอิง:
- https://docs.github.com/en/actions/reference/limits
- https://docs.github.com/en/actions/how-tos/write-workflows/choose-where-workflows-run/choose-the-runner-for-a-job
- https://voxcpm.readthedocs.io/en/latest/deployment/nanovllm_voxcpm.html

## ตั้งค่า Secrets

ใน GitHub Repository ไปที่ **Settings → Secrets and variables → Actions → New repository secret** แล้วเพิ่ม:

- `NANOVLLM_API_BASE`: HTTPS URL ของ API Backend จริง (ไม่ใช่ URL หน้าเว็บ)
- `NANOVLLM_API_KEY`: API key ที่ Backend ออกให้

อย่าใส่ค่าเหล่านี้ใน source code, commit, issue หรือแชต Workflow จะไม่พิมพ์ค่า Secret ลง log

หลังตั้งค่าแล้ว ให้เปิด GitHub Actions และ rerun job ที่ชื่อ **Verify external Nano-vLLM endpoint** เพื่อทดสอบการเชื่อมต่อ

## ข้อจำกัดความเป็นส่วนตัว

ห้ามส่ง My Voice reference audio, transcript หรือ Style Bank ไปยัง Public Space/Backend ที่ไม่ได้รับอนุญาต การตรวจนี้ส่งเพียง HTTP GET และ Bearer authentication ไปยัง URL ที่กำหนด ไม่อัปโหลดไฟล์เสียง
