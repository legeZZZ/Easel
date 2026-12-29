# 热点雷达工作台：双人 AI 协同开发与部署交接规范

本文件供项目协作成员及其 AI 编程助手（Codex、Claude Code、Antigravity、Cursor 等）在每次接手开发、联调或部署前读取，确保多人多 AI 并行迭代时不撞文件、不丢上下文、不破坏生产数据。

---

## 一、双人双 AI 协作流程（防冲突约定）

1. **唯一代码真源**
   - 远端仓库：`https://github.com/legeZZZ/Easel`
   - 主干集成分支：`codex/hotspot-workbench`（所有新功能均基于该分支演进，并最终合入该分支发布）。

2. **直推主干同步机制（拉最新 → 本地验测 → 直接推送）**
   - **开工前与推送前先同步远端最新主干**：
     ```bash
     git fetch origin codex/hotspot-workbench
     git checkout codex/hotspot-workbench
     git pull --rebase origin codex/hotspot-workbench
     ```
   - **模块化隔离原则（减少合并冲突）**：
     - 新增业务模块优先拆分为独立后端路由文件（`easel/trends/<module>.py`）、独立前端脚本/样式（`easel/trends/cloud_static/<module>.js`、`<module>.css`）及独立测试文件（`tests/test_hotspot_<module>.py`）。
     - 公共入口（`easel/trends/desk_api.py`、`easel/trends/cloud_static/index.html`、`dashboard.js`、`publishing-accounts.js`）仅做最小化挂载（注意保留 `index.html` 页脚 ICP 备案号与 `deploy/hotspots/Caddyfile` 生产域名配置）。
     - 每次修改 `cloud_static/*.js` 或 `*.css` 时，同步递增 `index.html` 中对应静态资源的 `?v=...` 查询参数，防止浏览器缓存旧脚本。
   - **验证后直接推送主干**：跑通下方第三节自动化门禁后，直接推送 `git push origin codex/hotspot-workbench`（无需提 PR），同时更新本文件第二节的模块/接口台账，方便对方 AI 下次拉取后直接接续。

3. **架构与安全硬约束（AI 修改代码时必须遵守）**
   - **零未登记第三方运行时依赖**：生产镜像仅安装 `deploy/hotspots/requirements.txt`（`fastapi`、`pydantic`、`uvicorn`）。外部 HTTP 调用统一使用 Python 标准库 `urllib.request`，如需新增第三方包必须先同步更新 `requirements.txt` 与离线构建说明。
   - **用户界面零黑话硬约束**：所有面向一线代理人与机构运营的前端按钮、问卷题目、选项、状态提示、自动生成的人设/主页简介与报错文案，必须 100% 使用新人 1 秒看懂的日常口语大白话，严禁暴露底层算法词、调研统计口径与内部黑话（如“母盘/大盘/底盘/实证/裂变/锚点/骨架/透镜/五维基因/3-gram/文本重合度/8:2软桥接/二阶/买方立场/象限/P6/搜指/赞转粉/藏赞比/死胡同禁令/SOP”等）。
   - **SQLite 写锁安全**：严禁在 `with desk.write() as db:`（`BEGIN IMMEDIATE` 事务锁）内部发起任何外部网络请求（如 Grok API 调用）或耗时 I/O，必须先在锁外完成计算/请求再短事务落库。
   - **会话安全与隐私边界**：
     - 生产后端强制 `__Host-hotspot-session`（`Secure; HttpOnly; SameSite=Strict`）及非 GET 请求 `https://<host>` Origin 校验，不得在生产代码中关闭。
     - 小红书 `owner_only=1`（仅自己可见）私密笔记、仅含私密笔记的同步批次时间及带个人访问参数的 `public_url`，严格仅对发布账号持有人（`desk_publishing_accounts.owner_id == actor["id"]`）返回，其他成员（含管理员）概不展示、不计入团队汇总。
     - 前端禁止将接口文本直接拼入未转义的 `innerHTML`，统一使用 `el()` / `textContent` / `createTextNode`。

---

## 二、当前工程模块、数据表与路由全景台账

### 1. 后端模块（`easel/trends/`）

