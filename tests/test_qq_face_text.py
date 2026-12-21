"""QQ 原生表情按 id 翻成中文名，写进入口 message_str 与入账展示正文。

Face 组件只有 id 没有文字，适配器也不往 message_str 里写字；主脑和秘书
只看到 [表情:14] 甚至空串，读不出用户发的是「微笑」。两处用同一条映射。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from astrbot.core.message.components import Face, Plain
from astrbot_plugin_angel_heart.core.qq_face import QQ_FACE_NAMES, qq_face_name
from astrbot_plugin_angel_heart.roles.front_desk import FrontDesk, _qq_face_text

CHAT = "aiocqhttp:GroupMessage:1001"


class TestQqFaceName:
    def test_known_ids(self):
        assert qq_face_name(14) == "微笑"
        assert qq_face_name(182) == "笑哭"

    def test_unknown_id_is_empty(self):
        assert qq_face_name(99999) == ""
        assert qq_face_name(None) == ""

    def test_mapping_covers_qq_face_range(self):
        # QQ 原生表情 id 在 0~507 之间有空洞，收录量级要钉住，避免表被截断
        assert len(QQ_FACE_NAMES) >= 370


def _front_enter():
    """入口用的前台：闭嘴/防抖都打桩，消息在缓存前就被挡回。"""
    config = MagicMock()
    config.for_chat.return_value = SimpleNamespace(
        speak_words="", slap_words="", silence_duration=60
    )
    context = MagicMock()
    context.silenced_until = {}
    context.debounce_manager.clear_chat = AsyncMock()
    front = FrontDesk(config, context)
    front._check_and_handle_timeout = AsyncMock()
    front.cache_message = AsyncMock()
    return front


def _entry_event(chain, message_str="", outline="[表情:14]"):
    event = MagicMock()
    event.unified_msg_origin = CHAT
    event.message_str = message_str
    event.get_messages.return_value = chain
    event.get_message_outline.return_value = outline
    # 让入口在缓存之后直接返回，不进秘书/双防抖链路
    event.get_extra.side_effect = lambda key, default=None: (
        True if key == "angelheart_blocked_by_provider_wake_prefix" else default
    )
    return event


class TestHandleEventWritesFaceName:
    @pytest.mark.asyncio
    async def test_pure_face_message_gets_name(self):
        front = _front_enter()
        event = _entry_event([Face(id=14)])

        await front.handle_event(event)

        assert event.message_str == "[表情:微笑]"

    @pytest.mark.asyncio
    async def test_text_message_appends_face_name(self):
        front = _front_enter()
        event = _entry_event(
            [Plain("好耶"), Face(id=182)], message_str="好耶", outline="好耶[表情:182]"
        )

        await front.handle_event(event)

        assert event.message_str == "好耶 [表情:笑哭]"

    @pytest.mark.asyncio
    async def test_face_name_not_duplicated(self):
        front = _front_enter()
        event = _entry_event([Face(id=14)], message_str="[表情:微笑]")

        await front.handle_event(event)

        assert event.message_str == "[表情:微笑]"

    @pytest.mark.asyncio
    async def test_plain_only_message_untouched(self):
        front = _front_enter()
        event = _entry_event([Plain("你好")], message_str="你好", outline="你好")

        await front.handle_event(event)

        assert event.message_str == "你好"


def _front_ledger():
    """入账用的前台：未接管上下文，只记文本占位（同 test_collect_media）。"""
    front = FrontDesk.__new__(FrontDesk)
    front.context = MagicMock()
    front.config_manager = MagicMock()
    front.config_manager.takeover_private_chat_context = False
    front.config_manager.group_chat_enhancement = False
    front.config_manager.whitelist_enabled = False
    front.config_manager.chat_ids = []
    front.config_manager.for_chat.return_value = SimpleNamespace(
        alias="机器人", focus_instructions=""
    )
    front._get_event_message_id = lambda event: "1"
    front._extract_event_sender_role = lambda event: "群友"
    front._record_chat_source = MagicMock()
    front._build_cached_image_item = AsyncMock(
        return_value={"type": "image_url", "image_url": {"url": "cached.png"}}
    )
    front._build_cached_file_text_item = AsyncMock(
        return_value={"type": "text", "text": "[文件: a.txt]\nFILE-BODY"}
    )
    return front


def _ledger_event(chain, outline=""):
    event = MagicMock()
    event.get_messages.return_value = chain
    event.get_message_outline.return_value = outline
    event.get_sender_id.return_value = "human"
    event.get_sender_name.return_value = "小明"
    event.get_extra.return_value = None
    return event


def _saved(front):
    return front.context.conversation_ledger.add_message.call_args.args[1]


class TestCacheMessageStoresFaceName:
    @pytest.mark.asyncio
    async def test_pure_face_message_records_name(self):
        front = _front_ledger()

        await front.cache_message(
            CHAT, _ledger_event([Face(id=14)], outline="[表情:14]")
        )

        assert _saved(front)["content"] == [{"type": "text", "text": "[表情:微笑]"}]

    @pytest.mark.asyncio
    async def test_text_plus_face_records_both(self):
        front = _front_ledger()

        await front.cache_message(
            CHAT, _ledger_event([Plain("好耶"), Face(id=14)], outline="好耶[表情:14]")
        )

        assert _saved(front)["content"] == [{"type": "text", "text": "好耶[表情:微笑]"}]


def test_qq_face_text_joins_multiple_faces():
    assert (
        _qq_face_text([Plain("好耶"), Face(id=14), Face(id=182)])
        == "[表情:微笑] [表情:笑哭]"
    )


def test_qq_face_text_empty_without_faces():
    assert _qq_face_text([Plain("你好")]) == ""
    assert _qq_face_text([]) == ""
