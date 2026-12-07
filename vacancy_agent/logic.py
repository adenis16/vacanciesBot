# Обработка, сравнение и оценка вакансий
import re
from collections import Counter

from pydantic import ValidationError

from models import Vacancy
from storage import load_vacancies, save_history, save_vacancies

WORK_FORMAT_ALIASES = {
    "удаленная работа": "remote",
    "удаленно": "remote",
    "удаленка": "remote",
    "гибрид": "hybrid",
    "гибридный": "hybrid",
    "гибридный формат": "hybrid",
    "офис": "office",
    "в офисе": "office",
}


def normalize_work_format(value):
    value = (value or "").strip().lower().replace("ё", "е")
    return WORK_FORMAT_ALIASES.get(value, value)


def normalize_currency(value):
    value = (value or "").strip().upper()
    return "RUB" if value == "RUR" else value


def normalize_location(value):
    city = (value or "").partition(",")[0].strip().casefold().replace("ё", "е")
    return " ".join(city.removeprefix("г.").split())


def check_search_conditions(vacancy, criteria):
    # Условие может не выполняться или требовать уточнения.
    mismatches = []
    unverified = []

    if "work_format" in criteria.required:
        work_format = normalize_work_format(vacancy.work_format)
        if work_format not in {"remote", "hybrid", "office"}:
            unverified.append("work_format")
        elif work_format != criteria.work_format:
            mismatches.append("work_format")

    if "location" in criteria.required:
        location = normalize_location(vacancy.location)
        if not location:
            unverified.append("location")
        elif location != normalize_location(criteria.location):
            mismatches.append("location")

    if "salary_min" in criteria.required:
        currency = normalize_currency(vacancy.currency)
        expected = normalize_currency(criteria.currency)
        if not currency or currency != expected:
            unverified.append("salary_min")
        elif vacancy.salary_max is not None and vacancy.salary_max < criteria.salary_min:
            mismatches.append("salary_min")
        elif vacancy.salary_min is None or vacancy.salary_min < criteria.salary_min:
            unverified.append("salary_min")

    return mismatches, unverified

def find_duplicate(new_vacancy, existing_vacancies, *, match_url=False):
    for vacancy in existing_vacancies:
        if match_url and new_vacancy.url == vacancy.url:
            return vacancy
        if new_vacancy.source_id and vacancy.source_id:
            if new_vacancy.source_id == vacancy.source_id and new_vacancy.source == vacancy.source:
                return vacancy
        elif new_vacancy.url == vacancy.url:
            return vacancy
    return None


def is_duplicate(new_vacancy, existing_vacancies):
    return find_duplicate(new_vacancy, existing_vacancies) is not None

def merge_vacancies(
    new_vacancies, existing_vacancies, *, history_entries=None, matched_indexes=None
):
    merged_vacancies = existing_vacancies.copy()
    changes_to_save = []

    for new_vacancy in new_vacancies:
        old_vacancy = find_duplicate(new_vacancy, merged_vacancies)
        if old_vacancy is None:
            vacancy_index = len(merged_vacancies)
            merged_vacancies.append(new_vacancy)
        else:
            vacancy_index = merged_vacancies.index(old_vacancy)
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

    for field, change in changes.items():
        old_data[field] = change["new"]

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
            fields = set()
            for entry in error.errors(include_input=False):
                if entry["loc"]:
                    fields.add(str(entry["loc"][0]))
                else:
                    fields.add("запись целиком")
            invalid_fields.update(fields)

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

    # Одна вакансия может встретиться в нескольких объявлениях.
    result_vacancies = []
    seen_indexes = set()
    for index in matched_indexes:
        if index not in seen_indexes:
            result_vacancies.append(merged_vacancies[index])
            seen_indexes.add(index)

    return {
        "valid": len(valid_vacancies),
        "invalid": invalid_count,
        "invalid_fields": dict(invalid_fields.most_common()),
        "total": len(merged_vacancies),
        "vacancies": result_vacancies,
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

    updates = {}
    for field, value in new_data.items():
        if field not in protected_fields and value is not None and value != []:
            updates[field] = value

    # При смене валюты убираем старые суммы, если новых значений нет.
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

    changes = {}
    for field, value in updates.items():
        if old_data[field] != value:
            changes[field] = {"old": old_data[field], "new": value}

    return changes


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
    fits_upper_bound = vacancy_max is None or (
        candidate_max is not None and candidate_max <= vacancy_max
    )
    if candidate_min >= vacancy_min and fits_upper_bound:
        return 15

    # Проверяем пересечение диапазонов
    candidate_upper = (
        float("inf") if candidate_max is None else candidate_max
    )
    vacancy_upper = (
        float("inf") if vacancy_max is None else vacancy_max
    )

    if max(candidate_min, vacancy_min) <= min(candidate_upper, vacancy_upper):
        return 10

    return 0


def salary_points(candidate_salary, vacancy_salary):
    if vacancy_salary >= candidate_salary:
        return 15
    if vacancy_salary >= candidate_salary * 0.9:
        return 10
    if vacancy_salary >= candidate_salary * 0.7:
        return 5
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

    # Минимальная и максимальная зарплата оцениваются отдельно.
    same_currency = normalize_currency(profile.get("currency")) == normalize_currency(vacancy.currency)
    salary_bounds = (
        ("min", profile.get("salary_min"), vacancy.salary_min),
        ("max", profile.get("salary_max"), vacancy.salary_max),
    )
    for bound, candidate_salary, vacancy_salary in salary_bounds:
        field = f"salary_{bound}"
        details[field] = None
        if not same_currency or candidate_salary is None or vacancy_salary is None:
            continue
        points = salary_points(candidate_salary, vacancy_salary)
        score += points
        max_score += 15
        details[field] = {
            "score": points,
            "max_score": 15,
            f"candidate_{bound}": candidate_salary,
            f"vacancy_{bound}": vacancy_salary,
        }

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
    candidate_format = (profile.get("work_format") or "").lower().strip()
    vacancy_format = (vacancy.work_format or "").lower().strip()
    candidate_kind = normalize_work_format(candidate_format)
    vacancy_kind = normalize_work_format(vacancy_format)
    known_formats = {"remote", "hybrid", "office"}
    details["work_format"] = None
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
            "vacancy_format": vacancy_format,
        }

    # 6. Если нет данных для оценки
    if max_score == 0:
        return {
            "score": None,
            "details": details,
            "available_points": 0,
            "coverage": 0
        }

    return {
        "score": round(score / max_score * 100, 2),
        "details": details,
        "available_points": max_score,
        "coverage": float(max_score)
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

    # Сначала учитываем наличие оценки и полноту данных, затем балл.
    def ranking_key(item):
        score = item["score"] or 0
        coverage = item["coverage"]
        return (item["score"] is None, coverage < min_coverage, -score, -coverage)

    ranked_vacancies.sort(key=ranking_key)

    return ranked_vacancies


