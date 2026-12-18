# keil-mdk-setup · 产品总结

> 面向开源发布的项目复盘文档。数据全部来自本机真实执行与留存的证据文件，非设计预期值。
> 当前版本 v1.2｜平台 Windows 10/11 x64｜Python 3.10+｜License MIT

---

## 一、产品定义

**一句话**：给一台没有 Keil 环境的 Windows 电脑，点一次按钮，装好 Keil MDK 5.39 + STM32F1/CMSIS 器件包，生成一个 STM32F103C8T6 模板工程，并用官方 UV4 真实编译一遍证明环境可用。

**目标用户**：拿到别人发来的「一键配置文件夹」的普通使用者（单片机初学者、课程班同学、实验室新机器），以及要给多人批量发环境的人。接收方不需要懂命令行、不需要知道器件包是什么、不需要手动装驱动之外的大部分操作。

**非目标**（明确不做）：
- 不破解、不激活、不分发 Keil 商业授权；只引导官方免费 MDK-Community
- 不重新分发 MDK 安装包或器件包（仓库内不含，由使用者从官方渠道获取）
- 不替用户做 µVision 里的交互式配置（选调试器、加 Flash 算法）
- 不做一个通用 IDE / 包管理器，只服务 STM32F103C8T6 这一条最小可用链路

**为什么值得做**：手工配置这条链路有 8～10 个离散步骤，其中 3～4 个坑只在「全新系统」上暴露；而本机已装好 Keil 时，工具链测试永远测不出这些坑。本项目最大的价值不是 GUI，而是把「空白机路径」逐段真跑通并固化成可复现的代码与验证。

## 二、能力矩阵

| # | 能力 | 关键实现 | 失败时行为 |
|---|---|---|---|
| 1 | 环境体检 | 注册表卸载项 + 磁盘扫描 `UV4.exe`/`TOOLS.INI`，解析 `TOOLS.INI` 段与 `TDRV` 项 | 如实列出已装/缺失，不猜测 |
| 2 | 路径校验 | 12 条规则（ASCII、无空格、避开受保护目录、盘符可用…） | 有阻断项立即 `return`，停止一切写操作 |
| 3 | 官方安装包下载 | 自适应 32→128 连接 Range 分段；2 MB/片 × 457 片；`.part.json` 位图分片续传；单片读超时 60 s 重试 6 次并从已写偏移继续；180 s 无数据判停滞；不支持 Range 回退单连接 | 保留已下部分，给出官方直链 |
| 4 | 静默安装 | `MDK539.EXE --batch-install -P… -F… -L… -E… -O…`，客户信息中性默认值，安装后校验 `UV4.exe` | 报返回码与输出，不假装装好 |
| 5 | 器件包 | 优先本地 `.pack`，缺失才查官方索引；`ensure_pack_root_layout()` 补 `.Local/.Web/.Download`；官方 cpackget `add -R` | 明确报 cpackget 输出 |
| 6 | 模板工程 | `assets/base.uvprojx` 渲染 + 最小 `main.c`；按 `detect_arm_compiler()` 自动切 AC5 / AC6 并置 `uAC6` | 报缺启动文件/缺器件包 |
| 7 | 编译验证 | 官方 `UV4.exe -b`，解析日志 `Error(s)/Warning(s)` + 检查 `.axf/.hex` 产物 | 接受退出码 0/1（1 = 有告警），仍要求 0 Error + 产物 |
| 8 | 调试器驱动 | Keil 自带官方 INF，`pnputil /add-driver` → `dpinst /Q /SE` 回退，以驱动库 `stlink*` 真实存在为判据 | 明确失败并给「人工确认签名信任 / STSW-LINK009」指引 |
| 9 | Add LIC 权限 | HKCU + HKLM 的 `AppCompatFlags\Layers` 写 `RUNASADMIN`，写后读回校验 | 如实报告哪个 hive 没写成功 |
| 10 | 报告与界面 | HTML/JSON 报告；tkinter 单窗口、常驻进度条（百分比/已下载 MB/速度/剩余时间）、滚动日志 | 失败时把官方直链打进日志 |

