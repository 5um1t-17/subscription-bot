"""Shared typography cleanup for Telegram inline keyboard buttons."""

import re
import hashlib
import unicodedata

from telebot.types import InlineKeyboardButton as _TelegramInlineKeyboardButton

_GLOBAL_BUTTON_STYLE = "auto"
_BUTTON_STYLE_OVERRIDES = {}
_INDIVIDUAL_BUTTON_STYLES = {}
_BUTTON_STYLE_CATALOG = {}
_BUTTON_CATALOG_CALLBACK = None

# Telegram custom emoji IDs. Where several designs share a fallback, use the
# first supplied design for automatic button icons.
CUSTOM_BUTTON_EMOJI_IDS = {
    "☠": "6221889985209967747",
    "🎁": "6224328942518542863",
    "⭐": "6224212574674624214",
    "👋": "6224462498821579450",
    "🙋": "6222028867272451005",
    "😓": "6224250585135194803",
    "✔": "6224109272121222524",
    "🌟": "6224332172333949565",
    "👍": "6224251143480941935",
    "🙅": "6221909072044630648",
    "🔥": "6224259668991025791",
    "✅": "6224196374057986699",
    "🚨": "6224387933894354612",
    "👆": "6224073881590701646",
    "🍏": "6224252389021459825",
    "📞": "6221943242804438751",
    "📊": "6224240114004927438",
    "💰": "6224387014771352176",
    "🔔": "6221761819090887073",
    "📣": "6224106351543459663",
    "🥇": "6224399182413702351",
    "🥈": "6224119163430905432",
    "🔒": "6224188660296721123",
    "🔍": "6222063592083039576",
    "🛒": "6224140951799998179",
    "💳": "6224164934897378009",
    "🛡": "6224513742076388019",
    "👤": "6222105571093389816",
}

# Additional designs supplied for the same fallback emoji. Keep them available
# for explicit selection through a button's icon_custom_emoji_id argument.
CUSTOM_BUTTON_EMOJI_ALTERNATIVES = {
    "🎁": ("6222224537392522359", "6224058651636672676"),
    "🌟": ("6224022445062365570", "6224089523861595570", "6222248761008070866"),
    "👆": ("6224360304369738337", "6224509094921773821", "6221732024902755403", "6221892119808714203"),
    "✅": ("6222232264038686862", "6224020344823357132"),
    "📣": ("6224353952113108803",),
}


def set_global_button_style(style):
    """Set the style override applied to every newly-created bot button."""
    global _GLOBAL_BUTTON_STYLE
    if style == "default":
        style = "link"
    if style in ("auto", "success", "primary", "danger", "link"):
        _GLOBAL_BUTTON_STYLE = style


def get_global_button_style():
    return _GLOBAL_BUTTON_STYLE


def set_button_style_overrides(overrides):
    global _BUTTON_STYLE_OVERRIDES
    valid = {"success", "primary", "danger", "link"}
    normalized = {}
    for key, value in (overrides or {}).items():
        if value == "default":
            value = "link"
        if isinstance(key, str) and value in valid:
            normalized[key] = value
    if "dismiss" not in normalized:
        normalized["dismiss"] = normalized.get("close", normalized.get("cancel"))
    normalized.pop("close", None)
    normalized.pop("cancel", None)
    _BUTTON_STYLE_OVERRIDES = {key: value for key, value in normalized.items() if value}


def get_button_style_override(category):
    return _BUTTON_STYLE_OVERRIDES.get(category)


def set_individual_button_styles(styles):
    global _INDIVIDUAL_BUTTON_STYLES
    valid = {"success", "primary", "danger", "link"}
    normalized = {}
    for key, value in (styles or {}).items():
        if value == "default":
            value = "link"
        if isinstance(key, str) and value in valid:
            normalized[key] = value
    _INDIVIDUAL_BUTTON_STYLES = normalized


