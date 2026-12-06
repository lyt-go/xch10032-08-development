# 水文水资源监测系统

水文工程师、测站值守员和数据分析师共同管理水文测站的流量水位监测，记录水质采样数据和洪水预警，核验报汛数据后编制水资源公报。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 测站登记 | `station_register` | 测站档案 | 测站编号、测站名称、所在流域 |
| 水位监测 | `water_level` | 水位数据 | 关联测站、水位值、警戒水位 |
| 流量监测 | `flow_rate` | 流量数据 | 关联测站、流量值、流速 |
| 雨量监测 | `rainfall_monitor` | 雨量数据 | 关联测站、时段雨量、日雨量 |
| 水质监测 | `water_quality` | 水质数据 | 采样断面、采样深度、水温 |
| 泥沙测验 | `sediment_test` | 泥沙数据 | 关联测站、含沙量、输沙率 |
| 洪水预警 | `flood_warning` | 预警信息 | 预警编号、影响流域、预警等级 |
| 报汛电报 | `report_telegram` | 报汛档案 | 发报测站、发报时间、水情要素 |
| 仪器校准 | `instrument_calib` | 校准记录 | 仪器名称、仪器编号、校准参数 |
| 地下水监测 | `groundwater_level` | 地下水位 | 监测井号、井位坐标、地下水埋深 |
| 水资源公报 | `water_resource` | 公报档案 | 公报年份、公报范围、水资源量 |
| 水库运行 | `reservoir_oper` | 调度档案 | 水库名称、库水位、库容 |
| 流域调查 | `basin_survey` | 调查报告 | 调查流域、调查内容、地貌特征 |
| 应急演练 | `emergency_drill` | 演练记录 | 演练方案、参与单位、演练科目 |
| 资料整编 | `hydrology_archive` | 整编档案 | 整编年度、整编项目、原始数据 |
| 污染事件 | `pollution_event` | 事件档案 | 事件编号、发生河段、污染物 |
| 经费预算 | `expend_budget` | 预算台账 | 预算项目、预算年度、预算金额 |
| 公众服务 | `public_service` | 服务记录 | 服务内容、服务对象、服务方式 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 污染事件：分段处置结案 + 流域调查交界联动

污染事件 `pollution_event` 在原有「整案结案」之外新增**分段处置结案**能力，
核心实现位于 `backend/app/services/pollution_workflow.py`（领域引擎），
语义化路由位于 `backend/app/routers/pollution_workflow.py`，
前端面板位于 `frontend/src/views/PollutionWorkflowPanel.vue`（打开「污染事件」模块即显示）。

标准叙事场景已作为种子数据内置（`backend/app/seed.py`，事件 `POLL-2026-009` / id=9）：

- 受影响河段拆为 `east 东段`（10:00 已解除，消除凭证 `XZ-POLL-2026-009-EAST-20261206-1000`
  永久保留签收时原河段范围快照 `scope_snapshot`）、`west 西段`（处置中）、`junction 交界处`（核查中）。
- 调查员持有整个东段的复查旧单 `basin_survey#9`（`OLD-EAST-REVIEW-20261205-01`，channel=`old_order`）。

关键业务规则：

1. 值班员按分段分别解除，每段签发一张消除凭证/处置回执；凭证范围是签收时刻快照，
   后续调查覆盖回写不改写凭证，旧凭据始终可查（`GET /api/pollution_event/9/receipts/1`）。
2. 调查单提交报告时，引擎从已签发回执推导**尚未覆盖的河段**（跨全部调查单与复核回写比对），
   并把补充结果挂到对应回执的 `linked_survey_ids`。
3. `复核通过`后把实际覆盖范围回写到事件 `workflow.survey_coverage`，并追加日志
   「触发污染事件继续处理未结项」。
4. 同一事件 + 同一交界结论键（`conclusion_key`）的旧单补报与工作台新入口调查
   **只合并为一项当前跟进**（`workflow.follow_ups`），来源可有多份。
5. 结案闸门：存在未解除的 reach 分段（如西段）或未办结的交界跟进时，
   `结案归档` / `POST /api/pollution_event/{id}/case-close` 返回 `{ok:false}`，整案不显示已结案。
6. 「下一笔处置」核对（`核对交界` 动作或 `/reconcile-junction`）逐份评估
   提交、复核、覆盖交界处、结论一致与跟进直连关系：合格且最权威的一份判定
   `closer` 核销待办（默认是工作台第二入口开办、专责交界处且复核回写的新单），
   旧单补报判定 `returned`（转回东段旧单卷），条件不足的结果判定 `continued`（接续处理）。

主要 HTTP 入口（通用动作接口也支持，请求体可带 `values` 或把参数放顶层）：

```text
GET  /api/pollution-workflow/scenario                     标准场景聚合快照
POST /api/pollution-workflow/bootstrap   {"reset": true}    幂等引导 / 复位标准场景
GET  /api/pollution_event/9/workflow                     分段/凭证/跟进/日志/闸门全量状态
GET  /api/pollution_event/9/segments | /receipts | /follow-ups | /logs
POST /api/pollution_event/9/segments/{seg_id}/eliminate   值班员分段解除（签凭证）
POST /api/pollution_event/9/segments/{seg_id}/progress   推进分段处置
POST /api/pollution_event/9/case-close                   分段闸门下的整案结案
POST /api/pollution_event/9/junction/new-investigation     工作台另一入口开办新交界处调查
POST /api/pollution_event/9/reconcile-junction            下一笔处置：核对交界待办
POST /api/basin_survey/9/submit-supplement               用旧单提交交界补报
POST /api/basin_survey/{survey_id}/review                复核通过/退回并回写覆盖

# 等价的通用动作调用（action 使用中文动作名，结构化参数放 values）：
POST /api/pollution_event/9/actions   {"action":"分段解除","values":{"segment_key":"west"}}
POST /api/pollution_event/9/actions   {"action":"核对交界","values":{"operator":"值班员"}}
POST /api/basin_survey/9/actions       {"action":"提交报告","values":{"conclusion_key":"JUNCTION-CONCL-01", ...}}
POST /api/basin_survey/10/actions    {"action":"复核通过","values":{"coverage_keys":["junction"]}}
```

复验脚本（仅用 Python 标准库，按任务叙述顺序复演并断言 66 项不变量）：

```bash
cd backend
WORKBENCH_DB=/tmp/wb-verify.sqlite3 .venv/bin/uvicorn app.main:app --port 8012 &
.venv/bin/python scripts/verify_segmented_scenario.py http://127.0.0.1:8012
.venv/bin/python tests/test_segmented_workflow.py   # 引擎层 10 个测试
```

