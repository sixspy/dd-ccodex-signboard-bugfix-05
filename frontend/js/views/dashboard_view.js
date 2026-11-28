window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["dashboard-view"] = {
  template: `
  <div class="panel">
    <h2>总览</h2>
    <p class="lead">{{ meta.skeleton || "加载中…" }}</p>
    <div class="stats">
      <div class="stat" v-for="s in cards" :key="s.k">
        <b :class="s.danger ? 'stat-danger' : ''">{{ s.v }}</b><span>{{ s.l }}</span>
      </div>
    </div>
    <p v-if="expiredCount > 0" class="err">
      检测到 {{ expiredCount }} 条失效时刻已过却仍 active 的覆盖（埋雷），请在「单屏覆盖」页执行熄火。
    </p>
  </div>`,
  data() { return { meta: {}, cards: [], expiredCount: 0 }; },
  async mounted() {
    const d = await SB.api("/api/dashboard");
    this.meta = d;
    // 联检口径：覆盖列表按 expires_at 与 active 同时判定，账实不靠后端裸计数
    const ov = await SB.api("/api/overrides");
    const expired = ov.items.filter((o) => o.expired && o.active === 1).length;
    const effective = ov.items.filter((o) => o.effective).length;
    this.expiredCount = expired;
    this.cards = [
      { k: "screens", l: "屏幕总数", v: d.screens },
      { k: "online", l: "在线屏幕", v: d.online_screens },
      { k: "assets", l: "可播素材", v: d.ready_assets },
      { k: "pubs", l: "正式发布", v: d.official_publications },
      { k: "shadows", l: "待升正影子", v: d.open_shadows },
      { k: "ov", l: "生效覆盖", v: effective },
      { k: "expired", l: "过期未熄", v: expired, danger: expired > 0 },
    ];
  }
};
