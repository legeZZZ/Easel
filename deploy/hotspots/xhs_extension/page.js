(() => {
  const origin = location.origin;
  const platform = origin === 'https://channels.weixin.qq.com' ? 'wechat_channels' : origin === 'https://creator.douyin.com' ? 'douyin' : 'xiaohongshu';
  let snapshot = null;
  let accountSeen = false;
  let listSeen = false;
  let pendingRead;
  let toast;
  let toastTimer;

  function completeRead(reason, authCode) {
    if (!pendingRead) return;
    const {reply, timeout} = pendingRead;
    pendingRead = null;
    clearTimeout(timeout);
    if (platform === 'wechat_channels' && reason) {
      reply({reason, authCode: Number.isSafeInteger(authCode) ? authCode : null, accountSeen: false, listSeen: false});
    } else reply({snapshot, accountSeen, listSeen});
  }

  function registrationField(label, value) {
    const heading = document.createElement('div');
    heading.style.cssText = 'display:flex;align-items:center;justify-content:space-between;margin:12px 0 4px;font-weight:600;';
    heading.textContent = label;
    const content = document.createElement('div');
    content.style.cssText = 'background:#fff1;padding:7px 9px;border-radius:5px;overflow-wrap:anywhere;user-select:text;';
    toast.append(heading, content);
    if (!value) {
      content.textContent = '未读到主页标识，请刷新抖音作品管理页重试。也可仅用数字 UID 登记，主页链接留空。';
      return;
    }
    content.textContent = value;
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.textContent = '复制';
    copy.setAttribute('aria-label', '复制' + label);
    copy.style.cssText = 'background:#d7f6ec;color:#12453e;border:0;border-radius:5px;padding:4px 10px;cursor:pointer;';
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(value);
        copy.textContent = '已复制';
      } catch {
        copy.textContent = '请手动选中复制';
      }
      setTimeout(() => { copy.textContent = '复制'; }, 2500);
    };
    heading.append(copy);
  }

  function uploadStatus(message) {
    if (!toast) {
      const layer = document.createElement('div');
      layer.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:2147483647;max-width:min(360px,calc(100vw - 36px));';
      const root = layer.attachShadow({mode: 'closed'});
      toast = document.createElement('div');
      toast.setAttribute('role', 'status');
      toast.style.cssText = 'max-height:calc(100vh - 64px);overflow:auto;padding:12px 15px;background:#142e3b;color:white;border-radius:8px;box-shadow:0 4px 18px #0003;font:14px/1.55 system-ui,sans-serif;overflow-wrap:anywhere;';
      root.append(toast);
      document.documentElement.append(layer);
    }
    clearTimeout(toastTimer);
    toast.hidden = false;
    toast.style.borderLeft = `4px solid ${message.level === 'error' ? '#ed8787' : '#76d3ba'}`;
    toast.textContent = message.text;
    toast.style.whiteSpace = 'pre-line';
    toast.style.userSelect = 'text';
    if (message.level === 'binding') {
      toast.style.borderLeftColor = '#ffca79';
      if (message.registration) {
        const instruction = document.createElement('div');
        instruction.style.cssText = 'margin-top:12px;color:#ffda9a;font-weight:600;';
        instruction.textContent = '请在工作台「账号管理」核对以下登记信息';
        toast.append(instruction);
        registrationField('平台账号标识', message.registration.uid);
        if (platform === 'douyin') registrationField('主页分享链接', message.registration.profileUrl);
        const foot = document.createElement('div');
        foot.style.marginTop = '10px';
        foot.textContent = '确认是本人账号后，保存并重新点击插件上传。';
        toast.append(foot);
      }
      const close = document.createElement('button');
      close.textContent = '关闭';
      close.style.cssText = 'display:block;margin-top:8px;cursor:pointer;';
      close.onclick = () => { toast.hidden = true; };
      toast.append(close);
      return;
    }
    if (message.level !== 'pending') toastTimer = setTimeout(() => { toast.hidden = true; }, 9000);
  }

  window.addEventListener('message', event => {
    if (event.source !== window || event.origin !== origin || event.data?.type !== 'MCN_NOTE_OBSERVATION_V2') return;
    const {accountId, accountProfileId, latestList} = event.data;
    accountSeen = (platform === 'wechat_channels' ? /^[\w.-][\w.@-]{0,119}$/ : platform === 'douyin' ? /^[1-9]\d{0,29}$/ : /^[a-f0-9]{24}$/).test(accountId || '');
    listSeen = Boolean(latestList);
    if (!accountSeen || !latestList) {
      snapshot = null;
    } else if (snapshot?.accountId !== accountId || snapshot.sequence !== latestList.sequence || snapshot.accountProfileId !== accountProfileId) {
      snapshot = {platform, accountId, accountProfileId, sequence: latestList.sequence, batchId: crypto.randomUUID(), list: latestList};
    }
    if (platform !== 'wechat_channels' || (pendingRead && pendingRead.readId === event.data.readId)) {
      completeRead(event.data.reason, event.data.authCode);
    }
  });
  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (sender.id !== chrome.runtime.id) return;
    if (message?.type === 'NOTE_UPLOAD_STATUS') {
      uploadStatus(message);
      return;
    }
    if (message?.type === 'READ_LOADED_NOTES') {
      completeRead();
      const readId = platform === 'wechat_channels' ? crypto.randomUUID() : undefined;
      pendingRead = {reply, readId, timeout: setTimeout(() => completeRead('timeout'), readId ? 1500 : 350)};
      window.postMessage({type: 'MCN_NOTE_OBSERVATION_READ_V2', readId}, origin);
      return true;
    }
  });
  window.postMessage({type: 'MCN_NOTE_OBSERVATION_READ_V2'}, origin);
})();
