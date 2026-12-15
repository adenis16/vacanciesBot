# Метрики на зафиксированных вакансиях с ручной разметкой
import argparse
import json
from math import log2
from pathlib import Path
from time import perf_counter

from agent import profile_for_search, search_adaptive
from logic import check_search_conditions, get_vacancy_changes, vacancy_assessment
from models import CandidateProfile, SearchCriteria, Vacancy

LABELS = {"не подходит": 0, "частично подходит": 1, "подходит": 2}


def dcg(grades, k):
    return sum((2 ** grade - 1) / log2(index + 2) for index, grade in enumerate(grades[:k]))


def ranking_metrics(ranked, labels, criteria, k):
    top = ranked[:k]
    grades = [labels[item["vacancy"].vacancy_id] for item in top]
    ideal = dcg(sorted(labels.values(), reverse=True), k)
    return {
        f"precision@{k}": sum(grade == 2 for grade in grades) / k,
        f"ndcg@{k}": dcg(grades, k) / ideal if ideal else 0.0,
        "violations": sum(bool(check_search_conditions(item["vacancy"], criteria)[0]) for item in top),
        "returned": len(top),
    }


def compare_search(case, k):
    profile = CandidateProfile.model_validate(case["profile"])
    criteria = SearchCriteria.model_validate(case.get("criteria", profile.search_criteria))
    vacancies = {}
    labels = {}
    for pair in case["pairs"]:
        vacancy = Vacancy.model_validate(pair["vacancy"])
        if vacancy.vacancy_id in vacancies:
            raise ValueError(f"В профиле {case['id']} повторяется ID вакансии")
        vacancies[vacancy.vacancy_id] = vacancy
        labels[vacancy.vacancy_id] = LABELS[pair["label"]]

    batches = case["attempts"]
    query = criteria.query or profile.search_query
    if not batches or batches[0]["query"] != query:
        raise ValueError(f"Первая попытка профиля {case['id']} должна совпадать с исходным запросом")
    if not 1 <= len(batches) <= 3:
        raise ValueError("Для профиля нужна запись от одной до трёх попыток")
    by_query = {batch["query"]: batch for batch in batches}
    if len(by_query) != len(batches):
        raise ValueError("Записанные поисковые запросы не должны повторяться")
    for batch in batches:
        for vacancy_id in batch["vacancy_ids"]:
            if vacancy_id not in vacancies:
                raise ValueError(f"У вакансии {vacancy_id} нет снимка и разметки")

    def replay_search(query, *, limit, **_):
        batch = by_query[query]
        return [vacancies[vacancy_id] for vacancy_id in batch["vacancy_ids"][:limit]]

    def replay_plan(_criteria, attempts, *_):
        index = len(attempts)
        return batches[index]["query"] if index < len(batches) else None

    results = {"id": case["id"]}
    for name, max_attempts in (("one_attempt", 1), ("adaptive", 3)):
        started = perf_counter()
        ranked, attempts, _, _ = search_adaptive(
            profile, criteria, limit=k, max_attempts=max_attempts,
            search=replay_search, plan=replay_plan,
        )
        metrics = ranking_metrics(ranked, labels, criteria, k)
        metrics["replay_seconds"] = round(perf_counter() - started, 6)
        metrics["attempts"] = len(attempts)
        # Реальное время и вызовы берём из записи замера, если она приложена.
        original = case.get("measurements", {}).get(name)
        metrics["search_seconds"] = original["seconds"] if original else None
        metrics["llm_calls"] = original["llm_calls"] if original else None
        results[name] = metrics
    return results


def compare_versions(cases):
    true_positive = false_positive = false_negative = 0
    examples = []
    for case in cases:
        old = Vacancy.model_validate(case["old"])
        new = Vacancy.model_validate(case["new"])
        expected = set(case["expected_fields"])
        found = set(get_vacancy_changes(old, new))
        true_positive += len(expected & found)
        false_positive += len(found - expected)
        false_negative += len(expected - found)
        example = {
            "id": case["id"],
            "expected": sorted(expected),
            "detected": sorted(found),
            "correct": expected == found,
        }
        if "profile" in case:
            candidate = CandidateProfile.model_validate(case["profile"])
            criteria = SearchCriteria.model_validate(case.get("criteria", candidate.search_criteria))
            profile = profile_for_search(candidate, criteria)
            example["before"] = vacancy_assessment(old, profile, criteria)
            example["after"] = vacancy_assessment(new, profile, criteria)
        examples.append(example)
    predicted = true_positive + false_positive
    relevant = true_positive + false_negative
    precision = true_positive / predicted if predicted else None
    recall = true_positive / relevant if relevant else None
    f1 = 2 * true_positive / (predicted + relevant) if predicted + relevant else None
    return {"precision": precision, "recall": recall, "f1": f1, "examples": examples}


def main():
    parser = argparse.ArgumentParser(description="Сравнить поиск и обнаружение изменений на разметке.")
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--split", choices=["control", "development"], default="control")
    parser.add_argument("--k", choices=[3, 5], default=5, type=int)
    args = parser.parse_args()

    try:
        data = json.loads(args.dataset.read_text(encoding="utf-8-sig"))
        profiles = [case for case in data["profiles"] if case["split"] == args.split]
        versions = [case for case in data["versions"] if case["split"] == args.split]
        if not profiles and not versions:
            raise ValueError("В выбранной выборке нет размеченных данных")
        report = {
            "split": args.split,
            "ranking": [compare_search(case, args.k) for case in profiles],
            "changes": compare_versions(versions) if versions else None,
        }
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
