import { defineConfig, devices } from "@playwright/test";

// The UI smoke suite. ui/check.py runs it from a temp snapshot of
// this directory and sends every artifact into its run folder through
// GC_UI_E2E_OUT; a direct `npm run e2e` keeps Playwright's default
// (git-ignored) output dirs. Specs are named *.e2e.ts so that Vitest's
// default include (*.test.* / *.spec.*) never collects them.
const out = process.env.GC_UI_E2E_OUT;

export default defineConfig({
  testDir: "e2e",
  testMatch: "**/*.e2e.ts",
  // A handful of deterministic flows: one worker, and a failure is a
  // failure — no retries to paper over a flake.
  workers: 1,
  retries: 0,
  forbidOnly: true,
  globalTimeout: 5 * 60_000,
  ...(out
    ? {
        outputDir: `${out}/test-results`,
        reporter: [
          ["list"],
          ["html", { outputFolder: `${out}/playwright-report`, open: "never" }],
          ["json", { outputFile: `${out}/results.json` }],
        ],
      }
    : { reporter: "list" }),
  use: {
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
