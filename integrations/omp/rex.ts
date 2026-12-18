import { relayInbox } from "./herd.ts";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";

export default function (pi: ExtensionAPI) {
	const inbox = process.env.MUSTER_REX_INBOX;
	if (!inbox) return;
	let stop: (() => void) | undefined;
	pi.on("session_start", () => {
		stop?.();
		stop = relayInbox(pi, inbox, "Muster peer message:\n");
	});
	pi.on("session_shutdown", () => stop?.());
}
