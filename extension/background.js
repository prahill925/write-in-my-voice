// Relays requests from the Gmail page (content.js) to the writing server, adding the token.
//
// Which server:
// 1. config.json, if the extension folder has one (Patrick's Mac):
//      {"port": 37615, "token": "..."}                        the server on this Mac (scripts/voice_server.py,
//                                                             which writes this file on first start)
//      plus "server": "https://…fly.dev" and "hosted_token"   the hosted server instead (hosted/switch_button.py)
// 2. Otherwise (friends' copies, which ship without config.json): the hosted server, with the
//    access token the welcome page saved at sign-up (chrome.storage.local).
// With neither, the welcome page opens so the user can sign up.
importScripts('mailparse.js');   // SERVER

const ALLOWED_PATH = /^\/(health|me|jobs(\/[\w-]+(\/(more|inserted|sent))?)?)$/;
let configPromise = null;

function loadConfig() {
  if (!configPromise) {
    configPromise = fetch(chrome.runtime.getURL('config.json'))
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null);
  }
  return configPromise;
}

async function target() {
  const cfg = await loadConfig();
  if (cfg && typeof cfg.server === 'string' && cfg.server.startsWith('https://')) {
    return { base: cfg.server.replace(/\/+$/, ''), headers: { Authorization: `Bearer ${cfg.hosted_token || cfg.token}` }, hosted: true };
  }
  if (cfg && cfg.port && cfg.token) {
    return { base: `http://127.0.0.1:${cfg.port}`, headers: { 'X-Voice-Token': cfg.token }, hosted: false };
  }
  const { token } = await chrome.storage.local.get('token');
  if (token) return { base: SERVER, headers: { Authorization: `Bearer ${token}` }, hosted: true, signedUp: true };
  return null;
}

function openWelcome() {
  chrome.tabs.create({ url: chrome.runtime.getURL('welcome.html') });
}

chrome.runtime.onInstalled.addListener(async (details) => {
  if (details.reason === 'install' && !(await target())) openWelcome();
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (sender.id !== chrome.runtime.id || !msg || !ALLOWED_PATH.test(msg.path || '')) {
    sendResponse({ ok: false, error: 'Refused.' });
    return false;
  }
  (async () => {
    const t = await target();
    if (!t) {
      openWelcome();
      sendResponse({ ok: false, kind: 'setup', error: 'Finish setting up Write in my voice in the tab that just opened.' });
      return;
    }
    try {
      const res = await fetch(`${t.base}${msg.path}`, {
        method: msg.method || 'GET',
        headers: { 'Content-Type': 'application/json', ...t.headers },
        body: msg.body ? JSON.stringify(msg.body) : undefined,
      });
      let data = {};
      try {
        data = await res.json();
      } catch (_) {}
      if (res.status === 401 && t.signedUp) {
        openWelcome();
        data = { error: 'Your sign-in has ended. Sign in again in the tab that just opened.' };
      }
      sendResponse({ ok: res.ok, status: res.status, data, hosted: t.hosted });
    } catch (e) {
      sendResponse({ ok: false, kind: 'offline', hosted: t.hosted, error: String((e && e.message) || e) });
    }
  })();
  return true; // keep the channel open for the async response
});
