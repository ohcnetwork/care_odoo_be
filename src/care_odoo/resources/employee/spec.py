from datetime import date

from pydantic import BaseModel


class DepartmentData(BaseModel):
    x_care_id: str
    name: str
    parent: "DepartmentData | None" = None


class EmployeeData(BaseModel):
    x_care_id: str
    name: str
    email: str | None = None
    phone: str | None = None
    gender: str | None = None
    birthday: date | None = None
    job_title: str | None = None
    departments: list[DepartmentData] = []
    roles: list[str] = []
    retired: bool = False
    # They already work here, so Odoo doesn't start an induction
    existing: bool = False
