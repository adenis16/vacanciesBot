from collections import Counter

from pydantic import ValidationError
from models import Vacancy
from storage import save_vacancies, load_vacancies, save_history
import re


# Обработка, проверка и сравнение вакансий

def is_duplicate(new_vacancy, existing_vacancies):
    for vacancy in existing_vacancies:
        if new_vacancy.source_id and vacancy.source_id:
            if new_vacancy.source_id == vacancy.source_id and new_vacancy.source == vacancy.source:
                return True 
        else:
            if new_vacancy.url == vacancy.url:
                return True
    return False

def merge_vacancies(
    new_vacancies, existing_vacancies, *, history_entries=None, matched_indexes=None
):
    merged_vacancies = existing_vacancies.copy()
    changes_to_save = []

    for new_vacancy in new_vacancies:
        vacancy_index = None

        # Ищем дубликат
        for index, old_vacancy in enumerate(merged_vacancies):
            if is_duplicate(new_vacancy, [old_vacancy]):
                vacancy_index = index
                break

        # Если дубликат не найден — добавляем новую вакансию
        if vacancy_index is None:
            vacancy_index = len(merged_vacancies)
            merged_vacancies.append(new_vacancy)

        # Если найден — обновляем существующую
        else:
            old_vacancy = merged_vacancies[vacancy_index]

            # Определяем изменения
            changes = get_vacancy_changes(old_vacancy, new_vacancy)

            if changes:
                merged_vacancies[vacancy_index] = update_vacancy(
                    old_vacancy, new_vacancy, changes=changes
                )
                changes_to_save.append((old_vacancy.vacancy_id, changes))

        if matched_indexes is not None:
            matched_indexes.append(vacancy_index)

    if history_entries is None:
        for vacancy_id, changes in changes_to_save:
            save_history(vacancy_id, changes)
    else:
        history_entries.extend(changes_to_save)

    return merged_vacancies

def update_vacancy(old_vacancy, new_vacancy, *, changes=None):
    old_data = old_vacancy.model_dump()
    if changes is None:
        changes = get_vacancy_changes(old_vacancy, new_vacancy)

    old_data.update({field: change["new"] for field, change in changes.items()})
    return Vacancy(**old_data)
    

def update_vacancies(new_vacancies):
    valid_vacancies = []
    invalid_count = 0
    invalid_fields = Counter()

    for item in new_vacancies:
        try:
            vacancy = Vacancy.model_validate(item)
            valid_vacancies.append(vacancy)
        except ValidationError as error:
            invalid_count += 1
            invalid_fields.update({
                str(entry["loc"][0]) if entry["loc"] else "запись целиком"
                for entry in error.errors(include_input=False)
            })

    existing_vacancies = load_vacancies()
    history_entries = []
    matched_indexes = []
    merged_vacancies = merge_vacancies(
        valid_vacancies,
        existing_vacancies,
        history_entries=history_entries,
        matched_indexes=matched_indexes,
    )
    if merged_vacancies != existing_vacancies:
        save_vacancies(merged_vacancies)
        for vacancy_id, changes in history_entries:
            save_history(vacancy_id, changes)

    return {
        "valid": len(valid_vacancies),
        "invalid": invalid_count,
        "invalid_fields": dict(invalid_fields.most_common()),
        "total": len(merged_vacancies),
        "vacancies": [merged_vacancies[index] for index in dict.fromkeys(matched_indexes)],
    }

def get_vacancy_changes(old_vacancy, new_vacancy): 
    old_data = old_vacancy.model_dump()
    new_data = new_vacancy.model_dump()

    protected_fields = {
        "vacancy_id",
        "source",
        "source_id",
        "collected_at"
    }

    updates = {
        field: value
        for field, value in new_data.items()
        if field not in protected_fields and value is not None and value != []
    }

    old_currency = (old_vacancy.currency or "").strip().upper()
    new_currency = (new_vacancy.currency or "").strip().upper()
    if old_currency and new_currency and old_currency != new_currency:
        updates.setdefault("salary_min", None)
        updates.setdefault("salary_max", None)

    salary_min = updates.get("salary_min", old_vacancy.salary_min)
    salary_max = updates.get("salary_max", old_vacancy.salary_max)
    if salary_min is not None and salary_max is not None and salary_min > salary_max:
        # При конфликте сохраняем новую границу и убираем устаревшую.
        if new_vacancy.salary_min is None:
            updates["salary_min"] = None
        elif new_vacancy.salary_max is None:
            updates["salary_max"] = None

    return {
        field: {"old": old_data[field], "new": value}
        for field, value in updates.items()
        if old_data[field] != value
    }

