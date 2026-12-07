# Чтение и запись JSON
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from models import CandidateProfile, Vacancy, VacancyFeedback

DATA_DIR = Path(__file__).resolve().parent / "data"
FEEDBACK_FILE = DATA_DIR / "feedback.json"
feedback_lock = Lock()


def write_json(filename, data, *, default=None):
    path = Path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=4, default=default)


def load_profile(filename=DATA_DIR / "profile.json"):
    path = Path(filename)
    if not path.exists():
        return None
    content = path.read_text(encoding="utf-8-sig").strip()
    if not content:
        return None

    return CandidateProfile.model_validate_json(content)


def save_profile(profile, filename=DATA_DIR / "profile.json"):
    write_json(filename, profile.model_dump(mode="json"))


def save_vacancies(vacancies, filename=DATA_DIR / "vacancies.json"):
    data = []
    for vacancy in vacancies:
        data.append(vacancy.model_dump(mode="json"))

    write_json(filename, data)


def load_vacancies(filename=DATA_DIR / "vacancies.json"):
    path = Path(filename)

    if not path.exists():
        return []

    with open(path, "r", encoding="utf-8") as file:
        content = file.read().strip()

    if not content:
        return []

    vacancy_dicts = json.loads(content)

    return [Vacancy(**vacancy_dict) for vacancy_dict in vacancy_dicts]


def save_history(vacancy_id, changes, filename=DATA_DIR / "history.json"):
    if not changes:
        return

    path = Path(filename)
    history = []
    if path.exists():
        with path.open("r", encoding="utf-8") as file:
            history = json.load(file)

    history_entry = {
        "vacancy_id": vacancy_id,
        "changed_at": datetime.now(timezone.utc).isoformat(),
        "changes": changes
    }

    history.append(history_entry)

    write_json(path, history, default=str)


def save_ranking(ranked_vacancies, filename=DATA_DIR / "ranking.json"):
    ranking_data = []

    for item in ranked_vacancies:
        ranking_data.append({
            "vacancy": item["vacancy"].model_dump(mode="json"),
            "score": item["score"],
            "details": item["details"],
            "available_points": item["available_points"],
            "coverage": item["coverage"],
            "analysis": item["analysis"],
            "unverified": item.get("unverified", []),
        })

    data = {
        "calculated_at": datetime.now(timezone.utc).isoformat(),
        "items": ranking_data
    }

    write_json(filename, data)


def load_ranking(filename=DATA_DIR / "ranking.json"):
    path = Path(filename)

    if not path.exists():
        return []

    with open(path, "r", encoding="utf-8") as file:
        data = json.load(file)

    return data.get("items", [])


def load_feedback(filename=FEEDBACK_FILE):
    path = Path(filename)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Файл оценок должен содержать объект JSON.")

    feedback = {}
    for vacancy_id, entry in data.items():
        feedback[vacancy_id] = VacancyFeedback.model_validate(entry)

    return feedback


def save_feedback(entry, filename=FEEDBACK_FILE):
    path = Path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)

    # Обновляем файл по одному отзыву за раз, чтобы не потерять чужую запись.
    with feedback_lock:
        feedback = load_feedback(path)
        feedback[entry.vacancy_id] = entry
        data = {}
        for vacancy_id, saved_entry in feedback.items():
            data[vacancy_id] = saved_entry.model_dump(mode="json")

        # Заменяем основной файл только после записи полного JSON.
        temporary_path = None
        try:
            with NamedTemporaryFile(
                dir=path.parent, encoding="utf-8", mode="w", delete=False
            ) as file:
                temporary_path = Path(file.name)
                json.dump(data, file, ensure_ascii=False, indent=4)
            temporary_path.replace(path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
