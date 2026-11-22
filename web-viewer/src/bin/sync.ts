// Runs with bun. Entry point: `bun run sync [--dry-run] [--data-only] [--only <id>] [--volume-wait-minutes <n>] [--lock-wait-minutes <n>]`.
import { randomBytes } from "node:crypto";
import { readFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { parseEnvFile } from "../sync/envFile.ts";
import { createNodeFs } from "../sync/nodeFs.ts";
import { createNodeHttp } from "../sync/nodeHttp.ts";
import { createNodeRunner } from "../sync/nodeProcess.ts";
import { parseOptions } from "../sync/options.ts";
import { runSync } from "../sync/run.ts";

const TOKEN_BYTES = 36;
const projectDirectory = resolve(import.meta.dirname, "..", "..");
// The Cloudflare environment of this checkout (untracked, as `deploy` reads it): a pipeline starts
// this sync with an environment that carries no CLOUDFLARE_ACCOUNT_ID, and `cf` then picks the
// wrong account ("This Worker does not exist on your account").
const deployEnv: Record<string, string> = await readFile(
  join(projectDirectory, "deploy.env"),
  "utf8",
).then(parseEnvFile, () => ({}));

await runSync({
  options: parseOptions(process.argv.slice(2)),
  services: {
    fs: createNodeFs(),
    runner: createNodeRunner({ ...process.env, ...deployEnv }),
    http: createNodeHttp(),
    logger: { info: (message) => console.log(message) },
    sleep: (milliseconds) => delay(milliseconds),
    newToken: () => randomBytes(TOKEN_BYTES).toString("base64url"),
    projectDirectory,
    clock: () => performance.now(),
    now: () => Date.now(),
    pid: process.pid,
    alive: (pid) => {
      try {
        process.kill(pid, 0);
        return true;
      } catch (error) {
        // EPERM: the process exists but belongs to someone else.
        return error instanceof Error && "code" in error && error.code === "EPERM";
      }
    },
  },
});