## 三、架构

```
main_app.py            入口分派：GUI / --selftest / --run <plan.json>
   ├── keil_gui.py      tkinter 界面（只做展示与参数收集，不含业务逻辑）
   └── keil_core.py     全部业务逻辑（约 1900 行，纯函数优先，便于单测）
        ├── 探测层   probe_environment / discover_installations / detect_drivers
        ├── 决策层   validate_install_path_text / recommend_install_path / detect_arm_compiler
        ├── 执行层   download_mdk_installer / run_official_installer / install_pack /
        │            generate_template_project / build_project / install_stlink_usb_driver /
        │            configure_uvision_admin
        └── 判定层   evaluate_build_log / is_stlink_driver_in_store / StepResult / ConfigReport
assets/base.uvprojx     唯一的二进制外置资源（µVision 工程模板）
tests/                  77 个单元测试（伪造 HTTP 服务器、临时目录、mock 子进程）
```

**设计约束**（贯穿全项目）：

- **纯函数优先**：路径校验、工程 XML 渲染、编译日志判定、客户信息归一化、驱动库状态检查都写成不依赖运行时的纯函数，因此能用单测覆盖反例。
- **不伪造成功**：任何步骤的 `ok` 都必须有可核验的落点——文件长度 + PE 头 `MZ`、驱动库里真的出现 `stlink*`、注册表读回等于 `RUNASADMIN`、`0 Error(s)` + 产物存在。返回码 0 但落点不存在，一律判失败。
- **失败要能自救**：下载的 `.part` 位图续传、停滞自动重试、日志里直接给官方直链、报告里给诊断建议。

## 四、研发复盘：7 个真实故障

按发现顺序，全部是**跑出来的**，不是预想出来的。

| # | 现象 | 根因 | 修复 | 证据 |
|---|---|---|---|---|
| 1 | 下载进度卡在 0% 不动 | Arm/Azure CDN 对单连接限速约 25 KB/s；旧实现单连接 + 进度按 5% 整数档写日志，界面几十分钟只有一行 0% | 20 连接分段（后升级自适应 32→128）；分片级位图续传；常驻进度条 + 速度/ETA | `dist/mdk_speed_fix_evidence.json` |
| 2 | 空白机装器件包报 `.Local missing` | 全新安装的 `Arm\PACK` 没有 `.Local`，cpackget 直接拒绝 | `ensure_pack_root_layout()` 补齐三目录 | `dist/sandbox_install_evidence.json` |
| 3 | 空白机编译报 AC5 不可用 | MDK 5.39 只带 ARMCLANG（AC6.21），模板写死 AC5 标识串 | `detect_arm_compiler()` 自动切换；uVision 实读 `<pArmCC>`，`<pCCUsed>` 同步改；`uAC6` 占位符 | 同上 |
| 4 | 有告警却报编译失败 | UV4 在有 Warning 时退出码为 1，旧规则「非 0 即失败」 | 接受 0/1，仍要求 0 Error + 产物；`main.c` 加前置声明消除 AC6 告警 | 同上 |
| 5 | `--run` 整条流程崩掉 | 中文 Windows GBK 控制台无法编码 `µ` (U+00B5) | 日志编码兜底 + 日志文本改 ASCII `uVision` | `E:\KeilCleanVM\admin_run_out.txt` |
| 6 | 插 ST-Link 烧录提示找不到设备 | 文件齐全（插件 DLL、`TDRV6`、官方 INF 都在），但驱动从未装进驱动库；模板工程默认选 ULINK/模拟器 | 增加自动装驱动步骤 + 第五部分说明（µVision 里选 ST-Link 与 Flash 算法仍需手动） | `E:\KeilCleanVM\stlink_report.json` |
| 7 | Add LIC 弹 "You are not logged in as an administrator" | 根因是 UAC（官方知识库 3336），与 Customer Information 空白**无关** | 写 `RUNASADMIN` 兼容性层并读回校验；客户信息给中性默认值 | `E:\KeilCleanVM\admin_report.json` |

