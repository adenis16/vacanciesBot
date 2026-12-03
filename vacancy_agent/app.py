# Пользовательский интерфейс Streamlit
import json

import streamlit as st
from agent import analyze_ranked_vacancies, extract_profile, search_vacancies
from logic import update_vacancies
from storage import save_profile, save_ranking

st.set_page_config(
    page_title="AI-агент поиска вакансий",
    page_icon="💼",
    layout="centered"
)

st.title("Поиск вакансий")

user_text = st.text_area(
    "Описание кандидата",
    placeholder="Например, ищу работу аналитиком данных. Опыт 3 года, знаю Python и SQL.",
    help="Укажите должность, опыт, навыки и пожелания к работе."
)

if st.button("Сформировать профиль"):
    if not user_text.strip():
        st.warning("Сначала введи описание кандидата.")
    else:
        try:
            profile = extract_profile(user_text)
            save_profile(profile)
            st.session_state["profile"] = profile
            st.session_state.pop("ranked_vacancies", None)
        except Exception as error:
            st.error(f"Не удалось сформировать профиль: {error}")

if "profile" in st.session_state:
    profile = st.session_state["profile"]
    st.caption(f"Поисковый запрос · {profile.search_query}")

    search_limit = st.slider(
        "Количество вакансий для поиска",
        min_value=1,
        max_value=10,
        value=3
    )

    if st.button("Найти вакансии", type="primary"):
        st.session_state.pop("ranked_vacancies", None)

        try:
            with st.spinner("Ищем вакансии..."):
                new_vacancies = search_vacancies(
                    search_query=profile.search_query,
                    limit=search_limit
                )

                update_result = update_vacancies(new_vacancies)
                if update_result["valid"]:
                    ranked_vacancies = analyze_ranked_vacancies(
                        update_result["vacancies"], profile
                    )
                    save_ranking(ranked_vacancies)
                    st.session_state["ranked_vacancies"] = ranked_vacancies

            if not new_vacancies:
                st.warning("По этому запросу вакансии не найдены.")

            if update_result["invalid"]:
                st.warning(f"Пропущено объявлений с ошибками в данных: {update_result['invalid']}.")
                with st.expander("Причины пропуска"):
                    for field, count in update_result["invalid_fields"].items():
                        st.write(f"{field} · {count}")

        except json.JSONDecodeError:
            st.error(
                "Yandex AI дважды вернул неполный или некорректный список вакансий. "
                "Попробуйте уменьшить количество вакансий для поиска."
            )
        except Exception as error:
            st.error(f"Ошибка при поиске: {error}")

if "ranked_vacancies" in st.session_state:
    ranked_vacancies = st.session_state["ranked_vacancies"]
    st.divider()
    st.subheader(f"Результаты поиска · {len(ranked_vacancies)}")

    work_formats = {"remote": "Удалённо", "hybrid": "Гибрид", "office": "В офисе"}
    currency_symbols = {"RUB": "₽", "RUR": "₽", "USD": "$", "EUR": "€"}

    for item in ranked_vacancies:
        vacancy = item["vacancy"]
        score = item["score"]

        salary_min = (
            f"{vacancy.salary_min:,}".replace(",", "\u00a0")
            if vacancy.salary_min is not None else ""
        )
        salary_max = (
            f"{vacancy.salary_max:,}".replace(",", "\u00a0")
            if vacancy.salary_max is not None else ""
        )
        if salary_min and salary_max:
            salary = salary_min if salary_min == salary_max else f"{salary_min}–{salary_max}"
        elif salary_min:
            salary = f"от {salary_min}"
        elif salary_max:
            salary = f"до {salary_max}"
        else:
            salary = ""

        currency = (vacancy.currency or "").strip().upper()
        if salary and currency:
            salary += f" {currency_symbols.get(currency, currency)}"

        work_format = (vacancy.work_format or "").strip()
        work_format = work_formats.get(work_format.lower(), work_format)
        conditions = " · ".join(filter(None, (vacancy.location, work_format, vacancy.experience)))
        analysis = item.get("analysis")

        with st.container(border=True):
            st.subheader(vacancy.title)
            if vacancy.company:
                st.caption(vacancy.company)
            if salary:
                st.markdown(f"**{salary}**")
            else:
                st.caption("Зарплата не указана")
            if conditions:
                st.write(conditions)

            if score is None:
                st.caption("Недостаточно данных для оценки")
            else:
                st.write(f"**Соответствие профилю · {score:g}%**")
                if item["coverage"] < 50:
                    st.caption("Оценка рассчитана по ограниченным данным")

            if vacancy.url.lower().startswith(("https://", "http://")):
                st.link_button("Открыть вакансию", vacancy.url)

            if isinstance(analysis, dict) and any(analysis.values()):
                with st.expander("Разбор вакансии"):
                    if isinstance(analysis.get("summary"), str) and analysis["summary"].strip():
                        st.write(analysis["summary"])

                    for field, title in (("strengths", "Что подходит"), ("risks", "Что уточнить")):
                        values = analysis.get(field)
                        if isinstance(values, list):
                            bullets = [
                                f"- {value.strip()}"
                                for value in values
                                if isinstance(value, str) and value.strip()
                            ]
                            if bullets:
                                st.markdown(f"**{title}**\n\n" + "\n".join(bullets))

                    recommendation = analysis.get("recommendation")
                    if isinstance(recommendation, str) and recommendation.strip():
                        st.markdown("**Рекомендация**")
                        st.write(recommendation)
