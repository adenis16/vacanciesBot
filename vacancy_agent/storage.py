# Чтение и запись JSON
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock

from models import CandidateProfile, Vacancy, VacancyFeedback

DATA_DIR = Path(__file__).resolve().parent / "data"
FEEDBACK_FILE = DATA_DIR / "feedback.json"
storage_lock = RLock()


def write_json(filename, data, *, default=None):
    path = Path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    with storage_lock:
        temporary_path = None
        try:
            with NamedTemporaryFile(
                dir=path.parent, encoding="utf-8", mode="w", delete=False
            ) as file:
                temporary_path = Path(file.name)
                json.dump(data, file, ensure_ascii=False, indent=4, default=default)
            temporary_path.replace(path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)


def read_json(path, default):
    with storage_lock:
        if not path.exists():
            return default
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError as error:
            raise ValueError(f"Файл {path.name} повреждён.") from error
        if not isinstance(data, type(default)):
            raise ValueError(f"Неверный формат файла {path.name}.")
        return data


def load_profile(filename=DATA_DIR / "profile.json"):
    path = Path(filename)
    with storage_lock:
        if not path.exists():
            return None
        content = path.read_text(encoding="utf-8-sig").strip()
    if not content:
        return None
    return CandidateProfile.model_validate_json(content)


def save_profile(profile, filename=DATA_DIR / "profile.json"):
    write_json(filename, profile.model_dump(mode="json"))


def save_vacancies(vacancies, filename=DATA_DIR / "vacancies.json"):
    write_json(filename, [item.model_dump(mode="json") for item in vacancies])


def load_vacancies(filename=DATA_DIR / "vacancies.json"):
    with storage_lock:
        path = Path(filename)
        if path.exists() and not path.read_text(encoding="utf-8-sig").strip():
            return []
        return [Vacancy.model_validate(item) for item in read_json(path, [])]


def make_history_entry(vacancy_id, changes):
    return {
        "vacancy_id": vacancy_id,
        "changed_at": datetime.now(timezone.utc).isoformat(),
        "changes": changes,
    }


def save_history(vacancy_id, changes, filename=DATA_DIR / "history.json"):
    if not changes:
        return
    with storage_lock:
        path = Path(filename)
        history = read_json(path, [])
        history.append(make_history_entry(vacancy_id, changes))
        write_json(path, history, default=str)


def load_archive(data_dir=DATA_DIR):
    path = data_dir / "archive.json"
    with storage_lock:
        if path.exists():
            data = read_json(path, {})
            vacancies = data.get("vacancies")
            history = data.get("history")
            if not isinstance(vacancies, list):
                raise ValueError("Неверный формат файла archive.json.")
            vacancies = [Vacancy.model_validate(item) for item in vacancies]
        else:
            vacancies = load_vacancies(data_dir / "vacancies.json")
            history = read_json(data_dir / "history.json", [])
        if not isinstance(history, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("changes"), dict)
            for item in history
        ):
            raise ValueError("Неверный формат истории вакансий.")
        return vacancies, history


def save_archive(vacancies, history, data_dir=DATA_DIR):
    # Версии и история записываются вместе.
    write_json(data_dir / "archive.json", {
        "vacancies": [vacancy.model_dump(mode="json") for vacancy in vacancies],
        "history": history,
    }, default=str)


def save_ranking(ranked_vacancies, filename=DATA_DIR / "ranking.json"):
    ranking_data = []
    for item in ranked_vacancies:
        ranking_data.append({
            **item,
            "vacancy": item["vacancy"].model_dump(mode="json"),
        })

    data = {
        "calculated_at": datetime.now(timezone.utc).isoformat(),
        "items": ranking_data,
    }
    write_json(filename, data)


def load_ranking(filename=DATA_DIR / "ranking.json"):
    data = read_json(Path(filename), {})
    items = data.get("items", [])
    if not isinstance(items, list):
        raise ValueError("Неверный формат результатов ранжирования.")
    return items


def load_feedback(filename=FEEDBACK_FILE):
    data = read_json(Path(filename), {})
    return {key: VacancyFeedback.model_validate(entry) for key, entry in data.items()}


def save_feedback(entry, filename=FEEDBACK_FILE):
    with storage_lock:
        feedback = load_feedback(filename)
        feedback[entry.vacancy_id] = entry
        write_json(filename, {key: value.model_dump(mode="json") for key, value in feedback.items()})


def delete_feedback(vacancy_id, filename=FEEDBACK_FILE):
    with storage_lock:
        feedback = load_feedback(filename)
        if vacancy_id in feedback:
            del feedback[vacancy_id]
            write_json(filename, {key: value.model_dump(mode="json") for key, value in feedback.items()})
