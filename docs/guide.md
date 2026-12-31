# AutoEpicSeven-plus 使用与二次开发指南

仓库：`https://github.com/Weicoz/AutoEpicSeven-plus.git`（上游：`Rea1-ms/AutoEpicSeven`；分支：`master` 镜像上游、`plus` 增强发布主干、`local-dev` 日常开发）。

## 1. 启动 WebUI 与本机控制面

```powershell
Set-Location <repo-root>
.\.venv\Scripts\python.exe gui.py --host 127.0.0.1 --port 22669
```

- WebUI 地址：`http://127.0.0.1:22669`
- 手机/远程访问（推荐使用 Tailscale 私有加密内网持久化转发，避免第三方 `app.pywebio.online` 502 不稳定）：
  ```powershell
  tailscale serve --bg --tcp=22669 tcp://127.0.0.1:22669
  ```
  启用后通过 `http://<你的Tailscale-IP>:22669` 永久固定访问。
- 本机控制 API：`http://127.0.0.1:22670`（仅本机回环，Bearer Token 存于 `config/backup/local_api.token`）
- 结构化执行台账：`log/runs.jsonl`（自动脱敏且超 5 MiB 轮转至 `log/runs.jsonl.1`，可通过环境变量 `AES_RUNS_LOG` 指定输出路径；错误日志导出经 `handle_sensitive_logs()` 自动脱敏）
- 结构化故障台账：`log/faults.jsonl`（同指纹去重聚合 `occurrences`，含 `fault_id`/`error_code`/页面与任务状态摘要/截图或日志目录/复现命令，严格脱敏 UID/手机号/邮箱/宿主机路径/凭据与驼峰/复数敏感键（`accessToken`/`playerUid`/`cookies`/`filePath`/`phoneNumber`/`homeDir` 等，非白名单 11 位整型手机号落盘为 `[PHONE_REDACTED]` 形式）；新记录默认 `status="open"`；`runs.jsonl` 的失败记录通过 `fault_id` 反查；可用 `AES_FAULTS_LOG` 覆盖路径；结单时在既有记录追加 `status="resolved"`/`resolved_at`/`resolution_commit`/`resolution_summary`，同指纹复发时自动重开为 `status="open"` 并记录 `reopened_at`、旧结单字段归档至 `resolution_history`，改写前须在同目录保留 `faults.jsonl.bak-<时间戳>` 副本）
- Arena 周结算窗口按 `Scheduler.ServerUpdate`（`Alas.Emulator.ServerRegion`）推导，为每周一服务器重置前 6 小时：`Asia/Korea/Japan` 为周一 02:00 前、`Global` 为周一 12:00–18:00、`Europe` 为周一 05:00–11:00（UTC+8）；结算期入口不可用时优雅延期至下一服务器重置，不计 `TaskFailed`/`CRITICAL`。
- **次日 03:00 体力预留（默认开启）**：`Combat.Combat.StaminaReserveNext0300`（默认 `true`）控制全自动体力消耗门禁，`Combat.Combat.StaminaCap`（默认 `360`，实机 UI；关闭预留时隐藏）为账号体力上限；按 `Asia/Shanghai` 下次 `03:00` 与 `5 分钟/点` 计算 `floor=clamp(cap-ceil(距下次03:00分钟/5),0,cap)`，仅当当前体力 `> floor` 且单次消耗后仍 `>= floor` 时才允许快速/普通/重复/Burnout/Daily/Farm/UrgentTasks、Episode 主线与支线、World Boss 与月塔战斗提交，触底时安全等待下一个可消耗时刻并写入 `StaminaReserve[<label>]`（含 floor/current/allowed）脱敏审计日志；严禁天空石买体力。可通过 `aesctl.py config set Combat.Combat.StaminaReserveNext0300=false` 关闭或 `Combat.Combat.StaminaCap=...` 覆盖上限。
- 门禁 Fail-Closed 边界：普通战斗未知消耗、快速战斗无有效批量消耗、月塔单层消耗 OCR 不可读（开启预留时）均拒绝开战并写 `reason=cost_unknown` 审计日志；Dimensional Hunt 消耗次元核心/生命之叶而非自然体力，按 `non_stamina_resource` 明确豁免体力底线。月塔缺体力或叶子补充后仍无法满足底线时不点击充值框/不买叶子与天空石，统一延期到下一个可消耗时刻。
- 讨伐托管 `0` 生命之叶约定：`Combat.Combat.RepeatCombatLeifCount <= 0`（`0` 不告警、负数钳制为 `0`，绝不钳制为 `1`）表示严禁消耗生命之叶，普通讨伐、每日追加托管（含 `stamina >= 80`）与紧急任务均跳过服务端重复托管；`> 0` 保留原有步长与上限语义。当强制仅消耗持有体力（`prioritize_stamina=True`）或 `RepeatCombatLeifCount <= 0` 时，若优先消耗持有行动力开关置灰且 3 次点击未确认为 ON，准备阶段严格 Fail-Closed 拒启，杜绝误扣生命之叶。
- 新版讨伐托管双货币滑块（2026-12-30 起）：准备阶段先用 `使用货币` 标题与两行体力/叶子图标确认新版布局，旧版「预计使用生命之叶」布局保持不变；仅用持有体力/`RepeatCombatLeifCount<=0` 时将第 2 行叶子调为并回读确认为 `0`（`O/o` 不再宽松折算为 `0`），第 1 行体力目标不超过 `available_stamina` 且按单次副本体力消耗向下取整，并用「预计完成：约X次」交叉校验设定次数不突破可用体力；`+1` 单步等于单次副本体力消耗（如 20），采用 0.8s 节流等待与最多 25 次/批的有界点击，支持有界超调回调、向下对齐与宠物上限整次回读；准备完成签发一次性开始凭证，弹窗重开清空双滑块状态并重置阶段，OCR 失败、非零卡死、恢复起点落在被遮挡确认框或开始前未验证时严格 Fail-Closed 不点 `开始`；`step=2` 讨伐异界若出现未确认新布局也会拒绝准备。实际设定体力同步用于快速战斗余量与每日预算扣账。
- 异常页安全边界：启动页「无法连接至版本服务器」的重试箭头与 `TOUCH_TO_CLOSE` 共用模板，现按网络错误节流重试并在持续不可达时延期，不再误按通用弹窗；Arena 购买旗帜/补充弹窗只允许按实时 OCR 识别到的「取消」关闭并以 `exhausted` 安全收尾，绝不点购买/确认；Sanctuary 精灵之森 `照料(N/3)` 仅在 OCR 读到正数余量时点击，`0/3` 不再重复点击触发 `GameTooManyClickError`。
  - 登录网络重试在可能触发 12 次点击守卫前先执行 30 分钟延期（`max_consecutive=3` 后升级失败；预判与 `Device.click_record_check()` 同口径，单键 `>=12` 或双键各 `>=6`，且仅在 5s 重试节流到期、即将发出下一次点击时才预判，避免节流窗内提前强杀第 11 次在途重试），延期 `app_stop` 后等待周期不再由 `goto_main` 重新拉起游戏；Arena 弹窗取消需确认消失并回读实时 `ArenaFlag`（0 才 `exhausted`，否则 `failed`）；CARE 每日照料预算 6 次容忍网络抖动丢点，`N>0` 实时计数、Arena 实机取消/旗帜刷新与英文版本服务器文案仍为待实机验证项。
