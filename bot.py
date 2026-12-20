"""
Простой Telegram-бот для работы с экзаменационными билетами.

Команды:
- /start, /help — приветствие и список команд;
- /add — пошагово добавить новый билет;
- /list — показать все билеты и выбрать билет для экзамена;
- /exam [номер] — пройти экзамен по билету;
- /edit <номер> — изменить вопросы и ответы своего билета;
- /delete <номер> — удалить свой билет;
- /cancel — отменить текущее действие.

Данные хранятся в SQLite-базе exam_bot.db рядом с этим файлом.
Токен от @BotFather хранится в файле token.txt рядом с bot.py
(или в переменной окружения BOT_TOKEN — она важнее).
"""

import os
import random
import sqlite3
from contextlib import contextmanager

import telebot
from telebot import types

# ---------------------------------------------------------------------------
# Настройки
# ---------------------------------------------------------------------------

# Папка, в которой лежит bot.py (там же лежат exam_bot.db и token.txt).
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.join(BASE_DIR, "token.txt")


def load_token():
    """Токен бота: сначала из переменной окружения BOT_TOKEN, потом из token.txt."""
    token = os.getenv("BOT_TOKEN", "").strip()
    if token:
        return token
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, encoding="utf-8") as file:
            return file.read().strip()
    return ""


TOKEN = load_token()
if not TOKEN:
    raise SystemExit(
        "Ошибка: не задан токен бота.\n"
        "Запишите токен от @BotFather в файл token.txt рядом с bot.py "
        "или установите переменную окружения BOT_TOKEN (см. README.md)."
    )

try:
    bot = telebot.TeleBot(TOKEN)
except ValueError as error:
    raise SystemExit(
        f"Ошибка: некорректный токен бота ({error}). Проверьте token.txt или BOT_TOKEN."
    )

# Файл базы данных лежит в той же папке, что и bot.py.
DB_PATH = os.path.join(BASE_DIR, "exam_bot.db")

MAX_TICKET_NUMBER = 999999   # максимальный номер билета
MAX_QUESTION_LENGTH = 500    # максимум символов в тексте вопроса
MAX_ANSWER_LENGTH = 100      # максимум символов в одном варианте ответа

# Текущие действия пользователей: {user_id: состояние}.
# Это заменяет FSM: в словаре лежит режим ("mode") и данные для него.
user_states = {}

START_TEXT = (
    "👋 Привет! Я бот для подготовки к экзамену.\n\n"
    "Я храню экзаменационные билеты и помогаю тренироваться: показываю вопросы, "
    "проверяю ответы и считаю результат.\n\n"
    "Команды:\n"
    "/add — добавить новый билет\n"
    "/list — показать все билеты\n"
    "/exam — выбрать билет для экзамена кнопками\n"
    "/exam 1 — пройти экзамен по билету №1\n"
    "/edit 1 — редактировать свой билет №1\n"
    "/delete 1 — удалить свой билет №1\n"
    "/cancel — отменить текущее действие\n\n"
    "Например, начните с /add, чтобы создать первый билет."
)


# ---------------------------------------------------------------------------
# База данных
# ---------------------------------------------------------------------------


@contextmanager
def db():
    """Открывает соединение с SQLite, сохраняет изменения и закрывает его."""
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row  # строки читаются по именам столбцов
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def init_db():
    """Создаёт таблицы tickets и questions, если их ещё нет."""
    with db() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                number INTEGER NOT NULL UNIQUE,
                user_id INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                question_text TEXT NOT NULL,
                correct_answer TEXT NOT NULL,
                wrong1 TEXT NOT NULL,
                wrong2 TEXT NOT NULL,
                wrong3 TEXT NOT NULL,
                FOREIGN KEY (ticket_id) REFERENCES tickets(id) ON DELETE CASCADE
            )
            """
        )


def fetchone(sql, params=()):
    """Выполняет SELECT и возвращает одну строку или None."""
    with db() as connection:
        return connection.execute(sql, params).fetchone()


def fetchall(sql, params=()):
    """Выполняет SELECT и возвращает список строк."""
    with db() as connection:
        return connection.execute(sql, params).fetchall()


def get_ticket_by_number(number):
    return fetchone("SELECT * FROM tickets WHERE number = ?", (number,))


def get_ticket_by_id(ticket_id):
    return fetchone("SELECT * FROM tickets WHERE id = ?", (ticket_id,))


def get_question(question_id):
    return fetchone("SELECT * FROM questions WHERE id = ?", (question_id,))


def get_question_full(question_id):
    """Вопрос вместе с id владельца и номером билета (для проверки прав)."""
    return fetchone(
        """
        SELECT q.*, t.user_id AS owner_id, t.number AS ticket_number
        FROM questions q
        JOIN tickets t ON t.id = q.ticket_id
        WHERE q.id = ?
        """,
        (question_id,),
    )


def get_questions(ticket_id):
    return fetchall(
        "SELECT * FROM questions WHERE ticket_id = ? ORDER BY id", (ticket_id,)
    )


def get_all_tickets():
    """Все билеты по возрастанию номера вместе с количеством вопросов."""
    return fetchall(
        """
        SELECT t.id, t.number, t.user_id, COUNT(q.id) AS question_count
        FROM tickets t
        LEFT JOIN questions q ON q.ticket_id = t.id
        GROUP BY t.id
        ORDER BY t.number
        """
    )


def _insert_questions(connection, ticket_id, questions):
    """Вставляет вопросы в таблицу questions (внутри уже открытого соединения)."""
    connection.executemany(
        """
        INSERT INTO questions
            (ticket_id, question_text, correct_answer, wrong1, wrong2, wrong3)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (
                ticket_id,
                q["question_text"],
                q["correct_answer"],
                q["wrong1"],
                q["wrong2"],
                q["wrong3"],
            )
            for q in questions
        ],
    )