另有一个自造 bug 也记录在案：爬升闸门在所有分片被认领后没有立刻放行线程，导致小文件下载白等一个爬升周期；已加「耗时 < 4 秒」的单测守住。

**6 号故障的诚实边界**：Windows 11 不信任 Keil 内置的旧驱动签名，`pnputil` 报「尚未建立对 Authenticode 签名的目录的发布者信任」，`dpinst` 返回 `0x80030000`；这一步系统强制要求人工交互确认。工具选择**如实报失败 + 给手动方法**，而不是报成功。这是设计决定，不是遗留 bug。

## 五、实测数据

### 并发数标定（同一官方直链，单位 KB/s）

| 连接数 | 1 | 8 | 16 | 24 | 32 | 48 | 64 | 96 | 128 | 192 | 256 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 吞吐 | 25 | 200 | 467 | 842 | 2194 | 1861 | 4144 | 6574 | 8174 | 6880 | 10721 |

数据非单调（48、192 出现回落），说明是「每连接限速 + 链路波动」，不是本地带宽上限。keep-alive 长连接对照：64 长连接 2182 KB/s ≈ 64 短连接 2138 KB/s，握手不是瓶颈。产品取 **128 上限 + 自适应爬升/回退**，而非常开 256 条，以保护代理、热点等弱链路。

### 真实执行结果

| 项目 | 结果 |
|---|---|
| 913 MB 官方安装包完整下载 | 111.5 秒 / 8387 KB/s / 457 片全完成 / 957,603,928 字节 / PE 头 `MZ` |
| 与 20 连接那次下载的文件比对 | 全量 SHA-256 一致 `7e354e6b430874402232487e4429fde054820ee808938e6893f3fc9d469fd8ca` |
| 官方静默安装（沙盒） | 176 秒 / 3.1 GB / 产出 `UV4.exe` / 注册信息四项留空也能无人值守 |
| 真实空白 Win11 虚拟机全流程 | **8/8 步通过**，833.6 秒（13 分 54 秒）；编译 `0 Error / 0 Warning`，`Code=504`，`.axf` + `.hex` 齐全 |
| 单元测试 | 77 / 77 |
| 合成干净环境 QA | 12 / 12 |
| 冻结 exe 自检 | `selftest_ok = true` |

## 六、验证方法论

三级递进，每级只回答自己能回答的问题，不越级断言：

1. **单元测试 + 合成干净环境**（`tests/`、`vmtest/qa/`）：用 monkeypatch 注入空环境、伪造 HTTP 服务器验证分段/续传/回退、构造编译日志反例（空日志、退出码非 0、0 Error 但无产物）。保证纯逻辑与判定规则正确。
2. **D 盘沙盒真装一份 Keil**（`vmtest/sandbox_install.py`）：不替换任何 IO，真跑 `MDK539.EXE --batch-install`、真跑 cpackget、真调新树 UV4 编译。这一级抓出 2/3/4 号「只有空白机才犯」的 bug。
3. **真实空白 Windows 11 虚拟机**（`E:\KeilCleanVM`）：官方评估版 ISO（7.96 GiB，64 连接 7 分 46 秒下完）、VMware 便携版、用户协助完成引导与 TPM 检查绕过、装好 Tools 后由 `vmrun` 全自动拷包并跑 `--selftest` 与 `--run`。这一级才给出「交付包能放心发人」的结论。

虚拟机供给过程本身踩了一串环境坑（HW20 PCIe 槽位崩溃 → HW19；lsisas1068/e1000e 注册失败 → SATA + vlance；`mks.enable3d` 必须关；ULM 下 VNC 键盘注入不可用；VMware EFI 不读软盘应答文件），这些只影响测试环境搭建，与产品无关，但解释了为什么最终需要用户手动按几下键。

