"""Единый стиль сообщений и кнопок Telegram-бота.

Цель — сделать сообщения похожими на аккуратные «страницы» Telegram:
жирный заголовок, короткое пояснение, таблица значений и крупные
кнопки одну под другой. Никакой бизнес-логики здесь нет.
"""

from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo


def h(value) -> str:
    """Безопасное экранирование пользовательских данных для HTML-режима."""
    return escape(str(value), quote=False)


def row(label: str, value) -> str:
    """Строка вида `Метка: значение` для карточки сообщения."""
    return f"{h(label)}: <b>{h(value)}</b>"


def page(title: str, *blocks: str, note: str | None = None) -> str:
    """Собирает карточку: заголовок, блоки через пустую строку, сноска."""
    parts = [f"<b>{title}</b>"]

    for block in blocks:
        if not block:
            continue
        parts.append("")
        parts.append(block)

    if note:
        parts.append("")
        parts.append(f"<i>{h(note)}</i>")

    return "\n".join(parts)


def button(
    text: str,
    *,
    callback_data: str | None = None,
    url: str | None = None,
    web_app_url: str | None = None,
) -> InlineKeyboardButton:
    """Кнопка одного из трёх типов: callback, внешняя ссылка или Mini App."""
    if web_app_url:
        return InlineKeyboardButton(
            text=text,
            web_app=WebAppInfo(url=web_app_url),
        )
    if url:
        return InlineKeyboardButton(text=text, url=url)
    if callback_data is None:
        raise ValueError("Нужно указать callback_data, url или web_app_url")
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def stacked(*buttons: InlineKeyboardButton) -> InlineKeyboardMarkup:
    """Крупные кнопки одна под другой — как на страницах Telegram."""
    if not buttons:
        raise ValueError("Нужна хотя бы одна кнопка")
    return InlineKeyboardMarkup(inline_keyboard=[[b] for b in buttons])
