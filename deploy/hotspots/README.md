# 热点走势服务

> **多人 AI 协同开发与上线部署 SOP**：详见同目录 [`AGENTS.md`](./AGENTS.md)（含模块与 SQLite 表全景台账、防冲突分支规范、自动化测试门禁、本机一键预览 `dev_preview.py` 及生产环境热备/增量发布/回滚命令）。

服务启动后采集当前小时，随后每小时采集一次。每份快照保存各平台前 30 名、原榜标题、来源链接、快照时间和采集状态。Grok 可指定事件的起止时间，跨小时、跨天分页读取。停机时段在走势中显示为空缺。

## 腾讯云部署

进入 `deploy/hotspots`，将 `.env.example` 复制为 `.env`，填入公网 IP 或域名，并分别用 `openssl rand -hex 32` 生成读写令牌。将 `.env` 权限设置为 `600`，再运行 `docker compose up -d --build`。读取令牌用于页面和 GET 接口，写入令牌用于 POST 接口。

Compose 将应用绑定到 `127.0.0.1:17862`，Caddy 使用服务器的 TCP 443 提供 HTTPS 和自动续证。确保腾讯云实例防火墙放行 TCP 443。IP 地址使用 Let’s Encrypt 的短期证书配置。SQLite 存放在 Compose 的 `sqlite` 卷中，更新镜像或重启容器时保留数据库。维护时可使用 `sqlite3` 的在线 `.backup` 命令。

若镜像构建时 PyPI 连接较慢，可在 `.env` 设置 `HOTSPOT_PIP_INDEX_URL`，或将适配服务器的依赖 wheel 放到 `wheels/` 后离线构建。

## 数据来源

| 平台 | 采集路径 |
| --- | --- |
| 百度、抖音、今日头条、知乎 | 平台公开榜单接口直取 |
| 微博 | NewsNow 转接，可通过 `EASEL_NEWSNOW_URL` 指向自托管实例 |
| 小红书 | 第三方快照，按实际采集状态展示 |

只有数据时间在当次采集前约 15 分钟内的榜单会保存名次。获取失败或快照过期时，小时快照会记录平台状态。各平台提供的摘要和标题用于定位线索，接口保留原文链接供推理时回查。

## Grok 调用

接口描述见服务的 `/docs` 或 `/openapi.json`。外部采集与 Grok 接口使用 `Authorization: Bearer <令牌>`。

工作台使用个人账号。首次部署后在服务器运行
`docker compose exec -T app python -m easel.trends.desk_admin admin 管理员`，
用返回的一次性邀请激活管理员。将 `.env` 的 `HOTSPOT_TEAM_OWNER_USERNAME` 设为指定负责人的实际登录账号。只有该账号可以从「成员管理」生成邀请、查看登录报表和最近 100 条登录事件。邀请 48 小时有效，受邀成员激活时设置自己的密码。运营与管理员可以查看团队选题、导入表现和审核案例。

登录报表支持 `GET /api/v1/desk/login-report?days=7`（可用 7、14、30），按北京时间统计。登录日以成功登录或激活进入工作台为准，同日去重。每个人的登录次数与最近登录另列。频率按统计周期内已有记录覆盖的天数分层，高频至少一半，中频至少四分之一，其中一天内多次登录仍只算一个登录日。

首页选择热点后，可在「话题趋势」和「选题方向」之间切换。在 Grok 切入点或预设方向上点击「认领」，选择本人名下正在使用的发布账号及内容类型。认领会进入「创作与复盘」，通过该选题登记作品时，平台会自动带入发布账号与认领时选择的内容类型。

认领使用个人登录会话。`PUT /api/v1/desk/claims` 接收 `option_id`、`publishing_account_id` 和 `content_type`，内容类型为 `image_text`（图文）、`video_monologue`（视频-口播）、`video_interview`（视频-访谈）。Grok 切入点同时提供 `run_id` 与 `result_index`，预设方向提供 `topic_id`、`snapshot_id` 与 `track`。同一用户重复提交同一方向会更新原认领。`GET /api/v1/desk/claims?topic_id=…&track=health` 查询当前登录人的该话题认领。

