# keil-mdk-setup · Keil5 一键配置工具

一键完成 Keil MDK 下载安装、器件包配置、工程生成与 ST-Link 驱动部署，让 STM32 开发环境开箱即用。

把一个**没装过 Keil 的 Windows 电脑**，点一次按钮变成能编译 STM32F103C8T6 工程的开发环境。

- 语言：Python 3.10+（标准库 + tkinter，无第三方运行时依赖）
- 平台：64 位 Windows 10 / 11
- 当前版本：v1.2
- 状态：真实公网验证过 913 MB 官方安装包下载，并在**真实空白 Windows 11 虚拟机**跑通安装 → 装器件包 → 生成工程 → UV4 编译（0 Error / 0 Warning）

> ⚠️ 本项目只做**环境准备**。Keil MDK 是 Arm 的商业软件，本项目不含、不调用、不支持任何注册机、破解补丁或授权绕过；授权只引导官方免费的 [MDK-Community](https://www.keil.arm.com/mdk-community/) 流程。

---

## 它解决什么问题

给一个没配置过环境的人装 Keil，实际要做的事远不止「双击安装包」：

1. MDK539.EXE 约 913 MB，Arm 的 CDN 对**单条连接**限速极狠（实测国内约 25 KB/s → 10 小时以上），看起来就像卡死在 0%
2. 官方静默安装参数、注册表客户信息、UAC 提权都得处理
3. 全新安装的 `Arm\PACK` 缺 `.Local` 目录，官方 cpackget 会直接拒绝安装器件包
4. 全新 MDK 5.39 只带 AC6 编译器，不带 AC5；工程模板若写死 AC5 就编译不了
5. 器件包、启动文件、µVision 工程、调试器驱动、License Management 权限各有坑

这些坑里，**有 3 个是只有真正的空白电脑才会暴露的**（本机已装好 Keil 时永远测不出来），也是这个项目真正花功夫的地方。

## 主要功能

| 环节 | 做法 |
|---|---|
| 环境体检 | 注册表 + 磁盘扫描找 `UV4.exe` / `TOOLS.INI`，识别已装 Keil、器件包版本、调试器驱动状态 |
| 安装路径校验 | 12 条规则（纯 ASCII、无空格、避开 Program Files、盘符可用等），不合法立即停止写操作 |
| 下载 MDK | 自适应 32 → 128 条连接 Range 分段并发，2 MB/片共 457 片；`.part.json` 位图级断点续传；180 秒无数据判停滞；服务器不支持 Range 时回退单连接 |
| 静默安装 | 官方 `MDK539.EXE --batch-install`，注册信息给中性默认值，安装后校验 `UV4.exe` |
| 器件包 | 优先离线 `.pack`，缺失才从 Keil 官方索引下载；装包前自动补齐 `.Local / .Web / .Download` |
| 模板工程 | 生成 STM32F103C8T6 最小点灯工程（PC13），按实际安装的编译器自动选 AC5 / AC6 |
| 编译验证 | 调用官方 `UV4.exe -b` 真编译，以「0 Error(s) + 产物存在」判定，不靠日志文字猜 |
| 调试器驱动 | 用 Keil 自带官方 INF，`pnputil` → `dpinst` 回退，**以驱动库真实状态**判定成败，装不上如实报告并给出手动路径 |
| Add LIC 权限 | 把 `UV4.exe` 登记为「以管理员身份运行」（HKCU + HKLM 的 `AppCompatFlags\Layers` = `RUNASADMIN`，写入后读回校验） |
| 报告 | HTML / JSON 环境报告，含日志、诊断建议与官方授权入口 |

界面：tkinter 单窗口，顶部固定操作栏 + 常驻下载进度条（百分比 / 已下载 MB / 当前速度 / 剩余时间），下方滚动日志与路径规则清单。

## 快速开始

### 给接收方（最终用户）

发布物是一个文件夹，目录结构必须保持：

```
Keil5一键配置/
  KeilEnvConfigurator.exe
  使用说明.txt
  downloads/
    Keil.STM32F1xx_DFP.2.4.1.pack
    ARM.CMSIS.5.9.0.pack
```

双击 exe → UAC 点「是」→ 点「▶ 开始一键配置」，其余全自动。一般宽带约 6～10 分钟。
若接收方完全离线：提前把官方 `MDK539.EXE`（957,603,928 字节）放进 `downloads/`，工具会优先用本地文件，一个字节都不下载。

**仓库内不分发** exe、`.pack` 和 MDK 安装包（见「合规与授权」），请从官方获取或自行构建。

### 从源码运行

```bash
python src/main_app.py                          # 启动 GUI
python src/main_app.py --selftest out.json       # 无界面自检（探测环境 + 生成工程 + UV4 编译 + 构造 GUI）
python src/main_app.py --run plan.json          # 无头执行完整配置，输出 report_*.json
```

`--run` 的 `plan.json` 字段与 GUI 传给 `run_configuration()` 的一致，最小示例：

```json
{
  "chosen_path": "C:\\Keil_v5",
  "project_dir": "C:\\KeilTest\\STM32F103C8_Template",
  "pack_download_dir": "C:\\KeilTest\\downloads",
  "do_install_mdk": true,
  "do_install_packs": true,
  "do_generate_project": true,
  "do_build_project": true,
  "do_install_stlink_driver": true,
  "do_configure_uvision_admin": true,
  "agree_pack_license": true
}
```

退出码：`0` 全部成功，`1` 存在失败步骤，`2` 入参/异常错误。

### 构建单文件 exe

```bash
python -m pip install pyinstaller
python src/build_exe.py          # 产物在 dist/KeilEnvConfigurator.exe
```

打包脚本会自动挑选一个**带 tkinter** 的 Python 解释器（精简版 Python 常缺 Tcl/Tk，PyInstaller 会静默排除 tkinter 导致 exe 无界面）。

### 跑测试

```bash
python -m unittest discover -s tests     # 77 个单元测试
```

## 项目结构

```
src/
  keil_core.py      核心逻辑（约 1900 行）：探测、校验、下载、安装、Pack、工程、编译判定、驱动、报告
  keil_gui.py       tkinter 界面（约 760 行）
  main_app.py       入口：GUI / --selftest / --run
  build_exe.py      PyInstaller 打包脚本
  _make_asset.py    内置资产生成辅助
assets/
  base.uvprojx      µVision 模板工程
tests/              77 个单元测试（纯函数 + 伪造服务器 + mock）
```
`vmtest/` 下的虚拟机供给、VNC 控制、来宾自动化脚本含本机绝对路径与测试 VM 凭据，仅用于本地验证取证，不随仓库发布。

## 关键技术决策

| 遇到的事实 | 采用的做法 |
|---|---|
| Arm CDN 单连接约 25 KB/s，8/16/24/128 连接实测 200/467/842/8174 KB/s | 自适应爬升：起步 32 条，每 5 秒按实测速度 +32 到 128 条；速度反降 25% 则回退一批并冻结，保护弱网/代理 |
| 全新 Keil 的 `Arm\PACK` 没有 `.Local` | `ensure_pack_root_layout()` 补齐三个子目录后再调 cpackget |
| 全新 MDK 5.39 只有 `ARMCLANG`（AC6.21），模板写死 AC5 必挂 | `detect_arm_compiler()` 有 ARMCC 用 AC5，否则按 `armclang --version` 生成标识串并置 `uAC6=1`（实测 `6210000::V6.21::.\ARMCLANG` 可用；uVision 实际读 `<pArmCC>`，`<pCCUsed>` 也要同步） |
| UV4 有告警时退出码是 1 | 判定接受 0/1，仍强制要求 `0 Error(s)` 且 `.axf/.hex` 产物存在 |
| Keil 自带 ST-Link 驱动签名较老，Win11 要求人工确认信任 | `pnputil` 失败回退 `dpinst`，以「驱动库里真的出现 stlink 驱动包」为准；做不到就明确失败 + 给出手动方法，**绝不伪造成功** |
| Add LIC 报 "You are not logged in as an administrator" | 根因是 UAC 而非客户信息；写兼容性层 `RUNASADMIN` 并读回校验 |
| 日志里的 `µ` 在中文 Windows 的 GBK 控制台无法编码 | 日志编码兜底 + 日志文本改 ASCII，避免 `--run` 整条流程崩掉 |

## 验证结果

验证是分三级递进做的，结论都来自真实执行而非声明：

| 层级 | 结果 |
|---|---|
| 单元测试 | **77 / 77 通过**（含伪造 HTTP 服务器验证分段下载/续传/无 Range 回退、编译判定反例、驱动库防伪阳性反例） |
| 合成干净环境 QA | 12 / 12 通过（推荐路径切换、中文路径立即停止写操作、授权文本合规等） |
| D 盘沙盒真装一份 Keil | 官方静默安装 176 秒 / 3.1 GB；抓出并修掉 `.Local`、AC5/AC6、UV4 退出码 3 个空白机专属 bug |
| **真实空白 Windows 11 虚拟机** | 全流程 **8/8 步通过**，13 分 54 秒；UV4 编译 **0 Error / 0 Warning**，`Code=504`，`.axf` + `.hex` 齐全 |
| 真实公网下载 | 913 MB 官方安装包 **111.5 秒 / 8387 KB/s**，457 片全完成；与 20 连接那次下载的文件全量 SHA-256 完全一致（`7e354e6b…fd8ca`） |
| 冻结 exe 自检 | `selftest_ok = true` |

原始报告留在 `dist/*_evidence.json` 与 `vmtest/evidence/`（本机留档，不随仓库发布）。详细复盘见 [docs/PRODUCT_SUMMARY.md](docs/PRODUCT_SUMMARY.md)。

## 合规与授权

- **不分发第三方资产**：仓库不包含 `MDK539.EXE`、两个 `.pack`、Windows/VMware ISO、预编译 exe 或虚拟机磁盘。它们受各自许可约束，请从官方渠道获取：
  - MDK 评估版：<https://armkeil.blob.core.windows.net/eval/MDK539.EXE>（或从 <https://www.keil.com/demo/eval/arm.htm> 进入）
  - 器件包索引：<https://www.keil.com/dd2/pack/>
  - ST-Link 驱动：<https://www.st.com/en/development-tools/stsw-link009.html>
- **不含破解**：项目不含、不调用任何注册机 / keygen / 破解补丁 / 授权绕过；`授权引导` 一步只给出官方 MDK-Community 申请入口。若你在别处拿到的压缩包里被追加了这类文件，那是外部改动，不是本项目产物——请以源码与官方渠道为准。
- **授权**：Keil MDK 的使用请遵守 Arm 的许可条款；个人学习/非商业用途可申请免费的 MDK-Community。

## 已知边界

- µVision 里选 ST-Link 调试器与 Flash 下载算法属于交互式操作，工具不能代按；说明文档第五部分给了逐步操作。
- ST-Link 驱动若被 Windows 要求人工确认签名信任，静默装不了；工具会如实报告并给手动路径。
- `RUNASADMIN` 兼容性标记只对当前 Windows 账户和本机生效；标准账户或组策略覆盖时仍需手动「以管理员身份运行」。
- `--selftest` 在**纯空白机**会因找不到 DFP 启动文件而异常退出，JSON 里只有 error 字段、没有 `selftest_ok`；行为诚实但格式待改进，不影响完整 `--run` 流程。
- VMware EFI 不从软盘读取 `Autounattend.xml`，自动化供给工具链的应答文件投递方式待改为第二张 CD；这只影响测试环境搭建，不影响产品。

## 版本历史

| 版本 | 主要变化 |
|---|---|
| v1.0 | 多连接分段下载（20 条固定）、常驻进度条、真实公网下载验证；后提速为自适应 32→128 条 |
| v1.1 | 修复空白机 `.Local` / AC6 / UV4 退出码判断；新增 ST-Link 驱动自动安装尝试与烧录说明 |
| v1.2 | 新增 µVision 管理员运行设置、客户信息中性默认值、GBK 控制台编码兜底；说明书新增 ST-Link 与 License Management 两章 |

## 联系方式

- QQ：3123484280
- Bilibili：[个人空间](https://space.bilibili.com/28278040)

## License

[MIT](LICENSE) — 仅覆盖本项目源码，不覆盖任何第三方软件、器件包或安装包。
