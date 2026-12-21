# AutoEpicSeven-plus 个人开发仓总导航

## 目标

在完整追踪官方上游（尤其是国际服限时/特别活动脚本与时间表）的前提下，维护 `AutoEpicSeven-plus` 个人增强功能、稳定性与性能调优以及 AI 统一控制面（本机 API / CLI / stdio MCP）。

## 关键决定

- **仓位与分支**：仓库位于 `<repo-root>`；`origin` 指向 `Weicoz/AutoEpicSeven-plus`，`upstream` 指向 `Rea1-ms/AutoEpicSeven`；`master` 干净追踪 `upstream/master`，`plus` 为增强发布主干，`local-dev` 为日常开发分支，版本号遵循 `<上游版本>-plus.<N>`（当前 `v0.0.1-plus.1`）。
- **防覆盖 + 防漏更**：关闭 `config/deploy.yaml` 的 `AutoUpdate: false`；通过 GitHub Actions（`.github/workflows/sync-upstream-master.yml`）每日同步上游 `master`，并经 `scripts/sync_upstream.py` 一键检查新活动脚本与安全 rebase。
- **AI 控制面**：采用「WebUI 同进程隔离端口 `127.0.0.1:22670` + 零依赖 `aesctl.py` / `aes_mcp.py`」架构，零新增第三方依赖，与 WebUI 共享 `ProcessManager` 互斥锁，不暴露至公网穿透端口 `22669`。

## 当前已落地改动（相对 `upstream/master`）

1. `2c0a0c99`：扩大主界面「名助手艾莲西亚的事件手册」入口 `MAIN_GOTO_ALENCIA_HUB` 纵向搜索框至 `y=620`，兼容 6 图标布局。
2. `e8300375`：支线剧情推进优化（10s 无扣体安全重试防动画吞点、三位数 OCR 噪点拦截 + 低体力双帧确认、网络重连重置超时；127/127 回归测试通过）。
3. `7277bc57`：同进程本机控制 API（`module/local_api/server.py`）、零依赖 CLI（`aesctl.py`）与 stdio MCP（`aes_mcp.py`）。
4. `ce0854b6`：上游同步与新活动检测（`scripts/sync_upstream.py` + `GET /api/v1/upstream` + `aesctl.py upstream` + `aes_upstream` 第 7 个 MCP 工具 + 每日自动同步 `master` workflow）。
5. `934dd8b0`：补充 Tailscale Serve 固定远程访问方案说明。
6. 控制面加固与标准验证门禁：修复 IPv6 `Host` 校验、`replace_running` 停止超时防误报、配置键白名单与类型校验、并发写锁；新增 `tests/webui/test_sync_upstream.py` 与 `scripts/verify.py`（`weicoz-verify` 快检/全检与标准结论行）。
7. 讨伐异界服务端托管上限修复：在 `tasks/dungeon/repeat.py` 按步长放宽服务端托管配置上限（普通 `50` / 异界 `100`）与计数器 OCR 安全上界（普通 `100` / 异界 `200`），解决 `2/74` 等高上限讨伐异界计数器被 `<= 50` 误拒导致 30s 超时的问题，并补齐单测。
8. 扩展层提速瘦身、属性测试与形式化不变量审计（`v0.0.1-plus.1`）：
   - 关键路径提速：`LocalApiClient` 切换 `http.client` HTTP/1.1 Keep-Alive + Token mtime 缓存，`server.py` 增加元数据 mtime 缓存与反向块读日志，`sync_upstream.py` 并发执行只读 git 命令，`nemu_ipc.py` 缓存分辨率并改用 `np.empty` 零初始化截屏缓冲（核心路径提速 1.7x–15.6x）；
   - 自研扩展代码去重瘦身：合并公共层并改为表驱动声明式分发，整体自研扩展代码精简 >30% 且 0 行为破坏；
   - 属性测试与不变量闭环：新增纯标准库随机属性测试与反例缩减器 [tests/test_local_properties.py](../tests/test_local_properties.py)，新增形式化不变量证明报告 [docs/invariants_audit.md](invariants_audit.md) 与可执行校验脚本 [scripts/verify_invariants.py](../scripts/verify_invariants.py)（发现并全部修复 8 项真实反例，`--strict` 18/18 通过）。