def create_ticket(user_id, number, questions):
    """Создаёт билет вместе с вопросами и возвращает id нового билета."""
    with db() as connection:
        cursor = connection.execute(
            "INSERT INTO tickets (number, user_id) VALUES (?, ?)", (number, user_id)
        )
        ticket_id = cursor.lastrowid
        _insert_questions(connection, ticket_id, questions)
        return ticket_id


def add_questions(ticket_id, questions):
    """Добавляет новые вопросы в конец существующего билета."""
    with db() as connection:
        _insert_questions(connection, ticket_id, questions)


def replace_question(question_id, q):
    """Полностью заменяет текст вопроса и все четыре варианта ответа."""
    with db() as connection:
        connection.execute(
            """
            UPDATE questions
            SET question_text = ?, correct_answer = ?,
                wrong1 = ?, wrong2 = ?, wrong3 = ?
            WHERE id = ?
            """,
            (
                q["question_text"],
                q["correct_answer"],
                q["wrong1"],
                q["wrong2"],
                q["wrong3"],
                question_id,
            ),
        )


def delete_question(question_id):
    with db() as connection:
        connection.execute("DELETE FROM questions WHERE id = ?", (question_id,))


def delete_ticket(ticket_id):
    """Удаляет билет и все его вопросы."""
    with db() as connection:
        connection.execute("DELETE FROM questions WHERE ticket_id = ?", (ticket_id,))
        connection.execute("DELETE FROM tickets WHERE id = ?", (ticket_id,))


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------


def btn(text, callback_data):
    """Короткая обёртка для inline-кнопки."""
    return types.InlineKeyboardButton(text=text, callback_data=callback_data)


def parse_ticket_number(text):
    """Строка -> номер билета (1..MAX_TICKET_NUMBER) или None."""
    text = text.strip()
    if not text.isdigit():
        return None
    try:
        number = int(text)
    except ValueError:
        return None
    if 1 <= number <= MAX_TICKET_NUMBER:
        return number
    return None


def get_command_arg(message):
    """Для '/edit 5' возвращает '5', для '/edit' — пустую строку."""
    parts = message.text.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


def same_answer(first, second):
    """Сравнивает ответы без учёта регистра и пробелов по краям."""
    return first.strip().casefold() == second.strip().casefold()


def shorten(text, limit):
    """Делает из текста одну короткую строку для списка."""
    one_line = " ".join(text.split())
    if len(one_line) <= limit:
        return one_line
    return one_line[: limit - 1].rstrip() + "…"


def parse_id(data, prefix):
    """Достаёт число из callback_data вида 'prefix:123'."""
    try:
        return int(data[len(prefix):])
    except (TypeError, ValueError):
        return None


def input_error(text, limit, name):
    """Возвращает текст ошибки для ввода или None, если всё в порядке."""
    if not text:
        return f"{name} не может быть пустым. Попробуйте ещё раз:"
    if len(text) > limit:
        return f"Слишком длинный текст: максимум {limit} символов. Попробуйте ещё раз:"
    return None


def answer_alert(call, text):
    """Показывает пользователю всплывающее сообщение с ошибкой."""
    bot.answer_callback_query(call.id, text, show_alert=True)


def edit_or_send(chat_id, message_id, text, markup=None):
    """Редактирует сообщение, а если Telegram не дал — отправляет новое."""
    try:
        bot.edit_message_text(
            text=text, chat_id=chat_id, message_id=message_id, reply_markup=markup
        )
    except Exception:
        bot.send_message(chat_id, text, reply_markup=markup)


def clear_markup(chat_id, message_id):
    """Убирает кнопки у сообщения (например, у уже отвеченного вопроса)."""
    try:
        bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=message_id, reply_markup=None
        )
    except Exception:
        pass


def owned_ticket(ticket_id, user_id):
    """Возвращает билет, только если он существует и принадлежит пользователю."""
    if ticket_id is None:
        return None
    ticket = get_ticket_by_id(ticket_id)
    if ticket is None or ticket["user_id"] != user_id:
        return None
    return ticket


