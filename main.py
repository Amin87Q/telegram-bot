import logging
import asyncio
import uuid
import base64
import os
import random # For card generation
import re # For card format parsing
from datetime import datetime

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, Message
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes, CallbackQueryHandler, ConversationHandler
)
from telegram.error import TelegramError, BadRequest

# --- SQLite Database Setup ---
import sqlalchemy as sa
from sqlalchemy.orm import declarative_base, sessionmaker

# Define database models
Base = declarative_base()

class Setting(Base):
    __tablename__ = 'settings'
    key = sa.Column(sa.String, primary_key=True)
    value = sa.Column(sa.PickleType) # Stores Python objects (lists, sets)

class File(Base):
    __tablename__ = 'files'
    unique_id = sa.Column(sa.String, primary_key=True)
    telegram_file_id = sa.Column(sa.String, nullable=False)
    name = sa.Column(sa.String, nullable=False)
    file_type = sa.Column(sa.String, nullable=False) # 'document', 'photo', 'video'
    uploader_id = sa.Column(sa.BigInteger, nullable=False)
    upload_date = sa.Column(sa.DateTime, default=datetime.utcnow)
    likes = sa.Column(sa.Integer, default=0)

class OneTimeFile(Base): # NEW TABLE for one-time use files
    __tablename__ = 'one_time_files'
    unique_id = sa.Column(sa.String, primary_key=True)
    telegram_file_id = sa.Column(sa.String, nullable=False)
    name = sa.Column(sa.String, nullable=False)
    file_type = sa.Column(sa.String, nullable=False)
    uploader_id = sa.Column(sa.BigInteger, nullable=False)
    upload_date = sa.Column(sa.DateTime, default=datetime.utcnow)
    is_used = sa.Column(sa.Boolean, default=False)
    used_by_user_id = sa.Column(sa.BigInteger, nullable=True)
    used_date = sa.Column(sa.DateTime, nullable=True)

class User(Base):
    __tablename__ = 'users'
    id = sa.Column(sa.BigInteger, primary_key=True) # Telegram user ID
    first_name = sa.Column(sa.String)
    last_name = sa.Column(sa.String)
    username = sa.Column(sa.String)
    is_blocked = sa.Column(sa.Boolean, default=False)

class UserLike(Base):
    __tablename__ = 'user_likes'
    user_id = sa.Column(sa.BigInteger, primary_key=True, index=True)
    file_unique_id = sa.Column(sa.String, primary_key=True, index=True)
    sa.ForeignKeyConstraint(['file_unique_id'], ['files.unique_id'], ondelete='CASCADE')

class MenuItem(Base):
    __tablename__ = 'menu_items'
    id = sa.Column(sa.Integer, primary_key=True, autoincrement=True)
    text = sa.Column(sa.String, nullable=False)
    callback_data = sa.Column(sa.String, nullable=False, unique=True) # Or url if it's a URL button

class UnansweredQuestion(Base): # NEW TABLE for unanswered questions
    __tablename__ = 'unanswered_questions'
    id = sa.Column(sa.Integer, primary_key=True, autoincrement=True)
    user_id = sa.Column(sa.BigInteger, nullable=False)
    user_first_name = sa.Column(sa.String, nullable=True)
    user_username = sa.Column(sa.String, nullable=True)
    message_type = sa.Column(sa.String, nullable=False) # 'text', 'photo', 'video', 'document'
    file_id = sa.Column(sa.String, nullable=True) # For media messages
    text = sa.Column(sa.String, nullable=True) # For text messages
    caption = sa.Column(sa.String, nullable=True) # For media captions
    timestamp = sa.Column(sa.DateTime, default=datetime.utcnow)
    is_answered = sa.Column(sa.Boolean, default=False)
    admin_id_who_answered = sa.Column(sa.BigInteger, nullable=True)
    answered_timestamp = sa.Column(sa.DateTime, nullable=True)
    admin_forwarded_message_id = sa.Column(sa.Integer, nullable=True) # Message ID in admin's chat


DATABASE_URL = "sqlite:///bot_data.db"
engine = sa.create_engine(DATABASE_URL)
Base.metadata.create_all(engine) # Create tables if they don't exist
Session = sessionmaker(bind=engine)

def get_db_session():
    return Session()

# --- Configuration ---
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set")

BOT_USERNAME = "AminQ_Uploder_Bot" # Changed bot username as requested
SUPER_ADMIN_ID = 7801128896
DELETION_DELAY_SECONDS = 60
FILES_PER_PAGE = 5
QUESTIONS_PER_PAGE = 5 # For unanswered questions list

# --- Conversation Handler States ---
# Admin Panel States
(ADMIN_MENU, AWAIT_CHANNEL_ADD, AWAIT_CHANNEL_DEL,
AWAIT_ADMIN_ADD, AWAIT_ADMIN_DEL,
AWAIT_MENU_TEXT, AWAIT_MENU_CALLBACK, AWAIT_MENU_ITEM_DELETE) = range(8)

# Card Generator States (NEW FLOW)
(AWAIT_CARD_NUMBER_FORMAT, AWAIT_CARD_EXPIRY, AWAIT_CARD_CVV, AWAIT_CARD_QUANTITY) = range(8, 12)

# Base64 Decoder States (NEW)
(AWAIT_BASE64_TEXT,) = range(12, 13)

# One-Time File Upload States (NEW)
(AWAIT_ONE_TIME_FILE_UPLOAD,) = range(13, 14)

# Contact Admin States (NEW)
(USER_AWAITING_CONTACT_MESSAGE, ADMIN_AWAITING_REPLY) = range(14, 16)


# --- Logging Configuration ---
logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

# --- Database Helper Functions ---
def get_setting(key, default_value):
    session = get_db_session()
    setting = session.query(Setting).filter_by(key=key).first()
    session.close()
    return setting.value if setting else default_value

def set_setting(key, value):
    session = get_db_session()
    setting = session.query(Setting).filter_by(key=key).first()
    if setting:
        setting.value = value
    else:
        setting = Setting(key=key, value=value)
    session.add(setting)
    session.commit()
    session.close()

def get_bot_admins():
    return get_setting('admins', [SUPER_ADMIN_ID])

def add_bot_admin(admin_id):
    admins = get_bot_admins()
    if admin_id not in admins:
        admins.append(admin_id)
        set_setting('admins', admins)
        return True
    return False

def remove_bot_admin(admin_id):
    admins = get_bot_admins()
    if admin_id in admins:
        admins.remove(admin_id)
        set_setting('admins', admins)
        return True
    return False

def get_required_channels():
    return get_setting('channels', [])

def add_required_channel(channel_username):
    channels = get_required_channels()
    if channel_username not in channels:
        channels.append(channel_username)
        set_setting('channels', channels)
        return True
    return False

def remove_required_channel(channel_username):
    channels = get_required_channels()
    if channel_username in channels:
        channels.remove(channel_username)
        set_setting('channels', channels)
        return True
    return False

def get_menu_items():
    session = get_db_session()
    items = session.query(MenuItem).order_by(MenuItem.id).all() # Order by ID to keep consistent
    session.close()
    return items

def add_menu_item(text, callback_data):
    session = get_db_session()
    # Check if a menu item with this callback_data already exists
    existing_item = session.query(MenuItem).filter_by(callback_data=callback_data).first()
    if existing_item:
        session.close()
        return False # Item with this callback_data already exists

    new_item = MenuItem(text=text, callback_data=callback_data)
    session.add(new_item)
    session.commit()
    session.close()
    return True

def remove_menu_item(callback_data):
    session = get_db_session()
    item = session.query(MenuItem).filter_by(callback_data=callback_data).first()
    if item:
        session.delete(item)
        session.commit()
        session.close()
        return True
    session.close()
    return False

def save_user(user_data: Update.effective_user):
    session = get_db_session()
    user = session.query(User).filter_by(id=user_data.id).first()
    if not user:
        user = User(
            id=user_data.id,
            first_name=user_data.first_name,
            last_name=user_data.last_name,
            username=user_data.username,
            is_blocked=False
        )
        session.add(user)
    else:
        user.first_name = user_data.first_name
        user.last_name = user_data.last_name
        user.username = user_data.username
        user.is_blocked = False # Unblock if user interacts
    session.commit()
    session.close()

def block_user_in_db(user_id):
    session = get_db_session()
    user = session.query(User).filter_by(id=user_id).first()
    if user:
        user.is_blocked = True
        session.commit()
        session.close()

def get_all_active_users():
    session = get_db_session()
    users = session.query(User).filter_by(is_blocked=False).all()
    session.close()
    return users

def add_file_to_db(unique_id, telegram_file_id, name, file_type, uploader_id):
    session = get_db_session()
    new_file = File(
        unique_id=unique_id,
        telegram_file_id=telegram_file_id,
        name=name,
        file_type=file_type,
        uploader_id=uploader_id,
        upload_date=datetime.utcnow()
    )
    session.add(new_file)
    session.commit()
    session.close()
    return new_file

def get_file_from_db(unique_id):
    session = get_db_session()
    file = session.query(File).filter_by(unique_id=unique_id).first()
    session.close()
    return file

def delete_file_from_db(unique_id):
    session = get_db_session()
    file = session.query(File).filter_by(unique_id=unique_id).first()
    if file:
        session.delete(file)
        session.query(UserLike).filter_by(file_unique_id=unique_id).delete()
        session.commit()
        session.close()

def get_all_files_from_db():
    session = get_db_session()
    files = session.query(File).order_by(File.upload_date.desc()).all()
    session.close()
    return files

def toggle_like_in_db(user_id, file_unique_id):
    session = get_db_session()
    user_like = session.query(UserLike).filter_by(user_id=user_id, file_unique_id=file_unique_id).first()
    file = session.query(File).filter_by(unique_id=file_unique_id).first()
    if not file:
        session.close()
        return None, None

    if user_like:
        session.delete(user_like)
        file.likes -= 1
        liked = False
    else:
        new_like = UserLike(user_id=user_id, file_unique_id=file_unique_id)
        session.add(new_like)
        file.likes += 1
        liked = True
    session.commit()
    likes_count = file.likes
    session.close()
    return liked, likes_count

def has_user_liked_file(user_id, file_unique_id):
    session = get_db_session()
    user_like = session.query(UserLike).filter_by(user_id=user_id, file_unique_id=file_unique_id).first()
    session.close()
    return user_like is not None

def add_one_time_file_to_db(unique_id, telegram_file_id, name, file_type, uploader_id):
    session = get_db_session()
    new_file = OneTimeFile(
        unique_id=unique_id,
        telegram_file_id=telegram_file_id,
        name=name,
        file_type=file_type,
        uploader_id=uploader_id,
        upload_date=datetime.utcnow(),
        is_used=False # Initially not used
    )
    session.add(new_file)
    session.commit()
    session.close()
    return new_file

def get_one_time_file_from_db(unique_id):
    session = get_db_session()
    file = session.query(OneTimeFile).filter_by(unique_id=unique_id).first()
    session.close()
    return file

