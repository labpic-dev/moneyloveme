type Env = {
  GITHUB_TOKEN: string;
  GITHUB_OWNER: string;
  GITHUB_REPO: string;
  GITHUB_WORKFLOW: string;
  GITHUB_REF: string;
  CONTROL_TOKEN: string;
  AGENT_CONTROL_TOKEN: string;
  ELEVENLABS_API_KEY: string;
};

async function dispatch(env: Env, inputs: Record<string, string> = {}) {
  if (!env.GITHUB_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO || !env.GITHUB_WORKFLOW) {
    throw new Error("GitHub Actions ยังตั้งค่า Secrets/Variables ไม่ครบ");
  }
  if (inputs.mode === "daily") {
    const queueUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/contents/queue/daily.json?ref=${encodeURIComponent(env.GITHUB_REF || "main")}`;
    const queueCheck = await fetch(queueUrl, { headers: { "Authorization": `Bearer ${env.GITHUB_TOKEN}`, "Accept": "application/vnd.github+json", "User-Agent": "Money-Love-Me-Studio" } });
    if (queueCheck.status === 404) return { dispatched: false, skipped: true, reason: "ยังไม่มี queue/daily.json ใน repository จึงข้ามรอบนี้" };
    if (!queueCheck.ok) throw new Error(`ตรวจ daily queue ไม่สำเร็จ (${queueCheck.status})`);
  }
  const workflow = inputs.mode === "edit" ? "video-edit.yml" : env.GITHUB_WORKFLOW;
  const url = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/actions/workflows/${workflow}/dispatches`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Authorization": `Bearer ${env.GITHUB_TOKEN}`,
      "Accept": "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "Content-Type": "application/json",
      "User-Agent": "Money-Love-Me-Studio"
    },
    body: JSON.stringify({
      ref: env.GITHUB_REF || "main",
      inputs: inputs.mode === "daily"
        ? { story_file: "queue/daily.json" }
        : inputs.mode === "edit"
          ? { source_key: inputs.source_key || "", edit_id: inputs.edit_id || "", instruction: inputs.instruction || "ตัดช่วงเงียบยาว โดยรักษาเสียงต้นฉบับ" }
          : (inputs.story_file ? { story_file: inputs.story_file } : {})
    })
  });
  if (response.status !== 204) {
    const detail = await response.text();
    throw new Error(`GitHub workflow dispatch failed (${response.status}): ${detail.slice(0, 500)}`);
  }
  return { dispatched: true, workflow, ref: env.GITHUB_REF || "main" };
}

export default {
  async fetch(request: Request, env: Env) {
    const url = new URL(request.url);
    if (url.pathname === "/health") {
      return Response.json({ ok: true, service: "Money Love Me Studio Cloud Scheduler", renderer: "GitHub Actions" });
    }
    if (url.pathname === "/voice/elevenlabs/voices" && request.method === "GET") {
      if (!env.AGENT_CONTROL_TOKEN || request.headers.get("Authorization") !== `Bearer ${env.AGENT_CONTROL_TOKEN}`) {
        return Response.json({ error: "unauthorized" }, { status: 401 });
      }
      if (!env.ELEVENLABS_API_KEY) return Response.json({ error: "ELEVENLABS_API_KEY is not configured" }, { status: 503 });
      const voicesUrl = new URL("https://api.elevenlabs.io/v2/voices");
      const pageToken = new URL(request.url).searchParams.get("page_token");
      if (pageToken) voicesUrl.searchParams.set("next_page_token", pageToken);
      const upstream = await fetch(voicesUrl.toString(), {
        headers: { "xi-api-key": env.ELEVENLABS_API_KEY }
      });
      const data = await upstream.json().catch(() => ({}));
      if (!upstream.ok) {
        return Response.json({
          error: data.detail?.message || data.detail || data.message || "ElevenLabs voices request failed",
          upstream_status: upstream.status
        }, { status: upstream.status });
      }
      return Response.json({
        voices: data.voices || [],
        has_more: !!data.has_more,
        next_page_token: data.next_page_token || null
      });
    }
    if (url.pathname === "/voice/elevenlabs/tts" && request.method === "POST") {
      if (!env.AGENT_CONTROL_TOKEN || request.headers.get("Authorization") !== `Bearer ${env.AGENT_CONTROL_TOKEN}`) {
        return Response.json({ error: "unauthorized" }, { status: 401 });
      }
      if (!env.ELEVENLABS_API_KEY) return Response.json({ error: "ELEVENLABS_API_KEY is not configured" }, { status: 503 });
      const body = await request.json().catch(() => ({})) as Record<string, unknown>;
      const voiceId = String(body.voice_id || "").trim();
      const text = String(body.text || "").trim();
      if (!voiceId || !text || text.length > 5000) {
        return Response.json({ error: "voice_id and text (1–5000 characters) are required" }, { status: 400 });
      }
      const modelId = String(body.model_id || "eleven_multilingual_v2");
      const outputFormat = String(body.output_format || "mp3_44100_128");
      const upstream = await fetch(
        "https://api.elevenlabs.io/v1/text-to-speech/" + encodeURIComponent(voiceId) + "?output_format=" + encodeURIComponent(outputFormat),
        {
          method: "POST",
          headers: {
            "xi-api-key": env.ELEVENLABS_API_KEY,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg"
          },
          body: JSON.stringify({
            text,
            model_id: modelId,
            voice_settings: { stability: 0.45, similarity_boost: 0.8, style: 0.25, use_speaker_boost: true }
          })
        }
      );
      if (!upstream.ok) {
        const detail = (await upstream.text()).slice(0, 500);
        return Response.json({ error: "ElevenLabs TTS HTTP " + upstream.status, detail }, { status: upstream.status });
      }
      return new Response(await upstream.arrayBuffer(), {
        headers: {
          "Content-Type": upstream.headers.get("content-type") || (outputFormat.startsWith("pcm_") ? "audio/pcm" : "audio/mpeg"),
          "Cache-Control": "no-store"
        }
      });
    }
    if (url.pathname === "/run" && request.method === "POST") {
      if (!env.CONTROL_TOKEN || request.headers.get("Authorization") !== `Bearer ${env.CONTROL_TOKEN}`) {
        return Response.json({ error: "unauthorized" }, { status: 401 });
      }
      try {
        const body = await request.json().catch(() => ({})) as Record<string, string>;
        const result = await dispatch(env, body);
        return Response.json({ ok: true, ...result }, { status: 202 });
      } catch (error) {
        return Response.json({ ok: false, error: error instanceof Error ? error.message : "dispatch_failed" }, { status: 502 });
      }
    }
    return new Response("Not found", { status: 404 });
  },
  async scheduled(_controller: ScheduledController, env: Env, ctx: ExecutionContext) {
    ctx.waitUntil(dispatch(env, { mode: "daily" }).catch((error) => {
      console.error("Daily render dispatch failed", error);
    }));
  }
};
