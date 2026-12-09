// The browser walk driver — `team/web_walk.py` is its only caller.
//
// Reads one JSON job on stdin, opens the page in headless Chrome, performs the
// journey's declared steps, and prints one JSON result on stdout. Every step
// records the words on screen (`document.body.innerText`, the browser's own
// accessibility-facing text) and a screenshot, so `verify` can match a task's
// `walk.observables` against what the walk saw — the same evidence the
// emulator walk records from the accessibility tree.
//
// Job:   {url, steps[], audit:{email,password}, outdir, timeout_ms, viewport,
//         geolocation:{latitude,longitude}}
// Step:  {"signin": true} | {"goto": "/path"} | {"click": "visible text"}
//        | {"fill": {"label": "Email", "value": "…"}} | {"press": "Enter"}
//        | {"wait": "visible text"} | {"pause": 1500}
//        Values may say {{audit.email}} / {{audit.password}}.
import { chromium } from "playwright";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const job = JSON.parse(readFileSync(0, "utf8"));
const timeout = job.timeout_ms || 15000;
const fill = (v) => String(v ?? "")
  .replaceAll("{{audit.email}}", job.audit?.email ?? "")
  .replaceAll("{{audit.password}}", job.audit?.password ?? "");

async function launch() {
  // The machine's own Chrome first: no browser download, and the channel
  // the owner's readers use. Playwright's bundled build is the fallback.
  try { return await chromium.launch({ channel: "chrome", headless: true }); }
  catch { return await chromium.launch({ headless: true }); }
}

const out = { steps: [], page_errors: [], console_errors: [], error: null };
const browser = await launch();
try {
  // A journey that reads the reader's place declares one (`web.geolocation`):
  // headless Chrome has no location, and a page that needs it draws its empty
  // state, which walks nothing.
  const page = await browser.newPage({
    viewport: job.viewport || { width: 1366, height: 900 },
    ...(job.geolocation ? { geolocation: job.geolocation, permissions: ["geolocation"] } : {}),
  });
  page.setDefaultTimeout(timeout);
  page.on("pageerror", (e) => out.page_errors.push(String(e?.message || e)));
  page.on("console", (m) => { if (m.type() === "error") out.console_errors.push(m.text()); });

  const record = async (action, error = null) => {
    const n = out.steps.length + 1;
    const shot = join(job.outdir, `step-${String(n).padStart(2, "0")}.png`);
    let texts = [];
    try {
      await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => {});
      texts = (await page.innerText("body")).split("\n").map((s) => s.trim()).filter(Boolean);
      await page.screenshot({ path: shot });
    } catch (e) { error = error || String(e?.message || e); }
    out.steps.push({ step: n, action, texts, screenshot: shot, url: page.url(), error });
    return !error;
  };

  await page.goto(job.url, { waitUntil: "domcontentloaded" });
  await record({ goto: job.url });

  for (const step of job.steps || []) {
    let error = null;
    try {
      if (step.signin) {
        const email = page.locator('input[type="email"], input[name="email"]').first();
        const password = page.locator('input[type="password"], input[name="password"]').first();
        await email.fill(fill(step.email ?? "{{audit.email}}"));
        await password.fill(fill(step.password ?? "{{audit.password}}"));
        await password.press("Enter");
        await page.waitForTimeout(1500);
      } else if (step.goto) {
        await page.goto(new URL(step.goto, job.url).toString(), { waitUntil: "domcontentloaded" });
      } else if (step.click) {
        const name = fill(step.click);
        const byRole = page.getByRole("button", { name, exact: false })
          .or(page.getByRole("link", { name, exact: false }));
        const target = (await byRole.count()) ? byRole.first() : page.getByText(name, { exact: false }).first();
        await target.click();
      } else if (step.fill) {
        const field = step.fill.label
          ? page.getByLabel(fill(step.fill.label), { exact: false })
              .or(page.getByPlaceholder(fill(step.fill.label), { exact: false })).first()
          : page.locator(step.fill.selector).first();
        await field.fill(fill(step.fill.value));
      } else if (step.press) {
        await page.keyboard.press(step.press);
      } else if (step.wait) {
        await page.getByText(fill(step.wait), { exact: false }).first().waitFor({ state: "visible" });
      } else if (step.pause) {
        await page.waitForTimeout(Math.min(Number(step.pause) || 0, 10000));
      } else {
        error = `unknown step ${JSON.stringify(step)}`;
      }
    } catch (e) {
      error = String(e?.message || e).split("\n")[0];
    }
    // Never echo a credential into the record.
    const shown = JSON.parse(JSON.stringify(step));
    if (shown.fill) shown.fill.value = String(step.fill.value).includes("{{audit.") ? step.fill.value : "…";
    if (!(await record(shown, error))) break;
  }
} catch (e) {
  out.error = String(e?.message || e);
} finally {
  await browser.close();
}
process.stdout.write(JSON.stringify(out));
