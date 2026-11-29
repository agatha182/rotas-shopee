#!/usr/bin/env bash
# Instalador e atualizador rápido do Rotas Shopee (Beta) para Termux (Android) e Linux
set -euo pipefail

ROTAS_VERSION="${ROTAS_VERSION:-v0.1.0-beta}"
ROTAS_DIR="${ROTAS_DIR:-$HOME/rotas-shopee}"
ZIP_URL="https://github.com/agatha182/rotas-shopee/archive/refs/tags/${ROTAS_VERSION}.zip"

echo "=== Rotas Shopee (${ROTAS_VERSION}) — Instalador ==="

# 1. Dependências básicas
if command -v pkg >/dev/null 2>&1; then
    echo "==> Termux detectado. Instalando dependências (python, curl, unzip)..."
    pkg update -y
    pkg install -y python curl unzip

    if [ ! -d "$HOME/storage" ] && command -v termux-setup-storage >/dev/null 2>&1; then
        echo "==> Solicitando permissão de armazenamento (termux-setup-storage)..."
        termux-setup-storage || true
    fi
else
    for cmd in python3 curl unzip; do
        if ! command -v "$cmd" >/dev/null 2>&1; then
            echo "Erro: comando '$cmd' não encontrado. Instale-o e tente novamente." >&2
            exit 1
        fi
    done
fi

# 2. Download e extração em pasta temporária
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

ZIP_FILE="$TMP_DIR/rotas-shopee.zip"
EXTRACT_DIR="$TMP_DIR/extract"
mkdir -p "$EXTRACT_DIR"

echo "==> Baixando release ${ROTAS_VERSION}..."
curl -fL "$ZIP_URL" -o "$ZIP_FILE"

echo "==> Descompactando arquivos..."
unzip -qo "$ZIP_FILE" -d "$EXTRACT_DIR"

SRC_DIR="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
if [ -z "$SRC_DIR" ] || [ ! -f "$SRC_DIR/rotas_shopee.py" ]; then
    echo "Erro: estrutura inesperada dentro do arquivo ZIP." >&2
    exit 1
fi

# 3. Instalação / atualização preservando dados pessoais
if [ -d "$ROTAS_DIR" ]; then
    echo "==> Atualizando instalação existente em: $ROTAS_DIR (preservando config.json, planilhas/ e relatorios/)..."
    BACKUP_DIR="$TMP_DIR/backup"
    mkdir -p "$BACKUP_DIR"

    [ -f "$ROTAS_DIR/config.json" ] && cp -a "$ROTAS_DIR/config.json" "$BACKUP_DIR/config.json"
    [ -d "$ROTAS_DIR/planilhas" ] && cp -a "$ROTAS_DIR/planilhas" "$BACKUP_DIR/planilhas"
    [ -d "$ROTAS_DIR/relatorios" ] && cp -a "$ROTAS_DIR/relatorios" "$BACKUP_DIR/relatorios"

    cp -a "$SRC_DIR/." "$ROTAS_DIR/"

    [ -f "$BACKUP_DIR/config.json" ] && cp -a "$BACKUP_DIR/config.json" "$ROTAS_DIR/config.json"
    [ -d "$BACKUP_DIR/planilhas" ] && cp -a "$BACKUP_DIR/planilhas/." "$ROTAS_DIR/planilhas/"
    [ -d "$BACKUP_DIR/relatorios" ] && cp -a "$BACKUP_DIR/relatorios/." "$ROTAS_DIR/relatorios/"
else
    echo "==> Instalando em: $ROTAS_DIR..."
    mkdir -p "$(dirname "$ROTAS_DIR")"
    mv "$SRC_DIR" "$ROTAS_DIR"
fi

# 4. Configuração inicial e permissões
cd "$ROTAS_DIR"
if [ ! -f "$ROTAS_DIR/config.json" ] && [ -f "$ROTAS_DIR/config.example.json" ]; then
    cp "$ROTAS_DIR/config.example.json" "$ROTAS_DIR/config.json"
    echo "==> Criado config.json a partir de config.example.json."
fi

chmod +x rotas-shopee.sh parar-shopee.sh start.sh rotas_shopee.py 2>/dev/null || true
mkdir -p "$HOME/.local/share/rotas"
if [ -d "$HOME/storage/downloads" ]; then
    mkdir -p "$HOME/storage/downloads/Romaneio"
fi

echo ""
echo "✅ Instalação concluída em: $ROTAS_DIR"
echo "Próximos passos:"
echo "  1. (Opcional) Edite suas coordenadas iniciais em: $ROTAS_DIR/config.json"
echo "  2. Inicie o servidor:"
echo "     cd \"$ROTAS_DIR\" && ./rotas-shopee.sh"
echo "  3. Abra no navegador: http://127.0.0.1:8090"
