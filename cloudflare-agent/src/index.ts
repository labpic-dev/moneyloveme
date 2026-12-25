type Env = {
  GITHUB_TOKEN: string;
  GITHUB_OWNER: string;
  GITHUB_REPO: string;
  GITHUB_WORKFLOW: string;
  GITHUB_REF: string;
  CONTROL_TOKEN: string;
  AGENT_CONTROL_TOKEN: string;
  ELEVENLABS_API_KEY: string;
  STUDIO_AGENT_TOKEN?: string;
};

async function dispatch(env: Env, inputs: Record<string, any> = {}) {
  if (!env.GITHUB_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO || !env.GITHUB_WORKFLOW) {
    throw new Error("GitHub Actions ยังตั้งค่า Secrets/Variables ไม่ครบ");
  }
  const started = new Date().toISOString();
  if (inputs.mode === "daily") {
    const queueUrl = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/contents/queue/daily.json?ref=${encodeURIComponent(env.GITHUB_REF || "main")}`;
    const queueCheck = await fetch(queueUrl, { headers: { "Authorization": `Bearer ${env.GITHUB_TOKEN}`, "Accept": "application/vnd.github+json", "User-Agent": "Money-Love-Me-Studio" } });
    if (queueCheck.status === 404) return { dispatched: false, skipped: true, reason: "ยังไม่มี queue/daily.json ใน repository จึงข้ามรอบนี้" };
    if (!queueCheck.ok) throw new Error(`ตรวจ daily queue ไม่สำเร็จ (${queueCheck.status})`);
  }
  const workflow = inputs.workflow ? String(inputs.workflow) : (inputs.mode === "edit" ? "video-edit.yml" : env.GITHUB_WORKFLOW);
  const ref = inputs.ref ? String(inputs.ref) : (env.GITHUB_REF || "main");
  const workflowInputs: Record<string, string> = {};
  if (inputs.mode === "daily") {
    workflowInputs.story_file = "queue/daily.json";
  } else if (inputs.mode === "edit") {
    for (const key of ["source_key", "project_id", "edit_id", "instruction", "tts_job_id", "tts_token"]) {
      if (inputs[key]) workflowInputs[key] = String(inputs[key]);
    }
    if (inputs.plan_json) workflowInputs.plan_json = typeof inputs.plan_json === "string" ? inputs.plan_json : JSON.stringify(inputs.plan_json);
  } else {
    if (inputs.story_file) workflowInputs.story_file = String(inputs.story_file);
    for (const key of ["project_id", "tts_job_id", "tts_token", "variant", "style", "category", "queries", "publish", "topic_url", "topic_text"]) {
      if (inputs[key] !== undefined && inputs[key] !== null && inputs[key] !== "") workflowInputs[key] = String(inputs[key]);
    }
    if (inputs.story_json) workflowInputs.story_json = JSON.stringify(inputs.story_json);
    if (inputs.script_json) workflowInputs.script_json = JSON.stringify(inputs.script_json);
  }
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
    body: JSON.stringify({ ref, inputs: workflowInputs })
  });
  if (response.status !== 204) {
    const detail = await response.text();
    throw new Error(`GitHub workflow dispatch failed (${response.status}): ${detail.slice(0, 500)}`);
  }
  let run_id: number | null = null;
  for (let i = 0; i < 8 && !run_id; i++) {
    await new Promise((resolve) => setTimeout(resolve, 1200));
    const q = await fetch(`https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/actions/workflows/${workflow}/runs?event=workflow_dispatch&per_page=5`, {
      headers: { "Authorization": `Bearer ${env.GITHUB_TOKEN}`, "Accept": "application/vnd.github+json", "User-Agent": "Money-Love-Me-Studio" }
    });
    if (q.ok) {
      const d = await q.json();
      const found = (d.workflow_runs || []).find((x: any) => x.created_at >= started);
      if (found) run_id = found.id;
    }
  }
  return { dispatched: true, workflow, ref, run_id };
}

export default {
  async fetch(request: Request, env: Env) {
    const url = new URL(request.url);
    if (url.pathname === "/health") {
      return Response.json({ ok: true, service: "Money Love Me Studio Cloud Scheduler", renderer: "GitHub Actions" });
    }
    const studioToken = env.STUDIO_AGENT_TOKEN || env.CONTROL_TOKEN;
    if (url.pathname === "/status" && request.method === "GET") {
      if (!studioToken || request.headers.get("Authorization") !== `Bearer ${studioToken}`) {
        return Response.json({ error: "unauthorized" }, { status: 401 });
      }
      const id = url.searchParams.get("run_id");
      let x: any;
      if (id) {
        const r = await fetch(`https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/actions/runs/${id}`, {
          headers: { "Authorization": `Bearer ${env.GITHUB_TOKEN}`, "Accept": "application/vnd.github+json", "User-Agent": "Money-Love-Me-Studio" }
        });
        if (!r.ok) return Response.json({ error: "github_status_failed", status: r.status }, { status: 502 });
        x = await r.json();
      } else {
        const since = Number(url.searchParams.get("since") || 0);
        const wf = url.searchParams.get("workflow") || env.GITHUB_WORKFLOW;
        const r = await fetch(`https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/actions/workflows/${wf}/runs?event=workflow_dispatch&per_page=10`, {
          headers: { "Authorization": `Bearer ${env.GITHUB_TOKEN}`, "Accept": "application/vnd.github+json", "User-Agent": "Money-Love-Me-Studio" }
        });
        if (!r.ok) return Response.json({ error: "github_status_failed", status: r.status }, { status: 502 });
        const d = await r.json();
        x = (d.workflow_runs || []).find((v: any) => Date.parse(v.created_at) >= since);
      }
      return Response.json({ ok: true, run: x ? { id: x.id, status: x.status, conclusion: x.conclusion, url: x.html_url, created_at: x.created_at } : null });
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
      if (!studioToken || request.headers.get("Authorization") !== `Bearer ${studioToken}`) {
        return Response.json({ error: "unauthorized" }, { status: 401 });
      }
      try {
        const body = await request.json().catch(() => ({})) as Record<string, any>;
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
