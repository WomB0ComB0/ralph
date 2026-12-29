#!/bin/bash
# Do not call load_config here. Even a read-only scan must never source .ralphrc.
handle_cti_command() {
    umask 077
    # Isolated import path and no pycache writes into the installed control surface.
    exec python3 -IB "$SCRIPT_DIR/lib/cti.py" "$@"
}
