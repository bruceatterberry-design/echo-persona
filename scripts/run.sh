#!/bin/zsh
# Echo runs by himself (see scripts/install_autostart.sh). This just opens his window.
exec "${0:A:h}/open_echo.sh"
