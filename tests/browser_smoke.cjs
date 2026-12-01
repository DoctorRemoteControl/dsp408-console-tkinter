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

test("installed USB console writes and reads back FIR408 gain, dynamics and crossover settings", async t => {
  const interpreter = process.env.DSP_MODULE_PYTHON || (process.env.DSP_LAUNCHER
    ? path.join(path.dirname(process.env.DSP_LAUNCHER), "python") : "python3");
  const fixture = `
import sys
from unittest.mock import patch
from dsp408_controller.browser_service import ConsoleServer
from dsp408_controller.links import HidLink, UsbDevice
from dsp408_controller.protocol import FIR_FIRMWARE
sys.path.append(sys.argv[1])
from tests.test_link_group_edits import emulated_hid
from tests.test_usb_processing import independent_dsp
dsp = independent_dsp(FIR_FIRMWARE)
with emulated_hid(dsp) as usb, patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__"), \\
     patch("dsp408_controller.browser_host.list_usb_devices", return_value=[UsbDevice("/dev/hidraw-test", "Emulated FIR", True)]), \\
     ConsoleServer() as server:
    print(server.origin, flush=True)
    server.serve_forever()
`;
  const proc = spawn(interpreter, ["-I", "-c", fixture, path.resolve(__dirname, "..")],
    {cwd: os.tmpdir(), stdio: ["ignore", "pipe", "inherit"]});
  t.after(() => proc.kill());
  const [url] = await Promise.race([
    once(createInterface({input: proc.stdout}), "line"),
    once(proc, "exit").then(([code]) => { throw new Error("USB fixture exited: " + code); }),
  ]);
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH});
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(7000);
  await page.goto(url + "/?host=desktop&lang=de");
  await page.locator(".host-fields select").first().selectOption("usb");
  await page.locator(".host-fields select").nth(1).selectOption("/dev/hidraw-test");
  await page.locator("#host-connect").click();
  await page.locator('#connection[data-state="online"]').waitFor();
  const gainRange = 'input[type="range"][min="0"][max="400"][step="1"]';
  for (const [channel, position, confirmed] of [["InD", "209", "-7,1 dB"], ["Out6", "71", "-24,5 dB"]]) {
    const strip = page.locator(`.channel[data-channel="${channel}"]`);
    await strip.locator(".strip-disclosure").click();
    const slider = strip.locator(gainRange);
    await slider.fill(position);
    assert.equal(await slider.getAttribute("aria-valuetext"), confirmed);
    await strip.locator(".gain-form button").click();
    await strip.getByText("Verstärkung bestätigt · " + confirmed, {exact: true}).waitFor();
    assert.equal(await strip.locator(".gain-now").textContent(), confirmed);
    assert.equal(await strip.locator(".gain-draft").textContent(), confirmed);
  }
  const visibleIds = selector => page.locator(`button:is(${selector}):visible`).evaluateAll(tabs => tabs.map(tab => tab.id));
  assert.deepEqual(await visibleIds("#nav-common,#nav-inputs,#nav-outputs"), ["nav-common", "nav-inputs", "nav-outputs"]);
  assert.deepEqual(await visibleIds("#nav-overview,#nav-routing"), ["nav-overview", "nav-routing"]);
  assert.ok(await page.locator("#open-presets").isVisible());
  const presets = await page.evaluate(async () => {
    const host = await (await import("/console-adapter.js")).createHost();
    return host.request("presets-json");
  });
  assert.equal(presets.active_slot, "F00");
  assert.equal(presets.slots.length, 19);
  assert.ok(await page.locator("#nav-geq").isHidden());
  await page.locator("#nav-outputs").click();
  assert.deepEqual(await page.locator("button[data-channel-tab]:visible").evaluateAll(tabs => tabs.map(tab => tab.dataset.channelTab)),
    ["Out1", "Out2", "Out3", "Out4", "Out5", "Out6", "Out7", "Out8"]);
  assert.deepEqual(await visibleIds("#nav-channel,#nav-eq,#nav-crossover"), ["nav-channel", "nav-eq", "nav-crossover"]);
  assert.deepEqual(await page.locator("#nav-dynamics button[data-processor]:visible").evaluateAll(tabs => tabs.map(tab => tab.dataset.processor)),
    ["limiter"]);
  await page.locator("#nav-channel").click();
  await page.locator("button[data-channel-tab=Out6]").click();
  const channelGain = page.locator('#channel-controls form[data-op="gain"]');
  const slider = channelGain.locator(gainRange);
  assert.equal(await slider.inputValue(), "71");
  await slider.fill("79");
  for (const [position, db] of [["80", "-20,0 dB"], ["81", "-19,9 dB"]]) {
    await slider.press("ArrowRight");
    assert.equal(await slider.inputValue(), position);
    assert.equal(await slider.getAttribute("aria-valuetext"), db);
  }
  await channelGain.getByRole("button", {name: "Übernehmen"}).click();
  await channelGain.locator('[data-state="success"]').waitFor();
  await page.locator("#nav-common").click();
  await page.locator("#nav-overview").click();
  assert.equal(await page.locator('.channel[data-channel="Out6"] .gain-now').textContent(), "-19,9 dB");
  for (const [bank, channel, processor, selector, value] of [
    ["inputs", "InD", "Kompressor", "#channel-input-compressor", "-18"],
    ["outputs", "Out6", "Limiter", "#channel-limiter", "-15"],
  ]) {
    await page.locator("#nav-" + bank).click();
    await page.locator(`button[data-channel-tab="${channel}"]`).click();
    await page.locator(".processor-tabs").getByRole("button", {name: processor, exact: true}).click();
    const panel = page.locator(selector);
    await panel.getByLabel("Schwelle (dB)", {exact: true}).fill(value);
    await panel.getByRole("button", {name: "Übernehmen"}).click();
    await panel.getByText("Änderung bestätigt", {exact: true}).waitFor();
    const observed = await page.evaluate(async ([channel, selector]) => {
      const host = await (await import("/console-adapter.js")).createHost();
      const input = selector === "#channel-input-compressor";
      const data = await host.request(input ? "input-compressors-json" : "limiters-json");
      return data[input ? "inputs" : "outputs"].find(row => row.channel === channel).threshold_db;
    }, [channel, selector]);
    assert.equal(observed, Number(value));
  }
  await page.locator("#nav-crossover").click();
  assert.equal(await page.locator("button[data-channel-tab][aria-current=page]").getAttribute("data-channel-tab"), "Out6");
  const output = page.locator("#crossover-editor-Out6");
  const mode = output.getByLabel("FIR/IIR-Modus", {exact: true});
  assert.equal(await mode.inputValue(), "iir");
  const generator = output.getByRole("button", {name: "FIR-Generator", exact: true});
  await generator.click();
  await output.getByRole("button", {name: "FIR-Generator lesen"}).waitFor();
  assert.equal(await mode.inputValue(), "iir");
  await generator.click();
  for (const [pass, hz, filter, index] of [["hp", "1000", "bw12", 0], ["lp", "5000", "lr24", 1]]) {
    const form = output.locator('form[data-op="crossover"]').nth(index);
    await form.getByRole("spinbutton").fill(hz);
    await form.getByRole("combobox").selectOption(filter);
    await form.locator('button[type="submit"]').click();
    await form.locator('[data-state="success"]').waitFor();
    const readback = await page.evaluate(async pass => {
      const host = await (await import("/console-adapter.js")).createHost();
      const rows = await host.request("crossovers-json");
      return rows.outputs.find(row => row.channel === "Out6")[pass];
    }, pass);
    assert.equal(readback.mode, filter);
    assert.equal(readback.frequency_raw, index === 0 ? 170 : 240);
  }
  for (const selected of ["fir", "iir"]) {
    await mode.selectOption(selected);
    const form = output.locator('form[data-op="fir-mode"]');
    await form.getByRole("button", {name: "Übernehmen"}).click();
    await form.locator('[data-state="success"]').waitFor();
    await output.locator('form[data-op="crossover"]').first().waitFor({state: selected === "fir" ? "hidden" : "visible"});
    const observed = await page.evaluate(async () => {
      const host = await (await import("/console-adapter.js")).createHost();
      return (await host.request("fir-mode-json", {query: {channel: "Out6"}})).mode;
    });
    assert.equal(observed, selected);
  }

  await page.locator("#nav-common").click();
  await page.locator("#nav-faders").click();
  await page.locator("details[data-fader-json] summary").click();
  const faderProfile = {
    version: 1, name: "USB stage trim", nodes: [{ id: "trim", type: "fader", min: -6, max: 0, initial: 0 }],
    bindings: ["gain", "limiter-threshold"].map(parameter => ({
      source: "trim", deviceId: "@selected", channel: "Out6", parameter,
    })),
  };
  await page.locator("[data-fader-json-input]").fill(JSON.stringify(faderProfile));
  await page.locator("[data-fader-load-json]").click();
  await page.locator("[data-fader-capture]").click();
  await page.locator("[data-fader-enable]").click();
  await page.locator('[data-fader-mode="live"]').waitFor();
  await page.locator('[data-fader-control="trim"]').fill("-2");
  await page.waitForFunction(() => document.querySelectorAll('table[data-fader-preview] tr[data-state="confirmed"]').length === 2);
  const applied = await page.evaluate(async () => {
    const host = await (await import("/console-adapter.js")).createHost();
    const status = await host.request("channel-status");
    const limits = await host.request("limiters-json");
    return [status.channels.find(row => row.id === "Out6").gain_db,
      limits.outputs.find(row => row.channel === "Out6").threshold_db];
  });
  assert.deepEqual(applied, [-22, -17]);
});

