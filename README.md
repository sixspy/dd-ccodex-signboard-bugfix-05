# 楼宇数字标牌编排（signboard）

**所属领域：应用开发 · 子方向：全栈开发**

全栈产品：素材入库 → 屏幕台账 → 播放清单 → 时段窗 → 发布上屏 → 紧急撤屏 → 单屏覆盖 → 变更历史 → 在线求值。

## 骨架一句话

楼宇屏幕按清单与时段窗编排内容，发布须版本落库才能上屏，紧急撤屏与变更历史同源。

## H3 切口候选（写路径互斥 · 须择一）

1. **发布上屏**：同事务写入正式播放配置并升版本锁旧版，或只写影子发布草案、升正时原子落正式区（正式区升正前零改）。
2. **紧急撤屏**：同事务立即写正式空屏并记变更，或影子撤屏草案确认后原子撤屏。
3. **单屏覆盖**：同事务写正式覆盖条目，或影子覆盖草案升正。

正确性口径只能走甲乙中的一种且两边不得混用。

## 一键起环境

```bash
docker compose up -d --build
```

浏览器：http://localhost:11730

- `admin` / `admin123`（管理员）
- `writer` / `writer123`（编排员）
- `viewer` / `viewer123`（只读）

## 本地开发

```powershell
cd projects/18-signboard
$env:PYTHONPATH="backend"
python -m uvicorn app:app --app-dir backend --reload --port 8030
python -m pytest
python scripts/count_loc.py
```

## 空桩

- 远程推屏桥（`remote_push`）
- 媒资中台桥接（`media_bridge`）

接口固定返回 501，题面可点名。

## 封修记录 · signboard-bugfix-05（覆盖失效时刻已过仍保持活跃）

埋雷：单屏覆盖 `expires_at` 已过期但 `active` 仍为 1，求值与覆盖列表都不按失效时刻熄火，过期覆盖继续吐出强制清单（假绿）。

正确性口径（择一，走甲，不混用乙）：

- **甲路径**：过期覆盖在**同一事务**内 `active=0`，并同事务写 `change_history(action=expire_off)` 与 `audit_log(action=override.expire_sweep)`，跨表账实同生共死；不存在「先影子草案、后改 active」的乙路径。
- 求值服务对过期覆盖**正式拒认**：触发同事务熄火后回落正式发布；抢锁失败则按败方只痕（`override.expire_loser`），正式区零改。

并发口径「覆盖过期熄火互斥」（与甲乙拆开）：

- 扫熄连接 `isolation_level=None` + `busy_timeout=0` + 显式 `BEGIN IMMEDIATE`，抢不到写锁立即判负，杜绝默认 5 秒忙等静默排队导致的双胜；
- 占锁用裸 `INSERT` 靠 `write_locks.lock_key` 唯一约束裁决（`ON CONFLICT DO NOTHING` 在该并发下两路均报 rowcount=1，不可用）；
- **胜方落库**（同事务熄火+留痕+让锁），**败方只痕**，正式 `overrides`/`change_history` 零改；条件 `UPDATE ... WHERE active=1 AND expires_at<=?` 保证串行幂等。
- 压测命令：`python tests/bug_expire_lock_duel.py`（duel_ovr_expire_pack，5 轮双路并发，逐轮验收恰一胜一败）。

联检与页面：`expires_at` 与 `active` 必须联检；覆盖列表返回 `expired/effective`，屏幕页返回 `override_expired/override_effective`，总览页单列「过期未熄」埋雷数，变更历史页支持按实体过滤查看 `expire_off`。登录体系未改动。
