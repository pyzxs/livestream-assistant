<script setup>
/* 素材库窗口（直播伴侣「素材库」的替身）
 *   左：分类（图片 / 视频 / 音频）；右：网格 + 上传按钮。
 *   图片  GET /api/video/images                     → data/视频 下全部图片
 *   视频  GET /api/media/files（kind=video）        → data/视频 下全部视频
 *   音频  GET /api/media/files（kind=audio）        → data/播报回复、data/关键词回复
 * 双击（或点卡片上的「上画布」）就把素材加到画布；音频只挂画布 + 试听，进播报仍走播报队列。
 * 视频卡片显示自己的第一帧，点 ▶ 在弹窗里就地播放（本机预览，也不进播报队列）。 */
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue';
import { listImages, listMedia, pickFile, previewMedia, stopPreview, uploadAudio, uploadImage, uploadVideo } from '../lib/media.js';
import { fmtSize } from '../lib/util.js';
import { toast } from '../lib/store.js';
import { imagePreviewOf } from '../lib/previewCache.js';

const props = defineProps({
  open: { type: Boolean, default: false },
  startTab: { type: String, default: 'image' },
});
const emit = defineEmits(['close', 'add']);

const tab = ref('image');
const loading = ref(false);
const busy = ref('');
const images = ref([]);
const videos = ref([]);
const audios = ref([]);
const previewing = ref('');
let loaded = false;

/* 视频预览（2026-12 用户：「素材库视频素材，要能看到画面，点击播放，能播放」）：
 *   卡片缩略图 = 视频自己的第一帧（<video> 只读 metadata、停在首帧，不再是一个 ▶ 占位图）
 *   点卡片上的 ▶ = 在这个弹窗里就地打开播放器（<video controls autoplay>），关闭即停
 * 纯本机预览：不进播报队列、不碰绿幕窗口，和音频那条「试听」一个意思。 */
const playing = ref(null);      // 正在预览的那条视频（null = 播放器没开）
const playerEl = ref(null);     // 播放器里的 <video>，关的时候要 pause
const playerErr = ref(false);   // 浏览器解不了这个编码（.avi / 部分 .mkv）
const durs = reactive({});      // rel → 「0:12」时长角标
const broken = reactive({});    // rel → 连首帧都解不出来，卡片上换成 ⚠

const TABS = [
  { key: 'image', label: '图片' },
  { key: 'video', label: '视频' },
  { key: 'audio', label: '音频' },
];

const current = computed(() => {
  if (tab.value === 'image') return images.value;
  if (tab.value === 'video') return videos.value;
  return audios.value;
});

async function load(force = false) {
  if (loading.value || (loaded && !force)) return;
  loading.value = true;
  try {
    const [imgs, media] = await Promise.all([
      listImages().catch(() => []),
      listMedia().catch(() => ({ videos: [], audios: [] })),
    ]);
    images.value = imgs;
    videos.value = media.videos;
    audios.value = media.audios;
    loaded = true;
  } catch (err) {
    toast('读取素材失败：' + (err && err.message ? err.message : err), 'err');
  } finally {
    loading.value = false;
  }
}

watch(
  () => props.open,
  (open) => {
    if (!open) {
      closeVideo();
      if (previewing.value) {
        stopAudio();
      }
      return;
    }
    if (props.startTab && TABS.some((t) => t.key === props.startTab)) tab.value = props.startTab;
    load(true);
  }
);

function switchTab(key) {
  tab.value = key;
  closeVideo();
}

/* 「相对 data」的视频路径（视频/素材/x.mp4、视频/x.mp4）→ 取流接口要的「相对 data/视频」。
 * addVideo 和缩略图 / 播放器共用这一处，别各写一份 replace。 */
