#!/usr/bin/env bash
# Build a Prose.app that runs on a Mac with nothing else installed but a model
# CLI: the bundle carries the Python code (Resources/prose-quorum) and Python
# 3.12 with numpy (Resources/python). Writes a .zip and a .dmg to
# app/target/dist/. macOS only; needs cargo, cargo-packager and uv.
#
#     app/scripts/release.sh            # version from Cargo.toml
#     VERSION=0.1.0 app/scripts/release.sh
set -euo pipefail

app_dir=$(cd "$(dirname "$0")/.." && pwd)
repo=$(dirname "$app_dir")
version=${VERSION:-$(grep -m1 '^version' "$app_dir/Cargo.toml" | cut -d'"' -f2)}
version=${version#v}
arch=$(uname -m)
dist="$app_dir/target/dist"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Recorded in the binary so an update refreshes the installed copy of the code.
export PROSE_BUILD_ID=${PROSE_BUILD_ID:-$(git -C "$repo" rev-parse --short HEAD)}

echo "==> building Prose $version ($arch, $PROSE_BUILD_ID)"
cd "$app_dir"
cargo build --release
rm -rf target/release/Prose.app
cargo packager -c packager.toml --release --formats app
bundle="$app_dir/target/release/Prose.app"
res="$bundle/Contents/Resources"

echo "==> bundling the Python code"
rm -rf "$res/prose-quorum"
mkdir -p "$res/prose-quorum"
(cd "$repo" && git ls-files --recurse-submodules -z -- \
    prose.py agents.json LICENSE prose_quorum web data .acp/package.json .acp/package-lock.json \
  | tar -cf - --null -T -) | tar -xf - -C "$res/prose-quorum"
test -f "$res/prose-quorum/prose_quorum/serve.py"
[ -n "$(ls -A "$res/prose-quorum/prose_quorum/humanizer/upstream" 2>/dev/null)" ] \
  || { echo "humanizer submodule missing: git submodule update --init" >&2; exit 1; }

echo "==> bundling Python 3.12 + numpy"
export UV_PYTHON_INSTALL_DIR="$work/py" UV_PYTHON_PREFERENCE=only-managed
uv python install 3.12
py=$(uv python find 3.12)
py_home=$(cd "$(dirname "$(realpath "$py")")/.." && pwd)
rm -rf "$res/python"
cp -R "$py_home" "$res/python"
uv pip install --python "$res/python/bin/python3" --break-system-packages numpy

echo "==> trimming the bundled Python"
# Nothing here is used at run time: the installer, GUI toolkits, headers, the
# static library, test suites and bytecode caches. The app points
# PYTHONPYCACHEPREFIX at ~/Library/Caches/Prose, so caches are written there on
# first run and never into the signed bundle.
py_lib="$res/python/lib/python3.12"
rm -rf "$res/python/include" "$res/python/share" \
       "$res/python/lib/pkgconfig" "$res/python/lib/"tcl* "$res/python/lib/"tk* \
       "$res/python/lib/"itcl* "$res/python/lib/"thread* "$res/python/lib/"libtcl* "$res/python/lib/"libtk* \
       "$py_lib/"config-3.12-* "$py_lib/test" "$py_lib/idlelib" "$py_lib/tkinter" "$py_lib/turtledemo" \
       "$py_lib/turtle.py" "$py_lib/ensurepip" "$py_lib/lib2to3" "$py_lib/pydoc_data" \
       "$py_lib/lib-dynload/"_tkinter* "$py_lib/site-packages/"pip "$py_lib/site-packages/"pip-*
find "$res/python/bin" -mindepth 1 ! -name 'python3' ! -name 'python3.12' -exec rm -rf {} +
find "$res/python" -type d \( -name tests -o -name __pycache__ \) -prune -exec rm -rf {} +
find "$res/python" -name '*.pyc' -delete
export PYTHONDONTWRITEBYTECODE=1
du -sh "$res/python"
"$res/python/bin/python3" -c 'import sys, numpy; assert sys.version_info >= (3, 12); print("python", sys.version.split()[0], "numpy", numpy.__version__)'

echo "==> smoke test: the bundled server answers /api/health"
cp -R "$res/prose-quorum" "$work/run"
port=8799
"$res/python/bin/python3" "$work/run/prose_quorum/serve.py" "$port" >"$work/serve.log" 2>&1 &
pid=$!
ok=
for _ in $(seq 1 50); do
  if curl -fsS "http://127.0.0.1:$port/api/health" >/dev/null 2>&1; then ok=1; break; fi
  sleep 0.2
done
kill "$pid" 2>/dev/null || true
if [ -z "$ok" ]; then cat "$work/serve.log" >&2; echo "server did not start" >&2; exit 1; fi
echo "server ok"

# Signing. With SIGN_IDENTITY (a "Developer ID Application: …" identity in the
# keychain) every Mach-O is signed inside-out with the hardened runtime and a
# timestamp, as notarization requires; without it the bundle is signed ad hoc.
identity=${SIGN_IDENTITY:--}
if [ "$identity" = "-" ]; then
  echo "==> signing ad hoc (set SIGN_IDENTITY for a Developer ID signature)"
  sign() { codesign --force --sign - "$@"; }
else
  echo "==> signing as $identity"
  sign() { codesign --force --timestamp --options runtime --sign "$identity" "$@"; }
fi
# Nested code first: the Python interpreter, its dylibs and extension modules.
while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q 'Mach-O'; then
    case "$f" in
      */python/bin/*) sign --entitlements "$app_dir/scripts/python.entitlements" "$f" ;;
      *) sign "$f" ;;
    esac
  fi
done < <(find "$res/python" -type f -print0)
sign "$bundle"
codesign --verify --deep --strict --verbose=2 "$bundle"

mkdir -p "$dist"
name="Prose-$version-macos-$arch"
rm -f "$dist/$name.zip" "$dist/$name.dmg"
mkdir "$work/dmg"
cp -R "$bundle" "$work/dmg/"
ln -s /Applications "$work/dmg/Applications"
hdiutil create -volname "Prose $version" -srcfolder "$work/dmg" -ov -format UDZO "$dist/$name.dmg" >/dev/null
[ "$identity" = "-" ] || codesign --force --timestamp --sign "$identity" "$dist/$name.dmg"

# Notarization, when an App Store Connect API key is given: submit the dmg
# (which covers the app inside), then staple the ticket to both.
# NOTARY_PROFILE names credentials saved with `xcrun notarytool store-credentials`
# (handy on a Mac); NOTARY_KEY_PATH/_ID/ISSUER pass an API key (CI).
notary=()
if [ -n "${NOTARY_PROFILE:-}" ]; then
  notary=(--keychain-profile "$NOTARY_PROFILE")
elif [ -n "${NOTARY_KEY_PATH:-}" ]; then
  notary=(--key "$NOTARY_KEY_PATH" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER")
fi
if [ "$identity" != "-" ] && [ ${#notary[@]} -gt 0 ]; then
  echo "==> notarizing"
  xcrun notarytool submit "$dist/$name.dmg" --wait --timeout 30m "${notary[@]}" \
    --output-format json | tee "$work/notary.json"
  grep -q '"status" *: *"Accepted"' "$work/notary.json" || {
    id=$(sed -n 's/.*"id" *: *"\([^"]*\)".*/\1/p' "$work/notary.json" | head -1)
    [ -n "$id" ] && xcrun notarytool log "$id" "${notary[@]}" || true
    echo "notarization was not accepted" >&2; exit 1; }
  xcrun stapler staple "$dist/$name.dmg"
  xcrun stapler staple "$bundle"
  spctl --assess --type execute --verbose=2 "$bundle"
fi

ditto -c -k --sequesterRsrc --keepParent "$bundle" "$dist/$name.zip"
(cd "$dist" && shasum -a 256 "$name.zip" "$name.dmg" > "$name.sha256")
du -sh "$bundle"
ls -lh "$dist"
