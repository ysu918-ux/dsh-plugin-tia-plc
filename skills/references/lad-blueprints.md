# LAD 蓝图库（可直接复制的步序片段）

来源：全部从 `tests/dual_axis_main.s7dcl` 抽取——这是博途编译 0 错 0 警后导出的真实源码，
已由 golden 回归框架锁定。每条蓝图的片段都来自金标准，因此"复制即用"且不会踩回历史坑。

配套：改完程序后跑 `python tests/run_golden.py`，确认架构约束没被破坏。
原理与踩坑背景见 `references/dual-axis-motion.md`（本文只给可复制片段，不重复讲原理）。

## 语法约定（.s7dcl / SIMATIC SD）

- 每个 NETWORK 前必须有 `{ S7_Language := "LAD" }` 且与 NETWORK 紧邻，否则导入失败（官方 pragma 规则）。
- 梯级以 `RUNG wire#powerrail ... END_RUNG` 包裹；新支线用 `wire#w1` 承接，避免线圈后串联。
- 局部变量比较要带模板声明 `{ S7_Templates := "SrcType := SInt" }`（步骤是 SInt 时）。
- 文件必须 UTF-8 **with BOM**；中文标题/注释走 `MLC_*` 引用，别写裸中文。
- 源码首块：`{ S7_Optimized := "TRUE"; S7_PreferredLanguage := "LAD"; S7_Version := "0.1" }`。

---

## 蓝图 1：上电回原 + 双轴完成握手

用途：上电首个扫描发回原命令，两轴都回原完成后复归命令并置"就绪"，作为启动许可。

```scl
    { S7_Language := "LAD" }
    NETWORK
        RUNG wire#powerrail
            Contact( "FirstScan" )
            S_Coil( "回原命令" )
        END_RUNG
        RUNG wire#powerrail
            Contact( "X轴回原完成" )
            Contact( "Y轴回原完成" )
            R_Coil( "回原命令" )
            S_Coil( "双轴回原就绪" )
        END_RUNG
    END_NETWORK
```

契约：`FirstScan`（系统位）、`X轴回原完成`/`Y轴回原完成`（两轴库输出）、`回原命令`/`双轴回原就绪`（内部位）。
要点：必须等**两轴**完成位都到才置就绪——只等一轴会误放行。

---

## 蓝图 2：两个独立轴库调用

用途：Main 里各调一次 X/Y 轴库，速度用变量、两轴共用绝对定位位（同时到达的关键）。

```scl
    { S7_Language := "LAD" }
    NETWORK
        RUNG wire#powerrail
            "X轴"(
                启动轴 := "轴_1",
                速度轴 := "轴_1",
                定位轴 := "轴_1",
                回原指令 := "回原命令",
                绝对定位 := "绝对定位",
                移动目标 := "X轴移动目标",
                移动速度 := "X轴移动速度",
                回原完成位 => "X轴回原完成",
                绝对完成位 => "X轴绝对完成位"
            )
            "Y轴"(
                启动轴 := "轴_2",
                速度轴 := "轴_2",
                定位轴 := "轴_2",
                回原指令 := "回原命令",
                绝对定位 := "绝对定位",
                移动目标 := "Y轴移动目标",
                移动速度 := "Y轴移动速度",
                回原完成位 => "Y轴回原完成",
                绝对完成位 => "Y轴绝对完成位"
            )
        END_RUNG
    END_NETWORK
```

契约：两个轴库**各一个实例**（X=轴_1，Y=轴_2）；`移动速度`/`移动目标` 全部是变量；`绝对定位` 两轴共用同一位。
要点：速度写常量、或两轴用同一实例数据，都会破坏同时到达。斜段速度比例按当前剩余距离每周期算（见 dual-axis-motion.md）。

---

## 蓝图 3：启动步（步骤 0 → 设速度 → 进步骤 1）

用途：按钮 + 就绪 + 步骤 0 时，先写两轴速度变量再换步。速度为变量，不写死。

```scl
    { S7_Language := "LAD" }
    NETWORK
        RUNG wire#powerrail
            Contact( "启动按钮" )
            Contact( "双轴回原就绪" )
            { S7_Templates := "SrcType := SInt" }
            EQ_Contact( in1 := "步骤", in2 := 0 )
            wire#w1
            R_Coil( "双轴回原就绪" )
        END_RUNG
        RUNG wire#w1
            Move( in := 10.0, out1 => "X轴移动速度" )
        END_RUNG
        RUNG wire#w1
            Move( in := 10.0, out1 => "Y轴移动速度" )
        END_RUNG
        RUNG wire#w1
            Move( in := 1, out1 => "步骤" )
        END_RUNG
    END_NETWORK
```