def parse_experience(value):
    if not value:
        return None

    value = value.lower().strip().replace(",", ".")

    # Диапазон: 3-6 лет, 1–3 года
    match = re.search(
        r"(\d+(?:\.\d+)?)\s*[-–—]\s*(\d+(?:\.\d+)?)",
        value
    )

    if match:
        return float(match.group(1)), float(match.group(2))

    # От N лет / не менее N лет
    match = re.search(
        r"(?:от|не\s+менее)\s*(\d+(?:\.\d+)?)",
        value
    )

    if match:
        return float(match.group(1)), None

    # До N лет
    match = re.search(
        r"до\s*(\d+(?:\.\d+)?)",
        value
    )

    if match:
        return 0.0, float(match.group(1))

    # Точный опыт: 2 года, 1.5 лет, 2 years
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(?:\s*(?:год|года|лет|years?))?", value)
    if match:
        years = float(match.group(1))
        return years, years

    return None

def compare_experience(candidate_experience, vacancy_experience):
    candidate = parse_experience(candidate_experience)
    vacancy = parse_experience(vacancy_experience)

    if candidate is None or vacancy is None:
        return None

    candidate_min, candidate_max = candidate
    vacancy_min, vacancy_max = vacancy

    # Проверяем полное соответствие диапазонов
    if (
    candidate_min >= vacancy_min
    and (
        vacancy_max is None
        or (
            candidate_max is not None
            and candidate_max <= vacancy_max
        )
    )
    ):
        return 15

    # Проверяем пересечение диапазонов
    candidate_upper = (
        float("inf") if candidate_max is None else candidate_max
    )
    vacancy_upper = (
        float("inf") if vacancy_max is None else vacancy_max
    )

    if max(candidate_min, vacancy_min) <= min(
        candidate_upper, vacancy_upper
    ):
        return 10

    return 0



