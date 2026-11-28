window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["history-view"] = {
  template: `
  <div class="panel">
    <h2>变更历史</h2>
    <p class="lead">发布、撤屏、覆盖与台账变更同源可追溯；覆盖到期熄火（expire_off）同事务留痕。</p>
    <div class="row-form">
      <label>实体过滤
        <select v-model="entity" @change="reload">
          <option value="all">全部</option>
          <option value="override">单屏覆盖</option>
          <option value="publish">发布上屏</option>
          <option value="panic">紧急撤屏</option>
          <option value="screen">屏幕台账</option>
        </select>
      </label>
    </div>
    <table>
      <thead><tr><th>ID</th><th>实体</th><th>动作</th><th>详情</th><th>操作者</th></tr></thead>
      <tbody>
        <tr v-for="h in items" :key="h.id">
          <td>{{ h.id }}</td><td>{{ h.entity_kind }}#{{ h.entity_id }}</td>
          <td><span class="badge" :class="h.action==='expire_off' ? 'bad' : ''">{{ h.action }}</span></td>
          <td>{{ h.detail }}</td><td>{{ h.actor }}</td>
        </tr>
      </tbody>
    </table>
  </div>`,
  data() { return { items: [], entity: "all" }; },
  async mounted() { await this.reload(); },
  methods: {
    async reload() {
      const qs = this.entity === "all" ? "" : `?entity=${encodeURIComponent(this.entity)}`;
      this.items = (await SB.api("/api/history" + qs)).items;
    },
  }
};
