"""Tests for credential safety, moderation, command prefixes, and strict UMO scope rules."""

from __future__ import annotations

import pytest

from planet.config import DEFAULT_PREFIXES
from planet.prefix import (
    strip_command_prefix,
    strip_leading_hash_prefixes,
)
from planet.safety import (
    build_credential_check_views,
    contains_mys_cookie_signature,
    contains_sensitive_credential,
    contains_sensitive_credential_in_views,
    is_official_planet_url,
    moderate_text,
    validate_share_code,
    validate_star_code,
)
from planet.scope import (
    is_group_event_session_matching,
    is_group_session_matching,
    is_valid_platform_id,
    make_subscription_key,
    normalize_group_push_umo,
    normalize_platform_name,
    parse_subscription_key,
    parse_umo,
    resolve_group_delivery_target,
    resolve_group_target_from_session_id,
    validate_group_event_umo,
    validate_group_umo,
    validate_private_umo,
)
from planet.storage import redact_secrets

# ---------- safety.py ----------


@pytest.mark.parametrize(
    "text",
    [
        "ltuid_v2=123456; cookie_token_v2=abc",
        "cookie_token=abc",
        "ltuid_v2 = 123",
        "account_id_v2:123",
        "stoken_v2=xyz",
        "ltoken=abc; mid=123",
    ],
)
def test_contains_mys_cookie_signature_detects_cookie_pairs(text: str) -> None:
    assert contains_mys_cookie_signature(text) is True
    assert contains_sensitive_credential(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "我的cookie很好吃",
        "今天菜价很高",
        "cookie_token_v2 abcdefghijklmnop",
    ],
)
def test_plain_chat_is_not_flagged_as_cookie_signature(text: str) -> None:
    assert contains_mys_cookie_signature(text) is False
    assert contains_sensitive_credential(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer abcdefghijklmnop",
        "Bearer abcdefghijklmnop",
        "cookie: SESSION=abcdef123456",
        "cookie=abcdef",
    ],
)
def test_contains_sensitive_credential_detects_generic_auth_formats(text: str) -> None:
    assert contains_sensitive_credential(text) is True
    assert contains_mys_cookie_signature(text) is False


def test_redact_secrets_masks_tokens_cookies_and_bearer_values() -> None:
    assert redact_secrets("") == ""
    assert redact_secrets("stoken=zzz; hello") == "stoken=[REDACTED]; hello"
    assert redact_secrets("Bearer abc.def") == "Bearer [REDACTED]"
    assert redact_secrets("cookie=abcdef123") == "cookie=[REDACTED]"
    redacted = redact_secrets("ltuid_v2=123456; cookie_token_v2=abc")
    assert "cookie_token_v2=[REDACTED]" in redacted
    assert "abc" not in redacted
    assert "Authorization: Bearer abc.def" not in redact_secrets("Authorization: Bearer abc.def")


def test_build_credential_check_views_generates_isolation_and_join_views() -> None:
    views = build_credential_check_views(
        "x",
        segment_groups=[["ltuid_v2=", "123456", "ltuid_v2="]],
    )
    assert "x" in views
    assert "ltuid_v2=" in views
    assert "123456" in views
    assert "ltuid_v2= 123456 ltuid_v2=" in views
    assert "ltuid_v2=\n123456\nltuid_v2=" in views
    assert "ltuid_v2=123456ltuid_v2=" in views
    assert len(views) == len(set(views))


def test_contains_sensitive_credential_in_views_catches_split_segments() -> None:
    assert contains_sensitive_credential_in_views(segment_groups=[["ltuid_v2=", "123456"]]) is True
    assert contains_sensitive_credential_in_views(segment_groups=[["今天", "菜价"]]) is False
    assert contains_sensitive_credential_in_views("normal text") is False


def test_moderate_text_rejects_empty_and_handles_risk_words() -> None:
    empty = moderate_text("   ")
    assert empty.allowed is False
    assert empty.review_required is False
    assert "内容不能为空" in empty.reason

    hit = moderate_text("出售外挂脚本")
    assert hit.allowed is True
    assert hit.review_required is True
    assert hit.hit_word == "外挂"
    assert "命中风险词" in hit.reason

    custom = moderate_text("this is SCAM", risk_words=["Scam"])
    assert custom.review_required is True
    assert custom.hit_word == "Scam"


