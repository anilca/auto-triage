importScripts("local.js");
const base = "http://127.0.0.1:" + local.port;
chrome.action.onClicked.addListener(() => chrome.tabs.create({url: base}));

let creating;
async function ensureWatcher() {
  const {watchId} = await chrome.storage.session.get("watchId");
  if (watchId && await chrome.tabs.get(watchId).catch(() => null)) return watchId;
  const tab = await chrome.tabs.create({url:"https://teams.cloud.microsoft/",active:false});
  await chrome.storage.session.set({watchId:tab.id});
  return tab.id;
}
async function initialize(tabId) {
  if (local.since === undefined) return {profile:local.profile};
  creating ??= ensureWatcher().finally(() => { creating = null; });
  const owner = await creating;
  return {profile:local.profile,watch:owner===tabId,since:local.since,hours:local.hours};
}
// A background content script can lose its timer when Chrome suspends a tab.
// Wake only the dedicated reader. Never create an approval or send request here.
const alarmName = "relay-mentions";
async function wakeWatcher() {
  const {watchId} = await chrome.storage.session.get("watchId");
  const tab = watchId && await chrome.tabs.get(watchId).catch(() => null);
  if (!tab) return initialize(null);
  if (tab.discarded && tab.url?.startsWith("https://teams.cloud.microsoft/")) {
    await chrome.tabs.reload(watchId);
    return;
  }
  if (tab.status !== "complete" || !tab.url?.startsWith("https://teams.cloud.microsoft/")) return;
  const reply = await chrome.tabs.sendMessage(watchId, {scanMentions:true}).catch(() => null);
  if (reply?.watching) return;
  // Reload only a confirmed Teams watcher with a missing content script.
  const current = await chrome.tabs.get(watchId).catch(() => null);
  if (current?.status === "complete" && current.url === tab.url && !current.active) {
    await chrome.tabs.reload(watchId);
  }
}
if (local.since !== undefined) {
  const startWatcher = async () => {
    await chrome.alarms.create(alarmName, {periodInMinutes:0.5});
    await initialize(null);
  };
  chrome.runtime.onInstalled.addListener(startWatcher);
  chrome.runtime.onStartup.addListener(startWatcher);
  chrome.alarms.onAlarm.addListener(alarm => {
    if (alarm.name === alarmName) return wakeWatcher().catch(() => {});
  });
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.frameId !== 0 || !sender.url?.startsWith("https://teams.cloud.microsoft/")) return;
  const tabId = sender.tab.id;
  if (message.init) {
    initialize(tabId).then(config => respond({...config, approvalOnly: local.approvalOnly === true})).catch(() => respond(null));
    return true;
  }
  fetch(base + "/chrome", {
    method: "POST", redirect: "error", credentials: "omit",
    headers: {"Content-Type": "application/json", "X-Relay-Key": local.secret},
    body: JSON.stringify(message), signal: AbortSignal.timeout(6000)
  }).then(response => {
    if (!response.ok) throw new Error();
    return response.json();
  }).then(async result => {
    if (message.approval === "claim" && result.approved && result.ticket) {
      // Background tabs can reject editor focus. Activate only the verified tab.
      await chrome.tabs.update(tabId, {active:true}).catch(() => {});
    }
    if (message.approval === "lookup" && local.approvalOnly && result.open) {
      const url = new URL(result.open);
      if (url.origin === "https://teams.cloud.microsoft" && /^\/l\/message\/[^/]+\/\d{13}$/.test(url.pathname)) {
        chrome.tabs.create({url:url.href,active:true}).catch(() => {});
      }
    }
    if (!message.approval) chrome.action.setBadgeText({tabId, text: message.status === "profile" ? "ID" : ""});
    respond(result);
  }).catch(() => {
    chrome.action.setBadgeText({tabId, text: "OFF"});
    respond({});
  });
  return true;
});
