# 抖音采集适配与联调

## 核对依据

2026-12-13 从抖音官方公开页面与部署脚本核对（未使用登录 Cookie）：

- [主页面](https://creator.douyin.com/creator-micro/content/manage)
- [作品管理子应用](https://creator.douyin.com/goofy/douyin_creator_pc/mono/creator_content)
- [主应用脚本](https://lf-fe-creator.douyinstatic.com/obj/douyn-creator-scm-cdn/douyin-creator-master-new/static/js/main.fe062da9.js)：账号响应顶层 `uid` / `sec_uid`。
- [作品子应用脚本](https://lf-fe-creator.douyinstatic.com/obj/douyn-creator-scm-cdn/douyin-creator-content-new/micro/static/js/douyin_content_index_micro_new.4258e9e8.js)：指标键与排序查询。
- [作品请求模块](https://lf-fe-creator.douyinstatic.com/obj/douyn-creator-scm-cdn/douyin-creator-content-new/micro/static/js/async/1554.44b3c4fa.js)：`work_list` / `work_search` 返回 `aweme_list` 和 `items`，通过 `aweme_id` / `item_id` 对应 `items[].id` 合并指标。

这些是页面内部接口，可能随抖音更新变化；当前适配不覆盖数据分析其他页面、MCN 代管账号、海外后台或其他子域名。

## 精确响应白名单

所有响应必须来自 `https://creator.douyin.com`，尾部 `/` 可选：

- `/aweme/v1/creator/pc/user/info`
- `/aweme/v1/creator/user/info`
- `/web/api/media/user/info`（`user` 字段下的 UID/sec_uid）
- `/janus/douyin/creator/pc/work_list`
- `/janus/douyin/creator/pc/work_search`
- `/web/api/creator/item/list`（排序后的指标列表）
- `/web/api/media/aweme/search/post`（与排序指标通过作品 ID 合并）

`status_code` 必须为 0；最多 100 条；文本响应限制 200 万字符。仅保留账号标识、作品基础字段、可见性和允许的指标，不传递账号响应其余内容、签名、Cookie 或请求头。

## 上传契约

`POST /api/v1/collectors/douyin/note-batches`，会话、来源限制和幂等语义沿用小红书。

使用 v1.0 批次结构，`platform=douyin`，`source=creator_existing_page_response`，新增可空 `account_profile_id`（sec_uid）。`account_id` 为数字 UID 字符串，`notes[].note_id` 为数字作品 ID 字符串。`note_type` 统一映射为 1=图文、2=视频。`notes` 字段名保留以复用工作台指标协议。采集范围为 `loaded_page`，完整性均为 false；`pages[].page=1` 表示本次单个响应，不代表抖音全量页码。

后端 `easel/trends/douyin_ingest.py` 创建独立 `desk_douyin_*` 表，按当前登录人的已登记抖音账号匹配，保存每次观察；最新指标按采集时间选取。私密状态保守累计，曾观测为私密的作品不会因后续缺少状态而对团队公开。矩阵看板通过独立投影读取，缺失计数在批次原始数据中保留 null；看板汇总沿用已有的空值按 0 计算规则。

## 发布前人工验收

- Chrome 重新加载 0.3.3 并刷新两个平台页面；确认原小红书采集可用。
- 抖音普通列表与切换排序后，核对至少一条作品的 ID、发布时间和页面各项指标。
- 上传后核对绿色数量与矩阵看板显示；重复点击不得新增同批次。
- 切换账号、登录失效、空列表、网络错误应有明确提示。
- 私密作品只能由工作台登记持有人查看。

测试使用合成响应，未执行生产上传。浏览器工具连接超时，因此尚未完成上述人工验收。
