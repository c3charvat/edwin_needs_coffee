# Runs before main.py on every boot.
import sys

# nanogui uses absolute imports (gui.*, drivers.*) rooted at lib/pythonNanoGui
if "/lib/pythonNanoGui" not in sys.path:
    sys.path.append("/lib/pythonNanoGui")
