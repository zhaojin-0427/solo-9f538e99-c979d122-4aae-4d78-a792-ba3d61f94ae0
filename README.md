# 过门石照实裁 · 裁单系统（FastAPI + SQLite + Docker Compose）

门口两边的地砖边不齐，过门石必须照实地裁。本系统把这件事做成一条可留存、可复盘、可迭代的裁单流水线：

- 录入**矩形毛料尺寸**、沿门深各测点的**左右边界坐标**和**允许缝宽范围**；
- 石料按固定基准摆放（统一坐标系），**左右各用一条直裁线**；
- 求解器保证每个测点两侧留缝都在允许范围内，并按“最窄缝”优化，给出**两刀端点、逐测点留缝、是否换料**；
- 无可行裁法时给出**量化原因**（哪一侧、最优能做到多少、超出多少）；
- 车间凭单报**实裁边线**，可附带**现场改测**；同一单重复回报**只记一次**（幂等），实裁记录与剩余石料几何入库；重报携带的补测照常入账为新测量版本；
- 原单回报后，按**最新测量**和**实裁剩下的石料（原单实裁中件）出下一单**：默认优先**修切旧料**，旧料不可行或选择 `narrowest` 策略时**换一块同规格毛料**以做出更窄的缝；
- **安装核验与安装凭证**：选有实裁记录的裁单，填写左右地砖边**沿门深每毫米最多横移多少**；按原摆放基准，用实裁边线、最新测点与裁单缝宽核验。测点之间只认横移上限（锥包络），凡是符合全部实测与该上限的边线都算在内；左右分别列**实测超限点**和**可能超限的深度区间**。门深任一端缺读数、测点互相矛盾或实裁未留下有效中件时说明原因、暂缓安装；只有两侧全深都保证合格才签发凭证，凭证带核验时的**测量版号与横移上限**；测量换版自动把凭证标成**待重核**；
- SQLite 持久化订单、测量版本与安装凭证，**重启进程后仍能读取原单并补报**；
- Docker Compose 一键启动，交互演示在 **<http://localhost:8000/docs>**（Swagger UI）。

---

## 1. 快速开始（Docker Compose，推荐）

```bash
# 在项目根目录（本 README 所在目录）
docker compose up --build -d

# 查看日志 / 健康
docker compose logs -f threshold-cutter
curl http://localhost:8000/health

# 打开交互文档演示
#   http://localhost:8000/docs
#   http://localhost:8000/redoc
#   http://localhost:8000/        （中文首页与流程说明）

# 停止 / 清空数据卷
docker compose down
docker compose down -v          # 同时删除 SQLite 数据卷
```

- 服务端口默认 `8000`，可用 `HOST_PORT=9000 docker compose up -d` 改宿主机端口。
- SQLite 位于容器内 `/app/data/cutting.db`，由命名卷 `threshold-cutting-data` 持久化，容器重启/重建数据不丢。
- 镜像基于 `python:3.11-slim`，仅安装 `fastapi / uvicorn / pydantic`；几何求解器是**纯 Python 自研两阶段单纯形**，无 scipy/numpy 运行时依赖。
- 容器内置 `HEALTHCHECK`（`/health`），Compose 也声明了同样的健康检查。

> 本仓库的开发/自测环境没有 Docker 守护进程，因此 Docker 路径在交付环境中未实跑；应用本身已用与容器相同的 uvicorn 命令在本机完整自测，详见 [`REPORT.md`](./REPORT.md) 的“实测”与“待补项”。

## 2. 本地开发与自测（不用 Docker）

需要 Python 3.11+：

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt -r requirements-dev.txt

# 运行全部单元/接口测试（46 个）
./.venv/bin/python -m pytest -q

# 启动服务（DB 默认 ./data/cutting.db，可用 DB_PATH 覆盖）
DB_PATH=data/dev.db ./.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 另开终端：端到端演示（纯标准库脚本，走完整业务链并自带断言）
API_BASE=http://127.0.0.1:8000 ./.venv/bin/python scripts/demo_flow.py