def owned_question(question_id, user_id):
    """Возвращает вопрос, только если его билет принадлежит пользователю."""
    if question_id is None:
        return None
    question = get_question_full(question_id)
    if question is None or question["owner_id"] != user_id:
        return None
    return question


# ---------------------------------------------------------------------------
# Команды: /start, /cancel, /add, /list, /exam, /edit, /delete
# ---------------------------------------------------------------------------


@bot.message_handler(commands=["start", "help"])
def cmd_start(message):
    user_states.pop(message.from_user.id, None)
    bot.send_message(message.chat.id, START_TEXT)


@bot.message_handler(commands=["cancel"])
def cmd_cancel(message):
    if user_states.pop(message.from_user.id, None) is None:
        bot.send_message(message.chat.id, "Сейчас нечего отменять.")
    else:
        bot.send_message(message.chat.id, "❌ Действие отменено.")


@bot.message_handler(commands=["add"])
def cmd_add(message):
    user_states[message.from_user.id] = {"mode": "add_number"}
    bot.send_message(
        message.chat.id,
        "Добавление нового билета.\n\n"
        f"Введите номер билета — целое число от 1 до {MAX_TICKET_NUMBER}.\n"
        "Для отмены введите /cancel.",
    )


def ticket_list(tickets, user_id, title):
    """Текст и кнопки со всеми билетами (для /list и /exam без номера)."""
    lines = [title, ""]
    markup = types.InlineKeyboardMarkup()
    for ticket in tickets:
        owner_note = " (ваш)" if ticket["user_id"] == user_id else ""
        lines.append(
            f"№{ticket['number']} — вопросов: {ticket['question_count']}{owner_note}"
        )
        markup.add(btn(f"📝 Билет №{ticket['number']}", f"exam_start:{ticket['id']}"))
    lines += ["", "Нажмите на кнопку с билетом, чтобы начать экзамен."]
    return "\n".join(lines), markup


@bot.message_handler(commands=["list"])
def cmd_list(message):
    user_states.pop(message.from_user.id, None)
    tickets = get_all_tickets()
    if not tickets:
        bot.send_message(message.chat.id, "Пока нет ни одного билета. Добавьте первый: /add")
        return
    text, markup = ticket_list(tickets, message.from_user.id, "📚 Все билеты")
    bot.send_message(message.chat.id, text, reply_markup=markup)


@bot.message_handler(commands=["exam"])
def cmd_exam(message):
    user_id = message.from_user.id
    user_states.pop(user_id, None)
    argument = get_command_arg(message)

    # /exam без номера — показываем кнопки со всеми билетами.
    if not argument:
        tickets = get_all_tickets()
        if not tickets:
            bot.send_message(message.chat.id, "Пока нет ни одного билета. Добавьте первый: /add")
            return
        text, markup = ticket_list(tickets, user_id, "🎓 Выберите билет для экзамена")
        bot.send_message(message.chat.id, text, reply_markup=markup)
        return

    number = parse_ticket_number(argument)
    if number is None:
        bot.send_message(
            message.chat.id,
            f"Номер билета — целое число от 1 до {MAX_TICKET_NUMBER}. Например: /exam 1",
        )
        return

    ticket = get_ticket_by_number(number)
    if ticket is None:
        bot.send_message(message.chat.id, f"Билет №{number} не найден. Все билеты: /list")
        return
    start_exam(message.chat.id, user_id, ticket)


def parse_command_number(message, command):
    """Берёт номер из аргумента /edit или /delete; при ошибке пишет подсказку."""
    argument = get_command_arg(message)
    if not argument:
        bot.send_message(
            message.chat.id, f"Укажите номер билета. Например: /{command} 1"
        )
        return None
    number = parse_ticket_number(argument)
    if number is None:
        bot.send_message(
            message.chat.id,
            f"Номер билета — целое число от 1 до {MAX_TICKET_NUMBER}. "
            f"Например: /{command} 1",
        )
        return None
    return number


@bot.message_handler(commands=["edit"])
def cmd_edit(message):
    """Открывает меню редактирования своего билета."""
    user_id = message.from_user.id
    user_states.pop(user_id, None)
    number = parse_command_number(message, "edit")
    if number is None:
        return

    ticket = get_ticket_by_number(number)
    if ticket is None:
        bot.send_message(message.chat.id, f"Билет №{number} не найден.")
        return
    if ticket["user_id"] != user_id:
        bot.send_message(
            message.chat.id, "❌ Это чужой билет. Редактировать можно только свои."
        )
        return

    text, markup = edit_menu(ticket)
    bot.send_message(message.chat.id, text, reply_markup=markup)


