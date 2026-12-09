type Env = {
  GITHUB_TOKEN: string;
  GITHUB_OWNER: string;
  GITHUB_REPO: string;
  GITHUB_WORKFLOW: string;
  GITHUB_REF: string;
  CONTROL_TOKEN: string;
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
