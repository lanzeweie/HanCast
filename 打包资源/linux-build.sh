#!/usr/bin/env bash
# HanCast Linux 构建脚本
#
# 产物:
#   打包资源/dist/linux-x64/HanCast/
#   打包资源/dist/packages/HanCast-<version>-linux-x64-portable.tar.gz
#   打包资源/dist/packages/HanCast-<version>-linux-x64.rpm（--rpm）
#   打包资源/dist/packages/HanCast-<version>-linux-x64.deb（--deb）
#
# 说明:
#   - 无参数且在交互终端运行时先询问构建选项；带参数时直接执行，适合自动化
#   - Linux 版 mpv 使用本地 打包资源/linux/mpv/ 下的 AppImage 解包后随包携带（AppImage 不入版本库）
#   - 用户 mpv 配置从仓库根目录 mpv/portable_config 复制，并排除运行期数据
#   - Sidecar 与 Tauri 均按 --no-bundle 方式构建，最终目录由本脚本统一组装

set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

RES_ROOT="$SCRIPT_DIR"
DIST_ROOT="$RES_ROOT/dist"
LINUX_DIST_DIR="$DIST_ROOT/linux-x64"
STAGE_DIR="$LINUX_DIST_DIR/HanCast"
PACKAGES_DIR="$DIST_ROOT/packages"

BACKEND_DIR="$REPO_ROOT/hancast-backend"
SIDECAR_DIR="$REPO_ROOT/src-tauri/hancast-sidecar"
SIDECAR_BIN="$SIDECAR_DIR/hancast-sidecar-x86_64-unknown-linux-gnu"
TAURI_BIN="$REPO_ROOT/src-tauri/target/release/HanCast"

# Python 环境完全由 uv 管理，默认落到用户目录，避免触碰系统 Python。
export UV_PYTHON="${UV_PYTHON:-3.13}"
export UV_MANAGED_PYTHON="${UV_MANAGED_PYTHON:-1}"
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$HOME/Downloads/HanCast-uv-python}"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$HOME/Downloads/HanCast-uv-cache}"
export UV_PROJECT_ENVIRONMENT="${UV_PROJECT_ENVIRONMENT:-$BACKEND_DIR/.venv}"

MPV_SOURCE_DIR="$REPO_ROOT/mpv"
PORTABLE_CONFIG_SRC="$MPV_SOURCE_DIR/portable_config"
MPV_APPIMAGE="$RES_ROOT/linux/mpv/mpv-v0.42.0-anylinux-x86_64.AppImage"
MPV_APPIMAGE_SHA256="837b501955a2717e58cdf1575b2e488badd0935f35abcfd98607d6b33df0cf36"
DESKTOP_FILE="$RES_ROOT/linux/com.hancast.HanCast.desktop"
METAINFO_FILE="$RES_ROOT/linux/com.hancast.HanCast.metainfo.xml"
APP_ICON="$REPO_ROOT/src-tauri/icons/icon.png"
LINUX_ICON_DIR="$RES_ROOT/HanCast-ico"
ICON_SIZES=(16 22 24 32 36 48 64 72 96 128 192 256 512)

CLEAN=0
SKIP_DEPS=0
SKIP_SIDECAR=0
SKIP_TAURI=0
NO_PORTABLE=0
BUILD_RPM=0
BUILD_DEB=0
VERSION=""
TEMP_DIR=""

usage() {
    cat <<'EOF'
用法: ./linux-build.sh [选项]

说明:
  无参数且在交互终端运行时进入询问模式；带任意参数时直接执行。

选项:
  --clean              清理 Linux 构建目录、便携包、RPM 与 DEB 包
  --version X.Y.Z      通过 scripts/sync-version.cjs 同步版本号后构建
  --skip-deps          跳过 uv sync 与 npm 依赖安装
  --skip-sidecar       复用 src-tauri/hancast-sidecar 中已有 Sidecar
  --skip-tauri         复用 src-tauri/target/release/HanCast
  --no-portable        不生成便携 tar.gz
  --rpm                额外生成 Fedora RPM 安装包（别名: rpm）
  --deb                额外生成 Debian/Ubuntu DEB 安装包（别名: deb）
  -h, --help           显示本帮助
EOF
}