function videoRel(v) {
  return String((v && v.rel) || '').replace(/^视频\//, '');
}
function videoUrl(v) {
  return '/api/video/wall/media?name=' + encodeURIComponent(videoRel(v));
}
/* 缩略图：<video> 停在第一帧。带 #t=0.1 是因为只给 preload=metadata 时 Chrome 常常只画一个黑框，
 * 给个时间点它才会 seek 过去把那一帧解出来（# 后面不会发给后端）。 */
function posterUrl(v) {
  return videoUrl(v) + '#t=0.1';
}
function mmss(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
}
function onVideoMeta(v, ev) {
  const el = ev && ev.target;
  const dur = el && Number(el.duration);
  if (dur && Number.isFinite(dur)) durs[v.rel] = mmss(dur);
  if (broken[v.rel]) delete broken[v.rel];
}
function onVideoError(v) {
  broken[v.rel] = true;
}

/* 点卡片上的 ▶：打开播放器。play() 在点击的同一轮里调，浏览器才认这是用户手势（带声音也算数）。 */
async function openVideo(v) {
  if (!v || !v.rel) return;
  playerErr.value = false;
  playing.value = v;
  await nextTick();
  const el = playerEl.value;
  if (!el) return;
  const p = el.play();
  if (p && p.catch) p.catch(() => { /* 被自动播放策略拦了：原生控件还在，点一下照样能放 */ });
}
function closeVideo() {
  const el = playerEl.value;
  if (el) {
    try {
      el.pause();
    } catch (err) {
      /* 元素已经被卸载就算了 */
    }
  }
  playing.value = null;
  playerErr.value = false;
}
function addFromPlayer() {
  const v = playing.value;
  if (!v) return;
  addVideo(v);
  closeVideo();
}
/* Esc 先关播放器：DigitalHumanView 的 Esc 监听在 window 冒泡阶段，不在这层捕获阶段拦下来，
 * 按一次 Esc 会把整个素材库一起关掉。 */
function onPlayerKey(ev) {
  if (!playing.value || ev.key !== 'Escape') return;
  ev.stopImmediatePropagation();
  closeVideo();
}
watch(playing, (v) => {
  if (v) window.addEventListener('keydown', onPlayerKey, true);
  else window.removeEventListener('keydown', onPlayerKey, true);
});
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onPlayerKey, true);
  closeVideo();
});

/* 「相对 data」的视频/音频 → 画布图层。视频得去掉「视频/」前缀，取流接口要的是相对 data/视频。 */
function addVideo(v) {
  emit('add', { type: 'video', name: v.name, src: videoRel(v) });
  toast('已把「' + v.name + '」加到画布', 'ok');
}
function addImage(img) {
  emit('add', { type: 'image', name: img.name, src: img.wall });
  toast('已把「' + img.name + '」加到画布', 'ok');
}
function addAudio(a) {
  emit('add', { type: 'audio', name: a.name, src: a.rel });
  toast('已把「' + a.name + '」挂到画布（试听请点卡片上的试听）', 'ok');
}

async function togglePreview(a) {
  if (previewing.value === a.rel) {
    stopAudio();
    return;
  }
  previewing.value = a.rel;
  try {
    await previewMedia(a.rel);
  } catch (err) {
    previewing.value = '';
    toast('试听失败：' + (err && err.message ? err.message : err), 'err');
  }
}
function stopAudio() {
  previewing.value = '';
  stopPreview().catch(() => {});
}

async function upload() {
  if (busy.value) return;
  const kind = tab.value;
  const accept = kind === 'image'
    ? '.png,.jpg,.jpeg,.webp,.gif,.bmp'
    : kind === 'video'
      ? '.mp4,.mov,.mkv,.avi,.webm,.flv'
      : '.mp3,.wav,.m4a,.ogg,.flac,.aac,.wma';
  const file = await pickFile(accept);
  if (!file) return;
  busy.value = kind;
  try {
    if (kind === 'image') {
      const saved = await uploadImage(file);
      images.value = [{ name: saved.name, wall: saved.rel, folder: '背景', size: saved.size }].concat(images.value);
    } else if (kind === 'video') {
      const saved = await uploadVideo(file);
      videos.value = [{ name: saved.name, rel: '视频/' + saved.rel, kind: 'video', size: saved.size, group: '素材' }].concat(videos.value);
    } else {
      const saved = await uploadAudio(file);
      audios.value = [{ name: saved.name, rel: saved.rel, kind: 'audio', size: saved.size, group: '' }].concat(audios.value);
    }
    toast('上传完成：' + file.name, 'ok');
  } catch (err) {
    toast('上传失败：' + (err && err.message ? err.message : err), 'err');
  } finally {
    busy.value = '';
  }
}

function imgUrl(img) {
  /* 本次会话刚上传的图片用本地预览（见 lib/previewCache.js），不用等接口再取一遍 */
  return imagePreviewOf(img.wall) || ('/api/video/wall/background?name=' + encodeURIComponent(img.wall));
}

/* 卡片悬停提示：视频多写一句「点 ▶ 预览播放」，不然主播只看到一张静止画面 */
function cardTitle(it) {
  const base = (it.name || '') + '  ·  ' + fmtSize(it.size || 0);
  if (tab.value === 'video') return base + '（点 ▶ 预览播放，双击加到画布）';
  return base + '（双击加到画布）';
}
</script>