| 文件 | 职责说明 | 核心 SQLite 表 |
| --- | --- | --- |
| `cloud.py` | FastAPI 应用工厂 `create_app`、每小时榜单抓取后台协程、Bearer 读写令牌鉴权、`/healthz` 与静态资源托管 | — |
| `sources.py` / `monitor.py` / `archive.py` / `editorial.py` | 微博、百度、抖音、头条、知乎、小红书榜单抓取、跨平台话题归并、`health / insurance / ai` 三赛道匹配与 6h 半衰期热度评分 | `hourly_runs`、`hourly_sources`、`hourly_entries`、`inference_runs`、`inference_snapshots`、`selected_angles` |
| `desk.py` / `desk_api.py` / `desk_admin.py` | **三层角色权限隔离（普通账号 `agent` / 管理员 `admin` / 超级管理员 `is_super_admin`）**、初始化账号直接开号与批量开号、密码重置、角色/机构调整（含本人发布账号与创作台草稿 `org` 级联迁移）、停用/启用会话即时吊销、一次性邀请激活、选题认领、草稿生成与编辑、发布登记、表现导入、案例审核及成员登录报表 | `desk_accounts`、`desk_sessions`、`desk_login_attempts`、`desk_activity`、`desk_choices`、`desk_choice_claims`、`desk_drafts`、`desk_publications`、`desk_metrics`、`desk_cases`、`desk_angle_notes` |
| `publishing_accounts.py` | 团队发布账号档案（抖音、小红书、微信视频号、快手四平台名称、所属机构 `org`、当前粉丝数 `followers_count`、定位、主页链接、目标人群，含 SQLite 12 步外键安全迁移） | `desk_publishing_accounts` |
| `orgs.py` | 总部 + 26 个分支机构标准枚举 `ORGANIZATIONS`（含深圳、河北，共 27 个机构）、视频号 MCN 管理员归属映射 `map_wechat_mcn_manager_to_org`（单列城市优先，`苏州→江苏`、`东莞→广东`）、跨平台原生算法口径 `PLATFORM_META`、机构数据隔离鉴权 `effective_org_scope` 与 CSV 防公式注入 `sanitize_csv_cell` | — |
| `report_importer.py` | 零第三方依赖标准库流式报表解析器（支持抖音/视频号/快手/小红书创作者中心 `.xlsx / .csv / .tsv` 导出表，含防 Zip Bomb、防 XXE、共享字符串 `<rPh>` 剥离、Excel `%` 样式与稀疏坐标 `<c r="AD12">` 解析） | — |
| `matrix_dashboard.py` | **M1 矩阵数据看板**：`1d/7d/30d/90d/custom` 时段、27 机构权限隔离、四平台 `By 平台 / By 账号 / By 内容 / 视频号MCN覆盖名录` 四维聚合与检索、断更>5天/流量下滑健康预警、单账号深度诊断、流式报表导入与简报/CSV 导出 | `desk_platform_contents`、`desk_account_follower_logs`、`desk_work_attributions` |
| `matrix_funnel.py`、`funnel_diagnosis.py` | 四平台内容转化漏斗、逐层衰减、历史及同类参考、可见样本缺口归因与复测建议，机构贡献排行、账号及作品分页、经营简报和 CSV。按作品发布日期统计累计值并排除私密作品 | 复用矩阵看板作品、账号和粉丝日快照，`desk_platform_contents.available_fields` 记录导入字段可用性 |
| `spark_studio.py` | **M2 火种工坊**：好作品拆解（SSRF 安全白名单抓取 + 智谱 `GLM-4.7` 智能提炼 + 自有同步作品指标回填）、原创好点子（自定义标签持久化）、投票评论、一键流转创作台建稿与真实作品归因绑定 | `desk_sparks`、`desk_spark_votes`、`desk_spark_comments`、`desk_spark_custom_tags` |
| `platform_insights.py` | **M3 平台洞察**：100% 真实运行埋点、大模型调用成功率/耗时观测、严格同批单调 5 阶内容归因漏斗（`L1≥L2≥L3≥L4≥L5`）、模块效能明细表、机构 24h 同步鲜活度排行与实时系统巡检告警 | `desk_llm_calls`（并聚合 `desk_activity`、`desk_account_dispatches`、`desk_sparks`、`desk_work_attributions`） |
| `note_ingest.py` / `xhs_fans.py` | 小红书创作者后台浏览器扩展批量上报接收（`/api/v1/collectors/xiaohongshu/note-batches`）、账号粉丝数据快照（`/api/v1/collectors/xiaohongshu/fan-snapshots`、`GET /publishing-accounts/{id}/fans`）及单账号同步批次趋势 | `desk_xhs_bindings`、`desk_xhs_batches`、`desk_xhs_notes`、`desk_xhs_observations`、`desk_xhs_fan_snapshots` |
| `channels_ingest.py` / `channels_followers.py` / `kuaishou_ingest.py` / `creator_ingest.py` / `follower_snapshots.py` | 微信视频号插件（`/api/v1/collectors/wechat_channels/note-batches`、首页关注者日快照 `/api/v1/collectors/wechat_channels/fan-snapshots` 与 `channels-followers`）、快手公开作品采集（`/api/v1/collectors/kuaishou/note-batches` 与 `kuaishou-works`），共用批次校验、存储与日快照防倒灌逻辑 | `desk_channels_bindings`、`desk_channels_batches`、`desk_channels_notes`、`desk_channels_observations`、`desk_channels_follower_snapshots`、`desk_kuaishou_bindings`、`desk_kuaishou_batches`、`desk_kuaishou_notes`、`desk_kuaishou_observations` |
| `wechat_mcn_ingest.py` | 视频号机构管理平台（MCN）三类官方数据表（作者周期数据 `author-batches`、视频合作作者签约名册 `cooperation-batches` 含认证状态三分态合并、单篇视频详情 `video-detail-batches` 含有效分享合成）导入与双模鉴权批量接收（20MB 上限），双名册权威合成与 `sph...`/唯一昵称对账、防旧表倒灌、50% 骤降防误清熔断及分省覆盖率/单篇视频严格跨省隔离核算 | `desk_wechat_mcn_batches`、`desk_wechat_mcn_coop_batches`、`desk_wechat_mcn_video_batches`、`desk_wechat_mcn_authors`、`desk_wechat_mcn_videos`、`desk_wechat_mcn_observations`、`desk_wechat_mcn_coop_observations`、`desk_wechat_mcn_video_observations` |
| `douyin_ingest.py` | 抖音创作者作品管理页扩展批量接收（`/api/v1/collectors/douyin/note-batches`），UID/sec_uid 归属绑定、幂等存储及矩阵看板投影，私密作品仅持有人可见 | `desk_douyin_bindings`、`desk_douyin_batches`、`desk_douyin_notes`、`desk_douyin_observations` |
| `matrix.py` | 三维矩阵知识库（IP 大类 × 内容特征 × 经营目的 → 创作路径） | `desk_matrix_configs`、`desk_matrix_assignments` |
| `llm_client.py` | 零第三方依赖标准库大模型客户端（优先支持智谱 `glm-4.7` / `glm-4-plus` 自动回退与 `1301` 安全过滤异常识别，兼容 `xAI Grok`） | — |
| `accounts_overview.py` | **账户数据一览表**：全团队在用小红书账号 7/30 日汇总（总账号数、发帖、曝光、观看、均 CTR、赞、评、藏、转、涨粉）、按 `Asia/Shanghai` 自然日分桶的时间轴序列、超 24h 未同步标记及账号抽屉单篇笔记 7/30 日多日观测走势 | 复用 `desk_publishing_accounts`、`desk_xhs_notes`、`desk_xhs_observations`、`desk_xhs_batches` |
| `hotspot_briefing.py` | **热点走势 AI 提炼归类、Stage-2.5 午会总编反硬切定级与首屏精选分层（纯后端每小时自动化 + 页面零等待 SQL 直读）**：100% 保留原有 `archive.spotlight`（Grok / 系统推演赛道热点与 `grok_angles` 切入点，正面直展不折叠隐藏），每小时后台自动核实新闻背景、通过 `taxonomy` 先行与预聚拢二分拆批完成动态分类收敛，并经 Stage-2.5 全局总编审稿（含 `fact + mood + angles` 舆论主矛盾对齐测试与 `1301` 二分隔离）完成跨批同事件无环并查集合拢、时效/常青事实复核及 `A/B/C/X` 选题价值定级（将失联悲剧与“泼热咖啡硬切烫伤冲水”等人际施暴情绪错位硬切判 `X` 直接淘汰并回写 `desk_ai_topic_profiles.editorial_tier`，罕见机构失职侵权硬编恐慌判 `C` 下沉）；读取层叠加精选话题库命中标记与有效平台官方扶持话题碰撞加权，首屏稳定直出 `8~14` 条重点精选 | `desk_ai_topic_profiles`、`desk_ai_window_digests` |
| `hotspot_trends_api.py` | **热点走势只读开放接口（`GET /api/v1/hotspots/trends`）**：通过独立环境变量 `HOTSPOT_TRENDS_API_TOKEN`（Bearer 恒定时间鉴权，支持逗号分隔多令牌平滑轮换，未配置时返回 `503` 不阻塞主服务启动）向下游业务后端提供纯 SQL 直读的热点走势结构化列表（字段命名与工作台一致：`title`、`what_happened`、`public_focus`、`grok_angles` 等；默认健康+保险全量入围主事件簇并自动过滤未核实详讯/缺讨论焦点或切入点的半成品词条） | 复用 `desk_ai_topic_profiles`、`desk_ai_window_digests`、`hourly_*`、`inference_*` |
| `curated_topics.py` | **精选话题库与超级管理员平台官方扶持话题配置**：支持午会在「热点走势」一键 `⭐ 选入精选库`（`member_topic_ids_json` 成员集合交集防跨小时主 ID 漂移重复入库，按 `selected_at DESC` 自然排序，总部全局精选与分支机构范围隔离，实时统计团队成稿采用数），支持超级管理员（`is_super_admin`）配置小红书/抖音/视频号/快手/全平台官方活动扶持话题（按 `Asia/Shanghai` 截止日自动过期，严格仅对非 `C/X` 正向簇碰撞加权），并实时注入「图文创作」首屏推荐与 `#官方话题` 标签锁定 | `desk_curated_topics`、`desk_official_platform_topics` |
| `hotspot_dispatch.py` | **热点分配一览表（模式 A：每小时动态滚动 + 采纳锁定）**：每小时热榜抓取后自动增量执行智谱 GLM 两阶段评估（Stage 1 准入筛选并回写可验证 `inference_runs`，含 `1301` 二分隔离；Stage 2 结合各账号定位与受众生成防撞车小红书大白话标题及选题三问说明）、24h 实时在榜红线（超 24h 自动降级常青、超 7d 零热度淘汰）、7 日跨天已采纳冷却、默认聚焦健康与保险赛道（可选展开课外 AI 赛道） | `desk_topic_overrides`、`desk_account_dispatches`、`desk_ai_evaluated_topics`、`desk_ai_account_angles` |
| `agent_studio.py` / `agent_studio_research.py` / `agent_studio_skills.py` / `agent_studio_verifier.py` / `agent_studio_visual.py` / `agent_studio_pregen.py` | **代理人图文创作台 V8（生活身份接万物热点 × 前 80% 二阶数字干货 + 后 20% 买方立场内行软桥接 + 独立总编 `PostVerifier` 单次 JSON-Patch 审校 + 分支机构每日预制成品直下与自由创作双模式）**：内置 6 套同机构防撞杂志配色种子与跨场景买方认知差弹药库（同号连发自动轮转 `HookCategory`，支持 `9:1 / 8:2 / 5:5` 三档桥接浓度）；3~4 页自适应收尾与全宽通栏大字排版；多义标的（如“珍珠奶茶”）深搜锚定与 `<2021` 旧闻/低质源剔除；独立 `daily_pregen_loop` 协程每日早会前（`06:05~11:59`）自动为近 5 天活跃的分支机构主账号预制 1 套完整图文+`1080×1440` 配图（`is_auto_pregen=1` 与个人手动额度隔离，超 5 天未活跃自动暂停省流并支持 `<100ms` 登录异步唤醒）；前端支持桌面一键下 `.zip` 与手机三层无死角存图/一键复制标题正文首评 | `desk_agent_personas`、`desk_agent_posts`、`desk_dreamina_tasks`、`desk_agent_daily_packages` |
| `persona_onboarding.py` / `persona_singularity_seed.json` / `scripts/ingest_persona_pack.py` | **千号实证 IP 人设防撞定制工坊与动态热扩展引擎（35秒动态分支问答 + 52+ 实证样板卡裂变统一单工作流）**：基于 1,087 个真实外部账号实证抽象 `16` 个高转化获客母盘 × `5` 维正交个人基因（性别代际、28 类真实职业底色、27 机构/50+ 同城锚点、8 类口吻骨架）× `20` 套主页简介句式指纹 × `120` 套微视觉皮肤；内置同城最少使用自动轮转、入库前全库字符 `3-gram Jaccard <= 35%` 防撞硬门禁、`P6` 真实亲历确认锁及去硬广/防冒充医护/防逆选择合规红线；切换人设独立落库 `desk_account_persona_genes` 并实时驱动创作台口吻与配色，绝不改动历史已生成图文与预制包；支持超管免重启热导入增量实证 IP 包（强制校验 `benchmark_refs`）与单卡上下架 | `desk_persona_catalog_items`、`desk_account_persona_genes`、`desk_persona_onboarding_logs` |

