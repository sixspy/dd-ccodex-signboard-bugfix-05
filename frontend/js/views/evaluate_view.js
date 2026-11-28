window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["evaluate-view"] = {
  template: `
  <div class="panel">
    <h2>在线求值</h2>
    <p class="lead">给定屏幕与时刻，计算应播内容（覆盖优先）；过期覆盖一律拒认并回落正式发布。</p>
    <div class="row-form">
      <input v-model.number="screen_id" type="number" placeholder="屏幕ID" />
      <input v-model="now_hm" placeholder="HH:MM" />
      <input v-model="weekday" placeholder="星期1-7" />
      <button class="primary" @click="run">求值</button>
    </div>
    <p class="err" v-if="error">{{ error }}</p>
    <div v-if="last.expiry && (last.expiry.swept.length || last.expiry.rejected.length)" class="expiry-note">
      <span class="badge bad">过期拒认</span>
      <template v-if="last.expiry.swept.length">
        同事务熄火覆盖 #{{ last.expiry.swept.join(", #") }}（胜方落库）；
      </template>
      <template v-if="last.expiry.rejected.length">
        覆盖 #{{ last.expiry.rejected.join(", #") }} 熄火争用败方，只痕零改，本次拒认；
      </template>
      已回落至正式发布路径。
    </div>
    <pre style="white-space:pre-wrap;background:#0d1828;padding:12px;border-radius:10px;">{{ resultText }}</pre>
  </div>`,
  data() {
    return {
      screen_id: 1,
      now_hm: "10:30",
      weekday: "1",
      resultText: "",
      last: { expiry: { swept: [], rejected: [] } },
      error: "",
    };
  },
  methods: {
    async run() {
      this.error = "";
      try {
        const r = await SB.api("/api/evaluate/screen", {
          method: "POST",
          body: JSON.stringify({ screen_id: this.screen_id, now_hm: this.now_hm, weekday: this.weekday })
        });
        this.last = r;
        this.resultText = JSON.stringify(r, null, 2);
      } catch (e) { this.error = e.message; }
    }
  }
};
