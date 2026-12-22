# 翻译与开发修复模式验证

2026-10-19。本次修改 skill、增加版本核对辅助脚本和对应测试；没有修改 `src/yushu` 业务代码，没有运行翻译、修改书库或重启阅读服务。

## 交付规则

正常翻译先使用已验证基线，保持源码、依赖、提示词和校验不变。网络恢复、术语决定及译文校对仍属于正常翻译。确认程序缺陷后，保留恢复点，在独立候选目录修复，通过验证并记录新基线后回到原任务。

模块清单在 [modes.md](../skills/yushu-translate/references/modes.md)：稳定执行/数据内核、调用配置边界、内容适配、翻译策略、导出显示、验收恢复、书籍数据。分类决定修复定位及验证要求，不代表某类代码永久正确或可随意修改。

## 实际运行的验证

- 完整 unittest：371 项通过，包含监听 localhost 的 HTTP 测试。
- 辅助脚本测试：实际 record → check matched → 拒绝覆盖 manifest → 加入源码后 check drifted；另覆盖修改/删除源码、锁文件变化、环境差异、损坏 manifest，以及 `.env`/书库变化不进入代码清单。补充删除文件断言后，2 项针对性测试重新通过。
- 辅助脚本与测试 ruff 通过；27 个业务源码模块 mypy 通过；仓库 skill 格式 validator 通过。
- 稳定基线以本次实际 `.venv` 中的 Python、包版本和运行文件 SHA-256 记录。采用此基线的行为另由 skill 约束；记录脚本不自动宣称测试通过，不读取配置或业务数据，不覆盖已有 manifest。

完整测试输出保留在 `.yushu-data/workflow-validation/modes-tests.log`。

## 解释边界

该工具核对磁盘代码和调用脚本的运行环境，不证明已经运行的服务加载了同一代码。服务版本记录、独立候选目录、备份和恢复入口由 skill 明确要求核实。当前不提供自动发布、自动进程版本探测或不可变发行包；这些不应被冒充为已经实现的能力。

基线文件与安装后的实际检查结果以 `skills/yushu-translate/references/stable-runtime.json`、`.yushu-data/workflow-validation/installed-runtime-check.json` 为准。后续候选必须先完成缺陷回归及实际使用路径验证，再记录新的基线；不能遇到 drifted 就覆盖基线放行。
