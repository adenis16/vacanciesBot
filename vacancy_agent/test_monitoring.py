import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from agent import ApiLimitError, create_response, search_adaptive, search_vacancies
from benchmark import compare_search, compare_versions
from logic import calculate_score, get_vacancy_changes, update_vacancies
from models import CandidateProfile, SearchCriteria, Vacancy, VacancyFeedback
from monitor import check_archive, due_vacancies
from sources import fetch_vacancy
from storage import delete_feedback, load_archive, load_feedback, save_feedback

NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)
HH_URL = "https://hh.ru/vacancy/123"
PROFILE = CandidateProfile(search_query="Python backend", required_skills=["Python", "Postgres"])


def example_vacancy():
    return Vacancy(
        vacancy_id="original-id",
        source="hh.ru",
        source_id="123",
        url=HH_URL,
        title="Python backend",
        company="Компания",
        salary_min=170000,
        salary_max=200000,
        currency="RUR",
        required_skills=["Python", "PostgreSQL"],
        experience="1–3 года",
        description="Задачи и условия",
        work_format="remote",
        location="Москва",
        status="active",
        source_url="https://api.hh.ru/vacancies/123",
        checked_fields=[
            "title", "company", "salary_min", "salary_max", "currency",
            "required_skills", "experience", "description", "work_format", "location", "status",
        ],
        collected_at=NOW,
    )


class SourcesTest(unittest.TestCase):
    def test_hh_uses_card_data_and_recognizes_confirmed_removals(self):
        response = {
            "id": "123",
            "name": "Python backend",
            "employer": {"name": "Компания"},
            "salary": None,
            "key_skills": [],
            "work_format": [{"id": "REMOTE"}],
            "published_at": "2026-12-10T12:00:00+03:00",
            "archived": True,
        }
        with patch("sources.read_source", return_value=json.dumps(response)) as read:
            vacancy = fetch_vacancy(HH_URL + "?from=search", now=NOW)
        self.assertEqual(read.call_args.args[0], "https://api.hh.ru/vacancies/123")
        self.assertEqual(vacancy.status, "closed")
        self.assertEqual(vacancy.work_format, "remote")
        self.assertEqual(vacancy.company, "Компания")
        self.assertEqual(vacancy.published_at.isoformat(), "2026-12-10")
        self.assertIn("salary_min", vacancy.checked_fields)
        self.assertIn("required_skills", vacancy.checked_fields)
        self.assertNotIn("experience", vacancy.checked_fields)

    def test_habr_uses_job_posting_and_leaves_unavailable_fields_unknown(self):
        source = {
            "@type": "JobPosting",
            "identifier": {"value": "123"},
            "title": "Python backend",
            "description": "<p>Навыки: Python, FastAPI. Квалификация: Middle.</p>",
            "hiringOrganization": {"name": "Компания"},
            "jobLocation": [{"address": "Москва"}],
            "validThrough": "2026-12-13",
        }
        page = f'<script type="application/ld+json">{json.dumps(source)}</script>'
        with patch("sources.read_source", return_value=page):
            vacancy = fetch_vacancy("https://career.habr.com/vacancies/123", now=NOW)
        self.assertEqual(vacancy.required_skills, ["Python", "FastAPI"])
        self.assertEqual(vacancy.location, "Москва")
        self.assertEqual(vacancy.status, "closed")
        self.assertNotIn("salary_min", vacancy.checked_fields)
        self.assertNotIn("work_format", vacancy.checked_fields)

    def test_search_fetches_only_supported_cards_and_checks_each_once(self):
        links = ["https://example.com/vacancy/777", HH_URL, HH_URL + "?from=search"]
        cache = {}
        with (
            patch("agent.request_ai_json", return_value=links),
            patch("agent.fetch_vacancy", return_value=example_vacancy()) as fetch,
        ):
            result = search_vacancies(source_cache=cache)
            search_vacancies(source_cache=cache)
        self.assertEqual(result, [example_vacancy(), None])
        fetch.assert_called_once_with(HH_URL)

    def test_malformed_model_answer_and_api_budget(self):
        with patch("agent.request_ai_json", return_value={"url": HH_URL}):
            with self.assertRaises(ValueError):
                search_vacancies()
        with patch("agent.client") as client, patch("agent.MAX_AI_CALLS_PER_MINUTE", 0):
            with self.assertRaises(ApiLimitError):
                create_response("Поиск вакансий")
        client.responses.create.assert_not_called()


