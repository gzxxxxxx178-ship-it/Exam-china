# ExamDesk · 岗位雷达

在本机导入和查询国考、省考、事业单位和国企岗位，支持多条件筛选、收藏、详情、Excel 导出和考试日历。参阅[使用指南](docs/README.md)和[目录说明](design/architecture.md#12-项目目录)。

## 启动

在项目根目录运行。旧版升级后先同步依赖并执行 `init-db`，为已有岗位添加收藏字段，保留原有数据路径。前端由 FastAPI 直接提供，无需单独构建。

```bash
uv sync --locked
uv run python -m app.cli init-db
uv run uvicorn app.main:app --reload
```

打开 <http://127.0.0.1:8000> 使用岗位查询页面；<http://127.0.0.1:8000/docs> 是接口文档。

首次使用请点击「导入岗位」。可以下载通用 Excel 模板填写岗位，也可以选择国考 XLS 或江西科晨单页 PDF。页面先预览差异，确认后才写入岗位库。详见[文件要求和更新规则](docs/README.md#导入岗位)。应用按单机单进程设计，没有账号鉴权，请只在本机运行。

## 当前接口

- `GET /health`：服务和数据库状态；
- `GET /api/divisions`：行政区划级联数据；
- `GET /api/location-options`：按已导入岗位生成省市筛选项；
- `GET /api/positions` 支持省市、年度、类别、状态、学历、专业、政治面貌、身份、收藏和关键词组合筛选。
- `GET /api/positions/summary` 返回岗位总数、收藏数和年度选项。
- `GET /api/positions/{id}` 提供完整岗位详情和原文链接。
- `PUT /api/positions/{id}/favorite` 接收 `{"is_favorite": true}` 或 `false`。
- `GET /api/positions/export` 下载符合相同条件的全部岗位。
- `GET /api/imports/template` 下载通用岗位表。
- `POST /api/imports/preview` 接收表单文件 `file` 和 JSON 字符串 `options`，返回预览结果和 `token`。向 `POST /api/imports/confirm` 重新提交相同文件、参数和令牌以确认导入。重启服务后需要重新预览。
- `POST /api/imports/national-announcement` 需要请求头 `X-ExamDesk-Action: sync`，仅同步国考主公告。
- `GET /api/events/calendar` 按批次展示已知日程。
- `GET /api/batches`：招聘批次列表；
- `GET /api/batches/{id}`：批次详情和考试时间线；
- `GET /api/sources/coverage`：来源接入和采集健康状态。
- `GET /api/crawl-runs`：采集运行记录与失败原因。

`config/divisions.csv` 目前只包含用于验证层级筛选的少量样例。接入真实来源前，应从民政部门或其他权威发布渠道导入完整且带版本日期的 GB/T 2260 数据，禁止把非权威网络列表直接标记为官方区划数据。

数据库结构由 Alembic 管理；`init-db` 会先升级到最新结构，再幂等导入行政区划样例和来源配置。

当前关键词查询是字段级匹配；中文二元词 FTS5 索引将在真实岗位解析流程接入后建立，避免先生成与最终规范化字段不一致的索引。

## M1 采集

先初始化配置，再进行只读试跑：

```bash
uv run python -m app.cli init-db
uv run python -m app.cli run-source national_civil_service --max-items 3 --dry-run
```

确认解析正常后写入本地数据库：

```bash
uv run python -m app.cli run-source national_civil_service --max-items 20
```

国家公务员局职位附件的网页下载流程带图形验证码，系统不会绕过该限制。请人工从官方网站下载 `.xls` 文件，然后先只读试跑：

```bash
uv run python -m app.cli import-national-exam "/绝对路径/招考简章.xls" --dry-run
```

核对记录数、招录人数和未识别地点后，再正式导入：

```bash
uv run python -m app.cli import-national-exam "/绝对路径/招考简章.xls"
```

导入前须先正式采集对应年度的公告。导入器从 XLS 文件名、工作表名和表头上方的标题识别考试年度，忽略岗位备注中的毕业年份。年度冲突或批次缺失会停止导入。文件没有年度时，从 `GET /api/batches` 取得对应批次的 `source_batch_id`，手工指定，例如：

```bash
uv run python -m app.cli import-national-exam "招考简章.xls" --batch-source-id national-civil-service-2027 --dry-run
```

导入器以批次内的“部门代码 + 职位代码”作为来源唯一键，重复执行不会重复写入。源文件会按 SHA-256 留存到本地原始数据目录，原始下载文件不会被修改。

更新旧数据库时，重新运行上面的正式采集命令可用新版解析器补录报名时间。岗位和批次接口按查询时刻计算报名状态，开始前为 UPCOMING，开始至截止时刻（含）为 OPEN，超过截止时刻为 CLOSED。已确认的考试、面试、录用、取消等状态优先。API 时间按 UTC 返回，换算为北京时间需加 8 小时。

## 国家电网来源状态

截至 2026-09-15，国家电网有限公司人力资源招聘平台的公开首页对低频 HTTP 请求返回 `412` 访问校验页。项目已将该来源保持为暂停状态，并在页面“来源状态”中明确显示；不会绕过登录、验证码或反自动化措施。后续如提供允许自动访问的官方公告入口，或导入人工下载的官方公告/岗位表，可继续接入。

对于人工下载的国家电网体系单位招聘需求 PDF，可使用：

```bash
uv run python -m app.cli import-state-grid-pdf "/绝对路径/招聘需求.pdf" --dry-run
uv run python -m app.cli import-state-grid-pdf "/绝对路径/招聘需求.pdf"
```

当前支持江西科晨的单页四列模板。同一批次内按单位、工作城市、专业类别和学历要求区分需求，完全相同的行只导入一次，重复数见 `duplicate_rows`。重导旧文件会原地升级匹配的旧记录。源表没有职位代码，以上四项任一变动会被视为新需求，旧记录不会自动删除。显示标题由年度和专业合成，招聘人数、报名时间和截止时间保持为空。

## 测试

```bash
uv run pytest
```

Windows 也可以在项目根目录执行 `./scripts/check.ps1`，在独立数据库上检查迁移和测试。完整设计见[架构说明](design/architecture.md)。