def mark_one_time_file_used(unique_id, user_id):
    session = get_db_session()
    file = session.query(OneTimeFile).filter_by(unique_id=unique_id).first()
    if file:
        file.is_used = True
        file.used_by_user_id = user_id
        file.used_date = datetime.utcnow()
        session.commit()
    session.close()

def add_unanswered_question_to_db(user_id, user_first_name, user_username, message_type, file_id=None, text=None, caption=None):
    session = get_db_session()
    new_question = UnansweredQuestion(
        user_id=user_id,
        user_first_name=user_first_name,
        user_username=user_username,
        message_type=message_type,
        file_id=file_id,
        text=text,
        caption=caption,
        is_answered=False
    )
    session.add(new_question)
    session.commit()
    question_id = new_question.id
    session.close()
    return question_id

def get_unanswered_question_from_db(question_id):
    session = get_db_session()
    question = session.query(UnansweredQuestion).filter_by(id=question_id).first()
    session.close()
    return question

def mark_question_as_answered(question_id, admin_id, admin_forwarded_message_id=None):
    session = get_db_session()
    question = session.query(UnansweredQuestion).filter_by(id=question_id).first()
    if question:
        question.is_answered = True
        question.admin_id_who_answered = admin_id
        question.answered_timestamp = datetime.utcnow()
        if admin_forwarded_message_id:
            question.admin_forwarded_message_id = admin_forwarded_message_id
        session.commit()
    session.close()

def update_admin_forwarded_message_id(question_id, admin_forwarded_message_id):
    session = get_db_session()
    question = session.query(UnansweredQuestion).filter_by(id=question_id).first()
    if question:
        question.admin_forwarded_message_id = admin_forwarded_message_id
        session.commit()
    session.close()


# --- Helper Functions (continued) ---

