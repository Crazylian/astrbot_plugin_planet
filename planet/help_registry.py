"""Dynamic help registry respecting local account-binding and Miyoushe personal-account gates."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class HelpItem:
    title: str
    desc: str
    commands: list[str]
    need_bind: bool = False
    admin_only: bool = False


@dataclass
class HelpModule:
    id: str
    title: str
    icon: str
    priority: int
    admin_only: bool = False
    items: list[HelpItem] = field(default_factory=list)


def build_help_modules(
    *,
    include_account_binding: bool = False,
    include_mys_account: bool = False,
    include_admin: bool = False,
) -> list[HelpModule]:
    """Build ordered help modules; gated account-binding & Miyoushe entries are omitted unless enabled."""
    community_items = [
        HelpItem(
            title="联机组队",
            desc=(
                "查看/加入/发布星光小站联机组队"
                if include_account_binding
                else "查看星光小站联机组队信息"
            ),
            commands=(
                ["组队", "组队 加入 <编号>", "组队 发布 <啊咪啦牌/飞行棋/街市转盘> <名称> <人数> <月/日 时:分>"]
                if include_account_binding
                else ["组队"]
            ),
        ),
        HelpItem(
            title="邀请码互助",
            desc=(
                "随机展示各邀请活动的邀请码（置顶必出），或分享自己的邀请码"
                if include_account_binding
                else "随机展示各邀请活动的邀请码（置顶必出）"
            ),
            commands=["邀请码", "邀请码 <邀请码/链接>"] if include_account_binding else ["邀请码"],
        ),
        HelpItem(
            title="巨物排行榜",
            desc=(
                "查看全站或指定物种巨物尺寸榜，或附截图提交记录"
                if include_account_binding
                else "查看全站或指定物种巨物尺寸榜"
            ),
            commands=(
                ["排行 [物种名]", "排行 提交 <物种> <尺寸> <次数>"]
                if include_account_binding
                else ["排行 [物种名]"]
            ),
            need_bind=include_account_binding,
        ),
        HelpItem(
            title="社区活动",
            desc="查看星光小站进行中的社区活动列表、搜索与详情",
            commands=["社区活动", "社区活动 <编号/关键词>"],
        ),
        HelpItem(
            title="谷地工坊",
            desc="查看或按关键词筛选星光小站星球分享与谷地工坊图纸",
            commands=["谷地工坊 [关键词]"],
        ),
        HelpItem(
            title="米游社公开资讯",
            desc="查看米游社星布谷地最新官方公告、社区热帖与精品攻略，支持群订阅推送",
            commands=["资讯", "公告", "热帖", "攻略帖", "资讯订阅"],
        ),
        HelpItem(
            title="兑换码库",
            desc="列出当前有效官方兑换码、奖励内容及有效期（Holyfox + 本地静态库合并）",
            commands=["兑换码", "code"],
        ),
        HelpItem(
            title="知识问答助手",
            desc="调用星光小站星谷互助问答助手（不可达时自动回退本地知识库）",
            commands=["智能问答 <你的问题>"],
        ),
    ]

    if include_mys_account:
        community_items.append(
            HelpItem(
                title="兑换码使用",
                desc="使用指定兑换码，或一键兑换当前全部可用官方兑换码",
                commands=["兑换码使用 <兑换码>", "一键兑换"],
            )
        )

    modules: list[HelpModule] = []

    if include_account_binding:
        modules.append(
            HelpModule(
                id="account",
                title="个人账号",
                icon="🪪",
                priority=10,
                items=[
                    HelpItem(
                        title="绑定游戏信息",
                        desc="绑定 UID + 星空码，游戏名选填；同一 QQ 可绑定多个本地账号",
                        commands=["绑定 [游戏名] <UID> <星空码>"],
                    ),
                    HelpItem(
                        title="更新游戏信息",
                        desc="更新指定 UID 的星空码；省略游戏名时保留原名",
                        commands=["更新 [游戏名] <UID> <星空码>"],
                    ),
                    HelpItem(
                        title="切换当前账号",
                        desc="切换当前激活的本地星布谷地账号",
                        commands=["切换 <UID>"],
                    ),
                    HelpItem(
                        title="查看绑定信息",
                        desc="查看本人或 @他人 的绑定账号列表与当前账号",
                        commands=["我的", "绑定信息", "绑定信息 @某人"],
                    ),
                    HelpItem(
                        title="解除绑定",
                        desc="解除当前账号绑定；可用「解绑 <UID>」解除指定账号",
                        commands=["解绑", "解绑 <UID>"],
                    ),
                ],
            )
        )

    modules.extend(
        [
            HelpModule(
                id="codex",
                title="星谷图鉴",
                icon="📘",
                priority=20,
                items=[
                    HelpItem(
                        title="图鉴详情",
                        desc="查看物品/生物/家具/服饰/花卉/菜谱/作物详细资料，支持模糊搜索",
                        commands=["图鉴 <名称>", "物品 <名称>", "生物 <名称>", "服装 <名称>"],
                    ),
                    HelpItem(
                        title="各类图鉴整表",
                        desc="查看生物、家具、服饰、花卉、友邻、菜谱完整列表",
                        commands=["海洋生物列表", "海岸生物列表", "陆地生物列表", "家具列表", "服饰列表", "花卉列表", "友邻列表", "菜谱列表"],
                    ),
                    HelpItem(
                        title="菜谱与食材反查",
                        desc="查看菜谱详情，或按菜名关键词/食材（含蔬菜类、水果类等通用分类）查询并直接显示配方",
                        commands=["菜谱 <菜名>", "菜谱 <食材名>", "菜谱列表"],
                    ),
                    HelpItem(
                        title="花卉与杂交路线",
                        desc="查看花卉属性与聚焦杂交血缘流程图，或整族全流程图",
                        commands=["花卉 <花卉名>", "花 <花卉名>", "花卉列表"],
                    ),
                    HelpItem(
                        title="友邻好感档案",
                        desc="查看友邻出身、生日、能力与送礼喜好攻略",
                        commands=["友邻 <名字>", "好感 <名字>", "友邻列表"],
                    ),
                    HelpItem(
                        title="星屿图鉴与特产反查",
                        desc="查看三区 36 岛星海地图、单岛物种图鉴或按材料反查所在星屿",
                        commands=["星屿列表", "星屿 <岛屿名>", "星屿特产 <材料名>"],
                    ),
                    HelpItem(
                        title="开荒与攻略查询",
                        desc="查看公测前 7 天开荒清单、避坑指南与关键词攻略检索",
                        commands=["攻略", "开荒 [第N天/关键词]"],
                    ),
                ],
            ),
            HelpModule(
                id="trade",
                title="星谷交易",
                icon="💰",
                priority=30,
                items=[
                    HelpItem(
                        title="今日菜价",
                        desc=(
                            "查看/筛选星光小站今日菜价排行与轮次倒计时，或按预设顺序发布三档菜价"
                            if include_account_binding
                            else "查看/筛选星光小站今日菜价排行与轮次倒计时"
                        ),
                        commands=(
                            ["菜价", "菜价 <农作物>", "菜价 图片 [页码]", "菜价 发布 <价1> <价2> <价3>"]
                            if include_account_binding
                            else ["菜价", "菜价 <农作物>", "菜价 图片 [页码]"]
                        ),
                    ),
                    HelpItem(
                        title="格连商店与小栖地",
                        desc=(
                            "查看去重/详细商品看板、按商品名筛选、小栖地相关汇总与发布"
                            if include_account_binding
                            else "查看去重/详细商品看板、按商品名筛选与小栖地相关汇总"
                        ),
                        commands=(
                            ["商店", "商店 <商品名>", "商店 <页码> [商品名]", "商店 详细 [页码]", "商店 小栖地相关", "商店 发布 <商品1> <商品2>"]
                            if include_account_binding
                            else ["商店", "商店 <商品名>", "商店 <页码> [商品名]", "商店 详细 [页码]", "商店 小栖地相关"]
                        ),
                    ),
                    HelpItem(
                        title="特色花卉种子",
                        desc="查看/筛选星光小站特色花卉种子星球星空码",
                        commands=["花卉种子", "花卉种子 <花卉名>"],
                    ),
                    HelpItem(
                        title="寄售与求购市场",
                        desc=(
                            "查看或发布星光小站寄售/求购信息"
                            if include_account_binding
                            else "查看/筛选星光小站寄售与求购信息"
                        ),
                        commands=(
                            ["寄售 [页码] [物品名]", "求购 [页码] [物品名]", "寄售 发布 <物品> [数量] [价格]", "求购 发布 <物品> [数量]"]
                            if include_account_binding
                            else ["寄售 [页码] [物品名]", "求购 [页码] [物品名]"]
                        ),
                    ),
                ],
            ),
            HelpModule(
                id="community",
                title="星谷社区",
                icon="🌌",
                priority=40,
                items=community_items,
            ),
            HelpModule(
                id="reminder",
                title="全局提醒",
                icon="🔔",
                priority=90,
                items=[
                    HelpItem(
                        title="定时提醒管理",
                        desc="查看本群提醒状态，或单独开启/关闭活动提醒、菜价刷新提醒（11:00/19:00）、活动截止提醒（默认全群关闭）",
                        commands=["提醒", "提醒 设置", "提醒 开 活动|菜价|截止", "提醒 关 活动|菜价|截止"],
                    ),
                ],
            ),
        ]
    )

    if include_mys_account:
        modules.append(
            HelpModule(
                id="mys",
                title="米游社查询",
                icon="🛰️",
                priority=15,
                items=[
                    HelpItem(
                        title="绑定米游社 Cookie",
                        desc="绑定米游社 CK 并同步星布谷地角色 UID（建议私聊发送）",
                        commands=["绑定ck <Cookie>", "解绑ck"],
                    ),
                    HelpItem(
                        title="米游社资料与战绩",
                        desc="查询本人/@他人已绑定战绩，或按米游社 UID/昵称查询公开资料",
                        commands=["资料", "米游社资料 <UID/昵称>", "战绩", "名片"],
                    ),
                    HelpItem(
                        title="米游社每日签到",
                        desc="执行星布谷地米游社每日签到或查看本月签到奖励日历",
                        commands=["签到", "签到奖励"],
                    ),
                ],
            )
        )

    filtered = [m for m in modules if include_admin or not m.admin_only]
    filtered.sort(key=lambda m: m.priority)
    return filtered


def find_help_module(
    name: str,
    *,
    include_account_binding: bool = False,
    include_mys_account: bool = False,
    include_admin: bool = False,
) -> HelpModule | None:
    q = (name or "").strip().lower()
    if not q:
        return None
    for mod in build_help_modules(
        include_account_binding=include_account_binding,
        include_mys_account=include_mys_account,
        include_admin=include_admin,
    ):
        if mod.id.lower() == q or q in mod.title.lower():
            return mod
    return None
