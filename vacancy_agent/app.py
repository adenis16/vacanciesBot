# Пользовательский интерфейс Streamlit
from datetime import datetime, timezone

import streamlit as st
from openai import OpenAIError

from agent import (
    add_vacancy_analysis,
    apply_search_turn,
    interpret_search_message,
    profile_for_search,
    search_adaptive,
)
from logic import find_duplicate, update_vacancies
from models import CandidateProfile, SearchCriteria, VacancyFeedback
from storage import load_feedback, load_profile, save_feedback, save_profile, save_ranking

st.set_page_config(
    page_title="AI-агент поиска вакансий",
    page_icon="💼",
    layout="centered"
)

CONDITION_NAMES = {
    "salary_min": "зарплата",
    "work_format": "формат работы",
    "location": "город",
}
FEEDBACK_REASONS = {
    None: "Без уточнения",
    "format": "Формат работы",
    "salary": "Зарплата",
    "role": "Должность или обязанности",
    "location": "Город",
    "other": "Другое",
}
FEEDBACK_HINTS = {
    "format": "Укажите, какие форматы работы вам подходят.",
    "salary": "Укажите нижнюю границу зарплаты и валюту.",
    "role": "Уточните, какую должность или обязанности вы ищете.",
    "location": "Укажите подходящий город или возможность удалённой работы.",
}
WORK_FORMATS = {"remote": "Удалённо", "hybrid": "Гибрид", "office": "В офисе"}
CURRENCY_SYMBOLS = {"RUB": "₽", "RUR": "₽", "USD": "$", "EUR": "€"}


def render_feedback(vacancy, feedback, key):
    previous = feedback.get(vacancy.vacancy_id)
    ratings = {"positive": "Подходит", "negative": "Не подходит"}
    label = "Оценить вакансию"
    rating_options = list(ratings)
    reason_options = list(FEEDBACK_REASONS)
    rating_index = 0
    reason_index = 0
    if previous:
        label = f"Ваша оценка · {ratings[previous.rating]}"
        rating_index = rating_options.index(previous.rating)
        reason_index = reason_options.index(previous.reason)

    with st.expander(label):
        with st.form(f"feedback-{key}"):
            rating = st.radio(
                "Оценка",
                options=rating_options,
                index=rating_index,
                format_func=ratings.get,
                horizontal=True,
            )
            reason = st.selectbox(
                "Причина отклонения",
                options=reason_options,
                index=reason_index,
                format_func=FEEDBACK_REASONS.get,
            )
            submitted = st.form_submit_button("Сохранить оценку")

        if not submitted:
            return
        if rating == "positive":
            reason = None

        entry = VacancyFeedback(
            vacancy_id=vacancy.vacancy_id,
            rating=rating,
            reason=reason,
            created_at=datetime.now(timezone.utc),
        )
        try:
            save_feedback(entry)
        except (OSError, ValueError):
            st.error("Не удалось сохранить оценку. Попробуйте ещё раз.")
            return

        st.rerun()


def render_analysis(analysis):
    if not isinstance(analysis, dict) or not any(analysis.values()):
        return

    with st.expander("Разбор вакансии"):
        summary = analysis.get("summary")
        if isinstance(summary, str) and summary.strip():
            st.write(summary)

        for field, title in (("strengths", "Что подходит"), ("risks", "Что уточнить")):
            values = analysis.get(field)
            if not isinstance(values, list):
                continue
            bullets = []
            for value in values:
                if isinstance(value, str) and value.strip():
                    bullets.append(f"- {value.strip()}")
            if bullets:
                st.markdown(f"**{title}**\n\n" + "\n".join(bullets))

        recommendation = analysis.get("recommendation")
        if isinstance(recommendation, str) and recommendation.strip():
            st.markdown("**Рекомендация**")
            st.write(recommendation)


def format_salary(vacancy):
    salary_min = ""
    salary_max = ""
    if vacancy.salary_min is not None:
        salary_min = f"{vacancy.salary_min:,}".replace(",", "\u00a0")
    if vacancy.salary_max is not None:
        salary_max = f"{vacancy.salary_max:,}".replace(",", "\u00a0")

    if salary_min and salary_max:
        if salary_min == salary_max:
            salary = salary_min
        else:
            salary = f"{salary_min}–{salary_max}"
    elif salary_min:
        salary = f"от {salary_min}"
    elif salary_max:
        salary = f"до {salary_max}"
    else:
        return ""

    currency = (vacancy.currency or "").strip().upper()
    if currency:
        symbol = CURRENCY_SYMBOLS.get(currency, currency)
        salary += f" {symbol}"
    return salary


