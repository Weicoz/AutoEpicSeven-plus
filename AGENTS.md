# AutoEpicSeven-plus（个人开发与运行仓）项目规则

本仓库（`<repo-root>`）是 `Rea1-ms/AutoEpicSeven` 的个人增强 Fork（`AutoEpicSeven-plus`）与唯一运行/开发目录：
- `origin`：`https://github.com/Weicoz/AutoEpicSeven-plus.git`（个人仓；稳定增强主干 `plus`，日常开发分支 `local-dev`，`master` 干净镜像 `upstream/master`）
- `upstream`：`https://github.com/Rea1-ms/AutoEpicSeven.git`（官方上游 `master`）

## 核心约束

1. **绝不丢失上游新功能与活动脚本**：
   - `config/deploy.yaml` 保持 `AutoUpdate: false`（防止官方 `git reset --hard` 抹掉本地代码）。
   - 每次开始新开发、活动换期或例行巡检前，先执行：
     ```powershell
     .\.venv\Scripts\python.exe scripts\sync_upstream.py check
     ```
     检查上游是否新增了特殊活动/限时活动脚本（`tasks/activity/`、`tasks/activity/calendar.md`）。
   - 上游有更新时执行 `.\.venv\Scripts\python.exe scripts\sync_upstream.py sync --push`（遇冲突会自动 `rebase --abort` 保护工作区，由 Agent 人工解决冲突并重跑测试后推送）。
2. **最小侵入上游文件**：
   - 新增自研功能放独立目录（如 `tasks/<custom>/`、`module/local_api/`、`scripts/`），尽量少改上游公共文件，保持 `plus` / `local-dev` 可干净 `rebase upstream/master`（同步 `upstream/dev` 时保留自有扩展）。
   - 严禁破坏 `pyproject.toml` / `uv.lock` 中锁定的 `starlette==0.14.2`。
3. **凭据与 `.gitignore` 安全红线**：
   - `config/deploy.yaml`（含 `Webui.Password` 与 `SSHUser`）、`config/backup/local_api.token`、`config/e7_global.json` **严禁入库**。
   - 所有配置备份必须放 `config/backup/`（已被 `.gitignore` 忽略），不得放 `config/` 根目录（`.gitignore` 放行 `!config/deploy.*.yaml` 且不忽略 `.bak-*`）。
4. **AI 调用入口**：
   - 优先使用同进程本机控制 API（`127.0.0.1:22670`，与 WebUI `22669` 物理隔离）及零依赖 CLI `aesctl.py` / stdio MCP `aes_mcp.py`，不要用浏览器脚本模拟点击 WebUI。
5. **维护文档**：
   - 修改功能、配置契约或工作流时，同步更新 `docs/project.md` 与 `docs/guide.md`。
6. **发布分支与版本号规范（2026-12-19 统一硬规）**：
   - 发布分支统一为 `plus`：`local-dev` 验证通过并经独立只读红队审查后合入 `plus` 并推送 `origin/plus`。
   - 版本号同步上游，统一采用后缀 `-plus-YYYYMMDD`（`Asia/Shanghai` 当日，如 `v0.0.1-plus-20261219`）；既有历史 tag（`v0.0.1-plus.1~.3`）保留不改写，严禁强推覆盖旧 tag。
   - 每日 `02:00 CST` 自动巡检上游 `upstream/dev` 与 `upstream/master`（禁盲合 `upstream/porting-to-alasio` 重写分支与 `upstream/release/alas` 便携打包膨胀清单），合并与冲突修复由本仓顶层 Orca Worker（`--no-parent`）承担。
7. **执行留痕与「修异常 + 零异常 100 倍提效」规范（2026-12-19 统一硬规）**：
   - 每次执行过程（时间戳、任务/模块、耗时、关键状态、退出码）与每次错误/超时/识图失败/异常回退必须结构化脱敏留痕（禁写 UID/凭据/手机号）。
   - 每日 `03:00 CST` 巡检先修异常；若无异常，基于真实执行耗时以 **100 倍效率**为目标定向提效，严禁降低决策能力、操作准确性与安全守卫。

## 验证约定

按 `weicoz-verify` 执行。

- 状态：已确认
- 适配器：自建（`scripts/verify.py`，零新增依赖，输出标准结论行与 `stamp.mjs` 戳记）
- 秒级检查：`.\.venv\Scripts\ty.exe check module/local_api scripts/sync_upstream.py scripts/verify.py scripts/verify_invariants.py aesctl.py aes_mcp.py`、`.\.venv\Scripts\ruff.exe check module/local_api scripts/sync_upstream.py scripts/verify.py scripts/verify_invariants.py aesctl.py aes_mcp.py tests/webui/test_local_api.py tests/webui/test_sync_upstream.py tests/test_local_properties.py`
- 快检：`.\.venv\Scripts\python.exe scripts\verify.py --tier quick`
- 全检：`.\.venv\Scripts\python.exe scripts\verify.py --tier full`（或带 `--base <ref>` 做反自评比对；加 `--all-offline` 跑上游全量离线套件；加 `--live` 探测运行中 `127.0.0.1:22670` 控制面与 MCP）；阶段门与合并前各跑一次
- 门禁项：敏感文件未入库、`config/deploy.yaml` `AutoUpdate: false`、`ty`/`ruff` 零告警、控制面与本地定制业务回归单测（均已并入全检命令）
- 目标环境：本机运行中 WebUI（`127.0.0.1:22669`）+ 本机控制面（`127.0.0.1:22670`）+ 安卓模拟器；需要用户的步骤：启动模拟器并保持 `gui.py` 运行
- 高风险目录：`module/local_api/`、`module/webui/`、`scripts/`、`config/`、`tasks/dungeon/`
- 禁改目录：`pyproject.toml` / `uv.lock` 中锁定的 `starlette==0.14.2`（方案未允许时列为阻塞）
- 测试写法：单测从公开接口测行为；测试替身只用在模块边界外（如 `ProcessManager`、临时 git 仓库与历史截图夹具），同模块内不 mock
