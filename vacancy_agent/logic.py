# Обработка, сравнение и оценка вакансий
import re
from collections import Counter
from datetime import timezone

from pydantic import ValidationError

from models import Vacancy
from sources import saved_vacancy_address
from storage import DATA_DIR, load_archive, make_history_entry, save_archive, save_history, storage_lock

MIN_SCORE = 50
SUITABLE_SCORE = 70
STRONG_SCORE = 90
MIN_COVERAGE = 50
WEIGHTS = {
    "role": 25,
    "required_skills": 35,
    "salary_min": 10,
    "salary_max": 10,
    "experience": 10,
    "work_format": 5,
    "location": 5,
}

SKILL_ALIASES = {
    "postgres": "postgresql",
    "postgre sql": "postgresql",
    "js": "javascript",
    "ts": "typescript",
    "k8s": "kubernetes",
    "golang": "go",
    "nodejs": "node.js",
}

ROLE_ALIASES = {
    "backend": "бэкенд", "бэкэнд": "бэкенд", "бекенд": "бэкенд",
    "frontend": "фронтенд", "фронтэнд": "фронтенд",
    "fullstack": "фулстек", "фуллстек": "фулстек",
    "developer": "разработка", "программист": "разработка",
    "analyst": "аналитика", "аналитик": "аналитика",
    "tester": "qa", "тестировщик": "qa", "sdet": "qa",
    "designer": "дизайн", "дизайнер": "дизайн",
    "data": "данные", "данных": "данные",
    "engineer": "инженерия", "инженер": "инженерия",
}
ROLE_DIRECTIONS = {"бэкенд", "фронтенд", "фулстек", "qa", "аналитика", "devops", "дизайн"}
ROLE_TECHNOLOGIES = {
    "python", "java", "javascript", "typescript", "go", "php", "ruby", "c++", "c#",
}
ROLE_STOP_WORDS = {
    "senior", "middle", "junior", "lead", "intern", "старший", "младший", "стажер",
    "ищу", "работу", "на", "в", "для", "с", "по", "и", "или", "удаленно",
}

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


def current_value(vacancy, field):
    if vacancy.source_url and field not in vacancy.checked_fields:
        return None
    return getattr(vacancy, field)


def normalize_skill(value):
    skill = " ".join(value.casefold().split())
    return SKILL_ALIASES.get(skill, skill)


def role_words(text):
    text = text.casefold().replace("ё", "е")
    text = re.sub(r"\b(back|front)[ -]end\b", r"\1end", text)
    text = text.replace("бэк-энд", "бэкенд").replace("фронт-энд", "фронтенд")
    text = re.sub(r"full[ -]stack|фул[ -]стек", "fullstack", text)
    words = set()
    for word in re.findall(r"[\w+#.]+", text):
        word = word.strip(".")
        if word.startswith("разработ"):
            word = "разработка"
        if word and word not in ROLE_STOP_WORDS:
            words.add(ROLE_ALIASES.get(word, normalize_skill(word)))
    return words


def compare_roles(query, title):
    expected = role_words(query)
    actual = role_words(title)
    if not expected or not actual:
        return None
    expected_directions = expected & ROLE_DIRECTIONS
    actual_directions = actual & ROLE_DIRECTIONS
    if expected_directions and actual_directions and not expected_directions & actual_directions:
        if "фулстек" in actual_directions and expected_directions & {"бэкенд", "фронтенд"}:
            return 0.5
        return 0
    expected_tech = expected & ROLE_TECHNOLOGIES
    actual_tech = actual & ROLE_TECHNOLOGIES
    if expected_tech and actual_tech and not expected_tech & actual_tech:
        return 0
    common = expected & actual
    if common == {"разработка"} and expected_tech and actual_directions:
        return 0
    return len(common) / len(expected)


