# aura-temporal-bench

轻量、可复现的 Aura v0.3.16 时间维度验证与对抗基准仓（针对 `cybrid-systems/aura` `#6201`–`#6210`）。

专门检验 `std/evo-lifecycle`、`engine:metrics "lifecycle:bindings"`、`engine:metrics "lifecycle:cone"`、`mutate:rebind :budget` 与 `evo-life:export-trajectories` 在真实分布漂移和对抗场景下是否真正成立。

## 快速运行

```bash
python3 run_all.py --aura /path/to/aura --edsl-patch /path/to/edsl-patch
```

运行完成后会在 `results/latest.json` 输出完整结构化指标。

## 4 块验证内容

1. **分布漂移下的适应与遗忘（`bench/01_drift_forgetting.aura` + `bench/01b_jit_workspace_hits.aura`）**
   - A → B → C → A 阶段切换下的惊奇度门控、`propose!` 适应准确率与耗时。
   - `lifecycle:bindings` 实时命中观测（默认 JIT vs `--no-jit`）、`sweep!` 回收（含无 `last-good` 与连续两次 `propose!` 对抗场景）、旧热函数新快权重 0 命中衰减。
   - 20 轮连续漂移后的 AST 源码长度与 `lifecycle:bindings` 表大小有界性。
2. **巩固与防灾难性遗忘（`bench/02_consolidation_retention.aura`）**
   - 真实工作流（经历稳定期 `low-surprise` 后调用 `consolidate!`）vs 洁净路径晋升 `stable`。
   - 切回旧场景 A 时，巩固慢层 vs 从头学习的恢复步数、`rebind` 次数、耗时与准确率对比。
   - `contract:protect` 对 `evo-life:propose!` 与裸 `mutate:rebind` 的拦截验证。
3. **Cone 半径与改动预算硬门禁（`bench/03_cone_budget_gate.aura`）**
   - 多跳直接/传递调用链（`size = 8, radius = 2, dependents = 7`）与高阶函数一等值引用（`(apply1 ho_target x)`）的 `lifecycle:cone` 查询。
   - 裸 `mutate:rebind :budget N` 与 `evo-life:propose!` 超预算结构化拒绝、世界线 `ROLLBACK` 记录与核心层无损验证（含默认模式与 `AURA_ARENA_MOVING_COMPACT=1`）。
4. **三组对照、关闭态开销与 `edsl-patch` 导出兼容（`bench/04_three_way.aura` + `bench/04_overhead_probe.aura`）**
   - 同一 A → B → C → A 工作负载下对比「静态基线 / 无遗忘演化 / v0.3.16 完整生命周期」。
   - `AURA_LIFECYCLE=0` vs `1` 在默认 JIT 与 `--no-jit` 下 1,000,000 次调用 × 5 轮的中位数耗时与开销。
   - `evo-life:export-trajectories` 导出结果直接喂给 `cybrid-systems/edsl-patch` 的 `edsl_patch.load_sample` 与 `ingest.from_strand_trace` 校验。

## 实测基线（`aura nightly 48a47bd33`，2026-12-26）

### 三组对照（A → B → C → A，每阶段 100 次查询，共 400 次）

| 对照组 | A1 | B | C | A2 | 总准确率 | 变更次数 | 终态代码长度 (chars) | 回切 A 耗时 (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 静态基线（无演化） | 100/100 | 1/100 | 1/100 | 100/100 | 50.5% | 0 | 187 | 0 |
| 无遗忘演化（无回收/巩固） | 100/100 | 100/100 | 100/100 | 100/100 | 100.0% | 18 | 824 | 1 |
| v0.3.16 完整生命周期 | 100/100 | 100/100 | 100/100 | 100/100 | 100.0% | 2 | 230 | 14（含 `sweep!`） |

### `AURA_LIFECYCLE=0` vs `1` 开销（1,000,000 次叶调用 × 5 轮中位数）

| 模式 | `AURA_LIFECYCLE=0` (ms) | `AURA_LIFECYCLE=1` (ms) | 开启相对关闭开销 |
|---|---:|---:|---:|
| 默认 JIT | 3270.78 | 3305.95 | +1.08% |
| 解释器（`--no-jit`） | 2841.32 | 2697.73 | -5.05%（噪声内） |

## 挖出的 Aura v0.3.16 问题（已提 Issue）

| # | Issue | 实测现象与根因摘要 |
|---:|---|---|
| 1 | [aura#6261](https://github.com/cybrid-systems/aura/issues/6261) | 稳定期 `low-surprise`（以及预算/契约预检）拒写误调用 `elo-bump-rollback` 递增 `rollbacks`，永久阻断 `evo-life:consolidate!`（要求 `rollbacks == 0`）。 |
| 2 | [aura#6262](https://github.com/cybrid-systems/aura/issues/6262) | 未手传 `last-good` 时 `sweep!` 删除注册条目却不恢复 AST（`500` 未回滚为 `6`）；连续两次 `propose!` 覆盖 `last-good`，导致 `sweep!` 只回滚到中间特化（`105`）而非基线（`6`）。 |
| 3 | [aura#6263](https://github.com/cybrid-systems/aura/issues/6263) | `half-life`/`ttl` 衰减按累计历史 `hits` 而非 `hits-since-bind` 计算，旧热函数的新快权重在 0 命中且过 5 个半衰期、2× TTL 后得分仍为 `0.428 > 0.25`，逃逸 `sweep!`。 |
| 4 | [aura#6264](https://github.com/cybrid-systems/aura/issues/6264) | `export-trajectories` 输出 JSON 数组而非 JSONL、`old`/`new` 恒为空字符串、巩固产生重复 ID，`edsl-patch` 的 `load_sample`（0/2）与 `from_strand_trace`（0 条）均无法消费。 |
| 5 | [aura#6265](https://github.com/cybrid-systems/aura/issues/6265) | `lifecycle:cone` 仅查调用头 `query_callers_indexed`，漏检 `(apply1 ho_target x)` 等高阶一等值引用（`size=1, radius=0`），导致 `mutate:rebind :budget 1` 漏拦。 |
| 6 | [aura#6266](https://github.com/cybrid-systems/aura/issues/6266) | 默认 JIT 下通过 `set-code`+`eval-current` 加载的 workspace 函数调用 5,000 次仅记录 `15` 次命中（`--no-jit` 为 `5000`），`last-hit-ms` 冻结会导致活跃热函数被误回收。 |