def test_moderate_text_whitelist_and_force_review() -> None:
    whitelisted = moderate_text("今天的菜价很高，求购树胶")
    assert whitelisted.allowed is True
    assert whitelisted.review_required is False
    assert whitelisted.whitelisted is True

    normal = moderate_text("今天天气不错")
    assert normal.allowed is True
    assert normal.review_required is False
    assert normal.whitelisted is False

    forced = moderate_text("普通内容", force_review=True)
    assert forced.allowed is True
    assert forced.review_required is True
    assert "全量内容审核" in forced.reason


def test_moderate_text_blocks_contacts_only_when_enabled() -> None:
    allowed_by_default = moderate_text("联系我 13800138000", block_contacts=False)
    assert allowed_by_default.allowed is True

    for content, expected in (
        ("联系我 13800138000", "手机号"),
        ("加我 微信: abc12345", "联系方式"),
        ("看这里 https://example.com/abc", "外部链接"),
    ):
        blocked = moderate_text(content, block_contacts=True)
        assert blocked.allowed is False
        assert expected in blocked.reason


@pytest.mark.parametrize(
    "url",
    [
        "https://planet.mihoyo.com/",
        "https://act.mihoyo.com/event",
        "https://mhyurl.cn/abc",
        "https://www.miyoushe.com/planet/",
        "https://miyoushe.com/",
        "https://PLANET.MIHOYO.COM/x",
    ],
)
def test_is_official_planet_url_accepts_whitelisted_https_hosts(url: str) -> None:
    assert is_official_planet_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "",
        "not a url",
        "http://planet.mihoyo.com/",
        "https://evil.com/",
        "https://planet.mihoyo.com.evil.com/",
        "https://evil.com/?u=https://planet.mihoyo.com/",
        "javascript:alert(1)",
    ],
)
def test_is_official_planet_url_rejects_non_whitelisted_or_http_urls(url: str) -> None:
    assert is_official_planet_url(url) is False


def test_validate_share_code_and_star_code_formats() -> None:
    ok, normalized, error = validate_share_code(" ab12cd34 ")
    assert (ok, normalized, error) == (True, "AB12CD34", "")
    ok, normalized, _ = validate_share_code("ab-12cd")
    assert ok is True and normalized == "AB-12CD"
    for bad in ("", "ABC", "A" * 17, "ABC_DEF", "邀请码123456"):
        ok, _, error = validate_share_code(bad)
        assert ok is False
        assert "邀请码格式无效" in error

    ok, normalized, error = validate_star_code(" ab12cd34 ")
    assert (ok, normalized, error) == (True, "AB12CD34", "")
    assert validate_star_code("A" * 24)[0] is True
    for bad in ("", "ABC", "A" * 25, "ABC-12", "ab12cd 34"):
        ok, _, error = validate_star_code(bad)
        assert ok is False
        assert "星空码格式无效" in error


# ---------- prefix.py ----------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("p帮助", "帮助"),
        ("P 帮助 星谷图鉴", "帮助 星谷图鉴"),
        ("phelp", "help"),
        ("p help", "help"),
        ("pcode", "code"),
        ("p code", "code"),
        ("pp商店 番茄", "商店 番茄"),
        ("planet图鉴 草鱼", "图鉴 草鱼"),
        ("#星布谷地 菜价", "菜价"),
        ("#星布友邻 云果", "友邻 云果"),
        ("#杏鲍菇菜谱 竹笋", "菜谱 竹笋"),
        ("#星布 帮助", "帮助"),
        ("#杏鲍菇 开荒", "开荒"),
        ("p绑定ck ltuid_v2=1", "绑定ck ltuid_v2=1"),
    ],
)
def test_strip_command_prefix_accepts_supported_prefixes(text: str, expected: str) -> None:
    assert strip_command_prefix(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "p",
        "pp",
        "planet",
        "python",
        "please",
        "play",
        "print",
        "planetarium",
        "ppap",
        "p123",
        "punknown",
        "普通聊天消息",
    ],
)
def test_strip_command_prefix_does_not_trigger_on_normal_words(text: str) -> None:
    assert strip_command_prefix(text) is None


