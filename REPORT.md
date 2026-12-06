# 实现、实测与待补项报告

项目：**过门石照实裁 · 裁单系统**（FastAPI + SQLite + Docker Compose）
日期：2026-12-06　工作目录：`/workspace`（git 分支 `main`，本次改动尚未提交，按约定不主动 commit）

---

## 一、需求 → 实现对照

| 原始要求 | 落地情况 |
|---|---|
| FastAPI 做裁单 | `app/main.py` + `app/routers/`，Swagger 在 `/docs`，OpenAPI 10 个路径 |
| 录入矩形毛料尺寸 | `POST /api/orders` 的 `raw_width_mm / raw_depth_mm`（>0，上限校验）；另接受 `width/depth` 等别名 |
| 沿门深各测点左右边界坐标 | `points:[{y_mm,left_x_mm,right_x_mm}]`，至少 1 点；校验 `0≤y≤D`、`left<right` |
| 允许的缝宽 | `gap_min_mm/gap_max_mm`（范围）；单个 `gap/gap_width_mm/allowed_gap_mm` 别名按“上限、下限 0”处理 |
| 石料按固定基准摆放 | 统一基准坐标系：毛料矩形 `x∈[0,W]`（左右）、`y∈[0,D]`（门深），测量与裁线同框 |
| 左右各一条直裁线 | 每侧一条直线，端点参数化 `(p,0)→(q,D)`，返回两端点、线方程、倾角、刀长 |
| 每个测点两侧留缝在允许范围内 | LP 约束逐点逐侧 `gmin≤gap≤gmax`；响应逐点给出左右缝与 `ok` 标志 |
| 裁单列出两刀端点、各测点留缝、是否换料 | 订单 `plan.cuts.*.endpoints`、`plan.gaps[]`、顶层 `switched_material/source`；详情接口完整返回 |
| 无可行裁法说明原因 | 订单照常落库为 `status=infeasible, plan.feasible=false`；原因含定量诊断（最优最大缝、超出值、越界/开口过窄等） |
| 车间凭单报实裁边线 | `POST /api/orders/{id}/actual-report`，左右刀各两个端点；服务端归一化刀线 |
| 现场改测后也能报 | 回报体可带 `measurements` 生成新版本；另有独立 `POST .../measurements`；测量版本全留存 |
| 同单重报只记一次 | `actual_reports.order_id UNIQUE`；重复提交返回首条记录 + `replayed=true`，仅追加 `actual_report_replay` 事件；另有 IntegrityError 竞争兜底 |
| 原单回报后按最新测量和实裁剩下的石料出下一单 | `POST .../derive-next`（要求先回报，否则 409）；用最新测量版本 + 实裁两刀间中件作为旧料可用域 |
| 可优先修切旧料 | 默认策略 `remnant_first`：旧料可行即用旧料（`switched=false`） |
| 也可为更窄的缝换同规格毛料 | `narrowest` 双版对比（旧料 vs 同规格 W×D 新料的最优最大缝），新料更窄（>0.01mm）则换料；`new_slab` 强制换料并分配/登记库存料 |
| 留存实裁记录 | `actual_reports` 表 + `GET .../actual-report` + `order_events` 时间线 + 实裁后三区域多边形/面积（余料几何） |
| SQLite 存单和测量，重启后仍能报原单 | SQLite 文件 + 命名卷；测量版本表；**已用“杀进程→同库重启→对旧单补报/重放”实测** |
| Docker Compose 启动，/docs 演示 | 交付 `Dockerfile` + `docker-compose.yml`（端口 8000、卷持久化、健康检查）；`/docs` 实测 HTTP 200 |
| 完工前核对改动并自测，写明实现/实测/待补项 | 本报告；`pytest` 31 项、求解器 scipy 对照、`scripts/run_selftest.sh` 端到端 35 项断言全绿 |

## 二、实现概述

### 2.1 架构与模块（约 3.4k 行含测试/脚本）

