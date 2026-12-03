from agent import extract_profile

profile = extract_profile(
    "Ищу работу Python-разработчиком. "
    "Опыт 2 года, зарплата от 120000 рублей, "
    "предпочтительно удалённо. Знаю Python, FastAPI и SQL."
)

print(profile.model_dump_json(indent=4))