Grok 的榜单及推理接口继续使用原有 Bearer Token。去重时可增加读取
`GET /api/v1/desk/selection-history?track=health`、`?track=ai` 或 `?track=insurance`，
用读令牌查询新版选题记录。这两个地址只返回选题内容和来源。
要开启工作台的 Grok 草稿生成，在服务端同时配置 `XAI_API_KEY` 和
`HOTSPOT_XAI_MODEL`。模板草稿支持输出口播和系列分镜，可引用已审核案例。

表现数据支持手工登记或 CSV。表头为
`publication_id,day,views,likes,comments,saves,shares`。
`day` 取 1、3 或 7，指标可以留空。作品编号显示在发布卡片上。

右上角「账号管理」支持成员登记自己的抖音、小红书和微信视频号账号。团队成员登录后可以查看全部团队账号，资料由登记人维护。登记时填写名称、定位和平台账号标识或主页分享链接，也可多选目标人群。账号列表接口为 `GET /api/v1/desk/publishing-accounts?scope=team`，查看本人账号时使用 `scope=mine`。列表返回人群选项 `audience_tree`。使用 `POST` 登记，使用 `PUT /api/v1/desk/publishing-accounts/{id}` 更新并提交当前记录的 `revision`。目标人群可通过 `audience_ids` 保存或清空。平台标识和主页链接可作为后续关联作品或接入授权数据的依据。

### 小红书笔记采集

在同一个 Chrome 用户配置中登录热点工作台和小红书创作者后台。打开小红书的数据分析页，等待列表加载后点击工具栏上的「笔记数据采集」图标。插件只处理当前页面已收到的笔记列表响应。绿标数字表示工作台接收的篇数，失败时把鼠标移到图标上查看原因。安装或更新后请先刷新该数据分析页。

插件向 `POST /api/v1/collectors/xiaohongshu/note-batches` 提交 v1.0 采集数据，使用 Chrome 自带的工作台会话和等于 `batch_id` 的 `Idempotency-Key`。服务端限本扩展来源，并校验工作台登录人与小红书账号归属。首次匹配时使用已登记的个人主页长链接或稳定账号 ID。对同一响应再次点击返回原回执。每次上传保留采集时间、指标原文、数值和当前页范围，缺失指标保留空值。

通过「账号管理 → 账号详情」查看笔记明细和同步趋势。小红书账号详情含同步批次、笔记指标和已匹配的热点、切入点、内容类型及投流记录。详情链接可分享给已登录的团队成员，仅自己可见的笔记及其指标只对登记人展示。

**矩阵数据看板 → 数据漏斗**

运营和管理员可在「数据漏斗」查看四平台已登记在用账号，点击机构、平台、账号可逐级查看作品。总部可查看全国和各机构，分支仅限本机构。漏斗始终排除仅本人可见的作品，视频号 MCN 作者汇总不计入作品数据。

- 按北京时间的作品发布日期筛选。「上周」指上个周一至周日，「上月」指上个自然月。数字是作品截至最近同步的累计值。同一发布周期的后续查询可能变化，需留档时点击「导出经营报告」复制简报或下载 CSV。
- 共同互动仅合计点赞、评论、分享，三个字段都有效才计入。曝光、观看、共同互动、作品涨粉各自标明有效作品覆盖率。观看曝光比、共同互动率、千次观看涨粉只用两项指标齐全的作品，先汇总再相除。账号净增粉单独取期内首末日快照之差，至少需要两个有记录的日期。
- 插件缺失字段可用相同账号、相同作品 ID 的创作者报表补充。新报表缺少真实发布日期的作品不计入发布期。旧报表沿用存储日期，无法确认的零值按缺失处理，建议重新导入带作品 ID、发布时间和完整指标的报表。首次启动会为作品表自动添加可空的有效字段记录，不需要手动迁移。
- 查询接口为 `GET /api/v1/desk/matrix-dashboard/funnel`，追加 `/details` 获取分页明细，追加 `/export` 获取简报和带 BOM 的 CSV。均支持 `org`、`platform`、`content_type`、`account_id` 和 `time_range=1d|7d|30d|90d|last_week|last_month|custom`，默认近 30 天，自定义时传 `start_date` 和 `end_date`。明细支持 `dimension=account|content`、`offset`、`limit`，默认每页 50 条，上限 200 条。