## 七、开源检查清单

### 可以进仓库

`src/`、`assets/base.uvprojx`、`tests/`、`README.md`、`docs/`、`LICENSE`、`.gitignore`。

### 不应进仓库（`.gitignore` 已排除）

| 类别 | 原因 |
|---|---|
| `dist/`、`build/`、`release/`、`*.exe`、`*.zip` | 预编译产物与历史归档；`release` 里含 90 MB 交付包 |
| `*.pack`、`*.iso`、`*.vmdk`、`*.vmx`、`*.flp`、`*.part*` | 第三方资产（Arm/Keil 器件包、Windows ISO、虚拟机磁盘、下载中间态） |
| `vmtest/` | 验证工具链含本机绝对路径（用户目录、VMware 路径）与测试 VM 凭据，不适合作通用代码发布 |
| `dist/*_evidence.json`、`vmtest/evidence/` | 本机取证文件；关键结论已提炼进本文档与 README |
| `__pycache__/`、`*.pyc`、`*.spec`、`.workbuddy/` | 构建缓存与工作区元数据 |

### 交付包洁净度（发生过两次外部污染）

`release/Keil5一键配置_v1.2.zip` 曾两次被发现**在交付之后**被追加 `keygen.exe` 与破解教程。处理原则：

- 用白名单重建（只保留 4 个已验证条目），不从磁盘目录递归收集文件
- 污染原件移到 `build/prev/…勿用.zip` 留档，不删除数据
- 核验：条目数 = 4、无 keygen/破解字样、包内 exe 与 `dist` 哈希一致、说明书哈希与章节齐全

当前干净包：**4 个条目 / 92,692,304 字节**，包内 exe SHA-256 `2e3d2c43e0a019e468267085e5cdbf49b26661c71ded65e0891e96f1642e0fa9`。

### 许可证

MIT（见 `LICENSE`），仅覆盖本项目源码。第三方软件各自受其许可约束：Keil MDK 属 Arm，器件包属各厂商，Windows 评估版属 Microsoft。README 的「合规与授权」一节已写明，避免开源后被误认为可自由再分发。

## 八、已知限制与后续建议

按优先级：

1. **`--selftest` 在纯空白机异常退出**：因找不到 DFP 启动文件抛异常，JSON 里只有 `error`、没有 `selftest_ok`。行为诚实（空白机就该报缺），但格式应改为结构化结果，便于自动化判定。
2. **µVision 工程默认未选调试器**：`TargetDllName` 仍是模拟器、`Flash2` 是 ULINK 驱动，用户必须手选 ST-Link 并加 Flash 算法。可评估在模板里预置 ST-Link 配置（需确认对不同器件包版本的兼容性）。
3. **ST-Link 驱动需人工信任一次**：系统级限制，工具只能如实报告；可考虑引导安装 ST 官方新版 STSW-LINK009（签名较新）。
4. **VMware 应答文件投递方式**：EFI 不读软盘 `Autounattend.xml`，改为第二张 CD 镜像可让空白 VM 搭建完全无人值守（仅影响 `vmtest` 供给工具链）。
5. **兼容性标记作用域**：`RUNASADMIN` 只对当前账户/本机生效；标准账户或组策略覆盖时仍需手动右键。

## 九、交付物与版本

| 版本 | 主要变化 |
|---|---|
| v1.0 | 20 连接分段下载、进度条与速度/ETA、真实公网 913 MB 下载验证；随后提速为自适应 32→128 条（111.5 秒下完） |
| v1.1 | 空白机三 bug 修复（`.Local` / AC6 / UV4 退出码）、ST-Link 驱动自动安装尝试、烧录章节 |
| v1.2 | µVision 管理员运行设置、客户信息中性默认值、GBK 控制台编码兜底、License Management 章节 |

对外只发 `release/Keil5一键配置_v1.2.zip`。历史归档在 `build/prev/`，其中带「勿用」「含注册机」「哈希过期」后缀的仅为取证，不可分发。