9. 月塔国际服闭环修复、月塔独立配置接入控制面与支线/剧情推进 P2-P3 优化：
   - 月塔入口与休赛快退：`AUTOMATON_TOWER_ENTRY` 搜索区扩宽至赛季卡片区全宽 `(280, 160, 1260, 260)` 并按匹配偏移动态点击（自动钳制屏内坐标）；当前屏未命中时支持最多 2 次横滑找卡，滑到底无变化或连续 3 帧稳定未发现入口即记录 `Automaton Tower: not in current season rotation`（`exit_reason="not_in_rotation"`）并快速退出返回大厅；`tasks/automaton_tower/entry.py` 解除 `server.lang == "cn"` 硬限制，按语言实际资源动态启用 `TOWER_STAGE_CONFIRM`。
   - 月塔独立配置接入控制面：新增 `GET/POST /api/v1/automaton-tower/settings` 端点（复用 Bearer 鉴权、本机 Host 防护与 `safe_component` 校验），经 `ProfileStore` 安全读写 `stamina`、`active_profile`、`debug_enabled` 并列出 `profiles`；同步新增 `aesctl.py tower-config get/set` 与第 8 个 MCP 工具 `aes_tower_config`。
   - 支线/剧情推进 P2-P3 优化：`side_story_push.py` 备战体力读取严格凑齐 3 帧一致前 `continue` 防抖；`story_skip.py` 将 `EPISODE_STORY_SKIP_CONFIRM` 与 `COMBAT_RESULT_CLEAR` 点击间隔优化至 `1.0s`，并在 `story_intro_visible` 连续停留超 `3s` 无跳过键时允许补点 1 次。
10. 竞技场未配戴装备弹窗开关与讨伐快速/托管稳定性修复：
   - 竞技场弹窗配置开关：在 `Arena` 新增 `Arena.Arena.IgnoreUngearedHeroPopup`（`Arena_IgnoreUngearedHeroPopup`，默认 `False` 关闭）；关闭时严格保持原安全停止/取消路径；显式开启后，经 `tasks/arena/unequipped_popup.py` 先行校验零消费/零天空石拦截词（天空石/购买/补充/商店/钻石/旗帜等），确认无风险后优先单点右侧「不再显示」`(855, 556)`（找不到则回退「确认」`(639, 556)` 或 `POPUP_CONFIRM`），并设 3 次点击上限。
   - 讨伐托管置灰开关保护：`tasks/dungeon/repeat.py` 对 `PRIORITIZE_OWNED_STAMINA_OFF` 增加有界点击上限（最多 3 次，未切换则继续）并在 `leif_count <= 0` 时直接跳过点击，避免置灰按钮死循环。
   - 快速战斗 90s 等待上限：`tasks/dungeon/execute.py` 新增 `FAST_COMBAT_WAIT_TIMEOUT_SECONDS = 90`，在快速战斗期间临时放宽 `device.stuck_timer` 并在 `finally` 恢复与重置，以 90s 独立计时器约束 `FAST_COMBAT_WINDOW` 结算等待，避免 10/10 地狱讨伐超 60s 误触发 `GameStuckError`。
11. 国际服子区服重置时间可选配置（`Alas.Emulator.ServerRegion`）：
   - 在配置 schema（`argument.yaml`、`args.json`、`config_generated.py`、`config_updater.py`、`template.json` 与 5 语种 i18n）新增 `Alas.Emulator.ServerRegion`（默认 `Asia` 保持 `02:00` 100% 兼容上游，支持 `Global`=`18:00`、`Europe`=`11:00`、`Asia`/`Korea`/`Japan`=`02:00`，仅对 `OVERSEA-*` 生效，`CN-Official` 恒为 `03:00` 且在 WebUI 自动隐藏）。
   - `module/config/server.py:get_server_update(package_or_server, region=...)` 与 `module/config/config.py:config_override()` 协同解析子区服重置时间并写入全部任务 `Scheduler.ServerUpdate`；`tasks/knights/shop.py` 无绑定回退路径同步透传 `Emulator_ServerRegion`；补齐离线回归单测 `tests/core/test_server_region.py`。
