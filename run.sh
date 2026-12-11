#!/usr/bin/env bash
# Lanzador desde el código fuente: ./run.sh [carpeta_izq] [carpeta_der]
DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
export PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m tlc "$@"
