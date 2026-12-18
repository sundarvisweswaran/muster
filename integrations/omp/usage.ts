// Records what a Muster agent's omp session has used, for `muster ls` and Herder's reports: after every turn it
// rewrites <dir>/.muster-usage/<role>-<session>.json with the session's totals so far. <dir> is the spec dir or
// PR notes dir named in the agent's first task, so a herd's cost includes the PR rounds its agents handle later.
import { mkdirSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { dirOf } from "./title.ts";

export default function (pi: ExtensionAPI) {
	const role = process.env.MUSTER_ROLE;
	if (!role) return;
	let dir: string | undefined;
	pi.on("before_agent_start", event => {
		dir ??= dirOf(event.prompt);
	});
	pi.on("agent_end", (_event, ctx) => {
		if (!dir) return;
		const used = ctx.sessionManager.getUsageStatistics();
		const out = join(dir, ".muster-usage");
		mkdirSync(out, { recursive: true });
		const file = join(out, `${role.toLowerCase()}-${ctx.sessionManager.getSessionId()}.json`);
		writeFileSync(`${file}.tmp`, JSON.stringify({ role, cost: used.cost, tokens: used.totalTokens }));
		renameSync(`${file}.tmp`, file); // Herder may read at any moment
	});
}
