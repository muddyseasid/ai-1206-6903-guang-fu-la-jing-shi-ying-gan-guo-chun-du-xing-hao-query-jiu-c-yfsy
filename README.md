> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 光伏单晶拉晶石英坩埚纯度型号查询纠错与气泡词典生效系统 (`quartz_crucible_query`)

面向光伏直拉单晶硅（CZ）拉晶车间工艺员的石英坩埚纯度型号查询解析、规范改写、微气泡分级拦截与词典版本生效后端服务（Python 3.11 纯标准库零第三方依赖实现）。

## 核心能力

- **车间俗名解析与原偏移还原**：清洗全角字符、零宽不可见字符（`BOM`/`ZWSP`/`NBSP`/`ZWJ`）与英寸/毫米混用符号，保留逐字符原始 `[start, end)` 区间映射。
- **外径尺寸与羟基纯度物理归一**：实现 `28–36` 英寸外径换算（`Decimal` 精度 `1 in = 25.4 mm` 容差吸附）以及内层合成石英羟基（`OH` ppm）与 `Al/Ca/Fe` 杂质上限物理等级校验。
- **同义词图消环与受限束搜索**：采用 Tarjan 强连通分量（SCC）检测与消解词典同义环，并在长度归一化受限束搜索中阻断低纯度或小外径尺寸降级替代。
- **微气泡分级与半开生效窗校验**：按 `[start_utc, end_utc)` 半开区间校验长晶炉批次词典生效窗与区间重叠冲突，拦截高气泡率或天然砂内层误代高纯合成内层。
- **极值概率校准与分布外拒识**：基于平移 LogSumExp / Softmax 保证 `±500` 极端 Logits 数值稳定，结合 Helmholtz 自由能阈值拒识非石英坩埚检索词。
- **SQLite WAL 乐观锁发版与下游失效传播**：支持词典版本原子发布与回滚，校验单调版本号乐观锁并向同义词图、气泡分级守卫及追溯台账传播 `config_hash` 失效事件。
- **防篡改追溯台账与原子 JSON 落盘**：记录改写图与错代拦截单的 SHA-256 哈希链凭证，支持完整性校验与原子替换导出。
- **无相关样本安全评测探针**：计算 `Hit@K`、`MRR`、`NDCG@K`、错代拦截精准率/召回率/F1 与 OOD 拒识率，显式处理空相关集除零安全返回。

## 目录结构

- `src/quartz_crucible_query/crucible_query_parser/`：查询清洗与字符偏移映射
- `src/quartz_crucible_query/hydroxyl_purity_norm/`：外径尺寸换算与羟基/杂质纯度归一
- `src/quartz_crucible_query/quartz_syn_graph/`：Tarjan SCC 消环与受限束搜索改写
- `src/quartz_crucible_query/bubble_tier_guard/`：微气泡分级与半开生效窗校验
- `src/quartz_crucible_query/crucible_prob_cal/`：温度缩放校准与自由能 OOD 拒识
- `src/quartz_crucible_query/quartz_dict_rollout/`：词典版本 WAL 乐观锁发布/回滚与传播失效
- `src/quartz_crucible_query/crucible_trace_log/`：哈希链追溯台账与原子 JSON 快照
- `src/quartz_crucible_query/quartz_offline_eval/`：离线检索改写与拦截评测探针
- `src/quartz_crucible_query/wal_ledger.py`、`workflow.py`、`api_server.py`、`cli.py`：持久化原语、编排引擎、HTTP API 与 CLI

## 快速运行

### 运行全量单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 运行 CLI 演示与退化场景

```bash
PYTHONPATH=src python3 -m quartz_crucible_query.cli demo
PYTHONPATH=src python3 -m quartz_crucible_query.cli degraded
PYTHONPATH=src python3 -m quartz_crucible_query.cli resolve --query "32\" 合成内层 免羟基" --process TOPCON_N_TYPE
PYTHONPATH=src python3 -m quartz_crucible_query.cli eval --file sample_data/eval_relevance_cases.json
```

### 启动 HTTP API 服务

```bash
PYTHONPATH=src python3 -m quartz_crucible_query.cli serve --host 0.0.0.0 --port 8000
```

或使用 Docker Compose（映射宿主机端口 `19403:8000`）：

```bash
docker compose up --build
```