# 一条命令跑完 pytest + 起服务 + 端到端演示
bash scripts/run_selftest.sh
```

求解器可选的 scipy 交叉验证（开发期工具，非运行依赖）：

```bash
./.venv/bin/pip install scipy
./.venv/bin/python scripts/crosscheck_simplex.py   # 自研单纯形 vs HiGHS：几何 LP + 500 个随机有界 LP
```

## 3. 几何模型与求解

### 3.1 坐标系（固定基准摆放）

所有坐标单位均为毫米，共用一个由固定摆放基准建立的坐标系：

- 矩形毛料占据 `x ∈ [0, W]`（左右方向，跨门口）、`y ∈ [0, D]`（沿门深方向，基准边 `y=0`）；
- 测点 `i` 位于 `y_i`，报告该深度处左/右地砖边界 `L_i` / `R_i`（即 `left_x_mm` / `right_x_mm`）；
- 测点 `y_i` 必须落在 `[0, D]`，且 `L_i < R_i`（接口层校验，返回 422）。

### 3.2 两条直裁线的参数化

每侧只有一条直线裁切线。用它在两条门深边上的端点坐标参数化：

```
左刀: x_L(y) = pL + (qL - pL) * y / D     端点 (pL, 0)、(qL, D)
右刀: x_R(y) = pR + (qR - pR) * y / D     端点 (pR, 0)、(qR, D)
```

因为是线性插值且 `pL,qL,pR,qR ∈ [0,W]`，整条刀线都在毛料矩形内，返回的端点就是车间要画线/下刀的两个点；同时给出线方程、相对门深轴的倾角和刀长。

### 3.3 留缝约束与优化目标

测点 `i` 两侧留缝：

```
left_gap_i  = x_L(y_i) - L_i
right_gap_i = R_i - x_R(y_i)
要求: gap_min ≤ 两侧留缝 ≤ gap_max
```

系统把问题建成一个 5 变量线性规划 `[pL, qL, pR, qR, t]`：

- 每个测点 6 条线性不等式（左右各：缝上限 `≤gmax`、缝下限 `≥gmin`、`缝 ≤ t`）；
- 4 条端点位于毛料宽度内的上界；
- 2 条两刀不交叉/中件非退化约束 `pL ≤ pR - ε`、`qL ≤ qR - ε`；
- 目标 `min t`，即**最小化所有测点所有留缝的最大值（minimax 最贴合裁法）**——在允许缝宽范围内把缝做到最窄、最均匀。

求解器为 `app/simplex.py` 的两阶段单纯形（人工变量 + Bland 规则），纯 Python、确定性；已与 `scipy.optimize.linprog(HiGHS)` 在全部几何场景和 500 个随机有界 LP 上核对，最优值一致、约束违反 < 1e-12 mm。

### 3.4 无解原因

LP 不可行时，除了接口/几何预检的必要条件（开口宽度 < 2·最小缝、边界超出毛料、测点越界等），还会对每一侧做**松弛诊断**：去掉 `gmax` 上限后求该侧可达的最优最大缝 `t_best`。若 `t_best > gmax`，就给出类似：

> 左侧：一条直裁线无法把各测点留缝全部控制在允许上限 8.0mm 内；在整块毛料可做到的最优最大留缝约为 10.5mm。

修切旧料场景下还会说明“旧料只能向内修切，换同规格新毛料可解除约束”。

### 3.5 实裁回报与“剩余石料”

实裁回报同样给出左右两刀的两个端点（允许端点不在 `y=0/D`，系统按直线外推到基准深度边）。由此计算：

- `actual_lines.old_piece`：实裁两刀在 `y=0/D` 的四条边坐标，即**两刀之间中件（下一单修切旧料的可用域）**；
- `remnant`：左 offcut / 中件 / 右 offcut 三个多边形顶点与面积（ shoelace ），并校验三块面积之和 ≈ `W·D`。

派生旧料单时，新裁线只能在中件内向内修：

```
pL ≥ 实裁左刀 p,  qL ≥ 实裁左刀 q
pR ≤ 实裁右刀 p,  qR ≤ 实裁右刀 q
```

### 3.6 出下一单的四种策略（`POST /api/orders/{id}/derive-next`）

| strategy | 行为 | `switched_material` |
|---|---|---|
| `remnant_first`（默认） | 先算旧料修切版；可行就用旧料；旧料不可行则自动改算同规格新毛料并换料 | 旧料 `false` / 换料 `true` |
| `narrowest` | 旧料、新毛料各算一版，比较最优最大缝；新料明显更窄（差 > 0.01mm）就换料，否则按优先级用旧料 | 按比较结果 |
| `remnant` | 强制修切旧料（即使不可行也建单并附双方原因） | `false` |
| `new_slab` | 强制换一块 `W×D` 同规格新毛料，分配/登记库存料号 | `true` |

响应同时返回 `comparison`（两版最大缝、是否可行、谁更窄）和两版 `plan_summary`，决策理由写入订单 `note` 与父单时间线事件。

### 3.7 安装核验：横移上限、锥包络与全深保证

裁单规划只证明**规划的**两条直裁线在测点处合格；石料实裁后，安装班要的是另一条保证：**实裁边线**相对**最新测点**，在门深**每一处**（不只是测点）的留缝都落在允许带内。

- 输入是左右地砖边沿门深方向的**横移上限** `k_L / k_R`（mm/mm）：每沿门深走 1mm，地砖边最多横移多少 mm。测点之间不假设边线是直线。
- 对一侧测点 `(y_i, a_i)`，任何与全部实测及该上限相容的边线位置 `e(y)` 都满足

```
a_i - k·|y - y_i| ≤ e(y) ≤ a_i + k·|y - y_i|     （对每个测点 i）
```

  取交集得到边线位置的**锥包络**（测点处钳制为实测值，因为该处边线位置是确定的）：

```
edge_hi(y) = min_i (a_i + k·|y - y_i|)
edge_lo(y) = max_i (a_i - k·|y - y_i|)
```

- 结合实裁直线 `x_cut(y)=p+(q-p)y/D` 即可包住安装时可能遇到的**每一条**相容边线：左缝 `x_cut-e(y)` 的取值区间为 `[x_cut-edge_hi, x_cut-edge_lo]`，右缝 `e(y)-x_cut` 同理。
- 核验结果每侧分别给出：
  - **实测超限点** `measured_violations`：测点处硬证据已超出 `[gap_min, gap_max]`；
  - **可能超限的深度区间** `risk_intervals`：区间内存在至少一条相容边线会使缝超上限/低于下限，附峰值与峰值深度，边界用网格初判 + 二分细化（约 0.1mm 精度）；
  - 全深合格标志 `passes_full_depth`（无实测超限且无风险区间）。
- **暂缓安装的硬性前置条件**（`blockers`，附中文原因与相关深度段）：门深 `y=0` 或 `y=D` 端缺读数；相邻测点横移超过 `k·Δy`（测点互相矛盾，任何边线都无法同时满足）；测点左右边界顺序异常；实裁两刀交叉/退化、没有有效中件；没有实裁记录或没有测点。
- `remeasure_advice.depth_segments_mm` 汇总需要补测/复核的门深段，告诉安装班**沿门深还得补测哪几段**；补测走原有改测接口照常入账并生成新测量版本。
- 仅当**两侧全深都合格且无 blocker** 时 `POST .../installation/certificate` 才签发（否则 409 并把暂缓原因写入时间线）。凭证表 `installation_certificates` 每单唯一，存核验时测量版号、左右横移上限与完整核验快照；同依据重复签发幂等。**任何新测量版本**（独立改测或回报附带补测）都会把已签发凭证自动标成 `needs_recheck`，查询接口给出重核提示；重核通过后在同一凭证号上重签并刷新依据。

## 4. API 一览（完整交互见 `/docs`）

| 方法 & 路径 | 作用 |
|---|---|
| `GET /health` | 健康检查、DB 路径、订单/回报计数 |
| `GET /` | 中文首页与流程/示例 |
| `POST /api/demo/seed` | 一键创建演示单（`{"with_report": true}` 可顺带回报，便于直接 derive） |
| `POST /api/orders` | 建裁单并自动规划（201；几何无解也落库，`plan.feasible=false`） |
| `GET /api/orders` | 列表，可按 `status` / `parent_id` 过滤 |
| `GET /api/orders/{id或code}` | 裁单详情：计划、最新测量、实裁记录、料号 |
| `POST /api/orders/{id}/measurements` | 现场改测，新增测量版本（历史保留） |
| `POST /api/orders/{id}/actual-report` | 报实裁边线（可带 `measurements` 改测）；同单重报返回首条 + `replayed=true` |
| `GET /api/orders/{id}/actual-report` | 读取留存的实裁记录与余料几何 |
| `POST /api/orders/{id}/derive-next` | 按最新测量 + 剩余石料出下一单 |
| `POST /api/orders/{id}/installation/verify` | 安装核验（不落凭证）：左右分别列实测超限点与可能超限的深度区间、暂缓原因与补测段 |
| `POST /api/orders/{id}/installation/certificate` | 签发安装凭证（仅两侧全深合格，否则 409 暂缓）；记录核验时测量版号与横移上限 |
| `GET /api/orders/{id}/installation/certificate` | 查凭证与签发依据；测量换版后显示待重核提示 |
| `GET /api/orders/{id}/events` | 裁单时间线（创建/改测/回报/重放/派生/核验暂缓/签发/待重核/重签） |
| `GET/POST /api/materials`、`GET /api/materials/{code}` | 毛料库存与登记 |

### 建单请求示例

```bash
curl -s -X POST http://localhost:8000/api/orders \
  -H 'Content-Type: application/json' -d '{
    "raw_width_mm": 1000,
    "raw_depth_mm": 180,
    "gap_min_mm": 3,
    "gap_max_mm": 8,
    "points": [
      {"y_mm": 0,   "left_x_mm": 300, "right_x_mm": 720},
      {"y_mm": 45,  "left_x_mm": 304, "right_x_mm": 716},
      {"y_mm": 90,  "left_x_mm": 302, "right_x_mm": 719},
      {"y_mm": 135, "left_x_mm": 306, "right_x_mm": 715},
      {"y_mm": 180, "left_x_mm": 308, "right_x_mm": 712}
    ]
  }' | python3 -m json.tool
