/**
 * Bench's ear for the `Send` button, for pi.
 *
 * pi has no background commands that wake the model, so this extension holds
 * `bench steer --wait` open for the whole session, in the directory pi is
 * working in (which picks that directory's slab). When the user presses
 * **Send** on the slab, the new Directives arrive as a message and start a
 * turn. When the wait times out with nothing sent, it is started again.
 * Nothing here writes, edits, or resolves a Directive.
 *
 * Linked into ~/.pi/agent/extensions by scripts/install.sh. pi loads .ts as
 * it is; there is no build step.
 */
import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const NOTHING_SENT = /no directive arrived/;

function benchCommand(): string {
  if (process.env.BENCH_COMMAND) return process.env.BENCH_COMMAND;
  const local = join(homedir(), ".local", "bin", "bench");
  return existsSync(local) ? local : "bench";
}

export default function (pi: ExtensionAPI) {
  let child: ChildProcess | null = null;
  let stopped = false;

  const listen = (cwd: string) => {
    if (stopped) return;
    child = spawn(benchCommand(), ["steer", "--wait"], { cwd, stdio: ["ignore", "pipe", "pipe"] });
    let out = "";
    child.stdout?.on("data", (chunk) => { out += chunk; });
    child.stderr?.on("data", () => {});
    child.on("exit", (code) => {
      child = null;
      if (stopped) return;
      const report = out.trim();
      if (code === 0 && report && !NOTHING_SENT.test(report)) {
        pi.sendMessage(
          {
            customType: "bench-steer",
            content:
              "The user pressed Send on the Bench slab. These are the standing Directives; " +
              "act on them as the bench skill says (never resolve or work around them).\n\n" + report,
            display: true,
          },
          { deliverAs: "followUp", triggerTurn: true },
        );
      }
      // A daemon that is down answers at once, nonzero; back off rather than spin.
      setTimeout(() => listen(cwd), code === 0 ? 0 : 30_000);
    });
  };

  pi.on("session_start", (_event, ctx) => {
    stopped = false;
    listen(ctx.cwd);
  });

  pi.on("session_shutdown", () => {
    stopped = true;
    if (child) {
      child.kill();
      child = null;
    }
  });
}
