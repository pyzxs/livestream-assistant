/**
 * 绿幕抠像的像素级实现（2026-12 用户：「视频素材要能绿屏抠图」）。
 *
 * 这里是唯一一份：画布预览（MtCanvasStage）、视频设置弹窗（MtVideoDialog）都调 drawKeyFrame，
 * 绿幕窗口（src/app/video/wall_page/wall.js）里是同一套算法的另一份 JS 实现——
 * 两者共用 stage-model.js 的 keySolid() 判定「这块颜色是不是人」，别再各写一套色距公式。
 *
 * 参数口径与直播伴侣的「高级视频设置」一致：颜色 / 相似度(0~1000) / 平滑度 / 对比度 / 亮度 /
 * 溢出比 / 透明度，外加 keyMode（none / chroma / pro）与 keyDetail（alpha 曲线）。
 */
import { fillAlphaHoles, keySolid } from './stageModel.js';

export function hexRGB(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || '').trim());
  const v = m ? parseInt(m[1], 16) : 0x00ff00;
  return { r: (v >> 16) & 255, g: (v >> 8) & 255, b: v & 255 };
}

export function keyParamsOf(l) {
  return {
    mode: ['chroma', 'pro'].includes(l.keyMode) ? l.keyMode : (l.keyEnabled ? 'chroma' : 'none'),
    detail: Math.max(0, Math.min(100, Number(l.keyDetail || 0))) / 100,
    color: hexRGB(l.keyColor || '#00FF00'),
    similarity: Math.max(0, Math.min(1000, Number(l.keySimilarity || 0))) / 1000,
    smoothness: Math.max(0, Math.min(1000, Number(l.keySmoothness || 0))) / 1000,
    contrast: Math.max(-100, Math.min(100, Number(l.keyContrast || 0))) / 100,
    brightness: Math.max(-100, Math.min(100, Number(l.keyBrightness || 0))) / 100,
    spill: Math.max(0, Math.min(200, Number(l.keySpill || 0))) / 100,
    /* 透明度 0 = 没设过（会让整条素材看不见），统一按 255 不透明 */
    opacity: (Number(l.keyOpacity) > 0 ? Math.min(255, Number(l.keyOpacity)) : 255) / 255,
  };
}

function clamp255(v) { return v < 0 ? 0 : (v > 255 ? 255 : v); }

/* 「绿幕抠图(高级)」的空场景参考帧：dataURL 解码成一张 160 宽的小图，逐帧拿它的像素跟当前帧比色差。
 * 解码是异步的，第一次取不到就先返回 null（这一帧照常画），解码完了下一帧生效；按 dataURL 缓存，
 * 换过参考帧就是另一条 key，旧的自然被后面覆盖掉。 */
