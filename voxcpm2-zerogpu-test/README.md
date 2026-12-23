---
title: VoxCPM2 ZeroGPU MyVoice Test
emoji: 🎙️
colorFrom: blue
colorTo: purple
sdk: gradio
sdk_version: 6.0.0
app_file: app.py
python_version: "3.10"
hardware: zero-a10g
short_description: VoxCPM2 with seed and inference steps
startup_duration_timeout: 1h
models:
  - openbmb/VoxCPM2
---

# VoxCPM2 ZeroGPU backend — isolated test

This Space runs the upstream local VoxCPM2 demo on ZeroGPU. Generation is accepted only from the paired Cloudflare Worker using a short-lived Ed25519-signed request.

The reference audio and transcript remain in the existing R2 bucket. They are uploaded transiently by the Worker for inference; this Space does not store or replace the My Voice source files.