def check_search_conditions(vacancy, criteria):
    # Условие может не выполняться или требовать уточнения.
    mismatches = []
    unverified = []

    if "work_format" in criteria.required:
        work_format = normalize_work_format(current_value(vacancy, "work_format"))
        if work_format not in {"remote", "hybrid", "office"}:
            unverified.append("work_format")
        elif work_format != criteria.work_format:
            mismatches.append("work_format")

    if "location" in criteria.required:
        location = normalize_location(current_value(vacancy, "location"))
        if not location:
            unverified.append("location")
        elif location != normalize_location(criteria.location):
            mismatches.append("location")

    if "salary_min" in criteria.required:
        currency = normalize_currency(current_value(vacancy, "currency"))
        expected = normalize_currency(criteria.currency)
        salary_min = current_value(vacancy, "salary_min")
        salary_max = current_value(vacancy, "salary_max")
        if not currency or currency != expected:
            unverified.append("salary_min")
        elif salary_max is not None and salary_max < criteria.salary_min:
            mismatches.append("salary_min")
        elif salary_min is None or salary_min < criteria.salary_min:
            unverified.append("salary_min")

    return mismatches, unverified

def find_duplicate(new_vacancy, existing_vacancies, *, match_url=False):
    for vacancy in existing_vacancies:
        if new_vacancy.vacancy_id == vacancy.vacancy_id:
            return vacancy
        if match_url and new_vacancy.url == vacancy.url:
            return vacancy
        if new_vacancy.source_id and vacancy.source_id:
            if new_vacancy.source_id == vacancy.source_id and new_vacancy.source == vacancy.source:
                return vacancy
        elif new_vacancy.url == vacancy.url:
            return vacancy
        if new_vacancy.source_url or vacancy.source_url:
            try:
                if saved_vacancy_address(new_vacancy) == saved_vacancy_address(vacancy):
                    return vacancy
            except ValueError:
                continue
    return None


def is_duplicate(new_vacancy, existing_vacancies):
    return find_duplicate(new_vacancy, existing_vacancies) is not None

