#!/usr/bin/env bash
# Script de inicialização e controle do Roteirizador Shopee para Linux e Termux (Android)

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

PID_FILE="$DIR/.rotas-shopee.pid"

_is_rotas_process() {
    local pid="$1"
    [[ "$pid" =~ ^[0-9]+$ ]] || return 1
    [ -r "/proc/$pid/comm" ] || return 1
    local comm
    comm="$(cat "/proc/$pid/comm" 2>/dev/null || true)"
    if [ "$comm" = "rotas-shopee" ]; then
        return 0
    fi
    if [ -r "/proc/$pid/cmdline" ]; then
        local cmdline
        cmdline="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
        if [[ "$cmdline" == *"$DIR/rotas_shopee.py"* || "$cmdline" == *"python3 rotas_shopee.py"* ]]; then
            return 0
        fi
    fi
    return 1
}

_listar_pids_rotas() {
    local pids=()
    local seen=" "
    if [ -f "$PID_FILE" ]; then
        local pid_salvo
        pid_salvo="$(tr -d '[:space:]' < "$PID_FILE" 2>/dev/null || true)"
        if _is_rotas_process "$pid_salvo"; then
            pids+=("$pid_salvo")
            seen="${seen}${pid_salvo} "
        fi
    fi
    local comm_file pid
    for comm_file in /proc/[0-9]*/comm; do
        [ -r "$comm_file" ] || continue
        if [ "$(cat "$comm_file" 2>/dev/null || true)" = "rotas-shopee" ]; then
            pid="${comm_file#/proc/}"
            pid="${pid%/comm}"
            if [[ "$seen" != *" $pid "* ]]; then
                pids+=("$pid")
                seen="${seen}${pid} "
            fi
        fi
    done
    printf '%s\n' "${pids[@]}"
}

# Opção rápida para parar instâncias rodando em segundo plano:
if [ "${1:-}" = "stop" ] || [ "${1:-}" = "--stop" ] || [ "${1:-}" = "parar" ]; then
    echo "==> Procurando e finalizando processos rotas-shopee..."
    encontrou=0
    while IFS= read -r pid; do
        [ -n "$pid" ] || continue
        encontrou=1
        kill -TERM "$pid" 2>/dev/null || true
        for _ in 1 2 3 4 5 6; do
            if ! _is_rotas_process "$pid"; then
                break
            fi
            sleep 0.5
        done
        if _is_rotas_process "$pid"; then
            kill -KILL "$pid" 2>/dev/null || true
        fi
    done < <(_listar_pids_rotas)
    rm -f "$PID_FILE"

    if command -v termux-wake-unlock >/dev/null 2>&1; then
        termux-wake-unlock 2>/dev/null || true
    fi

    if [ "$encontrou" -eq 1 ]; then
        echo "✅ Processo rotas-shopee finalizado com sucesso."
    else
        echo "ℹ️ Nenhum processo rotas-shopee em execução."
    fi
    exit 0
fi

if [ "${1:-}" = "status" ] || [ "${1:-}" = "--status" ]; then
    echo "==> Processos rotas-shopee em execução:"
    encontrou=0
    while IFS= read -r pid; do
        [ -n "$pid" ] || continue
        encontrou=1
        comm="$(cat "/proc/$pid/comm" 2>/dev/null || echo "?")"
        cmdline="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
        echo "PID $pid ($comm): $cmdline"
    done < <(_listar_pids_rotas)
    if [ "$encontrou" -eq 0 ]; then
        echo "Nenhum processo rotas-shopee ativo."
    fi
    exit 0
fi

echo "=== Roteirizador Shopee (Offline) ==="

# Verifica se está rodando no Termux
if command -v termux-wake-lock >/dev/null 2>&1; then
    echo "==> Ativando termux-wake-lock (evita suspensão pelo Android)..."
    termux-wake-lock
    export ROTAS_DB="${ROTAS_DB:-$HOME/.local/share/rotas/rotas.db}"
    mkdir -p "$(dirname "$ROTAS_DB")"
fi

# Fallback se não estiver configurado
export ROTAS_DB="${ROTAS_DB:-dev.db}"
echo "==> Banco de dados SQLite: $ROTAS_DB"

# Registra o PID atual antes de substituir o processo pelo servidor Python
echo $$ > "$PID_FILE"

# Inicia o servidor Python com nome identificável
exec python3 rotas_shopee.py "$@"