def calculate_score(vacancy, profile):
    score = 0
    max_score = 0
    details = {}

    # 1. Навыки — 40 баллов
    vacancy_skills = {
        skill.lower().strip()
        for skill in vacancy.required_skills
    }

    profile_skills = {
        skill.lower().strip()
        for skill in profile.get("required_skills", [])
    }

    if vacancy_skills and profile_skills:
        matched_skills = vacancy_skills & profile_skills

        # 25 баллов — совпадение с навыками кандидата
        candidate_match = (
            25 * len(matched_skills) / len(profile_skills)
        )

        # 15 баллов — покрытие требований вакансии
        vacancy_coverage = (
            15 * len(matched_skills) / len(vacancy_skills)
        )

        skill_points = candidate_match + vacancy_coverage

        score += skill_points
        max_score += 40

        details["required_skills"] = {
            "score": round(skill_points, 2),
            "max_score": 40,
            "matched": sorted(matched_skills),
            "missing_from_candidate": sorted(
                vacancy_skills - profile_skills
            ),
            "missing_from_vacancy": sorted(
                profile_skills - vacancy_skills
            )
        }
    else:
        details["required_skills"] = None

    # 2. Минимальная зарплата — 15 баллов
    candidate_salary_min = profile.get("salary_min")
    vacancy_salary_min = vacancy.salary_min
    candidate_currency = (profile.get("currency") or "").strip().upper()
    vacancy_currency = (vacancy.currency or "").strip().upper()
    currency_aliases = {"RUR": "RUB"}
    same_currency = currency_aliases.get(candidate_currency, candidate_currency) == (
        currency_aliases.get(vacancy_currency, vacancy_currency)
    )

    if (
        same_currency
        and candidate_salary_min is not None
        and vacancy_salary_min is not None
    ):
        if vacancy_salary_min >= candidate_salary_min:
            points = 15
        elif vacancy_salary_min >= candidate_salary_min * 0.9:
            points = 10
        elif vacancy_salary_min >= candidate_salary_min * 0.7:
            points = 5
        else:
            points = 0

        score += points
        max_score += 15

        details["salary_min"] = {
            "score": points,
            "max_score": 15,
            "candidate_min": candidate_salary_min,
            "vacancy_min": vacancy_salary_min
        }
    else:
        details["salary_min"] = None

    # 3. Максимальная зарплата — 15 баллов
    candidate_salary_max = profile.get("salary_max")
    vacancy_salary_max = vacancy.salary_max

    if (
        same_currency
        and candidate_salary_max is not None
        and vacancy_salary_max is not None
    ):
        if vacancy_salary_max >= candidate_salary_max:
            points = 15
        elif vacancy_salary_max >= candidate_salary_max * 0.9:
            points = 10
        elif vacancy_salary_max >= candidate_salary_max * 0.7:
            points = 5
        else:
            points = 0

        score += points
        max_score += 15

        details["salary_max"] = {
            "score": points,
            "max_score": 15,
            "candidate_max": candidate_salary_max,
            "vacancy_max": vacancy_salary_max
        }
    else:
        details["salary_max"] = None

    # 4. Опыт — 15 баллов
    candidate_experience = profile.get("experience")
    vacancy_experience = vacancy.experience

    experience_points = compare_experience(
        candidate_experience,
        vacancy_experience
    )

    if experience_points is not None:
        score += experience_points
        max_score += 15

        details["experience"] = {
            "score": experience_points,
            "max_score": 15
        }
    else:
        details["experience"] = None

    # 5. Формат работы — 15 баллов
    candidate_format = profile.get("work_format")
    vacancy_format = vacancy.work_format

    if candidate_format and vacancy_format:
        candidate_format = candidate_format.lower().strip()
        vacancy_format = vacancy_format.lower().strip()

        format_aliases = {
            "удаленная работа": "remote",
            "удаленно": "remote",
            "удаленка": "remote",
            "гибрид": "hybrid",
            "гибридный": "hybrid",
            "гибридный формат": "hybrid",
            "офис": "office",
            "в офисе": "office",
        }

        candidate_kind = format_aliases.get(candidate_format.replace("ё", "е"), candidate_format)
        vacancy_kind = format_aliases.get(vacancy_format.replace("ё", "е"), vacancy_format)
        known_formats = {"remote", "hybrid", "office"}

        if candidate_kind in known_formats and vacancy_kind in known_formats:
            if candidate_kind == vacancy_kind:
                points = 15
            elif "hybrid" in (candidate_kind, vacancy_kind):
                points = 10
            else:
                points = 0
            score += points
            max_score += 15

            details["work_format"] = {
                "score": points,
                "max_score": 15,
                "candidate_preference": candidate_format,
                "vacancy_format": vacancy_format
            }
        else:
            details["work_format"] = None
    else:
        details["work_format"] = None

    # 6. Если нет данных для оценки
    if max_score == 0:
        return {
            "score": None,
            "details": details,
            "available_points": 0,
            "coverage": 0
        }

    # Итоговая оценка и покрытие критериев
    coverage = round(max_score / 100 * 100, 2)

    return {
        "score": round(score / max_score * 100, 2),
        "details": details,
        "available_points": max_score,
        "coverage": coverage
    }



def rank_vacancies(vacancies, profile, min_coverage=50):
    ranked_vacancies = []

    for vacancy in vacancies:
        result = calculate_score(vacancy, profile)

        ranked_vacancies.append({
            "vacancy": vacancy,
            "score": result["score"],
            "details": result["details"],
            "available_points": result["available_points"],
            "coverage": result["coverage"], 
        })

    ranked_vacancies.sort(
        key=lambda item: (
            item["score"] is None,
            item["coverage"] < min_coverage,
            -(item["score"] or 0),
            -item["coverage"]
        )
    )

    return ranked_vacancies


