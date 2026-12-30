/* 上传图片的「本地预览」缓存（2026-12-23 用户：「上传图片素材，要等一会才能在直播间显示」）。
 *
 * 上传到本机服务端之后，图片层再走 /api/video/wall/background 取一遍，浏览器要重新发请求、
 * 等响应、再解码；大图（4K 壁纸）这几步叠起来，画布上会先出现一个只有选中框、没有画面的空层。
 * 文件本来就在选文件那一下拿到了，这里直接留一份 blob: 地址：
 *   · uploadImage 上传前先 makeImagePreview(file) + warmImagePreview(url)（解码和上传并行）；
 *   · 上传成功后按**相对 data/视频 的路径**记下来（rememberImagePreview）；
 *   · 画布 / 素材库 / 各设置弹窗取图时先问 imagePreviewOf(rel)，有就用本地这张，没有才走接口。
 * 配置里存的**永远还是服务端路径**，刷新页面 / 重开客户端后缓存为空，照常从接口取图。
 *
 * 只放在内存里、不落盘；blob 地址要到页面卸载才失效，所以这里不主动 revoke（还在画布上的图层
 * 可能正引用着它），一页会话里上传的图片数量有限，占的是本机磁盘上一个 File 引用，不是副本。 */

const previews = new Map(); // rel（相对 data/视频）→ blob: 地址
const warmed = new Set();   // 已经发起过解码的 blob 地址

/* 选完文件就能拿到地址：给本地预览用，解码不用等上传返回。 */
export function makeImagePreview(file) {
  try {
    if (!file) return '';
    if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return '';
    return URL.createObjectURL(file);
  } catch (err) {
    return '';
  }
}

/* 提前把这张图解码好：和上传并行，图层挂上去时浏览器直接命中解码缓存，少等一次解码。 */
export function warmImagePreview(url) {
  try {
    if (!url || warmed.has(url)) return;
    if (typeof Image === 'undefined') return;
    warmed.add(url);
    const img = new Image();
    img.decoding = 'async';
    img.src = url;
    /* decode() 失败（格式坏了 / 老内核没有 decode）不用管：图层自己还能显示错误态 */
    const p = typeof img.decode === 'function' ? img.decode() : null;
    if (p && typeof p.catch === 'function') p.catch(() => {});
  } catch (err) {
    /* 只是预热，失败不影响上传 */
  }
}

/* 上传成功：把服务端路径和本地预览对上。rel 口径 = 「背景/x.png」，和配置 / 接口一致。 */
export function rememberImagePreview(rel, url) {
  const key = String(rel || '').replace(/\\/g, '/').replace(/^\/+/, '');
  if (!key || !url) return;
  previews.set(key, String(url));
  warmImagePreview(url);
}

/* 取图前先问这里：有本地预览就返回 blob 地址，没有返回 ''（调用方回落到服务端接口）。 */
export function imagePreviewOf(rel) {
  const key = String(rel || '').replace(/\\/g, '/').replace(/^\/+/, '');
  if (!key) return '';
  return previews.get(key) || '';
}

/* 当前会话里记了多少张：排障 / 测试用（不参与业务） */
export function imagePreviewCount() {
  return previews.size;
}

/* 页面卸载 / 测试清理：把记下的地址都 revoke 掉 */
export function clearImagePreviews() {
  for (const url of previews.values()) {
    try {
      if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url);
    } catch (err) {
      /* 已经失效就算了 */
    }
  }
  previews.clear();
  warmed.clear();
}
