"""ReminderService tests: isolation, persistence, corruption safety, clock skew, and scheduling."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

from planet.config import PluginConfig
from planet.models.types import NewsItem, SourceMeta, SourceResult
from planet.services.reminder import (
    PUSHED_NEWS_RETENTION_SEC,
    REMINDER_STATE_FILE,
    SENT_KEY_RETENTION_SEC,
    ReminderService,
    parse_activity_time,
)
from planet.sources.adapters.xbgd import BJ_TZ
from planet.storage import JsonStore


def _dt_bj(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=BJ_TZ)


class RecordingSender:
    def __init__(self, fail_umos: set[str] | None = None) -> None:
        self.attempts: list[tuple[str, str, str | None]] = []
        self.delivered: list[tuple[str, str, str | None]] = []
        self.fail_umos = fail_umos or set()

    async def __call__(self, umo: str, text: str, image_url: str | None = None) -> bool:
        self.attempts.append((umo, text, image_url))
        if umo in self.fail_umos:
            raise RuntimeError("simulated send failure")
        self.delivered.append((umo, text, image_url))
        return True


class FakeCommunity:
    def __init__(self) -> None:
        self.tickets: list[dict[str, Any]] = []
        self.tickets_error: Exception | None = None
        self.activities: list[dict[str, Any]] = []
        self.activities_error: Exception | None = None
        self.news_items: list[NewsItem] = []
        self.news_error: Exception | None = None
        self.news_calls = 0
        self.news_kinds: list[str] = []
        self.ticket_calls = 0
        self.activity_calls = 0
        self.site_api = SimpleNamespace(
            get_veg_tickets=self._get_veg_tickets,
            get_activities=self._get_activities,
        )

    async def _get_veg_tickets(self) -> list[dict[str, Any]]:
        self.ticket_calls += 1
        if self.tickets_error is not None:
            raise self.tickets_error
        return list(self.tickets)

    async def _get_activities(self) -> list[dict[str, Any]]:
        self.activity_calls += 1
        if self.activities_error is not None:
            raise self.activities_error
        return list(self.activities)

    async def query_public_news(self, *, kind: str = "all", limit: int = 20) -> SourceResult[list[NewsItem]]:
        self.news_calls += 1
        self.news_kinds.append(kind)
        if self.news_error is not None:
            raise self.news_error
        return SourceResult(
            ok=True,
            data=list(self.news_items)[:limit],
            meta=SourceMeta(source_id="miyoushe", source_name="米游社星布谷地版区", is_mock=False),
        )


def _service(
    store: JsonStore,
    *,
    config: PluginConfig | None = None,
    sender: Any = None,
) -> tuple[ReminderService, FakeCommunity]:
    community = FakeCommunity()
    return ReminderService(config or PluginConfig(), store, community, sender=sender), community  # type: ignore[arg-type]


def _enable_veg(
    reminder: ReminderService,
    group_id: str,
    *,
    platform_id: str = "aiocqhttp",
    platform_name: str | None = None,
) -> str:
    pname = platform_name if platform_name is not None else platform_id
    umo = f"{platform_id}:GroupMessage:{group_id}"
    return reminder.set_group_reminder(
        group_id,
        umo,
        "veg",
        True,
        platform_id=platform_id,
        platform_name=pname,
    )


def _enable_news(
    reminder: ReminderService,
    group_id: str,
    *,
    now: datetime,
    platform_id: str = "aiocqhttp",
) -> tuple[bool, str]:
    return reminder.toggle_news_subscription(
        group_id,
        f"{platform_id}:GroupMessage:{group_id}",
        platform_id=platform_id,
        platform_name=platform_id,
        now=now,
    )


def test_default_all_groups_off_status_and_checks_do_nothing(store: JsonStore) -> None:
    reminder, community = _service(store, sender=RecordingSender())
    status = reminder.get_group_status_text("100", platform_id="aiocqhttp")
    assert status.startswith("【全局提醒设置】")
    for label in ("活动提醒", "菜价刷新提醒", "活动截止提醒", "米游社资讯订阅"):
        assert f"{label}：默认关闭（本群未开启）" in status
    assert "p提醒 开/关 活动|菜价|截止" in status
    assert "p资讯订阅" in status

    status_no_platform = reminder.get_group_status_text("100")
    assert "已开启" not in status_no_platform
    assert "未开启" in status_no_platform

    assert reminder.set_group_reminder("100", "aiocqhttp:GroupMessage:100", "unknown", True, platform_id="aiocqhttp") == (
        "未知提醒类型，仅支持：活动 / 菜价 / 截止"
    )
    assert asyncio.run(reminder.check_veg_reminder(now=_dt_bj(2026, 12, 4, 11, 0))) == 0
    assert asyncio.run(reminder.check_activity_reminder(now=_dt_bj(2026, 12, 4, 10, 0))) == 0
    assert asyncio.run(reminder.check_news_push(now=datetime(2026, 12, 4, 4, 0, tzinfo=timezone.utc))) == 0
    assert community.ticket_calls == 0
    assert community.activity_calls == 0
    assert community.news_calls == 0
    assert not store.resolve(REMINDER_STATE_FILE).exists()


def test_set_group_reminder_validation_whitelist_and_platform_isolation(store: JsonStore) -> None:
    reminder, _ = _service(store)
    assert "已开启本群「菜价刷新提醒」" in _enable_veg(reminder, "100", platform_id="aiocqhttp")
    assert "已开启本群「菜价刷新提醒」" in _enable_veg(reminder, "100", platform_id="telegram")

    bad_umo = reminder.set_group_reminder(
        "100", "bad-umo", "veg", True, platform_id="aiocqhttp", platform_name="aiocqhttp"
    )
    assert "UMO）异常" in bad_umo
    bad_pid = reminder.set_group_reminder(
        "100", "aiocqhttp:GroupMessage:100", "veg", True, platform_id="a:b", platform_name="aiocqhttp"
    )
    assert "平台实例标识异常" in bad_pid
    mismatch = reminder.set_group_reminder(
        "100", "aiocqhttp:GroupMessage:200", "veg", True, platform_id="aiocqhttp", platform_name="aiocqhttp"
    )
    assert "UMO）异常" in mismatch
    unknown_platform_target = reminder.set_group_reminder(
        "100", "unknown:GroupMessage:sender_100", "veg", True, platform_id="unknown", platform_name="unknown"
    )
    assert "UMO）异常" in unknown_platform_target

    state = store.read_json(REMINDER_STATE_FILE)
    assert set(state["groups"]) == {"aiocqhttp:100", "telegram:100"}
    aio = state["groups"]["aiocqhttp:100"]
    tg = state["groups"]["telegram:100"]
    assert aio["platform_id"] == "aiocqhttp" and aio["group_id"] == "100"
    assert aio["platform_name"] == "aiocqhttp"
    assert aio["umo"] == "aiocqhttp:GroupMessage:100"
    assert aio["veg"] is True and aio["activity"] is False and aio["deadline"] is False
    assert tg["platform_id"] == "telegram" and tg["group_id"] == "100"
    assert tg["umo"] == "telegram:GroupMessage:100"
    assert tg["veg"] is True

    aio_status = reminder.get_group_status_text("100", platform_id="aiocqhttp")
    assert "菜价刷新提醒：默认关闭（本群已开启）" in aio_status
    assert "活动提醒：默认关闭（本群未开启）" in aio_status
    tg_status = reminder.get_group_status_text("100", platform_id="telegram")
    assert "菜价刷新提醒：默认关闭（本群已开启）" in tg_status
    other_group_status = reminder.get_group_status_text("200", platform_id="aiocqhttp")
    assert "菜价刷新提醒：默认关闭（本群未开启）" in other_group_status

    # Separate group on the same platform stays independent and other flags can be toggled independently.
    assert "已开启本群「活动提醒」" in reminder.set_group_reminder(
        "200", "aiocqhttp:GroupMessage:200", "activity", True, platform_id="aiocqhttp", platform_name="aiocqhttp"
    )
    state2 = store.read_json(REMINDER_STATE_FILE)
    assert state2["groups"]["aiocqhttp:100"]["activity"] is False
    assert state2["groups"]["aiocqhttp:200"]["activity"] is True
    assert state2["groups"]["aiocqhttp:200"]["veg"] is False

    # Disabled reminder type returns an explicit confirmation.
    assert "已关闭本群「活动提醒」" in reminder.set_group_reminder(
        "200", "aiocqhttp:GroupMessage:200", "activity", False, platform_id="aiocqhttp", platform_name="aiocqhttp"
    )

    # Whitelist excludes the group: refuse saving without touching existing settings.
    limited = ReminderService(PluginConfig.from_mapping({"enabled_groups": ["999"]}), store, FakeCommunity())
    message = limited.set_group_reminder(
        "100", "aiocqhttp:GroupMessage:100", "veg", False, platform_id="aiocqhttp", platform_name="aiocqhttp"
    )
    assert "未在允许白名单中" in message
    assert store.read_json(REMINDER_STATE_FILE)["groups"]["aiocqhttp:100"]["veg"] is True


def test_toggle_news_subscription_baseline_and_validation(store: JsonStore) -> None:
    reminder, _ = _service(store)
    base = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    ok, message = _enable_news(reminder, "100", now=base)
    assert ok is True
    assert "只推开启后的新资讯" in message
    state = store.read_json(REMINDER_STATE_FILE)
    group = state["groups"]["aiocqhttp:100"]
    assert group["news"] is True
    assert group["news_since"] == base.isoformat()

    ok, message = _enable_news(reminder, "100", now=base + timedelta(hours=1))
    assert ok is False
    assert "已关闭本群星布谷地资讯定时推送" in message
    group = store.read_json(REMINDER_STATE_FILE)["groups"]["aiocqhttp:100"]
    assert group["news"] is False
    assert group["news_since"] == ""

    ok, _ = _enable_news(reminder, "100", now=base + timedelta(hours=2))
    assert ok is True
    assert store.read_json(REMINDER_STATE_FILE)["groups"]["aiocqhttp:100"]["news_since"] == (
        base + timedelta(hours=2)
    ).isoformat()

    limited = ReminderService(PluginConfig.from_mapping({"enabled_groups": ["999"]}), store, FakeCommunity())
    ok, message = _enable_news(limited, "100", now=base)
    assert ok is False and "未在允许白名单中" in message

    ok, message = reminder.toggle_news_subscription(
        "100", "bad-umo", platform_id="aiocqhttp", platform_name="aiocqhttp", now=base
    )
    assert ok is False and "UMO）异常" in message
    ok, message = reminder.toggle_news_subscription(
        "100", "aiocqhttp:GroupMessage:100", platform_id="a:b", platform_name="aiocqhttp", now=base
    )
    assert ok is False and "平台实例标识异常" in message


def test_veg_reminder_sends_to_isolated_platform_group_pairs_and_dedups(store: JsonStore) -> None:
    sender = RecordingSender()
    reminder, community = _service(store, sender=sender)
    _enable_veg(reminder, "100", platform_id="aiocqhttp")
    _enable_veg(reminder, "100", platform_id="telegram")
    _enable_veg(reminder, "200", platform_id="aiocqhttp")

    community.tickets = [
        {"cropName": "番茄", "price": 190, "starCode": "CCC33333"},
        {"cropName": "番茄", "price": 200, "starCode": "AAA11111"},
        {"cropName": "番茄", "price": 200, "starCode": "BBB22222"},
        {"cropName": "番茄", "price": 195, "starCode": "BBB22222"},
        {"cropName": "番茄", "price": 180, "starCode": "DDD44444"},
        {"cropName": "番茄", "price": 170, "starCode": "EEE55555"},
        {"cropName": "番茄", "price": 160, "starCode": "FFF66666"},
        {"cropName": "番茄", "price": 150, "starCode": "GGG77777"},
        {"cropName": "番茄", "price": 140, "starCode": "HHH88888"},
        {"cropName": "番茄", "price": 130, "starCode": "III99999"},
        {"cropName": "番茄", "price": 120, "starCode": "JJJ00000"},
        {"cropName": "番茄", "price": 110, "starCode": "KKK11111"},
        {"cropName": "番茄", "price": 105, "starCode": ""},
        {"cropName": "小麦", "price": 100, "starCode": "WHEAT001"},
        {"cropName": "卷心菜", "price": 90, "starCode": "CAB001"},
        {"cropName": "茄子", "price": 80, "starCode": "EGG001"},
        {"cropName": "辣椒", "price": 70, "starCode": "PEP001"},
        {"cropName": "南瓜", "price": 60, "starCode": "PUM001"},
        {"cropName": "玉米", "price": 50, "starCode": "CORN001"},
    ]
    now = _dt_bj(2026, 12, 4, 11, 0)
    sent = asyncio.run(reminder.check_veg_reminder(now=now))
    assert sent == 3
    assert {umo for umo, _, _ in sender.delivered} == {
        "aiocqhttp:GroupMessage:100",
        "telegram:GroupMessage:100",
        "aiocqhttp:GroupMessage:200",
    }
    first_text = sender.delivered[0][1]
    assert "【菜价即将刷新】" in first_text
    # Per crop: dedupe codes, sort by price descending, then take at most the top 10 codes.
    expected_tomato = (
        "番茄 最高 200（星空码 AAA11111、BBB22222、CCC33333、DDD44444、EEE55555、"
        "FFF66666、GGG77777、HHH88888、III99999、JJJ00000）"
    )
    assert expected_tomato in first_text
    assert "KKK11111" not in first_text
    assert expected_tomato in sender.delivered[1][1]
    assert expected_tomato in sender.delivered[2][1]
    assert "小麦 最高 100（星空码 WHEAT001）" in first_text
    assert "玉米" not in first_text
    assert all(image_url is None for _, _, image_url in sender.delivered)

    state = store.read_json(REMINDER_STATE_FILE)
    assert set(state["sent_keys"]) == {
        "veg:aiocqhttp:100:2026-12-04:11",
        "veg:telegram:100:2026-12-04:11",
        "veg:aiocqhttp:200:2026-12-04:11",
    }

    # Same slot again: dedup persisted, no duplicate messages.
    assert asyncio.run(reminder.check_veg_reminder(now=_dt_bj(2026, 12, 4, 11, 1))) == 0
    assert len(sender.attempts) == 3
    # Outside the reminder hour / minute window nothing is sent.
    assert asyncio.run(reminder.check_veg_reminder(now=_dt_bj(2026, 12, 4, 12, 0))) == 0
    assert asyncio.run(reminder.check_veg_reminder(now=_dt_bj(2026, 12, 4, 19, 11))) == 0
    assert asyncio.run(reminder.check_veg_reminder(now=_dt_bj(2026, 12, 4, 10, 0))) == 0
    assert len(sender.attempts) == 3

    # The evening slot has its own dedup key.
    sent_evening = asyncio.run(reminder.check_veg_reminder(now=_dt_bj(2026, 12, 4, 19, 3)))
    assert sent_evening == 3
    state = store.read_json(REMINDER_STATE_FILE)
    assert "veg:aiocqhttp:100:2026-12-04:19" in state["sent_keys"]

    # Whitelist changes take effect at push time.
    restricted = ReminderService(
        PluginConfig.from_mapping({"enabled_groups": ["100"]}), store, community, sender=RecordingSender()
    )
    assert asyncio.run(restricted.check_veg_reminder(now=_dt_bj(2026, 12, 5, 11, 0))) == 2


def test_veg_reminder_handles_ticket_failure_empty_and_sender_failures(store: JsonStore) -> None:
    sender = RecordingSender(fail_umos={"aiocqhttp:GroupMessage:100"})
    reminder, community = _service(store, sender=sender)
    _enable_veg(reminder, "100", platform_id="aiocqhttp")
    _enable_veg(reminder, "200", platform_id="aiocqhttp")

    # Ticket fetch failure still sends the "no data" notice and isolates sender failures.
    community.tickets_error = RuntimeError("tickets down")
    now = _dt_bj(2026, 12, 4, 11, 0)
    sent = asyncio.run(reminder.check_veg_reminder(now=now))
    assert sent == 1
    assert len(sender.attempts) == 2
    assert (sender.delivered[0][0]) == "aiocqhttp:GroupMessage:200"
    assert "今日暂无菜价数据" in sender.delivered[0][1]
    state = store.read_json(REMINDER_STATE_FILE)
    assert "veg:aiocqhttp:200:2026-12-04:11" in state["sent_keys"]
    assert "veg:aiocqhttp:100:2026-12-04:11" not in state["sent_keys"]

    # Failed group is retried in the same slot while successful group stays deduped.
    community.tickets_error = None
    community.tickets = [{"cropName": "番茄", "price": 100, "starCode": "AAA11111"}]
    sender.fail_umos.clear()
    sent_retry = asyncio.run(reminder.check_veg_reminder(now=now))
    assert sent_retry == 1
    assert sender.delivered[-1][0] == "aiocqhttp:GroupMessage:100"
    assert "番茄 最高 100" in sender.delivered[-1][1]

    # Missing sender is a clean no-op.
    no_sender = ReminderService(PluginConfig(), store, community, sender=None)
    assert asyncio.run(no_sender.check_veg_reminder(now=_dt_bj(2026, 12, 5, 11, 0))) == 0

    # Disabled feature flag skips everything.
    disabled = ReminderService(
        PluginConfig.from_mapping({"veg_reminder_enabled": False}), store, community, sender=RecordingSender()
    )
    assert asyncio.run(disabled.check_veg_reminder(now=_dt_bj(2026, 12, 5, 11, 0))) == 0


def test_corrupt_state_file_is_never_overwritten(store: JsonStore) -> None:
    reminder, community = _service(store, sender=RecordingSender())
    state_path = store.resolve(REMINDER_STATE_FILE)
    state_path.write_text("{not valid json", encoding="utf-8")

    status = reminder.get_group_status_text("100", platform_id="aiocqhttp")
    assert status == "读取本群提醒设置失败，请稍后重试。"

    save_result = reminder.set_group_reminder(
        "100", "aiocqhttp:GroupMessage:100", "veg", True, platform_id="aiocqhttp", platform_name="aiocqhttp"
    )
    assert "未覆盖原有配置" in save_result
    assert state_path.read_text(encoding="utf-8") == "{not valid json"

    ok, msg = reminder.toggle_news_subscription(
        "100",
        "aiocqhttp:GroupMessage:100",
        platform_id="aiocqhttp",
        platform_name="aiocqhttp",
        now=datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc),
    )
    assert ok is False and "未覆盖原有配置" in msg
    assert state_path.read_text(encoding="utf-8") == "{not valid json"
    assert asyncio.run(reminder.check_veg_reminder(now=_dt_bj(2026, 12, 4, 11, 0))) == 0
    assert asyncio.run(reminder.check_activity_reminder(now=_dt_bj(2026, 12, 4, 10, 0))) == 0
    assert asyncio.run(reminder.check_news_push(now=datetime(2026, 12, 4, 4, 0, tzinfo=timezone.utc))) == 0
    assert state_path.read_text(encoding="utf-8") == "{not valid json"

    # Structurally invalid sent_keys must also fail closed rather than clobber existing data.
    state_path.write_text(
        json.dumps({"groups": {"aiocqhttp:100": {"veg": True}}, "sent_keys": "invalid"}),
        encoding="utf-8",
    )
    before = state_path.read_text(encoding="utf-8")
    assert "未覆盖原有配置" in reminder.set_group_reminder(
        "100", "aiocqhttp:GroupMessage:100", "veg", True, platform_id="aiocqhttp", platform_name="aiocqhttp"
    )
    assert state_path.read_text(encoding="utf-8") == before


def test_dedup_retention_uses_time_windows_not_fixed_count(store: JsonStore) -> None:
    reminder, _ = _service(store)
    now = _dt_bj(2026, 12, 4, 11, 0)
    now_ts = now.timestamp()
    sent_keys = {f"veg:aiocqhttp:{i}:2026-12-04:11": now_ts - 60 for i in range(1500)}
    sent_keys["old-veg"] = now_ts - SENT_KEY_RETENTION_SEC - 1
    sent_keys["edge-veg"] = now_ts - SENT_KEY_RETENTION_SEC + 1
    pushed_news = {f"aiocqhttp:100:news-{i}": now_ts - 60 for i in range(1200)}
    pushed_news["old-news"] = now_ts - PUSHED_NEWS_RETENTION_SEC - 1
    pushed_news["edge-news"] = now_ts - PUSHED_NEWS_RETENTION_SEC + 1
    state = {"groups": {}, "sent_keys": sent_keys, "pushed_news_ids": pushed_news}
    assert reminder._save_state(state, now=now) is True
    saved = store.read_json(REMINDER_STATE_FILE)
    assert len(saved["sent_keys"]) == 1501
    assert "old-veg" not in saved["sent_keys"]
    assert "edge-veg" in saved["sent_keys"]
    assert len(saved["pushed_news_ids"]) == 1201
    assert "old-news" not in saved["pushed_news_ids"]
    assert "edge-news" in saved["pushed_news_ids"]


def test_news_push_baseline_clock_skew_dedup_and_self_healing(store: JsonStore) -> None:
    sender = RecordingSender()
    reminder, community = _service(store, sender=sender)
    base = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    ok, _ = _enable_news(reminder, "100", now=base)
    assert ok is True

    def news_item(
        news_id: str,
        published: datetime,
        *,
        title: str = "星布谷地公告",
        is_mock: bool = False,
    ) -> NewsItem:
        return NewsItem(
            id=news_id,
            title=title,
            summary="摘要",
            url="https://www.miyoushe.com/planet/article/1",
            kind="official",
            origin="米游社官方版区",
            published_at=published.isoformat(),
            is_mock=is_mock,
        )

    community.news_items = [
        news_item("old", base - timedelta(hours=1)),
        news_item("mock", base + timedelta(minutes=1), is_mock=True),
        news_item("fresh", base + timedelta(minutes=5), title="新公告"),
        news_item("future-far", base + timedelta(hours=2)),
    ]
    now = base + timedelta(minutes=10)
    sent = asyncio.run(reminder.check_news_push(now=now))
    assert sent == 1
    assert community.news_kinds == ["official"]
    assert len(sender.delivered) == 1
    umo, text, image_url = sender.delivered[0]
    assert umo == "aiocqhttp:GroupMessage:100"
    assert "【星布谷地资讯推送 · 米游社官方版区】" in text
    assert "新公告" in text
    assert "https://www.miyoushe.com/planet/article/1" in text
    assert image_url is None
    state = store.read_json(REMINDER_STATE_FILE)
    assert "aiocqhttp:100:fresh" in state["pushed_news_ids"]
    assert "aiocqhttp:100:old" not in state["pushed_news_ids"]
    assert "aiocqhttp:100:mock" not in state["pushed_news_ids"]
    assert "aiocqhttp:100:future-far" not in state["pushed_news_ids"]
    assert state["groups"]["aiocqhttp:100"]["news_since"] == (base + timedelta(minutes=5)).isoformat()

    # Dedup persists across checks.
    assert asyncio.run(reminder.check_news_push(now=now)) == 0
    assert len(sender.delivered) == 1

    # A future baseline (> now + 5m) is healed to `now` without pushing old items.
    future_baseline = (now + timedelta(hours=2)).isoformat()
    state = store.read_json(REMINDER_STATE_FILE)
    state["groups"]["aiocqhttp:100"]["news_since"] = future_baseline
    store.write_json(REMINDER_STATE_FILE, state)
    community.news_items = [news_item("newer", now + timedelta(minutes=5))]
    healed = asyncio.run(reminder.check_news_push(now=now))
    assert healed == 0
    assert store.read_json(REMINDER_STATE_FILE)["groups"]["aiocqhttp:100"]["news_since"] == now.isoformat()

    # Smaller-than-5m clock skew is accepted; next baseline is clamped to `now`.
    skewed_published = now + timedelta(minutes=2)
    community.news_items = [news_item("skewed", skewed_published)]
    skewed_now = now
    sent_skew = asyncio.run(reminder.check_news_push(now=skewed_now))
    assert sent_skew == 1
    state = store.read_json(REMINDER_STATE_FILE)
    assert state["groups"]["aiocqhttp:100"]["news_since"] == skewed_now.isoformat()
    assert "aiocqhttp:100:skewed" in state["pushed_news_ids"]

    # Invalid/corrupt baseline self-heals too.
    state["groups"]["aiocqhttp:100"]["news_since"] = "not-a-date"
    store.write_json(REMINDER_STATE_FILE, state)
    community.news_items = [
        news_item("after-heal", skewed_now + timedelta(minutes=1), title="愈后公告")
    ]
    assert asyncio.run(reminder.check_news_push(now=skewed_now)) == 0
    assert store.read_json(REMINDER_STATE_FILE)["groups"]["aiocqhttp:100"]["news_since"] == skewed_now.isoformat()
    later = skewed_now + timedelta(minutes=10)
    assert asyncio.run(reminder.check_news_push(now=later)) == 1
    assert "愈后公告" in sender.delivered[-1][1]

    # Upstream errors and mock/undated news never crash or push.
    community.news_error = RuntimeError("bbs down")
    assert asyncio.run(reminder.check_news_push(now=later + timedelta(minutes=1))) == 0
    community.news_error = None
    community.news_items = [
        news_item("mock2", later + timedelta(minutes=2), is_mock=True),
        NewsItem(id="undated", title="t", summary="s", url="u", published_at=""),
    ]
    assert asyncio.run(reminder.check_news_push(now=later + timedelta(minutes=5))) == 0

    disabled = ReminderService(
        PluginConfig.from_mapping({"news_push_enabled": False}), store, community, sender=RecordingSender()
    )
    assert asyncio.run(disabled.check_news_push(now=later + timedelta(minutes=10))) == 0


def test_parse_activity_time_and_activity_deadline_reminders(store: JsonStore) -> None:
    assert parse_activity_time("") is None
    assert parse_activity_time("invalid") is None
    parsed = parse_activity_time("2026-12-04 11:00")
    assert parsed == datetime(2026, 12, 4, 11, 0, tzinfo=BJ_TZ)
    assert parse_activity_time("2026/12/04 11:00") == parsed
    cn = parse_activity_time("12月4日 11:00", now=_dt_bj(2026, 12, 4, 10, 0))
    assert cn == datetime(2026, 12, 4, 11, 0, tzinfo=BJ_TZ)
    rolled = parse_activity_time("1月2日 11:00", now=_dt_bj(2026, 12, 20, 10, 0))
    assert rolled == datetime(2027, 1, 2, 11, 0, tzinfo=BJ_TZ)
    assert parse_activity_time("2026-02-30 11:00") is None
    assert parse_activity_time("2月30日 11:00") is None

    sender = RecordingSender()
    reminder, community = _service(store, sender=sender)
    for flag in ("activity", "deadline"):
        assert "已开启" in reminder.set_group_reminder(
            "100",
            "aiocqhttp:GroupMessage:100",
            flag,
            True,
            platform_id="aiocqhttp",
            platform_name="aiocqhttp",
        )

    now = _dt_bj(2026, 12, 4, 10, 0)
    community.activities = [
        {
            "id": "a1",
            "title": "公测前瞻活动",
            "organizer": "星光小站",
            "startTime": "2026-12-04 11:00",
            "endTime": "2026-12-10 23:59",
            "reward": "碎钱*300",
            "link": "https://example.com/event",
            "imageUrl": "https://example.com/poster.png",
        },
        {
            "id": "a2",
            "title": "今日开启活动",
            "startTime": "2026-12-04 10:00",
            "endTime": "2026-12-05 10:00",
            "reward": "树胶*5",
        },
        {
            "id": "a3",
            "title": "中文时间活动",
            "startTime": "12月4日 10:05",
            "endTime": "2026-12-20 10:00",
        },
        {"id": "a4", "title": "远期活动", "startTime": "2026-12-20 10:00", "endTime": "2026-12-30 10:00"},
        {"title": "缺少 id 且无标题跳过"},
    ]
    sent = asyncio.run(reminder.check_activity_reminder(now=now))
    assert sent == 4
    by_umo = [entry for entry in sender.delivered]
    assert all(umo == "aiocqhttp:GroupMessage:100" for umo, _, _ in by_umo)
    texts = [text for _, text, _ in by_umo]
    assert any("【活动提醒 · 1 小时后开始】" in text and "公测前瞻活动" in text for text in texts)
    assert any("【活动提醒 · 已开始】" in text and "今日开启活动" in text for text in texts)
    assert any("【活动截止提醒 · 明天结束】" in text and "今日开启活动" in text for text in texts)
    assert any("【活动提醒 · 已开始】" in text and "中文时间活动" in text for text in texts)
    assert all("免责声明" in text for text in texts)
    assert any(
        "公测前瞻活动" in text and "主办方：星光小站" in text and "奖励：碎钱*300" in text for text in texts
    )
    assert by_umo[0][2] == "https://example.com/poster.png"

    state = store.read_json(REMINDER_STATE_FILE)
    assert {
        "act:aiocqhttp:100:a1:soon",
        "act:aiocqhttp:100:a2:start",
        "act:aiocqhttp:100:a2:deadline",
        "act:aiocqhttp:100:a3:start",
    } <= set(state["sent_keys"])
    assert asyncio.run(reminder.check_activity_reminder(now=now)) == 0
    assert len(sender.delivered) == 4

    # Fetch errors and disabled flags are safe no-ops.
    community.activities_error = RuntimeError("activity down")
    assert asyncio.run(reminder.check_activity_reminder(now=now + timedelta(days=1))) == 0
    disabled = ReminderService(
        PluginConfig.from_mapping({"activity_reminder_enabled": False}), store, community, sender=RecordingSender()
    )
    assert asyncio.run(disabled.check_activity_reminder(now=now)) == 0


def test_legacy_or_mismatched_group_entries_are_skipped_safely(store: JsonStore) -> None:
    sender = RecordingSender()
    reminder, community = _service(store, sender=sender)
    community.tickets = [{"cropName": "番茄", "price": 100, "starCode": "AAA11111"}]
    slot = _dt_bj(2026, 12, 4, 11, 0)
    store.write_json(
        REMINDER_STATE_FILE,
        {
            "groups": {
                "100": {"umo": "aiocqhttp:GroupMessage:100", "veg": True},
                "aiocqhttp:101": {"umo": "aiocqhttp:GroupMessage:101", "group_id": "101", "veg": True},
                "aiocqhttp:102": {
                    "platform_id": "telegram",
                    "group_id": "102",
                    "umo": "telegram:GroupMessage:102",
                    "veg": True,
                },
                "aiocqhttp:103": {
                    "platform_id": "aiocqhttp",
                    "group_id": "103",
                    "umo": "aiocqhttp:GroupMessage:20001_103_extra",
                    "veg": True,
                },
                "aiocqhttp:104": {
                    "platform_id": "aiocqhttp",
                    "group_id": "104",
                    "umo": "aiocqhttp:GroupMessage:999",
                    "veg": True,
                },
            },
            "sent_keys": {},
            "pushed_news_ids": {},
        },
    )
    assert asyncio.run(reminder.check_veg_reminder(now=slot)) == 0
    assert sender.attempts == []

    # Valid composite entry alongside legacy ones still receives its own notification.
    state = store.read_json(REMINDER_STATE_FILE)
    state["groups"]["aiocqhttp:105"] = {
        "platform_id": "aiocqhttp",
        "platform_name": "aiocqhttp",
        "group_id": "105",
        "umo": "aiocqhttp:GroupMessage:105",
        "veg": True,
        "activity": False,
        "deadline": False,
        "news": False,
        "news_since": "",
    }
    store.write_json(REMINDER_STATE_FILE, state)
    assert asyncio.run(reminder.check_veg_reminder(now=slot)) == 1
    assert sender.delivered[0][0] == "aiocqhttp:GroupMessage:105"
    assert "sent_keys" in store.read_json(REMINDER_STATE_FILE)


def test_scheduler_start_and_stop_lifecycle(store: JsonStore) -> None:
    async def scenario() -> None:
        disabled = ReminderService(PluginConfig.from_mapping({"reminder_enabled": False}), store, FakeCommunity())
        disabled.start()
        assert disabled.active_task_count == 0

        reminder = ReminderService(PluginConfig(), store, FakeCommunity())
        reminder.start()
        assert reminder.active_task_count == 3
        reminder.start()  # idempotent while already running
        assert reminder.active_task_count == 3
        await asyncio.sleep(0)
        await reminder.stop()
        assert reminder.active_task_count == 0
        await reminder.stop()
        assert reminder.active_task_count == 0

    asyncio.run(scenario())
