<script setup>
/* 「添加素材」弹窗（直播伴侣那张图的复刻，只保留本机真能做的事）
 *
 * 真做得到的：
 *   摄像头  getUserMedia          画面捕捉（全屏 / 窗口）  getDisplayMedia + 主进程指定的采集源
 *   截屏    桌面版：先收起本程序 → 在真桌面上框一块 → 加一层**实时区域捕捉**（画面跟着屏幕变，
 *          不是截图；见 electron/snip.html + lib/screenCapture.js 的 cropRegionStream）；
 *          浏览器版退回 MtSnipDialog（桌面截图 → 框选 → 当图片素材上传）
 *   数字人  把 /wall 里的数字人实时画面摆到画布上（上播时按这层的框定位）
 *   视频    POST /api/video/upload?folder=素材（原始字节直传，落 data/视频/素材）
 *   图片    POST /api/video/background（落 data/视频/背景）
 *   文字    画布内文字图层
 *   素材库  打开素材库窗口（图片 / 视频 / 音频）
 *   本场商品图 / 本场商品视频   读「开播准备 › 本场商品」（/products）当前商品的 image / video 上画布
 *   （「画布背景」入口随背景设置一起下线：2026-12 用户「画布背景已经去掉了吧」）
 *   手机摄像头（2026-12 方案 B）：先弹「手机摄像头」弹窗（二维码 / 连接状态），
 *   手机扫码后由本机那个独立的 https 小服务收帧，画布和绿幕窗口都拉同一个 MJPEG
 * 这一个版本做不到的（点了一下会明说「暂不支持」，绝不假装成功）：
 *   采集（采集卡 / NDI —— 浏览器没有枚举采集卡的接口）
 * （2026-12 用户「添加在线幻灯片素材设置」：图像幻灯片现在能做了——先弹它自己的设置弹窗）
 */
import { ref, watch } from 'vue';
import { CAPTURE_MODES } from '../lib/canvas.js';
import { toast } from '../lib/store.js';
import { pickFile, uploadImage, uploadVideo } from '../lib/media.js';
import { api } from '../lib/http.js';

const props = defineProps({
  open: { type: Boolean, default: false },
});
const emit = defineEmits(['close', 'add', 'library', 'camera', 'slides', 'avatar', 'phone', 'capture-screen', 'capture-window', 'snip']);

const busy = ref('');
const linkOpen = ref(false);
const linkUrl = ref('');

/* 本场商品：2026-12 用户「已经启用商品了，商品有商品图和视频」——
 * 商品图 / 商品视频的真实来源是「开播准备 › 本场商品」（/products 接口，每条商品一个 image + 一个 video，
 * 路径相对 data/视频）。 */
const products = ref([]);
/* 2026-12 用户：「选择商品，多个商品要选择列表」——本场商品图 / 视频不再默认拿「当前商品」，
   有多件商品时先弹出列表让主播选一件，只有一件时直接用它。 */
const productPick = ref('');   /* '' 关着；'image' / 'video' 表示正在选哪一类素材 */

function productAsset(p, kind) {
  return String((kind === 'image' ? p.image : p.video) || '');
}
function productAssetName(rel) {
  return String(rel || '').split('/').pop();
}
function addProductLayer(kind, p) {
  const rel = productAsset(p, kind);
  if (!rel) {
    toast('「' + (p.name || '商品') + '」还没有商品' + (kind === 'image' ? '图' : '视频') + '：在「开播准备 › 本场商品」里上传', 'warn');
    return;
  }
  addLayer({ type: kind, name: productAssetName(rel), src: rel });
  productPick.value = '';
}
function pickProduct(kind) {
  const list = products.value || [];
  if (!list.length) {
    toast('还没有商品：先在「开播准备 › 本场商品」里新增一件', 'warn');
    return;
  }
  if (list.length === 1) {
    addProductLayer(kind, list[0]);
    return;
  }
  productPick.value = kind;
}

async function loadProducts() {
  try {
    const r = await api('GET', '/products');
    products.value = Array.isArray(r.products) ? r.products : [];
  } catch (e) {
    products.value = [];
  }
}
watch(
  () => props.open,
  (open) => {
    if (!open) return;
    productPick.value = '';
    loadProducts();
  }
);

