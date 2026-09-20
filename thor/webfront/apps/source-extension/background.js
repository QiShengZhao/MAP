chrome.runtime.onMessage.addListener((message, sender) => {
  if (message.type === "MAP_OPEN_POPUP" && sender.tab) {
    chrome.storage.session.set({last_tab_id: sender.tab.id});
  }
});

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create("supplier-retry", {periodInMinutes: 15});
});

function allowedApiOrigin(value) {
  let parsed;
  try { parsed = new URL(value); } catch (_) { return ""; }
  if (parsed.username || parsed.password) return "";
  const localHttp = parsed.protocol === "http:" &&
    ["localhost", "127.0.0.1"].includes(parsed.hostname);
  if (parsed.protocol !== "https:" && !localHttp) return "";
  return parsed.origin;
}

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name !== "supplier-retry") return;
  const [saved, session] = await Promise.all([
    chrome.storage.local.get({pending_imports: [], api: ""}),
    chrome.storage.session.get({token: ""}),
  ]);
  if (!saved.api || !session.token || !saved.pending_imports.length) return;
  const apiOrigin = allowedApiOrigin(saved.api);
  if (!apiOrigin) return;
  const origin = `${apiOrigin}/*`;
  if (!(await chrome.permissions.contains({origins: [origin]}))) return;
  const remain = [];
  for (const item of saved.pending_imports) {
    try {
      const response = await fetch(`${saved.api.replace(/\/$/, "")}/v1/erp/agent/source-import`, {
        method: "POST",
        headers: {"Authorization": `Bearer ${session.token}`, "Content-Type": "application/json"},
        body: JSON.stringify(item.body),
        credentials: "omit",
        redirect: "error",
        referrerPolicy: "no-referrer"
      });
      if (!response.ok) remain.push(item);
    } catch (_) {
      remain.push(item);
    }
  }
  await chrome.storage.local.set({pending_imports: remain});
});
