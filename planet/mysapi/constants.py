"""Official Miyoushe & HoYoLAB API endpoint constants for Petit Planet (hyg_cn / hyg_global).

Public BBS constants (gids=10, forums 949/950/951) require no Cookie and are publicly accessible.
Personal account endpoints (roles, luna sign, game_record_hyg, hyg-sdk cdkey, and @reserved stubs)
are faithfully restored at the API layer, while user-facing account commands remain strictly gated
behind `enable_mys_account_commands` (default: False).
"""

from __future__ import annotations

HYG_GAME_BIZ_CN = "hyg_cn"
HYG_GAME_BIZ_OS = "hyg_global"
HYG_SERVER_CN = "prod_gf_cn"
HYG_GAME_ID = 10

HYG_SIGN_ACT_ID = "e202611241658231"
HYG_SIGN_ACT_ID_OS = "e202611201450041"
HYG_SIGN_GAME = "hyg"

OLD_URL = "https://api-takumi.mihoyo.com"
NEW_URL = "https://api-takumi-record.mihoyo.com"
BBS_API = "https://bbs-api.miyoushe.com"
PUBLIC_DATA_API = "https://public-data-api.mihoyo.com"
PUBLIC_API = "https://public-operation-common.mihoyo.com"

OS_HOST = "https://sg-public-api.hoyolab.com"
OS_RECORD_HOST = "https://sg-act-public-api.hoyolab.com"
OS_PUBLIC_DATA_API = "https://sg-public-data-api.hoyoverse.com"
OS_ACCOUNT_API = "https://api-account-os.hoyolab.com"
PUBLIC_OS_API = "https://public-operation-common-sg.hoyoverse.com"

HYG_BIND_API = f"{OLD_URL}/binding/api"
HYG_GAME_INFO_API = f"{HYG_BIND_API}/getUserGameRolesByCookie?game_biz={HYG_GAME_BIZ_CN}"
HYG_RECORD_CARD_API = f"{NEW_URL}/game_record/app/card/wapi/getGameRecordCard"

HYG_LUNA_HOME_API = f"{OLD_URL}/event/luna/home"
HYG_LUNA_INFO_API = f"{OLD_URL}/event/luna/info"
HYG_LUNA_SIGN_API = f"{OLD_URL}/event/luna/sign"
HYG_LUNA_OS_API = f"{OS_RECORD_HOST}/event/luna/hyg/os"

HYG_SDK_URL = "https://hyg-sdk.mihoyo.com"
HYG_SDK_OS_URL = "https://hyg-sdk-os.hoyoverse.com"
HYG_EXCHANGE_CDKEY_RISK_API = f"{HYG_SDK_URL}/common/apicdkey/api/webExchangeCdkeyRisk"
HYG_EXCHANGE_CDKEY_API = f"{HYG_SDK_URL}/common/apicdkey/api/webExchangeCdkey"
HYG_EXCHANGE_CDKEY_OS_RISK_API = f"{HYG_SDK_OS_URL}/common/apicdkey/api/webExchangeCdkeyRisk"
HYG_EXCHANGE_CDKEY_OS_API = f"{HYG_SDK_OS_URL}/common/apicdkey/api/webExchangeCdkey"

HYG_API = f"{OLD_URL}/event/game_record_hyg/api/hyg"
HYG_INDEX_API = f"{HYG_API}/index"
HYG_ROLE_BASIC_API = f"{HYG_API}/role/basicInfo"
HYG_NPC_BASIC_API = f"{HYG_API}/npc/basic"

# @reserved placeholder endpoints pending official Petit Planet rollout
HYG_NOTE_API = f"{NEW_URL}/event/game_record_hyg/api/hyg/note"
HYG_GACHA_RECORD_API = f"{HYG_API}/gacha_record"
HYG_MONTHLY_API = f"{OLD_URL}/event/hyg_ledger/month_info"

PUBLIC_GACHA_LOG_API = f"{PUBLIC_API}/common/gacha_record/api"
HYG_GET_GACHA_LOG_API = f"{PUBLIC_GACHA_LOG_API}/getGachaLog"
PUBLIC_GACHA_OS_LOG_API = f"{PUBLIC_OS_API}/common/gacha_record/api"
HYG_GET_GACHA_OS_LOG_API = f"{PUBLIC_GACHA_OS_LOG_API}/getGachaLog"

# Public Miyoushe BBS forum constants for Petit Planet (gids=10)
HYG_BBS_GIDS = 10
HYG_BBS_FORUM_OFFICIAL = 949
HYG_BBS_FORUM_MARKET = 950
HYG_BBS_FORUM_FRIENDS = 951

HYG_BBS_FORUM_POST_LIST_API = f"{BBS_API}/post/wapi/getForumPostList"
HYG_BBS_HOME_API = f"{BBS_API}/apihub/api/home/new"
HYG_BBS_USER_FULL_INFO_API = f"{BBS_API}/user/wapi/getUserFullInfo"
HYG_BBS_SEARCH_USER_API = f"{BBS_API}/user/wapi/searchUser"
HYG_BBS_POST_FULL_API = f"{BBS_API}/post/wapi/getPostFull"

DS_SALT_CN = "xV8v4Qu54lUKrEYFZkJhB8cuOh9Asafs"
DS_SALT_OS = "okr4obncj8bw5a65hbnn5oo6ixjc3l9w"
DS_SALT_WEB = "7a047e46eadd8693f09513e55bdf6bd8"