### 2. 新增一览表核心接口契约（工作台接口需个人登录会话 Cookie，开放接口采用独立 Bearer Token）

| 方法与路径 | 权限 | 说明 |
| --- | --- | --- |
| `POST /api/v1/desk/members`、`POST /api/v1/desk/members/batch` | 超级管理员 | 为普通账号（`agent`）或管理员账号（`admin`）单条或原子批量（≤50）创建初始化账号与初始密码（锁外 `scrypt`、`must_change_password=1`、最低密码长度 8 位） |
| `PATCH /api/v1/desk/members/{id}`、`POST /api/v1/desk/members/{id}/reset-password` | 超级管理员 | 修改成员角色/超管标识/所属机构（同步级联迁移本人发布账号与图文草稿 `org`）/停用启用状态，或重置初始密码（清理 `user:` 登录限流并即时吊销活跃会话；内置防自锁与保留至少 1 名活跃超管保护） |
| `GET /api/v1/desk/accounts-overview?days=7\|30` | `admin`（按 `org` 隔离） | 返回顶部 10 项总览 `macro`、日期轴 `dates`、超 24h 未同步数 `stale_account_count` 及各账号漏斗指标与日序列 `items` |
| `GET /api/v1/desk/accounts-overview/{account_id}/notes?days=7\|30` | `admin`（按 `org` 隔离） | 返回指定小红书账号可见笔记明细与单篇 7/30 日累计观看走势（单日快照标记 `single_snapshot: true`） |
| `GET /api/v1/desk/hotspot-briefing` | `admin` | 100% 纯 SQL 读取后台每小时算好的热点事件簇成品快照（零实时 LLM / 零网络等待；支持 `mode=curated\|raw_top`、`track=main\|health\|insurance\|ai`、`hours=6\|24\|72\|168`、单平台投影、新快照空窗期平滑回退、AI 开放式动态标签统计与 `related_items` 同事件衍生折叠） |
| `GET /api/v1/hotspots/trends` | 独立 Bearer Token（`HOTSPOT_TRENDS_API_TOKEN`） | 面向下游业务后端的热点走势只读开放接口（纯 SQL 直读；默认 `track=main` 健康+保险全量候选、自动折叠同事件衍生热搜、默认 `require_complete=true` 仅返回背景已核实且含 `public_focus` 与 `grok_angles` 的完整主事件，支持 `hours`、`track`、`kind`、`focus_only`、`require_complete`、`platform`、`limit`） |
| `GET /api/v1/desk/dispatch?day=today\|yesterday&include_extra=false\|true` | `admin`（按 `org` 隔离） | 返回当日/昨日 `hot_pool`（24h 实时红线）、`evergreen_pool`、`ai_status` 及在用发布账号的每日推荐排期 `accounts`（默认 `include_extra=false` 聚焦健康与保险赛道，隐藏课外 AI 赛道） |
| `PUT /api/v1/desk/dispatch/topics/{topic_id}/pool` | 总部 `admin` / 超级管理员 | 请求体 `{"pool": "hot"\|"evergreen"\|"dismissed", "day": "today"\|"yesterday"}`，按日调整全局话题池分类并自动重排未锁定 `ai` 槽位 |
| `POST /api/v1/desk/dispatch/refresh` | 总部 `admin` / 超级管理员 | 请求体 `{"day": "today"\|"yesterday", "use_grok": true}`，保留 `confirmed/drafted` 与已移出槽位，刷新未锁定 `ai` 推荐（未配置 `XAI_API_KEY` 自动降级本地规则） |
| `POST /api/v1/desk/dispatch/items` | 账号持有人或 `editor`/`admin` | 手动从热点/常青池为指定账号补入选题（若锁满 3 条返回 `409`，若有未锁定 `ai` 占第 3 槽自动腾退） |
| `PUT /api/v1/desk/dispatch/items/{item_id}` | 账号持有人或 `editor`/`admin` | 切换备选切入角 `selected_idx`、补充自定义切口 `custom_angle`（上限 12 个）或更新 `state: "confirmed"`（`drafted` 状态锁定返回 `409`） |
| `DELETE /api/v1/desk/dispatch/items/{item_id}` | 账号持有人或 `editor`/`admin` | 软移出排期项（置 `state='removed'` 并停用未建稿认领，后续 `GET` 不会自动复活，空出手动补题槽位） |
| `POST /api/v1/desk/dispatch/items/{item_id}/draft` | 账号持有人或 `editor`/`admin` | 在该发布账号 `owner_id` 名下创建/更新 `desk_choices` + `desk_choice_claims` 并生成初稿 `desk_drafts`，返回 `{choice_id, draft_id, track}` 供前端跳转 `#creator-desk` 展开草稿 |
| `GET /api/v1/desk/matrix-dashboard` | 已登录成员（按 `org` 隔离） | 返回矩阵大盘 `macro`、`by_platform`、`by_account`、`by_content` 及可选 `single_account` 深度诊断 |
| `GET /api/v1/desk/matrix-dashboard/funnel`、`/funnel/details`、`/funnel/diagnosis`、`/funnel/export` | 同矩阵看板管理权限，按机构隔离 | 分别提供全量漏斗、分页明细、环节归因与文字简报及 CSV，支持 `last_week` 和 `last_month` |
| `PATCH /api/v1/desk/matrix-dashboard/accounts/{id}/meta` | 账号持有人或本机构 `editor`/`admin` | 更新账号所属机构与当前粉丝数并写入 `desk_account_follower_logs` 日快照 |
| `POST /api/v1/desk/matrix-dashboard/import` | 账号持有人或本机构 `editor`/`admin` | `application/octet-stream` 流式上传 `.xlsx/.csv/.tsv` 创作者后台作品表并幂等去重入库 |
| `GET /api/v1/desk/matrix-dashboard/wechat-mcn-authors`、`GET /api/v1/desk/matrix-dashboard/wechat-mcn-videos` | `admin`（按 `org` 隔离） | 分页检索视频号 MCN 在册作者名录（支持覆盖状态、代发表已授权、官方认证、30天内合作到期筛选）及单篇视频详情明细（按全库唯一昵称关联作者并严格执行分省隔离） |
| `POST /api/v1/desk/matrix-dashboard/wechat-mcn-import` | 总部 `admin` / 超级管理员 | 流式自动嗅探导入视频号 MCN 三类官方 `.csv`（合作作者表 / 作者周期数据表 / 单篇视频详情表，上限 20MB，含 `UTF-8/GB18030` 解码、防倒灌及 50% 骤降熔断）并自动刷新覆盖率 |
| `GET /api/v1/desk/matrix-dashboard/export` | 已登录成员（按 `org` 隔离） | 生成多维微信/邮件文字汇报简报与防公式注入的 UTF-8 BOM Excel `.csv` |
| `GET/POST /api/v1/desk/sparks`、`PUT/DELETE /sparks/{id}` | 已登录成员 / 作者或 `editor`/`admin` | 火种工坊列表查询、新建好作品拆解/好点子、编辑状态与绑定真实已同步作品归因 |
| `POST /api/v1/desk/sparks/parse`、`/tags`、`/{id}/vote`、`/{id}/comments`、`/{id}/handoff` | 已登录成员 | `GLM-4.7` 智能拆解、团队自定义标签沉淀、投票、评论及一键流转 `#creator-desk` 建稿 |
| `GET /api/v1/desk/platform-insights?period=1d\|7d\|30d` | 已登录成员（按 `org` 隔离） | 返回中台真实北极星指标、同批单调 5 阶归因漏斗、各功能效能表、机构同步覆盖率与健康巡检 |
| `GET /api/v1/desk/agent-studio/bootstrap`、`/ideas`、`/hotspots`、`POST /personas/distill`、`PATCH /accounts/{id}/positioning` | 已登录成员（`agent` 锁定本人；`editor`/`admin` 支持 `scope=org` 机构只读审阅） | 返回本人已登记发布账号与只读一句话定位、跨圈层灵感引子与旧硬保险模板升级提示、今日高清配图剩余额度、历史图文稿件、开放式大白话 AI 提炼专属生活人设与零门槛 4 种正交「通用生活明白人」一键起号（`POST /personas/distill`，附昵称灵感、小红书主页简介与 2 组跨界真热点切法示范）、按账号定位定制的 6 条专属选题（`/ideas`）及融合多平台新闻摘要严筛桥接的热点池（`/hotspots`，含 `Singleflight` 缓存与防刷冷却） |
| `POST /api/v1/desk/agent-studio/angles` | 已登录成员（校验本人账号归属 `403`） | 第一步：锁外并发执行智谱 `web_search` 双轨联网核实 + 8 大细分专业口径卡（返回 `research_brief` 与服务端绑定 `research_token`），`GLM-4.7` 严守账号本行生成 3 个差异化切入角度（不泄底标题、互补封面字、遮字盲测画面与「选题三问」） |
| `POST/GET/PUT/DELETE /api/v1/desk/agent-studio/posts`、`POST /posts/{id}/refine` | 作者本人读写（本机构 `editor`/`admin` 只读） | 第二步：复用 `research_token` 持久化 `research_json`，锁死已选标题与封面画面生成 3~5 页图文成稿、去 AI 腔正文与独立首评；支持自由输入指令改稿（未指明改标题/封面时自动保护已渲染封面文案） |
| `POST /api/v1/desk/agent-studio/posts/{id}/cards/{page_no}/image`、`GET /tasks/{task_id}`、`GET /posts/{id}/cards/{page_no}/file`、`GET /posts/{id}/package` | 作者本人触发（文件预览下载与 `.zip` 整包导出支持同机构督导只读） | 三段式每日配额原子预占提交生产即梦 `1080×1440` 高信息密度分块图文卡/对比封面生图、非阻塞任务轮询（全齐时自动晋升预制包至 `ready`）、四重防 SSRF 同源图片代理及 `SpooledTemporaryFile` 流式直出 `.zip` 完整发布包（`01-封面.jpg`… + `发布文案与首评.txt`） |
| `GET /api/v1/desk/agent-studio/daily-ready`、`POST /api/v1/desk/agent-studio/daily-ready/generate` | 分支机构账号持有人（总部账号 `403`） | 查询指定发布账号当日预制成品包状态（`ready/partial/generating/dormant/deleted/failed`），或一键非阻塞异步唤醒（`<100ms` 返回并记录活跃度）生成当日专属成品图文包 |
| `GET /api/v1/desk/persona-onboarding/catalog`、`POST /assemble`、`POST /apply`、`GET /history` | 已登录成员（`/apply` 校验账号写权限；`/history` 仅限本人或本机构授权 `admin`/超管） | 拉取 16 个获客母盘、52+ 实证样板卡（附本机构隔离采用数）与动态关联问题树；通过 35 秒问答或样板卡裂变实时组装 Top 3 同城防撞人设候选；通过 `3-gram Jaccard` 查重与合规红线后绑定五维基因与专属视觉皮肤（保留存量稿件不变） |
| `POST /api/v1/desk/persona-onboarding/admin/import-pack`、`PATCH /admin/items/{item_kind}/{item_id}` | 超级管理员 | 免重启热导入经 `benchmark_refs` 实证校验的增量 IP 样板包/母盘，或归档下架过时卡片（已绑定存量账号不受归档影响） |

