import sys

if "--input-helper" in sys.argv:       # the mouse/keyboard hook helper process: nothing else may load (see input_helper.py)
    from pchub.core.input_helper import main as helperMain

    sys.exit(helperMain(sys.argv))

import updater_boot

updater_boot.prepare()

from pchub.app import main  # noqa: E402  (must come after the updater)

if __name__ == "__main__":
    sys.exit(main(sys.argv))
