function pathSegment(name, value) {
  if (typeof value !== "string" || !/^[A-Za-z0-9._-]+$/.test(value) ||
      value === "." || value === "..") {
    throw new Error(`Invalid ${name}`);
  }
  return value;
}

export async function triggerWorkflow(env, fetchImpl = fetch) {
  const owner = pathSegment("GITHUB_OWNER", env.GITHUB_OWNER);
  const repo = pathSegment("GITHUB_REPO", env.GITHUB_REPO);
  const workflow = pathSegment("GITHUB_WORKFLOW", env.GITHUB_WORKFLOW ?? "monitor.yml");
  const ref = env.GITHUB_REF ?? "main";
  const pat = env.GITHUB_PAT;
  if (typeof pat !== "string" || !pat.trim()) throw new Error("Missing GITHUB_PAT");

  const url = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${encodeURIComponent(workflow)}/dispatches`;
  let res;
  try {
    res = await fetchImpl(url, {
      method: "POST",
      redirect: "manual",
      headers: {
        Authorization: `Bearer ${pat}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "x-radar-cron-worker",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ ref }),
      signal: AbortSignal.timeout(15000),
    });
  } catch (err) {
    throw new Error(`GitHub request failed (${err?.name ?? "Error"})`);
  }
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
}

export default {
  async fetch() {
    return new Response("Not Found", { status: 404 });
  },
  async scheduled(controller, env, ctx) {
    ctx.waitUntil(triggerWorkflow(env));
  },
};