### 3. 前端视图路由架构（`easel/trends/cloud_static/`）

- 左侧主导航全部挂载在 `<section id="workspace">` 内，由 `publishing-accounts.js` 中的 `publishingDesk.syncView()` 统一协调视图显隐：
  - `#agent-studio`：代理人极简创作台（`role === 'agent'` 空 hash 默认落地页，收起复杂大盘菜单；`editor`/`admin` 侧栏同步可见，`agent-studio.js`、`agent-studio.css`）
  - `#matrix-dashboard`：矩阵数据看板与单账号深度诊断（`enterprise-hub.js`、`enterprise-hub.css`），按需加载数据漏斗（`matrix-funnel.js`、`matrix-funnel.css`）
  - `#hotspot-dispatch`：热点分配一览表（`overview-boards.js`、`overview-boards.css`）
  - `#spark-studio`：火种工坊（`enterprise-hub.js`、`enterprise-hub.css`）
  - `#platform-insights`：平台洞察（`enterprise-hub.js`、`enterprise-hub.css`）
  - `#hotspot-workspace` / 默认空 hash：热点走势午会速览与榜单筛选（`dashboard.js`、`hotspot-briefing.js`、`hotspot-briefing.css`、`matrix.js`）
  - `#accounts-overview`：小红书紧凑表（`overview-boards.js`、`overview-boards.css`）
  - `#creator-desk`：创作与复盘（位于 `#hotspot-workspace` 下方，`desk.js`）
  - `#publishing-accounts` / `#publishing-account/{id}`：账号管理与单号同步详情（`publishing-accounts.js`、`xhs-notes.js`）
  - `#member-admin`：成员管理与登录报表（仅 `HOTSPOT_TEAM_OWNER_USERNAME` 可见，`member-admin.js`）
  - `#lingxi-report/*`：灵犀报告（`lingxi-report.js`）
