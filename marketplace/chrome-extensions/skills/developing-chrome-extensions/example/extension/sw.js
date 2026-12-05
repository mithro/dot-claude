// Runs once when the extension is installed or reloaded.
chrome.runtime.onInstalled.addListener(() => chrome.storage.local.set({installed: true}));