const fixture = `
from pathlib import Path
from threading import Event
from struct import pack
import sys
from tests.test_session import LoopbackDsp, LoopbackHandler, set_unlinked_fir_crossovers
from tests.test_link_group_edits import editing_peer
handle = LoopbackHandler.handle
def record_connection(self):
    try:
        handle(self)
    finally:
        Path(sys.argv[1]).touch()
LoopbackHandler.handle = record_connection
with LoopbackDsp("FIR408 V0113P") as server, editing_peer("DSP204 V0104") as compact:
    set_unlinked_fir_crossovers(server.dsp)
    for i in range(9):
        server.dsp.config_overrides[1360 + 6*i] = pack("<HHBB", 120, 50 + 20*i, 35, 0)
    print(server.server_address[1], compact.server_address[1], flush=True)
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
  const launcherEnv = { BROWSER: opener + " %s", DSP_BROWSER_OPENED: opened, XDG_STATE_HOME: temp };
  const [app, launchUrl] = process.env.DSP_MODULE_PYTHON ?
    start(process.env.DSP_MODULE_PYTHON, ["-m", "dsp408_controller"], temp, launcherEnv) :
    start(process.env.DSP_LAUNCHER || "dsp408-controller", [], temp, launcherEnv);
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
  const [firPort, compactPort] = (await peerPort).split(" ");
  await form.locator("input").nth(1).fill(firPort);
  await page.locator("#host-connect").click();
  await page.waitForFunction(() => document.querySelectorAll(".channel-led").length === 12);
  await page.locator("#nav-outputs").click();
  await page.locator("button[data-channel-tab=Out8]").click();
  await page.locator("#nav-eq").click();
  assert.equal(await page.locator("button[data-channel-tab][aria-current=page]").getAttribute("data-channel-tab"), "Out8");
  const bands = page.locator("#eq-controls .eq-inline .eq-point");
  await bands.first().waitFor();
  assert.equal(await bands.count(), 9);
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
  await last.goto(url + "&lang=en");
  const approveDialog = dialog => dialog.accept();
  last.on("dialog", approveDialog);
  await last.locator("#host-connect").waitFor();
  assert.equal(await last.locator(".channel-led").count(), 0);
  await last.locator(".host-fields input").nth(0).fill("127.0.0.1");
  await last.locator(".host-fields input").nth(1).fill(compactPort);
  await last.locator("#host-connect").click();
  await last.waitForFunction(() => document.querySelectorAll(".channel-led").length === 6);
  const compactOut = last.locator('.channel[data-channel=Out4]');
  await compactOut.locator(".mute").click();
  await compactOut.locator('[data-state="success"]').waitFor({ timeout: 3000 });
  assert.equal(await compactOut.locator(".mute").getAttribute("aria-pressed"), "true");
  for (const operation of ["create", "dissolve"]) {
    await last.locator("#nav-outputs").click();
    await last.locator("#nav-channel").click();
    const links = last.locator("#channel-controls .control-card").filter({has:last.getByRole("heading", {name:"Channel links", exact:true})});
    await links.getByLabel("Bank").selectOption("outputs");
    await links.getByLabel("Operation").selectOption(operation);
    await links.locator("input[value=Out2]").check();
    if (operation === "create") await links.locator("input[value=Out4]").check();
    await links.getByRole("button", {name:"Review link edit"}).click();
    await links.getByRole("button", {name:"Apply or resume saved link edit"}).click();
    await links.getByText("Channel links confirmed by DSP readback.").waitFor();
    await last.locator("#nav-common").click();
    await last.locator("#nav-overview").click();
    await compactOut.locator(".mute").waitFor({state: operation === "create" ? "hidden" : "visible"});
  }
  await last.locator("#host-connection summary").click();
  await last.locator("#host-disconnect").click();
  await last.locator(".host-fields select").first().selectOption("simulation");
  await last.locator("#host-connect").click();
  await last.waitForFunction(() => document.querySelectorAll(".channel-led").length === 8);
  const mute = last.locator('.channel[data-channel=Out1] .mute');
  await mute.click();
  await last.waitForFunction(() => document.querySelector('.channel[data-channel=Out1] .mute')?.getAttribute("aria-pressed") === "true");
  await last.locator("#open-presets").click();
  await last.locator("#open-presets[aria-current=page]").waitFor();
  const panel = last.locator("#presets-panel");
  await panel.getByRole("button", {name:"Read preset list"}).waitFor();
  await last.locator("#nav-common").click();
  await last.locator("#nav-overview").click();
  await last.locator("#open-presets").click();
  await panel.getByRole("button", {name:"Read preset list"}).click();
  const slot = last.locator("#mini-preset-slot");
  const tile = panel.locator('.preset-slot[data-slot="U02"]');
  await tile.waitFor();
  assert.equal(await tile.getAttribute("data-availability"), "empty");
  await tile.click();
  assert.equal(await slot.inputValue(), "U02");
  const presetName = last.locator("#mini-preset-name");
  assert.notEqual(await presetName.inputValue(), "");
  await presetName.fill("");
  last.off("dialog", approveDialog);
  const discard = last.waitForEvent("dialog", {timeout: 3000}).then(async dialog => {
    const type = dialog.type();
    await dialog.dismiss();
    assert.equal(type, "confirm");
  });
  await Promise.all([discard, last.locator("#nav-outputs").click()]);
  last.on("dialog", approveDialog);
  assert.ok(await panel.isVisible());
  assert.equal(await presetName.inputValue(), "");
  assert.equal(await slot.inputValue(), "U02");
  await presetName.fill("München €");
  await panel.getByRole("button", {name:"Save preset"}).click();
  await panel.getByText(/Saved in simulator.*U02/).waitFor();
  assert.equal(await tile.getAttribute("data-active"), "true");
  for (const selected of ["F00", "U02"]) {
    await slot.selectOption(selected);
    await panel.getByRole("button", {name:"Load preset"}).click();
    await panel.getByText(new RegExp("Loaded in simulator.*" + selected)).waitFor();
    const muted = await last.evaluate(async () => {
      const host = await (await import("/console-adapter.js")).createHost();
      const state = await host.request("channel-status");
      return state.channels.find(row => row.id === "Out1").muted;
    });
    assert.equal(muted, selected === "U02");
  }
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

test("installed browser adapter keeps both simulations available across device switches", async t => {
  const launcher = process.env.DSP_MODULE_PYTHON || process.env.DSP_LAUNCHER || "dsp408-controller";
  const args = process.env.DSP_MODULE_PYTHON ? ["-m", "dsp408_controller"] : [];
  const app = spawn(launcher, args, { cwd: os.tmpdir(), env: { ...process.env, BROWSER: "true" },
    stdio: ["ignore", "pipe", "inherit"] });
  t.after(() => app.kill());
  const [url] = await Promise.race([
    once(createInterface({ input: app.stdout }), "line"),
    once(app, "exit").then(([code]) => { throw new Error("Console exited: " + code); }),
  ]);
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.goto(new URL("/control-icons.svg", url).href);

  const connect = label => page.evaluate(async name => {
    const host = (await import("/console-adapter.js")).createHost();
    await host.describe();
    return host.connect({ transport: "simulation", id: "4x4MINI V010", label: name });
  }, label);
  const left = await connect("Left");
  await assert.rejects(page.evaluate(async () => {
    const host = (await import("/console-adapter.js")).createHost();
    await host.request("status");
  }), /device connection changed/i);
  await page.reload();
  await page.evaluate(async () => {
    const host = (await import("/console-adapter.js")).createHost();
    const { deviceId, identity } = await host.describe();
    await host.request("status", { deviceId, identity });
    await host.request("mute", { method: "POST", deviceId, identity, body: { channel: "Out1", value: "on" } });
  });
  const right = await connect("Right");
  await page.reload();
  const monitored = await page.evaluate(async () => {
    const host = (await import("/console-adapter.js")).createHost();
    const selected = await host.describe();
    const cancelled = await host.listDevices({ signal: AbortSignal.abort() }).then(() => null, error => error.name);
    const devices = await host.listDevices();
    const levels = await Promise.all(devices.map(device => host.readDeviceMeters(device.id)));
    const state = await host.request("status");
    return { selected: selected.deviceId, devices, cancelled, counts: levels.map(sample => sample.channels.length),
      muted: state.channels.find(channel => channel.id === "Out1").muted };
  });
  assert.equal(monitored.selected, right.deviceId);
  assert.deepEqual(monitored.devices.map(device => [device.id, device.label]),
    [[left.deviceId, "Left"], [right.deviceId, "Right"]]);
  assert.equal(monitored.cancelled, "AbortError");
  assert.deepEqual(monitored.counts, [8, 8]);
  assert.equal(monitored.muted, false);
  await assert.rejects(page.evaluate(async previous => {
    const host = (await import("/console-adapter.js")).createHost();
    await host.request("mute", { method: "POST", deviceId: previous.deviceId, identity: previous.identity,
      body: { channel: "Out1", value: "on" } });
  }, left), /device connection changed/i);
  const switched = await page.evaluate(async id => {
    const host = (await import("/console-adapter.js")).createHost();
    return host.selectDevice(id);
  }, left.deviceId);
  assert.equal(switched.deviceId, left.deviceId);
  assert.notEqual(switched.identity, left.identity);
  await page.reload();
  assert.equal(await page.evaluate(async () => {
    const host = (await import("/console-adapter.js")).createHost();
    await host.describe();
    const state = await host.request("status");
    return state.channels.find(channel => channel.id === "Out1").muted;
  }), true);
});
