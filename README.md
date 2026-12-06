> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# Trail Hiking Rank Engine (`trail_hiking_rank`)

Python 3.11 标准库实现的户外徒步登山线路精排与地貌打散封山时效重排系统。面向户外徒步探索榜场景，结合完走率与体力匹配度双路打分、IPS 曝光纠偏、温度校准 Softmax、最大余额法地貌配额守恒、暴雨/泥石流封山优先级裁决与时效衰减、海拔爬升档位连续打散约束，以及基于 SQLite WAL 乐观锁的配置发布与决策审计落盘。

## 快速开始

### 1. 运行单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. CLI 演示与降级演练

```bash
PYTHONPATH=src python3 -m trail_hiking_rank.cli demo
PYTHONPATH=src python3 -m trail_hiking_rank.cli degraded
PYTHONPATH=src python3 -m trail_hiking_rank.cli rerank-trails --query "川西高山草甸中级环线" --fitness-level intermediate --top-k 6
PYTHONPATH=src python3 -m trail_hiking_rank.cli publish-closure --region "west_sichuan" --severity "P1_MUDSLIDE_EVACUATION" --trail-id "TRL-104" --expected-revision 1
```

### 3. 启动 HTTP 服务

```bash
TRAIL_DB_PATH=./var/trail_rank.db PYTHONPATH=src python3 -m trail_hiking_rank.server --host 127.0.0.1 --port 18711
```

Docker Compose 启动（宿主机端口 `18711` 映射容器 `8000`）：

```bash
docker compose up --build
```

## HTTP API 端点

- `GET /healthz`: 服务健康状态、SQLite WAL 状态与当前 `config_hash`
- `GET /routes`: 查看已注册端到端线路候选池与地貌分布
- `POST /api/v1/trail/rerank`: 执行精排、封山剔除、地貌配额守恒与海拔打散重排
- `POST /api/v1/trail/closure/publish`: 以乐观锁版本发布最新封山预警或地貌配额策略
- `POST /api/v1/trail/closure/rollback`: 回滚至指定历史策略版本并广播新 `config_hash`
- `GET /api/v1/trail/decisions/recent`: 读取近期落盘的精排决策与封山剔除审计凭证

## 模块架构

- `route_signal_extractor`: 里程、累计爬升、海拔与地貌标签解析及空候选保护
- `trail_effort_ranker`: 完走率与体力匹配双路精排、IPS 纠偏、max-shift Softmax 与 OOD 拒识
- `terrain_quota_matrix`: 五类地貌（峡谷/高山草甸/林道/丹霞/海岸线）最大余额法配额守恒
- `storm_closure_decay`: 暴雨与泥石流封山预警多规则优先级裁决与时效衰减剔除
- `elevation_band_packer`: 海拔爬升档位分布与连续地貌打散重排打包
- `trail_rank_config_db`: SQLite WAL `BEGIN IMMEDIATE` 乐观锁策略表与版本哈希广播
- `hike_decision_log`: 精排序列、封山剔除及配额凭证落盘与原子 JSON 快照导出