- 会话退出或失效时，`dashboard.js:unlock(false)` 依次调用 `agentStudio.reset()`、`publishingDesk.reset()`、`overviewBoards.reset()`、`enterpriseHub.reset()`、`lingxiReport.reset()`，确保无跨账号前端内存残留。

---

## 三、开发自检、本地预览与生产部署 SOP

### 1. 提交前自动化验证门禁（必跑）

在仓库根目录执行（需安装 `fastapi`、`pydantic`、`uvicorn`、`pytest`、`httpx` 与 `node`）：

```bash
PYTHONPATH=. pytest tests/test_hotspot_cloud.py tests/test_hotspot_desk.py tests/test_hotspot_note_ingest.py tests/test_hotspot_xhs_fans.py tests/test_hotspot_douyin_ingest.py tests/test_hotspot_channels_ingest.py tests/test_hotspot_channels_followers.py tests/test_hotspot_kuaishou.py tests/test_hotspot_wechat_mcn.py tests/test_trend_monitor.py tests/test_hotspot_overview_boards.py tests/test_hotspot_enterprise_hub.py tests/test_hotspot_matrix_funnel.py tests/test_hotspot_funnel_diagnosis.py tests/test_hotspot_agent_studio.py tests/test_hotspot_agent_pregen.py tests/test_hotspot_rbac_and_members.py tests/test_hotspot_briefing.py tests/test_hotspot_trends_api.py -q
node --check easel/trends/cloud_static/dashboard.js
node --check easel/trends/cloud_static/hotspot-briefing.js
node --check easel/trends/cloud_static/publishing-accounts.js
node --check easel/trends/cloud_static/member-admin.js
node --check easel/trends/cloud_static/overview-boards.js
node --check easel/trends/cloud_static/enterprise-hub.js
node --check easel/trends/cloud_static/matrix-funnel.js
node --check easel/trends/cloud_static/agent-studio.js
```

