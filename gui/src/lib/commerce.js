/* 本场商品状态（只读）。
 *
 * 写入口只有一处：开播准备页（views/LiveSetupView.vue）。实时话术页与回复设置页
 * 只在这里读「本场到底启用了没有、在卖几件、正在讲哪件」，用来显示标题旁那枚徽章——
 * 主播在别的页也能一眼看出「AI 现在会不会说价格」。
 *
 * 状态放模块级单例（仓库约束：不引 Pinia），每次切到目标页签用 onActivated 刷一次。
 */
import { computed, reactive } from 'vue';
import { api } from './http';
import { state } from './store';

const view = reactive({ products: [], current: 0, loaded: false, loading: false, error: '' });

const commerceEnabled = computed(() => !!(state.cfg && state.cfg.commerce && state.cfg.commerce.enabled));

/* 在卖的商品：active !== false（后端 _product_dict 已把 0/1 转成 bool） */
const sellingProducts = computed(() => (view.products || []).filter((p) => p.active !== false));

const sellingCount = computed(() => sellingProducts.value.length);

/* 「正在讲」：优先 is_current，没标就用第一件在卖的（后端 context_block 也是这个兜底） */
const currentProduct = computed(() => {
  const list = sellingProducts.value;
  if (!list.length) return null;
  return list.find((p) => p.is_current) || list[0];
});

function priceOf(p) {
  const n = Number(p && p.price);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

/* 一行「链路 + 名称 + 价」的短标签，给徽章标题用 */
function linkLabel(p) {
  if (!p) return '';
  const link = Number(p.link_no) ? Number(p.link_no) + ' 号链接 ' : '';
  const price = priceOf(p) ? ' ' + priceOf(p) + ' 元' : '';
  return link + (p.name || '未命名商品') + price;
}

/* 徽章三件套：text / tone / title。tone 用公共 .badge 类（ok / warn / mute） */
export const commerceBadge = computed(() => {
  if (!commerceEnabled.value) {
    return {
      text: '商品未启用',
      tone: 'mute',
      title: '本场商品未启用：AI 回复与实时话术都不会出现价格 / 库存。点一下去「开播准备」启用本场商品。',
    };
  }
  if (view.error && !view.loaded) {
    return { text: '商品状态未知', tone: 'warn', title: '读不到商品列表（' + view.error + '），点一下去「开播准备」看看。' };
  }
  if (!sellingCount.value) {
    return {
      text: '商品已启用 · 没有在卖的',
      tone: 'warn',
      title: '本场商品已启用，但一件在卖的都没有：回复与话术里不会出现商品信息。点一下去「开播准备」加商品。',
    };
  }
  const cur = currentProduct.value;
  return {
    text: '商品已启用 · ' + sellingCount.value + ' 件在卖',
    tone: 'ok',
    title: '正在讲：' + linkLabel(cur) + '。点一下去「开播准备」看全部商品或换正在讲的。',
  };
});

/* 拉一次商品列表；loaded 之后默认不重复拉（onActivated 里传 force 才刷） */
export async function refreshCommerce(force = false) {
  if (view.loading) return;
  if (view.loaded && !force) return;
  view.loading = true;
  try {
    const res = await api('GET', '/products');
    view.products = Array.isArray(res && res.products) ? res.products : [];
    view.current = Number((res && res.current) || 0);
    view.loaded = true;
    view.error = '';
  } catch (err) {
    view.error = (err && err.message) || String(err);
  } finally {
    view.loading = false;
  }
}