def utc_time(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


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
            if matched_indexes is not None:
                matched_indexes.append(vacancy_index)
            if old_vacancy.source_url and (
                not new_vacancy.source_url
                or utc_time(new_vacancy.collected_at) < utc_time(old_vacancy.collected_at)
            ):
                continue
            changes = get_vacancy_changes(old_vacancy, new_vacancy)
            if changes or new_vacancy.source_url:
                updated = update_vacancy(old_vacancy, new_vacancy, changes=changes)
                merged_vacancies[vacancy_index] = updated
                if changes:
                    changes_to_save.append((old_vacancy, updated, changes))
            continue
        if matched_indexes is not None:
            matched_indexes.append(vacancy_index)

    if history_entries is None:
        for old_vacancy, _, changes in changes_to_save:
            save_history(old_vacancy.vacancy_id, changes)
    else:
        history_entries.extend(changes_to_save)

    return merged_vacancies


def update_vacancy(old_vacancy, new_vacancy, *, changes=None):
    old_data = old_vacancy.model_dump()
    if changes is None:
        changes = get_vacancy_changes(old_vacancy, new_vacancy)

    for field, change in changes.items():
        old_data[field] = change["new"]
    if new_vacancy.source_url:
        for field in ("source", "source_id", "source_url", "collected_at", "checked_fields"):
            old_data[field] = getattr(new_vacancy, field)
    return Vacancy(**old_data)


def update_vacancies(new_vacancies, *, data_dir=DATA_DIR, profile=None, criteria=None):
    valid_vacancies = []
    invalid_count = 0
    invalid_fields = Counter()

    for item in new_vacancies:
        try:
            valid_vacancies.append(Vacancy.model_validate(item))
        except ValidationError as error:
            invalid_count += 1
            invalid_fields.update({
                str(entry["loc"][0]) if entry["loc"] else "запись целиком"
                for entry in error.errors(include_input=False)
            })

    history_entries = []
    matched_indexes = []
    with storage_lock:
        existing_vacancies, history = load_archive(data_dir)
        merged_vacancies = merge_vacancies(
            valid_vacancies,
            existing_vacancies,
            history_entries=history_entries,
            matched_indexes=matched_indexes,
        )
        for old, new, changes in history_entries:
            history.append(describe_change(old, new, changes, profile, criteria))
        if merged_vacancies != existing_vacancies:
            save_archive(merged_vacancies, history, data_dir)

    return {
        "valid": len(valid_vacancies),
        "invalid": invalid_count,
        "invalid_fields": dict(invalid_fields.most_common()),
        "total": len(merged_vacancies),
        "vacancies": [merged_vacancies[index] for index in dict.fromkeys(matched_indexes)],
        "changes": len(history_entries),
    }


def get_vacancy_changes(old_vacancy, new_vacancy):
    old_data = old_vacancy.model_dump()
    new_data = new_vacancy.model_dump()
    protected_fields = {"vacancy_id", "source", "source_id", "collected_at", "source_url", "checked_fields"}
    updates = {}
    for field, value in new_data.items():
        if field in protected_fields:
            continue
        if new_vacancy.source_url:
            if field == "url" or field in new_vacancy.checked_fields:
                updates[field] = value
        elif value not in (None, [], "unknown"):
            updates[field] = value

    # Если источник изменил валюту, старые суммы оставлять нельзя.
    old_currency = normalize_currency(old_vacancy.currency)
    new_currency = normalize_currency(new_vacancy.currency)
    if old_currency and new_currency and old_currency != new_currency:
        updates.setdefault("salary_min", None)
        updates.setdefault("salary_max", None)

    salary_min = updates.get("salary_min", old_vacancy.salary_min)
    salary_max = updates.get("salary_max", old_vacancy.salary_max)
    if salary_min is not None and salary_max is not None and salary_min > salary_max:
        if "salary_min" not in updates:
            updates["salary_min"] = None
        elif "salary_max" not in updates:
            updates["salary_max"] = None

    return {
        field: {"old": old_data[field], "new": value}
        for field, value in updates.items()
        if not same_value(field, old_data[field], value)
    }


def same_value(field, old, new):
    if field in {"required_skills", "optional_skills"}:
        return {normalize_skill(skill) for skill in old} == {normalize_skill(skill) for skill in new}
    if field == "work_format":
        return normalize_work_format(old) == normalize_work_format(new)
    if field == "currency":
        return normalize_currency(old) == normalize_currency(new)
    if isinstance(old, str) and isinstance(new, str):
        return " ".join(old.split()) == " ".join(new.split())
    return old == new


def parse_experience(value):
    if not value:
        return None

    value = value.lower().strip().replace(",", ".")
    if value in {"без опыта", "нет опыта", "не требуется"}:
        return 0.0, 0.0

    # Диапазон: 3-6 лет, 1–3 года
    match = re.search(
        r"(\d+(?:\.\d+)?)\s*[-–—]\s*(\d+(?:\.\d+)?)",
        value
    )

    if match:
        return float(match.group(1)), float(match.group(2))

    # От N лет / не менее N лет
    match = re.search(
        r"(?:от|не\s+менее|более|свыше)\s*(\d+(?:\.\d+)?)",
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
    if vacancy == (0, 0):
        return 15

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
    details = dict.fromkeys(WEIGHTS)

    def set_points(field, fraction, **extra):
        details[field] = {
            "score": round(fraction * WEIGHTS[field], 2),
            "max_score": WEIGHTS[field],
            **extra,
        }

    role_match = compare_roles(profile.get("search_query") or "", vacancy.title)
    if role_match is not None:
        set_points("role", role_match)

    vacancy_skills = {normalize_skill(skill) for skill in current_value(vacancy, "required_skills") or []}
    profile_skills = {
        normalize_skill(skill)
        for field in ("required_skills", "optional_skills")
        for skill in profile.get(field, [])
    }
    if vacancy_skills and profile_skills:
        matched_skills = vacancy_skills & profile_skills
        set_points(
            "required_skills",
            len(matched_skills) / len(vacancy_skills),
            matched=sorted(matched_skills),
            missing_from_candidate=sorted(vacancy_skills - profile_skills),
        )

    currency = normalize_currency(current_value(vacancy, "currency"))
    if currency and currency == normalize_currency(profile.get("currency")):
        for field in ("salary_min", "salary_max"):
            candidate_salary = profile.get(field)
            vacancy_salary = current_value(vacancy, field)
            if candidate_salary is not None and vacancy_salary is not None:
                set_points(field, salary_points(candidate_salary, vacancy_salary) / 15)

    experience_points = compare_experience(profile.get("experience"), current_value(vacancy, "experience"))
    if experience_points is not None:
        set_points("experience", experience_points / 15)

    candidate_format = normalize_work_format(profile.get("work_format"))
    vacancy_format = normalize_work_format(current_value(vacancy, "work_format"))
    known_formats = {"remote", "hybrid", "office"}
    if candidate_format in known_formats and vacancy_format in known_formats:
        fraction = 0
        if candidate_format == vacancy_format:
            fraction = 1
        elif "hybrid" in (candidate_format, vacancy_format):
            fraction = 2 / 3
        set_points("work_format", fraction)

    candidate_city = normalize_location(profile.get("location"))
    vacancy_city = normalize_location(current_value(vacancy, "location"))
    if candidate_city and vacancy_city:
        set_points("location", float(candidate_city == vacancy_city))

    considered = [item for item in details.values() if item is not None]
    available_points = sum(item["max_score"] for item in considered)
    earned_points = sum(item["score"] for item in considered)
    score = round(100 * earned_points / available_points, 2) if available_points else None
    return {
        "score": score,
        "details": details,
        "available_points": available_points,
        "coverage": float(available_points),
        "category": match_category(score, available_points, role_match == 0),
    }


def match_category(score, coverage, wrong_role=False):
    if wrong_role:
        return "Не подходит по направлению"
    if score is None or coverage < MIN_COVERAGE:
        return "Недостаточно данных"
    if score >= SUITABLE_SCORE:
        return "Подходит"
    if score >= MIN_SCORE:
        return "Частично подходит"
    return "Не подходит"


def vacancy_assessment(vacancy, profile, criteria):
    result = calculate_score(vacancy, profile)
    if current_value(vacancy, "status") == "closed":
        result["category"] = "Закрыта"
    elif criteria is not None:
        mismatches, missing = check_search_conditions(vacancy, criteria)
        if mismatches:
            result["category"] = "Не подходит по обязательным условиям"
        elif missing:
            result["category"] = "Требуется подтверждение условий"
    if result["category"] == "Подходит":
        if vacancy.source_url and current_value(vacancy, "status") in (None, "unknown"):
            result["category"] = "Требуется подтверждение статуса"
        elif result["score"] >= STRONG_SCORE:
            result["category"] += " · высокий приоритет"
    return {field: result[field] for field in ("score", "coverage", "category")}


def describe_change(old, new, changes, profile, criteria):
    entry = make_history_entry(old.vacancy_id, changes)
    change_groups = {
        "salary": {"salary_min", "salary_max", "currency"},
        "requirements": {"required_skills", "optional_skills", "experience"},
        "conditions": {"work_format", "location", "employment_type"},
        "status": {"status"},
        "publication": {"title", "company", "description", "url", "published_at"},
    }
    entry["types"] = [group for group, fields in change_groups.items() if fields & changes.keys()]
    if profile is not None:
        entry["before"] = vacancy_assessment(old, profile, criteria)
        entry["after"] = vacancy_assessment(new, profile, criteria)
        before = entry["before"]["score"]
        after = entry["after"]["score"]
        entry["score_change"] = round(after - before, 2) if before is not None and after is not None else None
    return entry


def rank_vacancies(vacancies, profile, min_coverage=MIN_COVERAGE):
    ranked_vacancies = [
        {"vacancy": vacancy, **calculate_score(vacancy, profile)}
        for vacancy in vacancies
    ]

    # Сначала учитываем направление и полноту данных, затем балл.
    def ranking_key(item):
        score = item["score"] or 0
        coverage = item["coverage"]
        wrong_role = item["category"] == "Не подходит по направлению"
        return (wrong_role, item["score"] is None, coverage < min_coverage, -score, -coverage)

    ranked_vacancies.sort(key=ranking_key)
    return ranked_vacancies