const svg = (d) => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + d + '</svg>';
const ICO = {
  camera: svg('<circle cx="12" cy="12" r="3.4"/><path d="M3.5 8.5h3l1.4-2h8.2l1.4 2h3v10.5a1.5 1.5 0 0 1-1.5 1.5H5a1.5 1.5 0 0 1-1.5-1.5z"/>'),
  capture: svg('<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M8 6v12M16 6v12M3 12h18"/>'),
  phone: svg('<rect x="7" y="2.5" width="10" height="19" rx="2.5"/><path d="M11 18.5h2"/>'),
  video: svg('<rect x="3" y="5.5" width="13" height="13" rx="2"/><path d="M16 10.5 21 8v8l-5-2.5z"/>'),
  image: svg('<rect x="3" y="4.5" width="18" height="15" rx="2"/><circle cx="8.5" cy="10" r="1.6"/><path d="M4 17l5-4.5 4 3.5 3-2.5 4 3.5"/>'),
  slides: svg('<rect x="6" y="4" width="12" height="9" rx="1.5"/><path d="M4 7v11a2 2 0 0 0 2 2h12"/><path d="M10 8.5 14 10l-4 1.5z"/>'),
  link: svg('<path d="M10 13.5a3.5 3.5 0 0 0 5 0l3-3a3.5 3.5 0 0 0-5-5l-1 1"/><path d="M14 10.5a3.5 3.5 0 0 0-5 0l-3 3a3.5 3.5 0 0 0 5 5l1-1"/>'),
  text: svg('<path d="M5 6h14M12 6v13M9 19h6"/>'),
  library: svg('<rect x="3.5" y="4.5" width="7" height="7" rx="1.2"/><rect x="13.5" y="4.5" width="7" height="7" rx="1.2"/><rect x="3.5" y="13.5" width="7" height="6" rx="1.2"/><rect x="13.5" y="13.5" width="7" height="6" rx="1.2"/>'),
  product: svg('<path d="M4 8.5 12 4l8 4.5v7L12 20l-8-4.5z"/><path d="M4 8.5 12 13l8-4.5M12 13v7"/>'),
  avatar: svg('<circle cx="12" cy="8.6" r="3.6"/><path d="M4.8 20.4c.6-3.9 3.6-6.2 7.2-6.2s6.6 2.3 7.2 6.2"/>'),
  /* 画面捕捉三个入口（2026-12 用户：「增加一组，画面捕捉」） */
  monitor: svg('<rect x="3" y="4.5" width="18" height="12" rx="2"/><path d="M8.5 20.5h7M12 16.5v4"/>'),
  window: svg('<rect x="3" y="4.5" width="18" height="15" rx="2"/><path d="M3 9h18"/><path d="M6.4 6.8h.01M9.2 6.8h.01"/>'),
  snip: svg('<path d="M6 3v13a2 2 0 0 0 2 2h13"/><path d="M3 6h13a2 2 0 0 1 2 2v13"/>'),
};

const devices = [
  /* 摄像头不走 addLayer：先弹「摄像头设置」（设备 / 分辨率 / 画质 / 美颜 / 滤镜 / 绿幕抠图…），
     在那里点了「添加到画布」才真正加图层（2026-12 用户：「参考直播伴侣实现添加摄像头素材的所有功能和界面」） */
  { key: 'camera', label: '摄像头', icon: ICO.camera, tip: '接本机摄像头，可调分辨率 / 画质 / 美颜 / 绿幕抠图', run: () => emit('camera') },
  /* 数字人：把画面窗口里那台数字人摆到画布上（位置 / 大小 / 铺满都跟着这层走） */
  { key: 'avatar', label: '数字人', icon: ICO.avatar, tip: '把数字人实时画面摆到画布上（位置 / 大小 / 铺满）', run: () => emit('avatar') },
  { key: 'capture', label: '采集', icon: ICO.capture, tip: '采集卡 / NDI 等外接采集设备', run: () => unsupported('采集卡 / 采集设备') },
  /* 手机摄像头：不是 getUserMedia，而是手机扫码后把画面推到本机那个 https 小服务上
     （手机浏览器只有在 https 页面里才拿得到摄像头，见 src/app/phone/）。 */
  { key: 'phone', label: '手机摄像头', icon: ICO.phone, tip: '用手机当摄像头（手机扫码，同一个 WiFi）', run: () => emit('phone') },
];

