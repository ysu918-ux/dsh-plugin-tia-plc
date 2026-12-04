# dsh-plugin-tia-plc

西门子 TIA Portal（博途）PLC 开发调试技能，作为 DSH bundle 安装后把 `tia-plc` 技能挂进 DeepSeek Harness 的技能注册表。

## 收录声明

本项目授权 [DSH Plugin](https://dsh-plugin.org/) 收录本仓库，并在该站展示插件信息。

## 安装

```bash
dsh plugin --profile web add dsh-plugin-tia-plc
# 或本地目录安装：Plugins > Add plugin > 选择本目录
```

安装后重启 dsh web，在任意会话输入 `/skills` 或让助手加载 `tia-plc` 技能即可使用。技能的加载是全局的（通过 `customSkillDirs` 挂载），但技能内容本身只在相关任务（PLC/TIA）触发时被模型读取。

## 技能包含什么

- 西门子 TIA Portal V20/V21：SCL/梯形图（LAD）、运动控制与多轴联动、建工程与硬件组态
- Openness / MCP 自动化、PLCSIM 下载与在线诊断、HMI/WinCC
- 40+ 纯本地 Python/PowerShell 工具：LAD 渲染/检查/转 SCL、SCL lint、编译诊断归并、PLC 帮助全文检索、网卡快照等
- 46 条硬规则、626 条西门子真实问答案例索引、官方权威出处
- 4 个模块化子技能：LAD/SCL 规范、双轴运动、Openness/MCP/VCI、V90/Startdrive

## 限制

- **仅 Windows**，且需要本机安装 TIA Portal V20/V21 才能使用 Openness/PLCSIM 相关工具；纯算法脚本（lint/render）开箱即用。
- 仿真程序（PLCSIM）由用户自行启动，技能不代替用户启动仿真。
- 本 bundle 只是把技能文件挂进 DSH，不含任何付费组件或云服务。

## 来源与许可

技能包由社区用户整理，MIT 许可。插件索引/市场条目中的标题、描述、图标由发布索引提供，安装前请核对来源。