@bot.message_handler(commands=["delete"])
def cmd_delete(message):
    user_id = message.from_user.id
    user_states.pop(user_id, None)
    number = parse_command_number(message, "delete")
    if number is None:
        return

    ticket = get_ticket_by_number(number)
    if ticket is None:
        bot.send_message(message.chat.id, f"Билет №{number} не найден.")
        return
    if ticket["user_id"] != user_id:
        bot.send_message(message.chat.id, "❌ Это чужой билет. Удалять можно только свои.")
        return

    questions = get_questions(ticket["id"])
    markup = types.InlineKeyboardMarkup()
    markup.row(
        btn("🗑 Да, удалить", f"delete_yes:{ticket['id']}"),
        btn("⬅️ Отмена", "delete_no"),
    )
    bot.send_message(
        message.chat.id,
        f"Удалить билет №{ticket['number']}?\n\n"
        f"В нём вопросов: {len(questions)}.\n"
        "После удаления восстановить билет будет нельзя.",
        reply_markup=markup,
    )


# ---------------------------------------------------------------------------
# Добавление и редактирование билета (общий пошаговый ввод вопросов)
# ---------------------------------------------------------------------------


def new_question_state(
    ticket_number, ticket_id=None, existing_count=0, append=False,
    replace_qid=None, replace_position=None,
):
    """
    Состояние для пошагового ввода вопросов.
    ticket_id=None                — создаётся новый билет;
    ticket_id задан, append=True  — в существующий билет добавляются вопросы;
    replace_qid задан             — заменяется один существующий вопрос.
    """
    return {
        "mode": "add_question",
        "ticket_number": ticket_number,
        "ticket_id": ticket_id,
        "existing_count": existing_count,  # сколько вопросов уже есть в билете
        "append": append,
        "questions": [],                   # новые вопросы (ещё не в БД)
        "draft": {},                       # текущий недозаполненный вопрос
        "replace_qid": replace_qid,        # id заменяемого вопроса или None
        "replace_position": replace_position,
    }


def start_add_flow(chat_id, user_id, ticket_number, ticket_id=None, existing_count=0):
    """Начинает ввод вопросов: для нового билета или для добавления в существующий."""
    user_states[user_id] = new_question_state(
        ticket_number, ticket_id, existing_count, append=ticket_id is not None
    )
    number = existing_count + 1
    if ticket_id is None:
        text = (
            f"Создаём билет №{ticket_number}.\n"
            f"Введите текст вопроса №{number}.\n"
            "Для отмены введите /cancel."
        )
    else:
        text = (
            f"Добавление вопроса в билет №{ticket_number}.\n"
            f"Введите текст вопроса №{number}.\n"
            "Для отмены введите /cancel."
        )
    bot.send_message(chat_id, text)


def start_replace_flow(chat_id, user_id, question, position, total):
    """Начинает пошаговое изменение существующего вопроса."""
    user_states[user_id] = new_question_state(
        question["ticket_number"],
        ticket_id=question["ticket_id"],
        existing_count=total,
        replace_qid=question["id"],
        replace_position=position,
    )
    bot.send_message(
        chat_id,
        f"✏️ Изменение вопроса №{position} из {total} "
        f"(билет №{question['ticket_number']}).\n\n"
        f"Сейчас:\n{question['question_text']}\n"
        f"✅ {question['correct_answer']}\n"
        f"❌ {question['wrong1']}; {question['wrong2']}; {question['wrong3']}\n\n"
        "Введите новый текст вопроса.\nДля отмены введите /cancel.",
    )


def send_add_more(chat_id, state):
    """Предлагает добавить ещё вопрос или сохранить билет."""
    total = state["existing_count"] + len(state["questions"])
    if state["ticket_id"] is None:
        save_label = "💾 Сохранить билет"
        text = (
            f"✅ Вопрос №{total} добавлен.\n"
            f"Всего вопросов в билете №{state['ticket_number']}: {total}."
        )
    else:
        save_label = "💾 Сохранить изменения"
        text = (
            f"✅ Вопрос №{total} добавлен.\n"
            f"Новых вопросов: {len(state['questions'])}. "
            f"Всего в билете №{state['ticket_number']}: {total}."
        )

    markup = types.InlineKeyboardMarkup()
    markup.row(btn("➕ Добавить ещё вопрос", "add_more"))
    markup.row(btn(save_label, "add_save"))
    markup.row(btn("❌ Отменить", "add_cancel"))
    sent = bot.send_message(chat_id, text, reply_markup=markup)
    # Запоминаем id сообщения с кнопками, чтобы старые кнопки не сработали в новой сессии.
    state["more_message_id"] = sent.message_id


@bot.callback_query_handler(func=lambda call: call.data == "add_more")
def cb_add_more(call):
    user_id = call.from_user.id
    state = user_states.get(user_id)
    if (
        state is None
        or state.get("mode") != "add_more"
        or state.get("more_message_id") != call.message.message_id
    ):
        answer_alert(call, "Кнопка устарела: действие уже неактуально.")
        return

    bot.answer_callback_query(call.id)
    clear_markup(call.message.chat.id, call.message.message_id)
    state["mode"] = "add_question"
    state["draft"] = {}
    number = state["existing_count"] + len(state["questions"]) + 1
    bot.send_message(call.message.chat.id, f"Введите текст вопроса №{number}.")