12. 日常任务链路确定性提速、红队加固与团员商店单购弹窗修复（零降标、零漏领）：
    - `MissionReward` 调度合并与 OCR 容错：新增 `schedule_mission_reward_review()`（`tasks/mission_reward/scheduling.py`）与 `DailyBudget` 延迟复核门禁（`tasks/mission_reward/planning.py`）；当日完整 `DailyPlan` 已存在、低权单项任务（`Gacha` / `SanctuaryDaily`）累加后仍严格 `< 100` 活跃且后续日常任务已到期时，在严格保留 `max(10min, TaskHoardingDuration + 5min)` 刷服余量且全链路单源复用 `current_now` 时钟的前提下合并至 4 分钟有界窗口（不后推既有更早计划），消除日常链中段无效切页；若后续触发超额度 `extra=True` 消耗，门禁强制先回查声望页；修复 `tasks/mission_reward/daily.py` 单侧缺失括弧（如 `【每日 使用行动力!`）导致的漏行误判与 5 分钟重试循环。
    - `Arena` 无效 OCR 短路与多轮安全缓存：`tasks/arena/npc_combat.py` 新增 `_fast_battle_times_has_signal()` 像素预检与 `0 <= remaining <= total` 严格入缓存校验，当 `FAST_BATTLE_OFF` 隐藏计数器时跳过无效 0.5–2.0s OCR 并设 3 次切换上限防暗色 `0/10` 死循环；同次连续多轮快战在剩余次数 `> 2` 时复用确认递减值，遇到 `handle_popup_cancel` 回退、`BATTLE_START` 停留在备战页重试（含 `FAST_BATTLE_OFF` 回弹关闭切回备战补齐 `AUTO_FIGHT` 检查）、`FAST_BATTLE_LOCKED` 或剩余 `<= 2` 立即清空缓存重测真实 OCR。
    - 高频日常热路径与安全闭环：`tasks/store/current.py` 在传承石商店未发生横向滑动时跳过无效往返切页与冷却；`tasks/mail/mail.py` 仅在 `after_state.valid`、`after_count.valid`、`receive_available` 为真且 `after_count > 0` 时复用稳定帧观测，其余（含无领取按钮或 `count == 0`）一律丢弃回退新鲜截屏二次确认；`tasks/gacha/gacha.py` + `tasks/gacha/result.py` 采用 `0.5s` 动画采样并对十连洁净确认强制 `>= 3` 帧且 `>= 1.0s` 时间窗，连抽过渡不提前重置节流；`tasks/sanctuary/sanctuary.py` 统一 `handle_touch_to_close(interval=1)`；`tasks/pets/pets.py` 确认免费领养按钮消失后再进入结果等待，且在领养弹窗可见且结果未落盘前同时阻断 `handle_ad_buff_x_close` 与 `ui_additional()`。
    - `KnightsShop` 多库存单购确认弹窗与余额/价格防卡死修复：`tasks/knights/shop.py` 修复「金光传承石（2/2）」等走 `BUY_CONFIRM_SINGLE` 单购弹窗的多库存商品被 `total(1) != before(2)` 误拒卡死 30s 的问题；对全部单购弹窗（含 `before == 1` 无额外 OCR 路径）按 `confirm.button_offset` 校验绿按钮纯底色区（距 `SHOP_PRICE_ACTIVE` `<= 25` 且 `G - max(R, B) >= 18`，拒绝去饱和纯灰/冷灰禁态）与非天空石货币图标区（`SKYSTONE_ICON` 模板 + 青蓝像素双重拦截），对多库存单购附加中文锚定正则 `剩余...(\d+)次` 与单价精确核对并按单件步进完成采购；新增 `parse_balance_amount` 仅将孤立零字形（`o`/`O`/`〇`/`０`）安全归一为 `0`（不弱化通用 `parse_amount`），卡片货币图标匹配采用 `0.74` 阈值 + 跨货币互斥校验解决底部卡位亚像素偏移漏匹，并对余额/卡片价格连续 5 帧不可读增加有界本轮跳过（不写入完成记录），避免 60s `GameStuckError` 卡死整趟团商；补齐 34 项正向+对抗离线回归单测 [tests/core/test_daily_speed_optimizations.py](../tests/core/test_daily_speed_optimizations.py)。