const medias = [
  { key: 'video', label: '视频', icon: ICO.video, tip: '本机视频文件（mp4 / mov / webm…）', run: () => pickAndUpload('video') },
  { key: 'image', label: '图片', icon: ICO.image, tip: '本机图片（png / jpg / webp / gif）', run: () => pickAndUpload('image') },
  /* 幻灯片和摄像头一样：先弹自己的设置弹窗（多张图 / 轮播时间 / 转场），在那里点「添加到画布」才真加图层 */
  { key: 'slides', label: '图像幻灯片', icon: ICO.slides, tip: '多张图片按顺序轮播', run: () => emit('slides') },
  { key: 'online', label: '在线视频', icon: ICO.link, tip: '填一个 http(s) 视频地址', run: () => toggleLink() },
  { key: 'text', label: '文字', icon: ICO.text, tip: '在画布上写一行字', run: () => addLayer({ type: 'text', name: '文字', text: '双击这里改文字' }) },
];

/* 画面捕捉（2026-12 用户：「添加素材弹窗中，增加一组，画面捕捉，下面包括全屏（第2张图设置），
 * 窗口（第3张图），截屏（截取屏幕某个区域）」）。
 * 全屏 / 窗口先弹自己的设置弹窗（选显示器 / 选窗口），在那里点「确定」才真正加图层；
 * 截屏弹的是框选弹窗（拍一张整屏 → 拖框 → 存成图片素材）。原来外接设备里那个「投屏」
 * 就是「系统选择器抓一块屏幕」，现在被这两项取代了（老配置里的 screen 图层照旧能播）。 */
/* 三项的名字 / 说明只有一份（lib/canvas.js 的 CAPTURE_MODES），这里只补图标与点击动作 */
const CAPTURE_RUN = {
  screen: () => emit('capture-screen'),
  window: () => emit('capture-window'),
  region: () => emit('snip'),
};
const captures = CAPTURE_MODES.map((m) => ({
  key: m.key,
  label: m.label,
  icon: ICO[m.icon],
  tip: m.tip,
  run: CAPTURE_RUN[m.key] || (() => {}),
}));

const others = [
  { key: 'library', label: '素材库', icon: ICO.library, tip: '图片 / 视频 / 音频都在这里挑', run: () => emit('library') },
  {
    key: 'product',
    label: '本场商品图',
    icon: ICO.product,
    tip: '把「开播准备 › 本场商品」里某件商品的商品图放上画布（多件商品时先选）',
    run: () => pickProduct('image'),
  },
  {
    key: 'product-video',
    label: '本场商品视频',
    icon: ICO.video,
    tip: '把「开播准备 › 本场商品」里某件商品的视频放上画布（多件商品时先选）',
    run: () => pickProduct('video'),
  },
];

function unsupported(what) {
  toast(what + '本机暂时接不了（浏览器没有枚举采集卡的接口），先用「摄像头 / 全屏 / 窗口 / 截屏 / 视频 / 图片 / 文字」', 'warn');
}

function addLayer(spec) {
  emit('add', spec);
  emit('close');
}

function toggleLink() {
  linkOpen.value = !linkOpen.value;
  if (linkOpen.value) linkUrl.value = '';
}

function confirmLink() {
  const url = String(linkUrl.value || '').trim();
  if (!/^https?:\/\//i.test(url)) {
    toast('在线视频地址要以 http:// 或 https:// 开头', 'warn');
    return;
  }
  addLayer({ type: 'video', name: url.split('/').pop().split('?')[0] || '在线视频', src: url });
  linkOpen.value = false;
}

async function pickAndUpload(kind) {
  if (busy.value) return;
  const accept = kind === 'image'
    ? '.png,.jpg,.jpeg,.webp,.gif,.bmp'
    : '.mp4,.mov,.mkv,.avi,.webm,.flv';
  const file = await pickFile(accept);
  if (!file) return;
  busy.value = kind;
  try {
    if (kind === 'image') {
      const saved = await uploadImage(file);
      addLayer({ type: 'image', name: saved.name, src: saved.rel });
    } else {
      const saved = await uploadVideo(file);
      addLayer({ type: 'video', name: saved.name, src: saved.rel });
    }
  } catch (err) {
    toast((kind === 'image' ? '图片' : '视频') + '上传失败：' + (err && err.message ? err.message : err), 'err');
  } finally {
    busy.value = '';
  }
}
</script>

