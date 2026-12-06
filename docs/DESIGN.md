# 系统设计文档 · 徒步登山线路精排与地貌打散封山时效重排（`trail_hiking_rank`）

## 1. 系统定位与架构概览

- **领域**：AI/ML - 搜索与推荐
- **核心包**：`trail_hiking_rank`
- **阶段定位**：精排重排与多样性-时效约束
- **业务对象与输出**：对象：户外徒步线路探索榜与地貌配额及暴雨封山时效衰减；结果：地形均衡且实时剔除封山线段的徒步推荐终排序列
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| `route_signal_extractor` | 里程、累计爬升、最高海拔与地貌标签解析，计算体力指数并执行空候选集安全保护 | 模块门面 `service.py` | `src/trail_hiking_rank/route_signal_extractor/contracts.py`, `src/trail_hiking_rank/route_signal_extractor/route_parser.py`, `src/trail_hiking_rank/route_signal_extractor/service.py` | `tests/test_route_signal_extractor.py` |
| `trail_effort_ranker` | 完走率与体力匹配双路精排、IPS 曝光纠偏、max-shift Softmax 温度校准与非户外 OOD 拒识 | 模块门面 `service.py` | `src/trail_hiking_rank/trail_effort_ranker/contracts.py`, `src/trail_hiking_rank/trail_effort_ranker/effort_ranker.py`, `src/trail_hiking_rank/trail_effort_ranker/service.py` | `tests/test_trail_effort_ranker.py` |
| `terrain_quota_matrix` | 峡谷/高山草甸/林道/丹霞/海岸线五类地貌最大余额法配额守恒与 `config_hash` 缓存失效 | 模块门面 `service.py` | `src/trail_hiking_rank/terrain_quota_matrix/contracts.py`, `src/trail_hiking_rank/terrain_quota_matrix/terrain_quota.py`, `src/trail_hiking_rank/terrain_quota_matrix/service.py` | `tests/test_terrain_quota_matrix.py` |
| `storm_closure_decay` | 暴雨/泥石流封山预警显式多规则优先级裁决、指数时效衰减与策略哈希联动失效 | 模块门面 `service.py` | `src/trail_hiking_rank/storm_closure_decay/contracts.py`, `src/trail_hiking_rank/storm_closure_decay/closure_decay.py`, `src/trail_hiking_rank/storm_closure_decay/service.py` | `tests/test_storm_closure_decay.py` |
| `elevation_band_packer` | 结合海拔爬升档位分布与连续地貌防聚集打散约束的终排序列组装 | 模块门面 `service.py` | `src/trail_hiking_rank/elevation_band_packer/contracts.py`, `src/trail_hiking_rank/elevation_band_packer/band_reranker.py`, `src/trail_hiking_rank/elevation_band_packer/service.py` | `tests/test_elevation_band_packer.py` |
| `trail_rank_config_db` | SQLite WAL `BEGIN IMMEDIATE` 乐观锁策略更新与 `config_hash` 广播中枢 | 模块门面 `service.py` | `src/trail_hiking_rank/trail_rank_config_db/contracts.py`, `src/trail_hiking_rank/trail_rank_config_db/config_wal_db.py`, `src/trail_hiking_rank/trail_rank_config_db/service.py` | `tests/test_trail_rank_config_db.py` |
| `hike_decision_log` | 精排序列、封山剔除与配额守恒凭证落盘及 `tempfile + os.replace` 原子 JSON 导出 | 模块门面 `service.py` | `src/trail_hiking_rank/hike_decision_log/contracts.py`, `src/trail_hiking_rank/hike_decision_log/decision_journal.py`, `src/trail_hiking_rank/hike_decision_log/service.py` | `tests/test_hike_decision_log.py` |

### 模块调用关系


```text
core/trail_wal_store.py
├── M6 (trail_rank_config_db)
├── M1 (route_signal_extractor) ──▶ M2 (trail_effort_ranker)
│ ├──▶ M3 (terrain_quota_matrix) ◀── M6.contracts
│ └──▶ M4 (storm_closure_decay) ◀── M6.contracts
└── M7 (hike_decision_log) ◀── M5 (elevation_band_packer) ◀── M3, M4
```

跨模块调用仅允许引用目标模块的 `__init__.py`、`contracts.py` 或 `service.py`，禁止跨模块导入私有算法文件。


## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 | `storm_closure_decay` | 多条封山与降雨预警并发命中同一线路时，按显式优先级表确定性裁决，消除输入顺序敏感性 | `src/trail_hiking_rank/storm_closure_decay/closure_decay.py:114` | `tests/test_storm_closure_decay.py::TestStormClosureDecay::test_higher_priority_rule_wins_regardless_of_alert_order` |
| 离散配额舍入守恒分配 | `terrain_quota_matrix` | 五类地貌配额采用最大余额法并配合供给上限重分配，确保槽位守恒且不丢失名额 | `src/trail_hiking_rank/terrain_quota_matrix/terrain_quota.py:32` | `tests/test_terrain_quota_matrix.py::TestTerrainQuotaMatrix::test_hamilton_quota_conservation_across_prime_targets` |
| 并发更新乐观锁冲突拦截 | `trail_rank_config_db` | 在 SQLite WAL `BEGIN IMMEDIATE` 事务内校验 `expected_revision`，拦截过期并发写入 | `src/trail_hiking_rank/trail_rank_config_db/config_wal_db.py:126` | `tests/test_trail_rank_config_db.py::TestTrailRankConfigDb::test_optimistic_lock_rejects_stale_revision` |
| 极端得分数值溢出稳定性 | `trail_effort_ranker` | 对 logits 先做 `max-shift` 再执行温度校准 Softmax 并设温度下限，避免指数溢出与除零 | `src/trail_hiking_rank/trail_effort_ranker/effort_ranker.py:127` | `tests/test_trail_effort_ranker.py::TestTrailEffortRanker::test_max_shift_softmax_extreme_logits_no_overflow` |
| 空集与零正样本安全评测 | `route_signal_extractor` | 空候选池、全损坏记录或 `requested_k <= 0` 时返回结构化 `EMPTY_CANDIDATES` 诊断状态 | `src/trail_hiking_rank/route_signal_extractor/route_parser.py:143` | `tests/test_route_signal_extractor.py::TestRouteSignalExtractor::test_empty_and_zero_k_candidate_guard` |
| 置信度校准与分布外拒识 | `trail_effort_ranker` | 识别城区商圈、室内消费与无效噪声查询并执行 OOD 拒识，不强行输出户外线路 | `src/trail_hiking_rank/trail_effort_ranker/effort_ranker.py:85` | `tests/test_trail_effort_ranker.py::TestTrailEffortRanker::test_ood_non_outdoor_query_rejected` |
| 多路异构分数融合与位置纠偏 | `trail_effort_ranker` | IPS 曝光位置纠偏采用下界夹断与权重上限截断，修正后位曝光偏差并抑制极端方差 | `src/trail_hiking_rank/trail_effort_ranker/effort_ranker.py:113` | `tests/test_trail_effort_ranker.py::TestTrailEffortRanker::test_ips_weight_clipped_and_zero_safe` |
| 版本与参数变更缓存自动失效 | `trail_rank_config_db` | 策略发布、回滚或熔断后向 M3、M4、M7 广播最新 `config_hash` 并同步清理陈旧缓存 | `src/trail_hiking_rank/trail_rank_config_db/service.py:132` | `tests/test_end_to_end.py::TestEndToEnd::test_end_to_end_version_propagation_across_three_modules` |

## 4. 核心不变式与一致性约束

- **版本与缓存一致性**：每次策略、词典、特征契约或权限配置发生发布或回滚，均生成确定性配置指纹并同步失效关联子系统缓存。
- **并发写原子性**：所有状态切换均在 SQLite WAL 事务内执行版本校验与原子落盘，过期提交直接拒绝并保留错误码。
- **数值与边界稳定性**：概率归一化、方差归约与空集指标计算均经过极端值保护，确保无 `NaN` / `Inf` 或除零异常。

## 5. 运行边界与非目标范围

- 本系统定位为单机离线自足的检索/推荐核心引擎（CLI + 标准库 HTTP 服务），不依赖外部消息队列、分布式向量库或第三方 Python 运行时包。
- 持久化状态默认写入本地 SQLite WAL 数据库与原子 JSON 快照文件；容器部署支持纯标准库跨架构（`arm64` / `amd64`）无网运行。
