from care.emr.models.organization import FacilityOrganization, FacilityOrganizationUser
from care.users.models import User

from care_odoo.connector.connector import OdooConnector
from care_odoo.resources.employee.spec import DepartmentData, EmployeeData
from care_odoo.resources.res_user.resource import OdooUserResource


class OdooEmployeeResource:
    """Staff records in Odoo. Care users who belong to a facility's departments are staff."""

    def _department(self, organization: FacilityOrganization) -> DepartmentData:
        parent = organization.parent
        return DepartmentData(
            x_care_id=str(organization.external_id),
            # Every facility's top department is called Administration, so name it after the facility
            name=organization.name if parent else organization.facility.name,
            parent=self._department(parent) if parent else None,
        )

    def _memberships(self, user: User) -> list[FacilityOrganizationUser]:
        return list(
            FacilityOrganizationUser.objects.filter(user=user, organization__deleted=False)
            .select_related("organization__facility", "organization__parent", "role")
            # Odoo has one department per person and starts with the first: the most specific, oldest one
            .order_by("-organization__level_cache", "id")
        )

    def employee_data(self, user: User, existing: bool = False) -> EmployeeData | None:
        """None for users who aren't staff."""
        memberships = self._memberships(user)
        # Someone who left their last department is sent without any, so Odoo doesn't keep showing the old one
        was_staff = user.deleted or FacilityOrganizationUser._base_manager.filter(user=user).exists()
        if user.is_service_account or not (memberships or was_staff):
            return None
        roles = list(dict.fromkeys(membership.role.name for membership in memberships))
        return EmployeeData(
            x_care_id=str(user.external_id),
            name=OdooUserResource().get_full_name(user),
            email=user.email or None,
            phone=user.phone_number or None,
            gender=user.gender or None,
            birthday=user.date_of_birth,
            job_title=roles[0] if roles else None,
            departments=[self._department(membership.organization) for membership in memberships],
            roles=roles,
            retired=user.deleted,
            existing=existing,
        )

    def sync_employee_to_odoo_api(self, user: User, existing: bool = False) -> int | None:
        """Create or update the user's employee record. Returns its Odoo ID, None if there is none."""
        data = self.employee_data(user, existing)
        return self._send(data) if data else None

    def sync_existing_employee_to_odoo_api(self, user: User) -> int | None:
        return self.sync_employee_to_odoo_api(user, existing=True)

    def retire_employee_in_odoo_api(self, user_external_id: str, name: str) -> int | None:
        """For a user who is gone from Care's database."""
        return self._send(EmployeeData(x_care_id=user_external_id, name=name, retired=True))

    def _send(self, data: EmployeeData) -> int | None:
        response = OdooConnector.call_api("api/care/hr/employee", data.model_dump(mode="json"), log_response=False)
        return (response.get("employee") or {}).get("id")
