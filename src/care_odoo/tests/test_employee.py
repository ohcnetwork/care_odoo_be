from datetime import date, datetime, timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from care.emr.models.encounter import Encounter, EncounterOrganization
from care.emr.models.organization import FacilityOrganization, FacilityOrganizationUser
from care.emr.models.product_knowledge import ProductKnowledge
from care.emr.models.supply_delivery import SupplyDelivery
from care.emr.models.supply_request import RequestOrder, SupplyRequest
from care.utils.tests.base import CareAPITestBase
from django.core.management import call_command
from django.utils import timezone
from model_bakery import baker

from care_odoo.connector.connector import OdooConnectionError, OdooConnector
from care_odoo.resources.account_move.delivery_order import OdooDeliveryOrderResource
from care_odoo.resources.employee.resource import OdooEmployeeResource
from care_odoo.resources.employee.workload import patients_per_department
from care_odoo.settings import plugin_settings
from care_odoo.tasks import sync_employee, sync_workload


class OdooTestCase(CareAPITestBase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(OdooConnector, "call_api", side_effect=self.answer)
        self.call_api = patcher.start()
        self.addCleanup(patcher.stop)
        plugin_settings.CARE_ODOO_HR_SYNC = True
        self.addCleanup(setattr, plugin_settings, "CARE_ODOO_HR_SYNC", False)

        self.admin = self.create_super_user()
        self.facility = self.create_facility(user=self.admin, name="City Hospital")
        self.root = self.facility.default_internal_organization
        self.ward = self.create_facility_organization(self.facility, name="Ward", parent=self.root, org_type="dept")
        self.icu = self.create_facility_organization(self.facility, name="ICU", parent=self.ward, org_type="dept")
        self.nurse_role = self.create_role(name="Nurse")
        self.call_api.reset_mock()

    @staticmethod
    def answer(endpoint, data, *args, **kwargs):
        if endpoint == "api/care/hr/employee":
            return {"employee": {"id": 7}}
        if endpoint == "api/care/hr/workload":
            return {"saved": len(data["workload"]), "skipped": 0}
        return {"user": {"id": 1}, "employee": {"staff_number": "EMP1"}}

    def sent(self, endpoint="api/care/hr/employee"):
        return [call.args[1] for call in self.call_api.call_args_list if call.args[0] == endpoint]

    def join(self, user, organization, role=None):
        with self.captureOnCommitCallbacks(execute=True):
            return FacilityOrganizationUser.objects.create(
                user=user, organization=organization, role=role or self.nurse_role
            )


class EmployeeSyncTests(OdooTestCase):
    def test_the_first_department_makes_an_employee(self):
        with self.captureOnCommitCallbacks(execute=True):
            user = self.create_user(first_name="Asha", last_name="K", gender="female", date_of_birth=date(1990, 5, 1))
        self.assertEqual(self.sent(), [])  # not staff of any department yet

        self.join(user, self.root)
        self.join(user, self.icu)
        data = self.sent()[-1]
        self.assertEqual(data["x_care_id"], str(user.external_id))
        self.assertEqual((data["birthday"], data["gender"], data["existing"]), ("1990-05-01", "female", False))
        self.assertEqual((data["job_title"], data["roles"]), ("Nurse", ["Nurse"]))
        # The most specific department first, below its parents, and the top one named after the facility
        icu, root = data["departments"]
        ward = icu["parent"]
        self.assertEqual([icu["name"], ward["name"], ward["parent"]["name"]], ["ICU", "Ward", "City Hospital"])
        self.assertEqual((root["name"], root["parent"]), ("City Hospital", None))
        # Personal details stay out of the logs
        self.assertFalse(self.call_api.call_args.kwargs["log_response"])

    def test_leaving_a_department(self):
        user = self.create_user()
        self.join(user, self.root)
        membership = self.join(user, self.icu)
        with self.captureOnCommitCallbacks(execute=True):
            membership.deleted = True
            membership.save(update_fields=["deleted"])
        self.assertEqual([department["name"] for department in self.sent()[-1]["departments"]], ["City Hospital"])

    def test_leaving_the_last_department(self):
        user = self.create_user()
        membership = self.join(user, self.icu)
        with self.captureOnCommitCallbacks(execute=True):
            membership.deleted = True
            membership.save(update_fields=["deleted"])
        data = self.sent()[-1]
        self.assertEqual((data["departments"], data["roles"], data["retired"]), ([], [], False))

    def test_a_deleted_user_is_retired(self):
        user = self.create_user()
        self.join(user, self.icu)
        with self.captureOnCommitCallbacks(execute=True):
            user.deleted = True
            user.save(update_fields=["deleted"])
        self.assertTrue(self.sent()[-1]["retired"])
        # Users who never signed in are removed from the database
        user_id = str(user.external_id)
        self.call_api.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            user.delete()
        self.assertEqual({(data["x_care_id"], data["retired"]) for data in self.sent()}, {(user_id, True)})

    def test_signing_in_sends_nothing(self):
        user = self.create_user()
        self.join(user, self.icu)
        self.call_api.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            user.last_login = timezone.now()
            user.save(update_fields=["last_login"])
        self.assertEqual(self.sent(), [])

    def test_service_accounts_are_not_staff(self):
        user = self.create_user(is_service_account=True)
        self.join(user, self.icu)
        self.assertEqual(self.sent(), [])

    def test_off_unless_switched_on(self):
        plugin_settings.CARE_ODOO_HR_SYNC = False
        self.join(self.create_user(), self.icu)
        self.assertEqual(self.sent(), [])

    def test_care_carries_on_while_odoo_is_down(self):
        user = self.create_user()
        with mock.patch.object(sync_employee, "delay") as delay:
            self.join(user, self.icu)
        delay.assert_called_once_with(str(user.external_id), mock.ANY)
        self.call_api.side_effect = OdooConnectionError("down")
        with mock.patch.object(sync_employee, "retry", side_effect=RuntimeError("retried")) as retry:
            with self.assertRaisesMessage(RuntimeError, "retried"):
                sync_employee(str(user.external_id), "x")
        retry.assert_called_once()

    def test_command_sends_existing_staff(self):
        user = self.create_user()
        self.create_user()
        self.join(user, self.icu)
        self.call_api.reset_mock()
        call_command("sync_to_odoo", "employees", stdout=StringIO())
        sent = {data["x_care_id"]: data["existing"] for data in self.sent()}
        self.assertEqual(sent.get(str(user.external_id)), True)
        members = FacilityOrganizationUser.objects.values_list("user__external_id", flat=True)
        self.assertEqual(set(sent), {str(member) for member in members})

    def test_own_record_only(self):
        user = self.create_user()
        url = "/api/care_odoo/employee/me/"
        self.assertIn(self.client.get(url).status_code, (401, 403))
        self.client.force_authenticate(user=user)
        answer = self.client.get(url, {"x_care_id": str(self.admin.external_id)})
        self.assertEqual((answer.status_code, answer.json()["staff_number"]), (200, "EMP1"))
        self.assertEqual(self.call_api.call_args.args[0], f"api/care/hr/self-service?x_care_id={user.external_id}")

        with mock.patch.object(OdooConnector, "download", return_value=b"%PDF-1") as download:
            answer = self.client.get(f"{url}payslip/12/")
        self.assertEqual((answer.content, answer["Content-Type"]), (b"%PDF-1", "application/pdf"))
        download.assert_called_once_with(f"api/care/hr/payslip/12?x_care_id={user.external_id}")


class WorkloadTests(OdooTestCase):
    def encounter(self, start, end=None, status="in_progress", patient=None, organizations=None):
        period = {"start": start.isoformat()}
        if end:
            period["end"] = end.isoformat()
        patient = patient or self.create_patient()
        encounter = baker.make(
            Encounter, patient=patient, facility=self.facility, status=status, period=period, current_location=None
        )
        for organization in organizations or [self.icu]:
            EncounterOrganization.objects.create(encounter=encounter, organization=organization)
        return encounter

    def test_patients_per_department(self):
        today = timezone.localtime().replace(hour=9, minute=0)
        day = [today - timedelta(days=number) for number in range(6)]
        patient = self.create_patient()
        self.encounter(day[5], patient=patient)
        self.encounter(day[2], patient=patient)  # the same patient, once
        self.encounter(day[3], day[2], status="completed", organizations=[self.icu, self.ward])
        self.encounter(day[2], status="planned")
        self.encounter(day[2], status="cancelled")
        self.encounter(day[2], status="completed")  # no end noted: counts on its first day

        rows = patients_per_department(day[3].date(), day[1].date())
        counts = {(row["department"], row["date"]): row["patients"] for row in rows}
        icu, ward = str(self.icu.external_id), str(self.ward.external_id)
        dates = [moment.date().isoformat() for moment in day]
        self.assertEqual(
            counts,
            {(icu, dates[3]): 2, (icu, dates[2]): 3, (icu, dates[1]): 1, (ward, dates[3]): 1, (ward, dates[2]): 1},
        )

        self.assertEqual(sync_workload()["saved"], 3)
        call_command("sync_to_odoo", "workload", "--days", "3", stdout=StringIO())
        self.assertEqual(self.sent("api/care/hr/workload")[-1]["workload"], rows)

    def test_a_cancelled_encounter_corrects_the_count(self):
        FacilityOrganization.objects.update(created_date=timezone.now() - timedelta(days=9))
        yesterday = timezone.localtime() - timedelta(days=1)
        encounter = self.encounter(yesterday, status="in_progress")

        def icu():
            rows = patients_per_department(yesterday.date(), yesterday.date())
            return [row["patients"] for row in rows if row["department"] == str(self.icu.external_id)]

        self.assertEqual(icu(), [1])
        encounter.status = "cancelled"
        encounter.save()
        self.assertEqual(icu(), [0])

    def test_days_follow_local_time(self):
        # 20:00 UTC is already the next day in India
        start = datetime.fromisoformat("2026-04-01T20:00:00+00:00")
        self.encounter(start, start, status="completed")
        rows = patients_per_department(date(2026, 4, 1), date(2026, 4, 3))
        self.assertEqual([row["date"] for row in rows], ["2026-04-02"])


class OrderedQuantityTests(OdooTestCase):
    def test_what_was_ordered(self):
        item, other = baker.make(ProductKnowledge, _quantity=2)
        order = baker.make(RequestOrder, destination__facility=self.facility)
        lines = [(item, 60, "active"), (item, 40, "active"), (item, 5, "cancelled"), (other, 9, "active")]
        requests = [
            SupplyRequest.objects.create(order=order, item=product, quantity=quantity, status=status)
            for product, quantity, status in lines
        ]
        ordered = OdooDeliveryOrderResource()._ordered

        single = SupplyDelivery(supply_request=requests[0], supplied_item_quantity=Decimal(10))
        self.assertEqual(ordered(single), {"ordered_quantity": 100.0, "order_reference": str(order.external_id)})
        packs = SupplyDelivery(supply_request=requests[0], supplied_item_pack_quantity=2, supplied_item_pack_size=10)
        self.assertEqual(ordered(packs)["ordered_quantity"], 10.0)
        self.assertEqual(ordered(SupplyDelivery()), {})

    def test_existing_flag_is_only_for_bulk(self):
        resource = OdooEmployeeResource()
        user = self.create_user()
        self.join(user, self.icu)
        self.assertFalse(resource.employee_data(user).existing)
        self.assertTrue(resource.employee_data(user, existing=True).existing)
        self.assertIsNone(resource.employee_data(self.create_user()))
