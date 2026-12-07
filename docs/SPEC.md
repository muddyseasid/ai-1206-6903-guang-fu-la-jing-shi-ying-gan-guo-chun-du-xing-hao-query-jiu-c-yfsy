# 系统规格与接口契约 (`SPEC`)

## 1. 模块依赖拓扑与公开门面

系统按严格有向无环图（DAG）分层组织，兄弟子包之间仅允许通过 `contracts.py` 或 `service.py` 衔接，由顶层 `workflow.py` 负责端到端编排：

- 基础设施：`wal_ledger.py`（SQLite WAL 账本、乐观锁原语、原子 JSON 落盘、异常与原因码）
- 基础解析与归一：`crucible_query_parser`、`hydroxyl_purity_norm`、`crucible_prob_cal`、`quartz_offline_eval`
- 版本敏感计算层：`quartz_syn_graph`、`bubble_tier_guard`、`crucible_trace_log`
- 版本控制与传播层：`quartz_dict_rollout` -> 向 `quartz_syn_graph`、`bubble_tier_guard`、`crucible_trace_log` 传播 `config_hash` 失效事件

## 2. 数据契约与物理精度约定

### 2.1 外径尺寸与纯度规范
- 公称直径范围：`{28, 30, 32, 34, 36}` 英寸。
- 单位换算：`outer_diameter_mm = Decimal(inch) * Decimal("25.4")`，毫米输入在 `±8.0 mm` 容差内吸附到最近标准英寸档；超出 `[28", 36"]` 或非正值返回原因码 `OUT_OF_RANGE_DIAMETER` / `INVALID_DIAMETER`。
- 多尺寸一致性：解析器保留查询中的**全部**尺寸提及（`diameter_mentions`，含原始切片偏移）。归一层将每个提及统一换算为毫米并两两比对，任意一对差值 `> 8.0 mm` 即判定冲突，返回原因码 `DIAMETER_UNIT_CONFLICT`，冲突结构同时给出两处原始尺寸文本、各自毫米值、偏差与 `[orig_start, orig_end)` 偏移；工作流决策为 `BLOCK_DIAMETER_CONFLICT`，不再静默采用首个尺寸。
- 纯度等级顺序（`purity_rank` 严格递增）：
  1. `NAT-STD` (`rank=1`, `OH <= 120.0 ppm`, `Al <= 40.0 ppm`, `Ca <= 4.0 ppm`)
  2. `NAT-HP` (`rank=2`, `OH <= 65.0 ppm`, `Al <= 25.0 ppm`, `Ca <= 2.0 ppm`)
  3. `SYN-STD` (`rank=3`, `OH <= 30.0 ppm`, `Al <= 18.0 ppm`, `Ca <= 1.2 ppm`)
  4. `SYN-LOH` (`rank=4`, `OH <= 15.0 ppm`, `Al <= 12.0 ppm`, `Ca <= 0.8 ppm`)
  5. `SYN-ULOH` (`rank=5`, `OH <= 5.0 ppm`, `Al <= 8.0 ppm`, `Ca <= 0.4 ppm`)

### 2.2 字符偏移对齐契约
- `ParsedCrucibleQuery.char_offset_map[i] = (orig_start, orig_end)` 保证对每个清洗后字符索引 `i` 可回溯至原始字符串闭开区间；任意 `SpanToken` 满足与原始切片文本对齐。

## 3. 核心数学公式与数值容限

### 3.1 Tarjan SCC 消环与长度归一化束搜索
- 强连通分量缩点：对存在环路的同义词组，按 `purity_rank` 降序、节点名称升序选取唯一代表元并剔除回边，保证改写图无环。
- 束搜索路径评分：
  $$\text{score}(p) = \frac{\sum_{e \in p} w(e)}{\max(1, |p|)^\alpha}, \quad \alpha = 0.7$$
- 约束剪枝：任意边 $(u \to v)$ 满足 `grade_rank(v) >= req_min_rank` 且不允许小外径降级替代，违反边记入 `pruned_downgrades`。

### 3.2 半开时间窗校验
- 所有生效窗统一归约为 UTC 时区感知 `datetime`，仅接受 `start_utc < end_utc` 的 `[start_utc, end_utc)` 半开区间。
- 两个区间 $[s_1, e_1)$ 与 $[s_2, e_2)$ 重叠判定条件为 $s_1 < e_2 \land s_2 < e_1$；相邻区间 $e_1 = s_2$ 不冲突。

### 3.3 平移 Softmax、Helmholtz 自由能与数值容限
- 给定原始 Logits $z \in \mathbb{R}^K$ 与校准温度 $T > 0$：
  $$m = \max_i \left(\frac{z_i}{T}\right), \quad \text{LSE}(z/T) = m + \ln \sum_{i=1}^K \exp\left(\frac{z_i}{T} - m\right)$$
  $$P_i = \exp\left(\frac{z_i}{T} - \text{LSE}(z/T)\right), \quad E(z; T) = -T \cdot \text{LSE}(z/T)$$
