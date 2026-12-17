# ExamDesk · 岗位雷达

在本机导入和查询国考、省考、事业单位和国企岗位，支持多条件筛选、智能选岗、订阅提醒、收藏、详情、Excel 导出和考试日历。参阅[使用指南](docs/README.md)和[目录说明](design/architecture.md#12-项目目录)。

## 启动

在项目根目录运行。旧版升级后先同步依赖并执行 `init-db`，更新数据库结构和来源配置，保留已有岗位、收藏和采集进度。前端由 FastAPI 直接提供，无需单独构建。

```bash
uv sync --locked
uv run python -m app.cli init-db
uv run uvicorn app.main:app --reload
```

Windows 可将上面的最后一条启动命令换为 `uv run python scripts/start_limited.py`。该脚本使用 Windows 作业对象，将本次服务及其采集进程的 CPU 硬上限设为整机的 25%，检查失败时停止启动。普通 uvicorn 命令和独立运行的 CLI 不受这个启动器限制。

打开 <http://127.0.0.1:8000> 使用岗位查询页面；<http://127.0.0.1:8000/docs> 是接口文档。

服务启动后默认采集下列官方来源和第三方公开目录。「系统状态」可展开查看省考、事业单位、国企及央企已收录的省级地区。应用按单机单进程设计，没有账号鉴权，请只在本机运行。

## 智能选岗与订阅提醒

0.11 版新增本地报考档案，按学历、专业、年龄、毕业年份、政治面貌、身份和基层工作年限筛选在报及即将报名的岗位。结果显示判断依据与待核对项。打开「订阅提醒」可管理新岗位、报名开始前和截止前的提醒。浏览器桌面通知需主动授权并保持页面打开。详见[使用指南](docs/README.md#智能选岗与订阅提醒)。

## 自动采集岗位

0.12 版共配置 62 个来源，默认启用 60 个（含指定批次和手动同步）。升级后执行 `uv run python -m app.cli init-db` 同步来源配置，重启服务。保留原有来源键、岗位和收藏。

| 新增自动发现入口 | 来源键 | 默认检查间隔 |
| --- | --- | --- |
| 闽侯县教育局、射阳县政府教师招聘 | `minhou_teachers`、`sheyang_teachers` | 6 小时 |
| 盐城市卫健委、常熟市教育系统、湛江市卫生和教育系统 | `yancheng_health`、`changshu_education`、`zhanjiang_hiring` | 6 小时 |
| 盐城市人社局和市国资委博士招聘，按单位性质分别采集事业单位、地方国企 | `yancheng_doctors`、`yancheng_companies` | 6 小时 |
| [浙江工商大学](https://jyw.zjgsu.edu.cn/career/zpxx/zpxx)、[香港中文大学（深圳）](https://career.cuhk.edu.cn/job/search)的全职国企职位 | `zjgsu_soe`、`cuhk_soe` | 12 小时 |

原先只复查指定公告的 6 个来源现每 12 小时查找同类新批次，同时保留原公告链接。包括山南市人社局发布的[面向西藏籍高校毕业生的央企专项](https://rsj.shannan.gov.cn/xwzx/zpxx/202605/t20260522_169861.html)、盐城国企青年人才引进、盐城交投、赣榆农业发展集团、广州增城事业单位和射阳卫健系统。来源键中的年份为兼容旧数据保留。

高校就业平台按单位名单和可用的单位性质字段区分央企、地方国企，无法确认的跳过。平台截止日期用于推定在招状态，实际网申时间请核对用人单位公告。福建高层次人才岗位可能提前招满。盐城博士招聘中标明开考即停止报名的岗位归为待核实，不计入在报数量。

### 高校就业平台扩容

0.11 版增加浙江大学和燕山大学的事业单位职位入口（来源键分别为 `zju_institution` 和 `ysu_institution`），每 12 小时检查一次。按平台单位性质和单位名单筛选公立学校、医院及其他事业单位，未核实单位跳过。岗位可能为合同制。两个平台的国企栏目也增加了可识别的央企子公司和地方国企。

高校职位只在主题明确标出单一毕业届别时提取届别，标注判断依据。燕山大学每个栏目每轮最多查看 3 份职位详情，分轮补录明确的专业要求。浙江大学使用职位列表和单位专页。任一高校栏目遇到访问限制时，同平台的两个栏目一并暂停。

### 央企和地方国企

0.10 版新增 5 个入口，默认每 12 小时检查一次。升级后执行 `uv run python -m app.cli init-db` 同步来源，重启服务即可按配置采集。已有岗位和收藏保留。

| 来源 | 来源键 | 采集范围 |
| --- | --- | --- |
| [浙江大学就业服务平台](https://www.career.zju.edu.cn/jyxt/sczp/zpztgl/cxZpztList.zf) | `zju_soe` | 用人单位发布的国企职位 |
| [燕山大学就业服务平台](https://job.ysu.edu.cn/jyxt/sczp/zpztgl/cxZpztList.zf) | `ysu_soe` | 用人单位发布的国企职位 |
| [惠阳城投集团](https://www.hzhyct.com/joinudic) | `huiyang_urban` | 同页多个批次的报名时间与岗位附件 |
| [四川省国资委](https://gzw.sc.gov.cn/scsgzw/CU230408/cu_list.shtml) | `sichuan_soe` | 四川港投所属企业的公开招聘和校园招聘 |
| [中建二局](https://2bur.cscec.com/zyfz6/zpxx6/) | `cscec_second` | 有明确投递期限和岗位明细的招聘启事，排除已识别的内部招聘 |

系统状态页将高校就业平台单独统计。平台按单位性质筛选国有企业，每轮最多读取 24 页，每页 50 条。按企业名称、岗位、学历、投递截止日合并两站重复记录。每轮轮换查看最多 8 个单位专页，补充人数和工作地点，未提供的字段留空。单位归属依据平台标签和已识别的企业名称判断，缺少央企标签的单位不会自动归为地方国企。

高校职位优先按招聘主题中可识别的网申时间判断，截止时间取公告和平台中较早的时间。仅有平台截止日期时，系统按已发布且未过期推定正在受理，报名开始时间留空。企业网申可能更早关闭，部分职位只面向特定毕业生，请核对企业原文。企业或国资委公告给出报名起止时间时，系统按北京时间区分即将报名、正在报名和已截止。仅有图片的岗位表需要查看原公告。

### 正在报名和即将报名

0.9 版新增下列 9 个官方栏目，默认每 6 小时从列表发现新公告。先读取报名时间，排除已截止和无法判断的公告，再下载 Excel 或 Word（.docx）岗位表。上海部分公告直接从正文的岗位及人数段落提取。栏目只处理符合标题和表格规则的公开信息，部分岗位的专业限制另见公告附件。

| 官方栏目 | 来源键 | 每轮上限 |
| --- | --- | --- |
| [广州市荔湾区政府](https://www.lw.gov.cn/ywdt/lwzp/) | `liwan_teachers` | 10 份事业编制教师公告 |
| [东莞市教育局](https://edu.dg.gov.cn/jyzx/gsgg/) | `dongguan_teachers` | 10 份事业编制教师公告 |
| [青岛市人社局](https://hrss.qingdao.gov.cn/ztzl_47/sydwzp_47/zpjz_47/) | `qingdao_hiring` | 10 份事业单位招聘公告 |
| [江苏省人社厅](https://jshrss.jiangsu.gov.cn/col/col78506/index.html) | `jiangsu_hiring` | 12 份省属院校招聘公告 |
| [上海市人社局](https://rsj.sh.gov.cn/tzpgg_17408/) | `shanghai_hiring` | 18 份事业单位招聘公告 |
| [重庆市国资委](https://gzw.cq.gov.cn/gqzp/index.html) | `chongqing_soe` | 12 份国企招聘公告 |
| [福州市鼓楼区政府](https://www.gl.gov.cn/xjwz/zwgkml/zdlyxxgk/gyqy/gyqyzp/) | `gulou_soe` | 10 份国企招聘公告 |
| [汕头市国资委](https://www.shantou.gov.cn/gzw/zwgk/tzgg/) | `shantou_soe` | 10 份国企招聘公告 |
| [中国建筑发展有限公司](https://cscdc.cscec.com/rlzy/shzpp/) | `cscec_development` | 6 份社会招聘公告 |

「系统状态」按类别和来源分别显示正在报名和即将报名的岗位数，统计与岗位查询使用同一套时间判断。每个职位计一条，报名按北京时间计算。只给截止时间的公告，须已发布且有投递说明，才推定正在受理。此时开始时间留空，岗位详情标注推定依据。招满即止的岗位可能提前关闭，投递前请核对原公告。

### 事业单位与国企批量采集

0.8 版增加 24 个官方采集入口。点击「系统状态」的类别，可以分别查看官方和第三方岗位数量。统计按职位记录计算，一个职位可以招聘多人。岗位库包含已经截止的批次，查询在招岗位时请选择「正在报名」。

| 定期检查的官方栏目 | 来源键 | 每轮上限 |
| --- | --- | --- |
| [福建省人社厅](https://rst.fujian.gov.cn/zw/ztzl/zxzt/sydwrczp/gccrczpfa/) | `fujian_talent` | 最多 70 份高校、医院、科研院所等高层次人才方案，解析正文表格或 Excel 附件 |
| [江苏省人社厅](https://jshrss.jiangsu.gov.cn/col/col93343/index.html) | `jiangsu_institution` | 3 份省属事业单位统一招聘公告 |
| [吉林省国资委](https://gzw.jl.gov.cn/gqdt/qyzp/) | `jilin_soe` | 3 份监管企业集中招聘公告，含社会招聘和毕业生岗位 |
| [苏州市国资委](https://guozw.suzhou.gov.cn/gzw/ggl/list.shtml) | `suzhou_soe` | 3 份市属国企紧缺人才需求目录 |
| [淮安市国资委](https://gzw.huaian.gov.cn/col/14916_612632/index.html) | `huaian_soe` | 3 份市属企业分批招聘公告 |

上述栏目每天检查一次。另有 13 个事业单位及国企指定批次按天或按周复查原公告及附件。指定批次只跟踪已有链接的更新，下一年度需要接入新公告。各批次原文链接、间隔和来源键见[来源配置](config/sources.yaml)。

| 指定批次 | 覆盖内容 |
| --- | --- |
| 事业单位 | 广东全省、湖北省直、鄂州、平顶山、洛阳、汉中、广安、阿坝州、南京教育系统、淄博卫健系统 |
| 地方国企 | 阜宁、阿坝州、北京怀柔管培生 |

### 其他官方栏目

| 官方栏目 | 命令行来源键 | 间隔 | 每轮范围 |
| --- | --- | --- | --- |
| [北京市公务员招考](https://www.beijing.gov.cn/gongkai/rsxx/gwyzk/index.html) | `beijing_exam` | 24 小时 | 最新年度招考简章，含各类职位表 |
| [湖南红星网](https://www.hxw.gov.cn/) | `hunan_exam` | 24 小时 | 首页考试录用公务员专题的招录职位表 |
| [南阳市政府](https://www.nanyang.gov.cn/2026/01-06/1369249.html) | `henan_exam_2026` | 7 天 | 河南省 2026 年考录公告的全省职位表 |
| [华容区政府](https://www.hbhr.gov.cn/hrqxxgk/xxgkml/gwyzk/202601/t20260113_745973.html) | `hubei_exam_2026` | 7 天 | 湖北省 2026 年省市县乡招考职位表 |
| [北京市人社局](https://rsj.beijing.gov.cn/xxgk/gkzp/) | `beijing_institution` | 6 小时 | 最近 3 页最多 36 条公开招聘公告，翻页后只处理报名尚未截止的岗位表 |
| [石家庄市国资委](https://gzw.sjz.gov.cn/) | `shijiazhuang_soe` | 12 小时 | 首页最多 3 条市属国企公开招聘公告，含多份岗位表 |
| [中国诚通](https://www.cctgroup.com.cn/cctgroup/rlzy/rczp/index.html) | `chengtong_hq` | 12 小时 | 最多 2 条总部公开招聘公告中的岗位职责和任职资格 |

### 第三方公开目录

| 第三方公开目录 | 命令行来源键 | 间隔 | 采集范围 |
| --- | --- | --- | --- |
| [粉笔省考](https://www.fenbi.com/page/positions-exams/1) | `directory_exam` | 3 小时 | 各地最新年度考试，跳过已有官方岗位的省份和年度组合 |
| [粉笔事业单位](https://www.fenbi.com/page/positions-exams/4) | `directory_institution` | 3 小时 | 事业单位及学校、医院等相关招聘 |
| [粉笔国企](https://www.fenbi.com/page/positions-exams/9) | `directory_soe` | 3 小时 | 企业招聘线索，归入「国企目录（待核实）」 |

目录面向内地 31 个省级地区，每轮每类最多处理 31 个地区，每地读取一页职位，依次轮换批次、城市和页码。程序逐页保存进度，后续到期时继续。各目录请求间隔至少 3 秒，首轮可能需要十多分钟。聚合目录仅用于发现岗位，招聘资格、单位性质和报名时间请核对招聘单位原文。只需官方来源时，在配置中关闭三个 `directory_` 来源并重新执行 `init-db`。

后台每分钟检查一次到期来源，按顺序采集。最近一次尝试的时间保存在数据库中，重启后仍按间隔执行。关闭服务后自动采集停止。若需关闭后台联网，在项目根目录 `.env` 中设置 `EXAM_FINDING_AUTO_COLLECT=false` 并重启。可在 [来源配置](config/sources.yaml) 修改 `enabled`、`interval_minutes` 和 `crawl_policy.max_items` 后重新执行 `init-db`。

也可在服务关闭时运行以下命令。第一条检查到期来源，第二条只读试跑指定来源，不写入岗位或采集日志。

```bash
uv run python -m app.cli collect-due
uv run python -m app.cli run-source beijing_institution --max-items 2 --dry-run
```

采集器检查 robots.txt，限制请求频率、域名和响应大小。遇到访问校验或拒绝访问会暂停相应来源，粉笔三个目录共用暂停状态。其他站点继续运行。官方公告及其附件、第三方表格提取的职位字段以 JSON 快照保存到本机。采集范围受栏目、公告格式和附件可用性限制，可用「导入岗位」补充其他来源，详见[使用指南](docs/README.md#导入岗位)。

## 当前接口

- 访问 `/api/profile` 读写或清除档案，`/api/recommendations` 查询匹配结果，`/api/recommendations/export` 导出匹配岗位。
- `/api/subscriptions` 管理订阅，`/api/alerts` 查看提醒，`/api/alerts/check` 触发本机检查，`/api/alerts/read` 标记已读。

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

## 国考主公告与职位表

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