async def is_user_member_of_all_channels(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    channels = get_required_channels()
    if not channels:
        return True
    for channel in channels:
        try:
            member = await context.bot.get_chat_member(chat_id=channel, user_id=user_id)
            # A user is considered a member if their status is 'member', 'administrator', or 'creator'.
            # Any other status means they are not a full member or have left/been kicked/restricted.
            if member.status not in ['member', 'administrator', 'creator']:
                logger.info(f"User {user_id} is NOT a full member of {channel}. Status: {member.status}")
                return False
        except TelegramError as e:
            logger.error(f"Error checking membership for user {user_id} in {channel}: {e}")
            # If there's an API error (e.g., bot not admin in channel, channel not found),
            # assume they are not a member for safety, or prompt to join.
            # Returning False here will trigger the join message.
            return False
    return True

async def send_join_channels_message(update: Update) -> None:
    channels = get_required_channels()
    buttons = []
    for ch in channels:
        buttons.append([InlineKeyboardButton(f"📢 {ch}", url=f"https://t.me/{ch.lstrip('@')}")])
    buttons.append([InlineKeyboardButton("✅ عضو شدم، بررسی کن", callback_data="check_membership")])
    reply_markup = InlineKeyboardMarkup(buttons)
    await update.effective_message.reply_text(
        "✋ **برای استفاده از ربات، لطفاً در کانال‌های زیر عضو شوید:**",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )

async def delete_message_after_delay(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int, unique_id: str, delay: int):
    await asyncio.sleep(delay)
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        logger.info(f"Deleted message {message_id} from chat {chat_id}.")
        keyboard = [[InlineKeyboardButton("🔄 دریافت مجدد فایل", callback_data=f"resend_file_confirm_{unique_id}")]]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await context.bot.send_message(
            chat_id=chat_id,
            text="⏳ فایل ارسالی حذف شد. برای دریافت مجدد، روی دکمه زیر کلیک کنید:",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
    except Exception as e:
        logger.error(f"Failed to delete message or send resend button: {e}")

def is_admin(user_id: int) -> bool:
    return user_id in get_bot_admins()

# --- Send File Helper (unified for users and admins) ---

async def _send_file_to_chat(chat_id: int, context: ContextTypes.DEFAULT_TYPE, file_info: File, is_admin_request: bool = False) -> int:
    caption_text = ""
    keyboard_buttons = []

    if is_admin_request:
        caption_text = (
            f"📄 **نام فایل:** `{file_info.name}`\n"
            f"**نوع:** {file_info.file_type}\n"
            f"**ID:** `{file_info.unique_id}`\n"
            f"**آپلود کننده:** `{file_info.uploader_id}`\n"
            f"**تاریخ آپلود:** `{file_info.upload_date.strftime('%Y-%m-%d %H:%M:%S')}`\n"
            f"👍 **لایک‌ها:** `{file_info.likes}`"
        )
        keyboard_buttons.append([InlineKeyboardButton("⬅️ بازگشت به مدیریت فایل", callback_data=f"admin_files_page_{context.user_data.get('admin_files_current_page', 1)}")])
    else:
        caption_text = (
            f"⏳ این فایل پس از {DELETION_DELAY_SECONDS} ثانیه به طور خودکار حذف خواهد شد.\n"
            f"✨ برای نگهداری دائمی، آن را در Saved Messages خود **فوروارد** کنید."
        )
        liked = has_user_liked_file(chat_id, file_info.unique_id)
        like_emoji = "❤️" if liked else "👍"
        keyboard_buttons.append([InlineKeyboardButton(f"{like_emoji} لایک ({file_info.likes})", callback_data=f"like_file_{file_info.unique_id}")])

    reply_markup = InlineKeyboardMarkup(keyboard_buttons) if keyboard_buttons else None
    sent_message_id = None

    try:
        if file_info.file_type == 'photo':
            sent_message = await context.bot.send_photo(chat_id=chat_id, photo=file_info.telegram_file_id, caption=caption_text, reply_markup=reply_markup, parse_mode='Markdown')
        elif file_info.file_type == 'video':
            sent_message = await context.bot.send_video(chat_id=chat_id, video=file_info.telegram_file_id, caption=caption_text, reply_markup=reply_markup, parse_mode='Markdown')
        else: # document
            sent_message = await context.bot.send_document(chat_id=chat_id, document=file_info.telegram_file_id, caption=caption_text, reply_markup=reply_markup, parse_mode='Markdown')
        sent_message_id = sent_message.message_id
    except BadRequest as e:
        logger.error(f"Failed to send file {file_info.unique_id} to chat {chat_id}: {e}")
        if "chat not found" in str(e).lower() or "user is deactivated" in str(e).lower() or "bot was blocked by the user" in str(e).lower():
            block_user_in_db(chat_id)
        raise
    except Exception as e:
        logger.error(f"Unexpected error sending file {file_info.unique_id} to chat {chat_id}: {e}")
        raise
    return sent_message_id


# --- Main User-Facing Handlers ---

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    save_user(user)

    if not await is_user_member_of_all_channels(context, user.id):
        await send_join_channels_message(update)
        return

    args = context.args
    if args:
        unique_id_arg = args[0]
        
        # Handle one-time file links
        if unique_id_arg.startswith('ONETIME_'):
            one_time_unique_id = unique_id_arg.replace('ONETIME_', '')
            one_time_file_info = get_one_time_file_from_db(one_time_unique_id)

            if not one_time_file_info:
                await update.effective_message.reply_text("❌ این لینک نامعتبر است یا فایل آن پیدا نشد.")
                return
            
            if one_time_file_info.is_used:
                await update.effective_message.reply_text(
                    f"❌ متاسفانه این لینک قبلاً توسط کاربر دیگری ({one_time_file_info.used_by_user_id}) "
                    f"در تاریخ {one_time_file_info.used_date.strftime('%Y-%m-%d %H:%M:%S')} استفاده شده است."
                )
                return

            # If not used, send the file and mark as used
            try:
                # Send the file without caption
                if one_time_file_info.file_type == 'photo':
                    await context.bot.send_photo(chat_id=user.id, photo=one_time_file_info.telegram_file_id, caption=None)
                elif one_time_file_info.file_type == 'video':
                    await context.bot.send_video(chat_id=user.id, video=one_time_file_info.telegram_file_id, caption=None)
                else: # document
                    await context.bot.send_document(chat_id=user.id, document=one_time_file_info.telegram_file_id, caption=None)
                
                mark_one_time_file_used(one_time_unique_id, user.id)
                # Removed the confirmation message: await update.effective_message.reply_text("✅ فایل یکبار مصرف برای شما ارسال شد!")
            except Exception as e:
                logger.error(f"Error sending one-time file {one_time_unique_id} to user {user.id}: {e}")
                await update.effective_message.reply_text("❌ خطایی در ارسال فایل یکبار مصرف رخ داد.")
            return # IMPORTANT: exit after handling one-time link

        # Handle regular file links
        file_info = get_file_from_db(unique_id_arg)
        if file_info:
            context.user_data['pending_file_id'] = unique_id_arg
            keyboard = [[InlineKeyboardButton("📥 دریافت فایل", callback_data="get_pending_file")]]
            reply_markup = InlineKeyboardMarkup(keyboard)
            await update.effective_message.reply_text(
                "🎉 شما روی یک لینک فایل کلیک کرده‌اید!\n\n"
                "برای دریافت فایل، لطفا دکمه زیر را فشار دهید:",
                reply_markup=reply_markup,
                parse_mode='Markdown'
            )
        else:
            await update.effective_message.reply_text("لینک نامعتبر است یا فایل دیگر موجود نیست.")
    else:
        welcome_text = (
            f"سلام {user.first_name}! 👋\n\n"
            f"✨ به ربات **{BOT_USERNAME.replace('_', ' ')}** خوش آمدید.\n\n" # Updated bot name as requested
        )
        if is_admin(user.id):
            welcome_text += "شما ادمین هستید. می‌توانید فایل (یا عکس/ویدیو) برای من ارسال کنید تا لینک موقت دریافت کنید.\n"
            welcome_text += "برای ورود به پنل مدیریت از دستور `/admin` استفاده کنید."
        else:
            welcome_text += "برای دریافت فایل، کافیست لینک‌های تولید شده توسط ادمین را برای من ارسال کنید."

        keyboard_buttons = []
        # Add dynamic menu items from DB
        custom_menu_items = get_menu_items()
        for item in custom_menu_items:
            if item.callback_data.startswith('http://') or item.callback_data.startswith('https://'):
                # It's a URL button
                keyboard_buttons.append([InlineKeyboardButton(item.text, url=item.callback_data)])
            else:
                keyboard_buttons.append([InlineKeyboardButton(item.text, callback_data=item.callback_data)])

        reply_markup = InlineKeyboardMarkup(keyboard_buttons)
        await update.effective_message.reply_text(welcome_text, reply_markup=reply_markup, parse_mode='Markdown')

async def media_upload_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    save_user(user)

    # Only admins can upload
    if not is_admin(user.id):
        await update.effective_message.reply_text("⛔️ شما دسترسی برای آپلود فایل ندارید. فقط ادمین‌ها می‌توانند فایل آپلود کنند.", parse_mode='Markdown')
        return

    if not await is_user_member_of_all_channels(context, user.id):
        await send_join_channels_message(update)
        return

    msg = await update.effective_message.reply_text("⏳ در حال پردازش و ساخت لینک...")
    file_id = None
    file_type = None
    file_name = "Uploaded Media"

    if update.effective_message.document:
        file_id = update.effective_message.document.file_id
        file_name = update.effective_message.document.file_name
        file_type = 'document'
    elif update.effective_message.photo:
        file_id = update.effective_message.photo[-1].file_id
        file_type = 'photo'
        file_name = 'Uploaded Photo.jpg'
    elif update.effective_message.video:
        file_id = update.effective_message.video.file_id
        file_name = update.effective_message.video.file_name or "Uploaded Video.mp4"
        file_type = 'video'
    else:
        # This part should ideally not be reached if filters are correctly set for media types.
        await msg.edit_text("❌ این نوع فایل پشتیبانی نمی‌شود. لطفاً عکس، ویدیو یا فایل (Document) ارسال کنید.", parse_mode='Markdown')
        return

    unique_id = str(uuid.uuid4().hex[:10])
    add_file_to_db(unique_id, file_id, file_name, file_type, user.id)
    link = f"https://t.me/{BOT_USERNAME}?start={unique_id}"
    reply_text = (
        f"✅ **فایل شما با موفقیت آپلود شد!**\n\n"
        f"📄 **نام فایل:** `{file_name}`\n\n"
        f"🔗 **لینک دانلود شما:**\n`{link}`\n\n"
        f"☝️ روی لینک بالا کلیک کنید تا کپی شود."
    )
    await msg.edit_text(reply_text, parse_mode='Markdown')

# --- Base64 Decode Feature (Conversation Handler) ---
async def start_base64_decode_flow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id

    if not await is_user_member_of_all_channels(context, user_id):
        await send_join_channels_message(update)
        return ConversationHandler.END

    keyboard = [[InlineKeyboardButton("❌ لغو", callback_data="cancel_base64_decode_conv")]] # Unique callback for this cancel
    reply_markup = InlineKeyboardMarkup(keyboard)
    await query.edit_message_text(
        "لطفاً متن Base64 خود را برای دیکد کردن ارسال کنید.",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )
    return AWAIT_BASE64_TEXT

async def handle_base64_decode_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    encoded_text = update.effective_message.text
    try:
        decoded_bytes = base64.b64decode(encoded_text)
        decoded_text = decoded_bytes.decode('utf-8')
        await update.effective_message.reply_text(decoded_text) # No parse_mode to ensure plain text
    except (base64.binascii.Error, UnicodeDecodeError):
        await update.effective_message.reply_text(
            "❌ متن ارسالی Base64 معتبر نیست یا قابل رمزگشایی به UTF-8 نیست."
        )
    except Exception as e:
        logger.error(f"Error decoding Base64: {e}")
        await update.effective_message.reply_text("❌ خطایی در دیکد کردن متن رخ داد.")
    
    # Reconstruct update object to call start correctly if original update was from a Message
    # For a callback from start_base64_decode_flow, effective_message might be None here.
    # We always call start, and it will handle the welcome message.
    await start(update, context) 
    return ConversationHandler.END

async def cancel_base64_decode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    # This is the fallback for the Base64 conversation
    if update.callback_query:
        await update.callback_query.edit_message_text("عملیات دیکد Base64 لغو شد.")
        # Reconstruct update for start if coming from callback
        await start(Update(update_id=update.update_id, message=update.callback_query.message, effective_user=update.callback_query.from_user), context)
    else:
        await update.effective_message.reply_text("عملیات دیکد Base64 لغو شد.")
        await start(update, context)
    return ConversationHandler.END

# --- Admin Panel Handlers ---

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    logger.info(f"Admin panel requested by user_id: {user_id}. Is admin: {is_admin(user_id)}")

    if not is_admin(user_id):
        await update.effective_message.reply_text("⛔️ شما دسترسی به این بخش را ندارید.")
        return ConversationHandler.END

    keyboard = [
        [InlineKeyboardButton("📢 مدیریت کانال‌ها", callback_data="admin_channels"),
         InlineKeyboardButton("👑 مدیریت ادمین‌ها", callback_data="admin_admins")],
        [InlineKeyboardButton("📂 مدیریت فایل‌ها", callback_data="admin_files_page_1"),
         InlineKeyboardButton("🎁 فایل یکبار مصرف", callback_data="admin_one_time_file_menu")],
        [InlineKeyboardButton("📝 مدیریت منوی شروع", callback_data="admin_menu_items"),
         InlineKeyboardButton("📩 سوالات بی‌پاسخ", callback_data="admin_unanswered_questions_page_1")], # NEW button
        [InlineKeyboardButton("📊 آمار ربات", callback_data="admin_stats")],
        [InlineKeyboardButton("❌ خروج از پنل", callback_data="admin_exit")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    # Determine whether to edit an existing message or send a new one
    if update.callback_query and update.callback_query.message:
        await update.callback_query.message.edit_text(
            "⚙️ **به پنل مدیریت خوش آمدید.**\n\nلطفا بخش مورد نظر خود را انتخاب کنید:",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
    else: # For initial /admin command (update.effective_message is the command message)
        await update.effective_message.reply_text(
            "⚙️ **به پنل مدیریت خوش آمدید.**\n\nلطفا بخش مورد نظر خود را انتخاب کنید:",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
    return ADMIN_MENU

async def admin_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()

    if not is_admin(query.from_user.id):
        await query.edit_message_text("⛔️ شما دیگر ادمین نیستید.")
        return ConversationHandler.END

    data = query.data

    if data == "admin_main_menu":
        await admin_panel(update, context) # Pass the full update to admin_panel
        return ADMIN_MENU
    if data == "admin_exit":
        await query.edit_message_text("✅ از پنل مدیریت خارج شدید.")
        return ConversationHandler.END
    
    # --- Handle Admin Reply Button within Admin Menu ---
    if data.startswith('reply_to_user_'):
        target_user_id = int(data.split('_')[3])
        question_id = int(data.split('_')[4]) if len(data.split('_')) > 4 else None # Check if question_id is present
        
        context.user_data['reply_target_user_id'] = target_user_id
        context.user_data['current_question_id'] = question_id # Store for marking as answered later
        
        session = get_db_session()
        target_user = session.query(User).filter_by(id=target_user_id).first()
        session.close()
        
        username = target_user.username if target_user and target_user.username else "کاربر ناشناس"
        
        keyboard = [[InlineKeyboardButton("❌ لغو پاسخ", callback_data="cancel_admin_reply")]]
        reply_markup = InlineKeyboardMarkup(keyboard)

        await query.edit_message_text(
            f"📨 **در حال پاسخ به کاربر** `{target_user_id}` (`@{username}`):\n\n"
            "لطفاً پیام خود را ارسال کنید. این پیام مستقیماً به کاربر ارسال خواهد شد.\n\n"
            "برای لغو، `/cancel` یا دکمه زیر را بزنید.",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
        return ADMIN_AWAITING_REPLY # THIS IS THE CRUCIAL RETURN TO SET THE STATE

    # --- Channel Management ---
    if data == 'admin_channels':
        keyboard = [
            [InlineKeyboardButton("➕ افزودن کانال", callback_data="add_channel_start")],
            [InlineKeyboardButton("➖ حذف کانال", callback_data="del_channel_start")],
            [InlineKeyboardButton("📋 لیست کانال‌ها", callback_data="list_channels")],
            [InlineKeyboardButton("⬅️ بازگشت", callback_data="admin_main_menu")]
        ]
        await query.edit_message_text("📢 **مدیریت کانال‌های عضویت اجباری**", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
        return ADMIN_MENU
    if data == 'add_channel_start':
        await query.edit_message_text("لطفا یوزرنیم کانال مورد نظر را با @ ارسال کنید (مثال: `@mychannel`).\n\nبرای لغو `/cancel` را بزنید.")
        return AWAIT_CHANNEL_ADD
    if data == 'del_channel_start':
        await query.edit_message_text("لطفا یوزرنیم کانالی که میخواهید حذف شود را با @ ارسال کنید.\n\nبرای لغو `/cancel` را بزنید.")
        return AWAIT_CHANNEL_DEL
    if data == 'list_channels':
        text = "📋 **لیست کانال‌های فعلی:**\n\n"
        channels = get_required_channels()
        if channels:
            text += "\n".join(channels)
        else:
            text += "هیچ کانالی تنظیم نشده است."
        keyboard = [[InlineKeyboardButton("⬅️ بازگشت", callback_data="admin_channels")]]
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
        return ADMIN_MENU

    # --- Admin Management ---
    if data == 'admin_admins':
        keyboard = [
            [InlineKeyboardButton("➕ افزودن ادمین", callback_data="add_admin_start")],
            [InlineKeyboardButton("➖ حذف ادمین", callback_data="del_admin_start")],
            [InlineKeyboardButton("📋 لیست ادمین‌ها", callback_data="list_admins")],
            [InlineKeyboardButton("⬅️ بازگشت", callback_data="admin_main_menu")]
        ]
        await query.edit_message_text("👑 **مدیریت ادمین‌ها**", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
        return ADMIN_MENU
    if data == 'add_admin_start':
        if query.from_user.id != SUPER_ADMIN_ID:
            await query.answer("❌ فقط ادمین اصلی می‌تواند ادمین جدید اضافه کند.", show_alert=True)
            return ADMIN_MENU
        await query.edit_message_text("لطفا آیدی عددی کاربر جدید را برای افزودن به لیست ادمین‌ها ارسال کنید.\n\nبرای لغو `/cancel` را بزنید.")
        return AWAIT_ADMIN_ADD
    if data == 'del_admin_start':
        if query.from_user.id != SUPER_ADMIN_ID:
            await query.answer("❌ فقط ادمین اصلی می‌تواند ادمین حذف کند.", show_alert=True)
            return ADMIN_MENU
        await query.edit_message_text("لطفا آیدی عددی ادمینی که می‌خواهید حذف کنید را ارسال کنید.\n\nبرای لغو `/cancel` را بزنید.")
        return AWAIT_ADMIN_DEL
    if data == 'list_admins':
        text = "👑 **لیست ادمین‌ها:**\n\n" + "\n".join(map(str, get_bot_admins()))
        keyboard = [[InlineKeyboardButton("⬅️ بازگشت", callback_data="admin_admins")]]
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
        return ADMIN_MENU

    # --- Menu Item Management (New) ---
    if data == 'admin_menu_items':
        keyboard = [
            [InlineKeyboardButton("➕ افزودن دکمه", callback_data="add_menu_item_start")],
            [InlineKeyboardButton("➖ حذف دکمه", callback_data="del_menu_item_start")],
            [InlineKeyboardButton("📋 لیست دکمه‌ها", callback_data="list_menu_items")],
            [InlineKeyboardButton("⬅️ بازگشت", callback_data="admin_main_menu")]
        ]
        await query.edit_message_text("📝 **مدیریت دکمه‌های منوی شروع**", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
        return ADMIN_MENU
    if data == 'add_menu_item_start':
        await query.edit_message_text("لطفاً متن دکمه (مثلاً 'وبسایت ما') را ارسال کنید.\n\nبرای لغو `/cancel` را بزنید.")
        context.user_data['temp_menu_text'] = None # Clear previous temporary text
        return AWAIT_MENU_TEXT
    if data == 'del_menu_item_start':
        menu_items = get_menu_items()
        if not menu_items:
            await query.answer("❌ هیچ دکمه‌ای برای حذف وجود ندارد.", show_alert=True)
            return ADMIN_MENU
        text = "📋 **دکمه‌های فعلی:**\n\n"
        for item in menu_items:
            # Escape potential markdown in text and callback_data for display
            display_text = item.text.replace('*', '\\*').replace('_', '\\_').replace('`', '\\`')
            display_callback = item.callback_data.replace('*', '\\*').replace('_', '\\_').replace('`', '\\`')
            type_info = "URL" if item.callback_data.startswith(('http://', 'https://')) else "Callback"
            text += f"• `{display_text}` ({type_info}: `{display_callback}`)\n"
        text += "\nلطفاً `callback_data` (یا URL کامل) دکمه‌ای که می‌خواهید حذف کنید را ارسال کنید.\n\nبرای لغو `/cancel` را بزنید."
        await query.edit_message_text(text, parse_mode='Markdown')
        return AWAIT_MENU_ITEM_DELETE # New state for deletion

    if data == 'list_menu_items':
        text = "📋 **لیست دکمه‌های منوی شروع:**\n\n"
        menu_items = get_menu_items()
        if menu_items:
            for item in menu_items:
                # Escape potential markdown in text and callback_data for display
                display_text = item.text.replace('*', '\\*').replace('_', '\\_').replace('`', '\\`')
                display_callback = item.callback_data.replace('*', '\\*').replace('_', '\\_').replace('`', '\\`')
                type_info = "URL" if item.callback_data.startswith(('http://', 'https://')) else "Callback"
                text += f"• `{display_text}` ({type_info}: `{display_callback}`)\n"
        else:
            text += "هیچ دکمه‌ای اضافه نشده است."
        keyboard = [[InlineKeyboardButton("⬅️ بازگشت", callback_data="admin_menu_items")]]
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
        return ADMIN_MENU

    # --- One-Time File Management (NEW) ---
    if data == 'admin_one_time_file_menu':
        keyboard = [
            [InlineKeyboardButton("➕ ایجاد لینک فایل یکبار مصرف", callback_data="create_one_time_link")],
            [InlineKeyboardButton("⬅️ بازگشت", callback_data="admin_main_menu")]
        ]
        await query.edit_message_text(
            "🎁 **مدیریت فایل‌های یکبار مصرف**\n\n"
            "با این قابلیت می‌توانید لینک‌هایی ایجاد کنید که تنها یکبار قابل استفاده هستند. "
            "اولین کاربری که روی لینک کلیک کند، فایل را دریافت کرده و لینک غیرفعال می‌شود.",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode='Markdown'
        )
        return ADMIN_MENU
    
    if data == 'create_one_time_link':
        await query.edit_message_text(
            "لطفاً فایلی (عکس، ویدیو، داکیومنت) را برای ایجاد لینک یکبار مصرف ارسال کنید.\n\n"
            "برای لغو `/cancel` را بزنید.",
            parse_mode='Markdown'
        )
        return AWAIT_ONE_TIME_FILE_UPLOAD # Set state for awaiting file

    # --- Unanswered Questions Management (NEW) ---
    if data.startswith('admin_unanswered_questions_page_'):
        page = int(data.split('_')[4])
        await display_unanswered_questions(update, context, page)
        return ADMIN_MENU
    
    # --- Statistics ---
    if data == 'admin_stats':
        session = get_db_session()
        total_users = session.query(User).count()
        active_users = session.query(User).filter_by(is_blocked=False).count()
        total_files = session.query(File).count()
        total_likes = session.query(sa.func.sum(File.likes)).scalar() or 0
        total_one_time_files = session.query(OneTimeFile).count()
        used_one_time_files = session.query(OneTimeFile).filter_by(is_used=True).count()
        unanswered_q_count = session.query(UnansweredQuestion).filter_by(is_answered=False).count()
        session.close()

        text = (
            f"📊 **آمار ربات**\n\n"
            f"👥 **تعداد کل کاربران:** {total_users}\n"
            f"✅ **کاربران فعال:** {active_users}\n"
            f"📂 **تعداد فایل‌های آپلود شده (دائمی):** {total_files}\n"
            f"👍 **تعداد کل لایک‌ها:** {total_likes}\n"
            f"🎁 **تعداد فایل‌های یکبار مصرف:** {total_one_time_files}\n"
            f"✅ **فایل‌های یکبار مصرف استفاده شده:** {used_one_time_files}\n"
            f"📩 **سوالات بی‌پاسخ:** {unanswered_q_count}\n" # New statistic
            f"📢 **تعداد کانال‌های اجباری:** {len(get_required_channels())}\n"
            f"👑 **تعداد ادمین‌ها:** {len(get_bot_admins())}"
        )
        keyboard = [[InlineKeyboardButton("⬅️ بازگشت", callback_data="admin_main_menu")]]
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
        return ADMIN_MENU

    # --- File Management ---
    if data.startswith('admin_files_page_'):
        page = int(data.split('_')[3])
        context.user_data['admin_files_current_page'] = page # Store current page
        await display_admin_files(update, context, page)
        return ADMIN_MENU
    if data.startswith('view_file_'):
        unique_id = data.split('_')[2]
        file_info = get_file_from_db(unique_id)
        if file_info:
            await _send_file_to_chat(query.from_user.id, context, file_info, is_admin_request=True)
            await query.answer("فایل برای شما ارسال شد.", show_alert=False)
        else:
            await query.answer("فایل یافت نشد یا منقضی شده است.", show_alert=True)
        return ADMIN_MENU
    if data.startswith('delete_file_'):
        unique_id = data.split('_')[2]
        await confirm_delete_file(update, context, unique_id)
        return ADMIN_MENU
    if data.startswith('execute_delete_file_'):
        unique_id = data.split('_')[3]
        current_page = context.user_data.get('admin_files_current_page', 1)
        await execute_delete_file(update, context, unique_id, current_page)
        return ADMIN_MENU
    if data == 'cancel_delete_file':
        current_page = context.user_data.get('admin_files_current_page', 1)
        await display_admin_files(update, context, current_page) # Re-display files list
        return ADMIN_MENU

async def handle_add_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    channel = update.effective_message.text
    if channel.startswith('@'):
        if add_required_channel(channel):
            await update.effective_message.reply_text(f"✅ کانال `{channel}` با موفقیت اضافه شد.", parse_mode='Markdown')
        else:
            await update.effective_message.reply_text("⚠️ این کانال قبلا اضافه شده است.")
    else:
        await update.effective_message.reply_text("❌ فرمت نام کاربری اشتباه است. باید با `@` شروع شود.")
    await admin_panel(update, context) # Return to admin menu
    return ADMIN_MENU

async def handle_del_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    channel = update.effective_message.text
    if remove_required_channel(channel):
        await update.effective_message.reply_text(f"✅ کانال `{channel}` با موفقیت حذف شد.", parse_mode='Markdown')
    else:
        await update.effective_message.reply_text("❌ این کانال در لیست وجود ندارد.")
    await admin_panel(update, context) # Return to admin menu
    return ADMIN_MENU

async def handle_add_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        new_admin_id = int(update.effective_message.text)
        if add_bot_admin(new_admin_id):
            await update.effective_message.reply_text(f"✅ کاربر با آیدی `{new_admin_id}` به لیست ادمین‌ها اضافه شد.", parse_mode='Markdown')
        else:
            await update.effective_message.reply_text("⚠️ این کاربر در حال حاضر ادمین است.")
    except ValueError:
        await update.effective_message.reply_text("❌ آیدی کاربر باید یک عدد باشد.")
    await admin_panel(update, context) # Return to admin menu
    return ADMIN_MENU

async def handle_del_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        admin_to_del = int(update.effective_message.text)
        if admin_to_del == SUPER_ADMIN_ID:
            await update.effective_message.reply_text("❌ نمی‌توانید ادمین اصلی (خودتان) را حذف کنید.")
        elif remove_bot_admin(admin_to_del):
            await update.effective_message.reply_text(f"✅ کاربر با آیدی `{admin_to_del}` از لیست ادمین‌ها حذف شد.", parse_mode='Markdown')
        else:
            await update.effective_message.reply_text("❌ این کاربر ادمین نیست.")
    except ValueError:
        await update.effective_message.reply_text("❌ آیدی کاربر باید یک عدد باشد.")
    await admin_panel(update, context) # Return to admin menu
    return ADMIN_MENU

# --- New handlers for Menu Item Management ---
async def handle_add_menu_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.effective_message.text
    context.user_data['temp_menu_text'] = text
    keyboard = [[InlineKeyboardButton("❌ لغو", callback_data="cancel_admin_action")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.effective_message.reply_text(
        "حالا لطفاً `callback_data` (مثلاً 'my_website') را برای این دکمه ارسال کنید.\n"
        "این مقدار باید انگلیسی و بدون فاصله باشد و در کل ربات یکتا باشد.\n\n"
        "اگر دکمه URL است، به جای callback_data، لینک کامل (مثلاً `https://example.com`) را ارسال کنید.",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )
    return AWAIT_MENU_CALLBACK

async def handle_add_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    callback_data = update.effective_message.text
    menu_text = context.user_data.pop('temp_menu_text', None)

    if not menu_text:
        await update.effective_message.reply_text("❌ خطایی رخ داد، متن دکمه یافت نشد. لطفاً از ابتدا شروع کنید.")
        await admin_panel(update, context)
        return ADMIN_MENU

    # Basic validation for callback_data
    if callback_data.startswith('http://') or callback_data.startswith('https://'):
        # It's a URL, store it as is for the URL button
        if add_menu_item(menu_text, callback_data):
            await update.effective_message.reply_text(f"✅ دکمه URL با متن `{menu_text}` و لینک `{callback_data}` اضافه شد.", parse_mode='Markdown')
        else:
            await update.effective_message.reply_text("⚠️ دکمه‌ای با این لینک قبلاً اضافه شده است.")
    elif ' ' in callback_data:
        await update.effective_message.reply_text("❌ `callback_data` نمی‌تواند شامل فاصله باشد. لطفاً دوباره تلاش کنید.")
        return AWAIT_MENU_CALLBACK # Stay in this state
    else:
        if add_menu_item(menu_text, callback_data):
            await update.effective_message.reply_text(f"✅ دکمه با متن `{menu_text}` و `callback_data` `{callback_data}` اضافه شد.", parse_mode='Markdown')
        else:
            await update.effective_message.reply_text("⚠️ دکمه‌ای با این `callback_data` قبلاً اضافه شده است.")
    
    await admin_panel(update, context) # Return to admin menu
    return ADMIN_MENU

async def handle_del_menu_item(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    callback_data_to_delete = update.effective_message.text
    if remove_menu_item(callback_data_to_delete):
        await update.effective_message.reply_text(f"✅ دکمه با `callback_data` (یا URL) `{callback_data_to_delete}` با موفقیت حذف شد.", parse_mode='Markdown')
    else:
        await update.effective_message.reply_text(f"❌ دکمه‌ای با `callback_data` (یا URL) `{callback_data_to_delete}` یافت نشد.")
    await admin_panel(update, context) # Return to admin menu
    return ADMIN_MENU

# --- File Management Helpers (existing) ---
async def display_admin_files(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int) -> None:
    session = get_db_session()
    all_files = session.query(File).order_by(File.upload_date.desc()).all()
    session.close()

    total_files = len(all_files)
    total_pages = (total_files + FILES_PER_PAGE - 1) // FILES_PER_PAGE
    start_index = (page - 1) * FILES_PER_PAGE
    end_index = start_index + FILES_PER_PAGE
    files_on_page = all_files[start_index:end_index]

    text = f"📂 **مدیریت فایل‌ها - صفحه {page} از {total_pages}**\n\n"
    keyboard = []

    if not files_on_page:
        text += "هیچ فایلی برای نمایش وجود ندارد."
    else:
        for file_info in files_on_page:
            file_link = f"https://t.me/{BOT_USERNAME}?start={file_info.unique_id}" # Generating the file link
            text += f"• `{file_info.name}` (ID: `{file_info.unique_id}`, Likes: {file_info.likes})\n"
            text += f"  🔗 [لینک فایل](t.me/{BOT_USERNAME}?start={file_info.unique_id})\n" # Added file link
            # Escape filename in callback_data if needed, or truncate
            file_name_truncated = file_info.name[:20].replace('`', '')
            keyboard.append([
                InlineKeyboardButton(f"👁️ مشاهده {file_name_truncated}", callback_data=f"view_file_{file_info.unique_id}"),
                InlineKeyboardButton(f"🗑️ حذف {file_name_truncated}", callback_data=f"delete_file_{file_info.unique_id}")
            ])

    navigation_buttons = []
    if page > 1:
        navigation_buttons.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"admin_files_page_{page-1}"))
    if page < total_pages:
        navigation_buttons.append(InlineKeyboardButton(" بعدی ➡️", callback_data=f"admin_files_page_{page+1}"))
    if navigation_buttons:
        keyboard.append(navigation_buttons)

    keyboard.append([InlineKeyboardButton("⬅️ بازگشت به پنل مدیریت", callback_data="admin_main_menu")])
    reply_markup = InlineKeyboardMarkup(keyboard)

    if update.callback_query and update.callback_query.message:
        await update.callback_query.message.edit_text(text, reply_markup=reply_markup, parse_mode='Markdown', disable_web_page_preview=True) # disable_web_page_preview to avoid link previews
    else:
        await update.effective_message.reply_text(text, reply_markup=reply_markup, parse_mode='Markdown', disable_web_page_preview=True)

async def confirm_delete_file(update: Update, context: ContextTypes.DEFAULT_TYPE, unique_id: str) -> None:
    query = update.callback_query
    file_info = get_file_from_db(unique_id)
    if not file_info:
        await query.answer("❌ فایل یافت نشد یا قبلاً حذف شده است.", show_alert=True)
        current_page = context.user_data.get('admin_files_current_page', 1)
        await display_admin_files(update, context, current_page)
        return

    keyboard = [
        [InlineKeyboardButton("✅ بله، حذف شود", callback_data=f"execute_delete_file_{unique_id}")],
        [InlineKeyboardButton("❌ خیر، لغو", callback_data="cancel_delete_file")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await query.edit_message_text(
        f"⚠️ آیا مطمئنید که می‌خواهید فایل `{file_info.name}` (ID: `{file_info.unique_id}`) را حذف کنید؟",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )

async def execute_delete_file(update: Update, context: ContextTypes.DEFAULT_TYPE, unique_id: str, current_page: int) -> None:
    query = update.callback_query
    delete_file_from_db(unique_id)
    await query.answer(f"✅ فایل `{unique_id}` با موفقیت حذف شد.", show_alert=True)
    await display_admin_files(update, context, current_page)

async def admin_cancel_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.effective_message.reply_text("عملیات لغو شد. به پنل مدیریت بازمی‌گردید.")
    context.user_data.pop('temp_menu_text', None) # Clear temp data for menu management
    await admin_panel(update, context) # Return to admin menu
    return ADMIN_MENU # End the current conversation and go to ADMIN_MENU state

async def card_gen_cancel_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data['card_gen_state'] = None
    context.user_data.pop('card_format_details', None)
    if update.callback_query:
        await update.callback_query.edit_message_text("عملیات جنریت کارت لغو شد.")
        await start(Update(update_id=update.update_id, message=update.callback_query.message, effective_user=update.callback_query.from_user), context)
    else:
        await update.effective_message.reply_text("عملیات جنریت کارت لغو شد.")
        await start(update, context)
    return ConversationHandler.END

async def base64_cancel_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query:
        await update.callback_query.edit_message_text("عملیات دیکد Base64 لغو شد.")
        await start(Update(update_id=update.update_id, message=update.callback_query.message, effective_user=update.callback_query.from_user), context)
    else:
        await update.effective_message.reply_text("عملیات دیکد Base64 لغو شد.")
        await start(update, context)
    return ConversationHandler.END

# NEW: Handler for one-time file upload
async def handle_one_time_file_upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    file_id = None
    file_type = None
    file_name = "OneTime_File"

    if update.effective_message.document:
        file_id = update.effective_message.document.file_id
        file_name = update.effective_message.document.file_name
        file_type = 'document'
    elif update.effective_message.photo:
        file_id = update.effective_message.photo[-1].file_id
        file_type = 'photo'
        file_name = 'OneTime_Photo.jpg'
    elif update.effective_message.video:
        file_id = update.effective_message.video.file_id
        file_name = update.effective_message.video.file_name or "OneTime_Video.mp4"
        file_type = 'video'
    else:
        await update.effective_message.reply_text(
            "❌ این نوع فایل پشتیبانی نمی‌شود. لطفاً عکس، ویدیو یا فایل (Document) ارسال کنید.\n"
            "برای لغو `/cancel` را بزنید."
        )
        return AWAIT_ONE_TIME_FILE_UPLOAD # Stay in this state

    unique_id = str(uuid.uuid4().hex[:10])
    add_one_time_file_to_db(unique_id, file_id, file_name, file_type, user.id)
    
    one_time_link = f"https://t.me/{BOT_USERNAME}?start=ONETIME_{unique_id}"
    reply_text = (
        f"✅ **لینک فایل یکبار مصرف شما با موفقیت ایجاد شد!**\n\n"
        f"📄 **نام فایل:** `{file_name}`\n"
        f"🔗 **لینک یکبار مصرف:**\n`{one_time_link}`\n\n"
        f"☝️ این لینک را با کسی که می‌خواهید به اشتراک بگذارید. "
        f"اولین کاربری که روی آن کلیک کند، فایل را دریافت کرده و لینک غیرفعال می‌شود."
    )
    await update.effective_message.reply_text(reply_text, parse_mode='Markdown', disable_web_page_preview=True)
    
    await admin_panel(update, context) # Return to admin menu
    return ConversationHandler.END # End one-time file upload conversation

async def one_time_file_cancel_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.effective_message.reply_text("عملیات ایجاد لینک یکبار مصرف لغو شد.")
    await admin_panel(update, context)
    return ConversationHandler.END


async def general_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id

    # Check for general membership first, skip for specific actions like menu items or getting ID
    # that might be allowed without channel membership (depending on bot's logic)
    if query.data not in ["check_membership", "start_card_generator", "start_base64_decode", "get_user_id",
                          "random_expiry_date", "random_cvv2", "cancel_card_gen", "cancel_base64_decode_conv", "go_to_start",
                          "admin_one_time_file_menu", "create_one_time_link", "admin_main_menu", "contact_q_team",
                          "admin_unanswered_questions_page_1"] \
       and not any(item.callback_data == query.data for item in get_menu_items() if item.callback_data.startswith(('http://', 'https://')) is False) \
       and not await is_user_member_of_all_channels(context, user_id):
        await send_join_channels_message(update)
        return

    if query.data == "check_membership":
        if await is_user_member_of_all_channels(context, user_id):
            await query.edit_message_text(f"✅ عضویت شما تایید شد! حالا می‌توانید از ربات استفاده کنید.")
        else:
            await query.answer("❌ هنوز در تمام کانال‌ها عضو نشده‌اید! لطفاً ابتدا عضو شوید.", show_alert=True)
    elif query.data == "get_pending_file":
        unique_id = context.user_data.get('pending_file_id')
        if not unique_id:
            await query.edit_message_text("❌ خطایی رخ داد: فایل در انتظار یافت نشد.")
            return

        file_info = get_file_from_db(unique_id)
        if file_info:
            try:
                sent_message_id = await _send_file_to_chat(user_id, context, file_info)
                if sent_message_id:
                    link = f"https://t.me/{BOT_USERNAME}?start={file_info.unique_id}"
                    await context.bot.send_message(
                        chat_id=user_id,
                        text=f"✅ فایل شما ارسال شد!\n\n"
                             f"🔗 **لینک دانلود:** `{link}`\n"
                             f"این لینک را می‌توانید با دیگران به اشتراک بگذارید.",
                        parse_mode='Markdown'
                    )
                    asyncio.create_task(delete_message_after_delay(context, user_id, sent_message_id, unique_id, DELETION_DELAY_SECONDS))
                    await query.edit_message_text("✅ فایل شما ارسال شد!")
                    if 'pending_file_id' in context.user_data:
                        del context.user_data['pending_file_id']
            except Exception as e:
                logger.error(f"Error during get_pending_file for user {user_id}: {e}")
                await query.edit_message_text("❌ خطایی در ارسال فایل رخ داد. لطفاً دوباره تلاش کنید.")
        else:
            await query.edit_message_text("❌ فایل مورد نظر یافت نشد یا منقضی شده است.")
            if 'pending_file_id' in context.user_data:
                del context.user_data['pending_file_id']
    elif query.data.startswith("resend_file_confirm_"):
        unique_id = query.data.split('_')[3]
        file_info = get_file_from_db(unique_id)
        if file_info:
            try:
                sent_message_id = await _send_file_to_chat(user_id, context, file_info)
                if sent_message_id:
                    link = f"https://t.me/{BOT_USERNAME}?start={file_info.unique_id}"
                    await context.bot.send_message(
                        chat_id=user_id,
                        text=f"✅ فایل شما مجدداً ارسال شد!\n\n"
                             f"🔗 **لینک دانلود:** `{link}`\n"
                             f"این لینک را می‌توانید با دیگران به اشتراک بگیرید.",
                        parse_mode='Markdown'
                    )
                    asyncio.create_task(delete_message_after_delay(context, user_id, sent_message_id, unique_id, DELETION_DELAY_SECONDS))
                    await query.edit_message_text("✅ فایل شما مجدداً ارسال شد!") # Edit the resend button message
            except Exception as e:
                logger.error(f"Error during resend_file_confirm for user {user_id}: {e}")
                await query.edit_message_text("❌ خطایی در ارسال فایل رخ داد. لطفاً دوباره تلاش کنید.")
        else:
            await query.edit_message_text("❌ فایل مورد نظر یافت نشد یا منقضی شده است.")
    elif query.data.startswith("like_file_"):
        file_unique_id = query.data.split('_')[2]
        liked, likes_count = toggle_like_in_db(user_id, file_unique_id)
        if likes_count is not None:
            like_emoji = "❤️" if liked else "👍"
            new_button_text = f"{like_emoji} لایک ({likes_count})"
            current_keyboard = query.message.reply_markup.inline_keyboard
            for row in current_keyboard:
                for button in row:
                    if button.callback_data == query.data:
                        button.text = new_button_text
                        break
            try:
                await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(current_keyboard))
                await query.answer("لایک شما ثبت شد." if liked else "لایک شما برداشته شد.", show_alert=False)
            except Exception as e:
                logger.warning(f"Failed to edit message reply markup for like button: {e}")
                await query.answer("لایک شما ثبت شد." if liked else "لایک شما برداشته شد.", show_alert=False)
        else:
            await query.answer("خطا: فایل یافت نشد.", show_alert=True)
    # New: handler for getting user ID
    elif query.data == "get_user_id":
        await query.answer(f"آیدی عددی شما: {user_id}", show_alert=True)
        # Edit the message to show the ID, making it easy to copy
        await query.edit_message_text(
            f"آیدی عددی تلگرام شما: `{user_id}`\n"
            f"با کلیک روی این پیام، آیدی کپی می‌شود.",
            parse_mode='Markdown'
        )
    # Handler for the generic "go to start menu" button
    elif query.data == "go_to_start":
        await query.edit_message_text("در حال بازگشت به منوی اصلی...") # Acknowledge
        await start(Update(update_id=update.update_id, message=query.message, effective_user=query.from_user), context)
    
    # This might be for custom menu items, if no other handler catches it, it means it's a dynamic button
    else:
        # Check if it's a custom menu item callback
        menu_items = get_menu_items()
        found_custom_item = False
        for item in menu_items:
            if item.callback_data == query.data:
                # This is a custom item, respond accordingly
                # For now, just acknowledge and say it's a custom button
                await query.answer(f"دکمه '{item.text}' فشرده شد.", show_alert=True)
                # You can add more complex logic here, e.g., send a predefined message or trigger another flow
                # For example, if it was a URL button, the browser would handle it, not this callback handler
                found_custom_item = True
                break
        if not found_custom_item:
            logger.warning(f"Unhandled callback query: {query.data}")
            await query.answer("این عملیات در حال حاضر پشتیبانی نمی‌شود.", show_alert=True)

# --- Card Generator Helpers ---

def is_valid_luhn(card_number_str):
    digits = [int(d) for d in card_number_str if d.isdigit()]
    if not digits:
        return False
    checksum = 0
    num_digits = len(digits)
    for i in range(num_digits - 1, -1, -1):
        digit = digits[i]
        if (num_digits - i) % 2 == 0: # Double every second digit from the right
            digit *= 2
            if digit > 9:
                digit -= 9
        checksum += digit
    return checksum % 10 == 0

def generate_luhn_number(prefix, length):
    if not prefix.isdigit() or len(prefix) >= length:
        raise ValueError("Prefix must be digits and shorter than length")

    # Generate random digits to fill up to length - 1
    generated_digits = list(prefix)
    while len(generated_digits) < length - 1:
        generated_digits.append(str(random.randint(0, 9)))

    # Calculate check digit
    # Create a temporary number to apply Luhn algorithm
    temp_number_without_check = "".join(generated_digits) + "0" # Append a placeholder 0 for the check digit
    digits_for_checksum = [int(d) for d in temp_number_without_check]

    checksum = 0
    # Apply Luhn algorithm to temp_number_without_check
    for i in range(len(digits_for_checksum) - 1, -1, -1):
        digit = digits_for_checksum[i]
        if (len(digits_for_checksum) - i) % 2 == 0: # Double every second digit from the right
            digit *= 2
            if digit > 9:
                digit -= 9
        checksum += digit

    check_digit = (10 - (checksum % 10)) % 10

    # Replace the last digit with the calculated check digit
    return "".join(generated_digits) + str(check_digit)

def parse_card_number_format(input_string):
    # Modified to only handle the card number part
    card_num_part = input_string.strip().replace(' ', '')
    card_prefix = ''
    card_length = 16 # Default length

    # Match format like 625814xxxxxxxxxx or 625814
    match_prefix_length = re.match(r'^(\d+)(x*)$', card_num_part)

    if match_prefix_length:
        card_prefix = match_prefix_length.group(1)
        if match_prefix_length.group(2): # If x's are provided
            card_length = len(card_prefix) + len(match_prefix_length.group(2))
        else: # Only prefix provided, assume 16 total length
            card_length = max(16, len(card_prefix)) # Ensure minimum 16, or actual prefix length if longer
    elif card_num_part.isdigit(): # Only digits provided, assume it's the full prefix
        card_prefix = card_num_part
        card_length = max(16, len(card_prefix)) # Ensure minimum 16, or actual prefix length if longer
    else:
        return None # Invalid card number format

    if not (13 <= card_length <= 19): # Common card lengths
        return None

    # Check if the prefix itself is already too long for the desired length
    if len(card_prefix) >= card_length:
         return None # Prefix must be shorter than the total length to generate random digits

    return {
        'prefix': card_prefix,
        'length': card_length,
        'expiry_month': None,
        'expiry_year': None,
        'cvv2': None
    }

def generate_credit_cards(card_format_details, quantity):
    generated_cards = set() # Use set to ensure uniqueness

    while len(generated_cards) < quantity:
        card_number = generate_luhn_number(card_format_details['prefix'], card_format_details['length'])

        month = card_format_details['expiry_month']
        year = card_format_details['expiry_year']
        cvv = card_format_details['cvv2']

        # Generate random month if not specified
        if month == 'RANDOM' or month is None:
            month = str(random.randint(1, 12)).zfill(2)

        # Generate random year if not specified (1-5 years from now)
        if year == 'RANDOM' or year is None:
            # Generate a year for 1 to 5 years in the future from current year
            future_year = random.randint(datetime.now().year + 1, datetime.now().year + 5)
            year = str(future_year % 100).zfill(2)

        # Generate random CVV if not specified
        if cvv == 'RANDOM' or cvv is None:
            cvv = str(random.randint(0, 999)).zfill(3)

        card_string = f"{card_number}|{month}|{year}|{cvv}"
        generated_cards.add(card_string)

    return list(generated_cards)


# --- Card Generator Conversation Handlers (New Step-by-step Flow) ---

async def start_card_generator_flow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    if not await is_user_member_of_all_channels(context, user_id):
        await send_join_channels_message(update)
        return ConversationHandler.END

    context.user_data['card_gen_state'] = AWAIT_CARD_NUMBER_FORMAT
    context.user_data['card_format_details'] = {} # Initialize details
    keyboard = [[InlineKeyboardButton("❌ لغو", callback_data="cancel_card_gen")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    # Determine if this is from a callback or a command
    if update.callback_query:
        message_editor = update.callback_query.edit_message_text
    else:
        message_editor = update.effective_message.reply_text

    await message_editor(
        "💳 **مولد کارت:**\n\n"
        "**مرحله 1 از 4: فرمت شماره کارت**\n"
        "لطفاً فرمت شماره کارت مورد نظر را ارسال کنید.\n"
        "**مثال‌ها:**\n"
        " `625814xxxxxxxxxx` (16 رقم، BIN ثابت)\n"
        " `625814` (BIN ثابت، 16 رقم کامل)\n\n"
        "علامت `x` به معنای عدد تصادفی است.",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )
    return AWAIT_CARD_NUMBER_FORMAT

async def handle_card_number_format_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_input = update.effective_message.text
    parsed_format = parse_card_number_format(user_input)

    if parsed_format:
        context.user_data['card_format_details'] = parsed_format
        return await ask_for_expiry(update, context) # Move to next step
    else:
        keyboard = [[InlineKeyboardButton("❌ لغو", callback_data="cancel_card_gen")]]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.effective_message.reply_text(
            "❌ فرمت شماره کارت ارسالی نامعتبر است. لطفاً مطابق مثال‌ها دوباره تلاش کنید.\n\n"
            "**مثال‌ها:**\n"
            " `625814xxxxxxxxxx`\n"
            " `625814`",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
        return AWAIT_CARD_NUMBER_FORMAT

async def ask_for_expiry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data['card_gen_state'] = AWAIT_CARD_EXPIRY
    keyboard = [
        [InlineKeyboardButton("🗓️ تاریخ رندوم", callback_data="random_expiry_date")],
        [InlineKeyboardButton("❌ لغو", callback_data="cancel_card_gen")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    # Determine if we should edit an existing message or send a new one
    if update.callback_query and update.callback_query.message:
        await update.callback_query.message.edit_text(
            "**مرحله 2 از 4: تاریخ انقضا**\n"
            "لطفاً تاریخ انقضا را با فرمت `MM|YY` (مثال: `03|26`) ارسال کنید، یا دکمه 'تاریخ رندوم' را بزنید.",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
    else:
        await update.effective_message.reply_text(
            "**مرحله 2 از 4: تاریخ انقضا**\n"
            "لطفاً تاریخ انقضا را با فرمت `MM|YY` (مثال: `03|26`) ارسال کنید، یا دکمه 'تاریخ رندوم' را بزنید.",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
    return AWAIT_CARD_EXPIRY

# New handler for the "random expiry date" button
async def handle_random_expiry_date_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer("تاریخ انقضا رندوم انتخاب شد.") # Acknowledge the button press
    context.user_data['card_format_details']['expiry_month'] = 'RANDOM'
    context.user_data['card_format_details']['expiry_year'] = 'RANDOM'
    # Call the next step function and return its state
    return await ask_for_cvv(update, context)


async def handle_card_expiry_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_input = update.effective_message.text
    match = re.match(r'^(0[1-9]|1[0-2])\|(\d{2})$', user_input)

    if match:
        month_str = match.group(1)
        year_str = match.group(2)
        
        # Year validation: Ensure it's not in the past
        current_date = datetime.now()
        current_year_full = current_date.year
        current_month = current_date.month

        input_year_full = 2000 + int(year_str) # Assume 20YY format.

        if input_year_full < current_year_full or \
           (input_year_full == current_year_full and int(month_str) < current_month):
            
            keyboard = [
                [InlineKeyboardButton("🗓️ تاریخ رندوم", callback_data="random_expiry_date")],
                [InlineKeyboardButton("❌ لغو", callback_data="cancel_card_gen")]
            ]
            reply_markup = InlineKeyboardMarkup(keyboard)
            await update.effective_message.reply_text(
                "❌ تاریخ انقضا گذشته است. لطفاً تاریخ معتبری را وارد کنید.",
                reply_markup=reply_markup,
                parse_mode='Markdown'
            )
            return AWAIT_CARD_EXPIRY
        
        context.user_data['card_format_details']['expiry_month'] = month_str
        context.user_data['card_format_details']['expiry_year'] = year_str
        return await ask_for_cvv(update, context)
    else:
        keyboard = [
            [InlineKeyboardButton("🗓️ تاریخ رندوم", callback_data="random_expiry_date")],
            [InlineKeyboardButton("❌ لغو", callback_data="cancel_card_gen")]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.effective_message.reply_text(
            "❌ فرمت تاریخ نامعتبر است. لطفاً با فرمت `MM|YY` (مثال: `03|26`) ارسال کنید.",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
        return AWAIT_CARD_EXPIRY

async def ask_for_cvv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data['card_gen_state'] = AWAIT_CARD_CVV
    keyboard = [
        [InlineKeyboardButton("🎲 CVV2 رندوم", callback_data="random_cvv2")],
        [InlineKeyboardButton("❌ لغو", callback_data="cancel_card_gen")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    # Determine if we should edit an existing message or send a new one
    if update.callback_query and update.callback_query.message:
        await update.callback_query.message.edit_text(
            "**مرحله 3 از 4: CVV2**\n"
            "لطفاً CVV2 را با فرمت `XXX` (3 رقم) ارسال کنید، یا دکمه 'CVV2 رندوم' را بزنید.",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
    else:
        await update.effective_message.reply_text(
            "**مرحله 3 از 4: CVV2**\n"
            "لطفاً CVV2 را با فرمت `XXX` (3 رقم) ارسال کنید، یا دکمه 'CVV2 رندوم' را بزنید.",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
    return AWAIT_CARD_CVV

# New handler for the "random CVV2" button
async def handle_random_cvv2_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer("CVV2 رندوم انتخاب شد.") # Acknowledge the button press
    context.user_data['card_format_details']['cvv2'] = 'RANDOM'
    # Call the next step function and return its state
    return await ask_for_quantity(update, context)

async def handle_card_cvv_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_input = update.effective_message.text
    logger.debug(f"CVV input received: {user_input}") # For debugging "000" issue
    if re.match(r'^\d{3}$', user_input):
        context.user_data['card_format_details']['cvv2'] = user_input
        return await ask_for_quantity(update, context)
    else:
        keyboard = [
            [InlineKeyboardButton("🎲 CVV2 رندوم", callback_data="random_cvv2")],
            [InlineKeyboardButton("❌ لغو", callback_data="cancel_card_gen")]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.effective_message.reply_text(
            "❌ فرمت CVV2 نامعتبر است. لطفاً 3 رقم ارسال کنید.",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
        return AWAIT_CARD_CVV

async def ask_for_quantity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data['card_gen_state'] = AWAIT_CARD_QUANTITY
    keyboard = [[InlineKeyboardButton("❌ لغو", callback_data="cancel_card_gen")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    # Determine if we should edit an existing message or send a new one
    if update.callback_query and update.callback_query.message:
         await update.callback_query.message.edit_text(
            "**مرحله 4 از 4: تعداد کارت**\nچند عدد کارت می‌خواهید؟ (1 تا 100)",
            reply_markup=reply_markup
        )
    else:
        await update.effective_message.reply_text(
            "**مرحله 4 از 4: تعداد کارت**\nچند عدد کارت می‌خواهید؟ (1 تا 100)",
            reply_markup=reply_markup
        )
    return AWAIT_CARD_QUANTITY

async def handle_card_quantity_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_input = update.effective_message.text
    try:
        quantity = int(user_input)
        if not (1 <= quantity <= 100):
            raise ValueError("Quantity must be between 1 and 100.")

        card_format_details = context.user_data.get('card_format_details')
        if not card_format_details:
            await update.effective_message.reply_text("❌ خطایی رخ داد، لطفاً از ابتدا شروع کنید: /start")
            return ConversationHandler.END

        generated_cards = generate_credit_cards(card_format_details, quantity)

        # Format output as monospace, one per line as requested
        output_text = "✅ **کارت‌های شما جنریت شد:**\n\n"
        output_text += "```\n" # Start monospace block
        output_text += "\n".join(generated_cards)
        output_text += "\n```" # End monospace block

        # Also add a button to go back to start menu
        keyboard = [[InlineKeyboardButton("🏠 بازگشت به منوی اصلی", callback_data="go_to_start")]]
        reply_markup = InlineKeyboardMarkup(keyboard)

        await update.effective_message.reply_text(
            output_text,
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
        
        # Clean up card generator state
        context.user_data['card_gen_state'] = None
        context.user_data.pop('card_format_details', None)
        return ConversationHandler.END # End card generation conversation
    except ValueError:
        keyboard = [[InlineKeyboardButton("❌ لغو", callback_data="cancel_card_gen")]]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.effective_message.reply_text("❌ تعداد نامعتبر است. لطفاً عددی بین 1 تا 100 وارد کنید.", reply_markup=reply_markup)
        return AWAIT_CARD_QUANTITY

async def unknown_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Only respond if the message is text and not a command, and not part of an active conversation
    if update.effective_message.text and not update.effective_message.text.startswith('/'):
        await update.effective_message.reply_text(
            "پیام شما نامفهوم بود. لطفاً از دکمه‌ها یا دستورات موجود استفاده کنید. برای شروع، `/start` را بزنید."
        )

# --- Contact Admin Handlers ---
async def start_contact_q_team_flow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    if not await is_user_member_of_all_channels(context, user.id):
        await send_join_channels_message(update)
        return ConversationHandler.END
    
    keyboard = [[InlineKeyboardButton("❌ لغو", callback_data="cancel_contact_q_team")]]
    reply_markup = InlineKeyboardMarkup(keyboard)

    # If it's a callback query, edit the message; otherwise, reply
    if update.callback_query:
        await update.callback_query.edit_message_text(
            "✉️ **ارتباط با Q Team**\n\n"
            "لطفاً پیام خود را برای ادمین‌ها ارسال کنید. "
            "پاسخ ادمین‌ها را در همینجا دریافت خواهید کرد.\n\n"
            "برای لغو، `/cancel` را بزنید.",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
    else:
        await update.effective_message.reply_text(
            "✉️ **ارتباط با Q Team**\n\n"
            "لطفاً پیام خود را برای ادمین‌ها ارسال کنید. "
            "پاسخ ادمین‌ها را در همینجا دریافت خواهید کرد.\n\n"
            "برای لغو، `/cancel` را بزنید.",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
    return USER_AWAITING_CONTACT_MESSAGE

async def handle_user_contact_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    admins = get_bot_admins()
    
    if not admins:
        await update.effective_message.reply_text("❌ متاسفانه هیچ ادمینی برای دریافت پیام شما تنظیم نشده است.")
        await start(update, context)
        return ConversationHandler.END

    message_type = "text"
    file_id = None
    text_content = None
    caption_content = None

    if update.effective_message.text:
        text_content = update.effective_message.text
    elif update.effective_message.photo:
        message_type = "photo"
        file_id = update.effective_message.photo[-1].file_id
        caption_content = update.effective_message.caption
    elif update.effective_message.video:
        message_type = "video"
        file_id = update.effective_message.video.file_id
        caption_content = update.effective_message.caption
    elif update.effective_message.document:
        message_type = "document"
        file_id = update.effective_message.document.file_id
        caption_content = update.effective_message.caption
    else:
        message_type = "unknown_media"
        # For unknown media, we might not have file_id or text, but we'll still record the request.

    question_id = add_unanswered_question_to_db(
        user_id=user.id,
        user_first_name=user.first_name,
        user_username=user.username,
        message_type=message_type,
        file_id=file_id,
        text=text_content,
        caption=caption_content
    )

    user_info = f"From User: {user.first_name} ({user.id})"
    if user.username:
        user_info += f" @{user.username}"

    # Prepare reply keyboard for admin
    reply_markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("پاسخ به کاربر", callback_data=f"reply_to_user_{user.id}_{question_id}")
    ]])

    for admin_id in admins:
        try:
            admin_message_text = f"✉️ **سوال جدید (ID: {question_id}) از کاربر:**\n\n{user_info}\n\n"
            
            if message_type == "text":
                sent_message = await context.bot.send_message(
                    chat_id=admin_id,
                    text=admin_message_text + f"**پیام:**\n{text_content}",
                    reply_markup=reply_markup,
                    parse_mode='Markdown'
                )
            elif message_type == "photo":
                sent_message = await context.bot.send_photo(
                    chat_id=admin_id,
                    photo=file_id,
                    caption=admin_message_text + f"**توضیحات:**\n{caption_content if caption_content else ''}",
                    reply_markup=reply_markup,
                    parse_mode='Markdown'
                )
            elif message_type == "video":
                sent_message = await context.bot.send_video(
                    chat_id=admin_id,
                    video=file_id,
                    caption=admin_message_text + f"**توضیحات:**\n{caption_content if caption_content else ''}",
                    reply_markup=reply_markup,
                    parse_mode='Markdown'
                )
            elif message_type == "document":
                sent_message = await context.bot.send_document(
                    chat_id=admin_id,
                    document=file_id,
                    caption=admin_message_text + f"**توضیحات:**\n{caption_content if caption_content else ''}",
                    reply_markup=reply_markup,
                    parse_mode='Markdown'
                )
            else: # unknown_media
                sent_message = await context.bot.send_message(
                    chat_id=admin_id,
                    text=admin_message_text + "**نوع پیام:** (مدیای ناشناس)",
                    reply_markup=reply_markup,
                    parse_mode='Markdown'
                )
            
            # Store the message ID of the message forwarded to admin, for later editing
            update_admin_forwarded_message_id(question_id, sent_message.message_id)

        except Exception as e:
            logger.error(f"Failed to forward message to admin {admin_id}: {e}")
            pass # Continue trying other admins

    await update.effective_message.reply_text("✅ پیام شما با موفقیت برای ادمین‌ها ارسال شد. منتظر پاسخ باشید.")
    await start(update, context) # Go back to start menu for user
    return ConversationHandler.END

async def handle_admin_reply_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    admin_user = update.effective_user
    target_user_id = context.user_data.get('reply_target_user_id')
    question_id = context.user_data.get('current_question_id') # Get stored question_id

    if not target_user_id:
        await update.effective_message.reply_text("❌ خطایی رخ داد: کاربر هدف برای پاسخ یافت نشد. لطفاً دوباره تلاش کنید.")
        return ConversationHandler.END

    try:
        reply_caption = f"✅ **پاسخ از Q Team:**\n"

        if update.effective_message.text:
            await context.bot.send_message(
                chat_id=target_user_id,
                text=reply_caption + update.effective_message.text,
                parse_mode='Markdown'
            )
        elif update.effective_message.photo:
            await context.bot.send_photo(
                chat_id=target_user_id,
                photo=update.effective_message.photo[-1].file_id,
                caption=reply_caption + (update.effective_message.caption if update.effective_message.caption else ''),
                parse_mode='Markdown'
            )
        elif update.effective_message.video:
            await context.bot.send_video(
                chat_id=target_user_id,
                video=update.effective_message.video.file_id,
                caption=reply_caption + (update.effective_message.caption if update.effective_message.caption else ''),
                parse_mode='Markdown'
            )
        elif update.effective_message.document:
            await context.bot.send_document(
                chat_id=target_user_id,
                document=update.effective_message.document.file_id,
                caption=reply_caption + (update.effective_message.caption if update.effective_message.caption else ''),
                parse_mode='Markdown'
            )
        else:
            await context.bot.send_message(
                chat_id=target_user_id,
                text=reply_caption + "(پیام رسانه‌ای بدون متن)",
                parse_mode='Markdown'
            )
        
        await update.effective_message.reply_text("✅ پاسخ شما با موفقیت به کاربر ارسال شد.")
        
        # Mark question as answered in DB
        if question_id:
            mark_question_as_answered(question_id, admin_user.id)
            # Optionally edit the original forwarded message in admin's chat to show it's answered
            question_data = get_unanswered_question_from_db(question_id)
            if question_data and question_data.admin_forwarded_message_id:
                try:
                    await context.bot.edit_message_reply_markup(
                        chat_id=admin_user.id,
                        message_id=question_data.admin_forwarded_message_id,
                        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ پاسخ داده شد", callback_data="answered_dummy")]])
                    )
                except Exception as e:
                    logger.warning(f"Failed to edit admin's forwarded message for question {question_id}: {e}")

    except Exception as e:
        logger.error(f"Failed to send admin reply to user {target_user_id}: {e}")
        await update.effective_message.reply_text(f"❌ خطایی در ارسال پاسخ شما به کاربر رخ داد: {e}")
    
    # Clear admin's reply target and end conversation for admin
    context.user_data.pop('reply_target_user_id', None)
    context.user_data.pop('current_question_id', None)
    await admin_panel(update, context) # Return admin to admin panel
    return ConversationHandler.END

async def cancel_contact_q_team(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.effective_message.reply_text("عملیات ارتباط با Q Team لغو شد.")
    await start(update, context)
    return ConversationHandler.END

async def cancel_admin_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    context.user_data.pop('reply_target_user_id', None)
    context.user_data.pop('current_question_id', None)
    await query.edit_message_text("❌ پاسخ به کاربر لغو شد.")
    await admin_panel(update, context) # Return admin to admin panel
    return ConversationHandler.END

# --- New: Display Unanswered Questions for Admin ---
async def display_unanswered_questions(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int) -> None:
    session = get_db_session()
    all_unanswered_questions = session.query(UnansweredQuestion).filter_by(is_answered=False).order_by(UnansweredQuestion.timestamp.asc()).all()
    session.close()

    total_questions = len(all_unanswered_questions)
    total_pages = (total_questions + QUESTIONS_PER_PAGE - 1) // QUESTIONS_PER_PAGE
    start_index = (page - 1) * QUESTIONS_PER_PAGE
    end_index = start_index + QUESTIONS_PER_PAGE
    questions_on_page = all_unanswered_questions[start_index:end_index]

    text = f"📩 **سوالات بی‌پاسخ - صفحه {page} از {total_pages}**\n\n"
    keyboard = []

    if not questions_on_page:
        text += "هیچ سوال بی‌پاسخی وجود ندارد."
    else:
        for q in questions_on_page:
            user_display = f"{q.user_first_name} ({q.user_id})"
            if q.user_username:
                user_display += f" @{q.user_username}"
            
            question_snippet = ""
            if q.message_type == "text" and q.text:
                question_snippet = q.text[:50] + "..." if len(q.text) > 50 else q.text
            elif q.message_type != "text" and q.caption:
                question_snippet = q.caption[:50] + "..." if len(q.caption) > 50 else q.caption
            elif q.message_type != "text" and q.file_id:
                question_snippet = f"[{q.message_type} file]"
            else:
                question_snippet = "(پیام خالی یا نوع نامشخص)"

            text += f"• **#{q.id}** از `{user_display}`:\n  `{question_snippet}`\n"
            text += f"  (تاریخ: {q.timestamp.strftime('%H:%M %Y-%m-%d')})\n\n"
            
            keyboard.append([InlineKeyboardButton(f"پاسخ به #{q.id}", callback_data=f"reply_to_user_{q.user_id}_{q.id}")])

    navigation_buttons = []
    if page > 1:
        navigation_buttons.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"admin_unanswered_questions_page_{page-1}"))
    if page < total_pages:
        navigation_buttons.append(InlineKeyboardButton(" بعدی ➡️", callback_data=f"admin_unanswered_questions_page_{page+1}"))
    if navigation_buttons:
        keyboard.append(navigation_buttons)

    keyboard.append([InlineKeyboardButton("⬅️ بازگشت به پنل مدیریت", callback_data="admin_main_menu")])
    reply_markup = InlineKeyboardMarkup(keyboard)

    if update.callback_query and update.callback_query.message:
        await update.callback_query.message.edit_text(text, reply_markup=reply_markup, parse_mode='Markdown', disable_web_page_preview=True)
    else:
        await update.effective_message.reply_text(text, reply_markup=reply_markup, parse_mode='Markdown', disable_web_page_preview=True)


# --- Main Application Setup ---

def main() -> None:
    # 1. اطمینان از تنظیمات اولیه در دیتابیس
    session = get_db_session()
    current_admins = get_setting('admins', [])
    if SUPER_ADMIN_ID not in current_admins:
        current_admins.append(SUPER_ADMIN_ID)
        set_setting('admins', current_admins)
        logger.info(f"SUPER_ADMIN_ID {SUPER_ADMIN_ID} added to admins in DB.")

    if not session.query(Setting).filter_by(key='channels').first():
        set_setting('channels', [])
        logger.info("Default empty channels list set in DB.")

    # Ensure MenuItem table is created and there's a basic menu if none exists
    if not session.query(MenuItem).filter_by(callback_data="contact_q_team").first():
        add_menu_item("🔑 دیکد Base64", "start_base64_decode")
        add_menu_item("💳 جنریت کارت", "start_card_generator")
        add_menu_item("🆔 دریافت آیدی عددی", "get_user_id")
        add_menu_item("💬 ارتباط با Q Team", "contact_q_team") # Added contact button
        logger.info("Default menu items added to DB.")

    session.close()

    # 2. ساخت نمونه Application
    application = Application.builder().token(BOT_TOKEN).build()

    # 3. تعریف Command Handlers
    application.add_handler(CommandHandler("start", start))

    # 4. تعریف Conversation Handlers (order matters for overlapping MessageHandlers)
    admin_conv_handler = ConversationHandler(
        entry_points=[CommandHandler('admin', admin_panel)],
        states={
            ADMIN_MENU: [CallbackQueryHandler(admin_menu_handler)], # admin_menu_handler now handles 'reply_to_user_' callback too
            AWAIT_CHANNEL_ADD: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_add_channel)],
            AWAIT_CHANNEL_DEL: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_del_channel)],
            AWAIT_ADMIN_ADD: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_add_admin)],
            AWAIT_ADMIN_DEL: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_del_admin)],
            AWAIT_MENU_TEXT: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_add_menu_text)],
            AWAIT_MENU_CALLBACK: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_add_menu_callback)],
            AWAIT_MENU_ITEM_DELETE: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_del_menu_item)],
            AWAIT_ONE_TIME_FILE_UPLOAD: [MessageHandler(filters.PHOTO | filters.VIDEO | filters.Document.ALL, handle_one_time_file_upload)],
            ADMIN_AWAITING_REPLY: [MessageHandler(filters.ALL & ~filters.COMMAND, handle_admin_reply_message)], # Admin's reply can be text or media
        },
        fallbacks=[CommandHandler('cancel', admin_cancel_handler),
                   CallbackQueryHandler(admin_panel, pattern="^cancel_admin_action$"),
                   CommandHandler('cancel', one_time_file_cancel_handler), # Specific cancel for one-time file upload
                   CallbackQueryHandler(cancel_admin_reply, pattern="^cancel_admin_reply$")], # Specific cancel for admin reply
        allow_reentry=True
    )
    application.add_handler(admin_conv_handler)

    card_gen_conv_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(start_card_generator_flow, pattern="^start_card_generator$")],
        states={
            AWAIT_CARD_NUMBER_FORMAT: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_card_number_format_input)],
            AWAIT_CARD_EXPIRY: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_card_expiry_input),
                CallbackQueryHandler(handle_random_expiry_date_button, pattern="^random_expiry_date$") # Dedicated handler
            ],
            AWAIT_CARD_CVV: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_card_cvv_input),
                CallbackQueryHandler(handle_random_cvv2_button, pattern="^random_cvv2$") # Dedicated handler
            ],
            AWAIT_CARD_QUANTITY: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_card_quantity_input)],
        },
        fallbacks=[CommandHandler('cancel', card_gen_cancel_handler),
                   CallbackQueryHandler(card_gen_cancel_handler, pattern="^cancel_card_gen$")],
        allow_reentry=True
    )
    application.add_handler(card_gen_conv_handler)

    base64_conv_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(start_base64_decode_flow, pattern="^start_base64_decode$")],
        states={
            AWAIT_BASE64_TEXT: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_base64_decode_input)],
        },
        fallbacks=[CommandHandler('cancel', base64_cancel_handler),
                   CallbackQueryHandler(base64_cancel_handler, pattern="^cancel_base64_decode_conv$")], # Ensure unique callback for this cancel
        allow_reentry=True
    )
    application.add_handler(base64_conv_handler)

    contact_conv_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(start_contact_q_team_flow, pattern="^contact_q_team$")],
        states={
            USER_AWAITING_CONTACT_MESSAGE: [MessageHandler(filters.ALL & ~filters.COMMAND, handle_user_contact_message)],
        },
        fallbacks=[CommandHandler('cancel', cancel_contact_q_team),
                   CallbackQueryHandler(cancel_contact_q_team, pattern="^cancel_contact_q_team$")],
        allow_reentry=True
    )
    application.add_handler(contact_conv_handler)


    # 5. General Callback Handler (for callbacks not handled by specific conversation handlers)
    # This should be added AFTER all ConversationHandlers with CallbackQueryHandler in entry_points or states
    application.add_handler(CallbackQueryHandler(general_callback_handler))

    # 6. General Message Handlers (for media and unhandled text)
    application.add_handler(MessageHandler(filters.Document.ALL | filters.PHOTO | filters.VIDEO, media_upload_handler))
    
    # This will catch any text message that hasn't been caught by a CommandHandler or an active ConversationHandler.
    # It should be the very last MessageHandler.
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, unknown_message_handler))

    print("Bot is running...")
    # 7. شروع polling
    application.run_polling()

if __name__ == "__main__":
    main()

