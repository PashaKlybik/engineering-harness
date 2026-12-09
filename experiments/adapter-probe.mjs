import { Codex } from "@openai/codex-sdk";
import { query } from "@anthropic-ai/claude-agent-sdk";
const cwd = process.argv[2];
const text = "Synthetic connectivity probe. Do not call tools. Return DEMO_CONNECTION_05.";
const classify = error => {
  const match = String(error).match(/read-only file system|permission denied|failed to initialize|not logged in|please run \/login|403|401|exited with code \d+/gi);
  return match?.join(", ") ?? "unclassified error";
};
await Promise.allSettled([
  (async () => {
    try {
      const thread = new Codex({codexPathOverride: "/opt/codex/bin/codex"}).startThread({
        workingDirectory: cwd, skipGitRepoCheck: true, sandboxMode: "read-only", approvalPolicy: "never"
      });
      const result = await thread.run(text, {signal: AbortSignal.timeout(25000)});
      console.log("Codex SDK marker", result.finalResponse.includes("DEMO_CONNECTION_05"));
    } catch (error) { console.log("Codex SDK error", classify(error)); }
  })(),
  (async () => {
    try {
      const abortController = new AbortController();
      const timer = setTimeout(() => abortController.abort(), 25000);
      try {
        for await (const event of query({prompt: text, options: {cwd, tools: [], permissionMode: "dontAsk",
            persistSession: false, settingSources: [], maxTurns: 1, abortController}})) {
          if (event.type === "result") console.log("Claude SDK result", event.subtype,
            String(event.result).includes("DEMO_CONNECTION_05"), classify(event.result ?? event.errors));
        }
      } finally { clearTimeout(timer); }
    } catch (error) { console.log("Claude SDK error", classify(error)); }
  })()
]);
