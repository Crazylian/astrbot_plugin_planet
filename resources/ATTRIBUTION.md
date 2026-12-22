# 资源、数据与代码出处说明 (Attribution)

## 代码来源与修改说明

本项目基于以下开源项目移植并继续修改，整体遵循 **GNU AGPL-3.0 License**（见根目录 [`LICENSE`](../LICENSE)），版权归原作者/原权利人所有：

- **上游原项目**：[Petitopia/Planet-Plugin](https://github.com/Petitopia/Planet-Plugin) `v0.1.0`（Yunzai-Bot / TypeScript 插件，基础版本 `main` 分支 [`fe052f9`](https://github.com/Petitopia/Planet-Plugin/commit/fe052f90b94b0e532090ce86f1c44f2e05f53ec3)，2026-12-11，GNU AGPL-3.0）
- **AstrBot 移植基础**：[boitar/astrbot_plugin_planet](https://github.com/boitar/astrbot_plugin_planet) `v0.1.4`（将上游重写为 AstrBot v4 原生 Python 插件，并同步上游菜谱数据与缩略图）
- **功能菜单设计参考**：[euiko/petitplanet-plugin](https://gitee.com/euiko/petitplanet-plugin)（Yunzai 插件，Mulan PSL v2.0）。仅参考其菜单信息层级（横幅、前缀标签、分组卡片）；未复制其源码或图片资源，HTML/Pillow 菜单实现为本仓库原创。
- **本仓库修改**：[Crazylian/astrbot_plugin_planet](https://github.com/Crazylian/astrbot_plugin_planet)（在 `boitar/astrbot_plugin_planet` 基础上继续修改；账号“游戏名可选”与社区发布者昵称回退顺序已对齐上游 2026-12-13 提交 `ffab715` / `bffd4d1`；`p商店 发布` 结果图与 `p一键兑换` 结果卡分别对齐上游 `src/apps/shop.ts` 的 `publish()` 与 `src/apps/code.ts` 的 `redeemAllCodes()` 展示方案，其他同步与修改以仓库提交记录为准）

本目录下全部静态数据（`data/*.json`、`data-full/*.json`、`data/alias.yaml`、`data/device.yaml`）与无水印图片资源（`common/images/`、`img/`、`img-manifest.json`）均完整迁移自开源项目 **[Petitopia/Planet-Plugin](https://github.com/Petitopia/Planet-Plugin)** **`v0.1.0`（基础版本 `main` 分支 [`fe052f9`](https://github.com/Petitopia/Planet-Plugin/commit/fe052f90b94b0e532090ce86f1c44f2e05f53ec3)，2026-12-11，GNU AGPL-3.0 License）**；其中菜谱全量数据（`data-full/recipes.json`）、图片清单（`img-manifest.json`）与 161 张 `gameta-recipe` 中心缩略图（`img/gameta-recipe-*.webp`）已同步上游 **[`81609a3`](https://github.com/Petitopia/Planet-Plugin/commit/81609a300a4ab5a02274c84df692c6ce3d7c19b0)（2026-12-12，121 → 162 道菜谱及 161 张 `gameta-recipe` 中心缩略图）**。

其中 `data/gameta-items.json`（物品/菜谱名 → gameta.gg 缩略图 ID 映射，共 1879 条）同步自上游 `dev` 分支 [`114bfa1`](https://github.com/Petitopia/Planet-Plugin/commit/114bfa14650432b3ab915cc8a6e1c0a022b55974) 的 `resources/data/gameta-items.json`。本插件仅用该映射的键名索引本机 `img-manifest.json` 缩略图，不直接请求 gameta.gg 远程图片。

## 社区公开数据与参考来源
- [Petitopia/Planet-Plugin](https://github.com/Petitopia/Planet-Plugin) `v0.1.0`（基础迁移 `main @ fe052f9`，2026-12-11；菜谱与缩略图同步 `main @ 81609a3`，2026-12-12，原 Yunzai-Bot TypeScript 插件）
- [boitar/astrbot_plugin_planet](https://github.com/boitar/astrbot_plugin_planet) `v0.1.4`（AstrBot v4 Python 移植基础）
- [星光小站](https://xbgd.sanha2333.cn)（公开社区接口与玩家共建行情/商店/组队/活动）
- [Holyfox Petit Planet 兑换码库](https://petiti-planet.holyfox.net/api/codes)
- [杏鲍菇手册](https://bugubook.cn)
- [Petit Planet Cookbook (Buyan)](https://blog.buyan.me)
- [谷地工坊](https://petitmaker.com.cn)
- 米游社《星布谷地》官方与星空街市公开版区（`gids=10`）

## 版权与使用声明
- 本项目代码按 [GNU AGPL-3.0 License](../LICENSE) 授权，版权归原作者/原权利人所有；可在 AGPL-3.0 条款下使用、修改与分发。
- 《星布谷地》游戏美术、官方图片、商标与相关素材版权归米哈游及原权利人所有；第三方社区数据（星光小站、Holyfox 兑换码库、杏鲍菇手册、Buyan Cookbook、谷地工坊、米游社公开版区等）版权归各原作者/权利人所有。
- 上述游戏美术、官方图片与第三方社区数据仅作玩家社群学习与交流引用，不以商业使用为目的；如权利人提出要求，将移除相关资源或内容。
- 本插件为非官方玩家自制插件，三测与社区整理数据仅供参考，具体以游戏内正式内容为准。
