chrome.runtime.onMessage.addListener((message, sender) => {
  if (message.type === "MAP_OPEN_POPUP" && sender.tab) {
    chrome.storage.session.set({last_tab_id: sender.tab.id});
  }
});
