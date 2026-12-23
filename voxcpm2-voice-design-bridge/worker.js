const UPSTREAM = "https://sergoooy-voxcpm2-demo.hf.space";
const MAX_TEXT = 1200;
const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Authorization, Content-Type, Accept",
};

function json(data, status = 200, extra = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { ...CORS, "Content-Type": "application/json; charset=utf-8", ...extra },
  });
}

function authorized(request, env) {
  const supplied = (request.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "").trim();
  const expected = String(env.NANOVLLM_API_KEY || "");
  if (!supplied || !expected || supplied.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < expected.length; i++) diff |= supplied.charCodeAt(i) ^ expected.charCodeAt(i);
  return diff === 0;
}

function bytesToBase64(bytes) {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

function readCompletedSSE(stream) {
  let currentEvent = "";
  let dataLines = [];
  for (const line of stream.split(/\r?\n/)) {
    if (line.startsWith("event:")) currentEvent = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    else if (line === "") {
      if (currentEvent === "complete" && dataLines.length) return JSON.parse(dataLines.join("\n"));
      if (currentEvent === "error") throw new Error(dataLines.join("\n") || "Hugging Face generation failed");
      currentEvent = "";
      dataLines = [];
    }
  }
  if (currentEvent === "complete" && dataLines.length) return JSON.parse(dataLines.join("\n"));
  throw new Error("Hugging Face did not return a completed audio result");
}

function validateDesignOnly(args) {
  const mode = String(args.clone_mode || args.mode || "design").toLowerCase();
  const hasReference = !!(
    args.reference_audio_base64 || args.reference_audio || args.ref_audio_path ||
    args.reference_transcript || args.ref_text || args.accent_prompt_audio_base64
  );
  if (mode !== "design" && mode !== "voice design") {
    throw new Error("This endpoint is Voice Design only. Voice cloning and Combined mode are disabled.");
  }
  if (hasReference) {
    throw new Error("Reference audio/transcript is disabled on this public staging endpoint.");
  }
}

async function synthesize(args) {
  validateDesignOnly(args);
  const text = String(args.text || args.input || "").trim();
  const prompt = String(args.voice_instruction || args.voice_design_prompt || args.voice || "").trim();
  if (!text) throw new Error("text/input is required");
  if ([...text].length > MAX_TEXT) throw new Error("Text exceeds 1200 characters");
  if ([...prompt].length > 800) throw new Error("Voice Design prompt exceeds 800 characters");

  const cfg = Number(args.cfg_value ?? args.cfg_scale ?? 2.0);
  const steps = Number(args.inference_timesteps ?? args.inference_steps ?? args.steps ?? 10);
  const seed = args.seed === undefined || args.seed === null || args.seed === "" ? -1 : Number(args.seed);
  if (!Number.isFinite(cfg) || cfg < 1 || cfg > 3) throw new Error("cfg_value must be between 1 and 3");
  if (!Number.isInteger(steps) || steps < 1 || steps > 50) throw new Error("inference_timesteps must be an integer from 1 to 50");
  if (!Number.isInteger(seed) || seed < -1 || seed > 4294967295) throw new Error("seed must be -1 or an unsigned 32-bit integer");

  // The only upstream mode used here is Voice Design. No reference audio, transcript,
  // R2 object or My Voice data is read or transmitted.
  const requestBody = {
    data: [text, "Voice Design", prompt, "Auto", "Auto", null, "", cfg, steps, seed]
  };
  const submit = await fetch(UPSTREAM + "/gradio_api/call/generate", {
    method: "POST",
    headers: { "Content-Type": "application/json", "Accept": "application/json" },
    body: JSON.stringify(requestBody),
  });
  if (!submit.ok) throw new Error("Hugging Face submit failed (HTTP " + submit.status + ")");
  const started = await submit.json();
  if (!started.event_id) throw new Error("Hugging Face response did not include an event ID");

  const result = await fetch(UPSTREAM + "/gradio_api/call/generate/" + encodeURIComponent(started.event_id), {
    headers: { "Accept": "text/event-stream" },
  });
  if (!result.ok) throw new Error("Hugging Face result request failed (HTTP " + result.status + ")");
  const payload = readCompletedSSE(await result.text());
  if (!Array.isArray(payload) || !payload[0]) throw new Error("Invalid audio payload from Hugging Face");

  const file = payload[0];
  let audioUrl = file.url || "";
  if (!audioUrl && file.path) audioUrl = UPSTREAM + "/gradio_api/file=" + file.path;
  if (!audioUrl) throw new Error("Hugging Face returned no audio file URL");

  const parsed = new URL(audioUrl);
  if (parsed.protocol !== "https:" ||
      !(parsed.hostname === "sergoooy-voxcpm2-demo.hf.space" ||
        parsed.hostname.endsWith(".hf.co") ||
        parsed.hostname.endsWith(".huggingface.co") ||
        parsed.hostname.endsWith(".huggingfaceusercontent.com"))) {
    throw new Error("Unexpected audio file host returned by Hugging Face");
  }
  const audioResponse = await fetch(parsed.toString());
  if (!audioResponse.ok) throw new Error("Could not download generated audio (HTTP " + audioResponse.status + ")");
  const audio = new Uint8Array(await audioResponse.arrayBuffer());
  if (!audio.length) throw new Error("Hugging Face returned an empty audio file");

  const actualSeed = String(payload[1] || (seed < 0 ? "Seed: random" : "Seed: " + seed));
  return { audio, actualSeed };
}

function rpcResult(id, data) {
  return json({ jsonrpc: "2.0", id, result: data });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });

    if (request.method === "GET" && url.pathname === "/health") {
      return json({ status: "ok", provider: "Hugging Face ZeroGPU", model: "VoxCPM2", mode: "Voice Design only" });
    }
    if (request.method === "GET" && url.pathname === "/v1/models") {
      if (!authorized(request, env)) return json({ error: { message: "Unauthorized" } }, 401);
      return json({ object: "list", data: [{ id: "voxcpm2-voice-design", object: "model", owned_by: "openbmb" }] });
    }

    if (request.method !== "POST" ||
        !(url.pathname === "/mcp" || url.pathname === "/v1/audio/speech" || url.pathname === "/generate")) {
      return json({ error: { message: "Not found" } }, 404);
    }
    if (!authorized(request, env)) return json({ error: { message: "Unauthorized" } }, 401);

    let body;
    try { body = await request.json(); }
    catch { return json({ error: { message: "Invalid JSON body" } }, 400); }

    let args = body;
    let requestId = body.id ?? null;
    let isMcp = false;
    if (url.pathname === "/mcp") {
      isMcp = true;
      if (body.method !== "tools/call" || body.params?.name !== "generate_thai_speech") {
        return json({ jsonrpc: "2.0", id: requestId, error: { code: -32601, message: "Supported method: tools/call generate_thai_speech" } }, 400);
      }
      args = body.params.arguments || {};
    } else if (url.pathname === "/v1/audio/speech") {
      args = {
        text: body.input,
        voice_instruction: body.voice || body.instructions || "",
        clone_mode: "design",
        cfg_value: body.cfg_value ?? 2.0,
        inference_timesteps: body.inference_timesteps ?? body.steps ?? 10,
        seed: body.seed,
      };
    }

    try {
      const output = await synthesize(args);
      const mimeType = "audio/wav";
      const b64 = bytesToBase64(output.audio);
      if (isMcp) {
        return rpcResult(requestId, {
          content: [
            { type: "audio", data: b64, mimeType },
            { type: "text", text: output.actualSeed }
          ],
          isError: false
        });
      }
      if (url.pathname === "/v1/audio/speech") {
        return new Response(output.audio, {
          status: 200,
          headers: { ...CORS, "Content-Type": mimeType, "X-Actual-Seed": output.actualSeed, "X-Model-Provider": "Hugging Face ZeroGPU" },
        });
      }
      return json({ audio_base64: b64, mime_type: mimeType, seed: output.actualSeed });
    } catch (error) {
      const message = String(error?.message || error).slice(0, 500);
      if (isMcp) return json({ jsonrpc: "2.0", id: requestId, error: { code: -32000, message } }, 502);
      return json({ error: { message } }, 502);
    }
  },
};