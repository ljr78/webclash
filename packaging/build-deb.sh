#!/bin/bash
# 打包 WebClash deb：packaging/build-deb.sh <amd64|arm64> <mihomo 内核路径>
#   amd64 内核用 /opt/webclash/bin/mihomo.dist，arm64 内核按架构另取
set -e
ARCH="${1:-amd64}"
KERNEL="${2:?需要指定该架构的 mihomo 内核文件}"
cd "$(dirname "$0")/.."
VER=$(tr -d '[:space:]' < VERSION)
ROOT=$(mktemp -d /tmp/webclash-deb.XXXXXX)

install -d "$ROOT/opt/webclash/bin" "$ROOT/opt/webclash/static" "$ROOT/DEBIAN" \
           "$ROOT/etc/logrotate.d" "$ROOT/lib/systemd/system"
install -m 644 app.py                    "$ROOT/opt/webclash/app.py"
install -m 755 run.py                    "$ROOT/opt/webclash/run.py"
install -m 644 static/index.html         "$ROOT/opt/webclash/static/index.html"
install -m 755 "$KERNEL"                 "$ROOT/opt/webclash/bin/mihomo.dist"
install -m 644 packaging/systemd/webclash.service packaging/systemd/mihomo.service \
          "$ROOT/lib/systemd/system/"
install -m 644 packaging/logrotate/webclash "$ROOT/etc/logrotate.d/webclash"
install -m 755 packaging/debian/postinst "$ROOT/DEBIAN/postinst"
install -m 755 packaging/debian/prerm    "$ROOT/DEBIAN/prerm"
install -m 755 packaging/debian/postrm   "$ROOT/DEBIAN/postrm"

SIZE=$(du -sk "$ROOT" | cut -f1)
cat > "$ROOT/DEBIAN/control" <<EOF
Package: webclash
Version: $VER
Section: net
Priority: optional
Architecture: $ARCH
Depends: python3 (>= 3.9), systemd, ca-certificates
Conflicts: proxy-panel
Replaces: proxy-panel
Maintainer: Liu Shengxin <admin@local>
Installed-Size: $SIZE
Description: WebClash 机场订阅代理管理器（Web 管理 + mihomo 内核）
  通过网页管理机场订阅：解析订阅列出全部代理服务器，实时测速、
  一键切换节点，对外提供 7890 混合代理端口，Web 管理端口 36688。
EOF

mkdir -p dist
OUT="dist/webclash_${VER}_${ARCH}.deb"
dpkg-deb --build --root-owner-group "$ROOT" "$OUT" >/dev/null
rm -rf "$ROOT"
echo "$OUT  $(ls -l "$OUT" | awk '{print $5}') bytes"
