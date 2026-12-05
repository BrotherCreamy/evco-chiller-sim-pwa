// Drives the simulator page in a real browser (Playwright) and prints what it saw as JSON.
//   node page_check.js page <file.html>             a page with a project compiled in
//   node page_check.js app <site folder> <work folder> <project.ucjp>   the installable app
const { chromium } = require("playwright");
const fs = require("fs"), http = require("http"), path = require("path");
const [mode, target, work, project] = process.argv.slice(2);
const TYPES = { ".html": "text/html", ".mjs": "text/javascript", ".js": "text/javascript", ".wasm": "application/wasm", ".json": "application/json",
  ".zip": "application/zip", ".png": "image/png", ".webmanifest": "application/manifest+json" };
const fast = (p, n) => p.evaluate(n => { running = false; for (let i = 0; i < n; i++) step(); }, n);

(async () => {
  const browser = await chromium.launch(), out = { errors: [] };
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 1000 }, acceptDownloads: true });
  const p = await ctx.newPage();
  p.on("pageerror", e => out.errors.push(e.message));
  p.on("console", m => { if (m.type() === "error") out.errors.push("console: " + m.text()); });
  setTimeout(() => { console.log(JSON.stringify(Object.assign(out, { timeout: true }))); process.exit(1); }, 150000);
  if (mode === "page") {
    await p.setContent('<!doctype html><html><head><meta charset="utf-8"></head><body>' + fs.readFileSync(target, "utf8") + "</body></html>");
    await p.waitForFunction(() => P && !busy);
    out.loaded = await p.evaluate(() => [P.name, $("cfg-name").value, $("title").textContent, $("welcome").hidden, $("prj-open").hidden, $("prj-save").hidden]);
    await fast(p, 350);
    out.running = await p.evaluate(() => [plant.pump_on[0], plant.comp_on[0], val("CompState"), hist.length > 50, hist[hist.length - 1][3]]);
    await p.evaluate(() => { plant.hp_fault[0] = true; }); await fast(p, 50);
    out.tripped = await p.evaluate(() => [plant.comp_on[0], out("fault_lamp"), ALARMS.filter(i => get(i)).map(i => B[i].n)]);
    // the controller's own keys: Home page, first field (setpoint), up twice
    await p.evaluate(() => { for (const k of ["down", "enter", "up", "up", "enter"]) hmi.press(k); });
    out.setpoint = await p.evaluate(() => val("SP_Supply"));
    // the layout decides which devices there are to wire
    const rows = () => p.$$eval("#wiringform label span", o => o.map(x => x.textContent).filter(t => !t.startsWith("PLC")));
    out.devices = await rows();
    await p.selectOption("#lay-pumps", "2"); await p.selectOption("#lay-circuits", "2"); await p.selectOption("#lay-fs", "1");
    out.devicesAfter = await rows();
    out.sources = await p.$eval("#wr-di-3", s => [...s.options].map(o => o.textContent));
    out.modified = await p.evaluate(() => [plant.pumps, plant.circuits, plant.separate_flow_switches, $("cfg-note").textContent]);
  } else if (mode === "github") {
    // target = site folder, work = folder with a.ucjp (newest commit) and b.ucjp (the one before)
    const server = http.createServer((req, res) => { let f = decodeURIComponent(req.url.split("?")[0]).replace(/^\/app/, ""); if (f.endsWith("/")) f += "index.html";
      fs.readFile(target + f, (e, d) => { if (e) { res.writeHead(404); res.end(); } else { res.writeHead(200, { "content-type": TYPES[path.extname(f)] || "application/octet-stream" }); res.end(d); } }); });
    await new Promise(r => server.listen(0, r));
    const api = { calls: [], auth: new Set(), down: false };
    const commits = [
      { sha: "a".repeat(40), commit: { message: "Second version\n\nmore text", committer: { date: "2026-03-02T10:20:30Z" } } },
      { sha: "b".repeat(40), commit: { message: "First version", committer: { date: "2026-03-01T09:00:00Z" } } }];
    const trees = { ["a".repeat(40)]: [["machine/Chiller V2.ucjp", "1".repeat(40)], ["README.md", "9".repeat(40)]], ["b".repeat(40)]: [["machine/Chiller V1.ucjp", "2".repeat(40)]] };
    const blobs = { ["1".repeat(40)]: fs.readFileSync(path.join(work, "a.ucjp")), ["2".repeat(40)]: fs.readFileSync(path.join(work, "b.ucjp")) };
    await ctx.route("https://api.github.com/**", route => {
      const req = route.request(), u = new URL(req.url()), rest = u.pathname.replace("/repos/someone/machine", "");
      api.calls.push(rest + u.search); api.auth.add(req.headers().authorization || "none");
      if (api.down) return route.abort();
      if (!u.pathname.startsWith("/repos/someone/machine")) return route.fulfill({ status: 404, body: "{}" });
      if (req.headers().authorization !== "Bearer t0ken") return route.fulfill({ status: 401, body: "{}" });
      const json = body => route.fulfill({ status: 200, contentType: "application/json", headers: { "access-control-allow-origin": "*" }, body: JSON.stringify(body) });
      if (rest === "") return json({ default_branch: "main", private: true });
      if (rest === "/branches") return json([{ name: "main" }, { name: "work" }]);
      if (rest === "/commits") return json(u.searchParams.get("sha") === "main" ? commits : commits.slice(1));
      if (rest.startsWith("/git/trees/")) return json({ truncated: false, tree: (trees[rest.split("/")[3]] || []).map(([p2, sha]) => ({ path: p2, sha, type: "blob" })) });
      if (rest.startsWith("/git/blobs/")) return route.fulfill({ status: 200, contentType: "application/octet-stream", headers: { "access-control-allow-origin": "*" }, body: blobs[rest.split("/")[3]] });
      return route.fulfill({ status: 404, body: "{}" });
    });
    await p.goto(`http://localhost:${server.address().port}/app/`);
    await p.click("#welcome-github");
    await p.fill("#gh-repo", "https://github.com/someone/machine.git"); await p.fill("#gh-token", "wrong"); await p.click("#gh-connect");
    await p.waitForFunction(() => $("gh-note").textContent.includes("token"));
    out.badToken = await p.evaluate(() => $("gh-note").textContent);
    await p.fill("#gh-token", "t0ken"); await p.click("#gh-connect");
    await p.waitForFunction(() => $("gh-ucjp").options.length === 1 && $("gh-commit").options.length === 2);
    out.listed = await p.evaluate(() => [$("gh-repo").value, [...$("gh-branch").options].map(o => o.value), $("gh-branch").value,
      [...$("gh-commit").options].map(o => o.textContent), [...$("gh-ucjp").options].map(o => o.textContent), [...$("gh-tpf").options].map(o => o.textContent)]);
    await p.click("#gh-open"); await p.waitForFunction(() => P && !busy && $("gh-note").textContent.startsWith("Opened"), null, { timeout: 120000 });
    out.opened = await p.evaluate(() => [P.file, P.name, P.source, $("subtitle").textContent.split(":")[0], $("gh-note").textContent, P.configs.length]);
    await fast(p, 350); out.runs = await p.evaluate(() => [plant.pump_on[0], plant.comp_on[0]]);
    await p.selectOption("#gh-commit", "b".repeat(40)); await p.waitForFunction(() => $("gh-ucjp").selectedOptions[0].textContent.includes("V1"));
    await p.click("#gh-open"); await p.waitForFunction(() => P && P.file === "Chiller V1.ucjp" && !busy && $("gh-note").textContent.startsWith("Opened"), null, { timeout: 60000 });
    out.older = await p.evaluate(() => [P.file, P.source, P.configs.length]);
    const before = api.calls.length;
    api.down = true;                                     // GitHub unreachable: what was fetched before still opens
    await p.selectOption("#gh-commit", "a".repeat(40)); await p.waitForFunction(() => $("gh-ucjp").selectedOptions[0].textContent.includes("V2"));
    await p.click("#gh-open"); await p.waitForFunction(() => P && P.file === "Chiller V2.ucjp" && !busy && $("gh-note").textContent.startsWith("Opened"), null, { timeout: 60000 });
    out.offline = await p.evaluate(() => [P.file, P.source]);
    out.blobFetches = api.calls.filter(c => c.startsWith("/git/blobs/")).length;
    api.down = false;
    await p.waitForTimeout(300); await p.reload(); await p.waitForFunction(() => P && !busy, null, { timeout: 60000 });
    out.restored = await p.evaluate(() => [P.file, P.source, JSON.parse(localStorage.getItem("evcosim-github"))]);
    await p.click("#prj-github"); await p.waitForFunction(() => $("gh-commit").options.length === 2);
    await p.click("#gh-forget");
    out.forgotten = await p.evaluate(() => [JSON.parse(localStorage.getItem("evcosim-github")).token, $("gh-token").value]);
    out.auth = [...api.auth].sort(); out.sawApi = api.calls.slice(0, 6);
    server.close();
  } else {
    const server = http.createServer((req, res) => { let f = decodeURIComponent(req.url.split("?")[0]).replace(/^\/app/, ""); if (f.endsWith("/")) f += "index.html";
      fs.readFile(target + f, (e, d) => { if (e) { res.writeHead(404); res.end(); } else { res.writeHead(200, { "content-type": TYPES[path.extname(f)] || "application/octet-stream" }); res.end(d); } }); });
    await new Promise(r => server.listen(0, r));
    const url = `http://localhost:${server.address().port}/app/`;          // a sub-path, as on GitHub Pages
    await p.addInitScript(() => { for (const k of ["showOpenFilePicker", "showSaveFilePicker"]) Object.defineProperty(window, k, { value: undefined, configurable: true }); });
    const choose = async (button, file) => { const [fc] = await Promise.all([p.waitForEvent("filechooser"), p.click(button)]); await fc.setFiles(file); };
    await p.goto(url);
    out.welcome = await p.evaluate(() => [!$("welcome").hidden, $("main").hidden, !$("welcome-sample").hidden]);
    await p.click("#welcome-sample"); await p.waitForFunction(() => P && !busy, null, { timeout: 120000 });
    out.sample = await p.evaluate(() => [P.file, P.name, $("cfg-name").value, P.configs.length, $("prj-note").textContent]);
    await fast(p, 350);
    out.sampleRuns = await p.evaluate(() => [plant.pump_on[0], plant.comp_on[0]]);
    await choose("#prj-open", project); await p.waitForFunction(f => P && P.file === f && !busy, path.basename(project), { timeout: 60000 });
    await p.fill("#prj-name", "Renamed <&> here"); await p.dispatchEvent("#prj-name", "change");
    await p.selectOption("#lay-pumps", "2"); await p.fill("#cfg-name", "Two pumps"); await p.click("#cfg-keep");
    const [dl] = await Promise.all([p.waitForEvent("download"), p.click("#prj-save")]);
    await dl.saveAs(path.join(work, "saved.ucjp")); out.saved = [dl.suggestedFilename(), await p.evaluate(() => $("prj-note").textContent)];
    const [dl2] = await Promise.all([p.waitForEvent("download"), p.click("#cfg-save")]);
    await dl2.saveAs(path.join(work, "saved.json")); out.savedConfig = dl2.suggestedFilename();
    await p.selectOption("#cfg-list", "0"); await p.waitForTimeout(200);
    await choose("#cfg-open", path.join(work, "saved.json")); await p.waitForFunction(() => $("cfg-name").value === "Two pumps");
    out.configOpened = await p.evaluate(() => [wiring.layout.pumps, $("cfg-note").textContent]);
    fs.writeFileSync(path.join(work, "bad.ucjp"), "not a project"); await choose("#prj-open", path.join(work, "bad.ucjp")); await p.waitForTimeout(500);
    out.bad = await p.evaluate(() => [$("prj-note").textContent, P.name]);
    await p.waitForTimeout(300); await p.reload(); await p.waitForFunction(() => P && !busy, null, { timeout: 60000 });
    out.restored = await p.evaluate(() => [P.file, P.name, $("cfg-name").value, P.configs.map(c => c.name), pyModule === null]);
    await p.evaluate(() => navigator.serviceWorker.ready); await p.waitForTimeout(2500);
    await ctx.setOffline(true); await p.reload(); await p.waitForFunction(() => P && !busy, null, { timeout: 60000 });
    await choose("#prj-open", project); await p.waitForFunction(() => P && P.name === "Sample_Chiller" && !busy, null, { timeout: 120000 });
    out.offline = await p.evaluate(() => [navigator.onLine, P.name, $("prj-note").textContent]);
    server.close();
  }
  console.log(JSON.stringify(out));
  await browser.close(); process.exit(0);
})().catch(e => { console.log(JSON.stringify({ crash: String(e && e.stack || e) })); process.exit(1); });
