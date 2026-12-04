---
name: tia-lad-scl-coding
parent: tia-portal-assistant
focus: LAD / SCL 编程、西门子 Styleguide V2.1.0 与 LBC/LGF 标准库复用
---

# 子技能：LAD / SCL 规范编程与标准库复用

1. **优先复用官方标准块**：写常见工艺（电机、气缸、滤波、斜坡、FIFO、线性标定、单轴）前，先检索西门子 LBC V3.3.0 / LGF：`python <TIA_SKILL>/v5/plc-assistant/tools/tia_v4.py stdlib "<工艺描述>"`。
2. **LAD 一条主线**：同条件多个动作串联在同一 `RUNG` 支路中，仅真正并联条件拆支路。
3. **静态预检两档位**：
   - 基础硬规则：`python scripts/scl_lint.py <文件或目录>`
   - 官方 Styleguide V2.1.0：`python scripts/scl_lint.py <文件或目录> --styleguide --junit lint.xml`
4. **验证门禁**：每次修改源码后必须通过 `scripts/verify_gate.py` 重新跑完 `lint`、`sim`、`compile`、`export_verify`，禁止沿用改前绿灯。