def render_results(ranked_vacancies, message_index, feedback):
    for index, item in enumerate(ranked_vacancies):
        vacancy = item["vacancy"]
        score = item["score"]
        salary = format_salary(vacancy)
        work_format = (vacancy.work_format or "").strip()
        work_format = WORK_FORMATS.get(work_format.lower(), work_format)

        conditions = []
        for value in (vacancy.location, work_format, vacancy.experience):
            if value:
                conditions.append(value)

        with st.container(border=True):
            st.subheader(vacancy.title)
            if vacancy.company:
                st.caption(vacancy.company)
            if salary:
                st.markdown(f"**{salary}**")
            else:
                st.caption("Зарплата не указана")
            if conditions:
                st.write(" · ".join(conditions))

            if item["unverified"]:
                missing = ", ".join(CONDITION_NAMES[field] for field in item["unverified"])
                st.caption(f"Требуется подтверждение · {missing}")

            if score is None:
                st.caption("Недостаточно данных для оценки")
            else:
                st.write(f"**Соответствие профилю · {score:g}%**")
                if item["coverage"] < 50:
                    st.caption("Оценка рассчитана по ограниченным данным")

            if vacancy.url.lower().startswith(("https://", "http://")):
                st.link_button("Открыть вакансию", vacancy.url)

            render_analysis(item.get("analysis"))
            render_feedback(vacancy, feedback, f"{message_index}-{index}")


def run_search(profile, criteria, limit, feedback):
    ranked, attempts, invalid, warning = search_adaptive(
        profile, criteria, limit=limit, feedback=feedback
    )
    if ranked:
        found_vacancies = [item["vacancy"] for item in ranked]
        update_result = update_vacancies(found_vacancies)
        saved_vacancies = update_result["vacancies"]

        # Отзывы привязаны к идентификатору, который уже есть в архиве.
        for item in ranked:
            vacancy = item["vacancy"]
            saved_vacancy = find_duplicate(vacancy, saved_vacancies)
            if saved_vacancy is not None:
                item["vacancy"] = vacancy.model_copy(
                    update={"vacancy_id": saved_vacancy.vacancy_id}
                )

        add_vacancy_analysis(ranked, profile_for_search(profile, criteria))
    save_ranking(ranked)

    confirmed_count = 0
    unverified_count = 0
    for item in ranked:
        if item["unverified"]:
            unverified_count += 1
        else:
            confirmed_count += 1

    if confirmed_count:
        message = f"Вакансий по вашим условиям · {confirmed_count}."
    else:
        message = "Вакансий с подтверждёнными условиями пока нет."
    if unverified_count:
        message += f" Вариантов, где нужно уточнить условия · {unverified_count}."
    if invalid:
        message += f" Пропущено объявлений с ошибками в данных · {invalid}."
    if warning:
        message += f" {warning}"
    return {"role": "assistant", "content": message, "results": ranked, "attempts": attempts}


def update_chat_preferences(turn, state):
    # Пока должность неизвестна, собираем информацию о кандидате в черновике.
    profile = state["profile"]
    if profile is None:
        draft = state["profile_draft"].copy()
        draft.update(turn.profile_updates)
        turn = turn.model_copy(update={"profile_updates": draft})

    profile, criteria = apply_search_turn(turn, profile, state["criteria"])

    # Постоянные условия меняем отдельно от условий текущего поиска.
    saved_profile = state["saved_profile"]
    saved_criteria = state["saved_criteria"]
    first_profile = saved_profile is None and profile is not None
    if turn.remember:
        saved_profile, saved_criteria = apply_search_turn(turn, saved_profile, saved_criteria)
    if first_profile and saved_profile is None:
        saved_profile = profile
    if saved_profile is not None and (first_profile or turn.remember):
        saved_profile = saved_profile.model_copy(update={"search_criteria": saved_criteria})
        save_profile(saved_profile)

    state["profile"] = profile
    state["criteria"] = criteria
    if profile is None:
        state["profile_draft"] = turn.profile_updates
    else:
        state["profile_draft"] = {}
    state["saved_profile"] = saved_profile
    state["saved_criteria"] = saved_criteria


st.title("Поиск вакансий")