13. 欧多马顿塔（`AutomatonTower`）双周自动闭环与考验殿堂（`HallOfTrials`）零成本自动化：
    - 公共赛季倒计时模块（[tasks/base/season_countdown.py](../tasks/base/season_countdown.py)）：统一解析「剩余XX天 / 小时 / 分钟」倒计时，按 `Scheduler.ServerUpdate`（含国际服子区服重置时刻）精确对齐下赛季重置时间戳，并提供体力自然恢复推迟计算（5 min/体，钳制 `[30, 240]` 分钟）。
    - 欧多马顿塔（`global_cn`）新赛季闭环与自动排程：补齐 `global_cn` 脱敏资产（新赛季选阶段页 `AUTOMATON_TOWER_LANDING_CHECK.2`、`AUTOMATON_TOWER_ENTER.2`、`stage/TOWER_STAGE_1..4`、`TOWER_STAGE_5_UNSELECTED`/`SELECTED`、`entry/TOWER_STAGE_CONFIRM`、`AUTOMATON_TOWER_CLEAR_RETURN` 与阵亡换人 5 件脱敏控件资产）；新增配置 `AutomatonTower.AutomatonTower.TargetStage`（默认 `5`，`0` 保持当前）、`AutomatonTower.AutomatonTower.AutoReplaceDeadHero`（默认 `false`）、`AutomatonTower.AutomatonTower.SmartDevicePreset`（默认 `none`，支持 `violet_front` 菲奥雷托前排主核确定性三卡 OCR 打分选卡，未启用自定义 YAML 方案时生效且绝不因未知新装置触发 `RequestHumanTakeover` 卡死）与双周排程接入（`config/template.json` 默认 `Enable: false`，`config_override()` 纳入 40 天赛季白名单防 24h 上限热循环）；开启 `AutoReplaceDeadHero` 后，备战页检测到 HP 0% 阵亡图标（橙色心翼）时自动打开「管理队伍」从右侧战力列表换存活角色顶替（点击位置严格位于阵亡图标下方 `>=137px`，绝不花雌蕊圣叶复活，遇任何复活/雌蕊/天空石/商店弹窗立即取消并安全中止），关闭时检测到阵亡立刻安全退出（`dead_hero_in_team`）；通关 25 层按剩余倒计时延后至下赛季重置，体力不足时严守 0 天空石 / 默认 0 生命之叶红线，退出前先只点左侧「取消」关闭「行动力不足」弹窗并安全退回大厅后按自然恢复排程；`GET/PUT/POST/PATCH /api/v1/automaton-tower/settings`、`aesctl.py` 与 `aes_mcp.py` 同步读写 `target_stage`、`auto_replace_dead_hero`、`smart_device_preset` 与 `scheduler_enable`。
    - 考验殿堂（`HallOfTrials`，`tasks/hall_of_trials/`）：新增 `page_combat -> page_combat_season -> page_hall_of_trials -> page_hall_of_trials_prepare` 页面路由（`page_hall_of_trials_prepare` 优先于通用备战标题，避免与月塔备战误判）及全套 `global_cn` 脱敏资产；自动关闭「上赛季挑战最高分数达成者 → 全新首领赛季开始」与奖励信息弹窗；一般模式（0 体力 0 门票）下依据「没有排名 / 没有分数」与分数 OCR 实现本赛季幂等去重（默认 `SkipIfRanked: true` 已出分直接延后至下赛季重置）；未出分时复用现有预设队伍开战并确保 AUTO/二倍速与结算退出，空间+关键词双重拦截「挑战模式」、天空石/商店消费弹窗及未佩戴装备弹窗；`config/template.json` 默认 `Enable: false`；补齐 [tests/automaton_tower/test_biweekly_closed_loop.py](../tests/automaton_tower/test_biweekly_closed_loop.py) 与 [tests/hall_of_trials/test_hall_of_trials.py](../tests/hall_of_trials/test_hall_of_trials.py) 离线正向与对抗回归单测。
14. 商店外侧栏下移导致征服点数商店入场超时修复（`tasks/store/current.py`）：
    - 根因：左侧活动项增多后，外侧栏 `商店` / `交易所` 整体下移约 `70px`（`CONQUEST_POINTS_STORE_ENTRY` 落于 `(27, 598.25)`），叠加亚像素重采样与较亮左下星云底色，使默认 `match_template(similarity=0.85)` 降至 `0.8108` 触发 `Store: enter conquest_points_store timeout`。
    - 修复：在 `CurrentStore._load_sub_store_entry_search()` 将外侧栏纵向搜索下界扩展至 `y=715`（为后续活动项预留整行余量）；在 `_enter_sub_store()` 新增外侧栏入口/选中态颜色保护回退（`_click_sub_store_entry`：`similarity=0.76, threshold=35`；`_match_sub_store_check`：`similarity=0.78, threshold=30`），既稳健命中下移图标又通过均值颜色校验拒绝暗化奖励/购买弹窗误点；补齐离线回归单测 [tests/store/test_conquest_store_entry.py](../tests/store/test_conquest_store_entry.py)（含真实暗化弹窗对抗用例）。