- 误差容限：在 `z_i ∈ [-500, +500]` 极端区间下，相对 60 位十进制 `Decimal` 参考解最大绝对误差 `atol < 1e-12`（严格优于 `1e-6`），概率和与 `1.0` 偏差 `< 1e-12`。
- OOD 拒识条件：当 $E(z; T) > \tau_{\text{ood}}$ 或查询完全缺失坩埚特征且最大 Logit 低于领域门限时，返回 `is_ood = True` 与 `OOD_NON_CRUCIBLE_QUERY`。

### 3.4 离线指标除零保护
- 若某条查询 `relevant_ids` 为空（`IDCG == 0`），不触发除零异常，记入 `empty_relevant_count`，`NDCG@K` 与 `MRR` 仅在有效相关查询上求平均；若整批无有效正例，返回 `status_code = "ALL_EMPTY_RELEVANT"`（或 `"EMPTY_EVAL_SET"`）及安全零值。

## 4. 状态迁移与原因码清单

| 原因码 | 触发模块 | 含义 |
|---|---|---|
| `OK_MATCHED` | `workflow` / `bubble_tier_guard` | 规范改写与炉台微气泡放行通过 |
| `OK_SINGLE_DIAMETER_CANDIDATE` | `workflow` | 仅尺寸且工艺未确认时，该公称直径下唯一候选，直接返回 |
| `PROCESS_UNCONFIRMED_MULTIPLE_CANDIDATES` | `workflow` | 仅尺寸且工艺未确认、同公称直径存在多个候选，要求补问工艺而非宽召回 |
| `DIAMETER_UNIT_CONFLICT` | `hydroxyl_purity_norm` / `workflow` | 英寸与毫米（或任意两处尺寸）换算差值超过容差，决策 `BLOCK_DIAMETER_CONFLICT` 并指出冲突两处 |
| `EMPTY_QUERY` | `crucible_query_parser` | 空输入或仅含不可见控制字符 |
| `OUT_OF_RANGE_DIAMETER` | `hydroxyl_purity_norm` | 外径尺寸超出 `28–36"` 物理区间 |
| `DOWNGRADE_PURITY_BLOCKED` | `quartz_syn_graph` | 束搜索剪枝拦截低纯度替代边 |
| `BLOCK_BUBBLE_EXCEEDED` | `bubble_tier_guard` | 微气泡面积比或最大泡径超炉台上限 |
| `BLOCK_SYNTHETIC_REQUIRED` | `bubble_tier_guard` | 天然砂内层尝试替代高纯合成内层 |
| `BLOCK_WINDOW_OVERLAP` | `bubble_tier_guard` | 词典半开生效窗发生重叠冲突 |
| `BLOCK_OUTSIDE_WINDOW` | `bubble_tier_guard` | 请求时间不在当前激活词典 `[start, end)` 内 |
| `OOD_NON_CRUCIBLE_QUERY` | `crucible_prob_cal` | Helmholtz 自由能触发非坩埚检索词拒识 |
| `OPTIMISTIC_LOCK_CONFLICT` | `quartz_dict_rollout` | 提交 `expected_version` 与当前账本版本不一致 |
| `STALE_CONFIG_HASH` | `quartz_syn_graph` / `bubble_tier_guard` | 缓存指纹与当前激活词典不匹配 |
| `ALL_EMPTY_RELEVANT` | `quartz_offline_eval` | 评测样本全数缺失相关标准答案 |

## 5. 查询治理与幂等语义

### 5.1 仅尺寸炉台查货
- 识别到公称直径即视为坩埚领域证据，仅尺寸查询不得进入 OOD 拒识，也不得做跨尺寸宽召回（避免混入其他物料）；候选集合按公称直径严格过滤。
- 工艺未确认（入参 `UNCONFIRMED` 且查询无 `TOPCON`/`HJT`/`PERC` 等工艺词）时由系统决定：
  - 该公称直径下仅一个候选 SKU → 决策 `RETURN_CANDIDATE`（原因码 `OK_SINGLE_DIAMETER_CANDIDATE`）；
  - 存在多个候选 → 决策 `CLARIFY_PROCESS`（原因码 `PROCESS_UNCONFIRMED_MULTIPLE_CANDIDATES`），回执给出直径范围内的候选清单并要求补问工艺。
- 尺寸与已知工艺齐全但缺少纯度俗称时仍进入检索，纯度等级默认取 `SYN-STD`；回执通过 `bubble_review_process` 与 `purity_default_note` 注明气泡分级复核实际采用的工艺。

### 5.2 重试幂等
- 幂等键覆盖原始查询、炉台、有效工艺、评估时刻、候选 SKU/Logits 以及当前激活词典版本与 `config_hash`（即“相同查询与生效条件”）。
- 命中幂等键时回放首次结论（`idempotent_replay=true`），决策、原因码、规范规格与 `trace_id` 保持不变，且**不新增** `trace_audit_chain` 回执；幂等记录持久化于 `query_idempotency` 表，引擎重启后仍然生效。
- 任一生效条件变化（如评估时刻、词典版本）产生不同幂等键，按新请求处理并落新回执。
