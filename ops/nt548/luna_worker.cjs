// Windows-only lab launcher. Only a pipe carries the temporary local key.
const path = require("node:path");
const fs = require("node:fs");
const { spawn } = require("node:child_process");
const api = require(path.join(process.env.APPDATA, "npm/node_modules/9router/src/cli/api/client.js"));
api.configure({ host: "127.0.0.1" });
const root = path.join(__dirname, "state", "e2e");
const session = JSON.parse(fs.readFileSync(path.join(root, "luna-session.json"), "utf8"));
const stop = path.join(root, session.prefix + ".stop");
const name = session.prefix + "-local";

async function keys() {
  const r = await api.getApiKeys();
  if (!r.success || !Array.isArray(r.data.keys)) throw Error("Cannot list local keys");
  return r.data.keys;
}

async function run() {
  if (Date.now() >= session.until * 1000 || fs.existsSync(stop)) throw Error("Session closed");
  const accounts = (await api.getProviders()).data.connections.filter(c => c.provider === "codex" && c.isActive);
  if (!accounts.length || accounts.some(c => c.providerSpecificData?.chatgptPlanType !== "free") ||
      !accounts.some(c => c.testStatus === "active")) {
    throw Error("Expected active Free demo accounts only");
  }
  if ((await keys()).some(k => k.name === name)) throw Error("Key already exists");
  const result = await api.createApiKey(name);
  if (!result.success) throw Error("Key creation failed");
  const { key, id } = result.data;
  try {
    if (!key || !id) throw Error("Incomplete local key");
    const child = spawn(path.resolve(__dirname, "../../.venv/Scripts/python.exe"),
      ["-u", path.join(__dirname, "luna_bridge.py"), "worker"], {
        windowsHide: true, stdio: ["pipe", "inherit", "inherit"],
        env: { ...process.env, PYTHONPATH: path.join(root, "luna-sdk"), NT548_STOP_FILE: stop }
      });
    const shutdown = () => fs.writeFileSync(stop, "stop");
    process.once("SIGINT", shutdown);
    process.once("SIGTERM", shutdown);
    const done = new Promise((resolve, reject) => {
      child.once("error", reject);
      child.once("exit", resolve);
    });
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify({ ...session, key }) + "\n");
    const watchdog = setTimeout(() => child.kill(), Math.max(0, session.until * 1000 - Date.now()) + 30000);
    try {
      if ((await done) !== 0) process.exitCode = 1;
    } finally {
      clearTimeout(watchdog);
    }
  } finally {
    const mine = (await keys()).filter(k => k.name === name && (!id || k.id === id));
    if (mine.length === 1) await api.deleteApiKey(mine[0].id);
    if ((await keys()).some(k => k.name === name)) throw Error("Verify key revocation");
    console.log("Temporary key removed");
  }
}

run().catch(e => { console.error("Worker failed:", e.name); process.exitCode = 1; });