- `app/simplex.py`：纯 Python 两阶段单纯形（人工变量、Bland 规则、退化零 RHS 容差处理），只解 `min c·x, A x≤b, x≥0`。
- `app/geometry.py`：坐标/裁线模型；把裁单建成 5 变量 minimax LP（变量 `[pL,qL,pR,qR,t]`）；可行性预检与逐侧松弛诊断；实裁端点归一化、旧料域约束、余料多边形面积；两策略对比。
- `app/schemas.py`：Pydantic v2 契约、跨字段校验、常见字段别名归一化。
- `app/db.py`：SQLite schema（6 张表 + 索引）、按请求连接、WAL/外键/busy_timeout、播种 4 块同规格库存料；`DB_PATH` 环境变量可改库路径。
- `app/repository.py`：订单/测量版本/测点/实裁回报/物料/事件的仓储函数与 JSON 序列化。
- `app/services.py`：建单规划、改测版本、幂等回报（含竞争兜底）、派生单四种策略与决策理由。
- `app/routers/{orders,materials,system}.py` + `app/main.py`：10 个 API 路径、中文首页、`/health`、`POST /api/demo/seed`、统一 404/409/422 异常处理、lifespan 建表播种。
- `tests/`：`test_simplex.py`（6）、`test_geometry.py`（9）、`test_api_flow.py`（11）、`test_aliases.py`（4），共 **31** 个测试。
- `scripts/demo_flow.py`：零第三方依赖的端到端演示（3 场景、35 个断言）；`scripts/run_selftest.sh`：pytest→起 uvicorn→/docs 探测→demo；`scripts/crosscheck_simplex.py`：与 scipy HiGHS 对照的开发工具。

### 2.2 关键算法要点

- 优化目标 `min t`，其中 `t` 是全部测点、两侧留缝的最大值；在满足 `[gmin,gmax]` 带状约束下求全局最优的两条直线，等价于“最紧且最均匀”的贴合裁法。
- 端点参数化使“两刀端点”就是 LP 变量本身，输出无需再求交；`p,q∈[0,W]` 上界保证刀线在毛料内；两条 `pL≤pR-ε / qL≤qR-ε` 保证不交叉、中件非退化。
- 修切旧料 = 给同一 LP 增加四条向内约束（新左线端点 ≥ 实裁左线端点；新右线端点 ≤ 实裁右线端点），其余不变。
- 无解诊断：联合 LP 不可行时，对每侧求解“忽略 `gmax` 上限、只保留 `gmin` 与域约束”的松弛 minimax，得到该侧最优可达最大缝 `t_best`，生成带数字的原因。

### 2.3 部署

- `Dockerfile`：`python:3.11-slim`，先拷 `requirements.txt` 装依赖（层缓存），再拷 `app/ scripts/`；创建 `/app/data`；`EXPOSE 8000`；`HEALTHCHECK` 用标准库 urllib 打 `/health`；CMD 与本地自测一致的 `uvicorn app.main:app --host 0.0.0.0 --port 8000`。为保证任意 Docker 主机上构建一次成功，容器以 root 运行（命名卷内写 SQLite 无问题），未依赖 slim 镜像是否自带 `useradd`。
- `docker-compose.yml`：服务 `threshold-cutter`，`${HOST_PORT:-8000}:8000`，`DB_PATH=/app/data/cutting.db`，命名卷 `threshold-cutting-data`，`restart: unless-stopped`，带健康检查。
- `.dockerignore` 排除 `.venv/data/.git/tests/开发对照脚本`；`.gitignore` 忽略虚拟环境、SQLite 数据与缓存。

## 三、实测记录（均在本沙箱真实执行）

环境：Linux x86_64，Python 3.11.2；venv 内安装 `fastapi==0.165.2 / uvicorn[standard]==0.55.0 / pydantic==2.14.4 / pytest==9.2.0 / httpx==0.29.0`（另为对照装了 `scipy==1.17.1`、`pyyaml`，均非运行依赖）。本机**没有 docker 二进制/守护进程/socket，且无 sudo**，故 Docker 构建未在本机执行（见第四节）。

