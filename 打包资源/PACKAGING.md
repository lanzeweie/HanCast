# HanCast 打包与资源

三端产物（绿色版、exe 安装版、MSIX 版）统一从 `打包资源\` 产出，全部落到 `打包资源\dist\packages\`。

发布 GitHub Release 时只上传 `portable.zip` 与 `setup.exe`，`.msix` 与 `.cer` 不用上传。

---

## 一、总览

| 脚本 | 产物 | 前置 |
| --- | --- | --- |
| `windows-build.ps1` | `dist\win-x64\HanCast\`（绿色包目录）<br>`HanCast-<ver>-win-x64-portable.zip`<br>`HanCast-<ver>-win-x64-setup.exe`<br>`HanCast-<ver>-win-x64.msix`（+ `.cer`） | uv、Python 3.11+（Nuitka）、Node.js / npm、Rust / cargo-tauri、Inno Setup 6、Windows SDK、根目录 `mpv\` |
| `MSIX\build-msix.ps1` | `HanCast-<ver>-win-x64.msix`（+ `HanCast-test-<ver4>.cer`） | 先跑 `windows-build.ps1 -NoInstaller -NoMsix`；Windows SDK 的 makeappx / makepri / signtool |

编译形态固定为**目录展开式**（Nuitka `--standalone`，非单文件自解压）：
`HanCast.exe`、`hancast-sidecar.exe`、Python 运行时 `*.dll`/`*.pyd`、`hancast_sidecar/xml/` 与 `mpv/` 统一平铺在 `dist\win-x64\HanCast\` 下，绿色包 zip、Inno Setup、MSIX 全部复用这同一份上游目录。

---

## 二、工具链

| 件 | 用途 | 备注 |
| --- | --- | --- |
| uv + Python 3.11+ | 管 `hancast-backend\.venv` 与 Nuitka | 脚本默认配置清华/阿里镜像 |
| Node.js + npm | 构建 Vue 前端（`dist/`） | `npm run build` |
| Rust + cargo-tauri | 构建 `src-tauri\target\release\HanCast.exe` | 使用 `--no-bundle`，避免打冗余 NSIS/MSI |
| Inno Setup 6 | 出 `setup.exe` | `winget install --id JRSoftware.InnoSetup --exact --source winget` |
| Windows 10/11 SDK | `makeappx` / `makepri` / `signtool` | 脚本通过注册表 `KitsRoot10` 自动探测 |
| 根目录 `mpv\` | 随包内嵌 MPV 播放器 | 必须包含 `mpv.exe`、`mpv.com`、`d3dcompiler_43.dll`、`portable_config\` |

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

---

## 四、工程契约

### 4.1 版本号唯一真相源（SSOT）
- 真相源：`package.json` 的 `version`。
- 同步工具：`scripts/sync-version.cjs`，自动同步到 `src-tauri/tauri.conf.json`、`src-tauri/Cargo.toml`、`hancast-backend/pyproject.toml`、`hancast-backend/hancast_sidecar/utils/config.py`、`src/api/commands.ts`、`src/stores/settings.ts`。
- `-Version` 先写回源码再编译；`-SkipSidecar` / `-SkipTauri` 模式下禁止与源码版本号不一致。

### 4.2 Tauri 与 Sidecar 解耦契约
- `src-tauri/tauri.conf.json` 不再声明 `bundle.externalBin` / `bundle.resources`，也不在 `beforeBuildCommand` 里跑 `sync-sidecar.cjs` / `build:sidecar`，彻底杜绝 `src-tauri\` 被 DLL/PYD/mpv 污染。
- `src-tauri/src/sidecar.rs` 在 release 态通过 `app.path().resource_dir()`（即 `HanCast.exe` 所在目录）自动匹配 `hancast-sidecar*.exe`，因此绿色包、Inno Setup、MSIX 均可直接平铺运行。
- `hancast-backend/hancast_sidecar/utils/mpv_manager.py` 查找同级 `mpv/mpv.exe`。
- 开发态（`cargo tauri dev`）不受影响，仍通过 `uv run python -m hancast_sidecar.main` 直连后端源码。

### 4.3 运行时数据与开机自启
- 用户配置与日志存在 `%APPDATA%\HanCast`（`config.py`），不写入安装目录，兼容 `Program Files` 只读与 MSIX 虚拟化。
- MSIX 开机自启走 `AppxManifest.xml` 中的 `windows.startupTask`（`TaskId="HanCastStartup"`，`uap10:Parameters="--autostart"`）。

### 4.4 MSIX 产品标识（Partner Center）
- Identity Name：`553787E6.HanCast`
- Identity Publisher：`CN=682603F3-E654-46AF-88D2-004B86667556`
- PublisherDisplayName：`涵涵`
- Package Family Name：`553787E6.HanCast_bwz770w7pshn4`
- Store ID：`9NK1XWPG6HD5`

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

---

## 六、出包后验证清单

1. 绿色包双击 `HanCast.exe`，主界面正常显示，托盘图标正常，无黑框弹窗。
2. 局域网设备扫描（DLNA/SSDP）正常，能发现/被发现，说明 `hancast-sidecar.exe` 与 `hancast_sidecar/xml/` 加载正常。
3. 投屏播放一个媒体文件，MPV 正常拉起播放，说明 `mpv/` 与 `portable_config/` 正常。
4. Inno Setup 安装包界面为简体中文，安装到默认目录后可正常启动与卸载（卸载后目录干净，不删 `%APPDATA%\HanCast`）。
5. MSIX 双击 `.cer` 导入「受信任的根证书颁发机构」后安装 `.msix`，开始菜单与任务栏图标透明无底板，应用正常启动。

---

## 七、`打包资源\` 目录清单

| 路径 | 内容 | 是否进最小备份 |
| --- | --- | --- |
| `windows-build.ps1` | Windows 全量三端打包主入口 | 是 |
| `PACKAGING.md` | 本文档 | 是 |
| `windows\` | `HanCast.iss` + `languages\ChineseSimplified.isl` | 是 |
| `MSIX\` | `build-msix.ps1`、`AppxManifest.xml`、`priconfig.xml`、`Resources\`、`产品标识\` | 是 |
| `HanCast-ico\` | MSIX 商店全套 85 张 PNG 图标 | 是 |
| `MSIX\Windows上传素材\` | 商店截图与录屏 | 否（素材另存） |
| `MSIX\build-msix\` | MSIX 临时打包工作区 | 否（生成物） |
| `dist\` | Nuitka 中间产物、绿色包目录与最终 packages | 否（生成物） |
