chrome.runtime.onMessage.addListener((message, sender) => {
  if (message.type === "MAP_OPEN_POPUP" && sender.tab) {
    chrome.storage.session.set({last_tab_id: sender.tab.id});
  }
});

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create("supplier-retry", {periodInMinutes: 15});
});

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name !== "supplier-retry") return;
  const saved = await chrome.storage.local.get({pending_imports: [], api: "", token: ""});
  if (!saved.api || !saved.token || !saved.pending_imports.length) return;
  const remain = [];
  for (const item of saved.pending_imports) {
    try {
      const response = await fetch(`${saved.api.replace(/\/$/, "")}/v1/erp/agent/source-import`, {
        method: "POST",
        headers: {"Authorization": `Bearer ${saved.token}`, "Content-Type": "application/json"},
        body: JSON.stringify(item.body)
      });
      if (!response.ok) remain.push(item);
    } catch (_) {
      remain.push(item);
    }
  }
  await chrome.storage.local.set({pending_imports: remain});
});
