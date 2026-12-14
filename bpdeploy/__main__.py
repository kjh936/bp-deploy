"""python3 -m bpdeploy <validate|prepare|compare-fingerprints>"""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
