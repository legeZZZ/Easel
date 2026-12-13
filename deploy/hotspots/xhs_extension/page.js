(() => {
  const origin = location.origin;
  const platform = origin === 'https://creator.douyin.com' ? 'douyin' : 'xiaohongshu';
  let snapshot = null;
  let accountSeen = false;
  let listSeen = false;
  let pendingRead;
  let toast;
  let toastTimer;

  function completeRead() {
    if (!pendingRead) return;
    const {reply, timeout} = pendingRead;
    pendingRead = null;
    clearTimeout(timeout);
    reply({snapshot, accountSeen, listSeen});
  }

  function uploadStatus(message) {
    if (!toast) {
      const layer = document.createElement('div');
      layer.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:2147483647;max-width:min(360px,calc(100vw - 36px));';
      const root = layer.attachShadow({mode: 'closed'});
      toast = document.createElement('div');
      toast.setAttribute('role', 'status');
      toast.style.cssText = 'padding:12px 15px;background:#142e3b;color:white;border-radius:8px;box-shadow:0 4px 18px #0003;font:14px/1.55 system-ui,sans-serif;overflow-wrap:anywhere;';
      root.append(toast);
      document.documentElement.append(layer);
    }
    clearTimeout(toastTimer);
    toast.hidden = false;
    toast.style.borderLeft = `4px solid ${message.level === 'error' ? '#ed8787' : '#76d3ba'}`;
    toast.textContent = message.text;
    if (message.level !== 'pending') toastTimer = setTimeout(() => { toast.hidden = true; }, 9000);
  }

  window.addEventListener('message', event => {
    if (event.source !== window || event.origin !== origin || event.data?.type !== 'MCN_NOTE_OBSERVATION_V2') return;
    const {accountId, accountProfileId, latestList} = event.data;
    accountSeen = (platform === 'douyin' ? /^[1-9]\d{0,29}$/ : /^[a-f0-9]{24}$/).test(accountId || '');
    listSeen = Boolean(latestList);
    if (!accountSeen || !latestList) {
      snapshot = null;
    } else if (snapshot?.accountId !== accountId || snapshot.sequence !== latestList.sequence || snapshot.accountProfileId !== accountProfileId) {
      snapshot = {platform, accountId, accountProfileId, sequence: latestList.sequence, batchId: crypto.randomUUID(), list: latestList};
    }
    completeRead();
  });
  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (sender.id !== chrome.runtime.id) return;
    if (message?.type === 'NOTE_UPLOAD_STATUS') {
      uploadStatus(message);
      return;
    }
    if (message?.type === 'READ_LOADED_NOTES') {
      completeRead();
      pendingRead = {reply, timeout: setTimeout(completeRead, 350)};
      window.postMessage({type: 'MCN_NOTE_OBSERVATION_READ_V2'}, origin);
      return true;
    }
  });
  window.postMessage({type: 'MCN_NOTE_OBSERVATION_READ_V2'}, origin);
})();