### 3.1 求解器正确性（含一次真实缺陷修复）

- 开发中用 `scripts/crosscheck_simplex.py` 对照 scipy HiGHS。首轮在演示数据 `noiseA` 上发现自研单纯形返回违反约束 0.333mm 的解；定位到比率测试把**退化行的浮点负残差（-1.1e-13，RHS 实为 0）**算成负比率并 `continue` 跳过，导致选错离基行。修复为“容差内负 RHS 按 0 处理、零比率退化行参与 Bland 选择”，并加固转轴。
- 修复后最终结果：
  - 几何 LP 8 个场景（4 组测点 × 整块/旧料域，含可行/不可行/紧缝/宽缝）与 HiGHS 的可行性判定、最优值完全一致，约束违反 ≤ 1e-12 mm（例：`demo-noise-feasible` 最优 t=7.3333333；`jagged-infeasible` 双方均判不可行）。
  - **500 个随机有界 LP**（1–6 变量、1–10 约束、按已知可行点构造 RHS、追加 `x≤20` 上界、随机成本）与 HiGHS 最优值全部吻合（误差 < 1e-5 相对容差），脚本输出 `ALL CROSS-CHECKS PASSED`。
- `tests/test_simplex.py` 6 个解析用例（原点最优、负成本顶界、负 RHS 人工变量、不可行、无界、二维 minimax 解析解 t=2）全过。

### 3.2 自动化测试

```
$ ./.venv/bin/python -m pytest -q
31 passed, 1 warning in 1.12s
```

覆盖：求解器单元、几何（直线恒缝、噪声斜裁、锯齿无解量化原因、开口过窄、毛料超宽、旧料逼宽缝 6 vs 新料 3、旧料不可行、实裁归一化与余料面积三分且合计≈W·D、水平刀线报错）、API 全流程（建单契约、422 校验、无解单落库、改测版本、回报+附带改测+重放幂等+库内唯一行+事件、派生三策略、409 前置条件、换料分配库存、别名入参、物料登记、demo seed、**新 TestClient 同库模拟重启后补报**、`/docs` 与首页）。

### 3.3 实时服务 + 端到端业务演示（最终一轮，`bash scripts/run_selftest.sh`）

退出码 `0`；pytest `31 passed`；`GET /docs → HTTP 200`、`GET / → HTTP 200`；`scripts/demo_flow.py` 输出 **35 项 `[PASS]`、0 FAIL**，末尾 `全部端到端断言通过 ✅ / SELFTEST OK`。关键实测数值：

- 场景 A（噪声测点 `L=[300,304,302,306,308]、R=[720,716,719,715,712]`，W=1000,D=180,缝[3,8]）：
  - 左刀端点 `(304.667,0)→(314,180)`，倾角 2.968°，刀长 180.242；右刀 `(714.333,0)→(709,180)`，倾角 1.697°；
  - 逐点左缝 `[4.67,3.00,7.33,5.67,6.00]`、右缝 `[5.67,3.00,7.33,4.67,3.00]`，全部在 [3,8]；max=7.333。
  - 首次回报（附带 0.5mm 改测）→ 测量版本 2；同体重发 → `replayed=true` 且 report id 不变；派生 `remnant_first` → 选旧料、`switched_material=false`、子单可行。
- 场景 B（光滑边 + 粗糙实裁 `左(306,306)/右(714,714)`）：`narrowest` 对比 **旧料 max=6.0mm vs 新料 max=3.0mm，narrower=new_slab** → 子单换料并分配 `RAW-1000x180-*`；同单 `remnant` 强制旧料 → 不换料、max=6.0。
- 场景 C（改测开口加宽到约 `[290..298]/[722..730]`，实裁中件 `x∈[312,708]`）：旧料诊断最优最大缝 **22.0mm > 8** → `remnant_first` 自动换同规格新料（max=7.333），决策原因完整引用旧料量化结论。

### 3.4 实测中发现并修复的一个竞态（已复测）

