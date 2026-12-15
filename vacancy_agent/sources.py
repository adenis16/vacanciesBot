# Получение вакансий из первоисточников
import json
import os
import re
from datetime import date, datetime, timezone
from html import unescape
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import NAMESPACE_URL, uuid5

from models import Vacancy

HABR_HOST = "career.habr.com"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_source(url, headers=None):
    request = Request(url, headers=headers or {})
    try:
        with build_opener(NoRedirect()).open(request, timeout=5) as response:
            content = response.read(2_000_001)
    except HTTPError as error:
        error.close()
        raise OSError(f"Ошибка ответа источника · {error.code}") from error
    except HTTPException as error:
        raise OSError("Источник вернул неполный ответ") from error
    if len(content) > 2_000_000:
        raise ValueError("Слишком большой ответ источника")
    return content.decode("utf-8")


def text_value(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def object_value(value):
    return value if isinstance(value, dict) else {}


def plain_text(value):
    if not isinstance(value, str):
        return None
    content = unescape(re.sub(r"<[^>]*>", " ", value))
    return " ".join(content.split()) or None


def publication_date(value):
    try:
        return date.fromisoformat(value.split("T", 1)[0]) if isinstance(value, str) else None
    except ValueError:
        return None


def salary_amount(value):
    if type(value) is int and value >= 0:
        return value
    if type(value) is float and value >= 0 and value.is_integer():
        return int(value)
    return None


def set_salary(fields, salary, amounts, minimum, maximum, *, known):
    low = salary_amount(amounts.get(minimum))
    high = salary_amount(amounts.get(maximum))
    if low is not None and high is not None and low > high:
        return
    currency = text_value(salary.get("currency"))
    if currency:
        fields["currency"] = currency
    for field, key, amount in (("salary_min", minimum, low), ("salary_max", maximum, high)):
        if amount is not None or (known and key in amounts and amounts[key] is None):
            fields[field] = amount


def hh_fields(identifier, evidence, _now):
    user_agent = os.getenv("HH_USER_AGENT", "vacanciesBot/1.0")
    headers = {"User-Agent": user_agent, "HH-User-Agent": user_agent}
    token = os.getenv("HH_API_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = object_value(json.loads(read_source(evidence, headers)))
    if data.get("id") != identifier or not text_value(data.get("name")):
        raise ValueError("Источник вернул другую вакансию")

    fields = {
        "title": text_value(data["name"]),
        "company": text_value(object_value(data.get("employer")).get("name")),
        "location": text_value(object_value(data.get("area")).get("name")),
        "experience": text_value(object_value(data.get("experience")).get("name")),
        "employment_type": text_value(object_value(data.get("employment")).get("name")),
        "description": plain_text(data.get("description")),
        "published_at": publication_date(data.get("published_at")),
    }
    fields = {field: value for field, value in fields.items() if value is not None}
    formats = data.get("work_format")
    if isinstance(formats, list):
        names = {text_value(object_value(item).get("id")) for item in formats}
        kinds = {"REMOTE": "remote", "HYBRID": "hybrid", "ON_SITE": "office"}
        if len(names) == 1 and next(iter(names)) in kinds:
            fields["work_format"] = kinds[next(iter(names))]
    skills = data.get("key_skills")
    if isinstance(skills, list):
        names = [text_value(object_value(skill).get("name")) for skill in skills]
        if all(names):
            fields["required_skills"] = names

    salary_range = object_value(data.get("salary_range"))
    if salary_range:
        mode = text_value(object_value(salary_range.get("mode")).get("id"))
        if mode in (None, "MONTH"):
            set_salary(fields, salary_range, salary_range, "from", "to", known=True)
    elif data.get("salary") is None and "salary" in data and data.get("salary_range") is None:
        fields.update(salary_min=None, salary_max=None, currency=None)
    else:
        salary = object_value(data.get("salary"))
        set_salary(fields, salary, salary, "from", "to", known=True)

    archived = data.get("archived")
    closed = data.get("closed_for_applicants")
    if archived is True or closed is True:
        fields["status"] = "closed"
    elif archived is False:
        fields["status"] = "active"
    return fields


def habr_fields(identifier, evidence, now):
    page = read_source(evidence)
    scripts = re.findall(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        page, flags=re.IGNORECASE | re.DOTALL,
    )
    for script in scripts:
        try:
            data = object_value(json.loads(script))
        except ValueError:
            continue
        if data.get("@type") == "JobPosting" and object_value(data.get("identifier")).get("value") == identifier:
            break
    else:
        raise ValueError("На странице нет данных этой вакансии")

    description = plain_text(data.get("description"))
    fields = {
        "title": text_value(data.get("title")),
        "company": text_value(object_value(data.get("hiringOrganization")).get("name")),
        "description": description,
        "published_at": publication_date(data.get("datePosted")),
        "employment_type": text_value(data.get("employmentType")),
    }
    if not fields["title"]:
        raise ValueError("На странице нет названия вакансии")
    if data.get("jobLocationType") == "TELECOMMUTE":
        fields["work_format"] = "remote"
    locations = data.get("jobLocation")
    if not isinstance(locations, list):
        locations = [locations]
    cities = set()
    for place in locations:
        address = object_value(place).get("address")
        city = text_value(address) or text_value(object_value(address).get("addressLocality"))
        if city:
            cities.add(city)
    if len(cities) == 1:
        fields["location"] = cities.pop()
    if description:
        skills = re.match(r"Навыки:\s*(.*?)\.\s*(?:Квалификация:|Специализации?:)", description)
        if skills:
            fields["required_skills"] = [skill.strip() for skill in skills[1].split(",") if skill.strip()]

    fields = {field: value for field, value in fields.items() if value is not None}
    salary = object_value(data.get("baseSalary"))
    amounts = object_value(salary.get("value"))
    if amounts.get("unitText") == "MONTH":
        if "value" in amounts:
            amounts = {"minValue": amounts["value"], "maxValue": amounts["value"]}
        set_salary(fields, salary, amounts, "minValue", "maxValue", known=True)
    elif "baseSalary" in data and data["baseSalary"] is None:
        fields.update(salary_min=None, salary_max=None, currency=None)
    expiry = publication_date(data.get("validThrough"))
    if expiry:
        fields["status"] = "closed" if expiry < now.date() else "active"
    return fields


def source_address(url):
    address = urlsplit(url)
    host = address.hostname
    if address.scheme not in {"https", "http"} or address.username or address.password:
        raise ValueError("Некорректная ссылка на вакансию")
    if host == "hh.ru" or (host and host.endswith(".hh.ru")):
        match = re.fullmatch(r"/vacanc(?:y|ies)/([0-9]{1,20})/?", address.path)
        if match:
            identifier = match[1]
            return "hh.ru", identifier, f"https://hh.ru/vacancy/{identifier}"
    if host == HABR_HOST:
        match = re.fullmatch(r"/vacancies/([0-9]{1,20})/?", address.path)
        if match:
            identifier = match[1]
            return HABR_HOST, identifier, f"https://{HABR_HOST}/vacancies/{identifier}"
    raise ValueError("Источник не поддерживается или ссылка ведёт не на карточку")


def fetch_vacancy(url, *, now=None):
    source, identifier, canonical_url = source_address(url)
    now = now or datetime.now(timezone.utc)
    if source == "hh.ru":
        evidence = f"https://api.hh.ru/vacancies/{identifier}"
        fields = hh_fields(identifier, evidence, now)
    else:
        evidence = canonical_url
        fields = habr_fields(identifier, evidence, now)
    return Vacancy(
        vacancy_id=source_vacancy_id(source, identifier),
        source=source,
        source_id=identifier,
        url=canonical_url,
        collected_at=now,
        source_url=evidence,
        checked_fields=list(fields),
        **fields,
    )


def source_vacancy_id(source, identifier):
    return str(uuid5(NAMESPACE_URL, json.dumps(("source", source, identifier))))


def saved_vacancy_address(vacancy):
    try:
        return source_address(vacancy.url)
    except ValueError:
        source = vacancy.source.casefold()
        identifier = vacancy.source_id
        if not identifier or not re.fullmatch(r"[0-9]{1,20}", identifier):
            raise
        if source == "hh.ru":
            return source_address(f"https://hh.ru/vacancy/{identifier}")
        if source in {HABR_HOST, "хабр карьера"}:
            return source_address(f"https://{HABR_HOST}/vacancies/{identifier}")
        raise


def refresh_vacancy(vacancy):
    _, _, url = saved_vacancy_address(vacancy)
    current = fetch_vacancy(url)
    return current.model_copy(update={"vacancy_id": vacancy.vacancy_id})
