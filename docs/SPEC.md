# 徒步登山线路精排与地貌打散封山时效重排 — 技术规格说明书

## 1. 系统目标与适用范围

本系统聚焦户外徒步线路探索榜的精排与重排阶段。给定徒步者的体能等级、目标里程、目标爬升以及实时气象封山公告，系统完成以下链路计算：

1. **线路物理与行为信号清洗**：规范化地貌标签（峡谷 `canyon`、高山草甸 `alpine_meadow`、林道 `forest_trail`、丹霞 `danxia`、海岸线 `coastline`），划分海拔爬升档位并计算综合体力指数。
2. **新手安全前置筛**：当 `fitness_level=beginner` 或查询文本含“新手/入门/初学/beginner”等意图词时，在精排前剔除 `max_elevation_m >= 4000` 的高海拔重装线（名称/标签含“重装”时记录 `beginner_high_altitude_heavy_pack`，否则记录 `beginner_high_altitude_safety_cutoff`），并输出结构化 `beginner_safety` 审计凭证；非新手查询原样透传。
3. **双路精排与校准**：结合 IPS 位置纠偏后的完走率与距离/爬升体力匹配度生成原始分值，通过 `max-shift` 温度校准 Softmax 输出概率分布；对非户外意图查询返回明确 OOD 拒识响应。
4. **封山预警多规则裁决与时效衰减**：按照 `P1_MUDSLIDE_EVACUATION > P2_OFFICIAL_CLOSURE > P3_RAINFALL_SURGE_CUTOFF > P4_FLASH_FLOOD_DECAY > P5_ADVISORY_CAUTION` 裁决有效公告，硬性剔除高危封闭线路，对软降权预警实施基于半衰期的指数衰减；硬剔除线路不进入开放集合，幸存线路的 Softmax 概率按 `open_probability_i = calibrated_prob_i / Σ_open` 重新归一化，封山线路不再占用开放线路的概率份额。
5. **查询意图与安全供给驱动的地貌配额守恒分配**：从查询文本识别点名地貌（中英同义词），以封山剔除与新手筛选后的开放候选计数作为安全供给；在激活策略权重基础上对“供给充足（默认 ≥ `named_supply_min=2`）”的点名地貌施加 `intent_boost_factor` 加权并以 `max_named_weight` 封顶，供给为 0/不足时保持通用权重；随后采用最大余额法分配整数槽位并检验槽位总数守恒与供给上限。
6. **海拔爬升档位与地貌防聚集打包**：在不破坏地貌配额总量前提下，最小化相邻推荐位的重复地貌与连续相同海拔档位。
7. **配置治理与审计落盘**：通过 SQLite WAL `BEGIN IMMEDIATE` 乐观锁更新封山与配额版本，广播 `config_hash` 至配额、封山与日志模块，并在每轮请求后保存决策凭证（含新手筛除清单、意图自适应权重与配额凭证、开放概率份额）。

## 2. HTTP 与 CLI 接口契约

### 2.1 HTTP 端点

- `GET /healthz`: 返回服务健康状态、SQLite `journal_mode`、当前 `policy_version`、`revision` 与 `config_hash`。
- `GET /routes`: 返回样本候选线路池与五类地貌当前供给统计。
- `POST /api/v1/trail/rerank`: 接收 `query_text`、`fitness_level`、`target_distance_km`、`target_climb_m`、`top_k` 与可选自定义线路列表，返回终排序列、封山剔除清单、配额凭证与 `decision_id`。可选 `terrain_intent`（地貌规范标签数组）用于显式覆盖查询文本意图识别。响应额外包含 `beginner_safety`（新手 4000m+ 重装线筛除凭证）、`terrain_intent`、`quota_plan.intent_terrains/base_weights/adaptive_weights/adaptive_diagnostics`，以及 `closure_evaluation.survivors[*].open_probability`（开放线路重归一化概率份额）。
- `POST /api/v1/trail/closure/publish`: 必须携带 `expected_revision`，在乐观锁冲突时返回 `409 Conflict`；成功后返回新 `revision`、`new_hash` 与已通知订阅模块列表。
- `POST /api/v1/trail/closure/rollback`: 携带 `target_revision` 与 `expected_revision` 回滚至历史策略并生成新的单调递增版本号。
- `GET /api/v1/trail/decisions/recent`: 查询最近持久化到 SQLite WAL 的决策审计记录。

### 2.2 CLI 子命令

- `demo`: 运行标准样本数据端到端推荐演示并导出原子 JSON 快照。
- `degraded`: 运行脏数据线路、乱序重叠封山告警、OOD 查询、空候选池及熔断切换演练。
- `rerank-trails`: 针对自定义查询语句执行单次精排重排。
- `publish-closure`: 在命令行下以乐观锁发布单条封山预警。

## 3. 持久化与原子性保证

- SQLite 连接统一启用 `PRAGMA journal_mode=WAL`、`PRAGMA synchronous=NORMAL`、`PRAGMA busy_timeout=5000`。
- 策略表写入全部包裹在 `BEGIN IMMEDIATE` 事务中，防止并发写入出现脏覆盖。
- 审计 JSON 快照导出采用同目录 `tempfile.mkstemp` 写入、`os.fsync` 刷盘后通过 `os.replace` 原子切换，避免半截文件残留。
