from models import Vacancy
from logic import merge_vacancies
from storage import save_history
from pathlib import Path
from functools import partial
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
from datetime import datetime, timezone


# Создаём тестовую вакансию
old_vacancy = Vacancy(
    vacancy_id="test-001",
    source="test",
    source_id="001",
    url="https://example.com/vacancy/001",
    title="Python-разработчик",
    company="Test Company",
    salary_min=100000,
    required_skills=["Python", "SQL"],
    collected_at=datetime.now(timezone.utc)
)

# Новая версия той же вакансии
new_vacancy = old_vacancy.model_copy(
    update={
        "salary_min": 150000,
        "required_skills": ["Python", "SQL", "FastAPI"],
        "collected_at": datetime.now(timezone.utc)
    }
)

with TemporaryDirectory() as directory:
    history_path = Path(directory) / "history.json"
    with patch("logic.save_history", partial(save_history, filename=history_path)):
        merged = merge_vacancies([new_vacancy], [old_vacancy])
        assert merged[0].salary_min == 150000
        assert merged[0].required_skills == ["Python", "SQL", "FastAPI"]
        history_before = json.loads(history_path.read_text(encoding="utf-8"))
        assert len(history_before) == 1
        assert history_before[0]["changes"]["salary_min"] == {"old": 100000, "new": 150000}

        assert merge_vacancies([merged[0]], merged) == merged
        history_after = json.loads(history_path.read_text(encoding="utf-8"))
        assert history_after == history_before

print("Тест пройден: история не пополнилась.")
