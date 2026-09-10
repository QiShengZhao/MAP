const $ = (id) => document.getElementById(id);

function setStatus(text, error = false) {
  $("status").textContent = text;
  $("status").style.color = error ? "#c62828" : "#63708a";
}

function fill(data) {
  if (!data) return;
  for (const [id, key] of [["channel", "source_channel"], ["externalId", "external_product_id"], ["title", "title"], ["url", "source_url"], ["cost", "supplier_cost_cents"], ["description", "description"]]) {
    if (data[key] !== undefined) $(id).value = data[key];
  }
}

function currentBody() {
  return {
    source_channel: $("channel").value,
    external_product_id: $("externalId").value,
    source_url: $("url").value,
    title: $("title").value,
    description: $("description").value,
    price_cents: Number($("price").value || 0),
    supplier_cost_cents: Number($("cost").value || 0),
    idempotency_key: `${$("channel").value}:${$("externalId").value}`
  };
}

async function enqueue(body) {
  const saved = await chrome.storage.local.get({pending_imports: []});
  const queue = saved.pending_imports.filter((item) =>
    item.body.idempotency_key !== body.idempotency_key);
  queue.push({body, queued_at: new Date().toISOString()});
  await chrome.storage.local.set({pending_imports: queue});
  return queue.length;
}

function apiPermission(api) {
  let parsed;
  try { parsed = new URL(api); }
  catch (_) { throw new Error("ERP API 地址无效"); }
  if (parsed.username || parsed.password) throw new Error("ERP API 地址不得包含账号或密码");
  const localHttp = parsed.protocol === "http:" && ["localhost", "127.0.0.1"].includes(parsed.hostname);
  if (parsed.protocol !== "https:" && !localHttp) {
    throw new Error("ERP API 必须使用 HTTPS（仅本机开发可用 HTTP）");
  }
  return `${parsed.origin}/*`;
}

async function ensureApiPermission(api, request = false) {
  const origin = apiPermission(api);
  const spec = {origins: [origin]};
  if (await chrome.permissions.contains(spec)) return;
  if (!request || !(await chrome.permissions.request(spec))) {
    throw new Error(`未授权访问 ERP 源站：${new URL(api).origin}`);
  }
}

async function connectionSettings() {
  const [local, session] = await Promise.all([
    chrome.storage.local.get(["api"]),
    chrome.storage.session.get(["token"]),
  ]);
  return {api: local.api || "", token: session.token || ""};
}

async function sendBody(body) {
  const saved = await connectionSettings();
  const api = (saved.api || "").replace(/\/$/, "");
  if (!api || !saved.token) throw new Error("API 或 Token 未配置");
  await ensureApiPermission(api);
  const response = await fetch(`${api}/v1/erp/agent/source-import`, {
    method: "POST",
    headers: {"Authorization": `Bearer ${saved.token}`, "Content-Type": "application/json"},
    body: JSON.stringify(body),
    credentials: "omit",
    redirect: "error",
    referrerPolicy: "no-referrer"
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
  return data;
}

async function retryQueue() {
  const saved = await chrome.storage.local.get({pending_imports: []});
  if (!saved.pending_imports.length) { setStatus("本地队列为空"); return; }
  const remain = [];
  for (const item of saved.pending_imports) {
    try { await sendBody(item.body); }
    catch (_) { remain.push(item); }
  }
  await chrome.storage.local.set({pending_imports: remain});
  setStatus(remain.length ? `仍有 ${remain.length} 条待重试` : "本地队列已全部提交");
}

async function extract() {
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  try {
    const data = await chrome.tabs.sendMessage(tab.id, {type: "MAP_EXTRACT"});
    fill(data);
  } catch (_) {
    const result = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: () => ({
      source_channel: location.hostname.includes("1688") ? "1688" : location.hostname.includes("alibaba") ? "alibaba" : "wholesaler",
      external_product_id: location.href,
      source_url: location.href,
      title: document.querySelector('meta[property="og:title"]')?.content || document.title,
      description: document.querySelector('meta[name="description"]')?.content || "",
      supplier_cost_cents: 0,
      price_cents: 0,
      variants: [],
      images: [document.querySelector('meta[property="og:image"]')?.content].filter(Boolean)
    })});
    fill(result[0]?.result);
  }
}

async function loadSettings() {
  const saved = await connectionSettings();
  $("api").value = saved.api || "http://localhost:8040";
  $("token").value = saved.token || "";
  await extract();
}

$("extract").addEventListener("click", () => extract().catch((e) => setStatus(String(e), true)));
$("import").addEventListener("click", async () => {
  const api = $("api").value.replace(/\/$/, "");
  const token = $("token").value;
  const body = currentBody();
  if (!api || !token || !body.external_product_id || !body.title) {
    setStatus("请填写 API、Token、商品 ID 和标题", true);
    return;
  }
  try {
    await ensureApiPermission(api, true);
  } catch (e) {
    setStatus(String(e), true);
    return;
  }
  await Promise.all([
    chrome.storage.local.set({api}),
    chrome.storage.session.set({token}),
  ]);
  setStatus("提交中…");
  try {
    const data = await sendBody(body);
    setStatus(`已创建 Agent Run：${data.run_id}\n状态：${data.status}`);
  } catch (e) {
    const count = await enqueue(body);
    setStatus(`提交失败，已保存到本地队列（${count} 条）：${e}`, true);
  }
});

$("retry").addEventListener("click", () => retryQueue().catch((e) => setStatus(String(e), true)));

loadSettings().catch((e) => setStatus(String(e), true));