**漏斗 V2 的衰减与诊断**

- 选择「曝光 → 观看」「观看 → 互动」「互动 → 涨粉」查看配对数量比和衰减率。衰减率等于 100% 减数量比。互动和涨粉之间没有用户级跟踪，三个环节的样本也可能不同，不能直接连乘。「观看 → 涨粉」单独作为辅助指标。缺字段、分母为零、净掉粉或下游量高于上游量的环节不显示衰减率。
- 上期为紧邻的等长周期，「上月」与前一自然月对照。比较同平台、同载体的作品，按本期上游量加权。参考组成不完整时不对整段强行比较，估算缺口只使用有参考的部分。上期缺失时用当前权限内的同类账号中位数。机构和账号对照剔除自身，全国参考至少需四个有效账号。不同发布批次的累计观察时长可能不同。
- 至少 5 篇有效作品且配对覆盖率达到 50% 才评估。仅有过期数据时先补同步。环比变化显示百分点，预警使用相对变化。相对上期下降至少 20% 且低于同类至少 15% 标为重点优化，相对下降至少 10% 或低于同类至少 15% 标为需要关注。无预警且相对提升至少 10% 标为表现改善。规则集中在 `funnel_diagnosis.Rules`。
- 估算缺口取上游量乘参考比例减实际下游量。仅正缺口参与贡献分配，负值单独列为超出参考量。问题作品按估算正缺口排序，标杆按上游量不低于组内中位数的作品转化效率排序，每组各取前 5 篇。建议为需验证的假设，不调用外部模型。
- `GET /api/v1/desk/matrix-dashboard/funnel/diagnosis` 复用总览筛选参数，另传 `stage=exposure_view|view_interaction|interaction_follow|view_follow`、`dimension=org|platform|account|content`、`offset` 和 `limit`（默认 25，上限 200）。`/funnel/export` 可传相同的环节和维度来指定简报归因视角。

左侧栏「账户数据一览」与「热点分配一览」面向团队统一看盘与每日选题排期：
- **账户数据一览**（`GET /api/v1/desk/accounts-overview?days=7|30`、`GET /api/v1/desk/accounts-overview/{id}/notes?days=7|30`）：同屏展示在用小红书账号的总账号数、发帖、曝光、观看、平均封面点击率、点赞、评论、收藏、分享、涨粉与共享时间轴走势；点击账号行查看该账号笔记明细及近 7/30 日多日观测观看走势（单次快照如实标注，仅自己可见笔记仍只对登记人展示）。
- **热点分配一览**（`GET /api/v1/desk/dispatch?day=today|yesterday`）：顶部展示当日实时热点池与同题防撞车核对（运营与管理员可通过 `PUT /api/v1/desk/dispatch/topics/{topic_id}/pool` 调整实时/常青分类或淘汰，并通过 `POST /api/v1/desk/dispatch/refresh` 刷新推荐）；下方按账号展示每日 Top 3 推荐选题（实时优先，不足自动从常青池补位），支持一键采纳或通过 `POST /api/v1/desk/dispatch/items/{id}/draft` 直接认领并生成初稿进入「创作与复盘」。

`GET /api/v1/desk/publishing-accounts/{id}` 获取账号档案，`GET /api/v1/desk/publishing-accounts/{id}/notes` 获取每条笔记最近一次采集的指标和归因，`GET /api/v1/desk/publishing-accounts/{id}/sync-trend` 获取最近 60 批可见同步数据（可用 `limit` 调整至 100）。同步趋势按云端接收时间 `received_at` 排列，保留插件采集时间 `captured_at`。同一 `sample_key` 表示同一批范围内的笔记集合相同。相邻同步在笔记集合相同且采集时间未倒序时可比较差值。点击笔记进入单篇趋势，接口 `GET /api/v1/desk/publishing-accounts/{id}/notes/{note_id}/observations?order=sync` 返回最近 100 次同步观察。