def test_strip_command_prefix_mys_attached_commands_are_gated() -> None:
    assert strip_command_prefix("pcdk") is None
    assert strip_command_prefix("pcdk", allow_mys_attached=True) == "cdk"
    assert strip_command_prefix("pcdk-u XBGD1204", allow_mys_attached=True) == "cdk-u XBGD1204"
    assert strip_command_prefix("p cdk", allow_mys_attached=True) == "cdk"
    # `pck绑定...` is always preserved for the credential guard regardless of the gate.
    assert strip_command_prefix("pck绑定ltuid_v2=1") == "ck绑定ltuid_v2=1"


def test_strip_command_prefix_custom_prefixes_and_hash_derivation() -> None:
    assert strip_command_prefix("!帮助", ("!",)) == "帮助"
    assert strip_leading_hash_prefixes(DEFAULT_PREFIXES) == ["星布谷地", "星布", "杏鲍菇"]
    assert strip_leading_hash_prefixes(("p", "#星布", "#abc", "##双", "#")) == ["星布", "双"]


# ---------- scope.py ----------


def test_platform_id_and_subscription_key_validation() -> None:
    assert normalize_platform_name("  AIOCQHTTP ") == "aiocqhttp"
    assert normalize_platform_name(None) == ""
    assert is_valid_platform_id("aiocqhttp") is True
    assert is_valid_platform_id(" aiocqhttp") is False
    assert is_valid_platform_id("a:b") is False
    assert is_valid_platform_id("a b") is False
    assert is_valid_platform_id("") is False

    assert make_subscription_key("aiocqhttp", "100") == "aiocqhttp:100"
    with pytest.raises(ValueError):
        make_subscription_key("a:b", "100")
    with pytest.raises(ValueError):
        make_subscription_key("aiocqhttp", "  ")

    assert parse_subscription_key("aiocqhttp:100") == ("aiocqhttp", "100")
    assert parse_subscription_key("aiocqhttp:group:100") == ("aiocqhttp", "group:100")
    for bad in (None, "", "100", ":100", " aiocqhttp:100", "aiocqhttp: 100", "aiocqhttp:"):
        assert parse_subscription_key(bad) is None


def test_parse_umo_requires_three_valid_segments_and_known_message_type() -> None:
    parsed = parse_umo("aiocqhttp:GroupMessage:800001")
    assert parsed == ("aiocqhttp", "GroupMessage", "800001")
    assert parse_umo("aiocqhttp:FriendMessage:100001") == ("aiocqhttp", "FriendMessage", "100001")
    for bad in (
        None,
        "",
        "aiocqhttp:GroupMessage",
        "aiocqhttp:OtherMessage:1",
        ":GroupMessage:1",
        "aiocqhttp:GroupMessage:",
        "aiocqhttp :GroupMessage:1",
        "aiocqhttp:GroupMessage: 1",
        "aiocqhttp:GroupMessage:1:extra",
    ):
        result = parse_umo(bad)
        if bad == "aiocqhttp:GroupMessage:1:extra":
            # split(":", 2) keeps the extra colon inside the session id
            assert result == ("aiocqhttp", "GroupMessage", "1:extra")
        else:
            assert result is None


@pytest.mark.parametrize("platform", ["aiocqhttp", "slack", "qq_official", "qq_official_webhook"])
def test_underscore_tail_platform_resolution(platform: str) -> None:
    assert resolve_group_delivery_target("800001", platform_name=platform) == "800001"
    assert resolve_group_delivery_target("20001_800001", platform_name=platform) == "800001"
    assert resolve_group_delivery_target("20001_800001_extra", platform_name=platform) == ""
    assert (
        resolve_group_delivery_target("800001", platform_name=platform, expected_group_id="800001")
        == "800001"
    )
    assert (
        resolve_group_delivery_target("20001_800001", platform_name=platform, expected_group_id="800001")
        == "800001"
    )
    assert resolve_group_target_from_session_id("20001_800001", platform_name=platform) == "800001"


