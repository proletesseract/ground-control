/**
 * The UI smoke suite's starting set: the demo checklist's
 * visual steps, as assertions. Each test serves its own fixture instance
 * through ui/test/e2e_fixture.py, so the data a test sees is spelled in
 * the test. Selectors are what a user sees — text, roles, the drag
 * handle's title — never test hooks in src, which would force a dist
 * rebuild for the suite's sake.
 *
 * A round that adds or changes UI behaviour adds a test here.
 */
import { spawn, type ChildProcess } from "node:child_process";
import path from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { expect, test, type Page } from "@playwright/test";

// ui/check.py runs this file from a temp snapshot of ui/frontend and says
// where the checkout is; a direct `npm run e2e` finds it from here.
const CHECKOUT = process.env.GC_UI_CHECKOUT
  ?? fileURLToPath(new URL("../../..", import.meta.url));
const HELPER = path.join(CHECKOUT, "ui", "test", "e2e_fixture.py");
const BACKLOG = "/testdom/testproj/backlog";

interface Served {
  proc: ChildProcess;
  base: string;
  url: string;
}

const running: ChildProcess[] = [];
test.afterEach(() => {
  for (const proc of running.splice(0)) proc.kill();
});

/** One live fixture instance: {backlog-relative path: file text} in, its
 * URLs out. The helper serves until its stdin closes, so it cannot
 * outlive this worker. */
async function serve(files: Record<string, string>): Promise<Served> {
  // -B: never write the checkout. -E: PYTHONPATH and its family can run
  // startup code (sitecustomize) and shadow the stdlib and PyYAML under
  // the checkout's srv/gclib — the suite drives the checkout's, nothing else.
  const proc = spawn("python3", ["-B", "-E", HELPER],
    { stdio: ["pipe", "pipe", "inherit"] });
  running.push(proc);
  proc.stdin!.write(JSON.stringify(files) + "\n");
  const line = await new Promise<string>((resolve, reject) => {
    const lines = createInterface({ input: proc.stdout! });
    lines.once("line", (l) => { lines.close(); resolve(l); });
    proc.once("exit", (code) =>
      reject(new Error(`e2e_fixture.py exited ${code} before serving`)));
  });
  const { url, base } = JSON.parse(line) as { url: string; base: string };
  return { proc, base, url };
}

/** Serve `files`, sign in through the token exchange, open the backlog. */
async function openBacklog(page: Page, files: Record<string, string>): Promise<Served> {
  const served = await serve(files);
  await page.goto(served.url);
  await page.goto(served.base + BACKLOG);
  return served;
}

function item(fields: Record<string, string>, title: string): string {
  const fm = Object.entries(fields).map(([k, v]) => `${k}: ${v}`);
  return ["---", ...fm, "---", "", `# ${title}`, "", "Body.", ""].join("\n");
}

const grips = (page: Page) => page.getByTitle("drag to rank");

test("drag handles on the open tab's bands, none on the promoted tab", async ({ page }) => {
  await openBacklog(page, {
    "alpha.md": item({ status: "open", priority: "high" }, "Alpha"),
    "beta.md": item({ status: "open", priority: "low" }, "Beta"),
    "gamma.md": item({ status: "promoted", priority: "high" }, "Gamma"),
  });
  await expect(page.getByText("Alpha", { exact: true })).toBeVisible();
  await expect(grips(page)).toHaveCount(2);

  await page.getByRole("button", { name: "promoted", exact: true }).click();
  await expect(page.getByText("Gamma", { exact: true })).toBeVisible();
  await expect(grips(page)).toHaveCount(0);
});

test("a duplicate identity shows both rows as needs-repair, and RawRepair names both keys", async ({ page }) => {
  await openBacklog(page, {
    "twin.md": item({ status: "open", priority: "high" }, "Twin"),
    "dropped/twin.md": item({ status: "dropped" }, "Twin"),
  });
  await page.getByRole("button", { name: /^needs repair/ }).click();
  await expect(page.getByText("needs repair", { exact: true })).toHaveCount(2);
  await expect(page.getByText("dropped/twin", { exact: true })).toBeVisible();

  await page.getByText("dropped/twin", { exact: true }).click();
  const banner = page.locator(".banner", { hasText: "This file needs repair." });
  await expect(banner).toBeVisible();
  // The server lists the keys in scan order; either order names both.
  await expect(banner).toContainText(/exists in 2 places \((twin, dropped\/twin|dropped\/twin, twin)\)/);
});

test("the Normalize banner counts only rows Normalize would move", async ({ page }) => {
  // resolved/clash.md is misfiled AND needs repair (its filename is also
  // at the root): normalize skips it, so the banner must not count it —
  // a real defect once, kept as a regression test.
  const clash = {
    "clash.md": item({ status: "open", priority: "high" }, "Clash"),
    "resolved/clash.md": item({ status: "open", priority: "high" }, "Clash"),
  };
  await openBacklog(page, {
    ...clash,
    "resolved/stray.md": item({ status: "open", priority: "low" }, "Stray"),
  });
  await expect(page.getByText("1 item sits in a folder that disagrees with its status")).toBeVisible();
  await expect(page.getByRole("button", { name: "Normalize locations" })).toBeEnabled();

  await openBacklog(page, {
    ...clash,
    "resolved/stray.md": item({ status: "open", priority: "low" }, "Stray"),
    "dropped/wander.md": item({ status: "open", priority: "low" }, "Wander"),
  });
  await expect(page.getByText("2 items sit in folders that disagree with their status")).toBeVisible();
});

test("when the server disappears: disconnected banner, Normalize and drag disabled", async ({ page }) => {
  const served = await openBacklog(page, {
    "alpha.md": item({ status: "open", priority: "high" }, "Alpha"),
    "beta.md": item({ status: "open", priority: "high" }, "Beta"),
    "resolved/stray.md": item({ status: "open", priority: "low" }, "Stray"),
  });
  const normalize = page.getByRole("button", { name: "Normalize locations" });
  await expect(grips(page)).toHaveCount(3);
  await expect(normalize).toBeEnabled();

  served.proc.kill();
  // The UI polls every 2s (api.ts POLL_INTERVAL_MS); the first failed
  // poll raises the banner.
  await expect(page.getByRole("alert").filter({ hasText: "Disconnected" }))
    .toBeVisible({ timeout: 10_000 });
  await expect(normalize).toBeDisabled();
  await expect(grips(page)).toHaveCount(0);
  await expect(page.getByText("drag-to-rank is off while the server is unavailable")).toBeVisible();
});
