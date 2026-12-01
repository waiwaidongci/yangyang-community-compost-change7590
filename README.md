# 社区堆肥站交班记录变点定位

小蒲社区园艺站四人值班组，负责公共堆放棚交接的纯后端工作流。值班组分时记录棚内空气温湿度和进场周转箱重量。按日均值核对时会漏掉半日换班偏移，多通道同时位移时难定位起始记录，翻日志时常重复查看已经核对过的时段。向园艺站领班发布记录分段和疑似换班断点，按可用查册次数生成带前后窗口范围的复核单。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18299/healthz
curl --fail http://127.0.0.1:18299/api/workflow
```

直接访问 API 使用端口 19299，通过网关使用 18299，PostgreSQL 映射至 17799。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `xiaopu-yard-shift-X14.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-community-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/compost-station-shift-log` 定位 `xiaopu-yard-shift-X14.csv`。自有批次通过 `POST /api/compost-station-shift-log` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 稳健双窗 CUSUM 变点检测 指标 `holdout_confirmed_share`。门槛为 ≥ 0.67，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18299/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-community-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/shift-log-windows?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

上游为社区园艺站棚内的空气温湿度与进场周转箱的总称量记录。值班员导入 `xiaopu-yard-shift-X14.csv` 对应的连续时段 JSON，领班按排班本逐次核对最可能发生转折的记录。种子以 180 个等间距时段模拟进场和棚内读数，其中第 44、90 和 133 槽发生水平变化。

相邻双窗以两侧读数中位数的差作为稳健 CUSUM 对比，用检出子集相邻差的 MAD 估计通道尺度，再取跨通道差向量的二范数识别候选。每三个时段抽出第二个，独立于候选计算，在两侧窗口上复算幅度并核对主通道方向。验收指标是候选的留出确认比例。没有检出候选的批次按 1.0 计，并独立报告候选计数为零。导入槽号有重复、间断，或批次长度不足三倍窗口时应拦截。模型使用前后窗口，仅用于离线复核。

`capacity` 以可人工对照的前后记录窗口对计。容量规划优先分配留出证据强的断点，重叠的窗口仅派发证据更强的一份，最终按时间顺序给出窗口起止槽号以及要对照的读数。偏移可能源于记录方式、天气或运营班次变化，仍需检查原值班记录。

验证时可将额度设为 0、1、4，确认耗用数及未派发量；以固定无变化输入检查零候选行为；打乱行顺序并重新计算可比较断点槽号，移除任何中间槽号可复核间断处理。

## 换表后的多套日志对齐与变点交班

更换堆肥棚计量表后，新表与旧表各自从本地计数器编号，重叠时段的槽号对不上。`/api/meter-sets` 工作流按对时记录把多套日志拼回一条连续规范序列，再决定哪些变点可以交班。规则全部落在可单测的纯领域模块 `backend/src/domain/meters.py` 与 `change_notice.py`，不依赖数据库。

1. 分析员 `POST /api/meter-sets` 提交多套 `meters`（每套含 `meter_id`、该表物理允许的整槽 `allowed_offsets`、本地读数）和可选 `time_syncs` 对时锚点。
2. 对齐只保留同时满足全部对时锚点、且映射后铺满**无空缺**规范序列的偏移；同槽的多表读数按算术均值合并。拼不成、无满足锚点的偏移、或偏移不唯一（歧义）一律置为 `suspended` 挂起，不发任何变点。
3. 所有检测器共用同一规范槽坐标系、同一 scout/hold-out 划分和同一索引原点，并只在每套表前后窗口都完整的共同区间内定位，因此同一物理阶跃在各表落到同一槽位。峰位取高分平台的强度加权质心，对平台内单槽噪声不敏感。
4. 只有**每套表与拼接日志都检出同槽、同主通道、同方向**的变点才进入 `consensus` 并发交班；单表独有的变化保留在 `boundaries` 但不发单。
5. 晚到的对时记录经 `POST /api/meter-sets/{id}/time-syncs/replacement` 获准后，旧对时记录标记 `superseded`，原始读数照原样回读并整体重算，对时历史可在 `GET .../time-syncs` 追溯。

单据（`change_notices`）生命周期由状态机约束，动作接口在 `/api/meter-sets/{id}/notices` 下：

- `held`：批次挂起、尚未拼成时的占位，不发交班；
- `issued`：共识变点已发交班、待签收；签收走 `.../sign`，成为 `signed`；
- 重算后失效的未签收单直接置 `revoked`；已签收单先转 `withdrawing`，等接班人 `.../withdrawal/confirm` 或 `.../reject`；
- 撤回待确认期间，仅与旧窗口重叠的新变点置 `withheld` 暂缓，不重叠的照常 `issued`；确认撤回后被暂缓单自动释放，驳回撤回则原签收单恢复、重叠单继续暂缓；
- 签收与对时更正在库内以行锁串行，`confirmed_at` 记录先后，按确认先后裁决。每个状态迁移都追加一条 `notice_events` 历史。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `slot` | 1–99999 |
| `shed_air_c` | -20–60 |
| `shed_rh_pct` | 0–100 |
| `cart_inbound_kg` | 0–300 |

调优字段为 `window_slots`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。`meters.py` 负责多表整槽偏移对齐、同槽均值拼接与跨表共识变点；`change_notice.py` 是交班单据的纯状态机（挂起、签收、撤回、暂缓、释放）。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。多表工作流的路由为 `routes/meter_sets.py` 与 `routes/notices.py`，表结构见迁移 `migrations/002_meter_sets.sql`。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/tests/` 为纯领域与 OpenAPI 冒烟测试（无需数据库），用 `python -m pytest tests/` 运行。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
