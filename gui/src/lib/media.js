/* 素材搬运（画布 / 添加素材弹窗 / 素材库共用）
 *
 * 三个来源，都是后端已有的真接口，这里只做薄封装：
 *   图片  GET  /api/video/images             → {images:[{name,wall,folder,size,updated}]}，wall 相对 data/视频
 *         POST /api/video/background?name=   → {name,rel:'背景/x.png',size}，落 data/视频/背景
 *   视频  GET  /api/media/files              → {files:[{name,rel,kind:'video'|'audio',group,size,updated}]}
 *         POST /api/video/upload?folder=&name= → {name,size,folder}，落 data/视频/<folder>
 *   音频  POST /api/media/upload?name=       → {name,rel:'播报回复/x.mp3',size}
 *         POST /api/media/preview {name,preview_only:true} → 本机试听（不进播报队列）
 *
 * 上传一律原始字节直传（body: File），不组 FormData —— 后端接口就是这么收的。
 * 前端约束：只用原生 fetch，不引第三方 HTTP 库。
 */
import { api } from './http.js';
import { makeImagePreview, rememberImagePreview, warmImagePreview } from './previewCache.js';

/* 元信息错误拿不到 message 时，别让界面只显示「HTTP 500」 */
function errText(res, data) {
  if (data) {
    const msg = data.hint || data.detail || data.error || data.message;
    if (msg) return String(msg);
  }
  return 'HTTP ' + res.status;
}

async function postRaw(url, file) {
  let res;
  try {
    res = await fetch(url, { method: 'POST', body: file });
  } catch (err) {
    throw new Error('网络错误：' + (err && err.message ? err.message : String(err)));
  }
  let data = null;
  try {
    data = await res.json();
  } catch (err) {
    data = null;
  }
  if (!res.ok || (data && data.ok === false)) throw new Error(errText(res, data));
  return data || {};
}

export async function listImages() {
  const r = await api('GET', '/video/images');
  return Array.isArray(r.images) ? r.images : [];
}

/* 音频 + 视频一起列（后端一个接口给完），再按 kind 分组 */
export async function listMedia() {
  const r = await api('GET', '/media/files');
  const files = Array.isArray(r.files) ? r.files : [];
  return {
    videos: files.filter((f) => f.kind === 'video'),
    audios: files.filter((f) => f.kind === 'audio'),
    all: files,
  };
}

export async function uploadImage(file) {
  /* 本地预览（2026-12-23 用户：「上传图片素材，要等一会才能在直播间显示」）：
     选完文件先记下 blob 地址并开始解码，和上传并行；上传成功后按服务端路径登记，画布 / 素材库
     直接拿本地这张显示，不用等 /api/video/wall/background 再下一次请求 + 解码。配置里存的仍是
     服务端路径（调用方拿到的 rel），刷新后缓存为空、照常走接口。 */
  const preview = makeImagePreview(file);
  if (preview) warmImagePreview(preview);
  try {
    const r = await postRaw('/api/video/background?name=' + encodeURIComponent(file.name), file);
    const rel = r.rel || '背景/' + file.name;
    if (preview) rememberImagePreview(rel, preview);
    return { rel, name: r.name || file.name, size: r.size || file.size };
  } catch (err) {
    if (preview) {
      try {
        if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(preview);
      } catch (e) { /* 已经失效就算了 */ }
    }
    throw err;
  }
}

/* 画布素材统一收进「素材」文件夹，和绿幕播放器的「轮播视频」分开，找起来不乱 */
export async function uploadVideo(file, folder = '素材') {
  const r = await postRaw(
    '/api/video/upload?folder=' + encodeURIComponent(folder) + '&name=' + encodeURIComponent(file.name),
    file
  );
  const name = r.name || file.name;
  return { rel: folder + '/' + name, name, size: r.size || file.size };
}

export async function uploadAudio(file) {
  const r = await postRaw('/api/media/upload?name=' + encodeURIComponent(file.name), file);
  return { rel: r.rel || file.name, name: r.name || file.name, size: r.size || file.size };
}

/* 试听只管本机喇叭：不进播报队列、不影响正在播的队列逻辑（后端注释原话） */
export function previewMedia(rel) {
  return api('POST', '/media/preview', { name: rel, preview_only: true });
}

export function stopPreview() {
  return api('POST', '/media/preview/stop', {});
}

/* 选文件：返回 Promise<File|null>；用户点取消时 resolve(null)，别让调用方一直挂着。
 * 用 <input type=file> 而不是新的 showOpenFilePicker，是因为后者在 Electron 老内核上不可用。 */
export function pickFile(accept) {
  return new Promise((resolve) => {
    const el = document.createElement('input');
    el.type = 'file';
    el.accept = accept || '';
    el.style.display = 'none';
    document.body.appendChild(el);
    let done = false;
    const finish = (file) => {
      if (done) return;
      done = true;
      try {
        document.body.removeChild(el);
      } catch (err) {
        /* 已经移除过就算了 */
      }
      resolve(file || null);
    };
    el.addEventListener('change', () => finish(el.files && el.files[0]));
    /* Chrome 113+ 有 cancel 事件；老内核靠「窗口重新聚焦后没有文件」兜底 */
    el.addEventListener('cancel', () => finish(null));
    el.click();
  });
}
