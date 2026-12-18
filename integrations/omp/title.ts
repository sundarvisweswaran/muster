// Names a Muster agent's omp session "<Role> · <subject>", which is its pane title: the role alone from the
// start, the subject once the first task arrives. Role comes from MUSTER_ROLE (set by the launch command).
// Subject comes from the task Muster sends: "PR: <url> (<owner>/<repo>#<N>)" for a PR watch, "Spec dir: <path>"
// for a herd or an intake session, "Linear team <team>" for Scribe. A name set by anything else (a resumed
// session, /rename) is kept.
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";

// The spec dir, or a PR watch's notes dir, named in a task. Muster writes the folder as "<path>. Herder: …" or in
// backticks; folder names may hold spaces and dots.
export function dirOf(task: string): string | undefined {
	const dir = /\b(?:Spec|Notes) dir(?: D)?: (?:`([^`]+)`|(.+?)\. Herder:)/.exec(task);
	return dir ? (dir[1] ?? dir[2]).replace(/\/+$/, "") : undefined;
}

export function subjectOf(task: string): string | undefined {
	const pr = /\bPR: \S+ \([^\s/]+\/([^\s#]+#\d+)\)/.exec(task)?.[1];
	if (pr) return pr;
	const dir = dirOf(task);
	if (dir) return dir.split("/").pop();
	const team = /\bLinear team (\S+?),/.exec(task)?.[1];
	return team && `Linear ${team}`;
}

export default function (pi: ExtensionAPI) {
	const role = process.env.MUSTER_ROLE;
	if (!role) return;
	pi.on("session_start", async () => {
		if (!pi.getSessionName()) await pi.setSessionName(role);
	});
	// before_agent_start sees every task, typed into the pane (Herdr) or passed on the command line (Rex).
	pi.on("before_agent_start", async event => {
		if (pi.getSessionName() !== role) return;
		const subject = subjectOf(event.prompt);
		if (subject) await pi.setSessionName(`${role} · ${subject}`);
	});
}
