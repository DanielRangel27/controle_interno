"""Single source of truth for the application version.

The installer (``packaging/prepare_bundle.ps1``) reads ``__version__`` from here
to generate ``packaging/version.iss`` (consumed by Inno Setup) and the
``version.txt`` shipped in the bundle, so the running app, the installer and the
update manifest never drift apart. Bump this value for every release.
"""

from __future__ import annotations

__version__ = "1.0.3"
