#!/bin/bash
# Sheet Transposer.app 을 빌드해 설치합니다.  사용법: macos/build_app.sh [설치폴더(기본 /Applications)]
# 앱은 이 저장소의 backend/.venv 를 사용하므로, 먼저 README의 백엔드 설치를 마쳐야 합니다.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="Sheet Transposer"
DEST="${1:-/Applications}"
PORT=8723
BUILD="$ROOT/macos/build"
PY="$ROOT/backend/.venv/bin/python"

[ -x "$PY" ] || { echo "backend/.venv 가 없습니다. README의 백엔드 설치를 먼저 하세요." >&2; exit 1; }

rm -rf "$BUILD"
mkdir -p "$BUILD"

echo "==> 프론트엔드 빌드 (같은 서버에서 서빙되므로 API 주소는 상대경로)"
(cd "$ROOT/frontend" && npm install --silent && VITE_API_URL="" npm run build >/dev/null)

echo "==> 아이콘 생성"
"$PY" "$ROOT/macos/make_icon.py" "$BUILD/icon_1024.png"
ICONSET="$BUILD/AppIcon.iconset"
mkdir "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$BUILD/icon_1024.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2))
  sips -z $d $d "$BUILD/icon_1024.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$BUILD/AppIcon.icns"

echo "==> 앱 번들 생성"
sed -e "s|__BACKEND_DIR__|$ROOT/backend|g" -e "s|__PORT__|$PORT|g" \
  "$ROOT/macos/launcher.applescript" > "$BUILD/launcher.applescript"
APP="$BUILD/$APP_NAME.app"
osacompile -s -o "$APP" "$BUILD/launcher.applescript"

PLIST="$APP/Contents/Info.plist"
cp "$BUILD/AppIcon.icns" "$APP/Contents/Resources/applet.icns"
# 최신 macOS 애플릿은 Assets.car 의 기본 아이콘을 우선하므로 제거
rm -f "$APP/Contents/Resources/Assets.car"
plutil -remove CFBundleIconName "$PLIST" 2>/dev/null || true
plutil -replace CFBundleIconFile -string "applet" "$PLIST"
plutil -replace CFBundleIdentifier -string "local.sheet-transposer" "$PLIST"
plutil -replace CFBundleName -string "$APP_NAME" "$PLIST"
codesign --force --deep -s - "$APP"

echo "==> 설치: $DEST/$APP_NAME.app"
rm -rf "$DEST/$APP_NAME.app"
cp -R "$APP" "$DEST/"
touch "$DEST/$APP_NAME.app"
echo "완료"
