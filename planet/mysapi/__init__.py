"""Miyoushe / HoYoLAB API client for Petit Planet (hyg_cn / hyg_global)."""

from .client import BuiltMysRequest, MysHygApi
from .constants import (
    BBS_API,
    HYG_BBS_FORUM_FRIENDS,
    HYG_BBS_FORUM_MARKET,
    HYG_BBS_FORUM_OFFICIAL,
    HYG_BBS_GIDS,
    HYG_GAME_BIZ_CN,
    HYG_GAME_BIZ_OS,
    HYG_GAME_ID,
    HYG_SERVER_CN,
    HYG_SIGN_ACT_ID,
    HYG_SIGN_ACT_ID_OS,
    HYG_SIGN_GAME,
)
from .errors import MysError
from .tool import EndpointSpec, HygApiTool

__all__ = [
    "BBS_API",
    "BuiltMysRequest",
    "EndpointSpec",
    "HYG_BBS_FORUM_FRIENDS",
    "HYG_BBS_FORUM_MARKET",
    "HYG_BBS_FORUM_OFFICIAL",
    "HYG_BBS_GIDS",
    "HYG_GAME_BIZ_CN",
    "HYG_GAME_BIZ_OS",
    "HYG_GAME_ID",
    "HYG_SERVER_CN",
    "HYG_SIGN_ACT_ID",
    "HYG_SIGN_ACT_ID_OS",
    "HYG_SIGN_GAME",
    "HygApiTool",
    "MysError",
    "MysHygApi",
]
