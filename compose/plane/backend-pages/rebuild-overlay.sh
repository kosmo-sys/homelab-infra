#!/usr/bin/env bash
# Regenera overlay/ desde el diff del PR #9757 aplicado sobre Plane v1.5.3.
# Uso: ./rebuild-overlay.sh [directorio-destino-del-clone]
# Requiere git. No modifica la imagen ni el servidor.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="${1:-$(mktemp -d)}"
src="$work/plane-src"
if [ ! -d "$src/.git" ]; then
  git clone --quiet --depth 1 --branch v1.5.3 https://github.com/makeplane/plane.git "$src"
fi
commit="$(git -C "$src" rev-parse HEAD)"
if [ "$commit" != "940e27cb8a31c153d9a96cc17934235c0149c9c8" ]; then
  echo "El tag v1.5.3 apunta a $commit, se esperaba 940e27cb8a31c153d9a96cc17934235c0149c9c8" >&2
  exit 1
fi
git -C "$src" checkout --quiet -- .
git -C "$src" apply --exclude='apps/api/plane/tests/*' "$here/pr-9757-pages.diff"
rm -rf "$here/overlay"
for f in \
  api/serializers/__init__.py \
  api/serializers/page.py \
  api/urls/__init__.py \
  api/urls/page.py \
  api/views/__init__.py \
  api/views/page.py \
  utils/openapi/__init__.py \
  utils/openapi/decorators.py \
  utils/openapi/examples.py \
  utils/openapi/parameters.py
do
  mkdir -p "$here/overlay/$(dirname "$f")"
  cp "$src/apps/api/plane/$f" "$here/overlay/$f"
done
( cd "$here/overlay" && find . -type f -printf '%P\0' | sort -z | xargs -0 sha256sum > ../overlay.sha256 )
echo "overlay regenerado en $here/overlay"