# В начале сессии загружаем профиль и создаём пустую переписку.
state = st.session_state
if "messages" not in state:
    try:
        saved_profile = load_profile()
    except (OSError, ValueError):
        st.error("Не удалось прочитать сохранённый профиль.")
        st.stop()
    saved_criteria = SearchCriteria()
    if saved_profile is not None:
        saved_criteria = saved_profile.search_criteria

    state["profile"] = saved_profile
    state["saved_profile"] = saved_profile
    state["profile_draft"] = {}
    state["criteria"] = saved_criteria
    state["saved_criteria"] = saved_criteria
    state["messages"] = []

profile = state["profile"]
criteria = state["criteria"]
messages = state["messages"]
try:
    feedback = load_feedback()
except (OSError, ValueError):
    st.warning("Не удалось загрузить сохранённые оценки вакансий.")
    feedback = {}

with st.sidebar:
    search_limit = st.slider("Вакансий в подборке", min_value=1, max_value=10, value=3)
    if profile or criteria.query:
        st.caption(f"Направление · {criteria.query or profile.search_query}")
    salary = None
    if criteria.salary_min is not None:
        salary = f"от {criteria.salary_min:,}".replace(",", " ")
        if criteria.currency:
            salary += f" {criteria.currency}"
    condition_values = {
        "salary_min": salary,
        "work_format": WORK_FORMATS.get(criteria.work_format),
        "location": criteria.location,
    }
    for field, value in condition_values.items():
        if value is not None:
            suffix = " · обязательно" if field in criteria.required else ""
            st.caption(f"{CONDITION_NAMES[field].capitalize()} · {value}{suffix}")

if not messages:
    with st.chat_message("assistant"):
        if profile:
            st.write("Могу начать поиск по сохранённому профилю. Напишите «Найди вакансии» или уточните условия.")
        else:
            st.write("Расскажите, какую работу ищете. Укажите должность, навыки и важные условия.")

for index, message in enumerate(messages):
    with st.chat_message(message["role"]):
        st.write(message["content"])
        if message.get("attempts"):
            with st.expander("Как менялся поиск"):
                for attempt in message["attempts"]:
                    st.write(f"{attempt['query']} · найдено {attempt['found']} · новых {attempt['new']}")
        if message.get("results"):
            confirmed = [item for item in message["results"] if not item["unverified"]]
            unverified = [item for item in message["results"] if item["unverified"]]
            render_results(confirmed, f"{index}-confirmed", feedback)
            if unverified:
                st.subheader("Условия нужно уточнить")
                render_results(unverified, f"{index}-unverified", feedback)

# Предлагаем уточнить условия, если одна причина отклонения повторяется.
reason_counts = {}
for entry in feedback.values():
    if entry.rating == "negative" and entry.reason in FEEDBACK_HINTS:
        reason = entry.reason
        reason_counts[reason] = reason_counts.get(reason, 0) + 1

most_common_reason = None
most_common_count = 1
for reason, count in reason_counts.items():
    if count > most_common_count:
        most_common_reason = reason
        most_common_count = count

if most_common_reason:
    reason_label = FEEDBACK_REASONS[most_common_reason].lower()
    hint = FEEDBACK_HINTS[most_common_reason]
    st.info(f"Частая причина отклонения — {reason_label}. {hint}")

# Обрабатываем новое сообщение и добавляем ответ в переписку.
prompt = st.chat_input("Найдите работу или уточните условия")
if prompt and prompt.strip():
    prompt = prompt.strip()
    history = [{"role": entry["role"], "content": entry["content"]} for entry in messages[-6:]]
    messages.append({"role": "user", "content": prompt})
    try:
        with st.spinner("Готовлю ответ..."):
            draft = state["profile_draft"]
            turn = interpret_search_message(prompt, profile, criteria, history, draft=draft)
            update_chat_preferences(turn, state)
            profile = state["profile"]
            criteria = state["criteria"]

            reply = {"role": "assistant", "content": turn.message}
            if turn.action == "search":
                if profile is None and not criteria.query:
                    reply["content"] = "Какую должность или направление вы ищете?"
                else:
                    search_profile = profile
                    if search_profile is None:
                        search_profile = CandidateProfile(search_query=criteria.query)
                    reply = run_search(search_profile, criteria, search_limit, feedback)
            if turn.remember and state["saved_profile"] is not None:
                reply["content"] += " Сохранил изменения для следующих поисков."
            messages.append(reply)
    except OpenAIError:
        messages.append({"role": "assistant", "content": "Не удалось получить ответ от Yandex AI. Попробуйте ещё раз."})
    except (OSError, ValueError) as error:
        messages.append({"role": "assistant", "content": f"Не удалось обработать запрос. {error}"})
    st.rerun()
