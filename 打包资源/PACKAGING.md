# HanCast 打包与资源

Windows 三端产物（绿色版、exe 安装版、MSIX 版）与 Linux 便携包 / RPM / DEB 统一从 `打包资源/` 产出，全部落到 `打包资源/dist/packages/`。

发布 GitHub Release 时，Windows 上传 `portable.zip` 与 `setup.exe`，Linux 上传 `HanCast-<ver>-linux-x64-portable.tar.gz`、`HanCast-<ver>-linux-x64.rpm` 与 `HanCast-<ver>-linux-x64.deb`；`.msix` 与 `.cer` 不用上传。DEB 面向 Ubuntu 24.04+ / Debian 13+（见下方 glibc 基线说明），发布说明须写明。

> **禁止将 mpv 二进制包提交或推送到源代码仓库。** Linux 的 `打包资源/linux/mpv/*.AppImage` 只放本地，已被 `.gitignore` 忽略；规则见 4.5。

---

## 一、总览

| 脚本 | 产物 | 前置 |
| --- | --- | --- |
| `windows-build.ps1` | `dist\win-x64\HanCast\`（绿色包目录）<br>`HanCast-<ver>-win-x64-portable.zip`<br>`HanCast-<ver>-win-x64-setup.exe`<br>`HanCast-<ver>-win-x64.msix`（+ `.cer`） | uv、Python 3.11+（Nuitka）、Node.js / npm、Rust / cargo-tauri、Inno Setup 6、Windows SDK、根目录 `mpv\` |
| `linux-build.sh` | `dist/linux-x64/HanCast/`（Linux 便携目录）<br>`HanCast-<ver>-linux-x64-portable.tar.gz`<br>`HanCast-<ver>-linux-x64.rpm`（`--rpm`）<br>`HanCast-<ver>-linux-x64.deb`（`--deb`） | uv（隔离 Python 3.13）、Nuitka、`patchelf`、`rpmbuild`、`dpkg-deb`、Node.js / npm、Rust / cargo、Tauri v2 Linux 开发依赖、本地放置的 `打包资源/linux/mpv/*.AppImage`（不入库）、根目录 `mpv/portable_config/` |
| `MSIX\build-msix.ps1` | `HanCast-<ver>-win-x64.msix`（+ `HanCast-test-<ver4>.cer`） | 先跑 `windows-build.ps1 -NoInstaller -NoMsix`；Windows SDK 的 makeappx / makepri / signtool |

编译形态固定为**目录展开式**（Nuitka `--standalone`，非单文件自解压）：
`HanCast.exe`、`hancast-sidecar.exe`、Python 运行时 `*.dll`/`*.pyd`、`hancast_sidecar/xml/` 与 `mpv/` 统一平铺在 `dist\win-x64\HanCast\` 下，绿色包 zip、Inno Setup、MSIX 全部复用这同一份上游目录。

---

## 二、工具链

| 件 | 用途 | 备注 |
| --- | --- | --- |
| uv + Python 3.13 | 管 `hancast-backend\.venv` 与 Nuitka | Linux 脚本强制使用 uv 管理的 Python；解释器与缓存默认放在 `~/Downloads/HanCast-uv-*`，不碰系统 Python；默认配置清华/阿里镜像 |
| `patchelf` | Nuitka Linux standalone 必需 | 优先用系统命令；没有时可从 `~/Downloads/HanCast-tools/patchelf/usr/bin/patchelf` 自动复用隔离解包版本 |
| `rpmbuild` | 生成 Fedora RPM 安装包 | 优先用系统 `rpmbuild`；没有时可从 `~/Downloads/HanCast-tools/rpm-build/usr/bin/rpmbuild` 自动复用隔离解包版本，不需要把 `rpm-build` 装进系统 |
| `dpkg-deb` | 生成 Debian/Ubuntu DEB 安装包 | 优先用系统 `dpkg-deb`；没有时可从 `~/Downloads/HanCast-tools/dpkg/usr/bin/dpkg-deb` 自动复用隔离解包版本（Fedora 上 `dnf download dpkg` 后 `rpm2cpio` 解包即得），不需要把 `dpkg` 装进系统 |
| Node.js + npm | 构建 Vue 前端（`dist/`） | `npm run build` |
| Rust + cargo-tauri | 构建 `src-tauri\target\release\HanCast.exe` | 使用 `--no-bundle`，避免打冗余 NSIS/MSI |
| Inno Setup 6 | 出 `setup.exe` | `winget install --id JRSoftware.InnoSetup --exact --source winget` |
| Windows 10/11 SDK | `makeappx` / `makepri` / `signtool` | 脚本通过注册表 `KitsRoot10` 自动探测 |
| 根目录 `mpv\` | 随包内嵌 MPV 播放器 | 必须包含 `mpv.exe`、`mpv.com`、`d3dcompiler_43.dll`、`portable_config\` |
| `打包资源/linux/mpv/*.AppImage` | Linux 随包 MPV 播放器输入 | 当前固定 `mpv v0.42.0`（`mpv-v0.42.0-anylinux-x86_64.AppImage`），构建时解包，不在用户机器上依赖 FUSE |
| Tauri v2 Linux 开发依赖 | 构建 Linux 主程序 | 需要 `webkit2gtk-4.1`、`gtk+-3.0`、`libsoup-3.0`、`javascriptcoregtk-4.1`、`ayatana-appindicator3`（或 `appindicator3`）的 pkg-config 文件 |

---

## 三、构建入口

```powershell
cd 打包资源
.\windows-build.ps1                          # 交互式模式，默认产出三端全部产物
.\windows-build.ps1 -Clean                   # 清空 dist 后全量构建三端
.\windows-build.ps1 -Version 2.1.7 -Clean    # 同步写回全部 6 处源码版本后再构建
.\windows-build.ps1 -SkipSidecar -SkipTauri  # 复用已编译产物，重新组绿色包 + 安装包 + MSIX
.\windows-build.ps1 -NoMsix                  # 只出绿色包 + exe 安装包
```

单独重打 MSIX（只改清单或图标时）：

```powershell
cd 打包资源\MSIX
.\build-msix.ps1 -SkipVfs
```

### Linux 便携包、RPM 与 DEB

```bash
cd 打包资源
./linux-build.sh                              # 交互选择后默认构建 Sidecar + Tauri + 便携 tar.gz
./linux-build.sh --clean                      # 清理 Linux 旧产物后重建
./linux-build.sh --version 2.1.8 --clean      # 同步全部源码版本号后构建
./linux-build.sh --skip-deps --skip-sidecar --skip-tauri  # 复用已有编译产物，只重新组装
./linux-build.sh --no-portable                # 只生成 dist/linux-x64/HanCast/
./linux-build.sh --rpm                        # 同时生成便携 tar.gz 与 Fedora RPM
./linux-build.sh --rpm --no-portable          # 只生成 Fedora RPM
./linux-build.sh --deb                        # 同时生成便携 tar.gz 与 Debian/Ubuntu DEB
./linux-build.sh --rpm --deb --no-portable    # 只生成 RPM 与 DEB
```

无参数且在交互终端运行时，脚本会先询问是否清理旧产物、是否重新编译 Sidecar、是否重新编译前端与 Tauri、是否生成便携包 / Fedora RPM / Debian DEB、是否修改版本号，并在汇总确认后才开始构建；只要带任意参数，就直接按参数执行，保持适合 CI 与自动化。

脚本会用 `uv sync` / `uv run` 在 `hancast-backend/.venv` 中管理 Python 3.13，解释器与缓存默认固定到 `~/Downloads/HanCast-uv-python`、`~/Downloads/HanCast-uv-cache`，并设置 `UV_MANAGED_PYTHON=1`，避免复用或污染系统 Python。脚本会从仓库根目录 `mpv/portable_config/` 复制用户 mpv 配置，排除 `cache/`、`watch_later/`、`danmaku-history.json`。源配置本身不会被修改。

`--rpm` 复用同一份 `dist/linux-x64/HanCast/` 组装结果生成 RPM：程序安装到 `/opt/HanCast/`，`/usr/bin/HanCast` 提供命令入口，桌面入口安装到 `/usr/share/applications/`，AppStream 元数据安装到 `/usr/share/metainfo/`（GNOME「软件」商店的「已安装」页靠它识别应用，只有 `.desktop` 不够），图标按 Fedora hicolor 主题标准尺寸（`16x16` 至 `512x512`）安装到 `/usr/share/icons/hicolor/<size>x<size>/apps/`。RPM 显式声明 `gtk3`、`webkit2gtk4.1`、`libsoup3`、`javascriptcoregtk4.1`、`libayatana-appindicator-gtk3` 运行时依赖，不依赖系统安装 mpv。

`--deb` 复用同一份组装结果生成 DEB，安装布局与 RPM 完全一致（`/opt/HanCast/` + `/usr/bin/HanCast` + desktop + metainfo + hicolor 图标）。control 声明 Debian 侧运行时依赖：`libgtk-3-0t64 | libgtk-3-0`（替代依赖兼容 Ubuntu 24.04 的 t64 包改名）、`libwebkit2gtk-4.1-0`、`libsoup-3.0-0`、`libjavascriptcoregtk-4.1-0`、`libayatana-appindicator3-1`。包名为小写 `hancast`（Debian 命名规范），用 `dpkg-deb --build --root-owner-group -Zxz` 以非 root 身份打出 root:root 属主的 xz 压缩包。

**glibc 基线（DEB 与便携包同样适用）**：主程序在 Fedora 上编译，实测要求 `GLIBC_2.39`（Sidecar 要求 `2.38`），因此 DEB/便携包只支持 **Ubuntu 24.04+（glibc 2.39）与 Debian 13+（2.41）**；Ubuntu 22.04（2.35）与 Debian 12（2.36）无法运行，发布说明必须写明。随包 mpv runtime 自带完整 glibc 与 `ld-linux`，不受此限制。RPM 面向 Fedora 不受影响。

Linux 随包 mpv 输入固定为 `打包资源/linux/mpv/mpv-v0.42.0-anylinux-x86_64.AppImage`：

- 来源：`https://github.com/pkgforge-dev/mpv-AppImage/releases/download/v0.42.0%402026-12-11_1797008334/mpv-v0.42.0-anylinux-x86_64.AppImage`
- SHA-256：`837b501955a2717e58cdf1575b2e488badd0935f35abcfd98607d6b33df0cf36`
- 存放：仅本地放置于 `打包资源/linux/mpv/`，该目录被 `.gitignore` 忽略，禁止 `git add`、提交或推送。

#### Linux 踩坑记录

- **菜单或任务栏没有图标**：`.desktop` 里的 `Icon=HanCast` 只是图标名，系统不会自动从 `/opt/HanCast/` 找图；RPM 必须按 Freedesktop hicolor 主题安装 `16x16`、`22x22`、`24x24`、`32x32`、`36x36`、`48x48`、`64x64`、`72x72`、`96x96`、`128x128`、`192x192`、`256x256`、`512x512` 到 `/usr/share/icons/hicolor/<size>x<size>/apps/HanCast.png`，并保持 `.desktop` 中的 `StartupWMClass=HanCast`。
- **标题栏无法拖动**：Tauri v2 无边框窗口必须同时在 capabilities 放行 `core:window:allow-start-dragging`，并给可拖拽区域加 `data-tauri-drag-region`；标题栏容器、Logo、标题文字和设置页 header 都需要覆盖，按钮等交互控件不能误加。Linux WebKitGTK 下只写 `-webkit-app-region: drag` 不够，给标题文字写 `no-drag` 还会让整块文字区域失效。
- **Linux 窗口是方角**：Windows 11 由 DWM 对无边框窗口自动裁切圆角；Linux 在 `decorations: false` + `transparent: true` 下不会自动裁切。启动时识别 Linux 并写入 `html[data-platform="linux"]`，只对 Linux 的 `#app` 加 `overflow: hidden` 和 `border-radius: 8px`，不要改动 Windows 的窗口样式。
- **不要用系统 Python 管理后端**：Linux 脚本统一使用 `uv sync` / `uv run`，把解释器、缓存和虚拟环境固定在 `~/Downloads/HanCast-uv-*` 与 `hancast-backend/.venv`；不要执行 `pip install --user`，也不要往系统 Python 安装项目依赖。
- **缺少构建工具时不要直接装系统包**：`patchelf`、`rpmbuild`、`dpkg-deb` 优先使用 `PATH` 中的命令，缺失时复用 `~/Downloads/HanCast-tools/...` 下的隔离解包版本；RPM/DEB 只声明运行时依赖，不把 `rpm-build`、`dpkg` 写进安装依赖。
- **MPV 配置复用**：复制 `mpv/portable_config/` 时排除 `cache/`、`watch_later/`、`danmaku-history.json`；`thumbfast.conf` 中 Windows 留下的 `mpv_path=mpvnet` 不修改源配置，Linux 启动时用 `--script-opts=thumbfast-mpv_path=<随包 mpv 路径>` 覆盖。

---

## 四、工程契约

### 4.1 版本号唯一真相源（SSOT）
- 真相源：`package.json` 的 `version`。
- 同步工具：`scripts/sync-version.cjs`，自动同步到 `src-tauri/tauri.conf.json`、`src-tauri/Cargo.toml`、`hancast-backend/pyproject.toml`、`hancast-backend/hancast_sidecar/utils/config.py`、`src/api/commands.ts`、`src/stores/settings.ts`。
- `-Version` 先写回源码再编译；`-SkipSidecar` / `-SkipTauri` 模式下禁止与源码版本号不一致。

### 4.2 Tauri 与 Sidecar 解耦契约
- `src-tauri/tauri.conf.json` 不再声明 `bundle.externalBin` / `bundle.resources`，也不在 `beforeBuildCommand` 里跑 `sync-sidecar.cjs` / `build:sidecar`，彻底杜绝 `src-tauri\` 被 DLL/PYD/mpv 污染。
- `src-tauri/src/sidecar.rs` 在 release 态先查 `app.path().resource_dir()`，再回退到 `current_exe().parent()`，自动匹配 `hancast-sidecar*`；Linux 裸目录 / portable tar 不依赖 `resource_dir()` 返回固定路径。
- `hancast-backend/hancast_sidecar/utils/mpv_manager.py` 在 Windows 查找同级 `mpv/mpv.exe`，在 Linux 查找同级 `mpv/mpv`。
- 开发态（`cargo tauri dev`）不受影响，仍通过 `uv run python -m hancast_sidecar.main` 直连后端源码。

### 4.3 运行时数据与开机自启
- 用户配置与日志：Windows 为 `%APPDATA%\HanCast`，macOS 为 `~/Library/Application Support/HanCast`，Linux 为 `~/.config/hancast`（`config.py` / `logger.py`），不写入安装目录。
- MSIX 开机自启走 `AppxManifest.xml` 中的 `windows.startupTask`（`TaskId="HanCastStartup"`，`uap10:Parameters="--autostart"`）。

### 4.4 MSIX 产品标识（Partner Center）
- Identity Name：`553787E6.HanCast`
- Identity Publisher：`CN=682603F3-E654-46AF-88D2-004B86667556`
- PublisherDisplayName：`涵涵`
- Package Family Name：`553787E6.HanCast_bwz770w7pshn4`
- Store ID：`9NK1XWPG6HD5`

### 4.5 Linux 随包 mpv 与配置复用

Linux 发布目录中的 mpv 结构固定为：

```text
HanCast/
├── HanCast
├── hancast-sidecar-x86_64-unknown-linux-gnu
├── hancast_sidecar/
├── mpv/
│   ├── mpv                 # 启动 wrapper，转交给 runtime/bin/mpv
│   ├── runtime/            # 由 AppImage 解包得到的完整 AppDir
│   └── portable_config/    # 从仓库根目录 mpv/portable_config 复制
├── com.hancast.HanCast.desktop
├── com.hancast.HanCast.metainfo.xml
└── HanCast.png
```

- `mpv/runtime/` 是 AppImage 的完整解包目录，`mpv/runtime/bin/mpv` 是实际入口；不要只复制单个 mpv 二进制。
- `renderer/mpv.py` 在 Linux 下显式传入 `--config-dir=<发布目录>/mpv/portable_config`。
- 用户配置中的 `script-opts/thumbfast.conf` 保留了 Windows 的 `mpv_path=mpvnet`；Linux 启动时通过 `--script-opts=thumbfast-mpv_path=<实际 mpv 路径>` 覆盖，不修改源配置。
- 发布包不携带 `portable_config/cache/`、`portable_config/watch_later/`、`portable_config/danmaku-history.json`。
- RPM/DEB 安装后使用同一套目录结构，但根目录固定为 `/opt/HanCast/`；`/usr/bin/HanCast` 只是转交到该目录的启动脚本。
- **禁止入库规则**：`mpv` 二进制包（`mpv-*.AppImage`、`mpv` / `mpv.exe`、解包后的 `runtime/` 等）属于外部依赖，严禁 `git add`、提交或推送到源代码仓库；仓库只保留下载地址、SHA-256 与构建脚本，发布产物只通过 `打包资源/dist/packages/` 产出。

### 4.6 图标目录统一

- 所有打包图标统一存放在 `打包资源/HanCast-ico/`：MSIX 商店图标沿用 `HANCAST-*` / `StoreLogo*` 命名，Linux hicolor 标准尺寸图标为 `HanCast-<size>.png`（16、22、24、32、36、48、64、72、96、128、192、256、512 共 13 张）。
- 不再单独设 `打包资源/linux/icons/`；`linux-build.sh` 直接读取 `打包资源/HanCast-ico/HanCast-<size>.png`。
- `build-msix.ps1` 用大小写敏感的 `HANCAST-*` / `StoreLogo*` 过滤，不会把 Linux 图标拷进 MSIX 的 Assets。

---

## 五、踩坑台账

| 症状 | 原因 | 处理 |
| --- | --- | --- |
| `src-tauri\` 堆积大量 `.dll`/`.pyd`/`mpv/` 且绿色包拷到旧版本 Sidecar | 旧方案依赖 Tauri `bundle.resources` 并在 `src-tauri/` 根平铺文件 | 移除 `tauri.conf.json` 中的 `externalBin`/`resources`，改用 `--no-bundle` + `打包资源\dist\` 统一组装 |
| `mpv\portable_config\watch_later` 播放历史和 `cache` 被打进发布包 | 旧脚本整目录 `Copy-Item mpv` 未过滤运行期目录 | 改用 `robocopy /E /XD watch_later cache` |
| MSIX 任务栏图标带彩色底板 | `priconfig.xml` 的 `AlternateForm` 非空或未索引 `altform-unplated` | 保持 `priconfig.xml` 中 `AlternateForm=""` 并通过 `Assets.resfiles` 精确索引 |
| Inno Setup 报 `EndUpdateResource failed (110)` | Defender 实时防护正在扫描刚生成的 Setup.exe | 脚本内置 5 秒后自动重试一次 |
| Nuitka 报 `LINK : fatal error LNK1104` 且路径中文乱码（`鎵撳寘璧勬簮`） | MSVC `link.exe` 按系统 ANSI(GBK) 解析 `.lnk` 响应文件，而 Nuitka 以 UTF-8 写入中文 `--output-dir` | 脚本先输出到纯 ASCII 的 `hancast-backend\build`，编译完再自动移入 `打包资源\dist\nuitka` 并清理临时目录 |
| Nuitka 产物内含 `types/` 目录导致运行时模块冲突 | 第三方依赖带入同名目录覆盖内置 `types` | 脚本在组装前自动删除 `types/` 目录 |
| MSIX 更新后又弹「是否允许访问网络」，防火墙列表堆出多条同名规则 | 防火墙按 exe **完整路径**识别程序，而 MSIX 每次升级都装进新目录（`..._<版本号>_x64__<发布者哈希>\`），路径一变就当陌生程序；弹窗里点出来的规则不归包所有，旧目录删掉后只剩死条目 | 清单声明包级 `desktop2:FirewallRules`，只针对 `hancast-sidecar.exe`（`Executable="VFS\hancast-sidecar.exe"`，与包内实际路径一致）（`HanCast.exe` 是 Tauri 外壳不监听），**不写端口**——媒体服务器每次随机端口、8080 被占用也回落随机，写死必漏；`Profile="domainAndPrivate"` |
| Linux 打包把 `portable_config/cache`、`watch_later`、`danmaku-history.json` 带进发布包 | 直接整目录复制用户配置 | `linux-build.sh` 使用 tar exclude 排除这三项，并在组装后反向检查 |
| Linux 直接运行 mpv AppImage 依赖 FUSE | 部分发行版未安装 `fuse2` / `libfuse` | 构建时执行 `AppImage --appimage-extract`，随包携带完整 `runtime/`，运行时通过 wrapper 调 `runtime/bin/mpv` |
| Linux thumbfast 找不到 `mpvnet` | 用户配置的 `thumbfast.conf` 为 Windows 写入 `mpv_path=mpvnet` | 启动参数覆盖 `thumbfast-mpv_path` 为随包 `mpv/mpv` 绝对路径 |
| Linux 开机启动程序里 HanCast 没有图标，显示禁用占位图 | `tauri-plugin-autostart` 依赖的 `auto-launch` Linux 启用模板不写 `Icon=` | `patch_linux_autostart_entry()` 在启用自启后和启动时补写 `Icon=`（优先程序同级 `icons/HanCast-256.png` 绝对路径，回退 `Icon=HanCast`），并修正含空格 `Exec=` 引号 |
| Linux 局域网设备扫描不到 HanCast，`/description.xml` 返回 500 | Nuitka 打包后 `os.path.dirname(__file__)` 位于 `hancast_sidecar/protocol`，`../xml` 拼接路径未规范化，文件实际打开失败；不是 Tauri 网络权限问题，capabilities 只限制 IPC | `protocol/server.py` 与 `protocol/dlna.py` 三处改用 `os.path.normpath(os.path.join(...))`，恢复 XML 描述文件读取；若设备主动 M-SEARCH 仍无响应，检查 `firewalld` 是否放行 `1900/udp`（`sudo firewall-cmd --add-service=ssdp`） |
| Linux 从托盘或单实例唤起时窗口只出现，不置顶 | `tao` 的 `set_focus()` 会检查窗口可见状态，而 `show()` / `unminimize()` 异步入队到 GTK 线程，紧跟着调用 `set_focus()` 会被跳过 | `show_main_window()` 在 `show` / `unminimize` 后延迟 150ms，临时 `set_always_on_top(true)` 并 `set_focus()`，随后取消置顶；Wayland 合成器可能忽略置顶，X11 会话才稳定生效 |

---

## 六、出包后验证清单

### Windows

1. 绿色包双击 `HanCast.exe`，主界面正常显示，托盘图标正常，无黑框弹窗。
2. 局域网设备扫描（DLNA/SSDP）正常，能发现/被发现，说明 `hancast-sidecar.exe` 与 `hancast_sidecar/xml/` 加载正常。
3. 投屏播放一个媒体文件，MPV 正常拉起播放，说明 `mpv/` 与 `portable_config/` 正常。
4. Inno Setup 安装包界面为简体中文，安装到默认目录后可正常启动与卸载（卸载后目录干净，不删 `%APPDATA%\HanCast`）。
5. MSIX 双击 `.cer` 导入「受信任的根证书颁发机构」后安装 `.msix`，开始菜单与任务栏图标透明无底板，应用正常启动。

### Linux

1. 解压 `HanCast-<ver>-linux-x64-portable.tar.gz`，进入 `HanCast/`，确认 `./HanCast`、`./hancast-sidecar-x86_64-unknown-linux-gnu`、`./mpv/mpv`、`./mpv/runtime/bin/mpv` 都有执行权限。
2. 运行 `./mpv/mpv --version` 应输出 `mpv v0.42.0`，不依赖系统安装 mpv 或 FUSE。
3. 运行 `./HanCast`，主界面和托盘正常；确认 `mpv/portable_config/` 中的配置生效，且不包含 `cache/`、`watch_later/`、`danmaku-history.json`。
4. 局域网发现与投屏播放一个媒体文件，确认随包 mpv 被拉起，`thumbfast` 不再寻找 `mpvnet`。
5. 用 `rpm -qip` / `rpm -qpR` 核对 RPM 元数据；`sudo dnf install ./HanCast-<ver>-linux-x64.rpm` 后确认 `/opt/HanCast/`、`/usr/bin/HanCast`、桌面入口和图标正常，启动与投屏正常；重启 GNOME「软件」（`gnome-software --quit` 后重新打开）确认「已安装」页能列出 HanCast。
6. 用 `dpkg-deb -I` / `dpkg-deb -c` 核对 DEB 元数据与文件清单（可在 Fedora 上完成）；真机安装验证需要 Ubuntu 24.04+ / Debian 13+ 环境：`sudo apt install ./HanCast-<ver>-linux-x64.deb` 后确认 `/opt/HanCast/`、`/usr/bin/HanCast`、桌面入口和图标正常，启动与投屏正常。

---

## 七、`打包资源\` 目录清单

| 路径 | 内容 | 是否进最小备份 |
| --- | --- | --- |
| `windows-build.ps1` | Windows 全量三端打包主入口 | 是 |
| `linux-build.sh` | Linux x64 便携包 / RPM / DEB 打包主入口 | 是 |
| `PACKAGING.md` | 本文档 | 是 |
| `windows\` | `HanCast.iss` + `languages\ChineseSimplified.isl` | 是 |
| `linux\` | `com.hancast.HanCast.desktop`、`com.hancast.HanCast.metainfo.xml`（`@VERSION@`/`@DATE@` 构建时注入） | 是 |
| `linux\mpv\` | 本地放置的 `mpv-*.AppImage` 打包输入（外部二进制，禁止提交/推送） | 否（本地重新下载并校验 SHA-256） |
| `MSIX\` | `build-msix.ps1`、`AppxManifest.xml`、`priconfig.xml`、`Resources\`、`产品标识\` | 是 |
| `HanCast-ico\` | MSIX 商店全套 85 张 PNG 图标 + Linux hicolor 标准尺寸 `HanCast-<size>.png`（16–512 共 13 张） | 是 |
| `MSIX\Windows上传素材\` | 商店截图与录屏 | 否（素材另存） |
| `MSIX\build-msix\` | MSIX 临时打包工作区 | 否（生成物） |
| `dist\` | Windows / Linux 中间产物、绿色包目录与最终 packages | 否（生成物） |
