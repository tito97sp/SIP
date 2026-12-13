"""High-performance, pure-Python HTTP server used by CherryPy."""

from __future__ import absolute_import, division, print_function
__metaclass__ = type

try:
    from importlib.metadata import version as _dist_version  # Python 3.8+
except ImportError:
    try:
        from pkg_resources import get_distribution

        def _dist_version(name):
            return get_distribution(name).version
    except ImportError:
        _dist_version = None


try:
    __version__ = _dist_version('cheroot')
except Exception:
    __version__ = 'unknown'
