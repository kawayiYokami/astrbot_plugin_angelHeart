"""引用重建：可见编号、裁剪/压缩后补回完整原文、多引用去重与出站查号。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from astrbot.core.message.components import Plain, Reply
from astrbot_plugin_angel_heart.core.conversation_ledger import ConversationLedger
from astrbot_plugin_angel_heart.core.message_processor import MessageProcessor
from astrbot_plugin_angel_heart.core.utils.context_utils import format_final_prompt
from astrbot_plugin_angel_heart.core.utils.reply_metadata import (
    build_reinjected_message,
    format_quote_prefix,
    merge_quote_text,
    prepare_quote_context,
)
from astrbot_plugin_angel_heart.roles.front_desk import FrontDesk

GROUP = "aiocqhttp:GroupMessage:10001"
PRIVATE = "aiocqhttp:FriendMessage:10001"


def _user(
    source,
    text,
    *,
    ts,
    quote_no=None,
    sender_id="30001",
    sender_name="洋荷",
    sender_role="群友",
    chat_id=GROUP,
):
    message = {
        "role": "user",
        "source_message_id": source,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "sender_role": sender_role,
        "timestamp": ts,
        "chat_id": chat_id,
        "content": text,
    }
    if quote_no is not None:
        message["quote_no"] = quote_no
    return message


def _quote_snapshot(
    quote_no,
    text,
    *,
    sender_id="30001",
    sender_name="洋荷",
    sender_role="群友",
    timestamp=10.0,
):
    snapshot = {
        "sender_id": sender_id,
        "sender_name": sender_name,
        "sender_role": sender_role,
        "timestamp": timestamp,
        "text": text,
    }
    if quote_no is not None:
        snapshot["quote_no"] = quote_no
    return snapshot


def _quoting(source, targets, text, *, ts, quote_no=None, chat_id=GROUP):
    message = _user(
        source,
        text,
        ts=ts,
        quote_no=quote_no,
        sender_id="40001",
        sender_name="红豆",
        chat_id=chat_id,
    )
    message["reply_to_message_ids"] = list(targets)
    message["reply_quotes"] = {
        target: _quote_snapshot(4, "周四下午三点在东楼开会。", timestamp=10.0)
        for target in targets
    }
    return message


def _rendered(message):
    return MessageProcessor("机器人").process_message(message)["content"][0]["text"]


def _visible_text(message):
    return _rendered(message)


@pytest.fixture
def ledger(tmp_path):
    config = SimpleNamespace(
        max_conversation_tokens=0,
        context_compression_threshold=0.8,
        context_content_retain_tokens=100,
        context_forgetting_timeout=0,
    )
    value = ConversationLedger(config, tmp_path)
    yield value
    value.close()


def test_visible_target_renders_number_once_without_platform_ids():
    target = _user("100", "周四下午三点在东楼开会。", ts=10.0, quote_no=4)
    first = _quoting("200", ["100"], "改到周五行吗？", ts=20.0, quote_no=5)
    second = _quoting("201", ["100"], "地点不变吗？", ts=21.0, quote_no=6)

    prepared = prepare_quote_context([target, first, second])
    texts = [_visible_text(message) for message in prepared]

    assert len(prepared) == 3
    assert sum(text.count("周四下午三点在东楼开会。") for text in texts) == 1
    assert "[引用 #4]" in texts[1]
    assert "[引用 #4]" in texts[2]
    assert all("本消息 ID" not in text for text in texts)
    assert all("引用的目标消息 ID" not in text for text in texts)
    assert all("100" not in text for text in texts[1:])
    # 当前轮 prompt 与历史共用同一套渲染
    assert "[引用 #4]" in format_final_prompt([prepared[1]], None, "机器人")


def test_cut_target_is_reinjected_once_before_first_quote_with_original_fields():
    long_text = "周四下午三点在东楼开会。\n[地点] 东楼三层\n末行校验词"
    first = _quoting("200", ["100"], "改到周五行吗？", ts=20.0, quote_no=5)
    first["reply_quotes"]["100"] = _quote_snapshot(4, long_text, timestamp=10.0)
    second = _quoting("201", ["100"], "地点不变吗？", ts=21.0, quote_no=6)
    second["reply_quotes"]["100"] = _quote_snapshot(4, long_text, timestamp=10.0)

    prepared = prepare_quote_context([first, second])

    assert [m["source_message_id"] for m in prepared] == ["100", "200", "201"]
    injected = prepared[0]
    assert injected["_quote_reinjected"] is True
    assert injected["quote_no"] == 4
    assert injected["sender_name"] == "洋荷"
    assert injected["timestamp"] == 10.0
    assert "末行校验词" in injected["content"]
    assert "\n[地点]" in injected["content"]
    texts = [_visible_text(message) for message in prepared]
    assert sum(text.count("末行校验词") for text in texts) == 1
    assert prepared[1]["_quote_display"] == [{"kind": "number", "quote_no": 4}]
    assert prepared[2]["_quote_display"] == [{"kind": "number", "quote_no": 4}]

    # 重复重建同一窗口不会累积副本
    again = prepare_quote_context([first, second])
    assert [m["source_message_id"] for m in again] == ["100", "200", "201"]
    # 只剩第二次引用时，仍在它前面补一次；两条引用都没了就不再补
    only_second = prepare_quote_context([second])
    assert [m["source_message_id"] for m in only_second] == ["100", "201"]
    assert (
        prepare_quote_context([_user("300", "收到。", ts=30.0, quote_no=7)])[0][
            "source_message_id"
        ]
        == "300"
    )


def test_unnumbered_target_is_inlined_once_without_fabricated_number():
    first = _quoting("200", ["unknown-1"], "什么意思？", ts=20.0)
    first["reply_quotes"]["unknown-1"] = _quote_snapshot(
        None, "多行原文\n第二行 [保留方括号]", sender_name="机器人", sender_role=""
    )
    second = _quoting("201", ["unknown-1"], "我也没看懂", ts=21.0)
    second["reply_quotes"]["unknown-1"] = first["reply_quotes"]["unknown-1"]

    prepared = prepare_quote_context([first, second])
    assert len(prepared) == 2
    texts = [_visible_text(message) for message in prepared]
    assert "[引用 机器人] 多行原文\n第二行 [保留方括号]" in texts[0]
    assert "引用 #" not in texts[0]
    assert texts[1].count("多行原文") == 0
    assert "[引用 机器人]" in texts[1]
    assert prepared[1]["_quote_display"] == [{"kind": "label", "sender_name": "机器人"}]


def test_multi_target_only_reinjects_missing_one():
    visible = _user("100", "周四下午三点在东楼开会。", ts=10.0, quote_no=4)
    quoting = _quoting("200", ["100", "101"], "两个都看", ts=20.0)
    quoting["reply_quotes"]["100"] = _quote_snapshot(4, "周四下午三点在东楼开会。")
    quoting["reply_quotes"]["101"] = _quote_snapshot(9, "另一条被裁掉的原话")

    prepared = prepare_quote_context([visible, quoting])
    assert [m["source_message_id"] for m in prepared] == ["100", "101", "200"]
    assert prepared[1]["quote_no"] == 9
    assert prepared[1]["content"] == "另一条被裁掉的原话"
    assert prepared[2]["_quote_display"] == [
        {"kind": "number", "quote_no": 4},
        {"kind": "number", "quote_no": 9},
    ]


@pytest.mark.asyncio
async def test_cache_prefers_ledger_snapshot_and_keeps_full_multiline_text(tmp_path):
    ledger = ConversationLedger(
        SimpleNamespace(
            max_conversation_tokens=0,
            context_compression_threshold=0.8,
            context_content_retain_tokens=100,
            context_forgetting_timeout=0,
        ),
        tmp_path,
    )
    try:
        ledger.add_message(
            GROUP,
            _user(
                "100",
                "周四下午三点在东楼开会。\n[地点] 东楼三层\n末行校验词",
                ts=10.0,
                sender_name="洋荷",
            ),
        )
        front = FrontDesk.__new__(FrontDesk)
        front.context = SimpleNamespace(conversation_ledger=ledger)
        front.config_manager = MagicMock()
        front.config_manager.for_chat.return_value = SimpleNamespace(
            alias="机器人", focus_instructions=""
        )
        front._get_event_message_id = lambda event: "200"
        front._extract_event_sender_role = lambda event: "群友"
        front._record_chat_source = MagicMock()
        front._build_cached_image_item = AsyncMock()
        front._build_cached_file_text_item = AsyncMock()

        class Event:
            def __init__(self, parts):
                self.parts = parts
                self.extra = {}

            def get_extra(self, key, default=None):
                return self.extra.get(key, default)

            def set_extra(self, key, value):
                self.extra[key] = value

            def get_message_outline(self):
                return "[引用] 改到周五行吗？"

            def get_messages(self):
                return self.parts

            def get_sender_id(self):
                return "40001"

            def get_sender_name(self):
                return "红豆"

            def get_self_id(self):
                return "bot1"

        reply = Reply()
        reply.id = "100"
        reply.sender_id = "30001"
        reply.sender_nickname = "旧昵称"
        reply.message_str = "截断的旧正文"
        event = Event([reply, Plain("改到周五行吗？")])

        await front.cache_message(GROUP, event)
        saved = ledger.get_all_messages(GROUP)[-1]

        assert saved["reply_to_message_ids"] == ["100"]
        snapshot = saved["reply_quotes"]["100"]
        assert snapshot["quote_no"] == 1
        assert snapshot["sender_name"] == "洋荷"
        assert (
            snapshot["text"] == "周四下午三点在东楼开会。\n[地点] 东楼三层\n末行校验词"
        )
        assert "reply_quote_excerpts" not in saved
    finally:
        ledger.close()


@pytest.mark.asyncio
async def test_private_summary_compression_still_reinjects_cut_target(tmp_path):
    ledger = ConversationLedger(
        SimpleNamespace(
            max_conversation_tokens=0,
            context_compression_threshold=0.8,
            context_content_retain_tokens=60,
            context_forgetting_timeout=0,
        ),
        tmp_path,
    )
    try:
        target_text = "周四下午三点在东楼开会。\n" + "长" * 180 + "\n末行校验词"
        ledger.add_message(PRIVATE, _user("100", target_text, ts=10.0, chat_id=PRIVATE))
        for i in range(1, 7):
            ledger.add_message(
                PRIVATE,
                _user(f"10{i}", f"收到{i}", ts=10.0 + i, chat_id=PRIVATE),
            )
        quoting = _quoting("200", ["100"], "改到周五行吗？", ts=20.0, chat_id=PRIVATE)
        quoting["reply_quotes"]["100"] = _quote_snapshot(1, target_text, timestamp=10.0)
        ledger.add_message(PRIVATE, quoting)
        ledger._should_compress = lambda _chat: True

        async def summarize(_prompt):
            return "讨论过开会安排"

        compressed = await ledger.maybe_llm_compress_private(PRIVATE, summarize)
        assert compressed
        remaining = ledger.get_all_messages(PRIVATE)
        assert all(message.get("source_message_id") != "100" for message in remaining)
        assert any(message.get("source_message_id") == "200" for message in remaining)

        prepared = prepare_quote_context(remaining)
        injection_index = next(
            idx
            for idx, message in enumerate(prepared)
            if message.get("_quote_reinjected")
        )
        quote_index = next(
            idx
            for idx, message in enumerate(prepared)
            if message.get("source_message_id") == "200"
        )
        assert injection_index < quote_index
        assert prepared[injection_index]["quote_no"] == 1
        assert "末行校验词" in prepared[injection_index]["content"]
        texts = [_visible_text(message) for message in prepared]
        assert sum(text.count("末行校验词") for text in texts) == 1
        assert "[引用 #1]" in texts[quote_index]
    finally:
        ledger.close()


def test_rewrite_injects_cut_target_into_contexts_and_uses_quote_prefix_in_prompt():
    import asyncio

    from astrbot_plugin_angel_heart.core.work_ledger import WorkLedger

    config = MagicMock()
    config.for_chat.return_value = config
    config.alias = "fairy"
    config.image_caption_provider_id = ""
    config.focus_instructions = ""
    config.normal_reply_max_chars = 20
    config.focus_reply_max_chars = 200
    angel = MagicMock()
    angel.work_ledger = WorkLedger()
    angel.astr_context = MagicMock()
    fd = FrontDesk(config, angel)
    fd._provider_supports_images = MagicMock(return_value=False)
    fd.filter_images_for_provider = MagicMock(
        side_effect=lambda _chat_id, contexts, **_kwargs: contexts
    )

    class Event:
        unified_msg_origin = GROUP
        message_str = ""
        message_obj = SimpleNamespace(message_id="200")

        def __init__(self):
            self._extras = {}

        def get_extra(self, key, default=None):
            return self._extras.get(key, default)

        def set_extra(self, key, value):
            self._extras[key] = value

    long_text = "周四下午三点在东楼开会。\n[地点] 东楼三层\n末行校验词"
    quoting = _quoting("200", ["100"], "改到周五行吗？", ts=21.0, quote_no=5)
    quoting["reply_quotes"]["100"] = _quote_snapshot(4, long_text, timestamp=10.0)
    event = Event()
    event.set_extra(
        "angelheart_decision_context",
        {"recent_dialogue": [quoting], "historical_context": [], "boundary_ts": 21.0},
    )
    req = SimpleNamespace(
        contexts=[],
        prompt="",
        image_urls=[],
        extra_user_content_parts=[],
        system_prompt="BASE SYSTEM",
    )

    asyncio.run(fd.rewrite_prompt_for_llm(GROUP, event, req))

    context_text = "\n".join(
        "".join(
            item.get("text", "")
            for item in (message.get("content") or [])
            if isinstance(item, dict)
        )
        for message in req.contexts
    )
    assert context_text.count("末行校验词") == 1
    assert "[#4 " in context_text
    assert "[引用 #4]" in req.prompt
    assert "末行校验词" not in req.prompt
    assert "本消息 ID" not in req.prompt
    assert "引用的目标消息 ID" not in req.prompt


def test_outbound_number_resolves_window_then_snapshot_and_expires_with_last_quote(
    ledger,
):
    target = _user(
        "100", "周四下午三点在东楼开会。", ts=10.0, quote_no=1, chat_id=GROUP
    )
    quoting = _quoting("200", ["100"], "改到周五行吗？", ts=20.0, quote_no=2)
    quoting["reply_quotes"]["100"] = _quote_snapshot(1, "周四下午三点在东楼开会。")
    ledger.add_messages(GROUP, [target, quoting])

    assert ledger.get_message_id_by_quote_no(GROUP, 1) == "100"
    assert ledger.get_message_id_by_quote_no(GROUP, 2) == "200"
    assert ledger.get_message_id_by_quote_no(GROUP, 9) == ""

    # 原消息滑出窗口后，仍能从保留的引用快照解析回原目标
    assert ledger.organize_on_group_enter(GROUP, keep_from_timestamp=20.0)
    remaining = ledger.get_all_messages(GROUP)
    assert [m["source_message_id"] for m in remaining] == ["200"]
    assert ledger.get_message_id_by_quote_no(GROUP, 1) == "100"

    # 最后一条引用也消失后不可用，不误指别的消息
    ledger.set_messages(
        GROUP, [_user("300", "其他话", ts=30.0, quote_no=3, chat_id=GROUP)]
    )
    assert ledger.get_message_id_by_quote_no(GROUP, 1) == ""
    assert ledger.get_message_id_by_quote_no(GROUP, 3) == "300"


def test_native_detail_survives_number_only_display_and_reinjection(ledger):
    target = _user("100", "原文", ts=10.0, quote_no=1)
    quoting = _quoting("200", ["100"], "追问", ts=20.0, quote_no=2)
    quoting["reply_quotes"]["100"] = _quote_snapshot(1, "原文", timestamp=10.0)
    prepared = prepare_quote_context([target, quoting])
    merge_quote_text(prepared[-1], "100", "独有描述")
    visible = prepare_quote_context([target, quoting])
    assert format_quote_prefix(visible[-1]).strip() == "[引用 #1] 独有描述"
    costs = {}
    delta = sum(ledger._quote_token_delta(m, costs) for m in (quoting, target))
    assert delta == ledger._count_tokens_in_text("独有描述")
    restored, question = prepare_quote_context([quoting])
    assert restored["content"] == "原文\n独有描述"
    assert format_quote_prefix(question) == "[引用 #1]"


def test_quote_budget_counts_reinjection_once_when_target_leaves_window(ledger):
    target = _user("100", "周四下午三点在东楼开会。", ts=10.0, quote_no=1)
    quoting = _quoting("200", ["100"], "改到周五行吗？", ts=20.0, quote_no=2)
    ledger.add_messages(GROUP, [target, quoting])
    snapshot = quoting["reply_quotes"]["100"]
    snapshot_cost = ledger._count_message_tokens(
        build_reinjected_message(snapshot, "100", quoting)
    )
    target_cost = ledger._count_message_tokens(target)
    quoting_cost = ledger._count_message_tokens(quoting)

    # 目标仍在窗口：按原消息计一次，补回副本不重复计
    costs = {}
    assert ledger._quote_token_delta(quoting, costs) == snapshot_cost
    assert ledger._quote_token_delta(target, costs) == -snapshot_cost
    assert costs["100"] == 0
    assert ledger._estimate_tokens(GROUP) == target_cost + quoting_cost

    # 目标被裁出窗口：补回的合成消息计入预算
    ledger.set_messages(GROUP, [quoting])
    assert ledger._estimate_tokens(GROUP) == quoting_cost + snapshot_cost
