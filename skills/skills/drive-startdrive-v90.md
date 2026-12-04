---
name: tia-drive-startdrive-v90
parent: tia-portal-assistant
focus: SINAMICS V90 PN / Startdrive / V-ASSISTANT 网络排查与 PLCSIM Advanced V8.0
---

# 子技能：驱动调试（V90 / Startdrive）与虚拟控制器

1. **V-ASSISTANT 连不上 18032 排错顺序**：
   - 先查网卡状态与 6 秒收包丢包计数器（物理层网线/水晶头优先于软件层）；
   - 再 `ping` PLC 与 V90，确认虚拟网卡（PLCSIM Virtual）未与 V90 IP 冲突；
   - 动网卡前务必用 `scripts/ip_snapshot.py save` 拍快照，调试完用 `restore` 还原。
2. **S7-1200 G2 虚拟控制器仿真**：
   - 普通 PLCSIM 易遇 `PLCSIM [no IP]` 路由卡点；
   - 运行 `python <TIA_SKILL>/v5/plc-assistant/tools/tia_v4.py plcsim-adv --probe` 检测本机 S7-PLCSIM Advanced V8.0 (FW V4.1) 就绪状态。
