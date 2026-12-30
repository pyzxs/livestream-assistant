<script setup>
/* 素材操作菜单（2026-12 用户：「左上角的素材图上图，有一些操作按钮和菜单，比如设置不在图2下显示，
 * 是弹出处理的」）。对标直播伴侣素材行的 ⋯：设置 / 滤镜效果 / 蒙版 / 转场效果 / 位置重置 / 重命名 /
 * 复制 / 粘贴 / 删除素材。2026-12 用户：「所有素材选项点击...都上上图的选项，仅仅是设置弹窗不同」——
 * 这张菜单对每种素材都长一样，只有「设置」按类型分流到各自的弹窗
 * （摄像头设置 / 图像幻灯片设置 / 数字人设置 / 视频设置 / 图片设置 / 通用素材设置）。
 *
 * 之所以挂在 App.vue 根下 + Teleport 到 body：素材行在左栏、图层在画布上，两处都要能唤起同一张菜单，
 * 而画布那块有 overflow 裁剪，fixed 定位只有挂到 body 才不会被切掉。状态见 lib/layerMenu.js。 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import {
  canPaste, closeMenu, copyLayer, layerById, layerLabel, layerUi,
  openAvatarDialog, openCameraDialog, openCaptureDialog, openDialog, openImageDialog, openPhoneDialog, openRename, openSlideDialog, openVideoDialog, pasteLayer, removeLayer, resetLayer,
  setLayerFilter, setLayerMask, setLayerTrans, setMaskGeom,
} from '../lib/layerMenu.js';
import { CAMERA_FILTERS, MASK_GEOM, MASK_PRESETS, TRANS_PRESETS, fxDotsOf, maskGeomOf, maskOf } from '../lib/canvas.js';

const layer = computed(() => layerById(layerUi.id));
const menuOpen = computed(() => !!(layerUi.menu && layer.value));
const boxEl = ref(null);
const pos = ref({ x: 0, y: 0 });

/* 菜单靠着按钮右下角开，但不能开出窗口外面：测量之后按视口收一次 */
async function place() {
  pos.value = { x: layerUi.x, y: layerUi.y };
  await nextTick();
  const el = boxEl.value;
  const w = (el && el.offsetWidth) || 168;
  const h = (el && el.offsetHeight) || 250;
  const vw = window.innerWidth || 1280;
  const vh = window.innerHeight || 800;
  const pad = 8;
  pos.value = {
    x: Math.max(pad, Math.min(layerUi.x, vw - w - pad)),
    y: Math.max(pad, Math.min(layerUi.y, vh - h - pad)),
  };
}

watch(() => [layerUi.menu, layerUi.id], () => { if (menuOpen.value) place(); });

/* 每项都是「点完就关菜单」：连点两下 ⋯ 不会叠出第二张 */
function act(fn) {
  const id = layerUi.id;
  closeMenu();
  fn(id);
}

function onPaste() {
  closeMenu();
  pasteLayer();
}

/* 「设置」按素材类型分流（2026-12 用户：「摄像头素材的菜单和视频素材一样，设置弹窗即使添加摄像头
 * 时的那个弹窗」）：摄像头打开的是「摄像头设置」弹窗（分辨率 / 画质 / 美颜 / 绿幕 / 运镜那一整套），
 * 幻灯片打开的是「图像幻灯片设置」弹窗（图片列表 / 轮播时间 / 转场），其余素材还是那条通用的素材设置。 */
function onSettings(id) {
  const l = layerById(id);
  if (l && l.type === 'camera') openCameraDialog(id);
  /* 手机摄像头：2026-12 方案 B——「设置」回到扫码那张弹窗（换手机 / 重扫码 / 断开），
     不摆摄像头那套分辨率 / 画质（那些在手机那头选） */
  else if (l && l.type === 'phone') openPhoneDialog(id);
  /* 幻灯片也是同一个逻辑：打开「图像幻灯片设置」（多图 / 轮播 / 转场），通用素材设置只管名称和摆放 */
  else if (l && l.type === 'slideshow') openSlideDialog(id);
  /* 数字人：2026-12 用户「数字人设置要参考摄像头设置，能够对数字人处理，比如模糊周边」——
     打开 MtAvatarDialog（基础 / 滤镜 / 人像处理 / 绿幕抠图），不再走通用的素材设置 */
  else if (l && l.type === 'avatar') openAvatarDialog(id);
  /* 视频：2026-12 用户「视频界面设置的结构也参考摄像头设置」——打开 MtVideoDialog
     （基础 / 滤镜 / 绿幕抠图 + 首帧预览），通用素材设置只管名称和摆放 */
  else if (l && l.type === 'video') openVideoDialog(id);
  /* 图片：2026-12 用户「添加图片素材，设置时要参考视频设置，也有基本设置 / 滤镜设置 / 绿幕抠图」——
     打开 MtImageDialog（同一张壳），不再走通用素材设置 */
  else if (l && l.type === 'image') openImageDialog(id);
  /* 画面捕捉（2026-12 用户：「增加一组 画面捕捉」）：全屏 / 窗口素材的「设置」回到
     「选择屏幕 / 选择窗口」那张弹窗（换显示器 / 换窗口），不再走通用的素材设置 */
  else if (l && l.type === 'screen') openCaptureDialog(id);
  else openDialog(id);
}