@bot.callback_query_handler(func=lambda call: call.data == "add_save")
def cb_add_save(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    state = user_states.get(user_id)
    if (
        state is None
        or state.get("mode") != "add_more"
        or state.get("more_message_id") != call.message.message_id
    ):
        answer_alert(call, "Кнопка устарела: сохранение уже неактуально.")
        return

    number = state["ticket_number"]
    questions = state["questions"]
    ticket_id = state["ticket_id"]
    is_edit = ticket_id is not None
    added = len(questions)

    if is_edit:
        # Ещё раз проверяем, что билет всё ещё принадлежит этому пользователю.
        if owned_ticket(ticket_id, user_id) is None:
            user_states.pop(user_id, None)
            answer_alert(call, "Билет не найден или принадлежит другому.")
            return
        add_questions(ticket_id, questions)
        total = len(get_questions(ticket_id))
    else:
        try:
            ticket_id = create_ticket(user_id, number, questions)
        except sqlite3.IntegrityError:
            # Кто-то успел занять такой номер, пока пользователь вводил вопросы.
            user_states.pop(user_id, None)
            answer_alert(call, f"Билет №{number} уже существует. Начните заново: /add")
            clear_markup(chat_id, call.message.message_id)
            return
        total = added

    user_states.pop(user_id, None)
    bot.answer_callback_query(call.id, "Сохранено!")

    markup = types.InlineKeyboardMarkup()
    if is_edit:
        text = (
            f"✅ Билет №{number} обновлён.\n"
            f"Добавлено вопросов: {added}. Всего в билете: {total}."
        )
        markup.row(btn("✏️ Редактировать билет", f"edit_start:{ticket_id}"))
    else:
        text = f"✅ Билет №{number} сохранён.\nВопросов в билете: {total}."
    markup.row(btn("📝 Пройти экзамен", f"exam_start:{ticket_id}"))
    edit_or_send(chat_id, call.message.message_id, text, markup)


@bot.callback_query_handler(func=lambda call: call.data == "add_cancel")
def cb_add_cancel(call):
    user_id = call.from_user.id
    state = user_states.get(user_id)
    if (
        state is None
        or state.get("mode") != "add_more"
        or state.get("more_message_id") != call.message.message_id
    ):
        answer_alert(call, "Кнопка устарела: действие уже неактуально.")
        return

    bot.answer_callback_query(call.id, "Отменено.")
    user_states.pop(user_id, None)
    if state["ticket_id"] is None:
        text = "❌ Добавление билета отменено."
    else:
        text = "❌ Добавление вопросов отменено. Билет не изменился."
    edit_or_send(call.message.chat.id, call.message.message_id, text)


# ---------------------------------------------------------------------------
# Редактирование билета: меню билета и карточка вопроса
# ---------------------------------------------------------------------------


def edit_menu(ticket):
    """Текст и кнопки меню редактирования билета."""
    questions = get_questions(ticket["id"])
    lines = [
        f"✏️ Редактирование билета №{ticket['number']}",
        "",
        f"Вопросов: {len(questions)}",
        "",
    ]
    markup = types.InlineKeyboardMarkup()
    for index, question in enumerate(questions, 1):
        lines.append(f"{index}. {shorten(question['question_text'], 100)}")
        markup.row(
            btn(
                f"✏️ {index}. {shorten(question['question_text'], 35)}",
                f"edit_q:{question['id']}",
            )
        )
    if not questions:
        lines.append("В билете пока нет вопросов.")
    lines += ["", "Нажмите на вопрос, чтобы изменить или удалить его."]
    markup.row(btn("➕ Добавить вопрос", f"edit_add:{ticket['id']}"))
    markup.row(btn("📝 Пройти экзамен", f"exam_start:{ticket['id']}"))
    return "\n".join(lines), markup


def question_card(question, position, total):
    """Текст и кнопки карточки одного вопроса."""
    text = (
        f"✏️ Вопрос {position} из {total} (билет №{question['ticket_number']})\n\n"
        f"{question['question_text']}\n\n"
        f"✅ Правильный ответ: {question['correct_answer']}\n"
        f"❌ Неверный 1: {question['wrong1']}\n"
        f"❌ Неверный 2: {question['wrong2']}\n"
        f"❌ Неверный 3: {question['wrong3']}"
    )
    qid = question["id"]
    markup = types.InlineKeyboardMarkup()
    markup.row(btn("✏️ Изменить вопрос", f"edit_replace:{qid}"))
    markup.row(btn("🗑 Удалить вопрос", f"edit_del_q:{qid}"))
    markup.row(btn("⬅️ Назад к билету", f"edit_start:{question['ticket_id']}"))
    return text, markup


def question_position(question):
    """Возвращает (номер вопроса в билете, всего вопросов)."""
    questions = get_questions(question["ticket_id"])
    ids = [item["id"] for item in questions]
    return ids.index(question["id"]) + 1, len(questions)


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("edit_start:"))
def cb_edit_start(call):
    user_states.pop(call.from_user.id, None)
    ticket = owned_ticket(parse_id(call.data, "edit_start:"), call.from_user.id)
    if ticket is None:
        answer_alert(call, "Билет не найден или принадлежит другому.")
        return
    bot.answer_callback_query(call.id)
    text, markup = edit_menu(ticket)
    edit_or_send(call.message.chat.id, call.message.message_id, text, markup)


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("edit_q:"))
def cb_edit_question(call):
    user_states.pop(call.from_user.id, None)
    question = owned_question(parse_id(call.data, "edit_q:"), call.from_user.id)
    if question is None:
        answer_alert(call, "Вопрос не найден или принадлежит другому.")
        return
    bot.answer_callback_query(call.id)
    position, total = question_position(question)
    text, markup = question_card(question, position, total)
    edit_or_send(call.message.chat.id, call.message.message_id, text, markup)


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("edit_replace:"))
def cb_edit_replace(call):
    question = owned_question(parse_id(call.data, "edit_replace:"), call.from_user.id)
    if question is None:
        answer_alert(call, "Вопрос не найден или принадлежит другому.")
        return
    bot.answer_callback_query(call.id)
    position, total = question_position(question)
    start_replace_flow(call.message.chat.id, call.from_user.id, question, position, total)


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("edit_add:"))
def cb_edit_add(call):
    ticket = owned_ticket(parse_id(call.data, "edit_add:"), call.from_user.id)
    if ticket is None:
        answer_alert(call, "Билет не найден или принадлежит другому.")
        return
    bot.answer_callback_query(call.id)
    existing = len(get_questions(ticket["id"]))
    start_add_flow(
        call.message.chat.id,
        call.from_user.id,
        ticket["number"],
        ticket_id=ticket["id"],
        existing_count=existing,
    )


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("edit_del_q:"))
def cb_edit_delete_question(call):
    user_states.pop(call.from_user.id, None)
    question = owned_question(parse_id(call.data, "edit_del_q:"), call.from_user.id)
    if question is None:
        answer_alert(call, "Вопрос не найден или принадлежит другому.")
        return
    if len(get_questions(question["ticket_id"])) <= 1:
        answer_alert(call, "Нельзя удалить последний вопрос: в билете должен остаться хотя бы один.")
        return

    bot.answer_callback_query(call.id)
    markup = types.InlineKeyboardMarkup()
    markup.row(
        btn("🗑 Да, удалить", f"edit_del_yes:{question['id']}"),
        btn("⬅️ Нет, назад", f"edit_q:{question['id']}"),
    )
    edit_or_send(
        call.message.chat.id,
        call.message.message_id,
        f"🗑 Удалить вопрос из билета №{question['ticket_number']}?\n\n"
        f"{shorten(question['question_text'], 200)}\n\n"
        "После удаления восстановить его будет нельзя.",
        markup,
    )


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("edit_del_yes:"))
def cb_edit_delete_confirm(call):
    question = owned_question(parse_id(call.data, "edit_del_yes:"), call.from_user.id)
    if question is None:
        answer_alert(call, "Вопрос не найден или уже удалён.")
        return
    if len(get_questions(question["ticket_id"])) <= 1:
        answer_alert(call, "Нельзя удалить последний вопрос: в билете должен остаться хотя бы один.")
        return

    delete_question(question["id"])
    bot.answer_callback_query(call.id, "Вопрос удалён.")
    ticket = get_ticket_by_id(question["ticket_id"])
    if ticket is None:
        edit_or_send(call.message.chat.id, call.message.message_id, "Вопрос удалён.")
        return
    text, markup = edit_menu(ticket)
    edit_or_send(call.message.chat.id, call.message.message_id, text, markup)