「账号管理」中的「三维矩阵知识库」按 IP 大类、内容特征和经营目的维护创作路径。运营和管理员可以新增、编辑并保存，代理人可以在 Grok 切入点的「归属矩阵」登记路径。登记会保存当时的配置和登记人，创作草稿使用该成员最近登记的路径。

Grok 用现有读令牌访问 `GET /api/v1/desk/matrix/reference?track=health`。响应中的 `catalog.planning` 包含 `ips`、`contents`、`goals` 和 `paths`，兼容原有 IP、方向和栏目字段。个人会话使用 `GET /api/v1/desk/matrix/catalog?track=health` 读取配置。运营用 `PUT` 保存同一返回结构中的 `revision` 和 `catalog`。切入点登记接口为 `POST /api/v1/desk/matrix/assignments/{run_id}/{result_index}`，三维路径填写 `path_id` 和所选配置的 `revision`。

| 方法与路径 | 权限 | 用途 |
| --- | --- | --- |
| `GET /api/v1/hotspots` | 读 | 按 `start`、`end` 查询各平台的前 30 名。可用 `topic_id`、`platform` 筛选，支持 `format=md` |
| `GET /api/v1/topics/{topic_id}/trajectory` | 读 | 指定事件窗口内，逐小时、逐平台查看该话题的名次与缺失状态 |
| `POST /api/v1/inferences` | 写 | 写入一次 Grok 筛选，支持安全重试 |
| `GET /api/v1/inferences?limit=20` | 读 | 查询筛选结果，可按 `track`、`run_id` 或 `snapshot_id` 过滤 |
| `GET /api/v1/spotlight/{snapshot_id}` | 读 | 跨平台推荐，可按 `track` 选择赛道，含 Grok 匹配方向、热度分、名次和最后上榜时间 |
| `GET /api/v1/selections` | 读 | 查询历史已选切入点，可用 `track`、`direction`、`topic_id` 筛选，并用 `next_before` 翻页 |
| `PUT /api/v1/selections/{run_id}/{result_index}` | 写 | 保存或取消某条切入点的选取标记。请求体使用 `{"selected":true}` 或 `{"selected":false}` |
| `GET /api/v1/storage` | 读 | SQLite 占用、磁盘可用空间、日增估算及最近 24 份快照的记录数 |

窗口按快照的 `scheduled_at` 筛选，包含起点并排除终点。传入带时区的 ISO 8601 时间，例如 `start=2026-11-20T00:00:00Z&end=2026-11-25T00:00:00Z`。也可用 `hours=72` 指定相对窗口。两类参数分别使用。省略窗口时榜单默认最近 6 小时，走势默认最近 24 小时。

跨平台推荐根据标题和 Grok 选题匹配热点。`track=health` 返回健康生活、健康运动，`track=ai` 返回 AI 选题，`track=insurance` 返回「健康保险职业人」。`/inferences`、`/spotlight`、`/selections` 和个人选题、备注、矩阵接口支持第三个赛道。`/spotlight` 省略 `track` 时沿用健康和保险候选优先的全榜列表。浏览历史快照时，只采用证据时间在所选快照或更早的角度。赛道内按 `heat_score` 从高到低排序，分数结合平台覆盖、名次和连续小时内的名次变化。Grok 匹配的历史话题用 `in_board: false` 和 `last_seen_at` 标记，热度分以 6 小时为半衰期递减。

Grok 写入保险选题时使用 `results[].direction="health_insurance"`，并传入 `results[].category`，可填「少儿保险」「成人保险」「理赔案例」「新政解读」，或使用对应的 `child_insurance`、`adult_insurance`、`claim_case`、`policy_update`。读取时 `category` 返回中文。旧批次原始内容保留，可根据已有标签和线索显示细分。新 AI 选题使用 `direction="ai_content"`，可选填 AI 科普、讲解、工具、产业、生活的现有分类值（例如 `AI工具`）。