step() { printf '\n==> %s\n' "$*"; }
ok() { printf '  [OK] %s\n' "$*"; }
note() { printf '       %s\n' "$*"; }
die() { printf '  [ERROR] %s\n' "$*" >&2; exit 1; }

have_cmd() { command -v "$1" >/dev/null 2>&1; }
require_cmd() { have_cmd "$1" || die "缺少命令: $1"; }

ask_yes_no() {
    local prompt="$1"
    local default="${2:-n}"
    local suffix='[y/N]'
    local answer

    if [[ "$default" == "y" ]]; then
        suffix='[Y/n]'
    fi

    read -r -p "  $prompt $suffix " answer || die "读取选择失败，已取消构建"
    answer="${answer//[[:space:]]/}"
    if [[ -z "$answer" ]]; then
        answer="$default"
    fi
    [[ "$answer" =~ ^[yY] ]]
}

format_yn() {
    if (( $1 )); then
        printf '是'
    else
        printf '否'
    fi
}

cleanup() {
    if [[ -n "${TEMP_DIR:-}" && -d "$TEMP_DIR" ]]; then
        rm -rf -- "$TEMP_DIR"
    fi
}
trap cleanup EXIT

INTERACTIVE=0
if (($# == 0)) && [[ -t 0 && -t 1 ]]; then
    INTERACTIVE=1
fi

while (($# > 0)); do
    case "$1" in
        --clean)
            CLEAN=1
            ;;
        --version)
            (($# >= 2)) || die "--version 缺少版本号"
            VERSION="$2"
            shift
            ;;
        --version=*)
            VERSION="${1#*=}"
            ;;
        --skip-deps)
            SKIP_DEPS=1
            ;;
        --skip-sidecar)
            SKIP_SIDECAR=1
            ;;
        --skip-tauri)
            SKIP_TAURI=1
            ;;
        --no-portable)
            NO_PORTABLE=1
            ;;
        --rpm|rpm)
            BUILD_RPM=1
            ;;
        --deb|deb)
            BUILD_DEB=1
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage
            die "未知参数: $1"
            ;;
    esac
    shift
done

printf '\n========================================\n'
printf '  HanCast 构建脚本 (Linux x64)\n'
printf '========================================\n'

[[ "$(uname -s)" == "Linux" ]] || die "此脚本只支持 Linux"
[[ "$(uname -m)" == "x86_64" ]] || die "当前随包 mpv 仅支持 x86_64 架构"
[[ -f "$REPO_ROOT/package.json" && -f "$REPO_ROOT/src-tauri/Cargo.toml" ]] \
    || die "找不到 package.json 或 src-tauri/Cargo.toml，请在仓库内运行此脚本"

for cmd in node tar find sha256sum; do
    require_cmd "$cmd"
done

for size in "${ICON_SIZES[@]}"; do
    icon="$LINUX_ICON_DIR/HanCast-${size}.png"
    [[ -f "$icon" ]] || die "缺少 Linux 标准尺寸图标: $icon"
done

[[ -f "$MPV_APPIMAGE" ]] || die "找不到 Linux mpv AppImage: $MPV_APPIMAGE"
[[ -x "$MPV_APPIMAGE" ]] || die "Linux mpv AppImage 没有执行权限: $MPV_APPIMAGE"
read -r actual_mpv_sha _ < <(sha256sum "$MPV_APPIMAGE")
[[ "$actual_mpv_sha" == "$MPV_APPIMAGE_SHA256" ]] \
    || die "Linux mpv AppImage 校验失败: $actual_mpv_sha"
ok "Linux mpv AppImage 校验通过"

[[ -d "$PORTABLE_CONFIG_SRC" ]] || die "找不到 mpv 配置目录: $PORTABLE_CONFIG_SRC"
[[ -f "$PORTABLE_CONFIG_SRC/mpv.conf" ]] || die "mpv 配置目录缺少 mpv.conf: $PORTABLE_CONFIG_SRC"

current_version="$(cd "$REPO_ROOT" && node -p "require('./package.json').version")"
[[ -n "$current_version" ]] || die "无法从 package.json 读取版本号"

if [[ -z "$VERSION" ]]; then
    VERSION="$current_version"
fi

