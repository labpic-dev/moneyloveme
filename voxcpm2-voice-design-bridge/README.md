# VoxCPM2 Voice Design bridge (staging only)

This isolated Cloudflare Worker adapts the public Hugging Face VoxCPM2 Gradio Space to a small authenticated API. It supports Voice Design only.

## Endpoint

- Base: `https://voxcpm2-voice-design-bridge.labpic555.workers.dev`
- MCP: `POST /mcp`, tool `generate_thai_speech`
- OpenAI-style audio: `POST /v1/audio/speech`
- Models: `GET /v1/models`
- Health: `GET /health`

The API key is a Cloudflare Worker secret named `NANOVLLM_API_KEY`. It must be set manually in Cloudflare Dashboard → Workers & Pages → `voxcpm2-voice-design-bridge` → Settings → Variables and Secrets → Add → Secret.

## Safety boundary

This bridge is deliberately isolated and has no R2 binding. It rejects reference-audio, transcript, cloning, and Combined requests. It sends only the supplied text, Voice Design prompt, CFG, timesteps and seed to the public Hugging Face Space. Do not use My Voice or Style Bank with this endpoint.

## Important distinction

This is a Voice Design API adapter backed by a public Hugging Face ZeroGPU Space. It is not a persistent Nano-vLLM server and does not provide unlimited 24/7 GPU capacity. ZeroGPU availability and queueing depend on the upstream Space.
