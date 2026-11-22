// Runs with bun. Real process adapter for the ProcessRunner port; output is captured, never echoed.
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { delimiter, join } from "node:path";
import type { ProcessRunner } from "./ports.ts";

/** `command` as spawn will find it: on `env`'s PATH, else in bun's global bin, where this
 * repository's `cf` CLI is installed and a pipeline's own PATH need not include it. */
export function located(command: string, env: NodeJS.ProcessEnv): string {
  if (command.includes("/")) return command;
  const bun = join(env.BUN_INSTALL ?? join(homedir(), ".bun"), "bin");
  for (const dir of [...(env.PATH ?? "").split(delimiter), bun]) {
    if (dir !== "" && existsSync(join(dir, command))) return join(dir, command);
  }
  return command; // nowhere: let spawn report ENOENT
}

export function createNodeRunner(env: NodeJS.ProcessEnv): ProcessRunner {
  return {
    run: ({ command, args, cwd }) =>
      new Promise((resolveRun, reject) => {
        const child = spawn(located(command, env), args, {
          cwd,
          env,
          stdio: ["ignore", "pipe", "pipe"],
        });
        const out: Buffer[] = [];
        const err: Buffer[] = [];
        child.stdout.on("data", (block: Buffer) => out.push(block));
        child.stderr.on("data", (block: Buffer) => err.push(block));
        child.on("error", reject);
        child.on("close", (code) =>
          resolveRun({
            code: code ?? 1,
            stdout: Buffer.concat(out).toString("utf8"),
            stderr: Buffer.concat(err).toString("utf8"),
          }),
        );
      }),
  };
}