if (( INTERACTIVE )); then
    printf '\n  请选择构建选项:\n\n'

    if ask_yes_no '清理旧 Linux 产物（dist/linux-x64 与 Linux 分发包）？' n; then
        CLEAN=1
    fi
    if ! ask_yes_no '重新编译 Python Sidecar（Nuitka）？' y; then
        SKIP_SIDECAR=1
    fi
    if ! ask_yes_no '重新编译前端与 Tauri 主程序？' y; then
        SKIP_TAURI=1
    fi
    if ! ask_yes_no '生成便携包 tar.gz？' y; then
        NO_PORTABLE=1
    fi
    if ask_yes_no '生成 Fedora RPM 安装包？' n; then
        BUILD_RPM=1
    fi
    if ask_yes_no '生成 Debian/Ubuntu DEB 安装包？' n; then
        BUILD_DEB=1
    fi

    printf '\n  当前版本: %s\n' "$VERSION"
    read -r -p '  输入新版本号（同步写回全部源码，直接回车保持不变）: ' version_input \
        || die "读取版本号失败，已取消构建"
    version_input="${version_input//[[:space:]]/}"
    if [[ -n "$version_input" ]]; then
        VERSION="$version_input"
    fi

    printf '\n  构建配置:\n'
    printf '  清理旧产物:            %s\n' "$(format_yn "$CLEAN")"
    printf '  重新编译 Sidecar:      %s\n' "$(format_yn "$(( 1 - SKIP_SIDECAR ))")"
    printf '  重新编译前端与 Tauri:  %s\n' "$(format_yn "$(( 1 - SKIP_TAURI ))")"
    printf '  便携包 tar.gz:         %s\n' "$(format_yn "$(( 1 - NO_PORTABLE ))")"
    printf '  Fedora RPM:            %s\n' "$(format_yn "$BUILD_RPM")"
    printf '  Debian/Ubuntu DEB:     %s\n' "$(format_yn "$BUILD_DEB")"
    printf '  版本号:                %s\n\n' "$VERSION"

    if ! ask_yes_no '确认开始构建？' y; then
        printf '  已取消\n'
        exit 0
    fi
fi

[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-.][0-9A-Za-z.-]+)?$ ]] \
    || die "版本号格式不合法: $VERSION"

if (( BUILD_RPM )); then
    if ! have_cmd rpmbuild; then
        local_rpmbuild_dir="$HOME/Downloads/HanCast-tools/rpm-build/usr/bin"
        if [[ -x "$local_rpmbuild_dir/rpmbuild" ]]; then
            export PATH="$local_rpmbuild_dir:$PATH"
        fi
    fi
    require_cmd rpmbuild
    require_cmd rpm
    rpmbuild_prefix="$(cd -- "$(dirname -- "$(command -v rpmbuild)")/.." && pwd)"
fi

if (( BUILD_DEB )); then
    if ! have_cmd dpkg-deb; then
        local_dpkg_dir="$HOME/Downloads/HanCast-tools/dpkg/usr/bin"
        if [[ -x "$local_dpkg_dir/dpkg-deb" ]]; then
            export PATH="$local_dpkg_dir:$PATH"
        fi
    fi
    require_cmd dpkg-deb
fi

if (( ! SKIP_SIDECAR )); then
    require_cmd uv
    if ! have_cmd patchelf; then
        local_patchelf_dir="$HOME/Downloads/HanCast-tools/patchelf/usr/bin"
        if [[ -x "$local_patchelf_dir/patchelf" ]]; then
            export PATH="$local_patchelf_dir:$PATH"
        fi
    fi
    require_cmd patchelf
fi

