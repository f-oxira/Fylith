"""Discord sticker metadata and Lottie structure helpers.

These helpers provide semantic context when a sticker is not a raster image.
They inspect data only; they never execute animation payloads.
"""
import json


def sticker_metadata(sticker):
    """Return concise metadata exposed by discord.py for a sticker."""
    fields = []
    for label, value, limit in (
        ("Name", getattr(sticker, "name", None), 100),
        ("Creator description", getattr(sticker, "description", None), 300),
        ("Discord tags", getattr(sticker, "tags", None), 200),
    ):
        if value:
            fields.append(f"{label}: {str(value)[:limit]}")
    fmt = getattr(sticker, "format", None)
    fields.append(f"Format: {getattr(fmt, 'name', None) or str(fmt or 'unknown')}")
    sticker_id = getattr(sticker, "id", None)
    if sticker_id:
        fields.append(f"Sticker ID: {sticker_id}")
    return " | ".join(fields)


def normalize_custom_emoji_shortcodes(text, guild):
    """Replace model-produced :name: aliases with real Discord custom emoji markup."""
    if not text or guild is None:
        return text
    replacements = {}
    for emoji in getattr(guild, "emojis", ()):
        if not getattr(emoji, "available", True):
            continue
        name = getattr(emoji, "name", None)
        emoji_id = getattr(emoji, "id", None)
        if not name or not emoji_id:
            continue
        markup = f"<a:{name}:{emoji_id}>" if getattr(emoji, "animated", False) else f"<:{name}:{emoji_id}>"
        replacements[name.casefold()] = markup
    if not replacements:
        return text
    pattern = __import__("re").compile(r"(?<![<\w:]):([A-Za-z0-9_]{2,32}):(?!\w)")
    return pattern.sub(lambda match: replacements.get(match.group(1).casefold(), match.group(0)), text)


def summarize_lottie_json(payload, max_chars=3500):
    """Summarize Lottie vector metadata without executing or rendering it."""
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        return "The sticker uses Lottie vector animation, but its animation data could not be parsed."
    if not isinstance(data, dict):
        return "The sticker uses Lottie vector animation with an unrecognized data structure."

    details = []
    width, height = data.get("w"), data.get("h")
    fps, end_frame = data.get("fr"), data.get("op")
    if isinstance(width, (int, float)) and isinstance(height, (int, float)):
        details.append(f"Canvas: {int(width)}x{int(height)}")
    if isinstance(fps, (int, float)) and isinstance(end_frame, (int, float)) and fps > 0:
        start_frame = data.get("ip", 0)
        if not isinstance(start_frame, (int, float)):
            start_frame = 0
        details.append(f"Duration: {max(0, (end_frame - start_frame) / fps):.2f}s")

    names, text_values, colors = [], [], []

    def walk(value, depth=0):
        if depth > 12 or len(names) + len(text_values) > 100:
            return
        if isinstance(value, dict):
            name = value.get("nm")
            if isinstance(name, str) and name.strip() and name not in names and len(names) < 30:
                names.append(name[:80])
            text_data = value.get("t")
            if isinstance(text_data, dict):
                document = text_data.get("d")
                keyframes = document.get("k", []) if isinstance(document, dict) else []
                for keyframe in keyframes[:8] if isinstance(keyframes, list) else []:
                    text_doc = keyframe.get("s", {}) if isinstance(keyframe, dict) else {}
                    text_value = text_doc.get("t") if isinstance(text_doc, dict) else None
                    if isinstance(text_value, str) and text_value.strip() and text_value not in text_values:
                        text_values.append(text_value[:120])
            color = value.get("c")
            raw = color.get("k") if isinstance(color, dict) else None
            if isinstance(raw, list) and len(raw) >= 3 and all(isinstance(x, (int, float)) for x in raw[:3]):
                rgb = [max(0, min(255, round(x * 255))) for x in raw[:3]]
                hex_color = "#{:02X}{:02X}{:02X}".format(*rgb)
                if hex_color not in colors and len(colors) < 12:
                    colors.append(hex_color)
            for child in value.values():
                walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value[:250]:
                walk(child, depth + 1)

    walk(data.get("layers", []))
    if names:
        details.append("Layer/shape names: " + ", ".join(names[:25]))
    if text_values:
        details.append("Visible text strings: " + " | ".join(text_values[:15]))
    if colors:
        details.append("Vector colors: " + ", ".join(colors))
    if not details:
        details.append("The payload contains vector animation data but no readable labels.")
    return ("Lottie sticker structure (not a rendered image): " + "; ".join(details))[:max_chars]
