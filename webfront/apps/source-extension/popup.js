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
  const saved = await chrome.storage.local.get(["api", "token"]);
  $("api").value = saved.api || "http://localhost:8040";
  $("token").value = saved.token || "";
  await extract();
}

$("extract").addEventListener("click", () => extract().catch((e) => setStatus(String(e), true)));
$("import").addEventListener("click", async () => {
  const api = $("api").value.replace(/\/$/, "");
  const token = $("token").value;
  const body = {
    source_channel: $("channel").value,
    external_product_id: $("externalId").value,
    source_url: $("url").value,
    title: $("title").value,
    description: $("description").value,
    price_cents: Number($("price").value || 0),
    supplier_cost_cents: Number($("cost").value || 0),
    idempotency_key: `${$("channel").value}:${$("externalId").value}`
  };
  if (!api || !token || !body.external_product_id || !body.title) {
    setStatus("请填写 API、Token、商品 ID 和标题", true);
    return;
  }
  await chrome.storage.local.set({api, token});
  setStatus("提交中…");
  try {
    const response = await fetch(`${api}/v1/erp/agent/source-import`, {
      method: "POST",
      headers: {"Authorization": `Bearer ${token}`, "Content-Type": "application/json"},
      body: JSON.stringify(body)
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
    setStatus(`已创建 Agent Run：${data.run_id}\n状态：${data.status}`);
  } catch (e) {
    setStatus(`提交失败：${e}`, true);
  }
});

loadSettings().catch((e) => setStatus(String(e), true));