def test_adapter_specific_delivery_target_resolution() -> None:
    assert resolve_group_delivery_target("chan", platform_name="discord") == "chan"
    assert resolve_group_delivery_target("guild_chan", platform_name="discord") == "chan"
    assert resolve_group_delivery_target("guild_chan_extra", platform_name="discord") == ""

    assert resolve_group_delivery_target("chat", platform_name="lark") == "chat"
    assert resolve_group_delivery_target("ou_1%oc_1", platform_name="lark") == "oc_1"
    assert resolve_group_delivery_target("a%b%c", platform_name="lark") == ""

    assert resolve_group_delivery_target("room%room1", platform_name="misskey") == "room1"
    assert (
        resolve_group_delivery_target("room%room1", platform_name="misskey", expected_group_id="room1")
        == "room1"
    )
    assert (
        resolve_group_delivery_target("room%room1_s1", platform_name="misskey", expected_group_id="room1")
        == ""
    )
    assert resolve_group_delivery_target("room1", platform_name="misskey") == "room1"
    assert resolve_group_delivery_target("foo%bar", platform_name="misskey") == ""

    for platform in ("dingtalk", "telegram", "matrix", "unknown"):
        assert resolve_group_delivery_target("a_b_c", platform_name=platform) == "a_b_c"
    assert resolve_group_delivery_target("", platform_name="telegram") == ""


def test_group_event_session_matching_is_strict_per_adapter() -> None:
    assert is_group_event_session_matching("800001", "800001", platform_name="aiocqhttp")
    assert is_group_event_session_matching("20001_800001", "800001", platform_name="aiocqhttp", sender_id="20001")
    assert not is_group_event_session_matching("20001_800001_extra", "800001", platform_name="aiocqhttp")
    assert not is_group_event_session_matching("800002", "800001", platform_name="aiocqhttp")
    assert not is_group_event_session_matching("", "800001", platform_name="aiocqhttp")
    assert not is_group_event_session_matching("800001", "", platform_name="aiocqhttp")

    assert is_group_event_session_matching("20001_888", "888", platform_name="discord")
    assert not is_group_event_session_matching("20001_888_101", "888", platform_name="discord")
    assert not is_group_event_session_matching("20001_888_101", "101", platform_name="discord")
    assert is_group_event_session_matching("ou_1%oc_1", "oc_1", platform_name="lark")
    assert is_group_event_session_matching("oc_1", "oc_1", platform_name="lark")

    assert is_group_event_session_matching("cid1", "cid1", platform_name="dingtalk")
    assert is_group_event_session_matching("sender1", "cid1", platform_name="dingtalk", sender_id="sender1")
    assert not is_group_event_session_matching(
        "sender1", "cid1", platform_name="dingtalk", sender_id="sender1", session_isolated=False
    )
    assert not is_group_event_session_matching("sender1", "cid1", platform_name="dingtalk", sender_id="other")

    assert is_group_event_session_matching("room%r1", "r1", platform_name="misskey")
    assert is_group_event_session_matching("r1", "r1", platform_name="misskey")
    assert is_group_event_session_matching("r1_s1", "r1", platform_name="misskey", sender_id="s1")
    assert is_group_event_session_matching("room%r1_s1", "r1", platform_name="misskey", sender_id="s1")
    assert not is_group_event_session_matching(
        "r1_s1", "r1", platform_name="misskey", sender_id="s1", session_isolated=False
    )

    assert is_group_event_session_matching("cid1", "cid1", platform_name="matrix")
    assert is_group_event_session_matching("s1_cid1", "cid1", platform_name="matrix", sender_id="s1")
    assert not is_group_event_session_matching(
        "s1_cid1", "cid1", platform_name="matrix", sender_id="s1", session_isolated=False
    )

    assert is_group_event_session_matching("g1", "g1", platform_name="telegram")
    assert not is_group_event_session_matching("s1_g1", "g1", platform_name="telegram", sender_id="s1")

    # Unknown adapters only accept unambiguous 2-segment sessions bound to the known sender.
    assert is_group_event_session_matching("s1_g1", "g1", sender_id="s1")
    assert is_group_event_session_matching("s1%g1", "g1", sender_id="s1")
    assert not is_group_event_session_matching("s1_g1_extra", "g1", sender_id="s1")
    assert not is_group_event_session_matching("s1_g1", "g1", sender_id="s2")
    assert not is_group_event_session_matching("a_b_g1", "g1", sender_id="a_b")
    assert is_group_session_matching("g1", "g1")


