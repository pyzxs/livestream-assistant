<script setup>
/* 直播间左栏：**场景磁贴** + 当前场景的「素材」一段（2026-12 用户：「原来直播间是多场景，
 * 后来去掉了。现在再加回来」）。
 * 只发事件，不改数据：切 / 新建 / 删除 / 改名都交给页面（lib/scenes.js 才是真源），
 * 选中素材、播放 / 隐藏 / 锁定、⋯ 菜单同样由页面处理。 */
import { computed, nextTick, ref } from 'vue';
import { layerSummary } from '../lib/canvas.js';

const props = defineProps({
  /* [{ id, name, count, active }]，顺序就是磁贴顺序（lib/scenes.js 的 sceneList） */
  scenes: { type: Array, default: () => [] },
  layers: { type: Array, default: () => [] },
  selId: { type: String, default: '' },
  /* 视频素材的播放状态（id → true/false）：由页面统一持有，行上的 ▶/■ 只是切它 */
  playing: { type: Object, default: () => ({}) },
  /* 直播中（2026-12 用户：「如果正在播放中，直播间元素不能修改……所有直播间所有操作都不能操作」）：
     按钮全置灰、磁贴点不动；真被点到（双击 / 键盘）就发 blocked 让页面统一提示一句。 */
  locked: { type: Boolean, default: false },
});
/* 'scene-add' 2026-12-04 加回来了：2026-12-03「新建场景临时只读」撤掉的那颗「＋ 新建」
 * 按用户截图要求恢复——「场景上的新建按钮打开，不要隐藏了」。 */
const emit = defineEmits([
  'scene', 'scene-add', 'scene-del', 'scene-rename', 'scene-copy', 'blocked',
]);

/* 直播中把三处交互拦在发事件之前：磁贴切场景、双击改名、点素材行 */
function pickScene(id) {
  if (props.locked) { emit('blocked'); return; }
  emit('scene', id);
}
function beginRename(s) {
  if (props.locked) { emit('blocked'); return; }
  startRename(s);
}
function pickMaterial(id) {
  if (props.locked) { emit('blocked'); return; }
  emit('material', id);
}
/* 场景数上限，和 lib/scenes.js 的 SCENE_MAX 一致（到顶就不再显示「复制场景」） */
const SCENE_LIMIT = 12;

const S = (d) =>
  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + d + '</svg>';
const TYPE_ICON = {
  image: S('<rect x="3" y="4.5" width="18" height="15" rx="2"/><circle cx="8.5" cy="10" r="1.6"/><path d="M4 17l5-4.5 4 3.5 3-2.5 4 3.5"/>'),
  video: S('<rect x="3" y="5.5" width="13" height="13" rx="2"/><path d="M16 10.5 21 8v8l-5-2.5z"/>'),
  audio: S('<circle cx="7" cy="17" r="3"/><circle cx="18" cy="15" r="3"/><path d="M10 17V8l11-2v9"/>'),
  text: S('<path d="M5 6h14M12 6v13M9 19h6"/>'),
  camera: S('<circle cx="12" cy="12" r="3.4"/><path d="M3.5 8.5h3l1.4-2h8.2l1.4 2h3v10.5a1.5 1.5 0 0 1-1.5 1.5H5a1.5 1.5 0 0 1-1.5-1.5z"/>'),
  screen: S('<rect x="3" y="4.5" width="18" height="11" rx="2"/><path d="M9 20.5h6M12 15.5v5"/>'),
  /* 图像幻灯片（2026-12）：两张叠在一起的画片 */
  slideshow: S('<rect x="3" y="6" width="13" height="10" rx="2"/><path d="M8 20h11a2 2 0 0 0 2-2V9"/><path d="M6.5 13l2.6-2.2 2.4 2 2-1.6"/>'),
  /* 数字人（2026-12）：人像剪影 */
  avatar: S('<circle cx="12" cy="8.6" r="3.6"/><path d="M4.8 20.4c.6-3.9 3.6-6.2 7.2-6.2s6.6 2.3 7.2 6.2"/>'),
  /* 手机摄像头（2026-12 扫码直连）：手机外形 */
  phone: S('<rect x="7" y="2.5" width="10" height="19" rx="2.5"/><path d="M11 18.5h2"/>'),
};
/* 素材行右侧的动作图标（2026-12 用户截图：视频有播放/停止，其它有隐藏、锁定、⋯） */
const ROW_ICON = {
  play: S('<path d="M8 5l11 7-11 7z"/>'),
  stop: S('<rect x="7" y="7" width="10" height="10" rx="1.5"/>'),
  eye: S('<path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12z"/><circle cx="12" cy="12" r="2.6"/>'),
  eyeOff: S('<path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12z"/><path d="M4 3l16 18"/>'),
  lock: S('<rect x="5" y="10.5" width="14" height="9.5" rx="2"/><path d="M8.5 10.5V7.5a3.5 3.5 0 0 1 7 0v3"/>'),
  unlock: S('<rect x="5" y="10.5" width="14" height="9.5" rx="2"/><path d="M8.5 10.5V7.5a3.5 3.5 0 0 1 6.6-1.6"/>'),
};

