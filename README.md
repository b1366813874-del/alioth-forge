<div align="center">

<img src="assets/banner.png" alt="Alioth Forge Banner" width="100%" />

# Alioth Forge · 玉衡铸造

**专为 Redmi K40 / POCO F3 / Mi 11X（`alioth` / `aliothin`）打造的自动化 Magisk Root 与 `boot.img` 工具箱**

**简体中文** | [English](README_EN.md)

[![Release](https://img.shields.io/github/v/release/b1366813874-del/alioth-forge?style=flat-square&color=0ea5e9&label=Release)](https://github.com/b1366813874-del/alioth-forge/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/b1366813874-del/alioth-forge/total?style=flat-square&color=22c55e&label=Downloads)](https://github.com/b1366813874-del/alioth-forge/releases)
[![Windows EXE](https://img.shields.io/github/actions/workflow/status/b1366813874-del/alioth-forge/release.yml?style=flat-square&label=Windows%20EXE)](https://github.com/b1366813874-del/alioth-forge/actions/workflows/release.yml)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3b82f6?style=flat-square)
![Zero Runtime Deps](https://img.shields.io/badge/Dependencies-Zero-10b981?style=flat-square)
![Devices](https://img.shields.io/badge/Device-Redmi%20K40%20%2F%20POCO%20F3%20%2F%20Mi%2011X-ef4444?style=flat-square)
[![License: MIT](https://img.shields.io/badge/License-MIT-f59e0b?style=flat-square)](LICENSE)

[**⬇ 下载 Windows 单文件开箱版 `alioth-forge.exe`**](https://github.com/b1366813874-del/alioth-forge/releases/latest) · [快速上手](#快速上手) · [命令参考](#常用命令参考) · [常见问题](#常见问题与排错-faq)

</div>

---

**Alioth Forge（玉衡铸造）** 是一款专为 **Redmi K40（代号 `alioth`）**（兼容同源机型 **POCO F3 `alioth`** / **Xiaomi Mi 11X `aliothin`**）打造的零第三方依赖自动化 Magisk Root 与 `boot.img` 工具箱。提供内置官方 Platform-Tools 的 **Windows 单文件 `alioth-forge.exe`**（双击即用、无需安装 Python）以及跨平台命令行 / 中文交互向导。

## 为什么用 Alioth Forge？对比传统手动 Root

| 维度 | 传统手动 Root | Alioth Forge · 玉衡铸造 |
| --- | --- | --- |
| **环境准备** | 手动下载 Python / adb / fastboot 并配置环境变量 | **`alioth-forge.exe` 单文件内置官方 `adb` / `fastboot`，双击即用**；源码版亦支持零依赖一键下载 |
| **`boot.img` 提取** | 手动解压数 GB 线刷包，或额外寻找第三方 `payload-dumper` | **直接传入 `.tgz` / `.zip` / `payload.bin` / `boot.img`**，流式提取并自动校验 `ANDROID!` 魔数与 SHA-256 |
| **防误刷守卫** | 纯手工敲命令，易误入 `fastbootd`、错刷槽位或拿错系统版本 | **机型代号锁 + `fastbootd` 自动拦截并切回 bootloader + 系统版本/安全补丁比对 + `--test-boot` 临时引导测试** |
| **救砖保障** | 忘记备份原版 `boot.img`，翻车后只能重刷完整线刷包 | **刷入前自动备份原版 `boot.img` 并生成 SHA-256 `manifest.json`，一键 `restore --backup latest` 还原** |

---

## 核心特性

- **零第三方运行时依赖**：仅使用 Python 3.10+ 标准库，Windows 可直接双击单文件 `alioth-forge.exe` 或 `run.bat`，Linux / macOS 运行 `./run.sh` 即可启动。
- **内置多格式 `boot.img` 提取器**：
  - 直接传入 `boot.img`（自动校验 `ANDROID!` 魔数及 Header v0–v4，兼容 K40 使用的 Header v3）。
  - 小米官方 Fastboot 线刷包（`.tgz` / `.tar.gz` / `.tar.xz`）流式查找，无需完整解压数 GB 压缩包。
  - 卡刷 / 第三方 ROM `.zip` 包（支持直接内含 `boot.img` 或 A/B 全量 `payload.bin`）。
  - 纯 Python 零依赖 `CrAU v2` `payload.bin` 解析器，对 `ZIP_STORED` 采用零拷贝偏移直读，并校验 SHA-256。
- **全自动非 Root 修补**：直接从官方 Magisk APK 中以二进制模式提取 `boot_patch.sh`、`util_functions.sh` 与 `magiskboot` 等组件（同时兼容 **Magisk v25–v27** 与 **v28–v31+**），通过 `adb shell` 在 `/data/local/tmp` 内自动完成修补并自动清理临时文件；另附 `--method app` 交互式兜底方案。
- **多重防砖安全机制**：
  - 严格校验机型代号（仅放行 `alioth` 与同源 `aliothin`，除非显式传入 `--force-device`）。
  - ADB 与 Fastboot 双阶段复核 Bootloader 解锁状态，并自动拦截 `fastbootd` 用户空间模式切回 `bootloader`。
  - 自动对比 `boot.img` 与手机当前系统的 Android 大版本及安全补丁日期，不一致时强预警确认。
  - 支持 `--test-boot` 临时引导测试（`fastboot boot`，不写入分区，重启即恢复原版）。
  - 显式针对 A/B 槽位刷入（`boot_a` / `boot_b` / `both`），并在 `wait_for_fastboot` 阶段锁定设备序列号防止多设备串台。
  - 刷入前自动备份原版 `boot.img` 并生成带 SHA-256 的 `manifest.json`，支持一键 `restore` 救砖还原。
- **自动获取官方工具**：一键下载官方 Google Platform-Tools（`adb` / `fastboot`）与最新版官方 `topjohnwu/Magisk` APK。
- **模拟演练模式 (`--dry-run`)**：不修改设备即可完整预览每一步指令。

---

## 使用前必读与安全警告

> **重要提示：**
> 1. **必须先解锁 Bootloader**：本工具遵循官方合规的解锁 Bootloader + Magisk 修补 `boot.img` 流程，无法绕过未解锁的 Bootloader。请先通过小米官方 **Mi Unlock** 工具完成解锁（解锁会清空手机数据）。
> 2. **请使用与当前系统版本完全一致的 ROM 包 / `boot.img`**：MIUI / HyperOS 不同小版本的内核与 `ramdisk` 可能存在差异，版本不一致可能导致无法开机或触控/Wi-Fi 异常。
> 3. **提前备份重要资料**：操作底层引导分区始终存在风险，请先备份照片、聊天记录等关键数据，并确保电量 ≥ 50%。
> 4. **切勿在已 Root 状态下回锁 Bootloader**：这会直接导致无法启动甚至变砖。
> 5. **系统 OTA 更新说明**：收到系统更新后，请勿直接回锁；建议提取新版本全量包的 `boot.img` 重新修补刷入，或在 Magisk 内执行“安装到未使用的槽位”。
> 6. **Windows 驱动**：若进入 Fastboot 后电脑无法识别，请在设备管理器或 MiFlash 中安装小米 / Google USB Fastboot 驱动。

---

## 7 步安全自动化 Root 流程

```mermaid
flowchart TD
    A["1. 环境与设备预检 (doctor)"] --> B["2. 提取并备份原版 boot.img (SHA-256)"]
    B --> C["3. 下载/校验 Magisk APK 并安装管理器"]
    C --> D["4. 自动修补 boot.img (boot_patch.sh / app)"]
    D --> E["5. 重启至 Fastboot 并二次校验机型与解锁状态"]
    E --> F{"6. 引导方式"}
    F -- "--test-boot" --> G["临时引导测试 (fastboot boot)"]
    F -- "默认刷入" --> H["刷入目标槽位 (boot_a / boot_b / both)"]
    G --> I["7. 等待开机并检测 su 权限"]
    H --> I
```

---

## 快速上手

### 方式一：Windows 直接下载单文件 `alioth-forge.exe`（推荐，开箱即用）

1. 前往 [GitHub Releases](https://github.com/b1366813874-del/alioth-forge/releases/latest) 下载最新版 **`alioth-forge.exe`** 与 **`SHA256SUMS.txt`**。
2. 该单文件程序已内置官方 Google Platform-Tools 核心文件（`adb.exe`、`fastboot.exe`、`AdbWinApi.dll`、`AdbWinUsbApi.dll`），**无需安装 Python**，也无需额外配置环境变量。
3. **双击 `alioth-forge.exe`** 即可直接进入中文交互向导（程序结束或出错时会提示按回车退出，不会闪退）；进阶用户也可在 PowerShell / CMD 中运行子命令：
   ```powershell
   .\alioth-forge.exe --version
   .\alioth-forge.exe doctor
   .\alioth-forge.exe root miui_ALIOTH_OS1.0.tgz --test-boot
   ```
4. （可选）校验下载文件 SHA-256：
   ```powershell
   Get-FileHash .\alioth-forge.exe -Algorithm SHA256
   Get-Content .\SHA256SUMS.txt
   ```

> **Windows Defender / SmartScreen 误报提示：**
> 本程序由 PyInstaller 打包且未购买商业代码签名证书，部分杀毒软件或 Windows SmartScreen 可能会误报拦截。请确认文件来自本仓库官方 Releases 页面并核对 `SHA256SUMS.txt` 哈希一致后，点击「更多信息 → 仍要运行」或加入排除项；如有顾虑，也可采用下方源码方式自行运行。

### 方式二：从源码运行（Windows / Linux / macOS）

1. 环境准备：**Python 3.10+**（Windows 安装时勾选 *Add Python to PATH*）
2. 克隆或下载本仓库源码：
   ```bash
   git clone https://github.com/b1366813874-del/alioth-forge.git
   cd alioth-forge
   ```
3. 启动方式：
   - **交互式中文向导**：
     - **Windows**：直接双击 `run.bat`
     - **Linux / macOS**：`./run.sh`
   - **安装为命令行工具（推荐进阶用户）**：
     ```bash
     pip install -e .
     alioth-forge --help
     ```
4. 自动安装官方 `adb` / `fastboot`（源码运行时若未检测到工具，向导启动时也会自动提示是否一键下载）：
   ```bash
   alioth-forge tools --download
   ```

---

## 常用命令参考

### 全局参数

| 参数 | 说明 |
| --- | --- |
| `-s, --serial <ID>` | 多设备连接时指定目标手机序列号 |
| `--tools-dir <DIR>` | 指定自定义 `platform-tools` 目录 |
| `--dry-run` | 演练模式，仅打印即将执行的命令而不写入设备 |
| `-y, --yes` | 自动确认交互提示 |
| `--force-device` | 忽略 `alioth` / `aliothin` 机型安全守卫（慎用） |
| `-v, --verbose` | 打印每条执行的底层命令 |
| `--version` | 查看版本号 |

### 子命令

```bash
# 1. 检测环境、USB 连接、机型代号、槽位与解锁状态
alioth-forge doctor

# 2. 仅从官方 ROM（.tgz / .zip / payload.bin）提取并校验 boot.img
alioth-forge extract miui_ALIOTH_OS1.0.tgz -o boot.img

# 3. 仅修补 boot.img，不刷入设备
alioth-forge patch miui_ALIOTH_OS1.0.tgz -o magisk_patched.img
# 可选指定本地 Magisk APK 或固定版本：
alioth-forge patch boot.img --magisk-apk Magisk-v31.1.apk -o magisk_patched.img
# 若自动 ADB 修补失败，可切换为手机端 Magisk App 交互式兜底：
alioth-forge patch boot.img --method app -o magisk_patched.img

# 4. 一键自动 Root（推荐先加 --test-boot 做临时启动测试）
alioth-forge root miui_ALIOTH_OS1.0.tgz --test-boot
# 确认无误后正式永久刷入当前活动槽位：
alioth-forge root miui_ALIOTH_OS1.0.tgz
# 或显式指定槽位 (active / a / b / both)：
alioth-forge root boot.img --slot active --magisk-version v31.1

# 5. 单独刷入或临时测试已修补好的镜像
alioth-forge flash magisk_patched.img --test-boot
alioth-forge flash magisk_patched.img --slot a

# 6. 一键救砖还原原版 boot.img（自动校验备份 SHA-256）
alioth-forge restore --backup latest
alioth-forge restore --image stock_boot.img --slot active

# 7. 查看 / 下载 platform-tools 与历史备份列表
alioth-forge tools
alioth-forge tools --download
```

---

## 常见问题与排错 (FAQ)

- **`unauthorized`（未授权 USB 调试）**：请解锁手机屏幕，在弹窗中勾选「一律允许使用这台计算机进行调试」并确认。
- **Fastboot 长时间等待设备**：Windows 用户请打开「设备管理器」检查是否显示带感叹号的 Android Bootloader 设备，安装 Google / 小米 USB 驱动后重新插拔数据线（优先使用主板后置 USB 2.0/3.0 接口）。
- **卡在开机动画 / 无法进入系统**：长按「电源键 + 音量减」强行进入 Fastboot 模式，执行：
  ```bash
  alioth-forge restore --backup latest
  ```
  工具会校验备份 SHA-256 并将原版 `boot.img` 刷回原槽位。
- **提示“增量 OTA 包不支持”**：提取 `boot.img` 必须使用完整全量包（Full OTA `.zip` 或 Fastboot `.tgz`），不支持仅几百 MB 的增量更新包。
- **备份与缓存存放位置**：默认位于 `~/.alioth-forge/`（Windows 为 `%USERPROFILE%\.alioth-forge\`），可通过环境变量 `ALIOTH_FORGE_HOME` 自定义。

---

## 开发与测试

```bash
pip install -e ".[dev]"
ruff check src tests scripts
mypy src
pytest -v
```

### Windows 单文件 `.exe` 打包与发布

仓库已配置自动化工作流 [`.github/workflows/release.yml`](.github/workflows/release.yml)（内置官方 `adb.exe`、`fastboot.exe`、`AdbWinApi.dll`、`AdbWinUsbApi.dll` 并生成 `SHA256SUMS.txt`）：

- **手动构建测试**：在 GitHub 仓库 → **Actions** → **Release Windows EXE** → **Run workflow**，结束后即可下载 Artifact `alioth-forge-windows-x64`。
- **正式发布 Release**：推送以 `v` 开头的标签（例如 `git tag v1.0.0 && git push origin v1.0.0`），将自动构建 **`alioth-forge.exe`** 并发布到 GitHub Releases。

本地手动打包示例（Windows PowerShell）：

```powershell
pyinstaller --noconfirm --clean --onefile --console `
  --name alioth-forge `
  --paths src `
  --add-data "build_platform_tools;platform-tools" `
  scripts/entrypoint.py
```

---

## 免责声明与开源许可

- 本项目为开源技术工具，仅用于用户本人拥有且已合规解锁 Bootloader 的设备研究与调试。
- 操作手机底层分区存在一定风险，因不当操作、ROM 版本不匹配或硬件问题造成的任何损失由使用者自行承担。
- 采用 [MIT License](LICENSE) 开源发布。