/* ───────── 二级列表：滤镜效果 / 蒙版 / 转场效果（2026-12 用户：素材 ⋯ 菜单截图） ─────────
 * 直播伴侣是原地展开一列（不是另开弹窗），这里也一样：菜单本体换成「‹ 返回 + 预设列表」，
 * 点一项就写进图层并关菜单。三项对所有素材类型都列，点下去也都是真生效的（见 MtCanvasStage 的 mediaFxStyle）。 */
const sub = ref(''); // '' | 'filter' | 'mask' | 'trans'
const SUB_TITLE = { filter: '滤镜效果', mask: '蒙版', trans: '转场效果' };
/* 旧版那 6 档滤镜（明亮 / 暖色 / 黑白…）不进列表，但配置里还认（见 CAMERA_FILTERS 的 legacy） */
const filterList = CAMERA_FILTERS.filter((f) => !f.legacy);
const subList = computed(() => {
  if (sub.value === 'mask') return MASK_PRESETS;
  if (sub.value === 'trans') return TRANS_PRESETS;
  return filterList;
});
const subTitle = computed(() => SUB_TITLE[sub.value] || '');
const subCurrent = computed(() => {
  const l = layer.value;
  if (!l) return 'none';
  if (sub.value === 'mask') return l.maskKey || 'none';
  if (sub.value === 'trans') return l.transKey || 'none';
  return l.filterKey || 'none';
});
const dots = computed(() => fxDotsOf(layer.value));

function openSub(key) {
  sub.value = key;
  nextTick(place);
}

/* ───────── 圆形 / 椭圆的三个滑杆（2026-12 用户：「上图圆形蒙版」） ─────────
 * 用户要的是「真正的圆 + 直径 / 圆心 / 羽化可调」：圆 / 椭圆是现算的蒙版（见 fx-model 的 maskStyleOf），
 * 所以选完不关菜单，就地展开三根滑杆；选别的形状（或「无」）还是老规矩「点完就收」。 */
const maskCur = computed(() => maskOf(layer.value));
const maskAdjustable = computed(() => !!(sub.value === 'mask' && maskCur.value && maskCur.value.shape));
const maskGeom = computed(() => maskGeomOf(layer.value || {}));
const maskSizeLabel = computed(() => (maskCur.value && maskCur.value.key === 'ellipse' ? '大小' : '直径'));

function setGeom(field, ev) {
  setMaskGeom(layerUi.id, field, ev && ev.target ? ev.target.value : 0);
  nextTick(place); /* 滑杆换了值菜单高度可能变，重新收一次边 */
}
function pick(key) {
  const id = layerUi.id;
  const which = sub.value;
  if (which === 'mask') setLayerMask(id, key);
  else if (which === 'trans') setLayerTrans(id, key);
  else setLayerFilter(id, key);
  /* 圆 / 椭圆：留着二级列表 + 滑杆，选完立刻能调直径和羽化 */
  const hitMask = which === 'mask' ? MASK_PRESETS.find((m) => m.key === key) : null;
  if (hitMask && hitMask.shape) {
    sub.value = 'mask';
    nextTick(place);
    return;
  }
  sub.value = '';
  closeMenu();
}
/* 关掉菜单就把二级列表收回去：下次点 ⋯ 又是主菜单 */
watch(() => layerUi.menu, (on) => { if (!on) sub.value = ''; });

function onKey(e) {
  if (e.key === 'Escape' && menuOpen.value) closeMenu();
}
onMounted(() => window.addEventListener('keydown', onKey));
onBeforeUnmount(() => window.removeEventListener('keydown', onKey));
</script>