/* 双击磁贴就地改名：Enter / 失焦提交，Esc 取消；空名字当取消（磁贴得有个能读的字）。
 * 输入框只在改名那一块出现，所以用函数 ref 拿元素，别用同名 ref（v-for 里会变成数组）。 */
const renaming = ref('');
const renameVal = ref('');
let renameEl = null;
function setRenameInput(el) { renameEl = el || null; }
function startRename(s) {
  renaming.value = s.id;
  renameVal.value = s.name;
  nextTick(() => {
    if (!renameEl) return;
    renameEl.focus();
    renameEl.select();
  });
}
function commitRename() {
  const id = renaming.value;
  if (!id) return;
  renaming.value = '';
  const name = String(renameVal.value || '').trim().slice(0, 20);
  if (name) emit('scene-rename', id, name);
}
function cancelRename() {
  renaming.value = '';
}

/* 素材行：类型图标 + 名字 + 摘要（摘要和名字一样时只显示一行，别重复两遍） */
const mats = computed(() =>
  (props.layers || []).map((l) => {
    const summary = layerSummary(l);
    return {
      id: l.id,
      type: l.type,
      hidden: l.hidden === true,
      locked: l.locked === true,
      playing: !!props.playing[l.id],
      name: l.name || l.type,
      icon: TYPE_ICON[l.type] || TYPE_ICON.image,
      sub: String(summary || '') === String(l.name || '') ? '' : summary,
    };
  })
);
</script>

