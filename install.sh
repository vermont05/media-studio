#!/usr/bin/env bash
# Media Studio installer. ./install.sh [5060ti|5060|7600m] [--reuse] [--only wangp,...]  (see install/install.py)
exec python3 "$(dirname "$0")/install/install.py" "$@"
