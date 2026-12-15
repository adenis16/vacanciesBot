# Повторная проверка сохранённых вакансий
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from logic import update_vacancies, utc_time
from sources import refresh_vacancy


def due_vacancies(vacancies, last_attempts, interval_minutes, *, now=None):
    now = now or datetime.now(timezone.utc)
    due = []
    for vacancy in vacancies:
        last_attempt = last_attempts.get(vacancy.vacancy_id, utc_time(vacancy.collected_at))
        if now - last_attempt >= timedelta(minutes=interval_minutes):
            due.append(vacancy)
    return due


def check_one_vacancy(vacancy):
    try:
        return refresh_vacancy(vacancy)
    except (OSError, ValueError):
        return None


def check_archive(vacancies, data_dir, profile, criteria):
    if not vacancies:
        return {"checked": 0, "changes": 0, "unavailable": []}

    with ThreadPoolExecutor(max_workers=4) as pool:
        versions = list(pool.map(check_one_vacancy, vacancies))
    unavailable = [
        old.vacancy_id for old, new in zip(vacancies, versions) if new is None
    ]
    verified = [version for version in versions if version is not None]
    changed = 0
    if verified:
        result = update_vacancies(verified, data_dir=data_dir, profile=profile, criteria=criteria)
        changed = result["changes"]
    return {"checked": len(verified), "changes": changed, "unavailable": unavailable}
