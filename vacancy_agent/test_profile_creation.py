import json
import unittest
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from storage import load_profile, save_profile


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

        with TemporaryDirectory() as directory:
            profile_path = Path(directory) / "profile.json"
            with (
                patch("agent.client", client),
                patch("agent.search_adaptive", return_value=([], [], 0, None)),
                patch("storage.load_profile", partial(load_profile, profile_path)),
                patch("storage.save_profile", partial(save_profile, filename=profile_path)),
                patch("storage.load_feedback", return_value={}),
                patch("storage.save_ranking"),
            ):
                app = AppTest.from_file(str(Path(__file__).with_name("app.py"))).run()
                self.assertFalse(profile_path.exists())
                app.chat_input[0].set_value(user_query).run()

            self.assertFalse(app.exception)
            create.assert_called_once()
            self.assertIn(user_query, create.call_args.kwargs["input"])
            profile = load_profile(profile_path)
            self.assertEqual(profile.search_query, "QA-инженер")
            self.assertEqual(profile.required_skills, ["Playwright"])
            self.assertEqual(profile.search_criteria.work_format, "remote")
            self.assertEqual(profile.search_criteria.required, {"work_format"})