# ---------------------------------------------------------------------------
# Удаление билета
# ---------------------------------------------------------------------------


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("delete_yes:"))
def cb_delete_yes(call):
    ticket = owned_ticket(parse_id(call.data, "delete_yes:"), call.from_user.id)
    if ticket is None:
        answer_alert(call, "Билет не найден или принадлежит другому.")
        return
    delete_ticket(ticket["id"])
    bot.answer_callback_query(call.id, "Билет удалён.")
    edit_or_send(
        call.message.chat.id, call.message.message_id, f"🗑 Билет №{ticket['number']} удалён."
    )


@bot.callback_query_handler(func=lambda call: call.data == "delete_no")
def cb_delete_no(call):
    bot.answer_callback_query(call.id, "Удаление отменено.")
    edit_or_send(call.message.chat.id, call.message.message_id, "Удаление билета отменено.")


# ---------------------------------------------------------------------------
# Экзамен
# ---------------------------------------------------------------------------


def start_exam(chat_id, user_id, ticket):
    """Начинает экзамен: вопросы идут по порядку, варианты ответов перемешиваются."""
    questions = get_questions(ticket["id"])
    if not questions:
        bot.send_message(chat_id, "В этом билете нет вопросов — пройти экзамен нельзя.")
        return

    user_states[user_id] = {
        "mode": "exam",
        "ticket_id": ticket["id"],
        "ticket_number": ticket["number"],
        "question_ids": [question["id"] for question in questions],
        "index": 0,           # номер текущего вопроса
        "score": 0,           # количество правильных ответов
        "current_qid": None,  # id вопроса, который сейчас на экране
        "options": [],        # перемешанные варианты текущего вопроса
    }
    send_current_question(chat_id, user_id)