要点：换步与设速度放在同一支线 `wire#w1` 上，保证一个扫描周期内顺序执行；不要在线圈后串联 Move（导入会失败）。

---

## 蓝图 4：单步目标 + 共用定位触发

用途：每个步骤给两轴下目标并置"绝对定位"。N 步就复制 N 段，只改 `in2` 与两个 `in` 目标值。

```scl
        RUNG wire#powerrail
            { S7_Templates := "SrcType := SInt" }
            EQ_Contact( in1 := "步骤", in2 := 1 )
            Move( in := 10.0, out1 => "X轴移动目标" )
            Move( in := 10.0, out1 => "Y轴移动目标" )
            S_Coil( "绝对定位" )
        END_RUNG
```

要点：**每步都给两轴下目标**（横段也一样，当前=目标时该轴立刻 Done），否则横段另一轴完成位起不来会卡住。

---

## 蓝图 5：5 秒定时（独立 FB 实例调用）

用途：到位后延时。用独立 TON 封装 FB + 实例 DB，主程序 LAD 调用框触发。

```scl
    { S7_Language := "LAD" }
    NETWORK
        RUNG wire#powerrail
            "定时五秒DB"(
                IN := "X轴绝对完成位",
                Q => "到位定时输出"
            )
        END_RUNG
    END_NETWORK
```

封装 FB（`定时五秒`）内部：
```scl
    TON_5s(IN := IN, PT := T#5s);
    Q := TON_5s.Q;
```

要点：不要在全局 DB 里直接放 TON、也不要把 TON 参数写错（`IN`/`PT`/`Q`）；这是历史上反复导入失败的点。

---

## 蓝图 6：抓/放料（5 置 6 复 + 两轴完成位与步骤号联锁）

用途：抓料阀在奇数步置位、偶数步复位，条件都是"两轴绝对完成 + 指定步骤"。

```scl
        RUNG wire#powerrail
            Contact( "X轴绝对完成位" )
            Contact( "Y轴绝对完成位" )
            { S7_Templates := "SrcType := SInt" }
            EQ_Contact( in1 := "步骤", in2 := 1 )
            S_Coil( "抓料阀" )
        END_RUNG
        RUNG wire#powerrail
            Contact( "X轴绝对完成位" )
            Contact( "Y轴绝对完成位" )
            { S7_Templates := "SrcType := SInt" }
            EQ_Contact( in1 := "步骤", in2 := 2 )
            R_Coil( "抓料阀" )
        END_RUNG
```

金标准计数：S_Coil 抓料阀 5 次（步骤 1/3/5/7/9）、R_Coil 6 次（2/4/6/8/10/11）。
要点：置位/复位都必须带**两轴完成位**，不能只看单轴。

---

## 蓝图 7：换步 + 复位定位位 + 循环归零

用途：定时到后 Inc 换步并复位"绝对定位"（造干净上升沿，避免走两步停住）；步骤到 12 归零重新就绪。

```scl
    { S7_Language := "LAD" }
    NETWORK
        RUNG wire#powerrail
            Contact( "到位定时输出" )
            { S7_Templates := "DestType := SInt" }
            Inc( "步骤" )
            R_Coil( "绝对定位" )
        END_RUNG
        RUNG wire#powerrail
            Contact( "到位定时输出" )
            { S7_Templates := "SrcType := SInt" }
            EQ_Contact( in1 := "步骤", in2 := 12 )
            Move( in := 0, out1 => "步骤" )
            S_Coil( "双轴回原就绪" )
        END_RUNG
    END_NETWORK
```

要点：换步网络放在所有步序网络**之后**（扫描顺序）；`Inc` 与 `R_Coil 绝对定位` 同一梯级，靠 Done 自动清零形成下一周期的 0→1 沿——**不需要** P_Trig / 握手位 / 请求脉冲。

---

## 使用清单（套用时逐项对照）

1. 两个独立轴库各一实例，速度/目标是变量，两轴共用绝对定位位。
2. 每步都给两轴下目标；换步网络在步序之后。
3. 换步 Inc 与复位定位位同梯级；不用 P_Trig。
4. 定时用独立 FB + 实例 DB。
5. 抓/放料带两轴完成位联锁。
6. 全 LAD，块调用是 LAD 调用框，不出现 SCL 式 `);`。
7. 源码 UTF-8 BOM，pragma 紧邻 NETWORK。
8. 改完跑 `python tests/run_golden.py`。
