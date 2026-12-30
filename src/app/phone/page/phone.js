/* 手机摄像头（2026-12）：手机浏览器里取摄像头，把 JPEG 帧推给本机那个 https 小服务。
 *
 * 为什么是「canvas 抽帧 + JPEG」而不是 WebRTC：
 * 桌面那头有两个渲染进程（主界面预览 + 绿幕窗口），WebRTC 要各自建一条连接、各自处理
 * 信令与重连；JPEG 帧由服务端转成 MJPEG，桌面两边只是各挂一个 <img>，谁也不用抢手机。
 * 代价是延迟 200~400ms——「手机当第二机位 / 拍商品 / 拍手写」完全够用。
 *
 * 这个页面只做四件事：开摄像头 → 按画质抽帧 → 走 WebSocket 发出去 → 断了自己重连。
 */
(function () {
  'use strict';

  var video = document.getElementById('v');
  var stage = document.getElementById('stage');
  var hint = document.getElementById('hint');
  var statusEl = document.getElementById('status');
  var btnStart = document.getElementById('btnStart');
  var btnStop = document.getElementById('btnStop');
  var btnFlip = document.getElementById('btnFlip');
  var btnTorch = document.getElementById('btnTorch');
  var qualityEl = document.getElementById('quality');

  /* 三档画质：w 是目标宽度上限，fps 是每秒最多发多少帧。
     手机上「抽帧 + JPEG 编码」是 CPU 活，1080p 只给 10fps，别让手机烫到掉帧。 */
  var PRESETS = {
    smooth: { w: 960, fps: 15, q: 0.62 },
    hd: { w: 1280, fps: 15, q: 0.68 },
    full: { w: 1920, fps: 10, q: 0.72 }
  };

  var token = new URLSearchParams(location.search).get('t') || '';
  var stream = null;
  var track = null;
  var ws = null;
  var loopTimer = 0;
  var usingRVFC = false;
  /* 抽帧循环的代次：换镜头 / 换画质会重新 startLoop，旧的那条 requestVideoFrameCallback
     链还在（sharing 仍为 true），不认代次就会两条链一起发、帧率和 CPU 直接翻倍。 */
  var loopGen = 0;
  var reconnecting = 0;
  var sharing = false;     /* 用户点了「开始共享」，断线后要自动重连 */
  var encoderBusy = false;
  var facing = 'environment';  /* 默认后置：拍商品 / 拍手写都是后置 */
  var torchOn = false;
  var canvas = document.createElement('canvas');
  var ctx = canvas.getContext('2d');
  var wakeLock = null;
  var sentFrames = 0;
  var sentBytes = 0;

  function setStatus(text, kind) {
    statusEl.textContent = text;
    statusEl.className = 's' + (kind ? ' ' + kind : '');
  }

  function showHint(title, detail) {
    hint.innerHTML = '';
    var a = document.createElement('strong');
    a.textContent = title || '';
    hint.appendChild(a);
    if (detail) {
      var b = document.createElement('span');
      b.innerHTML = detail;
      hint.appendChild(b);
    }
  }

  /* 环境检查放在最前面：不是 https（或证书没被信任）时浏览器**根本不给** mediaDevices，
     这时候提示「摄像头打不开」只会让人以为手机坏了。 */
  function mediaReady() {
    return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
  }

  function explainMediaMissing() {
    stage.classList.add('error', 'idle');
    setStatus('这个页面拿不到摄像头', 'err');
    if (!location.protocol.startsWith('https')) {
      showHint('要用 https 打开才行', '浏览器只允许 https 页面开摄像头。请从电脑上的二维码重新扫一次。');
    } else {
      showHint('证书还没被信任', '点页面上的「高级 → 继续前往」（Safari：显示详细信息 → 访问此网站），再刷新本页。');
    }
    btnStart.disabled = true;
  }

  function explainError(err) {
    var name = (err && err.name) || '';
    var map = {
      NotAllowedError: ['没有摄像头权限', '点地址栏左边的锁 → 网站设置 → 摄像头改成「允许」，再刷新本页。'],
      PermissionDeniedError: ['没有摄像头权限', '点地址栏左边的锁 → 网站设置 → 摄像头改成「允许」，再刷新本页。'],
      NotFoundError: ['没找到摄像头', '这台手机上好像没有可用的摄像头。'],
      OverconstrainedError: ['这个分辨率手机不支持', '换一档画质再试。'],
      NotReadableError: ['摄像头被占用了', '相机 / 微信视频 / 其它直播 App 正占着摄像头，先关掉它们再点开始。'],
      AbortError: ['摄像头启动被中断', '再点一次「开始共享」。']
    };
    var hit = map[name] || ['摄像头打不开', String((err && err.message) || name || err)];
    stage.classList.add('error', 'idle');
    setStatus(hit[0], 'err');
    showHint(hit[0], hit[1]);
  }

  function constraints() {
    var preset = PRESETS[qualityEl.value] || PRESETS.hd;
    return {
      audio: false,
      video: {
        facingMode: { ideal: facing },
        width: { ideal: preset.w },
        height: { ideal: Math.round(preset.w * 9 / 16) },
        frameRate: { ideal: preset.fps }
      }
    };
  }

  /* 画面实际比例不一定是 16:9（竖屏手机常见 9:16、4:3）：画布按真实比例裁一个目标尺寸，
     免得人像被拉扁。宽高都取偶数，JPEG 编码更省事。 */
  function targetSize() {
    var preset = PRESETS[qualityEl.value] || PRESETS.hd;
    var vw = video.videoWidth || 1280;
    var vh = video.videoHeight || 720;
    var w = Math.min(vw, preset.w);
    var h = Math.round(w * vh / vw);
    w = w - (w % 2);
    h = h - (h % 2);
    return { w: Math.max(2, w), h: Math.max(2, h) };
  }

  function wsUrl() {
    var proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    return proto + '//' + location.host + '/phone/ws?t=' + encodeURIComponent(token);
  }

  function sendHello() {
    if (!ws || ws.readyState !== 1) return;
    var preset = PRESETS[qualityEl.value] || PRESETS.hd;
    try {
      ws.send(JSON.stringify({
        type: 'hello',
        w: video.videoWidth || 0,
        h: video.videoHeight || 0,
        fps: preset.fps
      }));
    } catch (e) { /* 连接刚好断了，重连逻辑会兜住 */ }
  }

  function connect() {
    if (!token) {
      setStatus('链接里缺少参数，请重新扫码', 'err');
      return;
    }
    if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;
    try {
      ws = new WebSocket(wsUrl());
    } catch (e) {
      scheduleReconnect();
      return;
    }
    ws.binaryType = 'arraybuffer';
    ws.onopen = function () {
      reconnecting = 0;
      setStatus('已连接电脑 · 正在传画面', 'ok');
      sendHello();
    };
    ws.onclose = function () {
      ws = null;
      if (!sharing) return;
      setStatus('和电脑断开，正在重连…', 'warn');
      scheduleReconnect();
    };
    ws.onerror = function () { /* onclose 会跟着来，这里不用重复处理 */ };
  }

  function scheduleReconnect() {
    if (!sharing) return;
    if (reconnecting) return;
    reconnecting = window.setTimeout(function () {
      reconnecting = 0;
      if (!sharing) return;
      connect();
      if (video.readyState >= 2) sendHello();
    }, 1500);
  }

  function drawAndSend() {
    if (encoderBusy || !ws || ws.readyState !== 1) return;
    /* 手机切后台 / 息屏时浏览器会暂停 <video>：这时别拿一张冻结的帧一直发，
       否则电脑上看起来「画面还在，其实人已经走了」。 */
    if (document.hidden) return;
    if (video.readyState < 2 || !video.videoWidth) return;
    /* 上行堵了（WiFi 差）就整帧丢掉，不要排队：直播要的是「最新」，不是「全都要」 */
    if (ws.bufferedAmount > 1024 * 1024) return;
    var size = targetSize();
    if (canvas.width !== size.w || canvas.height !== size.h) {
      canvas.width = size.w;
      canvas.height = size.h;
    }
    var preset = PRESETS[qualityEl.value] || PRESETS.hd;
    try {
      ctx.drawImage(video, 0, 0, size.w, size.h);
    } catch (e) { return; }
    encoderBusy = true;
    canvas.toBlob(function (blob) {
      encoderBusy = false;
      if (!blob || !ws || ws.readyState !== 1) return;
      try {
        ws.send(blob);
        sentFrames += 1;
        sentBytes += blob.size;
      } catch (e) { /* 下一帧会重来 */ }
    }, 'image/jpeg', preset.q);
  }

  /* 抽帧节拍：能拿到 requestVideoFrameCallback 就用它（跟着摄像头帧走，最省），
     老浏览器退回定时器。两种都按帧率上限节流。 */
  function startLoop() {
    stopLoop();
    var gen = loopGen;
    var preset = PRESETS[qualityEl.value] || PRESETS.hd;
    var minGap = 1000 / preset.fps;
    var last = 0;
    if (typeof video.requestVideoFrameCallback === 'function') {
      usingRVFC = true;
      var step = function (now) {
        if (!sharing || gen !== loopGen) return;
        if (now - last >= minGap) {
          last = now;
          drawAndSend();
        }
        video.requestVideoFrameCallback(step);
      };
      video.requestVideoFrameCallback(step);
    } else {
      usingRVFC = false;
      loopTimer = window.setInterval(drawAndSend, Math.max(50, minGap));
    }
  }

  function stopLoop() {
    loopGen += 1;
    if (loopTimer) {
      window.clearInterval(loopTimer);
      loopTimer = 0;
    }
    usingRVFC = false;
  }

  async function startCamera() {
    if (!mediaReady()) {
      explainMediaMissing();
      return false;
    }
    stopCamera();
    stage.classList.remove('error', 'idle');
    setStatus('正在打开摄像头…');
    try {
      stream = await navigator.mediaDevices.getUserMedia(constraints());
    } catch (err) {
      explainError(err);
      return false;
    }
    track = stream.getVideoTracks()[0] || null;
    video.srcObject = stream;
    video.muted = true;
    try {
      await video.play();
    } catch (e) { /* 部分浏览器要等第一帧，下面按 readyState 兜 */ }
    if (track && track.applyConstraints) {
      /* 有的手机默认给 4:3，这里礼貌地再要一次 16:9 的取景（要不到也无所谓） */
      try { await track.applyConstraints(constraints().video); } catch (e) {}
    }
    refreshTorch();
    setStatus('摄像头已就绪', 'ok');
    return true;
  }

  function stopCamera() {
    if (stream) {
      try { stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
    }
    stream = null;
    track = null;
    try { video.srcObject = null; } catch (e) {}
  }

  function refreshTorch() {
    var caps = track && track.getCapabilities ? track.getCapabilities() : null;
    var can = !!(caps && caps.torch);
    btnTorch.hidden = !can;
    btnTorch.classList.toggle('on', !!torchOn);
    if (!can) torchOn = false;
  }

  async function requestWakeLock() {
    if (!('wakeLock' in navigator)) return;
    try {
      wakeLock = await navigator.wakeLock.request('screen');
      wakeLock.addEventListener('release', function () { wakeLock = null; });
    } catch (e) { /* 不支持 / 被拒：不影响共享 */ }
  }

  function releaseWakeLock() {
    if (wakeLock) {
      try { wakeLock.release(); } catch (e) {}
      wakeLock = null;
    }
  }

  async function begin() {
    if (sharing) return;
    sharing = true;
    btnStart.hidden = true;
    btnStop.hidden = false;
    btnFlip.hidden = false;
    var ok = await startCamera();
    if (!ok) {
      sharing = false;
      btnStart.hidden = false;
      btnStop.hidden = true;
      btnFlip.hidden = true;
      return;
    }
    connect();
    sendHello();
    startLoop();
    requestWakeLock();
  }

  function end(silent) {
    sharing = false;
    if (reconnecting) {
      window.clearTimeout(reconnecting);
      reconnecting = 0;
    }
    stopLoop();
    if (ws) {
      try { ws.send(JSON.stringify({ type: 'bye' })); } catch (e) {}
      try { ws.close(); } catch (e) {}
      ws = null;
    }
    stopCamera();
    releaseWakeLock();
    btnStart.hidden = false;
    btnStop.hidden = true;
    btnFlip.hidden = true;
    btnTorch.hidden = true;
    stage.classList.add('idle');
    setStatus(silent ? '已停止' : '已停止共享');
    showHint('点下面的「开始共享」', '手机画面会实时出现在电脑的直播画布上');
  }

  btnStart.addEventListener('click', begin);
  btnStop.addEventListener('click', function () { end(false); });

  btnFlip.addEventListener('click', async function () {
    facing = facing === 'environment' ? 'user' : 'environment';
    torchOn = false;
    setStatus('正在切换镜头…');
    var ok = await startCamera();
    if (ok) {
      sendHello();
      startLoop();
    }
  });

  btnTorch.addEventListener('click', async function () {
    if (!track || !track.applyConstraints) return;
    torchOn = !torchOn;
    try {
      await track.applyConstraints({ advanced: [{ torch: torchOn }] });
      btnTorch.classList.toggle('on', torchOn);
    } catch (e) {
      torchOn = false;
      btnTorch.classList.remove('on');
    }
  });

  qualityEl.addEventListener('change', async function () {
    if (!sharing) return;
    var ok = await startCamera();
    if (ok) {
      sendHello();
      startLoop();
    }
  });

  /* 切后台时浏览器会暂停 video：回来时重挂一次 clock，别让帧率永久掉下去。
     页面真的被挂起过，WebSocket 可能已经断了 → onclose 会自己重连。 */
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) {
      if (sharing) setStatus('页面在后台，画面会暂时停住', 'warn');
      return;
    }
    if (!sharing) return;
    if (track && track.readyState === 'live') {
      video.play().catch(function () {});
      connect();
      sendHello();
      startLoop();
      requestWakeLock();
    }
  });

  window.addEventListener('pagehide', function () { end(true); });

  if (!token) {
    setStatus('链接不完整，请重新扫码', 'err');
    btnStart.disabled = true;
  } else if (!mediaReady()) {
    explainMediaMissing();
  } else {
    setStatus('准备好了，点「开始共享」');
  }

  /* 给调试用：控制台里能看到实际发了多少帧 / 多少字节（手机上排查卡顿很有用） */
  window.__phoneCam = {
    stats: function () {
      return { frames: sentFrames, bytes: sentBytes, sharing: sharing, connected: !!(ws && ws.readyState === 1) };
    }
  };
})();
