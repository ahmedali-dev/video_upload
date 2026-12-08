#!/usr/bin/env bash
# Rebuilds the WebAssembly SHA-256 embedded in app/web/upload.html (needs clang with the wasm32 target).
# The page also contains a plain-JavaScript SHA-256 and uses it if WebAssembly is unavailable or fails its
# self-test, so rebuilding is optional. Usage: tools/build_wasm.sh
set -euo pipefail
cd "$(dirname "$0")"
clang --target=wasm32 -O3 -ffreestanding -fno-builtin -nostdlib \
  -Wl,--no-entry -Wl,--export=k_ptr -Wl,--export=h_ptr -Wl,--export=in_ptr -Wl,--export=in_size \
  -Wl,--export=reset -Wl,--export=update -Wl,--export=final \
  -Wl,--initial-memory=5242880 -Wl,--max-memory=5242880 -Wl,--strip-all \
  -o /tmp/sha256.wasm sha256.c
python3 - <<'PY'
import base64, pathlib, re
b64 = base64.b64encode(pathlib.Path("/tmp/sha256.wasm").read_bytes()).decode()
page = pathlib.Path("../app/web/upload.html")
text = page.read_text(encoding="utf-8")
text, n = re.subn(r'(const WASM_B64 = ")[A-Za-z0-9+/=]*(")', lambda m: m.group(1) + b64 + m.group(2), text)
assert n == 1, "WASM_B64 line not found in upload.html"
page.write_text(text, encoding="utf-8")
print(f"embedded {len(b64)} base64 characters")
PY
