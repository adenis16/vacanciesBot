import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from storage import load_profile


class ProfileCreationTest(unittest.TestCase):
    def test_first_search_saves_profile_from_api_response(self):
        user_query = "Ищу работу QA-инженером. Знаю Playwright. Только удалённо."
        api_response = {
            "action": "search",
            "message": "Ищу вакансии QA-инженера.",
            "profile_updates": {"required_skills": ["Playwright"]},
            "criteria_updates": {"query": "QA-инженер", "work_format": "remote"},
            "require": ["work_format"],
        }
        create = Mock(return_value=SimpleNamespace(output_text=json.dumps(api_response)))
        client = SimpleNamespace(responses=SimpleNamespace(create=create))

        app_path = str(Path(__file__).with_name("app.py"))
        with (
            patch.dict("os.environ", {"VACANCIES_LOCAL_MODE": "0"}),
            patch("agent.client", client),
            patch("agent.search_adaptive", return_value=([], [], 0, None)),
        ):
            app = AppTest.from_file(app_path).run()
            profile_path = Path(app.session_state["temporary_data"].name) / "profile.json"
            self.assertFalse(profile_path.exists())
            app.chat_input[0].set_value(user_query).run()
            other_session = AppTest.from_file(app_path).run()
            self.assertFalse(other_session.exception)
            self.assertIsNone(other_session.session_state["saved_profile"])

            self.assertFalse(app.exception)
            create.assert_called_once()
            self.assertIn(user_query, create.call_args.kwargs["input"])
            profile = load_profile(profile_path)
            self.assertEqual(profile.search_query, "QA-инженер")
            self.assertEqual(profile.required_skills, ["Playwright"])
            self.assertEqual(profile.search_criteria.work_format, "remote")
            self.assertEqual(profile.search_criteria.required, {"work_format"})