<template>
  <aside class="dhl-side panel">
    <!-- 场景磁贴（2026-12 用户：「原来直播间是多场景，后来去掉了。现在再加回来」）：
         点磁贴切场景（切完绿幕窗口就画那一张），双击改名字，hover 出现删除键；
         只剩一个场景时不显示删除键（最后一张不能删）。 -->
    <div class="dy-sec-head">
      <span>场景</span>
      <span class="grow"></span>
      <span class="dy-sec-sub">{{ scenes.length }} 个</span>
    </div>

    <div class="dy-scene-grid">
      <div
        v-for="s in scenes"
        :key="s.id"
        class="dy-tile dy-scene"
        :class="{ active: s.active, locked }"
        role="button"
        tabindex="0"
        :aria-disabled="locked ? 'true' : 'false'"
        :title="locked ? '正在直播中：场景已锁定' : s.name + '（点击切到这个场景，双击改名）'"
        :aria-current="s.active ? 'true' : 'false'"
        @click="pickScene(s.id)"
        @keydown.enter.prevent="pickScene(s.id)"
        @dblclick="beginRename(s)"
      >
        <input
          v-if="renaming === s.id"
          :ref="setRenameInput"
          class="dy-scene-inp"
          type="text"
          maxlength="20"
          :value="renameVal"
          :aria-label="'场景改名：' + s.name"
          @click.stop
          @dblclick.stop
          @input="renameVal = $event.target.value"
          @keydown.enter.prevent="commitRename"
          @keydown.esc.prevent="cancelRename"
          @blur="commitRename"
        />
        <template v-else>
          <span class="lbl">{{ s.name }}</span>
          <!-- 2026-12 用户：「在场景名后面有一个（显示该场景素材数量）」，如「场景一（20）」 -->
          <span class="dy-scene-cnt" :title="s.count + ' 个素材'">（{{ s.count }}）</span>
        </template>
        <button
          v-if="scenes.length < SCENE_LIMIT"
          class="dy-scene-copy"
          type="button"
          :disabled="locked"
          :title="locked ? '正在直播中：先点「停止直播」再复制场景' : '复制「' + s.name + '」（素材一起复制一份）'"
          aria-label="复制场景"
          @click.stop="emit('scene-copy', s.id)"
        >⧉</button>
        <button
          v-if="scenes.length > 1"
          class="dy-scene-del"
          type="button"
          :disabled="locked"
          :title="locked ? '正在直播中：先点「停止直播」再删除场景' : '删除「' + s.name + '」'"
          aria-label="删除场景"
          @click.stop="emit('scene-del', s.id)"
        >
          <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M3 3l6 6M9 3l-6 6"/></svg>
        </button>
      </div>
    </div>

    <!-- 2026-12 用户（截图圈住原来长在「场景」标题右边的「＋ 新建」）：
         「新建场景按钮也要像新建素材一样在场景卡片的底部」——搬到场景列表底下、紧贴「素材」标题上方，
         和左栏最下面那条「＋ 添加素材」同一个模样（同 .dy-row-btn：整栏宽、30px、描边）。
         直播中 / 到上限时置灰（和场景行上的复制 · 删除一致）；这条按钮不参与上下 1:3 的高度分配。 -->
    <div class="dy-scene-add-row">
      <button
        class="dy-row-btn"
        type="button"
        :disabled="locked || scenes.length >= SCENE_LIMIT"
        :title="locked
          ? '正在直播中：先点「停止直播」再新建场景'
          : (scenes.length >= SCENE_LIMIT ? '场景最多 ' + SCENE_LIMIT + ' 个' : '新建一个空场景（插在当前场景后面，建完直接切过去）')"
        aria-label="新建场景"
        @click="emit('scene-add')"
      >＋ 新建场景</button>
    </div>

    <div class="dy-sec-head">
      <span>素材</span>
      <span class="grow"></span>
      <span class="dy-sec-sub">{{ mats.length }} 个</span>
    </div>

    <div class="dhl-list">
    <div v-if="mats.length" class="dy-mat-list">
      <!-- 行必须是 div：里面还嵌着一个 ⋯ 按钮 -->
      <div
        v-for="m in mats"
        :key="m.id"
        class="dy-mat"
        role="button"
        tabindex="0"
        :class="{ sel: m.id === selId, hid: m.hidden, locked: m.locked, playing: m.playing, ro: locked }"
        :title="locked ? '正在直播中：素材已锁定' : (m.sub || m.name) + '（点它选中；点右侧 ⋯ 打开素材设置）'"
        @click="pickMaterial(m.id)"
        @keydown.enter.prevent="pickMaterial(m.id)"
      >
        <span class="ico" v-html="m.icon"></span>
        <span class="txt">
          <span class="n">{{ m.name }}</span>
          <span v-if="m.sub" class="s">{{ m.sub }}</span>
        </span>
        <span class="dy-mat-ops">
          <button
            v-if="m.type === 'video' || m.type === 'slideshow'"
            class="op"
            type="button"
            :disabled="locked"
            :title="locked ? '正在直播中：先点「停止直播」' : (m.playing ? '停止播放' : (m.type === 'video' ? '在画布上播放这个视频' : '在画布上播放这个幻灯片'))"
            :aria-label="m.playing ? '停止播放' : (m.type === 'video' ? '播放视频' : '播放幻灯片')"
            @click.stop="emit('material-play', m.id)"
            v-html="m.playing ? ROW_ICON.stop : ROW_ICON.play"
          ></button>
          <button
            class="op"
            type="button"
            :class="{ on: m.hidden }"
            :disabled="locked"
            :title="locked ? '正在直播中：先点「停止直播」' : (m.hidden ? '显示这个素材' : '隐藏这个素材（隐藏后不上画布）')"
            :aria-label="m.hidden ? '显示素材' : '隐藏素材'"
            @click.stop="emit('material-hide', m.id)"
            v-html="m.hidden ? ROW_ICON.eyeOff : ROW_ICON.eye"
          ></button>
          <button
            class="op"
            type="button"
            :class="{ on: m.locked }"
            :disabled="locked"
            :title="locked ? '正在直播中：先点「停止直播」' : (m.locked ? '解锁这个素材' : '锁定这个素材（锁定后拖不动、删不掉）')"
            :aria-label="m.locked ? '解锁素材' : '锁定素材'"
            @click.stop="emit('material-lock', m.id)"
            v-html="m.locked ? ROW_ICON.lock : ROW_ICON.unlock"
          ></button>
          <button
            class="more"
            type="button"
            :disabled="locked"
            title="素材操作：设置 / 位置重置 / 重命名 / 复制 / 粘贴 / 删除素材"
            aria-label="素材操作"
            @click.stop="emit('menu', m.id, $event)"
            @keydown.enter.stop.prevent="emit('menu', m.id, $event)"
          >⋯</button>
        </span>
      </div>
    </div>
    <div v-else class="dy-mat-empty">
      这张场景还没有素材。点下面的「＋ 添加素材」放摄像头、投屏、视频、图片或文字。
    </div>
    </div>

    <!-- 动作行（2026-12-03 用户截图：圈住「＋ 添加素材 / 清空」写「移动底部」）：
         搬回左栏最底下、通栏贴底；素材列表占满上面并自己滚，这一行始终露着。 -->
    <div class="dy-left-row dhl-actions">
      <button class="dy-row-btn" :disabled="locked" :title="locked ? '正在直播中：先点「停止直播」再加素材' : '往画布上添加摄像头 / 投屏 / 视频 / 图片 / 文字'" @click="emit('add-media')">＋ 添加素材</button>
      <button class="dy-row-btn ghost" :disabled="locked" :title="locked ? '正在直播中：先点「停止直播」再清空' : '清空画布上的素材（素材文件不删）'" @click="emit('clear')">清空</button>
    </div>
  </aside>
</template>

<style scoped src="./LiveScenePanel.css"></style>