榜单默认每页 24 个快照，走势默认每页 168 个小时。收到 `next_before` 后，用同一窗口、相同筛选条件以及 `before=<next_before>` 请求上一页。Markdown 会在报告里列出下一页游标，也会返回 `X-Next-Before` 响应头。直到游标为空，即已读完请求窗口。

写回时使用查询返回的 `snapshot.id`、`item.topic_id`、`platform` 和 `item.rank`。以下数值仅演示字段位置。

```json
{
  "run_id": "grok-20261124-2200",
  "model": "grok",
  "snapshot_ids": [1795528800],
  "summary": "根据小时榜单筛选健康保险和健康生活选题。",
  "results": [
    {
      "topic_id": 42,
      "direction": "healthy_living",
      "relevance": 0.92,
      "reason": "话题与健康生活相关，且在百度榜单中有可回查的来源。",
      "angle": "核对热榜说法的来源，整理读者可以核查的信息。",
      "evidence": [{"snapshot_id": 1795528800, "platform": "baidu", "rank": 5}]
    }
  ]
}
```

`direction` 可取 `health_insurance`、`healthy_living`、`healthy_sports`、`ai_content` 或 `other`。AI 切入点使用 `ai_content`，可在 `angle` 或 `reason` 标记【AI科普】【AI讲解】【AI工具】【AI产业】【AI生活】之一。旧批次里的 `other` 条目有这些标记时也归入 AI 赛道。查询结果中的 `track` 和 `category` 提供赛道与 AI 分类，`direction` 保留原始写入值。

一个热点有多个切入点时，在 `results` 中重复 `topic_id`，每条填写各自的 `angle`。允许提交空的 `results`。第一次提交返回 `201`。同一 `run_id` 和相同内容重试返回 `200`。同一 `run_id` 对应不同内容或上榜证据无法核对时返回 `409`。

Grok 生成新角度前可先读 `/api/v1/selections?track=ai` 或 `/api/v1/selections?track=health`，比较返回项里的 `angle`、`topic_title`、`direction` 和 `selected_at`，识别不同热点下重复出现的切入点。继续翻页时传入 `before=<next_before>`。`result_index` 从 1 开始，始终对应原推理批次中的切入点顺序。

容量页按数据库、WAL 和共享内存的当前合计占用除以已完成快照数，折算每 24 次采集的增长量。初期固定开销占比高，读数会逐步稳定。磁盘剩余低于 5 GiB 或 15% 时标注空间偏低，历史保留在 SQLite 中。


### 抖音作品采集（扩展 0.3.0，待真实页面联调）

扩展目录为 `deploy/hotspots/xhs_extension`。在原小红书功能基础上新增抖音作品管理页的被动响应采集。
配套部署必须同时更新服务端与 Caddy；接口为 `POST /api/v1/collectors/douyin/note-batches`，限 2 MB / 100 条，沿用固定扩展来源、个人会话与批次幂等键。
账号仅匹配登录人本人名下的在用抖音账号，使用个人主页长链接中的 sec_uid 或数字 UID（不是自定义抖音号）。
在「矩阵数据看板」筛选抖音查看作品。私密或可见性不明的作品仅持有人可见，原始批次保留空指标与历史观察；小红书专用一览表不纳入抖音。
插件当前上传主机仍为 `https://124.221.86.114`，仅登录域名不会自动共享 IP 的会话。
接口依据、限制、安装及真实账号验收步骤见 `xhs_extension/DOUYIN.md`。本次仅完成代码与合成测试，未部署生产、未上传真实作品。

新增测试：`PYTHONPATH=. pytest tests/test_hotspot_douyin_ingest.py -q`；插件使用 Node.js 20+：`node --test deploy/hotspots/xhs_extension/tests/extension.test.mjs`。
