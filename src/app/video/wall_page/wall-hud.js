/* 直播窗口的悬浮工具栏（从 wall.js 拆出；2026-12）。
   状态、DOM 监听、显示比率滑条、整窗静音都在这个工厂里，wall.js 只负责接线：
   deps 里的回调都来自 wall.js 的运行时（apply / pollPulse / syncDh / closeWall 等），
   用 getter 或函数传入，避免两边各存一份状态。 */
export function createWallHud(deps) {
  var PREVIEW = !!deps.preview;
  var EMBED = !!deps.embed;
  var DH_MUTE = !!deps.dhMute;
  var PREVIEW_SOUND = !!deps.previewSound;
  var IS_SHELL = !!deps.isShell;
  var video = deps.video;
  var sceneList = deps.sceneList;
  var activeIndex = deps.activeIndex;
  var stepIndex = deps.stepIndex;
  var sceneLabel = deps.sceneLabel;
  var DISPLAY_RATIOS = deps.DISPLAY_RATIOS;
  var DISPLAY_DEFAULT = deps.DISPLAY_DEFAULT;
  var displaySize = deps.displaySize;
  var ratioIndexOf = deps.ratioIndexOf;
  var displayLabel = deps.displayLabel;
  var syncDh = deps.syncDh;
  var muteBaseVideos = deps.muteBaseVideos;
  var apply = deps.apply;
  var pollPulse = deps.pollPulse;
  var closeWall = deps.closeWall;

  /* ── 悬浮工具栏（2026-12 用户：「这个直播窗口是否可以有一个悬浮工具栏，控制这个直播窗口，
        并且在直播间控制这个工具栏的隐藏显示呢？」）────────────────────────────────
     直播伴侣用「窗口捕获」抓这扇窗，画在窗里的任何东西都会一起拍进直播间。所以规矩是：
       · 平时一个像素都不画（CSS 里 opacity 0 + pointer-events none），鼠标贴到窗口顶部一条才
         浮现，2.5 秒不动自己收回去；指针停在工具栏上时不收，离开再收；
       · 到底出不出，由直播间的「直播窗口工具栏」开关说了算（video_sync.wall_toolbar →
         wall_state.wallToolbar）：关掉时连鼠标监听都不挂 —— 主播发现工具栏被拍进画面时，
         直播中也能在主界面当场关掉，这条不跟 liveLocked / editBlocked 走；
       · 只在真正的上播窗口里出现：预览 iframe（PREVIEW）、多路格子（EMBED）、取景框都不是上播窗。
     静音只在这一刻生效、不写配置（能不能出声本来就由界面的音量 / 静音决定）：它用捕获阶段的
     volumechange / play 兜底，谁把 muted 解开就立刻按回去 —— apply / syncDh / 图层重建里有
     好几处 muted 赋值，逐个 OR 进去一定会漏一处，漏一处就是「点了静音它自己又响了」。
     切场景走 POST /api/video/wall/scene。那不是 2026-12-03 下线的「窗口命令通道」（暂停 / 重播 /
     黑场那套是遥控播放，下线是对的）：切场景是改配置，和界面点场景是同一个 switch_scene。 */
  var HUD_EL = document.getElementById('hud');
  var HUD_SCENE_EL = HUD_EL ? HUD_EL.querySelector('.hud-scene') : null;
  var HUD_NOTE_EL = HUD_EL ? HUD_EL.querySelector('.hud-note') : null;
  var HUD_RATIO_RANGE_EL = HUD_EL ? HUD_EL.querySelector('.hud-ratio-range') : null;
  var HUD_RATIO_LABEL_EL = HUD_EL ? HUD_EL.querySelector('.hud-ratio-label') : null;
  var HUD_ON = false;      /* 直播间那个开关（wall_state.wallToolbar），关着整块不工作 */
  var HUD_BOUND = false;   /* 监听只挂一次 */
  var HUD_SHOWN = false;
  var HUD_TIMER = 0;       /* 自动收起的计时器 */
  var HUD_NOTE_TIMER = 0;  /* 提示文字的倒计时 */
  var HUD_HOVER = false;   /* 指针停在工具栏上：先不收 */
  var HUD_MUTED = false;   /* 整扇窗静音（只在这一扇窗里有效，不落配置） */
  var HUD_FULL = false;
  var HUD_BUSY = false;    /* 切场景的请求还在飞：别连点切出两场 */
  var HUD_SCENES = [];
  var HUD_RATIO_STORE = 'livestream.wallDisplayRatio';
  var HUD_RATIO_KEY = hudStoredRatio();   /* 自适应 / 0.25 / 0.5 / 1 / 1.25 / 1.5 / 2 */
  var HUD_RATIO_IDX = ratioIndexOf(HUD_RATIO_KEY);
  if (HUD_RATIO_IDX < 0) {
    HUD_RATIO_KEY = DISPLAY_DEFAULT;
    HUD_RATIO_IDX = ratioIndexOf(HUD_RATIO_KEY);
  }
  var HUD_BASE = null;       /* 基准尺寸 = wall_state.canvasFrame（「画面宽高」配的 W×H） */
  var HUD_APPLIED_SIG = '';  /* 已经按「基准 + 比率」改过窗口的签名：同一份不重复 resize */
  var HUD_ZONE = 96;       /* 指针进到窗口顶部这么多像素以内才浮现（够不到就碰不到） */
  var HUD_HOLD = 2500;     /* 浮现后多久自己收回去 */

  /* 显示比率存在本机（localStorage）：换窗口大小不属于直播内容，不写配置、不跟后端同步。
     读不到 / 是脏值就回到 100%（和「画面宽高」一致）。 */
  function hudStoredRatio() {
    try {
      var raw = String(localStorage.getItem(HUD_RATIO_STORE) || '');
      if (ratioIndexOf(raw) >= 0) return raw;
    } catch (e) { /* 隐私模式 / 被禁用：只用默认值 */ }
    return DISPLAY_DEFAULT;
  }
  function hudSaveRatio(key) {
    try { localStorage.setItem(HUD_RATIO_STORE, String(key)); } catch (e) { /* 存不下只影响下次打开 */ }
  }

  /* 上播窗口才需要它：预览 iframe / 多路格子 / 取景框都不出；?mute=1 的窗口本来就不许出声 */
  function hudRoleOk() { return !!HUD_EL && !PREVIEW && !EMBED && !DH_MUTE; }
  function hudCanShow() { return hudRoleOk() && HUD_ON; }

  /* 画当前状态：场景名 + ‹ › 能不能点 + 静音 / 全屏按钮的字和开态 */
  function hudRender() {
    if (!HUD_EL) return;
    var label = sceneLabel(HUD_SCENES) || '—';
    var ai = activeIndex(HUD_SCENES);
    var n = HUD_SCENES.length;
    if (HUD_SCENE_EL) {
      HUD_SCENE_EL.textContent = label;
      HUD_SCENE_EL.title = n > 1
        ? ('当前场景：' + label + '（第 ' + (ai + 1) + ' / ' + n + ' 场）')
        : ('当前场景：' + label);
    }
    var step = n > 1;
    var prevBtn = HUD_EL.querySelector('[data-hud="prev"]');
    var nextBtn = HUD_EL.querySelector('[data-hud="next"]');
    if (prevBtn) prevBtn.disabled = !step;
    if (nextBtn) nextBtn.disabled = !step;
    var muteBtn = HUD_EL.querySelector('[data-hud="mute"]');
    if (muteBtn) {
      muteBtn.textContent = HUD_MUTED ? '取消静音' : '静音';
      muteBtn.classList.toggle('on', HUD_MUTED);
    }
    var fullBtn = HUD_EL.querySelector('[data-hud="full"]');
    if (fullBtn) {
      fullBtn.textContent = HUD_FULL ? '退出全屏' : '全屏';
      fullBtn.classList.toggle('on', HUD_FULL);
    }
    /* 显示比率滑条：档位 + 右边那行小字。值没变就不写 DOM（心跳 3 秒一次，别每轮都写） */
    var one = HUD_RATIO_IDX >= 0 ? DISPLAY_RATIOS[HUD_RATIO_IDX] : null;
    if (HUD_RATIO_RANGE_EL) {
      var maxIdx = Math.max(0, DISPLAY_RATIOS.length - 1);
      if (HUD_RATIO_RANGE_EL.max !== String(maxIdx)) HUD_RATIO_RANGE_EL.max = String(maxIdx);
      if (one && Number(HUD_RATIO_RANGE_EL.value) !== HUD_RATIO_IDX) HUD_RATIO_RANGE_EL.value = String(HUD_RATIO_IDX);
      HUD_RATIO_RANGE_EL.disabled = !one || !HUD_BASE;
    }
    if (HUD_RATIO_LABEL_EL) {
      var text = one ? displayLabel(one.key) : '—';
      if (HUD_RATIO_LABEL_EL.textContent !== text) HUD_RATIO_LABEL_EL.textContent = text;
      HUD_RATIO_LABEL_EL.title = one
        ? ('显示比率 ' + one.label + '（基准 ' + (HUD_BASE ? HUD_BASE.width + '×' + HUD_BASE.height : '尚未加载') + '；100% = 配置尺寸）')
        : '显示比率';
    }
  }

  /* 场景表每轮 apply 同步一次；列表没变就不碰 DOM（心跳 3 秒一次，别每轮都写一遍） */
  function hudSyncScenes(s) {
    var list = sceneList(s && s.canvasScenes);
    var changed = list.length !== HUD_SCENES.length;
    for (var i = 0; !changed && i < list.length; i++) {
      if (list[i].id !== HUD_SCENES[i].id
          || list[i].name !== HUD_SCENES[i].name
          || list[i].active !== HUD_SCENES[i].active) changed = true;
    }
    if (changed) HUD_SCENES = list;
    hudRender();
  }

  /* 屏幕可用区（自适应、以及浏览器里的 resizeTo 用）；读不出来返回 0，按「不限」处理 */
  function hudScreenSize() {
    var scr = (typeof window !== 'undefined' && window.screen) || {};
    return { width: Number(scr.availWidth) || 0, height: Number(scr.availHeight) || 0 };
  }

  /* 按当前基准 + 当前档位算目标窗口尺寸 */
  function hudTargetSize(key) {
    if (!HUD_BASE) return null;
    var scr = hudScreenSize();
    return displaySize(HUD_BASE, key, scr.width, scr.height);
  }

  /* 真的去改窗口大小：外壳里走主进程（它同时维护比例锁），浏览器里 resizeTo。
     只改尺寸，不动位置；宽高比由 displaySize 保证。 */
  function hudResizeWindow(size) {
    if (!size) return;
    try {
      if (IS_SHELL && window.electronAPI && window.electronAPI.videoWall && window.electronAPI.videoWall.set) {
        window.electronAPI.videoWall.set({ width: size.width, height: size.height });
        return;
      }
    } catch (e) { /* 外壳接口异常就当浏览器处理 */ }
    var frameW = Math.max(0, (window.outerWidth || 0) - (window.innerWidth || 0));
    var frameH = Math.max(0, (window.outerHeight || 0) - (window.innerHeight || 0));
    try {
      window.resizeTo(size.width + frameW, size.height + frameH);
    } catch (e) {
      return;
    }
    /* 新尺寸是我们自己定的：先把它记成「已见过」，免得紧接着的 relockViewport 拿旧视口
       再按「只缩不放」纠正一圈（比例一致时它本来也不会动，这里是兜底）。 */
    deps.onWindowResized(HUD_BASE);
  }

  /* 每轮 wall_state 同步一次基准尺寸：基准变了（直播间改了「画面宽高」）就按当前档位重算。
     只在「基准 + 档位」这个签名变化时 resize，主播手拖过窗口后不会被 3 秒心跳拽回来。 */
  function hudSyncDisplay(s) {
    if (!hudRoleOk()) return;
    var cf = s && s.canvasFrame;
    var w = Number(cf && cf.width) || 0;
    var h = Number(cf && cf.height) || 0;
    if (!(w > 0 && h > 0)) return;
    HUD_BASE = { width: w, height: h };
    var one = HUD_RATIO_IDX >= 0 ? DISPLAY_RATIOS[HUD_RATIO_IDX] : DISPLAY_RATIOS[ratioIndexOf(DISPLAY_DEFAULT)];
    if (!one) return;
    var sig = w + 'x' + h + '|' + one.key;
    if (sig !== HUD_APPLIED_SIG) {
      var size = hudTargetSize(one.key);
      if (size) {
        HUD_APPLIED_SIG = sig;
        if (Math.abs((window.innerWidth || 0) - size.width) > 1
            || Math.abs((window.innerHeight || 0) - size.height) > 1) {
          hudResizeWindow(size);
        }
      }
    }
    hudRender();
  }

  function hudArm() {
    if (HUD_TIMER) { clearTimeout(HUD_TIMER); HUD_TIMER = 0; }
    HUD_TIMER = setTimeout(function () {
      HUD_TIMER = 0;
      /* 指针还停在工具栏上就不收：主界面那边也只是 2.5 秒不动才收，鼠标在上面说明要用它 */
      if (HUD_HOVER) return;
      hudHide();
    }, HUD_HOLD);
  }
  function hudShow() {
    if (!hudCanShow()) return;
    if (!HUD_SHOWN) {
      HUD_SHOWN = true;
      HUD_EL.classList.add('on');
      HUD_EL.setAttribute('aria-hidden', 'false');
    }
    hudArm();
  }
  function hudHide() {
    if (HUD_TIMER) { clearTimeout(HUD_TIMER); HUD_TIMER = 0; }
    if (!HUD_SHOWN) return;
    HUD_SHOWN = false;
    if (HUD_EL) {
      HUD_EL.classList.remove('on');
      HUD_EL.setAttribute('aria-hidden', 'true');
    }
  }
  /* 一句话提示（切不动 / 不许全屏）：贴在工具栏右边，4 秒后自己清掉 */
  function hudNote(text) {
    if (!hudCanShow()) return;
    if (HUD_NOTE_TIMER) { clearTimeout(HUD_NOTE_TIMER); HUD_NOTE_TIMER = 0; }
    if (HUD_NOTE_EL) HUD_NOTE_EL.textContent = String(text || '');
    hudShow();
    HUD_NOTE_TIMER = setTimeout(function () {
      HUD_NOTE_TIMER = 0;
      if (HUD_NOTE_EL) HUD_NOTE_EL.textContent = '';
    }, 4000);
  }

  /* 整扇窗静音：背景片、待机片、素材层视频、数字人、队列视频一起按下去 */
  function hudApplyMute() {
    var list = document.querySelectorAll('video');
    for (var i = 0; i < list.length; i++) {
      if (!list[i].muted) list[i].muted = true;
    }
  }
  /* 解除静音 = 回到「配置该有的样子」，不是「全部放开」：
     · 队列视频（#v）本来该出声（预览页在这里不会出现，HUD 在预览里根本不画）；
     · 数字人（#dh）按 syncDh 自己的规则（素材视频在播时让它让位）；
     · 背景循环片（#bgv）/ 待机片（#idle）永远静音 —— 放开就会把它们的音轨播进直播间；
     · 画布素材视频按图层自己的 muted 还原（muteBaseVideos 认的就是建 DOM 时记的 __wantMuted）；
     · 抠绿解码器（display:none 的 kv）和摄像头 / 投屏层恒静音（出声一律走 Broadcaster）。 */
  function hudRelease() {
    /* #v 按「该不该出声」这条既有规则还原（DH_MUTE / 预览没要声音 → 继续按住），
       不写死置假：真窗口以外的场景就算误触也不该把队列声音放出去 */
    video.muted = DH_MUTE || (PREVIEW && !PREVIEW_SOUND);
    muteBaseVideos(!!deps.isBusy());
    syncDh();
  }
  /* 静音兜底（捕获阶段）：任何 <video> 被哪段代码解开了静音，HUD 还按着就立刻按回去 */
  (function hudMuteNet() {
    var kinds = ['volumechange', 'play', 'playing'];
    for (var i = 0; i < kinds.length; i++) {
      document.addEventListener(kinds[i], function (ev) {
        if (!HUD_MUTED) return;
        var el = ev.target;
        if (!el || String(el.tagName || '').toUpperCase() !== 'VIDEO') return;
        if (!el.muted) el.muted = true;
      }, true);
    }
  })();
  /* 全屏状态跟着浏览器走：按 Esc / 被系统退出时按钮的字也要跟着变 */
  document.addEventListener('fullscreenchange', function () {
    HUD_FULL = !!document.fullscreenElement;
    hudRender();
  });

  /* 切场景：请求后端（写库 + 广播），成功就用返回的 state 直接套一遍，不用等下一轮轮询 */
  function hudSwitch(step) {
    if (!hudCanShow() || HUD_BUSY) return;
    var idx = stepIndex(HUD_SCENES, step);
    if (idx < 0) return;
    var target = HUD_SCENES[idx];
    HUD_BUSY = true;
    HUD_EL.classList.add('busy');
    fetch('/api/video/wall/scene', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: target.id })
    })
      .then(function (r) {
        return r.json().catch(function () { return null; }).then(function (data) {
          return { ok: r.ok, data: data };
        });
      })
      .then(function (res) {
        var body = res.data || {};
        if (!res.ok || !body.ok) {
          throw new Error(body.detail || body.message || body.error || '切换失败');
        }
        if (body.state) apply(body.state);
        return body;
      })
      .catch(function (err) {
        hudNote('切不过去：' + String((err && err.message) || err || '未知原因'));
        pollPulse();
      })
      .then(function () {
        HUD_BUSY = false;
        HUD_EL.classList.remove('busy');
      });
  }

  /* 拖动中只改右边那行小字：本地即时反馈，松手才真去改窗口大小 */
  function hudRatioPreview(idx) {
    if (!DISPLAY_RATIOS[idx]) return;
    HUD_RATIO_IDX = idx;
    hudRender();
  }

  /* 换档：窗口按「画面宽高」的基准尺寸等比缩放。
     这是本机窗口偏好，不写配置、不调后端（以前那条 /video/wall/frame 是改画面比率，已拆开）。 */
  function hudApplyDisplay(idx) {
    if (!hudRoleOk()) return;
    var one = DISPLAY_RATIOS[idx];
    if (!one) return;
    HUD_RATIO_IDX = idx;
    HUD_RATIO_KEY = one.key;
    hudSaveRatio(one.key);
    hudRender();
    var size = hudTargetSize(one.key);
    if (!size) {
      hudNote('窗口尺寸还没加载，稍后再试');
      return;
    }
    HUD_APPLIED_SIG = (HUD_BASE ? HUD_BASE.width + 'x' + HUD_BASE.height : '') + '|' + one.key;
    hudResizeWindow(size);
    hudNote('显示比率 ' + one.label + '（' + size.width + '×' + size.height + '）');
  }

  function hudFullscreen() {
    try {
      if (document.fullscreenElement) {
        var out = document.exitFullscreen();
        if (out && out.catch) out.catch(function () {});
        return;
      }
      var el = document.documentElement;
      if (!el.requestFullscreen) { hudNote('这个窗口不支持全屏'); return; }
      var p = el.requestFullscreen({ navigationUI: 'hide' });
      if (p && p.catch) p.catch(function () { hudNote('这个窗口不允许全屏'); });
    } catch (e) {
      hudNote('这个窗口不允许全屏');
    }
  }

  function hudAct(act) {
    if (act === 'prev') { hudSwitch(-1); return; }
    if (act === 'next') { hudSwitch(1); return; }
    if (act === 'mute') {
      HUD_MUTED = !HUD_MUTED;
      if (HUD_MUTED) hudApplyMute();
      else hudRelease();
      hudRender();
      hudNote(HUD_MUTED ? '已静音整扇窗（再点一次恢复）' : '声音已恢复');
      return;
    }
    /* 滑条自己也带 data-hud="ratio"（外面那圈 click 会截住它），动作在 input / change 里做 */
    if (act === 'ratio') return;
    if (act === 'full') { hudFullscreen(); return; }
    if (act === 'reload') {
      hudNote('正在刷新画面…');
      location.reload();
      return;
    }
    if (act === 'close') closeWall();
  }

  /* 监听只挂一次（直播间开关第一次打开时）；关掉开关后监听还在，但 hudCanShow() 一律拦住了 */
  function hudBind() {
    if (HUD_BOUND || !HUD_EL) return;
    HUD_BOUND = true;
    /* 工具栏上的点击必须**冒泡阶段**截住：窗口全局有「双击 = 关窗」和「点一下 = 试试恢复播放」
       两个监听（见 closeWall 那段），点在按钮上不能把它们惊动。捕获阶段截会连按钮自己的
       click 都收掉，所以这里先处理动作、再 stopPropagation。 */
    HUD_EL.addEventListener('click', function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest('[data-hud]') : null;
      if (btn && !btn.disabled) hudAct(String(btn.getAttribute('data-hud') || ''));
      ev.preventDefault();
      ev.stopPropagation();
    });
    HUD_EL.addEventListener('dblclick', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
    });
    HUD_EL.addEventListener('mousedown', function (ev) {
      /* 别让 mousedown 落到 body 上（无边框窗口的拖动区 / 播放器的默认行为都在这上面） */
      ev.stopPropagation();
    });
    /* 显示比率滑条：input 只改右边小字，change（松手）才真去改窗口大小 */
    if (HUD_RATIO_RANGE_EL) {
      HUD_RATIO_RANGE_EL.addEventListener('input', function (ev) {
        var v = Number(ev && ev.target ? ev.target.value : NaN);
        if (!isFinite(v)) return;
        hudRatioPreview(Math.round(v));
      });
      HUD_RATIO_RANGE_EL.addEventListener('change', function (ev) {
        var v = Number(ev && ev.target ? ev.target.value : NaN);
        if (isFinite(v)) hudApplyDisplay(Math.round(v));
      });
    }
    HUD_EL.addEventListener('mouseenter', function () {
      HUD_HOVER = true;
      if (HUD_TIMER) { clearTimeout(HUD_TIMER); HUD_TIMER = 0; }
    });
    HUD_EL.addEventListener('mouseleave', function () {
      HUD_HOVER = false;
      if (HUD_SHOWN) hudArm();
    });
    /* 鼠标贴到窗口顶部一条就浮现；离开那一条、又不是停在工具栏上，立刻收（比等 2.5 秒干脆） */
    document.addEventListener('mousemove', function (ev) {
      if (!hudCanShow()) return;
      var y = Number(ev.clientY);
      if (!isFinite(y)) return;
      if (y <= HUD_ZONE) hudShow();
      else if (HUD_SHOWN && !HUD_HOVER && !HUD_NOTE_TIMER) hudHide();
    });
    /* 指针整只离开窗口也收掉，别让工具栏挂在一块已经不动的画面上 */
    document.addEventListener('mouseleave', function () {
      HUD_HOVER = false;
      hudHide();
    });
  }

  /* 每轮 wall_state 都会走到这里（心跳 3 秒一次）：开关 + 场景表 */
  function hudSyncState(s) {
    if (!hudRoleOk()) return;
    /* 显示比率是窗口自己的偏好：工具栏关着也要生效（主播选过 25%，下次打开不能又弹回 100%） */
    hudSyncDisplay(s);
    var want = !!s.wallToolbar;
    if (want !== HUD_ON) {
      HUD_ON = want;
      if (HUD_ON) hudBind();
      else {
        /* 关掉开关时顺手把「整扇窗静音」收回：不然声音被按着、按钮却没了，主播只能重开窗口 */
        if (HUD_MUTED) { HUD_MUTED = false; hudRelease(); }
        hudHide();
      }
    }
    if (!HUD_ON) return;
    hudSyncScenes(s);
  }

  return {
    syncState: hudSyncState,
    isMuted: function () { return HUD_MUTED; }
  };
}
