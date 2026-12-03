import os
import subprocess
import sys

if sys.platform == "win32":
    os.environ["PYTHONUTF8"] = "1"  # for the helper programs
    if not sys.flags.utf8_mode:  # and for this one: Windows' own text encoding cannot hold every reply
        sys.exit(subprocess.call([sys.executable, "-X", "utf8", "-m", "phantom_voice", *sys.argv[1:]]))

from .app import main

sys.exit(main())
