#!/usr/bin/env bash
# Atalho de compatibilidade para rotas-shopee.sh
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$DIR/rotas-shopee.sh" "$@"
