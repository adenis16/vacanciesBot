# Структура вакансий, профиля и данных чата
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def validate_salary_range(salary_min, salary_max):
    if salary_min is not None and salary_max is not None and salary_max < salary_min:
        raise ValueError("Максимальная зарплата не может быть меньше минимальной")


class Vacancy(BaseModel):
    vacancy_id: str
    source: str
    source_id: str | None = None
    url: str
    title: str

    company: str | None = None
    location: str | None = None

    salary_min: int | None = Field(default=None, ge=0)
    salary_max: int | None = Field(default=None, ge=0)
    currency: str | None = None

    experience: str | None = None
    employment_type: str | None = None
    work_format: str | None = None

    required_skills: list[str] = Field(default_factory=list)
    optional_skills: list[str] = Field(default_factory=list)

    description: str | None = None
    published_at: date | None = None
    collected_at: datetime
    source_url: str | None = None
    checked_fields: list[str] = Field(default_factory=list)
    status: Literal["active", "closed", "unknown"] = "unknown"

    @model_validator(mode="after")
    def check_salary_range(self):
        validate_salary_range(self.salary_min, self.salary_max)
        return self


SearchCondition = Literal["salary_min", "location", "work_format"]
WorkFormat = Literal["remote", "hybrid", "office"]


class SearchCriteria(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str | None = Field(default=None, min_length=1, max_length=200)
    salary_min: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    location: str | None = Field(default=None, min_length=1, max_length=100)
    work_format: WorkFormat | None = None
    required: set[SearchCondition] = Field(default_factory=set)

    @model_validator(mode="after")
    def check_required_values(self):
        values = {
            "salary_min": self.salary_min,
            "location": self.location,
            "work_format": self.work_format,
        }
        for field in sorted(self.required):
            if values[field] is None:
                raise ValueError(f"Для обязательного условия {field} нужно указать значение")
        return self


class CandidateProfile(BaseModel):
    required_skills: list[str] = Field(default_factory=list)
    optional_skills: list[str] = Field(default_factory=list)

    salary_min: int | None = Field(default=None, ge=0)
    salary_max: int | None = Field(default=None, ge=0)
    currency: str | None = None

    experience: str | None = None
    location: str | None = None
    work_format: str | None = None

    search_query: str
    search_criteria: SearchCriteria = Field(default_factory=SearchCriteria)

    @model_validator(mode="after")
    def check_salary_range(self):
        validate_salary_range(self.salary_min, self.salary_max)
        return self


class SearchTurn(BaseModel):
    # Ответ модели на одно сообщение в чате.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action: Literal["search", "reply"]
    message: str = Field(min_length=1, max_length=1000)
    profile_updates: dict = Field(default_factory=dict)
    criteria_updates: dict = Field(default_factory=dict)
    require: set[SearchCondition] = Field(default_factory=set)
    relax: set[SearchCondition] = Field(default_factory=set)
    remember: bool = False


class VacancyFeedback(BaseModel):
    vacancy_id: str = Field(min_length=1)
    rating: Literal["positive", "negative"]
    reason: Literal["format", "salary", "role", "location", "other"] | None = None
    created_at: datetime