- 体力预留与赛季倒计时类型约定：`evaluate_stamina_spend()` 严格拒绝 `float`/`bool`/负数/`inf`/`nan`（`cost=20.9` 不截断放行，`cap=inf` 回退默认上限），`next_stamina_spendable_time()` 对 naive 输入（含 `now=None` 且 `observed_at` 为 naive）返回 naive `datetime` 以匹配调度器时钟；`parse_season_remaining()` 拒绝负号数值与日期文案，非法/缺失 `server_update` 回退 `02:00` 且不抛异常；`AES_LOCAL_API_PORT` 非法或超出 `1..65535` 告警并回退默认端口。
- 脱敏与故障台账 r2 约定：`Authorization` 值支持 JSON 转义引号并整值脱敏、嵌套对象值保持合法 JSON 且不丢同行字段；已脱敏标记仅在行尾/引号/JSON 分隔符前幂等跳过（后随残余凭据仍整值脱敏）；`Authorization` 键后与 `Bearer`/`Basic`/`Digest` 分隔兼容 Unicode 空白（如 `\u00a0`）。故障台账键脱敏仅保留无歧义复合/长词根，正常英文键（`direction`/`swipe_direction`/`redirect_count`/`direct_click`/`profile`/`telemetry_ms`/`guide_step`/`fluid_mode`）保持原值，`accessToken`/`playerUid`/`cookies`/`filePath`/`phoneNumber`/`homeDir` 继续全量脱敏；`status` 为空或缺失时自动补 `open`。
- 登录与赛季倒计时 r2 约定：仅命中 `NETWORK_ERROR_ABNORMAL` 时登录重试节流键选 `NETWORK_ERROR_ABNORMAL`（断连 `NETWORK_ERROR_DISCONNECT`，版本服务器错误 `TOUCH_TO_CLOSE`）；`server_update` 每段以 `[0-9]{1,2}:[0-9]{2}` 严格校验后解析，拒绝 `02_0:00`/`-0:00`/`2:5`/`+2:+0`/阿拉伯数字并回退 `02:00`。
- **炼金术师之塔动态需求计划与受保护根源**：
  - Tab 2 月度：`MonthlyGemSelectionMode` 默认 `fixed`，保持固定套装+能力值选择与按月去重（炼制后新增有界 settle 等待）；设为 `demand_plan` 时须先生成有效 `alchemist_demand.json`（Schema v1，路径由 `DemandPlanPath` 指定），计划缺失/过期/非法即 Fail-Closed 中止不盲炼；此模式按每日服务器重置后巡检一次（写 `MonthlyGemLastChecked`，不走 `MonthlyGemLastDone` 按月闸门），同月可多日炼制直至实屏每套装 `0/2` 配额耗尽；`monthly_gem_queue` 最多处理 10 个未因集合已耗尽而跳过的候选条目，已耗尽集合的重复条目不占预算。
  - Tab 1 周常：需求计划消费与 `MonthlyGemSelectionMode` 无关（`fixed` 也读取默认路径 `./log/alchemist_demand.json` 的有效计划，该模式仅控制 Tab 2），计划可用时影响 `weekly_charm_order` 顺序与保护并集；计划不可用时记录日志并回退默认顺序继续炼制。保护集为 `ProtectedCoreSets` 与计划 `protected_core_sets` 的并集：`ProtectedCoreSets` 默认空（不启用徽章过滤、不滚动，保持旧行为），含非法令牌（大小写/中文/拼写错误等）时周常 Fail-Closed 中止且零点击零消耗；显式配置非空后 `WeeklyCharmEnable=true` 用户会进入徽章过滤与最多 2 次向下滚动路径。徽章模板位于 `assets/global_cn/sanctuary/alchemist_core_badges/`，含 14 个实际套装模板与 2 个 `_unmapped_*` 干扰模板，缺 `Protection`/`Revenge` 模板（必然判 UNKNOWN 并 Fail-Closed 跳过）；16 套装识别率与 1280x720 阈值偏移尚未实机验证，启用 `ProtectedCoreSets` 前须经实机截图/金丝雀确认。