<template>
  <Teleport to="body">
    <template v-if="menuOpen">
      <!-- 点空白处关菜单；用 pointerdown 而不是 click：拖动画布时也能立刻收起 -->
      <div class="mt-lmenu-catch" @pointerdown="closeMenu" @contextmenu.prevent="closeMenu"></div>
      <div
        ref="boxEl"
        class="mt-lmenu"
        :class="{ wide: maskAdjustable }"
        role="menu"
        :style="{ left: pos.x + 'px', top: pos.y + 'px' }"
      >
        <!-- 二级列表：‹ 返回 + 预设（原地展开，和直播伴侣一样） -->
        <template v-if="sub">
          <div class="hd sub">
            <button class="back" type="button" aria-label="返回" @click="sub = ''">‹</button>
            <span class="st">{{ subTitle }}</span>
          </div>
          <div class="sub-list">
            <button
              v-for="it in subList"
              :key="it.key"
              class="item"
              type="button"
              role="menuitem"
              :class="{ on: subCurrent === it.key }"
              @click="pick(it.key)"
            >
              {{ it.label }}<span v-if="subCurrent === it.key" class="tick">✓</span>
            </button>
          </div>
          <!-- 圆形 / 椭圆：选完就地展开三根滑杆（2026-12 用户：「上图圆形蒙版」要真正的圆 + 可调）。
               拖动时画布 / 绿幕窗口都按同一份 maskStyleOf 现算，所以拖一下就变，不用重新选形状。 -->
          <div v-if="maskAdjustable" class="adj">
            <div class="row">
              <span class="k">{{ maskSizeLabel }}</span>
              <input
                type="range"
                :min="MASK_GEOM.size.min"
                :max="MASK_GEOM.size.max"
                step="1"
                :value="maskGeom.size"
                :title="'蒙版' + maskSizeLabel + '：占素材短边的百分比'"
                @input="setGeom('size', $event)"
              />
              <span class="v">{{ Math.round(maskGeom.size) }}%</span>
            </div>
            <div class="row">
              <span class="k">横向</span>
              <input
                type="range"
                :min="MASK_GEOM.cx.min"
                :max="MASK_GEOM.cx.max"
                step="1"
                :value="maskGeom.cx"
                title="圆心横向位置（占素材宽度的百分比）"
                @input="setGeom('cx', $event)"
              />
              <span class="v">{{ Math.round(maskGeom.cx) }}%</span>
            </div>
            <div class="row">
              <span class="k">纵向</span>
              <input
                type="range"
                :min="MASK_GEOM.cy.min"
                :max="MASK_GEOM.cy.max"
                step="1"
                :value="maskGeom.cy"
                title="圆心纵向位置（占素材高度的百分比）"
                @input="setGeom('cy', $event)"
              />
              <span class="v">{{ Math.round(maskGeom.cy) }}%</span>
            </div>
            <div class="row">
              <span class="k">羽化</span>
              <input
                type="range"
                :min="MASK_GEOM.feather.min"
                :max="MASK_GEOM.feather.max"
                step="1"
                :value="maskGeom.feather"
                title="边缘羽化：占半径的百分比，0 = 硬边"
                @input="setGeom('feather', $event)"
              />
              <span class="v">{{ Math.round(maskGeom.feather) }}%</span>
            </div>
            <p class="note">圆形按素材最短边取正圆；羽化 0 = 硬边，越大边缘越柔。</p>
          </div>
        </template>

        <template v-else>
          <div class="hd">{{ layerLabel(layer) }} · {{ layer.name || '未命名素材' }}</div>
          <button class="item" type="button" role="menuitem" @click="act(onSettings)">设置</button>
          <button class="item" type="button" role="menuitem" @click="openSub('filter')">
            滤镜效果<span v-if="dots.filter" class="dot" title="已设置"></span>
          </button>
          <button class="item" type="button" role="menuitem" @click="openSub('mask')">
            蒙版<span v-if="dots.mask" class="dot" title="已设置"></span>
          </button>
          <button class="item" type="button" role="menuitem" @click="openSub('trans')">
            转场效果<span v-if="dots.trans" class="dot" title="已设置"></span>
          </button>
          <button class="item" type="button" role="menuitem" @click="act(resetLayer)">位置重置</button>
          <button class="item" type="button" role="menuitem" @click="act(openRename)">重命名</button>
          <div class="sep"></div>
          <button class="item" type="button" role="menuitem" @click="act(copyLayer)">复制</button>
          <button class="item" type="button" role="menuitem" :disabled="!canPaste()" @click="onPaste">
            粘贴<span v-if="!canPaste()" class="tip">（先复制一个素材）</span>
          </button>
          <div class="sep"></div>
          <button class="item danger" type="button" role="menuitem" @click="act(removeLayer)">删除素材</button>
        </template>
      </div>
    </template>
  </Teleport>
</template>