### 2. 本机无 HTTPS 快速启动预览

因生产代码强制 HTTPS `Origin` 与 `__Host-` Cookie，本机在未装 Caddy 时直接用仓库自带的本地回环预览脚本启动（仅绑定 `127.0.0.1:8788`，不会进入生产镜像）：

```bash
PYTHONPATH=. python deploy/hotspots/dev_preview.py
```

启动后浏览器访问 `http://localhost:8788/#accounts-overview`（默认初始化临时预览管理员 `admin` / `Hotspot2026!#`，可通过环境变量 `HOTSPOT_PREVIEW_DB` 与 `HOTSPOT_PREVIEW_PORT` 自定义路径和端口）。

### 3. 生产服务器增量更新部署 SOP（保留全部既有账号、数据与静态报告）

生产环境位于上海轻量应用服务器（目录 `/home/ubuntu/easel-hotspots`，正式域名 `https://lezhiliang.site` / `https://www.lezhiliang.site`，通过 `deploy/hotspots/compose.yaml` 运行 `app` + `caddy` HTTPS；若修改单文件挂载的 `deploy/hotspots/Caddyfile`，同步后须执行 `--force-recreate https` 刷新容器 inode），SQLite 持久化在 Docker Volume `sqlite`（容器内 `/data/hotspots.sqlite3`），服务器上另有未纳入 Git 的静态报告数据目录 `easel/trends/lingxi_data/` 与密钥文件 `deploy/hotspots/.env` 须始终保留。

