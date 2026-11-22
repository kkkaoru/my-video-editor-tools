import { EventEmitter } from "node:events";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ spawn: vi.fn() }));
vi.mock("node:child_process", () => ({ spawn: mocks.spawn }));

import { createNodeRunner, located } from "./nodeProcess.ts";

interface FakeChild extends EventEmitter {
  stdout: EventEmitter;
  stderr: EventEmitter;
}

function child(): FakeChild {
  return Object.assign(new EventEmitter(), {
    stdout: new EventEmitter(),
    stderr: new EventEmitter(),
  });
}

beforeEach(() => {
  vi.resetAllMocks();
});

it("captures output and the exit code without a shell", async () => {
  const fake = child();
  mocks.spawn.mockReturnValue(fake);
  const pending = createNodeRunner({ A: "1", PATH: "/nonexistent", BUN_INSTALL: "/none" }).run({
    command: "cf",
    args: ["x"],
    cwd: "/p",
  });
  fake.stdout.emit("data", Buffer.from("out"));
  fake.stderr.emit("data", Buffer.from("err"));
  fake.emit("close", 3);
  expect(await pending).toStrictEqual({ code: 3, stdout: "out", stderr: "err" });
  expect(mocks.spawn).toHaveBeenCalledWith("cf", ["x"], {
    cwd: "/p",
    env: { A: "1", PATH: "/nonexistent", BUN_INSTALL: "/none" },
    stdio: ["ignore", "pipe", "pipe"],
  });
});

it("finds a bare command in bun's global bin when PATH lacks it", () => {
  const root = mkdtempSync(join(tmpdir(), "node-process-"));
  try {
    writeFileSync(join(root, "cf"), "");
    expect(located("cf", { PATH: root, BUN_INSTALL: join(root, "bun") })).toBe(join(root, "cf"));
    expect(located("nope", { PATH: root, BUN_INSTALL: join(root, "bun") })).toBe("nope");
    expect(located("/opt/x/cf", { PATH: root })).toBe("/opt/x/cf");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

it("reports a killed process as a failure", async () => {
  const fake = child();
  mocks.spawn.mockReturnValue(fake);
  const pending = createNodeRunner({ BUN_INSTALL: "/none" }).run({
    command: "cf",
    args: [],
    cwd: "/p",
  });
  fake.emit("close", null);
  expect((await pending).code).toBe(1);
});

it("rejects when the command cannot start", async () => {
  const fake = child();
  mocks.spawn.mockReturnValue(fake);
  const pending = createNodeRunner({ BUN_INSTALL: "/none" }).run({
    command: "nope",
    args: [],
    cwd: "/p",
  });
  fake.emit("error", new Error("ENOENT"));
  await expect(pending).rejects.toThrow("ENOENT");
});
