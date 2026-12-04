---
name: tia-dual-axis-motion
parent: tia-portal-assistant
focus: 双轴联动、直线/圆弧插补、MC 指令与闭环物理仿真
---

# 子技能：双轴运动控制与闭环仿真

1. **三层解耦**：运动触发 / 换步 / 插补分离，借 `MC_MoveAbsolute.Done` 在 `Execute=0` 时自动清零的特性自然换步，不手工造边沿。
2. **统一触发**：每步同时给两轴下发目标，目标未变的轴立刻 `Done`，避免横段破坏节奏。
3. **闭环仿真验证**：运行 `python <TIA_SKILL>/v5/plc-assistant/tools/tia_v4.py plant-sim <spec.json>`，分别核对「任务达成」与「安全红线（急停断电、正反转互锁）」。
4. **深入参考**：详见 `references/dual-axis-motion.md` 与 `references/sim-bench.md`。
