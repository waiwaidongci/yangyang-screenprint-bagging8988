# 丝印版退版耗液量

禾野丝网印刷共享工房的退版配液岗的纯后端工作流。每个回收网版的面积、残墨覆盖和烘干时间不同，直接按面积下料容易漏掉高残墨的非线性需求，退版台又需要同步估计耗液量的波动。交接退版耗液量、保守备液量和需要单独分槽处理的网版编码。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18283/healthz
curl --fail http://127.0.0.1:18283/api/workflow
```

直接访问 API 使用端口 19283，通过网关使用 18283，PostgreSQL 映射至 17783。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `screen-reclaim-mesh-12.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-screenprint-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/screen-reclaim-samples` 定位 `screen-reclaim-mesh-12.csv`。自有批次通过 `POST /api/screen-reclaim-samples` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 袋装样条回归 指标 `holdout_strip_mae`。门槛为 ≤ 24，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18283/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-screenprint-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/wash-fluid-plan` 发布丝印版退版耗液量的交接结果，主字段为 `predicted_strip_ml`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。
按 `bath_action` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。各组同时汇总 `predicted_strip_ml`。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `mesh_area_cm2` | 50–9000 |
| `residue_pct` | 0–100 |
| `dry_minutes` | 0–180 |
| `strip_ml` | 0–650 |
| `observed` | 0–1 |
| `cup_id` | 可选，量杯标识，1–48 字符 |
| `observed_at` | 可选，读数时刻（ISO-8601，带时区） |

`cup_id` 与 `observed_at` 用于把晚到的量杯检定记录按「量杯 + 使用时段」追溯到具体观测；旧批次缺这两个字段仍可正常导入与计算。

调优字段为 `members`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 晚到的量杯检定与交接单停发

量杯在某时段读数错误、检定记录晚到时，审核员通过 `POST /api/calibrations` 提交 `cup_id`、`error_window_start`、`error_window_end` 和说明。系统按量杯与读数时刻追溯命中的观测并隔离（`quarantined_observations`），按影响分两类处置：

- **错读进入训练或备液余量计算**（命中 `observed=1` 的已完成样条）：该运行的交接单**停发**。分析员调 `POST /api/calibrations/corrected-dataset` 剔除错读行生成干净批次，重新提交运行、重算后再走审核。
- **错读只进入留验**（仅命中 `observed=0` 的待处理网版）：**原预报保留**，剔除错读留验项后用余下留验按原门槛（MAE ≤ 24 且留验不少于 8 张）重审；不足 8 张即停发。
- **未用到错读的单照常发布**。

`GET /api/runs/{id}/handoff-status` 返回 `released`、`released_with_quarantine` 或 `stopped`（含原因与留验门槛计数）；`GET /api/screen-reclaim-samples/{id}/calibration-impact` 查看批次级影响。停发后 `/release` 与 `/release/wash-fluid-plan` 拒绝出单，被隔离的留验项也无法再被领取。

## 交接单领取

审批通过且未停发的交接单可通过 `POST /api/runs/{id}/claims` 领取，请求体含 `item_id` 与 `claimant`，可带 `Idempotency-Key`：

- 检定与领单并发时，**以先入账的为准**：同一 `(run, item)` 唯一，后到者得到 409 `handoff_item_claimed`。
- 携带相同 `Idempotency-Key` 的**重试不重复登记**，返回原记录（200）；首次领取返回 201。
- 已领走的单按原快照回读（`GET /api/runs/{id}/claims/{claim_id}`），交接单停发后凭旧单号也领不到新单——被隔离或停发的 `item_id` 返回 404 `handoff_item_unavailable`。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
