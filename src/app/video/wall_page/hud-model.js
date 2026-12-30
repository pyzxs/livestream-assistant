/*
 * 直播窗口悬浮工具栏的纯逻辑（不碰页面，wall.js 与 Node 测试共用）。
 *
 * 一句话：把后端 wall_state.canvasScenes 下发的场景表，算成「现在第几场 / 上一场是谁 /
 * 标签写什么」，DOM 与请求都在 wall.js 里。抽出来的理由和 stage-model.js 一样——这几种
 * 取模回绕和脏数据兜底最容易写错，所以单独拎成纯函数。
 *
 * 场景条目形状（后端 video_sync.scenes()，见 wall_state.canvasScenes）：
 *     {id: 'scxxx', name: '场景一', ratio: '9:16', count: 3, active: true}
 * 只有 id / name / active 是这里要的，ratio / count 不参与（工具栏只显示名字，塞不下更多）。
 */

/**
 * 清洗场景表：丢掉不是对象的、没有 id 的，name 为空时退回 id，active 一律布尔化。
 * 返回新数组，不改入参（后端每 3 秒下发一次，改入参会污染下一轮的差异判断）。
 */
export function sceneList(scenes) {
  if (!Array.isArray(scenes)) return [];
  var out = [];
  for (var i = 0; i < scenes.length; i++) {
    var one = scenes[i];
    if (!one || typeof one !== 'object') continue;
    var id = String(one.id == null ? '' : one.id).trim();
    if (!id) continue;
    out.push({
      id: id,
      name: String(one.name == null ? '' : one.name).trim() || id,
      active: !!one.active,
    });
  }
  return out;
}

/** 当前激活的场景下标；没有（或不止一个，取第一个）返回下标，找不到返回 -1。 */
export function activeIndex(scenes) {
  var list = sceneList(scenes);
  for (var i = 0; i < list.length; i++) {
    if (list[i].active) return i;
  }
  return -1;
}

/**
 * 相对当前场景走 step 步（+1 下一场 / -1 上一场），回绕到目标下标。
 * 只有一场、或表是脏的 → -1（调用方据此把 ‹ › 按钮置灰，别让它点出一场空切换）。
 * 没有激活场景时（比如刚导入场景还没选）：下一场从头开始、上一场从末尾开始。
 */
export function stepIndex(scenes, step) {
  var list = sceneList(scenes);
  var n = list.length;
  if (n < 2) return -1;
  var step2 = Number(step);
  if (!isFinite(step2) || step2 === 0) return -1;
  var dir = step2 > 0 ? 1 : -1;
  var ai = -1;
  for (var i = 0; i < n; i++) {
    if (list[i].active) { ai = i; break; }
  }
  if (ai < 0) return dir > 0 ? 0 : n - 1;
  return (ai + dir + n) % n;
}

/** 工具栏中间那行字：当前场景名；一场都没有时给空串（wall.js 画成 '—'）。 */
export function sceneLabel(scenes) {
  var list = sceneList(scenes);
  for (var i = 0; i < list.length; i++) {
    if (list[i].active) return list[i].name;
  }
  return '';
}
