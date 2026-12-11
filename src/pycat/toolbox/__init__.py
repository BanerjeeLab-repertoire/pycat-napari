# CLAHE's histogram clipping, compiled and bit-identical (see image_processing/fast_clahe.py). Installed here
# because every toolbox module -- in the GUI and in each frame-worker process -- imports this package first.
from pycat.toolbox.image_processing.fast_clahe import install as _install_fast_clahe

_install_fast_clahe()