首次用真实 uvicorn + 演示脚本联跑时，出现“建单后立刻回报 404”和“重报 500 UNIQUE”。根因是请求级 SQLite 连接原本在 yield 依赖清理阶段才 `commit`，而客户端收到响应后立即发起下一请求，存在提交可见性窗口（TestClient 等待整个 ASGI 生命周期，掩盖了它）。修复：

1. `get_db` 只负责连接/关闭；**所有写服务在返回前显式 `conn.commit()`**；
2. 回报路径捕获 `sqlite3.IntegrityError`（`actual_reports.order_id` 唯一），回滚后重读首条记录按重放处理；
3. 增加全局 `ValueError→422`。

修复后连续 3 轮 `run_selftest.sh`（每轮全新库）均 EXIT=0、35/35 PASS，未再出现 404/500。

### 3.5 重启持久化（真实进程重启，非仅 TestClient）

用第二轮自测留下的 `data/selftest.db`（7 单、3 条回报），另起进程 `DB_PATH=/workspace/data/selftest.db uvicorn ... --port 8013`：

- `GET /health` → `order_count=7, actual_report_count=3`；
- 对**重启前已存在、尚未回报的子单 #4** `POST .../actual-report` → 200 新建 `report id=4`（reporter“重启后补报”）；
- 同体重发 → `replayed=true, report_id=4`（只记一次）；
- `GET /openapi.json` → 200，10 个路径、11 个 schema；`/docs` HTML 含 `Swagger UI`。

### 3.6 工程核对

- `python -m compileall app scripts tests` 通过；
- `docker-compose.yml` 经 PyYAML 解析合法（服务/端口/`DB_PATH=/app/data/cutting.db`/命名卷均符合预期）；
- `requirements.txt` 三个精确版本均已在本机 venv 成功安装（即 Docker 构建将拉取的同一批 wheel）；
- `git status` 仅新增项目文件；`.venv/`、`data/*.db*` 被 `.gitignore` 正确忽略；测试后无残留监听端口/服务器进程。

复现命令一览：

```bash
./.venv/bin/python -m pytest -q                 # 31 passed
./.venv/bin/python scripts/crosscheck_simplex.py # ALL CROSS-CHECKS PASSED（需 scipy）
bash scripts/run_selftest.sh                     # 一键：测试+实时服务+35 项端到端断言
# Docker 主机上：
docker compose up --build -d && curl -s localhost:8000/health
```

### 3.7 安装核验与安装凭证（本轮新增）

**需求落地对照**

| 原始要求 | 落地情况 |
|---|---|
| 选有实裁记录的裁单 | 核验/签发接口先查 `actual_reports`；无实裁记录返回 blocker `no_actual_report`，签发 409 |
| 填左右地砖边沿门深每毫米最多横移多少 | `InstallationVerifyIn.left/right_limit_mm_per_mm`（mm/mm，>0 校验，另收 `left_limit` 等别名） |
| 按原摆放基准，用实裁边线、最新测点和裁单缝宽核验 | 统一固定基准坐标系；取 `actual_lines.old_piece` 实裁直线 + 最新测量版本测点 + 订单 `gap_min/gap_max` |
| 测点之间只认横移上限，凡符合全部实测和该上限的边线都算在内 | 每侧对测点取锥包络 `edge_hi=min(a_i+k|y-y_i|)`、`edge_lo=max(a_i-k|y-y_i|)`，测点处钳实测值；据此包住全部相容边线对应的留缝区间 |
| 左右分别列实测超限点和可能超限的深度区间 | 每侧 `measured_violations`（硬证据）+ `risk_intervals`（区间、峰值缝、峰值深度、中文说明，边界二分细化） |
| 门深任一端缺读数、测点互相矛盾、实裁未留有效中件时说明原因并暂缓 | `find_blockers` 输出 `missing_reading_at_y0/ydepth`、`measurements_contradict_shift_cap`、`invalid_station`、`no_valid_center_piece` 等，附深度段；签发 409 |
| 只有两侧全深都能保证合格才签发安装凭证 | `installable = 无 blocker 且两侧 passes_full_depth`；`installation_certificates` 表每单唯一 |
| 补测照常入账 | 独立改测与重报附带补测都走 `add_measurement_version`；并修正了旧实现“重放回报丢弃补测”的行为 |
| 签发须带核验时的测量版号和横移上限 | 凭证存 `measurement_version / left_limit / right_limit` + 完整核验 JSON 快照 |
| 测量换版就提示重核 | 任何新版本在仓储层把凭证置 `needs_recheck`（含原因、时间、事件）；GET 返回 `recheck_hint`，核验响应给 `measurement_changed_hint` |
| 查凭证能看到签发时的依据，之后改测标待重核 | `GET .../installation/certificate` 返回凭证+快照；改测后状态转 `needs_recheck`，重签沿用同一凭证号刷新依据 |
| 凭证存原 SQLite 卷 | 新表建在同一 `DB_PATH` 库（容器 `/app/data/cutting.db` 命名卷），重启测试验证可读 |
| Docker Compose 启动，在 /docs 走一遍 | 3 个新路径已注册 OpenAPI（`/docs` HTTP 200）；Compose/Dockerfile 无需改动，沿用原卷与启动命令 |
| 试测中段有风险和补测后签发的情形 | `tests/test_installation.py` 15 个测试 + `scripts/installation_demo.py` 29 项端到端断言 |