```

> 字段别名也被接受：`width/depth`、`gap/gap_width_mm/allowed_gap_mm`（单个缝宽按允许上限处理、下限 0）、测点用 `{y,left,right}` 或 `[y,left,right]` 数组、回报刀线可用 `left/right: [[x,y],[x,y]]`。规范契约仍以 `/docs` 中的 `*_mm` 字段为准。

### 回报 + 派单示例

```bash
OID=1
curl -s -X POST http://localhost:8000/api/orders/$OID/actual-report \
  -H 'Content-Type: application/json' -d '{
    "left_cut":  {"p1": {"x_mm": 305, "y_mm": 0},   "p2": {"x_mm": 314, "y_mm": 180}},
    "right_cut": {"p1": {"x_mm": 714, "y_mm": 0},   "p2": {"x_mm": 709, "y_mm": 180}},
    "reporter": "车间王师傅",
    "measurements": [ /* 可选：现场改测的最新测点，结构同 points */ ]
  }'

curl -s -X POST http://localhost:8000/api/orders/$OID/derive-next \
  -H 'Content-Type: application/json' -d '{"strategy":"narrowest"}'
```

## 5. 数据模型（SQLite）

- `orders`：裁单主表（编号 `CD-YYYYMMDD-{id:04d}`、父子链 `parent_id/chain_root_id`、状态 `planned/infeasible/reported`、来源 `direct/derived_remnant/derived_new_slab`、`switched_material`、毛料尺寸、缝宽、`plan_json` 完整计划、`material_lot_id`）。
- `measurement_versions` + `measurement_points`：测量按版本留存（`initial/remeasure/report`），订单 `latest_version` 指向最新。
- `actual_reports`：**`order_id` 唯一**，保证同单只有一条实裁记录；存原始报文体、归一化刀线、余料几何、哈希、报工人、时间。
- `installation_certificates`：**`order_id` 唯一**的安装凭证；存凭证号、状态（`issued/needs_recheck`）、签发依据的**测量版号**与左右**横移上限**、完整核验 JSON 快照、重核原因与时间；新测量版本入账时自动转 `needs_recheck`。
- `material_lots`：毛料/旧料库存（规格、`available/consumed`、来源订单）；启动时播种 4 块常用同规格料，换料无匹配时自动登记一块同规格料并分配。
- `order_events`：时间线事件（含重放、派生决策与两版对比、`installation_withheld` 核验暂缓、`certificate_issued/needs_recheck/reissued/issue_replay`）。

连接按请求创建，WAL 模式、外键开启、`busy_timeout=30s`；写操作在服务层**返回前显式 commit**，保证客户端连续请求的可见性。

## 6. 目录结构

```
app/
  main.py            # FastAPI 应用、异常处理、lifespan、路由装配
  config? (db.py)    # SQLite 连接/schema/播种
  schemas.py         # Pydantic 契约 + 别名归一化
  simplex.py         # 纯 Python 两阶段单纯形 LP 求解器
  geometry.py        # 坐标/裁线/LP 建模/可行性诊断/实裁归一化/余料
  installation.py    # 安装核验：横移上限锥包络、实测超限点、可能超限深度区间、blocker
  repository.py      # 仓储（订单、测量版本、回报、物料、事件、安装凭证）
  services.py        # 业务编排：建单、改测、幂等回报、派生策略、核验与凭证签发
  routers/           # orders.py / installation.py / materials.py / system.py(health+首页+demo seed)
