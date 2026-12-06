# 架构与核心设计 · Trail Hiking Rank Engine (`trail_hiking_rank`)

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `route_signal_extractor` | 里程、累计爬升、最高海拔与地貌标签解析，计算体力指数并执行空候选集安全保护 | `src/trail_hiking_rank/route_signal_extractor/contracts.py` `src/trail_hiking_rank/route_signal_extractor/route_parser.py` `src/trail_hiking_rank/route_signal_extractor/service.py` | `tests/test_route_signal_extractor.py` |
| `trail_effort_ranker` | 完走率与体力匹配双路精排、IPS 曝光纠偏、max-shift Softmax 温度校准与非户外 OOD 拒识 | `src/trail_hiking_rank/trail_effort_ranker/contracts.py` `src/trail_hiking_rank/trail_effort_ranker/effort_ranker.py` `src/trail_hiking_rank/trail_effort_ranker/service.py` | `tests/test_trail_effort_ranker.py` |
| `terrain_quota_matrix` | 峡谷/高山草甸/林道/丹霞/海岸线五类地貌最大余额法配额守恒与 `config_hash` 缓存失效 | `src/trail_hiking_rank/terrain_quota_matrix/contracts.py` `src/trail_hiking_rank/terrain_quota_matrix/terrain_quota.py` `src/trail_hiking_rank/terrain_quota_matrix/service.py` | `tests/test_terrain_quota_matrix.py` |
| `storm_closure_decay` | 暴雨/泥石流封山预警显式多规则优先级裁决、指数时效衰减与策略哈希联动失效 | `src/trail_hiking_rank/storm_closure_decay/contracts.py` `src/trail_hiking_rank/storm_closure_decay/closure_decay.py` `src/trail_hiking_rank/storm_closure_decay/service.py` | `tests/test_storm_closure_decay.py` |
| `elevation_band_packer` | 结合海拔爬升档位分布与连续地貌防聚集打散约束的终排序列组装 | `src/trail_hiking_rank/elevation_band_packer/contracts.py` `src/trail_hiking_rank/elevation_band_packer/band_reranker.py` `src/trail_hiking_rank/elevation_band_packer/service.py` | `tests/test_elevation_band_packer.py` |
| `trail_rank_config_db` | SQLite WAL `BEGIN IMMEDIATE` 乐观锁策略更新与 `config_hash` 广播中枢 | `src/trail_hiking_rank/trail_rank_config_db/contracts.py` `src/trail_hiking_rank/trail_rank_config_db/config_wal_db.py` `src/trail_hiking_rank/trail_rank_config_db/service.py` | `tests/test_trail_rank_config_db.py` |
| `hike_decision_log` | 精排序列、封山剔除与配额守恒凭证落盘及 `tempfile + os.replace` 原子 JSON 导出 | `src/trail_hiking_rank/hike_decision_log/contracts.py` `src/trail_hiking_rank/hike_decision_log/decision_journal.py` `src/trail_hiking_rank/hike_decision_log/service.py` | `tests/test_hike_decision_log.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | `storm_closure_decay`：多条封山与降雨预警并发命中同一线路时，按显式优先级表确定性裁决，消除输入顺序敏感性 | `src/trail_hiking_rank/storm_closure_decay/closure_decay.py:114` | `tests/test_storm_closure_decay.py::TestStormClosureDecay::test_higher_priority_rule_wins_regardless_of_alert_order` |
| INV-02 | `terrain_quota_matrix`：五类地貌配额采用最大余额法并配合供给上限重分配，确保槽位守恒且不丢失名额 | `src/trail_hiking_rank/terrain_quota_matrix/terrain_quota.py:32` | `tests/test_terrain_quota_matrix.py::TestTerrainQuotaMatrix::test_hamilton_quota_conservation_across_prime_targets` |
| INV-03 | `trail_rank_config_db`：在 SQLite WAL `BEGIN IMMEDIATE` 事务内校验 `expected_revision`，拦截过期并发写入 | `src/trail_hiking_rank/trail_rank_config_db/config_wal_db.py:126` | `tests/test_trail_rank_config_db.py::TestTrailRankConfigDb::test_optimistic_lock_rejects_stale_revision` |
| INV-04 | `trail_effort_ranker`：对 logits 先做 `max-shift` 再执行温度校准 Softmax 并设温度下限，避免指数溢出与除零 | `src/trail_hiking_rank/trail_effort_ranker/effort_ranker.py:127` | `tests/test_trail_effort_ranker.py::TestTrailEffortRanker::test_max_shift_softmax_extreme_logits_no_overflow` |
| INV-05 | `route_signal_extractor`：空候选池、全损坏记录或 `requested_k <= 0` 时返回结构化 `EMPTY_CANDIDATES` 诊断状态 | `src/trail_hiking_rank/route_signal_extractor/route_parser.py:143` | `tests/test_route_signal_extractor.py::TestRouteSignalExtractor::test_empty_and_zero_k_candidate_guard` |
| INV-06 | `trail_effort_ranker`：识别城区商圈、室内消费与无效噪声查询并执行 OOD 拒识，不强行输出户外线路 | `src/trail_hiking_rank/trail_effort_ranker/effort_ranker.py:85` | `tests/test_trail_effort_ranker.py::TestTrailEffortRanker::test_ood_non_outdoor_query_rejected` |
| INV-07 | `trail_effort_ranker`：IPS 曝光位置纠偏采用下界夹断与权重上限截断，修正后位曝光偏差并抑制极端方差 | `src/trail_hiking_rank/trail_effort_ranker/effort_ranker.py:113` | `tests/test_trail_effort_ranker.py::TestTrailEffortRanker::test_ips_weight_clipped_and_zero_safe` |
| INV-08 | `trail_rank_config_db`：策略发布、回滚或熔断后向 M3、M4、M7 广播最新 `config_hash` 并同步清理陈旧缓存 | `src/trail_hiking_rank/trail_rank_config_db/service.py:132` | `tests/test_end_to_end.py::TestEndToEnd::test_end_to_end_version_propagation_across_three_modules` |
| INV-09 | `route_signal_extractor`：新手查询在精排前剔除最高海拔 ≥4000m 的高海拔重装线，非新手查询原样透传，筛除过程结构化留痕 | `src/trail_hiking_rank/route_signal_extractor/route_parser.py`（`filter_beginner_heavy_candidates`） | `tests/test_beginner_terrain_adaptive.py::TestBeginnerSafetyPreFilter` |
| INV-10 | `terrain_quota_matrix`：地貌权重随点名意图与安全供给重算，供给充足才给点名地貌加权并封顶；自适应后仍走最大余额法，槽位守恒且不超供给上限 | `src/trail_hiking_rank/terrain_quota_matrix/terrain_quota.py`（`recompute_adaptive_terrain_weights`） | `tests/test_beginner_terrain_adaptive.py::TestAdaptiveTerrainWeights` |
| INV-11 | `storm_closure_decay`：封山硬剔除线路不再参与开放线路概率归一化，幸存线路 `open_probability` 之和恒为 1 | `src/trail_hiking_rank/storm_closure_decay/closure_decay.py`（`renormalize_open_probabilities`） | `tests/test_beginner_terrain_adaptive.py::TestOpenProbabilityRenormalization` |
