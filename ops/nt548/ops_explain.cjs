// One synthetic incident or aggregate database sample per request. No credentials go to AWS.
const path = require("node:path");
const fs = require("node:fs");
const api = require(path.join(process.env.APPDATA, "npm/node_modules/9router/src/cli/api/client.js"));
api.configure({host: "127.0.0.1"});
const name = "nt548-local-incident-demo";

async function mine() {
  const r = await api.getApiKeys();
  if (!r.success || !Array.isArray(r.data.keys)) throw Error("Unavailable");
  return r.data.keys.filter(k => k.name === name);
}

async function main() {
  const {prompt} = JSON.parse(fs.readFileSync(0, "utf8"));
  const free = (await api.getProviders()).data.connections.filter(c => c.provider === "codex" && c.isActive);
  if (!free.some(c=>c.testStatus==="active") || free.some(c=>c.providerSpecificData?.chatgptPlanType !== "free"))
    throw Error("Free demo connections only");
  if ((await mine()).length) throw Error("Key in use");
  const result = await api.createApiKey(name);
  if (!result.success) throw Error("No key");
  const {key, id} = result.data;
  let content;
  try {
    if (!id || !key) throw Error("Incomplete key");
    const res = await fetch("http://127.0.0.1:20128/v1/chat/completions", {
      method:"POST", signal:AbortSignal.timeout(42000), redirect:"error",
      headers:{"content-type":"application/json",authorization:"Bearer "+key},
      body:JSON.stringify({model:"cx/gpt-6-luna",reasoning_effort:"none",max_completion_tokens:800,
        messages:[{role:"user",content:prompt}],stream:false})
    });
    if (!res.ok) throw Error("Provider unavailable");
    const body = await res.json();
    if (!/^(cx\/)?gpt-6-luna(?:-[0-9-]+)?$/.test(body.model)) throw Error("Unexpected model");
    content = body.choices[0].message.content;
  } finally {
    const keys = (await mine()).filter(k => !id || k.id===id);
    if (keys.length === 1) await api.deleteApiKey(keys[0].id);
    if ((await mine()).length) throw Error("Verify key removal");
  }
  process.stdout.write(content);
}

main().catch(()=>{process.exitCode=1;});
