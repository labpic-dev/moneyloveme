---
title: VoxCPM2 Backend (Moneyloveme)
emoji: 🔊
colorFrom: blue
colorTo: purple
sdk: gradio
sdk_version: 5.0.0
app_file: app.py
pinned: false
license: apache-2.0
short_description: Own VoxCPM2 generation backend for the voxcpm-chat-tts Worker
---

Drop-in backend for the `voxcpm-chat-tts` Cloudflare Worker. Exposes the same
Gradio `generate` endpoint (8 positional inputs) as the official OpenBMB demo,
but runs `openbmb/VoxCPM2` in-process on this Space (ZeroGPU when available,
CPU fallback otherwise). Inference steps fixed at 10.