**算法要点（`app/installation.py`）**

1. 矛盾判定只在相邻测点间做（相邻相容 ⇒ 任意两点由三角不等式相容）：`|Δx| > k·|Δy|` 即不存在任何满足上限的边线，整段互斥直接暂缓；同 y 不同值也会被抓住。
2. 锥包络在测点处钳制为实测值——边线在测点位置是确定的，不能被远处锚点的宽松锥放宽（开发中实测发现并修正：否则末端合格测点会被误报风险）。
3. 区间提取用 0.1mm 网格按**单元中点**初判（连续分段线性条件不会在一个 0.1mm 单元内出现两次翻转），再对翻转边界二分至 1e-6；与独立 0.01mm 密扫描真值核对，边界误差 < 0.01mm，峰值位置与解析锥交点 y=32.5mm 吻合。
4. 开发中修复两个真实缺陷：① 二分函数参数顺序假设被调用方违反，导致边界退化成网格点；② 重放实裁回报静默丢弃附带补测，与“补测照常入账”冲突，已改为生成新版本并联动凭证待重核。

**实测记录（本轮，沙箱真实执行）**

- `pytest -q`：**46 passed**（原 31 个全保留，仅按新补测规则调整 1 处旧断言；新增 15 个安装核验测试，覆盖纯算法、4 类 blocker、中段风险、补测签发、幂等、换版待重核、重签、重启持久化、别名与 422）。
- 真实 uvicorn + `scripts/installation_demo.py`：29 项断言全过。关键数值：稀疏测点（y=0/90/180）+ k=0.08 时，左/右侧各报 4 个风险区间，首个 `gap_too_big_risk` 为门深 29.348~38.079mm、峰值缝 8.322mm（峰值深度 32.5mm），补测建议合并为 `[29.384,70.461]`、`[119.334,160.435]` 两段；补测为 45mm 间距且 k=0.03 后两侧全深通过，签发 `IC-20261206-0001`（依据 v2、上限 0.03）；复尺出 v3 后凭证自动 `needs_recheck`，重签后同号恢复 `issued`、依据刷新为 v3。
- 暂缓路径 HTTP 实测：无实裁记录/缺 y=0 端读数 → verify 200 且列 blocker，certificate POST → **409**，detail 含中文原因与补测段；不存在裁单 → 404；非法上限（0、负数）→ 422。
- 持久化：直接查 SQLite 文件确认 `installation_certificates` 行、快照与 `certificate_*` 事件；TestClient 模拟重启后 GET 凭证 200 且快照完整。
- `/health` 增加 `certificate_count / certificate_needs_recheck_count`；`/docs` 与 `/openapi.json` 含 3 个新路径。