def test_validate_group_umo_and_event_umo() -> None:
    umo = "aiocqhttp:GroupMessage:800001"
    assert validate_group_event_umo(umo, "800001", expected_platform_id="aiocqhttp", platform_name="aiocqhttp")
    assert validate_group_umo(umo, "800001", expected_platform_id="aiocqhttp", platform_name="aiocqhttp")
    assert validate_group_event_umo(umo, "800001", platform_name="aiocqhttp", sender_id="100001")
    assert not validate_group_umo(umo, "800001", expected_platform_id="other")
    assert not validate_group_umo(umo, "800002")
    assert not validate_group_umo(umo, "")
    assert not validate_group_umo(umo, "800001", expected_group_id="800002")
    assert not validate_group_umo("aiocqhttp:FriendMessage:100001", "800001")
    assert not validate_group_umo("aiocqhttp:GroupMessage:20001_888_101", "101", platform_name="aiocqhttp")
    assert validate_group_umo("aiocqhttp:GroupMessage:20001_800001", "800001", platform_name="aiocqhttp")

    # dingtalk event may be isolated to sender_id, but proactive delivery must target the group id.
    assert validate_group_event_umo(
        "dingtalk:GroupMessage:sender1", "cid1", platform_name="dingtalk", sender_id="sender1"
    )
    assert not validate_group_umo("dingtalk:GroupMessage:sender1", "cid1", platform_name="dingtalk")
    assert not validate_group_event_umo(
        "dingtalk:GroupMessage:sender1", "cid1", platform_name="dingtalk", sender_id="sender1", session_isolated=False
    )


def test_normalize_group_push_umo_builds_canonical_targets_or_refuses() -> None:
    assert (
        normalize_group_push_umo(
            "aiocqhttp:GroupMessage:20001_800001",
            "800001",
            platform_name="aiocqhttp",
            expected_platform_id="aiocqhttp",
            sender_id="20001",
        )
        == "aiocqhttp:GroupMessage:20001_800001"
    )
    assert (
        normalize_group_push_umo(
            "dingtalk:GroupMessage:sender1",
            "cid1",
            platform_name="dingtalk",
            sender_id="sender1",
        )
        == "dingtalk:GroupMessage:cid1"
    )
    assert (
        normalize_group_push_umo(
            "matrix:GroupMessage:s1_cid1",
            "cid1",
            platform_name="matrix",
            sender_id="s1",
        )
        == "matrix:GroupMessage:cid1"
    )
    assert (
        normalize_group_push_umo(
            "misskey:GroupMessage:room%r1_s1",
            "r1",
            platform_name="misskey",
            sender_id="s1",
        )
        == "misskey:GroupMessage:room%r1"
    )
    assert (
        normalize_group_push_umo("unknown:GroupMessage:s1_g1", "g1", platform_name="unknown", sender_id="s1")
        == ""
    )
    assert normalize_group_push_umo("aiocqhttp:GroupMessage:800001", "") == ""
    assert normalize_group_push_umo("bad-umo", "800001", platform_name="aiocqhttp") == ""
    assert (
        normalize_group_push_umo(
            "telegram:GroupMessage:g1", "g1", platform_name="telegram", expected_platform_id="other"
        )
        == ""
    )
    assert (
        normalize_group_push_umo("dingtalk:GroupMessage:cid1", "cid1", platform_name="dingtalk")
        == "dingtalk:GroupMessage:cid1"
    )


def test_validate_private_umo() -> None:
    assert validate_private_umo("aiocqhttp:FriendMessage:100001")
    assert validate_private_umo("aiocqhttp:FriendMessage:100001", expected_platform_id="aiocqhttp")
    assert not validate_private_umo("aiocqhttp:FriendMessage:100001", expected_platform_id="other")
    assert not validate_private_umo("aiocqhttp:GroupMessage:100001")
    assert not validate_private_umo("aiocqhttp:FriendMessage:100001", expected_platform_id="a:b")
    assert not validate_private_umo(None)