def send_current_question(chat_id, user_id):
    """Отправляет текущий вопрос с четырьмя вариантами на inline-кнопках."""
    state = user_states.get(user_id)
    if state is None or state.get("mode") != "exam":
        return
    if state["index"] >= len(state["question_ids"]):
        finish_exam(chat_id, user_id)
        return

    question_id = state["question_ids"][state["index"]]
    question = get_question(question_id)
    if question is None:
        # Владелец удалил вопрос прямо во время экзамена.
        user_states.pop(user_id, None)
        bot.send_message(
            chat_id, "Вопрос удалён из билета, экзамен прерван. Начните заново: /exam"
        )
        return

    options = [
        question["correct_answer"],
        question["wrong1"],
        question["wrong2"],
        question["wrong3"],
    ]
    random.shuffle(options)  # варианты всегда показываются в случайном порядке

    state["current_qid"] = question_id
    state["options"] = options

    markup = types.InlineKeyboardMarkup()
    for index, option in enumerate(options):
        markup.add(btn(f"{index + 1}) {option}", f"ans:{question_id}:{index}"))

    total = len(state["question_ids"])
    text = (
        f"🎓 Экзамен: билет №{state['ticket_number']}\n"
        f"Вопрос {state['index'] + 1} из {total}\n\n"
        f"{question['question_text']}\n\n"
        "Выберите правильный ответ:"
    )
    sent = bot.send_message(chat_id, text, reply_markup=markup)
    # id сообщения нужен, чтобы кнопки старого вопроса (или старого экзамена) не сработали.
    state["message_id"] = sent.message_id


