"""Miyoushe API error types and retcode localization."""

from __future__ import annotations

import re
from typing import Any

from ..storage import redact_secrets

_LOGIN_RE = re.compile(r"(登录|login)", re.I)


class MysError(Exception):
    """Structured Miyoushe API error mapped from retcode."""

    def __init__(self, code: int | str, uid: str, result: dict[str, Any]) -> None:
        code_str = str(code)
        raw_msg = redact_secrets(str((result or {}).get("message") or "未知错误"))

        if code_str == "10102":
            if raw_msg == "Data is not public for the user":
                msg = f"UID:{uid}，米游社数据未公开"
            else:
                msg = f"UID:{uid}，请先去米游社绑定星布谷地角色"
        elif code_str in ("10041", "5003"):
            msg = f"UID:{uid}，米游社账号异常，暂时无法查询，请检查设备指纹配置"
        elif code_str in ("10035", "1034"):
            msg = f"UID:{uid}，米游社查询遇到验证码"
        elif code_str in ("-1071", "-100"):
            msg = f"UID:{uid}，米游社 Cookie 已失效，请重新绑定 Cookie"
        elif _LOGIN_RE.search(raw_msg):
            msg = f"UID:{uid}，米游社 Cookie 已失效，请重新绑定 Cookie"
        else:
            msg = f"UID:{uid}，米游社接口报错：{raw_msg}"

        super().__init__(msg)
        try:
            self.code = int(code)
        except (TypeError, ValueError):
            self.code = -1
        self.uid = str(uid)
        self.result = result or {}