if (( ! SKIP_TAURI )); then
    require_cmd npm
    require_cmd cargo
    require_cmd rustc
    require_cmd pkg-config

    missing_pkgs=()
    for pkg in webkit2gtk-4.1 gtk+-3.0 libsoup-3.0 javascriptcoregtk-4.1; do
        if ! pkg-config --exists "$pkg"; then
            missing_pkgs+=("$pkg")
        fi
    done
    if ! pkg-config --exists ayatana-appindicator3-0.1 \
        && ! pkg-config --exists appindicator3-0.1; then
        missing_pkgs+=("ayatana-appindicator3-0.1")
    fi
    if ((${#missing_pkgs[@]} > 0)); then
        die "缺少 Tauri Linux 系统依赖: ${missing_pkgs[*]}；请先安装对应开发包"
    fi
fi

if [[ "$VERSION" != "$current_version" ]]; then
    if (( SKIP_SIDECAR || SKIP_TAURI )); then
        die "版本号 $VERSION 与源码当前版本 $current_version 不一致，不能在跳过 Sidecar 或 Tauri 重建时修改版本号"
    fi
    step "同步版本号到全部源码: $VERSION"
    (cd "$REPO_ROOT" && node scripts/sync-version.cjs "$VERSION")
    current_version="$(cd "$REPO_ROOT" && node -p "require('./package.json').version")"
    [[ "$current_version" == "$VERSION" ]] || die "版本号同步校验失败，package.json 仍为 $current_version"
    ok "版本号已同步: $VERSION"
else
    ok "版本号: $VERSION"
fi

if (( CLEAN )); then
    step "清理 Linux 构建产物"
    rm -rf -- "$LINUX_DIST_DIR"
    if [[ -d "$PACKAGES_DIR" ]]; then
        find "$PACKAGES_DIR" -maxdepth 1 -type f \
            \( -name 'HanCast-*-linux-x64-portable.tar.gz' -o -name 'HanCast-*-linux-x64.rpm' \
              -o -name 'HanCast-*-linux-x64.deb' \) -delete
    fi
    ok "已清理 Linux 构建目录、便携包、RPM 与 DEB 包"
fi

if (( ! SKIP_SIDECAR && ! SKIP_DEPS )); then
    step "同步 Python Sidecar 依赖"
    export UV_INDEX_URL="${UV_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}"
    export UV_EXTRA_INDEX_URL="${UV_EXTRA_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple}"
    (cd "$BACKEND_DIR" && uv sync --all-extras)
    ok "Python 依赖就绪"
fi

if (( ! SKIP_TAURI && ! SKIP_DEPS )); then
    if [[ ! -d "$REPO_ROOT/node_modules" ]]; then
        step "安装 npm 依赖"
        (cd "$REPO_ROOT" && npm ci)
        ok "npm 依赖就绪"
    else
        note "复用已有 node_modules"
    fi
fi

if (( SKIP_SIDECAR )); then
    step "复用已有 Sidecar"
    [[ -x "$SIDECAR_BIN" ]] || die "找不到可执行 Sidecar: $SIDECAR_BIN"
    ok "Sidecar: $SIDECAR_BIN"
else
    step "编译 Python Sidecar (Nuitka standalone)"
    (cd "$BACKEND_DIR" && uv run python scripts/build_sidecar.py --force)
    [[ -x "$SIDECAR_BIN" ]] || die "Sidecar 编译完成但找不到: $SIDECAR_BIN"
    ok "Sidecar 编译完成"
fi

if (( SKIP_TAURI )); then
    step "复用已有 Tauri 主程序"
    [[ -x "$TAURI_BIN" ]] || die "找不到可执行 Tauri 主程序: $TAURI_BIN"
    ok "Tauri 主程序: $TAURI_BIN"
else
    step "编译前端与 Tauri 主程序 (--no-bundle)"
    (cd "$REPO_ROOT" && npm run tauri -- build --no-bundle)
    [[ -x "$TAURI_BIN" ]] || die "Tauri 编译完成但找不到: $TAURI_BIN"
    ok "Tauri 主程序编译完成"
fi

step "组装 Linux 便携目录"
rm -rf -- "$STAGE_DIR"
mkdir -p "$STAGE_DIR/mpv"

cp -a "$SIDECAR_DIR"/. "$STAGE_DIR"/
install -m 0755 "$TAURI_BIN" "$STAGE_DIR/HanCast"

for doc in LICENSE README.md; do
    if [[ -f "$REPO_ROOT/$doc" ]]; then
        install -m 0644 "$REPO_ROOT/$doc" "$STAGE_DIR/$doc"
    fi
done

TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/hancast-linux-mpv.XXXXXX")"
(cd "$TEMP_DIR" && "$MPV_APPIMAGE" --appimage-extract >/dev/null)
[[ -d "$TEMP_DIR/AppDir" ]] || die "Linux mpv AppImage 解包失败"
mv -- "$TEMP_DIR/AppDir" "$STAGE_DIR/mpv/runtime"

cat > "$STAGE_DIR/mpv/mpv" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec "$SCRIPT_DIR/runtime/bin/mpv" "$@"
EOF
chmod 0755 "$STAGE_DIR/mpv/mpv"

mkdir -p "$STAGE_DIR/mpv/portable_config"
(
    cd "$PORTABLE_CONFIG_SRC"
    tar \
        --exclude='./cache' \
        --exclude='./cache/*' \
        --exclude='./watch_later' \
        --exclude='./watch_later/*' \
        --exclude='./danmaku-history.json' \
        -cf - .
) | tar -C "$STAGE_DIR/mpv/portable_config" -xf -

install -m 0644 "$DESKTOP_FILE" "$STAGE_DIR/com.hancast.HanCast.desktop"
sed -e "s/@VERSION@/$VERSION/g" -e "s/@DATE@/$(date +%Y-%m-%d)/g" \
    "$METAINFO_FILE" > "$STAGE_DIR/com.hancast.HanCast.metainfo.xml"
chmod 0644 "$STAGE_DIR/com.hancast.HanCast.metainfo.xml"
install -m 0644 "$APP_ICON" "$STAGE_DIR/HanCast.png"
install -d "$STAGE_DIR/icons"
for size in "${ICON_SIZES[@]}"; do
    install -m 0644 "$LINUX_ICON_DIR/HanCast-${size}.png" "$STAGE_DIR/icons/HanCast-${size}.png"
done

for required in \
    HanCast \
    hancast-sidecar-x86_64-unknown-linux-gnu \
    hancast_sidecar/xml/Description.xml \
    mpv/mpv \
    mpv/runtime/bin/mpv \
    mpv/portable_config/mpv.conf \
    mpv/portable_config/scripts/thumbfast.lua; do
    [[ -e "$STAGE_DIR/$required" ]] || die "发布目录校验失败，缺少: $required"
done

for executable in HanCast hancast-sidecar-x86_64-unknown-linux-gnu mpv/mpv mpv/runtime/bin/mpv; do
    [[ -x "$STAGE_DIR/$executable" ]] || die "发布目录校验失败，没有执行权限: $executable"
done

for forbidden in cache watch_later danmaku-history.json; do
    [[ ! -e "$STAGE_DIR/mpv/portable_config/$forbidden" ]] \
        || die "发布目录混入运行期数据: mpv/portable_config/$forbidden"
done

ok "便携目录校验通过: $STAGE_DIR"

if (( NO_PORTABLE )); then
    step "跳过便携包 tar.gz"
else
    step "生成 Linux 便携包"
    mkdir -p "$PACKAGES_DIR"
    tarball="$PACKAGES_DIR/HanCast-$VERSION-linux-x64-portable.tar.gz"
    rm -f -- "$tarball"
    tar -C "$LINUX_DIST_DIR" -czf "$tarball" HanCast
    ok "便携包: $tarball"
fi

if (( BUILD_RPM )); then
    step "生成 Fedora RPM 安装包"

    rpm_topdir="$TEMP_DIR/rpmbuild"
    rpm_spec_dir="$rpm_topdir/SPECS"
    rpm_source_dir="$rpm_topdir/SOURCES"
    rpm_build_dir="$rpm_topdir/BUILD"
    rpm_buildroot_dir="$rpm_topdir/BUILDROOT"
    rpm_output_dir="$rpm_topdir/RPMS"
    rpm_tmp_dir="$rpm_topdir/tmp"
    mkdir -p "$rpm_spec_dir" "$rpm_source_dir" "$rpm_build_dir" \
        "$rpm_buildroot_dir" "$rpm_output_dir" "$rpm_tmp_dir"

    tar -C "$LINUX_DIST_DIR" -cf "$rpm_source_dir/HanCast.tar" HanCast
    rpm_icon_files=""
    for size in "${ICON_SIZES[@]}"; do
        rpm_icon_files+="/usr/share/icons/hicolor/${size}x${size}/apps/HanCast.png"$'\n'
    done
    cat > "$rpm_spec_dir/hancast.spec" <<EOF
%global debug_package %{nil}
%global __os_install_post %{nil}
%global __find_provides %{nil}
%global __find_requires %{nil}
%global _build_id_links none

Name: HanCast
Version: $VERSION
Release: 1%{?dist}
Summary: 跨平台无线投屏与接收端应用
License: GPL-3.0-or-later
URL: https://github.com/lanzeweie/HanCast
Source0: HanCast.tar
BuildArch: x86_64
AutoReqProv: no

Requires: gtk3
Requires: webkit2gtk4.1
Requires: libsoup3
Requires: javascriptcoregtk4.1
Requires: libayatana-appindicator-gtk3

%description
HanCast 是一款开源跨平台无线投屏与接收端应用。
它可以将本地视频、音频、图片或网络链接一键投屏到智能电视等 DLNA 设备，
也可以让电脑作为 DLNA 接收端，接收手机 App 的投屏请求。

主要功能：
- 发送投屏：支持本地文件、HTTP/HTTPS 直链和 B 站视频链接
- 接收投屏：内置 MPV 播放器，兼容常见媒体格式
- 投屏控制：实时预览、音量与进度调节、一键停止、多设备控制
- 投屏安全：新设备确认、超时自动拒绝、信任设备管理

%prep

%build

%install
install -d "%{buildroot}/opt/HanCast"
tar -xpf "%{SOURCE0}" -C "%{buildroot}/opt/HanCast" --strip-components=1
install -d "%{buildroot}/usr/bin"
printf '#!/bin/sh\nexec /opt/HanCast/HanCast "\$@"\n' > "%{buildroot}/usr/bin/HanCast"
chmod 0755 "%{buildroot}/usr/bin/HanCast"
install -d "%{buildroot}/usr/share/applications"
install -m 0644 "%{buildroot}/opt/HanCast/com.hancast.HanCast.desktop" \
    "%{buildroot}/usr/share/applications/com.hancast.HanCast.desktop"
install -d "%{buildroot}/usr/share/metainfo"
install -m 0644 "%{buildroot}/opt/HanCast/com.hancast.HanCast.metainfo.xml" \
    "%{buildroot}/usr/share/metainfo/com.hancast.HanCast.metainfo.xml"
for size in ${ICON_SIZES[*]}; do
    install -d "%{buildroot}/usr/share/icons/hicolor/\${size}x\${size}/apps"
    install -m 0644 "%{buildroot}/opt/HanCast/icons/HanCast-\${size}.png" \
        "%{buildroot}/usr/share/icons/hicolor/\${size}x\${size}/apps/HanCast.png"
done

%files
/opt/HanCast
/usr/bin/HanCast
/usr/share/applications/com.hancast.HanCast.desktop
/usr/share/metainfo/com.hancast.HanCast.metainfo.xml
${rpm_icon_files}
%changelog
* $(date +'%a %b %d %Y') HanCast <lanzeweie@foxmail.com> - $VERSION-1
- Release $VERSION
EOF

    rpmbuild_args=(
        -bb
        --define "_topdir $rpm_topdir"
        --define "_specdir $rpm_spec_dir"
        --define "_sourcedir $rpm_source_dir"
        --define "_builddir $rpm_build_dir"
        --define "_buildrootdir $rpm_buildroot_dir"
        --define "_rpmdir $rpm_output_dir"
        --define "_tmppath $rpm_tmp_dir"
    )
    if [[ -x "$rpmbuild_prefix/lib/rpm/check-files" ]]; then
        rpmbuild_args+=(--define "__check_files $rpmbuild_prefix/lib/rpm/check-files %{buildroot}")
    fi
    TMPDIR="$rpm_tmp_dir" rpmbuild "${rpmbuild_args[@]}" "$rpm_spec_dir/hancast.spec"

    built_rpm="$(find "$rpm_output_dir" -type f -name '*.rpm' -print -quit)"
    [[ -n "$built_rpm" ]] || die "rpmbuild 完成但找不到生成的 RPM"
    mkdir -p "$PACKAGES_DIR"
    rpm_file="$PACKAGES_DIR/HanCast-$VERSION-linux-x64.rpm"
    install -m 0644 "$built_rpm" "$rpm_file"
    rpm -qp --qf '%{NAME} %{VERSION}-%{RELEASE} %{ARCH}\n' "$rpm_file" >/dev/null \
        || die "RPM 元数据校验失败: $rpm_file"
    ok "RPM 包: $rpm_file"
fi

if (( BUILD_DEB )); then
    step "生成 Debian/Ubuntu DEB 安装包"

    deb_root="$TEMP_DIR/deb"
    mkdir -p "$deb_root/DEBIAN" "$deb_root/opt/HanCast" "$deb_root/usr/bin" \
        "$deb_root/usr/share/applications" "$deb_root/usr/share/metainfo"

    cp -a "$STAGE_DIR"/. "$deb_root/opt/HanCast/"
    printf '#!/bin/sh\nexec /opt/HanCast/HanCast "$@"\n' > "$deb_root/usr/bin/HanCast"
    chmod 0755 "$deb_root/usr/bin/HanCast"
    install -m 0644 "$deb_root/opt/HanCast/com.hancast.HanCast.desktop" \
        "$deb_root/usr/share/applications/com.hancast.HanCast.desktop"
    install -m 0644 "$deb_root/opt/HanCast/com.hancast.HanCast.metainfo.xml" \
        "$deb_root/usr/share/metainfo/com.hancast.HanCast.metainfo.xml"
    for size in "${ICON_SIZES[@]}"; do
        install -d "$deb_root/usr/share/icons/hicolor/${size}x${size}/apps"
        install -m 0644 "$deb_root/opt/HanCast/icons/HanCast-${size}.png" \
            "$deb_root/usr/share/icons/hicolor/${size}x${size}/apps/HanCast.png"
    done

    # 目标发行版：Ubuntu 24.04+ / Debian 13+（主程序要求 GLIBC_2.39）。
    # libgtk-3-0t64 | libgtk-3-0 兼容 Ubuntu 24.04 的 t64 包改名。
    deb_installed_size="$(du -sk "$deb_root/opt" "$deb_root/usr" | awk '{s+=$1} END {print s}')"
    cat > "$deb_root/DEBIAN/control" <<EOF
Package: hancast
Version: $VERSION
Architecture: amd64
Maintainer: HanCast <lanzeweie@foxmail.com>
Installed-Size: $deb_installed_size
Depends: libgtk-3-0t64 | libgtk-3-0, libwebkit2gtk-4.1-0, libsoup-3.0-0, libjavascriptcoregtk-4.1-0, libayatana-appindicator3-1
Section: video
Priority: optional
Homepage: https://github.com/lanzeweie/HanCast
Description: 跨平台无线投屏与接收端应用
 HanCast 是一款开源跨平台无线投屏与接收端应用。
 它可以将本地视频、音频、图片或网络链接一键投屏到智能电视等 DLNA 设备，
 也可以让电脑作为 DLNA 接收端，接收手机 App 的投屏请求。
 .
 主要功能：发送投屏（本地文件、HTTP/HTTPS 直链、B 站链接）、
 接收投屏（内置 MPV 播放器）、实时预览与控制、新设备确认与信任管理。
EOF

    mkdir -p "$PACKAGES_DIR"
    deb_file="$PACKAGES_DIR/HanCast-$VERSION-linux-x64.deb"
    rm -f -- "$deb_file"
    dpkg-deb --build --root-owner-group -Zxz "$deb_root" "$deb_file"
    dpkg-deb --info "$deb_file" >/dev/null || die "DEB 元数据校验失败: $deb_file"
    ok "DEB 包: $deb_file"
fi

printf '\nLinux 构建完成。\n'
printf '发布目录: %s\n' "$STAGE_DIR"
if (( ! NO_PORTABLE )); then
    printf '便携包:   %s\n' "$PACKAGES_DIR/HanCast-$VERSION-linux-x64-portable.tar.gz"
fi
if (( BUILD_RPM )); then
    printf 'RPM 包:   %s\n' "$PACKAGES_DIR/HanCast-$VERSION-linux-x64.rpm"
fi
if (( BUILD_DEB )); then
    printf 'DEB 包:   %s\n' "$PACKAGES_DIR/HanCast-$VERSION-linux-x64.deb"
fi