const keyRefCache = new Map();   // dataURL -> { w, h, data } | { pending: true }
export function keyRefOf(layer) {
  const url = layer && typeof layer.keyRef === 'string' ? layer.keyRef : '';
  if (!/^data:image\//.test(url)) return null;
  const hit = keyRefCache.get(url);
  if (hit) return hit.data ? hit : null;
  const rec = { data: null };
  keyRefCache.set(url, rec);
  const img = new Image();
  img.onload = () => {
    try {
      const iw = img.naturalWidth || img.width || 160;
      const ih = img.naturalHeight || img.height || 90;
      const w = Math.max(8, Math.min(160, Math.round(iw)));
      const h = Math.max(8, Math.round(w * ih / Math.max(1, iw)));
      const c = document.createElement('canvas');
      c.width = w;
      c.height = h;
      const cx = c.getContext('2d');
      if (!cx) return;
      cx.drawImage(img, 0, 0, w, h);
      rec.data = cx.getImageData(0, 0, w, h);
    } catch (e) {
      rec.data = null;   /* 拿不到像素就别抠，宁可显示原画面 */
    }
  };
  img.src = url;
  return null;
}

/**
 * 把视频当前帧按图层的抠像参数画进 canvas（canvas 会按 boxW×boxH 封顶 480 宽重建）。
 * @param {object} layer  画布图层（读 keyMode/keyColor/keySimilarity/…/fit）
 * @param {HTMLCanvasElement} canvas 目标画布
 * @param {HTMLVideoElement} video  正在解码的视频
 * @param {number} boxW  这一层在画布上的像素宽
 * @param {number} boxH  这一层在画布上的像素高
 * @returns {boolean} 画了没有（视频还没就绪 / 取不到像素时 false）
 */
export function drawKeyFrame(layer, canvas, video, boxW, boxH) {
  if (!canvas || !video || video.readyState < 2 || !video.videoWidth) return false;
  return drawKeySource(layer, canvas, video, video.videoWidth, video.videoHeight, boxW, boxH);
}

/**
 * 把图片按图层的抠像参数画进 canvas（和视频走同一份像素算法）。
 *
 * 2026-12 用户：「添加图片素材，设置时要参考视频设置，也有基本设置 / 滤镜设置 / 绿幕抠图」——
 * 图片是静态的，画一次就够（画布预览、图片设置弹窗、绿幕窗口都只调这一下）。
 * @param {object} layer 画布图层
 * @param {HTMLCanvasElement} canvas 目标画布
 * @param {HTMLImageElement} img 已加载完的图片
 * @param {number} boxW  这一层在画布上的像素宽
 * @param {number} boxH  这一层在画布上的像素高
 * @returns {boolean} 画了没有（图片还没加载完 / 取不到像素时 false）
 */
export function drawKeyImage(layer, canvas, img, boxW, boxH) {
  if (!canvas || !img) return false;
  if (img.complete === false) return false;
  const iw = Number(img.naturalWidth || img.width) || 0;
  const ih = Number(img.naturalHeight || img.height) || 0;
  if (!iw || !ih) return false;
  return drawKeySource(layer, canvas, img, iw, ih, boxW, boxH);
}

/* 视频帧 / 图片共用的一份像素实现：像素来源不一样，剩下的抠像参数与铺法完全一致。 */
function drawKeySource(layer, canvas, source, vw, vh, boxW, boxH) {
  /* 处理分辨率封顶 480 宽：预览是给人看的，别让抠像把主线程吃满 */
  const scale = Math.min(1, 480 / Math.max(1, boxW));
  const cw = Math.max(1, Math.round(boxW * scale));
  const ch = Math.max(1, Math.round(boxH * scale));
  if (canvas.width !== cw) canvas.width = cw;
  if (canvas.height !== ch) canvas.height = ch;
  const ctx = canvas.getContext('2d');
  if (!ctx) return false;
  const cover = layer.fit === 'cover';
  const fitScale = cover ? Math.max(cw / vw, ch / vh) : Math.min(cw / vw, ch / vh);
  const dw = vw * fitScale;
  const dh = vh * fitScale;
  ctx.clearRect(0, 0, cw, ch);
  ctx.drawImage(source, (cw - dw) / 2, (ch - dh) / 2, dw, dh);
  let img;
  try { img = ctx.getImageData(0, 0, cw, ch); } catch (e) { return false; }
  const d = img.data;
  const p = keyParamsOf(layer);
  const key = p.color;
  const maxDist = 441.6729559300637;
  /* 高级模式：跟空场景参考帧逐像素比色差——跟空场面一样的地方抠掉，人一进来就不一样，留下。
   * 参考帧是按整幅视频「铺进画布」后截的，所以这里也用同一套铺法换算坐标（cx / dw / dh 见下面）。 */
  const ref = p.mode === 'pro' ? keyRefOf(layer) : null;
  const refW = ref && ref.data ? ref.data.width : 0;
  const refH = ref && ref.data ? ref.data.height : 0;
  const refData = refW ? ref.data.data : null;
  const cx = (cw - dw) / 2;
  const cy = (ch - dh) / 2;
  const sharpen = 1 + p.detail * 3;   /* 细节：alpha 曲线指数，1 最柔 → 4 最硬 */
  /* 高级模式但还没有空场景参考帧（刚选上还没一键抠图）：这一帧就照原样显示，不拿底色硬抠 */
  if (p.mode === 'pro' && !refData) { ctx.putImageData(img, 0, 0); return true; }
  let i = 0;
  for (let y = 0; y < ch; y += 1) {
    const ry = refH ? Math.min(refH - 1, Math.max(0, Math.floor((y - cy) / Math.max(1, dh) * refH))) : 0;
    for (let x = 0; x < cw; x += 1, i += 4) {
      let r = d[i];
      let g = d[i + 1];
      let b = d[i + 2];
      let cmp = key;
      if (refData) {
        const rx = Math.min(refW - 1, Math.max(0, Math.floor((x - cx) / Math.max(1, dw) * refW)));
        const j = (ry * refW + rx) * 4;
        cmp = { r: refData[j], g: refData[j + 1], b: refData[j + 2] };
      }
      const dr = r - cmp.r;
      const dg = g - cmp.g;
      const db = b - cmp.b;
      const dist = Math.sqrt(dr * dr + dg * dg + db * db) / maxDist;
      let a = 1;
      if (dist <= p.similarity) a = 0;
      else if (p.smoothness > 0 && dist < p.similarity + p.smoothness) a = (dist - p.similarity) / p.smoothness;
      if (a <= 0) { d[i + 3] = 0; continue; }
      /* 色相明显不是这块底色（皮肤 / 头发 / 灰衣服）→ 全不透明。
         只看 RGB 距离的话平滑度一大，整个人就被压成半透明（2026-12 用户：「抠图后透明度变化了」）。
         判据在 stage-model.js 的 keySolid，和直播窗口共用一份。 */
      if (keySolid(r, g, b, cmp.r, cmp.g, cmp.b)) a = 1;
      else if (sharpen > 1) a = Math.pow(a, sharpen);
      if (p.spill > 0 && g > Math.max(r, b)) {
        const target = Math.max(r, b);
        g = g + (target - g) * Math.min(1, p.spill);
      }
      const f = 1 + p.contrast;
      r = (r - 128) * f + 128 + p.brightness * 255;
      g = (g - 128) * f + 128 + p.brightness * 255;
      b = (b - 128) * f + 128 + p.brightness * 255;
      d[i] = clamp255(r);
      d[i + 1] = clamp255(g);
      d[i + 2] = clamp255(b);
      d[i + 3] = Math.max(0, Math.min(255, Math.round(255 * a * p.opacity)));
    }
  }
  /* 逐像素判色一定会把人像内部的深色 / 半透明细节（发丝、黑衣暗部、压缩噪点）抠成洞，
     背景就从洞里透出来——「抠图穿透」。和绿幕窗口的 keyGreen 同一口径：抠色 → 内部填充 → 落屏。
     只补被人像包住、泛洪走不到的洞，四周背景和手臂之间的空隙和外面连通，不会被填。
     顺序不能反：先填充再羽化会把洞边糊开、泛洪判不准（这里预览不羽化，但口径要保持一致）。 */
  fillAlphaHoles(d, cw, ch);
  ctx.putImageData(img, 0, 0);
  return true;
}
