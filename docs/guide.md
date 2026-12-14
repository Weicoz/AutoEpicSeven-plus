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
& $py .\aesctl.py tower-config set --auto-replace-dead-hero true
& $py .\aesctl.py config set AutomatonTower.AutomatonTower.TargetStage=5 AutomatonTower.Scheduler.Enable=true
& $py .\aesctl.py config set HallOfTrials.Scheduler.Enable=true HallOfTrials.HallOfTrials.SkipIfRanked=true
& $py .\aesctl.py run HallOfTrials --replace
& $py .\aesctl.py run Episode --replace
& $py .\aesctl.py stop
& $py .\aesctl.py logs --lines 50
& $py .\aesctl.py upstream
```

- **欧多马顿塔装置选择说明**：默认未配置方案（`active_profile=null`）时自动按内置保底顺序直选首张装置卡并确认；启用自定义 YAML 装置方案时按 `tasks/automaton_tower/device_catalog.json` 词典解析卡名并按优先级打分（已收录 Origin 8.8 常用装置，如新赛季新增未收录卡需补录词典或切回无方案直选）。
- **欧多马顿塔阵亡自动换角色（`AutomatonTower.AutomatonTower.AutoReplaceDeadHero`）**：默认关闭（`false`），关闭时备战页检测到 HP 0% 阵亡英雄立即安全停止（`dead_hero_in_team`）；显式开启（`true`）后自动打开「管理队伍」从右侧候选列表替换存活角色继续爬塔，严守**零复活、零雌蕊圣叶、零天空石、零生命之叶**红线，遇任何复活或消费弹窗立刻取消并中止。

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

## 5. 自写新功能与测试

1. 业务代码放独立目录 `tasks/<your_feature>/`；
2. 配置声明写 `module/config/argument/task.yaml`、`argument.yaml` 与 `i18n/zh-CN.json`，运行 `.\.venv\Scripts\python.exe -m module.config.config_updater` 同步生成文件；
3. 在 `aes.py` 的 `AutoEpicSeven` 类增加对应小写下划线方法（API/CLI/MCP 自动发现，无需改控制面代码）；
4. 运行统一验证（遵循 `AGENTS.md` 中的 `weicoz-verify` 验证约定）：
   ```powershell
   # 快检（敏感文件 + AutoUpdate + ty + ruff + 控制面/同步/属性单测 + 18 项严格不变量验证）
   .\.venv\Scripts\python.exe scripts\verify.py --tier quick

   # 全检（含支线/主线/手册/讨伐托管回归；可加 --live 探测运行中控制面，加 --all-offline 跑上游全量离线套件）
   .\.venv\Scripts\python.exe scripts\verify.py --tier full

   # 单独运行随机属性测试、日常提速回归与形式化不变量验证
   .\.venv\Scripts\python.exe -m unittest tests.test_local_properties tests.core.test_daily_speed_optimizations
   .\.venv\Scripts\python.exe scripts\verify_invariants.py --strict
   ```
