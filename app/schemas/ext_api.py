"""JSON bodies of the extension API (SPEC §8, D-137, D-141).

Unknown fields are ignored (Pydantic's default): the extension also sends `site`,
but the source always comes from the link (D-141).
"""

import datetime as dt

from pydantic import BaseModel, Field, field_validator

from app.models.application import JOB_URL_TEXT, MAX_DESCRIPTION
from app.models.profile import SHORT_TEXT
from app.models.user import EMAIL_MAX_LENGTH
from app.schemas.application import (
    check_date_range,
    check_job_link,
    check_new_status,
    check_remote_type,
)
from app.schemas.profile import ProfileForm
from app.services.auth_service import PASSWORD_MAX_LENGTH


class LoginIn(BaseModel):
    # A little room above the real limits: authenticate() answers "invalid" for
    # longer values, like the login form, instead of a different error.
    email: str = Field(max_length=EMAIL_MAX_LENGTH + 100)
    password: str = Field(max_length=PASSWORD_MAX_LENGTH + 100)


class CheckIn(BaseModel):
    url: str = Field(max_length=JOB_URL_TEXT)


class JobIn(ProfileForm):
    """The preview form in the popup. ProfileForm strips spaces and turns empty
    fields into None."""

    company: str = Field(max_length=SHORT_TEXT)
    job_title: str = Field(max_length=SHORT_TEXT)
    location: str | None = Field(default=None, max_length=SHORT_TEXT)
    remote_type: str | None = None
    salary_text: str | None = Field(default=None, max_length=SHORT_TEXT)
    posting_closes_at: dt.date | None = None
    status: str | None = None
    url: str = Field(max_length=JOB_URL_TEXT)
    job_text: str | None = Field(default=None, max_length=MAX_DESCRIPTION)

    @field_validator("remote_type")
    @classmethod
    def _remote_type(cls, value):
        return check_remote_type(value)

    @field_validator("status")
    @classmethod
    def _status(cls, value):
        return check_new_status(value)

    @field_validator("posting_closes_at")
    @classmethod
    def check_closing_date(cls, value):
        return check_date_range(value)

    @field_validator("url")
    @classmethod
    def check_job_url(cls, value):
        return check_job_link(value)
