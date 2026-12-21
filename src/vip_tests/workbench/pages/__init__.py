"""Workbench page selectors.

Organized to mirror rstudio-pro/e2e/pages/ for easier translation.
The homepage and login page live in ``vip.clients.workbench_pages`` because
framework code needs them too. Each module here contains selector constants and
dynamic selector methods for a specific page or component.
"""

from .console_pane import ConsolePaneSelectors
from .ide_base import IDEBase
from .jupyterlab_session import JupyterLabSession
from .positron_session import PositronSession
from .rstudio_git_pane import ReviewChangesWindow, RStudioGitPane
from .rstudio_session import RStudioSession
from .vscode_session import VSCodeSession

__all__ = [
    "ConsolePaneSelectors",
    "IDEBase",
    "JupyterLabSession",
    "PositronSession",
    "ReviewChangesWindow",
    "RStudioGitPane",
    "RStudioSession",
    "VSCodeSession",
]
