# 过门石照实裁 · 裁单系统（FastAPI + SQLite + Docker Compose）

门口两边的地砖边不齐，过门石必须照实地裁。本系统把这件事做成一条可留存、可复盘、可迭代的裁单流水线：

- 录入**矩形毛料尺寸**、沿门深各测点的**左右边界坐标**和**允许缝宽范围**；
- 石料按固定基准摆放（统一坐标系），**左右各用一条直裁线**；
- 求解器保证每个测点两侧留缝都在允许范围内，并按“最窄缝”优化，给出**两刀端点、逐测点留缝、是否换料**；
- 无可行裁法时给出**量化原因**（哪一侧、最优能做到多少、超出多少）；
- 车间凭单报**实裁边线**，可附带**现场改测**；同一单重复回报**只记一次**（幂等），实裁记录与剩余石料几何入库；
- 原单回报后，按**最新测量**和**实裁剩下的石料（原单实裁中件）出下一单**：默认优先**修切旧料**，旧料不可行或选择 `narrowest` 策略时**换一块同规格毛料**以做出更窄的缝；
- SQLite 持久化订单与测量版本，**重启进程后仍能读取原单并补报**；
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

# 运行全部单元/接口测试（31 个）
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
| `GET /api/orders/{id}/events` | 裁单时间线（创建/改测/回报/重放/派生） |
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
- `material_lots`：毛料/旧料库存（规格、`available/consumed`、来源订单）；启动时播种 4 块常用同规格料，换料无匹配时自动登记一块同规格料并分配。
- `order_events`：时间线事件（含重放、派生决策与两版对比）。

连接按请求创建，WAL 模式、外键开启、`busy_timeout=30s`；写操作在服务层**返回前显式 commit**，保证客户端连续请求的可见性。

## 6. 目录结构

```
app/
  main.py            # FastAPI 应用、异常处理、lifespan、路由装配
  config? (db.py)    # SQLite 连接/schema/播种
  schemas.py         # Pydantic 契约 + 别名归一化
  simplex.py         # 纯 Python 两阶段单纯形 LP 求解器
  geometry.py        # 坐标/裁线/LP 建模/可行性诊断/实裁归一化/余料
  repository.py      # 仓储（订单、测量版本、回报、物料、事件）
  services.py        # 业务编排：建单、改测、幂等回报、派生策略
  routers/           # orders.py / materials.py / system.py(health+首页+demo seed)
tests/               # 31 个 pytest：求解器、几何、API 全流程、别名、重启持久化
scripts/
  demo_flow.py       # 零依赖端到端演示（3 个场景、35 项断言）
  run_selftest.sh    # pytest + 起 uvicorn + demo 的一键自测
  crosscheck_simplex.py  # （开发用）与 scipy HiGHS 对照
Dockerfile / docker-compose.yml / .dockerignore / requirements*.txt / pytest.ini
REPORT.md            # 实现说明、实测记录、待补项
```

## 7. 演示脚本的三个场景（`scripts/demo_flow.py`）

1. **场景 A（常规 + 修旧料）**：5 个不齐测点 → 可行斜裁单；回报实裁并附带 0.5mm 级改测；重复回报幂等；`remnant_first` 判定旧料中件仍可行（最大缝 7.33mm）→ 子单 `switched_material=false`。
2. **场景 B（为更窄缝换料）**：光滑边数据；车间用偏保守的粗糙直线实裁把旧中件向内限制；`narrowest` 对比旧料最大缝 6.0mm vs 新毛料 3.0mm → 自动换同规格新毛料并分配库存；同单再用 `remnant` 强制旧料对照。
3. **场景 C（旧料不可行自动换料）**：改测后开口加宽约 20mm，而实裁中件只有 `x∈[312,708]`；旧料松弛诊断最优最大缝 22mm > 允许 8mm → `remnant_first` 自动改出新毛料方案（7.33mm）并在决策原因中引用旧料量化结论。