def get_individual_button_style(button_id):
    return _INDIVIDUAL_BUTTON_STYLES.get(button_id)


def set_button_style_catalog(entries):
    global _BUTTON_STYLE_CATALOG
    _BUTTON_STYLE_CATALOG = {
        key: value for key, value in (entries or {}).items()
        if isinstance(key, str) and isinstance(value, dict) and value.get("label")
    }


def get_button_style_catalog():
    return [dict(key=key, **entry) for key, entry in sorted(
        _BUTTON_STYLE_CATALOG.items(), key=lambda item: item[1].get("label", "").casefold()
    )]


def set_button_catalog_callback(callback):
    global _BUTTON_CATALOG_CALLBACK
    _BUTTON_CATALOG_CALLBACK = callback


def _register_button_in_catalog(text, callback_data):
    callback = str(callback_data or "")
    if callback.startswith(("buttonglobal", "buttoncat", "buttonitem", "setbuttonitem")):
        return None
    category = _button_style_category(text, callback_data)
    if category == "dismiss":
        return None
    label = _clean_button_label(text)
    if not isinstance(label, str) or not label.strip():
        return None
    normalized = unicodedata.normalize("NFKC", str(text or "")).casefold().strip()
    while normalized and unicodedata.category(normalized[0]) in ("Mn", "Cf", "Sk", "So"):
        normalized = normalized[1:].lstrip()
    normalized = re.sub(r"\(\s*\d+\s*\)", "", normalized)
    normalized = re.sub(r"[₹$]\s*[\d,]+", " {price}", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if not normalized:
        normalized = callback or label.casefold()
    callback_key = callback
    for dynamic_prefix in (
        "browse_", "freebrowse_", "manage_", "cartadd_", "trialclaim_", "obuy_",
        "coutpaid_", "obpaid_", "coutcancel_", "obcancel_", "setchstyle_",
    ):
        if callback.startswith(dynamic_prefix):
            callback_key = dynamic_prefix.rstrip("_")
            break
    identity = f"{normalized}\0{callback_key}"
    button_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    if button_id not in _BUTTON_STYLE_CATALOG:
        entry = {"label": label[:80], "category": category, "action": callback_key[:40]}
        _BUTTON_STYLE_CATALOG[button_id] = entry
        if _BUTTON_CATALOG_CALLBACK:
            try:
                _BUTTON_CATALOG_CALLBACK(button_id, entry)
            except Exception:
                pass
    return button_id


def _button_style_category(text, callback_data=None):
    callback = str(callback_data or "").casefold()
    normalized = unicodedata.normalize("NFKC", str(text or "")).casefold()
    if callback == "cart_view" and re.search(r"\b(cancel|close|reject)\b", normalized):
        return "dismiss"
    if callback == "main_channels":
        return "premium_groups"
    if callback in ("main_obundles", "main_offers"):
        return "offers"
    if callback == "main_free_groups":
        return "free_groups"
    if callback.startswith(("browse_", "freebrowse_", "manage_")):
        return "channel"
    if callback.startswith("obuy_"):
        return "offers"
    if callback.startswith("trialclaim_"):
        return "trial"
    if callback == "cart_view":
        return "cart"
    if callback.startswith("cartadd_"):
        return "plan"
    if callback == "cart_checkout" or callback.startswith("buypaid_"):
        return "checkout"
    if callback.startswith(("coutpaid_", "obpaid_")):
        return "paid"
    if callback in ("main_menu_back", "admin_home"):
        return "home"
    if callback == "ui_close" or "close" in callback:
        return "dismiss"
    if "cancel" in callback or "reject" in callback:
        return "dismiss"
    if callback.startswith(("back",)) or callback == "cart_browse":
        return "back"
    if "view cart" in normalized or normalized.strip() == "cart":
        return "cart"
    if "i have paid" in normalized or "payment sent" in normalized:
        return "paid"
    if "free trial" in normalized or "trial" in normalized:
        return "trial"
    if "premium groups" in normalized:
        return "premium_groups"
    if "free groups" in normalized:
        return "free_groups"
    if "offer" in normalized:
        return "offers"
    if "contact" in normalized:
        return "contact"
    if "checkout" in normalized or "pay" in normalized or "purchase" in normalized:
        return "checkout"
    if "join" in normalized:
        return "join"
    if "close" in normalized or "cancel" in normalized or "reject" in normalized:
        return "dismiss"
    if "home" in normalized:
        return "home"
    if "back" in normalized or "previous" in normalized:
        return "back"
    if "channel" in normalized or "group" in normalized:
        return "channel"
    if callback.startswith("admin_"):
        return "admin"
    if callback or text:
        return "admin" if callback.startswith("admin_") else "other"
    return "other"


def _clean_button_label(text):
    if not isinstance(text, str):
        return text

    # Convert legacy decorative alphabets to plain text first, then apply one
    # consistent regular sans-serif Unicode style to button labels. Preserve
    # compact tags such as ⁽ⱽᴵᴾ⁾ because NFKC expands their superscript letters.
    small_tags = {}

    def protect_small_tag(match):
        marker = chr(0xE000 + len(small_tags))
        small_tags[marker] = match.group(0)
        return marker

    label = re.sub(r"⁽[^⁾]*⁾(?:˖✧)?", protect_small_tag, text.strip())
    label = unicodedata.normalize("NFKC", label).strip()
    if label in ("◀", "◀️", "⬅", "⬅️"):
        return f"◀️ {_to_sans_serif('Previous')}"
    if label in ("▶", "▶️", "➡", "➡️"):
        return f"▶️ {_to_sans_serif('Next')}"

    # Replace any existing decorative prefix with one consistent icon selected
    # from the button's purpose.
    was_checked = label.startswith("✓ ")
    if was_checked:
        label = label[2:].lstrip()
    while label and unicodedata.category(label[0]) in ("Mn", "Cf", "Sk", "So"):
        label = label[1:]
    label = label.lstrip()
    if not label:
        return text

    lowered = label.casefold()
    if re.match(
        r"^(?:\d+[dhm](?:\s+\d+[dhm])*|lifetime(?:\s+♾️)?)\s*[—-]\s*₹\s*\d+$",
        lowered,
    ):
        return _to_sans_serif(label)
    if re.match(r"^\d+\.\s*", label):
        styled_label = _to_sans_serif(label)
        for marker, tag in small_tags.items():
            styled_label = styled_label.replace(marker, tag)
        return styled_label
    if lowered == "offers":
        return "🎁 𝒪𝒻𝒻𝑒𝓇𝓈"
    if "premium groups" in lowered:
        icon = "🔹"
    elif "free groups" in lowered:
        icon = "✨"
    elif "approved payment" in lowered:
        icon = "✅"
    elif "force join" in lowered:
        icon = "⚙️"
    elif "pending payment" in lowered or "notify" in lowered or "notification" in lowered:
        icon = "🔔"
    elif "dashboard" in lowered or "stats" in lowered:
        icon = "📊"
    elif "admin panel" in lowered:
        icon = "⚙️"
    elif "manage channel" in lowered or "manage channels" in lowered:
        icon = "🗂️"
    elif "contact" in lowered:
        icon = "💬"
    elif "home" in lowered:
        icon = "🏠"
    elif "have paid" in lowered:
        icon = "✓"
    elif "close" in lowered or "cancel" in lowered or "reject" in lowered:
        icon = "✖️"
    elif "back" in lowered or "previous" in lowered or lowered.startswith("prev"):
        icon = "↩️"
    elif "next" in lowered:
        icon = "➡️"
    elif "checkout" in lowered or "payment" in lowered or "pay" in lowered or "purchase" in lowered:
        icon = "💳"
    elif "cart" in lowered:
        icon = "🛒"
    elif "join" in lowered:
        icon = "🔗"
    elif "delete" in lowered or "remove" in lowered:
        icon = "🗑️"
    elif "edit" in lowered or "rename" in lowered:
        icon = "✏️"
    elif "save" in lowered or "confirm" in lowered or "approve" in lowered or "continue" in lowered:
        icon = "✅"
    elif "caption" in lowered:
        icon = "📝"
    elif "add" in lowered or "create" in lowered:
        icon = "➕"
    elif "search" in lowered:
        icon = "🔍"
    elif "broadcast" in lowered:
        icon = "📣"
    elif "refresh" in lowered or "retry" in lowered:
        icon = "🔄"
    elif "trial" in lowered:
        icon = "🎟️"
    elif "free" in lowered or "offer" in lowered:
        icon = "🎁"
    elif "channel" in lowered or "group" in lowered:
        icon = "🔹"
    elif label[:1].isdigit() and ". " in label:
        icon = "🔹"
    elif re.fullmatch(r"\d+\s*/\s*\d+", label):
        icon = ""
    else:
        icon = "🔹"

    styled_label = _to_sans_serif(label)
    for marker, tag in small_tags.items():
        styled_label = styled_label.replace(marker, tag)
    return f"{icon} {styled_label}" if icon else styled_label


def _to_sans_serif(text):
    """Use the regular (non-bold) mathematical sans-serif Unicode alphabet."""
    styled = []
    for char in text:
        codepoint = ord(char)
        if "A" <= char <= "Z":
            codepoint = 0x1D5A0 + codepoint - ord("A")
        elif "a" <= char <= "z":
            codepoint = 0x1D5BA + codepoint - ord("a")
        elif "0" <= char <= "9":
            codepoint = 0x1D7E2 + codepoint - ord("0")
        styled.append(chr(codepoint))
    return "".join(styled)


def InlineKeyboardButton(text=None, *args, **kwargs):
    """Build a Telegram button with consistent regular sans-serif lettering."""
    source_text = kwargs.get("text") if text is None else text
    category = _button_style_category(source_text, kwargs.get("callback_data"))
    button_id = _register_button_in_catalog(source_text, kwargs.get("callback_data"))
    selected_style = _INDIVIDUAL_BUTTON_STYLES.get(
        button_id, _BUTTON_STYLE_OVERRIDES.get(category, _GLOBAL_BUTTON_STYLE)
    )
    rich_style = None
    if selected_style in ("default", "link"):
        kwargs["style"] = None
        rich_style = "link"
    elif selected_style in ("success", "primary", "danger"):
        kwargs["style"] = selected_style
        rich_style = selected_style
    elif isinstance(source_text, str):
        normalized_text = unicodedata.normalize("NFKC", source_text).casefold()
        if re.search(r"\b(cancel|close)\b", normalized_text):
            kwargs["style"] = "success"
    if text is None and "text" in kwargs:
        kwargs["text"] = _clean_button_label(kwargs["text"])
    else:
        text = _clean_button_label(text)
    # Apply the icon after label cleanup so its regular fallback is not doubled.
    if isinstance(text, str) and not kwargs.get("icon_custom_emoji_id"):
        icon = text[:1]
        emoji_id = CUSTOM_BUTTON_EMOJI_IDS.get(icon)
        remainder = text[1:].lstrip("\ufe0f").lstrip()
        if emoji_id and remainder:
            kwargs["icon_custom_emoji_id"] = emoji_id
            kwargs["_custom_icon_fallback"] = icon
    fallback_icon = kwargs.pop("_custom_icon_fallback", None)
    if fallback_icon:
        text = remainder
    button = _TelegramInlineKeyboardButton(text, *args, **kwargs)
    if fallback_icon:
        button._custom_icon_fallback = fallback_icon
    if button_id:
        button._style_catalog_id = button_id
    if rich_style:
        button._rich_style_override = rich_style
    return button