<template>
  <div v-if="open" class="mt-mask">
    <div class="mt-dlg mt-add-dlg" role="dialog" aria-label="添加素材">
      <header class="mt-dlg-head">
        <span class="t">添加素材</span>
        <span class="grow"></span>
        <button class="mt-dlg-x" title="关闭（Esc）" @click="$emit('close')">×</button>
      </header>

      <div class="mt-dlg-body">
        <section class="mt-add-sec">
          <div class="sec-t">外接设备</div>
          <div class="mt-add-grid">
            <button v-for="it in devices" :key="it.key" class="mt-add-item" :title="it.tip" @click="it.run()">
              <span class="ico" v-html="it.icon"></span><span class="lbl">{{ it.label }}</span>
            </button>
          </div>
        </section>

        <section class="mt-add-sec">
          <div class="sec-t">多媒体</div>
          <div class="mt-add-grid">
            <button
              v-for="it in medias"
              :key="it.key"
              class="mt-add-item"
              :class="{ busy: busy === it.key }"
              :disabled="!!busy"
              :title="it.tip"
              @click="it.run()"
            >
              <span class="ico" v-html="it.icon"></span><span class="lbl">{{ busy === it.key ? '上传中…' : it.label }}</span>
            </button>
          </div>
          <div v-if="linkOpen" class="mt-add-link">
            <input
              v-model="linkUrl"
              type="text"
              placeholder="https://…/video.mp4"
              spellcheck="false"
              @keydown.enter="confirmLink"
              @keydown.esc="linkOpen = false"
            />
            <button class="btn primary" @click="confirmLink">上画布</button>
            <button class="btn" @click="linkOpen = false">取消</button>
          </div>
        </section>

        <section class="mt-add-sec">
          <div class="sec-t">画面捕捉</div>
          <div class="mt-add-grid">
            <button v-for="it in captures" :key="it.key" class="mt-add-item" :title="it.tip" @click="it.run()">
              <span class="ico" v-html="it.icon"></span><span class="lbl">{{ it.label }}</span>
            </button>
          </div>
        </section>

        <section class="mt-add-sec">
          <div class="sec-t">素材与画面</div>
          <div class="mt-add-grid">
            <button v-for="it in others" :key="it.key" class="mt-add-item" :title="it.tip" @click="it.run()">
              <span class="ico" v-html="it.icon"></span><span class="lbl">{{ it.label }}</span>
            </button>
          </div>
          <!-- 本场商品图 / 视频：多件商品时先选一件（2026-12 用户：「选择商品，多个商品要选择列表」） -->
          <div v-if="productPick" class="mt-add-prod">
            <div class="mt-add-prod-head">
              <span>{{ productPick === 'image' ? '选择哪件商品的商品图' : '选择哪件商品的商品视频' }}</span>
              <span class="grow"></span>
              <button class="btn small" @click="productPick = ''">取消</button>
            </div>
            <div class="mt-add-prod-list">
              <button
                v-for="p in products"
                :key="p.id || p.name"
                class="mt-add-prod-item"
                :class="{ off: !productAsset(p, productPick) }"
                :title="productAsset(p, productPick) || ('这件商品还没有商品' + (productPick === 'image' ? '图' : '视频'))"
                @click="addProductLayer(productPick, p)"
              >
                <span class="n">{{ p.name || '未命名商品' }}</span>
                <span class="m">{{ productAsset(p, productPick) ? productAssetName(productAsset(p, productPick)) : (productPick === 'image' ? '没有商品图' : '没有商品视频') }}</span>
              </button>
            </div>
          </div>
        </section>

        <p class="mt-add-note">
          素材都从本机读：上传的图片进 <code>data/视频/背景</code>，视频进 <code>data/视频/素材</code>，音频进 <code>data/播报回复</code>。
          摄像头 / 全屏 / 窗口只有桌面客户端能取到画面（浏览器里由系统选择器给一路）。
        </p>
      </div>
    </div>
  </div>
</template>
