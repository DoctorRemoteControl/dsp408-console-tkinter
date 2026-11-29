// Run against either installed entry point from a directory outside the checkout.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { chromium } = require("playwright-core");

const fixture = `
from pathlib import Path
from threading import Event
from struct import pack
import sys
from tests.test_session import LoopbackDsp, LoopbackHandler, set_unlinked_fir_crossovers
handle = LoopbackHandler.handle
def record_connection(self):
    try:
        handle(self)
    finally:
        Path(sys.argv[1]).touch()
LoopbackHandler.handle = record_connection
with LoopbackDsp("FIR408 V0113P") as server:
    set_unlinked_fir_crossovers(server.dsp)
    for i in range(9):
        server.dsp.config_overrides[1360 + 6*i] = pack("<HHBB", 120, 50 + 20*i, 35, 0)
    print(server.server_address[1], flush=True)
    Event().wait()
`;

test("wheel starts the standard browser, shares one TCP session and releases the last tab", async t => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), "dsp-browser-"));
  t.after(() => fs.rm(temp, { recursive: true, force: true }));
  const marker = path.join(temp, "disconnected");
  const opened = path.join(temp, "opened-url");
  const opener = path.join(temp, "default-browser");
  await fs.writeFile(opener, '#!/bin/sh\nprintf "%s" "$1" > "$DSP_BROWSER_OPENED"\n', {mode: 0o755});
  function start(program, args, cwd, env) {
    const proc = spawn(program, args, { cwd, env: {...process.env, ...env}, stdio:["ignore","pipe","inherit"] });
    t.after(() => { if (proc.exitCode === null) proc.kill(); });
    return [proc, once(createInterface({input: proc.stdout}), "line").then(([line]) => line)];
  }

  const [peer, peerPort] = start(process.env.FIXTURE_PYTHON || "python3", ["-u", "-c", fixture, marker],
    path.resolve(__dirname, ".."));
  const [app, launchUrl] = process.env.DSP_MODULE_PYTHON ?
    start(process.env.DSP_MODULE_PYTHON, ["-m", "dsp408_controller"], temp, { BROWSER: opener + " %s", DSP_BROWSER_OPENED: opened }) :
    start(process.env.DSP_LAUNCHER || "dsp408-controller", [], temp, { BROWSER: opener + " %s", DSP_BROWSER_OPENED: opened });
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH});
  t.after(() => browser.close());
  const url = await launchUrl;
  for (let i = 0; i < 40 && !await fs.stat(opened).then(() => true, () => false); i++) {
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  assert.equal(await fs.readFile(opened, "utf8"), url);
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  page.setDefaultTimeout(7000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.goto(url + "&lang=en");
  const form = page.locator(".host-fields");
  await form.locator("input").nth(0).fill("127.0.0.1");
  await form.locator("input").nth(1).fill(await peerPort);
  await page.locator("#host-connect").click();
  await page.waitForFunction(() => document.querySelectorAll(".channel-led").length === 12);
  await page.locator("#nav-channel").click();
  await page.locator("#channel-select").selectOption("Out8");
  await page.locator(".channel-tools [data-icon=eq]").click();
  await page.locator(".eq-point").first().waitFor();
  assert.equal(await page.locator(".eq-point").count(), 9);
  await page.locator(".eq-editor [data-icon=close]").click();
  const second = await ctx.newPage();
  await second.goto(url + "&lang=de");
  await second.waitForFunction(() => document.querySelectorAll(".channel-led").length === 12);
  await page.close();
  await second.reload();
  await second.waitForFunction(() => document.querySelectorAll(".channel-led").length === 12);
  await new Promise(resolve => setTimeout(resolve, 3600));
  assert.equal(await fs.stat(marker).then(() => true, () => false), false);
  await second.close();
  for (let i = 0; i < 35 && !await fs.stat(marker).then(() => true, () => false); i++) {
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  assert(await fs.stat(marker));
  const last = await ctx.newPage();
  await last.goto(url);
  await last.locator("#host-connect").waitFor();
  assert.equal(await last.locator(".channel-led").count(), 0);
  await last.locator(".host-fields select").first().selectOption("simulation");
  await last.locator("#host-connect").click();
  await last.waitForFunction(() => document.querySelectorAll(".channel-led").length === 8);
  const witness = await ctx.newPage();
  await witness.goto(url);
  await witness.waitForFunction(() => document.querySelectorAll(".channel-led").length === 8);
  await last.locator("#host-connection summary").click();
  await last.locator("#host-disconnect").click();
  await last.locator("#host-connect").waitFor();
  assert.equal(await last.locator(".channel-led").count(), 0);
  await witness.locator("#host-connect").waitFor({ timeout: 3000 });
  await witness.close();
  await last.locator("#host-connection button").filter({hasText: /Quit|Beenden/i}).click();
  if (app.exitCode === null) await once(app, "exit");
  assert.equal(app.exitCode, 0);
  assert.deepEqual(errors, []);
  assert.equal(peer.exitCode, null);
});