15. 日志脱敏漏洞修复与结构化耗时台账（`module/local_api/run_journal.py`）：
    - 修复 `module/handler/sensitive_info.py:handle_sensitive_logs()` 原空壳直返漏洞，改为调用纯标准库 `redact_sensitive_logs()`，覆盖中英文显式 UID（含引号/括号/16 位及空格分隔）、中国大陆手机号（含 `+86`/`0086`）、邮箱、Unicode/含空格宿主机用户路径与 `/root/`、线性扫描 PEM 私钥（含未闭合与同行多块）、JWT/Bearer/Basic/云厂商 API Key/驼峰与不限段 KV/完整 Cookie/URL 凭据与私网 IPv4（含句末）/非回环及 IPv4 映射 IPv6；对常见游戏数值键（`gold`/`damage`/`stamina` 等）、战斗时间、关卡编号、`SecretShop` 日志、本机回环地址与占位符路径保持不误伤且严格幂等。
    - 新增 Fail-Safe 轻量 `log/runs.jsonl` 结构化台账（`schema_version=1.0.0`，`+08:00` 时间戳，支持 `AES_RUNS_LOG` 覆盖、跨进程文件锁保护的 5 MiB 自动轮转至 `runs.jsonl.1`），并在 `module/alas.py:run()` 收口及 `module/local_api/server.py` 写操作/关键查询/错误请求收口追记脱敏耗时记录（对高频重复 401/403 做窗口限频聚合防刷爆）；补齐离线回归单测 [tests/core/test_run_journal.py](../tests/core/test_run_journal.py)。
16. Arena 周结算窗口误判修复与优雅延期（`tasks/arena/entry.py`、`tasks/arena/arena.py`）：
    - 根因：结算判断原硬编码「周日 20:00 至周一 02:00（UTC+8）」，未按 `Alas.Emulator.ServerRegion`/`Scheduler.ServerUpdate` 推导；本机国际服 `Global` 子服重置为 `18:00`，实际结算窗口为周一 `12:00 ~ 18:00`，导致周一 `00:37/01:08/01:39` 被误判为结算期而走仅 NPC 页分支，正常竞技场页未被识别、45s 后返回 `failed` 反复计入 `TaskFailed` 并触发 `CRITICAL`。
    - 修复：`arena_settlement_window()`/`is_arena_settling_period(now, server_update)` 按配置的服务器重置时刻计算「每周一重置前 6 小时」窗口（Asia/CN `02:00` 保持原窗口，Global `18:00` 为周一 12:00–18:00，Europe `11:00` 为周一 05:00–11:00；非法值回退 `02:00`；`scheduler` 属性缺失时按 `PackageName`/`ServerRegion` 回退），并新增边界单测；结算入口同时接受正常竞技场页，`common entry` 点击上限 3 次且总动作上限 8 次、不再重置 45s 超时计时器（避免 `GameTooManyClickError`），超时日志记录 `page/arena/settling_npc/hub/weekly_rewards/common_entry_clicks/actions` 诊断并返回 `settling_unavailable`，`Arena.run()`（含 NPC 会话恢复后重入）直接 `task_delay(server_update=True)` 后抛 `TaskDeferred` 延期至结算结束，不再计失败/CRITICAL，全程停止盲点与消费；补齐 [tests/arena/test_entry.py](../tests/arena/test_entry.py) 与 [tests/arena/test_rules.py](../tests/arena/test_rules.py) 离线回归。