class AssessmentTest(unittest.TestCase):
    def test_numeric_example_from_readme(self):
        vacancy = example_vacancy().model_copy(update={
            "salary_min": 180000, "salary_max": None, "required_skills": ["PostgreSQL", "Docker"],
            "work_format": "hybrid",
        })
        profile = PROFILE.model_copy(update={
            "experience": "2 года", "work_format": "remote", "location": "Москва",
            "salary_min": 150000, "salary_max": 240000, "currency": "RUB",
        })
        result = calculate_score(vacancy, profile.model_dump())
        self.assertEqual(result["score"], 78.70)
        self.assertEqual(result["coverage"], 90)

    def test_role_city_aliases_and_extra_candidate_skills(self):
        vacancy = example_vacancy()
        profile = PROFILE.model_copy(update={"location": "Москва"}).model_dump()
        result = calculate_score(vacancy, profile)
        self.assertEqual(result["details"]["required_skills"]["score"], 35)
        self.assertEqual(result["details"]["location"]["score"], 5)
        self.assertEqual(result["coverage"], 65)
        profile["required_skills"].append("Docker")
        self.assertEqual(calculate_score(vacancy, profile)["score"], result["score"])
        vacancy = vacancy.model_copy(update={"title": "Senior Frontend Developer"})
        self.assertEqual(calculate_score(vacancy, profile)["category"], "Не подходит по направлению")

    def test_low_coverage_does_not_stop_search_even_at_100_percent(self):
        first = example_vacancy().model_copy(update={"checked_fields": ["title", "status"]})
        second = example_vacancy().model_copy(update={"vacancy_id": "second", "source_id": "456", "url": "https://hh.ru/vacancy/456"})
        with (
            patch("agent.search_vacancies", side_effect=[[first], [second]]),
            patch("agent.propose_next_query", return_value="Python developer"),
        ):
            ranked, attempts, _, _ = search_adaptive(PROFILE, SearchCriteria(), limit=1)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(ranked[0]["vacancy"], second)


