#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"

# Tag fixa de lançamento do Bottle (nunca usar branch flutuante 'master').
# Nota: o vendor/bottle.py inicialmente incluído no repositório era 0.14-dev (master);
# ao re-vendorizar, fixa-se a release estável abaixo (atualize BOTTLE_SHA256 se alterar a tag).
BOTTLE_TAG="0.13.4"
BOTTLE_URL="https://raw.githubusercontent.com/bottlepy/bottle/${BOTTLE_TAG}/bottle.py"
# Opcional: defina BOTTLE_SHA256 com o hash esperado de bottle-${BOTTLE_TAG}.py para validação estrita.
BOTTLE_SHA256="${BOTTLE_SHA256:-}"

verificar_sha256() {
    local arquivo="$1"
    local esperado="$2"
    if [ -z "$esperado" ]; then
        echo "ℹ️  SHA256 de ${arquivo}: $(sha256sum "$arquivo" | awk '{print $1}') (sem hash fixado configurado)"
        return 0
    fi
    local obtido
    obtido="$(sha256sum "$arquivo" | awk '{print $1}')"
    if [ "$obtido" != "$esperado" ]; then
        echo "❌ Falha na verificação SHA256 de ${arquivo}!"
        echo "   Esperado: $esperado"
        echo "   Obtido:   $obtido"
        exit 1
    fi
    echo "✅ SHA256 verificado: ${arquivo}"
}

echo "==> Baixando Bottle (${BOTTLE_TAG})..."
curl -fsSL -o vendor/bottle.py "$BOTTLE_URL"
verificar_sha256 "vendor/bottle.py" "$BOTTLE_SHA256"

echo "==> Copiando openpyxl e et_xmlfile do sistema..."
python3 -c "
import shutil, os, openpyxl, et_xmlfile
for mod, name in [(openpyxl, 'openpyxl'), (et_xmlfile, 'et_xmlfile')]:
    src = os.path.dirname(mod.__file__)
    dst = os.path.join('vendor', name)
    if os.path.exists(dst): shutil.rmtree(dst)
    shutil.copytree(src, dst)
"

echo "==> Baixando bibliotecas JS/CSS para static/vendor/..."
mkdir -p static/vendor/images
curl -fsSL -o static/vendor/sortable.min.js https://cdn.jsdelivr.net/npm/sortablejs@1.15.2/Sortable.min.js
verificar_sha256 "static/vendor/sortable.min.js" "ca68430703c4f5960e90735867c6e94d29b5a3de37107d8100e5a301007e9e6e"

curl -fsSL -o static/vendor/leaflet.js https://unpkg.com/leaflet@1.9.4/dist/leaflet.js
verificar_sha256 "static/vendor/leaflet.js" "db49d009c841f5ca34a888c96511ae936fd9f5533e90d8b2c4d57596f4e5641a"

curl -fsSL -o static/vendor/leaflet.css https://unpkg.com/leaflet@1.9.4/dist/leaflet.css
verificar_sha256 "static/vendor/leaflet.css" "a7837102824184820dfa198d1ebcd109ff6d0ff9a2672a074b9a1b4d147d04c6"

curl -fsSL -o static/vendor/protomaps-leaflet.js https://unpkg.com/protomaps-leaflet@4.0.1/dist/protomaps-leaflet.js
verificar_sha256 "static/vendor/protomaps-leaflet.js" "8e3d2aa0f5a2fd46871ff9c6ed47fdcdb969bc6ed10bf6719dee507b46a2ec9e"

curl -fsSL -o static/vendor/images/marker-icon.png https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png
verificar_sha256 "static/vendor/images/marker-icon.png" "574c3a5cca85f4114085b6841596d62f00d7c892c7b03f28cbfa301deb1dc437"

curl -fsSL -o static/vendor/images/marker-icon-2x.png https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png
verificar_sha256 "static/vendor/images/marker-icon-2x.png" "00179c4c1ee830d3a108412ae0d294f55776cfeb085c60129a39aa6fc4ae2528"

curl -fsSL -o static/vendor/images/marker-shadow.png https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png
verificar_sha256 "static/vendor/images/marker-shadow.png" "264f5c640339f042dd729062cfc04c17f8ea0f29882b538e3848ed8f10edb4da"

echo "==> Vendorização concluída com sucesso!"