17. 轻量结构化故障台账与近 24h 其它失败修复（`module/local_api/run_journal.py`、`module/alas.py`、`tasks/dungeon/repeat.py`、`tasks/mission_reward/daily_reward.py`、`tasks/item/data_update.py`）：
    - 新增 Fail-Safe `log/faults.jsonl`（`schema_version=1.0.0`，支持 `AES_FAULTS_LOG`/`AES_RUNS_LOG` 同目录回退），记录 `fault_id`、`fingerprint`（脱敏后任务+错误码+摘要+页面状态的 SHA-256 前 16 位）、`first_seen/last_seen/occurrences`、`task/error_code/summary/page_state/task_state/snapshot_dir/log_file/repro`，同指纹跨进程加锁去重聚合；`module/alas.py:run()` 在任务异常与调度 `TaskFailed`/`GameStuckError` 路径回填 `fault_id` 到 `runs.jsonl`，并对结构化键名敏感字段（`uid/phone/email/token/password/cookie/credential/path` 等）做键级脱敏、对 ROOT 外绝对宿主机路径统一替换 `<HOST_PATH>`（`repro` 使用控制面接受的 CamelCase 任务名，`ui_goto`/页识别同步刷新当前页，任务启动清空陈旧页面状态）；补齐 [tests/core/test_fault_journal.py](../tests/core/test_fault_journal.py)。
    - 近 24h 其它失败：`Combat` 00:38 `GameStuckError` 为 `NETWORK_ERROR_ABNORMAL` 重试后服务端返回「无法开始托管战斗，请稍后重试」弹窗（`TOUCH_TO_CLOSE` 匹配）未被起始循环处理；现点击关闭、等待下一帧确认（若已开始则正常返回成功），确认未开始后置 `_repeat_combat_start_rejected` 并由 `Combat.run()` 以 `TaskDeferred` 走 30 分钟重试而非卡死重启/计失败。`MissionReward` 00:33/00:34 与 `DataUpdate` 12:06 的 `TaskFailed` 属不完整观测安全门禁（保留原失败/重试逻辑并改以 `TaskDeferred` 延期重试，区分具体原因，且连续延期 3 次触发熔断计为失败，避免无限静默重试）；`MissionReward` 11:33 卡在「回归纪念签到活动」确认弹窗属缺少对应关闭资产（需实机取证后补资产，报告留痕，不盲点）。
18. 次日 03:00 体力预留规则（2026-12-21 主人规则，`tasks/base/stamina_reserve.py`）：
    - 底线公式：`floor(now)=clamp(cap-ceil(minutes_until_next_0300/regen_min),0,cap)`，时区固定 `Asia/Shanghai`，下次 `03:00`；`cap` 默认 `360`（`Combat.Combat.StaminaCap` 可覆盖），`regen_min=5`；新增默认开启开关 `Combat.Combat.StaminaReserveNext0300`（同步 `argument.yaml`/`args.json`/`config_generated.py`/`config/template.json`/5 语种 i18n，关闭时隐藏上限项）。
    - 门禁语义：仅当 `current > floor` 且单次消耗后 `current - cost >= floor` 才允许提交；体力未知/非法或触底时安全等待或延期到下一个可消耗时刻（`next_stamina_spendable_time`，含 03:00 重置与整 5 分钟恢复节奏），不空转不崩溃；严禁天空石等货币买体力（沿用并强化世界 Boss 无体力弹窗取消、月塔仅叶子且校验底线、未佩戴/消费弹窗拦截）。
    - 覆盖入口：`Combat` 快速战斗、普通战斗、服务端重复战斗（含 `PrioritizeStamina` 预算与世界 Boss 预留取较严者）、Daily/Farm 预算、Burnout 等待调度、UrgentTasks；`Episode` 主线/支线推进（`SIDE_STORY_WATCH` 与 `COMBAT_START`）；World Boss；Automaton Tower 战斗开始与叶子补充。门禁在真正点击前复算并写入脱敏日志 `StaminaReserve[<label>]` 及 `StaminaReserveFloor`/`StaminaCurrent`/`StaminaReserveAllowed` 字段便于审计。
    - 自然恢复统一 5 分钟/点：`RESOURCE_RECOVERY_SECONDS["stamina"]=300`、`StoredStamina.RECOVER_SECONDS=300`、`compute_stamina_recovery_delay_minutes` 默认 5 分钟/点，Burnout/World Boss/ResourceCoordinator/Automaton Tower 等待时间计算与之一致；`Combat` 配置在模板中默认开启，本 worktree 无运行中 `config/e7_global.json`（被 `.gitignore` 忽略），实机配置沿用配置更新器自动补键或通过 `aesctl.py config set` 设置。补齐固定时钟定向单测 [tests/core/test_stamina_reserve.py](../tests/core/test_stamina_reserve.py)（03:00 前后、跨日、cap 覆盖、触底停止、floor≥当前、Burnout/重复战斗/Episode/月塔/世界 Boss 集成）。

## 相关文档

- 使用与二开指南：[docs/guide.md](guide.md)
- 形式化不变量审计报告：[docs/invariants_audit.md](invariants_audit.md)
- 上游同步脚本：[scripts/sync_upstream.py](../scripts/sync_upstream.py)
- 统一验证脚本：[scripts/verify.py](../scripts/verify.py)
- 不变量验证脚本：[scripts/verify_invariants.py](../scripts/verify_invariants.py)
- 项目级 Agent 规则：[AGENTS.md](../AGENTS.md)