def finish_exam(chat_id, user_id):
    """Показывает результат и сбрасывает состояние экзамена."""
    state = user_states.pop(user_id, None)
    if state is None or state.get("mode") != "exam":
        return

    total = len(state["question_ids"])
    score = state["score"]
    percent = round(score * 100 / total) if total else 0

    text = (
        "🏁 Экзамен завершён!\n\n"
        f"Билет №{state['ticket_number']}\n"
        f"Правильных ответов: {score} из {total}\n"
        f"Результат: {percent}%"
    )
    if total and score == total:
        text += "\n\n🎉 Отлично! Все ответы верные."
    elif percent >= 70:
        text += "\n\n👍 Хороший результат!"
    else:
        text += "\n\n📚 Стоит повторить материал и попробовать ещё раз."

    markup = types.InlineKeyboardMarkup()
    markup.row(btn("🔁 Пройти ещё раз", f"exam_start:{state['ticket_id']}"))
    bot.send_message(chat_id, text, reply_markup=markup)


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("exam_start:"))
def cb_exam_start(call):
    ticket = get_ticket_by_id(parse_id(call.data, "exam_start:"))
    if ticket is None:
        answer_alert(call, "Билет не найден. Возможно, он был удалён.")
        return
    if not get_questions(ticket["id"]):
        answer_alert(call, "В этом билете нет вопросов — экзамен недоступен.")
        return
    bot.answer_callback_query(call.id, "Начинаем экзамен!")
    start_exam(call.message.chat.id, call.from_user.id, ticket)


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("ans:"))
def cb_answer(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    parts = (call.data or "").split(":")
    try:
        question_id = int(parts[1])
        option_index = int(parts[2])
    except (IndexError, ValueError):
        answer_alert(call, "Некорректная кнопка ответа.")
        return

    state = user_states.get(user_id)
    if state is None or state.get("mode") != "exam":
        answer_alert(call, "Экзамен уже завершён или отменён. Начните новый: /exam")
        return

    # Защита от повторного нажатия на кнопку уже пройденного вопроса
    # и от кнопок, оставшихся от предыдущего экзамена.
    if state["current_qid"] != question_id or state.get("message_id") != call.message.message_id:
        answer_alert(call, "Этот вопрос уже неактуален. Отвечайте на текущий.")
        return
    if not 0 <= option_index < len(state["options"]):
        answer_alert(call, "Некорректный вариант ответа.")
        return

    question = get_question(question_id)
    if question is None:
        user_states.pop(user_id, None)
        answer_alert(call, "Вопрос удалён. Экзамен прерван.")
        return

    is_correct = state["options"][option_index] == question["correct_answer"]
    if is_correct:
        state["score"] += 1

    clear_markup(chat_id, call.message.message_id)
    if is_correct:
        bot.answer_callback_query(call.id, "✅ Верно!")
        bot.send_message(chat_id, "✅ Верно!")
    else:
        bot.answer_callback_query(call.id, "❌ Неверно")
        bot.send_message(chat_id, f"❌ Неверно. Правильный ответ: {question['correct_answer']}")

    state["index"] += 1
    state["current_qid"] = None
    state["options"] = []
    send_current_question(chat_id, user_id)


# ---------------------------------------------------------------------------
# Обычные текстовые сообщения (пошаговый ввод)
# ---------------------------------------------------------------------------


@bot.message_handler(content_types=["text"], func=lambda message: True)
def handle_text(message):
    user_id = message.from_user.id
    chat_id = message.chat.id
    text = (message.text or "").strip()

    # Неизвестная команда: текущее действие не сбрасываем, просто подсказываем.
    if text.startswith("/"):
        bot.send_message(chat_id, "Неизвестная команда. Список команд: /start")
        return

    state = user_states.get(user_id)
    if state is None:
        bot.send_message(chat_id, "Не понял сообщение. Воспользуйтесь командами из /start.")
        return

    mode = state["mode"]

    # Ввод номера нового билета.
    if mode == "add_number":
        number = parse_ticket_number(text)
        if number is None:
            bot.send_message(
                chat_id, f"Нужно целое число от 1 до {MAX_TICKET_NUMBER}. Попробуйте ещё раз:"
            )
            return
        if get_ticket_by_number(number) is not None:
            bot.send_message(
                chat_id, f"Билет с номером {number} уже существует. Введите другой номер:"
            )
            return
        start_add_flow(chat_id, user_id, number)
        return

    # Ввод текста вопроса.
    if mode == "add_question":
        error = input_error(text, MAX_QUESTION_LENGTH, "Текст вопроса")
        if error:
            bot.send_message(chat_id, error)
            return
        state["draft"]["question_text"] = text
        state["mode"] = "add_correct"
        bot.send_message(chat_id, "Введите правильный ответ:")
        return

    # Ввод правильного ответа и трёх неправильных вариантов.
    if mode == "add_correct" or mode.startswith("add_wrong"):
        error = input_error(text, MAX_ANSWER_LENGTH, "Ответ")
        if error:
            bot.send_message(chat_id, error)
            return

        if mode == "add_correct":
            state["draft"]["correct_answer"] = text
            state["mode"] = "add_wrong1"
            bot.send_message(chat_id, "Введите неправильный вариант №1 из 3:")
            return

        wrong_number = int(mode[-1])  # 1, 2 или 3
        used = [state["draft"]["correct_answer"]]
        used += [state["draft"][f"wrong{i}"] for i in range(1, wrong_number)]
        if any(same_answer(text, answer) for answer in used):
            bot.send_message(chat_id, "Такой вариант уже есть среди ответов. Введите другой:")
            return

        state["draft"][f"wrong{wrong_number}"] = text
        if wrong_number < 3:
            state["mode"] = f"add_wrong{wrong_number + 1}"
            bot.send_message(chat_id, f"Введите неправильный вариант №{wrong_number + 1} из 3:")
            return

        # Все четыре варианта готовы.
        if state["replace_qid"] is not None:
            # Режим изменения существующего вопроса: заменяем его и показываем карточку.
            question = owned_question(state["replace_qid"], user_id)
            user_states.pop(user_id, None)
            if question is None:
                bot.send_message(chat_id, "Вопрос не найден или принадлежит другому. Изменение отменено.")
                return
            replace_question(question["id"], state["draft"])
            updated = get_question_full(question["id"])
            position, total = question_position(updated)
            text, markup = question_card(updated, position, total)
            bot.send_message(chat_id, f"✅ Вопрос №{position} обновлён.\n\n{text}", reply_markup=markup)
            return

        # Обычное добавление: запоминаем вопрос и предлагаем сохранить билет.
        state["questions"].append(state["draft"])
        state["draft"] = {}
        state["mode"] = "add_more"
        send_add_more(chat_id, state)
        return

    # Ждём нажатия кнопки, а пользователь прислал текст.
    if mode == "add_more":
        bot.send_message(
            chat_id,
            "Выберите действие на кнопках: добавить ещё вопрос или сохранить билет. "
            "Для отмены введите /cancel.",
        )
        return

    # Идёт экзамен, а пользователь прислал текст.
    if mode == "exam":
        bot.send_message(
            chat_id, "Во время экзамена отвечайте кнопками. Для выхода введите /cancel."
        )
        return

    user_states.pop(user_id, None)
    bot.send_message(chat_id, "Что-то пошло не так. Начните заново: /start")


# ---------------------------------------------------------------------------
# Запуск
# ---------------------------------------------------------------------------


def main():
    init_db()
    print("Бот запущен. Нажмите Ctrl+C для остановки.")
    bot.infinity_polling()


if __name__ == "__main__":
    main()
