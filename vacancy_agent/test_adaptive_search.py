import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent import apply_search_turn, search_adaptive
from models import CandidateProfile, SearchCriteria, SearchTurn, Vacancy, VacancyFeedback
from storage import load_feedback, save_feedback


def vacancy(identifier, *, work_format="remote", salary_min=160000):
    return Vacancy(
        vacancy_id=identifier,
        source="example",
        source_id=identifier,
        url=f"https://example.com/vacancies/{identifier}",
        title="Python developer",
        work_format=work_format,
        salary_min=salary_min,
        currency="RUR" if salary_min is not None else None,
        collected_at=datetime.now(timezone.utc),
    )


class AdaptiveSearchTest(unittest.TestCase):
    def setUp(self):
        self.profile = CandidateProfile(search_query="Python")
        self.criteria = SearchCriteria(
            work_format="remote",
            salary_min=150000,
            currency="RUB",
            required={"work_format", "salary_min"},
        )

    def test_follow_up_preserves_conditions_and_separates_unverified(self):
        batches = [
            [vacancy("onsite", work_format="office"), vacancy("unknown", salary_min=None)],
            [vacancy("unknown", salary_min=None), vacancy("match", work_format="Удалённо")],
        ]
        with (
            patch("agent.search_vacancies", side_effect=batches) as search,
            patch("agent.propose_next_query", side_effect=["Python backend", None]),
        ):
            ranked, attempts, invalid, warning = search_adaptive(self.profile, self.criteria, limit=2)

        self.assertEqual([item["vacancy"].vacancy_id for item in ranked], ["match", "unknown"])
        self.assertEqual([item["unverified"] for item in ranked], [[], ["salary_min"]])
        self.assertEqual([step["new"] for step in attempts], [2, 1])
        self.assertEqual(invalid, 0)
        self.assertIsNone(warning)
        self.assertTrue(all(call.kwargs["criteria"] == self.criteria for call in search.call_args_list))

    def test_repeated_query_stops_without_another_search(self):
        with (
            patch("agent.search_vacancies", return_value=[]) as search,
            patch("agent.propose_next_query", return_value="  python  "),
        ):
            _, attempts, _, _ = search_adaptive(self.profile, self.criteria)
        self.assertEqual(len(attempts), 1)
        search.assert_called_once()

    def test_search_caps_number_of_attempts(self):
        with (
            patch("agent.search_vacancies", return_value=[]) as search,
            patch("agent.propose_next_query", side_effect=["Python backend", "Backend developer"]) as plan,
        ):
            _, attempts, _, _ = search_adaptive(self.profile, self.criteria)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(search.call_count, 3)
        self.assertEqual(plan.call_count, 2)

    def test_temporary_query_keeps_saved_profile_and_required_conditions(self):
        turn = SearchTurn(
            action="search",
            message="Ищу вакансии Python backend.",
            criteria_updates={"query": "Python backend"},
        )
        profile, criteria = apply_search_turn(turn, self.profile, self.criteria)
        self.assertEqual(profile, self.profile)
        self.assertEqual(criteria.query, "Python backend")
        self.assertEqual(criteria.required, self.criteria.required)
        self.assertFalse(profile.search_criteria.required)

    def test_updated_feedback_replaces_previous_vote(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "feedback.json"
            first = VacancyFeedback(
                vacancy_id="vacancy",
                rating="negative",
                reason="salary",
                created_at=datetime.now(timezone.utc),
            )
            updated = first.model_copy(update={"rating": "positive", "reason": None})
            save_feedback(first, path)
            save_feedback(updated, path)
            self.assertEqual(load_feedback(path), {"vacancy": updated})


if __name__ == "__main__":
    unittest.main()