tests/               # 46 个 pytest：求解器、几何、API 全流程、别名、重启持久化、安装核验与凭证
scripts/
  demo_flow.py       # 零依赖端到端演示（3 个场景、35 项断言）
  installation_demo.py  # 安装核验端到端演示（中段风险→补测→签发→换版待重核→重签，29 项断言）
  run_selftest.sh    # pytest + 起 uvicorn + demo 的一键自测
  crosscheck_simplex.py  # （开发用）与 scipy HiGHS 对照
Dockerfile / docker-compose.yml / .dockerignore / requirements*.txt / pytest.ini
REPORT.md            # 实现说明、实测记录、待补项
```

## 7. 演示脚本的三个场景（`scripts/demo_flow.py`）

1. **场景 A（常规 + 修旧料）**：5 个不齐测点 → 可行斜裁单；回报实裁并附带 0.5mm 级改测；重复回报幂等；`remnant_first` 判定旧料中件仍可行（最大缝 7.33mm）→ 子单 `switched_material=false`。
2. **场景 B（为更窄缝换料）**：光滑边数据；车间用偏保守的粗糙直线实裁把旧中件向内限制；`narrowest` 对比旧料最大缝 6.0mm vs 新毛料 3.0mm → 自动换同规格新毛料并分配库存；同单再用 `remnant` 强制旧料对照。
3. **场景 C（旧料不可行自动换料）**：改测后开口加宽约 20mm，而实裁中件只有 `x∈[312,708]`；旧料松弛诊断最优最大缝 22mm > 允许 8mm → `remnant_first` 自动改出新毛料方案（7.33mm）并在决策原因中引用旧料量化结论。

## 8. 安装核验与凭证（`scripts/installation_demo.py`）

前置：裁单已回报实裁（`POST .../actual-report`）。先核验（只算不签）：

```bash
OID=1
curl -s -X POST http://localhost:8000/api/orders/$OID/installation/verify \
  -H 'Content-Type: application/json' -d '{
    "left_limit_mm_per_mm": 0.03,
    "right_limit_mm_per_mm": 0.03
  }' | python3 -m json.tool
