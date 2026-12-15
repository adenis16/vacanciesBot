# Пользовательский интерфейс Streamlit
import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st
from openai import OpenAIError

from agent import (
    ApiLimitError,
    add_vacancy_analysis,
    apply_search_turn,
    interpret_search_message,
    profile_for_search,
    search_adaptive,
)
from logic import STRONG_SCORE, find_duplicate, update_vacancies, utc_time
from models import SearchCriteria, VacancyFeedback
from monitor import check_archive, due_vacancies
from storage import (
    DATA_DIR, delete_feedback, load_archive, load_feedback, load_profile,
    save_feedback, save_profile, save_ranking,
)

st.set_page_config(
    page_title="AI-агент поиска вакансий",
    page_icon="💼",
    layout="centered"
)

CONDITION_NAMES = {
    "salary_min": "зарплата",
    "work_format": "формат работы",
    "location": "город",
    "status": "статус объявления",
}
FIELD_NAMES = {
    **CONDITION_NAMES,
    "role": "должность",
    "required_skills": "требуемые навыки",
    "optional_skills": "желательные навыки",
    "salary_min": "нижняя граница зарплаты",
    "salary_max": "верхняя граница зарплаты",
    "currency": "валюта",
    "experience": "опыт",
    "company": "компания",
    "title": "название",
    "description": "описание",
    "employment_type": "занятость",
    "published_at": "дата публикации",
    "url": "ссылка",
}
VACANCY_STATUSES = {"active": "Открыта", "closed": "Закрыта", "unknown": "Статус неизвестен"}
CHANGE_TYPES = {
    "salary": "зарплата",
    "requirements": "требования",
    "conditions": "условия",
    "status": "статус",
    "publication": "публикация",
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


def render_feedback(vacancy, feedback, key, data_dir):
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
        if previous and st.button("Отменить оценку", key=f"delete-feedback-{key}"):
            try:
                delete_feedback(vacancy.vacancy_id, data_dir / "feedback.json")
            except (OSError, ValueError):
                st.error("Не удалось отменить оценку.")
                return
            st.rerun()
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
            save_feedback(entry, data_dir / "feedback.json")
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


def render_results(ranked_vacancies, message_index, feedback, data_dir):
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
            elif vacancy.source_url:
                st.caption("Работодатель не подтверждён")
            if salary:
                st.markdown(f"**{salary}**")
            else:
                st.caption("Зарплата не подтверждена")
            if conditions:
                st.write(" · ".join(conditions))

            if item["unverified"]:
                missing = ", ".join(CONDITION_NAMES[field] for field in item["unverified"])
                st.caption(f"Требуется подтверждение · {missing}")

            if score is not None:
                st.write(f"**Соответствие · {score:g}%** · Покрытие критериев · {item['coverage']:g}%")
            else:
                st.caption(f"Покрытие критериев · {item['coverage']:g}%")
            category = item["category"]
            if item["unverified"] and category == "Подходит":
                category = "Требуется подтверждение условий"
            elif category == "Подходит" and score >= STRONG_SCORE:
                category += " · высокий приоритет"
            st.caption(category)
            unchecked = [FIELD_NAMES[field] for field, value in item["details"].items() if value is None]
            if unchecked:
                st.caption("Не оценены · " + ", ".join(unchecked))
            if vacancy.source_url:
                date = vacancy.published_at.isoformat() if vacancy.published_at else "не подтверждена"
                st.caption(f"{vacancy.source} · Публикация · {date}")
                if vacancy.source_url != vacancy.url:
                    st.link_button("Данные первоисточника", vacancy.source_url)

            if vacancy.url.lower().startswith(("https://", "http://")):
                st.link_button("Открыть вакансию", vacancy.url)

            render_analysis(item.get("analysis"))
            render_feedback(vacancy, feedback, f"{message_index}-{index}", data_dir)


def run_search(profile, criteria, limit, feedback, data_dir):
    scoring_profile = profile_for_search(profile, criteria)
    archived, _ = load_archive(data_dir)
    ranked, attempts, invalid, warning = search_adaptive(
        profile, criteria, limit=limit, feedback=feedback, archived=archived
    )
    if ranked:
        found_vacancies = [item["vacancy"] for item in ranked]
        update_result = update_vacancies(
            found_vacancies, data_dir=data_dir, profile=scoring_profile, criteria=criteria
        )
        saved_vacancies = update_result["vacancies"]

        # Отзывы привязаны к идентификатору, который уже есть в архиве.
        for item in ranked:
            vacancy = item["vacancy"]
            saved_vacancy = find_duplicate(vacancy, saved_vacancies)
            if saved_vacancy is not None:
                item["vacancy"] = vacancy.model_copy(
                    update={"vacancy_id": saved_vacancy.vacancy_id}
                )

        add_vacancy_analysis(ranked, scoring_profile)
    save_ranking(ranked, data_dir / "latest_ranking.json")

    confirmed_count = 0
    unverified_count = 0
    for item in ranked:
        if item["unverified"]:
            unverified_count += 1
        elif item["category"] == "Подходит":
            confirmed_count += 1

    if confirmed_count:
        message = f"Вакансий по вашим условиям · {confirmed_count}."
    else:
        message = "Подходящих вакансий с достаточным покрытием пока нет."
    if unverified_count:
        message += f" Вариантов, где нужно уточнить условия · {unverified_count}."
    if invalid:
        message += f" Не удалось проверить ссылки или данные · {invalid}."
    if warning:
        message += f" {warning}"
    return {"role": "assistant", "content": message, "results": ranked, "attempts": attempts}


def update_chat_preferences(turn, state, data_dir):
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
    if first_profile:
        saved_profile, saved_criteria = profile, criteria
    elif turn.remember:
        saved_profile, saved_criteria = apply_search_turn(turn, saved_profile, saved_criteria)
    if saved_profile is not None and (first_profile or turn.remember):
        saved_profile = saved_profile.model_copy(update={"search_criteria": saved_criteria})
        save_profile(saved_profile, data_dir / "profile.json")

    state["profile"] = profile
    state["criteria"] = criteria
    if profile is None:
        state["profile_draft"] = turn.profile_updates
    else:
        state["profile_draft"] = {}
    state["saved_profile"] = saved_profile
    state["saved_criteria"] = saved_criteria


def format_change_value(field, value):
    if field == "status":
        return VACANCY_STATUSES.get(value, "Неизвестно")
    if value is None or value == []:
        return "—"
    if isinstance(value, list):
        value = ", ".join(map(str, value))
    return str(value)[:180]


def render_history(history, vacancies):
    with st.expander("История изменений"):
        if not history:
            st.caption("Изменений пока нет")
        for entry in reversed(history[-10:]):
            vacancy = vacancies.get(entry.get("vacancy_id"))
            st.write(vacancy.title if vacancy else entry.get("vacancy_id", "Вакансия"))
            st.caption(str(entry.get("changed_at", ""))[:16].replace("T", " "))
            types = [CHANGE_TYPES[key] for key in entry.get("types", []) if key in CHANGE_TYPES]
            if types:
                st.caption("Изменились · " + ", ".join(types))
            for field, change in entry["changes"].items():
                if isinstance(change, dict):
                    old = format_change_value(field, change.get("old"))
                    new = format_change_value(field, change.get("new"))
                    st.caption(f"{FIELD_NAMES.get(field, field)} · {old} → {new}")
            if entry.get("before") and entry.get("after"):
                before, after = entry["before"], entry["after"]
                st.caption(f"Рекомендация · {before['category']} → {after['category']}")
                scores = ["—" if item["score"] is None else f"{item['score']:g}%" for item in (before, after)]
                st.caption(f"Соответствие · {scores[0]} → {scores[1]}")
                st.caption(f"Покрытие · {before['coverage']:g}% → {after['coverage']:g}%")


@st.fragment(run_every="1min")
def render_monitor(data_dir):
    st.subheader("Мониторинг вакансий")
    interval = st.selectbox("Интервал проверки", [0, 5, 15, 30, 60], index=2, format_func=monitor_interval_label)
    try:
        vacancies, history = load_archive(data_dir)
    except (OSError, ValueError):
        st.warning("Архив не удалось прочитать. Проверьте сохранённые данные.")
        return
    if not vacancies:
        st.caption("Архив пополнится после поиска.")
        return

    manual = st.button("Проверить сохранённые вакансии")
    state = st.session_state
    last_attempts = state.setdefault("monitor_attempts", {})
    unavailable = state.setdefault("monitor_unavailable", set())
    pending = []
    if manual:
        pending = vacancies
    elif interval:
        pending = due_vacancies(vacancies, last_attempts, interval)[:10]
    if pending:
        profile = state["saved_profile"]
        criteria = state["saved_criteria"]
        scoring_profile = profile_for_search(profile, criteria) if profile else None
        try:
            with st.spinner("Проверяю первоисточники…"):
                state["monitor_result"] = check_archive(pending, data_dir, scoring_profile, criteria)
                vacancies, history = load_archive(data_dir)
                unavailable.difference_update(vacancy.vacancy_id for vacancy in pending)
                unavailable.update(state["monitor_result"]["unavailable"])
        except (OSError, ValueError):
            st.warning("Не удалось сохранить результат проверки.")
        finally:
            now = datetime.now(timezone.utc)
            last_attempts.update({vacancy.vacancy_id: now for vacancy in pending})

    result = state.get("monitor_result")
    if result:
        st.caption(f"Проверено · {result['checked']} · Изменилось · {result['changes']}")
        if result["unavailable"]:
            st.warning(f"Не удалось подтвердить данные · {len(result['unavailable'])}")
    indexed_vacancies = {vacancy.vacancy_id: vacancy for vacancy in vacancies}
    with st.expander(f"Сохранённые вакансии · {len(vacancies)}"):
        feedback_path = data_dir / "feedback.json"
        try:
            feedback = load_feedback(feedback_path)
        except (OSError, ValueError):
            st.warning("Не удалось прочитать оценки.")
            feedback = {}
        for vacancy in sorted(vacancies, key=lambda item: utc_time(item.collected_at), reverse=True):
            st.write(vacancy.title)
            if vacancy.vacancy_id in unavailable:
                st.caption("Последняя проверка не удалась")
            elif vacancy.source_url and "status" not in vacancy.checked_fields:
                st.caption(VACANCY_STATUSES["unknown"])
            else:
                st.caption(VACANCY_STATUSES[vacancy.status])
            if vacancy.url.startswith(("https://", "http://")):
                st.link_button("Открыть объявление", vacancy.url)
            entry = feedback.get(vacancy.vacancy_id)
            if entry and entry.rating == "negative":
                if st.button("Рассмотреть снова", key=f"review-{vacancy.vacancy_id}"):
                    try:
                        delete_feedback(vacancy.vacancy_id, feedback_path)
                    except (OSError, ValueError):
                        st.warning("Не удалось отменить оценку.")
                    else:
                        st.rerun()
    render_history(history, indexed_vacancies)


def monitor_interval_label(minutes):
    return f"{minutes} мин" if minutes else "Только вручную"


st.title("Поиск вакансий")

# В начале сессии загружаем профиль и создаём пустую переписку.
state = st.session_state
local_mode = os.getenv("VACANCIES_LOCAL_MODE") == "1"
if local_mode:
    data_dir = DATA_DIR
else:
    if "temporary_data" not in state:
        state["temporary_data"] = TemporaryDirectory(prefix="vacancies-")
    data_dir = Path(state["temporary_data"].name)

if "messages" not in state:
    try:
        saved_profile = load_profile(data_dir / "profile.json")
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
    feedback = load_feedback(data_dir / "feedback.json")
except (OSError, ValueError):
    st.warning("Не удалось загрузить сохранённые оценки вакансий.")
    feedback = {}

with st.sidebar:
    if local_mode:
        st.caption("Локальный режим для одного пользователя")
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

with st.sidebar:
    render_monitor(data_dir)

if not messages:
    with st.chat_message("assistant"):
        st.write("Я нахожу вакансии, оцениваю их по вашему профилю и объясняю, почему они могут вам подойти.")
        if profile:
            st.write("Напишите «Найди вакансии» или уточните условия поиска.")
        else:
            st.write("Расскажите, какую работу ищете и что для вас важно.")

for index, message in enumerate(messages):
    with st.chat_message(message["role"]):
        st.write(message["content"])
        if message.get("attempts"):
            with st.expander("Как менялся поиск"):
                for attempt in message["attempts"]:
                    st.write(f"{attempt['query']} · найдено {attempt['found']} · новых {attempt['new']}")
        if message.get("results"):
            render_results(message["results"], index, feedback, data_dir)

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
            update_chat_preferences(turn, state, data_dir)
            profile = state["profile"]
            criteria = state["criteria"]

            reply = {"role": "assistant", "content": turn.message}
            if turn.action == "search":
                if profile is None:
                    reply["content"] = "Какую должность или направление вы ищете?"
                else:
                    reply = run_search(profile, criteria, search_limit, feedback, data_dir)
            if turn.remember and state["saved_profile"] is not None:
                reply["content"] += " Сохранил изменения для следующих поисков."
            messages.append(reply)
    except OpenAIError:
        messages.append({"role": "assistant", "content": "Не удалось получить ответ от Yandex AI. Попробуйте ещё раз."})
    except ApiLimitError as error:
        messages.append({"role": "assistant", "content": str(error)})
    except OSError:
        messages.append({"role": "assistant", "content": "Не удалось прочитать или сохранить данные поиска."})
    except ValueError:
        messages.append({"role": "assistant", "content": "Проверьте настройки и сохранённые данные. Если ошибка повторится, попробуйте уточнить запрос."})
    st.rerun()
