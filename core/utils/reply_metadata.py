"""引用上下文与消息编号辅助工具。

引用信息只保存一份：账本消息上的 ``reply_quotes`` 快照，按平台目标 ID 保存
目标原编号、作者、时间与完整原文。旧字段 ``reply_quote_excerpts`` 只在读取时
兼容，不再写入。

主脑可见模式的展示规则：

- 目标有编号且原消息在本轮最终上下文里（或已补回）：引用处只写 ``[引用 #4]``。
- 目标有编号但原消息已被裁掉：在首次引用者前补入一条合成展示消息，保留原编号、
  作者和时间；同一目标只补一次，不改账本、不分配新编号。
- 目标无编号：不编造编号，直接在引用处展示 ``[引用 作者] 完整原文``。
"""

from __future__ import annotations

import re

MAX_REPLY_TARGETS = 4
MAX_SUMMARY_REPLY_RELATIONS = 16
_MESSAGE_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,63}\Z")
_EMPTY_IDS = frozenset({"", "0", "none", "null", "unknown"})


def normalize_reference_id(value) -> str:
    """Accept actual scalar IDs, never arbitrary objects or embedded markup."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    value = str(value).strip()
    if value.lower() in _EMPTY_IDS or not _MESSAGE_ID.fullmatch(value):
        return ""
    return value


def normalize_quote_no(value) -> int:
    """把编号规范成正整数；缺失或非法时返回 0。"""
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, str):
        value = value.strip().lstrip("#")
        if value.isdigit():
            return max(0, int(value))
    return 0


def normalize_reply_targets(values) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    result = []
    for value in values:
        message_id = normalize_reference_id(value)
        if message_id and message_id not in result:
            result.append(message_id)
            if len(result) >= MAX_REPLY_TARGETS:
                break
    return result


def extract_message_quote_text(message: dict) -> str:
    """取账本消息的完整正文，保留换行；无文字时退回图片描述。"""
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    text = ""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                value = item.get("text", "")
                if isinstance(value, str):
                    parts.append(value)
        text = "".join(parts)
    if not text:
        caption = message.get("image_caption")
        if isinstance(caption, str):
            text = caption
    return text if isinstance(text, str) else ""


def extract_quote_text_from_component(component) -> str:
    """从 ``Reply`` 组件提取被引用原文：优先 message_str，其次 chain 里的文字。"""
    message_str = getattr(component, "message_str", "") or ""
    if isinstance(message_str, str) and message_str.strip():
        return message_str
    chain = getattr(component, "chain", None) or []
    parts = []
    for item in chain:
        if item is None:
            continue
        if item.__class__.__name__ in ("Plain", "Text"):
            value = getattr(item, "text", "")
            if isinstance(value, str):
                parts.append(value)
    return "".join(parts)


def build_quote_record(
    *,
    quote_no=None,
    sender_id="",
    sender_name="",
    sender_role="",
    timestamp=None,
    text="",
) -> dict:
    """构造单条引用快照；缺失字段不写键，不编造值。"""
    record = {}
    qno = normalize_quote_no(quote_no)
    if qno:
        record["quote_no"] = qno
    for key, value in (
        ("sender_id", sender_id),
        ("sender_name", sender_name),
        ("sender_role", sender_role),
    ):
        normalized = value.strip() if isinstance(value, str) else ""
        if normalized:
            record[key] = normalized
    if (
        isinstance(timestamp, (int, float))
        and not isinstance(timestamp, bool)
        and timestamp > 0
    ):
        record["timestamp"] = float(timestamp)
    if isinstance(text, str) and text:
        record["text"] = text
    return record


def build_quote_snapshot_from_message(message: dict) -> dict:
    """从同会话账本里的原消息生成引用快照。"""
    if not isinstance(message, dict):
        return {}
    sender_id = normalize_reference_id(message.get("sender_id"))
    return build_quote_record(
        quote_no=message.get("quote_no"),
        sender_id=sender_id,
        sender_name=message.get("sender_name", ""),
        sender_role=message.get("sender_role", ""),
        timestamp=message.get("timestamp"),
        text=extract_message_quote_text(message),
    )


def build_quote_snapshot_from_reply(component) -> dict:
    """从通用 ``Reply`` 组件生成引用快照（目标尚未入账时的兜底）。"""
    sender_id = normalize_reference_id(getattr(component, "sender_id", None))
    sender_name = getattr(component, "sender_nickname", "") or ""
    timestamp = getattr(component, "time", None)
    return build_quote_record(
        quote_no=None,
        sender_id=sender_id,
        sender_name=sender_name,
        timestamp=timestamp,
        text=extract_quote_text_from_component(component),
    )


def merge_quote_snapshots(primary: dict | None, fallback: dict | None) -> dict:
    """以账本快照为主，用 Reply 组件补足缺失字段。"""
    merged = dict(primary or {})
    for key, value in (fallback or {}).items():
        if key == "text":
            if isinstance(value, str) and value and not merged.get("text"):
                merged["text"] = value
        elif not merged.get(key):
            merged[key] = value
    return merged


def format_snapshot_excerpt(snapshot: dict) -> str:
    """把引用快照格式化成完整文本：``作者: 完整原文``（不截断、保留换行）。"""
    if not isinstance(snapshot, dict):
        return ""
    text = snapshot.get("text")
    if not isinstance(text, str) or not text:
        return ""
    name = (
        " ".join(
            str(snapshot.get("sender_name") or snapshot.get("sender_id") or "").split()
        )
        or "未知"
    )
    return f"{name}: {text}"


def get_quote_snapshot(message: dict, target: str) -> dict:
    """取消息上某个目标的引用快照；旧字段 ``reply_quote_excerpts`` 只读兼容。"""
    if not isinstance(message, dict):
        return {}
    quotes = message.get("reply_quotes")
    if isinstance(quotes, dict):
        snapshot = quotes.get(target)
        if isinstance(snapshot, dict):
            return snapshot
    excerpts = message.get("reply_quote_excerpts")
    if isinstance(excerpts, dict):
        excerpt = excerpts.get(target)
        if isinstance(excerpt, str) and excerpt:
            return {"text": excerpt}
    return {}


def set_quote_snapshot(message: dict, target: str, snapshot: dict) -> None:
    """写入/更新某条消息上的引用快照（供入账与后续补充独有正文使用）。"""
    if not isinstance(message, dict) or not target or not isinstance(snapshot, dict):
        return
    quotes = message.get("reply_quotes")
    if not isinstance(quotes, dict):
        quotes = {}
    quotes[target] = snapshot
    message["reply_quotes"] = quotes


def merge_quote_text(message: dict, target: str, text: str) -> None:
    """把框架解析出的独有正文并入对应引用快照；保留已有内容与换行。"""
    if not isinstance(message, dict) or not isinstance(text, str) or not text:
        return
    snapshot = get_quote_snapshot(message, target)
    if not snapshot:
        snapshot = {}
    existing = snapshot.get("text")
    if isinstance(existing, str) and existing:
        if text in existing:
            return
        snapshot = {**snapshot, "text": f"{existing}\n{text}"}
    else:
        snapshot = {**snapshot, "text": text}
    # Keep a single copy of the text while distinguishing native-only details.
    snapshot.setdefault("supplement_start", len(snapshot["text"]) - len(text))
    set_quote_snapshot(message, target, snapshot)


def quote_supplement(snapshot: dict) -> str:
    start = snapshot.get("supplement_start")
    return snapshot["text"][start:] if isinstance(start, int) else ""


def _quote_label(sender_name: str | None) -> str:
    name = " ".join(str(sender_name or "").split())
    return f"[引用 {name}]" if name else "[引用]"


def _derive_quote_display(message: dict) -> list[dict]:
    """没有预处理标注时，按字段直接推导引用展示项。"""
    items = []
    for target in normalize_reply_targets(message.get("reply_to_message_ids")):
        snapshot = get_quote_snapshot(message, target)
        qno = normalize_quote_no(snapshot.get("quote_no")) if snapshot else 0
        if qno:
            items.append({"kind": "number", "quote_no": qno})
        elif snapshot:
            items.append(
                {
                    "kind": "inline",
                    "sender_name": snapshot.get("sender_name")
                    or snapshot.get("sender_id")
                    or "",
                    "text": snapshot.get("text") or "",
                }
            )
        else:
            items.append({"kind": "label", "sender_name": ""})
    return items


def _quote_display_items(message: dict) -> list[dict]:
    items = message.get("_quote_display") if isinstance(message, dict) else None
    if isinstance(items, list):
        return [item for item in items if isinstance(item, dict)]
    return _derive_quote_display(message) if isinstance(message, dict) else []


def format_quote_prefix(message: dict) -> str:
    """主脑可见模式下挂在消息正文前的引用展示文本。"""
    parts = []
    for item in _quote_display_items(message):
        kind = item.get("kind")
        if kind == "number":
            qno = normalize_quote_no(item.get("quote_no"))
            if qno:
                parts.append(f"[引用 #{qno}]")
                if item.get("supplement"):
                    parts.append(item["supplement"] + "\n")
            continue
        label = _quote_label(item.get("sender_name") or "")
        if kind == "inline":
            text = item.get("text")
            if isinstance(text, str) and text:
                parts.append(f"{label} {text}")
            else:
                parts.append(label)
        else:
            parts.append(label)
    return " ".join(parts)


def format_quote_label_only(message: dict) -> str:
    """只含引用标签、不含原文的展示文本，供 token 预算按项计费。"""
    parts = []
    for item in _quote_display_items(message):
        if item.get("kind") == "number":
            qno = normalize_quote_no(item.get("quote_no"))
            if qno:
                parts.append(f"[引用 #{qno}]")
        else:
            parts.append(_quote_label(item.get("sender_name") or ""))
    return " ".join(parts)


def build_reinjected_message(snapshot: dict, target: str, referencing: dict) -> dict:
    """按引用快照构造一条只在当次上下文出现的原消息展示副本。"""
    message = {
        "role": "user",
        "content": snapshot.get("text") or "",
        "sender_name": snapshot.get("sender_name") or "未知",
        "source_message_id": target,
        "quote_no": normalize_quote_no(snapshot.get("quote_no")),
        "_quote_reinjected": True,
    }
    if snapshot.get("sender_id"):
        message["sender_id"] = snapshot["sender_id"]
    if snapshot.get("sender_role"):
        message["sender_role"] = snapshot["sender_role"]
    timestamp = snapshot.get("timestamp")
    if (
        isinstance(timestamp, (int, float))
        and not isinstance(timestamp, bool)
        and timestamp > 0
    ):
        message["timestamp"] = float(timestamp)
    else:
        message["timestamp"] = 0.0
    if isinstance(referencing, dict) and referencing.get("chat_id"):
        message["chat_id"] = referencing["chat_id"]
    return message


def _can_carry_quote(message) -> bool:
    if not isinstance(message, dict):
        return False
    if message.get("role") != "user":
        return False
    if message.get("sender_name") == "tool_result":
        return False
    return message.get("kind") not in ("context_summary",)


def _is_rendered_numbered_user(message) -> bool:
    if not _can_carry_quote(message):
        return False
    return bool(normalize_quote_no(message.get("quote_no")))


def prepare_quote_context(messages) -> list:
    """为本次请求准备引用展示：标注引用方式，并补回被裁掉的有编号原消息。

    返回新列表（引用消息为浅拷贝，合成消息为新字典），不修改账本原消息。
    重复调用同一窗口结果稳定，不会累积副本。

    Args:
        messages: 按时间顺序排列的本次请求消息（账本切片 / 当前轮）。
    """
    source = list(messages or [])
    visible_numbers: dict[str, int] = {}
    for message in source:
        if not _is_rendered_numbered_user(message):
            continue
        source_id = normalize_reference_id(message.get("source_message_id"))
        quote_no = normalize_quote_no(message.get("quote_no"))
        if source_id and quote_no:
            visible_numbers[source_id] = quote_no

    shown_supplements: set[tuple[str, str]] = set()
    seen_inline: set[str] = set()
    result = []
    for message in source:
        if not _can_carry_quote(message):
            result.append(message)
            continue
        targets = normalize_reply_targets(message.get("reply_to_message_ids"))
        if not targets:
            result.append(message)
            continue

        display = []
        reinject_before = []
        for target in targets:
            snapshot = get_quote_snapshot(message, target)
            supplement = quote_supplement(snapshot)
            if supplement and (target, supplement) in shown_supplements:
                supplement = ""
            if supplement:
                shown_supplements.add((target, supplement))
            qno = visible_numbers.get(target)
            if qno:
                item = {"kind": "number", "quote_no": qno}
                if supplement:
                    item["supplement"] = supplement
                display.append(item)
                continue
            snapshot_qno = (
                normalize_quote_no(snapshot.get("quote_no")) if snapshot else 0
            )
            if snapshot_qno:
                reinject_before.append(
                    build_reinjected_message(snapshot, target, message)
                )
                visible_numbers[target] = snapshot_qno
                display.append({"kind": "number", "quote_no": snapshot_qno})
                continue
            if snapshot and target not in seen_inline:
                seen_inline.add(target)
                display.append(
                    {
                        "kind": "inline",
                        "sender_name": snapshot.get("sender_name")
                        or snapshot.get("sender_id")
                        or "",
                        "text": snapshot.get("text") or "",
                    }
                )
            else:
                seen_inline.add(target)
                display.append(
                    {
                        "kind": "label",
                        "sender_name": (snapshot or {}).get("sender_name")
                        or (snapshot or {}).get("sender_id")
                        or "",
                    }
                )

        result.extend(reinject_before)
        copied = dict(message)
        copied["_quote_display"] = display
        result.append(copied)
    return result


def collect_reply_relations(messages) -> list[dict]:
    """Keep only the most recent explicit links; no quoted bodies or media."""
    relations = {}
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        inherited = message.get("reply_relations")
        candidates = (
            list(inherited[-MAX_SUMMARY_REPLY_RELATIONS:])
            if isinstance(inherited, list)
            else []
        )
        candidates.append(message)
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            source = normalize_reference_id(candidate.get("source_message_id"))
            targets = normalize_reply_targets(candidate.get("reply_to_message_ids"))
            if not source or not targets:
                continue
            sender = normalize_reference_id(candidate.get("sender_id"))
            key = (source, sender)
            relations.pop(key, None)
            relations[key] = {
                "source_message_id": source,
                "reply_to_message_ids": targets,
                "sender_id": sender,
            }
            if len(relations) > MAX_SUMMARY_REPLY_RELATIONS:
                del relations[next(iter(relations))]
    return list(relations.values())


def _quote_excerpt_for_target(message: dict, target: str) -> str:
    quotes = message.get("reply_quotes")
    if isinstance(quotes, dict):
        snapshot = quotes.get(target)
        if isinstance(snapshot, dict):
            excerpt = format_snapshot_excerpt(snapshot)
            if excerpt:
                return excerpt
    excerpts = message.get("reply_quote_excerpts")
    if isinstance(excerpts, dict):
        excerpt = excerpts.get(target)
        if isinstance(excerpt, str) and excerpt:
            return excerpt
    return ""


def format_reply_metadata(message: dict) -> str:
    """完整元数据展示：给秘书、摘要、历史与 token 估算用。

    保留平台 ID 与引用关系，不用于主脑精简展示（主脑走
    ``format_quote_prefix``）。引用原文直接从 ``reply_quotes`` 格式化，
    旧字段 ``reply_quote_excerpts`` 只读兼容。
    """
    lines = []
    source = normalize_reference_id(message.get("source_message_id"))
    targets = normalize_reply_targets(message.get("reply_to_message_ids"))
    if source:
        lines.append(f"[本消息 ID: {source}]")
    if targets:
        lines.append(f"[本消息引用的目标消息 ID: {', '.join(targets)}]")
        for target in targets:
            excerpt = _quote_excerpt_for_target(message, target)
            if excerpt:
                lines.append(f"[被引用的消息 {target} 原文: {excerpt}]")
    if message.get("kind") == "context_summary":
        for relation in collect_reply_relations([message]):
            sender = relation["sender_id"] or "未知"
            targets_text = ", ".join(relation["reply_to_message_ids"])
            lines.append(
                f"[历史引用关系: 发送者 ID={sender}; 消息 ID={relation['source_message_id']}; "
                f"引用目标消息 ID={targets_text}]"
            )
    return "\n".join(lines)