## 2. CLI（`aesctl.py`）常用命令

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py .\aesctl.py status
& $py .\aesctl.py tasks --group Tool --schema
& $py .\aesctl.py config get --task Episode
& $py .\aesctl.py config set Episode.Episode.Mode=Side Episode.Episode.MaxStages=0
& $py .\aesctl.py config set Arena.Arena.IgnoreUngearedHeroPopup=true
& $py .\aesctl.py config set Alas.Emulator.ServerRegion=Global   # 国际服子区服（Asia/Korea/Japan=02:00, Global=18:00, Europe=11:00）
& $py .\aesctl.py tower-config get
& $py .\aesctl.py tower-config set --stamina-enabled true --reserve-leaves 30 --debug-enabled false
& $py .\aesctl.py tower-config set --auto-replace-dead-hero true --smart-device-preset violet_front
& $py .\aesctl.py config set AutomatonTower.AutomatonTower.TargetStage=5 AutomatonTower.Scheduler.Enable=true
& $py .\aesctl.py config set HallOfTrials.Scheduler.Enable=true HallOfTrials.HallOfTrials.SkipIfRanked=true
& $py .\aesctl.py run HallOfTrials --replace
& $py .\aesctl.py run Episode --replace
& $py .\aesctl.py stop
& $py .\aesctl.py logs --lines 50
& $py .\aesctl.py upstream
```

- **欧多马顿塔装置选择说明**：优先级为「自定义 YAML 装置方案（`active_profile`） > 智能装置偏好（`SmartDevicePreset`，默认 `none`，可选 `violet_front` 菲奥雷托前排主核） > 默认直选第一张」。启用 `SmartDevicePreset=violet_front` 时，对 3 张装置卡完整标题/标签/效果正文做确定性打分（优先菲奥雷托专属、前排反击、盗贼/单一攻击/基本技能、自然属性，强避坑其他英雄/职业/属性专属，未知新装置零卡死；OCR 全空安全回退 0 号槽）。
- **欧多马顿塔阵亡自动换角色（`AutomatonTower.AutomatonTower.AutoReplaceDeadHero`）**：默认关闭（`false`），关闭时备战页检测到 HP 0% 阵亡英雄立即安全停止（`dead_hero_in_team`）；显式开启（`true`）后自动打开「管理队伍」从右侧候选列表替换存活角色继续爬塔，严守**零复活、零雌蕊圣叶、零天空石、零生命之叶**红线，遇任何复活或消费弹窗立刻取消并中止。体力不足停步时会先只点左侧「取消」关闭「行动力不足」弹窗并安全返回大厅。
- **支线（Episode `Mode=Side`）前置自检与安全边界**：
  - `Episode.run()` 保持原契约：直接在大厅启动时不会盲目进活动，记录 `stop_reason='wrong_start_page'`。
  - 可先调用 `Episode.preflight_side_story(navigate_from_main=True)` 执行前置自检（校验 `global_cn`、`Mode=Side`、`MaxStages>=0` 与当前页面）；若在大厅则仅点击 `MAIN_GOTO_SIDE_STORY` 安全停在支线总览（`SIDE_STORY_CHECK`）并输出可读提示，严禁自动盲点活动入口或消费/抽卡页。
  - 战斗中连续点击 `AUTO_COMBAT` 达 `MAX_CONSECUTIVE_AUTO_COMBAT_CLICKS=6` 次仍未脱离手动状态时安全返回 `auto_combat_stuck`，避免无限连点；中途已进入剧情/战斗后若退出到大厅/主线地图，返回 `unexpected_exit_page` 以区分起始错页（`wrong_start_page`）。
  - 启动前配置检查与执行命令（需手动进入目标活动剧情列表后再执行 `run`）：`aesctl.py config get --task Episode`、`aesctl.py config set Episode.Episode.Mode=Side Episode.Episode.MaxStages=0`、`aesctl.py run Episode --replace`。
  - 待实机验证：支线大厅→总览导航、`auto_combat_stuck` 实际停机保护、以及传承石商店 `潜能开发碎片` 白字回退 OCR 实机成单。

## 3. MCP 接入（`aes_mcp.py`）

零第三方依赖，直接作为 stdio MCP Server 启动：

```text
command: <repo-root>\.venv\Scripts\python.exe
args:    ["<repo-root>\\aes_mcp.py"]
```

提供 8 个数据驱动工具：`aes_status`、`aes_list_tasks`、`aes_config`、`aes_run_task`、`aes_stop`、`aes_logs`、`aes_upstream`、`aes_tower_config`。

## 4. 检查与同步上游更新（含新特殊活动脚本）

```powershell
# 只读检查上游是否有新提交或新活动脚本（高亮 tasks/activity/ 与 calendar.md）
.\.venv\Scripts\python.exe scripts\sync_upstream.py check

