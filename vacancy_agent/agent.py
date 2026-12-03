import json
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from openai import OpenAI
from dotenv import load_dotenv
from logic import rank_vacancies
import os
from models import CandidateProfile

# Поиск вакансий через Yandex AI

load_dotenv()

YANDEX_API_KEY = os.getenv("YANDEX_API_KEY")
YANDEX_FOLDER_ID = os.getenv("YANDEX_FOLDER_ID")
YANDEX_MODEL = os.getenv("YANDEX_MODEL")

client = OpenAI(
    api_key=os.getenv("YANDEX_API_KEY"),
    base_url="https://ai.api.cloud.yandex.net/v1",
    project=os.getenv("YANDEX_FOLDER_ID")
)

def search_vacancies(search_query="Python-разработчик", limit=3):
    prompt = f"""
Найди до {limit} актуальных вакансий по следующему запросу:

{search_query}

Для каждой вакансии извлеки:
- source — название сайта
- source_id — ID объявления, если доступен
- url — прямая ссылка
- title — должность
- company — компания
- location — местоположение
- salary_min — минимальная зарплата
- salary_max — максимальная зарплата
- currency — код валюты (например, RUB, USD, EUR) или null
- experience — требуемый опыт
- employment_type — тип занятости
- work_format — формат работы
- required_skills — обязательные навыки
- optional_skills — желательные навыки
- description — краткое описание одним предложением
- published_at — дата публикации в формате YYYY-MM-DD или null, если точная дата неизвестна

Правила:
- Не придумывай отсутствующие сведения.
- Неизвестные значения обозначай null.
- Неизвестные списки обозначай [].
- Включай только вакансии с реальными ссылками.
- Не рассчитывай оценку соответствия кандидату.

Верни JSON-массив без Markdown и пояснений.
"""

    vacancies = request_ai_json(
        prompt,
        temperature=0.2,
        max_output_tokens=20000,
        tools=[
            {
                "type": "web_search",
                "search_context_size": "medium"
            }
        ]
    )

    if not isinstance(vacancies, list):
        raise ValueError("Модель должна вернуть JSON-массив вакансий")

    vacancies = vacancies[:limit]
    collected_at = datetime.now(timezone.utc)

    for vacancy in vacancies:
        if not isinstance(vacancy, dict):
            continue

        source_id = vacancy.get("source_id")
        if source_id is not None and source_id != "":
            identity = ("source", vacancy.get("source"), source_id)
        else:
            identity = ("url", vacancy.get("url"))

        vacancy["vacancy_id"] = str(uuid5(NAMESPACE_URL, json.dumps(identity)))
        vacancy["collected_at"] = collected_at

        published_at = vacancy.get("published_at")
        if isinstance(published_at, str):
            published_at = published_at.strip()
            try:
                vacancy["published_at"] = datetime.fromisoformat(published_at).date()
            except ValueError:
                try:
                    vacancy["published_at"] = datetime.strptime(published_at, "%d.%m.%Y").date()
                except ValueError:
                    vacancy["published_at"] = None
        else:
            vacancy["published_at"] = None

    return vacancies

def parse_ai_json(text):
    text = text.strip()

    # Удаляем Markdown-обёртку
    if text.startswith("```"):
        lines = text.splitlines()

        lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        text = "\n".join(lines)

    return json.loads(text)


def request_ai_json(prompt, **options):
    for attempt in range(2):
        response = client.responses.create(
            model=f"gpt://{YANDEX_FOLDER_ID}/{YANDEX_MODEL}",
            input=prompt,
            **options,
        )
        try:
            return parse_ai_json(response.output_text)
        except json.JSONDecodeError:
            if attempt == 1:
                raise

            prompt += (
                "\nВерни компактный корректный JSON. Сократи текстовые поля "
                "и обязательно закрой все строки, объекты и массивы."
            )


def extract_profile(user_text):
    prompt = f"""
Преобразуй описание кандидата в JSON-профиль для поиска вакансий.

Описание кандидата:
{user_text}

Верни JSON-объект со следующими полями:
- required_skills: список обязательных навыков
- optional_skills: список желательных навыков
- salary_min: минимальная зарплата или null
- salary_max: максимальная зарплата или null
- currency: код валюты зарплаты (например, RUB, USD, EUR) или null
- experience: требуемый или имеющийся опыт в виде строки либо null
- location: желаемое местоположение либо null
- work_format: формат работы либо null
- search_query: краткий поисковый запрос для поиска подходящих вакансий

Правила:
- Не придумывай сведения, которых нет в описании.
- Неизвестные значения указывай как null.
- Если навыки не указаны, возвращай пустые списки.
- Зарплату указывай целыми числами.
- search_query должен описывать профессию или направление поиска.
- Верни только JSON, без Markdown и пояснений.
"""

    response = client.responses.create(
        model=f"gpt://{YANDEX_FOLDER_ID}/{YANDEX_MODEL}",
        input=prompt,
        temperature=0.2,
        max_output_tokens=1500
    )

    profile_data = parse_ai_json(response.output_text)

    return CandidateProfile(**profile_data)

def analyze_vacancy(vacancy, profile, score_result):
    vacancy_data = vacancy.model_dump(mode="json")

    prompt = f"""
Ты AI-ассистент по анализу вакансий.

Твоя задача — кратко проанализировать вакансию
относительно профиля кандидата.

Детерминированная оценка уже рассчитана Python.
Не изменяй её и не рассчитывай баллы самостоятельно.

Профиль кандидата:
{json.dumps(profile, ensure_ascii=False)}

Данные вакансии:
{json.dumps(vacancy_data, ensure_ascii=False)}

Результат оценки:
{json.dumps(score_result, ensure_ascii=False)}

Проанализируй:
1. Краткое описание вакансии.
2. Основные преимущества для кандидата.
3. Возможные недостатки и риски.
4. Общую рекомендацию.

Учитывай дополнительные параметры:
- optional_skills
- employment_type
- description
- company
- published_at

Не придумывай отсутствующие данные.
Если информации недостаточно, укажи это.
Не повторяй числовую оценку в рекомендации.

Верни только JSON следующей структуры:

{{
    "summary": "Краткое описание вакансии",
    "strengths": [
        "Преимущество 1",
        "Преимущество 2"
    ],
    "risks": [
        "Риск 1"
    ],
    "recommendation": "Краткая рекомендация"
}}
"""

    return request_ai_json(prompt, temperature=0.3, max_output_tokens=2000)


def analyze_ranked_vacancies(vacancies, profile, min_coverage=50):
    # Приводим профиль к словарю, если передан объект Pydantic
    if isinstance(profile, CandidateProfile):
        profile_data = profile.model_dump()
    else:
        profile_data = profile

    # Выполняем детерминированное ранжирование
    ranked_vacancies = rank_vacancies(
        vacancies,
        profile_data,
        min_coverage=min_coverage
    )

    # Добавляем AI-анализ к каждой вакансии
    for item in ranked_vacancies:
        score_result = {
            "score": item["score"],
            "details": item["details"],
            "available_points": item["available_points"],
            "coverage": item["coverage"]
        }

        try:
            analysis = analyze_vacancy(item["vacancy"], profile_data, score_result)
        except json.JSONDecodeError:
            analysis = None
        item["analysis"] = analysis

    return ranked_vacancies


