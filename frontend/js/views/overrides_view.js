window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["overrides-view"] = {
  template: `
  <div class="panel">
    <h2>单屏覆盖</h2>
    <p class="lead">临时强制清单 / 空屏 / 单素材，求值优先于正式发布；失效时刻已过即熄火，不再参与求值。</p>
    <div class="row-form">
      <input v-model.number="form.screen_id" type="number" placeholder="屏幕ID" />
      <select v-model="form.effect">
        <option value="force_blank">强制空屏</option>
        <option value="force_playlist">强制清单</option>
        <option value="force_asset">强制单素材</option>
      </select>
      <input v-model.number="form.playlist_id" type="number" placeholder="清单ID(可选)" />
      <input v-model.number="form.asset_id" type="number" placeholder="素材ID(可选)" />
      <input v-model="expireLocal" type="datetime-local" title="失效时刻（留空=长期）" />
      <button class="primary" @click="create">正式覆盖</button>
      <button @click="sweepAll">全屏扫熄过期</button>
    </div>
    <p class="err" v-if="error">{{ error }}</p>
    <p class="ok" v-if="notice">{{ notice }}</p>
    <table>
      <thead><tr><th>ID</th><th>屏幕</th><th>效果</th><th>active</th><th>失效时刻</th><th>联检状态</th><th>备注</th></tr></thead>
      <tbody>
        <tr v-for="o in items" :key="o.id">
          <td>{{ o.id }}</td><td>{{ o.screen_code }}</td><td>{{ o.effect }}</td>
          <td>{{ o.active ? "是" : "否" }}</td>
          <td>{{ fmtExpire(o.expires_at) }}</td>
          <td>
            <span class="badge" :class="badgeClass(o)">{{ stateLabel(o) }}</span>
            <button v-if="o.expired && o.active===1" @click="sweepOne(o.screen_id)">熄火</button>
          </td>
          <td>{{ o.note || "—" }}</td>
        </tr>
      </tbody>
    </table>
  </div>`,
  data() {
    return {
      items: [],
      error: "",
      notice: "",
      expireLocal: "",
      form: { screen_id: 1, effect: "force_blank", playlist_id: null, asset_id: null, note: "" },
    };
  },
  async mounted() { await this.reload(); },
  methods: {
    async reload() {
      this.items = (await SB.api("/api/overrides")).items;
    },
    fmtExpire(ts) {
      if (!ts) return "长期";
      return new Date(ts * 1000).toLocaleString();
    },
    stateLabel(o) {
      if (o.active !== 1) return "已熄火";
      if (o.expired) return "过期未熄";
      return "生效中";
    },
    badgeClass(o) {
      if (o.active !== 1) return "warn";
      return o.expired ? "bad" : "";
    },
    async create() {
      this.error = ""; this.notice = "";
      const body = { ...this.form };
      if (body.effect === "force_blank") { body.playlist_id = null; body.asset_id = null; }
      if (this.expireLocal) {
        const ts = new Date(this.expireLocal).getTime() / 1000;
        if (!Number.isNaN(ts)) body.expires_at = ts;
      }
      try {
        await SB.api("/api/overrides/official", { method: "POST", body: JSON.stringify(body) });
        this.notice = "正式覆盖已落库";
        await this.reload();
      } catch (e) { this.error = e.message; }
    },
    async sweepOne(screenId) {
      this.error = ""; this.notice = "";
      try {
        const r = await SB.api("/api/overrides/expire_sweep", {
          method: "POST", body: JSON.stringify({ screen_id: screenId }),
        });
        this.notice = r.winner
          ? `胜方熄火 ${r.deactivated.length} 条`
          : "败方：已有熄火在执行，本次只痕零改";
        await this.reload();
      } catch (e) { this.error = e.message; }
    },
    async sweepAll() {
      this.error = ""; this.notice = "";
      try {
        const r = await SB.api("/api/overrides/expire_sweep", { method: "POST", body: JSON.stringify({}) });
        this.notice = `全屏扫熄完成，正式熄火 ${r.deactivated.length} 条，败方只痕 ${r.loser_traces.length} 条`;
        await this.reload();
      } catch (e) { this.error = e.message; }
    },
  }
};
