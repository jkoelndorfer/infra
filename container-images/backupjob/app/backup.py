#!/usr/bin/env python3

import sys

from backup.application import BackupApplication
from backup.log import log_unhandled_exception

if __name__ == "__main__":
    sys.excepthook = log_unhandled_exception
    app = BackupApplication()
    sys.exit(app.main(sys.argv[1:]))
