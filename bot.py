# -*- coding: utf-8 -*-
import os
import random
import re
import time
import io
import secrets
import traceback
import math
import unicodedata
import copy
from html import escape
from html.parser import HTMLParser
import telebot
try:
    import segno
except ImportError:
    segno = None
try:
    import qrcode
except ImportError:
    qrcode = None
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove, KeyboardButton, BotCommand, BotCommandScopeChat, BotCommandScopeDefault, BotCommandScopeChatAdministrators, InputFile, InputMediaPhoto, InputMediaVideo, InputMediaAudio, InputMediaDocument
try:
    from telebot.types import (
        InputRichMessage, InputRichMessageMedia, ReplyParameters,
        LinkPreviewOptions,
    )
except ImportError:
    # Keep the bot bootable on hosts that haven't refreshed dependencies yet.
    InputRichMessage = None
    InputRichMessageMedia = None
    ReplyParameters = None
    LinkPreviewOptions = None
from telebot.handler_backends import BaseMiddleware, CancelUpdate, ContinueHandling
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from bson import ObjectId
from datetime import datetime, timedelta, timezone
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask
from threading import Thread, Timer, RLock, local
from queue import Queue
from main.database import (
    approved_payments_col, carts_col, channels_col, chat_members_col, client,
    counters_col, db, expired_subs_col, fj_block_messages_col, fj_pending_requests_col,
    free_trial_claims_col, free_trial_claims_history_col, free_trials_col,
    group_chat_settings_col,
    offer_bundles_col, payment_reply_routes_col, payments_col, pending_checkouts_col,
    pending_offer_bundle_checkouts_col, pending_reactions_col,
    scheduled_broadcasts_col, seen_users_col, settings_col, tracked_chats_col,
    users_col, waitlist_col,
)
from main import config as bot_config
from main.config import (
    ADMIN_ID, ADMIN_USER_IDS, BOT_TOKEN, CONFIGURED_ADMIN_ID, CONTACT_USERNAME,
    MONGO_URI, UPI_ID, _admin_request_context, contact_admin_url,
    current_admin_id, is_admin_user_id,
)
from main.ui import (
    InlineKeyboardButton, _to_sans_serif, get_button_style_catalog, get_button_style_override,
    get_global_button_style, get_individual_button_style,
    set_button_catalog_callback, set_button_style_catalog,
    set_button_style_overrides, set_global_button_style,
    set_individual_button_styles,
)

free_join_admin_notices_col = db["free_join_admin_notices"]
access_invites_col = db["access_invites"]

def _normalize_button_style_overrides(overrides):
    normalized = dict(overrides or {})
    if "dismiss" not in normalized:
        normalized["dismiss"] = normalized.get("close", normalized.get("cancel"))
    normalized.pop("close", None)
    normalized.pop("cancel", None)
    if normalized.get("dismiss") == "default":
        normalized["dismiss"] = "link"
    return {key: value for key, value in normalized.items() if value}

def _persist_button_catalog_entry(button_id, entry):
    settings_col.update_one(
        {"_id": "global_button_style"},
        {"$set": {f"catalog.{button_id}": entry}},
        upsert=True,
    )

set_button_catalog_callback(_persist_button_catalog_entry)
try:
    _saved_global_button_style = settings_col.find_one({"_id": "global_button_style"}) or {}
    set_global_button_style(_saved_global_button_style.get("style", "auto"))
    _saved_button_overrides = _normalize_button_style_overrides(_saved_global_button_style.get("overrides", {}))
    set_button_style_overrides(_saved_button_overrides)
    set_individual_button_styles(_saved_global_button_style.get("button_overrides", {}))
    set_button_style_catalog(_saved_global_button_style.get("catalog", {}))
    if _saved_button_overrides != (_saved_global_button_style.get("overrides") or {}):
        settings_col.update_one(
            {"_id": "global_button_style"},
            {"$set": {"overrides": _saved_button_overrides}},
        )
except Exception:
    set_global_button_style("auto")
    set_button_style_overrides({})

# Telegram's built-in identity when a group admin posts with "Remain anonymous" on.
GROUP_ANONYMOUS_BOT_ID = 1087968824

# --- RENDER KEEP-ALIVE SERVER ---
app = Flask('')
bot_runtime_state = {
    "polling": "not_started",
    "last_update_at": None,
    "last_update_type": None,
    "last_command": None,
}
bot_runtime_lock = RLock()

@app.route('/')
def home():
    with bot_runtime_lock:
        state = dict(bot_runtime_state)
    return (
        "Bot web process is running. "
        f"Telegram polling: {state['polling']}. "
        f"Last update: {state['last_update_at'] or 'none received since startup'} "
        f"({state['last_update_type'] or 'none'}). "
        f"Last command: {state['last_command'] or 'none'}."
    )

def run_web():
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port)

def keep_alive():
    Thread(target=run_web).start()

# Emoji pool used to give each channel button a random face — picked fresh every time
# the channel list is rendered so the list feels lively and each entry looks distinct.
FACE_EMOJIS = [
   # "🔥", "⚡", "💋", "❤‍🔥",
   # "😀", "😂", "🤣", "😎", "🤩", "😘", "🥳", "😜", "🤪", "😈",
   # "👻", "💀", "👽", "🐱",
   # "🦊", "🐷",
   # "🍌", "🍓", "🍾", "😈", "😇", "😨", "❤", "🥰"
]

# All Telegram-supported reaction emojis (Bot API 7.x) — used to auto-react to every incoming message.
# Telegram only accepts reactions from this specific set; arbitrary Unicode will be rejected.
# NOTE: the previous version of this list mixed in ~100 emoji that are NOT on Telegram's allowed
# reaction set (hearts, weather, food, animal emoji that look similar but aren't accepted). Every
# time one of those got randomly picked, set_message_reaction failed with REACTION_INVALID — a real,
# silent cause of missed reactions this whole time. This list is Telegram's actual valid set only.
REACT_EMOJIS = [

    
    "🔥", "⚡",  "💋", "❤‍🔥", 

  
 #  "🥰", "👏", "😁", "🤔", "🤯", "😱","👍", "❤", "🤩", 
 #  "🤬", "😢", "🎉",  "🙏", "👌", "🕊","🌭",  "😈", "😘", 
 #  "🥱", "🥴", "😍", "🐳", "🌚", "💯", "🤣", "🍌", "🍾",
 #  "🏆", "💔", "🤨", "😐", "🍓", "🖕", "🗿", "😨", "🤷",
 #  "😴", "😭", "🤓", "👻", "👨‍💻", "👀", "🎃", "🙈", "😇",
 #  "🤝", "✍", "🤗", "🫡", "🎅", "🎄", "☃", "💅", "🤪", 
 #  "🆒", "💘", "🙉", "🦄", "💊", "🙊", "😎", "👾","🤷‍♂","🤷‍♀",

]

class _BotExceptionLogger(telebot.ExceptionHandler):
    """telebot's default behavior for an exception raised inside a middleware or
    handler is to log it via logger.debug(), which is invisible in production unless
    debug-level logging is explicitly enabled — the update is then silently abandoned.
    This makes those failures actually show up in the console/Render logs instead of
    disappearing with zero trace (which is exactly how a message could fail to get an
    auto-reaction with nothing showing up in the logs)."""
    def handle(self, exception):
        print(f"[bot] unhandled exception in a handler/middleware: {exception}")
        traceback.print_exc()
        return True  # mark as handled so telebot doesn't also raise it elsewhere

# num_threads defaults to 2 — that's ONE shared pool of 2 threads processing every
# incoming update (messages, callbacks, everything) for the whole bot. A burst like
# forwarding 20 messages at once bottlenecks through just those 2 threads alongside
# whatever else the bot is doing at that moment. Raised to give bursts real headroom.
bot = telebot.TeleBot(BOT_TOKEN, use_class_middlewares=True, num_threads=16,
                      exception_handler=_BotExceptionLogger())

class AdminRequestContextMiddleware(BaseMiddleware):
    """Keep admin prompt/reply flows attached to the admin who opened them."""
    def __init__(self):
        self.update_types = ['message', 'edited_message', 'callback_query']

    def pre_process(self, update, data):
        _admin_request_context.user_id = None
        update_type = (
            'callback_query' if hasattr(update, 'data') and hasattr(update, 'id') else
            'edited_message' if getattr(update, 'edit_date', None) is not None else
            'message'
        )
        command = None
        update_text = getattr(update, 'text', None)
        if isinstance(update_text, str) and update_text.startswith('/'):
            command = update_text.split(None, 1)[0].split('@', 1)[0]
        with bot_runtime_lock:
            bot_runtime_state['last_update_at'] = datetime.now(timezone.utc).isoformat()
            bot_runtime_state['last_update_type'] = update_type
            bot_runtime_state['last_command'] = command
        if command:
            print(f"[updates] received command {command}", flush=True)
        user = getattr(update, 'from_user', None)
        if user and is_admin_user_id(user.id):
            _admin_request_context.user_id = user.id

    def post_process(self, message, data, exception):
        pass

bot.setup_middleware(AdminRequestContextMiddleware())

# --- AUTO-REACT QUEUE SYSTEM ---
# One queue + one worker thread PER CHAT (spawned lazily, exits when idle) instead of a
# single bot-wide queue/worker. Telegram enforces its own reaction rate limit of roughly
# 1 reaction/sec PER CHAT — nothing in this code can send faster than that for a single
# chat. What a single global worker DID get wrong: a burst in one chat (e.g. 100 messages
# sent/forwarded back-to-back) would occupy the one worker thread and delay/starve
# reactions for every OTHER chat talking to the bot at the same time. Per-chat queues fix
# that part.
#
# REACTION_BACKLOG_CAP: if set to an int, once a chat's backlog passes that size the
# worker skips the oldest queued reactions and jumps to the most recent ones (useful if
# you'd rather the bot stay "caught up" than slowly react to a burst from minutes ago).
# Set to None (default) to react to EVERY queued message, no skipping — a 100-message
# burst will all get reacted to, just paced out at ~1/sec by Telegram's own limit, so the
# last ones will land roughly 1.5-2 minutes after the first. Note the queue is in-memory:
# if the process restarts mid-burst, whatever's still queued at that moment is lost.
REACTION_BACKLOG_CAP = None

# --- AUTO-REACT QUEUE SYSTEM ---
# One queue + one worker thread PER CHAT (spawned lazily, exits when idle) instead of a
# single bot-wide queue/worker. Telegram enforces its own reaction rate limit of roughly
# 1 reaction/sec PER CHAT — nothing in this code can send faster than that for a single
# chat. What a single global worker DID get wrong: a burst in one chat (e.g. 100 messages
# sent/forwarded back-to-back) would occupy the one worker thread and delay/starve
# reactions for every OTHER chat talking to the bot at the same time. Per-chat queues fix
# that part.
#
# REACTION_BACKLOG_CAP: if set to an int, once a chat's backlog passes that size the
# worker skips the oldest queued reactions and jumps to the most recent ones (useful if
# you'd rather the bot stay "caught up" than slowly react to a burst from minutes ago).
# Set to None (default) to react to EVERY queued message, no skipping — a 100-message
# burst will all get reacted to, just paced out at ~1/sec by Telegram's own limit, so the
# last ones will land roughly 1.5-2 minutes after the first. Note the queue is in-memory
# (backed by MongoDB, see below) so a mid-burst restart is recovered on startup.
REACTION_BACKLOG_CAP = None

# Every failure is retried, not just 429s — a bare network hiccup, or Telegram briefly
# not being ready to accept a reaction on a message that was JUST sent a moment ago
# (a real, observed transient condition), used to be treated as a permanent failure and
# silently dropped on the very first try. Now anything gets up to this many attempts
# before the bot actually gives up and logs it.
#
# Telegram doesn't just throttle reactions at a flat rate — during a burst it escalates
# the retry_after it hands back the more you exceed the limit (e.g. 2s, then 4s, then
# 8s...). A low attempt cap can get exhausted by that escalation alone during a big
# forward, even though every individual wait was honored correctly. Since each chat has
# its own isolated queue/worker, a high cap here costs nothing but patience for that one
# chat — it doesn't block or slow down anything else.
REACTION_MAX_ATTEMPTS = 25
REACTION_RETRY_DELAY = 1.5  # base delay (seconds) between retries for non-429 errors

reaction_queues = {}       # chat_id -> Queue
import threading as _threading
_reaction_queues_lock = _threading.Lock()

_last_reaction_by_chat = {}
_reaction_emoji_lock = _threading.Lock()

# Telegram delivers every item in a media album as a separate message update.
# Remember album IDs briefly so the album produces only one auto-reaction.
_reacted_media_groups = {}
_media_group_reaction_lock = _threading.Lock()
MEDIA_GROUP_REACTION_DEDUPE_SECONDS = 600

def queue_message_reaction(message):
    """Queue one reaction per ordinary message, or one per media album."""
    chat_id = getattr(getattr(message, 'chat', None), 'id', None)
    message_id = getattr(message, 'message_id', None)
    if chat_id is None or message_id is None:
        return False

    media_group_id = getattr(message, 'media_group_id', None)
    group_key = None
    if media_group_id:
        now = time.monotonic()
        group_key = (chat_id, str(media_group_id))
        with _media_group_reaction_lock:
            expired = [key for key, expiry in _reacted_media_groups.items() if expiry <= now]
            for key in expired:
                _reacted_media_groups.pop(key, None)
            if group_key in _reacted_media_groups:
                return False
            _reacted_media_groups[group_key] = now + MEDIA_GROUP_REACTION_DEDUPE_SECONDS

    try:
        queue_reaction(chat_id, message_id)
    except Exception:
        if group_key is not None:
            with _media_group_reaction_lock:
                _reacted_media_groups.pop(group_key, None)
        raise
    return True

def _pick_next_reaction_emoji(chat_id):
    """Picks an emoji from REACT_EMOJIS ensuring that the chosen emoji cannot be the same
    as the one used in the immediately preceding message in this chat."""
    with _reaction_emoji_lock:
        prev = _last_reaction_by_chat.get(chat_id)
        candidates = [e for e in REACT_EMOJIS if e != prev]
        if not candidates:
            candidates = REACT_EMOJIS
        chosen = random.choice(candidates)
        _last_reaction_by_chat[chat_id] = chosen
        return chosen

def _requeue_or_giveup(q, chat_id, message_id, attempt, delay, error=None):
    """Shared retry logic for both 429s and any other error. Keeps retrying (paced by
    `delay`) up to REACTION_MAX_ATTEMPTS before finally giving up and logging it clearly,
    so a real permanent failure is at least visible instead of just looking like a miss."""
    if attempt < REACTION_MAX_ATTEMPTS:
        time.sleep(delay)
        q.put((message_id, attempt + 1))
    else:
        print(f"[auto-react] giving up on chat {chat_id} message {message_id} "
              f"after {attempt} attempts" + (f": {error}" if error else ""))
        _clear_pending_reaction(chat_id, message_id)

def _reaction_worker_for_chat(chat_id):
    q = reaction_queues[chat_id]
    while True:
        try:
            message_id, attempt = q.get(timeout=5)
        except Exception:
            # Queue empty for 5s straight -> retire this chat's worker thread instead of
            # leaving idle threads around forever. The empty-check-and-remove happens
            # under the SAME lock that queue_reaction() uses for its put(), so a message
            # arriving at this exact instant can never be silently orphaned: either this
            # thread sees it and stays alive, or queue_reaction() finds the entry already
            # gone and spins up a fresh worker for it.
            with _reaction_queues_lock:
                if q.empty():
                    reaction_queues.pop(chat_id, None)
                    return
            continue

        # Optional stale-backlog trim — disabled by default (REACTION_BACKLOG_CAP=None)
        # so nothing is skipped and every queued message gets a reaction.
        if REACTION_BACKLOG_CAP is not None and q.qsize() > REACTION_BACKLOG_CAP:
            skipped = 0
            while q.qsize() > 1:
                try:
                    q.get_nowait()
                    q.task_done()
                    skipped += 1
                except Exception:
                    break
            if skipped:
                print(f"[auto-react] chat {chat_id}: skipped {skipped} stale queued reaction(s) after a burst")

        try:
            emoji = _pick_next_reaction_emoji(chat_id)
            bot.set_message_reaction(
                chat_id,
                message_id,
                reaction=[telebot.types.ReactionTypeEmoji(emoji)],
                is_big=False
            )
        except telebot.apihelper.ApiTelegramException as e:
            if e.error_code == 429:
                retry_after = 2
                try:
                    if hasattr(e, 'result_json') and e.result_json and 'parameters' in e.result_json:
                        retry_after = e.result_json['parameters'].get('retry_after', 2)
                except Exception:
                    pass
                _requeue_or_giveup(q, chat_id, message_id, attempt, delay=max(0.5, retry_after), error=e)
            else:
                # Previously dropped after a single try — now retried like everything
                # else, since plenty of these (e.g. a message not yet reactable a split
                # second after being sent) are transient, not permanent.
                _requeue_or_giveup(q, chat_id, message_id, attempt, delay=REACTION_RETRY_DELAY, error=e)
        except Exception as e:
            _requeue_or_giveup(q, chat_id, message_id, attempt, delay=REACTION_RETRY_DELAY, error=e)
        else:
            _clear_pending_reaction(chat_id, message_id)
        finally:
            q.task_done()

def _persist_pending_reaction(chat_id, message_id):
    """Durably record a queued-but-not-yet-sent reaction so it survives a process
    restart (Render redeploy, crash, etc.) mid-burst. Upsert makes re-queuing the
    same message (e.g. during startup replay) a safe no-op rather than a duplicate."""
    try:
        pending_reactions_col.update_one(
            {"chat_id": chat_id, "message_id": message_id},
            {"$set": {"chat_id": chat_id, "message_id": message_id, "queued_at": datetime.now()}},
            upsert=True
        )
    except Exception:
        pass

def _clear_pending_reaction(chat_id, message_id):
    """Remove the durable record once a reaction is sent (or permanently given up on)."""
    try:
        pending_reactions_col.delete_one({"chat_id": chat_id, "message_id": message_id})
    except Exception:
        pass

def _enqueue_reaction_in_memory(chat_id, message_id):
    """Queue an already-persisted reaction without repeating its MongoDB upsert."""
    with _reaction_queues_lock:
        q = reaction_queues.get(chat_id)
        if q is None:
            q = Queue()
            reaction_queues[chat_id] = q
            Thread(target=_reaction_worker_for_chat, args=(chat_id,), daemon=True).start()
        q.put((message_id, 0))

def resume_pending_reactions():
    """Restore persisted reactions incrementally without materializing the full table."""
    try:
        docs = pending_reactions_col.find(
            {}, {"chat_id": 1, "message_id": 1}
        ).batch_size(500)
    except Exception as e:
        print(f"[auto-react] could not read pending reactions on startup: {e}")
        return
    resumed = 0
    try:
        for doc in docs:
            try:
                chat_id, message_id = doc.get('chat_id'), doc.get('message_id')
                if chat_id is None or message_id is None:
                    continue
                _enqueue_reaction_in_memory(chat_id, message_id)
                resumed += 1
                if resumed % 1000 == 0:
                    print(f"[auto-react] restored {resumed} pending reactions", flush=True)
            except Exception:
                continue
    except Exception as e:
        print(f"[auto-react] pending reaction restore stopped after {resumed} item(s): {e}", flush=True)
    finally:
        try:
            docs.close()
        except Exception:
            pass
    print(f"[auto-react] resumed {resumed} pending reaction(s) left over from before restart", flush=True)

def queue_reaction(chat_id, message_id):
    """Queue a message for an auto-reaction, starting a worker thread for this chat
    if one isn't already running. Also persisted to MongoDB so it survives a restart.
    The put() happens under the same lock used to decide whether a worker retires, so
    a message can never land in an orphaned queue with nobody left to process it."""
    _persist_pending_reaction(chat_id, message_id)
    with _reaction_queues_lock:
        q = reaction_queues.get(chat_id)
        if q is None:
            q = Queue()
            reaction_queues[chat_id] = q
            Thread(target=_reaction_worker_for_chat, args=(chat_id,), daemon=True).start()
        q.put((message_id, 0))

class AutoReactMiddleware(BaseMiddleware):
    def __init__(self):
        self.update_types = ['message', 'channel_post']

    def pre_process(self, message, data):
        # telebot itself calls middleware.pre_process() with NO surrounding try/except —
        # if anything below raises, telebot's worker pool catches it internally, logs it
        # at DEBUG level only (invisible in normal logs), and just abandons this one
        # update. That's exactly how a message could miss its reaction with nothing
        # showing up anywhere. This top-level try/except guarantees visibility, and
        # still attempts the reaction as a fallback even if something else here fails.
        try:
            self._pre_process(message, data)
        except Exception as e:
            print(f"[auto-react] pre_process error for chat {getattr(getattr(message, 'chat', None), 'id', '?')} "
                  f"message {getattr(message, 'message_id', '?')}: {e}")
            try:
                queue_message_reaction(message)
            except Exception:
                pass

    def _pre_process(self, message, data):
        if message.from_user:
            try:
                if bot.user and message.from_user.id == bot.user.id:
                    return
            except Exception:
                pass

        is_anon_admin = (
            getattr(message, 'sender_chat', None) is not None or
            (message.from_user and message.from_user.id == GROUP_ANONYMOUS_BOT_ID) or
            message.from_user is None
        )

        # Track human members in groups/channels (Bot API cannot list all members).
        try:
            if (
                getattr(message, 'chat', None)
                and message.chat.type in ('group', 'supergroup', 'channel')
                and message.from_user
                and not message.from_user.is_bot
            ):
                track_chat_member(
                    message.chat.id,
                    message.from_user.id,
                    getattr(message.from_user, 'username', None),
                    getattr(message.from_user, 'first_name', None),
                )
        except Exception:
            pass

        if message.from_user and message.from_user.is_bot and not is_anon_admin:
            return

        # --- Per-group emoji reaction toggle check ---
        # is_emoji_react_enabled is defined later in this module but that's fine
        # because this method is only called at runtime, not at class definition time.
        try:
            chat = getattr(message, 'chat', None)
            if chat and chat.type in ('group', 'supergroup'):
                if not is_emoji_react_enabled(chat.id):
                    return  # emoji reactions disabled for this group
        except Exception:
            pass  # fail-open: react anyway if the check itself errors

        queue_message_reaction(message)

    def post_process(self, message, data, exception):
        pass

bot.setup_middleware(AutoReactMiddleware())

def adopt_existing_channel_owner():
    """Keep existing channel data under its original owner when ADMIN_ID changes."""
    global ADMIN_ID
    try:
        owners = list(channels_col.aggregate([
            {"$match": {"admin_id": {"$type": "number"}}},
            {"$group": {"_id": "$admin_id", "channel_count": {"$sum": 1}}},
            {"$sort": {"channel_count": -1}},
        ]))
    except Exception as e:
        print(f"[admin-config] couldn't inspect channel owners; keeping configured ADMIN_ID: {e}")
        return
    if not owners:
        if CONFIGURED_ADMIN_ID:
            ADMIN_USER_IDS.add(CONFIGURED_ADMIN_ID)
        return

    top_count = owners[0].get('channel_count', 0)
    top_owner_ids = [int(doc['_id']) for doc in owners if doc.get('channel_count') == top_count]
    data_owner = CONFIGURED_ADMIN_ID if CONFIGURED_ADMIN_ID in top_owner_ids else top_owner_ids[0]
    if ADMIN_ID and ADMIN_ID != data_owner:
        print(f"[admin-config] preserving existing channel owner {data_owner}; configured ID {ADMIN_ID} remains an authorized admin")
    ADMIN_USER_IDS.add(ADMIN_ID) if ADMIN_ID else None
    ADMIN_ID = data_owner
    bot_config.ADMIN_ID = data_owner
    ADMIN_USER_IDS.add(data_owner)

def get_menu_image_file_id():
    """Returns the Telegram file_id of the admin-set main menu image, or None if not set."""
    doc = settings_col.find_one({"_id": "menu_image"})
    return doc.get("file_id") if doc else None

def set_menu_image_file_id(file_id):
    settings_col.update_one({"_id": "menu_image"}, {"$set": {"file_id": file_id}}, upsert=True)

def clear_menu_image():
    settings_col.delete_one({"_id": "menu_image"})

# =====================================================================
# FORCE JOIN — mandatory channel membership gate
# ---------------------------------------------------------------------
# Admin-configurable (no code changes or restarts needed): the admin can
# enable/disable the gate and point it at any Telegram channel. When enabled,
# every user is checked BEFORE any handler runs (see ForceJoinMiddleware
# below), so a user who hasn't joined the configured channel cannot reach the
# bot via /start, any other command, a menu button, or a callback.
#
# The check is FAIL-OPEN on API/config errors: an invalid channel, the bot not
# being in the channel, or a transient Telegram hiccup never locks every user
# out permanently. The admin panel surfaces such problems via the Verify button.
#
# Settings are stored in settings_col under _id "force_join" so changes made
# by the admin take effect immediately — no restart required.
# =====================================================================

FJ_SETTINGS_ID = "force_join"
FJ_MSG_TEXT = "<i>Hey <a href='tg://user?id={user_id}'>{username}</a> </i>👋\n\nJoin the channels below to unlock access 🚀"
FJ_BTN_JOIN = "Join Channel"
FJ_CB_RETRY = "fj_retry"
FJ_CB_JOIN = "fj_join"
FJ_BLOCK_COOLDOWN_SECONDS = 4   # don't re-send the block screen on every keystroke
_fj_last_block = {}             # user_id -> time.monotonic() of the last block screen
_fj_block_messages = {}          # user_id -> [(chat_id, message_id), ...]
_fj_continue_sent_users = set()
_fj_completion_lock = RLock()

def _fj_send_continue_once(chat_id, user):
    """Replace the Force Join gate with one Continue prompt after all channels pass."""
    user_id = user.id
    with _fj_completion_lock:
        if user_id in _fj_continue_sent_users:
            return None
        if not _fj_clear_block_messages(user_id):
            return None
        # Claim before sending: join-request and membership updates can arrive
        # concurrently for auto-approved requests.
        _fj_continue_sent_users.add(user_id)

    markup = InlineKeyboardMarkup().add(
        InlineKeyboardButton("✅ Continue", callback_data=FJ_CB_RETRY)
    )
    try:
        return bot.send_message(
            chat_id,
            "✅ All required join requests are submitted. Tap Continue to open the bot.",
            reply_markup=markup,
            vanish_delay=None,
        )
    except Exception as e:
        with _fj_completion_lock:
            _fj_continue_sent_users.discard(user_id)
        print(f"[force-join] continue message failed user={user_id}: {e}", flush=True)
        return None

def get_force_join_settings():
    """Read the current Force Join config from settings_col (fail-safe defaults).
    Supports both legacy single-channel format and new multi-channel format."""
    doc = settings_col.find_one({"_id": FJ_SETTINGS_ID})
    if not doc:
        return {"enabled": False, "channels": [], "image_file_id": None, "auto_approve": False}
    legacy_auto_approve = bool(doc.get("auto_approve", False))
    
    # Backward compatibility: convert legacy single-channel to list format
    if "channels" not in doc:
        channels = []
        legacy_channel = doc.get("channel")
        legacy_title = doc.get("channel_title")
        if legacy_channel:
            channels.append({
                "channel": legacy_channel,
                "title": legacy_title or legacy_channel,
                "is_private": False,
                "invite_link": None,
                "auto_approve": legacy_auto_approve,
            })
        return {
            "enabled": bool(doc.get("enabled", False)),
            "channels": channels,
            "image_file_id": doc.get("image_file_id"),
            "auto_approve": bool(doc.get("auto_approve", False)),
        }
    
    # Ensure all channels have required fields
    channels = []
    for ch in doc.get("channels", []):
        channels.append({
            "channel": ch.get("channel", ""),
            "title": ch.get("title") or ch.get("channel", ""),
            "is_private": ch.get("is_private", False),
            "invite_link": ch.get("invite_link"),
            "join_request_link": bool(ch.get("join_request_link", False)),
            # Migrate the former global setting as each channel's initial value.
            "auto_approve": bool(ch.get("auto_approve", legacy_auto_approve)),
        })
    
    return {
        "enabled": bool(doc.get("enabled", False)),
        "channels": channels,
        "image_file_id": doc.get("image_file_id"),
        "auto_approve": bool(doc.get("auto_approve", False)),
    }

def save_force_join_settings(**fields):
    settings_col.update_one({"_id": FJ_SETTINGS_ID}, {"$set": dict(fields)}, upsert=True)

# --- Event-based pending join-request tracking ---

def _fj_record_pending_request(chat_id, user_id, invite_link=None, channel_username=None):
    """Record a pending join request in MongoDB. Idempotent: upsert by unique key."""
    try:
        # pyTelegramBotAPI exposes ChatJoinRequest.invite_link as a
        # ChatInviteLink object. MongoDB can store the URL, but cannot encode
        # the Telegram object itself.
        if invite_link is not None:
            invite_link = getattr(invite_link, 'invite_link', invite_link)
            if not isinstance(invite_link, (str, int, float, bool)):
                invite_link = str(invite_link)
        fj_pending_requests_col.update_one(
            {"channel_id": int(chat_id), "user_id": int(user_id)},
            {"$set": {
                "channel_id": int(chat_id),
                "user_id": int(user_id),
                "requested_at": datetime.now(),
                "invite_link": invite_link,
                "channel_username": (str(channel_username).strip().lstrip('@').lower()
                                     if channel_username else None),
                "active": True,
            }},
            upsert=True
        )
        print(f"JOIN_REQUEST_RECEIVED channel={chat_id} user={user_id} recorded=true", flush=True)
        return True
    except Exception as e:
        print(f"JOIN_REQUEST_RECORD_FAILED channel={chat_id} user={user_id} error={e!r}", flush=True)
        return False

def _fj_remove_pending_request(chat_id, user_id):
    """Remove a pending join request record (e.g. approved, rejected, expired)."""
    try:
        result = fj_pending_requests_col.delete_one({"channel_id": int(chat_id), "user_id": int(user_id)})
        print(f"[fj_track] removed pending request for user {user_id} in chat {chat_id}: deleted={result.deleted_count}")
    except Exception as e:
        print(f"[fj_track] error removing pending request for user {user_id} in chat {chat_id}: {e}")

def _fj_has_pending_request(user_id, chat_id):
    """Check MongoDB for a pending or approved join-request record."""
    try:
        channel_match = []
        try:
            channel_match.append({"channel_id": int(chat_id)})
        except (TypeError, ValueError):
            channel_match.append({"channel_username": str(chat_id).strip().lstrip('@').lower()})
        doc = fj_pending_requests_col.find_one({
            "user_id": int(user_id),
            "$and": [
                {"$or": channel_match},
                {"$or": [
                    {"active": True},
                    {"approved": True, "approved_at": {"$gte": datetime.now() - timedelta(days=7)}},
                ]},
            ],
        })
        return doc is not None
    except Exception as e:
        print(f"FORCE_JOIN_REQUEST_LOOKUP_FAILED user={user_id} channel={chat_id} error={e!r}", flush=True)
        return False


def _fj_mark_request_approved(chat_id, user_id):
    """Preserve approval as an access grant until the user leaves/is removed."""
    try:
        fj_pending_requests_col.update_one(
            {"channel_id": int(chat_id), "user_id": int(user_id)},
            {"$set": {"active": False, "approved": True, "approved_at": datetime.now()}},
        )
    except Exception as e:
        print(f"[fj_track] error saving approval for user {user_id} in chat {chat_id}: {e}")


def _fj_set_channel_auto_approve(chat_id, enabled):
    """Save one channel's auto-approval preference without changing others."""
    settings = get_force_join_settings()
    channels = settings.get("channels", [])
    for channel in channels:
        if _fj_canonical_chat_id(channel.get("channel")) == int(chat_id):
            channel["auto_approve"] = bool(enabled)
            save_force_join_settings(channels=channels)
            return channel
    return None


def _fj_approve_tracked_requests(chat_id):
    """Approve requests previously recorded by this bot for one channel."""
    approved = 0
    failed = 0
    try:
        requests = list(fj_pending_requests_col.find({
            "channel_id": int(chat_id),
            "active": True,
        }))
    except Exception as e:
        print(f"[force-join] could not load pending requests channel={chat_id}: {e}")
        return approved, 1

    for request in requests:
        user_id = request.get("user_id")
        try:
            bot.approve_chat_join_request(int(chat_id), int(user_id))
            _fj_mark_request_approved(chat_id, user_id)
            approved += 1
        except Exception as e:
            failed += 1
            print(
                f"[force-join] pending request approval failed "
                f"channel={chat_id} user={user_id}: {e}"
            )
    return approved, failed


def _fj_channel_auto_approve_enabled(chat_id):
    """Return the auto-approval setting for a configured channel."""
    settings = get_force_join_settings()
    for channel in settings.get("channels", []):
        if _fj_canonical_chat_id(channel.get("channel")) == int(chat_id):
            return bool(channel.get("auto_approve", False))
    return False

def _fj_is_force_join_channel(chat_id, username=None):
    """Check if the given chat_id is configured as a Force Join channel."""
    try:
        settings = get_force_join_settings()
        channels = settings.get('channels', [])
        for ch in channels:
            resolved = _fj_canonical_chat_id(ch.get('channel'))
            if resolved == chat_id:
                return True
            configured_username = str(ch.get('channel') or '').strip().lstrip('@').lower()
            if username and configured_username == str(username).strip().lstrip('@').lower():
                return True
        return False
    except Exception:
        return False

def _fj_resolve_chat_id(channel):
    """Accept '@username', bare 'username' or a numeric chat id string and return a
    value accepted by getChat/getChatMember (int for numeric ids). None if empty."""
    if not channel:
        return None
    raw = str(channel).strip()
    if not raw:
        return None
    if raw.lstrip('-').isdigit():
        return int(raw)
    return raw.lstrip('@')


def _fj_canonical_chat_id(channel):
    """Resolve configured usernames to Telegram's numeric ID for event matching."""
    resolved = _fj_resolve_chat_id(channel)
    if resolved is None:
        return None
    if isinstance(resolved, int):
        return resolved
    try:
        return int(bot.get_chat(resolved).id)
    except Exception as e:
        print(f"[fj_track] could not resolve configured channel {resolved}: {e}")
        return None


def _fj_ensure_request_invite(channel_obj):
    """Ensure private Force Join chats use an invite link that creates a request."""
    if not isinstance(channel_obj, dict):
        return None
    if not channel_obj.get('is_private'):
        return channel_obj.get('invite_link')
    if channel_obj.get('join_request_link') and channel_obj.get('invite_link'):
        return channel_obj['invite_link']

    chat_id = _fj_canonical_chat_id(channel_obj.get('channel'))
    if chat_id is None:
        return channel_obj.get('invite_link')
    try:
        invite = bot.create_chat_invite_link(chat_id, creates_join_request=True)
        invite_url = invite.invite_link
        channel_obj['invite_link'] = invite_url
        channel_obj['join_request_link'] = True

        settings = get_force_join_settings()
        channels = settings.get('channels', [])
        for configured in channels:
            if _fj_canonical_chat_id(configured.get('channel')) == chat_id:
                configured['invite_link'] = invite_url
                configured['join_request_link'] = True
                break
        save_force_join_settings(channels=channels)
        print(f"[fj_track] created join-request invite for private chat {chat_id}")
        return invite_url
    except Exception as e:
        print(f"[fj_track] could not create join-request invite for private chat {chat_id}: {e}")
        return channel_obj.get('invite_link')

def _fj_channel_url(channel_obj):
    """Best-effort https://t.me/... link for a channel dict, or None if it
    cannot be built. For private channels, uses the stored invite link."""
    if isinstance(channel_obj, dict):
        channel = channel_obj.get('channel', '')
        invite_link = channel_obj.get('invite_link')
        is_private = channel_obj.get('is_private', False)
    else:
        channel = str(channel_obj)
        invite_link = None
        is_private = False
    
    raw = str(channel).strip() if channel else ''
    if not raw:
        return None
    
    # Private groups need a request-enabled invite so Telegram emits the
    # chat_join_request update that unlocks bot access.
    if is_private:
        return _fj_ensure_request_invite(channel_obj) or invite_link
    
    # For public channels or channels without stored invite link
    if raw.lstrip('-').isdigit():
        try:
            uname = getattr(bot.get_chat(int(raw)), 'username', None)
            return f"https://t.me/{uname}" if uname else None
        except Exception:
            return None
    return f"https://t.me/{raw.lstrip('@')}"

def _fj_membership_status(user_id, settings):
    """Returns ('joined', None), ('not_joined', None) or ('error', reason).
    For multiple channels, user must join ALL of them.
    Check is based on:
    1. get_chat_member() confirming membership
    2. MongoDB pending join-request record (event-based tracking)
    reason is 'config' (channel gone / bot not in it / no rights) or 'transient'
    (network, rate-limit, other API failure). Never raises — the middleware and
    the Try-Again button both rely on this to keep the bot running no matter what."""
    channels = settings.get('channels', [])
    if not channels:
        return 'error', 'config'
    
    not_joined = []
    for ch in channels:
        configured_chat_id = _fj_resolve_chat_id(ch.get('channel'))
        # Join-request updates use numeric IDs. Normalize usernames so request
        # records and membership checks use the same chat_id key.
        chat_id = _fj_canonical_chat_id(ch.get('channel')) or configured_chat_id
        if chat_id is None:
            print(f"[fj_status] skipping channel {ch.get('title', '?')} - unresolved chat_id")
            continue

        # A request is sufficient for bot access; do this first so we don't make
        # a requester wait on getChatMember or on an admin's channel approval.
        if _fj_has_pending_request(user_id, chat_id):
            print(f"FORCE_JOIN_CHECK user={user_id} channel={chat_id} pending_request=true")
            print(f"FORCE_JOIN_RESULT user={user_id} allowed=true reason=pending_request")
            continue
        
        member_status = None
        try:
            member = bot.get_chat_member(chat_id, user_id)
            member_status = getattr(member, 'status', None)
        except telebot.apihelper.ApiTelegramException as e:
            code = getattr(e, 'error_code', None)
            desc = (getattr(e, 'description', '') or '').lower()
            if code == 400 and any(msg in desc for msg in ['user not found', 'user_not_participant', 'participant', 'not found']):
                member_status = None  # definitely not a member
            else:
                print(f"[fj_status] api error for user {user_id} in chat {chat_id}: code={code} desc={desc}")
        except Exception as e:
            print(f"[fj_status] unexpected error checking member for user {user_id} in chat {chat_id}: {e}")
        
        is_member = member_status in ('creator', 'administrator', 'member') or (
            member_status == 'restricted' and getattr(member, 'is_member', None) in (None, True)
        )
        
        print(f"FORCE_JOIN_CHECK user={user_id} channel={chat_id} member={is_member} pending_request=false")
        
        if is_member:
            print(f"FORCE_JOIN_RESULT user={user_id} allowed=true reason=member")
            continue
        # Neither member nor pending request
        not_joined.append(ch.get('title') or ch.get('channel'))
    
    if not_joined:
        print(f"FORCE_JOIN_RESULT user={user_id} allowed=false reason=not_joined")
        return 'not_joined', not_joined
    
    print(f"FORCE_JOIN_RESULT user={user_id} allowed=true reason=member_or_request")
    return 'joined', None

def user_has_force_join_pass(user_id):
    """REUSABLE membership gate. True = the user may proceed, False = they must be
    shown the Force Join screen. This is the single place the check lives: the
    middleware calls it for every update, and the Try-Again button calls it too.
    Fail-open on config/API problems so a misconfigured channel or a Telegram
    outage can never lock everyone out."""
    try:
        settings = get_force_join_settings()
    except Exception:
        return True
    if not settings.get('enabled'):
        return True
    channels = settings.get('channels', [])
    if not channels:
        return True  # enabled but no channels configured yet -> fail open
    try:
        verdict, _reason = _fj_membership_status(user_id, settings)
    except Exception:
        return True
    if verdict == 'error':
        return True  # invalid channel / missing permissions / API hiccup -> fail open
    return verdict == 'joined'

def send_force_join_block(chat_id, user_id):
    """Send the persistent 'join our channels' gate screen with channel links.
    Users who submit a join request receive a separate Continue button."""
    now = time.monotonic()
    if now - _fj_last_block.get(user_id, 0) < FJ_BLOCK_COOLDOWN_SECONDS:
        return None
    _fj_last_block[user_id] = now
    with _fj_completion_lock:
        _fj_continue_sent_users.discard(user_id)
    settings = get_force_join_settings()
    # Build personalized message with username
    try:
        user_chat = bot.get_chat(user_id)
        username = getattr(user_chat, 'first_name', None) or getattr(user_chat, 'title', None) or str(user_id)
    except Exception:
        username = str(user_id)
    text, markup = _build_force_join_block(settings, user_id, username)

    # For private channels, add instructions about join requests
    private_channels = [ch for ch in settings.get('channels', []) if ch.get('is_private')]
    if private_channels:
        text += ""
    
    try:
        img = settings.get('image_file_id')
        if img:
            sent = bot.send_photo(chat_id, img, caption=text, reply_markup=markup, parse_mode="HTML", vanish_delay=None)
        else:
            sent = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML", vanish_delay=None)
        if sent and getattr(sent, 'message_id', None):
            message_id = sent.message_id
            _fj_block_messages.setdefault(user_id, []).append((chat_id, message_id))
            try:
                fj_block_messages_col.update_one(
                    {"user_id": int(user_id), "chat_id": int(chat_id), "message_id": int(message_id)},
                    {"$set": {
                        "user_id": int(user_id),
                        "chat_id": int(chat_id),
                        "message_id": int(message_id),
                    }},
                    upsert=True,
                )
            except Exception as e:
                print(f"[force-join] could not persist prompt user={user_id}: {e}")
        return sent
    except Exception as e:
        print(f"[force-join] could not send block screen to {user_id}: {e}")
        return None


def _build_force_join_block(settings, user_id, username):
    markup = InlineKeyboardMarkup(row_width=1)
    for idx, channel in enumerate(settings.get('channels', []), 1):
        url = _fj_channel_url(channel)
        if url:
            markup.add(InlineKeyboardButton(f"Join Channel {idx}", url=url))
        else:
            markup.add(InlineKeyboardButton(f"Join Channel {idx}", callback_data=FJ_CB_JOIN))
    text = FJ_MSG_TEXT.format(user_id=user_id, username=escape(str(username)))
    return text, markup


def _fj_clear_block_messages(user_id):
    """Delete all tracked Force Join prompts for a user and report if any existed."""
    messages = list(_fj_block_messages.pop(user_id, []))
    try:
        saved_messages = fj_block_messages_col.find(
            {"user_id": int(user_id)}, {"chat_id": 1, "message_id": 1}
        )
        messages.extend(
            (doc.get("chat_id"), doc.get("message_id"))
            for doc in saved_messages
            if doc.get("chat_id") is not None and doc.get("message_id") is not None
        )
    except Exception as e:
        print(f"[force-join] could not load saved prompts user={user_id}: {e}")
    messages = list(dict.fromkeys(messages))
    deleted_message_ids = []
    for chat_id, message_id in messages:
        cancel_delete(chat_id, message_id)
        try:
            bot.delete_message(chat_id, message_id)
            deleted_message_ids.append(message_id)
        except Exception as e:
            print(f"[force-join] could not remove completed prompt user={user_id}: {e}")
    if deleted_message_ids:
        try:
            fj_block_messages_col.delete_many({
                "user_id": int(user_id),
                "message_id": {"$in": deleted_message_ids},
            })
        except Exception as e:
            print(f"[force-join] could not clear saved prompt records user={user_id}: {e}")
    return bool(messages)


def _fj_finish_gate(chat_id, user, completed_message=None, always_show_menu=False):
    """Remove the gate prompt and optionally replace it with the main menu."""
    user_id = user.id
    cleared = _fj_clear_block_messages(user_id)
    if completed_message is not None:
        cancel_delete(chat_id, completed_message.message_id)
        try:
            bot.delete_message(chat_id, completed_message.message_id)
        except Exception:
            pass
    if cleared or always_show_menu:
        show_main_menu(
            chat_id,
            user_id,
            username=getattr(user, 'username', None),
            first_name=getattr(user, 'first_name', None),
        )

class ForceJoinMiddleware(BaseMiddleware):
    """Runs before every handler and cancels any update coming from a user who
    hasn't joined the configured channel. Because it sits at the update level,
    the gate covers /start, every other command, menu buttons and callbacks —
    there is no way for an unjoined user to bypass the /start check by using
    something else. Admins, the bot itself, non-private chats and the Force Join
    buttons themselves are always allowed through."""
    def __init__(self):
        self.update_types = ['message', 'callback_query', 'edited_message']

    def pre_process(self, update, data):
        try:
            # --- callback query ---
            if hasattr(update, 'data') and getattr(update, 'message', None) is not None:
                chat = getattr(update.message, 'chat', None)
                user = getattr(update, 'from_user', None)
                if chat is None or user is None or getattr(chat, 'type', None) != 'private':
                    return None
                user_id = user.id
                if is_admin_user_id(user_id):
                    return None
                if (update.data or '').startswith('fj_'):
                    return None  # Force Join's own buttons must always be reachable
                if not user_has_force_join_pass(user_id):
                    try:
                        bot.answer_callback_query(update.id, "🔒 Please join our channel first.")
                    except Exception:
                        pass
                    send_force_join_block(chat.id, user_id)
                    return CancelUpdate()
                _fj_clear_block_messages(user_id)
                return None
            # --- plain message / edited message ---
            chat = getattr(update, 'chat', None)
            user = getattr(update, 'from_user', None)
            if chat is None or user is None or getattr(chat, 'type', None) != 'private':
                return None
            if is_admin_user_id(user.id):
                return None
            if getattr(bot, 'user', None) and user.id == bot.user.id:
                return None
            if not user_has_force_join_pass(user.id):
                send_force_join_block(chat.id, user.id)
                return CancelUpdate()
            _fj_clear_block_messages(user.id)
            return None
        except Exception as e:
            print(f"[force-join] middleware error: {e}")
            return None

    def post_process(self, message, data, exception):
        pass

bot.setup_middleware(ForceJoinMiddleware())

# ---- Force Join join-request event tracking ----

ACCESS_INVITE_SECONDS = 24 * 60 * 60


def _create_bound_access_invite(chat_id, user_id, expire_date=None):
    deadline = int(time.time()) + ACCESS_INVITE_SECONDS
    if expire_date is not None:
        deadline = min(deadline, int(expire_date))
    invite = bot.create_chat_invite_link(int(chat_id), creates_join_request=True, expire_date=deadline)
    try:
        access_invites_col.insert_one({
            "_id": invite.invite_link, "chat_id": int(chat_id), "user_id": int(user_id),
            "expires_at": deadline, "status": "open",
        })
    except Exception:
        bot.revoke_chat_invite_link(int(chat_id), invite.invite_link)
        raise
    return invite


def _handle_bound_access_request(req):
    invite = getattr(req, "invite_link", None)
    link = getattr(invite, "invite_link", None)
    if not link:
        return False
    record = access_invites_col.find_one({"_id": link})
    if not record:
        return False
    chat_id, user_id = int(req.chat.id), int(req.from_user.id)
    valid = (record["chat_id"] == chat_id and record["user_id"] == user_id
             and record["expires_at"] > time.time() and record.get("status") == "open")
    if valid:
        sub = users_col.find_one({"user_id": {"$in": [user_id, str(user_id)]},
                                  "channel_id": {"$in": [chat_id, str(chat_id)]}})
        valid = bool(sub and is_active_subscription(sub))
    if valid:
        claim = access_invites_col.update_one({"_id": link, "status": "open"},
                                             {"$set": {"status": "used"}})
        valid = bool(claim.modified_count)
    try:
        if valid:
            bot.approve_chat_join_request(chat_id, user_id)
        else:
            bot.decline_chat_join_request(chat_id, user_id)
            try:
                bot.send_message(user_id, "This invite has expired. Please contact admin for help.", vanish_delay=None)
            except Exception:
                pass
    finally:
        if valid or record["expires_at"] <= time.time() or record.get("status") != "open":
            try:
                bot.revoke_chat_invite_link(chat_id, link)
            except Exception as exc:
                print(f"[access_invite] revoke failed: {exc}", flush=True)
    return True

@bot.chat_join_request_handler()
def handle_fj_chat_join_request(req):
    """Capture join requests for configured Force Join channels and store them in MongoDB.
    If auto-approve is enabled for this channel, approve the request."""
    try:
        if _handle_bound_access_request(req):
            return
        chat_id = req.chat.id
        user_id = req.from_user.id
        invite_link = getattr(req, 'invite_link', None)
        channel_username = getattr(req.chat, 'username', None)
        print(
            f"JOIN_REQUEST_UPDATE_RECEIVED channel={chat_id} username={channel_username or '-'} "
            f"user={user_id} user_chat_id={getattr(req, 'user_chat_id', None)}",
            flush=True,
        )
        
        # Only track if this is a configured Force Join channel
        if not _fj_is_force_join_channel(chat_id, channel_username):
            print(
                f"JOIN_REQUEST_IGNORED_UNCONFIGURED channel={chat_id} username={channel_username or '-'} user={user_id}",
                flush=True,
            )
            return
        
        # Record the pending request
        recorded = _fj_record_pending_request(chat_id, user_id, invite_link, channel_username)
        if not recorded:
            print(f"JOIN_REQUEST_NOT_CONFIRMED user={user_id} channel={chat_id} reason=database_write_failed", flush=True)
            return

        # Auto-approve only when enabled for this specific channel.
        if _fj_channel_auto_approve_enabled(chat_id):
            try:
                bot.approve_chat_join_request(chat_id, user_id)
                print(f"JOIN_REQUEST_AUTO_APPROVED channel={chat_id} user={user_id}", flush=True)
                # Telegram membership status can lag behind approval. Keep an
                # approval grant so Force Join can pass the user immediately.
                _fj_mark_request_approved(chat_id, user_id)
            except Exception as e:
                print(f"JOIN_REQUEST_AUTO_APPROVE_FAILED channel={chat_id} user={user_id} error={e!r}", flush=True)

        # Do not send a Continue message for each individual request. Wait
        # until every configured channel is joined or has a pending request,
        # then remove the gate prompt and send one Continue button.
        if user_has_force_join_pass(user_id):
            recipient_chat_id = getattr(req, 'user_chat_id', None) or user_id
            confirmation = _fj_send_continue_once(recipient_chat_id, req.from_user)
            if confirmation:
                print(
                    f"JOIN_REQUEST_CONTINUE_SENT user={user_id} "
                    f"recipient={recipient_chat_id} message={getattr(confirmation, 'message_id', None)}",
                    flush=True,
                )
    except Exception as e:
        print(f"JOIN_REQUEST_HANDLER_FAILED error={e!r}", flush=True)

@bot.chat_member_handler(func=lambda update: _fj_is_force_join_channel(update.chat.id))
def handle_fj_chat_member_update(update):
    """Clean up pending request records when a user's membership status changes.
    If a user becomes a member, remove their pending request record.
    If a user is kicked/leaves, also remove the pending request record."""
    try:
        chat_id = update.chat.id
        new_member = update.new_chat_member
        user_id = new_member.user.id
        status = getattr(new_member, 'status', None)
        old_member = getattr(update, 'old_chat_member', None)
        if _chat_member_is_present(new_member) and not _chat_member_is_present(old_member):
            _expire_used_access_invite(update, new_member.user)
            _expire_used_backup_invite(update, new_member.user)
            _notify_admin_of_free_access_join(update, new_member.user)
        
        # Preserve approved requests while users remain in the channel. Remove
        # their grant if they leave or are kicked so it cannot bypass the gate.
        if status in ('left', 'kicked'):
            _fj_remove_pending_request(chat_id, user_id)
        elif status in ('creator', 'administrator', 'member'):
            _fj_mark_request_approved(chat_id, user_id)
        elif status == 'restricted' and getattr(new_member, 'is_member', False):
            _fj_mark_request_approved(chat_id, user_id)
        if status in ('creator', 'administrator', 'member') or (
            status == 'restricted' and getattr(new_member, 'is_member', False)
        ):
            if user_has_force_join_pass(user_id):
                _fj_send_continue_once(user_id, new_member.user)
    except Exception as e:
        print(f"[fj_track] error handling chat_member update: {e}")

# ---- Admin: /forcejoin settings panel ----

@bot.message_handler(commands=['forcejoin'], func=lambda m: is_admin_user_id(m.from_user.id))
def forcejoin_command(message):
    send_force_join_menu(message.chat.id)

def send_force_join_menu(chat_id, message_id=None):
    s = get_force_join_settings()
    status = "🟢 Enabled" if s.get('enabled') else "🔴 Disabled"
    channels = s.get('channels', [])
    
    if channels:
        channel_lines = []
        for i, ch in enumerate(channels, 1):
            title = ch.get('title') or ch.get('channel') or f"Channel {i}"
            channel_type = "🔒 Private" if ch.get('is_private') else "🌐 Public"
            auto_status = "ON" if ch.get("auto_approve") else "OFF"
            channel_lines.append(
                f"{i}. {escape_markdown(title)} (`{escape_markdown(ch.get('channel', ''))}`) "
                f"— {channel_type} — Auto-approve: {auto_status}"
            )
        channel_str = "\n".join(channel_lines)
    else:
        channel_str = "— no channels set —"
    
    text = ("╭━━━ 🔒 𝙁𝙊𝙍𝘾𝙀 𝙅𝙊𝙄𝙉 ━━━╮\n\n"
            f"Status: {status}\n"
            f"Channels:\n{channel_str}\n\n"
            "When enabled, users must join ALL channels below before they can "
            "use the bot. Covers /start, all commands, menu buttons & callbacks.\n\n"
            "╰━━━━━━━━━━━━━━━━━━━━╯")
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton(
        "🔴 Disable" if s.get('enabled') else "🟢 Enable",
        callback_data="fj_disable" if s.get('enabled') else "fj_enable"))
    markup.add(InlineKeyboardButton("➕ Add Channel", callback_data="fj_setchannel"))
    if channels:
        markup.add(InlineKeyboardButton("⚙️ Auto-Approve by Channel", callback_data="fj_auto_menu"))
        markup.add(InlineKeyboardButton("➖ Remove Channel", callback_data="fj_removechannel_menu"))
    markup.add(InlineKeyboardButton(
        "🖼 Replace Banner Image" if s.get('image_file_id') else "🖼 Set Banner Image",
        callback_data="fj_setbanner"))
    if s.get('image_file_id'):
        markup.add(InlineKeyboardButton("🗑 𝗥𝗲𝗺𝗼𝘃𝗲 𝗕𝗮𝗻𝗻𝗲𝗿", callback_data="fj_rmbanner"))
    markup.add(InlineKeyboardButton("🔎 Verify Channels", callback_data="fj_verify"))
    markup.row(
        InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
        InlineKeyboardButton("✖️ Close", callback_data="ui_close"),
    )
    image_file_id = s.get('image_file_id')
    if image_file_id:
        if message_id:
            cancel_delete(chat_id, message_id)
            try:
                bot.delete_message(chat_id, message_id)
            except Exception:
                pass
        reply = bot.send_photo(
            chat_id, image_file_id, caption=text, reply_markup=markup,
            parse_mode="Markdown",
            vanish_delay=MENU_VANISH_SECONDS if message_id else ADMIN_REPLY_VANISH_SECONDS,
        )
        return reply
    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")
    else:
        send_admin_reply(text, parse_mode="Markdown", reply_markup=markup)


def _render_fj_auto_approve_menu(chat_id, message_id):
    settings = get_force_join_settings()
    channels = settings.get("channels", [])
    markup = InlineKeyboardMarkup()
    if channels:
        for index, channel in enumerate(channels, 1):
            title = channel.get("title") or channel.get("channel") or f"Channel {index}"
            state = "ON" if channel.get("auto_approve") else "OFF"
            markup.add(InlineKeyboardButton(
                f"{'🟢' if state == 'ON' else '🔴'} {title}: {state}",
                callback_data=f"fj_autotoggle_{index}",
            ))
        text = (
            "*Auto-Approve by Channel*\n\n"
            "Select a channel to change its setting. Turning it on also approves "
            "pending requests recorded by the bot for that channel."
        )
    else:
        text = "No Force Join channels are configured."
    markup.add(InlineKeyboardButton("⬅️ Back", callback_data="fj_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")

def _fj_admin(call):
    """Gate every admin Force Join callback through the existing admin check."""
    if not _require_admin(call):
        return False
    bot.answer_callback_query(call.id)
    return True

@bot.callback_query_handler(func=lambda call: call.data == "fj_enable")
def cb_fj_enable(call):
    if not _fj_admin(call):
        return
    save_force_join_settings(enabled=True)
    send_force_join_menu(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data == "fj_disable")
def cb_fj_disable(call):
    if not _fj_admin(call):
        return
    save_force_join_settings(enabled=False)
    send_force_join_menu(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data in ("fj_auto_menu", "fj_toggle_autoapprove"))
def cb_fj_auto_approve_menu(call):
    if not _fj_admin(call):
        return
    _render_fj_auto_approve_menu(call.message.chat.id, call.message.message_id)


@bot.callback_query_handler(func=lambda call: call.data.startswith("fj_autotoggle_"))
def cb_fj_auto_approve_toggle(call):
    if not _fj_admin(call):
        return
    try:
        index = int(call.data.rsplit("_", 1)[1]) - 1
    except (TypeError, ValueError, IndexError):
        send_admin_reply("Invalid channel selection.")
        return
    settings = get_force_join_settings()
    channels = settings.get("channels", [])
    if not 0 <= index < len(channels):
        send_admin_reply("That Force Join channel is no longer configured.")
        send_force_join_menu(call.message.chat.id, call.message.message_id)
        return
    channel = channels[index]
    channel_id = _fj_canonical_chat_id(channel.get("channel"))
    if channel_id is None:
        send_admin_reply("Could not resolve that channel. Check its Force Join configuration.")
        _render_fj_auto_approve_menu(call.message.chat.id, call.message.message_id)
        return
    enabled = not bool(channel.get("auto_approve", False))
    updated = _fj_set_channel_auto_approve(channel_id, enabled)
    if not updated:
        send_admin_reply("That Force Join channel is no longer configured.")
        send_force_join_menu(call.message.chat.id, call.message.message_id)
        return
    approved = failed = 0
    if enabled:
        approved, failed = _fj_approve_tracked_requests(channel_id)
    answer = f"Auto-approve {'enabled' if enabled else 'disabled'} for {updated.get('title', 'channel')}."
    if enabled:
        answer += f" Approved {approved} pending request(s)."
        if failed:
            answer += f" {failed} could not be approved; see bot logs."
    send_admin_reply(answer)
    _render_fj_auto_approve_menu(call.message.chat.id, call.message.message_id)


@bot.callback_query_handler(func=lambda call: call.data.startswith(("fj_autoset_on_", "fj_autoset_off_")))
def cb_fj_auto_approve_after_add(call):
    if not _require_admin(call):
        return
    try:
        action, raw_channel_id = call.data.split("_", 3)[2:]
        channel_id = int(raw_channel_id)
    except (TypeError, ValueError, IndexError):
        bot.answer_callback_query(call.id, "Invalid channel selection.", show_alert=True)
        return
    enabled = action == "on"
    updated = _fj_set_channel_auto_approve(channel_id, enabled)
    if not updated:
        bot.answer_callback_query(call.id, "That Force Join channel is no longer configured.", show_alert=True)
        send_force_join_menu(call.message.chat.id, call.message.message_id)
        return
    approved = failed = 0
    if enabled:
        approved, failed = _fj_approve_tracked_requests(channel_id)
    bot.answer_callback_query(call.id, "Auto-approval setting saved.")
    message = f"Auto-approve is {'ON' if enabled else 'OFF'} for {updated.get('title', 'this channel')}."
    if enabled:
        message += f" Approved {approved} pending request(s)."
        if failed:
            message += f" {failed} could not be approved; see bot logs."
    send_admin_reply(message)
    send_force_join_menu(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data == "fj_setchannel")
def cb_fj_setchannel(call):
    if not _fj_admin(call):
        return
    msg = send_prompt(call.message.chat.id,
        "Send the channel username or numeric chat ID, e.g. `@my_updates` or `-1001234567890`.\n\n"
        "For a private group/channel, send its numeric ID (not its invite link). Add the bot as an admin with the *Invite Users* permission so Telegram can deliver join requests.\n\n"
        "Type /skip to cancel.",
        parse_mode="Markdown")
    bot.register_next_step_handler(msg, _fj_save_channel)

def _fj_save_channel(message):
    raw = (getattr(message, 'text', '') or '').strip()
    if raw.lower() in ('/skip', 'skip'):
        send_admin_reply("❌ Cancelled — channel not added.")
        return
    chat_id = _fj_resolve_chat_id(raw)
    if chat_id is None:
        send_admin_reply("❌ That doesn't look like a channel. Send a public username (e.g. @my_updates) or the numeric chat ID. Private invite links do not identify a chat to the bot.")
        return
    try:
        chat_obj = bot.get_chat(chat_id)
    except Exception:
        send_admin_reply("❌ Could not find that channel. Double-check the username/ID and that the bot can access it.")
        return
    title = getattr(chat_obj, 'title', None) or raw
    username = getattr(chat_obj, 'username', None)
    is_private = not bool(username)
    invite_link = getattr(chat_obj, 'invite_link', None)
    
    # Add to channels list (multi-channel support)
    settings = get_force_join_settings()
    channels = settings.get('channels', [])
    
    # Save the numeric chat ID for stable matching with chat_join_request updates.
    stored_channel = str(chat_obj.id)

    # Check for duplicates regardless of whether the admin entered a username or ID.
    for ch in channels:
        if _fj_canonical_chat_id(ch.get('channel')) == int(chat_obj.id):
            send_admin_reply(f"❌ Channel *{escape_markdown(title)}* is already in the list.", parse_mode="Markdown")
            return
    
    channels.append({
        "channel": stored_channel,
        "title": title,
        "is_private": is_private,
        "invite_link": invite_link,
        "join_request_link": False,
        "auto_approve": False,
    })
    save_force_join_settings(channels=channels)
    request_link_ready = False
    if is_private:
        _fj_ensure_request_invite(channels[-1])
        request_link_ready = bool(channels[-1].get('join_request_link'))
    
    channel_type = "🔒 Private" if is_private else "🌐 Public"
    request_link_status = (
        "\n✅ Join-request invite link created."
        if request_link_ready else
        "\n⚠️ Could not create a join-request link. Check the bot's Invite Users admin permission."
        if is_private else ""
    )
    auto_markup = InlineKeyboardMarkup()
    auto_markup.row(
        InlineKeyboardButton("✅ Turn Auto-Approve On", callback_data=f"fj_autoset_on_{chat_obj.id}"),
        InlineKeyboardButton("Keep Off", callback_data=f"fj_autoset_off_{chat_obj.id}"),
    )
    send_admin_reply(
        f"✅ Added *{escape_markdown(title)}* ({raw}) to Force Join.\n"
        f"Type: {channel_type}\n"
        f"{request_link_status}\n"
        f"Total channels: {len(channels)}\n\n"
        f"Should join requests for this channel be approved automatically?",
        parse_mode="Markdown",
        reply_markup=auto_markup,
        delay=None,
    )

@bot.callback_query_handler(func=lambda call: call.data == "fj_removechannel_menu")
def cb_fj_removechannel_menu(call):
    if not _fj_admin(call):
        return
    s = get_force_join_settings()
    channels = s.get('channels', [])
    if not channels:
        send_force_join_menu(call.message.chat.id, call.message.message_id)
        return
    
    text = "🗑 *Remove Force Join Channel*\n\nSelect a channel to remove:"
    markup = InlineKeyboardMarkup()
    for i, ch in enumerate(channels, 1):
        title = ch.get('title') or ch.get('channel') or f"Channel {i}"
        markup.add(InlineKeyboardButton(f"🗑 {title}", callback_data=f"fj_rmch_{i}"))
    markup.add(InlineKeyboardButton("🔙 𝗕𝗮𝗰𝗸", callback_data="fj_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    edit_menu(call.message.chat.id, call.message.message_id, text, reply_markup=markup, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data == "fj_back")
def cb_fj_back(call):
    if not _fj_admin(call):
        return
    send_force_join_menu(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('fj_rmch_'))
def cb_fj_remove_channel(call):
    if not _fj_admin(call):
        return
    try:
        idx = int(call.data.split('_')[2]) - 1
    except (ValueError, IndexError):
        return
    s = get_force_join_settings()
    channels = s.get('channels', [])
    if 0 <= idx < len(channels):
        removed = channels.pop(idx)
        save_force_join_settings(channels=channels)
        bot.answer_callback_query(call.id, f"Removed {removed.get('title', 'channel')}")
    send_force_join_menu(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data == "fj_setbanner")
def cb_fj_setbanner(call):
    if not _fj_admin(call):
        return
    msg = send_prompt(call.message.chat.id,
        "🖼 Send the image/banner to show on the Force Join screen. The message above "
        "the buttons will still read \"🔒 Please join our channel to use this bot.\"\n\n"
        "Type /skip to cancel.")
    bot.register_next_step_handler(msg, _fj_save_banner)

def _fj_save_banner(message):
    if (getattr(message, 'text', '') or '').strip().lower() in ('/skip', 'skip'):
        send_admin_reply("❌ Cancelled — banner unchanged.")
        return
    if not getattr(message, 'photo', None):
        msg = send_prompt(ADMIN_ID,
            "❌ That doesn't look like an image. Please send a PNG/JPG photo, or type /skip to cancel.")
        bot.register_next_step_handler(msg, _fj_save_banner)
        return
    save_force_join_settings(image_file_id=message.photo[-1].file_id)
    send_admin_reply("✅ Force Join banner saved! It will appear above the block screen.")

@bot.callback_query_handler(func=lambda call: call.data == "fj_rmbanner")
def cb_fj_rmbanner(call):
    if not _fj_admin(call):
        return
    save_force_join_settings(image_file_id=None)
    send_force_join_menu(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data == "fj_verify")
def cb_fj_verify(call):
    if not _fj_admin(call):
        return
    s = get_force_join_settings()
    channels = s.get('channels', [])
    if not channels:
        send_admin_reply("❌ No channels configured yet — add one first.")
        return
    lines = []
    for i, ch in enumerate(channels, 1):
        channel = ch.get('channel', '')
        chat_id = _fj_resolve_chat_id(channel)
        channel_type = "🔒 Private" if ch.get('is_private') else "🌐 Public"
        lines.append(f"━━━ Channel {i}: {ch.get('title', channel)} ({channel_type}) ━━━")
        try:
            chat_obj = bot.get_chat(chat_id)
            title = getattr(chat_obj, 'title', None) or channel
            uname = getattr(chat_obj, 'username', None)
            lines.append(f"✅ Resolves: {title}")
            lines.append(f"🔗 https://t.me/{uname}" if uname else "🔗 No public username (invite-only).")
        except Exception:
            lines.append("❌ Could not resolve. Check username/ID and bot permissions.")
        if getattr(bot, 'user', None):
            try:
                bot_member = bot.get_chat_member(chat_id, bot.user.id)
                bstatus = getattr(bot_member, 'status', None)
                can_receive_requests = (
                    bstatus == 'creator' or
                    (bstatus == 'administrator' and getattr(bot_member, 'can_invite_users', False))
                )
                if ch.get('is_private') and not can_receive_requests:
                    lines.append(
                        f"❌ Bot status is {bstatus}; it needs admin permission *Invite Users* "
                        "to receive private-group join requests."
                    )
                elif bstatus in ('creator', 'administrator', 'member'):
                    lines.append(f"🤖 Bot is in the channel ({bstatus}) — membership checks can run.")
                else:
                    lines.append(f"⚠️ Bot status: {bstatus}. Add the bot so checks work.")
            except Exception:
                lines.append("⚠️ Bot is not in the channel. Add it so membership checks work.")
        
        # For private channels, check MongoDB for pending requests and event tracking status
        if ch.get('is_private'):
            # Verify should also ensure the link currently shown to users is a
            # join-request link. Older saved configs may still contain a normal
            # invite, which lets a user join (or visit) without creating the
            # chat_join_request event this feature relies on.
            request_link = _fj_ensure_request_invite(ch)
            if ch.get('join_request_link') and request_link:
                lines.append("✅ Join-request invite is configured (refresh the user's Force Join screen to use it).")
            else:
                lines.append("❌ Join-request invite is not ready. Check the bot's Invite Users permission and Render logs.")
            try:
                # Check MongoDB for active pending requests
                pending_count = fj_pending_requests_col.count_documents({
                    "channel_id": int(chat_id),
                    "active": True
                })
                lines.append(f"📋 Pending join requests in DB: {pending_count}")
                
                # Check if chat_join_request handler is working
                lines.append("ℹ️ Handler is registered; this does not confirm Telegram has delivered a request update yet.")
            except Exception as e:
                lines.append(f"⚠️ Could not check pending requests: {e}")
    send_admin_reply("\n".join(lines))

# ---- User-facing Force Join buttons ----

@bot.callback_query_handler(func=lambda call: call.data == FJ_CB_JOIN)
def cb_fj_join(call):
    """Fallback when the configured channel(s) have no public t.me link."""
    s = get_force_join_settings()
    channels = s.get('channels', [])
    if len(channels) == 1:
        channel = channels[0].get('channel', '')
        bot.answer_callback_query(call.id, f"Open Telegram and search for: {channel}", show_alert=True)
    elif len(channels) > 1:
        lines = [f"Channel {i}: {ch.get('channel', '')}" for i, ch in enumerate(channels, 1)]
        bot.answer_callback_query(call.id, "Join these channels in Telegram:\n" + "\n".join(lines), show_alert=True)
    else:
        bot.answer_callback_query(call.id, "No channels configured.", show_alert=True)

@bot.callback_query_handler(func=lambda call: call.data == FJ_CB_RETRY)
def cb_fj_retry(call):
    """The join-request confirmation's Continue button re-checks access."""
    user_id = call.from_user.id
    record_seen_user(call.from_user)
    print(f"FORCE_JOIN_RETRY_CLICKED user={user_id}", flush=True)
    passed = user_has_force_join_pass(user_id)
    print(f"FORCE_JOIN_RETRY_RESULT user={user_id} allowed={passed}", flush=True)
    if passed:
        bot.answer_callback_query(call.id, "✅ Welcome! You're all set.")
        chat_id = call.message.chat.id
        with _fj_completion_lock:
            _fj_continue_sent_users.discard(user_id)
        _fj_finish_gate(
            chat_id,
            call.from_user,
            completed_message=call.message,
            always_show_menu=True,
        )
    else:
        bot.answer_callback_query(call.id, "🔒 You haven't joined yet. Join the channel first.", show_alert=True)

# --- CUSTOM OFFER BUNDLES ---
# Bundles are admin-created products with a manually entered fixed price. The
# normal multi-channel cart remains available, but it never applies a discount.

# --- ABANDONED CART NUDGE ---
CART_NUDGE_MINUTES = 30        # one gentle reminder 30 min after the last cart update
CART_MAX_AGE_DAYS = 7          # drop stale persisted carts after a week

# --- WIN-BACK ---
WINBACK_AFTER_DAYS = 3         # DM a "come back" offer once a sub has been lapsed 3+ days
WINBACK_LOOKBACK_DAYS = 60     # backfill only subs that lapsed within the last 60 days

def track_chat_member(chat_id, user_id, username=None, first_name=None):
    if not chat_id or not user_id:
        return
    try:
        doc = {"chat_id": chat_id, "user_id": user_id, "last_seen": datetime.now()}
        if username:
            doc["username"] = username
        if first_name:
            doc["first_name"] = first_name
        chat_members_col.update_one(
            {"chat_id": chat_id, "user_id": user_id},
            {"$set": doc},
            upsert=True
        )
    except Exception:
        pass


def _chat_member_is_present(member):
    status = getattr(member, "status", None)
    if status in ("creator", "administrator", "member"):
        return True
    return status == "restricted" and bool(getattr(member, "is_member", False))


def _joined_via_free_access(update, user):
    """Return the channel and free-access record for a real free-access join."""
    chat_id = int(update.chat.id)
    user_id = int(user.id)
    chat_id_values = [chat_id, str(chat_id)]
    user_id_values = [user_id, str(user_id)]
    channel = channels_col.find_one({"channel_id": {"$in": chat_id_values}})
    if not channel:
        return None
    sub = users_col.find_one({"user_id": {"$in": user_id_values}, "channel_id": {"$in": chat_id_values}})
    if not sub or sub.get("subscription_type") not in ("free_group", "free_trial"):
        return None

    incoming_invite = getattr(update, "invite_link", None)
    incoming_invite = getattr(incoming_invite, "invite_link", incoming_invite)
    expected_invites = set()
    if sub.get("invite_link"):
        expected_invites.add(sub["invite_link"])
    expected_invites.update(link for link in (sub.get("invite_links") or []) if link)
    trial = None
    if sub.get("subscription_type") == "free_trial":
        claim = free_trial_claims_col.find_one({
            "user_id": {"$in": user_id_values},
            "channel_id": {"$in": chat_id_values},
            "status": "active",
        })
        if claim:
            if claim.get("invite_link"):
                expected_invites.add(claim["invite_link"])
            trial = free_trials_col.find_one({"trial_id": claim.get("trial_id")})

    # ChatMemberUpdated normally includes the invite used. If both sides provide
    # one, require an exact match so unrelated joins aren't reported as free access.
    if expected_invites and incoming_invite and incoming_invite not in expected_invites:
        return None
    return channel, sub, trial, incoming_invite


def _notify_admin_of_free_access_join(update, user):
    """Send a persistent admin notice for a confirmed free group/trial join."""
    try:
        matched = _joined_via_free_access(update, user)
        if not matched:
            return
        channel, sub, trial, incoming_invite = matched
        chat_id = int(update.chat.id)
        user_id = int(user.id)
        if incoming_invite:
            try:
                # Make every bot-issued access link one-use in practice. Revoking
                # the exact link on join keeps it unusable after a later kick.
                bot.revoke_chat_invite_link(chat_id, incoming_invite)
            except Exception as e:
                print(f"[free_join_notice] invite revoke failed chat={chat_id} user={user_id}: {e}", flush=True)
        event_date = getattr(update, "date", None)
        if hasattr(event_date, "timestamp"):
            event_timestamp = int(event_date.timestamp())
            event_label = event_date.strftime("%Y-%m-%d %H:%M:%S")
        elif event_date:
            event_timestamp = int(event_date)
            event_label = datetime.fromtimestamp(event_timestamp).strftime("%Y-%m-%d %H:%M:%S")
        else:
            event_timestamp = int(time.time())
            event_label = datetime.fromtimestamp(event_timestamp).strftime("%Y-%m-%d %H:%M:%S")

        event_key = f"{chat_id}:{user_id}:{event_timestamp}"
        try:
            free_join_admin_notices_col.insert_one({
                "_id": event_key,
                "chat_id": chat_id,
                "user_id": user_id,
                "joined_at": event_timestamp,
                "created_at": datetime.now(),
            })
        except DuplicateKeyError:
            return

        access_type = sub.get("subscription_type")
        if access_type == "free_trial":
            duration = (trial or {}).get("duration_minutes")
            duration_label = _free_trial_display_name(duration) if duration is not None else "Free trial"
            access_label = f"Free trial · {duration_label}"
        else:
            duration = channel.get("free_expiry_minutes")
            duration_label = format_label(duration) if duration and duration != "lifetime" else "Lifetime"
            access_label = f"Free group · {duration_label}"

        display_name = " ".join(filter(None, [getattr(user, "first_name", None), getattr(user, "last_name", None)]))
        display_name = display_name or "Telegram user"
        username = getattr(user, "username", None)
        username_text = f"@{escape(username)}" if username else "Not set"
        user_link = f'<a href="tg://user?id={user_id}">{escape(display_name)}</a>'
        chat_type = "Channel" if getattr(update.chat, "type", "") == "channel" else "Group"
        body = (
            "🆓 <b>Free access join</b>\n\n"
            f"<b>{chat_type}:</b> {escape(channel.get('name') or getattr(update.chat, 'title', None) or str(chat_id))}\n"
            f"<b>Access:</b> {escape(access_label)}\n"
            f"<b>User:</b> {user_link}\n"
            f"<b>Username:</b> {username_text}\n"
            f"<b>User ID:</b> <code>{user_id}</code>\n"
            f"<b>Joined:</b> {event_label}"
        )
        markup = InlineKeyboardMarkup().add(
            InlineKeyboardButton(
                "🚫 Remove from chat",
                callback_data=f"freeevict_{chat_id}_{user_id}_{event_timestamp}",
            )
        )
        admin_ids = sorted(ADMIN_USER_IDS or ({ADMIN_ID} if ADMIN_ID else set()))
        for admin_id in admin_ids:
            try:
                bot.send_message(
                    admin_id, body, parse_mode="HTML", reply_markup=markup,
                    vanish_delay=None,
                )
            except Exception as e:
                print(f"[free_join_notice] failed admin={admin_id} chat={chat_id} user={user_id}: {e}", flush=True)
    except Exception as e:
        print(f"[free_join_notice] failed to process chat={getattr(getattr(update, 'chat', None), 'id', '?')} user={getattr(user, 'id', '?')}: {e}", flush=True)

def untrack_chat_member(chat_id, user_id):
    try:
        chat_members_col.delete_one({"chat_id": chat_id, "user_id": user_id})
    except Exception:
        pass

def record_tracked_chat(chat_id, chat_type=None, chat_obj=None):
    """Remember that the bot is a member of this group/channel, so its member
    data can be collected and used for /remove all and similar commands."""
    if not chat_id:
        return
    doc = {
        "chat_id": int(chat_id),
        "type": chat_type,
        "active": True,
        "joined_at": datetime.now(),
    }
    if chat_obj:
        try:
            if getattr(chat_obj, 'title', None):
                doc["title"] = chat_obj.title
            if getattr(chat_obj, 'username', None):
                doc["username"] = chat_obj.username
        except Exception:
            pass
    try:
        tracked_chats_col.update_one({"chat_id": int(chat_id)}, {"$set": doc}, upsert=True)
    except Exception:
        pass

def untrack_chat(chat_id):
    try:
        tracked_chats_col.update_one({"chat_id": int(chat_id)}, {"$set": {"active": False}})
    except Exception:
        pass

def sync_chat_admins(chat_id):
    """Fetch and store the admins of a chat the bot belongs to.

    Telegram only lets bots read the ADMIN list of a chat — it provides no API
    to enumerate all (non-admin) members, so admins are the only "existing
    members" the bot can backfill automatically. Everyone else is collected
    passively (messages, joins/leaves) from the moment the bot joins."""
    try:
        admins = bot.get_chat_administrators(chat_id)
        admin_ids = []
        for a in admins:
            if not a.user:
                continue
            try:
                uid = int(a.user.id)
            except (TypeError, ValueError):
                continue
            admin_ids.append(uid)
            track_chat_member(chat_id, uid, getattr(a.user, 'username', None), getattr(a.user, 'first_name', None))
        tracked_chats_col.update_one(
            {"chat_id": int(chat_id)},
            {"$set": {"admin_ids": admin_ids, "last_synced": datetime.now()}},
            upsert=True
        )
    except Exception:
        pass

def sync_all_tracked_chats():
    """Re-sync admins for every chat the bot belongs to (used on startup)."""
    try:
        for doc in tracked_chats_col.find({"active": True}):
            sync_chat_admins(doc['chat_id'])
    except Exception:
        pass

# In-memory shopping cart per user: {user_id: [ {channel_id, name, t, price}, ... ]}
# Intentionally NOT persisted to Mongo — carts are transient (pre-payment); if the bot restarts
# mid-browsing the user just re-adds items, no paid transaction data is ever at risk.
user_carts = {}
_bundle_nav_state = {}  # chat_id -> {screenshots, current_index, bundle_id, message_id}

# How old data has to be before /cleanup will offer to delete it
CLEANUP_PAYMENTS_DAYS = 180   # keep itemized payment logs for 6 months; lifetime totals in counters_col are unaffected
CLEANUP_SEENUSERS_DAYS = 90   # drop "seen user" tracking for people inactive 90+ days (only affects /broadcast reach)

# --- AUTO-VANISH SYSTEM ---
# Ordinary command replies and button-driven menus auto-delete on their configured timers.
# Prompts awaiting a text/photo reply (register_next_step_handler) are kept visible until
# the recipient responds or cancels, including prompts opened from inline buttons.
MENU_VANISH_SECONDS = 90        # 90 seconds of inactivity on a button-driven menu
COMMAND_VANISH_SECONDS = 90     # how long a /command reply or any regular bot message stays visible
PAYMENT_VANISH_SECONDS = 120    # 2 minutes for the QR code AFTER 'I Have Paid' is clicked (so user can come back)
ADMIN_REPLY_VANISH_SECONDS = 90 # how long admin confirmation/error replies stay before auto-deleting
SYNC_VANISH_SECONDS = 90        # how long /sync's long member-list replies stay before auto-deleting
QR_SHOW_SECONDS = 120           # how long the initial QR is shown before 'I Have Paid' is clicked (2 minutes)
DEFAULT_VANISH_SECONDS = 90     # fallback for bot messages/replies that don't have a custom vanish rule
APPROVED_VANISH_SECONDS = 300   # 5 minutes for payment approval/rejection confirmation before auto-vanishing
# Permanent messages (never auto-vanish, delay=None passed explicitly at their call sites):
#   - the "please wait for admin approval" message shown after a payment screenshot is sent
#     (deleted explicitly the moment admin approves/rejects, not on a timer — see
#     _clear_pending_review_messages)
#   - the join-link message sent to the user once admin approves their payment
#   - the approve/reject confirmation shown to the admin

pending_deletes = {}  # (chat_id, message_id) -> Timer
pending_review_messages = {}  # token -> {'user_chat_id':..., 'user_msg_id':..., 'admin_chat_id':..., 'admin_msg_id':...}
last_bot_msg = {}    # user_id -> (chat_id, message_id)  — for animated dismissal of old replies

def cancel_delete(chat_id, message_id):
    key = (chat_id, message_id)
    timer = pending_deletes.pop(key, None)
    if timer:
        timer.cancel()

def schedule_delete(chat_id, message_id, delay=MENU_VANISH_SECONDS):
    """(Re)schedules a message for deletion after `delay` seconds. Calling this again on the
    same message (e.g. after editing it) simply resets the countdown. Pass delay=None for a
    message that should never auto-vanish — cancels any previously scheduled deletion for it
    and schedules nothing new."""
    cancel_delete(chat_id, message_id)
    if delay is None:
        return
    key = (chat_id, message_id)
    def _delete():
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
        pending_deletes.pop(key, None)
    timer = Timer(delay, _delete)
    timer.daemon = True
    pending_deletes[key] = timer
    timer.start()

_original_send_message = bot.send_message
_original_reply_to = bot.reply_to
_original_send_photo = bot.send_photo

def _vanishing_send_message(chat_id, text, *args, **kwargs):
    vanish_delay = kwargs.pop('vanish_delay', DEFAULT_VANISH_SECONDS)
    msg = _original_send_message(chat_id, text, *args, **kwargs)
    if msg and getattr(msg, 'message_id', None) and vanish_delay is not None:
        schedule_delete(chat_id, msg.message_id, vanish_delay)
    return msg


def _vanishing_reply_to(message, text, *args, **kwargs):
    vanish_delay = kwargs.pop('vanish_delay', DEFAULT_VANISH_SECONDS)
    msg = _original_reply_to(message, text, *args, **kwargs)
    if msg and getattr(msg, 'message_id', None) and vanish_delay is not None:
        try:
            schedule_delete(msg.chat.id, msg.message_id, vanish_delay)
        except Exception:
            pass
    return msg


def _vanishing_send_photo(chat_id, photo, *args, **kwargs):
    vanish_delay = kwargs.pop('vanish_delay', DEFAULT_VANISH_SECONDS)
    msg = _original_send_photo(chat_id, photo, *args, **kwargs)
    if msg and getattr(msg, 'message_id', None) and vanish_delay is not None:
        schedule_delete(chat_id, msg.message_id, vanish_delay)
    return msg


bot.send_message = _vanishing_send_message
bot.reply_to = _vanishing_reply_to
bot.send_photo = _vanishing_send_photo

def _queue_outgoing_message_reactions(result, chat_id):
    messages = result if isinstance(result, (list, tuple)) else (result,)
    for message in messages:
        message_id = getattr(message, 'message_id', None)
        if message_id is None:
            continue
        message_chat_id = getattr(getattr(message, 'chat', None), 'id', chat_id)
        try:
            queue_reaction(message_chat_id, message_id)
        except Exception as e:
            print(f"[auto-react] couldn't queue outgoing chat={message_chat_id} message={message_id}: {e}")


def _install_outgoing_reaction_wrapper(method_name):
    original_method = getattr(bot, method_name, None)
    if not callable(original_method):
        return

    def _send_and_react(*args, **kwargs):
        chat_id = kwargs.get('chat_id', args[0] if args else None)
        result = original_method(*args, **kwargs)
        _queue_outgoing_message_reactions(result, chat_id)
        return result

    setattr(bot, method_name, _send_and_react)


for _outgoing_method_name in (
    'send_message', 'send_photo', 'send_audio', 'send_document', 'send_video',
    'send_animation', 'send_voice', 'send_video_note', 'send_sticker',
    'send_media_group', 'send_location', 'send_venue', 'send_contact',
    'send_poll', 'send_dice', 'send_game', 'send_invoice', 'send_paid_media',
    'send_live_photo', 'send_checklist', 'send_rich_message',
):
    _install_outgoing_reaction_wrapper(_outgoing_method_name)

def _clear_pending_review_messages(token, current_admin_msg_id=None):
    entry = pending_review_messages.pop(token, None)
    if not entry:
        return
    # Delete the user's "Receipt sent for verification" message
    user_chat_id = entry.get('user_chat_id')
    user_msg_id = entry.get('user_msg_id')
    if user_chat_id and user_msg_id:
        cancel_delete(user_chat_id, user_msg_id)
        try:
            bot.delete_message(user_chat_id, user_msg_id)
        except Exception:
            pass
    # If there was a different admin message (e.g. initial alert vs /pending review),
    # clean up the other message so no stale buttons remain. Do NOT delete current_admin_msg_id.
    admin_chat_id = entry.get('admin_chat_id')
    admin_msg_id = entry.get('admin_msg_id')
    if admin_chat_id and admin_msg_id and current_admin_msg_id and admin_msg_id != current_admin_msg_id:
        cancel_delete(admin_chat_id, admin_msg_id)
        try:
            bot.delete_message(admin_chat_id, admin_msg_id)
        except Exception:
            pass

def _update_review_message(chat_id, message_id, text, is_photo=True, delay=APPROVED_VANISH_SECONDS,
                          message_obj=None):
    """Update admin review message (photo caption or text), remove buttons, and schedule vanish after delay (5 mins)."""
    cancel_delete(chat_id, message_id)
    is_rich_media = bool(message_obj and getattr(message_obj, "rich_message", None))
    if is_rich_media and InputRichMessage is not None:
        try:
            # Completed review screens no longer need the uploaded receipt or its
            # action buttons, so replace the rich message body with the result text.
            bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                rich_message=InputRichMessage(markdown=text),
            )
        except Exception as e:
            print(f"[_update_review_message] rich review edit failed: {e}", flush=True)
            try:
                bot.edit_message_caption(caption=text, chat_id=chat_id, message_id=message_id,
                                         reply_markup=None, parse_mode="Markdown")
            except Exception:
                try:
                    bot.edit_message_caption(caption=text, chat_id=chat_id, message_id=message_id,
                                             reply_markup=None)
                except Exception as fallback_error:
                    print(f"[_update_review_message] photo caption edit failed: {fallback_error}")
    elif is_photo:
        try:
            bot.edit_message_caption(caption=text, chat_id=chat_id, message_id=message_id, reply_markup=None, parse_mode="Markdown")
        except Exception:
            try:
                bot.edit_message_caption(caption=text, chat_id=chat_id, message_id=message_id, reply_markup=None)
            except Exception as e:
                print(f"[_update_review_message] photo caption edit failed: {e}")
    else:
        try:
            bot.edit_message_text(text=text, chat_id=chat_id, message_id=message_id, reply_markup=None, parse_mode="Markdown")
        except Exception:
            try:
                bot.edit_message_text(text=text, chat_id=chat_id, message_id=message_id, reply_markup=None)
            except Exception as e:
                print(f"[_update_review_message] text edit failed: {e}")
    if delay is not None:
        schedule_delete(chat_id, message_id, delay)


def send_menu(chat_id, text, reply_markup=None, parse_mode=None, delay=MENU_VANISH_SECONDS):
    """Send a button-driven menu message; it self-deletes after `delay` seconds of inactivity."""
    msg = bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode)
    schedule_delete(chat_id, msg.message_id, delay)
    return msg

def edit_menu(chat_id, message_id, text, reply_markup=None, parse_mode=None, delay=MENU_VANISH_SECONDS, message_obj=None):
    """Edit a button-driven menu message in place, and reset its vanish timer.
    If the message to edit is a photo message or editing fails, we delete it and send a fresh text message."""
    is_photo = False
    if message_obj and getattr(message_obj, 'photo', None):
        is_photo = True

    if is_photo:
        cancel_delete(chat_id, message_id)
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
        msg = bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode)
        schedule_delete(chat_id, msg.message_id, delay)
    else:
        try:
            bot.edit_message_text(text, chat_id, message_id, reply_markup=reply_markup, parse_mode=parse_mode)
            schedule_delete(chat_id, message_id, delay)
        except Exception:
            # Fallback: Delete and send fresh text message
            cancel_delete(chat_id, message_id)
            try:
                bot.delete_message(chat_id, message_id)
            except Exception:
                pass
            msg = bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode)
            schedule_delete(chat_id, msg.message_id, delay)


def _rich_button_style(button):
    label = str(getattr(button, "text", "") or "").lower()
    callback_data = str(getattr(button, "callback_data", "") or "")
    forced_style = getattr(button, "_rich_style_override", None)
    if forced_style in ("danger", "success", "primary", "link"):
        return forced_style
    explicit_style = getattr(button, "style", None)
    if explicit_style in ("danger", "success", "primary", "link"):
        return explicit_style
    if callback_data in ("main_menu_back", "admin_home"):
        return "primary"
    if callback_data in ("main_channels", "main_obundles", "main_offers", "main_free_groups"):
        return "success"
    if callback_data.startswith(("browse_", "manage_")) and re.match(r"^\s*(?:✓\s*)?[1-3]\.\s", label):
        return "success"
    if re.search(r"\b(save|confirm|approve|pay|checkout|continue|join|enable|add|accept|submit|verify)\b", label):
        return "success"
    return "link"


def _rich_buttons_html(markup):
    """Convert supported inline keyboard buttons to colored in-message buttons."""
    if not isinstance(markup, InlineKeyboardMarkup):
        return None
    parts = []
    for row in getattr(markup, "keyboard", None) or []:
        buttons = []
        for button in row:
            # Rich buttons accept custom emoji in their HTML label.
            fallback_icon = getattr(button, "_custom_icon_fallback", None)
            label = escape(str(getattr(button, "text", "") or ""))
            emoji_id = getattr(button, "icon_custom_emoji_id", None)
            if emoji_id and fallback_icon:
                label = f'<tg-emoji emoji-id="{escape(str(emoji_id), quote=True)}">{escape(fallback_icon)}</tg-emoji> {label}'
            callback_data = getattr(button, "callback_data", None)
            url = getattr(button, "url", None)
            style = _rich_button_style(button)
            if callback_data is not None:
                data = escape(str(callback_data), quote=True)
                buttons.append(f'<tg-button type="callback_data" style="{style}" data="{data}">{label}</tg-button>')
            elif url:
                target = escape(str(url), quote=True)
                forced_style = getattr(button, "_rich_style_override", None)
                style = _rich_button_style(button)
                if style == "link":
                    # `link` is callback-only. Omit styling for an explicitly
                    # transparent URL button; otherwise retain Contact Admin's
                    # existing green automatic style.
                    style_attr = "" if forced_style == "link" else ' style="success"'
                else:
                    style_attr = f' style="{style}"'
                buttons.append(f'<tg-button type="url"{style_attr} url="{target}">{label}</tg-button>')
            else:
                # Preserve unsupported Telegram button types by leaving the whole
                # message on its existing inline keyboard.
                return None
        if buttons:
            parts.append("<tg-button-row>" + "".join(buttons) + "</tg-button-row>")
    return "".join(parts)


def _rich_body(text, parse_mode):
    mode = getattr(parse_mode, "value", parse_mode)
    if mode and str(mode).lower() == "html":
        body = str(text or "")
    elif mode and str(mode).lower() == "markdown":
        return "html", _telegram_markdown_to_rich_html(text)
    elif mode is None:
        body = escape(str(text or ""))
    else:
        # MarkdownV2 and entity offsets differ from Rich Message Markdown.
        return None, None
    paragraphs = [p for p in body.split("\n\n") if p]
    return "html", "".join(f"<p>{p.replace(chr(10), '<br>')}</p>" for p in paragraphs)


def _telegram_markdown_to_rich_html(text):
    """Convert the bot's legacy Telegram Markdown copy to safe Rich Message HTML."""
    source = str(text or "")
    protected = []

    def hold(html):
        token = f"RICHMARKDOWN{len(protected)}TOKEN"
        protected.append((token, html))
        return token

    # Keep escaped Markdown punctuation literal and protect code/link content
    # before escaping the surrounding text and converting emphasis markers.
    source = re.sub(
        r"\\([_*`\[\]\\])",
        lambda match: hold(escape(match.group(1))),
        source,
    )
    source = re.sub(
        r"`([^`\n]+)`",
        lambda match: hold(f"<code>{escape(match.group(1))}</code>"),
        source,
    )
    source = re.sub(
        r"\[([^\]\n]+)\]\(((?:https?|tg)://[^\s)]+)\)",
        lambda match: hold(
            f'<a href="{escape(match.group(2), quote=True)}">{escape(match.group(1))}</a>'
        ),
        source,
    )

    body = escape(source)
    body = re.sub(r"(?<!\\)\*(\S(?:[^\n]*?\S)?)\*(?!\*)", r"<b>\1</b>", body)
    body = re.sub(r"(?<!\\)_(\S(?:[^\n]*?\S)?)_(?!_)", r"<i>\1</i>", body)
    body = re.sub(r"\\([*_`\[\]\\])", r"\1", body)
    body = "".join(f"<p>{paragraph.replace(chr(10), '<br>')}</p>"
                   for paragraph in body.split("\n\n") if paragraph)
    # Later placeholders can contain earlier placeholders (for example, an
    # escaped underscore inside a Markdown link). Resolve the outer token first.
    for token, html in reversed(protected):
        body = body.replace(token, html)
    return body


def _build_rich_input(text, markup, parse_mode="HTML", media=None, media_kind=None,
                      media_buttons_after_media=None):
    buttons_html = _rich_buttons_html(markup)
    if buttons_html is None:
        return None
    # Only this function may add tg-button markup to a Rich Message. Strip any
    # such tags already present in message copy before appending trusted buttons.
    text = _strip_rich_button_tags_from_plain_text(text)
    content_type, body = _rich_body(text, parse_mode)
    if content_type is None:
        return None
    media_buttons_html = (
        _rich_buttons_html(media_buttons_after_media)
        if media_buttons_after_media is not None else ""
    )
    if media_buttons_html is None:
        return None
    if media is not None:
        media_id = "bot_media"
        media_spoiler = bool(getattr(media, "has_spoiler", False))
        spoiler_attr = " tg-spoiler" if media_spoiler else ""
        if media_kind == "photo":
            media_tag = f'<img src="tg://photo?id={media_id}"{spoiler_attr}/>'
        elif media_kind == "video":
            media_tag = f'<video src="tg://video?id={media_id}"{spoiler_attr}></video>'
        elif media_kind == "document":
            media_tag = f'<tg-document src="tg://document?id={media_id}"></tg-document>'
        else:
            return None
        if media_buttons_html:
            caption_body = body
            body = f"<figure>{media_tag}</figure>{media_buttons_html}"
            if caption_body:
                body += f"<p>{caption_body}</p>"
            body += buttons_html
        elif body:
            media_tag = f"<figure>{media_tag}<figcaption>{body}</figcaption></figure>"
            body = media_tag + buttons_html
        else:
            body = media_tag + buttons_html
        media = [InputRichMessageMedia(id=media_id, media=media)]
    else:
        body += buttons_html
    return InputRichMessage(html=body, media=media)


def _edit_rich_media_message(chat_id, message_id, text, markup, media_kind, file_id,
                             parse_mode="HTML", media_buttons_after_media=None):
    """Refresh a rich media menu while keeping its embedded colored buttons."""
    if InputRichMessage is None or InputRichMessageMedia is None:
        return False
    if media_kind == "photo":
        media_input = InputMediaPhoto(media=file_id, has_spoiler=True)
    elif media_kind == "video":
        media_input = InputMediaVideo(media=file_id, has_spoiler=True)
    elif media_kind == "document":
        media_input = InputMediaDocument(media=file_id)
    else:
        return False
    rich = _build_rich_input(
        text, markup, parse_mode, media=media_input, media_kind=media_kind,
        media_buttons_after_media=media_buttons_after_media,
    )
    if rich is None:
        return False
    try:
        bot.edit_message_text(chat_id=chat_id, message_id=message_id, rich_message=rich)
        return True
    except Exception as exc:
        print(f"[rich_buttons] rich media edit failed; keeping current menu controls: {exc}", flush=True)
        return False


def _rich_send_options(kwargs):
    """Translate sendMessage options that also exist on sendRichMessage."""
    kwargs = dict(kwargs)
    if kwargs.get("entities") is not None or kwargs.get("caption_entities") is not None:
        return None
    options = {}
    allowed = (
        "business_connection_id", "message_thread_id", "direct_messages_topic_id",
        "disable_notification", "protect_content", "allow_paid_broadcast",
        "message_effect_id", "suggested_post_parameters", "reply_parameters",
    )
    for key in allowed:
        if kwargs.get(key) is not None:
            options[key] = kwargs[key]
    reply_to_message_id = kwargs.get("reply_to_message_id")
    if reply_to_message_id is not None and options.get("reply_parameters") is None:
        options["reply_parameters"] = ReplyParameters(
            message_id=reply_to_message_id,
            allow_sending_without_reply=kwargs.get("allow_sending_without_reply"),
        )
    link_options = kwargs.get("link_preview_options")
    if link_options is not None:
        options["link_preview_options"] = link_options
    elif kwargs.get("disable_web_page_preview"):
        options["link_preview_options"] = LinkPreviewOptions(is_disabled=True)
    unsupported = {
        "timeout", "allow_sending_without_reply", "reply_to_message_id",
        "disable_web_page_preview", "entities", "caption_entities",
        "parse_mode", "reply_markup", "caption", "vanish_delay",
        "thumbnail", "width", "height", "duration", "supports_streaming",
        "has_spoiler", "show_caption_above_media", "cover", "start_timestamp",
    }
    if kwargs.get("link_preview_options") is not None or kwargs.get("disable_web_page_preview"):
        return None
    if any(key not in allowed and key not in unsupported and key not in ("link_preview_options",)
           and value is not None for key, value in kwargs.items()):
        return None
    return options


def _rich_html_with_keyboard(text, markup):
    """Build a Telegram rich message with inline-in-text buttons from an existing menu.

    Existing callback data and URL targets are preserved so current handlers keep
    working. Callers keep their normal inline keyboard as a fallback.
    """
    rich = _build_rich_input(text, markup, parse_mode="HTML")
    return rich.html if rich else None


def _is_inline_keyboard_menu(markup):
    return isinstance(markup, InlineKeyboardMarkup)


_send_message_with_reactions = bot.send_message
_send_photo_with_reactions = bot.send_photo
_send_video_with_reactions = bot.send_video
_send_document_with_reactions = bot.send_document
_reply_to_with_reactions = bot.reply_to
_edit_message_text_original = bot.edit_message_text


def _send_text_with_rich_buttons(chat_id, text, *args, **kwargs):
    markup = kwargs.get("reply_markup")
    if (InputRichMessage is None or not callable(getattr(bot, "send_rich_message", None))
            or args or not _is_inline_keyboard_menu(markup)):
        return _send_message_with_reactions(chat_id, text, *args, **kwargs)
    rich = _build_rich_input(text, markup, kwargs.get("parse_mode"))
    options = _rich_send_options(kwargs)
    if rich is None or options is None:
        return _send_message_with_reactions(chat_id, text, *args, **kwargs)
    delay = kwargs.get("vanish_delay", DEFAULT_VANISH_SECONDS)
    try:
        msg = bot.send_rich_message(chat_id, rich, **options)
    except Exception as exc:
        print(f"[rich_buttons] text send failed; keeping inline keyboard: {exc}", flush=True)
        return _send_message_with_reactions(chat_id, text, *args, **kwargs)
    if msg and getattr(msg, "message_id", None) and delay is not None:
        schedule_delete(chat_id, msg.message_id, delay)
    return msg


def _send_media_with_rich_buttons(media_method, media_kind, original, chat_id, media, *args, **kwargs):
    markup = kwargs.get("reply_markup")
    if (InputRichMessage is None or InputRichMessageMedia is None or args
            or not _is_inline_keyboard_menu(markup)):
        return original(chat_id, media, *args, **kwargs)
    caption = kwargs.get("caption", "")
    if kwargs.get("caption_entities") is not None:
        return original(chat_id, media, *args, **kwargs)
    media_options = {}
    if media_kind == "photo":
        for key in ("has_spoiler", "show_caption_above_media"):
            if kwargs.get(key) is not None:
                media_options[key] = kwargs[key]
        media_input = InputMediaPhoto(media=media, **media_options)
    elif media_kind == "video":
        for key in ("thumbnail", "width", "height", "duration", "supports_streaming",
                    "has_spoiler", "show_caption_above_media", "cover", "start_timestamp"):
            if kwargs.get(key) is not None:
                media_options[key] = kwargs[key]
        media_input = InputMediaVideo(media=media, **media_options)
    else:
        media_input = InputMediaDocument(media=media)
    rich = _build_rich_input(
        caption, markup, kwargs.get("parse_mode"), media=media_input, media_kind=media_kind,
    )
    options = _rich_send_options(kwargs)
    if rich is None or options is None:
        return original(chat_id, media, *args, **kwargs)
    delay = kwargs.get("vanish_delay", DEFAULT_VANISH_SECONDS)
    try:
        msg = bot.send_rich_message(chat_id, rich, **options)
    except Exception as exc:
        print(f"[rich_buttons] {media_kind} send failed; keeping inline keyboard: {exc}", flush=True)
        return original(chat_id, media, *args, **kwargs)
    if msg and getattr(msg, "message_id", None) and delay is not None:
        schedule_delete(chat_id, msg.message_id, delay)
    return msg


def _rich_reply_to(message, text, *args, **kwargs):
    markup = kwargs.get("reply_markup")
    if (InputRichMessage is None or args or not _is_inline_keyboard_menu(markup)):
        return _reply_to_with_reactions(message, text, *args, **kwargs)
    rich = _build_rich_input(text, markup, kwargs.get("parse_mode"))
    options = _rich_send_options(kwargs)
    if rich is None or options is None:
        return _reply_to_with_reactions(message, text, *args, **kwargs)
    options["reply_parameters"] = ReplyParameters(message_id=message.message_id)
    delay = kwargs.get("vanish_delay", DEFAULT_VANISH_SECONDS)
    try:
        msg = bot.send_rich_message(message.chat.id, rich, **options)
    except Exception as exc:
        print(f"[rich_buttons] reply send failed; keeping inline keyboard: {exc}", flush=True)
        return _reply_to_with_reactions(message, text, *args, **kwargs)
    if msg and getattr(msg, "message_id", None) and delay is not None:
        schedule_delete(msg.chat.id, msg.message_id, delay)
    return msg


def _edit_text_with_rich_buttons(*args, **kwargs):
    if kwargs.get("rich_message") is not None:
        return _edit_message_text_original(*args, **kwargs)
    text = kwargs.get("text", args[0] if args else None)
    chat_id = kwargs.get("chat_id", args[1] if len(args) > 1 else None)
    message_id = kwargs.get("message_id", args[2] if len(args) > 2 else None)
    markup = kwargs.get("reply_markup")
    if InputRichMessage is None or not _is_inline_keyboard_menu(markup) or text is None:
        return _edit_message_text_original(*args, **kwargs)
    rich = _build_rich_input(text, markup, kwargs.get("parse_mode"))
    if rich is None or kwargs.get("entities") is not None:
        return _edit_message_text_original(*args, **kwargs)
    options = {}
    for key in ("business_connection_id", "timeout", "inline_message_id"):
        if kwargs.get(key) is not None:
            options[key] = kwargs[key]
    if kwargs.get("link_preview_options") is not None:
        options["link_preview_options"] = kwargs["link_preview_options"]
    elif kwargs.get("disable_web_page_preview"):
        options["link_preview_options"] = LinkPreviewOptions(is_disabled=True)
    try:
        return _edit_message_text_original(
            chat_id=chat_id, message_id=message_id, rich_message=rich, **options,
        )
    except Exception as exc:
        print(f"[rich_buttons] text edit failed; keeping inline keyboard: {exc}", flush=True)
        return _edit_message_text_original(*args, **kwargs)


bot.send_message = _send_text_with_rich_buttons
bot.send_photo = lambda chat_id, photo, *args, **kwargs: _send_media_with_rich_buttons(
    "send_photo", "photo", _send_photo_with_reactions, chat_id, photo, *args, **kwargs
)
bot.send_video = lambda chat_id, video, *args, **kwargs: _send_media_with_rich_buttons(
    "send_video", "video", _send_video_with_reactions, chat_id, video, *args, **kwargs
)
bot.send_document = lambda chat_id, document, *args, **kwargs: _send_media_with_rich_buttons(
    "send_document", "document", _send_document_with_reactions, chat_id, document, *args, **kwargs
)
bot.reply_to = _rich_reply_to
bot.edit_message_text = _edit_text_with_rich_buttons

def send_rich_menu(chat_id, text, reply_markup=None, delay=MENU_VANISH_SECONDS, parse_mode="HTML"):
    """Send a rich menu and retain its normal inline-keyboard fallback."""
    if InputRichMessage is None or not callable(getattr(bot, "send_rich_message", None)):
        msg = bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode)
        schedule_delete(chat_id, msg.message_id, delay)
        return msg
    rich = _build_rich_input(text, reply_markup, parse_mode=parse_mode)
    if not rich:
        msg = bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode)
        schedule_delete(chat_id, msg.message_id, delay)
        return msg
    try:
        msg = bot.send_rich_message(chat_id, rich)
    except Exception as exc:
        print(f"[rich_menu] rich send failed, using inline keyboard: {exc}")
        msg = bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode)
    schedule_delete(chat_id, msg.message_id, delay)
    return msg


def edit_rich_menu(chat_id, message_id, text, reply_markup=None, message_obj=None, delay=MENU_VANISH_SECONDS):
    """Edit a menu as a rich message, replacing media messages when required."""
    if InputRichMessage is None or not callable(getattr(bot, "edit_message_text", None)):
        edit_menu(chat_id, message_id, text, reply_markup=reply_markup, parse_mode="HTML",
                  delay=delay, message_obj=message_obj)
        return None
    rich_html = _rich_html_with_keyboard(text, reply_markup)
    if not rich_html:
        return edit_menu(chat_id, message_id, text, reply_markup=reply_markup,
                         parse_mode="HTML", delay=delay, message_obj=message_obj)
    rich = InputRichMessage(html=rich_html)
    if message_obj and getattr(message_obj, "photo", None):
        cancel_delete(chat_id, message_id)
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
        return send_rich_menu(chat_id, text, reply_markup, delay)
    try:
        bot.edit_message_text(chat_id=chat_id, message_id=message_id, rich_message=rich)
        schedule_delete(chat_id, message_id, delay)
        return message_id
    except Exception as exc:
        print(f"[rich_menu] rich edit failed, replacing with inline keyboard: {exc}")
        cancel_delete(chat_id, message_id)
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
        msg = bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode="HTML")
        schedule_delete(chat_id, msg.message_id, delay)
        return msg


def edit_caption_menu(chat_id, message_id, caption, reply_markup=None, parse_mode=None, delay=MENU_VANISH_SECONDS):
    """Edit a photo message's caption in place, and reset its vanish timer."""
    bot.edit_message_caption(caption=caption, chat_id=chat_id, message_id=message_id, reply_markup=reply_markup, parse_mode=parse_mode)
    schedule_delete(chat_id, message_id, delay)

def send_prompt(chat_id, text, reply_markup=None, parse_mode=None):
    """Send a message that is awaiting a text/photo reply via register_next_step_handler.
    These NEVER auto-vanish, regardless of how the flow was entered (command or button),
    because the person still needs to read it to complete their reply."""
    if chat_id == ADMIN_ID:
        chat_id = current_admin_id()
    return bot.send_message(
        chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode,
        vanish_delay=None,
    )


_register_next_step_handler_original = bot.register_next_step_handler


def _register_next_step_handler_with_prompt_cleanup(message, callback, *args, **kwargs):
    """Keep a reply prompt until the next-step response arrives, then remove it."""
    prompt_chat_id = message.chat.id
    prompt_message_id = message.message_id

    def _handle_reply_and_remove_prompt(reply, *callback_args, **callback_kwargs):
        cancel_delete(prompt_chat_id, prompt_message_id)
        try:
            bot.delete_message(prompt_chat_id, prompt_message_id)
        except Exception:
            pass
        return callback(reply, *callback_args, **callback_kwargs)

    return _register_next_step_handler_original(
        message, _handle_reply_and_remove_prompt, *args, **kwargs,
    )


bot.register_next_step_handler = _register_next_step_handler_with_prompt_cleanup


def send_admin_reply(text, parse_mode=None, reply_markup=None, delay=ADMIN_REPLY_VANISH_SECONDS,
                     admin_user_id=None):
    """Send a confirmation or error reply to the admin that auto-deletes after `delay` seconds
    (default 90 s). Used for one-shot result messages like '✅ Price updated' or '❌ Invalid format'
    so the admin chat stays clean without the admin having to manually dismiss anything."""
    admin_chat_id = admin_user_id or current_admin_id()
    if not admin_chat_id:
        return None
    msg = bot.send_message(admin_chat_id, text, parse_mode=parse_mode, reply_markup=reply_markup)
    schedule_delete(admin_chat_id, msg.message_id, delay)
    return msg

def _safe_reply(message, text, parse_mode=None, delay=COMMAND_VANISH_SECONDS):
    """reply_to works in supergroups, but plain channels don't support message
    replies — there it silently fails and the admin sees nothing. Fall back to
    sending a regular message in that case. The reply auto-vanishes after
    `delay` seconds (default 90 s), keeping group/channel chat clean.
    If a Markdown-formatted message is rejected by Telegram (e.g. an unescaped
    character in a user's name breaks entity parsing), it is re-sent as plain
    text instead of being silently dropped."""
    def _send_with(parse):
        try:
            return bot.reply_to(message, text, parse_mode=parse)
        except Exception:
            try:
                return bot.send_message(message.chat.id, text, parse_mode=parse)
            except Exception:
                return None

    msg = _send_with(parse_mode)
    if msg is None and parse_mode:
        # Telegram rejected the Markdown — resend without formatting
        msg = _send_with(None)
    if msg and getattr(message.chat, 'type', None) in ('group', 'supergroup', 'channel'):
        schedule_delete(message.chat.id, msg.message_id, delay)
    return msg

def track_msg(user_id, msg):
    """Track a replaceable navigation screen and remove the prior one."""
    _remember_outgoing_private_message(msg.chat.id, msg)


_outgoing_message_lock = RLock()


def _remember_outgoing_private_message(chat_id, result):
    """Replace only explicitly tracked private navigation screens."""
    try:
        user_id = int(chat_id)
    except (TypeError, ValueError):
        return
    if user_id <= 0 or result is None:
        return

    messages = result if isinstance(result, (list, tuple)) else (result,)
    sent = next((msg for msg in reversed(messages) if getattr(msg, 'message_id', None)), None)
    if sent is None:
        return
    msg_chat_id = getattr(getattr(sent, 'chat', None), 'id', user_id)
    try:
        msg_chat_id = int(msg_chat_id)
    except (TypeError, ValueError):
        return
    if msg_chat_id <= 0:
        return

    new_entry = (msg_chat_id, sent.message_id)
    with _outgoing_message_lock:
        previous = last_bot_msg.get(user_id)
        if previous == new_entry:
            return
        # Concurrent handlers can finish out of order. Keep the newest Telegram
        # message as the tracked screen and remove a late, stale screen instead.
        if previous and previous[0] == msg_chat_id and previous[1] > sent.message_id:
            stale = True
        else:
            stale = False
            last_bot_msg[user_id] = new_entry
    if stale:
        cancel_delete(msg_chat_id, sent.message_id)
        try:
            bot.delete_message(msg_chat_id, sent.message_id)
        except Exception:
            pass
        return
    if previous:
        previous_chat_id, previous_message_id = previous
        cancel_delete(previous_chat_id, previous_message_id)
        try:
            bot.delete_message(previous_chat_id, previous_message_id)
        except Exception:
            # The previous message may already have vanished or be inaccessible.
            pass

def dismiss_previous(chat_id, user_id):
    """Immediately remove the previous tracked navigation screen for this user."""
    with _outgoing_message_lock:
        entry = last_bot_msg.pop(user_id, None)
    if not entry:
        return
    prev_chat_id, prev_msg_id = entry
    cancel_delete(prev_chat_id, prev_msg_id)
    try:
        bot.delete_message(prev_chat_id, prev_msg_id)
    except Exception:
        pass

def send_command_reply(message, text, reply_markup=None, parse_mode=None):
    """Reply to a typed /command:
    - Previous tracked navigation screen is removed immediately.
    - The bot's new reply auto-vanishes after COMMAND_VANISH_SECONDS.
    Returns the sent Message object."""
    user_id = message.from_user.id
    # Remove the previous tracked screen before sending this command's reply.
    dismiss_previous(message.chat.id, user_id)
    reply = bot.send_message(message.chat.id, text, reply_markup=reply_markup, parse_mode=parse_mode)
    schedule_delete(message.chat.id, reply.message_id, COMMAND_VANISH_SECONDS)
    track_msg(user_id, reply)
    return reply

def record_seen_user(user):
    """Upserts this user into seen_users_col so /broadcast and admin commands can reach them later,
    regardless of whether they ever subscribe to anything. Called explicitly at the
    top of every user-facing entry point (rather than via a catch-all handler) so it
    can never intercept or interfere with /commands, next-step prompts, or callbacks."""
    if not user:
        return
    try:
        seen_users_col.update_one(
            {"user_id": user.id},
            {"$set": {
                "user_id": user.id,
                "first_name": getattr(user, 'first_name', None),
                "last_name": getattr(user, 'last_name', None),
                "username": getattr(user, 'username', None),
                "last_seen": datetime.now(),
            }},
            upsert=True
        )
    except Exception:
        pass

# --- HELPERS ---

def escape_markdown(text):
    """Escapes Telegram Markdown special characters in dynamic strings (usernames, channel titles, etc.)."""
    if not text:
        return ""
    text = str(text)
    for char in ['_', '*', '`', '[']:
        text = text.replace(char, f"\\{char}")
    return text

def format_label(total_minutes):
    """Turns a stored total-minutes duration into a readable 'Xd Xh Xm' label.
    A plan can also be stored with the special key 'lifetime' for permanent access."""
    if str(total_minutes).lower() == "lifetime":
        return "Lifetime ♾️"
    total_minutes = int(total_minutes)
    days, rem = divmod(total_minutes, 1440)
    hours, mins = divmod(rem, 60)
    parts = []
    if days: parts.append(f"{days}d")
    if hours: parts.append(f"{hours}h")
    if mins: parts.append(f"{mins}m")
    return " ".join(parts) if parts else "0m"


def _free_trial_display_name(duration_minutes):
    """Free-trial titles are fixed to their configured duration."""
    return f"Free trial - {format_label(duration_minutes)}"

def _to_bold_serif(text):
    """Use Unicode bold serif letters to approximate a Times-style channel name."""
    styled = []
    for char in str(text):
        if "A" <= char <= "Z":
            styled.append(chr(0x1D400 + ord(char) - ord("A")))
        elif "a" <= char <= "z":
            styled.append(chr(0x1D41A + ord(char) - ord("a")))
        elif "0" <= char <= "9":
            styled.append(chr(0x1D7CE + ord(char) - ord("0")))
        else:
            styled.append(char)
    return "".join(styled)

def parse_duration_and_price(token):
    """'Days:Hours:Mins:Price' -> (total_minutes_str, price_str). Also accepts
    'Lifetime:Price' (or 'Life:Price' / 'Forever:Price') for a permanent plan.
    Raises ValueError if malformed."""
    parts = [p.strip() for p in token.strip().split(':')]

    if len(parts) == 2 and parts[0].lower() in ('lifetime', 'life', 'forever'):
        pr = parts[1]
        if not pr.isdigit():
            raise ValueError("Price must be a whole number")
        return "lifetime", pr

    if len(parts) != 4:
        raise ValueError("Expected Days:Hours:Mins:Price or Lifetime:Price")
    d, h, m, pr = parts
    if not (d.isdigit() and h.isdigit() and m.isdigit() and pr.isdigit()):
        raise ValueError("All parts must be whole numbers")
    total_minutes = int(d) * 1440 + int(h) * 60 + int(m)
    if total_minutes <= 0:
        raise ValueError("Duration must be greater than 0")
    return str(total_minutes), pr

def parse_duration_only(token):
    """'Days:Hours:Mins' -> total_minutes_str. Also accepts 'lifetime' / 'life' / 'forever'
    on its own for a permanent plan. Raises ValueError if malformed."""
    stripped = token.strip()
    if stripped.lower() in ('lifetime', 'life', 'forever'):
        return "lifetime"

    parts = [p.strip() for p in stripped.split(':')]
    if len(parts) != 3:
        raise ValueError("Expected Days:Hours:Mins or 'lifetime'")
    d, h, m = parts
    if not (d.isdigit() and h.isdigit() and m.isdigit()):
        raise ValueError("All parts must be whole numbers")
    total_minutes = int(d) * 1440 + int(h) * 60 + int(m)
    if total_minutes <= 0:
        raise ValueError("Duration must be greater than 0")
    return str(total_minutes)


def get_ordered_plan_items(ch_data):
    """Returns (plan_key, price) pairs in the admin's chosen display order (plan_order
    field). Any plan not yet in plan_order (e.g. just added) is appended at the end in
    its natural order, and stale plan_order entries for deleted plans are ignored."""
    plans = ch_data.get('plans') or {}
    order = ch_data.get('plan_order') or []
    ordered_keys = [k for k in order if k in plans]
    remaining_keys = [k for k in plans if k not in ordered_keys]
    return [(k, plans[k]) for k in ordered_keys + remaining_keys]

def format_plans_text(ch_data):
    plans = ch_data.get('plans') if isinstance(ch_data, dict) and 'plans' in ch_data else ch_data
    if not plans:
        return "No plans set yet."
    items = get_ordered_plan_items(ch_data) if isinstance(ch_data, dict) and 'plans' in ch_data else list(plans.items())
    lines = [f"• {format_label(t)} — ₹{pr}" for t, pr in items]
    return "\n".join(lines)

def _build_paused_plan_selection(ch_data, user_id=None):
    """Plan-picker UI for a paused channel: no pricing is sold, users can instead
    join a waitlist so they're notified the moment the channel is back."""
    unavailable = ch_data.get("availability_status") == "unavailable"
    markup = InlineKeyboardMarkup()
    on_waitlist = False
    if user_id:
        try:
            on_waitlist = waitlist_col.count_documents({"channel_id": ch_data['channel_id'], "user_id": int(user_id)}) > 0
        except Exception:
            pass
    if on_waitlist:
        markup.add(InlineKeyboardButton("✅ You're on the waitlist", callback_data=f"waitlist_{ch_data['channel_id']}"))
    else:
        notify_label = "🔔 Notify me when backup is added" if unavailable else "🔔 𝙉𝙤𝙩𝙞𝙛𝙮 𝙢𝙚 𝙬𝙝𝙚𝙣 𝙞𝙩'𝙨 𝙗𝙖𝙘𝙠"
        markup.add(InlineKeyboardButton(notify_label, callback_data=f"waitlist_{ch_data['channel_id']}"))

    markup.add(InlineKeyboardButton("⬅️ 𝗕𝗮𝗰𝗸 𝘁𝗼 𝗖𝗵𝗮𝗻𝗻𝗲𝗹𝘀", callback_data="cart_browse"))
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    contact_url = contact_admin_url()
    if contact_url:
        markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
    desc_part = f"\n\n📝 <b>About:</b> <b><i>{escape(ch_data['description'])}</i></b>" if ch_data.get('description') else ""
    if unavailable:
        text = (
            f"<b>{escape(ch_data['name'])}</b> was banned or has become unavailable on Telegram.\n\n"
            "Please contact the admin. Tap <b>Notify me when backup is added</b> below, "
            "and I’ll notify you when a backup is ready."
        )
    else:
        text = f"⏸ <b>{escape(ch_data['name'])}</b> is locked 🔒\n\nNo new sign-ups right now.\nJoin the waitlist and I’ll notify you when it’s available again."
    return text, markup

def _build_plan_selection(ch_data, user_id=None):
    """Builds the (text, markup) for the plan-picker of one channel. Tapping a plan adds
    it to the user's cart rather than paying immediately, so multiple channels can be
    bought together in one checkout. Enabled admin-managed free trials for this channel
    are shown separately as one-time 'FREE' offers — they never enter the cart/payment.
    Free trials always render first, above every paid plan, regardless of plan order.
    A paused channel shows the waitlist UI instead of any plans."""
    if ch_data.get('paused'):
        return _build_paused_plan_selection(ch_data, user_id)

    markup = InlineKeyboardMarkup()

    try:
        for tr in free_trials_col.find({"channel_id": ch_data['channel_id'], "enabled": True}).sort("created_at", 1):
            markup.add(InlineKeyboardButton(
                f"🎁 {_free_trial_display_name(tr.get('duration_minutes'))}",
                callback_data=f"trialclaim_{tr['trial_id']}",
                style="success",
            ))
    except Exception:
        pass

    cart_items = get_cart(user_id) if user_id else []
    for p_time, p_price in get_ordered_plan_items(ch_data):
        label = format_label(p_time)
        already_in_cart = any(
            int(item.get('channel_id', 0)) == int(ch_data['channel_id'])
            and str(item.get('t')) == str(p_time)
            for item in cart_items
        )
        selected_mark = "✓ " if already_in_cart else ""
        markup.add(InlineKeyboardButton(
            f"{selected_mark}{label} — ₹{p_price}",
            callback_data=f"cartadd_{ch_data['channel_id']}_{p_time}",
        ))

    markup.add(InlineKeyboardButton("⬅️ 𝗕𝗮𝗰𝗸 𝘁𝗼 𝗖𝗵𝗮𝗻𝗻𝗲𝗹𝘀", callback_data="cart_browse"))
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    contact_url = contact_admin_url()
    if contact_url:
        markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
    desc_part = f"<br><br><br>📝 <b>About:</b> <b><i>{escape(ch_data['description'])}</i></b>" if ch_data.get('description') else ""
    text = ("<code>Yoo 👀</code><br>"
            "<code>Ab yaha tak agaya hai to plan bhi lele dalle 😁</code>"
            f"<br><br><br><code>You're joining:</code> <b>{escape(_to_bold_serif(ch_data['name']))}</b> 👇{desc_part}"
            "<br><br>Choose a plan below:")
    return text, markup


def _channel_preview_media(ch_data):
    """Return normalized photo/video preview entries, including legacy screenshots."""
    entries = ch_data.get('preview_media')
    normalized = []
    if isinstance(entries, list):
        for item in entries:
            if not isinstance(item, dict) or not item.get('file_id'):
                continue
            kind = item.get('type')
            if kind not in ('photo', 'video', 'document'):
                continue
            entry = {'type': kind, 'file_id': item['file_id']}
            if kind == 'document':
                if item.get('mime_type'):
                    entry['mime_type'] = item['mime_type']
                if item.get('file_name'):
                    entry['file_name'] = item['file_name']
            normalized.append(entry)
    if normalized:
        return normalized
    legacy_file_id = ch_data.get('screenshot_file_id')
    return [{'type': 'photo', 'file_id': legacy_file_id}] if legacy_file_id else []


def _send_preview_media(chat_id, item, caption, reply_markup=None, parse_mode='HTML'):
    """Send stored previews with spoiler media and preserve Rich Message buttons."""
    media_type = item.get('type')
    file_id = item.get('file_id')
    options = {
        'caption': caption,
        'reply_markup': reply_markup,
        'parse_mode': parse_mode,
        # The caller owns the preview's lifetime and schedules deletion where needed.
        'vanish_delay': None,
    }
    if media_type == 'document':
        # Documents support rich inline buttons, but Telegram exposes no spoiler flag.
        return bot.send_document(chat_id, file_id, **options)
    if media_type == 'video':
        options['has_spoiler'] = True
        return bot.send_video(chat_id, file_id, **options)
    options['has_spoiler'] = True
    return bot.send_photo(chat_id, file_id, **options)


def _preview_input_media(media_type, file_id, **options):
    """Build a carousel item with Telegram's spoiler effect where supported."""
    media_cls = {
        'video': InputMediaVideo,
        'document': InputMediaDocument,
    }.get(media_type, InputMediaPhoto)
    if media_type in ('photo', 'video'):
        options['has_spoiler'] = True
    return media_cls(file_id, **options)


def _build_rich_preview_collage(media_items, caption, markup):
    """Build one Rich Message containing a photo/video collage and its buttons."""
    if (InputRichMessage is None or InputRichMessageMedia is None
            or not callable(getattr(bot, "send_rich_message", None))
            or not media_items or any(item.get("type") not in ("photo", "video") for item in media_items)):
        return None
    buttons_html = _rich_buttons_html(markup)
    if buttons_html is None:
        return None

    media = []
    blocks = []
    for index, item in enumerate(media_items, start=1):
        media_id = f"channel_preview_{index}"
        media_type = item["type"]
        media_input = _preview_input_media(media_type, item["file_id"])
        media.append(InputRichMessageMedia(id=media_id, media=media_input))
        if media_type == "video":
            blocks.append(f'<video src="tg://video?id={media_id}"></video>')
        else:
            blocks.append(f'<img src="tg://photo?id={media_id}"/>')

    safe_caption = str(caption or "")
    collage = "<tg-collage>" + "".join(blocks)
    collage += "</tg-collage>"
    if safe_caption:
        # Keep channel/plan copy in the regular message body. Telegram styles
        # figcaption text as secondary, muted media-caption copy.
        collage += f"<p>{safe_caption}</p>"
    return InputRichMessage(html=collage + buttons_html, media=media)


def _send_channel_preview(chat_id, ch_data, text, reply_markup, user_id=None, delay=MENU_VANISH_SECONDS):
    """Send previews and plan buttons together, using a collage for photo/video sets."""
    media_items = _channel_preview_media(ch_data)
    if media_items:
        if len(media_items) > 1:
            rich_collage = _build_rich_preview_collage(media_items, text, reply_markup)
            if rich_collage is not None:
                try:
                    msg = bot.send_rich_message(chat_id, rich_collage)
                    schedule_delete(chat_id, msg.message_id, delay)
                    if user_id:
                        track_msg(user_id, msg)
                    return msg
                except Exception as exc:
                    print(f"[channel_preview] rich collage send failed channel={ch_data.get('channel_id')}: {exc}", flush=True)

            # Documents cannot be shown in a photo/video collage. Keep the
            # existing carousel as a fallback for unsupported media or clients.
            index = 0
            navigation_markup = InlineKeyboardMarkup().row(
                InlineKeyboardButton("◀️ Previous", callback_data=f"chprevprev_{ch_data['channel_id']}_{index}"),
                InlineKeyboardButton("Next ▶️", callback_data=f"chprevnext_{ch_data['channel_id']}_{index}"),
            )
            item = media_items[0]
            media_kind = item.get("type", "photo")
            media_input = _preview_input_media(media_kind, item["file_id"])
            rich_carousel = _build_rich_input(
                text, reply_markup, parse_mode="HTML", media=media_input,
                media_kind=media_kind, media_buttons_after_media=navigation_markup,
            )
            if rich_carousel is not None:
                try:
                    msg = bot.send_rich_message(chat_id, rich_carousel)
                    schedule_delete(chat_id, msg.message_id, delay)
                    if user_id:
                        track_msg(user_id, msg)
                    return msg
                except Exception as exc:
                    print(f"[channel_preview] rich carousel send failed channel={ch_data.get('channel_id')}: {exc}", flush=True)

            # Normal Telegram keyboards sit under the caption, so keep this
            # fallback caption short and place navigation in the first row.
            fallback_markup = InlineKeyboardMarkup()
            fallback_markup.row(*navigation_markup.keyboard[0])
            for row in getattr(reply_markup, "keyboard", []) or []:
                fallback_markup.keyboard.append(row)
            caption = f"🎬 Preview {index + 1}/{len(media_items)}"
            msg = _send_preview_media(chat_id, item, caption, fallback_markup, parse_mode='HTML')
            schedule_delete(chat_id, msg.message_id, delay)
            if user_id:
                track_msg(user_id, msg)
            details_msg = bot.send_message(
                chat_id, text, parse_mode="HTML", vanish_delay=delay,
            )
            schedule_delete(chat_id, details_msg.message_id, delay)
            return msg
        else:
            caption = text
        item = media_items[0]
        msg = _send_preview_media(chat_id, item, caption, reply_markup, parse_mode='HTML')
        schedule_delete(chat_id, msg.message_id, delay)
        if user_id:
            track_msg(user_id, msg)
        return msg

    msg = bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode='HTML', vanish_delay=None)
    schedule_delete(chat_id, msg.message_id, delay)
    if user_id:
        track_msg(user_id, msg)
    return msg


@bot.callback_query_handler(func=lambda call: call.data.startswith(('chprevprev_', 'chprevnext_')))
def cb_channel_preview_navigation(call):
    try:
        action, ch_id_text, index_text = call.data.split('_')
        ch_id = int(ch_id_text)
        index = int(index_text)
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid preview button.")
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        bot.answer_callback_query(call.id, "This channel is no longer available.")
        return
    media_items = _channel_preview_media(ch_data)
    if not media_items:
        bot.answer_callback_query(call.id, "No preview media is available.")
        return
    index = (index - 1 if action == 'chprevprev' else index + 1) % len(media_items)
    # Keep free channels on their free join flow while browsing preview media.
    # The paid plan picker would otherwise replace the free join button on every
    # Prev/Next tap, even though the first preview was correctly marked free.
    if ch_data.get('is_free'):
        text, markup = build_free_group_join(ch_data, call.from_user.id)
    else:
        text, markup = _build_plan_selection(ch_data, call.from_user.id)
    navigation_markup = InlineKeyboardMarkup().row(
        InlineKeyboardButton("◀️ Previous", callback_data=f"chprevprev_{ch_id}_{index}"),
        InlineKeyboardButton("Next ▶️", callback_data=f"chprevnext_{ch_id}_{index}"),
    )
    caption = f"🎬 Preview {index + 1}/{len(media_items)}\n\n{text}"
    item = media_items[index]
    try:
        edited_rich = _edit_rich_media_message(
            call.message.chat.id, call.message.message_id, caption, markup,
            item['type'], item['file_id'], parse_mode='HTML',
            media_buttons_after_media=navigation_markup,
        )
        if not edited_rich:
            fallback_markup = InlineKeyboardMarkup()
            fallback_markup.row(*navigation_markup.keyboard[0])
            for row in getattr(markup, "keyboard", []) or []:
                fallback_markup.keyboard.append(row)
            bot.edit_message_media(
                media=_preview_input_media(
                    item['type'], item['file_id'],
                    caption=f"🎬 Preview {index + 1}/{len(media_items)}", parse_mode='HTML',
                ),
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                reply_markup=fallback_markup,
            )
        bot.answer_callback_query(call.id)
    except Exception as e:
        print(f"[channel_preview] carousel edit failed user={call.from_user.id} channel={ch_id}: {e}", flush=True)
        bot.answer_callback_query(call.id, "Couldn't change preview. Please try again.")

def send_plan_selection(chat_id, ch_data, user_id=None):
    """Used for a /start deep-link entry: sends a brand new message.
    Saved photos/videos are shown above the plan buttons."""
    if ch_data.get('is_free'):
        return send_free_group_join(chat_id, ch_data, user_id)
    text, markup = _build_plan_selection(ch_data, user_id)
    if not _channel_preview_media(ch_data):
        msg = send_rich_menu(chat_id, text, markup, delay=COMMAND_VANISH_SECONDS)
        if user_id:
            track_msg(user_id, msg)
        return msg
    return _send_channel_preview(chat_id, ch_data, text, markup, user_id=user_id, delay=COMMAND_VANISH_SECONDS)

def edit_plan_selection(chat_id, message_id, ch_data, user_id=None):
    """Used when a user taps a channel button.
    If the channel has preview media, the current text message is replaced by that media
    and the plan buttons.
    Without a screenshot the message is edited in-place as before."""
    if ch_data.get('is_free'):
        return edit_free_group_join(chat_id, message_id, ch_data, user_id)
    text, markup = _build_plan_selection(ch_data, user_id)
    if _channel_preview_media(ch_data):
        # Delete the existing text message and send a fresh photo message
        cancel_delete(chat_id, message_id)
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
        try:
            return _send_channel_preview(chat_id, ch_data, text, markup, user_id=user_id)
        except Exception:
            # Preview media broken — fallback to plain text
            fallback = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
            schedule_delete(chat_id, fallback.message_id, MENU_VANISH_SECONDS)
            if user_id:
                track_msg(user_id, fallback)
    else:
        edited = edit_rich_menu(chat_id, message_id, text, reply_markup=markup)
        if user_id and getattr(edited, "message_id", None):
            track_msg(user_id, edited)

# --- SHOPPING CART (multi-channel checkout) ---

def get_cart(user_id):
    """Returns the user's in-memory cart. If it's not loaded yet (e.g. right after a
    process restart), the persisted copy in carts_col is restored so an abandoned-cart
    nudge's 'View Cart' button still shows the right items."""
    if user_id not in user_carts:
        try:
            doc = carts_col.find_one({"user_id": int(user_id)})
        except Exception:
            doc = None
        if doc and doc.get('items'):
            user_carts[user_id] = list(doc['items'])
        else:
            user_carts[user_id] = []
    return user_carts[user_id]

def _persist_cart(user_id):
    """Mirror the in-memory cart into carts_col so abandoned carts can be nudged.
    A fresh cart records its created_at; subsequent changes only bump updated_at.
    Any item change re-arms the nudge (nudged=False) so a genuinely new cart session
    can be reminded again — a cart left untouched after its nudge stays marked."""
    items = user_carts.get(user_id) or []
    if not items:
        _clear_persisted_cart(user_id)
        return
    try:
        carts_col.update_one(
            {"user_id": int(user_id)},
            {"$set": {"items": items, "updated_at": datetime.now(), "nudged": False},
             "$setOnInsert": {"created_at": datetime.now()}},
            upsert=True
        )
    except Exception:
        pass

def _clear_persisted_cart(user_id):
    try:
        carts_col.delete_one({"user_id": int(user_id)})
    except Exception:
        pass

def cart_total(items):
    return sum(int(i['price']) for i in items)

def bundle_discount(items):
    """Compatibility helper for the existing cart: custom bundles are separate
    products, so a normal cart is always charged at its itemized total."""
    return 0, cart_total(items)

def add_to_cart(user_id, ch_id, t):
    """Adds a channel+plan to the user's cart. Returns the channel doc, or None if the
    plan no longer exists or the channel is paused. Adding the same channel+plan twice
    is a no-op (no duplicates)."""
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data or ch_data.get('paused') or t not in ch_data.get('plans', {}):
        return None
    price = int(ch_data['plans'][t])
    items = get_cart(user_id)
    for i in items:
        if i['channel_id'] == ch_id and i['t'] == t:
            return ch_data  # already in cart
    items.append({"channel_id": ch_id, "name": ch_data['name'], "t": t, "price": price})
    _persist_cart(user_id)
    return ch_data

def build_cart_summary(user_id):
    """Builds the (text, markup) for the cart summary / checkout screen."""
    items = get_cart(user_id)
    if not items:
        text = "Your cart is empty.\n\nBrowse the available channels to get started."
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("😍 𝗕𝗿𝗼𝘄𝘀𝗲 𝗖𝗵𝗮𝗻𝗻𝗲𝗹𝘀", callback_data="cart_browse"))
        contact_url = contact_admin_url()
        if contact_url:
            markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
        markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
        markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
        return text, markup

    lines = ["<b>Your cart</b>\n"]
    for i in items:
        lines.append(f"✓ {escape(i['name'])} — {format_label(i['t'])} — ₹{i['price']}")
    total = cart_total(items)
    discount, grand_total = bundle_discount(items)
    lines.append(f"\nSubtotal: ₹{total}")
    lines.append(f"<b>Total: ₹{grand_total}</b>")
    text = "\n".join(lines)

    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("➕ 𝘼𝙙𝙙 𝘼𝙣𝙤𝙩𝙝𝙚𝙧 𝘾𝙝𝙖𝙣𝙣𝙚𝙡", callback_data="cart_browse"))
    markup.add(InlineKeyboardButton(f"✅ 𝘾𝙝𝙚𝙘𝙠𝙤𝙪𝙩 & 𝙋𝙖𝙮 ₹{grand_total}", callback_data="cart_checkout"))
    markup.add(InlineKeyboardButton("🗑 𝗖𝗹𝗲𝗮𝗿 𝗖𝗮𝗿𝘁", callback_data="cart_clear_ask"))
    contact_url = contact_admin_url()
    if contact_url:
        markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    return text, markup

RANK_BADGES = {1: "1.", 2: "2.", 3: "3."}  # top three positions
CHANNEL_NEW_TAG = "⁽ᴺᴱᵂ⁾"
CHANNEL_FREE_TAG = "⁽ᶠᴿᴱᴱ⁾˖✧"
SMALL_TAG_CHARS = str.maketrans({
    "A": "ᴬ", "B": "ᴮ", "C": "ᶜ", "D": "ᴰ", "E": "ᴱ", "F": "ᶠ",
    "G": "ᴳ", "H": "ᴴ", "I": "ᴵ", "J": "ᴶ", "K": "ᴷ", "L": "ᴸ",
    "M": "ᴹ", "N": "ᴺ", "O": "ᴼ", "P": "ᴾ", "Q": "Q", "R": "ᴿ",
    "S": "ˢ", "T": "ᵀ", "U": "ᵁ", "V": "ⱽ", "W": "ᵂ", "X": "ˣ",
    "Y": "ʸ", "Z": "ᶻ", "0": "⁰", "1": "¹", "2": "²", "3": "³",
    "4": "⁴", "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
})

def format_small_tag(tag):
    text = " ".join(str(tag).strip().upper().split())
    return f"⁽{text.translate(SMALL_TAG_CHARS)}⁾˖✧" if text else ""

def recently_added_channel_ids(admin_id=None):
    """Return all channels created in the last 24 hours plus admin-marked legacy channels."""
    if admin_id is None:
        admin_id = ADMIN_ID
    docs = list(channels_col.find({"admin_id": admin_id}))
    cutoff = datetime.now().timestamp() - (24 * 60 * 60)
    recent_ids = set()
    for doc in docs:
        created_at = doc.get('created_at')
        if created_at is None:
            object_id = doc.get('_id')
            try:
                if not isinstance(object_id, ObjectId):
                    object_id = ObjectId(str(object_id))
                created_at = object_id.generation_time.replace(tzinfo=None)
                channels_col.update_one(
                    {"_id": doc['_id'], "created_at": {"$exists": False}},
                    {"$set": {"created_at": created_at}},
                )
            except Exception:
                continue
        try:
            if created_at.timestamp() >= cutoff and doc.get('channel_id') is not None:
                recent_ids.add(doc['channel_id'])
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
        if doc.get('manual_new') is True and doc.get('channel_id') is not None:
            recent_ids.add(doc['channel_id'])
    # Remove the old single-channel marker left by earlier versions.
    channels_col.update_many(
        {"admin_id": admin_id, "is_new": {"$exists": True}},
        {"$unset": {"is_new": ""}},
    )
    return recent_ids

def channel_status_tags(ch, recent_channel_ids=None):
    """Small status tags shared by user and admin channel lists."""
    tags = []
    if recent_channel_ids is None:
        recent_channel_ids = recently_added_channel_ids(ch.get('admin_id', ADMIN_ID))
    if ch.get('channel_id') in recent_channel_ids:
        tags.append(CHANNEL_NEW_TAG)
    if ch.get('is_free'):
        tags.append(CHANNEL_FREE_TAG)
    for custom_tag in ch.get('custom_tags', []):
        formatted = format_small_tag(custom_tag)
        if formatted:
            tags.append(formatted)
    return " ".join(tags)

def get_sorted_channels(admin_id, include_free=True):
    """Returns all of this admin's channels sorted by their manually-assigned 'order'
    field (lower = earlier). Channels without an order yet (e.g. just created) sort
    after ordered ones, in their natural DB order, until normalized by
    _ensure_channel_order(). If include_free is False, free groups are excluded."""
    query = {"admin_id": admin_id}
    if not include_free:
        query["is_free"] = {"$ne": True}
    docs = list(channels_col.find(query))
    ordered = sorted((d for d in docs if 'order' in d), key=lambda d: d['order'])
    unordered = [d for d in docs if 'order' not in d]
    return ordered + unordered

def _ensure_channel_order(admin_id):
    """Normalizes every channel's 'order' field to a clean contiguous 1..N sequence
    matching their current sort position, persisting it. Called before showing/using
    the reorder menu so swaps always work against clean, gapless values."""
    channels = get_sorted_channels(admin_id)
    for i, ch in enumerate(channels, start=1):
        if ch.get('order') != i:
            channels_col.update_one({"channel_id": ch['channel_id']}, {"$set": {"order": i}})
            ch['order'] = i
    return channels

def channel_button_label(ch, position, recent_channel_ids=None):
    """Clean minimal style: top-3 by position get a medal + name, everything else gets
    a plain running number + name. Paused channels are marked with ⏸ after the number."""
    name = str(ch.get('name') or "Channel")
    # Older/imported channel titles may begin with a plus decoration. Don't
    # repeat that icon in the premium/free group picker labels.
    name = re.sub(r"^\s*(?:➕|🔷|🔹|✚|✛|✜|\+)\s*", "", name)
    state_prefix = "⏸ " if ch.get('paused') else ""
    badge = RANK_BADGES.get(position)
    tags = channel_status_tags(ch, recent_channel_ids)
    number_prefix = f"{badge} " if badge else f"{position}. "
    tag_suffix = f"   {tags}" if tags else ""
    # Telegram inline buttons have limited width, especially in two-column lists.
    # Keep long channel titles from running into the rounded button edge; the full
    # channel title is shown after the user opens its details.
    max_label_chars = 22
    available_name_chars = max(6, max_label_chars - len(number_prefix) - len(state_prefix) - len(tag_suffix))
    if len(name) > available_name_chars:
        name = name[:available_name_chars - 1].rstrip() + "…"
    return f"{number_prefix}{state_prefix}{name}{tag_suffix}"

def channel_list_button(label, ch, callback_data, position=None, highlight_top_three=False):
    """Build a channel button using its admin-selected color, if present."""
    global_style = get_global_button_style()
    configured_style = ch.get("button_style")
    category_style = get_button_style_override("channel")
    if configured_style == "default":
        native_style, rich_style = None, "link"
    elif configured_style in ("success", "primary", "danger"):
        native_style = rich_style = configured_style
    elif category_style in ("default", "link"):
        native_style, rich_style = None, "link"
    elif category_style in ("success", "primary", "danger"):
        native_style = rich_style = category_style
    elif global_style in ("default", "link"):
        native_style, rich_style = None, "link"
    elif global_style in ("success", "primary", "danger"):
        native_style = rich_style = global_style
    elif highlight_top_three and position in RANK_BADGES:
        native_style = rich_style = "success"
    else:
        native_style = rich_style = None

    button = InlineKeyboardButton(label, callback_data=callback_data, style=native_style)
    individual_style = get_individual_button_style(getattr(button, "_style_catalog_id", None))
    if individual_style in ("default", "link"):
        native_style, rich_style = None, "link"
    elif individual_style in ("success", "primary", "danger"):
        native_style = rich_style = individual_style
    button.style = native_style
    if rich_style:
        button._rich_style_override = rich_style
    elif hasattr(button, "_rich_style_override"):
        delattr(button, "_rich_style_override")
    return button


def _add_channel_buttons(markup, buttons):
    """Add aligned channel buttons in two columns, numbered down each column."""
    if not buttons:
        return
    paired_count = len(buttons) // 2
    left_count = paired_count
    left_column = buttons[:left_count]
    right_column = buttons[left_count:left_count + paired_count]
    final_button = buttons[-1] if len(buttons) % 2 else None
    for index, left_button in enumerate(left_column):
        if index < len(right_column):
            markup.row(left_button, right_column[index])
        else:
            markup.row(left_button)
    if final_button is not None:
        label = str(getattr(final_button, "text", "") or "").strip()
        # The final full-width button renders slightly left-heavy with variable
        # width emoji and digits, so give it one extra figure space on the left.
        final_button.text = "\u2007" + label.center(36, "\u2007")
        markup.row(final_button)

def build_channel_list(user_id, back_to_menu=False):
    """Builds the (text, markup) for browsing all channels, with a cart button if the
    user already has items waiting. Returns (None, None) if no channels exist.
    When back_to_menu is True, an extra 'Home' button is appended (used when this
    view was reached from the main hub, so the user can step back out to it)."""
    channels = get_sorted_channels(ADMIN_ID, include_free=False)
    recent_channel_ids = recently_added_channel_ids(ADMIN_ID)
    print(f"[build_channel_list] user={user_id} back_to_menu={back_to_menu} channel_count={len(channels)}")
    markup = InlineKeyboardMarkup()
    cart_channel_ids = {
        int(item.get('channel_id'))
        for item in get_cart(user_id)
        if item.get('channel_id') is not None
    }
    channel_buttons = []
    for i, ch in enumerate(channels, start=1):
        selected_mark = "✓ " if int(ch['channel_id']) in cart_channel_ids else ""
        channel_buttons.append(channel_list_button(
            f"{selected_mark}{channel_button_label(ch, i, recent_channel_ids)}",
            ch,
            f"browse_{ch['channel_id']}",
            position=i,
            highlight_top_three=True,
        ))
    _add_channel_buttons(markup, channel_buttons)

    if not channels:
        return None, None

    markup.add(InlineKeyboardButton("🔍 𝗦𝗲𝗮𝗿𝗰𝗵 𝗖𝗵𝗮𝗻𝗻𝗲𝗹𝘀", callback_data="search_prompt"))

    items = get_cart(user_id)
    if items:
        total = cart_total(items)
        discount, grand_total = bundle_discount(items)
        if discount:
            markup.add(InlineKeyboardButton(
                f"🛒 𝙑𝙞𝙚𝙬 𝘾𝙖𝙧𝙩 ({len(items)}) — ₹{grand_total}",
                callback_data="cart_view", style="success",
            ))
        else:
            markup.add(InlineKeyboardButton(
                f"🛒 𝙑𝙞𝙚𝙬 𝘾𝙖𝙧𝙩 ({len(items)}) — ₹{total}",
                callback_data="cart_view", style="success",
            ))

    contact_url = contact_admin_url()
    if contact_url:
        markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
    text = ("<b>Pick a channel or group</b> 👇\n\n"
            "<b><i>Add multiple channels to your cart and pay once.</i></b>")
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    return text, markup

def show_all_channels(chat_id, user_id, back_to_menu=False):
    """Shows every channel the admin manages, so a user can pick one to join.
    Reached directly via /buy (or the '😍 Premium Groups' button on the main menu); the
    new message is tracked for animated dismissal on the next command."""
    try:
        print(f"[show_all_channels] chat={chat_id} user={user_id} back_to_menu={back_to_menu}")
        text, markup = build_channel_list(user_id, back_to_menu=back_to_menu)
        print(f"[show_all_channels] text_is_none={text is None} channels_present={text is not None}")
        if text is None:
            contact_url = contact_admin_url()
            reply_markup = InlineKeyboardMarkup()
            if contact_url:
                reply_markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
            if back_to_menu:
                reply_markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
            reply_markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
            reply = bot.send_message(chat_id, "Nothing here right now 😕\nCheck back later or contact the admin.",
                              reply_markup=reply_markup)
            schedule_delete(chat_id, reply.message_id, COMMAND_VANISH_SECONDS)
            track_msg(user_id, reply)
            return
        reply = send_rich_menu(chat_id, text, reply_markup=markup, delay=COMMAND_VANISH_SECONDS)
        track_msg(user_id, reply)
    except Exception as e:
        print(f"[show_all_channels] error: {e}")
        bot.send_message(chat_id, "⚠️ Couldn't load channels. Please try again later.")

def edit_all_channels(chat_id, message_id, user_id, message_obj=None, back_to_menu=False):
    """Same as show_all_channels, but edits an existing button-driven message in place
    (used for 'Back to Channels' / 'Add Another Channel' / '😍 Premium Groups' taps)."""
    try:
        text, markup = build_channel_list(user_id, back_to_menu=back_to_menu)
        if text is None:
            contact_url = contact_admin_url()
            reply_markup = InlineKeyboardMarkup()
            if contact_url:
                reply_markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
            if back_to_menu:
                reply_markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
            reply_markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
            edit_menu(chat_id, message_id, "Nothing here right now 😕\nCheck back later or contact the admin.",
                      reply_markup=reply_markup,
                      message_obj=message_obj)
            return
        edited = edit_rich_menu(chat_id, message_id, text, reply_markup=markup,
                                message_obj=message_obj, delay=MENU_VANISH_SECONDS)
        if getattr(edited, "message_id", None):
            track_msg(user_id, edited)
    except Exception as e:
        print(f"[edit_all_channels] error: {e}")
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
        bot.send_message(chat_id, "⚠️ Couldn't load channels. Tap below to try again.",
                         reply_markup=InlineKeyboardMarkup().add(InlineKeyboardButton("😍 𝗕𝗿𝗼𝘄𝘀𝗲 𝗖𝗵𝗮𝗻𝗻𝗲𝗹𝘀", callback_data="cart_browse")))

# --- USER: MAIN MENU (shown on plain /start) ---

def build_main_menu(username=None, user_id=None, first_name=None):
    """Builds the (text, markup) for the main hub shown on a plain /start (no deep link,
    non-admin): a landing screen with Premium Groups, Offers, and Contact — rather than
    dumping the full channel list on the user immediately."""
    markup = InlineKeyboardMarkup()
    contact_url = contact_admin_url()
    markup.row(
        InlineKeyboardButton("😍 𝙋𝙧𝙚𝙢𝙞𝙪𝙢 𝙂𝙧𝙤𝙪𝙥𝙨", callback_data="main_channels"),
        InlineKeyboardButton("🎉 𝗢𝗳𝗳𝗲𝗿𝘀", callback_data="main_obundles")
    )
    if contact_url:
        markup.row(
            InlineKeyboardButton("🆓 𝙁𝙧𝙚𝙚 𝙂𝙧𝙤𝙪𝙥𝙨", callback_data="main_free_groups"),
            InlineKeyboardButton("📞 𝗖𝗼𝗻𝘁𝗮𝗰𝘁", url=contact_url)
        )
    else:
        markup.row(InlineKeyboardButton("🆓 𝙁𝙧𝙚𝙚 𝙂𝙧𝙤𝙪𝙥𝙨", callback_data="main_free_groups"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    if first_name:
        safe_name = escape(first_name)
        display = f'<a href="tg://user?id={user_id}">{safe_name}</a>' if user_id else safe_name
    elif username:
        display = f'<a href="https://t.me/{username}">@{username}</a>'
    elif user_id:
        display = f'<a href="tg://user?id={user_id}">User</a>'
    else:
        display = "there"
    text = (f"<code>Welcome</code>, <b>{display}</b>.\n\n\n"
            "<code>- Choose a group or explore the offers below.</code>\n\n")
    return text, markup

def _render_main_menu(chat_id, user_id=None, message_id=None, username=None, first_name=None):
    """Sends the main hub, as a photo (with caption) if the admin has set a menu image,
    otherwise as plain text. If message_id is given, the old message is removed first —
    Telegram can't edit a text message into a photo message (or vice versa) in place, so
    switching between the two always means delete + resend."""
    text, markup = build_main_menu(username=username, user_id=user_id, first_name=first_name)
    if message_id:
        cancel_delete(chat_id, message_id)
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass

    image_file_id = get_menu_image_file_id()
    reply = None
    if image_file_id:
        try:
            reply = bot.send_photo(chat_id, image_file_id, caption=text, reply_markup=markup, parse_mode="HTML")
        except Exception:
            reply = None  # bad/expired file_id -> fall back to text below
    if reply is None:
        reply = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")

    schedule_delete(chat_id, reply.message_id, COMMAND_VANISH_SECONDS)
    if user_id:
        track_msg(user_id, reply)
    return reply

def show_main_menu(chat_id, user_id, username=None, first_name=None):
    """Sends the main hub as a fresh message (used on /start)."""
    dismiss_previous(chat_id, user_id)
    _render_main_menu(chat_id, user_id=user_id, username=username, first_name=first_name)

def edit_main_menu(chat_id, message_id, message_obj=None, username=None, user_id=None, first_name=None):
    """Rebuilds the main hub in place (used for the 'Home' back button)."""
    _render_main_menu(chat_id, message_id=message_id, username=username, user_id=user_id, first_name=first_name)

@bot.callback_query_handler(func=lambda call: call.data == "main_menu_back")
def cb_main_menu_back(call):
    bot.answer_callback_query(call.id)
    edit_main_menu(call.message.chat.id, call.message.message_id, message_obj=call.message, username=getattr(call.from_user, 'username', None), user_id=call.from_user.id, first_name=getattr(call.from_user, 'first_name', None))


@bot.callback_query_handler(func=lambda call: call.data == "ui_close")
def cb_close_ui(call):
    bot.answer_callback_query(call.id, "Closed.")
    user_id = getattr(call.from_user, 'id', None)
    if call.message.chat.id in ADMIN_USER_IDS:
        try:
            bot.clear_step_handler_by_chat_id(call.message.chat.id)
        except Exception:
            pass
        if _menu_image_settings_message_id.get(call.message.chat.id) == call.message.message_id:
            _menu_image_settings_message_id.pop(call.message.chat.id, None)
    if user_id and last_bot_msg.get(user_id) == (call.message.chat.id, call.message.message_id):
        last_bot_msg.pop(user_id, None)
    cancel_delete(call.message.chat.id, call.message.message_id)
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass

# --- USER: FREE GROUPS ---

def get_free_channels(admin_id):
    """Returns channels marked as free, sorted by order."""
    docs = list(channels_col.find({"admin_id": admin_id, "is_free": True}))
    ordered = sorted((d for d in docs if 'order' in d), key=lambda d: d['order'])
    unordered = [d for d in docs if 'order' not in d]
    return ordered + unordered

def build_free_group_list(user_id):
    """Builds (text, markup) for browsing free groups."""
    channels = get_free_channels(ADMIN_ID)
    recent_channel_ids = recently_added_channel_ids(ADMIN_ID)
    markup = InlineKeyboardMarkup()
    channel_buttons = []
    for i, ch in enumerate(channels, start=1):
        channel_buttons.append(channel_list_button(
            channel_button_label(ch, i, recent_channel_ids),
            ch,
            f"freebrowse_{ch['channel_id']}",
            position=i,
        ))
    _add_channel_buttons(markup, channel_buttons)
    if not channels:
        return None, None
    markup.add(InlineKeyboardButton("🆓 𝙁𝙧𝙚𝙚 𝙂𝙧𝙤𝙪𝙥𝙨", callback_data="main_free_groups"))
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    text = ("🆓 <b>Free Groups</b>\n\n"
            "Pick a free group to join below 👇\n\n"
            "💡 <i>These groups have time-limited access. You'll be automatically removed when your time expires.</i>")
    return text, markup

def show_free_groups(chat_id, user_id):
    """Shows the free groups list as a fresh message."""
    try:
        text, markup = build_free_group_list(user_id)
        if text is None:
            reply_markup = InlineKeyboardMarkup()
            reply_markup.add(InlineKeyboardButton("🆓 𝙁𝙧𝙚𝙚 𝙂𝙧𝙤𝙪𝙥𝙨", callback_data="main_free_groups"))
            reply_markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
            reply_markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
            reply = bot.send_message(chat_id, "No free groups available right now 😕\nCheck back later.", reply_markup=reply_markup)
            schedule_delete(chat_id, reply.message_id, COMMAND_VANISH_SECONDS)
            track_msg(user_id, reply)
            return
        reply = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
        schedule_delete(chat_id, reply.message_id, COMMAND_VANISH_SECONDS)
        track_msg(user_id, reply)
    except Exception as e:
        print(f"[show_free_groups] error: {e}")
        bot.send_message(chat_id, "⚠️ Couldn't load free groups. Please try again later.")

def edit_free_groups(chat_id, message_id, message_obj=None):
    """Rebuilds the free groups list in place."""
    try:
        user_id = None
        if message_obj:
            user_id = getattr(message_obj, 'from_user', None)
            if user_id:
                user_id = user_id.id
        text, markup = build_free_group_list(user_id)
        if text is None:
            reply_markup = InlineKeyboardMarkup()
            reply_markup.add(InlineKeyboardButton("🆓 𝙁𝙧𝙚𝙚 𝙂𝙧𝙤𝙪𝙥𝙨", callback_data="main_free_groups"))
            reply_markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
            reply_markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
            edit_menu(chat_id, message_id, "No free groups available right now 😕\nCheck back later.", reply_markup=reply_markup, message_obj=message_obj)
            return
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="HTML", message_obj=message_obj)
    except Exception as e:
        print(f"[edit_free_groups] error: {e}")
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
        show_free_groups(chat_id, user_id or ADMIN_ID)

@bot.callback_query_handler(func=lambda call: call.data == "main_free_groups")
def cb_main_free_groups(call):
    bot.answer_callback_query(call.id)
    edit_free_groups(call.message.chat.id, call.message.message_id, message_obj=call.message)

@bot.callback_query_handler(func=lambda call: call.data.startswith('freebrowse_'))
def browse_free_group(call):
    bot.answer_callback_query(call.id)
    ch_id = int(call.data.split('_')[1])
    ch_data = channels_col.find_one({"channel_id": ch_id, "is_free": True})
    if not ch_data:
        edit_menu(call.message.chat.id, call.message.message_id, "❌ This free group is no longer available.", reply_markup=None, message_obj=call.message)
        return
    edit_free_group_join(call.message.chat.id, call.message.message_id, ch_data, call.from_user.id, message_obj=call.message)

def build_free_group_join(ch_data, user_id):
    """Builds (text, markup) for joining a free group."""
    # Free groups must use the same paused/unavailable waitlist screen as paid
    # channels. Otherwise their free Join Now action bypasses the outage pause.
    if ch_data.get('paused') or ch_data.get('availability_status') == 'unavailable':
        return _build_paused_plan_selection(ch_data, user_id)
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ Join Now", callback_data=f"freejoin_{ch_data['channel_id']}"))
    markup.add(InlineKeyboardButton("⬅️ 𝗕𝗮𝗰𝗸 𝘁𝗼 𝗙𝗿𝗲𝗲 𝗚𝗿𝗼𝘂𝗽𝘀", callback_data="main_free_groups"))
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    expiry_minutes = ch_data.get('free_expiry_minutes') or 0
    expiry_text = format_label(expiry_minutes) if expiry_minutes else "Lifetime"
    desc_part = f"\n\n📝 <b>About:</b> <b><i>{escape(ch_data.get('description', ''))}</i></b>" if ch_data.get('description') else ""
    text = (f"🆓 <b>{escape(ch_data['name'])}</b>\n\n"
            f"⏱ Access duration: <b>{expiry_text}</b>\n"
            f"⚠️ You'll be automatically removed when your access expires.{desc_part}\n\n"
            f"Tap below to join 👇")
    return text, markup

def edit_free_group_join(chat_id, message_id, ch_data, user_id, message_obj=None):
    """Shows the join screen for a free group with its screenshot banner if attached."""
    text, markup = build_free_group_join(ch_data, user_id)
    if _channel_preview_media(ch_data):
        cancel_delete(chat_id, message_id)
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
        try:
            return _send_channel_preview(chat_id, ch_data, text, markup, user_id=user_id)
        except Exception as e:
            print(f"[edit_free_group_join] preview media send failed: {e}")
            fallback = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
            schedule_delete(chat_id, fallback.message_id, MENU_VANISH_SECONDS)
            if user_id:
                track_msg(user_id, fallback)
            return fallback
    else:
        return edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="HTML", message_obj=message_obj)

def send_free_group_join(chat_id, ch_data, user_id):
    """Sends the join screen for a free group as a fresh message with its screenshot if attached."""
    text, markup = build_free_group_join(ch_data, user_id)
    return _send_channel_preview(chat_id, ch_data, text, markup, user_id=user_id, delay=COMMAND_VANISH_SECONDS)

@bot.callback_query_handler(func=lambda call: call.data.startswith('freejoin_'))
def free_group_join_handler(call):
    bot.answer_callback_query(call.id)
    ch_id = int(call.data.split('_')[1])
    ch_data = channels_col.find_one({"channel_id": ch_id, "admin_id": ADMIN_ID, "is_free": True})
    if not ch_data:
        edit_menu(call.message.chat.id, call.message.message_id, "❌ This free group is no longer available.", reply_markup=None, message_obj=call.message)
        return
    if ch_data.get('paused') or ch_data.get('availability_status') == 'unavailable':
        text, markup = _build_paused_plan_selection(ch_data, call.from_user.id)
        edit_menu(call.message.chat.id, call.message.message_id, text, reply_markup=markup, parse_mode="HTML", message_obj=call.message)
        return
    user_id = call.from_user.id
    now = datetime.now()
    expiry_raw = ch_data.get('free_expiry_minutes')
    if expiry_raw == 'lifetime':
        expiry_ts = None
    elif expiry_raw:
        expiry_ts = (now + timedelta(minutes=expiry_raw)).timestamp()
    else:
        expiry_ts = None
    existing = users_col.find_one({"user_id": user_id, "channel_id": ch_id})
    try:
        invite_link = _create_bound_access_invite(ch_id, user_id, int(expiry_ts) if expiry_ts else None)
        link = invite_link.invite_link
    except Exception as e:
        print(f"[free_group_join] create invite error: {e}")
        edit_menu(call.message.chat.id, call.message.message_id, "❌ Couldn't create invite link. Please try again later.", reply_markup=None, message_obj=call.message)
        return
    if existing:
        users_col.update_one({"_id": existing["_id"]}, {"$set": {
            "expiry": expiry_ts,
            "lifetime": expiry_ts is None,
            "subscription_type": "free_group",
            "invite_link": link,
        }, "$addToSet": {"invite_links": link}})
    else:
        users_col.insert_one({
            "user_id": user_id,
            "channel_id": ch_id,
            "expiry": expiry_ts,
            "lifetime": expiry_ts is None,
            "subscription_type": "free_group",
            "invite_link": link,
            "invite_links": [link],
            "reminded_24h": False,
            "reminded_1h": False,
            "reminded_7d": False,
            "first_name": getattr(call.from_user, 'first_name', None),
            "username": getattr(call.from_user, 'username', None),
            "start_date": now
        })
    markup = InlineKeyboardMarkup().add(InlineKeyboardButton("🔗 Join Group", url=link))
    markup.add(InlineKeyboardButton("⬅️ 𝗕𝗮𝗰𝗸 𝘁𝗼 𝗙𝗿𝗲𝗲 𝗚𝗿𝗼𝘂𝗽𝘀", callback_data="main_free_groups"))
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    edit_menu(call.message.chat.id, call.message.message_id, _build_free_group_access_message(ch_data['name']), reply_markup=markup, parse_mode="HTML", message_obj=call.message)


def _build_free_group_access_message(channel_name):
    return f"✅ Here's your join link for <b>{escape(channel_name)}</b>!\n\nTap below to join:"


# --- ADMIN: SET MAIN MENU IMAGE ---
# get_menu_image_file_id/set_menu_image_file_id/clear_menu_image already existed and
# _render_main_menu already used get_menu_image_file_id() — but nothing ever called the
# setter, so there was no actual way for the admin to add the image in the first place.
# This wires up the missing admin-facing command + button for it.
_menu_image_settings_message_id = {}

@bot.message_handler(commands=['setmenuimage'], func=lambda m: is_admin_user_id(m.from_user.id))
def set_menu_image_start(message):
    _show_menu_image_settings(current_admin_id())


def _show_menu_image_settings(chat_id, old_message_id=None):
    if old_message_id:
        cancel_delete(chat_id, old_message_id)
        try:
            bot.delete_message(chat_id, old_message_id)
        except Exception:
            pass
    file_id = get_menu_image_file_id()
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("📤 Replace Image", callback_data="menuimg_replace"))
    if file_id:
        markup.add(InlineKeyboardButton("🗑 Remove Image", callback_data="menuimg_remove"))
    markup.add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    if file_id:
        reply = bot.send_photo(chat_id, file_id,
                               caption="🖼 <b>Current main menu banner</b>\n\nSend a replacement using the button below.",
                               reply_markup=markup, parse_mode="HTML", vanish_delay=None)
    else:
        reply = bot.send_message(chat_id, "🖼 <b>No main menu banner is set.</b>\n\nUpload one to show it above the user menu.",
                                 reply_markup=markup, parse_mode="HTML", vanish_delay=None)
    _menu_image_settings_message_id[chat_id] = reply.message_id


@bot.callback_query_handler(func=lambda call: call.data == "menuimg_replace")
def cb_menuimg_replace(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    msg = send_prompt(ADMIN_ID,
        "Send a PNG/JPG photo to replace the current main menu banner. Type /skip to keep the current image.")
    bot.register_next_step_handler(msg, save_menu_image)

@bot.callback_query_handler(func=lambda call: call.data == "menuimg_remove")
def cb_menuimg_remove(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id, "Menu image removed.")
    clear_menu_image()
    _show_menu_image_settings(call.message.chat.id, call.message.message_id)

def save_menu_image(message):
    if message.text and message.text.strip().lower() in ('/skip', 'skip'):
        send_admin_reply("✅ Cancelled — menu image unchanged.")
        return
    if not message.photo:
        msg = send_prompt(ADMIN_ID,
            "❌ That doesn't look like an image. Please send a PNG/JPG photo, or type /skip to cancel.")
        bot.register_next_step_handler(msg, save_menu_image)
        return
    file_id = message.photo[-1].file_id  # highest resolution
    set_menu_image_file_id(file_id)
    send_admin_reply("✅ Main menu banner updated.")
    _show_menu_image_settings(current_admin_id(), _menu_image_settings_message_id.get(current_admin_id()))

@bot.callback_query_handler(func=lambda call: call.data == "main_channels")
def cb_main_channels(call):
    record_seen_user(call.from_user)
    bot.answer_callback_query(call.id)
    edit_all_channels(call.message.chat.id, call.message.message_id, call.from_user.id,
                       message_obj=call.message, back_to_menu=True)

# --- CUSTOM OFFER BUNDLES ---
# A bundle stores a snapshot of its selected channel ids, but channel names are
# resolved again when rendered and approved. This keeps renamed channels readable
# and prevents deleted/unmanaged channels from being granted accidentally.
bundle_selection_state = {}

def _safe_bundle_id(raw):
    raw = (raw or '').strip()
    return raw if re.match(r'^[A-Za-z0-9]+$', raw) else None

def _bundle_doc(raw):
    bundle_id = _safe_bundle_id(raw)
    return offer_bundles_col.find_one({"bundle_id": bundle_id, "admin_id": ADMIN_ID}) if bundle_id else None

def _bundle_channels(bundle):
    result = []
    for raw_id in bundle.get('channel_ids', []):
        try:
            ch = channels_col.find_one({"channel_id": int(raw_id), "admin_id": ADMIN_ID})
        except (TypeError, ValueError):
            ch = None
        if ch:
            result.append(ch)
    return result

def _bundle_duration_label(bundle):
    return "Lifetime ♾️" if bundle.get('duration_minutes') == 'lifetime' else format_label(bundle.get('duration_minutes'))

def _render_bundle_list(chat_id, message_id=None):
    bundles = list(offer_bundles_col.find({"admin_id": ADMIN_ID}).sort("created_at", 1))
    markup = InlineKeyboardMarkup()
    for bundle in bundles:
        status = "🟢" if bundle.get('enabled') else "🔴"
        toggle_label = "🔒 Disable" if bundle.get('enabled') else "🟢 Enable"
        markup.row(
            InlineKeyboardButton(
                f"{status} {bundle.get('title', 'Unnamed')} — ₹{bundle.get('price', 0)}",
                callback_data=f"obdetail_{bundle['bundle_id']}"),
            InlineKeyboardButton(toggle_label, callback_data=f"obtogglelist_{bundle['bundle_id']}"))
    markup.add(InlineKeyboardButton("➕ Create Offer", callback_data="obadd"))
    markup.row(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
               InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    text = "'🎉 *Offers*\n\nStack channels at one fixed price — built by the admin."
    if not bundles:
        text += "\n\nNo offers yet."
    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")
    else:
        send_admin_reply(text, parse_mode="Markdown", reply_markup=markup, delay=COMMAND_VANISH_SECONDS)

@bot.message_handler(commands=['bundles'], func=lambda m: is_admin_user_id(m.from_user.id))
def bundles_command(message):
    _render_bundle_list(message.chat.id)

@bot.callback_query_handler(func=lambda call: call.data in ("main_obundles", "main_offers"))
def cb_main_bundles(call):
    # main_offers is kept as an alias so already-delivered older keyboards
    # continue to open the current Offers screen.
    record_seen_user(call.from_user)
    bot.answer_callback_query(call.id)
    chat_id = call.message.chat.id
    _bundle_nav_state.pop(chat_id, None)
    _render_user_bundles(chat_id, call.message.message_id)


@bot.callback_query_handler(func=lambda call: call.data == "oblist")
def cb_bundle_admin_list(call):
    if _require_admin(call):
        bot.answer_callback_query(call.id)
        _render_bundle_list(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data == 'noop')
def bundle_nav_noop(call):
    bot.answer_callback_query(call.id)


def _render_user_bundles(chat_id, message_id=None):
    text, markup = _build_user_bundle_list()
    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="HTML")
    else:
        bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")


def _build_user_bundle_list():
    bundles = list(offer_bundles_col.find({"admin_id": ADMIN_ID, "enabled": True}).sort("created_at", 1))
    markup = InlineKeyboardMarkup()
    for bundle in bundles:
        markup.add(InlineKeyboardButton(f"🎉 {bundle.get('title')} — ₹{bundle.get('price')}",
                                        callback_data=f"obuy_{bundle['bundle_id']}"))
    markup.add(InlineKeyboardButton("😍 Premium Groups", callback_data="main_channels"))
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    text = "🎉 <b>Offers</b>\n\nEach offer has a fixed price and includes the channels shown below."
    if not bundles:
        text = "No offers available right now."
    return text, markup

def _bundle_detail_chunks(bundle, channels, limit=3500):
    """Build Telegram-safe text pages for offer details and included channel names."""
    title = escape((bundle.get('title') or 'Offer')[:100])
    raw_description = (bundle.get('description') or '').strip()
    description = escape(raw_description[:450])
    intro = (
        f"🎉 <b>{title}</b>\n"
        f"💰 Fixed price: <b>₹{int(bundle.get('price', 0))}</b>\n"
        f"⏱ Duration: <b>{escape(_bundle_duration_label(bundle))}</b>\n"
        f"📦 Included groups/channels: <b>{len(channels)}</b>"
    )
    if description:
        # Keep each page comfortably below Telegram's 4096-character text limit.
        intro += f"\n\n{description}"

    lines = [f"{idx}. {escape(ch.get('name') or f'Channel {idx}')}" for idx, ch in enumerate(channels, 1)]
    if not lines:
        lines = ["No active channels are attached to this offer."]

    chunks = []
    current = f"{intro}\n\n<b>Included channels</b>\n"
    for line in lines:
        addition = line + "\n"
        if len(current) + len(addition) > limit and current.strip():
            chunks.append(current.rstrip())
            current = "<b>Included channels (continued)</b>\n"
        current += addition
    if current.strip():
        chunks.append(current.rstrip())
    return chunks


def _bundle_preview_caption(bundle, channel=None, index=None, total=None):
    """Keep media captions short enough for Telegram's 1024-character caption limit."""
    title = escape((bundle.get('title') or 'Offer')[:80])
    caption = (
        f"🎉 <b>{title}</b>\n"
        f"💰 ₹{int(bundle.get('price', 0))} · {escape(_bundle_duration_label(bundle))}\n"
        f"📦 {int(bundle.get('_channel_count', 0))} groups/channels"
    )
    if channel is not None:
        name = escape((channel.get('name') or 'Channel')[:80])
        caption += f"\n\n👁 Preview {index + 1}/{total}: <b>{name}</b>"
    return caption


def _send_bundle_preview_media(chat_id, bundle, channels):
    """Send paged bundle details and concise, Telegram-safe media captions."""
    try:
        screenshots = [
            {'type': item['type'], 'file_id': item['file_id'], 'channel': ch}
            for ch in channels for item in _channel_preview_media(ch)
        ]

        bundle_for_caption = dict(bundle)
        bundle_for_caption['_channel_count'] = len(channels)
        chunks = _bundle_detail_chunks(bundle, channels)
        markup = InlineKeyboardMarkup(row_width=3)
        if screenshots:
            total = len(screenshots)
            markup.row(
                InlineKeyboardButton("◀️", callback_data=f"bundleprev_{bundle['bundle_id']}_0"),
                InlineKeyboardButton(f"{1}/{total}", callback_data="noop"),
                InlineKeyboardButton("▶️", callback_data=f"bundlenext_{bundle['bundle_id']}_0")
            )
        markup.add(
            InlineKeyboardButton("✅ 𝙂𝙀𝙏 𝙊𝙁𝙁𝙀𝙍", callback_data=f"obcheckout_{bundle['bundle_id']}"),
            InlineKeyboardButton("⬅️ 𝘽𝘼𝘾𝙆", callback_data="main_obundles")
        )
        markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
        markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

        if screenshots:
            # Send the full included-channel list as ordinary text so 20+ groups
            # never overflow Telegram's much shorter media-caption limit.
            for chunk in chunks:
                detail_msg = bot.send_message(chat_id, chunk, parse_mode="HTML")
                schedule_delete(chat_id, detail_msg.message_id, MENU_VANISH_SECONDS)

            first_item = screenshots[0]
            caption = _bundle_preview_caption(
                bundle_for_caption, first_item['channel'], 0, len(screenshots)
            )
            msg = _send_preview_media(
                chat_id, first_item, caption, reply_markup=markup, parse_mode="HTML",
            )
            schedule_delete(chat_id, msg.message_id, MENU_VANISH_SECONDS)
            _bundle_nav_state[chat_id] = {
                'screenshots': screenshots,
                'current_index': 0,
                'bundle_id': bundle['bundle_id'],
                'message_id': msg.message_id,
                'text': _bundle_preview_caption(bundle_for_caption),
                'bundle': bundle_for_caption,
                'channels': channels,
            }
        else:
            for idx, chunk in enumerate(chunks):
                detail_msg = bot.send_message(
                    chat_id, chunk, parse_mode="HTML",
                    reply_markup=markup if idx == len(chunks) - 1 else None,
                )
                schedule_delete(chat_id, detail_msg.message_id, MENU_VANISH_SECONDS)

    except Exception as e:
        print(f"[bundle_preview_media] error: {e}")
        # A bad preview file should not make the whole offer appear unresponsive.
        try:
            fallback_markup = InlineKeyboardMarkup()
            fallback_markup.add(InlineKeyboardButton(
                "✅ 𝙂𝙀𝙏 𝙊𝙁𝙁𝙀𝙍", callback_data=f"obcheckout_{bundle['bundle_id']}"
            ))
            fallback_markup.add(InlineKeyboardButton("⬅️ 𝘽𝘼𝘾𝙆", callback_data="main_obundles"))
            fallback_markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
            fallback = bot.send_message(
                chat_id,
                f"🎉 <b>{escape(bundle.get('title', 'Offer'))}</b>\n"
                f"💰 Fixed price: <b>₹{int(bundle.get('price', 0))}</b>\n"
                f"📦 Groups/channels: <b>{len(channels)}</b>\n\n"
                "Offer preview media is unavailable. You can still continue to checkout.",
                reply_markup=fallback_markup, parse_mode="HTML",
            )
            schedule_delete(chat_id, fallback.message_id, MENU_VANISH_SECONDS)
        except Exception as fallback_error:
            print(f"[bundle_preview_media] text fallback failed: {fallback_error}")


@bot.callback_query_handler(func=lambda call: call.data.startswith('bundleprev_') or call.data.startswith('bundlenext_'))
def bundle_nav_handler(call):
    """Handle prev/next navigation for bundle screenshot preview."""
    chat_id = call.message.chat.id
    state = _bundle_nav_state.get(chat_id)
    if not state:
        bot.answer_callback_query(call.id, "Session expired. Please open the offer again.")
        return
    
    parts = call.data.split('_')
    direction = parts[0]
    bundle_id = parts[1]
    current_index = int(parts[2])
    
    if str(bundle_id) != str(state['bundle_id']):
        bot.answer_callback_query(call.id, "Invalid session.")
        return
    
    screenshots = state['screenshots']
    total = len(screenshots)
    if total == 0:
        bot.answer_callback_query(call.id)
        return
    
    if direction == 'bundleprev':
        new_index = (current_index - 1) % total
    else:
        new_index = (current_index + 1) % total
    
    state['current_index'] = new_index
    
    # Get channel name for current screenshot
    channels = state.get('channels', [])
    current_channel = screenshots[new_index]['channel']
    channel_name = escape((current_channel.get('name') or f'Channel {new_index + 1}')[:80]) if current_channel else f'Channel {new_index + 1}'
    
    # Build caption with channel preview
    base_text = state.get('text', '')
    preview_text = f"\n\n👁 Preview {new_index + 1}/{total}: <b>{channel_name}</b>"
    
    markup = InlineKeyboardMarkup(row_width=5)
    markup.row(
        InlineKeyboardButton("◀️", callback_data=f"bundleprev_{bundle_id}_{new_index}"),
        InlineKeyboardButton(f"{new_index + 1}/{total}", callback_data="noop"),
        InlineKeyboardButton("▶️", callback_data=f"bundlenext_{bundle_id}_{new_index}")
    )
    markup.add(
        InlineKeyboardButton("✅ 𝙂𝙀𝙏 𝙊𝙁𝙁𝙀𝙍", callback_data=f"obcheckout_{bundle_id}"),
        InlineKeyboardButton("⬅️ 𝘽𝘼𝘾𝙆", callback_data="main_obundles")
    )
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    
    try:
        # Include caption when editing media to preserve offer text
        item = screenshots[new_index]
        edited_rich = _edit_rich_media_message(
            chat_id, state['message_id'], base_text + preview_text, markup,
            item['type'], item['file_id'], parse_mode='HTML',
        )
        if not edited_rich:
            bot.edit_message_media(
                chat_id=chat_id,
                message_id=state['message_id'],
                media=_preview_input_media(
                    item['type'], item['file_id'],
                    caption=base_text + preview_text, parse_mode='HTML',
                ),
                reply_markup=markup,
            )
        bot.answer_callback_query(call.id)
    except Exception as e:
        print(f"[bundle_nav] error: {e}")
        bot.answer_callback_query(call.id, "Couldn't update preview. Please try again.")

def _render_bundle_detail(chat_id, message_id, bundle_id, user_view=False):
    bundle = _bundle_doc(bundle_id)
    if not bundle or (user_view and not bundle.get('enabled')):
        edit_menu(chat_id, message_id, "❌ This offer is no longer available.", reply_markup=None)
        return
    channels = _bundle_channels(bundle)
    
    if user_view:
        if not channels:
            edit_menu(chat_id, message_id, "❌ This offer has no active channels right now.", reply_markup=None)
            return
        _bundle_nav_state.pop(chat_id, None)
        _send_bundle_preview_media(chat_id, bundle, channels)
    else:
        names = "\n".join(f"• {escape(ch.get('name', 'Channel'))}" for ch in channels) or "• No valid channels"
        description = escape(bundle.get('description') or 'No description provided.')
        text = (f"🎉 <b>{escape(bundle.get('title', 'Unnamed'))}</b>\n\n{description}\n\n"
                f"<b>Included channels:</b>\n{names}\n\n"
                f"⏱ Duration: <b>{escape(_bundle_duration_label(bundle))}</b>\n"
                f"💰 <b>Fixed price: ₹{int(bundle.get('price', 0))}</b>")
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("✏️ Edit Title", callback_data=f"obtitle_{bundle['bundle_id']}"))
        markup.add(InlineKeyboardButton("📝 Edit Description", callback_data=f"obdesc_{bundle['bundle_id']}"))
        markup.add(InlineKeyboardButton("💰 Edit Price", callback_data=f"obprice_{bundle['bundle_id']}"))
        markup.add(InlineKeyboardButton("⏱ Edit Duration", callback_data=f"obduration_{bundle['bundle_id']}"))
        markup.add(InlineKeyboardButton("😍 Select Channels", callback_data=f"obchannels_{bundle['bundle_id']}"))
        markup.add(InlineKeyboardButton("🔴 Disable" if bundle.get('enabled') else "🟢 Enable", callback_data=f"obtoggle_{bundle['bundle_id']}"))
        markup.add(InlineKeyboardButton("🗑 Delete", callback_data=f"obdelete_{bundle['bundle_id']}"))
        markup.add(InlineKeyboardButton("⬅️ Back", callback_data="oblist"))
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data.startswith('obdetail_'))
def cb_bundle_detail(call):
    if _require_admin(call):
        bot.answer_callback_query(call.id)
        _render_bundle_detail(call.message.chat.id, call.message.message_id, call.data.split('_', 1)[1])

@bot.callback_query_handler(func=lambda call: call.data.startswith('obuy_'))
def cb_bundle_buy(call):
    bot.answer_callback_query(call.id)
    record_seen_user(call.from_user)
    chat_id = call.message.chat.id
    cancel_delete(chat_id, call.message.message_id)
    try:
        bot.delete_message(chat_id, call.message.message_id)
    except Exception:
        pass
    _render_bundle_detail(chat_id, call.message.message_id, call.data.split('_', 1)[1], True)

def _bundle_prompt(message, prompt, handler, *args):
    msg = send_prompt(ADMIN_ID, prompt)
    bot.register_next_step_handler(msg, handler, *args)

@bot.callback_query_handler(func=lambda call: call.data == 'obadd')
def cb_bundle_add(call):
    if _require_admin(call):
        bot.answer_callback_query(call.id)
        _bundle_prompt(call.message, "Send the offer title, or /cancel.", _bundle_add_title)

def _bundle_add_title(message):
    title = (message.text or '').strip()
    if title.lower() in ('/cancel', 'cancel'):
        send_admin_reply("❌ Offer creation cancelled."); return
    if not title:
        _bundle_prompt(message, "Title cannot be empty. Send the offer title.", _bundle_add_title); return
    _bundle_prompt(message, "Send the offer description, or /skip for none.", _bundle_add_description, title)

def _bundle_add_description(message, title):
    description = (message.text or '').strip()
    if description.lower() in ('/cancel', 'cancel'):
        send_admin_reply("❌ Offer creation cancelled."); return
    _bundle_prompt(message, "Send the exact fixed price in rupees (numbers only).", _bundle_add_price, title, '' if description.lower() == '/skip' else description)

def _bundle_add_price(message, title, description):
    try:
        price = int((message.text or '').strip())
        if price <= 0: raise ValueError
    except ValueError:
        _bundle_prompt(message, "Invalid price. Send a positive whole number, e.g. 199.", _bundle_add_price, title, description); return
    _bundle_prompt(message, "Send duration as Days:Hours:Mins, or `lifetime`.", _bundle_add_duration, title, description, price)

def _bundle_add_duration(message, title, description, price):
    try:
        duration = parse_duration_only(message.text)
    except Exception:
        _bundle_prompt(message, "Invalid duration. Use Days:Hours:Mins or lifetime.", _bundle_add_duration, title, description, price); return
    bundle_id = secrets.token_hex(4)
    bundle_selection_state[current_admin_id()] = {"bundle_id": bundle_id, "title": title, "description": description, "price": price, "duration_minutes": duration, "new": True, "channel_ids": []}
    _render_bundle_channel_picker(current_admin_id(), None)

def _render_bundle_channel_picker(chat_id, message_id, bundle_id=None):
    state = bundle_selection_state.get(current_admin_id())
    if bundle_id:
        bundle = _bundle_doc(bundle_id)
        if not bundle: return
        state = dict(bundle)
        state['channel_ids'] = [int(x) for x in bundle.get('channel_ids', [])]
        state['new'] = False
        bundle_selection_state[current_admin_id()] = state
    if not state: return
    selected = {int(x) for x in state.get('channel_ids', [])}
    markup = InlineKeyboardMarkup()
    for ch in get_sorted_channels(ADMIN_ID, include_free=False):
        mark = '✓ ' if ch['channel_id'] in selected else ''
        markup.add(InlineKeyboardButton(f"{mark}{ch['name']}", callback_data=f"obpick_{ch['channel_id']}"))
    markup.add(InlineKeyboardButton("💾 Save Offer", callback_data="obsave"))
    markup.add(InlineKeyboardButton("❌ Cancel", callback_data="oblist"))
    text = f"😍 Select channels for <b>{escape(state.get('title', 'offer'))}</b>.\nSelected: {len(selected)}"
    if message_id:
        edit_rich_menu(chat_id, message_id, text, reply_markup=markup)
    else:
        send_rich_menu(chat_id, text, reply_markup=markup, delay=COMMAND_VANISH_SECONDS)

@bot.callback_query_handler(func=lambda call: call.data.startswith('obchannels_'))
def cb_bundle_channels(call):
    if _require_admin(call):
        bot.answer_callback_query(call.id)
        _render_bundle_channel_picker(call.message.chat.id, call.message.message_id, call.data.split('_', 1)[1])

@bot.callback_query_handler(func=lambda call: call.data.startswith('obpick_'))
def cb_bundle_pick(call):
    if not _require_admin(call): return
    state = bundle_selection_state.get(current_admin_id())
    if not state: return
    ch_id = int(call.data.split('_', 1)[1])
    selected = {int(x) for x in state.get('channel_ids', [])}
    selected.remove(ch_id) if ch_id in selected else selected.add(ch_id)
    state['channel_ids'] = list(selected)
    bot.answer_callback_query(call.id)
    _render_bundle_channel_picker(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data == 'obsave')
def cb_bundle_save(call):
    if not _require_admin(call): return
    state = bundle_selection_state.pop(current_admin_id(), None)
    if not state or not state.get('channel_ids'):
        bot.answer_callback_query(call.id, "Select at least one channel.", show_alert=True); return
    now = datetime.now()
    fields = {k: state[k] for k in ('title', 'description', 'price', 'duration_minutes', 'channel_ids')}
    if state.get('new'):
        fields.update({'admin_id': ADMIN_ID, 'enabled': True, 'created_at': now, 'updated_at': now})
        fields['bundle_id'] = state['bundle_id']
        offer_bundles_col.insert_one(fields)
    else:
        fields.update({'admin_id': ADMIN_ID, 'enabled': state.get('enabled', True), 'updated_at': now})
        offer_bundles_col.update_one({'bundle_id': state['bundle_id'], 'admin_id': ADMIN_ID}, {'$set': fields})
    bot.answer_callback_query(call.id, "Offer saved.")
    _render_bundle_list(call.message.chat.id, call.message.message_id)

def _bundle_edit_text(call, field, prompt, validator=None):
    if not _require_admin(call): return
    bundle_id = call.data.split('_', 1)[1]
    bundle = _bundle_doc(bundle_id)
    if not bundle: return
    bot.answer_callback_query(call.id)
    msg = send_prompt(ADMIN_ID, prompt)
    bot.register_next_step_handler(msg, _bundle_save_field, bundle_id, field, validator)

def _bundle_save_field(message, bundle_id, field, validator):
    value = (message.text or '').strip()
    if value.lower() in ('/cancel', 'cancel'): return
    try:
        value = validator(value) if validator else value
    except Exception:
        send_admin_reply("❌ Invalid value. Please try again."); return
    offer_bundles_col.update_one({'bundle_id': bundle_id, 'admin_id': ADMIN_ID}, {'$set': {field: value, 'updated_at': datetime.now()}})
    send_admin_reply("✅ Offer updated.")

@bot.callback_query_handler(func=lambda call: call.data.startswith('obtitle_'))
def cb_bundle_title(call): _bundle_edit_text(call, 'title', 'Send the new offer title.')

@bot.callback_query_handler(func=lambda call: call.data.startswith('obdesc_'))
def cb_bundle_desc(call): _bundle_edit_text(call, 'description', 'Send the new description, or /skip.', lambda x: '' if x.lower() == '/skip' else x)

@bot.callback_query_handler(func=lambda call: call.data.startswith('obprice_'))
def cb_bundle_price(call): _bundle_edit_text(call, 'price', 'Send the exact fixed price in rupees.', lambda x: int(x) if int(x) > 0 else (_ for _ in ()).throw(ValueError()))

@bot.callback_query_handler(func=lambda call: call.data.startswith('obduration_'))
def cb_bundle_duration(call): _bundle_edit_text(call, 'duration_minutes', 'Send duration as Days:Hours:Mins, or lifetime.', parse_duration_only)

@bot.callback_query_handler(func=lambda call: call.data.startswith('obtogglelist_'))
def cb_bundle_toggle_list(call):
    if _require_admin(call):
        bundle_id = call.data.split('_', 1)[1]; bundle = _bundle_doc(bundle_id)
        if bundle: offer_bundles_col.update_one({'bundle_id': bundle_id}, {'$set': {'enabled': not bundle.get('enabled'), 'updated_at': datetime.now()}})
        bot.answer_callback_query(call.id); _render_bundle_list(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('obtoggle_'))
def cb_bundle_toggle(call):
    if _require_admin(call):
        bundle_id = call.data.split('_', 1)[1]; bundle = _bundle_doc(bundle_id)
        if bundle: offer_bundles_col.update_one({'bundle_id': bundle_id}, {'$set': {'enabled': not bundle.get('enabled'), 'updated_at': datetime.now()}})
        bot.answer_callback_query(call.id); _render_bundle_detail(call.message.chat.id, call.message.message_id, bundle_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('obdelete_'))
def cb_bundle_delete(call):
    if _require_admin(call):
        bundle_id = call.data.split('_', 1)[1]; offer_bundles_col.delete_one({'bundle_id': bundle_id, 'admin_id': ADMIN_ID})
        bot.answer_callback_query(call.id, "Deleted."); _render_bundle_list(call.message.chat.id, call.message.message_id)

# --- USER: SEARCH / FILTER CHANNELS ---

SEARCH_PER_PAGE = 15  # results per page so a long channel list stays scrollable
search_state = {}      # user_id -> {'keyword': str, 'page': int}

def search_channels_by_keyword(keyword):
    """Case-insensitive search across each channel's name and description."""
    kw = (keyword or '').strip().lower()
    if not kw:
        return []
    results = []
    for ch in get_sorted_channels(ADMIN_ID, include_free=False):
        hay = ch.get('name') or ''
        if ch.get('description'):
            hay += ' ' + ch['description']
        if kw in hay.lower():
            results.append(ch)
    return results

def render_search_results(chat_id, message_id, user_id, keyword, page=0, message_obj=None):
    """Renders a paginated list of channels matching `keyword`. Edits an existing
    message when message_id is given, otherwise sends a fresh one."""
    state = search_state.setdefault(user_id, {'keyword': keyword, 'page': 0})
    state['keyword'] = keyword
    state['page'] = page
    results = search_channels_by_keyword(keyword)

    if not results:
        text = f"🔍 No channels found for \"{escape(keyword)}\"\n\nTry a different keyword."
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔍 New Search", callback_data="search_prompt"))
        markup.add(InlineKeyboardButton("😍 All Channels", callback_data="cart_browse"))
        if message_id:
            edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="HTML", message_obj=message_obj)
        else:
            dismiss_previous(chat_id, user_id)
            reply = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
            schedule_delete(chat_id, reply.message_id, COMMAND_VANISH_SECONDS)
            track_msg(user_id, reply)
        return

    total = len(results)
    start = page * SEARCH_PER_PAGE
    end = min(start + SEARCH_PER_PAGE, total)
    page_items = results[start:end]

    # Real position in the full channel list, so top-3 medals still apply
    all_channels = get_sorted_channels(ADMIN_ID, include_free=False)
    position_map = {ch['channel_id']: i for i, ch in enumerate(all_channels, start=1)}
    recent_channel_ids = recently_added_channel_ids(ADMIN_ID)

    markup = InlineKeyboardMarkup()
    channel_buttons = []
    for ch in page_items:
        real_pos = position_map.get(ch['channel_id'])
        label = channel_button_label(ch, real_pos, recent_channel_ids) if real_pos else ch['name']
        channel_buttons.append(channel_list_button(
            label, ch, f"browse_{ch['channel_id']}", position=real_pos,
            highlight_top_three=True,
        ))
    _add_channel_buttons(markup, channel_buttons)

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"searchpage_{page - 1}"))
    if end < total:
        nav.append(InlineKeyboardButton("➡️ Next", callback_data=f"searchpage_{page + 1}"))
    if nav:
        markup.row(*nav)
    markup.add(InlineKeyboardButton("🔍 New Search", callback_data="search_prompt"))
    markup.add(InlineKeyboardButton("😍 All Channels", callback_data="cart_browse"))
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

    text = f"🔍 <b>Search results</b> for \"{escape(keyword)}\"\n\nShowing {start + 1}-{end} of {total}:"
    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="HTML", message_obj=message_obj)
    else:
        dismiss_previous(chat_id, user_id)
        reply = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
        schedule_delete(chat_id, reply.message_id, COMMAND_VANISH_SECONDS)
        track_msg(user_id, reply)

@bot.message_handler(commands=['search'])
def search_handler(message):
    record_seen_user(message.from_user)
    parts = message.text.split(None, 1)
    keyword = parts[1].strip() if len(parts) > 1 else ''
    if not keyword:
        msg = send_prompt(message.chat.id, "🔍 Enter a keyword to search channels by name or description:")
        bot.register_next_step_handler(msg, search_next_step, message.from_user.id)
        return
    render_search_results(message.chat.id, None, message.from_user.id, keyword)

def search_next_step(message, user_id):
    if not getattr(message, 'text', None):
        msg = send_prompt(message.chat.id, "🔍 Please send a search keyword as text:")
        bot.register_next_step_handler(msg, search_next_step, user_id)
        return
    keyword = message.text.strip()
    render_search_results(message.chat.id, None, user_id, keyword)

@bot.callback_query_handler(func=lambda call: call.data == "search_prompt")
def cb_search_prompt(call):
    record_seen_user(call.from_user)
    bot.answer_callback_query(call.id)
    cancel_delete(call.message.chat.id, call.message.message_id)
    msg = send_prompt(call.message.chat.id, "🔍 Enter a keyword to search channels by name or description:")
    bot.register_next_step_handler(msg, search_next_step, call.from_user.id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('searchpage_'))
def cb_search_page(call):
    record_seen_user(call.from_user)
    bot.answer_callback_query(call.id)
    try:
        page = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError, IndexError):
        page = 0
    state = search_state.get(call.from_user.id, {})
    keyword = state.get('keyword') or ''
    if not keyword:
        edit_all_channels(call.message.chat.id, call.message.message_id, call.from_user.id, message_obj=call.message, back_to_menu=True)
        return
    render_search_results(call.message.chat.id, call.message.message_id, call.from_user.id, keyword, page=page, message_obj=call.message)


def format_time_left(seconds):
    mins_left = int(seconds // 60)
    if mins_left < 60:
        return f"{mins_left} min"
    elif mins_left < 1440:
        return f"{mins_left // 60}h {mins_left % 60}m"
    else:
        return f"{mins_left // 1440}d {(mins_left % 1440) // 60}h"

def is_active_subscription(sub, now=None):
    """True if this user record still represents active access."""
    if sub.get('lifetime'):
        return True
    if now is None:
        now = datetime.now().timestamp()
    expiry = sub.get('expiry')
    return expiry is not None and expiry > now

def parse_rmuser_callback(data):
    """Parse rmuser_* / rmuserconfirm_* callback_data safely (handles negative channel IDs)."""
    if data.startswith('rmuserconfirm_'):
        prefix_len = len('rmuserconfirm_')
    elif data.startswith('rmuser_'):
        prefix_len = len('rmuser_')
    else:
        raise ValueError(f"Unexpected callback data: {data}")
    rest = data[prefix_len:]
    u_id_str, ch_id_str = rest.split('_', 1)
    return int(u_id_str), int(ch_id_str)

def _sleep_retry_after(e):
    """Sleep for the retry_after value Telegram sends with a 429 error (with a floor)."""
    retry_after = 2
    try:
        if hasattr(e, 'result_json') and e.result_json and 'parameters' in e.result_json:
            retry_after = e.result_json['parameters'].get('retry_after', 2)
    except Exception:
        pass
    time.sleep(max(0.5, retry_after))

def _revoke_user_access_invites(chat_id, user_id):
    """Revoke stored bot-issued links for this user in this chat."""
    sub_query = {"channel_id": {"$in": [int(chat_id), str(chat_id)]},
                 "user_id": {"$in": [int(user_id), str(user_id)]}}
    links = set()
    for collection in (users_col, free_trial_claims_col):
        for record in collection.find(sub_query):
            links.update(link for link in (
                record.get("invite_link"), record.get("backup_invite_link"),
                *(record.get("invite_links") or []),
            ) if isinstance(link, str) and link)
    failures = []
    for link in links:
        try:
            bot.revoke_chat_invite_link(int(chat_id), link)
        except Exception as exc:
            failures.append(str(exc))
            print(f"[remove] invite revocation failed chat={chat_id} user={user_id}: {exc}", flush=True)
    if not failures:
        users_col.update_many(sub_query, {"$unset": {
            "invite_link": "", "invite_links": "", "backup_invite_link": "", "backup_invite_expires_at": "",
        }})
        free_trial_claims_col.update_many(sub_query, {"$set": {"status": "archived"},
                                                     "$unset": {"invite_link": ""}})
    return failures


def remove_user_from_chat(chat_id, user_id):
    """Kick a user from a channel/group so they lose access immediately.
    Returns (removed: bool, detail: str). The user is unbanned right after the
    kick so they are not kept on a permanent block list — they can rejoin through
    another valid invite link or plan in the future."""
    chat_id = int(chat_id)
    user_id = int(user_id)

    # Transient rate-limit (429) errors get retried a few times so mass-removal
    # loops (/remove all) don't silently fail halfway through.
    for attempt in range(3):
        try:
            member = bot.get_chat_member(chat_id, user_id)
            if member.status in ('creator', 'administrator'):
                return False, "That user is a chat admin/owner and cannot be removed by the bot."
            if member.status == 'left':
                failures = _revoke_user_access_invites(chat_id, user_id)
                return True, "User was already not in the chat." + (" Some invites could not be revoked." if failures else "")
            if member.status == 'kicked':
                failures = _revoke_user_access_invites(chat_id, user_id)
                try:
                    bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
                    return True, "User was already banned; the ban was lifted." + (" Some invites could not be revoked." if failures else "")
                except Exception as e:
                    return False, f"User is banned, but the bot could not lift the ban: {e}"
            break  # membership known, user is present -> proceed to ban
        except telebot.apihelper.ApiTelegramException as e:
            if e.error_code == 429:
                _sleep_retry_after(e)
                continue
            err_lower = str(e).lower()
            if any(term in err_lower for term in ['user not found', 'user_not_participant', 'participant_id_invalid', 'not a member', 'not in the chat', 'chat not found']):
                return True, "User was already not in the chat."
            return False, f"Could not check membership: {e}"
        except Exception as e:
            return False, f"Could not check membership: {e}"

    invite_failures = _revoke_user_access_invites(chat_id, user_id)
    for attempt in range(3):
        try:
            bot.ban_chat_member(chat_id, user_id)
            # Ordinary /remove kicks users without keeping them on the ban list.
            try:
                bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
            except Exception:
                pass
            detail = "Removed from chat."
            if invite_failures:
                detail += " Some stored invite links could not be revoked. Check bot invite permissions."
            return True, detail
        except telebot.apihelper.ApiTelegramException as e:
            if e.error_code == 429:
                _sleep_retry_after(e)
                continue
            err = str(e).lower()
            if any(term in err for term in ['user not found', 'user_not_participant', 'participant_id_invalid', 'not a member', 'not in the chat']):
                return True, "User was already not in the chat."
            if 'not enough rights' in err or 'administrator rights' in err:
                return False, "Bot is not an admin in that chat, or lacks 'Ban users' permission."
            if 'chat_admin_required' in err:
                return False, "Bot must be an admin in that chat with permission to ban users."
            return False, str(e)
        except Exception as e:
            return False, str(e)
    return False, "Telegram kept rate-limiting the request (429). Try again in a moment."


def _contact_admin_markup(channel=None):
    contact_url = contact_admin_url()
    if not contact_url:
        admin_id = (channel or {}).get("admin_id") or ADMIN_ID
        contact_url = f"tg://user?id={int(admin_id)}" if admin_id else None
    markup = InlineKeyboardMarkup()
    if contact_url:
        markup.add(InlineKeyboardButton("📞 Contact Admin", url=contact_url))
    return markup


@bot.callback_query_handler(func=lambda call: call.data.startswith("freeevict_"))
def cb_free_access_evict(call):
    if not getattr(call, "from_user", None) or not is_admin_user_id(call.from_user.id):
        bot.answer_callback_query(call.id, "Admin access required.", show_alert=True)
        return
    try:
        payload_parts = call.data[len("freeevict_"):].split("_")
        if len(payload_parts) not in (2, 3):
            raise ValueError("invalid callback payload")
        chat_id_text, user_id_text = payload_parts[:2]
        chat_id, user_id = int(chat_id_text), int(user_id_text)
        event_timestamp = int(payload_parts[2]) if len(payload_parts) == 3 else None
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "This removal action is invalid.", show_alert=True)
        return

    chat_id_values = [chat_id, str(chat_id)]
    channel = channels_col.find_one({"channel_id": {"$in": chat_id_values}})
    if not channel:
        bot.answer_callback_query(call.id, "This group or channel is no longer managed by the bot.", show_alert=True)
        return

    if event_timestamp is not None:
        notice = free_join_admin_notices_col.find_one({
            "_id": f"{chat_id}:{user_id}:{event_timestamp}",
        })
    else:
        # Older persistent alerts used a callback without the join timestamp.
        notice = free_join_admin_notices_col.find_one(
            {"chat_id": chat_id, "user_id": user_id},
            sort=[("joined_at", -1)],
        )
    if not notice:
        bot.answer_callback_query(call.id, "This removal alert has expired. Open the latest join alert.", show_alert=True)
        return
    if notice.get("removed_at"):
        bot.answer_callback_query(call.id, "This user was already removed.")
        return

    user_id_values = [user_id, str(user_id)]
    sub = users_col.find_one({
        "user_id": {"$in": user_id_values},
        "channel_id": {"$in": chat_id_values},
    })
    if not sub or sub.get("subscription_type") not in ("free_group", "free_trial"):
        bot.answer_callback_query(call.id, "No free-access record was found for this user.", show_alert=True)
        return

    invite_link = sub.get("invite_link")
    trial_claim = None
    if sub.get("subscription_type") == "free_trial":
        trial_claim = free_trial_claims_col.find_one({
            "user_id": {"$in": user_id_values},
            "channel_id": {"$in": chat_id_values},
        })
        if trial_claim:
            invite_link = trial_claim.get("invite_link") or invite_link

    removed, detail = remove_user_from_chat(chat_id, user_id)
    if removed:
        users_col.delete_many({"channel_id": {"$in": chat_id_values},
                               "user_id": {"$in": user_id_values},
                               "subscription_type": {"$in": ["free_group", "free_trial"]}})
        removal_result = free_join_admin_notices_col.update_one(
            {"_id": notice["_id"], "removed_at": {"$exists": False}},
            {"$set": {
                "removed_at": datetime.now(),
                "removed_by": int(call.from_user.id),
            }},
        )
        if not removal_result.modified_count:
            bot.answer_callback_query(call.id, "This user was already removed.")
            return
        # Revoke the known link as a fallback when Telegram omitted it in the
        # join update. The exact used link is already revoked at join time.
        if invite_link:
            try:
                bot.revoke_chat_invite_link(chat_id, invite_link)
            except Exception as e:
                print(f"[free_evict] invite revoke failed chat={chat_id} user={user_id}: {e}", flush=True)
        try:
            markup = _contact_admin_markup(channel)
            channel_name = escape(channel.get("name") or "this group or channel")
            notice = (
                "⚠️ <b>Access removed</b>\n\n"
                f"You have been removed from <b>{channel_name}</b> for administrative reasons.\n\n"
                "If you need help or believe this was a mistake, contact the admin."
            )
            bot.send_message(user_id, notice, parse_mode="HTML", reply_markup=markup, vanish_delay=None)
        except Exception as e:
            print(f"[free_evict] user notice failed user={user_id} chat={chat_id}: {e}", flush=True)
    try:
        bot.answer_callback_query(
            call.id,
            (f"Removed user {user_id} from {channel.get('name') or 'the chat'}." if removed else detail)[:190],
            show_alert=not removed,
        )
    except Exception:
        pass

def _is_chat_admin_message(message):
    """True if sender may use /remove inside a group or channel."""
    chat_id = message.chat.id
    sender_chat = getattr(message, 'sender_chat', None)

    if sender_chat is not None and sender_chat.id == chat_id:
        return True

    if message.from_user:
        if is_admin_user_id(message.from_user.id):
            return True
        if message.from_user.id == GROUP_ANONYMOUS_BOT_ID:
            return True
        try:
            member = bot.get_chat_member(chat_id, message.from_user.id)
            if member.status in ('creator', 'administrator'):
                return True
        except Exception:
            pass

    if message.chat.type == 'channel' and sender_chat is not None:
        return True

    return False

# =====================================================================
# PER-GROUP FEATURE SETTINGS  (/em emoji react)
# ---------------------------------------------------------------------
# Settings are stored in group_chat_settings_col keyed by chat_id.
# Schema: { "_id": chat_id (int), "emoji_react": bool }
# =====================================================================

def _get_group_chat_settings(chat_id):
    """Return the settings doc for `chat_id`, or a default-ON dict if absent."""
    try:
        doc = group_chat_settings_col.find_one({"_id": int(chat_id)})
        if doc:
            return doc
    except Exception as e:
        print(f"[group-settings] read error chat={chat_id}: {e}")
    return {"_id": int(chat_id), "emoji_react": True}

def _set_group_chat_setting(chat_id, field, value):
    """Upsert a single boolean field for a group."""
    try:
        group_chat_settings_col.update_one(
            {"_id": int(chat_id)},
            {"$set": {field: bool(value), "updated_at": datetime.now(timezone.utc)}},
            upsert=True,
        )
        return True
    except Exception as e:
        print(f"[group-settings] write error chat={chat_id} field={field}: {e}")
        return False

def is_emoji_react_enabled(chat_id):
    """True (default) unless admin explicitly disabled it for this group."""
    return bool(_get_group_chat_settings(chat_id).get("emoji_react", True))


def _parse_on_off(text):
    """Return True for 'on', False for 'off', None if unrecognised."""
    val = (text or "").strip().lower()
    if val == "on":
        return True
    if val == "off":
        return False
    return None


def _em_check(message):
    """Guard /em so only a group admin (including anonymous admins) can use it."""
    if message.chat.type not in ("group", "supergroup"):
        return False
    return _is_chat_admin_message(message)


EM_VANISH_SECONDS = 5  # both the command message and the bot reply auto-delete after 5 s


group_admin_commands = [
    BotCommand("em", "Toggle emoji reactions on/off for this group"),
    BotCommand("remove", "Remove user(s) from this group/channel"),
    BotCommand("sync", "Sync member data of this group/channel"),
    BotCommand("import", "Import member list for this group/channel"),
    BotCommand("about", "Show user subscription info"),
]

def sync_group_admin_commands(chat_id):
    """Set the supported command menu for one chat's administrators."""
    try:
        scope = BotCommandScopeChatAdministrators(int(chat_id))
        bot.set_my_commands(group_admin_commands, scope=scope)
    except Exception as e:
        print(f"[menu] couldn't sync admin commands for group {chat_id}: {e}")


def _delete_command_message(message):
    """Schedule the user's own settings command message for deletion."""
    try:
        schedule_delete(message.chat.id, message.message_id, EM_VANISH_SECONDS)
    except Exception:
        pass


@bot.message_handler(commands=["em"], func=_em_check)
def cmd_emoji_react(message):
    """
    /em on  — enable auto emoji reactions for this group
    /em off — disable them
    Both the command and the bot reply auto-vanish after EM_VANISH_SECONDS.
    """
    args = (message.text or "").strip().split(None, 1)
    state_arg = args[1].strip() if len(args) > 1 else ""
    state = _parse_on_off(state_arg)
    chat_id = message.chat.id

    # Schedule the admin's command message to vanish
    _delete_command_message(message)

    if state is None:
        current = "🟢 ON" if is_emoji_react_enabled(chat_id) else "🔴 OFF"
        try:
            bot.reply_to(
                message,
                f"😀 <b>Emoji Reactions</b> are currently <b>{current}</b> in this group.\n\n"
                f"Use <code>/em on</code> or <code>/em off</code> to change it.",
                parse_mode="HTML",
                vanish_delay=EM_VANISH_SECONDS,
            )
        except Exception:
            pass
        return

    ok = _set_group_chat_setting(chat_id, "emoji_react", state)
    label = "🟢 Enabled" if state else "🔴 Disabled"
    if ok:
        reply = f"😀 <b>Emoji Reactions</b> have been <b>{label}</b> for this group."
    else:
        reply = "⚠️ Failed to save setting — please try again."
    try:
        bot.reply_to(message, reply, parse_mode="HTML", vanish_delay=EM_VANISH_SECONDS)
    except Exception:
        pass
    print(f"[group-settings] /em {'on' if state else 'off'} chat={chat_id} "
          f"by user={getattr(message.from_user, 'id', 'anon')}")


def _get_protected_admin_ids(chat_id):
    admin_ids = {GROUP_ANONYMOUS_BOT_ID}
    admin_ids.update(ADMIN_USER_IDS)
    try:
        admin_ids.add(bot.get_me().id)
    except Exception:
        pass
    try:
        for a in bot.get_chat_administrators(chat_id):
            if a.user:
                admin_ids.add(a.user.id)
    except Exception:
        pass
    return admin_ids

def _refresh_username_for(user_ids, target_lower, limit=400):
    """Ask Telegram for each candidate's CURRENT username until one matches.

    Works because the bot has a private DM chat with every subscriber (they bought
    through the bot), so getChat(uid) succeeds even when the username stored in
    seen_users/chat_members is stale, missing, or was never recorded.
    Returns (user_id, display_username) or (None, None)."""
    checked = 0
    for uid in user_ids:
        if checked >= limit:
            break
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            continue
        checked += 1
        try:
            chat = bot.get_chat(uid)
            uname = getattr(chat, 'username', None)
            if uname and uname.lower() == target_lower:
                return int(uid), uname
        except telebot.apihelper.ApiTelegramException as e:
            if e.error_code == 429:
                _sleep_retry_after(e)
        except Exception:
            pass
        time.sleep(0.03)
    return None, None

def _resolve_username_to_id(raw, chat_id=None, candidate_ids=None):
    """Resolve a @username / bare username to (numeric user_id, display_username).

    Checks, in order:
      1. Telegram getChat — authoritative for users the bot has already met
         (also handles usernames that were reused after being freed)
      2. seen_users  — anyone who has ever used the bot
      3. chat_members — anyone observed inside a specific chat
      4. chat_members — anyone observed in any chat the bot tracks
      5. candidate_ids — refresh each candidate's current username from Telegram
         (subscribers always succeed here because the bot has their DM chat)
    """
    username = raw.strip().lstrip('@')
    if not username or not all(c.isalnum() or c == '_' for c in username):
        return None, None
    username_lower = username.lower()

    try:
        chat = bot.get_chat(f"@{username}")
        if chat and getattr(chat, 'type', None) == 'private' and getattr(chat, 'id', None):
            return int(chat.id), (getattr(chat, 'username', None) or username)
    except Exception:
        pass

    query = {"username": {"$regex": f"^{username}$", "$options": "i"}}

    doc = None
    try:
        doc = seen_users_col.find_one(query)
    except Exception:
        doc = None

    if not doc and chat_id is not None:
        try:
            doc = chat_members_col.find_one({"chat_id": {"$in": [int(chat_id), str(chat_id)]}, "username": query["username"]})
        except Exception:
            doc = None

    if not doc:
        try:
            doc = chat_members_col.find_one(query)
        except Exception:
            doc = None

    if doc and doc.get("user_id"):
        return int(doc["user_id"]), (doc.get("username") or username)

    if candidate_ids:
        return _refresh_username_for(candidate_ids, username_lower)

    return None, None

_MEMBER_LINE_RE_USERNAME = re.compile(r'@([A-Za-z0-9_]{5,})')
_MEMBER_LINE_RE_ID = re.compile(r'(?<!@)\b(\d{6,})\b')

def _parse_member_line(line):
    """Parse one member-list line into (user_id, username); either may be None.

    Accepts: 123456789 / @username / Name @username / Name @username (123456789)
    / 123456789 Name, etc. CSV lines like "ID,username,First,Last" are parsed
    too. Lines starting with '#' or '//' are skipped as comments."""
    line = line.strip()
    if not line or line.startswith('#') or line.startswith('//'):
        return None, None
    if ',' in line:
        return _parse_csv_member_line(line)
    ids = [int(x) for x in _MEMBER_LINE_RE_ID.findall(line)]
    unames = [u for u in _MEMBER_LINE_RE_USERNAME.findall(line)]
    user_id = ids[0] if ids else None
    username = unames[0] if unames else None
    return user_id, username

def _parse_csv_member_line(line):
    """Parse a comma-separated row: User ID,Username,First Name,Last Name.
    The header row is skipped. Only the ID and username columns are kept."""
    fields = [f.strip() for f in line.split(',')]
    if fields and fields[0].lower().startswith('user id'):
        return None, None
    user_id = None
    username = None
    for i, field in enumerate(fields):
        if not field:
            continue
        if i == 0:
            try:
                user_id = int(field)
                continue
            except ValueError:
                pass
        if username is None:
            candidate = field.lstrip('@')
            if len(candidate) >= 5 and re.fullmatch(r'[A-Za-z0-9_]+', candidate):
                username = candidate
        if user_id is not None and username is not None:
            break
    return user_id, username

def import_chat_members(chat_id, text):
    """Bulk-import a member list (usernames / user IDs) into chat_members_col.

    Returns a list of {"user_id", "username"} dicts. User IDs are stored as-is;
    usernames are stored too — resolved to a numeric ID when possible, otherwise
    kept as a username-only record (user_id=None) so importing by username never
    requires the user to have interacted with the bot."""
    imported = []
    for raw_line in text.splitlines():
        user_id, username = _parse_member_line(raw_line)
        if user_id:
            imported.append({"user_id": user_id, "username": username})
        elif username:
            resolved_id, resolved_name = _resolve_username_to_id(username)
            if resolved_id:
                imported.append({"user_id": resolved_id, "username": resolved_name or username})
            else:
                imported.append({"user_id": None, "username": username})
    return imported

def store_imported_members(chat_id, imported):
    """Persist an import result. Returns the number of members stored.
    Usernames that couldn't be resolved to a numeric ID are still stored as
    username-only records so the import never requires user interaction."""
    saved = 0
    for item in imported:
        uid = item["user_id"]
        uname = item.get("username")
        if uid:
            track_chat_member(chat_id, uid, uname, None)
            try:
                seen_users_col.update_one(
                    {"user_id": uid},
                    {"$set": {"user_id": uid, "username": uname or "", "last_seen": datetime.now()}},
                    upsert=True
                )
            except Exception:
                pass
            saved += 1
        elif uname:
            try:
                chat_members_col.update_one(
                    {"chat_id": chat_id, "user_id": None, "username": uname},
                    {"$set": {"chat_id": chat_id, "user_id": None, "username": uname,
                              "last_seen": datetime.now()}},
                    upsert=True
                )
            except Exception:
                pass
            saved += 1
    return saved

def _channel_subscriber_ids(chat_id):
    """Numeric user_ids of everyone subscribed to this channel (from users_col).
    Matches channel_id stored as int OR string for safety."""
    ids = set()
    try:
        for s in users_col.find({"channel_id": {"$in": [int(chat_id), str(chat_id)]}}):
            try:
                ids.add(int(s['user_id']))
            except (TypeError, ValueError):
                pass
    except Exception:
        pass
    return ids

def _chat_seen_member_ids(chat_id):
    """Numeric user_ids the bot has observed inside this chat (message + member updates)."""
    ids = set()
    try:
        for m in chat_members_col.find({"chat_id": {"$in": [int(chat_id), str(chat_id)]}}):
            try:
                ids.add(int(m['user_id']))
            except (TypeError, ValueError):
                pass
    except Exception:
        pass
    return ids

def _admin_channel_ids():
    """Channel ids (int) registered by the bot owner."""
    ids = set()
    try:
        for c in channels_col.find({"admin_id": ADMIN_ID}):
            try:
                ids.add(int(c['channel_id']))
            except (TypeError, ValueError):
                pass
    except Exception:
        pass
    return ids

def _admin_active_subscriber_ids():
    """Numeric user_ids of every ACTIVE subscriber across the admin's channels
    (used by /remove in the private DM)."""
    ids = set()
    now = datetime.now().timestamp()
    admin_channel_ids = _admin_channel_ids()
    try:
        for s in users_col.find({}):
            if not is_active_subscription(s, now):
                continue
            try:
                if int(s['channel_id']) in admin_channel_ids:
                    ids.add(int(s['user_id']))
            except (TypeError, ValueError):
                continue
    except Exception:
        pass
    return ids


def _channel_id_values(chat_id):
    """Return both Mongo representations used by older subscription records."""
    return [int(chat_id), str(chat_id)]


def _minimal_message_text(text):
    """Normalize decorative Unicode alphabets to Telegram's regular text font."""
    return unicodedata.normalize("NFKC", str(text or ""))


_HTML_TEXT_TOKEN_RE = re.compile(
    r"<tg-button-row\b[^>]*>.*?</tg-button-row\s*>|<tg-button\b[^>]*>.*?</tg-button\s*>|"
    r"<code\b[^>]*>.*?</code\s*>|<pre\b[^>]*>.*?</pre\s*>|"
    r"<!--.*?-->|<[^>]*>|&(?:#[0-9]+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);|"
    r"https?://[^\s<]+|tg://[^\s<]+|(?<!\w)/[A-Za-z][A-Za-z0-9_]*(?:@[A-Za-z0-9_]+)?|"
    r"-100\d{8,}|⁽[^⁾]*⁾(?:˖✧)?",
    re.IGNORECASE | re.DOTALL,
)
_PLAIN_TEXT_TOKEN_RE = re.compile(
    r"https?://\S+|tg://\S+|```[\s\S]*?```|`[^`\n]*`|"
    r"(?<![\w@])@(?:[A-Za-z0-9]|\\_){5,32}(?![A-Za-z0-9_])|"
    r"(?<!\w)/[A-Za-z][A-Za-z0-9_]*(?:@[A-Za-z0-9_]+)?|-100\d{8,}|⁽[^⁾]*⁾(?:˖✧)?",
    re.IGNORECASE,
)
_RICH_BUTTON_TAG_RE = re.compile(
    r"</?tg-button(?:-row)?\b[^>]*>|"
    r"&lt;/?tg-button(?:-row)?\b.*?&gt;|"
    r"&#0*60;/?tg-button(?:-row)?\b.*?&#0*62;",
    re.IGNORECASE | re.DOTALL,
)


def _strip_rich_button_tags_from_plain_text(text):
    """Keep Rich Message button markup out of ordinary Telegram text payloads."""
    if not isinstance(text, str) or "tg-button" not in text.lower():
        return text
    return _RICH_BUTTON_TAG_RE.sub("", text)


_USERNAME_MENTION_RE = re.compile(
    r"(?<![\w@])@((?:[A-Za-z0-9]|\\_){5,32})(?![A-Za-z0-9_])"
)
_USERNAME_LINK_PROTECTED_HTML_RE = re.compile(
    r"<a\b[^>]*>[\s\S]*?</a\s*>|<code\b[^>]*>[\s\S]*?</code\s*>|"
    r"<pre\b[^>]*>[\s\S]*?</pre\s*>|<tg-button\b[^>]*>[\s\S]*?</tg-button\s*>|"
    r"https?://[^\s<]+|tg://[^\s<]+",
    re.IGNORECASE,
)
_USERNAME_LINK_PROTECTED_MARKDOWN_RE = re.compile(
    r"```[\s\S]*?```|`[^`\n]*`|\[[^\]\n]*\]\([^\)\n]*\)|"
    r"https?://[^\s)]+|tg://[^\s)]+",
    re.IGNORECASE,
)


def _linkify_usernames(text, parse_mode):
    """Make displayed @usernames clickable while leaving code and existing links alone."""
    if not isinstance(text, str) or not text:
        return text
    mode = str(getattr(parse_mode, "value", parse_mode) or "").lower()
    if mode not in ("html", "markdown", "markdownv2"):
        return text

    protected_re = (
        _USERNAME_LINK_PROTECTED_HTML_RE if mode == "html"
        else _USERNAME_LINK_PROTECTED_MARKDOWN_RE
    )

    def make_link(match):
        username = match.group(1).replace(r"\_", "_")
        target = f"https://t.me/{username}"
        if mode == "html":
            return f'<a href="{target}">@{username}</a>'
        label = f"@{username}"
        if mode in ("markdown", "markdownv2"):
            label = label.replace("_", r"\_")
        return f"[{label}]({target})"

    pieces = []
    position = 0
    for protected in protected_re.finditer(text):
        segment = text[position:protected.start()]
        pieces.append(_USERNAME_MENTION_RE.sub(make_link, segment))
        pieces.append(protected.group(0))
        position = protected.end()
    pieces.append(_USERNAME_MENTION_RE.sub(make_link, text[position:]))
    return "".join(pieces)


def _sanitize_plain_telegram_payload(value, field_name=None):
    """Remove rich-button tags recursively from non-Rich-Message API payloads."""
    if field_name in ("rich_message", "richMessage"):
        return value
    if isinstance(value, str):
        return _strip_rich_button_tags_from_plain_text(value)
    if isinstance(value, dict):
        return {key: _sanitize_plain_telegram_payload(item, key) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_plain_telegram_payload(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_plain_telegram_payload(item) for item in value)
    return value


_MESSAGE_TEST_SETTING_ID = "outgoing_message_test_user"
_message_test_target_lock = RLock()
_message_test_target_user_id = None
try:
    _saved_message_test_target = settings_col.find_one({"_id": _MESSAGE_TEST_SETTING_ID}) or {}
    _saved_target_id = int(_saved_message_test_target["user_id"])
    _message_test_target_user_id = _saved_target_id if _saved_target_id > 0 else None
except (KeyError, TypeError, ValueError):
    _message_test_target_user_id = None
except Exception as e:
    print(f"[message-test] could not load test recipient: {e}", flush=True)


def _get_message_test_target_user_id():
    with _message_test_target_lock:
        return _message_test_target_user_id


def _set_message_test_target_user_id(user_id):
    try:
        parsed_id = int(user_id) if user_id else None
    except (TypeError, ValueError):
        parsed_id = None
    with _message_test_target_lock:
        _message_test_target_user_id = parsed_id if parsed_id and parsed_id > 0 else None


_original_telegram_make_request = telebot.apihelper._make_request


def _make_request_without_raw_rich_button_tags(token, method_name, method='get', params=None, files=None):
    """Final guard for ordinary Telegram messages that bypass bot method wrappers.

    Rich Message requests intentionally retain tg-button markup inside their
    rich_message payload. Plain message/caption API calls must never expose the
    markup as literal text to a user.
    """
    if isinstance(params, dict):
        params = _sanitize_plain_telegram_payload(params)
    return _original_telegram_make_request(token, method_name, method=method, params=params, files=files)


telebot.apihelper._make_request = _make_request_without_raw_rich_button_tags


def _style_message_text(text, parse_mode=None, preserve_rich_button_tags=False):
    """Apply the same regular sans-serif lettering used on buttons to message copy.

    Formatting delimiters, HTML tags/entities, links, code snippets, and compact
    superscript tags are preserved so styling doesn't break Telegram formatting.
    """
    if not isinstance(text, str) or not text:
        return text
    if not preserve_rich_button_tags:
        text = _strip_rich_button_tags_from_plain_text(text)
    mode = getattr(parse_mode, "value", parse_mode)
    text = _linkify_usernames(text, mode)
    token_re = _HTML_TEXT_TOKEN_RE if str(mode or "").lower() == "html" else _PLAIN_TEXT_TOKEN_RE
    pieces = []
    position = 0
    for match in token_re.finditer(text):
        pieces.append(_to_sans_serif(unicodedata.normalize("NFKC", text[position:match.start()])))
        pieces.append(match.group(0))
        position = match.end()
    pieces.append(_to_sans_serif(unicodedata.normalize("NFKC", text[position:])))
    return "".join(pieces)


def _style_rich_message(rich_message):
    """Style text payloads in Telegram rich messages while retaining their markup."""
    if rich_message is None:
        return
    for field, mode in (("html", "HTML"), ("markdown", "Markdown")):
        value = getattr(rich_message, field, None)
        if isinstance(value, str) and value:
            try:
                setattr(rich_message, field, _style_message_text(
                    value, mode, preserve_rich_button_tags=True,
                ))
            except Exception:
                pass


def _wrap_message_text_method(method, text_name, positional_index, parse_mode_name="parse_mode",
                              parse_mode_position=None):
    """Style a TeleBot method's text/caption argument without changing its API."""
    original = getattr(bot, method, None)
    if not callable(original):
        return

    def styled_method(*args, **kwargs):
        args = list(args)
        if text_name in kwargs:
            kwargs[text_name] = _strip_rich_button_tags_from_plain_text(kwargs[text_name])
        elif len(args) > positional_index:
            args[positional_index] = _strip_rich_button_tags_from_plain_text(args[positional_index])
        if kwargs.get("entities") is not None or kwargs.get("caption_entities") is not None:
            return original(*args, **kwargs)
        parse_mode = kwargs.get(parse_mode_name)
        if parse_mode is None and parse_mode_position is not None and len(args) > parse_mode_position:
            parse_mode = args[parse_mode_position]
        text = kwargs.get(text_name)
        if text is None and len(args) > positional_index:
            text = args[positional_index]
        if parse_mode is None and isinstance(text, str) and _USERNAME_MENTION_RE.search(text):
            # Plain @mentions lose their link when the bot applies decorative
            # Unicode lettering. Move this message to escaped HTML so the
            # username can be an explicit Telegram link.
            text = escape(text)
            parse_mode = "HTML"
            if text_name in kwargs:
                kwargs[text_name] = text
            elif len(args) > positional_index:
                args[positional_index] = text
            if parse_mode_position is not None and len(args) > parse_mode_position:
                args[parse_mode_position] = parse_mode
            else:
                kwargs[parse_mode_name] = parse_mode
        if text_name in kwargs:
            kwargs[text_name] = _style_message_text(kwargs[text_name], parse_mode)
        elif len(args) > positional_index:
            args[positional_index] = _style_message_text(args[positional_index], parse_mode)
        rich_message = kwargs.get("rich_message")
        if rich_message is not None:
            _style_rich_message(rich_message)
        return original(*args, **kwargs)

    setattr(bot, method, styled_method)


# Keep all outbound bot copy in the same regular sans-serif Unicode style as
# button labels. Install these after the delivery wrappers and text helpers.
for _method, _text_name, _position, _parse_mode_name, _parse_mode_position in (
    ("send_message", "text", 1, "parse_mode", 2),
    ("reply_to", "text", 1, "parse_mode", None),
    ("send_photo", "caption", 2, "parse_mode", 3),
    ("send_video", "caption", 6, "parse_mode", 7),
    ("send_document", "caption", 3, "parse_mode", 5),
    ("send_audio", "caption", 2, "parse_mode", 8),
    ("send_animation", "caption", 6, "parse_mode", 7),
    ("send_voice", "caption", 2, "parse_mode", 6),
    ("edit_message_text", "text", 0, "parse_mode", 4),
    ("edit_message_caption", "caption", 0, "parse_mode", 4),
):
    _wrap_message_text_method(
        _method, _text_name, _position, _parse_mode_name, _parse_mode_position,
    )

_original_send_rich_message = getattr(bot, "send_rich_message", None)
if callable(_original_send_rich_message):
    def _send_styled_rich_message(*args, **kwargs):
        rich = kwargs.get("rich_message")
        if rich is None and len(args) > 1:
            rich = args[1]
        _style_rich_message(rich)
        return _original_send_rich_message(*args, **kwargs)
    bot.send_rich_message = _send_styled_rich_message

_original_send_media_group = getattr(bot, "send_media_group", None)
if callable(_original_send_media_group):
    def _send_styled_media_group(chat_id, media, *args, **kwargs):
        styled_media = []
        for item in media or []:
            cloned = dict(item) if isinstance(item, dict) else copy.copy(item)
            if isinstance(cloned, dict):
                caption = cloned.get("caption")
                has_entities = cloned.get("caption_entities") is not None
                mode = cloned.get("parse_mode") or kwargs.get("parse_mode")
                if isinstance(caption, str) and not has_entities:
                    cloned["caption"] = _style_message_text(caption, mode)
            else:
                caption = getattr(cloned, "caption", None)
                has_entities = getattr(cloned, "caption_entities", None) is not None
                mode = getattr(cloned, "parse_mode", None) or kwargs.get("parse_mode")
                if isinstance(caption, str) and not has_entities:
                    cloned.caption = _style_message_text(caption, mode)
            styled_media.append(cloned)
        return _original_send_media_group(chat_id, styled_media, *args, **kwargs)
    bot.send_media_group = _send_styled_media_group


def _resolve_replaced_channel_id(chat_id):
    """Resolve stale checkout IDs to the current backup chat for that product."""
    try:
        old_id = int(chat_id)
    except (TypeError, ValueError):
        return chat_id
    if channels_col.find_one({"channel_id": old_id}):
        return old_id
    replacement = channels_col.find_one({"$or": [
        {"backup_replaced_from": old_id},
        {"replaced_channel_ids": old_id},
    ]})
    try:
        return int(replacement["channel_id"]) if replacement else old_id
    except (TypeError, ValueError, KeyError):
        return old_id


def _active_channel_subscriptions(chat_id):
    now = datetime.now().timestamp()
    try:
        active = []
        for sub in users_col.find({"channel_id": {"$in": _channel_id_values(chat_id)}}):
            if sub.get("lifetime") is True:
                active.append(sub)
                continue
            expiry = sub.get("expiry")
            if isinstance(expiry, datetime):
                expiry = expiry.timestamp()
            try:
                if expiry is not None and float(expiry) > now:
                    active.append(sub)
            except (TypeError, ValueError, OverflowError):
                continue
        return active
    except Exception as e:
        print(f"[channel_health] couldn't read subscriptions for {chat_id}: {e}", flush=True)
        return None


def _unique_active_subscriptions(chat_id):
    """Return one current subscription per Telegram user for this channel."""
    subscriptions = _active_channel_subscriptions(chat_id)
    if subscriptions is None:
        return None
    by_user = {}
    for sub in subscriptions:
        try:
            user_id = int(sub["user_id"])
        except (KeyError, TypeError, ValueError):
            continue
        expiry = sub.get("expiry")
        if isinstance(expiry, datetime):
            expiry = expiry.timestamp()
        try:
            score = float("inf") if sub.get("lifetime") is True else float(expiry)
        except (TypeError, ValueError, OverflowError):
            score = 0
        previous = by_user.get(user_id)
        if previous is None or score > previous[0]:
            by_user[user_id] = (score, sub)
    return {user_id: pair[1] for user_id, pair in by_user.items()}


def _claim_subscription_notice(chat_id, user_id, claim_field, sent_field, token,
                               active_only=True, channel_ids=None):
    """Atomically reserve a per-user notice across duplicate subscription records."""
    now = datetime.now()
    base_query = {
        "channel_id": {"$in": channel_ids or _channel_id_values(chat_id)},
        "user_id": {"$in": [int(user_id), str(user_id)]},
    }
    conditions = [
        {sent_field: {"$ne": token}},
        {"$or": [
            {f"{claim_field}.token": {"$exists": False}},
            {f"{claim_field}.token": {"$ne": token}},
            {f"{claim_field}.claimed_at": {"$lt": now - timedelta(minutes=15)}},
        ]},
    ]
    if active_only:
        conditions.insert(0, {"$or": [{"lifetime": True}, {"expiry": {"$gt": now.timestamp()}}]})
    query = {**base_query, "$and": conditions}
    result = users_col.update_many(query, {"$set": {
        f"{claim_field}.token": token,
        f"{claim_field}.claimed_at": now,
    }})
    return result.modified_count > 0, base_query


def _subscription_notice_recipients(chat_id, sent_field, token):
    """Find users already notified, including legacy duplicate subscription rows."""
    notified = set()
    try:
        for sub in users_col.find({
            "channel_id": {"$in": _channel_id_values(chat_id)},
            sent_field: token,
        }):
            try:
                notified.add(int(sub["user_id"]))
            except (KeyError, TypeError, ValueError):
                continue
        return notified
    except Exception as e:
        print(f"[channel_health] couldn't check prior notices for {chat_id}: {e}", flush=True)
        return None


def _delete_stored_subscription_notice(user_query, message_id_field, chat_id_field):
    """Delete tracked notices when replacing them with a newer status message."""
    try:
        for sub in users_col.find({**user_query, message_id_field: {"$exists": True}}):
            try:
                recipient_id = int(sub.get("user_id"))
                chat_id = int(sub.get(chat_id_field) or recipient_id)
                message_id = int(sub[message_id_field])
                bot.delete_message(chat_id, message_id)
            except Exception:
                continue
        users_col.update_many(
            user_query,
            {"$unset": {message_id_field: "", chat_id_field: ""}},
        )
    except Exception as e:
        print(f"[channel_health] couldn't clear previous subscriber notice: {e}", flush=True)


def _send_channel_unavailable_notices(channel):
    """Notify active and lifetime subscribers once for an unavailable channel."""
    channel_id = int(channel["channel_id"])
    incident_id = channel.get("availability_incident_id") or str(channel_id)
    name = _minimal_message_text(channel.get("name") or "This group/channel")
    contact_url = contact_admin_url() or (f"tg://user?id={channel.get('admin_id') or ADMIN_ID}" if (channel.get('admin_id') or ADMIN_ID) else None)
    subscriptions = _unique_active_subscriptions(channel_id)
    if subscriptions is None:
        return
    already_notified = _subscription_notice_recipients(channel_id, "unavailable_notice_for", incident_id)
    if already_notified is None:
        return
    for user_id in subscriptions:
        if user_id in already_notified:
            continue
        markup = InlineKeyboardMarkup()
        if contact_url:
            markup.add(InlineKeyboardButton("Contact Admin", url=contact_url))
        try:
            claimed, user_query = _claim_subscription_notice(
                channel_id, user_id, "unavailable_notice_claim", "unavailable_notice_for", incident_id,
            )
        except Exception as e:
            print(f"[channel_health] couldn't claim outage notice for user {user_id}: {e}", flush=True)
            continue
        if not claimed:
            continue
        try:
            _delete_stored_subscription_notice(
                user_query, "unavailable_notice_message_id", "unavailable_notice_chat_id",
            )
            sent_message = bot.send_message(
                user_id,
                _build_channel_unavailable_notice(name),
                reply_markup=markup,
                vanish_delay=None,
            )
            users_col.update_many(
                {**user_query, "unavailable_notice_claim.token": incident_id},
                {"$set": {
                    "unavailable_notice_for": incident_id,
                    "unavailable_notice_message_id": sent_message.message_id,
                    "unavailable_notice_chat_id": user_id,
                }, "$unset": {"unavailable_notice_claim": ""}},
            )
        except Exception as e:
            try:
                users_col.update_many(
                    {**user_query, "unavailable_notice_claim.token": incident_id},
                    {"$unset": {"unavailable_notice_claim": ""}},
                )
            except Exception:
                pass
            print(f"[channel_health] couldn't notify user {user_id} about {channel_id}: {e}", flush=True)


def _mark_channel_unavailable(channel, detail):
    channel_id = int(channel["channel_id"])
    checked_at = datetime.now()
    new_incident_id = secrets.token_hex(8)
    transition = channels_col.update_one(
        {"_id": channel["_id"], "availability_status": {"$ne": "unavailable"}},
        {"$set": {
            "availability_status": "unavailable",
            "availability_incident_id": new_incident_id,
            "availability_checked_at": checked_at,
            "availability_detail": str(detail)[:500],
            "unavailable_admin_alerted": False,
        }},
    )
    # Automatically close sales only when the channel wasn't already paused by
    # the admin, so a later backup can restore the prior manual pause state.
    channels_col.update_one(
        {"_id": channel["_id"], "availability_status": "unavailable", "paused": {"$ne": True}},
        {"$set": {"paused": True, "availability_auto_paused": True}},
    )
    previous = channels_col.find_one({"_id": channel["_id"]}) or {}
    incident_id = previous.get("availability_incident_id")
    if not incident_id:
        channels_col.update_one(
            {"_id": channel["_id"], "availability_status": "unavailable",
             "availability_incident_id": {"$exists": False}},
            {"$set": {"availability_incident_id": new_incident_id,
                       "availability_checked_at": checked_at,
                       "availability_detail": str(detail)[:500],
                       "unavailable_admin_alerted": False}},
        )
        previous = channels_col.find_one({"_id": channel["_id"]}) or {}
        incident_id = previous.get("availability_incident_id") or new_incident_id
    channel.update({"availability_status": "unavailable", "availability_incident_id": incident_id})

    try:
        claim = channels_col.update_one(
            {"_id": channel["_id"], "availability_incident_id": incident_id,
             "unavailable_admin_alerted": {"$ne": True},
             "$or": [
                 {"unavailable_admin_alert_claim.token": {"$exists": False}},
                 {"unavailable_admin_alert_claim.token": {"$ne": incident_id}},
                 {"unavailable_admin_alert_claim.claimed_at": {"$lt": checked_at - timedelta(minutes=15)}},
             ]},
            {"$set": {"unavailable_admin_alert_claim.token": incident_id,
                       "unavailable_admin_alert_claim.claimed_at": checked_at}},
        )
        if claim.modified_count:
            admin_id = int(channel.get("admin_id") or ADMIN_ID)
            markup = InlineKeyboardMarkup()
            markup.add(InlineKeyboardButton("➕ Add Backup", callback_data=f"chreplace_{channel_id}"))
            try:
                bot.send_message(
                    admin_id,
                    f"Channel unavailable\n\n{_minimal_message_text(channel.get('name') or 'Unnamed')} "
                    f"({channel_id}) cannot currently be accessed by the bot.\n"
                    "Please check its Telegram status or add a backup chat.\n\n"
                    f"Telegram response: {_minimal_message_text(str(detail)[:300])}",
                    reply_markup=markup,
                    vanish_delay=None,
                )
                channels_col.update_one(
                    {"_id": channel["_id"], "unavailable_admin_alert_claim.token": incident_id},
                    {"$set": {"unavailable_admin_alerted": True},
                     "$unset": {"unavailable_admin_alert_claim": ""}},
                )
            except Exception as e:
                channels_col.update_one(
                    {"_id": channel["_id"], "unavailable_admin_alert_claim.token": incident_id},
                    {"$unset": {"unavailable_admin_alert_claim": ""}},
                )
                print(f"[channel_health] couldn't alert admin for {channel_id}: {e}", flush=True)
    except Exception as e:
        print(f"[channel_health] couldn't claim admin alert for {channel_id}: {e}", flush=True)

    _send_channel_unavailable_notices(channel)


def _is_definitive_chat_access_error(error):
    """Avoid treating Telegram/network outages or rate limits as a banned chat."""
    code = getattr(error, "error_code", None)
    if code not in (400, 403):
        return False
    description = str(getattr(error, "description", "") or error).lower()
    return any(phrase in description for phrase in (
        "chat not found", "bot was kicked", "bot is not a member",
        "bot is not a participant", "have no access to the chat",
        "channel private",
    ))


def _build_channel_unavailable_notice(channel_name):
    """User-facing apology shared by the unavailable and corrected-notice flows."""
    return (
        f"I’m sorry. I can’t currently access {channel_name} on Telegram.\n\n"
        "Please contact the admin. A backup group/channel will be provided as soon as it is ready."
    )


def _build_backup_available_notice(channel_name):
    return (
        "Backup is ready\n\n"
        f"A backup for {channel_name} is now available. Use the button below to join."
    )


def _build_waitlist_available_notice(channel_name):
    return (
        f"🔔 Good news! *{channel_name}* is back!\n\n"
        "Tap below to check out the plans and grab a subscription."
    )


def check_managed_channel_availability():
    """Periodically check managed chats, ignoring transient Bot API failures."""
    try:
        me = bot.get_me()
        for channel in channels_col.find({"channel_id": {"$exists": True}}):
            try:
                chat_id = int(channel["channel_id"])
                bot.get_chat(chat_id)
                member = bot.get_chat_member(chat_id, me.id)
                status = getattr(member, "status", "")
                if status in ("left", "kicked"):
                    _mark_channel_unavailable(channel, f"bot membership status is {status}")
                    continue
                channels_col.update_one({"_id": channel["_id"]}, {"$set": {
                    "availability_status": "available",
                    "availability_checked_at": datetime.now(),
                }, "$unset": {"availability_detail": "", "unavailable_admin_alerted": ""}})
            except telebot.apihelper.ApiTelegramException as e:
                if _is_definitive_chat_access_error(e):
                    _mark_channel_unavailable(channel, e)
                else:
                    print(f"[channel_health] temporary Telegram check failure for {channel.get('channel_id')}: {e}", flush=True)
            except Exception as e:
                print(f"[channel_health] check failed for {channel.get('channel_id')}: {e}", flush=True)
    except Exception as e:
        print(f"[channel_health] scan failed: {e}", flush=True)


def _send_backup_available_notices(channel_id):
    """Issue one-use backup links to active subscribers not yet notified."""
    channel = channels_col.find_one({"channel_id": int(channel_id)})
    if not channel:
        return 0, 0
    old_id = channel.get("backup_replaced_from")
    if old_id is not None:
        active_filter = {"$or": [{"lifetime": True}, {"expiry": {"$gt": datetime.now().timestamp()}}]}
        try:
            users_col.update_many(
                {"channel_id": {"$in": _channel_id_values(old_id)}, **active_filter},
                {"$set": {"channel_id": int(channel_id)}, "$unset": {"unavailable_notice_for": ""}},
            )
        except Exception as e:
            print(f"[channel_health] couldn't finish migrating backup subscriptions for {old_id}: {e}", flush=True)
            return 0, 1
        old_values = _channel_id_values(old_id)
        for collection, label in ((free_trials_col, "free trials"), (free_trial_claims_col, "trial claims")):
            try:
                collection.update_many({"channel_id": {"$in": old_values}}, {"$set": {"channel_id": int(channel_id)}})
            except Exception as e:
                print(f"[channel_health] couldn't migrate {label} from {old_id}: {e}", flush=True)
    now = datetime.now().timestamp()
    pending = _unique_active_subscriptions(channel_id)
    if pending is None:
        return 0, 1
    already_notified = _subscription_notice_recipients(channel_id, "backup_notice_sent_for", int(channel_id))
    if already_notified is None:
        return 0, 1
    sent = failed = 0
    for user_id, sub in pending.items():
        if user_id in already_notified:
            continue
        try:
            claimed, user_query = _claim_subscription_notice(
                channel_id, user_id, "backup_notice_claim", "backup_notice_sent_for", int(channel_id),
            )
        except Exception as e:
            failed += 1
            print(f"[channel_health] couldn't claim backup notice for user {user_id}: {e}", flush=True)
            continue
        if not claimed:
            continue
        invite = None
        try:
            _delete_stored_subscription_notice(
                user_query, "unavailable_notice_message_id", "unavailable_notice_chat_id",
            )
            expiry = None if sub.get("lifetime") else sub.get("expiry")
            if isinstance(expiry, datetime):
                expiry = expiry.timestamp()
            invite = _create_bound_access_invite(
                int(channel_id), user_id, int(float(expiry)) if expiry is not None else None
            )
            users_col.update_many(
                {**user_query, "backup_notice_claim.token": int(channel_id)},
                {"$set": {
                    "backup_invite_link": invite.invite_link,
                    "backup_invite_expires_at": expiry,
                }},
            )
            markup = InlineKeyboardMarkup()
            markup.add(InlineKeyboardButton("Join Backup Group", url=invite.invite_link))
            sent_message = bot.send_message(
                user_id,
                _build_backup_available_notice(_minimal_message_text(channel.get('name') or 'your group/channel')),
                reply_markup=markup,
                vanish_delay=None,
            )
            users_col.update_many(
                {**user_query, "backup_notice_claim.token": int(channel_id)},
                {"$set": {
                    "backup_notice_sent_for": int(channel_id),
                    "backup_notice_message_id": sent_message.message_id,
                    "backup_notice_chat_id": user_id,
                }, "$unset": {"backup_notice_claim": ""}},
            )
            sent += 1
        except Exception as e:
            try:
                users_col.update_many(
                    {**user_query, "backup_notice_claim.token": int(channel_id)},
                    {"$unset": {
                        "backup_notice_claim": "",
                        "backup_invite_link": "",
                        "backup_invite_expires_at": "",
                    }},
                )
            except Exception:
                pass
            if invite:
                try:
                    bot.revoke_chat_invite_link(int(channel_id), invite.invite_link)
                except Exception:
                    pass
            failed += 1
            print(f"[channel_health] couldn't send backup access to {user_id}: {e}", flush=True)
    return sent, failed


def _active_subscription_for_user(channel_id, user_id):
    channel_values = _channel_id_values(channel_id)
    user_values = [int(user_id), str(user_id)]
    active = []
    for sub in users_col.find({
        "channel_id": {"$in": channel_values},
        "user_id": {"$in": user_values},
    }):
        expiry = sub.get("expiry")
        if isinstance(expiry, datetime):
            expiry = expiry.timestamp()
        try:
            is_active_now = sub.get("lifetime") is True or (expiry is not None and float(expiry) > datetime.now().timestamp())
        except (TypeError, ValueError, OverflowError):
            is_active_now = False
        if is_active_now:
            active.append(sub)
    if not active:
        return None
    return max(
        active,
        key=lambda sub: float("inf") if sub.get("lifetime") else float(
            sub.get("expiry").timestamp() if isinstance(sub.get("expiry"), datetime) else sub.get("expiry") or 0
        ),
    )


def _get_or_create_backup_invite(channel_id, user_id, sub):
    existing_link = sub.get("backup_invite_link")
    expires_at = sub.get("backup_invite_expires_at")
    if isinstance(expires_at, datetime):
        expires_at = expires_at.timestamp()
    if existing_link and access_invites_col.find_one({
        "_id": existing_link, "user_id": int(user_id), "status": "open",
        "expires_at": {"$gt": time.time()},
    }):
        return existing_link

    expiry = None if sub.get("lifetime") else sub.get("expiry")
    if isinstance(expiry, datetime):
        expiry = expiry.timestamp()
    invite = _create_bound_access_invite(
        int(channel_id), user_id, int(float(expiry)) if expiry is not None else None
    )
    users_col.update_one(
        {"_id": sub["_id"]},
        {"$set": {
            "backup_invite_link": invite.invite_link,
            "backup_invite_expires_at": expiry,
        }},
    )
    return invite.invite_link


def _send_backup_deep_link_result(chat_id, user_id, channel):
    channel_id = int(channel["channel_id"])
    sub = _active_subscription_for_user(channel_id, user_id)
    if not sub:
        send_plan_selection(chat_id, channel, user_id)
        return

    try:
        member = bot.get_chat_member(channel_id, int(user_id))
        if _chat_member_is_present(member):
            bot.send_message(
                chat_id,
                f"You already have an active subscription to <b>{escape(channel.get('name') or 'this group')}</b> and have joined the backup.",
                parse_mode="HTML", vanish_delay=None,
            )
            return
    except Exception:
        pass

    try:
        invite_link = _get_or_create_backup_invite(channel_id, user_id, sub)
    except Exception as e:
        print(f"[channel_health] couldn't create backup link for user {user_id}: {e}", flush=True)
        bot.send_message(
            chat_id,
            f"You already have an active subscription to <b>{escape(channel.get('name') or 'this group')}</b>. I couldn't create the backup link just now. Please try again shortly or contact the admin.",
            parse_mode="HTML", vanish_delay=None,
        )
        return

    markup = InlineKeyboardMarkup().add(
        InlineKeyboardButton("🔗 Join Backup Group", url=invite_link)
    )
    bot.send_message(
        chat_id,
        f"You already have an active subscription to <b>{escape(channel.get('name') or 'this group')}</b>.\n\nPlease join with your personal backup link below.",
        parse_mode="HTML", reply_markup=markup, vanish_delay=None,
    )


def _build_public_backup_announcement(channel):
    name = _minimal_message_text(channel.get("name") or "this group/channel")
    return f"✅ Backup added\n\nA backup for {name} is ready. Check it out below."


def _queue_public_backup_announcement(channel_id):
    Thread(
        target=_public_backup_announcement_worker,
        args=(int(channel_id),),
        daemon=True,
    ).start()


def _public_backup_announcement_worker(channel_id):
    channel = channels_col.find_one({"channel_id": int(channel_id)})
    if not channel:
        return
    announcement_token = channel.get("backup_public_announcement_token")
    if not announcement_token:
        announcement_token = f"{int(channel_id)}:{channel.get('backup_replaced_at') or 'legacy'}"
    now = datetime.now()
    current_status = channel.get("backup_public_announcement_status")
    if current_status == "sent":
        return
    if current_status == "sending":
        started_at = channel.get("backup_public_announcement_started_at")
        if started_at and started_at > now - timedelta(minutes=15):
            return

    claim_token = secrets.token_hex(8)
    claim = channels_col.update_one(
        {"_id": channel["_id"],
         "$or": [
             {"backup_public_announcement_status": {"$ne": "sending"}},
             {"backup_public_announcement_started_at": {"$lt": now - timedelta(minutes=15)}},
         ]},
        {"$set": {
            "backup_public_announcement_status": "sending",
            "backup_public_announcement_claim": claim_token,
            "backup_public_announcement_started_at": now,
        }},
    )
    if not claim.modified_count:
        return

    try:
        bot_identity = bot.get_me()
        bot_username = getattr(bot_identity, "username", None)
        if not bot_username:
            raise RuntimeError("The bot username is unavailable for the backup announcement button.")
        start_url = f"https://t.me/{bot_username}?start=backup_{int(channel_id)}"
        markup = InlineKeyboardMarkup().add(
            InlineKeyboardButton("Check Backup", url=start_url, style="success")
        )
        text = _build_public_backup_announcement(channel)
        sent = failed = group_sent = group_failed = 0

        try:
            user_ids = seen_users_col.distinct("user_id")
        except Exception as e:
            print(f"[backup_announcement] couldn't load users for {channel_id}: {e}", flush=True)
            user_ids = []
            failed += 1
        for raw_user_id in user_ids:
            try:
                user_id = int(raw_user_id)
            except (TypeError, ValueError):
                continue
            if user_id <= 0:
                continue
            user_record = seen_users_col.find_one({"user_id": user_id}) or {}
            if user_record.get("backup_public_notice_for") == announcement_token:
                continue
            try:
                bot.send_message(user_id, text, reply_markup=markup, vanish_delay=None)
                seen_users_col.update_one(
                    {"user_id": user_id},
                    {"$set": {"backup_public_notice_for": announcement_token}},
                )
                sent += 1
            except telebot.apihelper.ApiTelegramException as e:
                if e.error_code == 429:
                    _sleep_retry_after(e)
                    try:
                        bot.send_message(user_id, text, reply_markup=markup, vanish_delay=None)
                        seen_users_col.update_one(
                            {"user_id": user_id},
                            {"$set": {"backup_public_notice_for": announcement_token}},
                        )
                        sent += 1
                    except Exception as retry_error:
                        failed += 1
                        print(f"[backup_announcement] user {user_id} failed after retry: {retry_error}", flush=True)
                else:
                    failed += 1
                    print(f"[backup_announcement] user {user_id} failed: {e}", flush=True)
            except Exception as e:
                failed += 1
                print(f"[backup_announcement] user {user_id} failed: {e}", flush=True)
            time.sleep(0.05)

        group_targets = _tracked_group_announcement_targets(bot_identity.id)
        group_markup = InlineKeyboardMarkup().add(
            InlineKeyboardButton("Check Backup", url=start_url, style="success")
        )
        for group_id in sorted(group_targets):
            group_record = tracked_chats_col.find_one({"chat_id": int(group_id)}) or {}
            if group_record.get("backup_public_notice_for") == announcement_token:
                continue
            try:
                bot.send_message(group_id, text, reply_markup=group_markup, vanish_delay=None)
                tracked_chats_col.update_one(
                    {"chat_id": int(group_id)},
                    {"$set": {"backup_public_notice_for": announcement_token}},
                )
                group_sent += 1
            except telebot.apihelper.ApiTelegramException as e:
                if e.error_code == 429:
                    _sleep_retry_after(e)
                    try:
                        bot.send_message(group_id, text, reply_markup=group_markup, vanish_delay=None)
                        tracked_chats_col.update_one(
                            {"chat_id": int(group_id)},
                            {"$set": {"backup_public_notice_for": announcement_token}},
                        )
                        group_sent += 1
                    except Exception as retry_error:
                        group_failed += 1
                        print(f"[backup_announcement] group {group_id} failed after retry: {retry_error}", flush=True)
                else:
                    group_failed += 1
                    print(f"[backup_announcement] group {group_id} failed: {e}", flush=True)
            except Exception as e:
                group_failed += 1
                print(f"[backup_announcement] group {group_id} failed: {e}", flush=True)
            time.sleep(0.05)

        failed += group_failed
        final_status = "sent" if not failed else "sent_with_failures"
        channels_col.update_one(
            {"_id": channel["_id"], "backup_public_announcement_claim": claim_token},
            {"$set": {
                "backup_public_announcement_status": final_status,
                "backup_public_announcement_for": announcement_token,
                "backup_public_announcement_sent_count": sent + group_sent,
                "backup_public_announcement_failed_count": failed,
                "backup_public_announcement_group_sent_count": group_sent,
                "backup_public_announcement_sent_at": datetime.now(),
            }, "$unset": {"backup_public_announcement_claim": ""}},
        )
    except Exception as e:
        channels_col.update_one(
            {"_id": channel["_id"], "backup_public_announcement_claim": claim_token},
            {"$set": {"backup_public_announcement_status": "failed"},
             "$unset": {"backup_public_announcement_claim": ""}},
        )
        print(f"[backup_announcement] worker failed for {channel_id}: {e}", flush=True)


def _expire_used_access_invite(update, user):
    """Revoke the exact bot-created access link reported on a managed chat join."""
    invite = getattr(update, "invite_link", None)
    if not invite or getattr(invite, "creates_join_request", False) or getattr(invite, "is_primary", False):
        return
    creator = getattr(invite, "creator", None)
    bot_user = getattr(bot, "user", None)
    if creator and not bot_user:
        try:
            bot_user = bot.get_me()
        except Exception as exc:
            print(f"[access_invite] couldn't identify bot: {exc}", flush=True)
            return
    if not creator or not bot_user or creator.id != bot_user.id:
        return
    chat_id = int(update.chat.id)
    if not channels_col.find_one({"channel_id": {"$in": [chat_id, str(chat_id)]}}):
        return
    link = getattr(invite, "invite_link", None)
    if not link:
        return
    try:
        bot.revoke_chat_invite_link(chat_id, link)
        print(f"[access_invite] revoked used link chat={chat_id}", flush=True)
    except Exception as exc:
        print(f"[access_invite] revoke failed chat={chat_id}: {exc}", flush=True)


def _expire_used_backup_invite(update, user):
    invite = getattr(update, "invite_link", None)
    invite = getattr(invite, "invite_link", invite)
    if not invite:
        return
    try:
        sub = users_col.find_one({
            "user_id": {"$in": [int(user.id), str(user.id)]},
            "channel_id": {"$in": _channel_id_values(update.chat.id)},
            "backup_invite_link": invite,
        })
        if not sub:
            return
        try:
            bot.revoke_chat_invite_link(int(update.chat.id), invite)
        except Exception as e:
            print(f"[backup_announcement] used link revoke failed chat={update.chat.id}: {e}", flush=True)
        users_col.update_one(
            {"_id": sub["_id"]},
            {"$set": {"backup_joined_at": datetime.now()},
             "$unset": {"backup_invite_link": "", "backup_invite_expires_at": ""}},
        )
    except Exception as e:
        print(f"[backup_announcement] couldn't expire used backup link: {e}", flush=True)


def _replace_previous_outage_notices(channel, replacement_id=None):
    """Delete tracked apology messages and send the corrected copy to prior recipients."""
    current_id = int(channel["channel_id"])
    ids = [current_id, channel.get("backup_replaced_from")]
    ids.extend(channel.get("replaced_channel_ids") or [])
    channel_values = []
    for value in ids:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            continue
        for stored in (parsed, str(parsed)):
            if stored not in channel_values:
                channel_values.append(stored)
    try:
        previous_recipients = users_col.find({
            "channel_id": {"$in": channel_values},
            "unavailable_notice_for": {"$exists": True, "$ne": None},
        })
        user_ids = set()
        for sub in previous_recipients:
            try:
                user_ids.add(int(sub["user_id"]))
            except (KeyError, TypeError, ValueError):
                continue
    except Exception as e:
        print(f"[channel_health] couldn't find previous apology recipients for {current_id}: {e}", flush=True)
        return 0, 0, 1

    replacement_id = replacement_id or secrets.token_hex(8)
    name = _minimal_message_text(channel.get("name") or "This group/channel")
    contact_url = contact_admin_url() or (f"tg://user?id={channel.get('admin_id') or ADMIN_ID}" if (channel.get('admin_id') or ADMIN_ID) else None)
    sent = deleted = failed = 0
    for user_id in user_ids:
        try:
            claimed, user_query = _claim_subscription_notice(
                current_id, user_id, "unavailable_notice_claim", "unavailable_notice_for",
                replacement_id, active_only=False, channel_ids=channel_values,
            )
        except Exception as e:
            failed += 1
            print(f"[channel_health] couldn't claim corrected apology for {user_id}: {e}", flush=True)
            continue
        if not claimed:
            continue
        try:
            tracked_messages = list(users_col.find({
                **user_query,
                "unavailable_notice_message_id": {"$exists": True},
            }))
            for old_notice in tracked_messages:
                try:
                    bot.delete_message(
                        int(old_notice.get("unavailable_notice_chat_id") or user_id),
                        int(old_notice["unavailable_notice_message_id"]),
                    )
                    deleted += 1
                except Exception:
                    pass
            _delete_stored_subscription_notice(
                user_query, "unavailable_notice_message_id", "unavailable_notice_chat_id",
            )
            markup = InlineKeyboardMarkup()
            if contact_url:
                markup.add(InlineKeyboardButton("Contact Admin", url=contact_url))
            sent_message = bot.send_message(
                user_id,
                _build_channel_unavailable_notice(name),
                reply_markup=markup,
                vanish_delay=None,
            )
            users_col.update_many(
                {**user_query, "unavailable_notice_claim.token": replacement_id},
                {"$set": {
                    "unavailable_notice_for": replacement_id,
                    "unavailable_notice_message_id": sent_message.message_id,
                    "unavailable_notice_chat_id": user_id,
                }, "$unset": {"unavailable_notice_claim": ""}},
            )
            sent += 1
        except Exception as e:
            try:
                users_col.update_many(
                    {**user_query, "unavailable_notice_claim.token": replacement_id},
                    {"$unset": {"unavailable_notice_claim": ""}},
                )
            except Exception:
                pass
            failed += 1
            print(f"[channel_health] couldn't replace apology for {user_id}: {e}", flush=True)
    return sent, deleted, failed

def _kick_from_group(chat_id, user_id):
    """Remove user from this group/channel. The user is unbanned right after the
    kick (see remove_user_from_chat) so they are not kept on a block list and
    can rejoin the group/channel again in the future."""
    removed, detail = remove_user_from_chat(chat_id, user_id)
    if removed:
        users_col.delete_one({"user_id": user_id, "channel_id": chat_id})
        chat_members_col.delete_one({"chat_id": chat_id, "user_id": user_id})
    return removed, detail


def _send_revocation_message(user_id):
    """Notify a user that their subscription has been revoked, with an optional contact-admin button."""
    try:
        contact_url = contact_admin_url()
        markup = InlineKeyboardMarkup()
        msg_text = _build_revocation_message()
        if contact_url:
            markup.add(InlineKeyboardButton("Contact Admin", url=contact_url))
        bot.send_message(user_id, msg_text, reply_markup=markup)
    except Exception:
        pass


def _build_revocation_message():
    return (
        "Your subscription plan has been revoked by the admin.\n"
        "You will no longer be able to access the channel.\n\n"
        "If you want to subscribe again or contact admin, tap below:"
    )

def setup_commands():
    """Registers the '/' command menu in Telegram — a different list for the admin vs everyone else."""
    user_commands = [
        BotCommand("start", "Browse channels & get started"),
        BotCommand("buy", "Browse channels to subscribe"),
        BotCommand("search", "Search channels by keyword"),
        BotCommand("myplans", "Check your active subscriptions"),
        BotCommand("cancel", "Cancel a pending payment"),
        BotCommand("help", "Help & contact admin"),
    ]
    admin_commands =  user_commands + [
        BotCommand("add", "Add a group/channel by ID or forwarded message"),
        BotCommand("channels", "Manage channels (edit/delete)"),
        BotCommand("bundles", "Manage offers (custom fixed-price offers)"),
        BotCommand("setmenuimage", "Set/remove the main menu image"),
        BotCommand("forcejoin", "Require users to join a channel (Force Join settings)"),
        BotCommand("remove", "Remove a member or revoke a subscriber"),
        BotCommand("stats", "View bot stats & revenue"),
        BotCommand("broadcast", "Message everyone who has used the bot"),
        BotCommand("listbroadcasts", "List scheduled broadcasts"),
        BotCommand("dbstats", "Check database storage usage"),
        BotCommand("cleanup", "Free up database space"),
        BotCommand("import", "Import member list for a group/channel"),
        BotCommand("sync", "Tracked chats & re-sync members"),
        BotCommand("pending", "Review pending payment checkouts"),
        BotCommand("approved_payments", "View approved payments & receipts"),
        BotCommand("users", "List all active subscribers & plans"),
    ]
    group_admin_commands = [
        BotCommand("em", "Toggle emoji reactions on/off for this group"),
        BotCommand("remove", "Remove user(s) from this group/channel"),
        BotCommand("sync", "Sync member data of this group/channel"),
        BotCommand("import", "Import member list for this group/channel"),
        BotCommand("about", "Show user subscription info"),
    ]
    bot.set_my_commands(user_commands, scope=BotCommandScopeDefault())
    for admin_user_id in sorted(ADMIN_USER_IDS):
        try:
            bot.set_my_commands(admin_commands, scope=BotCommandScopeChat(admin_user_id))
        except Exception as e:
            print(f"[admin-config] couldn't register admin commands for {admin_user_id}: {e}")
    try:
        scope_cls = (
            getattr(telebot.types, 'BotCommandScopeAllChatAdministrators', None) or
            getattr(telebot.types, 'BotCommandScopeAllGroupChatAdministrators', None)
        )
        if scope_cls:
            bot.set_my_commands(group_admin_commands, scope=scope_cls())
        try:
            for doc in group_chat_settings_col.find({}):
                sync_group_admin_commands(doc["_id"])
        except Exception as e:
            print(f"[menu] startup sync error for group sc menus: {e}")
    except Exception:
        pass

# --- START / ENTRY POINT ---

def _message_test_user_details(user_id):
    try:
        return seen_users_col.find_one({"user_id": int(user_id)}) or {}
    except Exception:
        return {}


def _build_trial_activated_message(channel_name, duration, expiry_text, invite_note):
    return (
        f"🎁 <b>Free trial activated!</b>\n\n"
        f"😍 Channel: {escape_markdown(channel_name)}\n"
        f"⏱ Duration: {format_label(duration)}\n"
        f"⌛ Expires: {expiry_text}\n\n"
        f"Tap below to join. {invite_note}"
    )


def _build_payment_approved_message(title, result_lines, footer):
    return f"{title}\n\n" + "\n\n".join(result_lines) + f"\n\n{footer}"


def _build_payment_rejected_message(is_offer=False):
    if is_offer:
        return "❌ Your offer payment could not be verified. Please contact the admin."
    return "❌ Your payment could not be verified. Please contact the admin for help."


def _build_receipt_pending_message(is_offer=False):
    if is_offer:
        return "✅ Offer receipt sent for admin approval. Please wait."
    return "✅ Receipt sent for verification!\n\nSit tight — admin will approve it in 5-10 mins ⏳"


def _show_message_test_menu(chat_id, message_id=None):
    target_id = _get_message_test_target_user_id()
    markup = InlineKeyboardMarkup()
    if target_id:
        target = _message_test_user_details(target_id)
        username = target.get("username")
        who = f"@{escape(str(username))}" if username else str(target_id)
        status = f"✅ Configured tester: {who} (<code>{target_id}</code>)"
        markup.add(InlineKeyboardButton("📨 Send Demo Messages", callback_data="admin_mtest_demo"))
        markup.add(InlineKeyboardButton("🔄 Change Tester", callback_data="admin_mtest_set"))
        markup.add(InlineKeyboardButton("🗑 Remove Tester", callback_data="admin_mtest_disable"))
    else:
        status = "⚪ No tester set"
        markup.add(InlineKeyboardButton("🧪 Set Tester User", callback_data="admin_mtest_set"))
    markup.add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"))
    text = (
        "🧪 <b>Message Tester</b>\n\n"
        f"{status}\n\n"
        "Tap <b>Send Demo Messages</b> to run a one-time preview of user screens and lifecycle notices, built with "
        "the same message builders used in normal flows. It includes reminders, expiry, payment, outage/backup, and new-group messages. "
        "The screen examples use one configured premium group and one free group, with current offers and plans. "
        "Demo buttons are disabled, so they cannot start a purchase or claim a trial. Reply to any demo message with "
        "feedback and I will forward it to the admin. No messages sent to other users are copied. "
        "The tester must have started this bot first."
    )
    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="HTML", delay=None)
    else:
        bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML", vanish_delay=None)


def _prompt_message_test_user(chat_id, message_id=None):
    if message_id:
        cancel_delete(chat_id, message_id)
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
    prompt = send_prompt(
        chat_id,
        "Send the testing user's numeric Telegram ID or `@username`. They must open this bot and press Start first.\n\n"
        "They will receive demo messages only when you run a demo. Send /cancel to stop.",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(prompt, _save_message_test_user)


def _save_message_test_user(message):
    raw = (getattr(message, "text", None) or "").strip()
    if raw.lower() in ("/cancel", "cancel", "/stop", "stop"):
        send_admin_reply("✅ Message tester setup cancelled.")
        _show_message_test_menu(message.chat.id)
        return
    if raw.startswith("@"):
        username = raw[1:].strip()
        tester = seen_users_col.find_one({
            "username": re.compile(r"^" + re.escape(username) + r"$", re.IGNORECASE),
        }) if username else None
        tester_id = tester.get("user_id") if tester else None
    else:
        try:
            tester_id = int(raw)
        except (TypeError, ValueError):
            tester_id = None
        tester = seen_users_col.find_one({"user_id": tester_id}) if tester_id and tester_id > 0 else None

    try:
        tester_id = int(tester_id)
    except (TypeError, ValueError):
        tester_id = None
    if tester_id is None or tester_id <= 0 or not tester:
        prompt = send_prompt(
            message.chat.id,
            "❌ I couldn't find that user among people who started the bot. Ask them to open the bot and press Start, then send their ID or @username again. Send /cancel to stop.",
        )
        bot.register_next_step_handler(prompt, _save_message_test_user)
        return

    try:
        settings_col.update_one(
            {"_id": _MESSAGE_TEST_SETTING_ID},
            {"$set": {
                "user_id": tester_id,
                "updated_by": current_admin_id(),
                "updated_at": datetime.now(),
            }, "$unset": {"enabled": ""}},
            upsert=True,
        )
        _set_message_test_target_user_id(tester_id)
    except Exception as e:
        print(f"[message-test] could not save tester: {e}", flush=True)
        send_admin_reply("❌ Couldn't save the testing user. Please try again.")
        _show_message_test_menu(message.chat.id)
        return

    try:
        bot.send_message(
            tester_id,
            "🧪 You are configured to receive bot demos. When the admin sends a demo run, reply to any demo message "
            "with feedback and I will forward it to the admin. No other users' messages are copied here.",
            vanish_delay=None,
        )
    except Exception as e:
        print(f"[message-test] tester confirmation failed user={tester_id}: {e}", flush=True)
        try:
            settings_col.delete_one({"_id": _MESSAGE_TEST_SETTING_ID})
        except Exception:
            pass
        _set_message_test_target_user_id(None)
        send_admin_reply("❌ I couldn't message that user. Ask them to open the bot and press Start, then configure them again.")
        _show_message_test_menu(message.chat.id)
        return
    _show_message_test_menu(message.chat.id)


def _disable_message_test_user(chat_id, message_id=None):
    try:
        settings_col.delete_one({"_id": _MESSAGE_TEST_SETTING_ID})
    except Exception as e:
        print(f"[message-test] could not disable tester: {e}", flush=True)
        send_admin_reply("❌ Couldn't disable message testing.")
        return
    _set_message_test_target_user_id(None)
    send_admin_reply("✅ Message tester removed.")
    _show_message_test_menu(chat_id, message_id)


def _demo_safe_markup(markup):
    """Copy production button labels/styles while making callback buttons inert in demos."""
    if not markup:
        return None
    safe = InlineKeyboardMarkup()
    try:
        for row in markup.keyboard:
            buttons = []
            for button in row:
                style = getattr(button, "style", None)
                rich_style = getattr(button, "_rich_style_override", None)
                if getattr(button, "url", None) or getattr(button, "callback_data", None):
                    clone = InlineKeyboardButton(button.text, callback_data="message_test_demo_noop", style=style)
                else:
                    continue
                if rich_style:
                    clone._rich_style_override = rich_style
                buttons.append(clone)
            if buttons:
                safe.row(*buttons)
    except Exception as e:
        print(f"[message-test] couldn't prepare safe demo buttons: {e}", flush=True)
        return None
    return safe


def _build_message_test_demo_samples(target_id):
    """Build UI and lifecycle examples from the same builders used in live flows."""
    samples = []
    tester = _message_test_user_details(target_id)
    main_text, main_markup = build_main_menu(
        username=tester.get("username"), user_id=target_id,
        first_name=tester.get("first_name"),
    )
    samples.append(("Welcome and home menu", main_text, main_markup))
    force_join_text, force_join_markup = _build_force_join_block(
        get_force_join_settings(), target_id,
        tester.get("first_name") or tester.get("username") or "Tester",
    )
    samples.append(("Force-join gate", force_join_text, force_join_markup))

    paid_channels = get_sorted_channels(ADMIN_ID, include_free=False)
    free_channels = get_free_channels(ADMIN_ID)
    demo_channel = next(iter(paid_channels), None) or next(iter(free_channels), None)
    demo_name = _minimal_message_text(demo_channel.get("name")) if demo_channel else "Example Group"
    demo_channel_id = int(demo_channel.get("channel_id", 123456789)) if demo_channel else 123456789

    # Product and lifecycle messages are rendered from the same text builders
    # used by scheduled jobs and event handlers. All example action buttons are
    # replaced by inert demo buttons before sending.
    demo_button = lambda label, style=None: InlineKeyboardMarkup().add(
        InlineKeyboardButton(label, callback_data="message_test_demo_noop", style=style)
    )
    cart_items = [
        {"name": demo_name, "channel_id": demo_channel_id, "t": "30 days", "price": 499},
        {"name": "Second example group", "channel_id": demo_channel_id + 1, "t": "30 days", "price": 299},
    ]
    samples.append((
        "Abandoned cart reminder",
        _build_abandoned_cart_nudge(cart_items, 798),
        demo_button("🛒 View Cart", "success"),
    ))
    for label, seconds, weekly, trial in (
        ("Plan expires in a week", 7 * 24 * 3600, True, False),
        ("Plan expires in 24 hours", 24 * 3600, False, False),
        ("Plan expires in one hour", 3600, False, False),
        ("Free trial expires soon", 3600, False, True),
    ):
        samples.append((
            label,
            _build_expiry_reminder_message(demo_name, seconds, is_trial=trial, is_weekly=weekly),
            demo_button("🔄 Renew Now", "success"),
            "Markdown",
        ))
    samples.append(("Plan expired", _build_expired_subscription_message(), demo_button("🔄 Re-join / Renew", "success")))
    samples.append(("Subscription revoked", _build_revocation_message(), demo_button("📞 Contact Admin")))
    samples.append((
        "Come-back reminder",
        _build_winback_message(demo_name),
        demo_button("🔄 Come Back", "success"),
        "Markdown",
    ))
    samples.append((
        "Unavailable group apology",
        _build_channel_unavailable_notice(demo_name),
        demo_button("Contact Admin"),
    ))
    samples.append((
        "Backup group ready",
        _build_backup_available_notice(demo_name),
        demo_button("Join Backup Group", "success"),
    ))
    samples.append((
        "Group restored from waitlist",
        _build_waitlist_available_notice(demo_name),
        demo_button("😍 View Channel", "success"),
        "Markdown",
    ))
    paid_example = {"name": demo_name, "is_free": False}
    free_example = {"name": demo_name, "is_free": True}
    samples.append((
        "New paid group announcement",
        _build_new_channel_announcement(paid_example, []),
        demo_button("Join", "success"),
    ))
    samples.append((
        "New group announcement with a free trial",
        _build_new_channel_announcement(paid_example, [{"duration_minutes": 3 * 24 * 60}]),
        demo_button("Join", "success"),
    ))
    samples.append((
        "New free group announcement",
        _build_new_channel_announcement(free_example, []),
        demo_button("Join Now", "success"),
    ))
    samples.append((
        "Free trial activated",
        _build_trial_activated_message(
            demo_name, 30 * 24 * 60,
            (datetime.now() + timedelta(days=30)).strftime('%Y-%m-%d %H:%M'),
            "Your invite is single-use and expires with the trial.",
        ),
        demo_button("🔗 Join Now", "success"),
    ))
    samples.append((
        "Free group join link ready",
        _build_free_group_access_message(demo_name),
        demo_button("🔗 Join Group", "success"),
    ))
    samples.append((
        "Payment receipt pending",
        _build_receipt_pending_message(),
        demo_button("Contact Admin"),
    ))
    samples.append((
        "Offer receipt pending",
        _build_receipt_pending_message(is_offer=True),
        demo_button("Contact Admin"),
    ))
    approved_lines = [f"• {demo_name} — 30 days"]
    samples.append((
        "Payment approved",
        _build_payment_approved_message(
            "🥳 *Payment Approved!*", approved_lines,
            "⚠️ Access expires according to each plan (unless marked Lifetime).\n\nTap below to join:",
        ),
        demo_button("🔗 Join Now", "success"),
        "Markdown",
    ))
    samples.append((
        "Offer payment approved",
        _build_payment_approved_message("🥳 *Offer Payment Approved!*", approved_lines, "Tap below to join:"),
        demo_button("🔗 Join Now", "success"),
        "Markdown",
    ))
    samples.append(("Payment rejected", _build_payment_rejected_message(), demo_button("📞 Contact Admin")))
    samples.append(("Offer payment rejected", _build_payment_rejected_message(is_offer=True), demo_button("📞 Contact Admin")))

    offer_text, offer_markup = _build_user_bundle_list()
    samples.append(("Offers list", offer_text, offer_markup))
    try:
        for bundle in offer_bundles_col.find({"admin_id": ADMIN_ID, "enabled": True}).sort("created_at", 1).limit(1):
            included_channels = _bundle_channels(bundle)
            chunks = _bundle_detail_chunks(bundle, included_channels)
            bundle_markup = InlineKeyboardMarkup()
            bundle_markup.add(
                InlineKeyboardButton("✅ 𝙂𝙀𝙏 𝙊𝙁𝙁𝙀𝙍", callback_data=f"obcheckout_{bundle['bundle_id']}"),
                InlineKeyboardButton("⬅️ 𝘽𝘼𝘾𝙆", callback_data="main_obundles"),
            )
            bundle_markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
            bundle_markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
            for index, chunk in enumerate(chunks):
                samples.append((
                    f"Offer details · {bundle.get('title', 'Offer')} · page {index + 1}",
                    chunk,
                    bundle_markup if index == len(chunks) - 1 else None,
                ))
    except Exception as e:
        print(f"[message-test] couldn't build offer demos: {e}", flush=True)

    demo_user_id = -max(1, int(time.time()))
    user_carts[demo_user_id] = []
    try:
        channel_text, channel_markup = build_channel_list(demo_user_id, back_to_menu=True)
        if channel_text and channel_markup:
            samples.append(("Premium group list", channel_text, channel_markup))
        channels = get_sorted_channels(ADMIN_ID, include_free=False)
        if channels:
            channel = channels[0]
            plan_text, plan_markup = _build_plan_selection(channel, demo_user_id)
            samples.append((f"Plans and trials · {channel.get('name', 'Group')}", plan_text, plan_markup))

        free_text, free_markup = build_free_group_list(demo_user_id)
        if free_text and free_markup:
            samples.append(("Free group list", free_text, free_markup))
        for channel in get_free_channels(ADMIN_ID)[:1]:
            join_text, join_markup = build_free_group_join(channel, demo_user_id)
            samples.append((f"Free group details · {channel.get('name', 'Group')}", join_text, join_markup))

        first_paid = next((ch for ch in channels if get_ordered_plan_items(ch)), None)
        if first_paid:
            plan_key, plan_price = get_ordered_plan_items(first_paid)[0]
            user_carts[demo_user_id] = [{
                "channel_id": first_paid["channel_id"],
                "name": first_paid["name"],
                "t": plan_key,
                "price": int(plan_price),
            }]
            cart_text, cart_markup = build_cart_summary(demo_user_id)
            samples.append(("Cart and checkout", cart_text, cart_markup))
    finally:
        user_carts.pop(demo_user_id, None)
    return samples


def _send_message_test_demo(chat_id, message_id=None):
    target_id = _get_message_test_target_user_id()
    if not target_id:
        send_admin_reply("❌ Set a tester who has started the bot before sending a demo.")
        _show_message_test_menu(chat_id, message_id)
        return
    bot.send_message(chat_id, "📨 Sending a one-time demo run to the configured tester.", vanish_delay=None)

    def run_demo():
        try:
            samples = _build_message_test_demo_samples(target_id)
            bot.send_message(
                target_id,
                f"🧪 <b>Bot demo run</b>\n\n{len(samples)} sample screens and notification messages. "
                "Reply to any message with feedback. Demo action buttons are disabled.",
                parse_mode="HTML", vanish_delay=None,
            )
            time.sleep(1.05)
            for index, sample in enumerate(samples, start=1):
                label, text, markup = sample[:3]
                parse_mode = sample[3] if len(sample) > 3 else "HTML"
                safe_markup = _demo_safe_markup(markup)
                if parse_mode == "Markdown":
                    demo_text = f"*DEMO {index} · {label}*\n\n{text or ''}"
                else:
                    demo_text = f"<i>DEMO {index} · {escape(label)}</i>\n\n{text or ''}"
                send_rich_menu(target_id, demo_text, reply_markup=safe_markup, delay=None, parse_mode=parse_mode)
                time.sleep(1.05)
            bot.send_message(target_id, "✅ Demo run complete. Reply to any demo screen with your feedback.", vanish_delay=None)
            bot.send_message(chat_id, f"✅ Demo run sent to tester ({len(samples)} sample screens).", vanish_delay=None)
        except Exception as e:
            print(f"[message-test] demo run failed for tester {target_id}: {e}", flush=True)
            try:
                bot.send_message(chat_id, f"❌ Demo run failed. {escape(str(e)[:500])}", parse_mode="HTML", vanish_delay=None)
            except Exception:
                pass

    Thread(target=run_demo, daemon=True).start()


@bot.callback_query_handler(func=lambda call: call.data == "message_test_demo_noop")
def cb_message_test_demo_noop(call):
    bot.answer_callback_query(call.id, "Demo preview only. This button is disabled.")


def _record_payment_reply_route(admin_message, user_chat_id, user_id, checkout_id, payment_type,
                                user_receipt_message_id=None):
    """Persist the user destination for replies to an admin's receipt message."""
    message_id = getattr(admin_message, "message_id", None)
    chat = getattr(admin_message, "chat", None)
    admin_chat_id = getattr(chat, "id", None)
    if not message_id or not admin_chat_id or not user_chat_id:
        return
    try:
        payment_reply_routes_col.update_one(
            {"admin_chat_id": int(admin_chat_id), "admin_message_id": int(message_id)},
            {"$set": {
                "admin_chat_id": int(admin_chat_id),
                "admin_message_id": int(message_id),
                "user_chat_id": int(user_chat_id),
                "user_id": int(user_id),
                "checkout_id": str(checkout_id),
                "payment_type": str(payment_type),
                "user_receipt_message_id": int(user_receipt_message_id) if user_receipt_message_id else None,
                "created_at": datetime.now(),
            }},
            upsert=True,
        )
    except Exception as exc:
        print(f"[payment-reply] couldn't save receipt reply route: {exc}", flush=True)


@bot.message_handler(
    content_types=["text", "photo", "video", "document", "audio", "voice", "animation",
                   "sticker", "video_note", "contact", "location", "venue", "poll"],
    func=lambda message: (
        bool(getattr(message, "from_user", None))
        and is_admin_user_id(message.from_user.id)
        and getattr(message, "reply_to_message", None) is not None
    ),
)
def forward_admin_payment_receipt_reply(message):
    """Copy an admin's reply on a payment receipt to the customer."""
    replied = message.reply_to_message
    try:
        route = payment_reply_routes_col.find_one({
            "admin_chat_id": int(message.chat.id),
            "admin_message_id": int(replied.message_id),
        })
    except Exception as exc:
        print(f"[payment-reply] couldn't find receipt reply route: {exc}", flush=True)
        return ContinueHandling()
    if not route:
        return ContinueHandling()
    try:
        bot.copy_message(
            chat_id=int(route["user_chat_id"]),
            from_chat_id=message.chat.id,
            message_id=message.message_id,
            reply_to_message_id=route.get("user_receipt_message_id"),
            allow_sending_without_reply=True,
        )
    except Exception as exc:
        print(f"[payment-reply] couldn't forward admin reply to user {route.get('user_id')}: {exc}", flush=True)
        try:
            bot.send_message(message.chat.id, "Couldn't deliver that reply to the user. Please try again.")
        except Exception:
            pass


@bot.message_handler(
    func=lambda message: (
        message.from_user
        and int(message.from_user.id) == (_get_message_test_target_user_id() or 0)
        and getattr(message, "reply_to_message", None) is not None
        and getattr(getattr(message.reply_to_message, "from_user", None), "is_bot", False)
    ),
    content_types=["text"],
)
def forward_message_test_feedback(message):
    tester = message.from_user
    tester_name = " ".join(filter(None, [getattr(tester, "first_name", None), getattr(tester, "last_name", None)]))
    if getattr(tester, "username", None):
        tester_name += f" (@{tester.username})"
    quoted = getattr(message.reply_to_message, "text", None) or getattr(message.reply_to_message, "caption", None) or "[message without text]"
    feedback = (getattr(message, "text", None) or "").strip()
    if not feedback:
        return
    body = (
        "🧪 <b>Message tester feedback</b>\n\n"
        f"Tester: {escape(tester_name or str(tester.id))} (<code>{tester.id}</code>)\n\n"
        f"<b>Message checked</b>\n<blockquote>{escape(str(quoted)[:1500])}</blockquote>\n\n"
        f"<b>Feedback</b>\n{escape(feedback[:2500])}"
    )
    sent = False
    for admin_id in sorted(ADMIN_USER_IDS or {ADMIN_ID}):
        try:
            bot.send_message(admin_id, body, parse_mode="HTML", vanish_delay=None)
            sent = True
        except Exception as e:
            print(f"[message-test] couldn't forward tester feedback to admin {admin_id}: {e}", flush=True)
    if sent:
        bot.send_message(tester.id, "✅ Feedback sent to the admin.", vanish_delay=None)


def _admin_menu_markup():
    markup = InlineKeyboardMarkup()
    markup.row(
        InlineKeyboardButton("➕ Add Group/Channel", callback_data="admin_add"),
        InlineKeyboardButton("📚 Manage Channels", callback_data="admin_channels"),
    )
    markup.row(
        InlineKeyboardButton("🎁 Offers", callback_data="admin_bundles"),
        InlineKeyboardButton("👥 Subscribers", callback_data="admin_subscribers"),
    )
    markup.row(
        InlineKeyboardButton("⏳ Pending Payments", callback_data="admin_pending"),
        InlineKeyboardButton("💳 Approved Payments", callback_data="admin_approved"),
    )
    markup.row(
        InlineKeyboardButton("📊 Dashboard", callback_data="admin_dashboard"),
        InlineKeyboardButton("📣 Broadcast", callback_data="admin_broadcast"),
    )
    markup.row(
        InlineKeyboardButton("🔒 Force Join", callback_data="admin_forcejoin"),
        InlineKeyboardButton("🧹 Cleanup", callback_data="admin_cleanup"),
    )
    markup.row(
        InlineKeyboardButton("🗄 Database", callback_data="admin_dbstats"),
        InlineKeyboardButton("🖼 Menu Image", callback_data="admin_menuimage"),
    )
    markup.add(InlineKeyboardButton("🔗 Expire All Bot Links", callback_data="admin_expirelinks"))
    markup.add(InlineKeyboardButton("🧪 Message Tester", callback_data="admin_messagetest"))
    markup.add(InlineKeyboardButton("🎨 Button Styling", callback_data="admin_buttonstyle"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    return markup


def show_admin_menu(chat_id, message_id=None):
    admin_user_id = current_admin_id()
    text = "<b>Admin panel</b>\n\nSelect an option:"
    markup = _admin_menu_markup()
    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="HTML", delay=None)
        return
    # A fresh /start should replace the previous admin card immediately so the
    # admin never has multiple active panels/buttons open at once.
    previous = last_bot_msg.pop(admin_user_id, None)
    if previous:
        previous_chat_id, previous_message_id = previous
        cancel_delete(previous_chat_id, previous_message_id)
        try:
            bot.delete_message(previous_chat_id, previous_message_id)
        except Exception:
            pass
    reply = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML", vanish_delay=None)
    track_msg(admin_user_id, reply)


def _show_expire_links_confirmation(call):
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("Expire all recorded links", callback_data="admin_expirelinks_confirm"))
    markup.add(InlineKeyboardButton("Cancel", callback_data="admin_home"))
    edit_menu(
        call.message.chat.id, call.message.message_id,
        "⚠️ <b>Expire bot access links?</b>\n\n"
        "This revokes recorded access links across every managed channel. "
        "Users will need a newly issued link to join.",
        reply_markup=markup, parse_mode="HTML", delay=None,
    )


def _expire_all_bot_links_worker(admin_chat_id):
    links_by_chat = {}
    try:
        for record in access_invites_col.find({"status": {"$ne": "revoked"}}):
            link = record.get("_id")
            chat_id = record.get("chat_id")
            if link and chat_id:
                links_by_chat.setdefault(int(chat_id), set()).add(str(link))
        for sub in users_col.find({}):
            try:
                chat_id = int(sub["channel_id"])
            except (KeyError, TypeError, ValueError):
                continue
            for link in (sub.get("invite_link"), sub.get("backup_invite_link"), *(sub.get("invite_links") or [])):
                if isinstance(link, str) and link:
                    links_by_chat.setdefault(chat_id, set()).add(link)
    except Exception as exc:
        bot.send_message(admin_chat_id, f"❌ Could not load recorded links: {escape(str(exc))}",
                         parse_mode="HTML", vanish_delay=None)
        return
    succeeded = failed = 0
    failures = []
    for chat_id, links in links_by_chat.items():
        if chat_id not in _admin_channel_ids():
            continue
        for link in links:
            try:
                bot.revoke_chat_invite_link(chat_id, link)
                succeeded += 1
            except Exception as exc:
                failed += 1
                if len(failures) < 8:
                    channel = channels_col.find_one({"channel_id": chat_id}) or {}
                    failures.append(f"{escape(str(channel.get('name') or chat_id))}: {escape(str(exc))}")
        access_invites_col.update_many({"_id": {"$in": list(links)}},
                                       {"$set": {"status": "revoked", "revoked_at": datetime.now()}})
        users_col.update_many({"channel_id": {"$in": [chat_id, str(chat_id)]}}, {"$unset": {
            "invite_link": "", "invite_links": "", "backup_invite_link": "", "backup_invite_expires_at": "",
        }})
        free_trial_claims_col.update_many({"channel_id": {"$in": [chat_id, str(chat_id)]},
                                           "status": {"$in": ["pending", "granting", "invite_created", "active"]}},
                                          {"$set": {"status": "archived"}, "$unset": {"invite_link": ""}})
    report = f"✅ Expired {succeeded} recorded link(s). Failed: {failed}."
    if failures:
        report += "\n\n" + "\n".join(failures)
    bot.send_message(admin_chat_id, report, parse_mode="HTML", vanish_delay=None)


def _expire_all_bot_links(call):
    bot.answer_callback_query(call.id, "Starting link expiry...")
    edit_menu(call.message.chat.id, call.message.message_id,
              "⏳ Revoking recorded bot links across managed channels…",
              reply_markup=InlineKeyboardMarkup().add(InlineKeyboardButton("Close", callback_data="ui_close")),
              delay=None)
    Thread(target=_expire_all_bot_links_worker, args=(call.message.chat.id,), daemon=True).start()


@bot.callback_query_handler(func=lambda call: call.data.startswith('admin_'))
def admin_menu_action(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    chat_id = call.message.chat.id
    action = call.data

    if action == 'admin_add':
        _prompt_add_channel(current_admin_id())
    elif action == 'admin_channels':
        show_channel_list(chat_id, call.message.message_id)
    elif action == 'admin_bundles':
        _render_bundle_list(chat_id, call.message.message_id)
    elif action == 'admin_subscribers':
        show_users_list(chat_id, user_id=current_admin_id(), message_id=call.message.message_id)
    elif action == 'admin_removesubscriber':
        show_active_users(chat_id, user_id=current_admin_id(), message_id=call.message.message_id)
    elif action == 'admin_pending':
        pending_checkouts_handler(call.message, message_id=call.message.message_id)
    elif action == 'admin_approved':
        show_approved_payments_list(chat_id, message_id=call.message.message_id, message_obj=call.message)
    elif action == 'admin_stats':
        stats_handler(call.message, message_id=call.message.message_id)
    elif action == 'admin_dashboard':
        show_admin_dashboard(chat_id, call.message.message_id)
    elif action == 'admin_broadcast':
        _show_broadcast_menu(chat_id, call.message.message_id)
    elif action == 'admin_forcejoin':
        send_force_join_menu(chat_id, call.message.message_id)
    elif action == 'admin_cleanup':
        show_cleanup_menu(chat_id, message_id=call.message.message_id, user_id=current_admin_id())
    elif action == 'admin_dbstats':
        dbstats_handler(call.message, message_id=call.message.message_id)
    elif action == 'admin_menuimage':
        _show_menu_image_settings(chat_id, call.message.message_id)
    elif action == 'admin_buttonstyle':
        show_global_button_style_menu(chat_id, call.message.message_id)
    elif action == 'admin_messagetest':
        _show_message_test_menu(chat_id, call.message.message_id)
    elif action == 'admin_expirelinks':
        _show_expire_links_confirmation(call)
    elif action == 'admin_expirelinks_confirm':
        _expire_all_bot_links(call)
    elif action == 'admin_mtest_set':
        _prompt_message_test_user(chat_id, call.message.message_id)
    elif action == 'admin_mtest_demo':
        _send_message_test_demo(chat_id, call.message.message_id)
    elif action == 'admin_mtest_disable':
        _disable_message_test_user(chat_id, call.message.message_id)
    elif action == 'admin_home':
        try:
            bot.clear_step_handler_by_chat_id(chat_id)
        except Exception:
            pass
        show_admin_menu(chat_id, call.message.message_id)


GLOBAL_BUTTON_STYLE_OPTIONS = (
    ("auto", "Automatic"),
    ("success", "Green / Success"),
    ("primary", "Blue / Primary"),
    ("danger", "Red / Danger"),
    ("link", "Transparent / Link"),
)
BUTTON_STYLE_CATEGORIES = (
    ("premium_groups", "Premium Groups button"),
    ("offers", "Offer buttons"),
    ("free_groups", "Free Groups button"),
    ("channel", "Channel/group entries"),
    ("plan", "Plan options"),
    ("trial", "Free trial buttons"),
    ("cart", "View Cart buttons"),
    ("checkout", "Checkout and payment buttons"),
    ("paid", "I Have Paid buttons"),
    ("join", "Join buttons"),
    ("contact", "Contact buttons"),
    ("home", "Home buttons"),
    ("back", "Back buttons"),
    ("dismiss", "Close and Cancel buttons"),
    ("admin", "Other Admin Panel buttons"),
    ("other", "All other buttons"),
)

def _button_style_label(style, fallback="Follow global"):
    if style == "default":
        style = "link"
    return dict(GLOBAL_BUTTON_STYLE_OPTIONS).get(style, fallback)

def show_global_button_style_menu(chat_id, message_id):
    saved = settings_col.find_one({"_id": "global_button_style"}) or {}
    global_style = saved.get("style", "auto")
    overrides = _normalize_button_style_overrides(saved.get("overrides", {}))
    set_button_style_catalog(saved.get("catalog", {}))
    catalog_count = len(get_button_style_catalog())
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton(
        f"Default for all buttons: {_button_style_label(global_style, 'Automatic')}",
        callback_data="buttonglobalmenu",
    ))
    markup.add(InlineKeyboardButton(
        f"Individual buttons ({catalog_count})", callback_data="buttonitems_0",
    ))
    for category, label in BUTTON_STYLE_CATEGORIES:
        current = overrides.get(category)
        status = _button_style_label(current) if current else "Follow global"
        markup.add(InlineKeyboardButton(
            f"{label}: {status}", callback_data=f"buttoncatmenu_{category}",
        ))
    markup.add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"))
    edit_menu(
        chat_id,
        message_id,
        "<b>Button styling</b>\n\n"
        "Set a default style, then choose separate styles for button groups. "
        "This covers users and Admin Panel actions. Close and Cancel always share one style. "
        "Individual channel styles take priority for that channel.",
        reply_markup=markup,
        parse_mode="HTML",
        delay=None,
    )

BUTTON_STYLE_CATALOG_PAGE_SIZE = 12

def show_individual_button_styles(chat_id, message_id, page=0):
    saved = settings_col.find_one({"_id": "global_button_style"}) or {}
    set_button_style_catalog(saved.get("catalog", {}))
    catalog = get_button_style_catalog()
    page_count = max(1, (len(catalog) + BUTTON_STYLE_CATALOG_PAGE_SIZE - 1) // BUTTON_STYLE_CATALOG_PAGE_SIZE)
    page = max(0, min(int(page), page_count - 1))
    start = page * BUTTON_STYLE_CATALOG_PAGE_SIZE
    entries = catalog[start:start + BUTTON_STYLE_CATALOG_PAGE_SIZE]
    button_styles = saved.get("button_overrides", {}) or {}
    category_styles = _normalize_button_style_overrides(saved.get("overrides", {}))
    global_style = saved.get("style", "auto")

    markup = InlineKeyboardMarkup()
    label_counts = {}
    for entry in entries:
        label_counts[entry["label"]] = label_counts.get(entry["label"], 0) + 1
    for entry in entries:
        button_id = entry["key"]
        style = button_styles.get(button_id)
        if style is None:
            style = category_styles.get(entry.get("category"), global_style)
        status = _button_style_label(style, "Automatic")
        label = entry["label"][:30]
        if label_counts.get(entry["label"], 0) > 1 and entry.get("action"):
            label = f"{label[:21]} · {entry['action'][:16]}"
        markup.add(InlineKeyboardButton(
            f"{label} · {status}", callback_data=f"buttonitem_{button_id}_{page}",
        ))
    navigation = []
    if page > 0:
        navigation.append(InlineKeyboardButton("⬅️ Previous", callback_data=f"buttonitems_{page - 1}"))
    if page + 1 < page_count:
        navigation.append(InlineKeyboardButton("Next ➡️", callback_data=f"buttonitems_{page + 1}"))
    if navigation:
        markup.row(*navigation)
    markup.add(InlineKeyboardButton("⬅️ Back to Button Styling", callback_data="admin_buttonstyle"))
    if catalog:
        text = (
            f"<b>Individual button styles</b> · {page + 1}/{page_count}\n\n"
            "Choose a button to set its style. This choice overrides its group and global styles. "
            "The list is alphabetical and adds buttons as their menus are opened."
        )
    else:
        text = (
            "<b>Individual button styles</b>\n\n"
            "Button labels are added here as menus are opened. Use the bot menus first, then return here to style each button."
        )
    edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="HTML", delay=None)

def show_individual_button_style_choices(chat_id, message_id, button_id, page=0):
    saved = settings_col.find_one({"_id": "global_button_style"}) or {}
    set_button_style_catalog(saved.get("catalog", {}))
    entry = next((item for item in get_button_style_catalog() if item.get("key") == button_id), None)
    if not entry:
        bot.send_message(chat_id, "That button is no longer in the style catalog.")
        return
    current = (saved.get("button_overrides") or {}).get(button_id, "auto")
    markup = InlineKeyboardMarkup()
    choices = (
        ("auto", "Follow button group / global"),
        ("success", "Green / Success"),
        ("primary", "Blue / Primary"),
        ("danger", "Red / Danger"),
        ("link", "Transparent / Link"),
    )
    for style, label in choices:
        button_style = style if style in ("success", "primary", "danger") else None
        markup.add(InlineKeyboardButton(
            label, callback_data=f"setbuttonitem_{button_id}_{style}_{page}", style=button_style,
        ))
    markup.add(InlineKeyboardButton("⬅️ Back to Individual Buttons", callback_data=f"buttonitems_{page}"))
    current_label = _button_style_label(current, "Follow button group / global")
    edit_menu(
        chat_id,
        message_id,
        f"<b>{escape(entry.get('label') or 'Button')}</b>\n\n"
        f"Current: <b>{escape(current_label)}</b>",
        reply_markup=markup,
        parse_mode="HTML",
        delay=None,
    )

@bot.callback_query_handler(func=lambda call: call.data.startswith('buttonitems_'))
def cb_individual_button_styles(call):
    if not _require_admin(call):
        return
    try:
        page = int(call.data.rsplit('_', 1)[1])
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid button list page.")
        return
    bot.answer_callback_query(call.id)
    show_individual_button_styles(call.message.chat.id, call.message.message_id, page)

@bot.callback_query_handler(func=lambda call: call.data.startswith('buttonitem_'))
def cb_choose_individual_button_style(call):
    if not _require_admin(call):
        return
    try:
        _, button_id, page_text = call.data.split('_', 2)
        page = int(page_text)
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid button entry.")
        return
    bot.answer_callback_query(call.id)
    show_individual_button_style_choices(call.message.chat.id, call.message.message_id, button_id, page)

@bot.callback_query_handler(func=lambda call: call.data.startswith('setbuttonitem_'))
def cb_save_individual_button_style(call):
    if not _require_admin(call):
        return
    try:
        _, button_id, style, page_text = call.data.split('_', 3)
        page = int(page_text)
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid button style.")
        return
    valid_styles = {value for value, _ in GLOBAL_BUTTON_STYLE_OPTIONS}
    if style not in valid_styles:
        bot.answer_callback_query(call.id, "Invalid button style.")
        return
    saved = settings_col.find_one({"_id": "global_button_style"}) or {}
    button_styles = dict(saved.get("button_overrides") or {})
    if style == "auto":
        button_styles.pop(button_id, None)
    else:
        button_styles[button_id] = style
    settings_col.update_one(
        {"_id": "global_button_style"},
        {"$set": {"button_overrides": button_styles}},
        upsert=True,
    )
    set_individual_button_styles(button_styles)
    bot.answer_callback_query(call.id, "Button style saved.")
    show_individual_button_styles(call.message.chat.id, call.message.message_id, page)

def _show_button_style_choices(chat_id, message_id, title, current, prefix, include_auto):
    options = (
        GLOBAL_BUTTON_STYLE_OPTIONS if include_auto else
        (("auto", "Follow global"),) + GLOBAL_BUTTON_STYLE_OPTIONS[1:]
    )
    current_label = (
        ("Automatic" if include_auto else "Follow global")
        if current == "auto" else _button_style_label(current)
    )
    markup = InlineKeyboardMarkup()
    for style, label in options:
        button_style = style if style in ("success", "primary", "danger") else None
        markup.add(InlineKeyboardButton(
            label, callback_data=f"{prefix}_{style}", style=button_style,
        ))
    markup.add(InlineKeyboardButton("⬅️ Back to Button Styling", callback_data="admin_buttonstyle"))
    edit_menu(
        chat_id,
        message_id,
        f"<b>{escape(title)}</b>\n\nCurrent: <b>{escape(current_label)}</b>",
        reply_markup=markup,
        parse_mode="HTML",
        delay=None,
    )

@bot.callback_query_handler(func=lambda call: call.data == "buttonglobalmenu")
def cb_open_global_button_style(call):
    if not _require_admin(call):
        return
    saved = settings_col.find_one({"_id": "global_button_style"}) or {}
    bot.answer_callback_query(call.id)
    _show_button_style_choices(
        call.message.chat.id, call.message.message_id, "All buttons",
        saved.get("style", "auto"), "buttonglobalset", include_auto=True,
    )

@bot.callback_query_handler(func=lambda call: call.data.startswith('buttonglobalset_'))
def cb_set_global_button_style(call):
    if not _require_admin(call):
        return
    style = call.data.rsplit('_', 1)[-1]
    valid_styles = {value for value, _ in GLOBAL_BUTTON_STYLE_OPTIONS}
    if style not in valid_styles:
        bot.answer_callback_query(call.id, "Invalid button style.")
        return
    saved = settings_col.find_one({"_id": "global_button_style"}) or {}
    saved_overrides = _normalize_button_style_overrides(saved.get("overrides", {}))
    settings_col.update_one(
        {"_id": "global_button_style"},
        {"$set": {"style": style, "overrides": saved_overrides}},
        upsert=True,
    )
    set_global_button_style(style)
    set_button_style_overrides(saved_overrides)
    bot.answer_callback_query(call.id, "Default button style saved.")
    show_global_button_style_menu(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('buttoncatmenu_'))
def cb_open_button_category_style(call):
    if not _require_admin(call):
        return
    category = call.data.split('_', 1)[1]
    category_labels = dict(BUTTON_STYLE_CATEGORIES)
    if category not in category_labels:
        bot.answer_callback_query(call.id, "Unknown button group.")
        return
    saved = settings_col.find_one({"_id": "global_button_style"}) or {}
    current = _normalize_button_style_overrides(saved.get("overrides", {})).get(category, "auto")
    bot.answer_callback_query(call.id)
    _show_button_style_choices(
        call.message.chat.id, call.message.message_id, category_labels[category],
        current, f"buttoncatset_{category}", include_auto=False,
    )

@bot.callback_query_handler(func=lambda call: call.data.startswith('buttoncatset_'))
def cb_set_button_category_style(call):
    if not _require_admin(call):
        return
    payload = call.data[len("buttoncatset_"):]
    category, separator, style = payload.rpartition("_")
    valid_categories = {value for value, _ in BUTTON_STYLE_CATEGORIES}
    valid_styles = {value for value, _ in GLOBAL_BUTTON_STYLE_OPTIONS}
    if not separator or category not in valid_categories or style not in valid_styles:
        bot.answer_callback_query(call.id, "Invalid button style.")
        return
    saved = settings_col.find_one({"_id": "global_button_style"}) or {}
    overrides = _normalize_button_style_overrides(saved.get("overrides", {}))
    if style == "auto":
        overrides.pop(category, None)
    else:
        overrides[category] = style
    settings_col.update_one(
        {"_id": "global_button_style"},
        {"$set": {"overrides": overrides}},
        upsert=True,
    )
    set_button_style_overrides(overrides)
    bot.answer_callback_query(call.id, "Button group style saved.")
    show_global_button_style_menu(call.message.chat.id, call.message.message_id)

# =====================================================================
# FREE TRIAL PLANS (admin-managed, logically separate from paid plans)
# ---------------------------------------------------------------------
# Business rule: ONE USER + ONE CHANNEL = ONE FREE TRIAL EVER.
# Eligibility is based ONLY on (user_id, channel_id). trial_plan_id is
# retained purely for audit/history and must NEVER allow the same user to
# claim a second trial for the same channel — even if the admin deletes,
# recreates, renames, or changes the duration of a trial.
# Claims live in free_trial_claims_col and are NEVER deleted, even after the
# trial expires. Telegram numeric user_id is the identity (never a username).
# Free trials never create payment records, never bump revenue/sales counters,
# and never enter the paid checkout/cart flow.
# =====================================================================

# Lightweight per-user debounce for claim taps. MongoDB (unique index + atomic
# status transition) remains the real source of truth; this just stops accidental
# double-taps from spamming Telegram.
TRIAL_CLAIM_DEBOUNCE_SECONDS = 3
_trial_claim_debounce = {}

# A claim stuck in 'granting' for longer than this is assumed to be from a
# crashed process and becomes recoverable again (retry reuses the SAME claim).
TRIAL_GRANT_STALE_SECONDS = 60

_TRIAL_ID_RE = re.compile(r'^[A-Za-z0-9]+$')

def _safe_trial_id(raw):
    """Validate an opaque trial identifier from callback_data before use."""
    raw = (raw or '').strip()
    if not raw or not _TRIAL_ID_RE.match(raw):
        return None
    return raw

def _require_admin(call):
    """Every admin free-trial callback must pass through here. Only ADMIN_ID may
    run admin actions; callback_data is never trusted (never rely on a button
    having merely been shown to an admin)."""
    if not getattr(call, 'from_user', None) or not is_admin_user_id(call.from_user.id):
        try:
            bot.answer_callback_query(call.id, "Access denied.")
        except Exception:
            pass
        return False
    return True

def _trial_channel_ok(trial):
    """Re-validate that this trial's channel exists and is managed by ADMIN_ID."""
    if not trial:
        return False, None
    try:
        ch_id = int(trial['channel_id'])
    except (TypeError, ValueError, KeyError):
        return False, None
    channel = channels_col.find_one({"channel_id": ch_id, "admin_id": ADMIN_ID})
    if not channel:
        return False, None
    return True, ch_id

# ---- Admin: free-trial list for a channel ----

def _render_trials_list(chat_id, message_id, ch_id):
    ch_data = channels_col.find_one({"channel_id": ch_id, "admin_id": ADMIN_ID})
    if not ch_data:
        return
    trials = list(free_trials_col.find({"channel_id": ch_id}).sort("created_at", 1))
    markup = InlineKeyboardMarkup()
    for tr in trials:
        status = "🟢" if tr.get('enabled') else "🔴"
        label = _free_trial_display_name(tr.get('duration_minutes'))
        markup.add(InlineKeyboardButton(f"{status} {label}",
                                        callback_data=f"trial_{tr['trial_id']}"))
    markup.add(InlineKeyboardButton("➕ Add Free Trial", callback_data=f"trialadd_{ch_id}"))
    markup.add(InlineKeyboardButton("⬅️ Back", callback_data=f"manage_{ch_id}"))
    edit_menu(chat_id, message_id,
              f"🎁 *Free Trials* for *{ch_data['name']}*\n\n"
              f"Tap a trial to edit it, or add a new one. Trials are one-time offers per "
              f"user (never part of the paid cart/payment flow).",
              reply_markup=markup, parse_mode="Markdown")

def _render_trial_detail(chat_id, message_id, trial_id):
    trial = free_trials_col.find_one({"trial_id": trial_id})
    if not trial:
        return
    ok, ch_id = _trial_channel_ok(trial)
    if not ok:
        send_admin_reply("❌ Free trial not found or its channel is no longer managed by you.")
        return
    ch = channels_col.find_one({"channel_id": ch_id})
    ch_name = ch['name'] if ch else str(ch_id)
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("⏱ Edit Duration", callback_data=f"trialdur_{trial_id}"))
    if trial.get('enabled'):
        markup.add(InlineKeyboardButton("🔴 Disable", callback_data=f"trialoff_{trial_id}"))
    else:
        markup.add(InlineKeyboardButton("🟢 Enable", callback_data=f"trialon_{trial_id}"))
    markup.add(InlineKeyboardButton("📊 Stats", callback_data=f"trialstats_{trial_id}"))
    markup.add(InlineKeyboardButton("🗑 Delete", callback_data=f"trialdel_{trial_id}"))
    markup.add(InlineKeyboardButton("⬅️ Back", callback_data=f"trials_{ch_id}"))
    status = "🟢 Enabled" if trial.get('enabled') else "🔴 Disabled"
    created = trial.get('created_at')
    created_str = created.strftime("%Y-%m-%d") if created else "?"
    updated = trial.get('updated_at')
    updated_str = updated.strftime("%Y-%m-%d") if updated else "?"
    edit_menu(chat_id, message_id,
              f"🎁 *{escape_markdown(_free_trial_display_name(trial.get('duration_minutes')))}*\n\n"
              f"😍 Channel: {escape_markdown(ch_name)}\n"
              f"⏱ Duration: {format_label(trial.get('duration_minutes'))}\n"
              f"Status: {status}\n"
              f"Created: {created_str}\n"
              f"Updated: {updated_str}\n"
              f"Trial ID: `{trial_id}`",
              reply_markup=markup, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('trials_'))
def cb_trials_menu(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError):
        return
    ch_data = channels_col.find_one({"channel_id": ch_id, "admin_id": ADMIN_ID})
    if not ch_data:
        send_admin_reply("❌ Channel not found (or not managed by you).")
        return
    _render_trials_list(call.message.chat.id, call.message.message_id, ch_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('trial_'))
def cb_trial_detail(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    trial_id = _safe_trial_id(call.data.split('_', 1)[1])
    if trial_id:
        _render_trial_detail(call.message.chat.id, call.message.message_id, trial_id)
    else:
        send_admin_reply("❌ Invalid trial identifier.")

# ---- Admin: add / edit / enable / disable / delete ----

@bot.callback_query_handler(func=lambda call: call.data.startswith('trialadd_'))
def cb_trial_add(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError):
        return
    ch_data = channels_col.find_one({"channel_id": ch_id, "admin_id": ADMIN_ID})
    if not ch_data:
        send_admin_reply("❌ Channel not found.")
        return
    msg = send_prompt(ADMIN_ID,
        f"Enter the free-trial duration for *{escape_markdown(ch_data['name'])}* as `Days:Hours:Mins`, or send `lifetime`.\n\n"
        f"Example: `3:0:0` for 3 days.\n\nSend /cancel to abort.",
        parse_mode="Markdown")
    bot.register_next_step_handler(msg, _trial_add_duration, ch_id)

def _trial_add_duration(message, ch_id):
    if message.text and message.text.strip().lower() in ('/cancel', 'cancel', '/stop', 'stop'):
        send_admin_reply("❌ Free trial creation cancelled.")
        return
    try:
        t = parse_duration_only(message.text)
    except Exception:
        msg = send_prompt(ADMIN_ID, "❌ Invalid duration. Use `Days:Hours:Mins` or `lifetime`, e.g. `3:0:0`. Send /cancel to abort.", parse_mode="Markdown")
        bot.register_next_step_handler(msg, _trial_add_duration, ch_id)
        return
    duration_minutes = "lifetime" if t == "lifetime" else int(t)
    name = _free_trial_display_name(duration_minutes)
    trial_id = secrets.token_hex(4)
    now = datetime.now()
    try:
        free_trials_col.insert_one({
            "trial_id": trial_id,
            "channel_id": ch_id,
            "name": name,
            "duration_minutes": duration_minutes,
            "enabled": True,
            "created_at": now,
            "updated_at": now,
        })
    except DuplicateKeyError:
        send_admin_reply("❌ Could not create the trial (ID collision). Please try again.")
        return
    send_admin_reply(f"✅ Free trial created: *{escape_markdown(name)}*\n\n"
                     f"It is enabled by default. Manage it from the channel's 🎁 Free Trials menu.",
                     parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('trialdur_'))
def cb_trial_edit_duration(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    trial_id = _safe_trial_id(call.data.split('_', 1)[1])
    trial = free_trials_col.find_one({"trial_id": trial_id}) if trial_id else None
    if not trial:
        send_admin_reply("❌ Free trial not found.")
        return
    msg = send_prompt(ADMIN_ID,
        f"Send the new duration as `Days:Hours:Mins` or `lifetime` (currently {format_label(trial.get('duration_minutes'))}).\n\n"
        f"Example: `3:0:0` for 3 days.",
        parse_mode="Markdown")
    bot.register_next_step_handler(msg, _trial_save_duration, trial_id)

def _trial_save_duration(message, trial_id):
    try:
        t = parse_duration_only(message.text)
    except Exception:
        send_admin_reply("❌ Invalid duration. Use `Days:Hours:Mins` or `lifetime`, e.g. `3:0:0`.")
        return
    duration_minutes = "lifetime" if t == "lifetime" else int(t)
    free_trials_col.update_one({"trial_id": trial_id},
                               {"$set": {
                                   "duration_minutes": duration_minutes,
                                   "name": _free_trial_display_name(duration_minutes),
                                   "updated_at": datetime.now(),
                               }})
    send_admin_reply(f"✅ Trial duration updated to {format_label(t)}.")

@bot.callback_query_handler(func=lambda call: call.data.startswith('trialon_'))
def cb_trial_enable(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id, "Enabled.")
    trial_id = _safe_trial_id(call.data.split('_', 1)[1])
    if trial_id:
        free_trials_col.update_one({"trial_id": trial_id}, {"$set": {"enabled": True, "updated_at": datetime.now()}})
        _render_trial_detail(call.message.chat.id, call.message.message_id, trial_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('trialoff_'))
def cb_trial_disable(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id, "Disabled.")
    trial_id = _safe_trial_id(call.data.split('_', 1)[1])
    if trial_id:
        free_trials_col.update_one({"trial_id": trial_id}, {"$set": {"enabled": False, "updated_at": datetime.now()}})
        _render_trial_detail(call.message.chat.id, call.message.message_id, trial_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('trialstats_'))
def cb_trial_stats(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    trial_id = _safe_trial_id(call.data.split('_', 1)[1])
    trial = free_trials_col.find_one({"trial_id": trial_id}) if trial_id else None
    if not trial:
        send_admin_reply("❌ Free trial not found.")
        return
    total = free_trial_claims_col.count_documents({"trial_plan_id": trial_id})
    active = free_trial_claims_col.count_documents({"trial_plan_id": trial_id, "status": "active"})
    expired = free_trial_claims_col.count_documents({"trial_plan_id": trial_id, "status": "expired"})
    pending = free_trial_claims_col.count_documents(
        {"trial_plan_id": trial_id, "status": {"$in": ["pending", "granting", "grant_failed"]}})
    send_admin_reply(
        f"📊 *Trial Stats: {escape_markdown(_free_trial_display_name(trial.get('duration_minutes')))}*\n\n"
        f"🧾 Total claimed (ever): {total}\n"
        f"🟢 Currently active: {active}\n"
        f"⏳ Pending / activating: {pending}\n"
        f"⌛ Expired: {expired}\n\n"
        f"_(Claims are permanent and are never deleted on expiry.)_",
        parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('trialdel_'))
def cb_trial_delete(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    trial_id = _safe_trial_id(call.data.split('_', 1)[1])
    trial = free_trials_col.find_one({"trial_id": trial_id}) if trial_id else None
    if not trial:
        send_admin_reply("❌ Free trial not found.")
        return
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ Yes, Delete", callback_data=f"trialdelconf_{trial_id}"))
    markup.add(InlineKeyboardButton("❌ Cancel", callback_data=f"trial_{trial_id}"))
    edit_menu(call.message.chat.id, call.message.message_id,
              f"⚠️ Delete free trial *{escape_markdown(_free_trial_display_name(trial.get('duration_minutes')))}*?\n\n"
              f"Existing claims will be kept permanently (one-trial-ever rule). Active trial "
              f"subscribers keep the access period they were granted.",
              reply_markup=markup, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('trialdelconf_'))
def cb_trial_delete_confirm(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id, "Deleted.")
    trial_id = _safe_trial_id(call.data.split('_', 1)[1])
    trial = free_trials_col.find_one({"trial_id": trial_id}) if trial_id else None
    ch_id = None
    if trial:
        try:
            ch_id = int(trial['channel_id'])
        except (TypeError, ValueError, KeyError):
            ch_id = None
        free_trials_col.delete_one({"trial_id": trial_id})
    if ch_id is not None:
        _render_trials_list(call.message.chat.id, call.message.message_id, ch_id)
    else:
        send_admin_reply("❌ Free trial not found.")

# ---- User: claim a free trial ----

def _active_paid_sub_for(user_id, ch_id):
    """Return the user's active NON-trial subscription for this channel, or None.
    Used to ensure a free trial never overwrites/downgrades a paid subscription."""
    now = datetime.now().timestamp()
    sub = users_col.find_one({"user_id": int(user_id), "channel_id": int(ch_id)})
    if not sub or sub.get('subscription_type') == 'free_trial':
        return None
    if is_active_subscription(sub, now):
        return sub
    return None

def _create_trial_invite(ch_id, expiry_ts, user_id):
    """Create a single-use invite, optionally expiring at the trial end."""
    for attempt in range(3):
        try:
            return _create_bound_access_invite(ch_id, user_id, expiry_ts)
        except telebot.apihelper.ApiTelegramException as e:
            if e.error_code == 429:
                _sleep_retry_after(e)
                continue
            raise
    return None

def _ts_of(x):
    """Normalize a stored datetime or numeric timestamp to a unix timestamp."""
    if hasattr(x, 'timestamp'):
        return x.timestamp()
    return float(x or 0)

def _dt_of(x):
    """Normalize a stored datetime or numeric timestamp to a datetime."""
    if hasattr(x, 'strftime'):
        return x
    return datetime.fromtimestamp(float(x or 0))

def _grant_trial_subscription(user_id, trial, claim, ch_id):
    """Create (or reuse) the single-use invite and write the active trial
    subscription. Returns (invite_link_str, expiry_dt). Raises on failure so the
    caller can leave the claim in a recoverable state (no fake success ever).

    Recovery-aware: if this claim already has a persisted, still-valid invite
    (from a previous attempt where the users_col write failed or the process
    crashed mid-grant), it is REUSED — never a second invite for the same claim.
    The invite's stored expiry defines the trial window, so editing a trial's
    duration never extends a claim that was already in flight."""
    now = datetime.now()
    now_ts = now.timestamp()

    stored_link = claim.get('invite_link')
    stored_exp = claim.get('invite_expires_at')
    is_lifetime = str(trial.get('duration_minutes', '')).lower() == 'lifetime'
    invite_is_reusable = (
        stored_link and (
            (is_lifetime and stored_exp is None)
            or (stored_exp is not None and _ts_of(stored_exp) > now_ts)
        )
        and access_invites_col.find_one({
            "_id": stored_link, "user_id": int(user_id), "status": "open",
            "expires_at": {"$gt": time.time()},
        })
    )
    if invite_is_reusable:
        # Reuse the invite already persisted for this claim.
        link_str = stored_link
        expiry_dt = _dt_of(stored_exp) if stored_exp is not None else None
    else:
        expiry_dt = None if is_lifetime else now + timedelta(minutes=int(trial['duration_minutes']))
        expiry_ts = int(expiry_dt.timestamp()) if expiry_dt is not None else None

        # Safety net: make sure a previously kicked user is not banned from joining.
        try:
            bot.unban_chat_member(ch_id, user_id, only_if_banned=True)
        except Exception:
            pass

        link = _create_trial_invite(ch_id, expiry_ts, user_id)
        if link is None:
            raise RuntimeError("Telegram kept rate-limiting the invite request (429).")
        link_str = link.invite_link

        # Persist the invite BEFORE writing users_col, so a crash in between is
        # recovered on retry by reusing this same single-use invite.
        free_trial_claims_col.update_one(
            {"_id": claim['_id']},
            {"$set": {
                "status": "invite_created",
                "invite_link": link_str,
                "invite_expires_at": expiry_dt,
                "invite_created_at": now,
            }}
        )

    users_col.update_one(
        {"user_id": int(user_id), "channel_id": int(ch_id)},
        {"$set": {
            "expiry": expiry_dt.timestamp() if expiry_dt is not None else None,
            "lifetime": expiry_dt is None,
            "reminded_24h": False,
            "reminded_1h": False,
            "reminded_7d": False,
            "subscription_type": "free_trial",
            "trial_plan_id": trial['trial_id'],
            "trial_claim_id": str(claim['_id']),
        }},
        upsert=True
    )
    return link_str, expiry_dt

def _trial_already_claimed_markup(ch_id):
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("💳 Buy Paid Plan", callback_data=f"buypaid_{ch_id}"))
    contact_url = contact_admin_url()
    if contact_url:
        markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
    return markup

def _show_trial_already_claimed(call, ch_id):
    text = ("⚠️ <b>Free trial already claimed</b>\n\n"
            "You've already used your one-time free trial for this channel.\n\n"
            "Grab a paid plan below to keep going 💳")
    try:
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id,
                              reply_markup=_trial_already_claimed_markup(ch_id),
                              parse_mode="HTML")
        schedule_delete(call.message.chat.id, call.message.message_id, MENU_VANISH_SECONDS)
    except Exception:
        edit_menu(call.message.chat.id, call.message.message_id, text,
                  reply_markup=_trial_already_claimed_markup(ch_id),
                  message_obj=call.message, parse_mode="HTML")

def _show_trial_active_paid(call, ch_id):
    text = ("ℹ️ You're already subscribed here.\n\n"
            "Free trial can't replace or downgrade an active plan.\n\n"
            "Use /myplans to check your subscriptions.")
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("💳 Browse Paid Plans", callback_data=f"buypaid_{ch_id}"))
    edit_menu(call.message.chat.id, call.message.message_id, text, reply_markup=markup, message_obj=call.message)

def _show_trial_retry(call, trial_id, ch_id):
    """Recoverable failure state: the SAME claim can be retried, never a new trial."""
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🔄 Try Again", callback_data=f"trialretry_{trial_id}"))
    markup.add(InlineKeyboardButton("💳 Buy Paid Plan", callback_data=f"buypaid_{ch_id}"))
    edit_menu(call.message.chat.id, call.message.message_id,
              "❌ Couldn't activate your free trial right now.\n\nGive it another go 🔄",
              reply_markup=markup, message_obj=call.message)

def _process_trial_claim(call, raw_trial_id):
    """Core free-trial claim handler.

    Order of operations (all identifiers reloaded & validated from MongoDB):
      1. trial exists & is enabled
      2. channel exists & is managed by ADMIN_ID
      3. no active paid subscription to downgrade
      4. atomic one-trial-ever claim on (user_id, channel_id) — trial_plan_id is
         audit-only and never grants a second trial for the same channel
      5. single-use, expiring invite link (reused if a previous attempt already
         persisted one, so a retry never creates a second invite)
      6. active subscription in users_col (free_trial type)
    A failed invite never reports fake success — the claim is left in a
    recoverable 'grant_failed'/'invite_created' state so the SAME claim can be
    retried."""
    user_id = call.from_user.id
    trial_id = _safe_trial_id(raw_trial_id)
    if not trial_id:
        try:
            bot.answer_callback_query(call.id, "Invalid request.")
        except Exception:
            pass
        return

    now_ts = time.time()
    if _trial_claim_debounce.get(user_id, 0) > now_ts - TRIAL_CLAIM_DEBOUNCE_SECONDS:
        try:
            bot.answer_callback_query(call.id, "⏳ Please wait a moment and try again.")
        except Exception:
            pass
        return
    _trial_claim_debounce[user_id] = now_ts

    trial = free_trials_col.find_one({"trial_id": trial_id})
    if not trial or not trial.get('enabled'):
        try:
            bot.answer_callback_query(call.id, "This trial is no longer available.")
        except Exception:
            pass
        edit_menu(call.message.chat.id, call.message.message_id,
                  "❌ This free trial is no longer available.\n\nYou can browse the paid plans instead.",
                  reply_markup=None, message_obj=call.message)
        return

    try:
        ch_id = int(trial['channel_id'])
    except (TypeError, ValueError, KeyError):
        try:
            bot.answer_callback_query(call.id, "Invalid request.")
        except Exception:
            pass
        return

    channel = channels_col.find_one({"channel_id": ch_id, "admin_id": ADMIN_ID})
    if not channel:
        try:
            bot.answer_callback_query(call.id, "This channel is no longer available.")
        except Exception:
            pass
        edit_menu(call.message.chat.id, call.message.message_id,
                  "❌ This channel is no longer available.",
                  reply_markup=None, message_obj=call.message)
        return

    now = datetime.now()

    # ---- 1) Check existing permanent claim (eligibility = user + channel ONLY) ----
    existing = free_trial_claims_col.find_one(
        {"user_id": int(user_id), "channel_id": ch_id})

    if existing is not None:
        status = existing.get('status')
        if status in ('active', 'expired', 'archived'):
            try:
                bot.answer_callback_query(call.id, "Free trial already claimed.")
            except Exception:
                pass
            _show_trial_already_claimed(call, ch_id)
            return
        if status == 'granting':
            # A fresh grant in progress -> don't double-trigger. A STALE one
            # (crashed process) is recoverable and retried below.
            started = existing.get('grant_started_at')
            stale = (started is None) or ((now - started).total_seconds() > TRIAL_GRANT_STALE_SECONDS)
            if not stale:
                try:
                    bot.answer_callback_query(call.id, "Activation is in progress, please try again in a few seconds.")
                except Exception:
                    pass
                return
        # status in ('pending', 'grant_failed', 'invite_created') or a stale
        # 'granting' -> safe retry/recovery of the SAME claim (never a new one).
        claim = existing
        # Keep the audit trail in sync with the trial actually being granted
        # (covers admin delete/recreate + retry scenarios).
        if existing.get('trial_plan_id') != trial_id:
            free_trial_claims_col.update_one(
                {"_id": existing['_id']},
                {"$set": {"trial_plan_id": trial_id}})
    else:
        # Do not replace/downgrade an active paid subscription.
        if _active_paid_sub_for(user_id, ch_id) is not None:
            try:
                bot.answer_callback_query(call.id, "You already have an active subscription for this channel.")
            except Exception:
                pass
            _show_trial_active_paid(call, ch_id)
            return

        try:
            claim_id = free_trial_claims_col.insert_one({
                "user_id": int(user_id),
                "channel_id": int(ch_id),
                "trial_plan_id": trial_id,
                "claimed_at": now,
                "trial_expiry": None,
                "status": "pending",
            }).inserted_id
            claim = {"_id": claim_id, "status": "pending"}
        except DuplicateKeyError:
            # Two simultaneous requests: we lost the race, the other one already
            # created the claim. Re-read it (by user+channel) and fall through to
            # the retry/recovery logic.
            existing = free_trial_claims_col.find_one(
                {"user_id": int(user_id), "channel_id": ch_id})
            if not existing:
                try:
                    bot.answer_callback_query(call.id, "Could not claim the trial right now. Please try again.")
                except Exception:
                    pass
                return
            if existing.get('status') in ('active', 'expired', 'archived'):
                try:
                    bot.answer_callback_query(call.id, "Free trial already claimed.")
                except Exception:
                    pass
                _show_trial_already_claimed(call, ch_id)
                return
            claim = existing
            if existing.get('trial_plan_id') != trial_id:
                free_trial_claims_col.update_one(
                    {"_id": existing['_id']},
                    {"$set": {"trial_plan_id": trial_id}})

    # ---- 2) Atomically reserve the claim for granting (blocks duplicate grant) ----
    # Reclaimable states: pending (never granted), grant_failed / invite_created
    # (a previous attempt crashed) and a stale 'granting' (process died mid-grant).
    if claim.get('status') == 'granting':
        # Stale grant from a crashed process: mark it reclaimable so the
        # reservation below can pick it up. The status filter guarantees only one
        # concurrent request can win the transition.
        free_trial_claims_col.update_one(
            {"_id": claim['_id'], "status": "granting"},
            {"$set": {"status": "grant_failed", "grant_fail_reason": "stale_grant"}})
    reserved = free_trial_claims_col.find_one_and_update(
        {"_id": claim['_id'], "status": {"$in": ["pending", "grant_failed", "invite_created"]}},
        {"$set": {"status": "granting", "grant_started_at": now, "last_grant_attempt_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    if not reserved:
        try:
            bot.answer_callback_query(call.id, "Activation is in progress, please try again in a few seconds.")
        except Exception:
            pass
        return
    claim = reserved

    # Re-check inside the grant window (Mongo is the source of truth).
    if _active_paid_sub_for(user_id, ch_id) is not None:
        free_trial_claims_col.update_one({"_id": claim['_id']},
                                         {"$set": {"status": "grant_failed", "grant_fail_reason": "paid_subscription_active"}})
        try:
            bot.answer_callback_query(call.id, "You already have an active subscription for this channel.")
        except Exception:
            pass
        _show_trial_active_paid(call, ch_id)
        return

    # ---- 3) Create (or reuse) single-use invite + active subscription ----
    try:
        link_str, expiry_dt = _grant_trial_subscription(int(user_id), trial, claim, ch_id)
    except telebot.apihelper.ApiTelegramException as e:
        free_trial_claims_col.update_one({"_id": claim['_id']},
                                         {"$set": {"status": "grant_failed", "grant_fail_reason": "telegram_error",
                                                   "last_error": str(e)[:200]}})
        print(f"[free-trial] invite failed for claim {claim['_id']}: {e}")
        try:
            bot.answer_callback_query(call.id, "Could not activate your free trial right now.")
        except Exception:
            pass
        _show_trial_retry(call, trial_id, ch_id)
        return
    except Exception as e:
        free_trial_claims_col.update_one({"_id": claim['_id']},
                                         {"$set": {"status": "grant_failed", "grant_fail_reason": "unknown",
                                                   "last_error": str(e)[:200]}})
        print(f"[free-trial] unexpected error for claim {claim['_id']}: {e}")
        try:
            bot.answer_callback_query(call.id, "Could not activate your free trial right now.")
        except Exception:
            pass
        _show_trial_retry(call, trial_id, ch_id)
        return

    # ---- 4) Success: permanent claim becomes active ----
    free_trial_claims_col.update_one(
        {"_id": claim['_id']},
        {"$set": {"status": "active", "trial_expiry": expiry_dt, "activated_at": datetime.now(),
                  "grant_fail_reason": None, "last_error": None}}
    )
    try:
        bot.answer_callback_query(call.id, "Free trial activated! 🎁")
    except Exception:
        pass

    # Replace the menu with a clean confirmation + the single-use invite link.
    try:
        cancel_delete(call.message.chat.id, call.message.message_id)
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass

    ch_name = channel.get('name') or f"Channel {ch_id}"
    expiry_text = expiry_dt.strftime('%Y-%m-%d %H:%M') if expiry_dt else "No expiry"
    invite_note = (
        "Your invite is single-use and access will remain active permanently."
        if expiry_dt is None else
        "Your invite is single-use and expires with the trial."
    )
    text = _build_trial_activated_message(ch_name, trial['duration_minutes'], expiry_text, invite_note)
    join_markup = InlineKeyboardMarkup().add(
        InlineKeyboardButton("🔗 Join Now", url=link_str)
    )
    try:
        inv_msg = bot.send_message(call.message.chat.id, text, reply_markup=join_markup,
                                   parse_mode="HTML", vanish_delay=None)
    except Exception:
        try:
            inv_msg = bot.send_message(call.message.chat.id, text, reply_markup=join_markup,
                                       vanish_delay=None)
        except Exception:
            pass

@bot.callback_query_handler(func=lambda call: call.data.startswith('trialclaim_'))
def cb_trial_claim(call):
    if not getattr(call, 'from_user', None) or not getattr(call, 'message', None):
        try:
            bot.answer_callback_query(call.id, "Invalid request.")
        except Exception:
            pass
        return
    record_seen_user(call.from_user)
    _process_trial_claim(call, call.data.split('_', 1)[1])

@bot.callback_query_handler(func=lambda call: call.data.startswith('trialretry_'))
def cb_trial_retry(call):
    if not getattr(call, 'from_user', None) or not getattr(call, 'message', None):
        try:
            bot.answer_callback_query(call.id, "Invalid request.")
        except Exception:
            pass
        return
    record_seen_user(call.from_user)
    _process_trial_claim(call, call.data.split('_', 1)[1])

@bot.callback_query_handler(func=lambda call: call.data.startswith('buypaid_'))
def cb_buy_paid(call):
    if not getattr(call, 'from_user', None):
        return
    record_seen_user(call.from_user)
    bot.answer_callback_query(call.id)
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError):
        return
    ch_data = channels_col.find_one({"channel_id": ch_id, "admin_id": ADMIN_ID})
    if not ch_data:
        edit_menu(call.message.chat.id, call.message.message_id,
                  "❌ This channel is no longer available.",
                  reply_markup=InlineKeyboardMarkup().add(InlineKeyboardButton("😍 𝗕𝗿𝗼𝘄𝘀𝗲 𝗖𝗵𝗮𝗻𝗻𝗲𝗹𝘀", callback_data="cart_browse")),
                  message_obj=call.message)
        return
    if ch_data.get('is_free'):
        edit_free_group_join(call.message.chat.id, call.message.message_id, ch_data, call.from_user.id, message_obj=call.message)
    else:
        edit_plan_selection(call.message.chat.id, call.message.message_id, ch_data, call.from_user.id)

@bot.message_handler(commands=['start'])
def start_handler(message):
    user_id = message.from_user.id
    record_seen_user(message.from_user)
    text = message.text.split()

    if len(text) > 1 and text[1].startswith("backup_"):
        try:
            backup_channel_id = int(text[1].split("_", 1)[1])
            backup_channel = channels_col.find_one({"channel_id": backup_channel_id})
            if backup_channel and backup_channel.get("backup_replaced_from") is not None:
                _send_backup_deep_link_result(message.chat.id, user_id, backup_channel)
            else:
                bot.send_message(message.chat.id, "That backup group is no longer available. Please browse the groups again.")
            return
        except (TypeError, ValueError, IndexError):
            bot.send_message(message.chat.id, "That backup link is invalid. Please browse the groups again.")
            return

    # User entry via Deep Link (e.g. shared invite link for a specific channel)
    if len(text) > 1:
        try:
            ch_id = int(text[1])
            ch_data = channels_col.find_one({"channel_id": ch_id})
            if ch_data:
                if ch_data.get('is_free'):
                    send_free_group_join(message.chat.id, ch_data, user_id)
                else:
                    send_plan_selection(message.chat.id, ch_data, user_id)
                return
        except Exception:
            pass

    # Admin Panel Greeting
    if is_admin_user_id(user_id):
        if message.chat.type == 'private':
            show_admin_menu(message.chat.id)
        else:
            _safe_reply(message, "Open a private chat with me to use the admin panel.")
    else:
        # No deep link, not the admin -> show the main hub (Premium Groups, Offers,
        # Contact) instead of dumping the full channel list on them immediately.
        show_main_menu(message.chat.id, user_id, username=getattr(message.from_user, 'username', None), first_name=getattr(message.from_user, 'first_name', None))

# --- USER: EXTRA COMMANDS (/buy, /myplans, /help) ---

@bot.message_handler(commands=['emojitest'])
def admin_emoji_test(message):
    if not message.from_user or not is_admin_user_id(message.from_user.id) or message.chat.type != "private":
        return
    samples = (
        ("🐺", "6127636064610818291", "Red Neon Wolf"),
        ("🐺", "6127636064610818291", "Blue Neon Wolf"),
        ("🖤", "6026236216079290036", "Dark Shadow Face"),
        ("😈", "6025929233291809651", "Black Mask Face"),
        ("❤️", "5352918496642604333", "Black Heart Neon Border"),
        ("💔", "6078087767106001151", "Broken Purple Heart"),
        ("➡️", "6285315214673975495", "Neon Arrow Right"),
        ("⚠️", "5420323339723881652", "Red Warning Triangle"),
        ("🩸", "5352727529511723136", "Red Heart Pulse"),
        ("☠️", "5253539825360843975", "Skull Ghost"),
        ("🍼", "6226493198013830325", "Baby Neon Text"),
    )
    try:
        stickers = bot.get_custom_emoji_stickers(list(dict.fromkeys(s[1] for s in samples)))
        actual_fallbacks = {str(s.custom_emoji_id): s.emoji for s in stickers
                            if getattr(s, "custom_emoji_id", None) and getattr(s, "emoji", None)}
    except Exception as exc:
        bot.send_message(message.chat.id, f"Could not look up emoji IDs: {escape(str(exc))}",
                         parse_mode="HTML", vanish_delay=None)
        return
    for fallback, emoji_id, label in samples:
        if emoji_id not in actual_fallbacks:
            bot.send_message(message.chat.id, f"{label}: ID {emoji_id} was not returned by Telegram.",
                             vanish_delay=None)
            continue
        try:
            bot.send_message(
                message.chat.id,
                f'<tg-emoji emoji-id="{emoji_id}">{escape(actual_fallbacks[emoji_id])}</tg-emoji> {escape(label)}',
                parse_mode="HTML", vanish_delay=None,
            )
        except Exception as exc:
            bot.send_message(message.chat.id, f"{label}: Telegram rejected the sample ({escape(str(exc))})",
                             parse_mode="HTML", vanish_delay=None)


@bot.message_handler(commands=['buy'])
def buy_handler(message):
    try:
        record_seen_user(message.from_user)
        user_id = getattr(message.from_user, 'id', None)
        chat_id = getattr(message.chat, 'id', None)
        print(f"[buy] chat={chat_id} user={user_id}")
        if not user_id or not chat_id:
            print("[buy] missing ids; aborting")
            return
        dismiss_previous(chat_id, user_id)
        show_all_channels(chat_id, user_id)
    except Exception as e:
        print(f"[buy] handler error: {e}")
        traceback.print_exc()
        try:
            bot.send_message(message.chat.id, "⚠️ Something went wrong. Please try again.")
        except Exception:
            pass

@bot.message_handler(commands=['myplans'])
def myplans_handler(message):
    user_id = message.from_user.id
    record_seen_user(message.from_user)
    subs = list(users_col.find({"user_id": user_id}))
    now = datetime.now().timestamp()

    markup = InlineKeyboardMarkup()
    lines = []
    for s in subs:
        ch = channels_col.find_one({"channel_id": s['channel_id']})
        ch_name = ch['name'] if ch else "Unknown Channel"
        if not ch:
            continue
        if s.get('lifetime'):
            lines.append(f"• *{ch_name}* — Lifetime access ♾️")
        else:
            remaining = s['expiry'] - now
            if remaining <= 0:
                continue
            if s.get('subscription_type') == 'free_trial':
                lines.append(f"• *{ch_name}* — Free Trial — expires in {format_time_left(remaining)}")
            else:
                lines.append(f"• *{ch_name}* — expires in {format_time_left(remaining)}")
        markup.add(InlineKeyboardButton(f"🔄 Renew — {ch_name}", callback_data=f"renew_{s['channel_id']}"))

    if not lines:
        markup.add(InlineKeyboardButton("😍 Browse Channels", callback_data="cart_browse"))
        markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
        markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
        send_command_reply(message, "🤷‍♂️ No active subscriptions right now.\n\nUse /buy to browse channels and grab one 🔥", reply_markup=markup)
        return

    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    send_command_reply(message, "╭━━━ 📋 𝙔𝙊𝙐𝙍 𝙋𝙇𝘼𝙉𝙎 ━━━╮\n\n" + "\n".join(lines) + "\n\n╰━━━━━━━━━━━━━━━━━━━━╯", reply_markup=markup, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('renew_'))
def cb_renew(call):
    """Renew button from /myplans — jumps straight to the plan picker for that channel."""
    record_seen_user(call.from_user)
    bot.answer_callback_query(call.id)
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError, IndexError):
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        edit_menu(call.message.chat.id, call.message.message_id,
                  "❌ This channel is no longer available.",
                  reply_markup=InlineKeyboardMarkup().add(InlineKeyboardButton("😍 𝗕𝗿𝗼𝘄𝘀𝗲 𝗖𝗵𝗮𝗻𝗻𝗲𝗹𝘀", callback_data="cart_browse")),
                  message_obj=call.message)
        return
    edit_plan_selection(call.message.chat.id, call.message.message_id, ch_data, call.from_user.id)

@bot.message_handler(commands=['users'])
def users_handler(message):
    """Admin-only /users command: displays a detailed list of all currently active
    subscribers from the database, including Telegram User ID, @username, first name,
    last name, subscribed plan/offer name, subscription start date, and expiry date/time."""
    if not message.from_user:
        return
    if not is_admin_user_id(message.from_user.id):
        send_command_reply(message, "⛔ *Access Denied.*\n\nThe `/users` command is restricted to configured bot administrators.", parse_mode="Markdown")
        return

    show_users_list(message.chat.id, user_id=message.from_user.id, message=message)


def show_users_list(chat_id, user_id=None, message=None, message_id=None, page=0, per_page=10):
    """Show active subscribers as a paginated inline-keyboard list for the /users command."""
    now_ts = datetime.now().timestamp()

    try:
        all_subs = list(users_col.find({}))
        active_subs = [s for s in all_subs if is_active_subscription(s, now_ts)]

        if not active_subs:
            text = "ℹ️ *No active subscribers found.*"
            markup = InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
                                                InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
            if message:
                send_command_reply(message, text, reply_markup=markup, parse_mode="Markdown")
            elif message_id:
                edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")
            else:
                bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")
            return

        channel_map = {ch['channel_id']: ch for ch in channels_col.find({})}
        bundle_map = {b['bundle_id']: b for b in offer_bundles_col.find({})}

        unique_user_ids = {s['user_id'] for s in active_subs if s.get('user_id')}
        unique_active_users = len(unique_user_ids)
        total_active_subs = len(active_subs)

        active_subs.sort(key=lambda s: (s.get('user_id', 0), str(s.get('channel_id', ''))))

        entries = []
        for idx, sub in enumerate(active_subs, 1):
            uid = sub.get('user_id')
            seen = seen_users_col.find_one({"user_id": uid}) or {}

            raw_fname = seen.get('first_name') or sub.get('first_name')
            first_name = escape_markdown(raw_fname) if raw_fname else "N/A"

            raw_lname = seen.get('last_name') or sub.get('last_name')
            last_name = escape_markdown(raw_lname) if raw_lname else "N/A"

            raw_username = seen.get('username') or sub.get('username')
            username = (
                f"[@{escape_markdown(raw_username)}](tg://user?id={uid})"
                if raw_username and uid else "N/A"
            )

            ch_id = sub.get('channel_id')
            ch_doc = channel_map.get(ch_id)
            if not ch_doc and ch_id is not None:
                try:
                    ch_doc = channels_col.find_one({"channel_id": int(ch_id)})
                except Exception:
                    pass
            ch_name = ch_doc.get('name') if ch_doc else (f"Channel {ch_id}" if ch_id else "General Access")

            sub_type = sub.get('subscription_type')
            if sub_type == 'bundle' and sub.get('bundle_id'):
                b_doc = bundle_map.get(sub.get('bundle_id')) or offer_bundles_col.find_one({"bundle_id": sub.get('bundle_id')})
                b_title = b_doc.get('title') if b_doc else 'Offer'
                plan_display = f"{b_title} ({ch_name})"
            elif sub_type == 'free_trial':
                plan_display = f"Free Trial ({ch_name})"
            else:
                plan_display = ch_name

            plan_display = escape_markdown(plan_display)

            start_dt = sub.get('start_date') or sub.get('created_at')
            if not start_dt:
                pay_doc = payments_col.find_one({"user_id": uid, "channel_id": ch_id}, sort=[("timestamp", -1)])
                if not pay_doc:
                    pay_doc = payments_col.find_one({"user_id": uid}, sort=[("timestamp", -1)])
                if pay_doc and pay_doc.get('timestamp'):
                    start_dt = pay_doc['timestamp']
                elif isinstance(sub.get('_id'), ObjectId):
                    start_dt = sub['_id'].generation_time

            if isinstance(start_dt, datetime):
                start_str = start_dt.strftime("%d %b %Y, %H:%M")
            elif isinstance(start_dt, (int, float)):
                start_str = datetime.fromtimestamp(start_dt).strftime("%d %b %Y, %H:%M")
            else:
                start_str = "N/A"

            if sub.get('lifetime'):
                expiry_str = "Lifetime ♾️"
            elif sub.get('expiry'):
                exp_dt = datetime.fromtimestamp(sub['expiry'])
                diff = sub['expiry'] - now_ts
                if diff > 0:
                    mins = int(diff // 60)
                    d, rem = divmod(mins, 1440)
                    h, m = divmod(rem, 60)
                    left = f"{d}d {h}h" if d else (f"{h}h {m}m" if h else f"{m}m")
                    expiry_str = f"{exp_dt.strftime('%d %b %Y, %H:%M')} (in {left})"
                else:
                    expiry_str = f"{exp_dt.strftime('%d %b %Y, %H:%M')} (Expired)"
            else:
                expiry_str = "N/A"

            name_header = f"{first_name} {last_name}" if last_name != "N/A" else first_name
            entry = (
                f"👤 *{idx}. {name_header}* ({username})\n"
                f"  • 🆔 *User ID:* `{uid}`\n"
                f"  • 📛 *First Name:* {first_name} | *Last Name:* {last_name}\n"
                f"  • 🏷 *Username:* {username}\n"
                f"  • 😍 *Plan/Offer:* {plan_display}\n"
                f"  • 📅 *Start Date:* {start_str}\n"
                f"  • ⏳ *Expiry:* {expiry_str}\n\n"
            )
            entries.append(entry)

        total = len(entries)
        start = page * per_page
        end = min(start + per_page, total)
        page_entries = entries[start:end]

        header = (
            f"👥 *Active Subscribers Report*\n"
            f"📊 *Total Active Users:* {unique_active_users}\n"
            f"📋 *Total Active Subscriptions:* {total_active_subs}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        ) if page == 0 else (
            f"👥 *Active Subscribers Report (Page {page + 1})*\n"
            f"📊 *Total Active Users:* {unique_active_users}\n"
            f"📋 *Total Active Subscriptions:* {total_active_subs}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        )

        text = header + "".join(page_entries)

        markup = InlineKeyboardMarkup()
        if total > per_page:
            markup.add(
                InlineKeyboardButton("⬅️ Prev", callback_data=f"userspage_{page-1}" if page > 0 else "noop"),
                InlineKeyboardButton("➡️ Next", callback_data=f"userspage_{page+1}" if end < total else "noop")
            )
        markup.add(InlineKeyboardButton("🗑 Remove Subscriber", callback_data="admin_removesubscriber"))
        markup.add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
                   InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

        if message_id:
            edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")
        elif message:
            send_command_reply(message, text, reply_markup=markup, parse_mode="Markdown")
        else:
            bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")

    except Exception as e:
        print(f"[users] error generating active subscribers report: {e}")
        traceback.print_exc()
        text = f"❌ An error occurred while fetching active subscribers: {e}"
        if message_id:
            edit_menu(chat_id, message_id, text, parse_mode=None)
        elif message:
            send_command_reply(message, text, parse_mode=None)
        else:
            bot.send_message(chat_id, text, parse_mode=None)


@bot.callback_query_handler(func=lambda call: call.data.startswith('userspage_'))
def cb_users_page(call):
    if not _require_admin(call):
        return
    page = int(call.data.split('_')[1])
    bot.answer_callback_query(call.id)
    show_users_list(call.message.chat.id, user_id=call.from_user.id, message_id=call.message.message_id, page=page)


@bot.message_handler(commands=['help'])
def help_handler(message):
    record_seen_user(message.from_user)
    contact_url = contact_admin_url()
    markup = InlineKeyboardMarkup()
    if contact_url:
        markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
    markup.add(InlineKeyboardButton("𝗛𝗼𝗺𝗲", callback_data="main_menu_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    send_command_reply(message,
        "╭━━━ ℹ️ 𝙃𝙊𝙒 𝙄𝙏 𝙒𝙊𝙍𝙆𝙎 ━━━╮\n\n"
        "1. Use /buy to see available channels\n"
        "2. Pick a channel and a plan\n"
        "3. Pay via UPI and tap 'I Have Paid'\n"
        "4. Send a screenshot of your receipt\n"
        "5. Wait for admin approval, then use your join link\n\n"
        "Use /myplans anytime to check your active subscriptions.\n\n"
        "╰━━━━━━━━━━━━━━━━━━━━╯",
        reply_markup=markup, parse_mode="Markdown")

# --- USER: BROWSE ALL CHANNELS ---

@bot.callback_query_handler(func=lambda call: call.data.startswith('browse_'))
def browse_channel(call):
    record_seen_user(call.from_user)
    ch_id = int(call.data.split('_')[1])
    ch_data = channels_col.find_one({"channel_id": ch_id})
    bot.answer_callback_query(call.id)
    if not ch_data:
        bot.send_message(call.message.chat.id, "❌ This channel is no longer available.")
        return
    if ch_data.get('is_free'):
        edit_free_group_join(call.message.chat.id, call.message.message_id, ch_data, call.from_user.id, message_obj=call.message)
    else:
        edit_plan_selection(call.message.chat.id, call.message.message_id, ch_data, call.from_user.id)

# --- ADMIN: CHANNEL LIST ---

@bot.message_handler(commands=['channels'], func=lambda m: is_admin_user_id(m.from_user.id))
def list_channels(message):
    show_channel_list(message.chat.id)

def show_channel_list(chat_id, message_id=None):
    admin_user_id = current_admin_id()
    markup = InlineKeyboardMarkup()
    # Keep channel ordering easy to find from the /channels screen.
    markup.add(InlineKeyboardButton("🔀 Reorder Channels", callback_data="chorder_menu"))
    # Use the same persisted ordering as the reorder screen and user browse list.
    channels = get_sorted_channels(ADMIN_ID)
    recent_channel_ids = recently_added_channel_ids(ADMIN_ID)
    count = 0
    channel_buttons = []
    for idx, ch in enumerate(channels, start=1):
        tags = channel_status_tags(ch, recent_channel_ids)
        label = f"{idx}. {ch['name']}"
        if tags:
            label += f"   {tags}"
        channel_buttons.append(InlineKeyboardButton(label, callback_data=f"manage_{ch['channel_id']}"))
        count += 1
    _add_channel_buttons(markup, channel_buttons)

    markup.add(InlineKeyboardButton("➕ Add New Channel", callback_data="add_new"))
    markup.add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    text = "No channels found. Add one below 👇" if count == 0 else "Your Managed Channels:"
    if message_id:
        # Reached by tapping a button (e.g. Back, or after deleting a channel) -> auto-vanish
        edit_menu(chat_id, message_id, text, reply_markup=markup)
    else:
        # Direct /channels command: animate out previous, send new, schedule vanish
        dismiss_previous(chat_id, admin_user_id)
        reply = bot.send_message(chat_id, text, reply_markup=markup)
        schedule_delete(chat_id, reply.message_id, COMMAND_VANISH_SECONDS)
        track_msg(admin_user_id, reply)

@bot.callback_query_handler(func=lambda call: call.data == "back_channels")
def cb_back_channels(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    show_channel_list(call.message.chat.id, call.message.message_id)


def show_admin_dashboard(chat_id, message_id=None):
    now_ts = time.time()
    active = users_col.count_documents({'$or': [{'lifetime': True}, {'expiry': {'$gt': now_ts}}]})
    expiring_24h = users_col.count_documents({
        'expiry': {'$gt': now_ts, '$lte': now_ts + 24 * 3600}, 'lifetime': {'$ne': True}
    })
    channel_count = channels_col.count_documents({'admin_id': ADMIN_ID})
    pending_count = (pending_checkouts_col.count_documents({}) +
                     pending_offer_bundle_checkouts_col.count_documents({}))
    counters = counters_col.find_one({'_id': 'stats'}) or {}
    month_start = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_revenue = sum(int(p.get('amount', 0) or 0) for p in payments_col.find({'timestamp': {'$gte': month_start}}))
    text = (
        "👑 <b>Admin Dashboard</b>\n\n"
        f"📚 Channels: <b>{channel_count}</b>\n"
        f"👥 Active subscriptions: <b>{active}</b>\n"
        f"⏰ Expiring in 24 hours: <b>{expiring_24h}</b>\n"
        f"⏳ Pending payments: <b>{pending_count}</b>\n"
        f"🧾 Total sales: <b>{int(counters.get('total_sales', 0) or 0)}</b>\n"
        f"💰 Lifetime revenue: <b>₹{int(counters.get('total_revenue', 0) or 0)}</b>\n"
        f"📅 This month's revenue: <b>₹{month_revenue}</b>\n\n"
        "Expiry reminders are sent 7 days, 24 hours, and 1 hour before access ends."
    )
    markup = InlineKeyboardMarkup()
    markup.row(
        InlineKeyboardButton("👥 Subscribers", callback_data="admin_subscribers"),
        InlineKeyboardButton("⏳ Pending Payments", callback_data="admin_pending"),
    )
    markup.add(InlineKeyboardButton("🏠 Admin Panel", callback_data="admin_home"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode='HTML', delay=None)
    else:
        bot.send_message(chat_id, text, reply_markup=markup, parse_mode='HTML', vanish_delay=None)

# --- ADMIN: ADD NEW CHANNEL ---

@bot.message_handler(commands=['add'], func=lambda m: m.chat.type == 'private' and m.from_user and is_admin_user_id(m.from_user.id))
def add_channel_start(message):
    _prompt_add_channel(message.chat.id)

@bot.callback_query_handler(func=lambda call: call.data == "add_new")
def cb_add_new(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    # This prompt accepts a forward, a numeric chat ID, or a public @username.
    msg = _prompt_add_channel(call.message.chat.id)


def _prompt_add_channel(chat_id):
    msg = bot.send_message(
        chat_id,
        "Add a group or channel in either way:\n"
        "• Forward a message from it\n"
        "• Send its chat ID (usually starts with -100) or public @username\n\n"
        "The bot can be added as an admin afterward. If it cannot access a numeric ID yet, "
        "the ID will be used as the temporary channel name. Send /cancel to stop.",
        vanish_delay=None,
    )
    bot.register_next_step_handler(msg, get_plans)
    return msg
    bot.register_next_step_handler(msg, get_plans)

def _forwarded_source_chat(message):
    """Return the source group/channel when Telegram includes it in the forward metadata."""
    chat = getattr(message, 'forward_from_chat', None)
    if chat and getattr(chat, 'id', None):
        return chat

    origin = getattr(message, 'forward_origin', None)
    if origin:
        chat = getattr(origin, 'chat', None) or getattr(origin, 'sender_chat', None)
        if chat and getattr(chat, 'id', None):
            return chat
    return None


def get_plans(message):
    raw_input = (getattr(message, 'text', None) or '').strip()
    if raw_input.lower() in ('/cancel', 'cancel'):
        send_admin_reply("✅ Adding the group/channel was cancelled.")
        return

    source_chat = _forwarded_source_chat(message)
    if source_chat:
        ch_id = int(source_chat.id)
        ch_name = getattr(source_chat, 'title', None) or getattr(source_chat, 'username', None) or str(ch_id)
    else:
        if not raw_input:
            msg = send_prompt(ADMIN_ID,
                "❌ Send a forwarded message, a chat ID such as `-1001234567890`, or a public `@username`.",
                parse_mode="Markdown")
            bot.register_next_step_handler(msg, get_plans)
            return
        identifier = raw_input.split()[0]
        if identifier.startswith('@'):
            lookup_id = identifier
        else:
            try:
                lookup_id = int(identifier)
            except ValueError:
                msg = send_prompt(ADMIN_ID,
                    "❌ I couldn't read that. Send a forwarded message, a numeric chat ID, or a public `@username`.",
                    parse_mode="Markdown")
                bot.register_next_step_handler(msg, get_plans)
                return

        try:
            source_chat = bot.get_chat(lookup_id)
            chat_type = getattr(source_chat, 'type', None)
            if chat_type not in ('group', 'supergroup', 'channel'):
                raise ValueError("That ID is not a group or channel.")
            ch_id = int(source_chat.id)
            ch_name = (getattr(source_chat, 'title', None) or
                       getattr(source_chat, 'username', None) or str(ch_id))
        except ValueError as e:
            msg = send_prompt(ADMIN_ID, f"❌ {e} Send a group/channel ID or public @username, or /cancel.")
            bot.register_next_step_handler(msg, get_plans)
            return
        except Exception as e:
            if isinstance(lookup_id, int) and lookup_id < 0:
                ch_id = lookup_id
                ch_name = str(ch_id)
                print(f"[add_channel] Could not resolve {ch_id} yet; saving with ID as name: {e}")
            else:
                msg = send_prompt(ADMIN_ID,
                    "❌ I couldn't access that @username. Check it and try again, or send the numeric chat ID."
                )
                bot.register_next_step_handler(msg, get_plans)
                return

    msg = send_prompt(ADMIN_ID,
        f"Chat detected: *{escape_markdown(ch_name)}*\n"
        f"Chat ID: `{ch_id}`\n\n"
        "Is this a free group? Reply `yes` or `no`.\n"
        "Send /cancel to stop.", parse_mode="Markdown")
    bot.register_next_step_handler(msg, _save_channel_free_choice, ch_id, ch_name)


def _save_channel_free_choice(message, ch_id, ch_name):
    choice = (getattr(message, "text", None) or "").strip().lower()
    if choice in ("/cancel", "cancel"):
        send_admin_reply("✅ Adding the group/channel was cancelled.")
        return
    if choice in ("yes", "y", "free"):
        _save_channel_definition(ch_id, ch_name, {}, is_free=True)
        return
    if choice not in ("no", "n", "paid", "premium"):
        prompt = send_prompt(ADMIN_ID, "Reply `yes` for a free group or `no` for a premium group. Send /cancel to stop.", parse_mode="Markdown")
        bot.register_next_step_handler(prompt, _save_channel_free_choice, ch_id, ch_name)
        return

    prompt = send_prompt(ADMIN_ID,
        "Enter plans in format (Days:Hours:Mins:Price):\n`D:H:M:Price, D:H:M:Price`\n\n"
        "Example: `1:0:0:99, 0:2:30:49`\n"
        "For a permanent plan, use `lifetime:Price`, for example `lifetime:999`.\n\n"
        "Send /cancel to stop.", parse_mode="Markdown")
    bot.register_next_step_handler(prompt, finalize_channel, ch_id, ch_name)


def _save_channel_definition(ch_id, ch_name, plans_dict, is_free):
    try:
        existing_max = list(channels_col.find({"admin_id": ADMIN_ID}).sort("order", -1).limit(1))
        next_order = (existing_max[0].get('order', 0) + 1) if existing_max else 1
        existing_channel = channels_col.find_one({"channel_id": ch_id}, {"_id": 1, "plans": 1})
        is_new_channel = existing_channel is None
        if not existing_channel:
            channels_col.update_many(
                {"admin_id": ADMIN_ID, "manual_new": True},
                {"$unset": {"manual_new": ""}},
            )
        channel_fields = {
            "name": ch_name,
            "is_free": bool(is_free),
            "admin_id": ADMIN_ID,
            "order": next_order,
        }
        if is_free:
            # Retain any previously configured paid plans if an existing channel
            # is being reclassified as free. New free groups have no paid plans.
            channel_fields["plans"] = (existing_channel or {}).get("plans", {})
        else:
            channel_fields["plans"] = plans_dict
        if is_new_channel:
            channel_fields.update({
                "new_channel_announcement_status": "pending",
                "new_channel_trial_setup_done": bool(is_free),
            })
        channels_col.update_one(
            {"channel_id": ch_id},
            {
                "$set": channel_fields,
                "$setOnInsert": {"created_at": datetime.now()},
            },
            upsert=True,
        )
        bot_username = bot.get_me().username
        saved_label = "Free group" if is_free else "Plans"
        send_admin_reply(
            f"✅ {saved_label} saved for *{escape_markdown(ch_name)}*!\n"
            f"Chat ID: `{ch_id}`\n\n"
            f"Invite Link:\n`https://t.me/{bot_username}?start={ch_id}`",
            parse_mode="Markdown",
        )

        preview_prompt = send_prompt(ADMIN_ID,
            "🖼 *Optional preview:* Send photos/videos together as an album or one at a time. "
            "When finished, send *Done* (or /done).\n\n"
            "All sent media will be combined into one preview. Send /skip to continue without a preview.", parse_mode="Markdown")
        _begin_channel_preview_upload(preview_prompt, ch_id, True)
    except Exception as e:
        print(f"[add_channel] could not save {ch_id}: {e}", flush=True)
        send_admin_reply("❌ Couldn't save this group/channel. Check its details and try /add again.")


def finalize_channel(message, ch_id, ch_name):
    if message.text and message.text.strip().lower() in ('/cancel', 'cancel'):
        send_admin_reply("✅ Adding the group/channel was cancelled.")
        return
    try:
        raw_plans = message.text.split(',')
        plans_dict = {}
        for p in raw_plans:
            total_minutes, price = parse_duration_and_price(p)
            plans_dict[total_minutes] = price
        if not plans_dict:
            raise ValueError
        _save_channel_definition(ch_id, ch_name, plans_dict, is_free=False)
    except Exception:
        send_admin_reply("❌ Invalid format. Please use `Days:Hours:Mins:Price` or `lifetime:Price`, comma-separated. Use /add to retry.")

_preview_uploads = {}
_preview_drafts = {}
_preview_editor_indices = {}
_preview_editor_album_ids = {}
_preview_upload_sessions = {}
_preview_upload_lock = RLock()
# Wait briefly after Done so concurrently-dispatched album item updates can finish.
PREVIEW_DONE_SETTLE_SECONDS = 1.0


def _preview_upload_entry(message):
    if message.photo:
        return {'type': 'photo', 'file_id': message.photo[-1].file_id}
    if message.video:
        return {'type': 'video', 'file_id': message.video.file_id}
    document = getattr(message, 'document', None)
    mime_type = str(getattr(document, 'mime_type', '') or '').lower() if document else ''
    if document and (mime_type.startswith('image/') or mime_type.startswith('video/')):
        return {
            'type': 'document',
            'file_id': document.file_id,
            'mime_type': mime_type,
            'file_name': getattr(document, 'file_name', None),
        }
    return None


def _prompt_channel_description(ch_id):
    msg = send_prompt(ADMIN_ID,
        "📝 *Optional:* Send a short description or 'about' caption for your channel.\n\n"
        "This text will be shown to users when browsing this channel's plans.\n\n"
        "Send the text now, or type /skip to finish without one.", parse_mode="Markdown")
    bot.register_next_step_handler(msg, save_channel_description, ch_id)


def _begin_channel_preview_upload(prompt_message, ch_id, is_initial=False):
    """Arm a chat-scoped upload listener so every album update is collected."""
    with _preview_upload_lock:
        old_state = _preview_uploads.pop(ch_id, None)
        if old_state and old_state.get('timer'):
            old_state['timer'].cancel()
    _preview_upload_sessions[current_admin_id()] = {
        'ch_id': ch_id,
        'is_initial': is_initial,
        'prompt_message_id': getattr(prompt_message, 'message_id', None),
    }


def _is_channel_preview_upload_message(message):
    if not getattr(message, 'from_user', None) or not is_admin_user_id(message.from_user.id):
        return False
    session = _preview_upload_sessions.get(message.chat.id)
    if not session:
        return False
    text = getattr(message, 'text', None)
    return not (text and text.strip().startswith('/') and text.strip().lower() not in ('/skip', '/done'))


@bot.message_handler(content_types=['text', 'photo', 'video', 'document'], func=_is_channel_preview_upload_message)
def handle_channel_preview_upload_message(message):
    session = _preview_upload_sessions.get(message.chat.id)
    if session:
        save_channel_screenshot(message, session['ch_id'], session.get('is_initial', False))


def _finish_channel_preview_upload(ch_id, media_items, is_initial, admin_user_id=None):
    print(f"PREVIEW_UPLOAD_COMPLETE channel={ch_id} items={len(media_items)} initial={is_initial}", flush=True)
    _preview_drafts[ch_id] = {'items': list(media_items), 'is_initial': is_initial}
    _preview_editor_indices[ch_id] = 0
    _render_preview_editor(ch_id, admin_user_id or current_admin_id(), is_draft=True)


def _finalize_channel_preview_upload(ch_id):
    with _preview_upload_lock:
        state = _preview_uploads.pop(ch_id, None)
        if not state:
            return
        if state.get('timer'):
            state['timer'].cancel()
        items = [entry for _, entry in sorted(state['items'], key=lambda pair: pair[0])]
        is_initial = state['is_initial']
        admin_user_id = state.get('admin_user_id') or ADMIN_ID
        if items:
            session = _preview_upload_sessions.get(admin_user_id)
            if session and session.get('ch_id') == ch_id:
                _preview_upload_sessions.pop(admin_user_id, None)
    if not items:
        if admin_user_id:
            msg = bot.send_message(admin_user_id, "No preview media received yet. Send photo/video items, then send Done.")
            schedule_delete(admin_user_id, msg.message_id, ADMIN_REPLY_VANISH_SECONDS)
        return
    _finish_channel_preview_upload(ch_id, items, is_initial, admin_user_id=admin_user_id)


def _schedule_channel_preview_finalize(ch_id, is_initial, admin_user_id):
    with _preview_upload_lock:
        state = _preview_uploads.setdefault(ch_id, {
            'items': [], 'seen_message_ids': set(), 'is_initial': is_initial,
            'admin_user_id': admin_user_id, 'timer': None,
        })
        state['is_initial'] = is_initial
        state['admin_user_id'] = admin_user_id
        if state.get('timer'):
            state['timer'].cancel()
        timer = Timer(PREVIEW_DONE_SETTLE_SECONDS, _finalize_channel_preview_upload, args=(ch_id,))
        timer.daemon = True
        state['timer'] = timer
    timer.start()


def save_channel_screenshot(message, ch_id, is_initial=False):
    """Collect individual media and Telegram album parts until the admin sends Done."""
    text = (message.text or '').strip().lower() if message.text else ''
    admin_user_id = message.chat.id
    if text in ('done', '/done'):
        _schedule_channel_preview_finalize(ch_id, is_initial, admin_user_id)
        send_admin_reply("✅ Got it. Preparing all preview media together...")
        return
    if text in ('/skip', 'skip'):
        with _preview_upload_lock:
            state = _preview_uploads.pop(ch_id, None)
            _preview_upload_sessions.pop(admin_user_id, None)
            if state and state.get('timer'):
                state['timer'].cancel()
        channels_col.update_one({"channel_id": ch_id}, {"$unset": {"screenshot_file_id": "", "preview_media": ""}})
        if is_initial:
            _prompt_channel_description(ch_id)
        else:
            send_admin_reply("✅ Preview media removed.")
        return

    entry = _preview_upload_entry(message)
    if not entry:
        send_prompt(ADMIN_ID,
            "❌ Send a photo or video. For the best quality, send it as a file/document. Send Done when you've sent all preview media, or /skip to remove it.")
        return

    group_id = getattr(message, 'media_group_id', None)
    with _preview_upload_lock:
        state = _preview_uploads.setdefault(ch_id, {
            'items': [], 'seen_message_ids': set(), 'is_initial': is_initial,
            'admin_user_id': admin_user_id, 'timer': None,
        })
        state['admin_user_id'] = admin_user_id
        message_id = getattr(message, 'message_id', None)
        if len(state['items']) >= 10 and message_id not in state['seen_message_ids']:
            send_admin_reply("Telegram albums support up to 10 preview items. Send Done to review the first 10.")
            return
        if message_id not in state['seen_message_ids']:
            state['items'].append((message_id or 0, entry))
            if message_id is not None:
                state['seen_message_ids'].add(message_id)
        item_count = len(state['items'])
    print(
        f"PREVIEW_MEDIA_RECEIVED channel={ch_id} group={group_id or '-'} "
        f"type={entry['type']} total={item_count}",
        flush=True,
    )


def _clear_preview_editor_album(ch_id):
    for chat_id, message_id in _preview_editor_album_ids.pop(ch_id, []):
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass


def _render_preview_editor(ch_id, chat_id, is_draft=True, message_id=None):
    draft = _preview_drafts.get(ch_id) if is_draft else None
    ch_data = channels_col.find_one({'channel_id': ch_id}) or {}
    items = draft['items'] if draft is not None else _channel_preview_media(ch_data)
    _clear_preview_editor_album(ch_id)
    markup = InlineKeyboardMarkup(row_width=3)
    if items:
        index = min(_preview_editor_indices.get(ch_id, 0), len(items) - 1)
        _preview_editor_indices[ch_id] = index
        if len(items) > 1:
            markup.row(
                InlineKeyboardButton(f"◀️ Prev ({index + 1}/{len(items)})", callback_data=f"pvedprev_{ch_id}"),
                InlineKeyboardButton("Next ▶️", callback_data=f"pvednext_{ch_id}"),
            )
        reorder_controls = []
        if index > 0:
            reorder_controls.append(InlineKeyboardButton("⬆️ Move earlier", callback_data=f"pvup_{ch_id}_{index}"))
        reorder_controls.append(InlineKeyboardButton(f"🗑 Remove ({items[index]['type']})", callback_data=f"pvremove_{ch_id}_{index}"))
        if index < len(items) - 1:
            reorder_controls.append(InlineKeyboardButton("⬇️ Move later", callback_data=f"pvdown_{ch_id}_{index}"))
        markup.row(*reorder_controls)
    markup.row(
        InlineKeyboardButton("💾 Save Preview", callback_data=f"pvsave_{ch_id}"),
        InlineKeyboardButton("Cancel", callback_data=f"pvcancel_{ch_id}"),
    )
    mode = "Draft preview" if draft is not None else "Saved preview"
    text = (f"🖼 <b>{mode}: {escape(ch_data.get('name', str(ch_id)))}</b>\n"
            f"{f'Item {_preview_editor_indices.get(ch_id, 0) + 1}/{len(items)}' if items else 'No media items'}. "
            "Use Previous/Next to review; move or remove the current item, then save.")

    # Use one native media message at a time so the original quality is retained
    # and navigation/edit buttons remain attached to its preview.
    if message_id:
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass

    album_ids = []
    try:
        if items:
            item = items[_preview_editor_indices.get(ch_id, 0)]
            preview_msg = _send_preview_media(
                chat_id, item, text, reply_markup=markup, parse_mode='HTML',
            )
        else:
            preview_msg = bot.send_message(
                chat_id, text, reply_markup=markup, parse_mode='HTML', vanish_delay=None,
            )
        album_ids.append((chat_id, preview_msg.message_id))
    except Exception as e:
        print(f"[preview_editor] preview/control send failed for {ch_id}: {e}", flush=True)
        send_admin_reply("⚠️ Couldn't display preview controls. Please reopen Manage Preview.")
    _preview_editor_album_ids[ch_id] = album_ids


@bot.callback_query_handler(func=lambda call: call.data.startswith(('pvmanage_', 'pvsave_', 'pvcancel_', 'pvup_', 'pvdown_', 'pvremove_', 'pvedprev_', 'pvednext_')))
def preview_editor_action(call):
    if not _require_admin(call):
        return
    action, *parts = call.data.split('_')
    try:
        ch_id = int(parts[0])
    except (ValueError, IndexError):
        bot.answer_callback_query(call.id, "Invalid preview action.")
        return
    if action == 'pvmanage':
        ch_data = channels_col.find_one({'channel_id': ch_id})
        if not ch_data:
            bot.answer_callback_query(call.id, "Channel not found.")
            return
        _preview_drafts[ch_id] = {'items': _channel_preview_media(ch_data), 'is_initial': False}
        _preview_editor_indices[ch_id] = 0
        bot.answer_callback_query(call.id)
        _render_preview_editor(ch_id, call.message.chat.id, is_draft=True, message_id=call.message.message_id)
        return
    draft = _preview_drafts.get(ch_id)
    if not draft:
        bot.answer_callback_query(call.id, "Preview edit expired. Open Manage Preview again.")
        return
    if action in ('pvedprev', 'pvednext'):
        count = len(draft['items'])
        if count < 2:
            bot.answer_callback_query(call.id, "Only one preview item is available.")
            return
        current = _preview_editor_indices.get(ch_id, 0)
        _preview_editor_indices[ch_id] = (current - 1 if action == 'pvedprev' else current + 1) % count
        bot.answer_callback_query(call.id)
        _render_preview_editor(ch_id, call.message.chat.id, is_draft=True, message_id=call.message.message_id)
        return
    if action == 'pvcancel':
        _preview_drafts.pop(ch_id, None)
        _preview_editor_indices.pop(ch_id, None)
        _clear_preview_editor_album(ch_id)
        bot.answer_callback_query(call.id, "Preview changes discarded.")
        if draft.get('is_initial'):
            _prompt_channel_description(ch_id)
        else:
            show_channel_list(call.message.chat.id)
        return
    if action == 'pvsave':
        items = draft['items']
        if items:
            first_photo = next((item['file_id'] for item in items if item['type'] == 'photo'), None)
            channels_col.update_one({'channel_id': ch_id}, {'$set': {
                'preview_media': items, 'screenshot_file_id': first_photo,
            }})
        else:
            channels_col.update_one({'channel_id': ch_id}, {'$unset': {'preview_media': '', 'screenshot_file_id': ''}})
        _preview_drafts.pop(ch_id, None)
        _preview_editor_indices.pop(ch_id, None)
        _clear_preview_editor_album(ch_id)
        bot.answer_callback_query(call.id, "Preview saved.")
        if draft.get('is_initial'):
            _prompt_channel_description(ch_id)
        else:
            show_channel_list(call.message.chat.id)
        return
    try:
        idx = int(parts[1])
        items = draft['items']
        if idx < 0 or idx >= len(items):
            raise ValueError
        if action == 'pvremove':
            items.pop(idx)
            _preview_editor_indices[ch_id] = min(idx, max(len(items) - 1, 0))
        else:
            swap = idx - 1 if action == 'pvup' else idx + 1
            if 0 <= swap < len(items):
                items[idx], items[swap] = items[swap], items[idx]
                _preview_editor_indices[ch_id] = swap
        bot.answer_callback_query(call.id)
        _render_preview_editor(ch_id, call.message.chat.id, is_draft=True, message_id=call.message.message_id)
    except (ValueError, IndexError):
        bot.answer_callback_query(call.id, "That preview item is no longer available.")

def save_channel_description(message, ch_id):
    if message.text and message.text.strip().lower() in ('/skip', 'skip'):
        channels_col.update_one({"channel_id": ch_id}, {"$unset": {"description": ""}})
        _continue_channel_add_setup(ch_id)
        return

    if not message.text:
        msg = send_prompt(ADMIN_ID, "❌ Please send text for the channel description, or type /skip to finish without one.")
        bot.register_next_step_handler(msg, save_channel_description, ch_id)
        return

    description = message.text.strip()
    channels_col.update_one({"channel_id": ch_id}, {"$set": {"description": description}})
    _continue_channel_add_setup(ch_id)


def _continue_channel_add_setup(ch_id):
    channel = channels_col.find_one({"channel_id": int(ch_id)})
    if not channel:
        send_admin_reply("❌ Channel could not be found after saving.")
        return
    if channel.get("new_channel_announcement_status") == "pending":
        if channel.get("new_channel_trial_setup_done"):
            _prompt_new_channel_announcement_title(ch_id)
        else:
            prompt = send_prompt(
                ADMIN_ID,
                "🎁 Optional free trial for this new channel. Send `lifetime` or a duration as `Days:Hours:Mins` (for example `3:0:0`). Type /skip for no trial.",
                parse_mode="Markdown",
            )
            bot.register_next_step_handler(prompt, _save_initial_channel_trial, int(ch_id))
        return
    send_admin_reply("✅ Channel saved.")


def _save_initial_channel_trial(message, ch_id):
    raw = (getattr(message, "text", None) or "").strip()
    if raw.lower() in ("/skip", "skip", "/cancel", "cancel"):
        channels_col.update_one(
            {"channel_id": int(ch_id), "new_channel_announcement_status": "pending"},
            {"$set": {"new_channel_trial_setup_done": True}},
        )
        _prompt_new_channel_announcement_title(ch_id)
        return
    try:
        duration = parse_duration_only(raw)
    except Exception:
        prompt = send_prompt(
            ADMIN_ID,
            "❌ Invalid trial duration. Send `lifetime` or `Days:Hours:Mins` such as `3:0:0`, or type /skip for no trial.",
            parse_mode="Markdown",
        )
        bot.register_next_step_handler(prompt, _save_initial_channel_trial, int(ch_id))
        return

    channel = channels_col.find_one({"channel_id": int(ch_id), "new_channel_announcement_status": "pending"})
    if not channel:
        send_admin_reply("❌ This channel setup is no longer pending.")
        return
    trial_id = channel.get("new_channel_trial_id") or secrets.token_hex(4)
    now = datetime.now()
    try:
        channels_col.update_one(
            {"_id": channel["_id"], "new_channel_announcement_status": "pending"},
            {"$set": {"new_channel_trial_id": trial_id}},
        )
        free_trials_col.update_one(
            {"trial_id": trial_id},
            {
                "$set": {
                    "channel_id": int(ch_id), "name": _free_trial_display_name(duration),
                    "duration_minutes": "lifetime" if duration == "lifetime" else int(duration),
                    "enabled": True, "updated_at": now,
                },
                "$setOnInsert": {"trial_id": trial_id, "created_at": now},
            },
            upsert=True,
        )
        channels_col.update_one(
            {"_id": channel["_id"], "new_channel_announcement_status": "pending"},
            {"$set": {"new_channel_trial_setup_done": True}},
        )
    except Exception as e:
        print(f"[new_channel] could not save free trial for {ch_id}: {e}", flush=True)
        prompt = send_prompt(
            ADMIN_ID,
            "❌ I couldn't save that free trial. Send the duration again, or type /skip to finish without a trial.",
        )
        bot.register_next_step_handler(prompt, _save_initial_channel_trial, int(ch_id))
        return
    _prompt_new_channel_announcement_title(ch_id)


def _prompt_new_channel_announcement_title(ch_id):
    prompt = send_prompt(
        ADMIN_ID,
        "📣 Send a custom announcement heading, such as This group is back!\n"
        "Send /skip to use the default heading. The group name and Join button will be added automatically.",
    )
    bot.register_next_step_handler(prompt, _save_new_channel_announcement_title, int(ch_id))


def _save_new_channel_announcement_title(message, ch_id):
    raw = (getattr(message, "text", None) or "").strip()
    if raw.lower() in ("/skip", "skip", "/cancel", "cancel"):
        title = None
    elif not raw or len(raw) > 200:
        prompt = send_prompt(ADMIN_ID, "Send a heading of up to 200 characters, or /skip for the default.")
        bot.register_next_step_handler(prompt, _save_new_channel_announcement_title, int(ch_id))
        return
    else:
        title = raw
    update = ({"$set": {"new_channel_announcement_title": title}} if title
              else {"$unset": {"new_channel_announcement_title": ""}})
    result = channels_col.update_one(
        {"channel_id": int(ch_id), "new_channel_announcement_status": "pending"}, update
    )
    if result.matched_count:
        _announce_new_channel_to_users(ch_id)
    else:
        send_admin_reply("This channel announcement is no longer pending.")


def _new_channel_announcement_title(channel):
    custom = channel.get("new_channel_announcement_title")
    if custom:
        return escape(_minimal_message_text(custom))
    return "🆓 Free group added" if channel.get("is_free") else "🆕 New group added to the bot"


def _build_new_channel_announcement(channel, trials):
    name = escape(_minimal_message_text(channel.get("name") or "New group/channel"))
    title = _new_channel_announcement_title(channel)
    lines = [title, "", f"Group Name : <b>{name}</b>"]
    if trials:
        lines.append("")
        lines.extend(f"🎁 Explore free trial: {format_label(trial.get('duration_minutes'))}" for trial in trials)
    return "\n".join(lines)


def _send_new_channel_announcement(chat_id, channel, text, markup, media=None):
    if media:
        try:
            _send_preview_media(chat_id, media, text, reply_markup=markup, parse_mode='HTML')
            return True
        except Exception as e:
            print(f"[new_channel] preview send failed for user {chat_id}, retrying text-only: {e}", flush=True)
    bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML", vanish_delay=None)
    return True


def _build_group_new_channel_markup(channel, bot_username):
    """Link group readers into the bot's private flow rather than editing a shared post."""
    markup = InlineKeyboardMarkup()
    if bot_username:
        channel_id = int(channel["channel_id"])
        label = "Join Now" if channel.get("is_free") else "Join"
        markup.add(InlineKeyboardButton(
            label,
            url=f"https://t.me/{bot_username}?start={channel_id}",
            style="success",
        ))
    return markup


def _tracked_group_announcement_targets(bot_user_id):
    """Return active group chats where Telegram confirms the bot can still post."""
    targets = {}
    try:
        tracked = tracked_chats_col.find({
            "active": True,
            "type": {"$in": ["group", "supergroup"]},
        })
        for doc in tracked:
            try:
                chat_id = int(doc.get("chat_id"))
            except (TypeError, ValueError):
                continue
            if chat_id in targets:
                continue
            try:
                member = bot.get_chat_member(chat_id, int(bot_user_id))
                status = getattr(member, "status", "")
                can_post = status in ("creator", "administrator", "member")
                if status == "restricted":
                    can_post = bool(
                        getattr(member, "is_member", False)
                        and getattr(member, "can_send_messages", False)
                    )
                if can_post:
                    targets[chat_id] = doc.get("title") or str(chat_id)
                elif status in ("left", "kicked"):
                    untrack_chat(chat_id)
            except telebot.apihelper.ApiTelegramException as e:
                if _is_definitive_chat_access_error(e):
                    untrack_chat(chat_id)
                else:
                    print(f"[new_channel] couldn't verify group {chat_id}: {e}", flush=True)
            except Exception as e:
                print(f"[new_channel] couldn't verify group {chat_id}: {e}", flush=True)
    except Exception as e:
        print(f"[new_channel] couldn't load tracked announcement groups: {e}", flush=True)
    return targets


def _announce_new_channel_to_users(ch_id):
    """Queue a potentially large announcement so bot updates stay responsive."""
    Thread(
        target=_announce_new_channel_to_users_worker,
        args=(int(ch_id),),
        daemon=True,
    ).start()
    send_admin_reply("📣 New-channel announcement queued. I’ll send a delivery summary when it finishes.")


def _announce_new_channel_to_users_worker(ch_id):
    try:
        _announce_new_channel_to_users_worker_inner(ch_id)
    except Exception as e:
        print(f"[new_channel] announcement worker failed for {ch_id}: {e}", flush=True)
        channels_col.update_one(
            {"channel_id": int(ch_id), "new_channel_announcement_status": "sending"},
            {"$set": {"new_channel_announcement_status": "pending"},
             "$unset": {"new_channel_announcement_claim": ""}},
        )
        send_admin_reply(f"❌ The new-channel announcement stopped unexpectedly: {e}")


def _announce_new_channel_to_users_worker_inner(ch_id):
    channel = channels_col.find_one({"channel_id": int(ch_id), "new_channel_announcement_status": "pending"})
    if not channel:
        return
    claim_token = secrets.token_hex(8)
    claim = channels_col.update_one(
        {"_id": channel["_id"], "new_channel_announcement_status": "pending"},
        {"$set": {
            "new_channel_announcement_status": "sending",
            "new_channel_announcement_claim": claim_token,
            "new_channel_announcement_started_at": datetime.now(),
        }},
    )
    if not claim.modified_count:
        return

    trials = list(free_trials_col.find({"channel_id": int(ch_id), "enabled": True}).sort("created_at", 1))
    text = _build_new_channel_announcement(channel, trials)
    if len(text) > 900:
        title = _new_channel_announcement_title(channel)
        name = escape(_minimal_message_text(channel.get("name") or "New group/channel"))
        trial = trials[0] if trials else None
        trial_text = f"\n\n🎁 Explore free trial: {format_label(trial.get('duration_minutes'))}" if trial else ""
        text = f"{title}\n\nGroup Name : <b>{name}</b>{trial_text}"
    markup = InlineKeyboardMarkup().add(
        InlineKeyboardButton(
            "Join Now" if channel.get("is_free") else "Join",
            callback_data=f"browse_{int(ch_id)}",
            style="success",
        )
    )
    previews = _channel_preview_media(channel)
    preview = previews[0] if previews else None

    try:
        raw_user_ids = seen_users_col.distinct("user_id")
    except Exception as e:
        channels_col.update_one(
            {"_id": channel["_id"], "new_channel_announcement_claim": claim_token},
            {"$set": {"new_channel_announcement_status": "pending"},
             "$unset": {"new_channel_announcement_claim": ""}},
        )
        send_admin_reply(f"❌ Couldn't load users for the new-channel announcement: {e}")
        return

    user_ids = set()
    for raw_user_id in raw_user_ids:
        try:
            user_id = int(raw_user_id)
            if user_id > 0:
                user_ids.add(user_id)
        except (TypeError, ValueError):
            continue

    sent = failed = 0
    failures = []
    for user_id in sorted(user_ids):
        attempts = 0
        while attempts < 3:
            attempts += 1
            try:
                _send_new_channel_announcement(user_id, channel, text, markup, preview)
                sent += 1
                break
            except telebot.apihelper.ApiTelegramException as e:
                if e.error_code == 429 and attempts < 3:
                    _sleep_retry_after(e)
                    continue
                failed += 1
                if len(failures) < 5:
                    failures.append(f"{user_id}: {e}")
                break
            except Exception as e:
                failed += 1
                if len(failures) < 5:
                    failures.append(f"{user_id}: {e}")
                break

    private_sent = sent
    private_failed = failed
    group_sent = group_failed = 0
    try:
        bot_identity = bot.get_me()
        group_targets = _tracked_group_announcement_targets(bot_identity.id)
        group_markup = _build_group_new_channel_markup(
            channel, getattr(bot_identity, "username", None),
        )
    except Exception as e:
        print(f"[new_channel] couldn't prepare group announcement delivery: {e}", flush=True)
        group_targets = {}
        group_markup = InlineKeyboardMarkup()

    for group_id in sorted(group_targets):
        attempts = 0
        while attempts < 3:
            attempts += 1
            try:
                _send_new_channel_announcement(group_id, channel, text, group_markup, preview)
                group_sent += 1
                break
            except telebot.apihelper.ApiTelegramException as e:
                if e.error_code == 429 and attempts < 3:
                    _sleep_retry_after(e)
                    continue
                group_failed += 1
                if len(failures) < 5:
                    failures.append(f"{group_id} ({group_targets[group_id]}): {e}")
                break
            except Exception as e:
                group_failed += 1
                if len(failures) < 5:
                    failures.append(f"{group_id} ({group_targets[group_id]}): {e}")
                break
        time.sleep(0.05)

    sent = private_sent + group_sent
    failed = private_failed + group_failed
    final_status = "sent" if not failed else "sent_with_failures"
    channels_col.update_one(
        {"_id": channel["_id"], "new_channel_announcement_claim": claim_token},
        {"$set": {
            "new_channel_announcement_status": final_status,
            "new_channel_announcement_sent_at": datetime.now(),
            "new_channel_announcement_sent_count": sent,
            "new_channel_announcement_failed_count": failed,
            "new_channel_announcement_private_sent_count": private_sent,
            "new_channel_announcement_group_sent_count": group_sent,
            "new_channel_announcement_group_failed_count": group_failed,
        }, "$unset": {"new_channel_announcement_claim": ""}},
    )
    report = (
        f"✅ New-channel announcement sent to {private_sent} private user(s) and "
        f"{group_sent} group(s). Failed: {failed}."
    )
    if failures:
        report += "\n\nFirst failures:\n" + "\n".join(failures)
    send_admin_reply(report)

# --- ADMIN: MANAGE A SPECIFIC CHANNEL ---

CHANNEL_BUTTON_STYLE_OPTIONS = (
    ("auto", "Automatic"),
    ("success", "Green"),
    ("primary", "Blue"),
    ("danger", "Red"),
    ("default", "Transparent"),
)

def _channel_button_style_name(ch_data):
    current = ch_data.get("button_style", "auto")
    return dict(CHANNEL_BUTTON_STYLE_OPTIONS).get(current, "Automatic")

def _render_channel_button_style_menu(chat_id, message_id, ch_data):
    ch_id = int(ch_data["channel_id"])
    markup = InlineKeyboardMarkup()
    for value, label in CHANNEL_BUTTON_STYLE_OPTIONS:
        style = value if value in ("success", "primary", "danger") else None
        markup.add(InlineKeyboardButton(
            label, callback_data=f"setchstyle_{ch_id}_{value}", style=style,
        ))
    markup.add(InlineKeyboardButton("⬅️ Back to Channel Settings", callback_data=f"manage_{ch_id}"))
    edit_menu(
        chat_id,
        message_id,
        f"Button color for <b>{escape(ch_data.get('name') or 'channel')}</b>\n\n"
        f"Current: <b>{escape(_channel_button_style_name(ch_data))}</b>\n\n"
        "Choose how this channel appears in user lists.",
        reply_markup=markup,
        parse_mode="HTML",
    )

@bot.callback_query_handler(func=lambda call: call.data.startswith('manage_'))
def manage_ch(call):
    ch_id = int(call.data.split('_')[1])
    ch_data = channels_col.find_one({"channel_id": ch_id})
    bot.answer_callback_query(call.id)
    if not ch_data:
        send_admin_reply("❌ Channel not found (it may have been deleted.)")
        return

    bot_username = bot.get_me().username
    link = f"https://t.me/{bot_username}?start={ch_id}"

    markup = InlineKeyboardMarkup()
    health_label = "➕ Add Backup" if ch_data.get("availability_status") == "unavailable" else "🔁 Replace Group/Channel ID"
    markup.add(InlineKeyboardButton(health_label, callback_data=f"chreplace_{ch_id}"))
    if ch_data.get("availability_status") == "unavailable":
        markup.add(InlineKeyboardButton("↻ Resend Outage Notices", callback_data=f"chnotice_retry_{ch_id}"))
    markup.add(InlineKeyboardButton("🗑 Replace Previous Sorry Notices", callback_data=f"chnotice_replace_{ch_id}"))
    if ch_data.get("backup_replaced_from"):
        markup.add(InlineKeyboardButton("📨 Retry Backup Notices", callback_data=f"chbackup_retry_{ch_id}"))
    markup.add(InlineKeyboardButton("✏️ Rename Channel", callback_data=f"renamech_{ch_id}"))
    custom_tags = ch_data.get('custom_tags', [])
    tag_status = ", ".join(custom_tags) if custom_tags else "None set"
    markup.add(InlineKeyboardButton("🏷️ Edit Tags", callback_data=f"edittags_{ch_id}"))
    markup.add(InlineKeyboardButton("🆕 Mark this group NEW", callback_data=f"setnewtag_{ch_id}"))
    markup.add(InlineKeyboardButton("🎨 Button Style", callback_data=f"channelstyle_{ch_id}"))
    markup.add(InlineKeyboardButton("✏️ Edit Plans", callback_data=f"editplans_{ch_id}"))
    markup.add(InlineKeyboardButton("🎁 Free Trials", callback_data=f"trials_{ch_id}"))
    markup.add(InlineKeyboardButton("📝 Edit About/Description", callback_data=f"editdesc_{ch_id}"))
    markup.add(InlineKeyboardButton("🖼 Manage Preview", callback_data=f"pvmanage_{ch_id}"))
    markup.add(InlineKeyboardButton("➕ Replace Preview Media", callback_data=f"editss_{ch_id}"))
    markup.add(InlineKeyboardButton("🔀 Reorder Channels", callback_data="chorder_menu"))
    if ch_data.get("availability_status") == "unavailable" and ch_data.get("paused"):
        pause_button_label = "🔒 Paused until backup"
    else:
        pause_button_label = "▶️ Resume Channel" if ch_data.get('paused') else "⏸ Pause Channel"
    markup.add(InlineKeyboardButton(pause_button_label, callback_data=f"pausech_{ch_id}"))
    is_free = ch_data.get('is_free')
    free_label = "❌ Disable Free Group" if is_free else "🆓 Make Free Group"
    markup.add(InlineKeyboardButton(free_label, callback_data=f"togglefree_{ch_id}"))
    if is_free:
        expiry_minutes = ch_data.get('free_expiry_minutes') or 0
        expiry_label = f"⏱ Set Expiry ({format_label(expiry_minutes)})" if expiry_minutes else "⏱ Set Expiry"
        markup.add(InlineKeyboardButton(expiry_label, callback_data=f"setfreeexpiry_{ch_id}"))
    markup.add(InlineKeyboardButton("🗑 Delete Channel", callback_data=f"delch_{ch_id}"))
    markup.add(InlineKeyboardButton("⬅️ 𝗕𝗮𝗰𝗸 𝘁𝗼 𝗖𝗵𝗮𝗻𝗻𝗲𝗹𝘀", callback_data="back_channels"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

    preview_count = len(_channel_preview_media(ch_data))
    ss_status = f"✅ Preview set ({preview_count} item(s))" if preview_count else "❌ No preview yet"
    desc_status = ch_data.get('description', 'None set')
    new_tag_is_here = ch_id in recently_added_channel_ids(ADMIN_ID)
    position = next((i for i, c in enumerate(get_sorted_channels(ADMIN_ID), start=1) if c['channel_id'] == ch_id), None)
    position_status = f"{RANK_BADGES.get(position, '')} #{position}".strip() if position else "Unset"
    pause_status = "⏸ Paused (waitlist open)" if ch_data.get('paused') else "▶️ Active"
    free_status = "🆓 Free Group" if is_free else "💎 Premium"
    button_style_status = _channel_button_style_name(ch_data)
    health_status = "⚠️ Unavailable. Backup replacement needed" if ch_data.get("availability_status") == "unavailable" else "✅ Last check: " + ("available" if ch_data.get("availability_status") == "available" else "not checked yet")
    expiry_minutes = ch_data.get('free_expiry_minutes') or 0
    expiry_status = f"{format_label(expiry_minutes)}" if expiry_minutes else "Not set"
    try:
        waitlist_count = waitlist_col.count_documents({"channel_id": ch_id})
    except Exception:
        waitlist_count = 0
    edit_menu(call.message.chat.id, call.message.message_id,
        f"⚙️ Settings for: *{ch_data['name']}*\n\n"
        f"🔗 Invite Link:\n`{link}`\n\n"
        f"📝 Description:\n_{desc_status}_\n\n"
        f"🏷️ Custom tags: {tag_status}\n\n"
        f"🆕 NEW tag: {'Yes' if new_tag_is_here else 'No'}\n\n"
        f"💰 Current Plans:\n{format_plans_text(ch_data)}\n\n"
        f"🔀 Position: {position_status}\n\n"
        f"🎨 Button style: {button_style_status}\n\n"
        f"🔎 Telegram status: {health_status}\n\n"
        f"⏯ Status: {pause_status}\n"
        f"🏷 Type: {free_status}\n"
        f"⏱ Free Expiry: {expiry_status}\n"
        f"👥 On waitlist: {waitlist_count}\n\n"
        f"🖼 {ss_status}",
        reply_markup=markup, parse_mode="Markdown")


@bot.callback_query_handler(func=lambda call: call.data.startswith("chreplace_"))
def cb_replace_managed_channel(call):
    if not _require_admin(call):
        return
    try:
        old_id = int(call.data.split("_", 1)[1])
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid channel.")
        return
    channel = channels_col.find_one({"channel_id": old_id})
    if not channel:
        bot.answer_callback_query(call.id, "Channel not found.")
        return
    bot.answer_callback_query(call.id)
    prompt = _send_managed_backup_prompt(call.message.chat.id)
    bot.register_next_step_handler(prompt, _save_managed_channel_replacement, old_id, call.from_user.id)


def _send_managed_backup_prompt(chat_id, message=""):
    markup = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
    markup.add(KeyboardButton("Cancel"))
    text = (
        f"{message}\n\n" if message else ""
    ) + (
        "Send the backup group/channel ID. It should look like <code>-1001234567890</code>.\n\n"
        "Add this bot as an administrator in the backup chat first, with permission to invite users. "
        "The current channel will stay unchanged until the backup is verified."
    )
    return bot.send_message(
        chat_id, text, parse_mode="HTML", reply_markup=markup,
        vanish_delay=None,
    )


def _finish_managed_backup_prompt(chat_id, text):
    bot.send_message(chat_id, text, reply_markup=ReplyKeyboardRemove())


def _save_managed_channel_replacement(message, old_id, expected_admin_id):
    if not message.from_user or not is_admin_user_id(message.from_user.id) or int(message.from_user.id) != int(expected_admin_id):
        return
    raw_id = (message.text or "").strip()
    if raw_id.lower() in ("cancel", "/cancel"):
        _finish_managed_backup_prompt(message.chat.id, "Backup replacement cancelled. The current channel is unchanged.")
        return
    if not re.fullmatch(r"-100\d{5,}", raw_id):
        retry = _send_managed_backup_prompt(
            message.chat.id,
            "That ID format is invalid. Send a numeric ID beginning with <code>-100</code>, or tap Cancel.",
        )
        bot.register_next_step_handler(retry, _save_managed_channel_replacement, old_id, expected_admin_id)
        return
    new_id = int(raw_id)
    if new_id == int(old_id):
        retry = _send_managed_backup_prompt(message.chat.id, "This is already the current chat ID. Send a different backup ID, or tap Cancel.")
        bot.register_next_step_handler(retry, _save_managed_channel_replacement, old_id, expected_admin_id)
        return
    channel = channels_col.find_one({"channel_id": int(old_id)})
    if not channel:
        _finish_managed_backup_prompt(message.chat.id, "The managed channel no longer exists. Backup replacement cancelled.")
        return
    if channels_col.find_one({"channel_id": new_id}):
        retry = _send_managed_backup_prompt(
            message.chat.id,
            "That chat ID is already listed as a separate channel. Choose another backup ID, or tap Cancel.",
        )
        bot.register_next_step_handler(retry, _save_managed_channel_replacement, old_id, expected_admin_id)
        return

    try:
        backup_chat = bot.get_chat(new_id)
        if getattr(backup_chat, "type", None) not in ("group", "supergroup", "channel"):
            raise ValueError("The ID is not a group, supergroup, or channel.")
        bot_member = bot.get_chat_member(new_id, bot.get_me().id)
        status = getattr(bot_member, "status", "")
        if status not in ("administrator", "creator"):
            raise ValueError("The bot is not an administrator in that chat.")
        if status != "creator" and not getattr(bot_member, "can_invite_users", False):
            raise ValueError("The bot administrator needs the Invite Users permission to create subscriber links.")
        # Verify link creation before changing any stored IDs, then revoke the test link.
        test_invite = bot.create_chat_invite_link(new_id, member_limit=1, expire_date=int(time.time()) + 3600)
        try:
            bot.revoke_chat_invite_link(new_id, test_invite.invite_link)
        except Exception as revoke_error:
            print(f"[channel_health] couldn't revoke verification invite for {new_id}: {revoke_error}", flush=True)
    except Exception as e:
        retry = _send_managed_backup_prompt(
            message.chat.id,
            f"❌ Backup not applied. {escape(str(e))} Check the ID and bot permissions, then try again or tap Cancel.",
        )
        bot.register_next_step_handler(retry, _save_managed_channel_replacement, old_id, expected_admin_id)
        return

    now = datetime.now()
    old_values = _channel_id_values(old_id)
    active_subs = _active_channel_subscriptions(old_id)
    if active_subs is None:
        _finish_managed_backup_prompt(message.chat.id, "❌ I couldn't read the active subscriptions, so the replacement was not applied. Please retry later.")
        return
    replacement_set = {
        "channel_id": new_id,
        "backup_chat_title": getattr(backup_chat, "title", None),
        "backup_replaced_from": int(old_id),
        "backup_replaced_at": now,
        "backup_public_announcement_token": secrets.token_hex(8),
        "backup_public_announcement_status": "pending",
        "availability_status": "available",
        "availability_checked_at": now,
    }
    replacement_unset = {
        "availability_detail": "", "availability_incident_id": "",
        "unavailable_admin_alerted": "", "availability_auto_paused": "",
    }
    if channel.get("availability_auto_paused") is True:
        replacement_set["paused"] = False
    channel_update = channels_col.update_one({"_id": channel["_id"]}, {
        "$set": replacement_set,
        "$addToSet": {"replaced_channel_ids": int(old_id)},
        "$unset": replacement_unset,
    })
    if not channel_update.modified_count:
        _finish_managed_backup_prompt(message.chat.id, "❌ The channel could not be updated. No subscriber records were changed.")
        return

    moved = 0
    try:
        active_filter = {"$or": [{"lifetime": True}, {"expiry": {"$gt": now.timestamp()}}]}
        result = users_col.update_many(
            {"channel_id": {"$in": old_values}, **active_filter},
            {"$set": {"channel_id": new_id}, "$unset": {"unavailable_notice_for": ""}},
        )
        moved = result.modified_count
        free_trials_col.update_many({"channel_id": {"$in": old_values}}, {"$set": {"channel_id": new_id}})
        free_trial_claims_col.update_many({"channel_id": {"$in": old_values}}, {"$set": {"channel_id": new_id}})
    except Exception as e:
        print(f"[channel_health] couldn't migrate free-trial records from {old_id}: {e}", flush=True)

    sent, failed = _send_backup_available_notices(new_id)
    _queue_public_backup_announcement(new_id)
    send_admin_reply(
        f"✅ Backup chat verified and applied.\n"
        f"Old ID: <code>{old_id}</code>\nNew ID: <code>{new_id}</code>\n"
        f"Active subscriptions moved: {moved}\nBackup notices sent: {sent}"
        + (f"\nNotices needing retry: {failed}" if failed else ""),
        parse_mode="HTML", admin_user_id=expected_admin_id,
    )
    try:
        bot.send_message(message.chat.id, "Backup replacement complete.", reply_markup=ReplyKeyboardRemove())
    except Exception:
        pass


@bot.callback_query_handler(func=lambda call: call.data.startswith("chbackup_retry_"))
def cb_retry_backup_notices(call):
    if not _require_admin(call):
        return
    try:
        new_id = int(call.data.split("_", 2)[2])
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid channel.")
        return
    channel = channels_col.find_one({"channel_id": new_id, "backup_replaced_from": {"$exists": True}})
    if not channel:
        bot.answer_callback_query(call.id, "No backup replacement is recorded.")
        return
    bot.answer_callback_query(call.id, "Retrying pending notices.")
    sent, failed = _send_backup_available_notices(new_id)
    _queue_public_backup_announcement(new_id)
    send_admin_reply(f"Backup notices sent: {sent}. Still pending: {failed}.", admin_user_id=call.from_user.id)


@bot.callback_query_handler(func=lambda call: call.data.startswith("chnotice_retry_"))
def cb_resend_outage_notices(call):
    if not _require_admin(call):
        return
    try:
        channel_id = int(call.data.split("_", 2)[2])
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid channel.")
        return
    channel = channels_col.find_one({"channel_id": channel_id})
    if not channel:
        bot.answer_callback_query(call.id, "This channel could not be found.")
        return
    new_incident_id = secrets.token_hex(8)
    updated = channels_col.update_one(
        {"_id": channel["_id"], "availability_status": "unavailable"},
        {"$set": {
            "availability_incident_id": new_incident_id,
            "unavailable_admin_alerted": False,
        }, "$unset": {"unavailable_admin_alert_claim": ""}},
    )
    if not updated.modified_count:
        bot.answer_callback_query(call.id, "Couldn't start a new notice attempt.")
        return
    channel["availability_incident_id"] = new_incident_id
    bot.answer_callback_query(call.id, "Resending to the admin and active subscribers.")
    _mark_channel_unavailable(channel, channel.get("availability_detail") or "administrator requested a reminder")


@bot.callback_query_handler(func=lambda call: call.data.startswith("chnotice_replace_"))
def cb_replace_previous_sorry_notices(call):
    if not _require_admin(call):
        return
    try:
        channel_id = int(call.data.split("_", 2)[2])
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid channel.")
        return
    channel = channels_col.find_one({"channel_id": channel_id, "availability_status": "unavailable"})
    if not channel:
        bot.answer_callback_query(call.id, "This channel is no longer marked unavailable.")
        return
    replacement_id = secrets.token_hex(8)
    try:
        claim = channels_col.update_one(
            {"_id": channel["_id"], "$or": [
                {"sorry_replace_claim.token": {"$exists": False}},
                {"sorry_replace_claim.claimed_at": {"$lt": datetime.now() - timedelta(minutes=15)}},
            ]},
            {"$set": {"sorry_replace_claim.token": replacement_id,
                       "sorry_replace_claim.claimed_at": datetime.now()}},
        )
    except Exception as e:
        bot.answer_callback_query(call.id, "Couldn't start the replacement.")
        print(f"[channel_health] couldn't claim apology replacement for {channel_id}: {e}", flush=True)
        return
    if not claim.modified_count:
        bot.answer_callback_query(call.id, "An apology replacement is already running.")
        return
    bot.answer_callback_query(call.id, "Replacing previous apologies where possible.")
    try:
        sent, deleted, failed = _replace_previous_outage_notices(channel, replacement_id)
        send_admin_reply(
            f"Updated apology sent to {sent} previous recipient(s).\n"
            f"Deleted tracked old messages: {deleted}.\n"
            f"Failed notices: {failed}.\n\n"
            "Older messages without saved message IDs could not be deleted.",
            admin_user_id=call.from_user.id,
        )
    finally:
        try:
            channels_col.update_one(
                {"_id": channel["_id"], "sorry_replace_claim.token": replacement_id},
                {"$unset": {"sorry_replace_claim": ""}},
            )
        except Exception as e:
            print(f"[channel_health] couldn't release apology replacement claim for {channel_id}: {e}", flush=True)

@bot.callback_query_handler(func=lambda call: call.data.startswith('channelstyle_'))
def cb_channel_button_style(call):
    if not _require_admin(call):
        return
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid channel.")
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        bot.answer_callback_query(call.id, "Channel not found.")
        return
    bot.answer_callback_query(call.id)
    _render_channel_button_style_menu(call.message.chat.id, call.message.message_id, ch_data)

@bot.callback_query_handler(func=lambda call: call.data.startswith('setchstyle_'))
def cb_set_channel_button_style(call):
    if not _require_admin(call):
        return
    try:
        _, ch_id_text, style = call.data.split('_', 2)
        ch_id = int(ch_id_text)
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid button style.")
        return
    valid_styles = {value for value, _ in CHANNEL_BUTTON_STYLE_OPTIONS}
    if style not in valid_styles:
        bot.answer_callback_query(call.id, "Invalid button style.")
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        bot.answer_callback_query(call.id, "Channel not found.")
        return
    if style == "auto":
        channels_col.update_one({"channel_id": ch_id}, {"$unset": {"button_style": ""}})
        ch_data.pop("button_style", None)
    else:
        channels_col.update_one({"channel_id": ch_id}, {"$set": {"button_style": style}})
        ch_data["button_style"] = style
    bot.answer_callback_query(call.id, "Button style saved.")
    _render_channel_button_style_menu(call.message.chat.id, call.message.message_id, ch_data)

@bot.callback_query_handler(func=lambda call: call.data.startswith('setnewtag_'))
def set_channel_new_tag(call):
    if not _require_admin(call):
        return
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid channel.")
        return
    channel = channels_col.find_one({"channel_id": ch_id, "admin_id": ADMIN_ID})
    if not channel:
        bot.answer_callback_query(call.id, "Channel not found.")
        return
    channels_col.update_many(
        {"admin_id": ADMIN_ID, "manual_new": True, "channel_id": {"$ne": ch_id}},
        {"$unset": {"manual_new": ""}},
    )
    channels_col.update_one({"channel_id": ch_id}, {"$set": {"manual_new": True}})
    bot.answer_callback_query(call.id, "NEW tag set for this group/channel.")
    send_admin_reply(f"🆕 NEW tag set on *{escape_markdown(channel.get('name', str(ch_id)))}*. It stays until another group is added or its 24-hour new period ends.", parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('edittags_'))
def edit_channel_tags_prompt(call):
    if not _require_admin(call):
        return
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError):
        bot.answer_callback_query(call.id, "Invalid channel.")
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        bot.answer_callback_query(call.id, "Channel not found.")
        return
    bot.answer_callback_query(call.id)
    current = ", ".join(ch_data.get('custom_tags', [])) or "None"
    prompt = send_prompt(
        call.message.chat.id,
        f"🏷️ Tags for *{escape_markdown(ch_data.get('name', str(ch_id)))}*\n"
        f"Current: `{escape_markdown(current)}`\n\n"
        "Send tags separated by commas, for example: `RECOMMENDED, VIP, HOT`. "
        "They will appear in small bracketed letters after the channel name.\n\n"
        "Send /clear to remove custom tags, or /cancel to keep the current tags.",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(prompt, save_channel_tags, ch_id)

def save_channel_tags(message, ch_id):
    raw = (getattr(message, 'text', '') or '').strip()
    if raw.lower() == '/cancel':
        send_admin_reply("Tag update cancelled; existing tags were kept.")
        return
    if raw.lower() == '/clear':
        channels_col.update_one({"channel_id": ch_id}, {"$unset": {"custom_tags": ""}})
        send_admin_reply("✅ Custom tags cleared.")
        return
    if not raw:
        prompt = send_prompt(ADMIN_ID, "❌ Send one or more comma-separated tags, /clear, or /cancel.")
        bot.register_next_step_handler(prompt, save_channel_tags, ch_id)
        return

    tags = []
    for value in re.split(r'[,\n]+', raw):
        cleaned = re.sub(r'[^A-Za-z0-9 ]', '', value).strip().upper()
        cleaned = " ".join(cleaned.split())[:20]
        reserved_key = cleaned.replace(' ', '')
        if cleaned and reserved_key not in ('NEW', 'FREE') and cleaned not in tags:
            tags.append(cleaned)
        if len(tags) == 6:
            break
    if not tags:
        prompt = send_prompt(ADMIN_ID, "❌ No valid custom tags found. Send tags such as RECOMMENDED, VIP, or /clear.")
        bot.register_next_step_handler(prompt, save_channel_tags, ch_id)
        return

    channels_col.update_one({"channel_id": ch_id}, {"$set": {"custom_tags": tags}})
    shown = " ".join(format_small_tag(tag) for tag in tags)
    send_admin_reply(f"✅ Tags saved: {shown}")

@bot.callback_query_handler(func=lambda call: call.data.startswith('pausech_'))
def cb_toggle_pause(call):
    """Admin pauses/resumes a channel. Pausing stops sales and lets users join a waitlist;
    resuming notifies everyone on the waitlist that the channel is back."""
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError, IndexError):
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        send_admin_reply("❌ Channel not found.")
        return
    if ch_data.get("availability_status") == "unavailable" and ch_data.get("paused"):
        send_admin_reply("This channel is unavailable. Add a verified backup before resuming it.")
        return
    now_paused = not ch_data.get('paused')
    try:
        channels_col.update_one({"channel_id": ch_id}, {"$set": {"paused": now_paused}})
    except Exception:
        send_admin_reply("❌ Couldn't update the channel.")
        return
    if now_paused:
        try:
            waitlist_count = waitlist_col.count_documents({"channel_id": ch_id})
        except Exception:
            waitlist_count = 0
        send_admin_reply(
            f"⏸ *{ch_data['name']}* is now paused. Users can no longer buy it — they can join the waitlist instead.\n\n"
            f"👥 Currently on the waitlist: {waitlist_count}",
            parse_mode="Markdown")
    else:
        notified = _notify_waitlist(ch_id, ch_data['name'])
        try:
            waitlist_col.delete_many({"channel_id": ch_id})
        except Exception:
            pass
        send_admin_reply(
            f"▶️ *{ch_data['name']}* is back! Notified {notified} user(s) on the waitlist.",
            parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('togglefree_'))
def cb_toggle_free(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError, IndexError):
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        send_admin_reply("❌ Channel not found.")
        return
    now_free = not ch_data.get('is_free')
    try:
        channels_col.update_one({"channel_id": ch_id}, {"$set": {"is_free": now_free}})
    except Exception:
        send_admin_reply("❌ Couldn't update the channel.")
        return
    if now_free:
        send_admin_reply(
            f"🆓 *{ch_data['name']}* is now a free group!\n\n"
            f"Don't forget to set the expiry time using the button below.",
            parse_mode="Markdown")
    else:
        send_admin_reply(
            f"💎 *{ch_data['name']}* is now a premium group again.",
            parse_mode="Markdown")
    show_channel_list(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('setfreeexpiry_'))
def cb_set_free_expiry(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError, IndexError):
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        send_admin_reply("❌ Channel not found.")
        return
    if not ch_data.get('is_free'):
        send_admin_reply("❌ This is not a free group. Toggle it to free first.")
        return
    msg = send_prompt(ADMIN_ID,
        f"⏱ Set expiry for *{ch_data['name']}*\n\n"
        f"Send duration as `Days:Hours:Mins`, or `lifetime` for permanent access.\n\n"
        f"Example: `1:0:0` = 1 day, `0:2:30` = 2 hours 30 mins, `lifetime` = forever.",
        parse_mode="Markdown")
    bot.register_next_step_handler(msg, save_free_expiry, ch_id)

def save_free_expiry(message, ch_id):
    if message.text and message.text.strip().lower() in ('/skip', 'skip', '/cancel', 'cancel'):
        send_admin_reply("❌ Cancelled — expiry unchanged.")
        return
    try:
        duration = parse_duration_only(message.text)
    except Exception:
        msg = send_prompt(ADMIN_ID, "❌ Invalid duration. Use `Days:Hours:Mins` or `lifetime`. Try again:")
        bot.register_next_step_handler(msg, save_free_expiry, ch_id)
        return
    try:
        channels_col.update_one({"channel_id": ch_id}, {"$set": {"free_expiry_minutes": duration}})
    except Exception:
        send_admin_reply("❌ Couldn't save expiry.")
        return
    label = format_label(duration)
    send_admin_reply(f"✅ Free group expiry set to *{label}*.", parse_mode="Markdown")

def _notify_waitlist(ch_id, ch_name):
    """DMs every waitlisted user that a paused channel is available again. Returns the
    number of users successfully notified."""
    notified = 0
    try:
        bot_username = bot.get_me().username
    except Exception:
        bot_username = None
    link = f"https://t.me/{bot_username}?start={ch_id}" if bot_username else None
    for doc in waitlist_col.find({"channel_id": ch_id}):
        try:
            markup = InlineKeyboardMarkup()
            if link:
                markup.add(InlineKeyboardButton("😍 View Channel", url=link))
            bot.send_message(
                doc['user_id'],
                _build_waitlist_available_notice(ch_name),
                reply_markup=markup, parse_mode="Markdown", vanish_delay=None)
            notified += 1
        except Exception:
            pass
    return notified

@bot.callback_query_handler(func=lambda call: call.data.startswith('waitlist_'))
def cb_waitlist(call):
    """User taps 'Notify me when it's back' on a paused channel."""
    record_seen_user(call.from_user)
    try:
        ch_id = int(call.data.split('_', 1)[1])
    except (TypeError, ValueError, IndexError):
        bot.answer_callback_query(call.id, "Invalid channel.")
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        bot.answer_callback_query(call.id, "Channel not found.")
        return
    try:
        waitlist_col.update_one(
            {"user_id": int(call.from_user.id), "channel_id": ch_id},
            {"$set": {"user_id": int(call.from_user.id), "channel_id": ch_id, "created_at": datetime.now()}},
            upsert=True
        )
        bot.answer_callback_query(call.id, "🔔 You'll be notified when it's back!")
    except Exception:
        bot.answer_callback_query(call.id, "Couldn't add you to the waitlist.")

@bot.callback_query_handler(func=lambda call: call.data == "chorder_menu")
def cb_channel_order_menu(call):
    """Entry point for the general channel reorder menu (reached from the main
    /channels list, since reordering needs the whole list in view)."""
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    _render_channel_order_menu(call)

def _render_channel_order_menu(call):
    _show_channel_order_menu(call.message.chat.id, call.message.message_id)


def _show_channel_order_menu(chat_id, message_id):
    """Render the ordering list with direct position entry and one-step arrows."""
    channels = _ensure_channel_order(ADMIN_ID)
    recent_channel_ids = recently_added_channel_ids(ADMIN_ID)
    n = len(channels)
    markup = InlineKeyboardMarkup()
    if channels:
        markup.add(InlineKeyboardButton("🎯 Move by Position", callback_data="chorder_quick"))
    for i, ch in enumerate(channels, start=1):
        markup.row(InlineKeyboardButton(channel_button_label(ch, i, recent_channel_ids), callback_data=f"manage_{ch['channel_id']}"))
        row = []
        if i > 1:
            row.append(InlineKeyboardButton("⬆️", callback_data=f"chmove_{ch['channel_id']}_up"))
        if i < n:
            row.append(InlineKeyboardButton("⬇️", callback_data=f"chmove_{ch['channel_id']}_down"))
        if row:
            markup.row(*row)
    markup.add(InlineKeyboardButton("⬅️ Back", callback_data="back_channels"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

    text = (
        "🔀 *Reorder Channels*\n\n"
        "For a fast move, tap *Move by Position* and send the current and target positions, such as `50 12`. "
        "The arrows are still available for one-position adjustments. Top 3 always get a medal and show first to users."
        if channels else "No channels found yet."
    )
    edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")


@bot.callback_query_handler(func=lambda call: call.data == "chorder_quick")
def cb_channel_quick_reorder(call):
    if not _require_admin(call):
        return
    channels = _ensure_channel_order(ADMIN_ID)
    if not channels:
        bot.answer_callback_query(call.id, "There are no channels to reorder.")
        return
    bot.answer_callback_query(call.id)
    prompt = send_prompt(
        call.message.chat.id,
        f"Send the current position and new position, separated by a space. For example, `50 12` moves the 50th item to 12th.\n"
        f"Valid positions are 1–{len(channels)}. Send /cancel to stop.",
        parse_mode="Markdown",
    )
    bot.register_next_step_handler(
        prompt, _save_channel_quick_reorder,
        call.message.chat.id, call.message.message_id, call.from_user.id, prompt.message_id,
    )


def _save_channel_quick_reorder(message, panel_chat_id, panel_message_id, expected_admin_id, prompt_message_id):
    if not message.from_user or int(message.from_user.id) != int(expected_admin_id) or not is_admin_user_id(message.from_user.id):
        return
    for old_message_id in (prompt_message_id, getattr(message, "message_id", None)):
        if old_message_id:
            try:
                bot.delete_message(message.chat.id, old_message_id)
            except Exception:
                pass
    raw = (getattr(message, "text", None) or "").strip()
    if raw.lower() in ("/cancel", "cancel", "/stop", "stop"):
        send_admin_reply("✅ Channel reorder cancelled. The current order is unchanged.")
        return
    match = re.fullmatch(r"\s*(\d+)(?:\s*->\s*|\s+to\s+|,\s*|\s+)(\d+)\s*", raw, re.IGNORECASE)
    channels = _ensure_channel_order(ADMIN_ID)
    if not match:
        prompt = send_prompt(
            message.chat.id,
            f"❌ Send two positions like `50 12` or `50 -> 12`. Valid positions are 1–{len(channels)}. Send /cancel to stop.",
            parse_mode="Markdown",
        )
        bot.register_next_step_handler(
            prompt, _save_channel_quick_reorder,
            panel_chat_id, panel_message_id, expected_admin_id, prompt.message_id,
        )
        return
    source_position, target_position = map(int, match.groups())
    if not (1 <= source_position <= len(channels) and 1 <= target_position <= len(channels)):
        prompt = send_prompt(
            message.chat.id,
            f"❌ Both positions must be between 1 and {len(channels)}. Send the positions again or /cancel.",
            parse_mode="Markdown",
        )
        bot.register_next_step_handler(
            prompt, _save_channel_quick_reorder,
            panel_chat_id, panel_message_id, expected_admin_id, prompt.message_id,
        )
        return
    if source_position == target_position:
        send_admin_reply(f"ℹ️ That channel is already in position {target_position}.")
        _show_channel_order_menu(panel_chat_id, panel_message_id)
        return

    moved_channel = channels.pop(source_position - 1)
    channels.insert(target_position - 1, moved_channel)
    for position, channel in enumerate(channels, start=1):
        if int(channel.get("order", 0) or 0) != position:
            channels_col.update_one(
                {"channel_id": channel["channel_id"]},
                {"$set": {"order": position}},
            )
    send_admin_reply(
        f"✅ Moved *{escape_markdown(moved_channel.get('name') or 'Channel')}* from position "
        f"{source_position} to {target_position}.",
        parse_mode="Markdown",
    )
    _show_channel_order_menu(panel_chat_id, panel_message_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('chmove_'))
def cb_channel_move(call):
    if not _require_admin(call):
        return
    _, ch_id_s, direction = call.data.split('_')
    ch_id = int(ch_id_s)
    channels = _ensure_channel_order(ADMIN_ID)
    idx = next((i for i, c in enumerate(channels) if c['channel_id'] == ch_id), None)
    if idx is not None:
        swap_idx = idx - 1 if direction == 'up' else idx + 1
        if 0 <= swap_idx < len(channels):
            a, b = channels[idx], channels[swap_idx]
            channels_col.update_one({"channel_id": a['channel_id']}, {"$set": {"order": b['order']}})
            channels_col.update_one({"channel_id": b['channel_id']}, {"$set": {"order": a['order']}})
    bot.answer_callback_query(call.id)
    _render_channel_order_menu(call)

@bot.callback_query_handler(func=lambda call: call.data.startswith('editss_'))
def edit_screenshot_prompt(call):
    """Admin tapped 'Update Screenshot' from the manage menu."""
    ch_id = int(call.data.split('_')[1])
    bot.answer_callback_query(call.id)
    ch_data = channels_col.find_one({"channel_id": ch_id})
    ch_name = ch_data['name'] if ch_data else str(ch_id)
    has_existing = bool(ch_data and _channel_preview_media(ch_data))
    hint = " (or type /skip to *remove* the current preview)" if has_existing else " (or type /skip to finish without one)"
    msg = send_prompt(ADMIN_ID,
        f"🖼 Send photos/videos together as an album or one at a time for *{ch_name}*. "
        f"Send *Done* when finished to review them together.{hint}",
        parse_mode="Markdown")
    _begin_channel_preview_upload(msg, ch_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('renamech_'))
def rename_channel_prompt(call):
    """Admin tapped 'Rename Channel' from the manage menu. This only changes the display
    name shown inside the bot (buttons, menus, messages) — it does NOT rename the actual
    Telegram channel/group itself."""
    ch_id = int(call.data.split('_', 1)[1])
    bot.answer_callback_query(call.id)
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        send_admin_reply("❌ Channel not found (it may have been deleted.)")
        return
    msg = send_prompt(ADMIN_ID,
        f"✏️ Send the new display name for *{escape_markdown(ch_data['name'])}*.\n\n"
        f"_(This only changes the name shown inside the bot — not the actual Telegram channel name.)_",
        parse_mode="Markdown")
    bot.register_next_step_handler(msg, save_channel_rename, ch_id)

def save_channel_rename(message, ch_id):
    new_name = (message.text or "").strip()
    if not new_name:
        msg = send_prompt(ADMIN_ID, "❌ Please send a valid name (text only). Use /channels to try again.")
        bot.register_next_step_handler(msg, save_channel_rename, ch_id)
        return
    if len(new_name) > 128:
        msg = send_prompt(ADMIN_ID, "❌ That name is too long (max 128 characters). Please send a shorter one:")
        bot.register_next_step_handler(msg, save_channel_rename, ch_id)
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        send_admin_reply("❌ That channel no longer exists.")
        return
    old_name = ch_data['name']
    channels_col.update_one({"channel_id": ch_id}, {"$set": {"name": new_name}})
    send_admin_reply(f"✅ Renamed \"{old_name}\" to \"{new_name}\".")

@bot.callback_query_handler(func=lambda call: call.data.startswith('editdesc_'))
def edit_description_prompt(call):
    """Admin tapped 'Edit About/Description' from the manage menu."""
    ch_id = int(call.data.split('_')[1])
    bot.answer_callback_query(call.id)
    ch_data = channels_col.find_one({"channel_id": ch_id})
    ch_name = ch_data['name'] if ch_data else str(ch_id)
    has_existing = bool(ch_data and ch_data.get('description'))
    hint = " (or type /skip to *remove* the current description)" if has_existing else " (or type /skip to finish without one)"
    msg = send_prompt(ADMIN_ID,
        f"📝 Send a new description / about caption for *{ch_name}*{hint}.",
        parse_mode="Markdown")
    bot.register_next_step_handler(msg, save_channel_description_edit, ch_id)

def save_channel_description_edit(message, ch_id):
    if message.text and message.text.strip().lower() in ('/skip', 'skip'):
        channels_col.update_one({"channel_id": ch_id}, {"$unset": {"description": ""}})
        send_admin_reply("✅ Description removed.")
        return

    if not message.text:
        msg = send_prompt(ADMIN_ID, "❌ Please send text for the channel description, or type /skip to finish without one.")
        bot.register_next_step_handler(msg, save_channel_description_edit, ch_id)
        return

    description = message.text.strip()
    channels_col.update_one({"channel_id": ch_id}, {"$set": {"description": description}})
    send_admin_reply(f"✅ Description updated!\n\n_{description}_", parse_mode="Markdown")



@bot.callback_query_handler(func=lambda call: call.data.startswith('delch_'))
def confirm_delete_channel(call):
    if not _require_admin(call):
        return
    ch_id = int(call.data.split('_')[1])
    ch_data = channels_col.find_one({"channel_id": ch_id})
    bot.answer_callback_query(call.id)
    if not ch_data:
        return
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ Yes, Delete", callback_data=f"delchconfirm_{ch_id}"))
    markup.add(InlineKeyboardButton("❌ Cancel", callback_data=f"manage_{ch_id}"))
    edit_menu(call.message.chat.id, call.message.message_id,
        f"⚠️ Are you sure you want to delete *{ch_data['name']}*? This cannot be undone.",
        reply_markup=markup, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('delchconfirm_'))
def delete_channel(call):
    if not _require_admin(call):
        return
    ch_id = int(call.data.split('_')[1])
    channels_col.delete_one({"channel_id": ch_id})
    bot.answer_callback_query(call.id, "Channel deleted.")
    show_channel_list(call.message.chat.id, call.message.message_id)

# --- ADMIN: EDIT PLANS ---

@bot.callback_query_handler(func=lambda call: call.data.startswith('editplans_'))
def edit_plans_menu(call):
    ch_id = int(call.data.split('_')[1])
    ch_data = channels_col.find_one({"channel_id": ch_id})
    bot.answer_callback_query(call.id)
    if not ch_data:
        return

    markup = InlineKeyboardMarkup()
    for t, pr in get_ordered_plan_items(ch_data):
        markup.add(InlineKeyboardButton(f"{format_label(t)} - ₹{pr}", callback_data=f"editplan_{ch_id}_{t}"))
    markup.add(InlineKeyboardButton("➕ Add New Plan", callback_data=f"addplan_{ch_id}"))
    if len(ch_data.get('plans') or {}) > 1:
        markup.add(InlineKeyboardButton("🔀 Reorder Plans", callback_data=f"planorder_{ch_id}"))
    markup.add(InlineKeyboardButton("⬅️ Back", callback_data=f"manage_{ch_id}"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

    edit_menu(call.message.chat.id, call.message.message_id,
        f"✏️ Edit Plans for *{ch_data['name']}*\n\nTap a plan below to edit its price/duration, or add a new one:",
        reply_markup=markup, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('planorder_'))
def cb_plan_order_menu(call):
    if not _require_admin(call):
        return
    ch_id = int(call.data.split('_', 1)[1])
    bot.answer_callback_query(call.id)
    _render_plan_order_menu(call, ch_id)

def _render_plan_order_menu(call, ch_id):
    """Shows every plan with ⬆️/⬇️ to move it. This order is what buyers see (free
    trials still always render above all of these, regardless of this order)."""
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        send_admin_reply("❌ Channel not found (it may have been deleted.)")
        return
    items = get_ordered_plan_items(ch_data)
    n = len(items)
    markup = InlineKeyboardMarkup()
    for i, (t, pr) in enumerate(items):
        markup.row(InlineKeyboardButton(f"{i+1}. {format_label(t)} - ₹{pr}", callback_data=f"editplan_{ch_id}_{t}"))
        row = []
        if i > 0:
            row.append(InlineKeyboardButton("⬆️", callback_data=f"planmove_{ch_id}_{t}_up"))
        if i < n - 1:
            row.append(InlineKeyboardButton("⬇️", callback_data=f"planmove_{ch_id}_{t}_down"))
        if row:
            markup.row(*row)
    markup.add(InlineKeyboardButton("⬅️ Back", callback_data=f"editplans_{ch_id}"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    edit_menu(call.message.chat.id, call.message.message_id,
        f"🔀 *Reorder Plans* — {ch_data['name']}\n\nThis is the order buyers see (free trials always show above all plans, regardless of this order).",
        reply_markup=markup, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('planmove_'))
def cb_plan_move(call):
    if not _require_admin(call):
        return
    _, ch_id_s, t, direction = call.data.split('_')
    ch_id = int(ch_id_s)
    ch_data = channels_col.find_one({"channel_id": ch_id})
    if not ch_data:
        bot.answer_callback_query(call.id, "Channel not found.")
        return
    keys = [k for k, _ in get_ordered_plan_items(ch_data)]
    if t not in keys:
        bot.answer_callback_query(call.id, "Plan not found.")
        return
    idx = keys.index(t)
    swap_idx = idx - 1 if direction == 'up' else idx + 1
    if 0 <= swap_idx < len(keys):
        keys[idx], keys[swap_idx] = keys[swap_idx], keys[idx]
        channels_col.update_one({"channel_id": ch_id}, {"$set": {"plan_order": keys}})
    bot.answer_callback_query(call.id)
    _render_plan_order_menu(call, ch_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('editplan_'))
def edit_single_plan(call):
    _, ch_id, t = call.data.split('_')
    ch_id = int(ch_id)
    ch_data = channels_col.find_one({"channel_id": ch_id})
    bot.answer_callback_query(call.id)
    if not ch_data or t not in ch_data['plans']:
        return
    price = ch_data['plans'][t]

    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("💲 Edit Price", callback_data=f"editprice_{ch_id}_{t}"))
    markup.add(InlineKeyboardButton("⏱ Edit Duration", callback_data=f"editdur_{ch_id}_{t}"))
    markup.add(InlineKeyboardButton("🗑 Delete Plan", callback_data=f"delplan_{ch_id}_{t}"))
    markup.add(InlineKeyboardButton("⬅️ Back", callback_data=f"editplans_{ch_id}"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

    edit_menu(call.message.chat.id, call.message.message_id,
        f"Plan: *{format_label(t)}* — ₹{price}\n\nWhat would you like to do?",
        reply_markup=markup, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith('editprice_'))
def edit_price_prompt(call):
    if not _require_admin(call):
        return
    _, ch_id, t = call.data.split('_')
    bot.answer_callback_query(call.id)
    # Awaiting a text reply -> never auto-vanish, even though reached via button tap
    msg = send_prompt(ADMIN_ID, f"Send the new price for the *{format_label(t)}* plan (numbers only, e.g. `149`):", parse_mode="Markdown")
    bot.register_next_step_handler(msg, save_new_price, int(ch_id), t)

def save_new_price(message, ch_id, t):
    new_price = (message.text or '').strip()
    if not new_price.isdigit() or int(new_price) <= 0:
        send_admin_reply("❌ Invalid price. Please enter numbers only. Use /channels to try again.")
        return
    token = secrets.token_urlsafe(6)
    _pending_price_changes[token] = {'channel_id': ch_id, 'plan': t, 'price': int(new_price)}
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ Confirm price", callback_data=f"priceconfirm_{token}"))
    markup.add(InlineKeyboardButton("Cancel", callback_data=f"pricecancel_{token}"))
    send_admin_reply(
        f"Confirm price change\n\nPlan: {format_label(t)}\nNew price: ₹{int(new_price)}\n\nApply this change?",
        reply_markup=markup)


_pending_price_changes = {}


@bot.callback_query_handler(func=lambda call: call.data.startswith(('priceconfirm_', 'pricecancel_')))
def confirm_price_change(call):
    if not _require_admin(call):
        return
    action, token = call.data.split('_', 1)
    pending = _pending_price_changes.pop(token, None)
    if not pending:
        bot.answer_callback_query(call.id, "This price change expired.")
        return
    if action == 'priceconfirm':
        ch_id, plan, price = pending['channel_id'], pending['plan'], pending['price']
        channels_col.update_one({'channel_id': ch_id}, {'$set': {f'plans.{plan}': price}})
        result = f"✅ Price updated to ₹{price} for the {format_label(plan)} plan."
    else:
        result = "✅ Price change canceled. The current price is unchanged."
    bot.answer_callback_query(call.id)
    edit_menu(call.message.chat.id, call.message.message_id, result)

@bot.callback_query_handler(func=lambda call: call.data.startswith('editdur_'))
def edit_duration_prompt(call):
    _, ch_id, t = call.data.split('_')
    bot.answer_callback_query(call.id)
    # Awaiting a text reply -> never auto-vanish, even though reached via button tap
    msg = send_prompt(ADMIN_ID, f"Send the new duration as `Days:Hours:Mins` for this plan (currently {format_label(t)}).\n\ne.g. `1:2:30` for 1 day 2 hours 30 mins, or send `lifetime` for permanent access:", parse_mode="Markdown")
    bot.register_next_step_handler(msg, save_new_duration, int(ch_id), t)

def save_new_duration(message, ch_id, old_t):
    try:
        new_t = parse_duration_only(message.text)
    except Exception:
        send_admin_reply("❌ Invalid duration. Please use `Days:Hours:Mins`, e.g. `1:2:30`, or `lifetime`. Use /channels to try again.")
        return
    ch_data = channels_col.find_one({"channel_id": ch_id})
    price = ch_data['plans'].get(old_t)
    if price is None:
        send_admin_reply("❌ That plan no longer exists.")
        return
    # Remove old key, add new key with the same price
    channels_col.update_one({"channel_id": ch_id}, {"$unset": {f"plans.{old_t}": ""}})
    channels_col.update_one({"channel_id": ch_id}, {"$set": {f"plans.{new_t}": price}})
    # Keep its position in plan_order (rename shouldn't silently move it to the end)
    order = ch_data.get('plan_order') or []
    if old_t in order:
        order = [new_t if k == old_t else k for k in order]
        channels_col.update_one({"channel_id": ch_id}, {"$set": {"plan_order": order}})
    send_admin_reply(f"✅ Duration updated to {format_label(new_t)} (price stays ₹{price}).")

@bot.callback_query_handler(func=lambda call: call.data.startswith('delplan_'))
def delete_plan(call):
    if not _require_admin(call):
        return
    _, ch_id, t = call.data.split('_')
    ch_id = int(ch_id)
    ch_data = channels_col.find_one({'channel_id': ch_id})
    if not ch_data or t not in (ch_data.get('plans') or {}):
        bot.answer_callback_query(call.id, "Plan not found.")
        return
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ Delete Plan", callback_data=f"delplanconfirm_{ch_id}_{t}"))
    markup.add(InlineKeyboardButton("Cancel", callback_data=f"editplan_{ch_id}_{t}"))
    bot.answer_callback_query(call.id)
    edit_menu(call.message.chat.id, call.message.message_id,
              f"Delete {format_label(t)} — ₹{ch_data['plans'][t]}? This cannot be undone.",
              reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data.startswith('delplanconfirm_'))
def delete_plan_confirmed(call):
    if not _require_admin(call):
        return
    _, ch_id, t = call.data.split('_')
    ch_id = int(ch_id)
    ch_data = channels_col.find_one({'channel_id': ch_id})
    if not ch_data or t not in (ch_data.get('plans') or {}):
        bot.answer_callback_query(call.id, "Plan not found.")
        return
    channels_col.update_one({"channel_id": ch_id}, {"$unset": {f"plans.{t}": ""}})
    channels_col.update_one({"channel_id": ch_id}, {"$pull": {"plan_order": t}})
    bot.answer_callback_query(call.id, "Plan deleted.")
    # Refresh the edit-plans menu
    fake_call = call
    fake_call.data = f"editplans_{ch_id}"
    edit_plans_menu(fake_call)

@bot.callback_query_handler(func=lambda call: call.data.startswith('addplan_'))
def add_plan_prompt(call):
    ch_id = int(call.data.split('_')[1])
    bot.answer_callback_query(call.id)
    # Awaiting a text reply -> never auto-vanish, even though reached via button tap
    msg = send_prompt(ADMIN_ID, "Send the new plan in format `Days:Hours:Mins:Price`.\n\nExample: `0:3:0:49` (3 hours for ₹49)\n\nFor a permanent plan, use `lifetime:Price`, e.g. `lifetime:999`", parse_mode="Markdown")
    bot.register_next_step_handler(msg, save_new_plan, ch_id)

def save_new_plan(message, ch_id):
    try:
        total_minutes, price = parse_duration_and_price(message.text)
        channels_col.update_one({"channel_id": ch_id}, {"$set": {f"plans.{total_minutes}": price}})
        # New plans are appended at the end of the display order automatically since
        # get_ordered_plan_items() appends anything not yet in plan_order — no explicit
        # push needed here, this just keeps plan_order from drifting if it already exists.
        send_admin_reply(f"✅ New plan added: {format_label(total_minutes)} — ₹{price}")
    except Exception:
        send_admin_reply("❌ Invalid format. Please use `Days:Hours:Mins:Price` or `lifetime:Price`. Use /channels to try again.")

# --- USER: SHOPPING CART ---

@bot.callback_query_handler(func=lambda call: call.data.startswith('cartadd_'))
def cart_add_handler(call):
    record_seen_user(call.from_user)
    _, ch_id, t = call.data.split('_')
    ch_id = int(ch_id)
    ch_data = add_to_cart(call.from_user.id, ch_id, t)
    bot.answer_callback_query(call.id, "Added to cart! 🛒")
    if not ch_data:
        edit_menu(call.message.chat.id, call.message.message_id, "❌ That plan is no longer available.",
                  reply_markup=InlineKeyboardMarkup().add(InlineKeyboardButton("😍 𝗕𝗿𝗼𝘄𝘀𝗲 𝗖𝗵𝗮𝗻𝗻𝗲𝗹𝘀", callback_data="cart_browse")),
                  message_obj=call.message)
        return
    # Option selected -> the plan-picker message instantly becomes the cart summary (no lingering message)
    text, markup = build_cart_summary(call.from_user.id)
    try:
        edit_menu(call.message.chat.id, call.message.message_id, text, reply_markup=markup, parse_mode="HTML", message_obj=call.message)
    except Exception as e:
        print(f"[cart_add] edit_menu failed: {e}")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        bot.send_message(call.message.chat.id, text, reply_markup=markup, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data == "cart_view")
def cart_view_handler(call):
    bot.answer_callback_query(call.id)
    text, markup = build_cart_summary(call.from_user.id)
    try:
        edit_menu(call.message.chat.id, call.message.message_id, text, reply_markup=markup, parse_mode="HTML", message_obj=call.message)
    except Exception as e:
        print(f"[cart_view] edit_menu failed: {e}")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        bot.send_message(call.message.chat.id, text, reply_markup=markup, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data == "cart_browse")
def cart_browse_handler(call):
    bot.answer_callback_query(call.id)
    try:
        edit_all_channels(call.message.chat.id, call.message.message_id, call.from_user.id, message_obj=call.message, back_to_menu=True)
    except Exception as e:
        print(f"[cart_browse] edit_all_channels failed: {e}")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        show_all_channels(call.message.chat.id, call.from_user.id)

@bot.callback_query_handler(func=lambda call: call.data == "cart_clear_ask")
def cart_clear_ask_handler(call):
    bot.answer_callback_query(call.id)
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ 𝗬𝗲𝘀, 𝗖𝗹𝗲𝗮𝗿 𝗖𝗮𝗿𝘁", callback_data="cart_clear_confirm"))
    markup.add(InlineKeyboardButton("❌ Cancel", callback_data="cart_view"))
    try:
        edit_menu(call.message.chat.id, call.message.message_id, "⚠️ Clear your entire cart?", reply_markup=markup, message_obj=call.message)
    except Exception as e:
        print(f"[cart_clear_ask] edit_menu failed: {e}")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        bot.send_message(call.message.chat.id, "⚠️ Clear your entire cart?", reply_markup=markup)

@bot.callback_query_handler(func=lambda call: call.data == "cart_clear_confirm")
def cart_clear_confirm_handler(call):
    user_carts[call.from_user.id] = []
    _clear_persisted_cart(call.from_user.id)
    bot.answer_callback_query(call.id, "Cart cleared.")
    try:
        edit_all_channels(call.message.chat.id, call.message.message_id, call.from_user.id, message_obj=call.message, back_to_menu=True)
    except Exception as e:
        print(f"[cart_clear_confirm] edit_all_channels failed: {e}")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        show_all_channels(call.message.chat.id, call.from_user.id)


# --- USER: CHECKOUT & PAYMENT ---

QR_BRAND_HEX = (11, 83, 148)    # deep blue — the QR's data modules
QR_ACCENT_HEX = (5, 51, 102)    # darker navy — the three corner finder patterns
QR_BRAND_CSS = '#0B5394'
QR_ACCENT_CSS = '#053366'
QR_LOGO_TEXT = 'AB'
_BASE_DIR = os.path.dirname(os.path.abspath(globals()['__file__'])) if '__file__' in globals() else os.getcwd()
_BUNDLED_FONT = os.path.join(_BASE_DIR, 'assets', 'fonts', 'Poppins-Bold.ttf')

# Curated dark palettes for the payment QR. A different colour is picked at random
# on every QR generation so each invoice looks distinct while staying scannable.
QR_COLOR_PALETTES = [
    ((11, 83, 148), (5, 51, 102), '#0B5394', '#053366'),  # deep blue
    ((11, 100, 60), (4, 62, 36), '#0B643C', '#043E24'),  # forest green
    ((132, 20, 66), (82, 8, 38), '#841442', '#520826'),  # crimson
    ((90, 24, 154), (54, 12, 96), '#5A189A', '#360C60'),  # royal purple
    ((146, 58, 0), (92, 34, 0), '#923A00', '#5C2200'),   # burnt orange
    ((0, 77, 105), (0, 46, 64), '#004D69', '#002E40'),   # teal
    ((72, 45, 120), (42, 26, 72), '#482D78', '#2A1A48'), # violet
    ((104, 72, 0), (62, 42, 0), '#684800', '#3E2A00'),   # amber-brown
]

def _qr_logo_font(size):
    """Bold font for the 'AB' logo: prefer the bundled Poppins-Bold, else a system
    TTF, else Pillow's scalable built-in default font."""
    for path in (_BUNDLED_FONT,
                 '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
                 '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
                 '/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf',
                 '/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf'):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()

def _make_ab_logo(size, brand_hex=QR_BRAND_HEX):
    """Render a crisp rounded-square 'AB' logo: soft drop shadow, clean white tile
    with a thin brand ring, and bold brand-blue text — all anti-aliased for a
    sharp, modern look. Transparent background, ready for pasting."""
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    radius = int(size * 0.26)
    ring = max(2, int(size * 0.03))
    shadow_offset = max(2, int(size * 0.045))
    pad = shadow_offset + 2

    # 1) Soft shadow layer (subtle navy haze beneath the tile)
    shadow = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [pad, pad + shadow_offset, size - 1 - pad, size - 1 - pad + shadow_offset],
        radius=radius, fill=(11, 83, 148, 70))
    shadow = shadow.filter(ImageFilter.GaussianBlur(max(2, size // 40)))
    img.alpha_composite(shadow)

    # 2) Clean white tile with a thin brand ring
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [pad, pad, size - 1 - pad, size - 1 - pad], radius=radius,
        fill=(255, 255, 255, 255), outline=brand_hex + (255,), width=ring)

    # 3) Bold 'AB' in brand blue, optically centered
    font = _qr_logo_font(int(size * 0.46))
    draw = ImageDraw.Draw(img)
    bbox = draw.textbbox((0, 0), QR_LOGO_TEXT, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]),
              QR_LOGO_TEXT, fill=brand_hex + (255,), font=font)
    return img

def _make_payment_qr(upi_id, amount):
    """Generate a styled, logo-embedded payment QR (UPI deep link) as a BytesIO
    PNG stream ready for send_photo. High error correction keeps the centered
    'AB' logo from breaking scanning; a crisp scale + two-tone finder patterns
    give it a sharp, modern look. A random colour palette is picked on every
    call so each generated QR looks different."""
    data = f"upi://pay?pa={upi_id}&am={amount}&cu=INR"
    brand_hex, accent_hex, brand_css, accent_css = random.choice(QR_COLOR_PALETTES)
    buf = io.BytesIO()
    if segno is not None:
        segno.make(data, error='h').save(
            buf, kind='png', scale=14, border=3,
            dark=brand_css, light='#FFFFFF',
            finder_dark=accent_css, finder_light='#FFFFFF')
        buf.seek(0)
        img = Image.open(buf).convert('RGB')
    elif qrcode is not None:
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=10, border=3)
        qr.add_data(data)
        qr.make(fit=True)
        img = qr.make_image(fill_color=brand_css, back_color="white").convert('RGB')
    else:
        raise RuntimeError("No QR code library (segno or qrcode) available.")
    logo = _make_ab_logo(int(img.size[0] * 0.23), brand_hex=brand_hex)
    img.paste(logo, ((img.size[0] - logo.size[0]) // 2, (img.size[1] - logo.size[1]) // 2), logo)
    out = io.BytesIO()
    img.save(out, format='PNG')
    out.seek(0)
    return out

@bot.callback_query_handler(func=lambda call: call.data == "cart_checkout")
def cart_checkout_handler(call):
    user_id = call.from_user.id
    items = get_cart(user_id)
    bot.answer_callback_query(call.id)
    if not items:
        edit_all_channels(call.message.chat.id, call.message.message_id, user_id, back_to_menu=True)
        return

    total = cart_total(items)
    discount, grand_total = bundle_discount(items)
    cancel_delete(call.message.chat.id, call.message.message_id)
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    result = pending_checkouts_col.insert_one({
        "user_id": user_id, "items": items, "total": total,
        "discount": discount, "grand_total": grand_total,
        "created_at": datetime.now()
    })
    token = str(result.inserted_id)
    _clear_persisted_cart(user_id)
    lines = [f"• {escape(i['name'])} — {escape(format_label(i['t']))} — ₹{i['price']}" for i in items]
    caption = ("🧾 <b>Checkout Summary</b>\n" + "\n".join(lines) +
               f"\n\n💰 <b>Total to pay: ₹{grand_total}</b>\nUPI ID: <code>{UPI_ID}</code>\n\n"
               "<b><i>Complete the payment, then tap 'I Have Paid' and send your receipt screenshot 👇</i></b>")
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton(
        "✓ 𝙄 𝙃𝙖𝙫𝙚 𝙋𝙖𝙞𝙙", callback_data=f"coutpaid_{token}", style="success",
    ))
    markup.add(InlineKeyboardButton("❌ 𝗖𝗮𝗻𝗰𝗲𝗹 𝗣𝗮𝘆𝗺𝗲𝗻𝘁", callback_data=f"coutcancel_{token}"))
    contact_url = contact_admin_url()
    if contact_url:
        markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
    try:
        qr_file = _make_payment_qr(UPI_ID, grand_total)
        msg = bot.send_photo(call.message.chat.id, InputFile(qr_file, 'payment_qr.png'),
                             caption=caption, reply_markup=markup, parse_mode="HTML")
        schedule_delete(call.message.chat.id, msg.message_id, QR_SHOW_SECONDS)
    except Exception:
        pending_checkouts_col.delete_one({"_id": ObjectId(token)})
        _persist_cart(user_id)
        edit_menu(call.message.chat.id, call.message.message_id,
                  "❌ Couldn't show the payment QR right now. Please try again.",
                  reply_markup=InlineKeyboardMarkup().add(InlineKeyboardButton("😍 𝗕𝗿𝗼𝘄𝘀𝗲 𝗖𝗵𝗮𝗻𝗻𝗲𝗹𝘀", callback_data="cart_browse")),
                  message_obj=call.message)
        return

@bot.callback_query_handler(func=lambda call: call.data.startswith('obcheckout_'))
def bundle_checkout_handler(call):
    bundle_id = _safe_bundle_id(call.data.split('_', 1)[1])
    bundle = _bundle_doc(bundle_id)
    channels = _bundle_channels(bundle) if bundle and bundle.get('enabled') else []
    if not bundle or not channels or int(bundle.get('price', 0)) <= 0:
        bot.answer_callback_query(call.id, "This offer is no longer available.", show_alert=True)
        return
    bot.answer_callback_query(call.id)
    _proceed_bundle_payment(call.message.chat.id, call.message.message_id, bundle)

def _send_bundle_preview(chat_id, message_id, bundle, channels):
    """Send bundle channel preview media and descriptions before payment."""
    preview_items = []
    description_parts = []
    
    for ch in channels:
        media = _channel_preview_media(ch)
        if media:
            for item in media:
                preview_items.append((ch, item))
        else:
            desc = ch.get('description')
            if desc:
                description_parts.append(f"😍 <b>{escape(ch.get('name', 'Channel'))}</b>\n{escape(desc)}")
    
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ Proceed to Payment", callback_data=f"obpay_{bundle['bundle_id']}"))
    markup.add(InlineKeyboardButton("⬅️ 𝗕𝗮𝗰𝗸 𝘁𝗼 𝗢𝗳𝗳𝗲𝗿𝘀", callback_data="main_obundles"))
    
    try:
        if preview_items:
            # Telegram albums accept at most ten items; split larger previews into albums.
            for start in range(0, len(preview_items), 10):
                batch = preview_items[start:start + 10]
                if len(batch) == 1 or any(item.get('type') == 'document' for _, item in batch):
                    for offset, (ch, item) in enumerate(batch):
                        caption = (
                            f"🎉 <b>{escape(bundle.get('title', 'Offer Preview'))}</b>\n\n"
                            f"<b>{escape(ch.get('name', 'Channel'))}</b>"
                            if start == 0 and offset == 0 else
                            f"<b>{escape(ch.get('name', 'Channel'))}</b>"
                        )
                        media_msg = _send_preview_media(
                            chat_id, item, caption, parse_mode='HTML',
                        )
                        schedule_delete(chat_id, media_msg.message_id, MENU_VANISH_SECONDS)
                    continue
                media_group = []
                for idx, (ch, item) in enumerate(batch):
                    caption = None
                    if start == 0 and idx == 0:
                        caption = (f"🎉 <b>{escape(bundle.get('title', 'Offer Preview'))}</b>\n\n"
                                   f"<b>Included channels:</b> {len(channels)}\n\nSwipe to see previews 👇")
                    media_group.append(_preview_input_media(
                        item['type'], item['file_id'], caption=caption,
                        parse_mode='HTML' if caption else None,
                    ))
                for media_msg in bot.send_media_group(chat_id, media_group):
                    schedule_delete(chat_id, media_msg.message_id, MENU_VANISH_SECONDS)
            
            # Send descriptions for channels without screenshots
            if description_parts:
                desc_text = "\n\n".join(description_parts)
                bot.send_message(chat_id, desc_text, parse_mode="HTML")
            
            # Send the proceed button
            preview_msg = bot.send_message(chat_id, 
                f"💰 <b>Fixed price: ₹{int(bundle.get('price', 0))}</b>\n\n"
                "Tap below to proceed to payment 👇",
                reply_markup=markup, parse_mode="HTML")
        else:
            # No screenshots, just send descriptions
            if description_parts:
                desc_text = "\n\n".join(description_parts)
            else:
                desc_text = f"🎉 <b>{escape(bundle.get('title', 'Offer'))}</b>\n\nNo channel previews available."
            
            preview_msg = bot.send_message(chat_id, desc_text, reply_markup=markup, parse_mode="HTML")
        
        schedule_delete(chat_id, preview_msg.message_id, MENU_VANISH_SECONDS)
    except Exception as e:
        print(f"[bundle_preview] error: {e}")
        # Fallback: proceed directly to payment
        try:
            _proceed_bundle_payment(chat_id, message_id, bundle)
        except Exception as inner_e:
            print(f"[bundle_preview] fallback payment also failed: {inner_e}")
            edit_menu(chat_id, message_id, "❌ Couldn't load the offer preview. Please try again.")

@bot.callback_query_handler(func=lambda call: call.data.startswith('obpay_'))
def bundle_proceed_payment_handler(call):
    bundle_id = _safe_bundle_id(call.data.split('_', 1)[1])
    bundle = _bundle_doc(bundle_id)
    channels = _bundle_channels(bundle) if bundle and bundle.get('enabled') else []
    if not bundle or not channels or int(bundle.get('price', 0)) <= 0:
        bot.answer_callback_query(call.id, "This offer is no longer available.", show_alert=True)
        return
    bot.answer_callback_query(call.id)
    _proceed_bundle_payment(call.message.chat.id, call.message.message_id, bundle)

def _proceed_bundle_payment(chat_id, message_id, bundle):
    """Show the payment QR for the bundle."""
    channels = _bundle_channels(bundle)
    snapshot = [{'channel_id': int(ch['channel_id']), 'name': ch['name']} for ch in channels]
    doc = {
        'user_id': chat_id, 'bundle_id': bundle['bundle_id'],
        'bundle_title': bundle.get('title', 'Offer'), 'items': snapshot,
        'duration_minutes': bundle.get('duration_minutes'), 'amount': int(bundle['price']),
        'created_at': datetime.now()
    }
    token = str(pending_offer_bundle_checkouts_col.insert_one(doc).inserted_id)
    short_description = escape((bundle.get('description') or '').strip()[:300])
    caption = (f"🧾 <b>{escape((bundle.get('title') or 'Offer')[:100])}</b>\n\n"
               f"{short_description + chr(10) + chr(10) if short_description else ''}"
               f"📦 Includes <b>{len(snapshot)} groups/channels</b>\n"
               f"⏱ Duration: <b>{escape(_bundle_duration_label(bundle))}</b>\n"
               f"💰 <b>Fixed price: ₹{int(bundle['price'])}</b>\nUPI ID: <code>{UPI_ID}</code>\n\n"
               "Complete the payment, tap 'I Have Paid', then send the receipt screenshot.")
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton(
        "✓ 𝙄 𝙃𝙖𝙫𝙚 𝙋𝙖𝙞𝙙", callback_data=f"obpaid_{token}", style="success",
    ))
    markup.add(InlineKeyboardButton("❌ 𝗖𝗮𝗻𝗰𝗲𝗹 𝗣𝗮𝘆𝗺𝗲𝗻𝘁", callback_data=f"obcancel_{token}"))
    try:
        qr_file = _make_payment_qr(UPI_ID, int(bundle['price']))
        msg = bot.send_photo(chat_id, InputFile(qr_file, 'offer_payment_qr.png'),
                             caption=caption, reply_markup=markup, parse_mode='HTML')
        schedule_delete(chat_id, msg.message_id, QR_SHOW_SECONDS)
    except Exception:
        pending_offer_bundle_checkouts_col.delete_one({'_id': ObjectId(token)})
        edit_menu(chat_id, message_id, "❌ Couldn't show the payment QR. Please try again.")

@bot.callback_query_handler(func=lambda call: call.data.startswith('obcancel_'))
def bundle_cancel_handler(call):
    token = call.data.split('_', 1)[1]
    pending_offer_bundle_checkouts_col.delete_one({'_id': ObjectId(token)})
    bot.answer_callback_query(call.id, "Payment cancelled.")
    _render_user_bundles(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('obpaid_'))
def bundle_paid_handler(call):
    token = call.data.split('_', 1)[1]
    bot.answer_callback_query(call.id, "Send your payment screenshot now.")
    schedule_delete(call.message.chat.id, call.message.message_id, PAYMENT_VANISH_SECONDS)
    msg = send_prompt(call.message.chat.id, "📸 Drop the payment receipt screenshot now, or type /cancel.")
    bot.register_next_step_handler(msg, receive_bundle_screenshot, token)

def receive_bundle_screenshot(message, token):
    if message.text and message.text.strip().lower() in ('/cancel', 'cancel', '/stop', 'stop'):
        pending_offer_bundle_checkouts_col.delete_one({'_id': ObjectId(token), 'user_id': message.from_user.id})
        send_command_reply(message, "✅ Offer payment cancelled.")
        return
    doc = pending_offer_bundle_checkouts_col.find_one({'_id': ObjectId(token), 'user_id': message.from_user.id})
    if not doc:
        bot.send_message(message.chat.id, "❌ This offer checkout has expired or was already processed.")
        return
    if not message.photo:
        msg = send_prompt(message.chat.id, "❌ Please send a receipt screenshot, or type /cancel.")
        bot.register_next_step_handler(msg, receive_bundle_screenshot, token)
        return
    pending_offer_bundle_checkouts_col.update_one({'_id': ObjectId(token)}, {'$set': {
        'screenshot_file_id': message.photo[-1].file_id, 'user_chat_id': message.chat.id,
        'user_receipt_message_id': message.message_id,
        'user_name': message.from_user.first_name, 'user_username': message.from_user.username,
    }})
    caption = ("🔔 *Offer Payment Verification Required!*\n\n"
               f"User: {escape_markdown(message.from_user.first_name)}\n"
               f"User ID: `{message.from_user.id}`\n\n"
               f"Offer: *{escape_markdown(doc.get('bundle_title', 'Offer'))}*\n"
               f"Included groups/channels: *{len(doc.get('items', []))}*\n"
               f"Fixed total: *₹{doc.get('amount', 0)}*")
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ 𝘼𝙥𝙥𝙧𝙤𝙫𝙚 𝙊𝙛𝙛𝙚𝙧", callback_data=f"obapp_{token}"))
    markup.add(InlineKeyboardButton("❌ 𝗥𝗲𝗷𝗲𝗰𝘁", callback_data=f"obrej_{token}"))
    try:
        admin_msg = bot.send_photo(ADMIN_ID, doc['screenshot_file_id'], caption=caption, reply_markup=markup, parse_mode='Markdown', vanish_delay=None)
    except Exception:
        admin_msg = bot.send_message(ADMIN_ID, caption, reply_markup=markup, parse_mode='Markdown', vanish_delay=None)
    _record_payment_reply_route(
        admin_msg, message.chat.id, message.from_user.id, token, "offer", message.message_id,
    )
    conf = bot.send_message(message.chat.id, _build_receipt_pending_message(is_offer=True), vanish_delay=None)
    pending_review_messages[token] = {'user_chat_id': message.chat.id, 'user_msg_id': conf.message_id,
                                      'admin_chat_id': ADMIN_ID, 'admin_msg_id': getattr(admin_msg, 'message_id', None)}

@bot.callback_query_handler(func=lambda call: call.data.startswith('obrej_'))
def bundle_reject_handler(call):
    if not _require_admin(call):
        return
    token = call.data.split('_', 1)[1]
    doc = pending_offer_bundle_checkouts_col.find_one({'_id': ObjectId(token)})
    if doc:
        user_markup = InlineKeyboardMarkup()
        contact_url = contact_admin_url() or (f"tg://user?id={ADMIN_ID}" if ADMIN_ID else None)
        if contact_url:
            user_markup.add(InlineKeyboardButton("📞 Contact Admin", url=contact_url))
        try:
            bot.send_message(
                doc['user_id'],
                _build_payment_rejected_message(is_offer=True),
                reply_markup=user_markup if contact_url else None,
                vanish_delay=None,
            )
        except Exception: pass
        pending_offer_bundle_checkouts_col.delete_one({'_id': ObjectId(token)})
    _clear_pending_review_messages(token, current_admin_msg_id=call.message.message_id)
    bot.answer_callback_query(call.id, "Rejected.")
    user_name = doc.get('user_name', 'User') if doc else 'User'
    user_username = doc.get('user_username') if doc else None
    user_id = doc.get('user_id') if doc else ''
    u_tag = f"@{user_username}" if user_username else (user_name if user_name else f"ID: {user_id}")
    caption = (
        f"❌ Rejected ({u_tag})\n\n"
        f"👤 User: {escape_markdown(user_name)}\n"
        f"🆔 User ID: `{user_id}`\n\n"
        f"⏳ This message will vanish in 5 minutes."
    )
    _update_review_message(call.message.chat.id, call.message.message_id, caption,
                           is_photo=bool(getattr(call.message, 'photo', None)),
                           delay=APPROVED_VANISH_SECONDS, message_obj=call.message)

@bot.callback_query_handler(func=lambda call: call.data.startswith('obapp_'))
def bundle_approve_handler(call):
    if not _require_admin(call):
        return
    token = call.data.split('_', 1)[1]
    doc = pending_offer_bundle_checkouts_col.find_one({'_id': ObjectId(token)})
    if not doc:
        bot.answer_callback_query(call.id, "Already processed or expired."); return
    bot.answer_callback_query(call.id, "Approving offer...")
    user_id = int(doc['user_id']); result_lines = []; errors = []
    join_markup = InlineKeyboardMarkup(row_width=1)
    duration = doc.get('duration_minutes')
    for item in doc.get('items', []):
        ch_id = _resolve_replaced_channel_id(item['channel_id']); name = item.get('name', str(ch_id))
        if not channels_col.find_one({'channel_id': ch_id, 'admin_id': ADMIN_ID}):
            errors.append(f"• {escape_markdown(name)}: channel is no longer managed"); continue
        try:
            try: bot.unban_chat_member(ch_id, user_id, only_if_banned=True)
            except Exception: pass
            if duration == 'lifetime':
                link = _create_bound_access_invite(ch_id, user_id)
                users_col.update_one({'user_id': user_id, 'channel_id': ch_id}, {'$set': {
                    'expiry': None, 'lifetime': True, 'subscription_type': 'bundle',
                    'bundle_id': doc['bundle_id'], 'reminded_24h': True, 'reminded_1h': True, 'reminded_7d': True}}, upsert=True)
                result_lines.append(f"• {escape_markdown(name)} — Lifetime")
            else:
                expiry = datetime.now() + timedelta(minutes=int(duration)); link = _create_bound_access_invite(ch_id, user_id, int(expiry.timestamp()))
                users_col.update_one({'user_id': user_id, 'channel_id': ch_id}, {'$set': {
                    'expiry': expiry.timestamp(), 'lifetime': False, 'subscription_type': 'bundle',
                    'bundle_id': doc['bundle_id'], 'reminded_24h': False, 'reminded_1h': False, 'reminded_7d': False}}, upsert=True)
                result_lines.append(f"• {escape_markdown(name)} — {format_label(duration)}")
            join_label = "🔗 Join Now" if len(doc.get('items', [])) == 1 else f"🔗 Join {str(name)[:48]}"
            users_col.update_one(
                {"user_id": user_id, "channel_id": ch_id},
                {"$set": {"invite_link": link.invite_link}, "$addToSet": {"invite_links": link.invite_link}},
            )
            join_markup.add(InlineKeyboardButton(join_label, url=link.invite_link))
        except Exception as e:
            errors.append(f"• {escape_markdown(name)}: {e}")
    payments_col.insert_one({'user_id': user_id, 'channel_id': None, 'minutes': duration,
                             'amount': int(doc['amount']), 'bundle_id': doc['bundle_id'],
                             'purchase_type': 'bundle', 'timestamp': datetime.now()})
    counters_col.update_one({'_id': 'stats'}, {'$inc': {'total_sales': 1, 'total_revenue': int(doc['amount'])}}, upsert=True)

    # Store approved payment details and screenshot in MongoDB
    try:
        approved_payments_col.insert_one({
            "payment_type": "bundle",
            "checkout_id": str(doc.get('_id', token)),
            "bundle_id": doc.get('bundle_id'),
            "bundle_title": doc.get('bundle_title', 'Offer'),
            "user_id": user_id,
            "user_name": doc.get('user_name', 'User'),
            "user_username": doc.get('user_username'),
            "items": doc.get('items', []),
            "duration_minutes": duration,
            "total": int(doc.get('amount', 0)),
            "screenshot_file_id": doc.get('screenshot_file_id'),
            "approved_at": datetime.now(),
            "status": "approved",
        })
    except Exception as e:
        print(f"[approved_payments] Error saving bundle approval record: {e}")

    pending_offer_bundle_checkouts_col.delete_one({'_id': ObjectId(token)})
    _clear_pending_review_messages(token, current_admin_msg_id=call.message.message_id)
    if result_lines:
        bot.send_message(
            user_id,
            _build_payment_approved_message("🥳 *Offer Payment Approved!*", result_lines, "Tap below to join:"),
            reply_markup=join_markup, parse_mode='Markdown', vanish_delay=None,
        )
    if errors:
        bot.send_message(user_id, "⚠️ Some offer channels could not be activated:\n" + '\n'.join(errors))

    user_name = doc.get('user_name', 'User')
    user_username = doc.get('user_username')
    u_tag = f"@{user_username}" if user_username else (user_name if user_name else f"ID: {user_id}")
    caption = (
        f"✅ Approved successfully ({u_tag})\n\n"
        f"👤 User: {escape_markdown(user_name)}\n"
        f"🆔 User ID: `{user_id}`\n"
        f"🎁 Offer: *{escape_markdown(doc.get('bundle_title', 'Offer'))}*\n"
        f"💰 Total: *₹{doc.get('amount', 0)}*\n\n"
        f"⏳ This message will vanish in 5 minutes."
    )
    _update_review_message(call.message.chat.id, call.message.message_id, caption,
                           is_photo=bool(getattr(call.message, 'photo', None)),
                           delay=APPROVED_VANISH_SECONDS, message_obj=call.message)
@bot.callback_query_handler(func=lambda call: call.data.startswith('coutpaid_'))
def cout_paid_handler(call):
    token = call.data.split('_', 1)[1]
    record_seen_user(call.from_user)
    bot.answer_callback_query(call.id, "✅ Got it! Please send your payment screenshot now.")

    # Keep QR alive for PAYMENT_VANISH_SECONDS (2 min) after 'I Have Paid' is tapped so the user
    # can still scan it if they need to go back and complete the payment.
    schedule_delete(call.message.chat.id, call.message.message_id, PAYMENT_VANISH_SECONDS)

    # Keep the screenshot prompt visible until the user responds or cancels.
    msg = send_prompt(call.message.chat.id,
        "📸 Drop your payment receipt screenshot now.\n\n"
        "If you tapped 'I Have Paid' by mistake, type /cancel.")
    bot.register_next_step_handler(msg, receive_cart_screenshot, token)

def receive_cart_screenshot(message, token):
    # Let the user bail out of the payment flow at any point instead of being stuck
    if message.text and message.text.strip().lower() in ('/cancel', 'cancel', '/cancle', 'cancle', '/stop', 'stop', '/abort', 'abort'):
        if _cancel_pending_checkout(token, message.from_user.id):
            send_command_reply(message, "✅ Payment cancelled. Your items are back in your cart.")
        else:
            send_command_reply(message, "This checkout is no longer active.")
        show_all_channels(message.chat.id, message.from_user.id)
        return

    if not message.photo:
        msg = send_prompt(message.chat.id,
            "❌ That doesn't look like a photo. Send a screenshot image of your payment receipt.\n\n"
            "If you tapped 'I Have Paid' by mistake, type /cancel.")
        bot.register_next_step_handler(msg, receive_cart_screenshot, token)
        return

    try:
        doc = pending_checkouts_col.find_one({"_id": ObjectId(token)})
    except Exception:
        doc = None
    if not doc:
        bot.send_message(message.chat.id, "❌ This checkout has expired or was already processed. Use /buy to start again.")
        return

    user = message.from_user
    file_id = message.photo[-1].file_id  # highest resolution version

    try:
        pending_checkouts_col.update_one(
            {"_id": ObjectId(token)},
            {"$set": {
                "screenshot_file_id": file_id,
                "user_chat_id": message.chat.id,
                "user_receipt_message_id": message.message_id,
                "user_name": user.first_name,
                "user_username": user.username,
            }}
        )
    except Exception:
        pass

    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ 𝘼𝙥𝙥𝙧𝙤𝙫𝙚 𝘼𝙡𝙡", callback_data=f"coutapp_{token}"))
    markup.add(InlineKeyboardButton("❌ 𝗥𝗲𝗷𝗲𝗰𝘁", callback_data=f"coutrej_{token}"))

    username_tag = f"@{escape_markdown(user.username)}" if user.username else "No username"
    lines = [f"• {escape_markdown(i['name'])} — {format_label(i['t'])} — ₹{i['price']}" for i in doc['items']]
    caption = (
        "🔔 *Payment Verification Required!*\n\n"
        f"User: {escape_markdown(user.first_name)} ({username_tag})\n"
        f"User ID: `{user.id}`\n\n"
        + "\n".join(lines) +
        f"\n\n💰 *Total: ₹{doc['total']}*"
    )
    # Not auto-vanished yet: only vanishes shortly AFTER the admin approves/rejects (see below)
    try:
        admin_msg = bot.send_photo(ADMIN_ID, file_id, caption=caption, reply_markup=markup, parse_mode="Markdown", vanish_delay=None)
    except Exception as e:
        # Photo delivery failed — fall back to a text summary for the admin instead of aborting
        try:
            text_caption = (
                "🔔 *Payment Verification Required!* (screenshot delivery failed)\n\n"
                f"User: {escape_markdown(user.first_name)} ({username_tag})\n"
                f"User ID: `{user.id}`\n\n"
                + "\n".join(lines) +
                f"\n\n💰 *Total: ₹{doc['total']}*"
            )
            admin_msg = bot.send_message(ADMIN_ID, text_caption, reply_markup=markup, parse_mode="Markdown", vanish_delay=None)
        except Exception:
            admin_msg = None
    _record_payment_reply_route(
        admin_msg, message.chat.id, user.id, token, "cart", message.message_id,
    )

    contact_url = contact_admin_url()
    u_markup = InlineKeyboardMarkup()
    if contact_url:
        u_markup.add(InlineKeyboardButton("📞 𝘾𝙤𝙣𝙩𝙖𝙘𝙩 𝘼𝙙𝙢𝙞𝙣", url=contact_url))
    conf_msg = bot.send_message(message.chat.id, _build_receipt_pending_message(), reply_markup=u_markup, vanish_delay=None)
    pending_review_messages[token] = {
        'user_chat_id': message.chat.id,
        'user_msg_id': conf_msg.message_id,
        'admin_chat_id': ADMIN_ID,
        'admin_msg_id': getattr(admin_msg, 'message_id', None),
    }

    # Cart has now moved into the pending checkout — clear it so a fresh /buy starts empty
    user_carts.pop(message.from_user.id, None)
    _clear_persisted_cart(message.from_user.id)

def _restore_cart_items(user_id, items):
    """Put cancelled checkout items back into the user's cart, without creating duplicates."""
    cart = get_cart(user_id)
    existing = {(i['channel_id'], i['t']) for i in cart}
    for i in items:
        key = (i['channel_id'], i['t'])
        if key not in existing:
            cart.append(i)
            existing.add(key)
    _persist_cart(user_id)

def _cancel_pending_checkout(token, user_id):
    """Delete a pending checkout owned by `user_id`, restoring its items to the cart.
    Returns True if a checkout was cancelled."""
    try:
        doc = pending_checkouts_col.find_one({"_id": ObjectId(token)})
    except Exception:
        doc = None
    if not doc:
        return False
    try:
        if int(doc.get('user_id', -1)) != int(user_id):
            return False
    except (TypeError, ValueError):
        return False
    try:
        _restore_cart_items(user_id, doc.get('items', []))
    except Exception:
        pass
    try:
        pending_checkouts_col.delete_one({"_id": ObjectId(token)})
    except Exception:
        pass
    return True

@bot.callback_query_handler(func=lambda call: call.data.startswith('coutcancel_'))
def cout_cancel_handler(call):
    token = call.data.split('_', 1)[1]
    bot.answer_callback_query(call.id, "Payment cancelled.")
    _cancel_pending_checkout(token, call.from_user.id)
    # Back to browsing — the QR photo message gets replaced by the channel list
    edit_all_channels(call.message.chat.id, call.message.message_id, call.from_user.id, message_obj=call.message, back_to_menu=True)

@bot.message_handler(commands=['cancel'])
def cancel_command_handler(message):
    """Abort any pending payment / checkout for this user and clear their cart."""
    user_id = message.from_user.id
    record_seen_user(message.from_user)
    cancelled = 0
    try:
        cancelled = pending_checkouts_col.delete_many({"user_id": user_id}).deleted_count
    except Exception:
        cancelled = 0
    try:
        cancelled += pending_offer_bundle_checkouts_col.delete_many({"user_id": user_id}).deleted_count
    except Exception:
        pass
    user_carts.pop(user_id, None)
    _clear_persisted_cart(user_id)
    if cancelled:
        send_command_reply(message, "✅ Payment cancelled. Your pending checkout has been removed. Use /buy to start again.")
    else:
        send_command_reply(message, "🤷‍♂️ No pending payment right now.")

@bot.callback_query_handler(func=lambda call: call.data.startswith('coutrej_'))
def cout_reject_handler(call):
    if not _require_admin(call):
        return
    token = call.data.split('_', 1)[1]
    bot.answer_callback_query(call.id, "Rejected.")
    try:
        doc = pending_checkouts_col.find_one({"_id": ObjectId(token)})
    except Exception:
        doc = None
    if doc:
        user_markup = InlineKeyboardMarkup()
        contact_url = contact_admin_url() or (f"tg://user?id={ADMIN_ID}" if ADMIN_ID else None)
        if contact_url:
            user_markup.add(InlineKeyboardButton("📞 Contact Admin", url=contact_url))
        try:
            bot.send_message(
                doc['user_id'],
                _build_payment_rejected_message(),
                reply_markup=user_markup if contact_url else None,
                vanish_delay=None,
            )
        except Exception:
            pass
        pending_checkouts_col.delete_one({"_id": ObjectId(token)})
    _clear_pending_review_messages(token, current_admin_msg_id=call.message.message_id)
    user_name = doc.get('user_name', 'User') if doc else 'User'
    user_username = doc.get('user_username') if doc else None
    user_id = doc.get('user_id') if doc else ''
    u_tag = f"@{user_username}" if user_username else (user_name if user_name else f"ID: {user_id}")
    caption = (
        f"❌ Rejected ({u_tag})\n\n"
        f"👤 User: {escape_markdown(user_name)}\n"
        f"🆔 User ID: `{user_id}`\n\n"
        f"⏳ This message will vanish in 5 minutes."
    )
    _update_review_message(call.message.chat.id, call.message.message_id, caption,
                           is_photo=bool(getattr(call.message, 'photo', None)),
                           delay=APPROVED_VANISH_SECONDS, message_obj=call.message)

# --- APPROVAL & EXPIRY ---

@bot.callback_query_handler(func=lambda call: call.data.startswith('coutapp_'))
def cout_approve_handler(call):
    if not _require_admin(call):
        return
    token = call.data.split('_', 1)[1]
    try:
        doc = pending_checkouts_col.find_one({"_id": ObjectId(token)})
    except Exception:
        doc = None
    if not doc:
        bot.answer_callback_query(call.id, "Already processed or expired.")
        return
    bot.answer_callback_query(call.id, "Approving...")

    u_id = doc['user_id']
    result_lines = []
    error_lines = []
    join_markup = InlineKeyboardMarkup(row_width=1)

    # Approve each channel independently so one failing channel (e.g. the bot lost admin
    # rights there) never aborts the whole checkout and leaves it stuck in between.
    for item in doc['items']:
        ch_id = _resolve_replaced_channel_id(item['channel_id'])
        t = item['t']
        price = item['price']
        name = item['name']
        try:
            # Unban the user first in case they were previously kicked/expired and are repurchasing.
            # remove_user_from_chat already unbans right after a kick, so this is just a safety
            # net for any user who was banned before that change.
            try:
                bot.unban_chat_member(ch_id, u_id, only_if_banned=True)
            except Exception:
                pass  # Not in channel / already not banned — safe to ignore

            if t == "lifetime":
                link = _create_bound_access_invite(ch_id, u_id)
                users_col.update_one(
                    {"user_id": u_id, "channel_id": ch_id},
                    {"$set": {"expiry": None, "lifetime": True, "reminded_24h": True, "reminded_1h": True, "reminded_7d": True}},
                    upsert=True
                )
                result_lines.append(f"• {escape_markdown(name)} — Lifetime ♾️")
            else:
                mins = int(t)
                expiry_datetime = datetime.now() + timedelta(minutes=mins)
                expiry_ts = int(expiry_datetime.timestamp())
                link = _create_bound_access_invite(ch_id, u_id, expiry_ts)
                users_col.update_one(
                    {"user_id": u_id, "channel_id": ch_id},
                    {"$set": {"expiry": expiry_datetime.timestamp(), "lifetime": False, "reminded_24h": False, "reminded_1h": False, "reminded_7d": False}},
                    upsert=True
                )
                result_lines.append(f"• {escape_markdown(name)} — {format_label(t)}")

            join_label = "🔗 Join Now" if len(doc.get('items', [])) == 1 else f"🔗 Join {str(name)[:48]}"
            users_col.update_one(
                {"user_id": u_id, "channel_id": ch_id},
                {"$set": {"invite_link": link.invite_link}, "$addToSet": {"invite_links": link.invite_link}},
            )
            join_markup.add(InlineKeyboardButton(join_label, url=link.invite_link))

            # Log the sale for /stats (itemized, prunable via /cleanup)
            payments_col.insert_one({
                "user_id": u_id, "channel_id": ch_id, "minutes": t,
                "amount": price, "timestamp": datetime.now()
            })
            # Also bump lifetime counters — these stay accurate even after old payment logs are pruned
            counters_col.update_one({"_id": "stats"}, {"$inc": {"total_sales": 1, "total_revenue": price}}, upsert=True)
        except Exception as e:
            error_lines.append(f"• {escape_markdown(name)}: {e}")

    # Always close out the checkout so it can never stay stuck half-processed.
    user_carts.pop(u_id, None)
    _clear_persisted_cart(u_id)

    # Bundle discount: keep itemized logs (and lifetime counters) honest. Each item was
    # logged at full price; record the bundle discount as a negative adjustment row and
    # pull it out of the lifetime revenue total.
    discount = int(doc.get('discount') or 0)
    if discount:
        try:
            payments_col.insert_one({
                "user_id": u_id, "channel_id": None, "minutes": "bundle_discount",
                "amount": -discount, "timestamp": datetime.now()
            })
        except Exception:
            pass
        try:
            counters_col.update_one({"_id": "stats"}, {"$inc": {"total_revenue": -discount, "total_discount": discount}}, upsert=True)
        except Exception:
            pass

    # Record approved payment with details and screenshot in MongoDB
    try:
        approved_payments_col.insert_one({
            "payment_type": "cart",
            "checkout_id": str(doc.get('_id', token)),
            "user_id": u_id,
            "user_name": doc.get('user_name', 'User'),
            "user_username": doc.get('user_username'),
            "items": doc.get('items', []),
            "total": int(doc.get('grand_total') or doc.get('total') or 0),
            "subtotal": int(doc.get('total') or 0),
            "discount": int(doc.get('discount') or 0),
            "screenshot_file_id": doc.get('screenshot_file_id'),
            "approved_at": datetime.now(),
            "status": "approved",
        })
    except Exception as e:
        print(f"[approved_payments] Error saving checkout approval record: {e}")

    try:
        pending_checkouts_col.delete_one({"_id": ObjectId(token)})
    except Exception:
        pass

    if result_lines:
        try:
            bot.send_message(u_id,
                _build_payment_approved_message(
                    "🥳 *Payment Approved!*", result_lines,
                    "⚠️ Access expires according to each plan (unless marked Lifetime).\n\nTap below to join:",
                ),
                reply_markup=join_markup, parse_mode="Markdown", vanish_delay=None)
        except Exception:
            try:
                bot.send_message(u_id,
                    _build_payment_approved_message(
                        "🥳 Payment Approved!", result_lines,
                        "Access expires according to each plan (unless marked Lifetime).\n\nTap below to join:",
                    ),
                    reply_markup=join_markup, vanish_delay=None)
            except Exception:
                pass

    if error_lines:
        try:
            bot.send_message(u_id,
                "⚠️ Some of your purchases could not be approved:\n\n" + "\n".join(error_lines) +
                "\n\nPlease contact the admin to resolve this.")
        except Exception:
            pass
        try:
            bot.send_message(ADMIN_ID, "⚠️ Partial approval errors:\n" + "\n".join(error_lines))
        except Exception:
            pass

    _clear_pending_review_messages(token, current_admin_msg_id=call.message.message_id)

    user_name = doc.get('user_name', 'User')
    user_username = doc.get('user_username')
    u_tag = f"@{user_username}" if user_username else (user_name if user_name else f"ID: {u_id}")
    grand_tot = doc.get('grand_total') or doc.get('total') or 0
    caption = (
        f"✅ Approved successfully ({u_tag})\n\n"
        f"👤 User: {escape_markdown(user_name)}\n"
        f"🆔 User ID: `{u_id}`\n"
        f"💰 Total: *₹{grand_tot}*\n"
        f"📦 Channels: {len(doc.get('items', []))} channel(s)\n\n"
        f"⏳ This message will vanish in 5 minutes."
    )
    _update_review_message(call.message.chat.id, call.message.message_id, caption,
                           is_photo=bool(getattr(call.message, 'photo', None)),
                           delay=APPROVED_VANISH_SECONDS, message_obj=call.message)

@bot.message_handler(commands=['stats'], func=lambda m: is_admin_user_id(m.from_user.id))
def stats_handler(message, message_id=None):
    total_channels = channels_col.count_documents({"admin_id": ADMIN_ID})
    now = datetime.now().timestamp()
    active_subs = users_col.count_documents({
        "$or": [
            {"lifetime": True},
            {"expiry": {"$gt": now}}
        ]
    })

    # Lifetime totals come from counters_col, not payments_col, so they stay correct
    # even after /cleanup deletes old itemized payment logs.
    counters = counters_col.find_one({"_id": "stats"}) or {}
    total_sales = counters.get("total_sales", 0)
    total_revenue = counters.get("total_revenue", 0)
    total_discount = counters.get("total_discount", 0)

    now = datetime.now()
    month_start = datetime(now.year, now.month, 1)
    month_revenue = sum(p.get('amount', 0) for p in payments_col.find({"timestamp": {"$gte": month_start}}))

    text = (
        "📊 *Bot Stats*\n\n"
        f"😍 Channels: {total_channels}\n"
        f"👥 Active Subscriptions: {active_subs}\n"
        f"🧾 Total Sales: {total_sales}\n"
        f"💰 Total Revenue: ₹{total_revenue}\n"
        + (f"🎁 Bundle Discounts Given: ₹{total_discount}\n" if total_discount else "") +
        f"📅 This Month's Revenue: ₹{month_revenue}"
    )
    markup = InlineKeyboardMarkup()
    markup.row(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
               InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    if message_id:
        edit_menu(message.chat.id, message_id, text, reply_markup=markup, parse_mode="Markdown", delay=None)
    else:
        send_command_reply(message, text, reply_markup=markup, parse_mode="Markdown")

@bot.message_handler(commands=['about'])
@bot.channel_post_handler(commands=['about'])
def about_handler(message):
    """In groups/channels: any chat admin can look up a user's subscription info.
    In private DM: bot owner can look up any user across all channels."""
    chat = message.chat
    chat_type = getattr(chat, 'type', None)
    is_chat = chat_type in ('group', 'supergroup', 'channel')

    if is_chat:
        if not _is_chat_admin_message(message):
            _safe_reply(message, "❌ Only chat administrators can use /about.")
            return
        chat_id = chat.id
    else:
        if not message.from_user or not is_admin_user_id(message.from_user.id):
            send_command_reply(message, "❌ Access denied.")
            return
        chat_id = None

    args = message.text.split()[1:] if message.text else []
    if not args:
        if is_chat:
            _safe_reply(message,
                "💡 *Usage:* `/about <username_or_user_id>`\n\n"
                "Examples:\n"
                "• `/about @username`\n"
                "• `/about 123456789`\n"
                "• Reply to a user's message with `/about`",
                parse_mode="Markdown"
            )
        else:
            send_command_reply(message,
                "💡 *Usage:* `/about <username_or_user_id>`\n\n"
                "Examples:\n"
                "• `/about @username`\n"
                "• `/about 123456789`",
                parse_mode="Markdown"
            )
        return

    target = args[0].strip()
    target_uid = None
    if target.isdigit() or (target.startswith('-') and target[1:].isdigit()):
        target_uid = int(target)
    else:
        target_uid, _ = _resolve_username_to_id(target, candidate_ids=_admin_active_subscriber_ids())

    if not target_uid:
        if is_chat:
            _safe_reply(message, f"❌ Could not resolve `{escape_markdown(target)}`. Try their numeric User ID or check the username spelling.", parse_mode="Markdown")
        else:
            send_command_reply(message, f"❌ Could not resolve `{escape_markdown(target)}`. Try their numeric User ID or check the username spelling.", parse_mode="Markdown")
        return

    seen = None
    try:
        seen = seen_users_col.find_one({"user_id": target_uid}) or {}
    except Exception:
        pass
    first_name = seen.get('first_name') or "N/A"
    last_name = seen.get('last_name') or ""
    username = seen.get('username') or ""
    display_name = escape_markdown(first_name)
    if last_name:
        display_name += f" {escape_markdown(last_name)}"
    user_text = f"👤 *User Info*\n"
    user_text += f"• ID: `{target_uid}`\n"
    user_text += f"• Name: {display_name}\n"
    if username:
        user_text += f"• Username: @{escape_markdown(username)}\n"

    admin_channel_ids = _admin_channel_ids()
    subs = list(users_col.find({"user_id": target_uid}))
    active_lines = []
    expired_lines = []
    free_trial_lines = []
    for sub in subs:
        try:
            ch_id = int(sub.get('channel_id', 0))
        except (TypeError, ValueError):
            continue
        ch = channels_col.find_one({"channel_id": ch_id})
        ch_name = ch.get('name') or f"Channel {ch_id}" if ch else f"Channel {ch_id}"
        ch_label = escape_markdown(ch_name)
        sub_type = sub.get('subscription_type', 'paid')
        expiry = sub.get('expiry')
        is_lifetime = sub.get('lifetime', False)
        if is_lifetime:
            expiry_text = "Lifetime ♾️"
            status = "Active"
        elif expiry and expiry > datetime.now().timestamp():
            expiry_dt = datetime.fromtimestamp(expiry)
            expiry_text = expiry_dt.strftime("%Y-%m-%d %H:%M")
            status = "Active"
        else:
            expiry_text = datetime.fromtimestamp(expiry).strftime("%Y-%m-%d %H:%M") if expiry else "N/A"
            status = "Expired"
        line = f"• {ch_label} — {escape_markdown(sub_type.title())} — {expiry_text} [{status}]"
        if ch_id not in admin_channel_ids:
            continue
        if status == "Active":
            active_lines.append(line)
        else:
            expired_lines.append(line)

    try:
        claims = list(free_trial_claims_col.find({"user_id": target_uid}))
    except Exception:
        claims = []
    for claim in claims:
        try:
            ch_id = int(claim.get('channel_id', 0))
        except (TypeError, ValueError):
            continue
        ch = channels_col.find_one({"channel_id": ch_id})
        ch_name = ch.get('name') or f"Channel {ch_id}" if ch else f"Channel {ch_id}"
        ch_label = escape_markdown(ch_name)
        claim_status = claim.get('status', 'unknown')
        trial_expiry = claim.get('trial_expiry')
        expiry_text = datetime.fromtimestamp(trial_expiry.timestamp()).strftime("%Y-%m-%d %H:%M") if trial_expiry else "N/A"
        free_trial_lines.append(f"• {ch_label} — Trial — {expiry_text} [{claim_status}]")

    user_text += f"\n📋 *Subscriptions:* ({len(active_lines)} active, {len(expired_lines)} expired)\n"
    if active_lines:
        user_text += "\n✅ *Active:*\n" + "\n".join(active_lines) + "\n"
    if expired_lines:
        user_text += "\n❌ *Expired:*\n" + "\n".join(expired_lines) + "\n"
    if free_trial_lines:
        user_text += "\n🎁 *Free Trial Claims:*\n" + "\n".join(free_trial_lines) + "\n"
    if not active_lines and not expired_lines and not free_trial_lines:
        user_text += "\nℹ️ No matching subscriptions found across your channels.\n"

    if is_chat:
        _safe_reply(message, user_text, parse_mode="Markdown")
    else:
        send_command_reply(message, user_text, parse_mode="Markdown")

# --- ADMIN: DATABASE STORAGE (dbstats / cleanup) ---

@bot.message_handler(commands=['dbstats'], func=lambda m: is_admin_user_id(m.from_user.id))
def dbstats_handler(message, message_id=None):
    """Sends DB storage breakdown. The /dbstats command message is deleted immediately,
    and the reply vanishes after COMMAND_VANISH_SECONDS.
    Plain text (no Markdown) is used deliberately — collection names like 'seen_users' contain
    underscores, which Telegram's legacy Markdown parser misreads as unclosed italic markers."""
    try:
        stats = db.command("dbStats")
        data_mb = stats.get('dataSize', 0) / (1024 * 1024)
        storage_mb = stats.get('storageSize', 0) / (1024 * 1024)
        index_mb = stats.get('indexSize', 0) / (1024 * 1024)

        lines = [
            "🗄 Database Storage\n",
            f"Data size: {data_mb:.2f} MB",
            f"Storage size (on disk): {storage_mb:.2f} MB",
            f"Index size: {index_mb:.2f} MB",
            "",
            "Per-collection:",
        ]
        for name in ["channels", "users", "payments", "seen_users", "counters", "pending_checkouts",
                     "offer_bundles", "pending_offer_bundle_checkouts", "approved_payments"]:
            try:
                cstats = db.command("collStats", name)
                csize = cstats.get('size', 0) / (1024 * 1024)
                ccount = cstats.get('count', 0)
                lines.append(f"• {name}: {ccount} docs — {csize:.2f} MB")
            except Exception:
                lines.append(f"• {name}: 0 docs — 0.00 MB")

        lines.append("\nUse /cleanup to free up space.")
        markup = InlineKeyboardMarkup()
        markup.row(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
                   InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
        if message_id:
            edit_menu(message.chat.id, message_id, "\n".join(lines), reply_markup=markup, delay=None)
        else:
            send_command_reply(message, "\n".join(lines), reply_markup=markup)
    except Exception as e:
        error_text = f"❌ Couldn't fetch DB stats: {e}"
        if message_id:
            markup = InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
                                                InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
            edit_menu(message.chat.id, message_id, error_text, reply_markup=markup, delay=None)
        else:
            send_command_reply(message, error_text)

@bot.message_handler(commands=['cleanup'], func=lambda m: is_admin_user_id(m.from_user.id))
def cleanup_handler(message):
    # Animate out previous bot reply, then show cleanup menu
    dismiss_previous(message.chat.id, message.from_user.id)
    show_cleanup_menu(message.chat.id, user_id=message.from_user.id)

def show_cleanup_menu(chat_id, message_id=None, user_id=None):
    now = datetime.now()
    payments_cutoff = now - timedelta(days=CLEANUP_PAYMENTS_DAYS)
    seenusers_cutoff = now - timedelta(days=CLEANUP_SEENUSERS_DAYS)

    old_payments_count = payments_col.count_documents({"timestamp": {"$lt": payments_cutoff}})
    old_seenusers_count = seen_users_col.count_documents({"last_seen": {"$lt": seenusers_cutoff}})

    text = (
        "╭━━━ 🧹 𝙁𝙍𝙀𝙀 𝙐𝙋 𝙎𝙋𝘼𝘾𝙀 ━━━╮\n\n"
        f"🧾 Old payment logs (older than {CLEANUP_PAYMENTS_DAYS} days): *{old_payments_count}* records\n"
        "   _(Total Sales/Revenue in /stats stay intact — tracked separately and won't change.)_\n\n"
        f"👤 Inactive users (not seen in {CLEANUP_SEENUSERS_DAYS}+ days): *{old_seenusers_count}* records\n"
        "   _(Only affects /broadcast reach — active subscribers are never touched.)_\n\n"
        "Tap below to delete a category. Can't be undone.\n\n"
        "╰━━━━━━━━━━━━━━━━━━━━╯"
    )
    markup = InlineKeyboardMarkup()
    if old_payments_count > 0:
        markup.add(InlineKeyboardButton(f"🗑 Delete {old_payments_count} old payment logs", callback_data="cleanuppay_ask"))
    if old_seenusers_count > 0:
        markup.add(InlineKeyboardButton(f"🗑 Delete {old_seenusers_count} inactive users", callback_data="cleanupseen_ask"))
    if old_payments_count == 0 and old_seenusers_count == 0:
        markup.add(InlineKeyboardButton("✅ Nothing to clean up right now", callback_data="cleanup_refresh"))
    else:
        markup.add(InlineKeyboardButton("🔄 Refresh counts", callback_data="cleanup_refresh"))
    markup.row(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
               InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")
    else:
        # Direct /cleanup command: send and schedule vanish after 15 s
        reply = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")
        schedule_delete(chat_id, reply.message_id, COMMAND_VANISH_SECONDS)
        if user_id:
            track_msg(user_id, reply)

@bot.callback_query_handler(func=lambda call: call.data == "cleanup_refresh")
def cb_cleanup_refresh(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    show_cleanup_menu(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data == "cleanuppay_ask")
def cb_cleanup_payments_ask(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    cutoff = datetime.now() - timedelta(days=CLEANUP_PAYMENTS_DAYS)
    count = payments_col.count_documents({"timestamp": {"$lt": cutoff}})
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ Yes, Delete Them", callback_data="cleanuppay_confirm"))
    markup.add(InlineKeyboardButton("❌ Cancel", callback_data="cleanup_refresh"))
    markup.row(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
               InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    edit_menu(call.message.chat.id, call.message.message_id,
        f"⚠️ Delete *{count}* payment logs older than {CLEANUP_PAYMENTS_DAYS} days?\n\n"
        f"Your lifetime Total Sales/Revenue in /stats will stay accurate — only the itemized old records are removed.",
        reply_markup=markup, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data == "cleanuppay_confirm")
def cb_cleanup_payments_confirm(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id, "Deleting...")
    cutoff = datetime.now() - timedelta(days=CLEANUP_PAYMENTS_DAYS)
    result = payments_col.delete_many({"timestamp": {"$lt": cutoff}})
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🔙 Back to Cleanup", callback_data="cleanup_refresh"))
    markup.row(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
               InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    edit_menu(call.message.chat.id, call.message.message_id,
        f"✅ Deleted {result.deleted_count} old payment logs.\n\nUse Database to check storage usage.", reply_markup=markup)

@bot.callback_query_handler(func=lambda call: call.data == "cleanupseen_ask")
def cb_cleanup_seenusers_ask(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    cutoff = datetime.now() - timedelta(days=CLEANUP_SEENUSERS_DAYS)
    count = seen_users_col.count_documents({"last_seen": {"$lt": cutoff}})
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ Yes, Delete Them", callback_data="cleanupseen_confirm"))
    markup.add(InlineKeyboardButton("❌ Cancel", callback_data="cleanup_refresh"))
    markup.row(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
               InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    edit_menu(call.message.chat.id, call.message.message_id,
        f"⚠️ Delete *{count}* inactive users (not seen in {CLEANUP_SEENUSERS_DAYS}+ days)?\n\n"
        f"They just won't be reachable by future /broadcast messages — if they message the bot again, they'll be re-tracked automatically.",
        reply_markup=markup, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data == "cleanupseen_confirm")
def cb_cleanup_seenusers_confirm(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id, "Deleting...")
    cutoff = datetime.now() - timedelta(days=CLEANUP_SEENUSERS_DAYS)
    result = seen_users_col.delete_many({"last_seen": {"$lt": cutoff}})
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🔙 Back to Cleanup", callback_data="cleanup_refresh"))
    markup.row(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
               InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    edit_menu(call.message.chat.id, call.message.message_id,
        f"✅ Deleted {result.deleted_count} inactive user records.", reply_markup=markup)

@bot.message_handler(commands=['pending'], func=lambda m: is_admin_user_id(m.from_user.id))
def pending_checkouts_handler(message, message_id=None):
    """Show all pending checkouts awaiting admin approval, with screenshot if available."""
    try:
        pending = list(pending_checkouts_col.find({}).sort("created_at", -1))
    except Exception:
        pending = []

    if not pending:
        text = "✅ No pending checkouts."
        markup = InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
                                            InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
        if message_id:
            edit_menu(message.chat.id, message_id, text, reply_markup=markup, delay=None)
        else:
            send_command_reply(message, text, reply_markup=markup)
        return

    for doc in pending:
        token = str(doc['_id'])
        user_id = doc.get('user_id')
        user_chat_id = doc.get('user_chat_id', user_id)
        user_name = doc.get('user_name', 'User')
        user_username = doc.get('user_username')
        items = doc.get('items', [])
        total = doc.get('total', 0)
        screenshot_file_id = doc.get('screenshot_file_id')

        username_tag = f"@{escape_markdown(user_username)}" if user_username else "No username"
        lines = [f"• {escape_markdown(i['name'])} — {format_label(i['t'])} — ₹{i['price']}" for i in items]
        caption = (
            f"🔔 *Pending Checkout*\n\n"
            f"User: {escape_markdown(user_name)} ({username_tag})\n"
            f"User ID: `{user_id}`\n\n"
            + "\n".join(lines) +
            f"\n\n💰 *Total: ₹{total}*"
        )

        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("✅ 𝘼𝙥𝙥𝙧𝙤𝙫𝙚", callback_data=f"coutapp_{token}"))
        markup.add(InlineKeyboardButton("❌ 𝗥𝗲𝗷𝗲𝗰𝘁", callback_data=f"coutrej_{token}"))
        markup.row(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
                   InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

        try:
            if screenshot_file_id:
                msg = bot.send_photo(ADMIN_ID, screenshot_file_id, caption=caption, reply_markup=markup, parse_mode="Markdown", vanish_delay=None)
            else:
                msg = bot.send_message(ADMIN_ID, caption, reply_markup=markup, parse_mode="Markdown", vanish_delay=None)
            _record_payment_reply_route(
                msg, user_chat_id, user_id, token, "cart",
                doc.get("user_receipt_message_id"),
            )
            pending_review_messages[token] = {
                'user_chat_id': user_chat_id,
                'user_msg_id': None,
                'admin_chat_id': ADMIN_ID,
                'admin_msg_id': msg.message_id,
            }
        except Exception as e:
            try:
                bot.send_message(ADMIN_ID, f"❌ Failed to show pending checkout {token}: {e}")
            except Exception:
                pass

# --- ADMIN: APPROVED PAYMENTS HISTORY ---

def backfill_legacy_approved_payments():
    """Backfills legacy payment records from payments_col into approved_payments_col
    so existing approved sales are visible in /approved_payments."""
    try:
        legacy_payments = list(payments_col.find({"minutes": {"$ne": "bundle_discount"}}))
        if not legacy_payments:
            return

        migrated_count = 0
        for p in legacy_payments:
            pay_id = str(p['_id'])
            if approved_payments_col.find_one({"legacy_payment_id": pay_id}):
                continue

            uid = p.get('user_id')
            user_doc = seen_users_col.find_one({"user_id": uid}) if uid else None
            user_name = user_doc.get('first_name', 'User') if user_doc else 'User'
            user_username = user_doc.get('username') if user_doc else None

            ch_id = p.get('channel_id')
            ch_doc = channels_col.find_one({"channel_id": ch_id}) if ch_id else None
            ch_name = ch_doc.get('name') if ch_doc else (f"Channel {ch_id}" if ch_id else "Bundle")

            item = {
                "channel_id": ch_id,
                "name": ch_name,
                "t": p.get('minutes', ''),
                "price": p.get('amount', 0),
            }

            p_type = p.get('purchase_type', 'bundle' if p.get('bundle_id') else 'cart')
            approved_doc = {
                "legacy_payment_id": pay_id,
                "payment_type": p_type,
                "user_id": uid,
                "user_name": user_name,
                "user_username": user_username,
                "items": [item],
                "total": p.get('amount', 0),
                "subtotal": p.get('amount', 0),
                "discount": 0,
                "screenshot_file_id": None,
                "approved_at": p.get('timestamp') or datetime.now(),
                "status": "approved",
                "is_legacy": True,
            }
            if p.get('bundle_id'):
                approved_doc["bundle_id"] = p.get('bundle_id')
                bundle = offer_bundles_col.find_one({"bundle_id": p.get('bundle_id')}) if p.get('bundle_id') else None
                approved_doc["bundle_title"] = bundle.get('title', 'Offer') if bundle else 'Offer'

            approved_payments_col.insert_one(approved_doc)
            migrated_count += 1

        if migrated_count > 0:
            print(f"[approved_payments] Backfilled {migrated_count} legacy payment records from payments_col.")
    except Exception as e:
        print(f"[approved_payments] Backfill error: {e}")

def show_approved_payments_list(chat_id, message_id=None, message=None, page=0, per_page=6, message_obj=None):
    """Render paginated list of approved payments for the admin."""
    # Ensure legacy payments from payments_col are backfilled if approved_payments_col is empty
    try:
        if approved_payments_col.count_documents({}) == 0 and payments_col.count_documents({}) > 0:
            backfill_legacy_approved_payments()
    except Exception:
        pass

    try:
        total = approved_payments_col.count_documents({})
    except Exception as e:
        print(f"[approved_payments] Count error: {e}")
        total = 0

    if total == 0:
        text = (
            "╭━━━ 💳 *APPROVED PAYMENTS* ━━━╮\n\n"
            "ℹ️ No approved payments found yet.\n\n"
            "Once payments are approved, their user details & receipt screenshots will appear here.\n\n"
            "╰━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╯"
        )
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"))
        markup.add(InlineKeyboardButton("❌ 𝗖𝗹𝗼𝘀𝗲", callback_data="appv_close"))
        if message_id:
            edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown", message_obj=message_obj)
        elif message:
            send_command_reply(message, text, reply_markup=markup, parse_mode="Markdown")
        else:
            bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")
        return

    total_pages = max(1, math.ceil(total / per_page))
    page = max(0, min(page, total_pages - 1))

    try:
        docs = list(approved_payments_col.find({}).sort("approved_at", -1).skip(page * per_page).limit(per_page))
    except Exception as e:
        print(f"[approved_payments] Query error: {e}")
        docs = []

    lines = [
        "╭━━━ 💳 *APPROVED PAYMENTS* ━━━╮\n",
        f"📊 *Total Approved:* {total}",
        f"📄 *Page:* {page + 1}/{total_pages}\n",
        "_Tap on any payment below to view the user details & screenshot receipt:_\n",
        "╰━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╯"
    ]
    text = "\n".join(lines)

    markup = InlineKeyboardMarkup()
    for doc in docs:
        pid = str(doc['_id'])
        uname = doc.get('user_username')
        name = doc.get('user_name') or 'User'
        u_display = f"@{uname}" if uname else name
        if len(u_display) > 16:
            u_display = u_display[:14] + "…"
        amount = doc.get('total', 0)
        approved_at = doc.get('approved_at')
        date_str = approved_at.strftime("%d/%m %H:%M") if isinstance(approved_at, datetime) else ""
        btn_text = f"👤 {u_display} — ₹{amount} ({date_str})"
        markup.add(InlineKeyboardButton(btn_text, callback_data=f"appv_v_{pid}_{page}"))

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"appv_p_{page - 1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("➡️ Next", callback_data=f"appv_p_{page + 1}"))
    if nav:
        markup.row(*nav)

    markup.row(
        InlineKeyboardButton("🔄 Refresh", callback_data=f"appv_p_{page}"),
        InlineKeyboardButton("❌ 𝗖𝗹𝗼𝘀𝗲", callback_data="appv_close")
    )
    markup.add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"))

    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown", message_obj=message_obj)
    elif message:
        send_command_reply(message, text, reply_markup=markup, parse_mode="Markdown")
    else:
        bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")

@bot.message_handler(commands=['approved_payments', 'approvedpayments'], func=lambda m: is_admin_user_id(m.from_user.id))
def approved_payments_command(message):
    """Admin command /approved_payments to browse approved checkouts & receipts."""
    record_seen_user(message.from_user)
    show_approved_payments_list(message.chat.id, message=message, page=0)

@bot.callback_query_handler(func=lambda call: call.data.startswith('appv_p_'))
def cb_approved_payments_page(call):
    if not _require_admin(call):
        return
    page = int(call.data.split('_')[2])
    bot.answer_callback_query(call.id)
    show_approved_payments_list(call.message.chat.id, message_id=call.message.message_id, page=page, message_obj=call.message)

@bot.callback_query_handler(func=lambda call: call.data == "appv_close")
def cb_approved_payments_close(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id, "Closed.")
    cancel_delete(call.message.chat.id, call.message.message_id)
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass

@bot.callback_query_handler(func=lambda call: call.data.startswith('appv_v_'))
def cb_approved_payments_view(call):
    if not _require_admin(call):
        return
    parts = call.data.split('_')
    pid = parts[2]
    page = int(parts[3]) if len(parts) > 3 else 0

    try:
        doc = approved_payments_col.find_one({"_id": ObjectId(pid)})
    except Exception:
        doc = None

    if not doc:
        bot.answer_callback_query(call.id, "Payment record not found.")
        show_approved_payments_list(call.message.chat.id, message_id=call.message.message_id, page=page, message_obj=call.message)
        return

    bot.answer_callback_query(call.id)

    user_id = doc.get('user_id', 0)
    user_name = doc.get('user_name', 'Unknown')
    user_username = doc.get('user_username')
    username_str = f"@{escape_markdown(user_username)}" if user_username else "No username"
    payment_type = doc.get('payment_type', 'cart')
    total = doc.get('total', 0)
    approved_at = doc.get('approved_at')
    date_str = approved_at.strftime("%Y-%m-%d %I:%M %p") if isinstance(approved_at, datetime) else "Unknown"

    lines = []
    if payment_type == 'bundle':
        bundle_title = doc.get('bundle_title', 'Offer')
        dur = doc.get('duration_minutes', '')
        dur_str = "Lifetime" if dur == 'lifetime' else format_label(dur)
        lines.append(f"🎁 *Offer:* {escape_markdown(bundle_title)} ({dur_str})")
        for item in doc.get('items', []):
            lines.append(f"  • {escape_markdown(item.get('name', 'Channel'))}")
    else:
        for item in doc.get('items', []):
            name = item.get('name', 'Channel')
            t = item.get('t', '')
            price = item.get('price', 0)
            lines.append(f"• {escape_markdown(name)} — {format_label(t)} — ₹{price}")
        discount = doc.get('discount', 0)
        if discount:
            lines.append(f"🏷 *Bundle Discount:* -₹{discount}")

    items_text = "\n".join(lines) if lines else "• (No item records)"

    caption = (
        "🧾 *Approved Payment Details*\n\n"
        f"👤 *User:* {escape_markdown(user_name)} ({username_str})\n"
        f"🆔 *User ID:* `{user_id}`\n"
        f"💰 *Total Amount:* ₹{total}\n"
        f"📅 *Approved At:* {date_str}\n\n"
        f"📦 *Purchased Channels / Plans:*\n"
        f"{items_text}"
    )

    markup = InlineKeyboardMarkup()
    markup.row(
        InlineKeyboardButton("🔙 𝗕𝗮𝗰𝗸 𝘁𝗼 𝗟𝗶𝘀𝘁", callback_data=f"appv_back_{page}"),
        InlineKeyboardButton("🗑 𝗗𝗲𝗹𝗲𝘁𝗲 𝗥𝗲𝗰𝗼𝗿𝗱", callback_data=f"appv_del_{pid}_{page}")
    )
    markup.add(InlineKeyboardButton("❌ 𝗖𝗹𝗼𝘀𝗲", callback_data="appv_close"))
    markup.add(InlineKeyboardButton("🏠 Admin Panel", callback_data="admin_home"))

    ss_file_id = doc.get('screenshot_file_id')
    if ss_file_id:
        cancel_delete(call.message.chat.id, call.message.message_id)
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        # Trim caption if over 1024 char photo caption limit
        photo_caption = caption
        if len(photo_caption) > 1000:
            photo_caption = photo_caption[:995] + "\n..."
        try:
            msg = bot.send_photo(call.message.chat.id, ss_file_id, caption=photo_caption, reply_markup=markup, parse_mode="Markdown")
            schedule_delete(call.message.chat.id, msg.message_id, MENU_VANISH_SECONDS)
        except Exception as e:
            print(f"[approved_payments] send_photo failed: {e}")
            msg = bot.send_message(call.message.chat.id, caption, reply_markup=markup, parse_mode="Markdown")
            schedule_delete(call.message.chat.id, msg.message_id, MENU_VANISH_SECONDS)
    else:
        text_content = "ℹ️ *(No screenshot attached)*\n\n" + caption
        edit_menu(call.message.chat.id, call.message.message_id, text_content, reply_markup=markup, parse_mode="Markdown", message_obj=call.message)

@bot.callback_query_handler(func=lambda call: call.data.startswith('appv_back_'))
def cb_approved_payments_back(call):
    if not _require_admin(call):
        return
    page = int(call.data.split('_')[2])
    bot.answer_callback_query(call.id)
    show_approved_payments_list(call.message.chat.id, message_id=call.message.message_id, page=page, message_obj=call.message)

@bot.callback_query_handler(func=lambda call: call.data.startswith('appv_del_'))
def cb_approved_payments_del(call):
    if not _require_admin(call):
        return
    parts = call.data.split('_')
    pid = parts[2]
    page = int(parts[3]) if len(parts) > 3 else 0
    try:
        approved_payments_col.delete_one({"_id": ObjectId(pid)})
        bot.answer_callback_query(call.id, "✅ Record deleted.")
    except Exception as e:
        bot.answer_callback_query(call.id, f"Error: {e}")
    show_approved_payments_list(call.message.chat.id, message_id=call.message.message_id, page=page, message_obj=call.message)

_bc_pending_text = {}  # ADMIN_ID -> text typed before asking for the schedule time
_pending_broadcast_actions = {}
BROADCAST_TIMEZONE = timezone(timedelta(hours=5, minutes=30))  # India Standard Time (UTC+05:30)

def _show_broadcast_menu(chat_id, message_id=None):
    """Admin menu for /broadcast: send now, schedule later, or list scheduled ones."""
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("📨 Broadcast Now", callback_data="bcnow"))
    markup.add(InlineKeyboardButton("⏰ Schedule for Later", callback_data="bcsched"))
    markup.add(InlineKeyboardButton("📋 Scheduled Broadcasts", callback_data="bclist"))
    markup.add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    text = ("╭━━━ 📣 𝘽𝙍𝙊𝘼𝘿𝘾𝘼𝙎𝙏 ━━━╮\n\n"
            "Shoot a message to everyone who's ever used this bot 👇\n\n"
            "Send it now, or schedule it for later ⏰\n\n"
            "╰━━━━━━━━━━━━━━━━━━━━╯")
    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")
    else:
        dismiss_previous(chat_id, current_admin_id())
        reply = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")
        schedule_delete(chat_id, reply.message_id, MENU_VANISH_SECONDS)
        track_msg(current_admin_id(), reply)

@bot.message_handler(commands=['broadcast'], func=lambda m: is_admin_user_id(m.from_user.id))
def broadcast_start(message):
    _show_broadcast_menu(message.chat.id)

@bot.callback_query_handler(func=lambda call: call.data == "bcnow")
def cb_bc_now(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    # Awaiting the broadcast text -> prompt never auto-vanishes
    msg = send_prompt(ADMIN_ID, "Drop the broadcast message you want to send to everyone:")
    bot.register_next_step_handler(msg, do_broadcast)

@bot.callback_query_handler(func=lambda call: call.data == "bcsched")
def cb_bc_sched(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    msg = send_prompt(ADMIN_ID, "Send the broadcast text first (plain text only):")
    bot.register_next_step_handler(msg, _bc_sched_time)

def _bc_sched_time(message):
    if not message.text:
        send_admin_reply("❌ Please send plain text for the scheduled broadcast. Use /broadcast to try again.")
        return
    _bc_pending_text[current_admin_id()] = _minimal_message_text(message.text)
    msg = send_prompt(ADMIN_ID,
        "⏰ *When should this drop? (IST, UTC+05:30)*\n\n"
        "Accepted formats:\n"
        "• `18:00` — today at that time (or tomorrow if already past)\n"
        "• `YYYY-MM-DD HH:MM` — exact date & time\n"
        "• `30` — minutes from now\n\n"
        "Send the time now:", parse_mode="Markdown")
    bot.register_next_step_handler(msg, _bc_sched_save)

def _bc_parse_time(raw):
    """Parse a user-typed broadcast time into an epoch timestamp, or None if invalid."""
    raw = (raw or '').strip()
    if not raw:
        return None
    now = datetime.now(BROADCAST_TIMEZONE)
    # plain minutes from now: "30"
    if raw.isdigit():
        return int(time.time()) + int(raw) * 60
    # "in N minutes" / "now + N h" / "N hours" / "10m" ...
    m = re.match(r'^(?:in\s+|now\s*\+\s*|\+\s*)?(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours)$', raw, re.IGNORECASE)
    if m:
        n = int(m.group(1))
        unit = m.group(2).lower()
        seconds = n * 60 if unit.startswith('m') else n * 3600
        return int(time.time()) + seconds
    # HH:MM (today, or tomorrow if already past)
    m = re.match(r'^(\d{1,2}):(\d{2})$', raw)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            return None
        when = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if when <= now:
            when += timedelta(days=1)
        return int(when.timestamp())
    # YYYY-MM-DD HH:MM
    m = re.match(r'^(\d{4})-(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})$', raw)
    if m:
        try:
            when = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                            int(m.group(4)), int(m.group(5)), tzinfo=BROADCAST_TIMEZONE)
        except ValueError:
            return None
        return int(when.timestamp())
    return None

def _bc_sched_save(message):
    text = _bc_pending_text.pop(current_admin_id(), None)
    if text is None:
        send_admin_reply("❌ Broadcast flow expired — start again with /broadcast.")
        return
    if not message.text:
        send_admin_reply("❌ Please send a time. Use /broadcast to try again.")
        return
    when_ts = _bc_parse_time(message.text)
    if when_ts is None:
        send_admin_reply("❌ Couldn't parse that time.\n\nFormats: `18:00`, `YYYY-MM-DD HH:MM`, or `30` (minutes). Use /broadcast to try again.", parse_mode="Markdown")
        return
    if when_ts <= int(time.time()):
        send_admin_reply("❌ That time is in the past — pick a future time. Use /broadcast to try again.")
        return
    token = secrets.token_urlsafe(6)
    _pending_broadcast_actions[token] = {
        'kind': 'schedule', 'text': text, 'when_ts': int(when_ts),
        'admin_id': current_admin_id(),
    }
    when_dt = datetime.fromtimestamp(when_ts, BROADCAST_TIMEZONE)
    preview = text if len(text) <= 100 else text[:97] + "..."
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ Confirm Schedule", callback_data=f"bcconfirm_{token}"))
    markup.add(InlineKeyboardButton("Cancel", callback_data=f"bccancel_{token}"))
    send_admin_reply(
        f"Confirm scheduled broadcast for {when_dt.strftime('%Y-%m-%d %H:%M')} IST?\n\n"
        f"Message preview:\n{escape_markdown(preview)}",
        parse_mode="Markdown", reply_markup=markup)


def _save_scheduled_broadcast(text, when_ts, admin_user_id=None):
    admin_user_id = admin_user_id or current_admin_id()
    try:
        res = scheduled_broadcasts_col.insert_one({
            'text': text, 'when_ts': int(when_ts), 'created_at': datetime.now(), 'status': 'pending',
            'admin_id': admin_user_id,
        })
    except Exception as e:
        send_admin_reply(f"❌ Couldn't save the scheduled broadcast: {e}", admin_user_id=admin_user_id)
        return
    when_dt = datetime.fromtimestamp(when_ts, BROADCAST_TIMEZONE)
    preview = text if len(text) <= 100 else text[:97] + '...'
    markup = InlineKeyboardMarkup().add(InlineKeyboardButton('❌ Cancel Broadcast', callback_data=f"bcdel_{res.inserted_id}"))
    send_admin_reply(f"✅ *Broadcast scheduled* for {when_dt.strftime('%Y-%m-%d %H:%M')}.\n\nPreview:\n{escape_markdown(preview)}",
                     parse_mode='Markdown', reply_markup=markup, admin_user_id=admin_user_id)


@bot.callback_query_handler(func=lambda call: call.data.startswith(('bcconfirm_', 'bccancel_')))
def confirm_broadcast_action(call):
    if not _require_admin(call):
        return
    action, token = call.data.split('_', 1)
    pending = _pending_broadcast_actions.pop(token, None)
    if not pending:
        bot.answer_callback_query(call.id, 'This confirmation expired.')
        return
    bot.answer_callback_query(call.id)
    if action == 'bccancel':
        edit_menu(call.message.chat.id, call.message.message_id, '✅ Broadcast canceled. Nothing was sent or scheduled.')
        return
    admin_user_id = pending.get('admin_id') or call.from_user.id
    if pending['kind'] == 'schedule':
        _save_scheduled_broadcast(pending['text'], pending['when_ts'], admin_user_id)
    else:
        _send_broadcast_now(pending['text'], admin_user_id)

@bot.callback_query_handler(func=lambda call: call.data == "bclist")
def cb_bc_list(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    show_scheduled_broadcasts(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data == "bc_back")
def cb_bc_back(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    _show_broadcast_menu(call.message.chat.id, call.message.message_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith('bcdel_'))
def cb_bc_del(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    oid = call.data.split('_', 1)[1]
    try:
        doc = scheduled_broadcasts_col.find_one({"_id": ObjectId(oid)})
        scheduled_broadcasts_col.delete_one({"_id": ObjectId(oid)})
    except Exception:
        doc = None
    if doc and doc.get('status') == 'pending':
        send_admin_reply("✅ Scheduled broadcast cancelled.")
    else:
        send_admin_reply("❌ That broadcast is already sent or doesn't exist.")

@bot.message_handler(commands=['listbroadcasts'], func=lambda m: is_admin_user_id(m.from_user.id))
def listbroadcasts_handler(message):
    dismiss_previous(message.chat.id, message.from_user.id)
    show_scheduled_broadcasts(message.chat.id)

def show_scheduled_broadcasts(chat_id, message_id=None):
    """Lists pending scheduled broadcasts (with a cancel button each) plus a few of the
    most recent ones already sent."""
    pending = list(scheduled_broadcasts_col.find({"status": "pending"}).sort("when_ts", 1))
    recent = list(scheduled_broadcasts_col.find({"status": "sent"}).sort("sent_at", -1).limit(5))

    markup = InlineKeyboardMarkup()
    if pending:
        lines = ["⏰ *Scheduled Broadcasts*\n"]
        for d in pending:
            when_dt = datetime.fromtimestamp(d['when_ts'], BROADCAST_TIMEZONE)
            preview = (d.get('text') or '').replace('\n', ' ')[:45]
            lines.append(f"• {when_dt.strftime('%m-%d %H:%M')} — _{escape_markdown(preview)}_")
            markup.add(InlineKeyboardButton(f"❌ Cancel — {when_dt.strftime('%m-%d %H:%M')}", callback_data=f"bcdel_{d['_id']}"))
        text = "\n".join(lines)
    else:
        text = "📭 No scheduled broadcasts pending."

    if recent:
        text += "\n\n_Recently sent:_"
        for d in recent:
            when_dt = datetime.fromtimestamp(d.get('when_ts') or 0, BROADCAST_TIMEZONE)
            preview = (d.get('text') or '').replace('\n', ' ')[:40]
            text += f"\n• {when_dt.strftime('%m-%d %H:%M')} — {escape_markdown(preview)}"

    markup.add(InlineKeyboardButton("⬅️ Back", callback_data="bc_back"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")
    else:
        reply = bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")
        schedule_delete(chat_id, reply.message_id, COMMAND_VANISH_SECONDS)
        track_msg(current_admin_id(), reply)

def run_scheduled_broadcasts():
    """Scheduler job: sends every scheduled broadcast whose time has come. Marks each as
    sent atomically so a crash/re-run can never double-send the same message."""
    now_ts = int(time.time())
    try:
        due = list(scheduled_broadcasts_col.find({"status": "pending", "when_ts": {"$lte": now_ts}}))
    except Exception:
        return
    for doc in due:
        try:
            res = scheduled_broadcasts_col.update_one(
                {"_id": doc["_id"], "status": "pending"},
                {"$set": {"status": "sent", "sent_at": datetime.now()}}
            )
            if res.modified_count == 0:
                continue  # already sent by a concurrent run
        except Exception:
            continue
        text = _minimal_message_text(doc.get('text', ''))
        sent, failed = 0, 0
        errors = []
        try:
            user_ids = seen_users_col.distinct("user_id")
        except Exception:
            user_ids = []
        for uid in user_ids:
            try:
                bot.send_message(uid, text, vanish_delay=None)
                sent += 1
            except Exception as e:
                failed += 1
                if len(errors) < 5:
                    errors.append(f"{uid}: {e}")
        when_dt = datetime.fromtimestamp(doc.get('when_ts') or now_ts, BROADCAST_TIMEZONE)
        result = f"✅ Scheduled broadcast ({when_dt.strftime('%Y-%m-%d %H:%M')}) sent to {sent} users. Failed: {failed}."
        if errors:
            result += "\n\nFailure details (first 5):\n" + "\n".join(errors)
        try:
            bot.send_message(doc.get('admin_id') or ADMIN_ID, result, vanish_delay=None)
        except Exception:
            pass

def do_broadcast(message):
    admin_user_id = message.from_user.id if message.from_user else current_admin_id()
    if not message.text:
        send_admin_reply("❌ Please send plain text for the broadcast (photos/stickers/etc. aren't supported yet). Use /broadcast to try again.",
                         admin_user_id=admin_user_id)
        return

    user_ids = seen_users_col.distinct("user_id")
    if not user_ids:
        send_admin_reply("⚠️ No users have interacted with the bot yet — broadcast not sent to anyone.",
                         admin_user_id=admin_user_id)
        return

    broadcast_text = _minimal_message_text(message.text)
    token = secrets.token_urlsafe(6)
    _pending_broadcast_actions[token] = {
        'kind': 'now', 'text': broadcast_text,
        'admin_id': admin_user_id,
    }
    preview = broadcast_text if len(broadcast_text) <= 350 else broadcast_text[:347] + '...'
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton(f"✅ Send to {len(user_ids)} users", callback_data=f"bcconfirm_{token}"))
    markup.add(InlineKeyboardButton("Cancel", callback_data=f"bccancel_{token}"))
    send_admin_reply(
        f"Confirm broadcast to {len(user_ids)} users?\n\nPreview:\n{escape_markdown(preview)}",
        parse_mode='Markdown', reply_markup=markup, admin_user_id=admin_user_id)


def _send_broadcast_now(text, admin_user_id=None):
    admin_user_id = admin_user_id or current_admin_id()
    text = _minimal_message_text(text)
    user_ids = seen_users_col.distinct("user_id")
    if not user_ids:
        send_admin_reply("⚠️ No users have interacted with the bot yet — broadcast not sent to anyone.",
                         admin_user_id=admin_user_id)
        return
    sent, failed = 0, 0
    errors = []
    for uid in user_ids:
        try:
            # vanish_delay=None: a broadcast is content the recipient should keep, not a
            # transient bot menu/prompt — without this it silently inherits the global
            # 90s auto-delete default from the send_message wrapper.
            bot.send_message(uid, text, vanish_delay=None)
            sent += 1
        except Exception as e:
            failed += 1
            errors.append(f"{uid}: {e}")

    result = f"✅ Broadcast sent to {sent} users. Failed: {failed}."
    if errors:
        # Show up to 5 concrete error reasons so you can see WHY sends failed (e.g. blocked bot)
        result += "\n\nFailure details (first 5):\n" + "\n".join(errors[:5])
    # Broadcast result is a permanent record — never auto-vanishes. bot.send_message is
    # globally wrapped (see _vanishing_send_message) to auto-schedule deletion after
    # DEFAULT_VANISH_SECONDS unless vanish_delay=None is passed explicitly — a plain call
    # here still gets swept up by that default, so this MUST be passed every time.
    try:
        bot.send_message(admin_user_id, result, vanish_delay=None)
    except Exception:
        pass

def show_active_users(chat_id, user_id=None, message=None, page=0, per_page=20, message_id=None):
    """Show active subscribers as inline buttons for the admin to remove.
    This is the fallback when /remove is used without arguments."""
    now = datetime.now().timestamp()
    admin_channel_ids = _admin_channel_ids()
    if not admin_channel_ids:
        text = "ℹ️ No channels are registered for this admin yet."
        markup = InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
                                            InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
        if message_id:
            edit_menu(chat_id, message_id, text, reply_markup=markup)
        elif message:
            send_command_reply(message, text, reply_markup=markup)
        else:
            bot.send_message(chat_id, text, reply_markup=markup)
        return

    # Aggregate active subscriptions per user
    user_sub_counts = {}
    user_sub_details = {}
    for s in users_col.find({}):
        if not is_active_subscription(s, now):
            continue
        try:
            ch_id = int(s['channel_id'])
            if ch_id not in admin_channel_ids:
                continue
            uid = int(s['user_id'])
            user_sub_counts[uid] = user_sub_counts.get(uid, 0) + 1
            if uid not in user_sub_details:
                user_sub_details[uid] = {
                    'username': s.get('username'),
                    'first_name': s.get('first_name'),
                    'channel_ids': []
                }
            else:
                for field in ('username', 'first_name'):
                    if not user_sub_details[uid].get(field) and s.get(field):
                        user_sub_details[uid][field] = s[field]
            user_sub_details[uid]['channel_ids'].append(ch_id)
        except (TypeError, ValueError):
            continue

    if not user_sub_counts:
        text = "ℹ️ No active subscribers found to remove."
        markup = InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
                                            InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
        if message_id:
            edit_menu(chat_id, message_id, text, reply_markup=markup)
        elif message:
            send_command_reply(message, text, reply_markup=markup)
        else:
            bot.send_message(chat_id, text, reply_markup=markup)
        return

    # Enrich with firstname from seen_users / chat_members if username is missing
    for uid, info in user_sub_details.items():
        if not info.get('username') or not info.get('first_name'):
            try:
                query = {"user_id": {"$in": [uid, str(uid)]}}
                for source in (seen_users_col, chat_members_col):
                    record = source.find_one(query) or {}
                    for field in ('username', 'first_name'):
                        if not info.get(field) and record.get(field):
                            info[field] = record[field]
            except Exception:
                pass

    # Sort users: those with usernames/firstnames first, then by user_id
    sorted_uids = sorted(user_sub_counts.keys(), key=lambda u: (
        0 if user_sub_details[u].get('username') or user_sub_details[u].get('first_name') else 1,
        u
    ))
    total = len(sorted_uids)
    start = page * per_page
    end = min(start + per_page, total)
    page_uids = sorted_uids[start:end]

    lines = [f"👥 Active Subscribers ({start+1}-{end} of {total}):",
             "Users without a username are listed by name or user ID."]
    lines.append("")

    for uid in page_uids:
        info = user_sub_details[uid]
        uname = info.get('username')
        fname = info.get('first_name')
        count = user_sub_counts[uid]

        if uname:
            label = f"@{uname}"
        elif fname:
            label = fname
        else:
            label = f"User {uid}"

        lines.append(f"{escape_markdown(str(label))} · ID {uid} [{count}]")

    text = "\n".join(lines)

    markup = InlineKeyboardMarkup()
    for uid in page_uids:
        info = user_sub_details[uid]
        uname = info.get('username')
        fname = info.get('first_name')

        if uname:
            display = f"@{uname}"
        elif fname:
            display = fname
        else:
            display = f"User {uid}"

        count = user_sub_counts[uid]
        btn_label = f"{display} · {uid}" if display != f"User {uid}" else display
        if len(btn_label) > 40:
            btn_label = f"{display[:max(1, 37 - len(str(uid)))]}… · {uid}"

        markup.add(InlineKeyboardButton(f"❌ {btn_label}", callback_data=f"rmuserlist_{uid}"))

    if total > per_page:
        markup.add(InlineKeyboardButton("⬅️ Prev", callback_data=f"rmuserpage_{page-1}" if page > 0 else "noop"),
                   InlineKeyboardButton("➡️ Next", callback_data=f"rmuserpage_{page+1}" if end < total else "noop"))
    markup.add(InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home"),
               InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")
    elif message:
        send_command_reply(message, text, reply_markup=markup, parse_mode="Markdown")
    else:
        bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")


def removeuser_handler(message):
    if not message.from_user:
        return
    if not is_admin_user_id(message.from_user.id):
        send_command_reply(message, f"❌ Access denied. Your User ID (`{message.from_user.id}`) is not configured as ADMIN_ID.", parse_mode="Markdown")
        return
    if message.chat.type != 'private':
        _safe_reply(message, "⚠️ In a private chat use `/remove` to revoke a subscriber. In a group, use `/remove` to kick a member.", parse_mode="Markdown")
        return

    # Dismiss previous bot reply
    dismiss_previous(message.chat.id, message.from_user.id)

    args = message.text.split()[1:]
    if args:
        target = args[0].strip()
        ch_filter = None
        if len(args) > 1:
            try:
                ch_filter = int(args[1].strip())
            except ValueError:
                pass

        # `/remove all` in a private DM -> revoke every active
        # subscriber across the admin's channels.
        if target.lower() == 'all':
            now = datetime.now().timestamp()
            admin_channel_ids = _admin_channel_ids()
            subs = []
            for s in users_col.find({}):
                if not is_active_subscription(s, now):
                    continue
                try:
                    if int(s['channel_id']) in admin_channel_ids:
                        subs.append(s)
                except (TypeError, ValueError):
                    continue
            if ch_filter is not None:
                subs = [s for s in subs if int(s['channel_id']) == ch_filter]
            if not subs:
                send_admin_reply("ℹ️ No active subscribers to remove.")
                return
            count = 0
            failed = []
            notified_users = set()
            for s in subs:
                removed, detail = _kick_from_group(s['channel_id'], s['user_id'])
                if removed:
                    count += 1
                    notified_users.add(s['user_id'])
                else:
                    failed.append(f"{s['channel_id']}: {detail}")
                time.sleep(0.05)
            for uid in notified_users:
                _send_revocation_message(uid)
            msg = f"✅ Removed *{count}* active subscriber record(s) across your channels."
            if failed:
                msg += "\n\n⚠️ Some bans failed:\n" + "\n".join(failed[:5])
            send_admin_reply(msg, parse_mode="Markdown")
            return

        target_uid = None
        if target.isdigit() or (target.startswith('-') and target[1:].isdigit()):
            target_uid = int(target)
        else:
            target_uid, _ = _resolve_username_to_id(target, candidate_ids=_admin_active_subscriber_ids())

        if target_uid:
            if ch_filter is not None:
                if ch_filter not in _admin_channel_ids():
                    send_admin_reply("This channel is not managed by this admin.")
                    return
                sub = users_col.find_one({"user_id": {"$in": [target_uid, str(target_uid)]},
                                          "channel_id": {"$in": [ch_filter, str(ch_filter)]}})
                if not sub or not is_active_subscription(sub):
                    send_admin_reply("No active subscription found for this user in that channel.")
                    return
                _show_remove_channel_confirmation(message.chat.id, target_uid, ch_filter)
                return
            show_user_channels(message.chat.id, target_uid, message=message)
            return
        else:
            send_admin_reply(f"❌ Could not resolve `{escape_markdown(target)}`. Check the spelling (usernames are case-insensitive), try their numeric User ID, or use `/remove` without arguments to pick from the menu.", parse_mode="Markdown")
            return

    show_active_users(message.chat.id, user_id=message.from_user.id, message=message)


@bot.callback_query_handler(func=lambda call: call.data == "noop")
def cb_noop(call):
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda call: call.data.startswith('rmuserpage_'))
def cb_rmuser_page(call):
    if not _require_admin(call):
        return
    page = int(call.data.split('_')[1])
    bot.answer_callback_query(call.id)
    show_active_users(call.message.chat.id, user_id=call.from_user.id, message=None, page=page,
                      message_id=call.message.message_id)


@bot.callback_query_handler(func=lambda call: call.data.startswith('rmuserlist_'))
def cb_rmuser_list(call):
    if not _require_admin(call):
        return
    user_id = int(call.data.split('_')[1])
    bot.answer_callback_query(call.id)
    show_user_channels(call.message.chat.id, user_id, message=None, page=0,
                       message_id=call.message.message_id)


def _show_remove_channel_confirmation(chat_id, user_id, channel_id):
    channel = channels_col.find_one({"channel_id": {"$in": [int(channel_id), str(channel_id)]}})
    name = escape(str((channel or {}).get("name") or channel_id))
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("Yes, remove from this channel",
                                    callback_data=f"rmuserchconfirm_{user_id}_{channel_id}"))
    markup.add(InlineKeyboardButton("Back", callback_data=f"rmuserlist_{user_id}"))
    bot.send_message(chat_id, f"Remove user <code>{user_id}</code> from <b>{name}</b> only?",
                     reply_markup=markup, parse_mode="HTML")


def show_user_channels(chat_id, user_id, message=None, page=0, per_page=20, message_id=None):
    """Show all channels/groups subscribed by a specific user for the admin to selectively remove."""
    now = datetime.now().timestamp()
    admin_channel_ids = _admin_channel_ids()

    # Get all subscriptions for this user in admin's channels
    subs = []
    seen_channels = set()
    for s in users_col.find({"user_id": {"$in": [user_id, str(user_id)]}}):
        try:
            channel_id = int(s['channel_id'])
            if channel_id in admin_channel_ids and channel_id not in seen_channels and is_active_subscription(s, now):
                subs.append(s)
                seen_channels.add(channel_id)
        except (TypeError, ValueError):
            continue

    if not subs:
        text = f"ℹ️ No active subscriptions found for user `{user_id}`."
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Back to subscribers", callback_data="rmuserback"),
                   InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
        if message_id:
            edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")
        elif message:
            send_command_reply(message, text, reply_markup=markup, parse_mode="Markdown")
        else:
            bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")
        return

    # Sort by channel_id
    subs.sort(key=lambda x: int(x['channel_id']))

    # Build user info
    uname = None
    fname = None
    for s in subs:
        if s.get('username'):
            uname = s['username']
            break
    if not uname:
        try:
            seen = seen_users_col.find_one({"user_id": user_id})
            if seen:
                uname = seen.get('username')
                fname = seen.get('first_name')
        except Exception:
            pass
    if not uname and not fname:
        try:
            member = chat_members_col.find_one({"user_id": user_id})
            if member:
                fname = member.get('first_name')
        except Exception:
            pass

    if uname:
        user_label = f"@{uname}"
    elif fname:
        user_label = fname
    else:
        user_label = f"User {user_id}"

    total = len(subs)
    start = page * per_page
    end = min(start + per_page, total)
    page_subs = subs[start:end]

    lines = [f"👤 {escape_markdown(str(user_label))}"]
    lines.append(f"📋 Subscribed Channels ({start+1}-{end} of {total}):")
    lines.append("Select one channel to remove access from that channel only.")
    lines.append("")

    for s in page_subs:
        ch_id = s.get('channel_id')
        ch_name = "Unknown channel"
        try:
            ch = channels_col.find_one({"channel_id": int(ch_id)})
            if ch:
                ch_name = ch.get('name') or f"Channel {ch_id}"
        except Exception:
            pass
        lines.append(f"• {escape_markdown(str(ch_name))} (`{ch_id}`)")

    text = "\n".join(lines)

    markup = InlineKeyboardMarkup()
    for s in page_subs:
        ch_id = s.get('channel_id')
        ch_name = "?"
        try:
            ch = channels_col.find_one({"channel_id": int(ch_id)})
            if ch:
                ch_name = ch.get('name') or "?"
        except Exception:
            pass
        label = ch_name[:25] if len(ch_name) > 25 else ch_name
        markup.add(InlineKeyboardButton(f"❌ {label}", callback_data=f"rmuserch_{user_id}_{ch_id}"))

    if total > per_page:
        markup.add(InlineKeyboardButton("⬅️ Prev", callback_data=f"rmuserchpage_{user_id}_{page-1}" if page > 0 else "noop"),
                   InlineKeyboardButton("➡️ Next", callback_data=f"rmuserchpage_{user_id}_{page+1}" if end < total else "noop"))

    markup.add(InlineKeyboardButton("🔙 Back to subscribers", callback_data="rmuserback"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))

    if message_id:
        edit_menu(chat_id, message_id, text, reply_markup=markup, parse_mode="Markdown")
    elif message:
        send_command_reply(message, text, reply_markup=markup, parse_mode="Markdown")
    else:
        bot.send_message(chat_id, text, reply_markup=markup, parse_mode="Markdown")


@bot.callback_query_handler(func=lambda call: call.data == "rmuserback")
def cb_rmuser_back(call):
    if not _require_admin(call):
        return
    bot.answer_callback_query(call.id)
    show_active_users(call.message.chat.id, user_id=call.from_user.id, message=None, page=0,
                      message_id=call.message.message_id)


@bot.callback_query_handler(func=lambda call: call.data.startswith('rmuserch_'))
def cb_rmuser_ch_confirm(call):
    if not _require_admin(call):
        return
    parts = call.data.split('_')
    user_id = int(parts[1])
    channel_id = parts[2]
    if int(channel_id) not in _admin_channel_ids():
        bot.answer_callback_query(call.id, "Channel is not managed by this admin.", show_alert=True)
        return
    sub = users_col.find_one({
        "user_id": {"$in": [user_id, str(user_id)]},
        "channel_id": {"$in": [int(channel_id), str(channel_id)]},
    })
    if not sub or not is_active_subscription(sub):
        bot.answer_callback_query(call.id, "No active subscription in this channel.", show_alert=True)
        return
    channel = channels_col.find_one({"channel_id": {"$in": [int(channel_id), str(channel_id)]}}) or {}
    identity = seen_users_col.find_one({"user_id": {"$in": [user_id, str(user_id)]}}) or {}
    first = identity.get("first_name") or sub.get("first_name") or "Not available"
    last = identity.get("last_name") or sub.get("last_name") or "Not available"
    username = identity.get("username") or sub.get("username")
    user_name = escape(str(username).lstrip("@")) if username else None
    username_html = f'<a href="tg://user?id={user_id}">@{user_name}</a>' if user_name else "Not set"
    def display_date(value):
        try:
            if isinstance(value, datetime):
                return value.strftime("%d %b %Y, %H:%M")
            return datetime.fromtimestamp(float(value)).strftime("%d %b %Y, %H:%M")
        except (TypeError, ValueError, OverflowError, OSError):
            return "Not available"
    start = sub.get("start_date") or sub.get("created_at")
    if not start and isinstance(sub.get("_id"), ObjectId):
        start = sub["_id"].generation_time
    access_type = sub.get("subscription_type") or "Paid"
    plan = access_type.replace("_", " ").title()
    if sub.get("bundle_id"):
        bundle = offer_bundles_col.find_one({"bundle_id": sub["bundle_id"]}) or {}
        plan = bundle.get("title") or plan
    elif sub.get("trial_plan_id"):
        trial = free_trials_col.find_one({"trial_id": sub["trial_plan_id"]}) or {}
        plan = trial.get("name") or plan
    expiry = "Lifetime" if sub.get("lifetime") else display_date(sub.get("expiry"))
    name = escape(str(channel.get("name") or channel_id))
    details = (
        f"👤 <b>User details</b>\n"
        f"Name: {escape(str(first))} {escape(str(last)) if last != 'Not available' else ''}\n"
        f"Username: {username_html}\nUser ID: <code>{user_id}</code>\n\n"
        f"📋 <b>Channel subscription</b>\n"
        f"Group Name: <b>{name}</b>\nChannel ID: <code>{channel_id}</code>\n"
        f"Plan: {escape(str(plan))}\nStatus: Active\n"
        f"Started: {display_date(start)}\nExpires: {expiry}\n\n"
        "Remove access to this channel only?"
    )
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("✅ Yes, Remove", callback_data=f"rmuserchconfirm_{user_id}_{channel_id}"))
    markup.add(InlineKeyboardButton("🔙 Back", callback_data=f"rmuserlist_{user_id}"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    edit_menu(call.message.chat.id, call.message.message_id, details, reply_markup=markup, parse_mode="HTML")
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda call: call.data.startswith('rmuserchconfirm_'))
def cb_rmuser_ch_do(call):
    if not _require_admin(call):
        return
    parts = call.data.split('_')
    user_id = int(parts[1])
    channel_id = parts[2]
    bot.answer_callback_query(call.id, "Removing...")
    admin_channel_ids = _admin_channel_ids()
    try:
        if int(channel_id) in admin_channel_ids:
            sub = users_col.find_one({
                "user_id": {"$in": [user_id, str(user_id)]},
                "channel_id": {"$in": [int(channel_id), str(channel_id)]},
            })
            if not sub or not is_active_subscription(sub):
                text = "ℹ️ This user no longer has an active subscription in this channel."
            else:
                removed, detail = _kick_from_group(sub["channel_id"], sub["user_id"])
                if removed:
                    users_col.delete_many({
                        "user_id": {"$in": [user_id, str(user_id)]},
                        "channel_id": {"$in": [int(channel_id), str(channel_id)]},
                    })
                    channel = channels_col.find_one({"channel_id": {"$in": [int(channel_id), str(channel_id)]}})
                    name = escape(str((channel or {}).get("name") or channel_id))
                    text = f"✅ Removed user <code>{user_id}</code> from <b>{name}</b> only."
                    if "could not be revoked" in detail:
                        text += "\n⚠️ Some invite links could not be revoked. Check the bot's invite permissions."
                    try:
                        bot.send_message(
                            user_id,
                            f"Your access to <b>{name}</b> was removed by the admin. "
                            "Your other subscriptions are unchanged.",
                            parse_mode="HTML", reply_markup=_contact_admin_markup(channel), vanish_delay=None,
                        )
                    except Exception as e:
                        print(f"[remove] notification failed user={user_id}: {e}", flush=True)
                else:
                    text = f"⚠️ Failed to remove user `{user_id}` from channel `{channel_id}`: {detail}"
        else:
            text = f"⚠️ Channel `{channel_id}` is not managed by this admin."
    except (TypeError, ValueError):
        text = f"⚠️ Invalid channel ID: `{channel_id}`"

    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🔙 Back to user channels", callback_data=f"rmuserlist_{user_id}"))
    markup.add(InlineKeyboardButton("🔙 Back to subscribers", callback_data="rmuserback"))
    markup.add(InlineKeyboardButton("✖️ Close", callback_data="ui_close"))
    edit_menu(call.message.chat.id, call.message.message_id, text, reply_markup=markup, parse_mode="HTML" if text.startswith("✅") else "Markdown")


@bot.callback_query_handler(func=lambda call: call.data.startswith('rmuserchcancel_'))
def cb_rmuser_ch_cancel(call):
    if not _require_admin(call):
        return
    user_id = int(call.data.split('_')[1])
    bot.answer_callback_query(call.id)
    show_user_channels(call.message.chat.id, user_id, message=None, page=0,
                       message_id=call.message.message_id)


@bot.callback_query_handler(func=lambda call: call.data.startswith('rmuserchpage_'))
def cb_rmuser_ch_page(call):
    if not _require_admin(call):
        return
    parts = call.data.split('_')
    # rmuserchpage_{user_id}_{page}
    user_id = int(parts[1])
    page = int(parts[2])
    bot.answer_callback_query(call.id)
    show_user_channels(call.message.chat.id, user_id, message=None, page=page,
                       message_id=call.message.message_id)


@bot.message_handler(commands=['remove'])
@bot.channel_post_handler(commands=['remove'])
def group_remove_handler(message):
    """In groups/channels: chat admins can kick members. In private DM: bot admins can revoke subscriptions."""
    if getattr(message.chat, 'type', None) == 'private':
        removeuser_handler(message)
        return

    if message.chat.type not in ('group', 'supergroup', 'channel'):
        _safe_reply(message, "❌ /remove only works in groups or channels.")
        return

    chat_id = message.chat.id

    if not _is_chat_admin_message(message):
        _safe_reply(message, "❌ Only chat administrators can use /remove.")
        return

    raw_text = message.text or getattr(message, 'caption', None) or ''

    # Case 1: reply to a user's message
    if message.reply_to_message:
        target = message.reply_to_message
        if getattr(target, 'sender_chat', None) is not None:
            _safe_reply(message, "❌ Cannot remove an anonymous admin or channel identity post.")
            return
        target_user = target.from_user
        if not target_user:
            _safe_reply(message, "❌ Could not identify the user from that message.")
            return
        if target_user.is_bot or target_user.id == GROUP_ANONYMOUS_BOT_ID:
            _safe_reply(message, "❌ Cannot remove a bot or anonymous admin.")
            return

        admin_ids = _get_protected_admin_ids(chat_id)
        if target_user.id in admin_ids:
            _safe_reply(message, "❌ Cannot remove a chat administrator.")
            return

        removed, detail = _kick_from_group(chat_id, target_user.id)
        if removed:
            _safe_reply(message, f"✅ Removed {target_user.first_name or 'user'} (`{target_user.id}`) from this chat.\n_{detail}_", parse_mode="Markdown")
        else:
            _safe_reply(message, f"❌ Failed to remove user: {detail}")
        return

    args = raw_text.split()[1:] if raw_text else []
    if not args:
        _safe_reply(message,
            "💡 *Usage in this group/channel:*\n\n"
            "• Reply to someone's message with `/remove`\n"
            "• `/remove @username`\n"
            "• `/remove <user_id>`\n"
            "• `/remove all` — remove all non-admin members/subscribers of this chat\n\n"
            "_The bot must be an admin with Ban users permission._",
            parse_mode="Markdown"
        )
        return

    arg = args[0].strip()

    # Case 2: /remove all
    if arg.lower() == 'all':
        admin_ids = _get_protected_admin_ids(chat_id)
        # Source of truth: paid subscribers of THIS channel (from users_col).
        # Fallback: anyone the bot has observed in the chat (message / join events).
        subscriber_ids = _channel_subscriber_ids(chat_id)
        seen_ids = _chat_seen_member_ids(chat_id)
        target_ids = (subscriber_ids | seen_ids) - admin_ids

        removed_count = 0
        failed_count = 0
        for u_id in target_ids:
            removed, _ = _kick_from_group(chat_id, u_id)
            if removed:
                removed_count += 1
            else:
                failed_count += 1
            time.sleep(0.05)

        chat_members_col.delete_many({"chat_id": {"$in": [int(chat_id), str(chat_id)]}, "user_id": {"$nin": list(admin_ids)}})

        _safe_reply(message,
            f"🧹 *Mass removal complete*\n\n"
            f"Subscribers found: *{len(subscriber_ids)}*\n"
            f"Members seen in chat: *{len(seen_ids)}*\n"
            f"Removed: *{removed_count}*\n"
            f"Failed: *{failed_count}*\n\n"
            "_Removal is based on your subscribers (users_col) plus anyone the bot "
            "has observed in this chat. The bot must be an admin with Ban users permission._",
            parse_mode="Markdown"
        )
        return

    # Case 3: /remove <user_id>
    if arg.isdigit() or (arg.startswith('-') and arg[1:].isdigit()):
        target_id = int(arg)
        admin_ids = _get_protected_admin_ids(chat_id)
        if target_id in admin_ids:
            _safe_reply(message, "❌ Cannot remove a chat administrator.")
            return
        removed, detail = _kick_from_group(chat_id, target_id)
        if removed:
            _safe_reply(message, f"✅ Removed user `{target_id}` from this chat.\n_{detail}_", parse_mode="Markdown")
        else:
            _safe_reply(message, f"❌ Failed to remove user `{target_id}`: {detail}", parse_mode="Markdown")
        return

    # Case 4: /remove @username
    if arg.startswith('@') or (arg and not arg.isdigit() and all(c.isalnum() or c == '_' for c in arg.lstrip('@'))):
        target_id, resolved_name = _resolve_username_to_id(
            arg,
            chat_id=chat_id,
            candidate_ids=_channel_subscriber_ids(chat_id) | _chat_seen_member_ids(chat_id),
        )
        if not target_id:
            _safe_reply(message,
                f"❌ User `{arg}` not found in my records.\n\n"
                "The bot can only see users who message/join after it was added.\n"
                "Try:\n"
                "• Reply to their message with `/remove`\n"
                "• Use `/remove <user_id>`\n"
                "• Run `/sync` first to collect member data",
                parse_mode="Markdown"
            )
            return
        admin_ids = _get_protected_admin_ids(chat_id)
        if target_id in admin_ids:
            _safe_reply(message, "❌ Cannot remove a chat administrator.")
            return
        display = f"@{resolved_name}" if resolved_name else str(target_id)
        removed, detail = _kick_from_group(chat_id, target_id)
        if removed:
            _safe_reply(message, f"✅ Removed {display} (`{target_id}`) from this chat.\n_{detail}_", parse_mode="Markdown")
        else:
            _safe_reply(message, f"❌ Failed to remove {display}: {detail}", parse_mode="Markdown")
        return

    _safe_reply(message, "❌ Invalid argument. Use `/remove @username`, `/remove <user_id>`, `/remove all`, or reply to a message.", parse_mode="Markdown")


@bot.chat_member_handler(func=lambda update: True)
def on_chat_member_update(update):
    """Keep chat_members_col in sync when people join or leave."""
    try:
        chat_id = update.chat.id
        user = update.new_chat_member.user
        if not user or user.is_bot:
            return
        old_member = getattr(update, "old_chat_member", None)
        new_member = getattr(update, "new_chat_member", None)
        joined = _chat_member_is_present(new_member) and not _chat_member_is_present(old_member)
        status = update.new_chat_member.status
        if status in ('member', 'restricted', 'administrator', 'creator'):
            track_chat_member(chat_id, user.id, getattr(user, 'username', None), getattr(user, 'first_name', None))
            if joined:
                _expire_used_access_invite(update, user)
                _expire_used_backup_invite(update, user)
                _notify_admin_of_free_access_join(update, user)
        elif status in ('left', 'kicked'):
            untrack_chat_member(chat_id, user.id)
    except Exception:
        pass

@bot.my_chat_member_handler(func=lambda update: True)
def on_my_chat_member_update(update):
    """Auto-collect chat data the moment the bot is added to a group/channel.

    Telegram sends the bot a my_chat_member update when it joins. At that point
    the bot records the chat and pulls the admin list (the only member data the
    Bot API lets a bot backfill). Non-admin members who were already present are
    still collected passively as they message/join afterwards."""
    try:
        chat_id = update.chat.id
        new_status = getattr(update.new_chat_member, 'status', None)
        old_status = getattr(update.old_chat_member, 'status', None)

        if new_status in ('member', 'administrator'):
            record_tracked_chat(chat_id, update.chat.type, update.chat)
            sync_chat_admins(chat_id)
            # Re-register the bot itself so it is never a removal target
            track_chat_member(chat_id, bot.get_me().id, None, "bot")
        elif new_status in ('left', 'kicked'):
            untrack_chat(chat_id)
        elif old_status in ('member', 'administrator') and new_status == 'administrator':
            # Bot promoted -> we can now read the admin list
            sync_chat_admins(chat_id)
    except Exception:
        pass

@bot.message_handler(commands=['sync'])
@bot.channel_post_handler(commands=['sync'])
def sync_handler(message):
    """/sync — in a group/channel any chat admin can trigger a member sync; in a
    private DM the bot owner can list tracked chats or re-sync one chat."""
    chat = message.chat

    # ---- Group / channel: chat admins trigger a member sync ----
    if getattr(chat, 'type', None) in ('group', 'supergroup', 'channel'):
        if not _is_chat_admin_message(message):
            _safe_reply(message, "❌ Only chat administrators can use /sync.")
            return

        chat_id = chat.id
        record_tracked_chat(chat_id, chat.type, chat)
        # Pull the admin list (the only pre-existing member data the Bot API exposes)
        sync_chat_admins(chat_id)

        # Backfill subscribers of this channel (from users_col) into chat_members so
        # /remove all & /remove @username can find them even if member events were missed.
        try:
            for s in users_col.find({"channel_id": {"$in": [int(chat_id), str(chat_id)]}}):
                uid = s.get('user_id')
                if not uid:
                    continue
                seen = None
                try:
                    seen = seen_users_col.find_one({"user_id": uid})
                except Exception:
                    pass
                uname = seen.get('username') if seen else None
                fname = seen.get('first_name') if seen else None
                track_chat_member(chat_id, uid, uname, fname)
        except Exception:
            pass

        members = list(chat_members_col.find({"chat_id": {"$in": [int(chat_id), str(chat_id)]}}))
        members.sort(key=lambda m: (str(m.get('username') or '').lower(), str(m.get('user_id') or '')))
        admin_ids = _get_protected_admin_ids(chat_id)
        try:
            bot_uid = bot.get_me().id
        except Exception:
            bot_uid = None

        user_lines = []
        for m in members:
            uid = m.get('user_id')
            uname = m.get('username')
            if uid == bot_uid:
                continue
            if not uid:
                # Username-only record (imported via /import but not yet resolved to a
                # numeric ID) — show it so imported members are visible after a sync.
                if uname:
                    user_lines.append(f"• @{escape_markdown(uname)} — ⏳ awaiting numeric ID")
                continue
            name = escape_markdown(m.get('first_name') or 'Unknown')
            tag = ""
            if uid in admin_ids:
                tag = " 👑(admin)"
            if uname:
                user_lines.append(f"• {name} (@{escape_markdown(uname)}) — `{uid}`{tag}")
            else:
                user_lines.append(f"• {name} — `{uid}`{tag}")

        if not user_lines:
            _safe_reply(message,
                "ℹ️ *Sync Complete* — but no members found yet.\n\n"
                "The bot can only see users who message or join after it was added (plus admins).\n"
                "Silent pre-existing members will appear here once they send a message or join via the bot's invite link.",
                parse_mode="Markdown",
                delay=SYNC_VANISH_SECONDS
            )
            return

        # First message carries the header plus the user list; if that would exceed
        # ~3500 chars (Telegram caps a message at ~4096), the remainder is sent as
        # "👥" continuation chunks. Names/usernames are escaped so a stray '_' in a
        # member's name can't make Telegram reject the whole message.
        header = f"✅ *Sync Complete!*\n📊 Stored *{len(user_lines)}* user(s) in the database.\n\n*Synced users are:*\n"
        messages = [header]
        for line in user_lines:
            if len(messages[-1]) + len(line) + 1 > 3500:
                messages.append("👥 ")
            messages[-1] += line + "\n"
        for text in messages:
            _safe_reply(message, text, parse_mode="Markdown", delay=SYNC_VANISH_SECONDS)
        return

    # ---- Private DM (bot owner only): tracked chats overview / targeted sync ----
    if not message.from_user or not is_admin_user_id(message.from_user.id):
        send_command_reply(message, "❌ Access denied.")
        return

    args = message.text.split()[1:]
    if args:
        try:
            chat_id = int(args[0].strip())
        except ValueError:
            send_command_reply(message, "❌ Invalid chat id. Usage: `/sync` or `/sync <chat_id>`", parse_mode="Markdown")
            return
        sync_chat_admins(chat_id)
        count = chat_members_col.count_documents({"chat_id": chat_id})
        send_command_reply(message, f"✅ Re-synced admins for chat `{chat_id}`.\nKnown members there: {count}", parse_mode="Markdown")
        return

    chats = list(tracked_chats_col.find({"active": True}))
    if not chats:
        send_command_reply(message, "ℹ️ No tracked chats yet. Add the bot to a group/channel and it will be recorded automatically.")
        return
    lines = ["📋 *Chats the bot is in:*"]
    for c in chats:
        title = c.get('title') or c.get('type') or 'chat'
        n = chat_members_col.count_documents({"chat_id": c['chat_id']})
        lines.append(f"• {title} (`{c['chat_id']}`) — {n} members tracked")
    send_command_reply(message, "\n".join(lines), parse_mode="Markdown")

@bot.message_handler(commands=['import'])
@bot.channel_post_handler(commands=['import'])
def import_members_handler(message):
    """Bulk-import a group/channel member list.

    In a group/channel: any chat admin can import for the CURRENT chat:
      /import                -> reply to a text message or .txt/.csv file
                                that contains the member list
      /import @u1 @u2 123456789  -> inline list

    In a private DM the bot owner can import for a specific chat:
      /import <chat_id>      -> reply to a text message or .txt/.csv file
      /import <chat_id> @u1 @u2 123456789  -> inline list

    Each list line accepts: 123456789 / @username / Name @username /
    Name @username (123456789). User IDs are stored directly; usernames are
    resolved to a numeric ID via Telegram when possible and otherwise stored
    as username-only records — no interaction from those users is required."""
    chat = message.chat
    chat_type = getattr(chat, 'type', None)
    is_chat = chat_type in ('group', 'supergroup', 'channel')

    if is_chat:
        if not _is_chat_admin_message(message):
            _safe_reply(message, "❌ Only chat administrators can use /import.")
            return
        chat_id = chat.id
        args = message.text.split()[1:]
        list_args = args
    else:
        if not message.from_user or not is_admin_user_id(message.from_user.id):
            send_command_reply(message, "❌ Access denied.")
            return
        args = message.text.split()[1:]
        if not args:
            send_command_reply(message,
                "📥 *Import Member List*\n\n"
                "Send `/import <chat_id>` as a reply to a text message or a `.txt`/`.csv` "
                "file containing the member list (copy it from the group's member list "
                "in the Telegram app).\n\n"
                "Each line can be:\n"
                "• `123456789`\n"
                "• `@username`\n"
                "• `Name @username`\n"
                "• `Name @username (123456789)`\n\n"
                "Example: `/import -100123456789` replied to your list file.",
                parse_mode="Markdown")
            return
        try:
            chat_id = int(args[0].strip())
        except ValueError:
            send_command_reply(message, "❌ Invalid chat id. Usage: `/import <chat_id>`", parse_mode="Markdown")
            return
        list_args = args[1:]

    raw_text = ""
    reply = message.reply_to_message
    if reply:
        if reply.text:
            raw_text = reply.text
        elif reply.caption:
            raw_text = reply.caption
        elif reply.document:
            try:
                file_info = bot.get_file(reply.document.file_id)
                downloaded = bot.download_file(file_info.file_path)
                raw_text = downloaded.decode('utf-8', errors='replace')
            except Exception as e:
                _safe_reply(message, f"❌ Could not read the file: {e}")
                return
    if not raw_text:
        raw_text = " ".join(list_args).replace(',', ' ').replace(';', '\n')

    if not raw_text.strip():
        if is_chat:
            _safe_reply(message,
                "❌ No member list found. Reply to a text message / file, or paste the list "
                "inline after /import.\nUsage: `/import @user1 123456789`", parse_mode="Markdown")
        else:
            send_command_reply(message,
                "❌ No member list found. Reply to a text message / file, or paste the list "
                "inline after the chat id.\nUsage: `/import <chat_id> @user1 123456789`",
                parse_mode="Markdown")
        return

    imported = import_chat_members(chat_id, raw_text)
    saved = store_imported_members(chat_id, imported)

    total = len(imported)
    if total == 0:
        if is_chat:
            _safe_reply(message,
                "❌ No valid entries found in that input.\n\n"
                "Each line must contain a user ID or an `@username` (e.g. `@john_doe`).",
                parse_mode="Markdown")
        else:
            send_command_reply(message,
                "❌ No valid entries found in that input.\n\n"
                "Each line must contain a user ID or an `@username` (e.g. `@john_doe`).",
                parse_mode="Markdown")
        return

    unresolved = total - saved
    summary = (
        f"✅ *Import Complete!*\n"
        f"📊 Stored *{saved}* entr{'y' if saved == 1 else 'ies'} for chat `{chat_id}`"
        f"{f' ({unresolved} pending username resolution)' if unresolved else ''}."
    )
    if is_chat:
        _safe_reply(message, summary, parse_mode="Markdown")
    else:
        send_command_reply(message, summary, parse_mode="Markdown")

# --- ABANDONED CART NUDGE ---
def send_abandoned_cart_nudges():
    """One gentle reminder to users who added items to their cart but never checked out
    within CART_NUDGE_MINUTES of the last cart update. Fires once per cart; carts stale
    for CART_MAX_AGE_DAYS get pruned."""
    now = datetime.now()
    cutoff = now - timedelta(minutes=CART_NUDGE_MINUTES)
    stale_cutoff = now - timedelta(days=CART_MAX_AGE_DAYS)
    try:
        for doc in carts_col.find({"updated_at": {"$lte": cutoff}, "nudged": {"$ne": True}}):
            try:
                items = doc.get('items') or []
                if not items:
                    continue
                total = cart_total(items)
                discount, grand_total = bundle_discount(items)
                text = _build_abandoned_cart_nudge(items, grand_total, discount)
                markup = InlineKeyboardMarkup().add(
                    InlineKeyboardButton("🛒 𝙑𝙞𝙚𝙬 𝘾𝙖𝙧𝙩", callback_data="cart_view", style="success")
                )
                try:
                    bot.send_message(doc['user_id'], text, reply_markup=markup, vanish_delay=None)
                except Exception:
                    pass
                carts_col.update_one({"_id": doc['_id']}, {"$set": {"nudged": True, "nudge_sent_at": datetime.now()}})
            except Exception:
                continue
        carts_col.delete_many({"updated_at": {"$lte": stale_cutoff}})
    except Exception:
        pass


def _build_abandoned_cart_nudge(items, grand_total, discount=0):
    names = ", ".join(i.get('name', '?') for i in items[:3])
    extra = f"\n🎁 Bundle deal: you save ₹{discount} with 3+ channels!" if discount else ""
    return (
        "Hey, you left some channels in your cart and never finished checkout. 🛒\n\n"
        f"{names}{'…' if len(items) > 3 else ''}\n\n"
        f"💰 Total: ₹{grand_total}{extra}\n\n"
        "Tap below to review your cart and complete your purchase."
    )


def _build_winback_message(channel_name):
    return (
        f"👋 We miss you!\n\n"
        f"Your subscription to *{channel_name}* lapsed a few days ago. "
        "Come back and jump right in — plans are still available.\n\n"
        "*See you there!*"
    )


def _build_expiry_reminder_message(channel_name, remaining_seconds, is_trial=False, is_weekly=False):
    if is_weekly:
        lead = "Your access ends in about a week. Renew early to keep your place."
    elif is_trial:
        lead = "Upgrade to a paid plan so you don't lose access!"
    else:
        lead = "Renew now so you don't lose access!"
    access_label = "free trial" if is_trial else "subscription"
    return (
        f"⏰ *Reminder:* your {access_label} to *{channel_name}* expires in "
        f"{format_time_left(remaining_seconds)}.\n\n{lead}"
    )


def _build_expired_subscription_message():
    return "⚠️ Your subscription has expired.\n\nTo join again or renew, please click the button below:"

# --- WIN-BACK FOR EXPIRED USERS ---
def backfill_expired_subs():
    """One-time: derive lapsed subscriptions from historical payment logs so the win-back
    DM can reach users whose subs expired before this feature shipped. Only fills records
    that lapsed within the recent WINBACK_LOOKBACK_DAYS window (and more than
    WINBACK_AFTER_DAYS ago), to avoid DMing stale contacts from months back."""
    try:
        if expired_subs_col.count_documents({}) > 0:
            return
    except Exception:
        return
    lookback = datetime.now() - timedelta(days=WINBACK_LOOKBACK_DAYS)
    min_lapse = datetime.now() - timedelta(days=WINBACK_AFTER_DAYS)
    for p in payments_col.find({}):
        try:
            minutes = p.get('minutes')
            if not minutes or str(minutes).lower() in ('lifetime', 'bundle_discount'):
                continue
            ts = p.get('timestamp')
            if not ts:
                continue
            expiry_ts = int(ts.timestamp()) + int(minutes) * 60
            if expiry_ts <= lookback.timestamp() or expiry_ts > min_lapse.timestamp():
                continue
            ch_id = p.get('channel_id')
            u_id = p.get('user_id')
            if ch_id is None or u_id is None:
                continue
            expired_subs_col.update_one(
                {"user_id": int(u_id), "channel_id": int(ch_id)},
                {"$set": {"user_id": int(u_id), "channel_id": int(ch_id),
                          "expired_at": datetime.fromtimestamp(expiry_ts)},
                 "$setOnInsert": {"winback_sent": False}},
                upsert=True
            )
        except Exception:
            continue

def send_winback_offers():
    """Auto-DM users whose paid subscription lapsed WINBACK_AFTER_DAYS+ days ago with a
    gentle 'come back' offer. Fires once per (user, channel)."""
    try:
        bot_username = bot.get_me().username
    except Exception:
        bot_username = None
    cutoff = datetime.now() - timedelta(days=WINBACK_AFTER_DAYS)
    try:
        for doc in expired_subs_col.find({"expired_at": {"$lte": cutoff}, "winback_sent": {"$ne": True}}):
            try:
                ch = channels_col.find_one({"channel_id": int(doc.get('channel_id'))})
            except Exception:
                ch = None
            ch_name = ch['name'] if ch else "your subscription"
            ch_id = doc.get('channel_id')
            if ch_id is None:
                continue
            markup = InlineKeyboardMarkup()
            if bot_username:
                rejoin_url = f"https://t.me/{bot_username}?start={ch_id}"
                markup.add(InlineKeyboardButton("🔄 Come Back", url=rejoin_url, style="success"))
            body = _build_winback_message(ch_name)
            try:
                bot.send_message(
                    doc['user_id'], body, reply_markup=markup, parse_mode="Markdown",
                    vanish_delay=None,
                )
            except Exception:
                pass
            # Mark as sent even if the DM failed (blocked bot / unreachable), so it's never retried.
            try:
                expired_subs_col.update_one({"_id": doc['_id']}, {"$set": {"winback_sent": True, "winback_sent_at": datetime.now()}})
            except Exception:
                pass
    except Exception:
        pass

# Automate Kicking
def kick_expired_users():
    now = datetime.now().timestamp()
    # Free trials: mark claims whose access window has ended as 'expired'.
    # Claims are PERMANENT — they are never deleted, so the one-trial-ever rule
    # holds even after the trial ends, the user leaves, or the bot restarts.
    try:
        free_trial_claims_col.update_many(
            {"status": "active", "trial_expiry": {"$type": "date", "$lte": datetime.now()}},
            {"$set": {"status": "expired", "expired_at": datetime.now()}}
        )
    except Exception:
        pass
    # Lifetime subscribers have expiry=None and are never kicked
    expired_users = list(users_col.find({"expiry": {"$lte": now}, "lifetime": {"$ne": True}}))
    try:
        bot_username = bot.get_me().username
    except Exception:
        bot_username = None

    for user in expired_users:
        try:
            # Record the lapse first (for the 3-day win-back DM) — before the users_col
            # record is removed below.
            try:
                ch_id = user.get('channel_id')
                if ch_id is not None:
                    expired_subs_col.update_one(
                        {"user_id": int(user['user_id']), "channel_id": int(ch_id)},
                        {"$set": {"user_id": int(user['user_id']), "channel_id": int(ch_id),
                                  "expired_at": datetime.fromtimestamp(user.get('expiry') or now)},
                         "$setOnInsert": {"winback_sent": False}},
                        upsert=True
                    )
            except Exception:
                pass
            removed, detail = _kick_from_group(user['channel_id'], user['user_id'])

            rejoin_url = f"https://t.me/{bot_username}?start={user['channel_id']}" if bot_username else f"https://t.me/{bot_username}"
            markup = InlineKeyboardMarkup().add(InlineKeyboardButton("🔄 Re-join / Renew", url=rejoin_url))
            try:
                bot.send_message(user['user_id'], _build_expired_subscription_message(), reply_markup=markup)
            except Exception:
                pass

            # _kick_from_group already deletes the users_col record when removal
            # succeeds; if it failed (e.g. bot lost admin rights), still drop the
            # record so an un-kickable stale entry doesn't get retried forever.
            if not removed:
                users_col.delete_one({"_id": user['_id']})
        except Exception:
            pass

# Automate Expiry Reminders (24h and 1h before a plan expires)
def send_expiry_reminders():
    now = datetime.now().timestamp()
    try:
        bot_username = bot.get_me().username
    except Exception:
        bot_username = None

    def _notify(user, remaining, flag_field):
        ch = channels_col.find_one({"channel_id": user['channel_id']})
        ch_name = ch['name'] if ch else "your channel"
        rejoin_url = f"https://t.me/{bot_username}?start={user['channel_id']}" if bot_username else f"https://t.me/{bot_username}"
        markup = InlineKeyboardMarkup().add(InlineKeyboardButton("🔄 Renew Now", url=rejoin_url))
        body = _build_expiry_reminder_message(
            ch_name,
            remaining,
            is_trial=user.get('subscription_type') == 'free_trial',
            is_weekly=flag_field == 'reminded_7d',
        )
        try:
            bot.send_message(
                user['user_id'],
                body,
                reply_markup=markup, parse_mode="Markdown"
            )
        except Exception:
            pass
        # Mark as sent even if the DM failed (e.g. user blocked the bot), so we don't retry forever
        try:
            users_col.update_one({"_id": user['_id']}, {"$set": {flag_field: True}})
        except Exception:
            pass

    # 7-day window: send once between six and seven days before expiry.
    for user in users_col.find({
        "expiry": {"$lte": now + 7 * 24 * 3600, "$gt": now + 6 * 24 * 3600},
        "reminded_7d": {"$ne": True},
        "lifetime": {"$ne": True}
    }):
        _notify(user, user['expiry'] - now, "reminded_7d")

    # 24-hour window: expiry is within the next 24h but more than 1h away, and not yet reminded
    # (lifetime subscribers have expiry=None and are excluded entirely)
    for user in users_col.find({
        "expiry": {"$lte": now + 24 * 3600, "$gt": now + 3600},
        "reminded_24h": {"$ne": True},
        "lifetime": {"$ne": True}
    }):
        _notify(user, user['expiry'] - now, "reminded_24h")

    # 1-hour window: expiry is within the next hour, still active, and not yet reminded
    for user in users_col.find({
        "expiry": {"$lte": now + 3600, "$gt": now},
        "reminded_1h": {"$ne": True},
        "lifetime": {"$ne": True}
    }):
        _notify(user, user['expiry'] - now, "reminded_1h")

# --- STARTUP ---
def _migrate_trial_claim_unique_index():
    """Migrate the one-trial-ever guarantee from the legacy 3-field unique index
    (user_id, channel_id, trial_plan_id) to the new 2-field unique index
    (user_id, channel_id).

    Restart-safe and idempotent: creating an index that already exists and
    dropping one that doesn't are both no-ops. Before building the new unique
    index we DETECT legacy duplicates (a user who claimed two different trial
    plans on the same channel under the old rule). Duplicate records are NEVER
    deleted: each older duplicate is copied intact (same _id) into the
    free_trial_claims_history archive collection, then removed from the live
    claims collection so the unique index can be created. The most recent claim
    per key stays in the live collection as the canonical record."""
    new_key = "user_id_1_channel_id_1"
    legacy_keys = ["user_id_1_channel_id_1_trial_plan_id_1"]

    try:
        existing = set(free_trial_claims_col.index_information().keys())
    except Exception:
        existing = set()

    if new_key not in existing:
        # New unique index not built yet -> detect legacy duplicates first.
        groups = {}
        try:
            for c in free_trial_claims_col.find({}):
                k = (int(c.get('user_id') or 0), int(c.get('channel_id') or 0))
                groups.setdefault(k, []).append(c)
        except Exception:
            groups = {}
        dups = {k: v for k, v in groups.items() if len(v) > 1}
        if dups:
            print(f"[free-trial] WARNING: {len(dups)} (user, channel) keys have more "
                  f"than one claim. Archiving all but the newest per key into the "
                  f"history collection (claim records are never deleted).")
            for k, claims in dups.items():
                claims.sort(key=lambda c: c.get('claimed_at') or datetime.min)
                for c in claims[:-1]:
                    # Preserve history first (keyed by the same _id so a re-run of
                    # this migration is idempotent), then remove from live claims.
                    try:
                        free_trial_claims_history_col.insert_one(dict(c))
                    except DuplicateKeyError:
                        pass  # already archived on a previous run
                    except Exception:
                        pass
                    try:
                        free_trial_claims_col.delete_one({"_id": c['_id']})
                    except Exception:
                        pass

    try:
        # The one-trial-ever guarantee now lives in this unique index.
        free_trial_claims_col.create_index([("user_id", 1), ("channel_id", 1)], unique=True)
    except Exception as e:
        print(f"[free-trial] could not create unique (user_id, channel_id) index: {e}")

    for name in legacy_keys:
        try:
            free_trial_claims_col.drop_index(name)
        except Exception:
            pass

def setup_indexes():
    """Create/ensure free-trial indexes safely at startup. Idempotent: it does not
    crash if an index already exists (MongoDB create_index is a no-op then)."""
    try:
        free_trials_col.create_index([("trial_id", 1)], unique=True)
        free_trials_col.create_index([("channel_id", 1)])
    except Exception:
        pass
    try:
        # One-trial-ever unique index + safe migration of the legacy 3-field index.
        _migrate_trial_claim_unique_index()
    except Exception:
        pass
    try:
        free_trial_claims_col.create_index([("user_id", 1)])
        free_trial_claims_col.create_index([("channel_id", 1)])
        free_trial_claims_col.create_index([("status", 1)])
    except Exception:
        pass
    try:
        pending_reactions_col.create_index([("chat_id", 1), ("message_id", 1)], unique=True)
    except Exception:
        pass
    try:
        carts_col.create_index([("user_id", 1)], unique=True)
    except Exception:
        pass
    try:
        scheduled_broadcasts_col.create_index([("status", 1), ("when_ts", 1)])
    except Exception:
        pass
    try:
        waitlist_col.create_index([("user_id", 1), ("channel_id", 1)], unique=True)
        waitlist_col.create_index([("channel_id", 1)])
    except Exception:
        pass
    try:
        expired_subs_col.create_index([("user_id", 1), ("channel_id", 1)], unique=True)
        expired_subs_col.create_index([("expired_at", 1)])
    except Exception:
        pass
    try:
        offer_bundles_col.create_index([("bundle_id", 1)], unique=True)
        offer_bundles_col.create_index([("enabled", 1)])
    except Exception:
        pass
    try:
        pending_offer_bundle_checkouts_col.create_index([("user_id", 1)])
    except Exception:
        pass
    try:
        payment_reply_routes_col.create_index(
            [("admin_chat_id", 1), ("admin_message_id", 1)], unique=True,
        )
    except Exception:
        pass
    try:
        fj_pending_requests_col.create_index([("channel_id", 1), ("user_id", 1)], unique=True)
        fj_pending_requests_col.create_index([("active", 1)])
        fj_pending_requests_col.create_index([("requested_at", 1)])
    except Exception:
        pass
    try:
        fj_block_messages_col.create_index([("user_id", 1), ("message_id", 1)])
    except Exception:
        pass

def bootstrap_counters():
    """One-time migration: if counters_col doesn't exist yet, seed it from whatever
    payment history already exists, so /stats totals don't reset to zero after this update."""
    if counters_col.count_documents({"_id": "stats"}) == 0:
        existing_sales = payments_col.count_documents({"minutes": {"$ne": "bundle_discount"}})
        existing_revenue = sum(p.get('amount', 0) for p in payments_col.find({}))
        counters_col.insert_one({"_id": "stats", "total_sales": existing_sales, "total_revenue": existing_revenue})
        print(f"Bootstrapped counters from existing history: {existing_sales} sales, ₹{existing_revenue} revenue.")

def cleanup_stale_fj_pending_requests():
    """Clean up stale pending join requests that are no longer valid.
    This runs periodically to remove requests that were never approved/rejected
    but the user is no longer pending (e.g. request expired, was cancelled, etc.)."""
    try:
        cutoff = datetime.now() - timedelta(days=7)  # remove requests older than 7 days
        result = fj_pending_requests_col.delete_many({
            "$or": [
                {"active": True, "requested_at": {"$lt": cutoff}},
                {"approved": True, "approved_at": {"$lt": cutoff}},
            ]
        })
        if result.deleted_count > 0:
            print(f"[fj_cleanup] removed {result.deleted_count} stale pending join requests")
    except Exception as e:
        print(f"[fj_cleanup] error: {e}")


def _run_startup_step(name, func):
    """Log startup progress while keeping optional setup errors visible."""
    print(f"[startup] starting {name}", flush=True)
    try:
        func()
    except Exception as e:
        print(f"[startup] {name} failed; continuing to Telegram polling: {e}", flush=True)
        traceback.print_exc()
    else:
        print(f"[startup] finished {name}", flush=True)


def _force_join_startup_diagnostics():
    try:
        fj_settings = get_force_join_settings()
        if fj_settings.get('enabled') and fj_settings.get('channels'):
            print("[fj_startup] Force Join is enabled. Running diagnostics...", flush=True)
            has_chat_join_handler = hasattr(bot, 'chat_join_request_handler') or hasattr(bot, 'register_chat_join_request_handler')
            print(f"[fj_startup] chat_join_request handler support: {has_chat_join_handler}", flush=True)
            if not has_chat_join_handler:
                print("[fj_startup] WARNING: chat_join_request handler may not be available. Event-based tracking will not work.", flush=True)
            for idx, ch in enumerate(fj_settings['channels'], 1):
                chat_id = _fj_resolve_chat_id(ch.get('channel'))
                title = ch.get('title') or ch.get('channel') or f'Channel {idx}'
                is_private = ch.get('is_private', False)
                print(f"[fj_startup] Channel {idx}: {title} (id={chat_id}, private={is_private})", flush=True)
                if chat_id is None:
                    print(f"[fj_startup]   WARNING: could not resolve chat_id for {title}", flush=True)
                    continue
                try:
                    chat_obj = bot.get_chat(chat_id)
                    print(f"[fj_startup]   get_chat OK: {getattr(chat_obj, 'title', '?')}", flush=True)
                except Exception as e:
                    print(f"[fj_startup]   get_chat FAILED: {e}", flush=True)
                    continue
                try:
                    bot_member = bot.get_chat_member(chat_id, bot.user.id)
                    bstatus = getattr(bot_member, 'status', None)
                    print(f"[fj_startup]   bot membership status: {bstatus}", flush=True)
                except Exception as e:
                    print(f"[fj_startup]   bot get_chat_member FAILED: {e}", flush=True)
                try:
                    pending_count = fj_pending_requests_col.count_documents({
                        "channel_id": int(chat_id),
                        "active": True
                    })
                    print(f"[fj_startup]   pending join requests in DB: {pending_count}", flush=True)
                except Exception as e:
                    print(f"[fj_startup]   could not query pending requests: {e}", flush=True)
                if is_private:
                    print("[fj_startup]   -> Private channel. Event-based tracking via chat_join_request handler is configured.", flush=True)
                    print("[fj_startup]   -> Ensure bot has 'Invite Users' permission to receive join request updates.", flush=True)
            print("[fj_startup] Force Join diagnostics complete.", flush=True)
        else:
            print("[fj_startup] Force Join is disabled or no channels configured.", flush=True)
    except Exception as e:
        print(f"[fj_startup] Force Join diagnostic error: {e}", flush=True)


def _run_background_startup_work():
    """Run database recovery and optional Telegram setup without delaying polling."""
    for name, func in (
        ("database indexes", setup_indexes),
        ("channel owner migration", adopt_existing_channel_owner),
        ("payment counters migration", bootstrap_counters),
        ("expired subscription migration", backfill_expired_subs),
        ("approved payment migration", backfill_legacy_approved_payments),
        ("pending reaction restore", resume_pending_reactions),
        ("Telegram command menu", setup_commands),
        ("Force Join diagnostics", _force_join_startup_diagnostics),
        ("managed channel availability check", check_managed_channel_availability),
    ):
        _run_startup_step(name, func)

if __name__ == '__main__':
    keep_alive()
    # These maintenance jobs and diagnostics can touch large Mongo collections
    # or make several Telegram API calls. Keep them off the polling thread.
    Thread(target=_run_background_startup_work, daemon=True).start()
    print("[startup] maintenance running in background; proceeding to Telegram polling", flush=True)
    scheduler = BackgroundScheduler()
    scheduler.add_job(kick_expired_users, 'interval', minutes=1)
    scheduler.add_job(send_expiry_reminders, 'interval', minutes=5)
    scheduler.add_job(run_scheduled_broadcasts, 'interval', minutes=1)
    scheduler.add_job(send_abandoned_cart_nudges, 'interval', minutes=5)
    scheduler.add_job(send_winback_offers, 'interval', minutes=15)
    scheduler.add_job(sync_all_tracked_chats, 'interval', minutes=30)
    scheduler.add_job(check_managed_channel_availability, 'interval', hours=6)
    scheduler.add_job(cleanup_stale_fj_pending_requests, 'interval', hours=1)
    scheduler.start()
    try:
        bot.remove_webhook()
    except Exception as e:
        print(f"[startup] couldn't remove webhook before polling: {e}", flush=True)
    # Small pause so that if a previous deploy's instance is still shutting down
    # (common on Render during a redeploy), it has time to release the getUpdates
    # connection before this instance starts polling — avoids a 409 Conflict.
    import time
    time.sleep(2)
    print("Bot startup complete; entering Telegram polling loop...", flush=True)
    # skip_pending=True: ignore any updates that piled up while no instance was polling
    # (e.g. during a redeploy), so old messages aren't reprocessed on restart.
    #
    # Telegram long polling can see transient connection resets or read timeouts.
    # infinity_polling retries those internally; this outer loop handles errors
    # that escape it, including a temporary 409 while an old Render instance exits.
    backoff = 3
    while True:
        try:
            with bot_runtime_lock:
                bot_runtime_state['polling'] = 'polling'
            bot.infinity_polling(
                # Keep the HTTP read timeout above Telegram's maximum long-poll
                # wait so a slow network response does not abort an active poll.
                timeout=60,
                long_polling_timeout=50,
                skip_pending=True,
                allowed_updates=[
                    'message', 'edited_message', 'callback_query',
                    'channel_post', 'edited_channel_post',
                    'chat_member', 'my_chat_member', 'chat_join_request',
                ],
            )
            break  # infinity_polling only returns on a clean stop
        except telebot.apihelper.ApiTelegramException as e:
            with bot_runtime_lock:
                bot_runtime_state['polling'] = 'retrying'
            if e.error_code == 409:
                print(f"⚠️ 409 Conflict (another poller still active) — retrying in {backoff}s...")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            raise
        except Exception as e:
            with bot_runtime_lock:
                bot_runtime_state['polling'] = 'retrying'
            print(f"⚠️ Polling crashed unexpectedly: {e} — retrying in {backoff}s...")
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
