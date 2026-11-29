#!/usr/bin/env bash
# Script para finalizar com segurança o processo do Roteirizador Shopee via PID/proc
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$DIR/rotas-shopee.sh" stop
