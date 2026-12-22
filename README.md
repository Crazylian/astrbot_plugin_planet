# astrbot_plugin_planet (`v0.1.4`)

> 🌱 《星布谷地》（Petit Planet）原生 **AstrBot v4** Python 插件（当前版本：**`v0.1.4`**）
> 本仓库基于 [boitar/astrbot_plugin_planet](https://github.com/boitar/astrbot_plugin_planet) **`v0.1.4`** 继续修改；其上游为 Yunzai-Bot 插件 [Petitopia/Planet-Plugin](https://github.com/Petitopia/Planet-Plugin) **`v0.1.0`（`main` 分支 [`fe052f9`](https://github.com/Petitopia/Planet-Plugin/commit/fe052f90b94b0e532090ce86f1c44f2e05f53ec3)，2026-12-11，GNU AGPL-3.0）**。菜谱全量数据与缩略图已同步上游 [`81609a3`](https://github.com/Petitopia/Planet-Plugin/commit/81609a300a4ab5a02274c84df692c6ce3d7c19b0)（2026-12-12，121 → 162 道菜谱及 161 张 `gameta-recipe` 中心缩略图）；账号“游戏名可选”与发布者昵称顺序已同步上游 2026-12-13 提交 `ffab715` / `bffd4d1`
> 本项目遵循 **GNU AGPL-3.0**，版权归原作者/原权利人所有；来源、修改与资源出处详见 [resources/ATTRIBUTION.md](./resources/ATTRIBUTION.md)

## 相比上游的主要改动

- **Python / AstrBot v4 原生重构与全功能只读 LLM Tools**：基于 AstrBot v4 `Star` 插件体系原生重写，提供 `_conf_schema.json` 可视化配置，并注册 13 个严格只读的公开查询 LLM Tools（全面覆盖全部公开查询能力，零写操作/零个人账号工具）。群聊默认仅在显式 `@bot` 或回复 bot 时才向模型暴露 `planet_*` 工具（`llm_tools_require_at_in_group`，默认开启，排除 `@all` 与 `@他人`；私聊不受此限制）；视觉类工具默认直接发送渲染卡片图（商店附带 QQ 引用回复可复制星空码）并向模型返回精简状态摘要防重复刷屏（`llm_tools_send_card`，默认开启；渲染关闭或发图失败时平滑退回纯文本），纯文本类工具继续由模型自然口语回复。
- **默认安全门禁与凭据截断**：本地账号绑定及社区写入指令（`enable_account_binding`）、米游社个人账号指令（`enable_mys_account_commands`）与离线 Mock 兜底（`mock_enabled`）默认全部关闭；启用范围内优先拦截携带 Cookie 特征的误发消息，不写入本地绑定、不回显原文、不放行到模型。
- **查询交互体验优化**：全量支持无参裸指令秒回用法示例；新增 `p花` / `p花朵杂交` / `p花卉杂交`、`p格连商店` / `p格林商店` 常用别名与 `p谷地工坊 [关键词]` 筛选；`p菜谱` 模糊查菜名、按食材反查及同名多菜谱候选卡片与纯文本结果均直接附带完整配方（含高品质食材标注），无需二次查询；`p商店`（含 `p格连商店` / `p格林商店`）发送商店看板截图后，自动以 QQ 引用回复该截图的方式单独发出纯文本星空码列表（方便直接复制；非 QQ 平台自动降级为紧随其后的独立纯文本消息，纯文本回退时不重复附加）。
- **本地 Playwright 秒级渲染与缓存自动降级**：默认 `render_backend = "auto"`，常驻本地无头 Chromium 实现秒级渲染与 SHA-256 磁盘缓存，不可用或失败时自动无感降级到 AstrBot `html_render` 或结构化纯文本。
- **多平台协议校验与提醒去重加固**：提醒订阅、去重键与 `news_since` 均按 `<platform_id>:<group_id>` 隔离，保存与推送前严格校验多平台适配器会话协议，并具备读盘损坏保护与写盘失败 pending 内存去重重试机制。

## 功能概览

支持命令前缀（大小写不敏感，带严格单词边界，避免误触发 `python`/`please`/`planetarium` 等日常英文单词）：  
`p` / `pp` / `planet` / `#星布谷地` / `#星布` / `#杏鲍菇`

| 分类 | 功能 | 示例指令 |
| --- | --- | --- |
| 基建 | 帮助总览 / 模块帮助 / 功能菜单图 | `p帮助`、`p菜单`、`p帮助 星谷图鉴`、`p help` |
| 账号（默认关闭） | 本地账号绑定 / 更新 / 切换 / 查询 / 解绑（需启用 `enable_account_binding`） | `p绑定 [游戏名] <UID> <星空码>`、`p绑定 100000001 XBGD1234`、`p更新 [游戏名] <UID> <星空码>`、`p切换 100000001`、`p我的`、`p解绑` |
| 图鉴 | 物品 / 生物 / 家具 / 服饰 / 花卉 / 作物详情 | `p图鉴 草鱼`、`p物品 树胶`、`p生物 樱鳟`、`p服装 小雏菊` |
| 图鉴 | 各类图鉴整表（含花卉杂交全流程图） | `p海洋生物列表`、`p海岸生物列表`、`p陆地生物列表`、`p家具列表`、`p服饰列表`、`p花卉列表`、`p友邻列表`、`p菜谱列表` |
| 图鉴 | 菜谱详情、模糊检索与食材反查（支持通用分类树，多结果与同名菜谱直接附带完整配方） | `p菜谱 清炖草鱼汤`、`p菜谱 蛋糕`、`p菜谱 谷物粥`、`p菜谱 番茄` |
| 图鉴 | 花卉图鉴与聚焦杂交流程图 | `p花 白冰凌花`、`p花卉 红冰凌花`、`p花朵杂交 白雏菊`、`p花卉杂交`（查看用法示例） |
| 图鉴 | 友邻好感档案、生日倒计时与赠礼攻略 | `p友邻 云果`、`p好感 缇卡` |
| 星屿 | 三区 36 岛星海地图、单岛图鉴与特产反查 | `p星屿列表`、`p星屿 夜栀之屿`、`p星屿特产 龙血木` |
| 攻略 | 公测前 7 天开荒清单与关键词检索 | `p攻略`、`p开荒 第1天`、`p攻略 露卡树` |
| 交易 | 星光小站今日菜价查询 / 图片榜 | `p菜价`、`p菜价 番茄`、`p菜价 图片` |
| 交易 | 格连商店看板（支持 `p格连商店` / `p格林商店` 别名；发送商店看板截图后，自动以 QQ 引用回复该截图的方式单独发出纯文本星空码列表；非 QQ 平台自动降级为紧随其后的独立纯文本消息）/ 详细 / 小栖地 / 特色花卉种子 | `p商店`、`p格连商店`、`p格林商店 番茄`、`p商店 2 番茄`、`p商店 详细`、`p商店 小栖地相关`、`p花卉种子` |
| 交易 | 寄售 / 求购市场查询 | `p寄售`、`p求购`、`p寄售 竹笋` |
| 社区 | 联机组队与邀请码互助查询 | `p组队`、`p邀请码` |
| 社区 | 巨物排行榜查询 | `p排行`、`p排行 草鱼` |
| 社区 | 社区活动与谷地工坊（支持关键词筛选） | `p社区活动`、`p社区活动 1`、`p谷地工坊`、`p谷地工坊 花园` |
| 社区 | 智能问答助手（星光小站 AI + 本地知识库回退） | `p智能问答 树胶能卖吗` |
| 公开资讯 | 米游社星布谷地公开 BBS（`gids=10`，免 Cookie） | `p资讯`、`p公告`、`p热帖`、`p攻略帖`、`p资讯订阅` |
| 兑换码 | 官方兑换码查询（Holyfox + 本地静态库并行合并） | `p兑换码`、`pcode` |
| 提醒 | 群定时提醒（菜价 11:00/19:00、活动/截止 10m、资讯 30m，默认全群关闭） | `p提醒`、`p提醒 开 菜价`、`p提醒 关 活动` |

> **定时提醒持久化与多平台隔离说明**：
> - 订阅、去重键与 `news_since` 均绑定独立 `<platform_id>:<group_id>` 复合键，并在保存与推送前校验 `enabled_groups` 白名单、独立 `platform_id` 以及对应平台适配器（`aiocqhttp`/`discord`/`slack`/`lark`/`dingtalk` 等）的会话与推送目标协议；缺少独立 `platform_id` 绑定的旧格式记录会安全跳过并提示重新开启。
> - 提醒状态读盘区分“文件不存在”与“I/O 或 JSON 损坏异常”（读取异常时拒绝覆写原订阅文件）。消息发出后若落盘失败，未确认落盘的去重记录按首次写入时间戳保留在内存 pending 缓冲中，**不按固定条数淘汰**，并与落盘去重记录统一按业务时间窗（菜价/活动 7 天、资讯 30 天）清理、后续周期自动重试落盘，确保**同进程内即使超出 1,000 个群也不重复发送**（跨进程崩溃仍受限于外部 IM 投递与本地 JSON 写盘的非事务边界）。

## 安全门禁：账号绑定与米游社个人账号功能（默认严格关闭）

- **本地账号绑定与写入门禁（`enable_account_binding: false`）**：默认停用本地游戏账号绑定指令（`绑定`/`更新`/`切换`/`我的`/`绑定信息`/`解绑`）及依赖绑定的社区写入子指令（`菜价 发布`、`商店 发布`、`寄售/求购 发布`、`组队 加入/发布`、`排行 提交`、`邀请码 <码/链接>` 分享），且默认帮助中完全隐藏上述项。
- **本地账号绑定与更新格式（启用后）**：`p绑定 [游戏名] <UID> <星空码>`、`p更新 [游戏名] <UID> <星空码>`。游戏名选填，既支持 3 段写法 `p绑定 云果 100000001 XBGD1234`，也支持 2 段写法 `p绑定 100000001 XBGD1234`；`p更新 100000001 XBGD1234` 省略游戏名时保留该 UID 原有游戏名；未填写游戏名时账号卡片显示 `UID <UID>`。不带参数的裸 `p更新` 是上游 Planet-Plugin 的插件自更新指令，本插件未实现；本插件的 `p更新` 仅指带参数的账号更新。
- **社区发布者名称优先级（启用后）**：发布/提交时依次使用同一 UID 的本地游戏名 → 绑定时保存的昵称 → 当前群名片 → QQ 昵称 → `UID <UID>`；不再在发布时读取 genshin 昵称，也不回退旧逻辑。
- **不移植 Yunzai `genshin` 联动**：AstrBot 无对应 `genshin` 插件，本插件当前仅支持本地账号绑定（`p绑定` / `p更新`，受 `enable_account_binding` 默认关闭门禁控制）与米游社 Cookie 绑定（`p绑定ck`，受 `enable_mys_account_commands` 默认关闭门禁控制）。
- **离线 Mock 兜底门禁（`mock_enabled: false`）**：默认关闭 `MockAdapter` 与 `DefaultMockMiyousheClient`，上游接口暂不可达或本轮暂无上报时诚实提示，不返回假 Mock 数据；上游未开发的 `@reserved` 占位接口（抽卡记录、实时便签、月度札记）不暴露任何指令、LLM 工具或帮助条目。
- **米游社个人账号安全门禁（`enable_mys_account_commands: false`）**：本仓库已在底层完整还原 `planet/mysapi/` 及 `planet/services/mys_account.py`，默认严格关闭：
  - **绝不暴露或响应**任何米游社个人账号指令（`绑定ck`、`解绑ck`、`资料`/`战绩`/`名片`、`签到`、`签到奖励`、`兑换码使用`/`兑换`/`cdk`、`一键兑换`）。
  - **在已启用范围内优先拦截含凭据的误发指令**（包括 `p绑定ck`、`p绑定 cookie ...`、`p更新 cookie ...` 等带 Cookie 特征的消息，截断并 `stop_event()`，既不写入 `bind.json`，也不回显原文或放行到模型）。
  - **默认帮助与 LLM Tools 不包含**任何账号绑定或米游社个人账号条目。
  - **米游社公开 BBS 资讯（`p资讯`/`p公告`/`p热帖`/`p攻略帖`/`p资讯订阅`）与公开兑换码查询（`p兑换码`/`pcode`）正常开放**，无需 Cookie。

> **安全边界提示**：AstrBot 宿主 `EventBus` 与事件 `TraceSpan` 在插件处理器执行之前即可能记录原始消息日志或追踪概要；因此即便已关闭账号功能，也不建议在群聊或聊天窗口中发送真实米游社 Cookie（如误发请尽快撤回并重置 Cookie）。

## 内置 AstrBot LLM Tools（全功能自然语言问答）

插件保留全部 `p` 前缀指令零退化，同时为已启用范围注册了 13 个严格只读的公开查询 LLM Tools（**严禁暴露**任何账号绑定、Cookie、米游社个人签到/兑换、社区发布/提交/加入等写操作或隐私工具）：

- **群聊自然语言触发门禁（`llm_tools_require_at_in_group: true`）**：默认在群聊中仅当消息**显式 `@bot`**（排除 `@all` 与只 `@他人`）或**回复 bot 自己的消息**时，才在 `on_llm_request` 阶段保留 `planet_*` 工具，普通群聊与主动回复会自动剥离全部 `planet_*` 工具以防误触发并节省工具 Schema Token；所有工具入口均做双重校验，非法直接调用返回空 `CallToolResult`。私聊开启 `allow_private` 时不受群聊 `@` 限制。
- **视觉类直出卡片图 + 纯文本类口语回复（`llm_tools_send_card: true`）**：
  - **视觉类工具**命中数据时直接复用路由渲染发送卡片图（`planet_query_shop` 发送格连商店看板截图后自动以 QQ 引用回复发出可复制星空码），发图成功后仅向模型返回精简状态摘要以防模型重复展开刷屏；当 `render_enabled=false`、`llm_tools_send_card=false` 或发图失败时平滑退回结构化纯文本。
  - **纯文本类工具**（`planet_query_guide`、`planet_query_codes`、`planet_query_news`，以及小栖地/花卉种子/星屿特产/邀请码/问答与空参未命中提示）直接返回清晰纯文本，由模型自然口语回复。

| 工具名称 | 模式 | 说明 |
| --- | --- | --- |
| `planet_search_codex` | 视觉卡片 | 综合检索物品/生物/家具/服饰/作物/花卉/菜谱图鉴详情卡 |
| `planet_list_codex` | 视觉卡片 | 浏览海洋生物/海岸生物/陆地生物/花卉杂交全流程/友邻/菜谱/家具/服饰/星屿星海地图整表（支持翻页） |
| `planet_search_recipe` | 视觉卡片 | 菜谱详情卡，或按菜名关键词/食材反查带完整配方的模糊候选卡 |
| `planet_search_flower` | 视觉卡片 / 纯文本 | `mode=hybrid` 发送花卉属性与聚焦杂交流程图；`mode=seed` 返回特色花卉种子与星空码纯文本 |
| `planet_search_neighbor` | 视觉卡片 | 友邻好感档案、能力、生日倒计时与送礼攻略卡片 |
| `planet_search_island` | 视觉卡片 / 纯文本 | 单岛物种图鉴卡、三区星海总图，或按特产/材料反查所在星屿 |
| `planet_query_veg_price` | 视觉卡片 | 今日菜价排行图与轮次倒计时（支持按农作物筛选与翻页） |
| `planet_query_shop` | 视觉卡片 + QQ 引用星空码 / 纯文本 | 格连商店去重（`dedup`）/ 详细（`detail`）看板截图并附带可复制星空码（支持关键词筛选与翻页）；`mode=habitat` 返回小栖地商品汇总纯文本 |
| `planet_query_trade` | 视觉卡片 | 星光小站寄售（`寄售`）与求购（`求购`）市场只读列表卡片（支持关键词与翻页） |
| `planet_query_community` | 视觉卡片 / 纯文本 | 只读社区综合查询：联机组队（`team`）、巨物排行（`ranking`）、社区活动（`activity`）、谷地工坊（`workshop`）、邀请码互助（`invites`）、知识问答（`qa`） |
| `planet_query_guide` | 纯文本口语回 | 公测前 7 天开荒攻略与避坑建议 |
| `planet_query_codes` | 纯文本口语回 | 当前生效中的官方兑换码、奖励与有效期 |
| `planet_query_news` | 纯文本口语回 | 米游社公开官方公告、社区热帖与精品攻略 |

## 多数据源架构（0–100 优先级调度）

所有外部查询经由 `DataSourceManager` 按 0–100 优先级降序调度，支持 TTL 缓存、断网陈旧缓存兜底与低优先级自动降级：
- `xbgd`（星光小站 `https://xbgd.sanha2333.cn/api`，默认 `85`）
- `holyfox`（Holyfox 兑换码库 `https://petiti-planet.holyfox.net/api/codes`，默认 `82`）
- `bugubook`（杏鲍菇手册菜谱源，默认 `80`）
- `miyoushe`（米游社公开 BBS `https://bbs-api.miyoushe.com`，`gids=10`，默认 `75`）
- `local`（随包静态知识库与本地 UGC 持久化，默认 `70`）
- `buyan`（Buyan 英文菜谱补集，默认 `60`）
- `mock`（离线兜底 Mock 源，默认关闭 `mock_enabled=false`，显式开启后返回带 `is_mock=True` 标注的示例数据，默认优先级 `20`）

## 安装与配置步骤

### 方式一：AstrBot WebUI 在线安装（推荐）

1. 打开 AstrBot WebUI -> **插件管理** -> **安装插件**。
2. 输入本仓库地址并安装：
   ```text
   https://github.com/boitar/astrbot_plugin_planet
   ```
3. 安装完成后重载或重启 AstrBot。

### 方式二：手动克隆安装

1. 将本仓库克隆到 AstrBot 的插件目录：
   ```bash
   git clone https://github.com/boitar/astrbot_plugin_planet.git <AstrBot目录>/data/plugins/astrbot_plugin_planet
   ```
2. 重载或重启 AstrBot。

### 配置说明

在 AstrBot WebUI -> 插件管理 -> `astrbot_plugin_planet` -> 配置中：
- `enabled_groups`：默认为 `[]`（全群启用）；如需仅对指定群启用，可设置为 `["你的群号"]`（非白名单群将静默跳过且不推送提醒）。
- `llm_tools_require_at_in_group`、`llm_tools_send_card`：默认均为 `true`（群聊仅 `@bot` 或回复 bot 时暴露自然语言工具；视觉类工具直接发送卡片图，商店附带 QQ 引用星空码）。
- `enable_account_binding`、`enable_mys_account_commands`、`mock_enabled`：默认均为 `false`，按需调整。
- 按需调整 `allow_private`、`render_enabled`、`render_backend`、`render_timeout_sec`、`render_cache_ttl_sec`、`reminder_enabled` 等选项并保存。

## 本地 Playwright 秒级卡片渲染（可选加速）

AstrBot 默认的远程文转图端点通常需要 6 秒以上；本插件默认启用 `render_backend = "auto"`，支持常驻本地无头 Chromium 渲染（~0.3–1s，命中 SHA-256 磁盘缓存时 ~5ms 秒出），且未安装 Playwright 时自动无感降级到 AstrBot `html_render` 或纯文本，不要求强制依赖。

如需开启本地快速渲染，请在 AstrBot 运行使用的 Python 环境中手动安装可选依赖：

```bash
pip install playwright
playwright install chromium
```

相关配置项说明：
- `render_backend`：`auto`（默认：优先本地 Playwright，不可用/失败自动降级 AstrBot `html_render`，再失败降级纯文本）、`local_playwright`（仅本地 Playwright，失败直接回退纯文本，不等待慢速远程 t2i）、`astrbot`（仅使用 AstrBot `html_render`）。
- `render_timeout_sec`：单次渲染超时秒数（默认 `10`，范围 `3..60`），同时约束本地 Playwright 与 AstrBot `html_render`。
- `render_cache_ttl_sec`：`<data_dir>/render_cache/` 下内容哈希 JPEG 缓存有效期秒数（默认 `600`，范围 `0..86400`；`0` 表示每次生成独立文件但仍自动清理超出上限的旧缓存）。

## 开发与代码检查

```bash
# 代码风格检查
ruff check .
```

## 相比上游 Planet-Plugin 的当前已知差异

- **运行平台与配置方式**：本项目为 AstrBot v4 原生 Python 插件，上游为 Yunzai-Bot TypeScript 插件；通过 AstrBot WebUI（`_conf_schema.json`）配置，不依赖 Yunzai 插件生态。
- **不移植 Yunzai `genshin` 插件联动**：AstrBot 无对应插件，当前只支持本地账号绑定与 `p绑定ck` 米游社 Cookie 绑定（均受默认关闭的安全门禁控制），不读取 genshin 共享角色、星空码或昵称。
- **插件自更新指令未移植**：上游的 `p检查更新` 与不带参数的裸 `p更新` 在本插件中不存在；本插件的 `p更新 [游戏名] <UID> <星空码>` 仅用于更新本地账号绑定，需带参数触发。
- **账号绑定与发布者名称**：已同步上游 2026-12-13 提交 `ffab715` / `bffd4d1` 的“游戏名可选”行为（`p绑定` / `p更新` 可省略游戏名，`p更新` 省略时保留原名，未填写时账号卡片显示 UID；社区发布者名称按本地游戏名 → 绑定时保存的昵称 → 当前群名片 → QQ 昵称 → UID 解析）。
- **安全默认值与渲染增强**：`enable_account_binding`、`enable_mys_account_commands`、`mock_enabled` 默认关闭；提供本地 Playwright 加速渲染、多平台提醒隔离与只读 LLM Tools 等 AstrBot 适配增强，详细说明见上文。
- **格连商店展示形式**：上游 12-12 起 `p商店` 默认输出按商品名聚合的分享图（shopshare）；本插件保留现有按星空码分组的看板图 + 可复制星空码列表（`p商店 详细` 查看未去重数据）。`p商店 发布` 返回商品结果图、`p一键兑换` 结果卡已对齐上游展示方案，`resources/data/gameta-items.json` 仅用于本机缩略图索引、不请求远程图片。

## 功能菜单图片

发送 `p帮助`（或 `p菜单`）、`p帮助 <模块名>` 会生成功能菜单图片：顶部横幅与指令前缀标签、按模块分组的图标与项数、每项命令标签与说明、以及「需绑定 / 管理」徽章。图片优先使用本地 Playwright（可选安装 `playwright` + `playwright install chromium`）或 AstrBot 文转图；两者都不可用或失败时，帮助菜单会自动改用内置 Pillow 渲染器出图（无需浏览器、无需联网），只有 Pillow 也失败或关闭 `render_enabled` 时才回退纯文本并给出提示。菜单视觉层级参考了 [euiko/petitplanet-plugin](https://github.com/euiko/petitplanet-plugin)（Mulan PSL v2.0）的设计思路，代码与图片资源均为本仓库自行实现。

## 开发与代码检查

- 上游原项目：[Petitopia/Planet-Plugin](https://github.com/Petitopia/Planet-Plugin) `v0.1.0`（基础迁移自 `main @ fe052f9`，2026-12-11；菜谱全量数据与缩略图已同步至 `main @ 81609a3`，2026-12-12，121 → 162 道菜谱及 161 张 `gameta-recipe` 中心缩略图，GNU AGPL-3.0）
- AstrBot 移植基础：[boitar/astrbot_plugin_planet](https://github.com/boitar/astrbot_plugin_planet) `v0.1.4`（本仓库在其基础上继续修改）
- 社区公开数据源：星光小站、Holyfox 兑换码库、杏鲍菇手册、Petit Planet Cookbook (Buyan)、谷地工坊、米游社公开版区
- 静态数据与无水印资源出处、版权与修改说明详见 [resources/ATTRIBUTION.md](./resources/ATTRIBUTION.md)
- **许可证**：本项目代码按 [GNU AGPL-3.0 License](./LICENSE) 授权，版权归原作者/原权利人所有；可在 AGPL-3.0 条款下使用、修改与分发。
- **游戏美术与第三方数据**：《星布谷地》游戏美术、官方图片、商标及第三方社区数据版权归原权利人/各数据源所有，本项目仅作玩家社群学习与交流引用，不以商业使用为目的；如权利人提出要求，将移除相关资源或内容。

## 测试

```bash
# 安装运行依赖与测试依赖（pytest、ruff）
pip install -r requirements-dev.txt

# 运行离线测试（无需真实网络或 AstrBot 宿主）
pytest -q

# 代码风格检查
ruff check planet tests
```
