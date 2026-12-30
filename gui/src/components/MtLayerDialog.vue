<script setup>
/* 素材「设置」弹窗（2026-12 用户：「比如设置不在图2下显示，是弹出处理的」）。
 *
 * 字段和原来画布下方那条常驻属性栏一字不差，只是搬进弹窗：名称 / 文字内容 / 字号 / 颜色 /
 * 铺满方式 / 循环播放 + 静音 / 不透明度 / 位置 / 层级 / 来源路径。
 * 改完直接写回 cfg.video_sync.canvas_layout（touch()），700ms 自动保存落 livestream.db；
 * 2026-12 用户「没有保存按钮」——底部补一颗「保存」：立刻 flushSave() 落盘再关弹窗，
 * 想马上确认存住了就点它（不点也会自动存）。
 * 状态在 lib/layerMenu.js，和 ⋯ 菜单共用同一份（layerUi.id），两处永远指向同一个素材。
 * 摄像头 / 幻灯片 / 数字人各自的完整设置都在它们自己的弹窗里（MtCameraDialog / MtSlideDialog /
 * MtAvatarDialog），这条只负责名称与摆放 —— 菜单「重命名」也走它。 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { LAYER_LABEL } from '../lib/canvas.js';
import { WALL_FONTS as FONTS } from '../lib/fonts.js';
import { touch } from '../lib/scenes.js';
import { flushSave, toast } from '../lib/store.js';
import { closeDialog, layerById, layerUi, raiseLayer, removeLayer } from '../lib/layerMenu.js';

/* 摄像头素材的「设置」不再走这条通用弹窗（2026-12 用户：「摄像头素材的菜单和视频素材一样，
 * 设置弹窗即使添加摄像头时的那个弹窗」）：菜单里的「设置」直接打开 MtCameraDialog，
 * 设备 / 分辨率 / 画质 / 美颜 / 绿幕 / 镜头特效都在那边。这里只剩「重命名」会用到——
 * 名称与摆放仍然是这套字段。 */
const layer = computed(() => layerById(layerUi.id));
const dlgOpen = computed(() => !!(layerUi.dlg && layer.value));
const nameEl = ref(null);

/* 有「文件地址」的素材类型；摄像头 / 投屏是实时流，没有路径可显示 */
const isFile = computed(() => !!layer.value && ['image', 'video', 'audio'].includes(layer.value.type));

/* 改一格就写回配置（v-model 已经改了图层对象，这里只负责触发落库） */
function onChange() {
  touch();
}

function onRaise(dir) {
  raiseLayer(layerUi.id, dir);
}

function onRemove() {
  removeLayer(layerUi.id);
  closeDialog();
}

/* 底部「保存」：其实每次改都写回 cfg 了，这里只是立刻落盘 + 关弹窗（用户要一颗明确的保存按钮） */
async function onSave() {
  touch();
  try {
    await flushSave();
    toast('素材设置已保存', 'ok');
    closeDialog();
  } catch (err) {
    toast('保存失败：' + (err && err.message ? err.message : err), 'err');
  }
}

/* 「重命名」= 打开设置并把名称框聚焦选中：做成一件事，用户不用自己找输入框 */
watch(
  () => layerUi.rename,
  async () => {
    if (!dlgOpen.value) return;
    await nextTick();
    const el = nameEl.value;
    if (!el) return;
    el.focus();
    if (typeof el.select === 'function') el.select();
  }
);

function onKey(e) {
  if (e.key === 'Escape' && dlgOpen.value) closeDialog();
}
onMounted(() => window.addEventListener('keydown', onKey));
onBeforeUnmount(() => window.removeEventListener('keydown', onKey));
</script>