所有新增 SQLite 表均在应用启动时通过 `CREATE TABLE IF NOT EXISTS` 自动幂等创建，**无需手工跑迁移脚本，原有团队登录账号、密码、发布账号、小红书采集笔记与历史热点快照 100% 保留**。

从已配置 SSH 免密的开发机（别名 `easel-hotspots`）一键同步并发版：

```bash
# 第 1 步：发布前在线热备份 SQLite（不停机，耗时约 1 秒）
ssh easel-hotspots "cd /home/ubuntu/easel-hotspots && sudo docker compose --env-file deploy/hotspots/.env -f deploy/hotspots/compose.yaml exec -T app python -c \"import sqlite3; s=sqlite3.connect('/data/hotspots.sqlite3'); d=sqlite3.connect('/data/hotspots-backup-pre-deploy.sqlite3'); s.backup(d); d.close(); s.close(); print('Backup OK')\""

# 第 2 步：将最新 codex/hotspot-workbench 构建所需文件增量同步至服务器（严格保留服务器 .env 与 lingxi_data/）
rsync -az --exclude '__pycache__' --exclude '*.pyc' --exclude '.env' --exclude 'lingxi_data' --exclude '._*' \
  config/ deploy/ easel/ easel-hotspots:/home/ubuntu/easel-hotspots_sync_tmp/ # 或按目录精确同步：
rsync -az --exclude '__pycache__' --exclude '*.pyc' --exclude '._*' config/ easel-hotspots:/home/ubuntu/easel-hotspots/config/
rsync -az --exclude '__pycache__' --exclude '*.pyc' --exclude '.env' --exclude '._*' deploy/hotspots/ easel-hotspots:/home/ubuntu/easel-hotspots/deploy/hotspots/
rsync -az --exclude '__pycache__' --exclude '*.pyc' --exclude 'lingxi_data' --exclude '._*' easel/__init__.py easel/timeouts.py easel-hotspots:/home/ubuntu/easel-hotspots/easel/
rsync -az --exclude '__pycache__' --exclude '*.pyc' --exclude 'lingxi_data' --exclude '._*' easel/trends/ easel-hotspots:/home/ubuntu/easel-hotspots/easel/trends/

# 第 3 步：重新构建镜像并平滑重启容器
ssh easel-hotspots "cd /home/ubuntu/easel-hotspots && sudo docker compose --env-file deploy/hotspots/.env -f deploy/hotspots/compose.yaml up -d --build"

# 第 4 步：核验容器健康状态与本机探针
ssh easel-hotspots "cd /home/ubuntu/easel-hotspots && sudo docker compose --env-file deploy/hotspots/.env -f deploy/hotspots/compose.yaml ps && curl -fsS http://127.0.0.1:17862/healthz"
```

