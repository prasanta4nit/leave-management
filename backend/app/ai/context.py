"""Who the agent is acting for. Built by the backend from the authenticated user, never by the LLM."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date

from fastapi import Request
from sqlalchemy.orm import Session

from ..auth import is_manager
from ..models import Employee
from ..services import calendars, settings_service

# Headers that carry the caller's identity. They are forwarded to the LeaveDesk API so every tool
# call is authorized as the signed-in user. They never enter graph state, prompts or logs.
CREDENTIAL_HEADERS = ("authorization", "x-dev-user")


@dataclass(frozen=True)
class AgentContext:
    user_id: str
    employee_id: int
    employee_code: str
    name: str
    first_name: str
    role: str  # EMPLOYEE | HR | ADMIN
    is_manager: bool
    country: str | None
    department: str | None
    manager_name: str | None
    today: date
    company: str
    weekend_days: tuple[int, ...] = field(default=(5, 6))

    @property
    def is_hr(self) -> bool:
        return self.role in ("HR", "ADMIN")

    @property
    def role_label(self) -> str:
        if self.role == "ADMIN":
            return "Admin"
        if self.role == "HR":
            return "HR"
        return "Manager" if self.is_manager else "Employee"

    def public(self) -> dict:
        """Safe summary for prompts and traces (no contact details)."""
        data = asdict(self)
        data["today"] = self.today.isoformat()
        data["weekday"] = self.today.strftime("%A")
        data["role_label"] = self.role_label
        data["weekend_days"] = list(self.weekend_days)
        return data


def build_context(db: Session, emp: Employee, today: date | None = None) -> AgentContext:
    cal = calendars.calendar_for(db, emp)
    return AgentContext(
        user_id=emp.cognito_sub or f"dev:{emp.email}",
        employee_id=emp.id,
        employee_code=emp.employee_code,
        name=emp.full_name,
        first_name=emp.first_name,
        role=emp.role,
        is_manager=is_manager(db, emp),
        country=calendars.employee_country(db, emp),
        department=emp.department.name if emp.department else None,
        manager_name=emp.manager.full_name if emp.manager else None,
        today=today or date.today(),
        company=settings_service.get(db, "company_name"),
        weekend_days=tuple(calendars.weekend_days(db, cal)),
    )


def credential_from_request(request: Request) -> dict[str, str]:
    return {h: request.headers[h] for h in CREDENTIAL_HEADERS if h in request.headers}