<template>
  <div v-if="open" class="mt-mask">
    <div class="mt-dlg mt-lib" role="dialog" aria-label="素材库">
      <header class="mt-dlg-head">
        <span class="t">素材库</span>
        <span class="sub">双击素材加到画布</span>
        <span class="grow"></span>
        <button class="btn small" :disabled="!!busy" @click="upload">
          {{ busy ? '上传中…' : '＋ 上传' + (tab === 'image' ? '图片' : tab === 'video' ? '视频' : '音频') }}
        </button>
        <button class="mt-dlg-x" title="关闭（Esc）" @click="$emit('close')">×</button>
      </header>

      <div class="mt-lib-body">
        <aside class="mt-lib-nav">
          <div class="grp">通用</div>
          <button
            v-for="t in TABS"
            :key="t.key"
            class="item"
            :class="{ active: tab === t.key }"
            @click="switchTab(t.key)"
          >
            {{ t.label }}
            <span class="n">{{ t.key === 'image' ? images.length : t.key === 'video' ? videos.length : audios.length }}</span>
          </button>
          <div class="mt-lib-tip">
            图片在 <code>data/视频</code>，视频在 <code>data/视频</code>，音频在 <code>data/播报回复</code>。
            <template v-if="tab === 'video'">
              <br />点卡片上的 <b>▶</b> 就能看一遍（本机预览，不进播报队列）。
            </template>
          </div>
        </aside>

        <section class="mt-lib-main">
          <div v-if="loading" class="empty"><div class="t">正在读取本机素材…</div></div>
          <div v-else-if="!current.length" class="empty">
            <div class="t">这一类还没有素材</div>
            <div class="s">点右上角「上传」，或用「添加素材」里的摄像头 / 投屏</div>
          </div>

          <div v-else class="mt-lib-grid">
            <div
              v-for="it in current"
              :key="tab === 'image' ? it.wall : it.rel"
              class="mt-lib-card"
              :title="cardTitle(it)"
              @dblclick="tab === 'image' ? addImage(it) : tab === 'video' ? addVideo(it) : addAudio(it)"
            >
              <div class="thumb" :class="{ checker: tab === 'image', vid: tab === 'video' }">
                <img v-if="tab === 'image'" :src="imgUrl(it)" :alt="it.name" loading="lazy" draggable="false" />
                <template v-else-if="tab === 'video'">
                  <video
                    :src="posterUrl(it)"
                    preload="metadata"
                    muted
                    playsinline
                    @loadedmetadata="onVideoMeta(it, $event)"
                    @error="onVideoError(it)"
                  ></video>
                  <button
                    v-if="!broken[it.rel]"
                    type="button"
                    class="play"
                    :aria-label="'播放 ' + it.name"
                    :title="'播放「' + it.name + '」（本机预览，不进播报队列）'"
                    @click.stop="openVideo(it)"
                  ><span class="tri"></span></button>
                  <span
                    v-else
                    class="bad"
                    title="浏览器放不了这个格式（.avi 等）：可以「上画布」后在直播窗口里用系统播放器看"
                  >!</span>
                  <span v-if="durs[it.rel]" class="dur">{{ durs[it.rel] }}</span>
                </template>
                <span v-else class="ph audio">♪</span>
              </div>
              <div class="meta">
                <span class="nm">{{ it.name }}</span>
                <span class="sz">{{ fmtSize(it.size || 0) }}<template v-if="it.folder"> · {{ it.folder }}</template></span>
              </div>
              <div class="ops">
                <button
                  v-if="tab === 'audio'"
                  class="mini"
                  :title="previewing === it.rel ? '停止试听' : '用本机喇叭试听一下（不进播报队列）'"
                  @click.stop="togglePreview(it)"
                >{{ previewing === it.rel ? '停止' : '试听' }}</button>
                <button
                  class="mini primary"
                  title="把这个素材加到画布"
                  @click.stop="tab === 'image' ? addImage(it) : tab === 'video' ? addVideo(it) : addAudio(it)"
                >上画布</button>
              </div>
            </div>
          </div>
        </section>
      </div>

      <!-- 视频预览：盖在素材库弹窗上的一块播放器（不是新窗口）。关闭就卸载 <video>，画面和声音一起停。 -->
      <div v-if="playing" class="mt-lib-player" @click.self="closeVideo">
        <div class="plr" role="dialog" :aria-label="'播放 ' + playing.name">
          <header class="plr-head">
            <span class="nm">{{ playing.name }}</span>
            <span class="sz">{{ fmtSize(playing.size || 0) }}</span>
            <span class="grow"></span>
            <button class="plr-x" type="button" title="关闭（Esc）" @click="closeVideo">×</button>
          </header>
          <div class="plr-stage">
            <video
              ref="playerEl"
              :src="videoUrl(playing)"
              controls
              autoplay
              playsinline
              @error="playerErr = true"
            ></video>
            <div v-if="playerErr" class="plr-err">
              浏览器放不了这个格式（.avi / 部分 .mkv 没有解码器）：可以先「上画布」，在直播窗口里用系统播放器看。
            </div>
          </div>
          <footer class="plr-foot">
            <span class="hint">本机预览，不进播报队列</span>
            <span class="grow"></span>
            <button class="plr-btn" type="button" @click="addFromPlayer">上画布</button>
            <button class="plr-btn primary" type="button" @click="closeVideo">关闭</button>
          </footer>
        </div>
      </div>
    </div>
  </div>
</template>