**上线后 1 分钟人工验收清单**：
1. 打开线上 HTTPS 域名，用**原有个人账号**登录（无需重新邀请或改密）。
2. 点击左侧导航「**账户数据一览**」：确认团队已登记的小红书账号及插件已上传笔记指标正常汇总显示，点开账号行抽屉可看笔记明细。
3. 点击左侧导航「**热点分配一览**」：确认顶部显示当日实时热点池、下方显示在用发布账号的 Top 3 推荐选题；任选一条点 `去建稿 →` 可正常跳入「创作与复盘」并展开初稿。

**一键回滚预案（如需回退）**：
```bash
git checkout <部署前的旧commit哈希>
docker compose --env-file deploy/hotspots/.env -f deploy/hotspots/compose.yaml up -d --build
```
（新版本未删改任何旧表列结构，切回旧 commit 重建即可直接回退；极端情况下可用第 1 步生成的 `/data/hotspots-backup-pre-deploy.sqlite3` 反向恢复。）

---

## 四、给任一成员 AI 助手的接手指令模板

无论是谁用 AI 继续迭代或执行部署，直接将下面这段话发给 AI 即可快速对齐：

> 请先完整阅读仓库内的 `deploy/hotspots/AGENTS.md` 与 `deploy/hotspots/README.md`，严格遵循其中的模块化隔离原则、零未登记依赖约束、隐私边界与自动化测试门禁。先 `git pull --rebase origin codex/hotspot-workbench` 并跑通全部 `pytest` 基线，完成后直接推送 `codex/hotspot-workbench` 并按 SOP 增量同步部署。
