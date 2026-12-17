#!/bin/bash
# 构建 webclash 的 Debian 安装包（在 Debian/Ubuntu 上执行）
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
VER=1.3.39
# 不指定 ARCH 时默认同时产出 amd64 和 arm64 两个包（用户要求每次双平台）
if [ -z "${ARCH:-}" ]; then
  for a in amd64 arm64; do
    ARCH="$a" bash "$0" || exit 1
  done
  exit 0
fi
case "$ARCH" in
  amd64) CORE="$HERE/build/mihomo" ;;
  arm64) CORE="$HERE/build/mihomo-arm64" ;;
  *) echo "不支持的架构: $ARCH（可选 amd64 / arm64）" >&2; exit 1 ;;
esac
[ -f "$CORE" ] || { echo "缺少内核文件: $CORE" >&2; exit 1; }
ROOT="$HERE/build/debroot"
OUT="$HERE/build"

rm -rf "$ROOT"
mkdir -p "$ROOT/DEBIAN" \
         "$ROOT/opt/webclash/bin" \
         "$ROOT/opt/webclash/static" \
         "$ROOT/lib/systemd/system" \
         "$ROOT/etc/logrotate.d"

install -m 755 "$HERE/app.py" "$ROOT/opt/webclash/app.py"
install -m 644 "$HERE/static/index.html" "$ROOT/opt/webclash/static/index.html"
install -m 755 "$CORE" "$ROOT/opt/webclash/bin/mihomo.dist"
install -m 644 "$HERE/systemd/mihomo.service" "$ROOT/lib/systemd/system/mihomo.service"
install -m 644 "$HERE/systemd/webclash.service" "$ROOT/lib/systemd/system/webclash.service"
install -m 644 "$HERE/debian/webclash.logrotate" "$ROOT/etc/logrotate.d/webclash"

install -m 644 "$HERE/debian/control" "$ROOT/DEBIAN/control"
sed -i "s/^Architecture:.*/Architecture: $ARCH/" "$ROOT/DEBIAN/control"
install -m 755 "$HERE/debian/postinst" "$ROOT/DEBIAN/postinst"
install -m 755 "$HERE/debian/prerm" "$ROOT/DEBIAN/prerm"
install -m 755 "$HERE/debian/postrm" "$ROOT/DEBIAN/postrm"

SIZE=$(du -sk --exclude=DEBIAN "$ROOT" | awk '{print $1}')
sed -i "s/^Installed-Size:.*/Installed-Size: $SIZE/" "$ROOT/DEBIAN/control"

# 出厂包不得内置任何机场（订阅）数据：机场由用户安装后自行填写
if find "$ROOT" -path '*etc/webclash*' -o -path '*airports*' -o -name 'config.json' | grep -q .; then
  echo "错误：安装包内出现了机场配置/缓存，打包终止" >&2; exit 1
fi
if ! python3 - "$HERE/app.py" <<'PYCHK'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("wc", sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
c = m.DEFAULT_CONF
assert not c.get("airports"), "DEFAULT_CONF 内置了机场"
assert not c.get("sub_url"), "DEFAULT_CONF 内置了订阅地址"
PYCHK
then
  echo "错误：代码默认配置里带了机场或订阅地址，打包终止" >&2; exit 1
fi

mkdir -p "$OUT"
dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$OUT/webclash_${VER}_${ARCH}.deb"
echo "构建完成: $OUT/webclash_${VER}_${ARCH}.deb"
dpkg-deb --info "$OUT/webclash_${VER}_${ARCH}.deb" | head -20
