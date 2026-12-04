---
name: tia-openness-mcp-vci
parent: tia-portal-assistant
focus: Openness 自动化、MCP 只读/写保护、VCI + Git 格式锁与形式化验证
---

# 子技能：Openness / MCP / VCI Git 工作流

1. **格式锁**：新工程纳入 Git 前先跑 `python scripts/tia_manifest.py init --tia 21` 生成 `tia.json`，固定各对象导出格式。
2. **只读优先**：分析第三方工程时启用 MCP `--read-only`，导出文本喂给 AI 前用 `python <TIA_SKILL>/v5/plc-assistant/tools/tia_v4.py guard-scan <目录>` 排查间接提示词注入。
3. **形式化安全证明**：关键状态机/安全块执行 `python <TIA_SKILL>/v5/plc-assistant/tools/tia_v4.py formal <spec.json>` 生成 `//#ASSERT` 断言与 PLCverif `.vc3` 配置。
4. **软件单元与回滚**：改块一律走 `scripts/update_blocks.py`（支持 `--unit auto` 与 `--undo`）。