<template>
  <div v-if="dlgOpen" class="mt-mask">
    <div class="mt-dlg mt-lydlg" role="dialog" :aria-label="'素材设置 · ' + (layer.name || LAYER_LABEL[layer.type])">
      <div class="mt-dlg-head">
        <div class="t">设置 · {{ LAYER_LABEL[layer.type] }}</div>
        <div class="sub">{{ layer.name || '未命名素材' }}</div>
        <span class="grow"></span>
        <button class="mt-dlg-x" type="button" title="关闭（Esc）" @click="closeDialog">×</button>
      </div>

      <div class="mt-dlg-body">
        <div class="insp-row">
          <span class="k">名称</span>
          <input ref="nameEl" v-model="layer.name" type="text" maxlength="40" @change="onChange" />
        </div>

        <!-- 文件地址：图片 / 视频 / 音频都是本机素材，路径只读（换素材去素材库重新添加） -->
        <div v-if="isFile" class="insp-row">
          <span class="k">文件地址</span>
          <input class="mono" type="text" :value="layer.src || '（还没有选素材）'" readonly :title="layer.src || ''" />
        </div>

        <template v-if="layer.type === 'text'">
          <div class="insp-row col">
            <span class="k">文字内容</span>
            <textarea v-model="layer.text" rows="3" maxlength="200" placeholder="写在画布上的字" @input="onChange"></textarea>
          </div>
          <!-- 2026-12 用户：文字素材要有字体 / 字体颜色 / 透明度 / 边框颜色 / 边框粗细
               （透明度是所有素材共用的「不透明度」，在下面统一一行） -->
          <div class="insp-row">
            <span class="k">字体</span>
            <select v-model="layer.fontFamily" @change="onChange">
              <option v-for="f in FONTS" :key="f.value" :value="f.value">{{ f.label }}</option>
            </select>
          </div>
          <div class="insp-row">
            <span class="k">字号</span>
            <input v-model.number="layer.fontSize" type="range" min="10" max="96" step="1" @input="onChange" />
            <span class="v">{{ layer.fontSize }}</span>
          </div>
          <div class="insp-row">
            <span class="k">字体颜色</span>
            <input v-model="layer.color" type="color" @input="onChange" />
            <span class="v mono">{{ layer.color }}</span>
          </div>
          <div class="insp-row">
            <span class="k">边框颜色</span>
            <input v-model="layer.strokeColor" type="color" @input="onChange" />
            <span class="v mono">{{ layer.strokeColor }}</span>
          </div>
          <div class="insp-row">
            <span class="k">边框粗细</span>
            <input v-model.number="layer.strokeWidth" type="range" min="0" max="16" step="1" @input="onChange" />
            <span class="v">{{ layer.strokeWidth ? layer.strokeWidth + ' px' : '无边框' }}</span>
          </div>
        </template>

        <!-- 图片：只有画面，没有播放 / 声音这些选项 -->
        <template v-else-if="layer.type === 'image'">
          <div class="ly-sec">画面</div>
          <div class="insp-row">
            <span class="k">铺满方式</span>
            <select v-model="layer.fit" @change="onChange">
              <option value="contain">留边完整显示</option>
              <option value="cover">裁剪铺满</option>
            </select>
          </div>
        </template>

        <!-- 音频：画布上不出声，所以只说明它是什么，不摆假的播放开关 -->
        <template v-else-if="layer.type === 'audio'">
          <div class="ly-sec">播放设置</div>
          <div class="insp-note">画布上只标出这段音频的位置（不发声音）；要试听去素材库，要上播出声就让它进播报队列。</div>
        </template>

        <!-- 摄像头 / 幻灯片 / 数字人 / 视频 / 投屏：完整设置都在各自的弹窗里，这条只管名称和摆放 -->
        <div v-else class="insp-note">
          <template v-if="layer.type === 'camera'">
            摄像头的完整设置（设备、分辨率、帧率、画质、滤镜、绿幕抠图、镜头方向与变焦）
            在素材行「⋯ › 设置」里打开；这个弹窗只管名称和摆放。
          </template>
          <template v-else-if="layer.type === 'slideshow'">
            幻灯片的图片列表、轮播时间、转场特效与循环方式在素材行「⋯ › 设置」里打开
            （就是「添加素材 → 图像幻灯片」那张弹窗）；这个弹窗只管名称和摆放。
          </template>
          <template v-else-if="layer.type === 'avatar'">
            数字人的完整设置（通道、播报开关、滤镜与画质、人物周边模糊、绿幕抠图）在素材行「⋯ › 设置」里打开
            （就是「数字人设置」那张弹窗）；这个弹窗只管名称和摆放。
          </template>
          <template v-else-if="layer.type === 'video'">
            视频的完整设置（播放 / 音频 / 画面 / 滤镜与画质 / 绿幕抠图）在素材行「⋯ › 设置」里打开
            （就是「视频设置」那张弹窗）；这个弹窗只管名称和摆放。
          </template>
          <template v-else>
            投屏画面由浏览器授权提供，不写进配置；刷新页面会重新申请一次。换窗口请重新添加一个投屏素材。
          </template>
        </div>

        <div class="insp-row">
          <span class="k">不透明度</span>
          <input v-model.number="layer.opacity" type="range" min="0.1" max="1" step="0.05" @input="onChange" />
          <span class="v">{{ Math.round(layer.opacity * 100) }}%</span>
        </div>

        <div class="insp-row">
          <span class="k">位置</span>
          <span class="v mono">{{ Math.round(layer.x) }}%, {{ Math.round(layer.y) }}% · {{ Math.round(layer.w) }}×{{ Math.round(layer.h) }}</span>
        </div>

        <div class="insp-row">
          <span class="k">层级</span>
          <span class="insp-btns">
            <button class="mini" type="button" title="往上一层" @click="onRaise(1)">上移</button>
            <button class="mini" type="button" title="往下一层" @click="onRaise(-1)">下移</button>
            <button class="mini" type="button" title="放到最上层" @click="onRaise('top')">置顶</button>
            <button class="mini" type="button" title="放到最下层" @click="onRaise('bottom')">置底</button>
          </span>
        </div>

      </div>

      <div class="mt-dlg-foot">
        <button class="btn danger" type="button" title="从画布移除这个素材（素材文件本身不删）" @click="onRemove">移除素材</button>
        <span class="grow"></span>
        <button class="btn" type="button" @click="closeDialog">关闭</button>
        <button class="btn primary" type="button" title="立刻保存这次修改（不点也会自动保存）" @click="onSave">保存</button>
      </div>
    </div>
  </div>
</template>