```

响应含每侧 `measured_stations`（实测留缝与是否超限）、`measured_violations`、`risk_intervals`（可能超限的门深区间、峰值缝与峰值深度）、`blockers`（缺端读数/测点矛盾/无有效中件等硬性原因）和 `remeasure_advice.depth_segments_mm`（补测段）。`installable=true` 后签发：

```bash
curl -s -X POST http://localhost:8000/api/orders/$OID/installation/certificate \
  -H 'Content-Type: application/json' -d '{
    "left_limit_mm_per_mm": 0.03,
    "right_limit_mm_per_mm": 0.03,
    "reporter": "安装班李师傅"
  }'
# 不满足全深合格时返回 409，detail 列出全部暂缓原因与补测段，不产生凭证

curl -s http://localhost:8000/api/orders/$OID/installation/certificate | python3 -m json.tool
```

凭证号形如 `IC-YYYYMMDD-{id:04d}`，每单唯一；`verification` 字段是签发那一刻的完整核验快照（实裁边线、测量版号、横移上限、两侧结论）。之后任何改测（`POST .../measurements`，或重报实裁时附带的补测）都会把凭证置为 `needs_recheck`，GET 返回 `recheck_hint`；重核通过后重签，沿用同一凭证号并把依据刷新到最新版。端到端脚本（29 项断言）：

```bash
API_BASE=http://127.0.0.1:8000 python3 scripts/installation_demo.py
```
