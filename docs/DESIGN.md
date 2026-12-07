# 光伏单晶拉晶石英坩埚纯度型号查询纠错与气泡词典生效系统设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐（查询纠错改写与词典版本生效控制）
- 工程定位：面向光伏单晶拉晶场景的纯标准库离线检索纠错与拦截引擎，围绕 SQLite WAL 版本账本实现词典发布、乐观锁冲突检测、下游缓存指纹传播及哈希链审计持久化。
- 目标场景：单晶拉晶工艺员输入混杂俗名、英寸/毫米外径尺寸及微气泡要求时，系统输出羟基含量规范改写图与高纯内层错代拦截单，并支持微气泡词典的安全发版与回滚。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `crucible_query_parser` | 混杂俗名、全半角、不可见字符清洗与原偏移还原 | `POST /api/query/parse` | `src/quartz_crucible_query/crucible_query_parser/service.py` | `tests/test_crucible_query_parser.py` |
| `hydroxyl_purity_norm` | 28–36 英寸外径尺寸换算与羟基/铝钙杂质上限归一 | `POST /api/spec/normalize` | `src/quartz_crucible_query/hydroxyl_purity_norm/service.py` | `tests/test_hydroxyl_purity_norm.py` |
| `quartz_syn_graph` | 同义词图 Tarjan SCC 消环与长度归一化受限束搜索 | `POST /api/query/rewrite` | `src/quartz_crucible_query/quartz_syn_graph/service.py` | `tests/test_quartz_syn_graph.py` |
| `bubble_tier_guard` | 微气泡率分级拦截与 `[start, end)` UTC 半开窗校验 | `POST /api/bubble/guard` | `src/quartz_crucible_query/bubble_tier_guard/service.py` | `tests/test_bubble_tier_guard.py` |
| `crucible_prob_cal` | 平移 Softmax 极端 Logits 稳定性与自由能 OOD 拒识 | `POST /api/prob/calibrate` | `src/quartz_crucible_query/crucible_prob_cal/service.py` | `tests/test_crucible_prob_cal.py` |
| `quartz_dict_rollout` | 微气泡词典发布/回滚、WAL 乐观锁与 `config_hash` 传播 | `POST /api/dict/publish` / `POST /api/dict/rollback` | `src/quartz_crucible_query/quartz_dict_rollout/service.py` | `tests/test_quartz_dict_rollout.py` |
| `crucible_trace_log` | 改写与错代拦截哈希链凭证台账及原子 JSON 落盘 | `GET /api/trace/verify` | `src/quartz_crucible_query/crucible_trace_log/service.py` | `tests/test_crucible_trace_log.py` |
| `quartz_offline_eval` | 改写命中率与错代拦截率评测及空相关集安全计算 | `POST /api/eval/run` | `src/quartz_crucible_query/quartz_offline_eval/service.py` | `tests/test_quartz_offline_eval.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 混杂全角、零宽字符与多字节符号 | 清洗后文本切片回原始字符串发生位置错位 | 建立逐字符原始跨度表 `[orig_start, orig_end)`，所有 Token 保留原始字节/字符切片验证 | `src/quartz_crucible_query/crucible_query_parser/service.py` | `tests/test_crucible_query_parser.py` |
| 厂商词典存在双向或环形别名 | 同义词图展开死循环或无限递归溢出 | 使用 Tarjan SCC 识别全部强连通分量并在缩点 DAG 上运行束搜索 | `src/quartz_crucible_query/quartz_syn_graph/service.py` | `tests/test_quartz_syn_graph.py` |
| 多跳同义改写偏好短路径或出现低纯度降级 | 束搜索过早抛弃多跳规范词或误选天然砂低端型号 | 按 `length ** alpha` 归一化路径得分，并在每步扩展硬过滤低纯度与小外径边 | `src/quartz_crucible_query/quartz_syn_graph/service.py` | `tests/test_quartz_syn_graph.py` |
| 炉台词典时间窗边界重合或重叠 | 边界时刻重复命中或两版词典冲突生效 | 强制解析带时区 UTC 时间戳并按 `[start, end)` 半开语义做重叠冲突拦截 | `src/quartz_crucible_query/bubble_tier_guard/service.py` | `tests/test_bubble_tier_guard.py` |
| 极端高置信或负无穷区间的匹配分值 | 直接 `exp(x)` 上溢 `inf` 或下溢全零导致 `NaN` | 在温度缩放后统一扣除最大 Logit 再求 `LogSumExp` 与归一化概率 | `src/quartz_crucible_query/crucible_prob_cal/service.py` | `tests/test_crucible_prob_cal.py` |
| 非坩埚物料查询误入分类头 | 未校准概率对无关检索词给出高置信错配推荐 | 结合 Helmholtz 自由能 `E(x) = -T * LogSumExp(z / T)` 与领域词覆盖门限执行 OOD 拒识 | `src/quartz_crucible_query/crucible_prob_cal/service.py` | `tests/test_crucible_prob_cal.py` |
| 多班次并发发布或回滚气泡词典 | 陈旧请求无条件覆盖当前激活版本，或下游继续命中旧缓存 | `BEGIN IMMEDIATE` 事务校验 `expected_version` 乐观锁，并更新 `config_hash` 广播失效下游三模块 | `src/quartz_crucible_query/quartz_dict_rollout/service.py` | `tests/test_quartz_dict_rollout.py` |
| 离线评测集中存在无相关标准答案的样本 | 计算 `NDCG`/`MRR`/`F1` 时遭遇 `0/0` 除零异常 | 显式计数空相关样本并返回结构化状态码与安全零值，分离有效分桶统计 | `src/quartz_crucible_query/quartz_offline_eval/service.py` | `tests/test_quartz_offline_eval.py` |
| 同一查询混写英寸与毫米且两处尺寸矛盾 | 静默采用首个尺寸，错误吸附到标准档后错发物料 | 解析器保留全部尺寸提及及原偏移，归一层统一换算毫米并按容差两两比对，超限返回 `DIAMETER_UNIT_CONFLICT`，回执点名冲突两处原始切片 | `src/quartz_crucible_query/hydroxyl_purity_norm/service.py`、`src/quartz_crucible_query/workflow.py` | `tests/test_query_governance.py` |
| 炉台仅报尺寸的正经查货被误判 OOD，或全量召回混入其他物料 | 非坩埚词拒识门限误伤尺寸查询；无纯度约束时召回跨尺寸 SKU | 公称直径视为领域证据豁免 OOD，候选按公称直径严格过滤；工艺未确认时唯一候选直发、多候选 `CLARIFY_PROCESS` 补问 | `src/quartz_crucible_query/workflow.py` | `tests/test_query_governance.py` |
| 相同查询重试产生重复拦截单或结论漂移 | 审计台账膨胀且同一请求结论不一致 | 以查询、炉台、工艺、时刻、候选与激活词典指纹生成确定性幂等键，命中即回放原结论与原 `trace_id`，不新增哈希链回执（持久化 `query_idempotency` 表） | `src/quartz_crucible_query/wal_ledger.py`、`src/quartz_crucible_query/workflow.py` | `tests/test_query_governance.py` |

## 4. 核心一致性与工程不变式
- **版本单调与传播一致性**：`rollout_head.current_version` 在 SQLite WAL 中严格单调递增；每次发布或回滚生成新版本号与规范 `config_hash`，并同步写入 `module_cache_epochs` 失效 `quartz_syn_graph`、`bubble_tier_guard` 与 `crucible_trace_log`。
- **物理防降级不变式**：任何同义改写路径或炉台候选匹配均不得将高纯合成内层（如 `SYN-ULOH`/`SYN-LOH`）或大公称直径（如 `36"`）向低纯度或小外径尺寸降级替代。
- **审计链完整性与原子落盘**：每条改写与拦截单均串联前序 SHA-256 摘要并通过临时文件 `fsync` + `os.replace` 原子导出，防止半写损坏或篡改。
- **幂等与确定性重放**：在相同激活词典版本与输入样本下，解析、归一、束搜索、概率校准及离线评估均不依赖随机状态，跨次运行输出完全一致。工作流在此之上对完整生效条件（查询、炉台、工艺、评估时刻、候选入参与词典指纹）计算确定性幂等键；相同条件重试只回放首次结论与原 `trace_id`，不新增审计回执，条件变更才另落新单。

## 5. 当前范围与运行边界
- 纯 Python 3.11 标准库离线自足运行，不依赖外部模型权重、Redis、PostgreSQL 或外部网络请求。
- 当前覆盖 28–36 英寸光伏单晶拉晶石英坩埚（`28/30/32/34/36"`）五档纯度体系与四档微气泡分级，暂不涵盖半导体级 40 英寸以上异形石英器皿或实时炉台 PLC 串口采集。
