// `/herd [spec dir]`: hand the current work to Muster instead of building it here.
// In plan mode, use it in place of approving the plan: it leaves plan mode without running the plan, and
// tells this agent to turn the plan into the spec's draft PLAN.md and run `muster herd`. Plotter reviews the
// draft, Tinker builds it and Nitpick verifies it in a dedicated Herdr space or Rex tab.
import { mkdtempSync, readFileSync, readdirSync, rmSync, unlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { clearInterval, setInterval } from "node:timers";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";

// sessionModes.getState() looks like { plan: { status: "active" | "paused" | "inactive", planFilePath?: "local://PLAN.md" }, ... }
function planOf(state: unknown): { status?: string; file?: string } {
	if (!state || typeof state !== "object" || !("plan" in state)) return {};
	const plan = state.plan;
	if (!plan || typeof plan !== "object") return {};
	const status = "status" in plan && typeof plan.status === "string" ? plan.status : undefined;
	const file = "planFilePath" in plan && typeof plan.planFilePath === "string" && plan.planFilePath ? plan.planFilePath : undefined;
	return { status, file };
}

// Dispatch follow-up turns without typing into a human's terminal input.
export function relayInbox(pi: ExtensionAPI, inbox: string, prefix = "") {
	const timer = setInterval(() => {
		for (const name of readdirSync(inbox).filter(name => name.endsWith(".msg") || name.endsWith(".notification")).sort()) {
			const path = join(inbox, name);
			const text = readFileSync(path, "utf8");
			if (name.endsWith(".notification")) {
				const { title, body } = JSON.parse(text) as { title: string; body: string };
				const clean = (value: string) => value.replace(/[\x00-\x1f\x7f-\x9f;]/g, " ");
				process.stdout.write(`\x1b]777;notify;${clean(title)};${clean(body)}\x07`);
			} else {
				pi.sendUserMessage(prefix + text, { deliverAs: "followUp" });
			}
			unlinkSync(path);
		}
	}, 250);
	timer.unref();
	return () => clearInterval(timer);
}

function registerRexOrigin(pi: ExtensionAPI) {
	const inbox = mkdtempSync(join(tmpdir(), "muster-origin-"));
	process.env.MUSTER_REX_ORIGIN_INBOX = inbox;
	const stop = relayInbox(pi, inbox);
	pi.on("session_shutdown", () => {
		stop();
		delete process.env.MUSTER_REX_ORIGIN_INBOX;
		rmSync(inbox, { recursive: true, force: true });
	});
}

export default function (pi: ExtensionAPI) {
	if (process.env.MUSTER_ROLE) return; // Muster's own role agents never start herds
	if (process.env.REX_BLOCK && !process.env.HC_TERMINAL_ID) registerRexOrigin(pi);
	pi.registerCommand("herd", {
		description: "Hand this to Muster (Plotter reviews the plan, Tinker builds, Nitpick verifies) instead of building it here",
		handler: async (args, ctx) => {
			const modes = ctx.sessionModes;
			const plan = planOf(modes?.getState());
			const planFile = plan.file;
			const inPlan = plan.status === "active" || plan.status === "paused";
			if (inPlan && modes) {
				const left = await modes.set({ mode: "plan", action: "exit" });
				if (!left.ok) {
					ctx.ui.notify(left.message ?? "Couldn't leave plan mode; try again once the agent is idle.", "warning");
					return;
				}
			}
			const spec = args.trim();
			const muster = process.env.REX_BLOCK && !process.env.HC_TERMINAL_ID ? "muster rex" : "muster";
			const source = planFile
				? `the plan you wrote in plan mode (${planFile}); keep its decisions, and fill in any PLAN.md sections it lacks`
				: "this conversation";
			pi.sendUserMessage(
				[
					"/herd: hand this to Muster instead of building it here. Follow the muster skill (skill://muster).",
					spec
						? `1. The spec is ${spec}.`
						: "1. Find this work's spec folder under the spec root (default ~/code/specs). If there is none, create <spec root>/<short-slug>/spec.md from this conversation, with a Status row (Ready), a Repos row and numbered, testable requirements.",
					`2. Write <spec dir>/PLAN.md as a draft (first line \`Status: DRAFT\`) from ${source}. Use the PLAN.md format in the skill.`,
					`3. Run \`${muster} herd <spec dir>\` from your shell, tell me where it is running, and end your turn.`,
					"Don't implement anything yourself.",
				].join("\n"),
			);
		},
	});
}