# 安全同步：自动 rebase upstream/master（遇冲突立即 abort 保护现场）→ 跑单测 → 推送 origin
.\.venv\Scripts\python.exe scripts\sync_upstream.py sync --push
```

上游同步只允许合并 `upstream/master`（含 `upstream/dev`），不得合并 `upstream/porting-to-alasio`、`upstream/release/alas` 或带入 `AES-alasio-*` 便携打包清单。每日 `02:00 CST` 巡检由顶层 Orca Worker 在独立 worktree 合并与定向验证后提交，经独立红队审查通过才合入 `plus` 并按 `v<上游版本>-plus-YYYYMMDD` 打 tag；2026-12-25 同步（基线 `e98f75fd`、上游 `dc4c5c85`）的冲突处理、上游新增与验证记录见 `docs/project.md` 第 24 条。

## 5. 自写新功能与测试

1. 业务代码放独立目录 `tasks/<your_feature>/`；
2. 配置声明写 `module/config/argument/task.yaml`、`argument.yaml` 与 `i18n/zh-CN.json`，运行 `.\.venv\Scripts\python.exe -m module.config.config_updater` 同步生成文件；
3. 在 `aes.py` 的 `AutoEpicSeven` 类增加对应小写下划线方法（API/CLI/MCP 自动发现，无需改控制面代码）；
4. 运行统一验证（遵循 `AGENTS.md` 中的 `weicoz-verify` 验证约定）：
   ```powershell
   # 快检（敏感文件 + AutoUpdate + ty + ruff + 控制面/同步/core 自有回归/属性单测 + 23 项严格不变量验证）
   .\.venv\Scripts\python.exe scripts\verify.py --tier quick

   # 全检（含日常提速、支线/主线/手册/讨伐托管回归；可加 --live 探测运行中控制面，加 --all-offline 跑上游全量离线套件）
   .\.venv\Scripts\python.exe scripts\verify.py --tier full

   # 单独运行随机属性测试、日常提速回归与形式化不变量验证
   .\.venv\Scripts\python.exe -m unittest tests.test_local_properties tests.core.test_daily_speed_optimizations
   .\.venv\Scripts\python.exe scripts\verify_invariants.py --strict
   ```