## 四、Docker Compose 交付状态（诚实说明）

本沙箱**没有 Docker**：`command -v docker` 为空、无 `/var/run/docker.sock`、无 dockerd、当前用户非 root 且无 `sudo`，因此无法在此环境实际执行 `docker compose build/up`。已完成的核对是：Compose YAML 语法/结构校验、Dockerfile 语法与指令审查、依赖版本在同版本 Python 上实装成功、应用以 Dockerfile CMD 等价的 uvicorn 命令在真实进程跑通全部流程（含本轮安装核验）并验证 `/docs`。本轮新增代码只用标准库与既有 fastapi/pydantic，`requirements.txt` 与 Dockerfile 无需改动，新表由 `init_db` 的 `CREATE TABLE IF NOT EXISTS` 在容器启动时自动建出。在任何装有 Docker Engine + Compose v2 的机器上，按 README 第 1 节执行即可；若构建期拉取 PyPI 受限，可在 `Dockerfile` 的 `pip install` 前配置内网镜像源。

## 五、待补项 / 已知限制

1. **Docker 实机首跑待做**：建议在目标部署机执行 `docker compose up --build -d` 并跑一次 `scripts/demo_flow.py`（可 `docker compose exec threshold-cutter python scripts/demo_flow.py`，或宿主机 `API_BASE=http://localhost:8000 python3 scripts/demo_flow.py`），把结果补回本报告。
2. **无鉴权/多用户/权限**：当前为车间内网单用户工具，报工人是自由文本；如需对接账号体系、操作审计、角色（录入/车间/审核）需再加认证与中间件。
3. **几何约定的边界**：模型假设测点与毛料共用固定基准坐标系、裁线为沿门深方向的直线并以 `y=0/D` 为刀端（回报允许任意端点，按直线外推归一化）；未建模**锯缝刀厚补偿**（实际锯片有厚度，可在约束中加入 kerf 偏移）与石料纹理/裂纹约束。
4. **旧料复用的粒度**：下一单的“旧料域”取原单实裁两刀之间的**中件四边形**（最贴合“修切已裁过门石”的流程）；左右两块 offcut 仅记录多边形与面积，尚未支持直接在任意不规则 offcut 内规划新矩形/裁单（后续可加多边形内最大可裁区域或通用凸多边形 LP 约束）。
5. **库存并发与采购**：换料时从 `material_lots` 分配同规格 available 料，无匹配则自动登记一块（演示/小车间足够）；高并发派生同一料号的分配未做行级锁/唯一占用约束，当前 SQLite 写串行 + 30s busy timeout 下风险低。
6. **演示界面**：按任务要求以 `/docs` Swagger 为演示面，另加了中文首页；没有做独立前端仪表盘、裁单 PDF/打印标签或裁床 CAM 导出（DXF/坐标单），如需车间打印可加一个 `/api/orders/{id}/cut-sheet.pdf` 或 DXF 导出。
7. **时间/时区**：单号与时间戳用 UTC（`CD-YYYYMMDD-{id}`）；Compose 设置了 `TZ=Asia/Shanghai` 但 `python:3.11-slim` 不带 tzdata，时区显示仍可能为 UTC（仅展示层问题）。
8. **测试层次**：46 个 pytest + 两个真实 uvicorn 端到端脚本（裁单流程 35 项断言、安装核验 29 项断言）已覆盖功能与持久化；未做压力/并发测试、CI 工作流与代码覆盖率门禁；`crosscheck_simplex.py` 依赖 scipy，仅作开发期验证，不在 pytest 内。
9. **安装核验的保守性**：横移上限由人工按现场经验填写，系统只机械执行“符合全部实测与上限的边线都算在内”，上限偏松会导致风险区间偏长（这是设计上的保守：宁可多补测）；区间峰值按包络最坏情形给出，不代表真实边线一定走到该位置。包络法覆盖 1 维门深方向，若后续地砖边在 x 向还有曲面/阶台造型，需要扩展模型。