class MonitoringTest(unittest.TestCase):
    def test_change_cases(self):
        original = example_vacancy()
        cases = [
            ("зарплата", {"salary_min": 180000}, {"salary_min"}),
            ("удаление зарплаты", {"salary_min": None}, {"salary_min"}),
            ("добавление навыка", {"required_skills": ["Python", "Postgres", "SQL"]}, {"required_skills"}),
            ("удаление навыка", {"required_skills": ["PostgreSQL"]}, {"required_skills"}),
            ("пустые навыки", {"required_skills": []}, {"required_skills"}),
            ("формат", {"work_format": "hybrid"}, {"work_format"}),
            ("источник не указал минимум", {"salary_min": None, "checked_fields": ["title"]}, set()),
            ("источник не указал навыки", {"required_skills": [], "checked_fields": ["title"]}, set()),
            ("перестановка навыков", {"required_skills": ["Postgres", "Python"]}, set()),
            ("пробелы в описании", {"description": "Задачи   и условия"}, set()),
            ("закрытие", {"status": "closed"}, {"status"}),
            ("неизменная версия", {"collected_at": NOW + timedelta(hours=1)}, set()),
        ]
        for name, updates, expected in cases:
            with self.subTest(name=name):
                new = original.model_copy(update=updates)
                self.assertEqual(set(get_vacancy_changes(original, new)), expected)

    def test_independent_check_records_history_and_score(self):
        old = example_vacancy()
        new = old.model_copy(update={"salary_min": 90000, "collected_at": NOW + timedelta(minutes=6)})
        criteria = SearchCriteria(salary_min=150000, currency="RUB", required={"salary_min"})
        profile = PROFILE.model_copy(update={"salary_min": 150000, "currency": "RUB"}).model_dump()
        with TemporaryDirectory() as directory:
            data_dir = Path(directory)
            update_vacancies([old], data_dir=data_dir)
            self.assertEqual(due_vacancies([old], {}, 5, now=NOW + timedelta(minutes=5)), [old])
            with patch("monitor.refresh_vacancy", return_value=new):
                result = check_archive([old], data_dir, profile, criteria)
                same = check_archive([new], data_dir, profile, criteria)
            vacancies, history = load_archive(data_dir)
            self.assertEqual(result, {"checked": 1, "changes": 1, "unavailable": []})
            self.assertEqual(same["changes"], 0)
            self.assertEqual(vacancies, [new])
            self.assertEqual(history[0]["types"], ["salary"])
            self.assertLess(history[0]["after"]["score"], history[0]["before"]["score"])
            self.assertEqual(history[0]["after"]["category"], "Требуется подтверждение условий")

    def test_404_is_not_a_confirmed_closure(self):
        old = example_vacancy()
        failure = OSError("Ошибка ответа источника · 404")
        with TemporaryDirectory() as directory:
            data_dir = Path(directory)
            update_vacancies([old], data_dir=data_dir)
            with patch("sources.read_source", side_effect=failure):
                result = check_archive([old], data_dir, None, None)
            self.assertEqual(result["unavailable"], [old.vacancy_id])
            self.assertEqual(load_archive(data_dir), ([old], []))

    def test_broken_archive_is_not_overwritten(self):
        with TemporaryDirectory() as directory:
            data_dir = Path(directory)
            path = data_dir / "archive.json"
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(ValueError):
                update_vacancies([example_vacancy()], data_dir=data_dir)
            self.assertEqual(path.read_text(encoding="utf-8"), "{")

    def test_concurrent_updates_keep_both_versions_and_events(self):
        first = example_vacancy()
        second = first.model_copy(update={
            "vacancy_id": "second", "source_id": "456", "url": "https://hh.ru/vacancy/456",
        })
        with TemporaryDirectory() as directory:
            data_dir = Path(directory)
            update_vacancies([first, second], data_dir=data_dir)
            updated = [
                vacancy.model_copy(update={"salary_min": 180000, "collected_at": NOW + timedelta(hours=1)})
                for vacancy in (first, second)
            ]
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(update_vacancies, [item], data_dir=data_dir) for item in updated]
                for future in futures:
                    future.result()
            vacancies, history = load_archive(data_dir)
            self.assertEqual(vacancies, updated)
            self.assertEqual({entry["vacancy_id"] for entry in history}, {"original-id", "second"})

    def test_manual_check_from_sidebar(self):
        vacancy = example_vacancy()
        new = vacancy.model_copy(update={
            "status": "closed", "collected_at": datetime.now(timezone.utc),
        })
        app_path = str(Path(__file__).with_name("app.py"))
        with patch.dict("os.environ", {"VACANCIES_LOCAL_MODE": "0"}):
            app = AppTest.from_file(app_path).run()
            data_dir = Path(app.session_state["temporary_data"].name)
            next(item for item in app.selectbox if item.label == "Интервал проверки").set_value(0).run()
            update_vacancies([vacancy], data_dir=data_dir)
            app.run()
            with patch("monitor.refresh_vacancy", return_value=new) as refresh:
                next(item for item in app.button if item.label == "Проверить сохранённые вакансии").click().run()
        self.assertFalse(app.exception)
        refresh.assert_called_once_with(vacancy)
        self.assertEqual(load_archive(data_dir)[0][0].status, "closed")

    def test_feedback_can_be_removed(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "feedback.json"
            entry = VacancyFeedback(vacancy_id="123", rating="negative", created_at=NOW)
            save_feedback(entry, path)
            delete_feedback("123", path)
            self.assertEqual(load_feedback(path), {})


class BenchmarkTest(unittest.TestCase):
    def test_metrics_use_the_same_snapshots_for_both_methods(self):
        vacancy = example_vacancy()
        snapshot = vacancy.model_dump(mode="json")
        result = compare_search({
            "id": "python",
            "profile": PROFILE.model_dump(mode="json"),
            "pairs": [{"vacancy": snapshot, "label": "подходит"}],
            "attempts": [
                {"query": PROFILE.search_query, "vacancy_ids": []},
                {"query": "Python", "vacancy_ids": [vacancy.vacancy_id]},
            ],
        }, 3)
        self.assertEqual(result["one_attempt"]["precision@3"], 0)
        self.assertEqual(result["adaptive"]["precision@3"], 1 / 3)
        self.assertEqual(result["adaptive"]["ndcg@3"], 1)

        changed = {**snapshot, "salary_min": 180000}
        report = compare_versions([{
            "id": "salary", "old": snapshot, "new": changed, "expected_fields": ["salary_min"],
        }])
        self.assertEqual((report["precision"], report["recall"], report["f1"]), (1, 1, 1))
