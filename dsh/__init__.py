"""dsh —— 极简命令行 Agent：web-search + web-fetch。"""

from .agent import Agent
from .config import Config

__version__ = "0.3.0"
__all__ = ["Agent", "Config", "__version__"]
