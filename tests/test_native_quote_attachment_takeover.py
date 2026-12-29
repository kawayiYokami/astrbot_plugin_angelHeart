"""原生附加块接管：引用块选择性移除、独有内容保留、当前图+引用图保留。

AstrBot 在 on_llm_request 之前会把框架解析出的引用正文包成
``<Quoted Message>…</Quoted Message>`` 放进 ``req.extra_user_content_parts``，
还会把当前图/引用图/音视频/文件/系统提醒等块一起放进去。本插件接管引用展示后
只需要移除已接替的原生引用文本块：

- 归属以当前轮消息的 ``reply_to_message_ids`` / ``reply_quotes`` /
  ``_quote_display`` 结构为准，不靠解析提示词猜归属；
- 独有正文、转写、图片描述并入对应引用快照，这轮没渲染出来的独有行保留在精简
  附加块里，不能丢内容；
- 多目标无法唯一归属、未接管、跳过重写时整块原样保留；
- 媒体附件和系统提醒不动，用户正文里的同名标签不动；
- 保留图片时当前图缓存路径与引用图路径都留在 ``req.image_urls`` 里。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from astrbot_plugin_angel_heart.core.work_ledger import WorkLedger
from astrbot_plugin_angel_heart.roles.front_desk import FrontDesk
from PIL import Image


def _front_desk() -> FrontDesk:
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
    return FrontDesk(config, angel)


def _request(parts=None, image_urls=None):
    return SimpleNamespace(
        contexts=[],
        prompt="旧提示词",
        image_urls=list(image_urls or []),
        extra_user_content_parts=list(parts or []),
        system_prompt="BASE SYSTEM",
    )


def _quote_message(
    *,
    target="m4",
    sender_name="洋荷",
    sender_id="2002",
    text="周四下午三点在东楼开会。",
    quote_no=4,
    display_kind="number",
    targets=None,
    quotes=None,
    display=None,
):
    msg = {
        "role": "user",
        "content": "改到周五行吗？",
        "sender_name": "红豆",
        "sender_id": "1001",
        "source_message_id": "m11",
        "reply_to_message_ids": list(targets or [target]),
        "reply_quotes": (
            quotes
            if quotes is not None
            else {
                target: {
                    "quote_no": quote_no,
                    "sender_name": sender_name,
                    "sender_id": sender_id,
                    "text": text,
                }
            }
        ),
        "_quote_display": (
            display
            if display is not None
            else [{"kind": display_kind, "quote_no": quote_no}]
        ),
    }
    return msg


def _text_part(text: str):
    return SimpleNamespace(text=text)


def _part_texts(req) -> list[str]:
    return [
        part.get("text", "") if isinstance(part, dict) else getattr(part, "text", "")
        for part in req.extra_user_content_parts
    ]


def test_visible_numbered_quote_drops_superseded_native_block():
    fd = _front_desk()
    quote = _quote_message()
    req = _request(
        parts=[
            _text_part(
                "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>"
            ),
            _text_part(
                "<system_reminder>User ID: 1001, Nickname: 红豆</system_reminder>"
            ),
        ]
    )
    contexts = [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                }
            ],
        }
    ]

    fd._update_request(
        req,
        contexts=contexts,
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #4] 改到周五行吗？",
        alias="fairy",
        quote_messages=[quote],
    )

    texts = _part_texts(req)
    assert not any("<Quoted Message>" in text for text in texts)
    assert "<system_reminder>User ID: 1001, Nickname: 红豆</system_reminder>" in texts
    # 快照原文没有被追加重复内容
    assert quote["reply_quotes"]["m4"]["text"] == "周四下午三点在东楼开会。"
    assert "[引用 #4]" in req.prompt


def test_user_author_text_with_same_tag_is_never_removed():
    fd = _front_desk()
    quote = _quote_message()
    user_text = (
        "我在正文里写了 <Quoted Message>\n(洋荷): 保留我\n</Quoted Message> 这段"
    )
    req = _request(
        parts=[
            _text_part(
                "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>"
            ),
            _text_part("[Image Attachment: path /tmp/current.jpg]"),
        ]
    )
    contexts = [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                }
            ],
        }
    ]

    fd._update_request(
        req,
        contexts=contexts,
        final_prompt=f"[群友: 红豆 (ID: 1001)]: [引用 #4] {user_text}",
        alias="fairy",
        quote_messages=[quote],
    )

    assert user_text in req.prompt
    texts = _part_texts(req)
    # 原生引用块已移除；非引用附加块原样保留
    assert not any(text.startswith("<Quoted Message>") for text in texts)
    assert "[Image Attachment: path /tmp/current.jpg]" in texts


def test_native_mention_spacing_does_not_duplicate_first_line():
    fd = _front_desk()
    original = "@测试用户 周四下午三点在东楼开会。\n末行"
    quote = _quote_message(text=original)
    native = "@测试用户周四下午三点在东楼开会。\n末行\n独有描述"
    req = _request(
        parts=[_text_part(f"<Quoted Message>\n(洋荷): {native}\n</Quoted Message>")]
    )
    fd._update_request(
        req,
        contexts=[{"role": "user", "content": original}],
        final_prompt="[引用 #4] 改时间吗？",
        alias="fairy",
        quote_messages=[quote],
    )
    assert _part_texts(req) == ["独有描述"]
    assert quote["reply_quotes"]["m4"]["text"] == original + "\n独有描述"


def test_unique_caption_is_merged_and_kept_for_current_request():
    fd = _front_desk()
    quote = _quote_message()
    caption = "[Image Caption in quoted message]: 一张写着会议时间的截图"
    req = _request(
        parts=[
            _text_part(
                "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n"
                f"{caption}\n</Quoted Message>"
            )
        ]
    )
    contexts = [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                }
            ],
        }
    ]

    fd._update_request(
        req,
        contexts=contexts,
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #4] 改到周五行吗？",
        alias="fairy",
        quote_messages=[quote],
    )

    texts = _part_texts(req)
    assert not any("<Quoted Message>" in text for text in texts)
    assert len(texts) == 1
    assert caption in texts[0]
    assert "周四下午三点在东楼开会。" not in texts[0]
    # 独有描述并入引用快照，原文保留且只存一份
    snapshot_text = quote["reply_quotes"]["m4"]["text"]
    assert snapshot_text.startswith("周四下午三点在东楼开会。")
    assert caption in snapshot_text
    assert snapshot_text.count("周四下午三点在东楼开会。") == 1


def test_long_quote_with_only_chain_text_is_merged_without_losing_tail():
    fd = _front_desk()
    long_text = (
        "第一行：周会改期通知 [原始消息]\n"
        "第二行：地点临时换到东楼三层会议室\n"
        "第三行：请提前十分钟到场\n"
        "末行校验词：蓝鲸七号"
    )
    quote = _quote_message(
        sender_name="洋荷",
        quote_no=0,
        display_kind="inline",
        quotes={
            "m4": {
                "sender_name": "洋荷",
                "sender_id": "2002",
                "text": "第一行：周会改期通知 [原始消息]",  # 只有开头，其余在原生块里
            }
        },
        display=[{"kind": "inline", "sender_name": "洋荷", "text": ""}],
    )
    req = _request(
        parts=[
            _text_part(f"<Quoted Message>\n(洋荷): {long_text}\n</Quoted Message>"),
        ]
    )
    # 用户自己正文里的同名标签原样保留在 prompt 里
    user_body = "我引用一下 <Quoted Message> 这句话没问题"
    contexts = []

    fd._update_request(
        req,
        contexts=contexts,
        final_prompt=(
            "[群友: 红豆 (ID: 1001)]: [引用 洋荷] 第一行：周会改期通知 [原始消息] "
            f"改到周五行吗？\n{user_body}"
        ),
        alias="fairy",
        quote_messages=[quote],
    )

    texts = _part_texts(req)
    assert not any(text.startswith("<Quoted Message>") for text in texts)
    assert user_body in req.prompt
    # 快照补齐完整原文（含换行与末行校验词）
    snapshot_text = quote["reply_quotes"]["m4"]["text"]
    assert "末行校验词：蓝鲸七号" in snapshot_text
    assert "第二行：地点临时换到东楼三层会议室" in snapshot_text
    assert snapshot_text.count("第一行：周会改期通知 [原始消息]") == 1
    # 本轮重建结果里没渲染出来的独有行要留下，不能丢
    retained = "\n".join(texts)
    assert "末行校验词：蓝鲸七号" in retained
    assert "第二行：地点临时换到东楼三层会议室" in retained
    assert "第一行：周会改期通知 [原始消息]" not in retained


def test_empty_text_placeholder_block_is_dropped_when_taken_over():
    fd = _front_desk()
    quote = _quote_message(
        text="", display=[{"kind": "inline", "sender_name": "洋荷", "text": ""}]
    )
    req = _request(
        parts=[_text_part("<Quoted Message>\n(洋荷): [Empty Text]\n</Quoted Message>")]
    )

    fd._update_request(
        req,
        contexts=[],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 洋荷] 改到周五行吗？",
        alias="fairy",
        quote_messages=[quote],
    )

    assert _part_texts(req) == []


def test_multi_target_block_is_kept_when_attribution_is_ambiguous():
    fd = _front_desk()
    quote = _quote_message(
        targets=["t1", "t2"],
        quotes={
            "t1": {
                "quote_no": 1,
                "sender_name": "甲",
                "sender_id": "11",
                "text": "甲说的话",
            },
            "t2": {
                "quote_no": 2,
                "sender_name": "乙",
                "sender_id": "22",
                "text": "乙说的话",
            },
        },
        display=[
            {"kind": "number", "quote_no": 1},
            {"kind": "number", "quote_no": 2},
        ],
    )
    block = _text_part("<Quoted Message>\n(丙): 丙说的话\n</Quoted Message>")
    req = _request(parts=[block])

    fd._update_request(
        req,
        contexts=[],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #1] [引用 #2] 都改吗？",
        alias="fairy",
        quote_messages=[quote],
    )

    assert req.extra_user_content_parts == [block]


def test_multi_target_block_with_unique_sender_is_merged_to_matching_target():
    fd = _front_desk()
    quote = _quote_message(
        targets=["t1", "t2"],
        quotes={
            "t1": {
                "quote_no": 1,
                "sender_name": "甲",
                "sender_id": "11",
                "text": "甲说的话",
            },
            "t2": {
                "quote_no": 2,
                "sender_name": "乙",
                "sender_id": "22",
                "text": "乙说的话",
            },
        },
        display=[
            {"kind": "number", "quote_no": 1},
            {"kind": "number", "quote_no": 2},
        ],
    )
    req = _request(
        parts=[_text_part("<Quoted Message>\n(乙): 乙补充的正文\n</Quoted Message>")]
    )

    fd._update_request(
        req,
        contexts=[],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #1] [引用 #2] 都改吗？",
        alias="fairy",
        quote_messages=[quote],
    )

    # 无法归属时保留整块；这里只有发送者对得上一个目标且正文与快照不同，
    # 仍属可唯一归属：独有正文并入 t2，原块换成精简独有文本，不丢内容。
    texts = _part_texts(req)
    assert not any("<Quoted Message>" in text for text in texts)
    assert "乙补充的正文" in "\n".join(texts)
    snapshot = quote["reply_quotes"]["t2"]["text"]
    assert "乙补充的正文" in snapshot
    assert quote["reply_quotes"]["t1"]["text"] == "甲说的话"


def test_untaken_over_quote_keeps_native_block_untouched():
    fd = _front_desk()
    # 没有 _quote_display：说明本轮没接管引用展示
    quote = {
        "role": "user",
        "content": "改到周五行吗？",
        "sender_name": "红豆",
        "source_message_id": "m11",
        "reply_to_message_ids": ["m4"],
        "reply_quotes": {
            "m4": {
                "quote_no": 4,
                "sender_name": "洋荷",
                "text": "周四下午三点在东楼开会。",
            }
        },
    }
    block = _text_part(
        "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>"
    )
    req = _request(parts=[block])

    fd._update_request(
        req,
        contexts=[],
        final_prompt="[群友: 红豆 (ID: 1001)]: 改到周五行吗？",
        alias="fairy",
        quote_messages=[quote],
    )

    assert req.extra_user_content_parts == [block]


def test_without_quote_messages_argument_request_keeps_native_blocks():
    fd = _front_desk()
    block = _text_part(
        "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>"
    )
    req = _request(parts=[block])

    fd._update_request(
        req,
        contexts=[],
        final_prompt="[群友: 红豆 (ID: 1001)]: 改到周五行吗？",
        alias="fairy",
    )

    assert req.extra_user_content_parts == [block]


def test_invalid_final_prompt_keeps_request_unchanged():
    fd = _front_desk()
    quote = _quote_message()
    block = _text_part(
        "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>"
    )
    req = _request(parts=[block], image_urls=["/tmp/current.jpg"])
    req.prompt = "原始当前轮输入"

    fd._update_request(
        req,
        contexts=[],
        final_prompt="   ",
        alias="fairy",
        preserve_current_image_urls=True,
        current_image_urls=["/tmp/cache.jpg"],
        quote_messages=[quote],
    )

    assert req.prompt == "原始当前轮输入"
    assert req.extra_user_content_parts == [block]
    assert req.image_urls == ["/tmp/current.jpg"]


def test_current_and_quoted_images_are_both_kept_and_media_parts_untouched():
    fd = _front_desk()
    quote = _quote_message()
    req = _request(
        parts=[
            _text_part("[Image Attachment: path /tmp/compressed_current.jpg]"),
            _text_part("[Image Attachment in quoted message: path /tmp/quoted.jpg]"),
            _text_part("[Audio Attachment in quoted message: path /tmp/quoted.amr]"),
            _text_part(
                "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>"
            ),
            _text_part(
                "<system_reminder>User ID: 1001, Nickname: 红豆</system_reminder>"
            ),
        ],
        image_urls=["/tmp/compressed_current.jpg", "/tmp/quoted.jpg"],
    )
    cache_path = "/ledger/cache/current.webp"

    fd._update_request(
        req,
        contexts=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                    }
                ],
            }
        ],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #4] 改到周五行吗？",
        alias="fairy",
        preserve_current_image_urls=True,
        current_image_urls=[cache_path],
        quote_messages=[quote],
    )

    texts = _part_texts(req)
    assert f"[Image Attachment: path {cache_path}]" in texts
    assert "[Image Attachment in quoted message: path /tmp/quoted.jpg]" in texts
    assert "[Audio Attachment in quoted message: path /tmp/quoted.amr]" in texts
    assert "<system_reminder>User ID: 1001, Nickname: 红豆</system_reminder>" in texts
    assert not any("<Quoted Message>" in text for text in texts)
    # 当前图用账本缓存路径，引用图不能被覆盖丢掉
    assert req.image_urls == [cache_path, "/tmp/quoted.jpg"]


def test_reference_style_image_notices_are_recognized_and_preserved():
    fd = _front_desk()
    quote = _quote_message()
    req = _request(
        parts=[
            _text_part("[Image Attachment: original path /tmp/current_new.jpg]"),
            _text_part(
                "[Image 1 in quoted message: original path /tmp/quoted_new.jpg; "
                "not included in this request]"
            ),
            _text_part(
                "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>"
            ),
        ],
        image_urls=["/tmp/current_new.jpg", "/tmp/quoted_new.jpg"],
    )
    cache_path = "/ledger/cache/new.webp"

    fd._update_request(
        req,
        contexts=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                    }
                ],
            }
        ],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #4] 改到周五行吗？",
        alias="fairy",
        preserve_current_image_urls=True,
        current_image_urls=[cache_path],
        quote_messages=[quote],
    )

    texts = _part_texts(req)
    assert f"[Image Attachment: path {cache_path}]" in texts
    assert any(
        "in quoted message: original path /tmp/quoted_new.jpg" in t for t in texts
    )
    assert req.image_urls == [cache_path, "/tmp/quoted_new.jpg"]


def test_two_different_patterned_images_survive_current_and_quoted_attachment_merge(
    tmp_path,
):
    """当前图+引用图双图保留：用图案不同的真实图片，避免 dHash 重合干扰。"""
    fd = _front_desk()
    current = tmp_path / "current_stripes.png"
    quoted = tmp_path / "quoted_checker.png"
    stripes = Image.new("RGB", (16, 16), (20, 20, 20))
    checker = Image.new("RGB", (16, 16), (20, 20, 20))
    for x in range(16):
        for y in range(16):
            if (x // 2) % 2 == 0:
                stripes.putpixel((x, y), (220, 220, 220))
            if ((x // 2) + (y // 2)) % 2 == 0:
                checker.putpixel((x, y), (240, 60, 60))
            else:
                checker.putpixel((x, y), (60, 60, 240))
    stripes.save(current)
    checker.save(quoted)

    quote = _quote_message(sender_name="洋荷")
    req = _request(
        parts=[
            _text_part(f"[Image Attachment: path {current}]"),
            _text_part(f"[Image Attachment in quoted message: path {quoted}]"),
            _text_part(
                "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>"
            ),
        ],
        image_urls=[str(current), str(quoted)],
    )
    cache_path = str(tmp_path / "cache_current.png")
    Image.open(current).save(cache_path)

    fd._update_request(
        req,
        contexts=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                    }
                ],
            }
        ],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #4] 改到周五行吗？",
        alias="fairy",
        preserve_current_image_urls=True,
        current_image_urls=[cache_path],
        quote_messages=[quote],
    )

    assert req.image_urls == [cache_path, str(quoted)]
    assert Image.open(req.image_urls[0]).size == (16, 16)
    assert Image.open(req.image_urls[1]).size == (16, 16)
    texts = _part_texts(req)
    assert f"[Image Attachment: path {cache_path}]" in texts
    assert f"[Image Attachment in quoted message: path {quoted}]" in texts
    assert not any("<Quoted Message>" in text for text in texts)


def test_dict_style_extra_parts_are_supported():
    fd = _front_desk()
    quote = _quote_message()
    req = _request(
        parts=[
            {
                "type": "text",
                "text": "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>",
            },
            {"type": "text", "text": "[Image Attachment: path /tmp/current.jpg]"},
        ]
    )

    fd._update_request(
        req,
        contexts=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                    }
                ],
            }
        ],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #4] 改到周五行吗？",
        alias="fairy",
        quote_messages=[quote],
    )

    assert req.extra_user_content_parts == [
        {"type": "text", "text": "[Image Attachment: path /tmp/current.jpg]"}
    ]


def test_quoted_image_path_from_attachment_text_must_exist_in_image_urls():
    """附件文字里写的引用图路径不能凭空塞进请求，只认本来就在 image_urls 的图。"""
    fd = _front_desk()
    quote = _quote_message()
    req = _request(
        parts=[
            _text_part("[Image Attachment: path /tmp/current.jpg]"),
            _text_part("[Image Attachment in quoted message: path /tmp/evil.jpg]"),
            _text_part(
                "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>"
            ),
        ],
        image_urls=["/tmp/current.jpg"],
    )

    fd._update_request(
        req,
        contexts=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                    }
                ],
            }
        ],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #4] 改到周五行吗？",
        alias="fairy",
        preserve_current_image_urls=True,
        current_image_urls=["/ledger/current.webp"],
        quote_messages=[quote],
    )

    assert req.image_urls == ["/ledger/current.webp"]
    texts = _part_texts(req)
    # 媒体附件文本块本身按约定原样保留，但不能拿文字里的路径把文件塞进请求
    assert "[Image Attachment in quoted message: path /tmp/evil.jpg]" in texts
    assert quote["reply_quotes"]["m4"]["text"] == "周四下午三点在东楼开会。"
    assert not any("<Quoted Message>" in text for text in texts)


def test_unlabeled_quoted_image_after_current_is_preserved_from_original_list():
    """无路径标签时，框架把引用图排在当前图之后，尾部要保留。"""
    fd = _front_desk()
    quote = _quote_message()
    req = _request(
        parts=[
            _text_part(
                "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n</Quoted Message>"
            )
        ],
        image_urls=["/tmp/current.png", "/tmp/quoted.png"],
    )

    fd._update_request(
        req,
        contexts=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                    }
                ],
            }
        ],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #4] 改到周五行吗？",
        alias="fairy",
        preserve_current_image_urls=True,
        current_image_urls=["/ledger/current.webp"],
        quote_messages=[quote],
    )

    assert req.image_urls == ["/ledger/current.webp", "/tmp/quoted.png"]


def test_single_target_block_with_conflicting_sender_signature_is_kept():
    """只有一个引用目标时，署名明显冲突的原生块也不能吞掉。"""
    fd = _front_desk()
    quote = _quote_message(sender_name="洋荷")
    block = _text_part("<Quoted Message>\n(丙): 完全不相干的话\n</Quoted Message>")
    req = _request(parts=[block])

    fd._update_request(
        req,
        contexts=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                    }
                ],
            }
        ],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #4] 改到周五行吗？",
        alias="fairy",
        quote_messages=[quote],
    )

    assert req.extra_user_content_parts == [block]
    assert quote["reply_quotes"]["m4"]["text"] == "周四下午三点在东楼开会。"


def test_only_confirmed_history_image_sources_suppress_quoted_images():
    fd = _front_desk()
    for source, expected in [
        ("file:///quoted.png", []),
        ("/other.png", ["/quoted.png"]),
        ("", ["/quoted.png"]),
    ]:
        for current in ([], ["/current.png"]):
            req = _request(parts=[], image_urls=[*current, "/quoted.png"])
            image = {
                "type": "image_url",
                "source_url": source,
                "image_url": {"url": "data:image/png;base64,QUOTED"},
            }
            fd._update_request(
                req,
                contexts=[{"role": "user", "content": [image]}],
                final_prompt="[引用 #4] 这是什么？",
                alias="fairy",
                preserve_current_image_urls=True,
                current_image_urls=current,
                quote_messages=[_quote_message()],
            )
            assert req.image_urls == [*current, *expected]


def test_merge_quote_text_updates_real_snapshot_and_next_turn_shows_unique_content():
    """合并写入真实消息的 reply_quotes 快照，下一轮原消息被裁后仍能看到独有描述。"""
    from astrbot_plugin_angel_heart.core.message_processor import MessageProcessor
    from astrbot_plugin_angel_heart.core.utils.reply_metadata import (
        prepare_quote_context,
    )

    fd = _front_desk()
    target = {
        "role": "user",
        "content": "周四下午三点在东楼开会。",
        "sender_name": "洋荷",
        "sender_id": "2002",
        "source_message_id": "m4",
        "quote_no": 4,
        "timestamp": 10.0,
        "chat_id": "aiocqhttp:GroupMessage:10000",
    }
    citing = {
        "role": "user",
        "content": "改到周五行吗？",
        "sender_name": "红豆",
        "sender_id": "1001",
        "source_message_id": "m11",
        "quote_no": 5,
        "timestamp": 20.0,
        "chat_id": "aiocqhttp:GroupMessage:10000",
        "reply_to_message_ids": ["m4"],
        "reply_quotes": {
            "m4": {
                "quote_no": 4,
                "sender_name": "洋荷",
                "sender_id": "2002",
                "timestamp": 10.0,
                "text": "周四下午三点在东楼开会。",
            }
        },
    }
    prepared = prepare_quote_context([target, citing])
    current = [m for m in prepared if m.get("source_message_id") == "m11"]
    caption = "[Image Caption in quoted message]: 会议通知截图"
    req = _request(
        parts=[
            _text_part(
                "<Quoted Message>\n(洋荷): 周四下午三点在东楼开会。\n"
                f"{caption}\n</Quoted Message>"
            )
        ]
    )

    fd._update_request(
        req,
        contexts=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "[群友: 洋荷 (ID: 2002)]: 周四下午三点在东楼开会。",
                    }
                ],
            }
        ],
        final_prompt="[群友: 红豆 (ID: 1001)]: [引用 #4] 改到周五行吗？",
        alias="fairy",
        quote_messages=current,
    )

    snapshot_text = citing["reply_quotes"]["m4"]["text"]
    assert snapshot_text.startswith("周四下午三点在东楼开会。")
    assert caption in snapshot_text
    assert snapshot_text.count("周四下午三点在东楼开会。") == 1

    next_prepared = prepare_quote_context([citing])
    rendered = [
        MessageProcessor("fairy").process_message(m)["content"][0]["text"]
        for m in next_prepared
    ]
    assert sum(caption in text for text in rendered) == 1
